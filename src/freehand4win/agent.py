"""The freehand4win runtime: one ReAct loop; the model decides everything else, including what stays in its context.

A session lives in a directory:
  prompt.md         system prompt; loaded at startup
  config.json       runtime settings for this session
  task.md           task statement in headless mode
  transcript.json   the input items sent to the model, rewritten after every turn; if the model (or person) edits it,
                    that version is what gets sent next (and reverted with the error shown if the API rejects it)
  log/              journal.jsonl, harness.log, outputs/ (full tool outputs), result.md
  .state/           meta.json, transcript.last_good.json, session.lock, trace.jsonl

Standard library only, native Windows.
"""
from __future__ import annotations

import contextlib
import errno
import getpass
import hashlib
import http.client
import json
import os
import random
import re
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import uuid
from pathlib import Path
from typing import Any, Callable, Iterator

try:
    import msvcrt
except ImportError:
    msvcrt = None  # type: ignore[assignment]

from . import __version__
from . import config as _config
from . import providers as _providers
from . import shell as _shell

RETRY_DELAY_S = 0.5
MAX_BACKOFF_S = 30.0
UNPAIRED_RE = re.compile(
    r"`tool_use` ids were found without `tool_result` blocks|No tool output found for function call|"
    r"must be followed by tool messages responding to each|number of function response parts|"
    r"not the same number of function calls and responses",
    re.I,
)
NO_RESULT = "[harness] this tool call has no result: the agent process stopped before it returned"
NON_RETRYABLE_STATUSES = {400, 401, 403, 404, 422}


class Cancelled(Exception):
    """The person stopped the running turn."""


class SessionBusy(RuntimeError):
    """Another freehand4win process currently holds the lock on this session directory."""


def _now() -> float:
    return time.time()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def truncate_middle(text: str, limit: int, full_path: str | None = None) -> str:
    if limit <= 0 or len(text) <= limit:
        return text
    head = limit // 2
    tail = limit - head
    removed = len(text) - head - tail
    where = f"; full output: {full_path}" if full_path else ""
    return text[:head] + f"\n…[{removed} chars truncated{where}]…\n" + text[-tail:]


def _error_detail(body: str) -> str:
    text = (body or "").strip()
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, list) and data:
        data = data[0]
    if isinstance(data, dict):
        inner = data.get("error", data)
        if isinstance(inner, str):
            return inner[:400]
        if isinstance(inner, dict):
            for key in ("message", "detail", "error_description"):
                val = inner.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()[:400]
        if isinstance(data.get("detail"), str):
            return data["detail"].strip()[:400]
    return re.sub(r"\s+", " ", text)[:400] or "no details"


def _is_context_overflow(status: int, body: str) -> bool:
    if status not in (400, 413, 422, 200):
        return False
    return bool(re.search(
        r"context[_ ]?(length|window)|maximum context|prompt is too long|input token count.*exceeds|"
        r"exceeded the model's context size|request too large",
        body, re.I,
    ))


def _rejects_transcript_edit(exc: _providers.APIError) -> bool:
    if exc.status == 400:
        return True
    if exc.status == 422:
        msg = _error_detail(exc.body)
        return bool(re.search(r"\b(?:messages|input)\b", msg, re.I))
    if exc.status == 200:
        msg = _error_detail(exc.body)
        return "no tool call found for function call output" in msg.lower() or bool(UNPAIRED_RE.search(msg))
    return False


def _is_retryable_exc(exc: BaseException) -> bool:
    if isinstance(exc, _providers.StreamCut):
        return True
    if isinstance(exc, _providers.APIError):
        return exc.status in (408, 409, 429, 500, 502, 503, 504, 529)
    if isinstance(exc, (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException, ssl.SSLError)):
        return True
    if isinstance(exc, OSError) and getattr(exc, "errno", None) in (
        errno.ECONNRESET, errno.ECONNREFUSED, errno.ETIMEDOUT, errno.ENETUNREACH, errno.EHOSTUNREACH,
    ):
        return True
    return False


