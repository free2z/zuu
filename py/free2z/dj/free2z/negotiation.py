"""Content negotiation for an API that renders JSON only."""

from rest_framework.exceptions import NotAcceptable
from rest_framework.negotiation import DefaultContentNegotiation


class FallbackContentNegotiation(DefaultContentNegotiation):
    """Use the view's first renderer when none matches ``Accept``.

    RFC 9110 section 12.5.1 lets a server disregard ``Accept`` rather than
    answer 406. Several views reached from a mail client or a browser redirect
    (confirm, unsubscribe, sign-in callbacks) return their own ``HttpResponse``
    and never use a renderer, yet DRF negotiates one before the handler runs. A
    client that sends ``Accept: text/html`` alone must still reach them.
    """

    def select_renderer(self, request, renderers, format_suffix=None):
        try:
            return super().select_renderer(request, renderers, format_suffix)
        except NotAcceptable:
            return renderers[0], renderers[0].media_type
