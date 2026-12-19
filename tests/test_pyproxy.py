"""Tests for the pure-Python HTTPS proxy (cassetteagent.pyproxy).

The proxy records through the real CassetteAgentRecorder, so these
tests double as regression tests for the duck-typed flow contract
the recorder relies on. No external network: the "upstream" is a
local dummy HTTPS server with a self-signed cert the proxy is told
to trust via a custom context... except PyProxy verifies upstream
with the system trust store, so instead these tests exercise the
full chain against a local server only through `wrap` hooks:

- CA generation + host cert minting (offline).
- End-to-end CONNECT -> TLS termination -> upstream forward, with
  the upstream being a local HTTPS server whose CA is injected
  into PyProxy by monkeypatching _upstream_ctx in-process.
"""
from __future__ import annotations

import os
import ssl
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    import cryptography  # noqa: F401
    _HAS_CRYPTO = True
except Exception:
    _HAS_CRYPTO = False

if _HAS_CRYPTO:
    from cassetteagent.pyproxy import PyProxy, ensure_ca, host_cert
    from cassetteagent.proxy import CassetteAgentRecorder
    from cassetteagent import load_calls
else:
    PyProxy = ensure_ca = host_cert = CassetteAgentRecorder = load_calls = None  # type: ignore[assignment]

# The core (no-install) suite must stay green without the embedded
# extra, so every pyproxy test skips explicitly when the optional
# `cryptography` dependency is absent.
requires_cryptography = unittest.skipUnless(
    _HAS_CRYPTO, "requires the optional `embedded` extra (cryptography)")


if _HAS_CRYPTO:
    from cassetteagent.pyproxy import PyProxy, ensure_ca, host_cert
    from cassetteagent.proxy import CassetteAgentRecorder
    from cassetteagent import load_calls


def _free_port() -> int:
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class _UpstreamHandler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # noqa: D102
        pass

    def do_GET(self):  # noqa: N802
        body = b"hello from upstream"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@requires_cryptography
class CaAndCertTests(unittest.TestCase):
    def test_ensure_ca_creates_and_reuses(self):
        with tempfile.TemporaryDirectory() as d:
            p1, k1, c1 = ensure_ca(d)
            p2, k2, c2 = ensure_ca(d)
            self.assertEqual(p1, p2)
            self.assertEqual(c1.subject, c2.subject)

    def test_host_cert_chained_and_reused(self):
        with tempfile.TemporaryDirectory() as d:
            _, _, ca = ensure_ca(d)
            key_pem = open(os.path.join(d, "ca-key.pem"), "rb").read()
            cp, kp = host_cert("example.com", d, ca, key_pem)
            cp2, kp2 = host_cert("example.com", d, ca, key_pem)
            self.assertEqual((cp, kp), (cp2, kp2))
            with open(cp) as fh:
                chain = fh.read()
            # leaf + CA chain in one file
            self.assertEqual(chain.count("BEGIN CERTIFICATE"), 2)


@requires_cryptography
class PyProxyEndToEndTests(unittest.TestCase):
    def test_records_https_exchange_into_wal(self):
        with tempfile.TemporaryDirectory() as d:
            conf = os.path.join(d, "conf")
            wal = os.path.join(d, "run.wal")
            # Upstream dummy HTTPS server with its own CA.
            up_conf = os.path.join(d, "upconf")
            _, up_key_path, up_ca = ensure_ca(up_conf)
            up_key_pem = open(up_key_path, "rb").read()
            up_cert, up_key = host_cert("127.0.0.1", up_conf, up_ca, up_key_pem)
            up_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            up_ctx.load_cert_chain(up_cert, up_key)
            up = ThreadingHTTPServer(("127.0.0.1", 0), _UpstreamHandler)
            up.socket = up_ctx.wrap_socket(up.socket, server_side=True)
            up_port = up.server_address[1]
            t = threading.Thread(target=up.serve_forever, daemon=True)
            t.start()

            proxy_port = _free_port()
            recorder = CassetteAgentRecorder(wal_path=wal, allowed_hosts=["127.0.0.1"])
            proxy = PyProxy(recorder, conf, port=proxy_port)

            # Trust the dummy upstream CA inside the proxy (test-only).
            orig_ctx = proxy._upstream_ctx
            def _ctx():
                c = ssl.create_default_context(cafile=os.path.join(up_conf, "ca.pem"))
                return c
            proxy._upstream_ctx = _ctx  # type: ignore[method-assign]

            proxy.start()
            try:
                import urllib.request
                ca_pem = os.path.join(conf, "ca.pem")
                ctx = ssl.create_default_context(cafile=ca_pem)
                opener = urllib.request.build_opener(
                    urllib.request.ProxyHandler({
                        "http": f"http://127.0.0.1:{proxy_port}",
                        "https": f"http://127.0.0.1:{proxy_port}",
                    }),
                    urllib.request.HTTPSHandler(context=ctx),
                )
                with opener.open(f"https://127.0.0.1:{up_port}/hello", timeout=15) as r:
                    self.assertEqual(r.status, 200)
                    self.assertEqual(r.read(), b"hello from upstream")
            finally:
                proxy.stop()
                up.shutdown()
                # Close the WAL writer before deleting the temp dir:
                # Windows cannot unlink an open file (WinError 32).
                try:
                    recorder.done()
                except Exception:
                    pass

            calls = load_calls(wal)
            self.assertEqual(len(calls), 1)
            c = calls[0]
            self.assertEqual(c.request.request.method, "GET")
            self.assertIn("/hello", c.request.request.url)
            self.assertIsNotNone(c.response)
            self.assertEqual(c.response.response.status, 200)


if __name__ == "__main__":
    unittest.main()
