"""Windows Spyhop board. The browser and tray read a loopback-only snapshot."""

import atexit
import http.client
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from codex_cloud import POLL_SECONDS, CloudSessions
from codex_sessions import LiveCodex, LocalSessions, object_json, untitled


HOST = "127.0.0.1"
PORT = 47614
HERE = Path(__file__).resolve().parent
ASSETS = {
    "/": ("codex_kanban.html", "text/html; charset=utf-8"),
    "/panel": ("codex_kanban.html", "text/html; charset=utf-8"),
    "/board.js": ("codex_kanban.js", "text/javascript; charset=utf-8"),
}
SETTINGS = Path.home() / ".spyhop" / "codex-kanban.json"


def cloud_enabled():
    try:
        return object_json(SETTINGS.read_bytes()).get("cloud") is True
    except OSError:
        return False


def set_cloud_enabled(enabled):
    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=SETTINGS.parent, delete=False) as pending:
        path = Path(pending.name)
    try:
        path.write_text(json.dumps({"cloud": enabled}), encoding="utf-8")
        path.replace(SETTINGS)
    finally:
        path.unlink(missing_ok=True)
    if _monitor is not None:
        _monitor.choose_cloud(enabled)


class Monitor:
    def __init__(self, home):
        self.local = LocalSessions(home)
        self.live = LiveCodex(self.local.home)
        self.state = {"source": "starting", "sessions": []}
        self.done = threading.Event()
        self.cloud = CloudSessions(self.local.home)
        self.cloud_state = ("disabled", [])
        self.cloud_preference = (False, 0)
        self.cloud_lock = threading.Lock()
        self.refresh_cloud = threading.Event()

    def start(self):
        self.choose_cloud(cloud_enabled())
        self.workers = [
            threading.Thread(target=self.run, daemon=True),
            threading.Thread(target=self.run_cloud, daemon=True),
        ]
        for worker in self.workers:
            worker.start()

    def stop(self):
        self.done.set()
        self.refresh_cloud.set()
        for worker in self.workers:
            worker.join(timeout=4)

    def choose_cloud(self, enabled):
        with self.cloud_lock:
            self.cloud_preference = (enabled, self.cloud_preference[1] + 1)
            self.cloud_state = ("connecting" if enabled else "disabled", [])
            self.refresh_cloud.set()

    def run_cloud(self):
        try:
            while not self.done.is_set():
                with self.cloud_lock:
                    self.refresh_cloud.clear()
                    preference = self.cloud_preference
                if preference[0]:
                    result = self.cloud.snapshot(cancelled=self.refresh_cloud.is_set)
                    with self.cloud_lock:
                        if preference == self.cloud_preference:
                            self.cloud_state = result
                else:
                    self.cloud.close()
                self.refresh_cloud.wait(POLL_SECONDS)
        finally:
            self.cloud.close()

    def payload(self):
        local = self.state
        cloud_status, cloud = self.cloud_state
        threads = {session["id"]: session for session in local["sessions"]}
        for session in cloud:
            thread_id = session["id"]
            local_chat = threads.get(thread_id)
            if local_chat is not None:
                session = {**session, "hasLocalChat": True}
                if session.get("title") == untitled(thread_id) and local_chat.get("title"):
                    session["title"] = local_chat["title"]
            threads[thread_id] = session
        return {
            "source": local["source"],
            "localConnection": local.get("localConnection"),
            "cloud": cloud_status,
            "sessions": sorted(threads.values(), key=lambda session: session.get("updated", 0), reverse=True),
        }

    def run(self):
        try:
            while not self.done.is_set():
                live = self.live.snapshot()
                try:
                    self.state = {
                        "source": "live" if live is not None else "local",
                        "localConnection": self.live.reason,
                        "sessions": self.local.snapshot(live or {}),
                    }
                except (OSError, ValueError):
                    self.state = {"source": "unavailable", "sessions": []}
                self.done.wait(3)
        finally:
            self.live.close()


def create_server(monitor, port=PORT):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def response(self, status, body=b"", content_type="text/plain; charset=utf-8"):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; "
                "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
            )
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            authority = f"{HOST}:{self.server.server_port}"
            if self.headers.get("Host") != authority:
                return self.response(403)
            if self.headers.get("Sec-Fetch-Site") not in (None, "none", "same-origin"):
                return self.response(403)
            if self.headers.get("Origin") not in (None, "http://" + authority):
                return self.response(403)
            path = self.path.partition("?")[0]
            if path == "/state.json":
                body = json.dumps({"app": "spyhop-codex", **monitor.payload()}, ensure_ascii=False).encode()
                return self.response(200, body, "application/json; charset=utf-8")
            if path in ASSETS:
                name, content_type = ASSETS[path]
                return self.response(200, (HERE / name).read_bytes(), content_type)
            return self.response(404)

    return ThreadingHTTPServer((HOST, port), Handler)


def codex_home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def read_state():
    connection = http.client.HTTPConnection(HOST, PORT, timeout=0.4)
    try:
        connection.request("GET", "/state.json")
        response = connection.getresponse()
        if response.status == 200:
            state = json.load(response)
            if isinstance(state, dict) and state.get("app") == "spyhop-codex":
                return True, state["sessions"]
    except (OSError, ValueError, KeyError, http.client.HTTPException):
        pass
    finally:
        connection.close()
    return False, []


_server = None
_monitor = None


def start_server():
    global _server, _monitor
    if _server is not None:
        return
    monitor = Monitor(codex_home())
    _server = create_server(monitor)
    _monitor = monitor
    monitor.start()
    threading.Thread(target=_server.serve_forever, daemon=True).start()

    def shutdown():
        _server.shutdown()
        _server.server_close()
        monitor.stop()

    atexit.register(shutdown)


def main(argv):
    if "--doctor" in argv:
        cards = LocalSessions(codex_home()).snapshot({})
        print(f"Spyhop Codex: {len(cards)} sesiones locales recientes.")
        if "--cloud" in argv:
            cloud = CloudSessions(codex_home())
            try:
                status, sessions = cloud.snapshot()
                print(f"Codex Cloud: {status} ({len(sessions)} sesiones).")
            finally:
                cloud.close()
        print("Tablero abierto." if read_state()[0] else "Tablero cerrado.")
        return
    start_server()
    print(f"Spyhop Codex: http://{HOST}:{PORT}/")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main(sys.argv[1:])
