"""Read Codex thread metadata and lifecycle evidence on the local machine."""

import json
import os
import queue
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path, PureWindowsPath
from typing import NamedTuple, Optional


RECENT_SECONDS = 12 * 60 * 60
TAIL_BYTES = 2 * 1024 * 1024
THREAD_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
WINDOWS_EXTENDED_PREFIX = "\\\\?\\"
WINDOWS_EXTENDED_UNC = WINDOWS_EXTENDED_PREFIX + "UNC\\"


def comparison_path(path):
    """Compare resolved Windows paths without changing how they are opened."""
    if isinstance(path, PureWindowsPath):
        value = str(path)
        if value[:len(WINDOWS_EXTENDED_UNC)].upper() == WINDOWS_EXTENDED_UNC:
            return PureWindowsPath("\\\\" + value[len(WINDOWS_EXTENDED_UNC):])
        if path.drive.startswith(WINDOWS_EXTENDED_PREFIX) and re.fullmatch(
            r"[A-Za-z]:", path.drive[len(WINDOWS_EXTENDED_PREFIX):]
        ):
            return PureWindowsPath(value[len(WINDOWS_EXTENDED_PREFIX):])
    return path


def object_json(raw):
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError):
        return {}
    return value if isinstance(value, dict) else {}


def text(value):
    return " ".join(value.split())[:180] if isinstance(value, str) else ""


def thread_title(value, thread_id):
    title = text(value)
    return "" if title.lower() == thread_id.lower() else title


def untitled(thread_id):
    return f"Sin título · {thread_id[-8:]}"


def subagent(source):
    if isinstance(source, dict):
        return "subagent" in source or "subAgent" in source
    if isinstance(source, str):
        return source.lower() == "subagent" or subagent(object_json(source))
    return False


def timestamp(seconds, milliseconds=None):
    value = milliseconds if type(milliseconds) in (int, float) and milliseconds > 0 else seconds
    if type(value) not in (int, float) or not 0 < value < 10**14:
        return 0
    return value / 1000 if value > 10**11 else value


class RolloutTurn(NamedTuple):
    status: str = ""
    started_at: float = 0
    model: str = ""
    effort: str = ""
    fast: Optional[bool] = None


def fast_tier(value):
    return text(value).lower() in ("priority", "fast", "ultrafast")


def turn_started_at(event, record):
    started = timestamp(event.get("started_at"))
    if started:
        return started
    value = record.get("timestamp")
    if isinstance(value, str):
        try:
            moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if moment.tzinfo is not None:
                return moment.timestamp()
        except (ValueError, OverflowError):
            pass
    return 0


def rollout_blocks(stream):
    """Yield blocks newest first, keeping complete JSONL lines in file order within each block."""
    end = stream.seek(0, os.SEEK_END)
    discard_tail = True
    fragments = []
    while end:
        start = max(0, end - TAIL_BYTES)
        size = end - start
        stream.seek(start)
        block = stream.read(size)
        if len(block) != size:
            raise OSError("Rollout changed while reading")
        end = start
        lines = block.split(b"\n")
        if len(lines) == 1:
            if not discard_tail:
                fragments.append(block)
                if not start:
                    yield [b"".join(reversed(fragments))]
            continue
        if discard_tail:
            lines.pop()
            discard_tail = False
        elif fragments:
            fragments.append(lines[-1])
            lines[-1] = b"".join(reversed(fragments))
        fragments = [lines.pop(0)] if start else []
        yield lines


def rollout_block_status(lines, thread_id):
    turn, state = None, RolloutTurn()
    for line in lines:
        if not any(marker in line for marker in (b"task_", b"turn_", b"thread_settings_applied")):
            continue
        record = object_json(line)
        event = record.get("payload")
        if not isinstance(event, dict):
            continue
        record_type = record.get("type")
        if record_type == "turn_context":
            state = state._replace(model=text(event.get("model")), effort=text(event.get("effort")))
            if "service_tier" in event:
                state = state._replace(fast=fast_tier(event["service_tier"]))
            continue
        if record_type != "event_msg":
            continue
        kind = event.get("type")
        if kind == "thread_settings_applied":
            owner, settings = event.get("thread_id"), event.get("thread_settings")
            if isinstance(settings, dict) and (not owner or owner == thread_id):
                state = state._replace(
                    model=text(settings.get("model")),
                    effort=text(settings.get("reasoning_effort")),
                    fast=fast_tier(settings.get("service_tier")),
                )
            continue
        turn_id = event.get("turn_id")
        if kind in ("task_started", "turn_started"):
            turn = turn_id
            state = state._replace(status="open", started_at=turn_started_at(event, record))
        elif not (turn and turn_id and turn != turn_id):
            if kind in ("task_complete", "turn_complete"):
                state = state._replace(status="error" if event.get("error") else "finished", started_at=0)
            elif kind == "turn_aborted":
                state = state._replace(status="interrupted", started_at=0)
    return state


