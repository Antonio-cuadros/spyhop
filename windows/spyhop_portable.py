"""Portable Windows window for the shared Codex Kanban."""

import argparse
import base64
import hashlib
import json
import os
import sys
import threading
from pathlib import Path

from codex_board import HERE, Monitor, codex_home, set_cloud_enabled
from codex_sessions import THREAD_ID


def portable_html():
    page = (HERE / "codex_kanban.html").read_text(encoding="utf-8")
    script = (HERE / "codex_kanban.js").read_text(encoding="utf-8")
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    # pywebview completes bridge promises using evaluate_js, which calls eval.
    policy = (
        f"default-src 'none'; script-src 'sha256-{digest}' 'unsafe-eval'; style-src 'unsafe-inline'; "
        "connect-src 'none'; form-action 'none'; base-uri 'none'"
    )
    return (
        page.replace("<body>", '<body data-native="true">', 1)
        .replace('<script src="/board.js" defer></script>', "", 1)
        .replace("</head>", f'<meta http-equiv="Content-Security-Policy" content="{policy}">\n</head>', 1)
        .replace("</body>", f"<script>{script}</script>\n</body>", 1)
    )


class BoardApi:
    def __init__(self, monitor):
        self._monitor = monitor

    def snapshot(self):
        state = self._monitor.payload()
        return {**state, "cloudEnabled": state["cloud"] != "disabled"}

    def set_cloud(self, enabled):
        if type(enabled) is not bool:
            return False
        try:
            set_cloud_enabled(enabled)
        except OSError:
            return False
        self._monitor.choose_cloud(enabled)
        return True

    def open_thread(self, thread_id):
        if not isinstance(thread_id, str) or not THREAD_ID.fullmatch(thread_id):
            return False
        try:
            os.startfile(f"codex://threads/{thread_id}")
        except OSError:
            return False
        return True


