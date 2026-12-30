"""What a deployed API serves: JSON to every caller, on the site's own hosts."""

import runpy
from datetime import timedelta

import pytest
from django.conf import settings
from django.http.request import validate_host
from django.utils import timezone
from django.utils.module_loading import import_string
from rest_framework.renderers import BrowsableAPIRenderer
from rest_framework.settings import api_settings
from rest_framework.views import APIView

from dj.apps.emails.models import Email

BROWSER = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"


@pytest.fixture
def deployed(monkeypatch):
    """The real deployment settings module, evaluated without connecting."""
    monkeypatch.setenv("DBPASS", "unused-test-value")
    monkeypatch.delenv("DB_POOLER_NAMESPACES", raising=False)
    monkeypatch.delenv("DB_POOLER_BYPASS", raising=False)
    monkeypatch.delenv("LOCALDEV", raising=False)
    return runpy.run_module("dj.free2z.prod_settings")


@pytest.fixture
def deployed_views(deployed, monkeypatch):
    """Class-based views negotiate the way they do in a deployed process.

    DRF binds both defaults onto ``APIView`` at import, so a view that names
    neither inherits whatever is set there.
    """
    rest = deployed["REST_FRAMEWORK"]
    monkeypatch.setattr(APIView, "renderer_classes", [
        import_string(path) for path in rest["DEFAULT_RENDERER_CLASSES"]])
    monkeypatch.setattr(
        APIView, "content_negotiation_class",
        import_string(rest["DEFAULT_CONTENT_NEGOTIATION_CLASS"]))


def test_production_renders_json_only_and_keeps_every_other_default(deployed):
    rest = deployed["REST_FRAMEWORK"]
    assert rest["DEFAULT_RENDERER_CLASSES"] == [
        "rest_framework.renderers.JSONRenderer"]
    changed = {"DEFAULT_RENDERER_CLASSES", "DEFAULT_CONTENT_NEGOTIATION_CLASS"}
    assert {k: v for k, v in rest.items() if k not in changed} == {
        k: v for k, v in settings.REST_FRAMEWORK.items() if k not in changed}
    # Local development keeps the browsable API.
    assert BrowsableAPIRenderer in api_settings.DEFAULT_RENDERER_CLASSES


@pytest.mark.parametrize("host, allowed", [
    ("free2z.cash", True),
    ("stage.free2z.cash", True),
    ("www.free2z.com", True),
    ("free2give.xyz", True),
    ("localhost", True),
    ("127.0.0.1", True),
    ("10.0.0.1.bc.googleusercontent.com", False),
    ("example.com", False),
])
def test_production_answers_only_the_sites_own_hosts(deployed, host, allowed):
    assert validate_host(host, deployed["ALLOWED_HOSTS"]) is allowed


@pytest.mark.django_db
@pytest.mark.parametrize("accept", [BROWSER, "text/html", "application/json", "*/*"])
def test_an_api_read_is_json_whatever_the_client_accepts(
    accept, api_client, deployed_views,
):
    response = api_client.get("/api/creator/", HTTP_ACCEPT=accept)
    assert response.status_code == 200, response.content
    assert response["Content-Type"] == "application/json"
    assert "results" in response.json()


@pytest.mark.django_db
def test_the_html_renderer_cannot_be_asked_for_by_name(api_client, deployed_views):
    response = api_client.get("/api/creator/?format=api", HTTP_ACCEPT=BROWSER)
    assert response.status_code == 404
    assert response["Content-Type"] == "application/json"


@pytest.mark.django_db
@pytest.mark.parametrize("path, content_type", [
    ("/api/schema/", "application/vnd.oai.openapi"),
    ("/api/schema/swagger-ui/", "text/html"),
    ("/api/schema/redoc/", "text/html"),
])
def test_the_schema_pages_still_render(path, content_type, api_client, deployed_views):
    response = api_client.get(path, HTTP_ACCEPT=BROWSER)
    assert response.status_code == 200, response.content[:200]
    assert response["Content-Type"].startswith(content_type)


@pytest.mark.django_db
@pytest.mark.parametrize("accept", [BROWSER, "text/html"])
def test_an_emailed_link_still_opens_its_page(
    accept, api_client, creator_factory, deployed_views,
):
    """The view returns its own HTML; negotiation must not refuse the client."""
    Email.objects.create(
        user=creator_factory(), email="owner@example.com", token="link-token",
        expires_at=timezone.now() + timedelta(hours=1),
    )
    response = api_client.get(
        "/api/emails/confirm?token=link-token", HTTP_ACCEPT=accept)
    assert response.status_code == 200, response.content
    assert response["Content-Type"].startswith("text/html")
