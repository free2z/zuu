import urllib.parse

from django.contrib.auth.hashers import make_password
from django.db import transaction
from django.utils import timezone

from rest_framework.parsers import JSONParser
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.throttling import UserRateThrottle

from dj.free2z.request_body import body_fields
from dj.free2z.throttling import (
    PASSWORD_LOGIN_THROTTLES,
    FailClosedAuthThrottleMixin,
    FailOpenThrottleMixin,
)
from . import password_admission
from .models import OTPSecret
from drf_spectacular.openapi import AutoSchema
from drf_spectacular.utils import OpenApiResponse, extend_schema

from .serializers import (
    DisableOTPRequestSerializer,
    OTPChangedSerializer,
    OTPErrorSerializer,
    PasswordTokenErrorSerializer,
    PasswordTokenLoginSerializer,
    PasswordTokenResponseSerializer,
    VerifyOTPSerializer,
)
from dj.apps.identity.auth_context import (
    AMR_PASSWORD, RecentAuthenticationRequired, record_login, require_recent_auth,
)
from dj.apps.ktauth.credentials import end_other_credentials
from dj.apps.ktauth.epoch import EVENT_TOTP_DISABLED, EVENT_TOTP_ENABLED

from dj.apps.emails.models import Email

from .utils import (
    INVALID_OTP_TOKEN_MESSAGE,
    TOTP_ATTEMPT_TTL_SECONDS,
    TOTP_SETTINGS_SCOPE,
    TotpGate,
    check_locked_factor,
    check_user_totp,
    claim_totp_attempt,
    clear_totp_attempt,
    generate_secret,
    lock_factor,
)


class BruteRateThrottle(
    FailClosedAuthThrottleMixin, FailOpenThrottleMixin, UserRateThrottle
):
    """One-per-second brake on every TOTP endpoint and the native password login.

    A credential scope, so it fails CLOSED on a counter-store outage:
    ``PasswordTokenLoginView`` accepts a password and a six-digit code with
    no captcha, and an unthrottled lane there is a million-guess search
    space. DRF's ``UserRateThrottle`` keys an anonymous caller on its address,
    which is what makes this a per-source control on that view at all. It is a
    pacer: what bounds guessing is the per-account budget in
    :func:`~dj.apps.otp.utils.check_locked_factor`.
    """

    scope = 'brute'


def _attempts_exhausted(message, retry_after):
    response = Response(
        {"message": message}, status=status.HTTP_429_TOO_MANY_REQUESTS,
    )
    response["Retry-After"] = str(retry_after)
    return response


def _awaits_email_confirmation(user):
    """Whether a confirmation link mailed for this account still works.

    Turning two-factor on or off ends it with the session that asked for it:
    the link proves the mailbox, and only that session proved the account
    (``Email.token_epoch``). The answer lets the page say so and offer a new
    one.
    """
    return Email.objects.filter(
        user_id=user.pk, confirmed_at__isnull=True,
        expires_at__gte=timezone.now(), token_epoch=user.kt_account_epoch,
    ).exists()


CODE_ATTEMPTS_EXHAUSTED_MESSAGE = (
    "Too many two-factor attempts. Wait a few minutes and try again."
)


