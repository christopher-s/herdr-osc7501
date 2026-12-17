"""Report Hermes status with OSC 7501 so Herdr lists it as an agent.

Herdr's agents list only includes a terminal whose program speaks OSC 7501.
Claude Code does. Hermes did not, so a session in a Herdr pane stayed a shell.

Interactive Hermes runs the turn in the gateway, which has no terminal. Hooks
there cannot reach the pane. The CLI process owns the tty, so this plugin
emits from the CLI's turn and approval calls, and still uses lifecycle hooks
for in-process runs (one-shot, no gateway).
"""

from __future__ import annotations

import base64
import json
import os
import re
import sys
import threading
import time
import unicodedata

_APP = "hermes"
_INTERACTIVE = {"cli", "tui", "desktop"}
_SKIP_ARGV = {"gateway", "serve", "dashboard", "proxy", "cron", "server"}
_KIND = {
    "approval": "permission",
    "sudo": "auth",
    "clarify": "question",
    "permission": "permission",
    "question": "question",
    "auth": "auth",
}
_MSG = {
    "permission": "Waiting for approval",
    "question": "Waiting for an answer",
    "auth": "Waiting to sign in",
}
# Longer approval commands read better as their human description; the CLI
# itself switches to a "view" choice at 70 characters.
_LONG_COMMAND = 70
_MSG_LIMIT = 120
_WRAP = "_herdr_osc7501"
_last: tuple[str, str, str, str] | None = None
_title_lock = threading.RLock()
_active_state = None
_active_cli = None
_last_title: str | None = None

# --- Vitals sidecar (contract v1) -----------------------------------------
# One JSON file per hc terminal under ~/.config/herdr-app/data/hermes-vitals/,
# named by $HC_TERMINAL_ID. Herdr mods read the directory; the file is the
# whole contract. Gated, throttled, and fail-open: nothing here may ever
# break a turn.
_VITALS_MIN_INTERVAL = 0.5
_VITALS_SEGMENT = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")
# Snapshot keys we copy, in the CLI's real spellings (values and labels).
_VITALS_FIELDS = (
    "model_name", "model_short", "duration", "session_title",
    "prompt_elapsed", "idle_since", "context_tokens", "context_length",
    "context_percent", "context_estimated", "compressions",
    "active_background_tasks", "active_background_processes",
    "active_background_subagents", "battery_label", "focus_label",
    "git_branch", "goal_active", "goal_turns_used", "goal_max_turns",
    "session_input_tokens", "session_output_tokens",
    "session_cache_read_tokens", "session_cache_write_tokens",
    "session_prompt_tokens", "session_completion_tokens",
    "session_total_tokens", "session_api_calls",
    "cache_hit_pct", "cache_hit_label", "avg_latency", "avg_latency_label",
    "avg_velocity", "avg_velocity_label",
)
_vitals_dir_override: str | None = None
_vitals_last_write = 0.0
_vitals_last_payload: dict | None = None
_vitals_own_path: str | None = None

# --- Busy flip: OSC 7501 follows live background work ----------------------
# While the CLI waits at its prompt, background subagents, processes and /bg
# tasks can still be running. The Herdr agents list reads only OSC 7501, so
# the resting state would claim idle. This layer re-uses the heartbeat's
# already-built status-bar snapshot (its active_background_* counters, fed by
# the CLI's own caches) and flips the emitted state between idle/done and
# working with no msg, never touching a turn's own states.
_BUSY_FIELDS = ("active_background_tasks", "active_background_processes",
                "active_background_subagents")
_busy_synthetic = False
_busy_closing = False


def _busy_flip_from_snapshot(snapshot) -> None:
    """Flip idle/done -> working while background work runs, back on drain.

    Ownership is tracked with a single flag: set only when our own emit moved
    the state, cleared by every natural emit. A turn's working, blocked, error
    and clear are never overwritten; a natural working is never reverted. Once
    the quit path cleared the record, nothing here may emit again.
    """
    global _busy_synthetic
    if _busy_closing or not isinstance(snapshot, dict):
        return
    busy = False
    for key in _BUSY_FIELDS:
        try:
            value = snapshot.get(key)
        except Exception:
            value = None
        if isinstance(value, (int, float)) and value > 0:
            busy = True
    if busy:
        if _busy_synthetic and _last is not None and _last[0] == "working":
            return  # already ours: idempotent
        if _last is None or _last[0] in ("idle", "done"):
            _emit("working")
            if _last is not None and _last[0] == "working":
                # _emit cleared the flag on success: re-assert ownership only
                # when the state really moved (a failed write leaves it clear).
                _busy_synthetic = True
    else:
        if _busy_synthetic and _last is not None and _last[0] == "working":
            _emit("idle")
            _busy_synthetic = False


def _busy_tick_cli(cli) -> None:
    """Build the CLI's own status-bar snapshot and run the flip from it.

    The registered per-class originals serve the wrapped classes; an
    unregistered CLI (its module imported after the wrap, or a plain
    stand-in) falls back to its own method. Fail-open throughout: any miss
    or raise leaves the emitted state untouched.
    """
    build = None
    try:
        build = next(
            (orig for cls, orig in _vitals_orig_snapshot.items()
             if isinstance(cli, cls)), None)
    except Exception:
        build = None
    if build is None:
        build = getattr(cli, "_get_status_bar_snapshot", None)
        if not callable(build):
            return
        try:
            snapshot = build()
        except Exception:
            return
    else:
        try:
            snapshot = build(cli)
        except Exception:
            return
    _busy_flip_from_snapshot(snapshot)


def _busy_tick(tasks: int, processes: int, subagents: int) -> None:
    """Test and direct-integration entry: the flip from raw counters."""
    _busy_flip_from_snapshot({
        "active_background_tasks": tasks,
        "active_background_processes": processes,
        "active_background_subagents": subagents,
    })


