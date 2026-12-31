"""Frozen PPV settlement for migration 0025.

Retain the receipt identity, binding, cohort, overlap and credit/debt guards
from 0021. Replace only the source of the viewer charge and its proof.
"""
from ._ppv_credit_sql import SQL as CREDIT_SQL


def definition(name):
    start = CREDIT_SQL.index(f'CREATE FUNCTION economy.{name}(')
    end = CREDIT_SQL.index('END $$;', start) + len('END $$;')
    return CREDIT_SQL[start:end].replace('CREATE FUNCTION', 'CREATE OR REPLACE FUNCTION', 1)


def replace_between(sql, start, end, replacement):
    begin = sql.index(start)
    return sql[:begin] + replacement + sql[sql.index(end, begin):]


GUARD = definition('guard_ppv_credit_delivery')
SETTLE = definition('settle_ppv_credit_delivery')

SQL = r"""
CREATE FUNCTION economy.guard_ppv_credit_hold() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
BEGIN
 IF NEW.pricing_version<>2 OR NOT EXISTS(
  SELECT 1 FROM public.ledger_hold h JOIN public.ledger_account a ON a.id=h.account_id
  WHERE h.id=NEW.hold_id AND a.owner_id=NEW.viewer_id AND a.kind='user'
    AND h.app_id='00000000-0000-4000-8000-000000000001'
    AND h.logical_key='ppv:'||NEW.id::text AND h.idem=h.logical_key
    AND h.amount=(ceil(NEW.price_per_minute*30)+15)*1000 AND h.rate_card_id IS NULL
    AND h.expires_at>clock_timestamp()+interval '30 minutes'
 ) THEN RAISE EXCEPTION 'PPV admission requires its own full reservation' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION economy.guard_ppv_credit_hold() FROM PUBLIC;
CREATE TRIGGER dyte_ppv_credit_reservation BEFORE INSERT ON dyte_ppvcreditadmission
FOR EACH ROW EXECUTE FUNCTION economy.guard_ppv_credit_hold();
CREATE TRIGGER dyte_charge_review_immutable BEFORE UPDATE OR DELETE ON dyte_livestreamchargereview
FOR EACH ROW EXECUTE FUNCTION economy.immutable_record();
"""

SQL += replace_between(
    GUARD.replace("e-'platform_transfer_id'-'collection_transfer_id'",
                  "e-'hold_transfer_id'-'billed_minutes'"),
    ' IF NEW.platform_collected_m2z>', " SELECT coalesce(sum(t.amount),0) INTO actual FROM public.ledger_transfer t\n"
    "  JOIN public.ledger_account src ON src.id=t.debit_account_id\n"
    "  JOIN public.ledger_account dst ON dst.id=t.credit_account_id\n"
    "  WHERE t.id::text=e->>'credit_transfer_id'",
    r"""
 IF NEW.uncollected_m2z+NEW.platform_collected_m2z+NEW.creator_collected_m2z
      <>requested+(minutes/2)*1000
  OR (e->>'duration_minutes')::bigint IS DISTINCT FROM minutes
  OR (e->>'requested_creator_m2z')::bigint IS DISTINCT FROM requested THEN
  RAISE EXCEPTION 'PPV delivery totals disagree with the original offer'; END IF;
 IF NEW.creator_collected_m2z+NEW.platform_collected_m2z>0 THEN
  SELECT reserved_minutes INTO STRICT actual FROM public.dyte_ppvparticipantretirement
   WHERE admission_id=a.id AND binding_id=(e->>'binding_id')::bigint;
  minutes:=ceil(extract(epoch FROM least(upper(NEW.interval),a.admitted_at+actual*interval '1 minute')
     -lower(NEW.interval))/60);
  IF a.pricing_version<>2 OR minutes NOT BETWEEN 1 AND actual OR actual NOT BETWEEN 30 AND 1410
   OR (e->>'billed_minutes')::bigint IS DISTINCT FROM minutes
   OR NEW.creator_collected_m2z<>ceil(a.price_per_minute*minutes)*1000
   OR NEW.platform_collected_m2z<>(minutes/2)*1000
   OR NEW.collection_reason<>(CASE WHEN NEW.uncollected_m2z>0 THEN 'overrun' ELSE 'settled' END)
   OR NOT EXISTS(
     SELECT 1 FROM public.ledger_ai_usage u
     JOIN public.ledger_transfer t ON t.id=u.transfer_id
     JOIN public.ledger_account src ON src.id=t.debit_account_id AND src.id=u.account_id
     JOIN public.ledger_account dst ON dst.id=t.credit_account_id
     WHERE u.hold_id=a.hold_id AND u.outcome='settled'
      AND u.usage->>'ppv_delivery'=NEW.provider_key AND u.logical_key='ppv:'||a.id::text
      AND u.hold_amount=(ceil(a.price_per_minute*actual)+actual/2)*1000
      AND u.charged=u.priced AND u.charged=NEW.creator_collected_m2z+NEW.platform_collected_m2z
      AND u.charged=t.amount AND t.id::text=e->>'hold_transfer_id'
      AND t.code='ai_settle' AND t.ref_kind='hold' AND t.ref_id=a.hold_id::text
      AND src.owner_id=a.viewer_id AND src.kind='user' AND dst.key='sys:ai_clearing'
   ) THEN RAISE EXCEPTION 'PPV delivery lacks its exact hold charge'; END IF;
 ELSIF NEW.collection_reason NOT IN ('unreserved','expired','released','consumed','outside_window')
    OR (e->>'billed_minutes')::bigint IS DISTINCT FROM 0::bigint
    OR e->>'hold_transfer_id' IS NOT NULL THEN
  RAISE EXCEPTION 'PPV uncollected delivery lacks a disposition';
 END IF;
""",
)

