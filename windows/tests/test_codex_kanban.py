import http.client
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import codex_board as board
import codex_sessions as sessions
import spyhop_portable as portable


THREAD = "034ae654-8270-7ee1-9af7-2ed54c221547"
OTHER = "034ae654-8270-7ee1-9af7-2ed54c221548"
NOW = 1_798_730_000


class CodexKanbanTest(unittest.TestCase):
    def setUp(self):
        fixture = tempfile.TemporaryDirectory()
        self.addCleanup(fixture.cleanup)
        self.home = Path(fixture.name)
        self.local = sessions.LocalSessions(self.home)
        self.path = self.home / "sessions" / "2026" / "12" / "31" / f"rollout-{THREAD}.jsonl"
        self.path.parent.mkdir(parents=True)

    def index(self, rollout_path=None):
        db = sqlite3.connect(self.home / "state_5.sqlite")
        try:
            db.execute("CREATE TABLE threads (id, title, cwd, source, rollout_path, updated_at, updated_at_ms, archived)")
            db.executemany("INSERT INTO threads VALUES (?,?,?,?,?,?,?,?)", [
                (THREAD, "Título original", r"C:\work\Android", "vscode",
                 str(rollout_path or self.path), NOW, 0, 0),
                (OTHER, "Subagente", "", '{"subagent":"review"}', "", NOW, 0, 0),
                ("034ae654-8270-7ee1-9af7-2ed54c221549", "Archivada", "", "cli", "", NOW, 0, 1),
            ])
            db.commit()
        finally:
            db.close()

    def write(self, *records):
        with self.path.open("w", encoding="utf-8") as file:
            for record in records:
                file.write(json.dumps({"type": "event_msg", "payload": record}) + "\n")

    def test_title_and_completion_from_local_files(self):
        self.index()
        self.write({"type": "task_complete", "turn_id": "1", "last_agent_message": "PRIVATE"})
        (self.home / "session_index.jsonl").write_text(
            json.dumps({"id": THREAD, "thread_name": "Pruebas de Android"}) + "\n", encoding="utf-8"
        )
        cards = self.local.snapshot({}, NOW)
        self.assertEqual([(c["title"], c["project"], c["status"]) for c in cards],
                         [("Pruebas de Android", "Android", "finished")])
        self.assertNotIn("PRIVATE", json.dumps(cards))

    def test_recovers_relocated_rollout_and_explains_missing_evidence(self):
        self.index(self.path.with_suffix(".old"))
        card = self.local.snapshot({}, NOW)[0]
        self.assertEqual((card["status"], card["evidence"]), ("unknown", "local_log_missing"))
        meta = {"type": "session_meta", "payload": {"id": THREAD}}
        self.path.write_text(json.dumps(meta) + "\n", encoding="utf-8")
        os.utime(self.path, (NOW, NOW))
        card = self.local.snapshot({}, NOW + 21)[0]
        self.assertEqual((card["status"], card["evidence"]), ("unknown", "local_turn_missing"))
        with self.path.open("a", encoding="utf-8") as file:
            file.write(json.dumps({"type": "event_msg", "payload": {"type": "task_complete"}}) + "\n")
        self.assertEqual(self.local.snapshot({}, NOW + 21)[0]["status"], "finished")

    def test_windows_path_comparison_accepts_extended_drive_and_unc_paths(self):
        for root, extended in (
            (r"C:\Codex\sessions", r"\\?\C:\Codex\sessions"),
            (r"\\server\share\Codex\sessions", r"\\?\unc\server\share\Codex\sessions"),
        ):
            with self.subTest(root=root):
                normal = PureWindowsPath(root)
                prefixed = PureWindowsPath(extended)
                self.assertEqual(sessions.comparison_path(prefixed), normal)
                self.assertTrue(sessions.comparison_path(prefixed / "rollout.jsonl").is_relative_to(normal))
                outside = prefixed.with_name("sessions-other") / "rollout.jsonl"
                self.assertFalse(sessions.comparison_path(outside).is_relative_to(normal))

    def test_indexed_rollouts_distinguish_an_old_start_from_a_recent_completion(self):
        finished = self.path.with_name(f"rollout-{OTHER}.jsonl")

        def indexed_path(path):
            return (sessions.WINDOWS_EXTENDED_PREFIX if os.name == "nt" else "") + str(path.resolve())

        def write_rollout(path, event, size, trailing=b""):
            record = json.dumps({"type": "event_msg", "payload": event}).encode() + b"\r\n"
            prefix, suffix = b'{"type":"response_item","payload":{"text":"', b'"}}\r\n'
            filler = b"x" * (size - len(record) - len(prefix) - len(suffix) - len(trailing))
            path.write_bytes(record + prefix + filler + suffix + trailing)

        context = b'{"type":"turn_context","payload":{"model":"gpt-recent","effort":"high"}}\r\n'
        write_rollout(self.path, {"type": "task_started", "turn_id": "A", "started_at": NOW - 30},
                      2_883_559, trailing=context)
        write_rollout(finished, {"type": "task_complete", "turn_id": "B"}, 1_415)
        self.index(indexed_path(self.path))
        db = sqlite3.connect(self.home / "state_5.sqlite")
        try:
            db.execute("UPDATE threads SET source = ?, rollout_path = ? WHERE id = ?",
                       ("cli", indexed_path(finished), OTHER))
            db.commit()
        finally:
            db.close()

        # A single Codex process holds both rollouts.
        def holders(paths):
            return {path: [NOW - 120] for path in paths}

        with patch.object(sessions, "rollout_processes", side_effect=holders) as probe:
            cards = {card["id"]: card for card in self.local.snapshot({}, NOW)}
        self.assertEqual((cards[THREAD]["status"], cards[THREAD]["evidence"]), ("working", "local_process"))
        self.assertEqual((cards[THREAD]["model"], cards[THREAD]["effort"]), ("gpt-recent", "high"))
        self.assertEqual((cards[OTHER]["status"], cards[OTHER]["evidence"]), ("finished", "recorded"))
        (probed_path,) = probe.call_args.args[0]
        self.assertTrue(probed_path.samefile(self.path))

        outside = self.home / "sessions-other" / self.path.name
        outside.parent.mkdir()
        outside.touch()
        self.assertIsNone(self.local.evidence(indexed_path(outside), THREAD))

    def test_lifecycle_record_spanning_blocks_requires_a_line_ending(self):
        self.write({"type": "task_started", "turn_id": "A", "started_at": NOW})
        with self.path.open("ab") as file:
            file.write(b'{"type":"event_msg","payload":{"type":"task_complete","turn_id":"A"}}')
        with patch.object(sessions, "TAIL_BYTES", 17):
            self.assertEqual(sessions.rollout_status(self.path).status, "open")
            with self.path.open("ab") as file:
                file.write(b"\r\n")
            self.assertEqual(sessions.rollout_status(self.path).status, "finished")

    def test_durable_evidence_does_not_infer_work_or_wait(self):
        self.write({"type": "task_started", "turn_id": "B"},
                   {"type": "turn_aborted", "turn_id": "A"})
        self.assertEqual(sessions.rollout_status(self.path).status, "open")
        self.assertEqual(sessions.card_status(None, "open"), ("unknown", "open"))
        with self.path.open("a", encoding="utf-8") as file:
            file.write('{"type":"event_msg","payload":{"type":"task_complete","turn_id":"B"}}')
        self.assertEqual(sessions.rollout_status(self.path).status, "open")
        with self.path.open("a", encoding="utf-8") as file:
            file.write("\n")
        self.assertEqual(sessions.rollout_status(self.path).status, "finished")
        self.write({"type": "task_complete", "error": {"message": "PRIVATE"}})
        self.assertEqual(sessions.rollout_status(self.path).status, "error")

    def test_open_turn_needs_a_matching_process_without_live_status(self):
        self.index()
        start = NOW - 30
        self.write({"type": "task_started", "turn_id": "B", "started_at": start})
        with patch.object(sessions, "rollout_processes", return_value={}) as holders:
            card = self.local.snapshot({}, NOW)[0]
            self.assertEqual((card["status"], card["evidence"]), ("unknown", "open"))
            self.assertIn(self.path.resolve(), holders.call_args.args[0])

            holders.return_value = {self.path.resolve(): [NOW - 5]}
            self.assertEqual(self.local.snapshot({}, NOW)[0]["status"], "unknown")
            holders.return_value = {self.path.resolve(): [NOW - 120]}
            card = self.local.snapshot({}, NOW)[0]
            self.assertEqual((card["status"], card["evidence"]), ("working", "local_process"))

            holders.return_value = {}
            live = {THREAD: {"status": {"type": "active", "activeFlags": ["waitingOnUserInput"]}}}
            card = self.local.snapshot(live, NOW)[0]
            self.assertEqual((card["status"], card["evidence"]), ("waiting", "input"))
            self.assertEqual(holders.call_args.args[0], {})

            self.write({"type": "task_started", "turn_id": "B", "started_at": start},
                       {"type": "task_complete", "turn_id": "B"})
            self.assertEqual(self.local.snapshot({}, NOW)[0]["status"], "finished")
            self.assertEqual(holders.call_args.args[0], {})

    def test_turn_start_uses_log_timestamp_when_payload_omits_it(self):
        start = NOW - 30
        event = {"type": "event_msg", "payload": {"type": "turn_started", "turn_id": "B"},
                 "timestamp": datetime.fromtimestamp(start, timezone.utc).isoformat()}
        self.path.write_text(json.dumps(event) + "\n", encoding="utf-8")
        self.assertEqual(sessions.rollout_status(self.path).started_at, start)

    def test_model_effort_and_fast_mode_follow_the_chat_settings(self):
        self.index()
        context = {"type": "turn_context", "payload": {"model": "gpt-old", "effort": "low"}}
        self.path.write_text(json.dumps(context) + "\n", encoding="utf-8")
        card = self.local.snapshot({}, NOW)[0]
        self.assertEqual((card["model"], card["effort"], card["fast"]), ("gpt-old", "low", False))

        def append_settings(owner, **settings):
            event = {"type": "thread_settings_applied", "thread_id": owner, "thread_settings": settings}
            with self.path.open("a", encoding="utf-8") as file:
                file.write(json.dumps({"type": "event_msg", "payload": event}) + "\n")

        append_settings(THREAD, model="gpt-fast", reasoning_effort="high", service_tier="priority")
        append_settings(OTHER, model="gpt-other", reasoning_effort="ultra")
        card = self.local.snapshot({}, NOW)[0]
        self.assertEqual((card["model"], card["effort"], card["fast"]), ("gpt-fast", "high", True))

        append_settings(THREAD, model="gpt-standard", reasoning_effort="medium")
        live = {THREAD: {"model": "gpt-live", "reasoningEffort": "xhigh"}}
        card = self.local.snapshot(live, NOW)[0]
        self.assertEqual((card["model"], card["effort"], card["fast"]), ("gpt-live", "xhigh", False))

    def test_reads_model_and_effort_from_the_index_without_turn_context(self):
        self.index()
        db = sqlite3.connect(self.home / "state_5.sqlite")
        try:
            db.execute("ALTER TABLE threads ADD COLUMN model TEXT")
            db.execute("ALTER TABLE threads ADD COLUMN reasoning_effort TEXT")
            db.execute("UPDATE threads SET model = ?, reasoning_effort = ? WHERE id = ?",
                       ("gpt-index", "high", THREAD))
            db.commit()
        finally:
            db.close()
        card = self.local.snapshot({}, NOW)[0]
        self.assertEqual((card["model"], card["effort"], card["fast"]), ("gpt-index", "high", False))

    def test_live_status_supersedes_last_completed_turn(self):
        self.index()
        self.write({"type": "task_complete"})
        active = {"type": "active", "activeFlags": ["waitingOnApproval"]}
        live = {THREAD: {"name": "Título en vivo", "status": active, "updatedAt": NOW},
                OTHER: {"parentThreadId": THREAD, "status": active}}
        cards = self.local.snapshot(live, NOW)
        self.assertEqual([(c["title"], c["status"], c["evidence"]) for c in cards],
                         [("Título en vivo", "waiting", "approval")])
        active["activeFlags"] = ["waitingOnUserInput"]
        self.assertEqual(self.local.snapshot(live, NOW)[0]["evidence"], "input")
        active["activeFlags"] = []
        self.assertEqual(self.local.snapshot(live, NOW)[0]["status"], "working")
        live[THREAD]["status"] = {"type": "idle"}
        self.assertEqual(self.local.snapshot(live, NOW)[0]["status"], "finished")

    def test_proxy_reads_only_metadata(self):
        proxy = sessions.LiveCodex(self.home)
        self.addCleanup(proxy.close)
        proxy.socket.parent.mkdir()
        proxy.socket.touch()
        fixture = """
import json, sys
for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        assert request["method"] == "initialized"
        continue
    method = request["method"]
    if method == "initialize":
        result = {}
    elif method == "thread/loaded/list":
        result = {"data": [sys.argv[1]]}
    elif method == "thread/read":
        assert request["params"] == {"threadId": sys.argv[1], "includeTurns": False}
        result = {"thread": {"id": sys.argv[1], "name": "Título", "preview": "PRIVATE",
                             "status": {"type": "active", "activeFlags": ["waitingOnUserInput"]}}}
    else:
        raise AssertionError(method)
    print(json.dumps({"id": request["id"], "result": result}), flush=True)
"""
        spawn = subprocess.Popen

        def fake_proxy(command, **kwargs):
            self.assertEqual(command[1:], ["app-server", "proxy", "--sock", str(proxy.socket)])
            return spawn([sys.executable, "-u", "-c", fixture, THREAD], **kwargs)

        with patch.object(sessions.shutil, "which", return_value=sys.executable), patch.object(
            sessions.subprocess, "Popen", side_effect=fake_proxy
        ):
            result = proxy.snapshot()
        self.assertIn(THREAD, result)
        self.assertEqual(result[THREAD]["name"], "Título")
        self.assertNotIn("PRIVATE", json.dumps(result))

    def test_proxy_reports_why_live_connection_is_missing(self):
        proxy = sessions.LiveCodex(self.home)
        self.addCleanup(proxy.close)
        self.assertIsNone(proxy.snapshot())
        self.assertEqual(proxy.reason, "socket_missing")
        proxy.socket.parent.mkdir()
        proxy.socket.touch()
        proxy.retry_at = 0
        with patch.object(sessions.shutil, "which", return_value=None):
            self.assertIsNone(proxy.snapshot())
        self.assertEqual(proxy.reason, "cli_missing")
        proxy.retry_at = 0
        with patch.object(proxy, "connect", side_effect=OSError):
            self.assertIsNone(proxy.snapshot())
        self.assertEqual(proxy.reason, "proxy_failed")

    def test_board_serves_same_snapshot_to_tray_and_browser(self):
        monitor = board.Monitor(self.home)
        cards = [{"id": THREAD, "status": "waiting", "title": "Verificar Android"}]
        monitor.state = {"source": "live", "sessions": cards}
        server = board.create_server(monitor, port=0)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        with patch.object(board, "PORT", server.server_port):
            self.assertEqual(board.read_state(), (True, cards))
        connection = http.client.HTTPConnection(board.HOST, server.server_port, timeout=1)
        self.addCleanup(connection.close)
        connection.request("GET", "/")
        response = connection.getresponse()
        self.assertIn("frame-ancestors 'none'", response.getheader("Content-Security-Policy"))
        self.assertIn("Necesitan respuesta", response.read().decode())

    def test_portable_opens_only_a_chat_id_through_the_windows_protocol(self):
        api = portable.BoardApi(board.Monitor(self.home))
        with patch.object(portable.os, "startfile", create=True) as launch:
            for value in (None, {}, "codex://threads/new", THREAD + "?prompt=test"):
                self.assertFalse(api.open_thread(value))
            launch.assert_not_called()
            self.assertTrue(api.open_thread(THREAD))
            launch.assert_called_once_with(f"codex://threads/{THREAD}")
            launch.side_effect = OSError("no protocol handler")
            self.assertFalse(api.open_thread(THREAD))


if __name__ == "__main__":
    unittest.main()