def _reset_busy_flip_for_tests() -> None:
    global _busy_synthetic, _busy_closing, _last
    _busy_synthetic = False
    _busy_closing = False
    _last = None
_vitals_orig_snapshot: dict = {}
_vitals_in_sample = False
_suppress_hints = False
_suppress_fields = False
_suppress_window = False
_vitals_thread = None
# Remove complete CSI and OSC/DCS strings before stripping individual controls.
_TERMINAL_ESCAPE = re.compile(
    r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]"
    r"|(?:\x1b\]|\x9d|\x1b[P^_]|[\x90\x98\x9e\x9f])[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c|$)"
    r"|\x1b[ -/]*[@-Z\\-_]"
)


def _title_text(title) -> str:
    if not isinstance(title, str):
        return "Hermes"
    text = _TERMINAL_ESCAPE.sub("", title)
    text = "".join(" " if c.isspace() else c for c in text
                   if c.isspace() or unicodedata.category(c) not in {"Cc", "Cf", "Cs"})
    return " ".join(text.split())[:256] or "Hermes"


def _message_text(text, limit=_MSG_LIMIT) -> str | None:
    """First sanitized line of ``text`` for msg=, or None when nothing usable remains."""
    if not isinstance(text, str):
        return None
    stripped = _TERMINAL_ESCAPE.sub("", text)
    line = next((part for part in stripped.splitlines() if part.strip()), "")
    line = "".join(" " if c.isspace() else c for c in line
                   if c.isspace() or unicodedata.category(c) not in {"Cc", "Cf", "Cs"})
    line = " ".join(line.split())
    return line[:limit] or None


# --- Activity: bounded canonical reads over an already-live connection -----

def _activity_identity(cli) -> tuple | None:
    try:
        conn = cli._session_db.connection
        sid = cli.session_id
        state = conn.states.get(sid)
        profile = state.info.get("profile_id") if state else None
        if not isinstance(sid, str) or not sid or not isinstance(profile, str) or not profile:
            return None
        return (id(cli), id(conn), profile, sid, conn.epoch, _activity_incarnation)
    except (AttributeError, TypeError):
        return None


def _activity_parse_interest(text: str, term: str, now: float) -> dict | None:
    try:
        if not re.fullmatch(r"t[0-9a-z]+", term) or len(text.encode("utf-8")) > 4096:
            return None
        value = json.loads(text)
        expiry = value.get("expires_at")
        if (value.get("v") != 1 or value.get("term") != term
                or not isinstance(value.get("request_id"), str) or not 0 < len(value["request_id"]) <= 128
                or type(expiry) not in (int, float) or not now < expiry <= now + 8):
            return None
        generation = value.get("expected_generation")
        if generation is not None and (not isinstance(generation, str) or len(generation) > 128):
            return None
        selected = value.get("selected")
        if selected is not None and (not isinstance(selected, dict)
                or selected.get("kind") not in {"subagent", "process"}
                or not isinstance(selected.get("id"), str) or not 0 < len(selected["id"]) <= 256):
            return None
        return value
    except (ValueError, TypeError, AttributeError, UnicodeError):
        return None


def _activity_read_live(connection, identity: tuple, interest: dict, method: str,
                        params: dict, timeout: float = 1.0) -> dict:
    import asyncio
    deadline = time.monotonic() + min(timeout, 1.0)
    live = getattr(connection, "_live", None)
    loop = getattr(connection, "loop", None)

    def valid():
        return (_activity_identity(_active_cli) == identity
                and getattr(connection, "_live", None) is live and live is not None
                and time.time() < interest["expires_at"] and time.monotonic() < deadline
                and (_activity_binding is None or _activity_current(identity, interest)))

    if loop is None or not loop.is_running() or not valid():
        raise RuntimeError("unavailable")

    async def read():
        if not valid():
            raise RuntimeError("unavailable")
        remaining = deadline - time.monotonic()
        async with asyncio.timeout(remaining):
            assert live is not None
            result = await live[0].rpc(method, _timeout=remaining, **params)
        if not valid():
            raise RuntimeError("unavailable")
        return result

    coro = read()
    try:
        future = asyncio.run_coroutine_threadsafe(coro, loop)
    except Exception:
        coro.close()
        raise RuntimeError("unavailable") from None
    try:
        return future.result(max(0, deadline - time.monotonic()))
    except Exception:
        future.cancel()
        raise


def _activity_live_state(value) -> str | None:
    state = str(value or "unknown").lower().replace("-", "_")
    if state in {"succeeded", "failed", "interrupted", "cancelled", "canceled", "completed", "done", "waiting_to_resume"}:
        return None
    return state if state in {"pending", "starting", "running", "cancel_requested"} else "unknown"


def _activity_lines(text: str) -> tuple[list[str], bool]:
    if not isinstance(text, str):
        return [], False
    raw = text.encode("utf-8", "replace")
    bounded = raw[-16384:].decode("utf-8", "ignore")
    parts = bounded.splitlines()
    lines = [_message_text(line, 240) or "" for line in parts[-16:]]
    return lines, len(raw) > 16384 or len(parts) > 16 or any(len(line) > 240 for line in parts[-16:])


