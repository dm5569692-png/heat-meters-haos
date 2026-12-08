import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

FIXTURES = Path(__file__).resolve().parent


class MockUMeter(BaseHTTPRequestHandler):
    def reply(self, status, body=b"", headers=None):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urlsplit(self.path)
        server = self.server
        if server.password and self.headers.get("Cookie") != f"SID={server.sid}":
            return self.reply(302, headers={"Location": "/login"})
        if server.fail:
            return self.reply(503)
        if url.path == "/rest/mlist":
            data = (FIXTURES / "mlist.json").read_bytes()
            return self.reply(200, data.replace(b'"index": 0', f'"index": {server.index}'.encode()))
        if url.path == "/rest/mstate" and parse_qs(url.query).get("i") == [str(server.index)]:
            state = (FIXTURES / "mstate.json").read_bytes()
            if server.refreshes:
                state = state.replace(b"10:08:24", b"10:09:24")
            return self.reply(200, state)
        if url.path == "/rest/meter-refresh" and parse_qs(url.query).get("i") == [str(server.index)]:
            server.refreshes += 1
            return self.reply(200, b'{"ok":true}')
        self.reply(404)

    def do_POST(self):
        form = parse_qs(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode())
        if self.path != "/login":
            return self.reply(404)
        if "login" not in form or "pass" not in form:
            return self.reply(400)
        if form["login"] != ["admin"] or form["pass"] != [self.server.password]:
            return self.reply(302, headers={"Location": "/login"})
        return self.reply(302, headers={"Set-Cookie": f"SID={self.server.sid}; Path=/", "Location": "/"})

    def log_message(self, *_):
        pass


class MockServer(ThreadingHTTPServer):
    index = 0
    fail = False
    password = ""
    sid = "test-session"
    refreshes = 0

    def __init__(self, address):
        super().__init__(address, MockUMeter)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Сервер с тестовыми ответами uMeter")
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8181)
    parser.add_argument("--password", default="")
    args = parser.parse_args()
    with MockServer((args.bind, args.port)) as server:
        server.password = args.password
        print(f"Тестовый uMeter: http://{args.bind}:{server.server_port}")
        server.serve_forever()
