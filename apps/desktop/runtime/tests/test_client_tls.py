"""The runtime verifies the server's certificate with the OS trust store (private CAs work)."""

import ssl

from cos_runtime.client import system_ssl_context


def test_uses_os_trust_store_and_verifies():
    ctx = system_ssl_context()
    assert isinstance(ctx, ssl.SSLContext)
    assert type(ctx).__module__.startswith("truststore")
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
