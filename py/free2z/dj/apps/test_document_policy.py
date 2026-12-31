"""Django's own HTML pages run under a policy without inline scripts.

Every HTML page under ``/api/`` and ``/adminzzz/`` is served with
``script-src 'self'``: a script has to be a file of this site, and an inline
script, an ``on…=`` attribute or a ``javascript:`` link does nothing. An image
needs ``https:``. Styles may be inline.
"""

from html.parser import HTMLParser
from urllib.parse import urlsplit

import pytest
from django.contrib import admin
from django.contrib.staticfiles import finders
from django.templatetags.static import static
from django.urls import NoReverseMatch, reverse

# A script element of another type (JSON for a widget, say) is data.
SCRIPT_TYPES = {"", "module", "text/javascript", "application/javascript"}


class Document(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.scripts = []
        self.styles = []
        self.refused = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        values = {name: value or "" for name, value in attrs}
        for name, value in values.items():
            if name.startswith("on") or value.strip().lower().startswith("javascript:"):
                self.refused.append(f"<{tag} {name}={value!r}>")
        if tag == "script" and values.get("type", "").lower() in SCRIPT_TYPES:
            if values.get("src"):
                self.scripts.append(values["src"])
            else:
                self.refused.append("inline <script>")
        if tag == "img" and values.get("src", "").startswith("http:"):
            self.refused.append(f"image {values['src']}")
        if tag == "link" and values.get("rel") == "stylesheet":
            self.styles.append(values["href"])

    handle_startendtag = handle_starttag


def test_the_document_reader_reports_what_the_policy_refuses():
    page = Document(
        '<script>1</script><script src="/a.js"></script>'
        '<script type="application/json">{}</script>'
        '<a href=" JavaScript:x()" onclick="y()">z</a>'
        '<img src="/a.png"><img src="http://pictures.example/a.png">'
    )
    assert page.scripts == ["/a.js"]
    assert page.refused == [
        "inline <script>", "<a href=' JavaScript:x()'>", "<a onclick='y()'>",
        "image http://pictures.example/a.png"]


def _static_file(url):
    prefix = static("")
    return finders.find(url[len(prefix):]) if url.startswith(prefix) else None


@pytest.mark.django_db
def test_swagger_ui_loads_only_files_of_this_site(api_client):
    response = api_client.get("/api/schema/swagger-ui/?lang=en")
    assert response.status_code == 200
    page = Document(response.content.decode())
    assert page.refused == []
    *bundles, start = page.scripts
    assert len(bundles) == 2 and len(page.styles) == 1
    for url in [*bundles, *page.styles]:
        assert _static_file(url), url

    assert urlsplit(start)[:3] == ("", "", "/api/schema/swagger-ui/")
    script = api_client.get(start)
    assert script.status_code == 200
    assert script["Content-Type"].startswith("application/javascript")
    # It holds the reader's CSRF token: for this origin only, and never stored.
    assert script["Cross-Origin-Resource-Policy"] == "same-origin"
    assert script["Cache-Control"] == "private, no-store"
    assert 'url: "/api/schema/' in script.content.decode()


@pytest.mark.django_db
def test_redoc_loads_only_scripts_of_this_site(api_client):
    response = api_client.get("/api/schema/redoc/")
    assert response.status_code == 200
    page = Document(response.content.decode())
    assert page.refused == []
    assert len(page.scripts) == 1
    assert _static_file(page.scripts[0]), page.scripts


@pytest.mark.django_db
def test_no_admin_page_needs_an_inline_script(client, creator_factory):
    staff = creator_factory(is_staff=True, is_superuser=True)
    client.force_login(staff)
    urls = {reverse("admin:index"), reverse("admin:password_change")}
    urls.add(reverse("admin:g12f_creator_change", args=[staff.pk]))
    for model in admin.site._registry:
        name = f"admin:{model._meta.app_label}_{model._meta.model_name}"
        for page in ("changelist", "add"):
            try:
                urls.add(reverse(f"{name}_{page}"))
            except NoReverseMatch:
                continue

    rendered = 0
    problems = {}
    for url in sorted(urls):
        response = client.get(url)
        if response.status_code == 403:
            continue  # An admin that forbids adding rows has no such page.
        assert response.status_code == 200, (url, response.status_code)
        rendered += 1
        page = Document(response.content.decode())
        foreign = [src for src in page.scripts if urlsplit(src).netloc]
        if page.refused or foreign:
            problems[url] = page.refused + foreign
    assert problems == {}
    assert rendered > len(admin.site._registry)