def tool_spec(shell: _shell.Shell, user: str) -> dict[str, Any]:
    """The one tool: shell. Mirrors Freehand's single-tool design, adapted to native Windows."""
    return {
        "name": "shell",
        "description": (
            f"Run a command in {shell.label} as {user} in the session workdir. "
            "Returns combined stdout+stderr and the exit code; the entire process tree is killed after "
            "timeout_s seconds (default from config.json). " + shell.background_hint()
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": f"The {shell.label} command or script to execute."},
                "timeout_s": {"type": "integer", "description": "Seconds before the command process tree is killed."},
                "description": {
                    "type": "string",
                    "description": (
                        "Required: a brief, plain-language description of what this command does in the person's "
                        "language (about 5-12 words). Do not echo the raw command text."
                    ),
                },
            },
            "required": ["command", "description"],
            "additionalProperties": False,
        },
    }


def _invalid_arguments(name: str | None, args: Any) -> str | None:
    if name != "shell":
        return f"unknown tool {name!r}; the only available tool is 'shell'"
    if not isinstance(args, dict):
        return "shell: arguments must be a JSON object; nothing was run"
    if not isinstance(args.get("command"), str):
        return f"shell: missing or invalid 'command' string; nothing was run. Received: {json.dumps(args)[:400]}"
    t = args.get("timeout_s")
    if t is not None and not (isinstance(t, (int, float)) or (isinstance(t, str) and t.strip().isdigit())):
        return "shell: timeout_s must be a number of seconds; nothing was run"
    return None


def _default_prompt_text() -> str:
    return (Path(__file__).resolve().parent / "prompt.md").read_text(encoding="utf-8")