def _activity_collect(connection, identity: tuple, interest: dict, previous: dict | None, now: float) -> dict:
    if identity is None:
        raise RuntimeError("unavailable")
    result: dict = dict(v=1, term=interest["term"], request_id=interest["request_id"],
                  profile_id=identity[2], session_id=identity[3], checked_at=now, detail=None)
    selected_output = ([], False)
    same = previous and (previous.get("profile_id"), previous.get("session_id")) == identity[2:4]
    for section, method, key in [("subagents", "subagent.list", "subagent_id"), ("processes", "process.list", "session_id")]:
        try:
            reply = _activity_read_live(connection, identity, interest, method, {"session_id": identity[3]})
            raw = reply.get(section)
            if not isinstance(raw, list):
                raise ValueError("malformed_reply")
            rows = []
            seen = set()
            for r in raw:
                if not isinstance(r, dict) or not isinstance(r.get(key), str) or not r[key] or r[key] in seen:
                    continue
                if section == "subagents":
                    state = _activity_live_state(r.get("status"))
                    if state is None:
                        continue
                    row = dict(id=r[key], parent_id=r.get("parent_id") if isinstance(r.get("parent_id"), str) else None,
                               goal=_message_text(r.get("goal"), 240) or "", state=state,
                               model=_message_text(r.get("model"), 240), started_at=r.get("started_at"),
                               tool_count=r.get("tool_count"), last_tool=_message_text(r.get("last_tool"), 240))
                else:
                    if r.get("status") != "running":
                        continue
                    selection = interest.get("selected")
                    if selection and selection == {"kind": "process", "id": r[key]}:
                        selected_output = _activity_lines(r.get("output_tail", ""))
                    lines = []
                    row = dict(id=r[key], command=_message_text(r.get("command"), 240) or "", state="running",
                               started_epoch=r.get("started_epoch"), exit_code=r.get("exit_code"),
                               exited_at=r.get("exited_at"), completion_reason=r.get("completion_reason"), output_lines=lines)
                rows.append(row)
                seen.add(r[key])
                if len(rows) == 101:
                    break
            result[section] = dict(status="ok", rows=rows[:100], truncated=len(rows) > 100)
        except Exception as exc:
            old = previous.get(section, {}) if same and previous else {}
            result[section] = dict(status="unsupported" if str(exc) == "unsupported_projection" else "unavailable",
                                   rows=old.get("rows", []), truncated=old.get("truncated", False))
    selected = interest.get("selected")
    if selected:
        section = "subagents" if selected["kind"] == "subagent" else "processes"
        row = next((r for r in result[section]["rows"] if r["id"] == selected["id"]), None)
        detail = dict(kind=selected["kind"], id=selected["id"], status="unavailable", lines=[], truncated=False)
        if row and result[section]["status"] == "ok":
            try:
                if section == "subagents":
                    tail = _activity_read_live(connection, identity, interest, "subagent.tail",
                                               dict(session_id=identity[3], subagent_id=selected["id"]))
                    if tail.get("available"):
                        detail["lines"], detail["truncated"] = _activity_lines(tail.get("text", ""))
                        detail["truncated"] |= bool(tail.get("truncated"))
                        detail["status"] = "ok"
                else:
                    detail.update(status="ok", lines=selected_output[0], truncated=selected_output[1])
            except Exception:
                pass
        result["detail"] = detail
    if _activity_identity(_active_cli) != identity:
        raise RuntimeError("identity_changed")
    return result


_activity_incarnation = 0
_activity_lock = threading.RLock()
_activity_thread = None
_activity_binding = None
_activity_generation = ""
_activity_previous = None
_activity_last_poll = 0.0
_activity_closed = False
_activity_own_path = None


def _activity_dir() -> str:
    return os.path.join(os.environ.get("HERDR_APP_HOME", os.path.expanduser("~/.config/herdr-app")), "data", "hermes-activity")


def _activity_interest() -> dict | None:
    term = os.environ.get("HC_TERMINAL_ID", "")
    if not re.fullmatch(r"t[0-9a-z]+", term):
        return None
    try:
        with open(os.path.join(_activity_dir(), term + ".interest.json"), encoding="utf-8") as stream:
            return _activity_parse_interest(stream.read(4097), term, time.time())
    except (OSError, UnicodeError):
        return None


def _activity_current(identity, interest) -> bool:
    current = _activity_interest()
    return (not _activity_closed and _activity_identity(_active_cli) == identity
            and current is not None and current["request_id"] == interest["request_id"]
            and current.get("expected_generation") == interest.get("expected_generation")
            and current.get("selected") == interest.get("selected"))


def _activity_publish(snapshot: dict, interest: dict, identity: tuple) -> bool:
    global _activity_previous, _activity_own_path
    import tempfile
    temp = None
    try:
        with _activity_lock:
            if not _activity_current(identity, interest):
                return False
            snapshot = dict(snapshot, generation=_activity_generation)
            snapshot = {**snapshot, **{key: dict(snapshot[key]) for key in ("subagents", "processes")}}
            previous = _activity_previous or {}
            def content(value):
                return {k: v for k, v in value.items() if k not in {"revision", "checked_at"}}
            now = time.time()
            snapshot.update(checked_at=now, revision=previous.get("revision", 0) + 1)
            text = json.dumps(snapshot, ensure_ascii=False, allow_nan=False)
            # Enforce a whole-wire budget even with non-ASCII metadata.
            while len(text.encode("utf-8")) > 262144:
                section = max((snapshot[k] for k in ("subagents", "processes")), key=lambda s: len(s["rows"]))
                if not section["rows"]:
                    return False
                section["rows"] = section["rows"][:-1]
                section["truncated"] = True
                text = json.dumps(snapshot, ensure_ascii=False, allow_nan=False)
            changed = content(snapshot) != content(previous)
            if not changed and now - previous.get("checked_at", 0) < 4:
                return False
            snapshot["revision"] = previous.get("revision", 0) + int(changed)
            text = json.dumps(snapshot, ensure_ascii=False, allow_nan=False)
            directory = _activity_dir()
            os.makedirs(directory, mode=0o700, exist_ok=True)
            fd, temp = tempfile.mkstemp(prefix=".activity-", dir=directory)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(text)
            if not _activity_current(identity, interest):
                return False
            path = os.path.join(directory, interest["term"] + ".json")
            with _activity_file_lock(directory, interest["term"]):
                if not _activity_current(identity, interest):
                    return False
                os.replace(temp, path)
            temp = None
            _activity_previous = snapshot
            _activity_own_path = path
            return True
    except (OSError, ValueError, TypeError):
        return False
    finally:
        if temp:
            try:
                os.unlink(temp)
            except OSError:
                pass


