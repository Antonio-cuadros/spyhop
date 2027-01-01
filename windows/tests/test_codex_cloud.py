import json
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import grpc

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import codex_board as board
import codex_cloud as cloud
import codex_cloud_wire_pb2 as wire


THREAD = "034ae654-8270-7ee1-9af7-2ed54c221547"
OTHER = "034ae654-8270-7ee1-9af7-2ed54c221548"
NOW = 1_798_730_000


def active(thread_id, flags=()):
    item = wire.Thread(id=thread_id, name="Pruebas Android", cwd="/work/Android", updated_at=NOW)
    item.status.active.SetInParent()
    item.status.active.active_flags.values.extend(flags)
    return item


class CloudTest(unittest.TestCase):
    def setUp(self):
        fixture = tempfile.TemporaryDirectory()
        self.addCleanup(fixture.cleanup)
        self.home = Path(fixture.name)
        self.client = cloud.CloudSessions(self.home)
        self.addCleanup(self.client.close)

    def login(self):
        data = {"auth_mode": "chatgpt", "tokens": {
            "access_token": "fixture-token", "account_id": "fixture-account", "refresh_token": "discard",
        }}
        (self.home / "auth.json").write_text(json.dumps(data), encoding="utf-8")

    def run_rpc(self, list_threads, list_turns):
        def handler(request, response, action):
            return grpc.unary_unary_rpc_method_handler(
                action, request_deserializer=request.FromString, response_serializer=response.SerializeToString,
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            server = grpc.server(pool)
            server.add_generic_rpc_handlers((grpc.method_handlers_generic_handler(
                cloud.SERVICE.strip("/"),
                {
                    "ListThreads": handler(wire.ListThreadsRequest, wire.ListThreadsResponse, list_threads),
                    "ListTurns": handler(wire.ListTurnsRequest, wire.ListTurnsResponse, list_turns),
                },
            ),))
            port = server.add_insecure_port("127.0.0.1:0")
            server.start()
            try:
                # Only test traffic goes to the local fixture. Production uses a fixed TLS host.
                with patch.object(grpc, "secure_channel", return_value=grpc.insecure_channel(
                    f"127.0.0.1:{port}"
                )) as connect:
                    result = self.client.snapshot(NOW)
                    self.assertEqual(connect.call_args.args[0], cloud.HOST)
                    return result
            finally:
                self.client.close()
                server.stop(0).wait()

    def test_discovers_active_threads_and_explicit_finished_turns(self):
        self.login()
        requested = []
        old = active(THREAD, (1,))
        old.updated_at = NOW - 7 * 86400
        old.model = "gpt-cloud"
        old.reasoning_effort = "high"
        shadow = active("034ae654-8270-7ee1-9af7-2ed54c221550", (2,))
        shadow.source.sub_agent.SetInParent()
        done = wire.Thread(id=OTHER, name="APK terminada", updated_at=NOW)
        done.status.idle.SetInParent()
        # A newer server can include a preview. The board projects only its known metadata.
        old.MergeFromString(b"\xaa\x01\x07PRIVATE")

        def list_threads(query, context):
            auth = dict(context.invocation_metadata())
            requested.append((query.cursor, query.HasField("originators"), query.archived,
                              auth.get("authorization"), auth.get("chatgpt-account-id")))
            if not query.cursor:
                # Check the official wire tags independently of the shared test bindings.
                self.assertEqual(query.SerializeToString(), bytes.fromhex("10 32 18 03 20 02 28 00 32 00"))
                return wire.ListThreadsResponse(data={"values": [old, shadow]}, next_cursor="next")
            return wire.ListThreadsResponse(data={"values": [done]})

        def list_turns(query, _):
            requested.append((query.thread_id, query.limit, query.order))
            return wire.ListTurnsResponse(data={"values": [{"status": 1}]})

        status, cards = self.run_rpc(list_threads, list_turns)
        self.assertEqual(status, "connected")
        self.assertEqual(requested, [
            ("", True, False, "Bearer fixture-token", "fixture-account"),
            ("next", True, False, "Bearer fixture-token", "fixture-account"),
            (OTHER, 1, 2),
        ])
        self.assertEqual([(c["id"], c["status"], c["evidence"], c["origin"]) for c in cards], [
            (THREAD, "waiting", "approval", "cloud"), (OTHER, "finished", "recorded", "cloud"),
        ])
        self.assertNotIn("PRIVATE", json.dumps(cards))
        self.assertEqual((cards[0]["model"], cards[0]["effort"]), ("gpt-cloud", "high"))
        self.assertFalse(cards[0].get("fast", False))

    def test_auth_failure_does_not_leave_cloud_activity(self):
        self.login()

        def expired(_, context):
            context.abort(grpc.StatusCode.UNAUTHENTICATED, "private diagnostic")

        self.assertEqual(self.run_rpc(expired, expired), ("login_required", []))

    def test_list_failure_reports_a_specific_cloud_status(self):
        self.login()
        cases = [
            (grpc.StatusCode.PERMISSION_DENIED, "", "access_denied"),
            (grpc.StatusCode.DEADLINE_EXCEEDED, "", "timeout"),
            (grpc.StatusCode.RESOURCE_EXHAUSTED, "", "rate_limited"),
            (grpc.StatusCode.UNIMPLEMENTED, "", "unsupported"),
            (grpc.StatusCode.INVALID_ARGUMENT, "", "request_rejected"),
            (grpc.StatusCode.UNAVAILABLE, "proxy tunnel refused", "proxy_error"),
            (grpc.StatusCode.UNAVAILABLE, "SSL certificate verify failed", "tls_error"),
            (grpc.StatusCode.UNAVAILABLE, "DNS resolution failed", "dns_error"),
            (grpc.StatusCode.UNAVAILABLE, "connect refused", "network_unavailable"),
            (grpc.StatusCode.INTERNAL, "error", "service_error"),
        ]
        for code, details, status in cases:
            with self.subTest(code=code, status=status):
                def fail(_, context):
                    context.abort(code, details + " PRIVATE")

                self.assertEqual(self.run_rpc(fail, fail), (status, []))

    def test_list_response_without_thread_data_reports_incompatibility(self):
        self.login()
        result = self.run_rpc(lambda *_: wire.ListThreadsResponse(), lambda *_: None)
        self.assertEqual(result, ("invalid_response", []))

    def test_requires_existing_selected_chatgpt_account(self):
        path = self.home / "auth.json"
        with patch.object(grpc, "secure_channel") as connect:
            self.assertEqual(self.client.snapshot(NOW), ("login_required", []))
            path.write_text('{"auth_mode":"chatgpt","tokens":{"access_token":"fixture"}}', encoding="utf-8")
            self.assertEqual(self.client.snapshot(NOW), ("login_required", []))
            path.write_text('{"auth_mode":"apikey","OPENAI_API_KEY":"fixture"}', encoding="utf-8")
            self.assertEqual(self.client.snapshot(NOW), ("login_required", []))
            connect.assert_not_called()

    def test_waiting_and_idle_are_distinct(self):
        self.assertEqual(cloud.classify(active(THREAD)), ("working", "runtime"))
        self.assertEqual(cloud.classify(active(THREAD, (2,))), ("waiting", "input"))
        self.assertEqual(cloud.classify(active(THREAD, (9,))), ("unknown", "cloud_status_unknown"))
        thread = wire.Thread()
        thread.status.not_loaded.SetInParent()
        self.assertEqual(cloud.classify(thread), ("unknown", "cloud_not_loaded"))
        thread.status.idle.SetInParent()
        self.assertEqual(cloud.classify(thread), ("idle", "runtime"))
        self.assertEqual(cloud.classify(thread, 2), ("interrupted", "recorded"))

    def test_partial_listing_is_visible(self):
        self.login()

        def repeated_cursor(_, __):
            return wire.ListThreadsResponse(data={"values": [active(THREAD)]}, next_cursor="same")

        state, cards = self.run_rpc(repeated_cursor, repeated_cursor)
        self.assertEqual(state, "partial")
        self.assertEqual([card["id"] for card in cards], [THREAD])

    def test_disabling_cloud_removes_cards_and_keeps_local(self):
        monitor = board.Monitor(self.home)
        monitor.state = {"source": "live", "sessions": [{"id": THREAD, "title": "Nombre local", "updated": NOW}]}
        result = [{"id": THREAD, "title": cloud.untitled(THREAD), "origin": "cloud", "updated": NOW + 1}]
        with patch.object(monitor.cloud, "snapshot", return_value=("connected", result)) as query:
            worker = threading.Thread(target=monitor.run_cloud)
            worker.start()
            try:
                query.assert_not_called()
                monitor.choose_cloud(True)
                end = time.monotonic() + 2
                while monitor.payload()["cloud"] != "connected" and time.monotonic() < end:
                    time.sleep(.01)
                self.assertEqual(monitor.payload()["sessions"], [
                    {**result[0], "hasLocalChat": True, "title": "Nombre local"},
                ])
                monitor.choose_cloud(False)
                self.assertEqual(monitor.payload()["cloud"], "disabled")
                self.assertEqual(monitor.payload()["sessions"], monitor.state["sessions"])
            finally:
                monitor.done.set()
                monitor.refresh_cloud.set()
                worker.join(timeout=3)
                self.assertFalse(worker.is_alive())

    def test_cloud_thread_without_a_descriptive_title(self):
        self.login()
        thread = active(THREAD)
        thread.name = THREAD
        other = active(OTHER)
        other.ClearField("name")
        state, cards = self.run_rpc(
            lambda *_: wire.ListThreadsResponse(data={"values": [thread, other]}),
            lambda *_: None,
        )
        self.assertEqual(state, "connected")
        self.assertEqual([card["title"] for card in cards], ["Sin título · 4c221547", "Sin título · 4c221548"])


if __name__ == "__main__":
    unittest.main()
