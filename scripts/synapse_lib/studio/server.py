"""HTTP transport for Synapse Studio (ThreadingHTTPServer, optional TLS)."""

from __future__ import annotations

import ipaddress
import ssl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from scripts.synapse_lib.studio.app import SECURITY_HEADERS, StudioApp


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_binding(host: str, tls: bool, policy: dict) -> None:
    """Team access on the network needs TLS (passwords and session cookies travel over it)."""
    if not is_loopback(host) and not tls and policy["server"]["lan_requires_tls"]:
        raise ValueError(
            "acesso pela rede exige TLS: informe --tls-cert e --tls-key (o certificado da rede da empresa) "
            "ou use --host 127.0.0.1"
        )


def make_handler(app: StudioApp) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "SynapseStudio"
        sys_version = ""

        def _serve(self, method: str) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            limit = int(app.policy["server"]["max_body_bytes"])
            body = self.rfile.read(min(length, limit + 1)) if length else b""
            try:
                response = app.handle(method, self.path, dict(self.headers.items()), body)
            except Exception:  # noqa: BLE001 - never leak a traceback to the browser
                self.log_error("unhandled error on %s %s", method, self.path.split("?", 1)[0])
                self.send_response(500)
                for key, value in SECURITY_HEADERS.items():
                    self.send_header(key, value)
                self.end_headers()
                return
            self.send_response(response.status)
            for key, value in response.headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(response.body)))
            self.end_headers()
            self.wfile.write(response.body)

        def do_GET(self) -> None:  # noqa: N802 - http.server naming
            self._serve("GET")

        def do_POST(self) -> None:  # noqa: N802 - http.server naming
            self._serve("POST")

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - signature of the base class
            # Paths only: query strings and bodies never reach the log.
            super().log_message(format, *[str(arg).split("?", 1)[0] for arg in args])

    return Handler


def serve(root: Path, host: str, port: int, tls_cert: str | None = None, tls_key: str | None = None) -> None:
    tls = bool(tls_cert and tls_key)
    app = StudioApp(root, secure_cookie=tls)
    check_binding(host, tls, app.policy)
    httpd = ThreadingHTTPServer((host, port), make_handler(app))
    if tls:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(str(tls_cert), str(tls_key))
        httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
    scheme = "https" if tls else "http"
    print(f"Synapse Studio em {scheme}://{host}:{port}  (projetos: {app.projects_root}; Ctrl+C para parar)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