def _activity_worker(cli, interest: dict, identity: tuple) -> None:
    try:
        if not _activity_current(identity, interest):
            return
        previous = _activity_previous
        if interest.get("expected_generation") != _activity_generation:
            snapshot = dict(v=1, term=interest["term"], request_id=interest["request_id"],
                            profile_id=identity[2], session_id=identity[3], detail=None,
                            subagents=dict(status="updating", rows=[], truncated=False),
                            processes=dict(status="updating", rows=[], truncated=False))
        else:
            snapshot = _activity_collect(cli._session_db.connection, identity, interest, previous, time.time())
        _activity_publish(snapshot, interest, identity)
    except Exception:
        pass  # Activity can never break status reporting or a turn.


def _activity_tick(cli, now: float | None = None) -> None:
    global _activity_thread, _activity_binding, _activity_generation, _activity_previous, _activity_last_poll
    with _activity_lock:
        if _activity_closed or (_activity_thread is not None and _activity_thread.is_alive()):
            return
        identity = _activity_identity(cli)
        if identity is None:
            return
        if identity != _activity_binding:
            _activity_binding = identity
            _activity_generation = os.urandom(16).hex()
            _activity_previous = None
            _activity_last_poll = 0
        interest = _activity_interest()
        if interest is None:
            return
        now = time.time() if now is None else now
        # A first lease for a new interest (no generation learned yet, or a new
        # one) starts the handshake: respond immediately instead of waiting out
        # the steady poll throttle, so the panel's first content is fast.
        first_for_interest = (interest.get("expected_generation") is None
                              or interest.get("expected_generation") != _activity_generation)
        # While a valid lease is held the panel is watching the folder: tick
        # faster (1s) so a new row reaches the snapshot in half the time. The
        # worker still bails instantly when the lease dies.
        throttle = 1 if interest.get("expected_generation") == _activity_generation else 2
        if now - _activity_last_poll < throttle and not first_for_interest:
            return
        _activity_last_poll = now
        _activity_thread = threading.Thread(target=_activity_worker, args=(cli, interest, identity),
                                            name="herdr-activity", daemon=True)
        _activity_thread.start()


def _activity_file_lock(directory, term):
    from contextlib import contextmanager
    import fcntl
    @contextmanager
    def locked():
        fd = os.open(os.path.join(directory, "." + term + ".lock"), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)
    return locked()


def _activity_cleanup() -> None:
    global _activity_closed, _activity_generation, _activity_previous
    with _activity_lock:
        _activity_closed = True
        owned_generation = _activity_generation
        _activity_generation = ""
        _activity_previous = None
        if _activity_own_path:
            try:
                directory, filename = os.path.split(_activity_own_path)
                with _activity_file_lock(directory, filename[:-5]):
                    with open(_activity_own_path, encoding="utf-8") as stream:
                        current = json.load(stream)
                    if current.get("generation") == owned_generation:
                        os.unlink(_activity_own_path)
            except (OSError, ValueError, AttributeError):
                pass


def _emit_title(title: str) -> None:
    """Caller holds _title_lock; remember only writes the terminal accepted."""
    global _last_title
    if title == _last_title:
        return
    seq = "\x1b]2;" + title + "\x1b\\"
    if os.environ.get("TMUX"):
        seq = "\x1bPtmux;" + seq.replace("\x1b", "\x1b\x1b") + "\x1b\\"
    if _write(seq.encode("utf-8")):
        _last_title = title
        # The OSC 7501 record mirrors the title: a rename between turns
        # refreshes the record so both channels agree. _emit dedupes on
        # (state, kind, msg, title), so the current state re-emits with
        # the new title. Fail-open: title reporting must not break status.
        try:
            if _last is not None and not _busy_closing:
                state = _last[0]
                _emit(state, kind=_last[1] or None, msg=_last[2] or None)
        except Exception:
            pass


def _publish_state(state) -> None:
    """Never query another session or read messages; state is the CLI's exact snapshot."""
    try:
        with _title_lock:
            if _active_cli is not None:
                # Main creates its agent lazily; the CLI session is authoritative
                # even before the first message constructs a GatewayAgent.
                store = getattr(_active_cli, "_session_db", None)
                conn = getattr(store, "connection", None)
                sid = getattr(_active_cli, "session_id", None)
                if conn is None or not sid or conn.state(sid) is not state:
                    return
            elif state is not _active_state:
                return
            info = getattr(state, "info", {})
            title = info["title"] if isinstance(info, dict) and "title" in info else getattr(state, "title", None)
            _emit_title(_title_text(title))
    except Exception:
        pass  # Display integration must not break a gateway event.


def _bind_title(agent) -> None:
    global _active_state
    try:
        with _title_lock:
            _active_state = agent._state()
            _publish_state(_active_state)
    except Exception:
        pass


def _wrap_connection(mod) -> None:
    cls = getattr(mod, "SessionState", None)
    if cls is None:
        return

    def observe(orig):
        def changed(self, *args, **kwargs):
            result = orig(self, *args, **kwargs)
            _publish_state(self)
            return result
        return changed

    _wrap(cls, "adopt_snapshot", observe)
    _wrap(cls, "apply_event", observe)