class Agent:
    version = __version__

    def __init__(self, root: Path, workdir: str | Path | None = None) -> None:
        self.h = Path(root).resolve()
        self.log_dir = self.h / "log"
        self.state_dir = self.h / ".state"
        self.out_dir = self.log_dir / "outputs"
        for d in (self.log_dir, self.state_dir, self.out_dir):
            d.mkdir(parents=True, exist_ok=True)

        self.cfg: dict[str, Any] = dict(_config.DEFAULT_SETTINGS)
        if workdir is not None:
            self.cfg["workdir"] = str(Path(workdir).resolve())
        else:
            self.cfg["workdir"] = str(Path.cwd().resolve())

        self.shell: _shell.Shell = _shell.resolve(self.cfg.get("shell"))
        self.provider: Any = _providers.get(self.cfg.get("provider"))
        self.prompt: str = ""
        self.items: list[dict[str, Any]] = []
        self.transcript_sha: str = ""
        self.saved_len: int = 0
        self.saved_bytes: int = 0
        self.edited_pending: bool = False
        self.notes: list[str] = []
        self.state_loaded: bool = False

        try:
            self.user = getpass.getuser()
        except Exception:  # noqa: BLE001
            self.user = "current user"

        self.meta: dict[str, Any] = {
            "turn": 0,
            "t0": _now(),
            "status": "idle",
            "finish_summary": None,
            "model_calls": 0,
            "input_tokens": 0,
            "cached_tokens": 0,
            "cache_write_tokens": 0,
            "output_tokens": 0,
            "reasoning_tokens": 0,
            "cost_usd": 0.0,
            "cost_known": True,
            "last_context_tokens": 0,
            "tool_calls": 0,
            "transcript_edits": 0,
            "transcript_sha": "",
            "transcript_edit_pending": False,
            "version": __version__,
            "session_id": uuid.uuid4().hex,
            "workdir": self.cfg["workdir"],
            "model": self.cfg["model"],
            "provider": self.cfg["provider"],
        }

        self._cancel = threading.Event()
        self._cancel_lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._resp: Any = None
        self._socks: list[socket.socket] = []

        self.observer: Callable[[str, dict[str, Any]], Any] | None = None
        self.log_to_stderr: bool = False

    @property
    def workdir(self) -> str:
        return str(self.cfg.get("workdir") or Path.cwd())

    @property
    def tool_spec(self) -> dict[str, Any]:
        return tool_spec(self.shell, self.user)

    # ---- observability & logging -------------------------------------------------------------------------------- #
    def log(self, msg: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} {msg}"
        with open(self.log_dir / "harness.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
        if self.log_to_stderr:
            print(line, file=sys.stderr, flush=True)
        self.observe("log", message=msg)

    def observe(self, kind: str, **data: Any) -> None:
        if self.observer:
            try:
                self.observer(kind, data)
            except Exception:  # noqa: BLE001
                pass

    def stream_event(self, kind: str, delta: str) -> None:
        self.check_cancel()
        self.observe("stream", event=kind, delta=delta)

    def journal(self, kind: str, **fields: Any) -> None:
        rec = {"ts": round(_now(), 3), "turn": self.meta["turn"], "kind": kind, **fields}
        with open(self.log_dir / "journal.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def trace_request(self, url: str, body: dict[str, Any]) -> None:
        rec = {"ts": round(_now(), 3), "turn": self.meta["turn"], "url": url,
               "model": body.get("model"), "items": len(self.items)}
        with open(self.state_dir / "trace.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    # ---- cancellation from another thread or Ctrl+C ------------------------------------------------------------- #
    def reset_cancel(self) -> None:
        with self._cancel_lock:
            self._cancel.clear()

    def track_socket(self, sock: Any) -> None:
        if sock is None:
            return
        with self._cancel_lock:
            self._socks.append(sock)
            cancelled = self._cancel.is_set()
        if cancelled:
            self._close_socket(sock)

    def set_response(self, resp: Any) -> None:
        with self._cancel_lock:
            self._resp = resp
            if resp is None:
                self._socks.clear()

    @staticmethod
    def _close_socket(sock: Any) -> None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except Exception:  # noqa: BLE001
            pass
        try:
            sock.close()
        except Exception:  # noqa: BLE001
            pass

    def cancel(self) -> None:
        with self._cancel_lock:
            self._cancel.set()
            proc = self._proc
            resp = self._resp
            socks = list(self._socks)
        if proc is not None:
            _shell.kill_tree(proc.pid)
        for sock in socks:
            self._close_socket(sock)
        if resp is not None:
            try:
                resp.close()
            except Exception:  # noqa: BLE001
                pass

    def check_cancel(self) -> None:
        if self._cancel.is_set():
            raise Cancelled()

    def _sleep(self, seconds: float) -> None:
        if self._cancel.wait(seconds):
            raise Cancelled()

    # ---- session locking (Windows msvcrt) ----------------------------------------------------------------------- #
    @contextlib.contextmanager
    def _session_lock(self) -> Iterator[None]:
        if msvcrt is None:
            yield
            return
        self.state_dir.mkdir(parents=True, exist_ok=True)
        lock_path = self.state_dir / "session.lock"
        f = open(lock_path, "a+b")
        try:
            f.seek(0)
            if lock_path.stat().st_size == 0:
                f.write(b"0")
                f.flush()
                f.seek(0)
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise SessionBusy(f"session {self.h.name} is already running in another process") from None
            try:
                yield
            finally:
                try:
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
        finally:
            f.close()

    # ---- config, prompt, transcript persistence ----------------------------------------------------------------- #
    def save_config(self) -> None:
        data = {k: v for k, v in self.cfg.items() if not k.startswith("_")}
        data["_doc"] = _config.SETTINGS_DOC
        _config.write_json(self.h / "config.json", data)

    def load_config(self) -> None:
        p = self.h / "config.json"
        if not p.exists():
            self.save_config()
            return
        try:
            data = json.loads(p.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict):
                raise ValueError("config.json must be a JSON object")
        except Exception as exc:  # noqa: BLE001
            self.notes.append(f"[harness] config.json is not valid JSON ({exc}); previous settings stay in effect.")
            return
        cfg = dict(_config.DEFAULT_SETTINGS)
        cfg["workdir"] = self.cfg.get("workdir") or str(Path.cwd().resolve())
        cfg.update({k: v for k, v in data.items() if not k.startswith("_")})
        self.cfg = cfg

    def load_prompt(self) -> None:
        p = self.h / "prompt.md"
        if not p.exists():
            p.write_text(_default_prompt_text(), encoding="utf-8")
        raw = p.read_text(encoding="utf-8")
        self.prompt = (
            raw.replace("{transcript_path}", str(self.h / "transcript.json"))
            .replace("{image_part}", self.provider.image_hint)
            .replace("{shell}", self.shell.label)
        )

    def save_transcript(self, good: bool = True) -> None:
        self.meta["transcript_edit_pending"] = self.edited_pending
        raw = _config.write_json(self.h / "transcript.json", {"items": self.items})
        self.saved_bytes = len(raw)
        self.transcript_sha = _sha(raw)
        self.saved_len = len(self.items)
        self.meta["transcript_sha"] = self.transcript_sha
        if good and not self.edited_pending:
            shutil.copyfile(self.h / "transcript.json", self.state_dir / "transcript.last_good.json")

    def save_meta(self) -> None:
        self.meta["elapsed_s"] = round(_now() - self.meta["t0"], 1)
        self.meta["model"] = self.cfg.get("model")
        self.meta["provider"] = self.cfg.get("provider")
        self.meta["workdir"] = self.workdir
        _config.write_json(self.state_dir / "meta.json", self.meta)

    def load_state(self) -> bool:
        meta = _config.read_json(self.state_dir / "meta.json", None)
        if not isinstance(meta, dict):
            return False
        self.meta.update(meta)
        self.edited_pending = bool(self.meta.get("transcript_edit_pending"))
        p = self.h / "transcript.json"
        if p.exists():
            raw = p.read_bytes()
            try:
                data = json.loads(raw.decode("utf-8-sig"))
                items = data["items"] if isinstance(data, dict) else data
                if not isinstance(items, list):
                    raise ValueError("transcript items must be a list")
                self.items = items
                self.transcript_sha = _sha(raw)
            except Exception:  # noqa: BLE001
                good = self.state_dir / "transcript.last_good.json"
                if good.exists():
                    self.items = json.loads(good.read_text(encoding="utf-8"))["items"]
                self.transcript_sha = ""
            self.saved_len = len(self.items)
        return True

    def load_transcript_if_edited(self, when: str = "before the call") -> None:
        """Adopt an edited transcript.json. Items appended since the last write (e.g. current turn's tool calls and
        results when edited mid-turn via the shell tool) are kept after the edited items."""
        p = self.h / "transcript.json"
        try:
            raw = p.read_bytes()
        except FileNotFoundError:
            return
        digest = _sha(raw)
        if digest == self.transcript_sha:
            return
        tail = self.items[self.saved_len:]
        try:
            data = json.loads(raw.decode("utf-8-sig"))
            items = data["items"] if isinstance(data, dict) else data
            if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
                raise ValueError('expected {"items": [ {...}, ... ]}')
        except Exception as exc:  # noqa: BLE001
            self.notes.append(
                f"[harness] transcript.json was edited but could not be loaded ({exc}); the previous transcript is used."
            )
            self.transcript_sha = digest
            return
        before = self.saved_len
        self.items = items + tail
        self.transcript_sha = digest
        self.edited_pending = True
        self.meta["transcript_edits"] += 1
        kept = f"; the {len(tail)} items of the current turn were appended after them" if tail else ""
        self.notes.append(f"[harness] loaded your edited transcript.json ({before} -> {len(items)} items{kept}).")
        self.journal("transcript_edit", when=when, items_before=before, items_after=len(items),
                     tail=len(tail), bytes_before=self.saved_bytes, bytes_after=len(raw))
        self.observe("transcript_edit", when=when, before=before, after=len(items),
                     bytes_before=self.saved_bytes, bytes_after=len(raw))

    def append_note(self, text: str) -> None:
        self.items.append(self.provider.note(text))

    def flush_notes(self) -> None:
        if self.notes:
            self.append_note("\n".join(self.notes))
            self.notes = []

    def repair_tool_pairs(self) -> int:
        added = _providers.pair_calls(self.provider, self.items, NO_RESULT)
        if added:
            self.notes.append(
                f"[harness] {added} tool call(s) had no result because the agent stopped before they returned; "
                "each got an error result. Re-run them if still needed."
            )
            self.journal("tool_result_repair", added=added)
            self.save_transcript()
            self.save_meta()
        return added

    # ---- usage accounting & status meter ------------------------------------------------------------------------ #
    def account(self, usage: dict[str, int]) -> None:
        inp = int(usage.get("input") or 0)
        cached = int(usage.get("cached") or 0)
        cache_write = int(usage.get("cache_write") or 0)
        out = int(usage.get("output") or 0)
        reasoning = int(usage.get("reasoning") or 0)
        m = self.meta
        m["model_calls"] += 1
        m["input_tokens"] += inp
        m["cached_tokens"] += cached
        m["cache_write_tokens"] += cache_write
        m["output_tokens"] += out
        m["reasoning_tokens"] += reasoning
        if inp > 0:
            m["last_context_tokens"] = inp
        rates = _config.pricing(self.cfg)
        if rates:
            uncached = max(0, inp - cached - cache_write)
            cost = (
                uncached * float(rates.get("input", 0.0))
                + cached * float(rates.get("cached_input", 0.0))
                + cache_write * float(rates.get("cache_write", rates.get("input", 0.0)))
                + out * float(rates.get("output", 0.0))
            )
            m["cost_usd"] = round(float(m["cost_usd"]) + cost, 6)
        else:
            m["cost_known"] = False

    def status_line(self) -> str:
        m = self.meta
        cost = f" | ${m['cost_usd']:.2f}" if m.get("cost_known", True) else ""
        win = _config.context_window(self.cfg)
        window = f" / {win:,}" if win else ""
        return (
            f"[harness] turn {m['turn']} | context {m['last_context_tokens']:,}{window} tokens | "
            f"total in {m['input_tokens']:,} (cached {m['cached_tokens']:,}) out {m['output_tokens']:,}{cost} | "
            f"{(_now() - m['t0']) / 60:.1f} min elapsed"
        )

    # ---- model call with retries -------------------------------------------------------------------------------- #
    def call_model(self) -> dict[str, Any]:
        env_name = _config.normalize_env_name(self.cfg.get("api_key_env"))
        base = str(self.cfg.get("api_base") or "")
        is_local = _providers._is_loopback(base)
        if not env_name and not is_local and self.cfg.get("preset") != "ollama":
            # Recover gracefully if settings were saved with blank api_key_env while preset's key exists.
            ch = _config.get_channel(self.cfg.get("channel"))
            cand = _config.normalize_env_name((ch or {}).get("api_key_env")) or _config.normalize_env_name(
                (_config.PRESETS.get(str(self.cfg.get("preset") or "")) or {}).get("api_key_env")
            )
            if cand and _config.api_key(cand):
                env_name = cand
        key = _config.api_key(env_name) if env_name else None
        if env_name and not key:
            if not is_local:
                raise _providers.APIError(
                    401,
                    f"Missing API key: set environment variable {env_name} or run `freehand4win login`.",
                )
        max_retries = max(0, int(self.cfg.get("request_max_retries") or 0))
        attempt = 0
        while True:
            self.check_cancel()
            try:
                return self.provider.send(self, key)
            except Cancelled:
                raise
            except Exception as exc:
                self.check_cancel()
                if not _is_retryable_exc(exc) or attempt >= max_retries:
                    if isinstance(exc, _providers.APIError):
                        raise
                    raise _providers.APIError(0, f"{exc.__class__.__name__}: {exc}") from exc
                attempt += 1
                retry_after = getattr(exc, "retry_after", None)
                wait = float(retry_after) if retry_after else min(
                    MAX_BACKOFF_S, RETRY_DELAY_S * (2 ** (attempt - 1)) * random.uniform(0.85, 1.15)
                )
                detail = _error_detail(exc.body) if isinstance(exc, _providers.APIError) else str(exc)
                self.log(f"retrying model call ({attempt}/{max_retries}) in {wait:.1f}s: {detail}")
                self.observe("retry", attempt=attempt, max_retries=max_retries, wait_s=wait, detail=detail)
                self._sleep(wait)

    # ---- the one tool: Windows shell ---------------------------------------------------------------------------- #
    def out_path(self, k: int) -> Path:
        return self.out_dir / f"t{self.meta['turn']:03d}_c{k}.txt"

    def tool_shell(self, args: dict[str, Any], k: int) -> str:
        cmd = str(args.get("command") or "")
        raw_timeout = args.get("timeout_s") if args.get("timeout_s") is not None else (
            self.cfg.get("shell_timeout_s") or 120
        )
        try:
            timeout = int(float(raw_timeout))
        except (TypeError, ValueError):
            return f"shell: timeout_s must be a number of seconds, got {raw_timeout!r}; nothing was run"
        if timeout < 1 or timeout > 86400:
            return f"shell: timeout_s must be between 1 and 86400 seconds, got {timeout}; nothing was run"

        cwd = self.workdir
        Path(cwd).mkdir(parents=True, exist_ok=True)
        outfile = self.out_path(k)
        env = dict(os.environ)
        env["FREEHAND4WIN_SESSION"] = str(self.h)
        env["FREEHAND_SESSION"] = str(self.h)

        def on_start(proc: subprocess.Popen) -> None:
            with self._cancel_lock:
                self._proc = proc
                cancelled = self._cancel.is_set()
            if cancelled:
                _shell.kill_tree(proc.pid)

        try:
            rc, killed, dur = _shell.run(
                self.shell, cmd, cwd=cwd, timeout=timeout, outfile=outfile, env=env,
                on_start=on_start, cancelled=self._cancel.is_set,
            )
        finally:
            with self._cancel_lock:
                self._proc = None

        self.check_cancel()
        size = outfile.stat().st_size if outfile.exists() else 0
        with open(outfile, "rb") as f:
            if size <= 4_000_000:
                raw = f.read()
            else:
                head = f.read(2_000_000)
                f.seek(size - 2_000_000)
                tail_b = f.read()
                marker = f"\n…[{size - 4_000_000} bytes omitted; full output: {outfile}]…\n".encode("utf-8")
                raw = head + marker + tail_b
        text = _shell.decode(raw).replace("\r\n", "\n")
        self.meta["tool_calls"] += 1
        self.journal("tool_result", tool="shell", exit_code=rc, killed=killed,
                     duration_s=round(dur, 2), chars=len(text), output=str(outfile))
        limit = int(self.cfg.get("tool_output_max_chars") or 40000)
        shown = truncate_middle(text, limit, str(outfile))
        tail = f"[killed after {timeout}s timeout]" if killed else f"[exit {rc}, {dur:.1f}s]"
        return (shown.rstrip("\n") + "\n" if shown.strip() else "") + tail

    # ---- lifecycle & ReAct loop --------------------------------------------------------------------------------- #
    def start(self) -> bool:
        resumed = self.load_state()
        self.state_loaded = True
        self.load_config()
        self.shell = _shell.resolve(self.cfg.get("shell"))
        self.provider = _providers.get(self.cfg.get("provider"))
        self.load_prompt()
        if resumed:
            self.repair_tool_pairs()
        return resumed

    def finish(self, status: str, summary: str) -> None:
        self.meta["status"] = status
        self.meta["finish_summary"] = summary
        (self.log_dir / "result.md").write_text(f"# {status}\n\n{summary}\n", encoding="utf-8")
        self.journal("finish", status=status, summary=summary[:2000])
        self.save_transcript()
        self.save_meta()
        cost = f"${self.meta['cost_usd']:.2f}" if self.meta.get("cost_known", True) else "cost unknown"
        self.log(f"finished: {status} after {self.meta['turn']} turns, {cost}")

    def run(self, task_text: str | None = None) -> int:
        """Headless mode: work on task.md (or *task_text*) until the model replies without a tool call."""
        with self._session_lock():
            resumed = self.start()
            if not resumed:
                tf = self.h / "task.md"
                if task_text is not None:
                    tf.write_text(task_text, encoding="utf-8")
                task = tf.read_text(encoding="utf-8") if tf.exists() else "No task given."
                self.items = [self.provider.user([self.provider.text_part(task)])]
                self.save_transcript()
                self.log(f"start: model={self.cfg['model']} provider={self.cfg['provider']} shell={self.shell.kind}")
            else:
                self.log(f"resumed at turn {self.meta['turn']} ({len(self.items)} items)")
            status, summary = self.run_turn(interactive=False)
            self.finish(status, summary)
            return 1 if status in ("error", "context_full") else 0

    def add_user_context(self, text: str) -> None:
        with self._session_lock():
            self.load_transcript_if_edited(when="between turns")
            self.items.append(self.provider.user([self.provider.text_part(text)]))
            self.journal("user", text=text, context_only=True)
            self.save_transcript()

    def interrupted(self) -> None:
        if not self.h.exists():
            self._cancel.clear()
            return
        for call_id in _providers.open_calls(self.provider, self.items):
            self.items.append(self.provider.tool_result(call_id, "[interrupted by the user before this finished]"))
        self.notes.append("[harness] the user interrupted your previous turn.")
        self.journal("interrupt")
        self.meta["status"] = "idle"
        self._cancel.clear()
        self.save_transcript()
        self.save_meta()

    def submit(self, text: str, images: list[tuple[str, str]] | None = None) -> tuple[str, str]:
        """Interactive: append user message (and optional (mime, base64) images) and run turns."""
        with self._session_lock():
            try:
                self.reset_cancel()
                self.check_cancel()
                self.load_transcript_if_edited(when="between turns")
                self.flush_notes()
                parts = [self.provider.text_part(text)]
                for mime, b64 in (images or []):
                    parts.append(self.provider.image_part(mime, b64))
                self.items.append(self.provider.user(parts))
                self.journal("user", text=text, images=len(images or []))
                self.meta["status"] = "running"
                self.save_transcript()
                status, summary = self.run_turn(interactive=True)
            except (Cancelled, KeyboardInterrupt):
                self.interrupted()
                raise
            self.meta["status"] = "idle" if status in ("replied", "done") else status
            self.meta["finish_summary"] = None if status in ("replied", "done") else summary
            self.save_meta()
            return status, summary

    def run_turn(self, interactive: bool = False) -> tuple[str, str]:
        start_turn = self.meta["turn"]
        empty_replies = 0
        while True:
            m = self.meta
            max_turns = self.cfg.get("max_turns")
            if max_turns and (m["turn"] - start_turn >= int(max_turns)):
                return "stopped_max_turns", f"max_turns={max_turns} reached"
            max_cost = self.cfg.get("max_cost_usd")
            if max_cost and m["cost_usd"] >= float(max_cost):
                return "stopped_max_cost", f"max_cost_usd={max_cost} reached"

            self.check_cancel()
            self.load_transcript_if_edited(when="before the call")
            self.flush_notes()
            m["turn"] += 1
            self.observe("model_call", turn=m["turn"])

            try:
                resp = self.call_model()
            except _providers.APIError as exc:
                last_good = self.state_dir / "transcript.last_good.json"
                if self.edited_pending and _rejects_transcript_edit(exc) and last_good.is_file():
                    self.items = json.loads(last_good.read_text(encoding="utf-8"))["items"]
                    self.append_note(
                        f"[harness] the API rejected your edited transcript (HTTP {exc.status}); "
                        f"the last accepted transcript was restored. Error: {_error_detail(exc.body)}"
                    )
                    self.journal("transcript_revert", error=exc.body[:1000])
                    self.observe("transcript_revert", error=_error_detail(exc.body))
                    self.edited_pending = False
                    self.save_transcript()
                    self.save_meta()
                    continue
                if exc.status == 400 and UNPAIRED_RE.search(exc.body) and self.repair_tool_pairs():
                    continue
                if exc.status == 400 and re.search(r"reasoning|encrypted|thinking|signature|thought", exc.body, re.I):
                    if self.provider.strip_reasoning(self.items):
                        self.append_note(
                            "[harness] the API rejected earlier reasoning items (HTTP 400), so they were removed. "
                            "Error: " + _error_detail(exc.body)
                        )
                        self.save_transcript()
                        self.save_meta()
                        continue
                if _is_context_overflow(exc.status, exc.body):
                    win = _config.context_window(self.cfg)
                    window = f" of {win:,}" if win else ""
                    return "context_full", (
                        f"the context no longer fits the model's window{window} tokens "
                        f"(last request: {m['last_context_tokens']:,} tokens). "
                        f"Edit {self.h / 'transcript.json'} to shorten it or start /new."
                    )
                detail = _error_detail(exc.body)
                if exc.status == 404 and self.cfg.get("provider") == _config.RESPONSES and "api.openai.com" not in str(self.cfg.get("api_base") or ""):
                    detail += " (Hint: this relay may only support Chat Completions; try switching API protocol to 'openai-chat'.)"
                return "error", f"HTTP {exc.status}: {detail}" if exc.status else detail

            self.edited_pending = False
            self.account(resp.get("usage") or {})

            if resp.get("refusal"):
                self.save_transcript()
                self.save_meta()
                return "stopped_refusal", "the model refused the request"

            new_items, calls, reply = self.provider.digest(resp)
            if not calls and not reply.strip() and not resp.get("incomplete"):
                empty_replies += 1
                if empty_replies >= 3:
                    return "error", "the model returned no text or tool calls in 3 consecutive responses"
                self.log(f"empty reply from model; retrying ({empty_replies}/2)")
                self._sleep(RETRY_DELAY_S)
                continue
            empty_replies = 0

            self.items.extend(new_items)
            if resp.get("incomplete"):
                self.notes.append(f"[harness] the model response was cut off ({resp['incomplete']}).")
            if reply:
                self.journal("assistant", text=reply)

            for k, call in enumerate(calls, 1):
                self.check_cancel()
                name = call.get("name")
                try:
                    args = json.loads(call.get("arguments") or "{}")
                except json.JSONDecodeError as exc:
                    args, result = {}, f"{name}: arguments are not valid JSON ({exc})"
                else:
                    result = call.get("invalid") or _invalid_arguments(name, args)

                self.journal("tool_call", tool=name, args=json.dumps(args, ensure_ascii=False))
                self.observe("tool_start", name=name, args=args, output=str(self.out_path(k)))
                if result is None:
                    try:
                        result = self.tool_shell(args, k)
                    except Cancelled:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        result = f"{name}: the tool call failed ({exc.__class__.__name__}: {exc})"
                        self.journal("tool_error", tool=name, error=result[:2000])
                self.items.append(self.provider.tool_result(call.get("id"), result))
                self.observe("tool_end", name=name, args=args, result=result)

            # Adopt mid-turn edits made to transcript.json through the shell tool.
            self.load_transcript_if_edited(when="mid-turn")
            self.flush_notes()
            if self.cfg.get("status_line", True):
                self.append_note(self.status_line())
            self.save_transcript()
            self.save_meta()
            self.log(self.status_line()[10:] + f" | {len(calls)} tool calls | {len(self.items)} items")

            if not calls and not resp.get("incomplete"):
                return ("replied" if interactive else "done"), reply
