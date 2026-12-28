"""The caller's address, for every limit that counts by it."""

import ipaddress

from django.core.exceptions import PermissionDenied


def client_address(request) -> str:
    """The address the server directly in front of the app saw.

    That server writes the last entry of ``X-Forwarded-For``. Whatever stands
    before it came with the request, so it is the caller's own claim. A
    deployed app's proxy sends exactly one entry, the visitor's address; the
    last one is right there and behind any other single proxy that appends.
    Without the header it is the connecting peer.
    """
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    address = forwarded.rsplit(",", 1)[-1].strip() or request.META.get(
        "REMOTE_ADDR", ""
    )
    try:
        return str(ipaddress.ip_address(address))
    except ValueError:
        msg = "The caller's address is not known."
        raise PermissionDenied(msg) from None