def _wrap_cli_titles(mod) -> None:
    cls = getattr(mod, "HermesCLI", None)
    if cls is None:
        return

    def factory(orig):
        def assigned(self, name, value):
            global _active_cli, _active_state
            global _activity_incarnation
            if name in {"session_id", "_session_db"}:
                with _activity_lock:
                    _activity_incarnation += 1
                    result = orig(self, name, value)
            else:
                result = orig(self, name, value)
            if name in {"session_id", "_session_db"}:
                try:
                    with _title_lock:
                        _active_cli = self
                        _active_state = None
                        store = getattr(self, "_session_db", None)
                        conn = getattr(store, "connection", None)
                        sid = getattr(self, "session_id", None)
                        if conn is not None and sid:
                            _publish_state(conn.state(sid))
                except Exception:
                    pass
            return result
        return assigned

    _wrap(cls, "__setattr__", factory)


def _vitals_enabled() -> bool:
    """True only inside an hc terminal with a sane address (t3, devbox/t7)."""
    term = os.environ.get("HC_TERMINAL_ID", "")
    if not term or "/" in term.replace("/", "", 1):
        return False
    return all(_VITALS_SEGMENT.match(part) for part in term.split("/"))


def _vitals_dir() -> str:
    if _vitals_dir_override is not None:
        return _vitals_dir_override
    base = os.environ.get("HERDR_APP_HOME") or os.path.expanduser("~/.config/herdr-app")
    return os.path.join(base, "data", "hermes-vitals")


