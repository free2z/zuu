"""Reading named fields from a request body."""
from rest_framework.exceptions import ParseError


def body_fields(request):
    """``request.data`` when it holds named fields; otherwise the answer is 400.

    A JSON body can also be a list, a string, a number, a boolean or null.
    """
    if not hasattr(request.data, 'get'):
        raise ParseError('The request body must be a JSON object.')
    return request.data
