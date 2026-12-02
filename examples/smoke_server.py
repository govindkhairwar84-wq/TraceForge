"""Local dummy HTTP/HTTPS server for smoke testing (no external API). Serves /nonstream and /stream."""
from __future__ import annotations

import argparse
import ssl
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TEXT = b"hello world"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # quiet
        pass

    def _read_body(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def _nonstream(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(TEXT)))
        self.end_headers()
        self.wfile.write(TEXT)

    def _stream(self) -> None:
        # streaming response (text/event-stream trigger); raw TEXT split across chunks; chunked transfer
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for part in (TEXT[:5], TEXT[5:]):
            self.wfile.write(b"%X\r\n%s\r\n" % (len(part), part))
            self.wfile.flush()           # flush each chunk so multi-chunk path is actually exercised
            time.sleep(0.05)             # small gap; don't let everything arrive in one chunk
        self.wfile.write(b"0\r\n\r\n")  # end chunked body; mitmproxy then sends b"" to stream callable
        self.wfile.flush()

    def do_GET(self) -> None:
        self._read_body()
        self._stream() if self.path.startswith("/stream") else self._nonstream()

    def do_POST(self) -> None:
        self._read_body()
        self._stream() if self.path.startswith("/stream") else self._nonstream()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18000)
    ap.add_argument("--tls", nargs=2, metavar=("CERT", "KEY"), help="serve HTTPS with cert/key (self-signed ok)")
    args = ap.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    if args.tls:
        cert, key = args.tls
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        server.socket = ctx.wrap_socket(server.socket, server_side=True)  # HTTPS upstream
    server.serve_forever()


if __name__ == "__main__":
    main()
