import os

from channels.routing import ProtocolTypeRouter, URLRouter
from django.conf import settings
from django.core.asgi import get_asgi_application

from channels.auth import AuthMiddlewareStack
from channels.security.websocket import OriginValidator

from dj.apps.events import routing as events_routing
from dj.apps.openai import routing as ai_routing


os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'dj.free2z.prod_settings')

# Which WebSocket handshakes reach a consumer.
#
# Every consumer below identifies the person by the session cookie, so a
# handshake follows the same rule as a cookie-authenticated write: its Origin
# must be one of this site's own browser origins. CSRF_TRUSTED_ORIGINS is
# already that list. prod_settings derives it from CANONICAL_ORIGIN as exact
# hosts, one site per deployment, and the development settings name local
# ports, so there is no second list to keep in step. ALLOWED_HOSTS is not
# usable here: it names whole domains.
#
# A handshake with no Origin, or with "null", is refused too, before the
# session is read. Browsers always send the header, and no client we ship
# outside the browser opens these sockets: the native apps sign in with a Knox
# token and use HTTPS requests. If one ever needs a socket, give it a route
# that authenticates by token instead of adding its origin to this list.
application = ProtocolTypeRouter({
    "http": get_asgi_application(),
    "websocket": OriginValidator(
        AuthMiddlewareStack(
            URLRouter(
                # `dj.apps.efm`'s ws/signaling/<group_id>/ route is intentionally
                # absent: the EFM/FROST experiment is OFFLINE. See the module
                # docstring in dj/apps/efm/__init__.py before re-adding it.
                ai_routing.websocket_urlpatterns +
                events_routing.websocket_urlpatterns
            )
        ),
        settings.CSRF_TRUSTED_ORIGINS,
    ),
})
