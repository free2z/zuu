"""A name an account renames away from stays reserved for that account."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.db import connections
from django.forms.models import model_to_dict
from django.urls import reverse
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from dj.apps.g12f import account_deletion
from dj.apps.g12f.models import Creator, UsernameHold, zPage
from dj.apps.g12f.serializers import zPageUpdateSerializer
from dj.apps.g12f.tasks import release_deleted_usernames_task
from dj.apps.g12f.usernames import username_status, username_unavailable

pytestmark = pytest.mark.django_db
TAKEN = "A user with that username already exists!"


def rename(user, name, client=None):
    if client is None:
        client = APIClient()
        client.force_login(user)
    return client.patch("/api/auth/user/", {"username": name}, format="json")


def renamed(user, name):
    response = rename(user, name)
    assert response.status_code == 200, response.content
    user.refresh_from_db()
    assert user.username == name
    return user


@pytest.fixture
def alice(creator_factory):
    """Has just renamed from ``alice`` to ``alicia``."""
    return renamed(creator_factory(username="alice"), "alicia")


@pytest.fixture
def other(creator_factory):
    return creator_factory(username="somebody")


def test_a_rename_holds_the_old_name_for_the_configured_period(alice, settings):
    hold = UsernameHold.objects.get()
    assert (hold.creator_id, hold.username) == (alice.pk, "alice")
    assert settings.USERNAME_HOLD_DAYS == 90
    assert hold.held_until - hold.released_at == timedelta(days=90)


FULL_WIDTH_ALICE = "\uff41\uff4c\uff49\uff43\uff45"


@pytest.mark.parametrize("name", ["alice", "Alice", "ALICE", FULL_WIDTH_ALICE])
def test_nobody_else_can_rename_to_a_held_name(alice, other, name):
    refused = rename(other, name)
    assert refused.status_code == 400, refused.content
    assert refused.json() == {"username": [TAKEN]}
    other.refresh_from_db()
    assert other.username == "somebody"


def test_a_rename_uses_the_normalized_name_of_registration(alice, other, creator_factory):
    creator_factory(username="inuse")
    full_width = str.maketrans({chr(c): chr(c + 0xFEE0) for c in range(0x21, 0x7F)})
    assert rename(other, "inuse".translate(full_width)).json() == {"username": [TAKEN]}
    # A free one is stored as registration would store it, and is one name.
    assert rename(other, "brandnew".translate(full_width)).status_code == 200
    other.refresh_from_db()
    assert other.username == "brandnew"
    # Its own held name is recognized in that form too.
    assert rename(alice, FULL_WIDTH_ALICE).status_code == 200
    alice.refresh_from_db()
    assert alice.username == "alice"


@pytest.mark.parametrize("name", ["not a name", "a\u2100b", "Converse", "x" * 151])
def test_a_rename_refuses_what_registration_refuses(other, name):
    assert username_status(name)[1] == "invalid"
    refused = rename(other, name)
    assert refused.status_code == 400, refused.content
    assert list(refused.json()) == ["username"]
    other.refresh_from_db()
    assert other.username == "somebody"


def test_an_account_stored_in_another_form_keeps_working(alice, other):
    """Names saved before a rename was normalized stay as they are."""
    from dj.apps.g12f.admin import CreatorAdminForm

    Creator.objects.filter(pk=other.pk).update(username=FULL_WIDTH_ALICE)
    other.refresh_from_db()
    client = APIClient()
    client.force_login(other)
    saved = client.patch("/api/auth/user/", {
        "username": FULL_WIDTH_ALICE, "full_name": "Kept"}, format="json")
    assert saved.status_code == 200, saved.content
    # Staff can edit it too, also while the plain form is in use.
    renamed(alice, "alice")
    form = CreatorAdminForm({"username": FULL_WIDTH_ALICE}, instance=other)
    assert "username" not in form.errors
    assert form.instance.username == FULL_WIDTH_ALICE
    other.refresh_from_db()
    renamed(alice, "alicia")

    # Leaving that name touches no hold of the plain one.
    renamed(other, "somebody_else")
    assert UsernameHold.objects.get(username="alice").creator_id == alice.pk
    assert username_unavailable("alice", account_id=other.pk)


def test_every_check_judges_the_normalized_name(alice, other):
    from dj.apps.g12f.admin import CreatorAdminForm
    from dj.apps.twitter.views import available_username

    assert username_unavailable(FULL_WIDTH_ALICE)
    assert username_status(FULL_WIDTH_ALICE) == ("alice", "taken")
    assert available_username(FULL_WIDTH_ALICE) == "alice1"
    form = CreatorAdminForm(
        {"username": FULL_WIDTH_ALICE}, instance=Creator.objects.get(pk=other.pk))
    assert "held for the account" in str(form.errors["username"])


def test_nobody_can_register_a_held_name(alice, api_client, settings):
    settings.DEBUG = True  # the development CAPTCHA value
    refused = api_client.post("/api/start/", {
        "username": "Alice", "password": "a-long-fixture-password",
        "captcha_result": "test",
    }, format="json")
    assert refused.status_code == 400, refused.content
    assert refused.json() == {"username": [TAKEN]}
    assert not Creator.objects.filter(username__iexact="alice").exists()


def test_the_availability_check_and_wallet_sign_up_report_it_taken(alice, api_client):
    assert username_status("alice") == ("alice", "taken")
    answer = api_client.get(reverse("zcash_username_available"), {"username": "alice"})
    assert answer.json() == {"username": "alice", "status": "taken"}


def test_provider_sign_up_never_uses_a_held_name(alice):
    from dj.apps.social.views import handle_clashes_existing_account, username_for_identity
    from dj.apps.twitter.views import available_username

    assert handle_clashes_existing_account("alice")
    assert handle_clashes_existing_account("Alice@example.com")
    assert username_for_identity("google", "1", "alice") == "alice1"
    assert available_username("alice") == "alice1"


def test_a_generated_wallet_name_skips_a_held_one(alice, mocker):
    from dj.apps.zauth import views

    names = iter(["alice", "x", 1, "amber", "otter", 2])
    mocker.patch.object(views.secrets, "choice", side_effect=lambda _: next(names))
    mocker.patch.object(views.secrets, "randbelow", side_effect=lambda _: next(names))
    UsernameHold.objects.update(username="alice-x-000001")
    assert views.username_for_address("ignored") == "amber-otter-000002"


def test_a_messaging_handle_for_a_held_name_goes_to_its_holder_only(creator_factory, other):
    from dj.apps.handles import claims
    from dj.apps.handles.models import MessagingHandle

    holder = renamed(creator_factory(username="handle_one"), "handle_two")
    MessagingHandle.objects.all().delete()
    with pytest.raises(claims.ClaimRefused) as refused:
        claims.claim(other, "handle_one")
    assert refused.value.code == claims.CLAIM_TAKEN
    assert claims.claim(holder, "handle_one") == "handle_one"


def test_a_page_address_may_use_a_held_name_only_for_its_holder(alice, other):
    def address(user, value, **extra):
        return zPageUpdateSerializer(
            context={"request": SimpleNamespace(user=user)}, **extra,
        ).validate_vanity(value)

    with pytest.raises(ValidationError, match="Vanity can not be username"):
        address(other, "alice")
    assert address(other, "alice-on-gardening") == "alice-on-gardening"
    assert address(alice, "alice") == "alice"
    # The owner of the page decides, not who is asking.
    page = zPage(creator=other, vanity="")
    with pytest.raises(ValidationError, match="Vanity can not be username"):
        address(alice, "alice", instance=page)
    # A name in use shadows the page, even the owner's own.
    with pytest.raises(ValidationError, match="Vanity can not be username"):
        address(alice, "alicia")


def test_a_held_name_has_no_profile_page_and_no_redirect(alice, api_client):
    for path in ("/api/creator/alice/", "/api/get-type/alice"):
        answer = api_client.get(path)
        assert answer.status_code == 404, (path, answer.content)
        assert "alicia" not in answer.content.decode()
    assert api_client.get("/api/creator/alicia/").status_code == 200


def test_the_owner_takes_the_name_back_and_the_other_one_is_held(alice, other):
    renamed(alice, "alice")
    assert list(UsernameHold.objects.values_list("creator_id", "username")) == [
        (alice.pk, "alicia")]
    assert rename(other, "alice").status_code == 400
    assert rename(other, "alicia").status_code == 400


def test_a_change_of_case_or_of_another_field_holds_nothing(creator_factory):
    user = renamed(creator_factory(username="casey"), "Casey")
    client = APIClient()
    client.force_login(user)
    saved = client.patch("/api/auth/user/", {
        "username": "Casey", "full_name": "Casey Jones"}, format="json")
    assert saved.status_code == 200, saved.content
    assert not UsernameHold.objects.exists()


def test_the_name_is_free_when_the_hold_ends(alice, other):
    UsernameHold.objects.update(held_until=timezone.now())
    renamed(other, "alice")
    assert username_unavailable("alice", account_id=alice.pk)


def test_the_hourly_task_deletes_only_ended_holds(alice, other):
    renamed(other, "somebody_new")
    UsernameHold.objects.filter(creator=alice).update(held_until=timezone.now())
    assert release_deleted_usernames_task() == 0
    assert list(UsernameHold.objects.values_list("username", flat=True)) == ["somebody"]


def test_no_hold_is_recorded_when_the_period_is_zero(creator_factory, other, settings):
    settings.USERNAME_HOLD_DAYS = 0
    renamed(creator_factory(username="brief"), "briefer")
    assert not UsernameHold.objects.exists()
    renamed(other, "brief")


def test_an_account_at_the_limit_goes_back_or_waits(creator_factory, settings):
    settings.USERNAME_HOLD_MAX_PER_ACCOUNT = 2
    user = creator_factory(username="first")
    renamed(user, "second")
    renamed(user, "third")

    refused = rename(user, "fourth")
    assert refused.status_code == 400, refused.content
    assert "still reserved for you" in refused.json()["username"][0]
    user.refresh_from_db()
    assert user.username == "third"
    assert set(UsernameHold.objects.values_list("username", flat=True)) == {"first", "second"}

    renamed(user, "first")
    assert set(UsernameHold.objects.values_list("username", flat=True)) == {"second", "third"}


def test_the_old_name_is_the_one_in_the_database_not_the_one_loaded(creator_factory):
    """A rename that lands after authentication read the account."""
    from dj.apps.g12f.serializers.creator import CreatorProfileUpdateSerializer

    user = creator_factory(username="loaded")
    Creator.objects.filter(pk=user.pk).update(username="current")
    serializer = CreatorProfileUpdateSerializer(
        user, context={"request": SimpleNamespace(user=user)})
    serializer.update(user, {"username": "newest"})
    assert UsernameHold.objects.get().username == "current"


def test_a_staff_rename_holds_the_name_and_a_held_name_is_refused(
    alice, other, admin_client,
):
    from dj.apps.g12f.admin import CreatorAdminForm

    form = CreatorAdminForm(instance=other)
    data = {k: "" if v is None else v for k, v in model_to_dict(other).items()}
    data.update({"username": "alice", "_loaded_row_fingerprint": form.initial["_loaded_row_fingerprint"]})
    refused = CreatorAdminForm(data, instance=Creator.objects.get(pk=other.pk))
    assert "held for the account that gave it up" in str(refused.errors["username"])

    url = reverse("admin:g12f_creator_change", args=[other.pk])
    page = admin_client.get(url)
    fields = {
        name: value for name, value in page.context["adminform"].form.initial.items()
        if value is not None and not isinstance(value, (list, bool))
    }
    fields.update({"username": "renamed_by_staff", "is_active": "on", "password_set": "on"})
    joined = other.date_joined
    fields.update({"date_joined_0": joined.strftime("%Y-%m-%d"), "date_joined_1": joined.strftime("%H:%M:%S")})
    for inline in page.context["inline_admin_formsets"]:
        fields.update({
            f"{inline.formset.prefix}-{key}": 0
            for key in ("TOTAL_FORMS", "INITIAL_FORMS")
        })
    saved = admin_client.post(url, fields)
    assert saved.status_code == 302, saved.context["adminform"].form.errors
    assert UsernameHold.objects.get(creator=other).username == "somebody"


def test_staff_free_a_name_by_deleting_its_hold(alice, other, admin_client):
    hold = UsernameHold.objects.get()
    listed = admin_client.get(reverse("admin:g12f_usernamehold_changelist"))
    assert "alice" in listed.content.decode()
    deleted = admin_client.post(
        reverse("admin:g12f_usernamehold_delete", args=[hold.pk]), {"post": "yes"})
    assert deleted.status_code == 302
    renamed(other, "alice")


def test_deleting_the_account_shortens_its_holds(alice):
    from dj.apps.g12f.account_deletion import USERNAME_RESERVATION

    account_deletion.delete_account(
        alice, confirm_username="alicia", auth_epoch=alice.kt_account_epoch)
    alice.refresh_from_db()
    assert UsernameHold.objects.get().held_until == alice.deleted_at + USERNAME_RESERVATION


def test_an_account_may_keep_saving_a_name_another_account_holds(alice, other):
    """Saving a profile never depends on a hold recorded for somebody else."""
    Creator.objects.filter(pk=other.pk).update(username="alice")
    client = APIClient()
    client.force_login(Creator.objects.get(pk=other.pk))
    saved = client.patch("/api/auth/user/", {
        "username": "alice", "full_name": "Kept"}, format="json")
    assert saved.status_code == 200, saved.content
    # ...and the holder is told it is taken, as for any name in use.
    assert rename(alice, "alice").status_code == 400


@pytest.mark.django_db(transaction=True)
def test_a_name_being_given_up_is_never_free_in_between(creator_factory):
    """Many renames to one name while its owner gives it up: none succeeds."""
    owner = creator_factory(username="wanted")
    rivals = [creator_factory(username=f"rival{i}") for i in range(4)]

    def attempt(job):
        user, name = job
        try:
            return rename(user, name).status_code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(5) as pool:
        results = list(pool.map(
            attempt, [(owner, "moved_on"), *((rival, "wanted") for rival in rivals)]))
    assert results == [200, 400, 400, 400, 400]
    assert not Creator.objects.filter(username__iexact="wanted").exists()
    assert UsernameHold.objects.get().creator_id == owner.pk