class SmokeApi(BoardApi):
    LOCAL_THREAD = "034ae654-8270-7ee1-9af7-2ed54c221547"

    def __init__(self, monitor):
        super().__init__(monitor)
        self._report_ready = threading.Event()
        self._report = {}
        self._opened_thread = None
        self._monitor.state = {"source": "local", "localConnection": "socket_missing", "sessions": [{
            "id": self.LOCAL_THREAD, "title": "Spyhop smoke local", "status": "working",
            "evidence": "local_process", "model": "gpt-local", "effort": "high", "fast": True,
        }, {
            "id": "034ae654-8270-7ee1-9af7-2ed54c221549", "title": "Spyhop smoke unverified",
            "status": "unknown", "evidence": "local_log_missing",
        }]}
        self._monitor.cloud_state = ("connected", [{
            "id": "cloud", "title": "Spyhop smoke cloud", "status": "waiting",
            "origin": "cloud", "evidence": "input", "model": "gpt-cloud", "effort": "medium",
        }, {
            "id": "cloud-idle", "title": "Spyhop smoke idle", "status": "idle",
            "origin": "cloud", "evidence": "runtime",
        }])

    def capture(self, report):
        self._report = report
        self._report_ready.set()

    def open_thread(self, thread_id):
        self._opened_thread = thread_id
        return True

    def set_cloud(self, enabled):
        self._monitor.choose_cloud(enabled)
        if enabled:
            self._monitor.cloud_state = ("timeout", [])
        return True

    def check_window(self, window):
        if not window.events.loaded.wait(timeout=20):
            raise RuntimeError("The Kanban did not load")
        # run_js can execute this probe with the window's CSP still enforced.
        window.run_js("""
            const probe = setInterval(() => {
                const cloud = document.querySelector('#waiting article h3')?.textContent;
                const api = window.pywebview?.api;
                if (!cloud || !api?.capture) return;
                clearInterval(probe);
                const local = document.querySelector('#working article h3')?.textContent;
                const localLink = document.querySelector('#working article a');
                const chatLink = localLink?.getAttribute('href');
                const cloudLink = document.querySelector('#waiting article a') !== null;
                const localModel = document.querySelector('#working .model-settings')?.textContent;
                const cloudModel = document.querySelector('#waiting .model-settings')?.textContent;
                const localFast = document.querySelector('#working .fast-mode')?.getAttribute('aria-label');
                const cloudFast = Boolean(document.querySelector('#waiting .fast-mode'));
                const idle = document.querySelector('#idle article h3')?.textContent;
                const unverified = document.querySelector('#unverified article .reason')?.textContent;
                const bounds = localLink?.closest('article').getBoundingClientRect();
                const target = bounds && document.elementFromPoint(bounds.right - 5, bounds.bottom - 5);
                const cardClick = Boolean(target && target === localLink);
                if (cardClick) target.click();
                const evidence = document.querySelector('#working article .reason')?.textContent;
                const source = document.getElementById('source');
                const toggle = document.getElementById('cloud-enabled');
                const wasEnabled = toggle.checked;
                toggle.click();
                const changed = setInterval(() => {
                    if (document.querySelector('#waiting article') || toggle.checked || toggle.disabled) return;
                    clearInterval(changed);
                    const disabled = true;
                    toggle.click();
                    const diagnosed = setInterval(() => {
                        if (!source.textContent.includes('Nube: tiempo de espera agotado')) return;
                        clearInterval(diagnosed);
                        api.capture({local, cloud, evidence, chatLink, cloudLink, cardClick, idle, unverified,
                                     localModel, cloudModel, localFast, cloudFast, status: source.textContent,
                                     origin: location.protocol, wasEnabled, disabled});
                    }, 100);
                }, 100);
            }, 100);
        """)
        if not self._report_ready.wait(timeout=20):
            raise RuntimeError("The native metadata bridge did not render or update the cards")
        report = self._report
        report["ok"] = (
            report.get("local") == "Spyhop smoke local"
            and report.get("cloud") == "Spyhop smoke cloud"
            and report.get("evidence") == "Turno abierto · proceso activo"
            and report.get("chatLink") == f"codex://threads/{self.LOCAL_THREAD}"
            and report.get("cloudLink") is False
            and report.get("cardClick") is True
            and report.get("idle") == "Spyhop smoke idle"
            and report.get("unverified") == "Registro local no disponible"
            and report.get("localModel") == "gpt-local · Esfuerzo alto⚡"
            and report.get("cloudModel") == "gpt-cloud · Esfuerzo medio"
            and report.get("localFast") == "Modo rápido"
            and report.get("cloudFast") is False
            and self._opened_thread == self.LOCAL_THREAD
            and report.get("status") == "Historial local · sin App Server compartido · Nube: tiempo de espera agotado"
            and report.get("origin") in ("about:", "data:")
            and report.get("wasEnabled") is True
            and report.get("disabled") is True
        )
        return report


def on_started(window, smoke_result, api):
    if smoke_result is None and window.gui.renderer == "edgechromium":
        return
    try:
        if window.gui.renderer != "edgechromium":
            raise RuntimeError("Se necesita Microsoft Edge WebView2 Runtime.")
        report = api.check_window(window)
    except Exception as error:
        report = {"ok": False, "error": str(error)}
    try:
        if smoke_result is not None:
            with smoke_result.open("x", encoding="utf-8") as file:
                json.dump(report, file)
        elif not report["ok"]:
            from ctypes import windll

            windll.user32.MessageBoxW(None, report["error"], "Spyhop", 0x10)
    finally:
        window.destroy()


def main(argv):
    parser = argparse.ArgumentParser(description="Spyhop para Windows")
    parser.add_argument("--smoke-result", type=Path, help=argparse.SUPPRESS)
    smoke_result = parser.parse_args(argv).smoke_result
    if sys.platform != "win32":
        return 1

    import webview

    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = False
    webview.settings["ALLOW_FILE_URLS"] = False
    monitor = Monitor(codex_home())
    if smoke_result is None:
        api = BoardApi(monitor)
        monitor.start()
    else:
        api = SmokeApi(monitor)

    try:
        window = webview.create_window(
            "Spyhop · Codex", html=portable_html(), js_api=api, width=1150, height=740,
            min_size=(330, 420), text_select=True,
        )
        webview.start(on_started, args=(window, smoke_result, api), gui="edgechromium", http_server=False)
    finally:
        if smoke_result is None:
            monitor.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
