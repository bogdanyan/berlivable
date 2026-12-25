"""The caller's IP address, shared by the rate limiter and the access log.

Behind a proxy the TCP peer is the proxy, so every visitor would share one rate limit. When
`CLIENT_IP_HEADER` names a header the proxy sets, the address is read from there. Unset, the header
is ignored: a client that reaches the server directly can put anything in it.

Proxies append to such headers, so only the entries at the **right** end were written by one we
trust; anything further left may come from the client. `CLIENT_IP_TRUSTED_HOPS` says how many
proxies append an entry, and the address is that many from the right.

A missing, short or invalid header falls back to the TCP peer: a shared limit, never an identity
the client chose.
"""

import ipaddress

from starlette.datastructures import Headers
from starlette.types import Scope

from app.core.config import get_settings


def client_address(scope: Scope) -> str | None:
    """The caller's IP, or `None` when neither the header nor the ASGI server provides one."""
    settings = get_settings()
    if settings.client_ip_header is not None:
        forwarded = _forwarded_address(
            Headers(scope=scope).getlist(settings.client_ip_header),
            settings.client_ip_trusted_hops,
        )
        if forwarded is not None:
            return forwarded
    client = scope.get("client")
    return client[0] if client else None


def _forwarded_address(values: list[str], hops: int) -> str | None:
    # A repeated header is one list, in order (RFC 9110, 5.3).
    entries = ",".join(values).split(",")
    if len(entries) < hops:
        return None
    try:
        address = ipaddress.ip_address(entries[-hops].strip())
    except ValueError:
        return None
    # One spelling per address, so one visitor has one bucket and one hash.
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return str(address)
