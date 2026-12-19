"""Pure-Python HTTPS MITM proxy for environments without mitmproxy.

Used by the Android app (Chaquopy has no mitmproxy package) and usable
anywhere plain sockets suffice. The proxy terminates TLS from clients
with freshly minted per-host certificates signed by its own CA,
forwards plain HTTP(S) upstream over verified TLS, and feeds every
exchange to :class:`cassetteagent.proxy.CassetteAgentRecorder` using
duck-typed flows shaped exactly like mitmproxy flows — so recorded
WALs are byte-compatible with the mitmproxy path.

Scope (Phase 0/1, deliberately small): HTTP/1.1 `CONNECT` tunnels +
one request per inner TLS connection. Streaming/chunked handling
reuses the recorder's own hooks. No UDP/QUIC handling.

Verified end-to-end (tests/test_pyproxy.py): a real HTTPS exchange
through PyProxy is recorded into a schema-v1 WAL by the recorder.
"""
from __future__ import annotations

import datetime
import http.client
import os
import socket
import ssl
import threading
import time
from urllib.parse import urlparse

try:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
except Exception as _exc:  # pragma: no cover - exercised only without the extra
    x509 = None  # type: ignore[assignment]
    hashes = serialization = rsa = NameOID = None  # type: ignore[assignment]
    _CRYPTOGRAPHY_IMPORT_ERROR = _exc
else:
    _CRYPTOGRAPHY_IMPORT_ERROR = None

from .proxy import CassetteAgentRecorder

__all__ = ["PyProxy", "ensure_ca", "host_cert"]


def _parse_ip(host: str):
    import ipaddress
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


# --------------------------------------------------------------------------- #
# certificates
# --------------------------------------------------------------------------- #

def _require_cryptography():
    if _CRYPTOGRAPHY_IMPORT_ERROR is not None:
        raise ImportError(
            "cassetteagent.pyproxy needs the `cryptography` package "
            "(install the `embedded` extra: pip install 'cassetteagent[embedded]')"
        ) from _CRYPTOGRAPHY_IMPORT_ERROR


def _key():
    _require_cryptography()
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _priv_pem(key) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    )


def ensure_ca(confdir: str) -> tuple[str, str, object]:
    """Create (or load) the proxy CA under confdir. Returns (cert_pem_path, key_pem_path, cert)."""
    os.makedirs(confdir, exist_ok=True)
    ca_path = os.path.join(confdir, "ca.pem")
    key_path = os.path.join(confdir, "ca-key.pem")
    if os.path.exists(ca_path) and os.path.exists(key_path):
        cert = x509.load_pem_x509_certificate(open(ca_path, "rb").read())
        return ca_path, key_path, cert
    key = _key()
    name = _name("TraceForge Proxy CA")
    now = datetime.datetime.now(datetime.timezone.utc)
    ski = x509.SubjectKeyIdentifier.from_public_key(key.public_key())
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(ski, critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier(
                key_identifier=ski.digest,
                authority_cert_issuer=None,
                authority_cert_serial_number=None,
            ),
            critical=False,
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )
    open(ca_path, "wb").write(cert.public_bytes(serialization.Encoding.PEM))
    open(key_path, "wb").write(_priv_pem(key))
    return ca_path, key_path, cert


