"""Public origins and explicit social sign-in destinations for Free2Z."""

_SITE_DOMAINS = ("free2z.cash", "free2z.com", "free2give.xyz")
_WEB_CALLBACK = "/oauth/reauth-callback"


def public_origins(canonical_origin):
    """Select the aliases of one public site. Unknown sites trust no aliases."""
    for prefix in ("", "stage.", "test.", "new."):
        aliases = [f"https://{prefix}{domain}" for domain in _SITE_DOMAINS]
        if canonical_origin in aliases:
            return aliases
    return []


def deployed_callbacks(canonical_origin, configured):
    """Use the site's registered callback and explicitly enabled aliases."""
    aliases = public_origins(canonical_origin)
    return [
        origin + _WEB_CALLBACK
        for origin in aliases
        if origin == canonical_origin or origin + _WEB_CALLBACK in configured
    ]


def development_callbacks():
    """Local browser development and the desktop app's Vite preview."""
    return [
        f"http://{host}:{port}{path}"
        for host in ("localhost", "127.0.0.1")
        for port in (3000, 8000, 1423)
        for path in (_WEB_CALLBACK, "/auth/callback")
    ]
