import base64
import hmac
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .store import connect, initialize, search, stats, merge

STATIC = Path(__file__).parent / "static"

def serve():
    user = os.environ.get("MVP_USER", "admin")
    password = os.environ.get("MVP_PASSWORD", "")
    if len(password) < 16 or ":" in user or not user:
        raise SystemExit("Configura MVP_USER y MVP_PASSWORD (mínimo 16 caracteres).")
    expected = base64.b64encode(f"{user}:{password}".encode()).decode()
    port = int(os.environ.get("MVP_PORT", "3000"))
    public_port = int(os.environ.get("MVP_PUBLIC_PORT", str(port)))
    allowed_hosts = {f"localhost:{public_port}", f"127.0.0.1:{public_port}"}
    if public_port == 80:
        allowed_hosts.update({"localhost", "127.0.0.1"})
    with connect() as conn:
        initialize(conn)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def respond(self, status, body, content_type="application/json; charset=utf-8", auth=False):
            if not isinstance(body, bytes):
                body = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(status)
            if auth:
                self.send_header("WWW-Authenticate", 'Basic realm="MVP local", charset="UTF-8"')
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            self.end_headers()
            self.wfile.write(body)

        def authorized(self):
            if self.headers.get("Host") not in allowed_hosts:
                self.respond(403, {"error": "Acceso solo desde localhost"})
                return False
            actual = self.headers.get("Authorization", "")
            if not hmac.compare_digest(actual.encode(), ("Basic " + expected).encode()):
                self.respond(401, {"error": "Credenciales necesarias"}, auth=True)
                return False
            return True

        def do_GET(self):
            if not self.authorized():
                return
            files = {"/": ("index.html", "text/html"), "/style.css": ("style.css", "text/css"), "/app.js": ("app.js", "text/javascript")}
            if self.path in files:
                name, kind = files[self.path]
                self.respond(200, (STATIC / name).read_bytes(), kind + "; charset=utf-8")
            elif self.path == "/api/status":
                conn = connect()
                try:
                    self.respond(200, stats(conn))
                finally:
                    conn.close()
            else:
                self.respond(404, {"error": "No encontrado"})

        def do_POST(self):
            if not self.authorized():
                return
            origin = self.headers.get("Origin")
            if (self.headers.get("X-MVP-Request") != "1" or
                (origin and origin != "http://" + self.headers["Host"])):
                self.respond(403, {"error": "Solicitud no permitida"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 8192 or self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                    raise ValueError("Solicitud incorrecta")
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError("Solicitud incorrecta")
            except (ValueError, UnicodeError):
                self.respond(400, {"error": "Solicitud incorrecta"})
                return
            conn = connect()
            try:
                if self.path == "/api/search":
                    q = body.get("query", "")
                    field = body.get("field", "all")
                    after = body.get("after", 0)
                    if not isinstance(q, str) or not isinstance(field, str) or type(after) is not int or after < 0:
                        raise ValueError("Búsqueda incorrecta")
                    result = search(conn, q, field, os.environ.get("MVP_REGION", "ES"), after)
                elif self.path == "/api/merge":
                    keep, other = body.get("keep"), body.get("other")
                    if type(keep) is not int or type(other) is not int or body.get("confirm") is not True:
                        raise ValueError("Confirma la unión de las fichas")
                    with conn:
                        conn.execute("BEGIN IMMEDIATE")
                        result = merge(conn, keep, other)
                else:
                    self.respond(404, {"error": "No encontrado"})
                    return
                self.respond(200, result)
            except ValueError as exc:
                self.respond(400, {"error": str(exc)})
            except Exception:
                self.respond(500, {"error": "Operación no disponible. Inténtalo otra vez."})
            finally:
                conn.close()

    httpd = ThreadingHTTPServer((os.environ.get("MVP_BIND", "127.0.0.1"), port), Handler)
    print("MVP web ready.", flush=True)
    httpd.serve_forever()