# NOTE: keep SetupOTPView's docstring short. drf-spectacular publishes it
# verbatim as the endpoint `description` in f2z.yaml and the generated TS
# client, so the reasoning below lives in a comment instead.
#
# Security: this view used to be a bare
# `OTPSecret.objects.get_or_create(...)` that unconditionally echoed
# `otp_secret.secret` back. For an account that had *already* enrolled,
# get_or_create returns the EXISTING row -- so any authenticated caller could
# re-POST to the enrolment endpoint and be handed the account's ACTIVE TOTP
# seed. That promotes one authenticated request into an indefinite
# second-factor compromise: the seed mints valid codes forever, survives a
# password reset, appears in no audit trail the user sees, and is only closed
# by the user noticing and re-enrolling.
#
# A TOTP secret is a long-term credential, so it is disclosed exactly once, to
# the person setting up an authenticator that has not been verified yet:
#
#   * MFA already active -> 409, no seed anywhere in the body. Disabling MFA
#     first is the deliberate, second-factor-gated step that makes
#     re-enrolment safe (DisableOTPView).
#   * A pending, never-verified enrolment -> a FRESH seed replaces it rather
#     than the pending one being disclosed a second time, so one QR code
#     belongs to exactly one enrolment attempt.
#
# Turning two-factor on also signs the account out everywhere else, so
# starting it asks for a sign-in from the last five minutes. Asked here and not
# in EnableOTPView: only this answer carries the seed a code can be made from,
# and scanning it may take longer than five minutes.
#
# The read/compare/write runs under select_for_update because losing a race
# with EnableOTPView would itself be a disclosure: read is_active=False, a
# concurrent enable flips it True, and this view then writes and returns a
# seed for an account whose MFA is now on.
class SetupOTPView(APIView):
    """Begin MFA enrolment and return a new, unverified TOTP secret.

    Refuses with 409 when MFA is already enabled; an active secret is never
    returned. Needs a sign-in within the last five minutes, otherwise 401
    `insufficient_user_authentication`.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request):
        user = request.user

        with transaction.atomic():
            factor = lock_factor(user)
            if factor is None or not factor.is_active:
                try:
                    require_recent_auth(
                        request,
                        detail="Sign in again before turning on two-factor authentication.",
                    )
                except RecentAuthenticationRequired as exc:
                    return exc.response()
            otp_secret, created = (
                OTPSecret.objects.select_for_update().get_or_create(
                    user=user,
                    defaults={'secret': generate_secret(), 'is_active': False},
                )
            )
            if not created:
                if otp_secret.is_active:
                    return Response(
                        {
                            "message": (
                                "MFA is already enabled for this account. "
                                "Disable it before enrolling a new "
                                "authenticator."
                            )
                        },
                        status=status.HTTP_409_CONFLICT,
                    )
                otp_secret.secret = generate_secret()
                # The rotation must also clear any recorded consumption so a
                # newly rotated enrolment is never blocked by the OLD
                # secret's timestamp.
                otp_secret.last_used_at = None
                otp_secret.save(update_fields=['secret', 'last_used_at'])

        issuer_name = "Free2Z"
        account_name = urllib.parse.quote(user.username)
        otp_uri = f"otpauth://totp/{issuer_name}:{account_name}?secret={otp_secret.secret}&issuer={issuer_name}"
        return Response({
            "otp_uri": otp_uri,
            "secret": otp_secret.secret,
        }, status=status.HTTP_201_CREATED)


class RetrieveOTPStatusView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        otp_secret_exists = OTPSecret.objects.filter(
            user=user, is_active=True
        ).exists()
        return Response({"enabled": otp_secret_exists})


class EnableOTPView(APIView):
    """Turn MFA on with a code from the authenticator that was just set up.

    Every other session of the account ends, and every token and connected app
    is revoked: nothing issued before could have proved this factor. The
    session or token that made the request keeps working.
    """

    permission_classes = [IsAuthenticated]
    throttle_classes = [BruteRateThrottle]

    @extend_schema(request=VerifyOTPSerializer, responses={200: OTPChangedSerializer})
    def post(self, request):
        serializer = VerifyOTPSerializer(data=request.data)
        if serializer.is_valid():
            user = request.user
            token = serializer.validated_data['token']
            # print(token)
            try:
                # Locked and narrowed for the same reason SetupOTPView locks:
                # a bare `.save()` here rewrites every column, so a concurrent
                # setup that had just rotated the pending seed would be undone
                # and the OLD seed activated. Verify and flip only `is_active`,
                # under the same row lock.
                with transaction.atomic():
                    otp_secret = lock_factor(user)
                    if otp_secret is None:
                        raise OTPSecret.DoesNotExist
                    # Verifies AND burns the code under this same row lock:
                    # the code that activates MFA is single-use like any
                    # other, so it cannot be replayed within its step.
                    gate = check_locked_factor(
                        user, otp_secret, token, scope=TOTP_SETTINGS_SCOPE,
                    )
                    turned_on = (
                        gate is TotpGate.VERIFIED and not otp_secret.is_active
                    )
                    confirmation_ended = False
                    if turned_on:
                        otp_secret.is_active = True
                        otp_secret.save(update_fields=['is_active'])
                        confirmation_ended = _awaits_email_confirmation(user)
                        end_other_credentials(request, EVENT_TOTP_ENABLED)
                if gate is TotpGate.VERIFIED:
                    return Response({
                        "message": "Verification successful.",
                        "other_sessions_ended": turned_on,
                        "email_confirmation_ended": confirmation_ended,
                    })
                if gate is TotpGate.EXHAUSTED:
                    return _attempts_exhausted(
                        CODE_ATTEMPTS_EXHAUSTED_MESSAGE, TOTP_ATTEMPT_TTL_SECONDS,
                    )
                return Response({"message": "Invalid token."}, status=status.HTTP_400_BAD_REQUEST)
            except OTPSecret.DoesNotExist:
                return Response({"message": "OTP not set up."}, status=status.HTTP_404_NOT_FOUND)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class DeleteWithBodyAutoSchema(AutoSchema):
    """Publish the request body of a DELETE that reads one.

    drf-spectacular leaves it out for every DELETE, and the generated clients
    then have no argument to send it with.
    """

    def _get_request_body(self, direction='request'):
        if self.method != 'DELETE':
            return super()._get_request_body(direction)
        self.method = 'POST'
        try:
            return super()._get_request_body(direction)
        finally:
            self.method = 'DELETE'


class DisableOTPView(APIView):
    """Turn MFA off with a current code or the account password.

    Send the code as `token`, or the password as `password`. Every other
    session of the account ends, and every token and connected app is revoked.
    The session or token that made the request keeps working.
    """

    permission_classes = [IsAuthenticated]
    throttle_classes = [BruteRateThrottle]
    schema = DeleteWithBodyAutoSchema()

    @extend_schema(
        request={"application/json": DisableOTPRequestSerializer},
        responses={
            200: OTPChangedSerializer,
            400: OpenApiResponse(
                OTPErrorSerializer,
                "Two-factor authentication is not on, or the body is not an "
                "object.",
            ),
            403: OpenApiResponse(
                OTPErrorSerializer,
                "No current code or correct password was sent.",
            ),
            429: OpenApiResponse(
                OTPErrorSerializer,
                "Too many attempts. `Retry-After` gives the wait in seconds.",
            ),
            503: OpenApiResponse(
                OTPErrorSerializer, "Temporarily unavailable.",
            ),
        },
    )
    def delete(self, request):
        user = request.user
        proof = body_fields(request)

        #  audit: the whole proof-then-delete runs under the row lock so
        # two concurrent disables serialize -- the loser sees the row already
        # gone and answers 400, and a TOTP proof can never be evaluated
        # against a secret that a concurrent request is mid-way through
        # deleting. Deleting inside the same transaction also keeps replay
        # structurally impossible: after a successful disable there is no
        # secret left to present the burned code to.
        with transaction.atomic():
            otp_secret = lock_factor(user)
            if otp_secret is None:
                # Nothing to disable. Answer 400 rather than silently 200 so
                # a confused client doesn't believe it stripped a factor that
                # was never there.
                return Response(
                    {"message": "OTP is not enabled."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Disabling MFA is a security downgrade, so it must itself require a
            # second factor. Previously any authenticated request deleted the
            # secret, so a hijacked session (or a borrowed, already-logged-in
            # browser) could strip MFA with nothing but the cookie. Require either
            # a current TOTP token or the account password to prove the request
            # comes from the real account holder, not just a live session.
            #
            #  asked whether the password branch should go, on the grounds
            # that "the already-compromised password is not a second factor". It
            # stays for now, and the honest reason is a lockout, not a security
            # argument -- the codex adversarial review on that PR correctly shot
            # down the security argument, so here is the real state of things.
            #
            # Removing BasicAuthentication from DEFAULT_AUTHENTICATION_CLASSES did
            # close the password-ALONE path: reaching this line now costs a session
            # or a Knox token (test_basic_credentials_cannot_strip_mfa). Since
            #, the alternate session/token issuers (password reset, the
            # email magic link, the Twitter callback, social OAuth and Zcash
            # wallet login) all run the shared single-use TOTP gate, so holding
            # one of those credentials no longer implies an unchecked factor.
            # This endpoint still accepts the password branch for recovery
            # because no recovery codes exist yet.
            #
            # Deleting the branch anyway would lock people out rather than fix
            # that. There are no recovery codes, and login itself demands the TOTP
            # for an enrolled account, so "reset your password, get logged in, then
            # disable MFA with that password" IS the only route back for a user who
            # lost their authenticator. The attacker's path and the victim's path
            # are the same path; you cannot close one without the other.
            #
            # The next hardening step is recovery codes: only after they exist can
            # this password recovery branch be removed and disable require TOTP.
            #
            # For the same reason this does not also ask for a recent sign-in:
            # signing in needs the code, so somebody who lost their
            # authenticator could never satisfy it. A code or a password
            # presented here is itself fresh proof.
            #
            # Each proof spends its own per-account budget before it is
            # compared, and a spent one is refused even when it is right.
            token = proof.get('token')
            password = proof.get('password')

            authorized = False
            refusal = Response(
                {"message": "A valid current TOTP token or your account "
                            "password is required to disable MFA."},
                status=status.HTTP_403_FORBIDDEN,
            )
            if token:
                # Burned under this same lock like every other consumer: a
                # code already spent on another route this step cannot
                # authorize the downgrade here either.
                gate = check_locked_factor(
                    user, otp_secret, str(token), scope=TOTP_SETTINGS_SCOPE,
                )
                authorized = gate is TotpGate.VERIFIED
                if gate is TotpGate.EXHAUSTED:
                    refusal = _attempts_exhausted(
                        CODE_ATTEMPTS_EXHAUSTED_MESSAGE, TOTP_ATTEMPT_TTL_SECONDS,
                    )
            if password and not authorized:
                # The row as of the lock, not as authentication loaded it.
                user.refresh_from_db(fields=['password'])
                checked = password_admission.check_current_password(user, password)
                authorized = checked is password_admission.CurrentPassword.VERIFIED
                if checked is password_admission.CurrentPassword.EXHAUSTED:
                    refusal = _attempts_exhausted(
                        password_admission.CURRENT_PASSWORD_EXHAUSTED_MESSAGE,
                        password_admission.ACCOUNT_WINDOW_SECONDS,
                    )
                elif checked is password_admission.CurrentPassword.UNAVAILABLE:
                    refusal = Response(
                        {"message": "MFA settings are temporarily unavailable."},
                        status=status.HTTP_503_SERVICE_UNAVAILABLE,
                    )

            if not authorized:
                return refusal

            # Abandoning a setup that was never confirmed changes nothing about
            # how the account signs in.
            turned_off = otp_secret.is_active
            otp_secret.delete()
            confirmation_ended = False
            if turned_off:
                confirmation_ended = _awaits_email_confirmation(user)
                end_other_credentials(request, EVENT_TOTP_DISABLED)

        return Response({
            "message": "OTP deleted successfully.",
            "other_sessions_ended": turned_off,
            "email_confirmation_ended": confirmation_ended,
        })


PASSWORD_TOKEN_MFA_ATTEMPT_LIMIT = 5
PASSWORD_TOKEN_MFA_ATTEMPT_TTL_SECONDS = 300


def _password_token_error(code, detail, status_code, retry_after=None):
    response = Response({"code": code, "detail": detail}, status=status_code)
    response["Cache-Control"] = "no-store"
    if retry_after:
        response["Retry-After"] = str(int(retry_after))
    return response


def _resolve_password_account(username):
    """The one account ``username`` names, or ``None``.

    An exact match wins; otherwise a case-insensitive match is used only when
    it is unique. Legacy accounts whose names differ only by case survive the
    case-insensitive uniqueness migration, and ``.first()`` on an
    ``iexact`` filter would pick between them by ``Creator.Meta.ordering``
    (``-total``): the richer account would answer for the other owner's
    name. An ambiguous name therefore resolves to nobody (fail closed) and
    its owners sign in with their exact spelling.
    """
    from dj.apps.g12f.models import Creator

    candidates = list(
        Creator.objects.filter(username__iexact=username).order_by("pk")[:16]
    )
    exact = [c for c in candidates if c.username == username]
    if exact:
        return exact[0]
    if len(candidates) == 1:
        return candidates[0]
    return None


def _live_token_count(user):
    from django.utils import timezone
    from django.db.models import Q
    from knox.models import AuthToken

    return AuthToken.objects.filter(user=user).filter(
        Q(expiry__isnull=True) | Q(expiry__gt=timezone.now())
    ).count()


# NOTE: the reasoning lives in this comment, not the docstring, which
# drf-spectacular publishes verbatim.
#
# The bearer-token password login (#369). Native clients (ZUULI) hold no
# browser session, so they cannot use the session login plus the
# `/api/token/login/` exchange the website uses, and HTTP Basic auth -- the
# path ZUULI used to call -- no longer authenticates anything. This view is
# the one place a password becomes a Knox token, and it enforces TOTP itself:
#
# * Password and code are checked in ONE request and the token is minted in
#   the same transaction, under the account-then-factor lock that every
#   enrolment mutation takes, so a factor enabled concurrently cannot be
#   skipped and no token exists before the code is verified.
# * The password check is WRITE-FREE (`hashers.check_password` without the
#   model's setter). `user.check_password()` would re-hash and save an
#   outdated encoding before the lock, and a login that read the hash just
#   before a password reset would then write the OLD password back over the
#   new one. Under the lock the stored hash is re-read and must still be the
#   one that verified; hash upgrades stay with the website login.
# * An enrolled account that sends no code gets a 401 `otp_required` and
#   nothing else: no token, no session, no attempt spent. The client asks
#   for the code and repeats the request with `otp_token`. There is no
#   intermediate challenge to steal or replay; the code itself is single-use
#   (consume_token) and every guess is counted twice: here, per account and
#   route, and in check_user_totp's shared per-account budget.
# * Knox's `TOKEN_LIMIT_PER_USER` is enforced here, under the lock and before
#   a code is spent: the token manager does not enforce it, only knox's own
#   login view does.
# * No authentication classes: a password endpoint must not be reachable
#   "as" some other account, and without SessionAuthentication there is no
#   CSRF dependency for a native client.
# * Rate limits: the sign-in per-address bucket every password route uses,
#   plus the one-per-second `brute` brake the TOTP settings routes use.
#   Both fail closed on a counter-store outage, and their refusals carry a
#   `code` like every other error here (`handle_exception`).
# * Credential stuffing: there is no captcha a native app can show and no
#   app attestation in this codebase, so per-username and global failure
#   counters stand in for the website's reCAPTCHA grant. The policy is
#   documented in `password_admission`.
class PasswordTokenLoginView(APIView):
    """Exchange a username and password (and, when enrolled, a TOTP code) for a Knox token.

    For native clients without a browser session. An account with
    two-factor authentication answers 401 with `code: otp_required` until
    the request also carries a valid `otp_token`; no token is issued before
    then. Every error body has a machine-readable `code`. Repeated failed
    passwords for one username answer 429 `password_attempts_exhausted`
    until the window passes, and a sustained failure rate across all
    accounts pauses this route (503 `temporarily_unavailable`).
    """

    permission_classes = [AllowAny]
    authentication_classes = []
    parser_classes = [JSONParser]
    throttle_classes = [*PASSWORD_LOGIN_THROTTLES, BruteRateThrottle]

    def handle_exception(self, exc):
        # Throttles run before post(); without this their 429/503 bodies are
        # DRF's detail-only shape, not this endpoint's published contract.
        from rest_framework.exceptions import Throttled

        from dj.free2z.throttling import AuthThrottleUnavailable

        if isinstance(exc, Throttled):
            response = _password_token_error(
                "rate_limited",
                "Too many sign-in attempts. Wait a moment and try again.",
                status.HTTP_429_TOO_MANY_REQUESTS,
                retry_after=max(1, round(exc.wait)) if exc.wait else None,
            )
        elif isinstance(exc, AuthThrottleUnavailable):
            response = _password_token_error(
                "temporarily_unavailable",
                "Sign-in is temporarily unavailable.",
                status.HTTP_503_SERVICE_UNAVAILABLE,
                retry_after=exc.wait,
            )
        else:
            return super().handle_exception(exc)
        response.exception = True
        return response

    @extend_schema(
        operation_id="token_password_login",
        request=PasswordTokenLoginSerializer,
        responses={
            200: PasswordTokenResponseSerializer,
            400: PasswordTokenErrorSerializer,
            401: PasswordTokenErrorSerializer,
            403: PasswordTokenErrorSerializer,
            409: OpenApiResponse(
                description=(
                    "The account is in its deletion grace period; the body "
                    "carries a keep token instead of a credential."
                ),
            ),
            429: PasswordTokenErrorSerializer,
            503: PasswordTokenErrorSerializer,
        },
    )
    def post(self, request):
        from django.contrib.auth.hashers import check_password
        from django.contrib.auth.signals import user_logged_in
        from knox.settings import knox_settings

        from dj.apps.g12f import account_deletion
        from dj.apps.g12f.models import Creator
        from dj.apps.ktauth.credentials import (
            issue_bearer_token,
            purge_unusable_tokens,
        )

        serializer = PasswordTokenLoginSerializer(data=request.data)
        if not serializer.is_valid():
            return _password_token_error(
                "invalid_request",
                "username and password are required.",
                status.HTTP_400_BAD_REQUEST,
            )
        username = serializer.validated_data["username"]
        password = serializer.validated_data["password"]
        otp_token = serializer.validated_data.get("otp_token") or ""

        # Before any lookup or hash, so a refused name costs nothing and
        # reads the same whether or not it exists.
        admission = password_admission.admit(username)
        if admission is password_admission.Refusal.USERNAME_EXHAUSTED:
            return _password_token_error(
                "password_attempts_exhausted",
                "Too many failed sign-in attempts for this account. Wait "
                "15 minutes and try again, or sign in another way.",
                status.HTTP_429_TOO_MANY_REQUESTS,
                retry_after=password_admission.USERNAME_WINDOW_SECONDS,
            )
        if isinstance(admission, password_admission.Refusal):
            return _password_token_error(
                "temporarily_unavailable",
                "Sign-in is temporarily unavailable.",
                status.HTTP_503_SERVICE_UNAVAILABLE,
                retry_after=60,
            )

        # Exactly one password hash on every path -- an unknown or ambiguous
        # username included -- so timing does not tell which names exist.
        user = _resolve_password_account(username)
        if user is None:
            make_password(password)
            admission.password_refused()
            return _password_token_error(
                "invalid_credentials", "Invalid credentials.",
                status.HTTP_401_UNAUTHORIZED,
            )
        verified_hash = user.password
        if not check_password(password, verified_hash):
            admission.password_refused()
            return _password_token_error(
                "invalid_credentials", "Invalid credentials.",
                status.HTTP_401_UNAUTHORIZED,
            )
        admission.password_verified()
        # Inactive outside the deletion grace period: refused with a clear
        # error only after the password proved the holder, as on the other
        # password routes. A pending deletion is answered below, after TOTP.
        try:
            account_deletion.ensure_account_can_sign_in(user)
        except account_deletion.InactiveAccount as exc:
            return _password_token_error(
                "account_inactive", exc.detail, status.HTTP_403_FORBIDDEN,
            )

        with transaction.atomic():
            # Held through issuance: enrolment, rotation and disable all take
            # this same account-then-factor lock, and so does every password
            # change or reset (they write this row).
            factor = lock_factor(user)
            # The hash that verified must still be the account's: a password
            # changed or reset since it was read leaves this attempt with a
            # password the account no longer has.
            current_hash = (
                Creator.objects.filter(pk=user.pk)
                .values_list("password", flat=True).first()
            )
            if current_hash != verified_hash:
                return _password_token_error(
                    "invalid_credentials", "Invalid credentials.",
                    status.HTTP_401_UNAUTHORIZED,
                )
            purge_unusable_tokens(user)
            if _live_token_count(user) >= knox_settings.TOKEN_LIMIT_PER_USER:
                return _password_token_error(
                    "token_limit_reached",
                    "This account has too many active sign-ins. Sign out "
                    "on another device, or wait for older sign-ins to "
                    "expire.",
                    status.HTTP_403_FORBIDDEN,
                )
            second_factor = None
            if factor is not None and factor.is_active:
                if not otp_token:
                    return _password_token_error(
                        "otp_required",
                        "Two-factor authentication code required.",
                        status.HTTP_401_UNAUTHORIZED,
                    )
                attempt = claim_totp_attempt(
                    "password-token", user.pk,
                    PASSWORD_TOKEN_MFA_ATTEMPT_TTL_SECONDS,
                )
                if attempt is None:
                    return _password_token_error(
                        "temporarily_unavailable",
                        "Sign-in is temporarily unavailable.",
                        status.HTTP_503_SERVICE_UNAVAILABLE,
                    )
                if attempt > PASSWORD_TOKEN_MFA_ATTEMPT_LIMIT:
                    return _password_token_error(
                        "otp_attempts_exhausted",
                        "Too many two-factor attempts. Wait a few minutes "
                        "and try again.",
                        status.HTTP_429_TOO_MANY_REQUESTS,
                        retry_after=PASSWORD_TOKEN_MFA_ATTEMPT_TTL_SECONDS,
                    )
                gate = check_user_totp(user, otp_token)
                if gate is not TotpGate.VERIFIED:
                    # Returned, not raised: AtomicMiddleware would otherwise
                    # roll back any state this attempt legitimately wrote.
                    #
                    # The last allowed guess, or the shared per-account
                    # budget already spent elsewhere, answers with the
                    # lockout code: the clients turn `invalid_otp` into
                    # "wrong code, try again", which here would be untrue
                    # for the next several minutes.
                    if (
                        gate is TotpGate.EXHAUSTED
                        or attempt == PASSWORD_TOKEN_MFA_ATTEMPT_LIMIT
                    ):
                        return _password_token_error(
                            "otp_attempts_exhausted",
                            "Too many two-factor attempts. Wait a few "
                            "minutes and try again.",
                            status.HTTP_429_TOO_MANY_REQUESTS,
                            retry_after=PASSWORD_TOKEN_MFA_ATTEMPT_TTL_SECONDS,
                        )
                    return _password_token_error(
                        "invalid_otp", INVALID_OTP_TOKEN_MESSAGE,
                        status.HTTP_400_BAD_REQUEST,
                    )
                second_factor = gate.second_factor

            try:
                account_deletion.login_gate(
                    user, methods=[AMR_PASSWORD],
                    second_factor=second_factor, credential="knox",
                )
            except account_deletion.DeletionPending as exc:
                clear_totp_attempt("password-token", user.pk)
                return account_deletion.deletion_pending_response(exc)

            # The epoch read with the row that proved the password: a
            # concurrent ownership event leaves this token stamped behind the
            # account, and it is refused the first time it is used.
            account_epoch = user.kt_account_epoch
            instance, token = issue_bearer_token(user, account_epoch)
            record_login(
                request, user,
                methods=[AMR_PASSWORD],
                second_factor=second_factor,
                token=instance,
                account_epoch=account_epoch,
            )
        clear_totp_attempt("password-token", user.pk)
        user_logged_in.send(sender=user.__class__, request=request, user=user)

        response = Response({
            "token": token,
            "expiry": instance.expiry.isoformat() if instance.expiry else None,
            "username": user.username,
        })
        response["Cache-Control"] = "no-store"
        return response
