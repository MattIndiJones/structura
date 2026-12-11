"""Requests that reached this PC through a publication proxy.

Structura can be published on the internet through a Cloudflare tunnel: the
connector (cloudflared) runs on this PC and opens its connections from
127.0.0.1. Without a further check, a page published on the internet looks to
the application exactly like the browser of this PC, and every access reserved
to the local workstation (Admin without a password, developer tickets,
delegated simulation) would be open to whoever passed Cloudflare Access.

Cloudflare's edge and its connector add forwarding headers to each request
they relay; a browser on this PC never sends them, and nothing in Structura's
own launchers, tests or comparison proxies does either. A request carrying any
of them is treated as remote, whatever its socket address.
"""
from __future__ import annotations

from fastapi import Request

PROXY_HEADERS = ("cf-connecting-ip", "cf-ray", "cf-access-jwt-assertion", "x-forwarded-for", "forwarded",
                 "x-real-ip")
LOOPBACK = frozenset({"127.0.0.1", "::1"})


def proxied(request: Request | None) -> bool:
    return request is not None and any(name in request.headers for name in PROXY_HEADERS)


def from_local_workstation(request: Request | None, *, allow_testclient: bool = False) -> bool:
    """The caller is this PC itself, not a page relayed by a proxy."""
    if request is None or not request.client or proxied(request):
        return False
    return request.client.host in LOOPBACK or (allow_testclient and request.client.host == "testclient")