SQL += replace_between(
    SETTLE.replace("platform record; collected record;", """
 h public.ledger_hold; charged record; billed bigint; platform bigint:=0; collected bigint:=0;
 receipt bigint; reason text; authorized bigint;""")
    .replace("d.evidence-'platform_transfer_id'-'collection_transfer_id'",
             "d.evidence-'platform_transfer_id'-'collection_transfer_id'-'hold_transfer_id'-'billed_minutes'"),
    ' SELECT * INTO platform FROM ledger.spend_up_to', ' ELSE\n  SELECT 0::bigint AS credited',
    r"""
 IF a.pricing_version=2 THEN
  SELECT reserved_minutes INTO STRICT authorized FROM public.dyte_ppvparticipantretirement
   WHERE admission_id=a.id AND binding_id=(p_evidence->>'binding_id')::bigint FOR UPDATE;
 ELSE
  authorized:=0;
 END IF;
 billed:=greatest(0,ceil(extract(epoch FROM least(departed,a.admitted_at+authorized*interval '1 minute')-joined)/60));
 SELECT * INTO h FROM public.ledger_hold WHERE id=a.hold_id;
 IF a.pricing_version=1 THEN reason:='unreserved';
 ELSIF h.id IS NULL THEN
  SELECT CASE u.outcome WHEN 'settled' THEN 'consumed' ELSE u.outcome END INTO reason
    FROM public.ledger_ai_usage u WHERE u.hold_id=a.hold_id;
  IF reason IS NULL THEN RAISE EXCEPTION 'PPV reservation outcome unavailable'; END IF;
 ELSIF h.expires_at<=clock_timestamp() OR billed=0 THEN
  reason:=CASE WHEN h.expires_at<=clock_timestamp() THEN 'expired' ELSE 'outside_window' END;
  PERFORM ledger.release(h.id);
 ELSE
  platform:=(billed/2)*1000;
  collected:=ceil(a.price_per_minute*billed)*1000;
  SELECT * INTO STRICT charged FROM ledger.settle_fixed(
    h.id,platform+collected,jsonb_build_object('ppv_delivery',p_key));
  IF charged.status IS DISTINCT FROM 'settled' OR charged.charged IS DISTINCT FROM platform+collected
     OR charged.transfer_id IS NULL THEN
   RAISE EXCEPTION 'PPV hold settlement refused'; END IF;
  receipt:=charged.transfer_id;
  reason:=CASE WHEN minutes>billed THEN 'overrun' ELSE 'settled' END;
 END IF;
 IF receipt IS NULL THEN billed:=0; END IF;
 IF collected>0 THEN
  SELECT * INTO credited FROM ledger.credit_user(a.host_id,collected,'sys:platform_revenue',
   'transfer','ppv_credit',p_key,'ppv-credit:'||p_key);
  IF credited.status<>'posted' THEN RAISE EXCEPTION 'PPV credit lacks original settlement'; END IF;
""",
).replace("""'platform_transfer_id',platform.transfer_id,
  'collection_transfer_id',collected.transfer_id""", """'hold_transfer_id',receipt,
  'billed_minutes',billed""").replace(
    'creator_debt_repaid_m2z,evidence,created_at)',
    'creator_debt_repaid_m2z,evidence,created_at,uncollected_m2z,collection_reason)',
).replace('platform.charged,collected.charged,', 'platform,collected,').replace(
    'credited.debt_repaid,basis,statement_timestamp());',
    'credited.debt_repaid,basis,statement_timestamp(),requested+(minutes/2)*1000-platform-collected,reason);',
)

REVERSE = """
DO $$ BEGIN
 IF EXISTS(SELECT 1 FROM public.dyte_ppvcreditadmission WHERE pricing_version=2)
    OR EXISTS(SELECT 1 FROM public.dyte_livestreamchargereview)
    OR EXISTS(SELECT 1 FROM public.dyte_ppvcreditdelivery WHERE collection_reason<>'historical') THEN
  RAISE EXCEPTION 'PPV reservation or shortfall history prevents reversal'; END IF;
END $$;
DROP TRIGGER dyte_charge_review_immutable ON dyte_livestreamchargereview;
DROP TRIGGER dyte_ppv_credit_reservation ON dyte_ppvcreditadmission;
DROP FUNCTION economy.guard_ppv_credit_hold();
""" + GUARD + SETTLE