def rollout_status(path, thread_id=None):
    """Read older blocks only when the recent records lack a turn status."""
    latest = RolloutTurn()
    try:
        with path.open("rb") as stream:
            for lines in rollout_blocks(stream):
                block = rollout_block_status(lines, thread_id)
                latest = block._replace(
                    model=latest.model or block.model,
                    effort=latest.effort if latest.model else block.effort,
                    fast=latest.fast if latest.fast is not None else block.fast,
                )
                if latest.status:
                    break
    except OSError:
        return None
    return latest if latest != RolloutTurn() else None


def rollout_processes(paths):
    if not paths or sys.platform != "win32":
        return {}
    import winplat

    return winplat.codex_rollout_processes(paths)


class LocalSessions:
    def __init__(self, home):
        self.home = Path(home).expanduser().resolve()
        self.sessions_dir = self.home / "sessions"
        self.sessions_boundary = comparison_path(self.sessions_dir)
        self.title_version = None
        self.titles = {}
        self.rollouts = {}
        self.scan_at = 0
        self.statuses = {}

    def session_titles(self):
        index = self.home / "session_index.jsonl"
        try:
            stat = index.stat()
            version = (stat.st_mtime_ns, stat.st_size)
            if version != self.title_version:
                titles = {}
                with index.open("rb") as stream:
                    for line in stream:
                        entry = object_json(line)
                        thread_id = entry.get("id")
                        name = text(entry.get("thread_name"))
                        if isinstance(thread_id, str) and name:
                            titles[thread_id] = name
                self.title_version, self.titles = version, titles
        except OSError:
            self.title_version, self.titles = None, {}
        return self.titles

    def indexed_threads(self, since):
        candidates = [
            path for path in self.home.glob("state_*.sqlite")
            if path.stem.split("_")[-1].isdigit()
        ]
        if not candidates:
            return None
        path = max(candidates, key=lambda p: int(p.stem.split("_")[-1]))
        try:
            connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)
            try:
                connection.row_factory = sqlite3.Row
                cols = {row["name"] for row in connection.execute("PRAGMA table_info(threads)")}
                if not {"id", "updated_at", "archived"}.issubset(cols):
                    return None
                fields = ("id", "title", "cwd", "source", "rollout_path", "updated_at", "updated_at_ms",
                          "model", "reasoning_effort")
                select = ", ".join(field if field in cols else "NULL AS " + field for field in fields)
                order = "COALESCE(NULLIF(updated_at_ms, 0), updated_at * 1000)" if "updated_at_ms" in cols else "updated_at"
                return [
                    dict(row) for row in connection.execute(
                        f"SELECT {select} FROM threads WHERE archived = 0 AND {order} >= ? ORDER BY {order} DESC",
                        (since * 1000 if "updated_at_ms" in cols else since,),
                    )
                ]
            finally:
                connection.close()
        except (OSError, sqlite3.Error):
            return None

    def scanned_threads(self, now):
        """Fallback for installations without a compatible index."""
        if now - self.scan_at < 20:
            return self.rollouts.values()
        threads = {}
        for path in self.sessions_dir.glob("*/*/*/rollout-*.jsonl"):
            match = THREAD_ID.search(path.stem)
            if not match:
                continue
            try:
                updated = path.stat().st_mtime
                if updated < now - RECENT_SECONDS or not comparison_path(path.resolve()).is_relative_to(
                    self.sessions_boundary
                ):
                    continue
                with path.open("rb") as stream:
                    header = object_json(stream.readline(TAIL_BYTES))
            except OSError:
                continue
            meta = header.get("payload")
            if header.get("type") != "session_meta" or not isinstance(meta, dict):
                continue
            thread_id = match.group()
            if meta.get("id") != thread_id:
                continue
            threads[thread_id] = dict(id=thread_id, rollout_path=str(path), cwd=meta.get("cwd"),
                                      source=meta.get("source"), updated_at=updated)
        self.scan_at, self.rollouts = now, threads
        return threads.values()

    def evidence(self, raw_path, thread_id):
        if not isinstance(raw_path, str) or not raw_path:
            return None
        try:
            path = Path(raw_path)
            if not path.is_absolute():
                path = self.home / path
            path = path.resolve()
            if (not comparison_path(path).is_relative_to(self.sessions_boundary) or not path.name.startswith("rollout-")
                    or not path.name.endswith(thread_id + ".jsonl")):
                return None
            stat = path.stat()
        except (OSError, RuntimeError, ValueError):
            return None
        version = (stat.st_size, stat.st_mtime_ns)
        old = self.statuses.get(thread_id)
        if not old or old[:2] != (path, version):
            old = (path, version, rollout_status(path, thread_id))
            self.statuses[thread_id] = old
        return path, old[2]

    def thread_evidence(self, thread_id, stored_path, live_path, now):
        found = self.evidence(stored_path, thread_id) or self.evidence(live_path, thread_id)
        if found is None:
            # The index can still point to a rollout from a previous location.
            self.scanned_threads(now)
            row = self.rollouts.get(thread_id, {})
            found = self.evidence(row.get("rollout_path"), thread_id)
        return found or (None, None)

    def snapshot(self, live, now=None):
        now = time.time() if now is None else now
        recent = self.indexed_threads(now - RECENT_SECONDS)
        if recent is None:
            recent = self.scanned_threads(now)
        titles = self.session_titles()
        threads = {
            row["id"]: row for row in recent
            if isinstance(row["id"], str) and THREAD_ID.fullmatch(row["id"]) and not subagent(row.get("source"))
        }
        for thread_id, row in live.items():
            if not row.get("parentThreadId") and not subagent(row.get("source")):
                threads.setdefault(thread_id, {})
        self.statuses = {key: value for key, value in self.statuses.items() if key in threads}
        cards = []
        open_turns = {}
        for thread_id, stored in threads.items():
            runtime = live.get(thread_id, {})
            if runtime and (runtime.get("parentThreadId") or subagent(runtime.get("source"))):
                continue
            log, recorded = self.thread_evidence(thread_id, stored.get("rollout_path"), runtime.get("path"), now)
            status, evidence = card_status(runtime.get("status"), recorded.status if recorded else None)
            if status == "unknown":
                if log is None:
                    evidence = "local_log_missing"
                elif not recorded or not recorded.status:
                    evidence = "local_turn_missing"
                elif recorded.status == "open" and not recorded.started_at:
                    evidence = "local_start_missing"
            cwd = runtime.get("cwd") or stored.get("cwd")
            project = text(re.split(r"[/\\]", cwd.rstrip("/\\"))[-1]) if isinstance(cwd, str) else ""
            title = (
                thread_title(runtime.get("name"), thread_id)
                or thread_title(titles.get(thread_id), thread_id)
                or thread_title(stored.get("title"), thread_id)
                or untitled(thread_id)
            )
            if text(runtime.get("model")):
                model, effort = text(runtime["model"]), text(runtime.get("reasoningEffort"))
            elif recorded and recorded.model:
                model, effort = recorded.model, recorded.effort
            else:
                model, effort = text(stored.get("model")), text(stored.get("reasoning_effort"))
            card = {
                "id": thread_id,
                "title": title,
                "project": project,
                "status": status,
                "evidence": evidence,
                "model": model,
                "effort": effort,
                "fast": bool(recorded and recorded.fast),
                "updated": max(timestamp(runtime.get("updatedAt")),
                               timestamp(stored.get("updated_at"), stored.get("updated_at_ms"))),
            }
            if status == "unknown" and recorded and recorded.status == "open" and recorded.started_at:
                open_turns[log] = (recorded.started_at, card)
            cards.append(card)
        # A Codex process can reopen an old rollout while idle. Require the
        # recorded turn to have started during a process that still holds it.
        for log, starts in rollout_processes(open_turns).items():
            started, card = open_turns[log]
            if any(0 < process_start <= started + 1 for process_start in starts):
                card.update(status="working", evidence="local_process")
        return sorted(cards, key=lambda card: card["updated"], reverse=True)