def host_cert(host: str, confdir: str, ca_cert, ca_key_pem: bytes) -> tuple[str, str]:
    """Mint (or reuse) a leaf cert for host, chained with the CA cert."""
    cp = os.path.join(confdir, f"{host}.pem")
    kp = os.path.join(confdir, f"{host}.key.pem")
    if os.path.exists(cp) and os.path.exists(kp):
        return cp, kp
    ca_key = serialization.load_pem_private_key(ca_key_pem, password=None)
    key = _key()
    now = datetime.datetime.now(datetime.timezone.utc)
    ski = x509.SubjectKeyIdentifier.from_public_key(key.public_key())
    cert = (
        x509.CertificateBuilder()
        .subject_name(_name(host))
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=825))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName(host), x509.IPAddress(_parse_ip(host))]
                if _parse_ip(host) is not None else [x509.DNSName(host)]
            ),
            critical=False,
        )
        .add_extension(ski, critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier(
                key_identifier=x509.SubjectKeyIdentifier.from_public_key(
                    ca_cert.public_key()).digest,
                authority_cert_issuer=None,
                authority_cert_serial_number=None,
            ),
            critical=False,
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    chain = cert.public_bytes(serialization.Encoding.PEM) + ca_cert.public_bytes(
        serialization.Encoding.PEM)
    open(cp, "wb").write(chain)
    open(kp, "wb").write(_priv_pem(key))
    return cp, kp


# --------------------------------------------------------------------------- #
# duck-typed flows (mitmproxy-shaped, minimal)
# --------------------------------------------------------------------------- #

class _Headers:
    def __init__(self, items):
        self._items = list(items)

    def items(self):
        return self._items

    def get(self, k, d=None):
        for kk, vv in self._items:
            if kk.lower() == k.lower():
                return vv
        return d


class _Msg:
    def __init__(self, method=None, url=None, headers=None, content=b"",
                 status=None, http_version="HTTP/1.1"):
        self.method = method
        self.url = url
        self.headers = _Headers(headers or [])
        self.content = content
        self.status_code = status
        self.http_version = http_version
        self.pretty_url = url
        self.reason = ""


class _Flow:
    def __init__(self, req):
        self.request = req
        self.response = None
        self.error = None
        self.id = f"pyproxy-{int(time.time() * 1000)}"
        self.client_conn = type("C", (), {"peername": ("127.0.0.1", 0)})()


# --------------------------------------------------------------------------- #
# the proxy itself
# --------------------------------------------------------------------------- #

class PyProxy:
    """One-shot-per-connection HTTPS CONNECT proxy recording via the recorder."""

    def __init__(self, recorder: CassetteAgentRecorder, confdir: str,
                 host: str = "127.0.0.1", port: int = 18081):
        self.recorder = recorder
        self.confdir = confdir
        self.host, self.port = host, port
        self.ca_path, self.ca_key_path, self.ca_cert = ensure_ca(confdir)
        self._ca_key_pem = open(self.ca_key_path, "rb").read()
        self._srv: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    # -- lifecycle ------------------------------------------------------- #
    def start(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((self.host, self.port))
        srv.listen(50)
        srv.settimeout(0.5)
        self._srv = srv
        self._stop.clear()
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
        if self._srv:
            try:
                self._srv.close()
            except OSError:
                pass

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.stop()

    # -- internals ------------------------------------------------------- #
    def _accept_loop(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle_client, args=(conn,), daemon=True).start()

    def _upstream_ctx(self) -> ssl.SSLContext:
        return ssl.create_default_context()

    def _handle_client(self, raw: socket.socket):
        try:
            raw.settimeout(15)
            data = raw.recv(65536)
            if not data:
                raw.close()
                return
            first = data.split(b"\r\n", 1)[0].decode("iso-8859-1", "ignore")
            parts = first.split()
            if len(parts) >= 2 and parts[0].upper() == "CONNECT":
                hostport = parts[1]
                host = hostport.split(":")[0]
                try:
                    port = int(hostport.rsplit(":", 1)[1])
                except Exception:
                    port = 443
                cp, kp = host_cert(host, self.confdir, self.ca_cert, self._ca_key_pem)
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                ctx.load_cert_chain(cp, kp)
                raw.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                tls = ctx.wrap_socket(raw, server_side=True)
                self._serve_http(tls, host, connect_port=port)
            else:
                # Plain-HTTP proxy request: serve it directly (no TLS wrap).
                self._serve_http(raw, None, initial=data)
        except Exception:
            try:
                raw.close()
            except Exception:
                pass

    def _serve_http(self, sock: socket.socket, host: str | None, initial: bytes = b"",
                    connect_port: int | None = None):
        sock.settimeout(20)
        buf = initial
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(65536)
            if not chunk:
                return
            buf += chunk
        head, _, rest = buf.partition(b"\r\n\r\n")
        lines = head.decode("iso-8859-1").split("\r\n")
        if not lines or " " not in lines[0]:
            return
        method = lines[0].split()[0].upper()
        path = lines[0].split()[1]
        hdrs = []
        for ln in lines[1:]:
            if ": " in ln:
                k, v = ln.split(": ", 1)
                hdrs.append((k.strip(), v.strip()))
        hdict = {k.lower(): v for k, v in hdrs}
        clen = int(hdict.get("content-length") or 0)
        body = rest
        while len(body) < clen:
            chunk = sock.recv(65536)
            if not chunk:
                break
            body += chunk
        body = body[:clen]

        if path.startswith("http://") or path.startswith("https://"):
            url = path
        elif host:
            url = f"https://{host}{path}"
            if connect_port and connect_port != 443:
                u0 = urlparse(url)
                url = u0._replace(netloc=f"{u0.hostname}:{connect_port}").geturl()
        else:
            url = f"http://{hdict.get('host', 'localhost')}{path}"

        req = _Msg(method=method, url=url, headers=hdrs, content=body)
        flow = _Flow(req)
        try:
            self.recorder.request(flow)
        except Exception:
            pass

        u = urlparse(url)
        is_https = u.scheme == "https"
        conn = (
            http.client.HTTPSConnection(u.hostname, u.port or 443,
                                        context=self._upstream_ctx(), timeout=20)
            if is_https else
            http.client.HTTPConnection(u.hostname, u.port or 80, timeout=20)
        )
        fwd_path = u.path or "/"
        if u.query:
            fwd_path += "?" + u.query
        fwd = {k: v for k, v in hdrs
               if k.lower() not in ("host", "connection", "proxy-connection")}
        try:
            conn.request(method, fwd_path, body=body or None, headers=fwd)
            resp = conn.getresponse()
            rdata = resp.read()
            status, reason = resp.status, resp.reason
            resp_headers = resp.getheaders()
        except Exception as exc:  # upstream failure: record as error flow
            flow.error = type("E", (), {"__str__": lambda s: str(exc)})()
            try:
                self.recorder.error(flow)
            except Exception:
                pass
            try:
                sock.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            return
        finally:
            try:
                conn.close()
            except Exception:
                pass

        flow.response = _Msg(url=url, headers=resp_headers, content=rdata, status=status)
        flow.response.status_code = status
        flow.response.reason = reason
        try:
            self.recorder.response(flow)
        except Exception:
            pass

        out_hdrs = [(k, v) for k, v in resp_headers
                    if k.lower() not in ("transfer-encoding", "connection", "content-length")]
        out = f"HTTP/1.1 {status} {reason}\r\n".encode()
        for k, v in out_hdrs:
            out += f"{k}: {v}\r\n".encode()
        out += f"Content-Length: {len(rdata)}\r\nConnection: close\r\n\r\n".encode() + rdata
        try:
            sock.sendall(out)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass
