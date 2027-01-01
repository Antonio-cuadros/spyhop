"""List Codex Cloud threads using a selected ChatGPT account from Codex CLI."""

import json
import re
import time
from pathlib import Path

from codex_sessions import RECENT_SECONDS, THREAD_ID, card_status, text, thread_title, timestamp, untitled


HOST = "codex-cloud-backend.chatgpt.com:443"
SERVICE = "/oaiproto.codex_app_server_backend.ThreadService/"
PAGE_SIZE = 50
MAX_PAGES = 10
POLL_SECONDS = 15
TURN_CHECKS_PER_POLL = 5
LIST_TIMEOUT = 8


def account_headers(home):
    """Read the selected file-backed Codex login without modifying or refreshing it."""
    try:
        auth = json.loads((Path(home) / "auth.json").read_bytes())
    except (OSError, ValueError):
        return None
    if not isinstance(auth, dict) or auth.get("auth_mode") not in (None, "chatgpt", "chatgpt_auth_tokens"):
        return None
    tokens = auth.get("tokens")
    if not isinstance(tokens, dict):
        return None
    token = tokens.get("access_token")
    account = tokens.get("account_id")
    if not isinstance(token, str) or not re.fullmatch(r"[a-zA-Z0-9._~+/-]+=*", token):
        return None
    if not isinstance(account, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", account):
        return None
    return (("authorization", "Bearer " + token), ("chatgpt-account-id", account))


def classify(thread, last_turn=None):
    variant = thread.status.WhichOneof("value")
    if variant == "active":
        flags = thread.status.active.active_flags.values
        names = {1: "waitingOnApproval", 2: "waitingOnUserInput"}
        active = [names[flag] for flag in flags if flag in names]
        if flags and not active:
            return "unknown", "cloud_status_unknown"
        return card_status({"type": "active", "activeFlags": active}, None)
    if variant == "system_error":
        return "error", "runtime"
    if last_turn in (1, 2, 3):
        return {1: "finished", 2: "interrupted", 3: "error"}[last_turn], "recorded"
    if variant == "idle":
        return "idle", "runtime"
    if variant == "not_loaded":
        return "unknown", "cloud_not_loaded"
    return "unknown", "cloud_status_unknown"


def connection_status(grpc, error):
    code = error.code()
    status = {
        grpc.StatusCode.UNAUTHENTICATED: "login_required",
        grpc.StatusCode.PERMISSION_DENIED: "access_denied",
        grpc.StatusCode.DEADLINE_EXCEEDED: "timeout",
        grpc.StatusCode.RESOURCE_EXHAUSTED: "rate_limited",
        grpc.StatusCode.UNIMPLEMENTED: "unsupported",
        grpc.StatusCode.INVALID_ARGUMENT: "request_rejected",
    }.get(code)
    if status:
        return status
    if code == grpc.StatusCode.UNAVAILABLE:
        # gRPC reports several transport failures as UNAVAILABLE. Keep its raw
        # diagnostic out of the board because it can contain network details.
        details = (error.details() or "").lower()
        if any(term in details for term in ("proxy", "http connect", "connect tunnel")):
            return "proxy_error"
        if any(term in details for term in ("certificate", "ssl", "tls", "handshake")):
            return "tls_error"
        if any(term in details for term in ("dns", "getaddrinfo", "name resolution")):
            return "dns_error"
        return "network_unavailable"
    if code == grpc.StatusCode.INTERNAL and "deserializ" in (error.details() or "").lower():
        return "invalid_response"
    return "service_error"


class CloudSessions:
    def __init__(self, home):
        self.home = Path(home)
        self.channel = None
        self.turn_cache = {}
        self.account = None

    def close(self):
        if self.channel is not None:
            self.channel.close()
            self.channel = None
        self.turn_cache.clear()
        self.account = None

    @staticmethod
    def rpc(channel, method, response):
        return channel.unary_unary(
            SERVICE + method,
            request_serializer=lambda request: request.SerializeToString(),
            response_deserializer=response.FromString,
        )

    def snapshot(self, now=None, *, cancelled=lambda: False):
        if now is None:
            now = time.time()
        if cancelled():
            return "disabled", []
        metadata = account_headers(self.home)
        if metadata is None:
            self.close()
            return "login_required", []
        if self.account != metadata[1][1]:
            self.close()
            self.account = metadata[1][1]
        try:
            import grpc
            import codex_cloud_wire_pb2 as wire
        except ImportError:
            return "dependencies_required", []
        if self.channel is None:
            self.channel = grpc.secure_channel(HOST, grpc.ssl_channel_credentials(), options=(
                ("grpc.max_receive_message_length", 2 * 1024 * 1024),
            ))
        try:
            threads, partial = self.list_threads(wire, metadata, now, cancelled)
        except grpc.RpcError as error:
            return connection_status(grpc, error), []
        except ValueError:
            return "invalid_response", []
        return ("partial" if partial else "connected"), self.cards(wire, grpc, threads, metadata, cancelled)

    def list_threads(self, wire, metadata, now, cancelled):
        threads, cursors = {}, set()
        request = wire.ListThreadsRequest(limit=PAGE_SIZE, sort_key=3, sort_direction=2, archived=False)
        # An explicitly empty originator filter includes other Codex clients.
        request.originators.SetInParent()
        rpc = self.rpc(self.channel, "ListThreads", wire.ListThreadsResponse)
        for _ in range(MAX_PAGES):
            if cancelled():
                break
            page = rpc(request, metadata=metadata, timeout=LIST_TIMEOUT)
            if not page.HasField("data"):
                raise ValueError("Invalid Cloud thread page")
            for thread in page.data.values:
                if (not THREAD_ID.fullmatch(thread.id) or thread.parent_thread_id
                        or thread.source.HasField("sub_agent")):
                    continue
                updated = timestamp(thread.updated_at)
                if thread.status.WhichOneof("value") == "active" or updated >= now - RECENT_SECONDS:
                    # Keep only the fields defined by the board's metadata schema.
                    thread.DiscardUnknownFields()
                    threads.setdefault(thread.id, thread)
            cursor = page.next_cursor
            if not cursor:
                return threads, False
            if cursor in cursors:
                break
            cursors.add(cursor)
            request.cursor = cursor
        return threads, True

    def cards(self, wire, grpc, threads, metadata, cancelled):
        self.turn_cache = {key: value for key, value in self.turn_cache.items() if key in threads}
        rpc = self.rpc(self.channel, "ListTurns", wire.ListTurnsResponse)
        remaining = TURN_CHECKS_PER_POLL
        cards = []
        for thread_id, thread in threads.items():
            if cancelled():
                break
            saved = self.turn_cache.get(thread_id)
            last_turn = saved[1] if saved and saved[0] == thread.updated_at else None
            variant = thread.status.WhichOneof("value")
            if variant == "active":
                self.turn_cache.pop(thread_id, None)
            elif variant in ("idle", "not_loaded") and last_turn is None and remaining:
                remaining -= 1
                try:
                    page = rpc(wire.ListTurnsRequest(thread_id=thread_id, limit=1, order=2),
                               metadata=metadata, timeout=2)
                    last_turn = page.data.values[0].status if page.data.values else 0
                    self.turn_cache[thread_id] = (thread.updated_at, last_turn)
                except grpc.RpcError:
                    pass
            status, evidence = classify(thread, last_turn)
            cards.append({
                "id": thread_id,
                "title": thread_title(thread.name, thread_id) or untitled(thread_id),
                "project": text(re.split(r"[/\\]", thread.cwd.rstrip("/\\"))[-1]),
                "status": status,
                "evidence": evidence,
                "model": text(thread.model),
                "effort": text(thread.reasoning_effort),
                "updated": timestamp(thread.updated_at),
                "origin": "cloud",
            })
        return cards