def card_status(runtime, recorded):
    runtime = runtime if isinstance(runtime, dict) else {}
    kind = runtime.get("type")
    if kind == "active":
        flags = runtime.get("activeFlags") or []
        if "waitingOnApproval" in flags:
            return "waiting", "approval"
        if "waitingOnUserInput" in flags:
            return "waiting", "input"
        return "working", "runtime"
    if kind == "systemError":
        return "error", "runtime"
    if recorded in ("finished", "interrupted", "error"):
        return recorded, "recorded"
    if kind == "idle":
        return "idle", "runtime"
    return "unknown", "open" if recorded == "open" else "unavailable"


class LiveCodex:
    """Read metadata through the official proxy to an existing local daemon."""

    def __init__(self, home):
        self.socket = Path(home) / "app-server-control" / "app-server-control.sock"
        self.process = None
        self.replies = None
        self.next_id = 0
        self.retry_at = 0
        self.reason = None

    def close(self):
        process, self.process = self.process, None
        if process is not None:
            try:
                process.kill()
                process.wait(timeout=1)
            except (OSError, subprocess.SubprocessError):
                pass
            try:
                process.stdin.close()
            except OSError:
                pass

    @staticmethod
    def receive(process, replies):
        with process.stdout:
            for line in process.stdout:
                response = object_json(line)
                if type(response.get("id")) is int and ("result" in response or "error" in response):
                    replies.put(response)
        replies.put(None)

    def send(self, method, params=None, notify=False):
        message = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        if not notify:
            self.next_id += 1
            message["id"] = self.next_id
        self.process.stdin.write((json.dumps(message) + "\n").encode())
        self.process.stdin.flush()
        return self.next_id

    def read(self, ids):
        result = {}
        deadline = time.monotonic() + 3
        while ids:
            response = self.replies.get(timeout=max(0, deadline - time.monotonic()))
            if response is None:
                raise OSError("Codex proxy closed")
            request_id = response["id"]
            if request_id in ids:
                ids.remove(request_id)
                result[request_id] = response.get("result")
        return result

    def request(self, method, params=None):
        request_id = self.send(method, params)
        response = self.read({request_id})[request_id]
        if not isinstance(response, dict):
            raise OSError(f"Codex rejected {method}")
        return response

    def connect(self):
        if not os.path.lexists(self.socket):
            self.reason = "socket_missing"
            return False
        binary = shutil.which("codex")
        if not binary:
            self.reason = "cli_missing"
            return False
        command = [binary]
        if sys.platform == "win32":
            import winplat
            command = winplat.npm_shim(binary)
        self.process = subprocess.Popen(
            command + ["app-server", "proxy", "--sock", str(self.socket)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.replies = queue.Queue()
        threading.Thread(target=self.receive, args=(self.process, self.replies), daemon=True).start()
        self.request("initialize", {"clientInfo": {"name": "spyhop", "version": "1.0.0"}})
        self.send("initialized", notify=True)
        return True

    def snapshot(self):
        if time.monotonic() < self.retry_at:
            return None
        try:
            if self.process is None and not self.connect():
                self.retry_at = time.monotonic() + 10
                return None
            data = self.request("thread/loaded/list", {})["data"]
            if not isinstance(data, list):
                raise ValueError("Invalid loaded thread list")
            ids = [
                self.send("thread/read", {"threadId": key, "includeTurns": False})
                for key in dict.fromkeys(key for key in data if isinstance(key, str))
                if THREAD_ID.fullmatch(key)
            ]
            threads = {}
            for value in self.read(set(ids)).values():
                thread = value.get("thread") if isinstance(value, dict) else None
                if not isinstance(thread, dict):
                    continue
                thread_id = thread.get("id")
                if isinstance(thread_id, str) and THREAD_ID.fullmatch(thread_id):
                    # Ignore previews and any message content returned by Codex.
                    keys = ("name", "status", "cwd", "path", "updatedAt", "source", "parentThreadId",
                            "model", "reasoningEffort")
                    threads[thread_id] = {key: thread.get(key) for key in keys}
            self.reason = None
            return threads
        except (OSError, ValueError, KeyError, queue.Empty):
            self.close()
            self.reason = "proxy_failed"
            self.retry_at = time.monotonic() + 10
            return None
