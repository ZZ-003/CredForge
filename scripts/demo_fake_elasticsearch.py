import base64
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


EXPECTED = "Basic " + base64.b64encode(
    b"fixture_elastic:synthetic-elastic-only"
).decode()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get("Authorization") != EXPECTED:
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="CredForge Demo"')
            self.end_headers()
            return
        payload = json.dumps(
            {
                "name": "credprobe-fixture",
                "cluster_name": "credprobe-fixture-cluster",
                "version": {"number": "8.99.0-fixture"},
                "tagline": "You Know, for Search",
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format, *args):
        return


ThreadingHTTPServer(("0.0.0.0", 59200), Handler).serve_forever()