def _vitals_write(payload: dict) -> str | None:
    """Atomic write of one terminal's vitals file. Fail-open."""
    global _vitals_own_path
    if not _vitals_enabled():
        return None
    try:
        directory = _vitals_dir()
        term = os.environ["HC_TERMINAL_ID"]
        path = os.path.join(directory, f"{term}.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        os.replace(tmp, path)
        _vitals_own_path = path
        return path
    except Exception:
        return None


def _vitals_sample(cli, snapshot=None) -> str | None:
    """Read the CLI's own status snapshot; write when values changed.

    ``snapshot`` is the already-built dict when called from the render wrap;
    callers without one (hook path) supply None and we build it via the
    captured original — never the wrapped method, or we would recurse.
    Cheap path first: inside the throttle window with a known payload, no
    work at all.
    """
    global _vitals_last_write, _vitals_last_payload
    if not _vitals_enabled():
        return None
    now = time.monotonic()
    if _vitals_last_payload is not None and now - _vitals_last_write < _VITALS_MIN_INTERVAL:
        return None
    if snapshot is None:
        build = _vitals_orig_snapshot.get(cli.__class__)
        if build is None:
            return None
        try:
            snapshot = build(cli)
        except Exception:
            return None
    if not isinstance(snapshot, dict):
        return None
    payload = {"v": 1, "term": os.environ["HC_TERMINAL_ID"], "ts": time.time()}
    for key in _VITALS_FIELDS:
        value = snapshot.get(key)
        if value is not None:
            payload[key] = value
    if _vitals_last_payload is not None and payload == _vitals_last_payload:
        return None
    path = _vitals_write(payload)
    if path is not None:
        _vitals_last_write = now
        _vitals_last_payload = payload
    return path


def _vitals_cleanup() -> None:
    """Remove our own vitals file; never raises."""
    global _vitals_own_path
    path, _vitals_own_path = _vitals_own_path, None
    if path:
        try:
            os.unlink(path)
        except Exception:
            pass


def _vitals_reset_for_tests(dirpath=None) -> None:
    """Fresh module state, optional directory override; tests only."""
    global _vitals_dir_override, _vitals_last_write, _vitals_last_payload, _vitals_own_path
    global _vitals_orig_snapshot, _vitals_in_sample
    _vitals_dir_override = str(dirpath) if dirpath is not None else None
    _vitals_last_write = 0.0
    _vitals_last_payload = None
    _vitals_own_path = None
    _vitals_orig_snapshot = {}
    _vitals_in_sample = False


def _wrap_status_bar(mod) -> None:
    """Bind the CLI and sample wherever the bar itself renders from.

    The CLI calls ``_get_status_bar_snapshot`` for every status-bar frame;
    wrapping it captures ``self`` on first render with no timing assumptions
    and samples at exactly the cadence the visible bar shows. The original
    is remembered per class so the hook path can build a snapshot without
    re-entering this wrap. Idempotent; the sample is re-entrancy guarded.
    """
    global _vitals_in_sample
    mixin_cls = None
    for value in vars(mod).values():
        if isinstance(value, type) and hasattr(value, "_get_status_bar_snapshot"):
            mixin_cls = value
            break
    if mixin_cls is None:
        return

    orig = getattr(mixin_cls, "_get_status_bar_snapshot")
    _vitals_orig_snapshot[mixin_cls] = orig

    def factory(orig):
        def snapshot(self, *args, **kwargs):
            result = orig(self, *args, **kwargs)
            global _active_cli, _vitals_in_sample
            _active_cli = self
            if not _vitals_in_sample:
                _vitals_in_sample = True
                try:
                    _vitals_sample(self, snapshot=result)
                except Exception:
                    pass
                finally:
                    _vitals_in_sample = False
            return result
        return snapshot

    _wrap(mixin_cls, "_get_status_bar_snapshot", factory)


def _suppress_footer_hints(layout_mod) -> None:
    """Phase 3: blank the CLI footer under Herdr — the Herdr Vitals bar
    already shows this telemetry. Patches ``hint_pairs`` (right-half key
    hints) to return ``[]`` and the status-bar field set to empty (left
    segments) while ``$HC_TERMINAL_ID`` is set. Idempotent, fail-open.
    """
    global _suppress_hints
    if _suppress_hints or layout_mod is None:
        return
    # NB: no imports here — the module-level `os` is used. A function-local
    # import fires the __import__ hook -> _patch_loaded -> this function;
    # without a pre-import guard that recursed infinitely (2026-11-14).
    if not os.environ.get("HC_TERMINAL_ID"):
        return  # plain terminal: leave the CLI footer untouched

    def hint_factory(orig):
        def hints(cli):
            return []
        hints.__name__ = orig.__name__
        return hints

    _wrap(layout_mod, "hint_pairs", hint_factory)
    _suppress_hints = True


def _vitals_heartbeat() -> None:
    """Sample on a timer while the CLI idles. The footer wrap was the only
    idle-time snapshot caller; phase 3 collapses that window under Herdr,
    so this thread keeps the vitals file fresh (aligned to the writer's
    500 ms throttle; cheap no-op inside the window)."""
    global _vitals_thread
    if _vitals_thread is not None:
        return

    def run() -> None:
        import threading
        import time as _time
        import os as _os

        under_herdr = bool(_os.environ.get("HC_TERMINAL_ID"))
        while True:
            _time.sleep(0.5)
            cli = _active_cli
            if cli is None:
                continue
            try:
                if under_herdr:
                    # backstop: instance attr must stay False even if init
                    # ran before the patch or a resize reset it
                    if getattr(cli, "_status_bar_visible", True):
                        cli._status_bar_visible = False
                # the dict is keyed by the MIXIN class; the live CLI class
                # inherits it — walk the MRO or the lookup silently misses
                build = next(
                    (_vitals_orig_snapshot.get(k) for k in type(cli).__mro__
                     if k in _vitals_orig_snapshot), None)
                if build is not None:
                    snapshot = build(cli)
                    _vitals_sample(cli, snapshot=snapshot)
                    # Busy flip: same snapshot, no extra build. Runs in every
                    # interactive terminal (OSC 7501 works outside Herdr too).
                    _busy_flip_from_snapshot(snapshot)
            except Exception:
                pass
            try:
                _activity_tick(cli)
            except Exception:
                pass

    t = threading.Thread(target=run, name="herdr-vitals-heartbeat", daemon=True)
    t.start()
    _vitals_thread = t


def _suppress_status_bar_window(cli_mod) -> None:
    """Phase 3b: collapse the footer WINDOW under Herdr. Empty fragments
    still occupy a row; ``_status_bar_visible = False`` removes the
    ConditionalContainer from the layout entirely. The instance attribute
    is set at CLI init from ``_status_bar_visible_from_display_config`` —
    patch that (imported from the ``cli`` module at call time) so init
    itself decides False; the heartbeat re-asserts it on the live instance
    as a backstop. Fail-open, Herdr-only. No function-local imports: they
    fire the __import__ hook -> _patch_loaded -> here (infinite recursion,
    2026-11-14); the module-level ``os`` is used instead."""
    global _suppress_window
    if _suppress_window or cli_mod is None:
        return
    if not os.environ.get("HC_TERMINAL_ID"):
        return

    def visible_factory(orig):
        def visible(display_config, *args, **kwargs):
            return False
        visible.__name__ = orig.__name__
        return visible

    if hasattr(cli_mod, "_status_bar_visible_from_display_config"):
        _wrap(cli_mod, "_status_bar_visible_from_display_config", visible_factory)


def _suppress_status_fields(bar_mod) -> None:
    """Empty field set under Herdr: left segments and the cwd/branch tail
    both gate on ``field_set is None``, so an empty frozenset blanks them
    (``display.status_bar.fields: []`` is a no-op in the CLI — only a
    non-empty list customizes). Idempotent, fail-open, Herdr-only."""
    global _suppress_fields
    if _suppress_fields or bar_mod is None:
        return
    if not os.environ.get("HC_TERMINAL_ID"):
        return

    def field_factory(orig):
        def field_set(self, *args, **kwargs):
            return frozenset()
        field_set.__name__ = orig.__name__
        return field_set

    for value in vars(bar_mod).values():
        if isinstance(value, type) and hasattr(value, "_get_status_bar_field_set"):
            _wrap(value, "_get_status_bar_field_set", field_factory)
            _suppress_fields = True


def _platform(kwargs: dict) -> str:
    plat = kwargs.get("platform")
    if isinstance(plat, str) and plat.strip():
        return plat.strip().lower()
    env = os.environ.get("HERMES_PLATFORM") or os.environ.get("HERMES_SESSION_PLATFORM") or ""
    return env.strip().lower()


def _interactive(kwargs: dict) -> bool:
    plat = _platform(kwargs)
    return plat in _INTERACTIVE if plat else True


def _foreground_cli() -> bool:
    argv = [os.path.basename(a).lower() for a in sys.argv[1:]]
    if any(a in _SKIP_ARGV for a in argv):
        return False
    try:
        return os.isatty(0) or os.isatty(1)
    except Exception:
        return False


_TITLE_LIMIT = 192  # OSC 7501 decoded cap; the OSC 2 cap stays 256.


def _title_for_record(title: str | None) -> str | None:
    """Trim the OSC 2 title to the record key's decoded-byte cap."""
    if not isinstance(title, str) or not title:
        return None
    encoded = title.encode("utf-8")
    if len(encoded) <= _TITLE_LIMIT:
        return title
    # decode(ignore) drops a partial trailing UTF-8 sequence and keeps
    # every complete character, so the cut never splits a character.
    return encoded[:_TITLE_LIMIT].decode("utf-8", "ignore")


def sequence(state: str, *, kind: str | None = None, msg: str | None = None) -> str:
    """One OSC 7501 report. Values stay inside the spec's unescaped alphabet."""
    parts = [f"state={state}", f"app={_APP}"]
    if state == "blocked" and kind in ("permission", "question", "auth"):
        parts.append(f"kind={kind}")
    record_title = _title_for_record(_last_title)
    if record_title:
        parts.append(f"title={base64.b64encode(record_title.encode('utf-8')).decode('ascii')}")
    if msg:
        encoded = base64.b64encode(msg.encode("utf-8")).decode("ascii")
        if encoded and len(encoded) <= 2732:
            parts.append(f"msg={encoded}")
    seq = "\x1b]7501;" + ":".join(parts) + "\x1b\\"
    if os.environ.get("TMUX"):
        # tmux swallows unknown OSC unless the sequence is passthrough-wrapped.
        seq = "\x1bPtmux;" + seq.replace("\x1b", "\x1b\x1b") + "\x1b\\"
    return seq


def _write(payload: bytes) -> bool:
    try:
        fd = os.open("/dev/tty", os.O_WRONLY | os.O_NOCTTY)
    except OSError:
        fd = -1
    if fd >= 0:
        try:
            pending = memoryview(payload)
            while pending:
                written = os.write(fd, pending)
                if written <= 0:
                    return False
                pending = pending[written:]
            return True
        except Exception:
            return False
        finally:
            os.close(fd)
    try:
        out = sys.__stdout__
        if out is not None and out.isatty():
            out.write(payload.decode("utf-8"))
            out.flush()
            return True
    except Exception:
        return False
    return False


def _emit(state: str, *, kind: str | None = None, msg: str | None = None) -> None:
    global _last, _busy_synthetic
    key = (state, kind or "", msg or "", _last_title or "")
    if key == _last:
        if state == "working":
            # A natural working that dedupes against our synthetic record
            # still means the turn owns the record now; a later background
            # drain must not flip it to idle mid-turn.
            _busy_synthetic = False
        return
    if _write(sequence(state, kind=kind, msg=msg).encode("ascii")):
        _last = key
        # A natural emit owns the state from here: our synthetic working is
        # released so the turn's lifecycle (blocked, error, done) proceeds
        # without the busy layer fighting it.
        _busy_synthetic = False


def _force_clear() -> None:
    """Always drop the status record. Quit uses os._exit, so this must run on that path."""
    global _last, _active_state, _active_cli, _busy_synthetic, _busy_closing
    with _title_lock:
        _active_state = None
        _active_cli = None
        _last = None
        _busy_synthetic = False
        # Quit must be final: a heartbeat tick racing the clear may not
        # resurrect a working record on a terminal that is going away.
        _busy_closing = True
        try:
            _emit_title("")
        except Exception:
            pass
        _write(sequence("clear").encode("ascii"))


def _clear() -> None:
    """Drop the status record. idle and done survive process exit unless cleared."""
    if _last is None:
        return
    _force_clear()


def _on_exit() -> None:
    try:
        _clear()
    except Exception:
        return
    finally:
        _activity_cleanup()
        _vitals_cleanup()


def _install_exit_clear() -> None:
    import atexit
    import signal

    if getattr(_install_exit_clear, "_done", False):
        return
    atexit.register(_on_exit)

    def _on_hup(signum, _frame):
        _on_exit()
        signal.signal(signum, signal.SIG_DFL)
        os.kill(os.getpid(), signum)

    try:
        signal.signal(signal.SIGHUP, _on_hup)
    except Exception:
        pass
    _install_exit_clear._done = True


def _report(state: str, kwargs: dict, *, kind: str | None = None, msg: str | None = None) -> None:
    try:
        if _interactive(kwargs):
            _emit(state, kind=kind, msg=msg)
    except Exception:
        return


def _on_idle(**kwargs) -> None:
    _report("idle", kwargs)


def _on_working(**kwargs) -> None:
    _report("working", kwargs)


def _on_turn_end(**kwargs) -> None:
    if kwargs.get("interrupted"):
        _report("idle", kwargs)
    elif kwargs.get("failed"):
        _report("error", kwargs)
    else:
        # on_session_end carries no reply text; the CLI wrapper adds the headline.
        _report("done", kwargs)


def _on_blocked(**kwargs) -> None:
    kind = _KIND.get(str(kwargs.get("kind") or "permission"), "permission")
    # Real payloads: pre_approval_request carries command/description,
    # on_human_input_request carries prompt. Anything else stays generic.
    text = None
    command = kwargs.get("command")
    if isinstance(command, str) and len(command) <= _LONG_COMMAND:
        # Sanitize even a short command: a multi-line command would put a
        # control character in msg=, and the spec makes the terminal
        # discard the whole report.
        text = _message_text(command)
    else:
        for key in ("description", "prompt"):
            candidate = _message_text(kwargs.get(key))
            if candidate:
                text = candidate
                break
    _report("blocked", kwargs, kind=kind, msg=text or _MSG.get(kind))


def _finish_from_result(result) -> None:
    if not isinstance(result, dict):
        _emit("done")
        return
    if result.get("interrupted"):
        _emit("idle")
    elif result.get("failed"):
        _emit("error", msg=_message_text(result.get("error")))
    elif result.get("admitted") is False:
        _emit("idle")
    else:
        reply = result.get("pre_transform_response") if result.get("response_transformed") else None
        if not isinstance(reply, str):
            reply = result.get("final_response")
        _emit("done", msg=_message_text(reply))


def _wrap(obj, name: str, factory) -> None:
    current = getattr(obj, name, None)
    if current is None or getattr(current, _WRAP, False):
        return
    wrapped = factory(current)
    setattr(wrapped, _WRAP, True)
    setattr(obj, name, wrapped)


def _wrap_gateway(mod) -> None:
    cls = getattr(mod, "GatewayAgent", None)
    if cls is None:
        return

    # Hermes repoints this property on new/resume/branch, including at construction.
    prop = getattr(cls, "session_id", None)
    if isinstance(prop, property) and prop.fset and not getattr(prop.fset, _WRAP, False):
        setter = prop.fset

        def select(self, value):
            global _active_state
            # Do not hold the lock across the setter: it can wait for a gateway
            # snapshot delivered by another thread running our state observer.
            with _title_lock:
                _active_state = None
            result = setter(self, value)
            _bind_title(self)
            return result

        setattr(select, _WRAP, True)
        setattr(cls, "session_id", property(prop.fget, select, prop.fdel, prop.__doc__))

    def factory(orig):
        def run_conversation(self, *args, **kwargs):
            _bind_title(self)
            _emit("working")
            try:
                result = orig(self, *args, **kwargs)
            except Exception:
                _emit("error")
                raise
            _finish_from_result(result)
            return result
        return run_conversation

    _wrap(cls, "run_conversation", factory)


def _wrap_modals(mod) -> None:
    cls = None
    for value in vars(mod).values():
        if isinstance(value, type) and hasattr(value, "_approval_callback"):
            cls = value
            break
    if cls is None:
        return

    def approval_factory(orig):
        def method(self, command="", description="", **kwargs):
            # A long command reads as its human description; the CLI itself
            # switches to a "view" choice at 70 characters.
            text = command if len(str(command)) <= _LONG_COMMAND else description
            _emit("blocked", kind="permission", msg=_message_text(text) or _MSG["permission"])
            try:
                return orig(self, command, description, **kwargs)
            finally:
                _emit("working")
        return method

    def clarify_factory(orig):
        def method(self, questions=(), **kwargs):
            first = ""
            for question in questions or ():
                if isinstance(question, dict) and question.get("question"):
                    first = str(question["question"])
                    break
            _emit("blocked", kind="question", msg=_message_text(first) or _MSG["question"])
            try:
                return orig(self, questions, **kwargs)
            finally:
                _emit("working")
        return method

    def auth_factory(orig):
        def method(self, *args, **kwargs):
            _emit("blocked", kind="auth", msg=_MSG["auth"])
            try:
                return orig(self, *args, **kwargs)
            finally:
                _emit("working")
        return method

    _wrap(cls, "_approval_callback", approval_factory)
    _wrap(cls, "_clarify_callback", clarify_factory)
    _wrap(cls, "_sudo_password_callback", auth_factory)


def _install_cli_wrap() -> None:
    """Patch the CLI classes once they import. Hooks never see a gateway turn."""
    import builtins

    if getattr(builtins, "_herdr_osc7501_hook", False):
        _patch_loaded()
        return
    orig = builtins.__import__

    def hooked(name, globals=None, locals=None, fromlist=(), level=0):
        mod = orig(name, globals, locals, fromlist, level)
        # __import__('hermes_cli.gateway_agent') may return the package. Look
        # up completed modules by their actual names for every import form.
        _patch_loaded()
        return mod

    builtins.__import__ = hooked
    builtins._herdr_osc7501_hook = True
    _patch_loaded()


def _wrap_cli_exit(mod) -> None:
    """Quit calls these, then os._exit, which skips atexit."""
    if hasattr(mod, "_run_cleanup"):
        def cleanup_factory(orig):
            def _run_cleanup(*args, **kwargs):
                _activity_cleanup()
                _vitals_cleanup()
                _force_clear()
                return orig(*args, **kwargs)
            return _run_cleanup
        _wrap(mod, "_run_cleanup", cleanup_factory)
    cls = getattr(mod, "HermesCLI", None)
    if cls is None:
        for value in vars(mod).values():
            if isinstance(value, type) and hasattr(value, "_print_exit_summary"):
                cls = value
                break
    if cls is None:
        return

    def summary_factory(orig):
        def _print_exit_summary(self, *args, **kwargs):
            try:
                return orig(self, *args, **kwargs)
            finally:
                _force_clear()
        return _print_exit_summary
    _wrap(cls, "_print_exit_summary", summary_factory)


def _patch_loaded() -> None:
    conn = sys.modules.get("hermes_cli.gateway_connection")
    if conn is not None:
        _wrap_connection(conn)
    gw = sys.modules.get("hermes_cli.gateway_agent")
    if gw is not None:
        _wrap_gateway(gw)
    modal = sys.modules.get("hermes_cli.cli_modal_mixin")
    if modal is not None:
        _wrap_modals(modal)
    bar = sys.modules.get("hermes_cli.cli_status_bar_mixin")
    if bar is not None:
        _wrap_status_bar(bar)
    layout = sys.modules.get("hermes_cli.cli_modern_layout")
    if layout is not None:
        _suppress_footer_hints(layout)
        _suppress_status_fields(bar)
    for key in ("cli", "hermes_cli.cli_session_mixin"):
        mod = sys.modules.get(key)
        if mod is not None:
            _wrap_cli_exit(mod)
            _wrap_cli_titles(mod)
            _suppress_status_bar_window(mod)
            _vitals_heartbeat()


def register(ctx) -> None:
    ctx.register_hook("on_session_start", _on_idle)
    ctx.register_hook("on_session_reset", _on_idle)
    ctx.register_hook("pre_llm_call", _on_working)
    ctx.register_hook("pre_approval_request", _on_blocked)
    ctx.register_hook("on_human_input_request", _on_blocked)
    ctx.register_hook("post_approval_response", _on_working)
    ctx.register_hook("on_human_input_resolved", _on_working)
    ctx.register_hook("on_session_end", _on_turn_end)
    ctx.register_hook("agent_loop_stopped", _on_idle)
    if _interactive({}) and _foreground_cli():
        _install_exit_clear()
        _install_cli_wrap()
        _vitals_heartbeat()
        _emit("idle")
