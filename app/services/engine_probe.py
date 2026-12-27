"""Connection options for read-only inference engine discovery."""
import os

import httpx


def options(base: str, seconds: float):
    """Windows can take two seconds to refuse an unopened loopback port.

    Shorten only TCP connect on local HTTP. Leave the full response window
    for busy engines and keep remote, proxy and TLS timing unchanged.
    """
    if os.name == "nt":
        url = httpx.URL(base)
        if url.scheme == "http" and url.host in ("127.0.0.1", "::1", "localhost"):
            # localhost may need both IPv6 and IPv4 connection attempts.
            limit = 0.8 if url.host == "localhost" else 0.3
            return {"timeout": httpx.Timeout(seconds, connect=min(limit, seconds)), "trust_env": False}
    return {"timeout": seconds}
