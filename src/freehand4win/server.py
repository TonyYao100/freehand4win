"""Local HTTP + SSE backend for `freehand4win web` (standard library only, native Windows).

Shares the exact same session directories, settings, and Windows DPAPI credentials as the terminal CLI:
a conversation started in the terminal opens here, and vice versa.
"""
from __future__ import annotations

import base64
import http.server
import json
import mimetypes
import os
import queue
import re
import secrets
import shutil
import subprocess
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

from . import __version__
from . import agent as _agent
from . import config as _config
from . import providers as _providers
from . import session as _session
from . import shell as _shell

WEB_DIR = Path(__file__).resolve().parent / "web"
MAX_TEXT_PREVIEW = 2 * 1024 * 1024
MAX_IMAGE_PREVIEW = 8 * 1024 * 1024
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico"}
DATA_URL_RE = re.compile(r"^data:(image/(?:png|jpeg|gif|webp));base64,([A-Za-z0-9+/=\s]+)$")


def _safe_path(root: Path, rel: str) -> Path:
    """Resolve *rel* strictly inside *root*; raises ValueError on traversal or symlink escape."""
    base = root.resolve()
    target = (base / rel).resolve() if rel else base
    try:
        target.relative_to(base)
    except ValueError:
        raise ValueError("path escapes workspace boundary") from None
    return target


def _strip_context_prefix(text: str) -> str:
    """Hide the injected <context>...</context> envelope in UI display while keeping raw text in transcript.json."""
    if text.startswith("<context>\n"):
        end = text.find("\n</context>\n\n")
        if end != -1:
            return text[end + len("\n</context>\n\n"):]
    return text


def _session_title(session_dir: Path) -> str:
    journal = session_dir / "log" / "journal.jsonl"
    if journal.is_file():
        try:
            for raw in journal.read_text(encoding="utf-8", errors="replace").splitlines()[:40]:
                rec = json.loads(raw)
                if rec.get("kind") == "user":
                    text = _strip_context_prefix(str(rec.get("text") or "")).strip()
                    first = text.splitlines()[0].strip() if text else ""
                    if first:
                        return first[:80]
        except (OSError, ValueError):
            pass
    return session_dir.name


def _parse_timeline(session_dir: Path) -> list[dict[str, Any]]:
    """Build a clean conversation timeline from log/journal.jsonl (compatible with both CLI and Web sessions)."""
    journal = session_dir / "log" / "journal.jsonl"
    if not journal.is_file():
        return []
    events: list[dict[str, Any]] = []
    pending_tool: dict[str, Any] | None = None
    for raw in journal.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        kind = rec.get("kind")
        ts = rec.get("ts", 0)
        turn = rec.get("turn", 0)
        if kind == "user":
            pending_tool = None
            raw_text = str(rec.get("text") or "")
            events.append({
                "kind": "user", "ts": ts, "turn": turn,
                "text": _strip_context_prefix(raw_text),
                "images": int(rec.get("images") or 0),
                "context_only": bool(rec.get("context_only")),
            })
        elif kind == "assistant":
            pending_tool = None
            events.append({"kind": "assistant", "ts": ts, "turn": turn, "text": str(rec.get("text") or "")})
        elif kind == "tool_call":
            try:
                args = json.loads(rec.get("args") or "{}")
            except ValueError:
                args = {}
            pending_tool = {
                "kind": "tool", "ts": ts, "turn": turn, "name": rec.get("tool") or "shell",
                "command": str(args.get("command") or ""),
                "description": str(args.get("description") or ""),
                "timeout_s": args.get("timeout_s"),
                "exit_code": None, "killed": False, "duration_s": None, "output": "",
            }
            events.append(pending_tool)
        elif kind == "tool_result":
            out_text = ""
            out_file = rec.get("output")
            if isinstance(out_file, str) and Path(out_file).is_file():
                try:
                    raw_b = Path(out_file).read_bytes()
                    if len(raw_b) > 60000:
                        out_text = _shell.decode(raw_b[:30000]) + "\n…[output truncated in UI]…\n" + _shell.decode(raw_b[-30000:])
                    else:
                        out_text = _shell.decode(raw_b)
                except OSError:
                    pass
            if pending_tool is not None:
                pending_tool.update({
                    "exit_code": rec.get("exit_code"),
                    "killed": bool(rec.get("killed")),
                    "duration_s": rec.get("duration_s"),
                    "output": out_text.replace("\r\n", "\n"),
                })
                pending_tool = None
        elif kind == "transcript_edit":
            events.append({
                "kind": "transcript_edit", "ts": ts, "turn": turn,
                "before": rec.get("items_before"), "after": rec.get("items_after"),
                "bytes_before": rec.get("bytes_before"), "bytes_after": rec.get("bytes_after"),
            })
        elif kind == "transcript_revert":
            events.append({"kind": "transcript_revert", "ts": ts, "turn": turn, "error": rec.get("error", "")})
        elif kind == "interrupt":
            events.append({"kind": "interrupt", "ts": ts, "turn": turn})
    return events


def _git_info(cwd: Path) -> dict[str, Any]:
    root = _session.git_root(cwd)
    if not root:
        return {"is_repo": False, "branch": "", "files": [], "diff": ""}

    def _run_git(args: list[str], timeout: float = 8.0) -> str:
        try:
            r = subprocess.run(
                ["git", "-c", "core.quotepath=false", "-c", "diff.external=", *args],
                cwd=str(root), capture_output=True, timeout=timeout,
                creationflags=_shell.CREATE_NO_WINDOW,
            )
            return _shell.decode(r.stdout).replace("\r\n", "\n")
        except (OSError, subprocess.SubprocessError):
            return ""

    branch = _run_git(["rev-parse", "--abbrev-ref", "HEAD"]).strip()
    porcelain = _run_git(["status", "--porcelain=v1"])
    files: list[dict[str, str]] = []
    for line in porcelain.splitlines():
        if len(line) < 4:
            continue
        code = line[:2]
        path = line[3:].strip().strip('"')
        files.append({"status": code.strip() or "M", "raw_status": code, "path": path})

    diff_unstaged = _run_git(["diff", "--no-color"])
    diff_staged = _run_git(["diff", "--cached", "--no-color"])
    diff_parts = []
    if diff_staged.strip():
        diff_parts.append(diff_staged.rstrip())
    if diff_unstaged.strip():
        diff_parts.append(diff_unstaged.rstrip())
    diff_text = "\n\n".join(diff_parts)
    if len(diff_text) > 300_000:
        diff_text = diff_text[:300_000] + "\n\n…[diff truncated at 300 KB]…"
    return {"is_repo": True, "root": str(root), "branch": branch, "files": files, "diff": diff_text}


class _SessionRunner:
    """Manages one Agent instance and broadcasts its live events to all connected browser tabs."""

    def __init__(self, session_dir: Path) -> None:
        self.dir = session_dir.resolve()
        self.lock = threading.Lock()
        self.agent = _agent.Agent(self.dir)
        self.agent.start()
        self.agent.observer = self._on_event
        self.running = False
        self.deleted = False
        self.thread: threading.Thread | None = None
        self.subs: list[queue.Queue[tuple[str, dict[str, Any]]]] = []

    def subscribe(self) -> queue.Queue[tuple[str, dict[str, Any]]]:
        q: queue.Queue[tuple[str, dict[str, Any]]] = queue.Queue(maxsize=500)
        with self.lock:
            self.subs.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[tuple[str, dict[str, Any]]]) -> None:
        with self.lock:
            if q in self.subs:
                self.subs.remove(q)

    def broadcast(self, event: str, data: dict[str, Any]) -> None:
        with self.lock:
            targets = list(self.subs)
        for q in targets:
            try:
                q.put_nowait((event, data))
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait((event, data))
                except queue.Empty:
                    pass

    def _on_event(self, kind: str, data: dict[str, Any]) -> None:
        self.broadcast(kind, data)

    def reload_if_idle(self) -> None:
        with self.lock:
            if self.running:
                return
            self.agent.start()

    def send(self, text: str, images: list[tuple[str, str]]) -> None:
        with self.lock:
            if self.running:
                raise RuntimeError("session is already running a turn")
            self.agent.start()
            cwd = Path(self.agent.workdir)
            first = not self.agent.items
            payload = text
            if first:
                trusted = _session.is_trusted(cwd)
                payload = _session.context_block(cwd, self.agent.shell, project=trusted) + text
            self.running = True

        self.broadcast("turn_start", {"text": text, "images": len(images), "ts": round(time.time(), 3)})

        def worker() -> None:
            status = "error"
            summary = ""
            try:
                status, summary = self.agent.submit(payload, images=images)
            except (_agent.Cancelled, KeyboardInterrupt):
                status, summary = "interrupted", "Stopped by user."
            except _agent.SessionBusy as exc:
                status, summary = "error", str(exc)
            except Exception as exc:  # noqa: BLE001
                status, summary = "error", f"{exc.__class__.__name__}: {exc}"
            finally:
                with self.lock:
                    self.running = False
                    was_deleted = self.deleted
                if not was_deleted:
                    self.broadcast("turn_done", {
                        "status": status,
                        "summary": summary,
                        "meta": dict(self.agent.meta),
                        "status_line": self.agent.status_line(),
                        "context_window": _config.context_window(self.agent.cfg),
                    })

        self.thread = threading.Thread(target=worker, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.agent.cancel()

    def stop_and_wait(self, timeout: float = 5.0) -> None:
        with self.lock:
            self.deleted = True
            t = self.thread
        self.agent.cancel()
        if t is not None and t.is_alive():
            t.join(timeout=timeout)


class WebApp:
    """Holds server state, CSRF token, default working directory, and active session runners."""

    def __init__(self, default_cwd: Path, host: str = "127.0.0.1", port: int = 0) -> None:
        self.default_cwd = default_cwd.resolve()
        self.host = host
        self.port = port
        self.token = secrets.token_urlsafe(24)
        self._runners_lock = threading.Lock()
        self._runners: dict[str, _SessionRunner] = {}
        self.httpd: http.server.ThreadingHTTPServer | None = None

    def runner(self, sid: str) -> _SessionRunner | None:
        sdir = _session.find_session(sid)
        if not sdir:
            return None
        key = sdir.name
        with self._runners_lock:
            r = self._runners.get(key)
            if r is None:
                r = _SessionRunner(sdir)
                self._runners[key] = r
            return r

    def is_running(self, sid: str) -> bool:
        with self._runners_lock:
            r = self._runners.get(sid)
            return bool(r and r.running)

    def drop_runner(self, sid: str) -> None:
        with self._runners_lock:
            r = self._runners.pop(sid, None)
        if r:
            r.stop_and_wait(timeout=5.0)

    def build_server(self) -> http.server.ThreadingHTTPServer:
        app = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *args: Any) -> None:
                pass

            def _send_bytes(self, status: int, ctype: str, body: bytes, extra_headers: dict[str, str] | None = None) -> None:
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                if extra_headers:
                    for k, v in extra_headers.items():
                        self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _send_json(self, status: int, data: Any) -> None:
                raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self._send_bytes(status, "application/json; charset=utf-8", raw)

            def _read_json(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length") or 0)
                if length > 40 * 1024 * 1024:
                    raise ValueError("request body too large")
                raw = self.rfile.read(length) if length else b"{}"
                data = json.loads(raw.decode("utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("JSON body must be an object")
                return data

            def _check_token(self) -> bool:
                if self.headers.get("X-FH4W-Token") != app.token:
                    self._send_json(403, {"error": "invalid or missing CSRF token"})
                    return False
                return True

            def _serve_static(self, rel: str) -> None:
                if rel in ("", "/"):
                    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
                    html = html.replace("__FH4W_TOKEN__", app.token).replace("__FH4W_VERSION__", __version__)
                    self._send_bytes(200, "text/html; charset=utf-8", html.encode("utf-8"))
                    return
                name = rel.lstrip("/")
                try:
                    target = _safe_path(WEB_DIR, name)
                except ValueError:
                    self._send_json(404, {"error": "not found"})
                    return
                if not target.is_file():
                    self._send_json(404, {"error": "not found"})
                    return
                ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
                if ctype.startswith(("text/", "application/javascript", "image/svg")):
                    ctype += "; charset=utf-8"
                self._send_bytes(200, ctype, target.read_bytes())

            def _handle_sse(self, sid: str) -> None:
                runner = app.runner(sid)
                if not runner:
                    self._send_json(404, {"error": "session not found"})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                q = runner.subscribe()
                try:
                    hello = json.dumps({"running": runner.running, "meta": runner.agent.meta}, ensure_ascii=False)
                    self.wfile.write(f"event: hello\ndata: {hello}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    while True:
                        try:
                            ev, payload = q.get(timeout=15.0)
                            frame = f"event: {ev}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                            self.wfile.write(frame.encode("utf-8"))
                            self.wfile.flush()
                        except queue.Empty:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass
                finally:
                    runner.unsubscribe(q)

            def do_GET(self) -> None:  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                qs = urllib.parse.parse_qs(parsed.query)

                if not path.startswith("/api/"):
                    self._serve_static(path)
                    return

                if path == "/api/state":
                    settings = _config.load_settings()
                    channels = settings.get("channels") or []
                    saved = set(_config.saved_keys())
                    key_status: dict[str, str] = {}
                    candidate_envs: list[str] = []
                    for p in _config.PRESETS.values():
                        if p.get("api_key_env"):
                            candidate_envs.append(str(p["api_key_env"]))
                    for ch in channels:
                        if ch.get("api_key_env"):
                            candidate_envs.append(str(ch["api_key_env"]))
                    if settings.get("api_key_env"):
                        candidate_envs.append(str(settings["api_key_env"]))
                    for env in dict.fromkeys(e.strip().upper() for e in candidate_envs if e and str(e).strip()):
                        if os.environ.get(env):
                            key_status[env] = "env"
                        elif env in saved or _config.api_key(env):
                            key_status[env] = "dpapi"
                        else:
                            key_status[env] = "missing"
                    for env in saved:
                        key_status.setdefault(env, "dpapi")
                    self._send_json(200, {
                        "version": __version__,
                        "default_cwd": str(app.default_cwd),
                        "settings": settings,
                        "channels": channels,
                        "presets": _config.PRESETS,
                        "provider_types": list(_config.PROVIDER_TYPES),
                        "key_status": key_status,
                        "trusted_default": _session.is_trusted(app.default_cwd),
                    })
                    return

                if path == "/api/sessions":
                    rows = _session.list_sessions(cwd=None, limit=100)
                    out = []
                    for r in rows:
                        out.append({
                            "id": r["id"],
                            "title": _session_title(r["path"]),
                            "workdir": r["workdir"],
                            "model": r["model"],
                            "provider": r["provider"],
                            "turn": r["turn"],
                            "cost_usd": r["cost_usd"],
                            "status": "running" if app.is_running(r["id"]) else r["status"],
                            "running": app.is_running(r["id"]),
                            "mtime": r["mtime"],
                        })
                    self._send_json(200, {"sessions": out})
                    return

                m = re.match(r"^/api/sessions/([^/]+)(/.*)?$", path)
                if not m:
                    self._send_json(404, {"error": "unknown endpoint"})
                    return
                sid = urllib.parse.unquote(m.group(1))
                sub = m.group(2) or ""

                if sub == "/events":
                    self._handle_sse(sid)
                    return

                runner = app.runner(sid)
                if not runner:
                    self._send_json(404, {"error": "session not found"})
                    return

                if sub == "":
                    runner.reload_if_idle()
                    ag = runner.agent
                    self._send_json(200, {
                        "id": runner.dir.name,
                        "title": _session_title(runner.dir),
                        "session_dir": str(runner.dir),
                        "workdir": ag.workdir,
                        "trusted": _session.is_trusted(Path(ag.workdir)),
                        "running": runner.running,
                        "cfg": {k: v for k, v in ag.cfg.items() if not k.startswith("_")},
                        "shell": {"kind": ag.shell.kind, "label": ag.shell.label, "exe": ag.shell.exe},
                        "meta": dict(ag.meta),
                        "status_line": ag.status_line(),
                        "context_window": _config.context_window(ag.cfg),
                        "items_count": len(ag.items),
                        "timeline": _parse_timeline(runner.dir),
                    })
                    return

                if sub == "/transcript":
                    tp = runner.dir / "transcript.json"
                    text = tp.read_text(encoding="utf-8-sig") if tp.is_file() else '{"items": []}\n'
                    self._send_json(200, {"path": str(tp), "text": text, "bytes": len(text.encode("utf-8"))})
                    return

                if sub == "/export":
                    tmp_md = runner.dir / "log" / f"{runner.dir.name}.md"
                    _session.export_markdown(runner.dir, tmp_md)
                    data = tmp_md.read_bytes()
                    self._send_bytes(
                        200, "text/markdown; charset=utf-8", data,
                        {"Content-Disposition": f'attachment; filename="{runner.dir.name}.md"'},
                    )
                    return

                if sub == "/files":
                    rel = (qs.get("path") or [""])[0]
                    work = Path(runner.agent.workdir)
                    try:
                        target = _safe_path(work, rel)
                    except ValueError as exc:
                        self._send_json(400, {"error": str(exc)})
                        return
                    if not target.is_dir():
                        self._send_json(404, {"error": "directory not found"})
                        return
                    entries = []
                    try:
                        for child in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
                            if child.name in (".git", "__pycache__", "node_modules"):
                                continue
                            try:
                                st = child.stat()
                                entries.append({
                                    "name": child.name,
                                    "path": str(child.relative_to(work.resolve())).replace("\\", "/"),
                                    "is_dir": child.is_dir(),
                                    "size": 0 if child.is_dir() else st.st_size,
                                    "mtime": st.st_mtime,
                                })
                            except OSError:
                                continue
                    except OSError as exc:
                        self._send_json(500, {"error": str(exc)})
                        return
                    cur_rel = "" if target == work.resolve() else str(target.relative_to(work.resolve())).replace("\\", "/")
                    self._send_json(200, {"workdir": str(work), "path": cur_rel, "entries": entries})
                    return

                if sub == "/file":
                    rel = (qs.get("path") or [""])[0]
                    work = Path(runner.agent.workdir)
                    try:
                        target = _safe_path(work, rel)
                    except ValueError as exc:
                        self._send_json(400, {"error": str(exc)})
                        return
                    if not target.is_file():
                        self._send_json(404, {"error": "file not found"})
                        return
                    size = target.stat().st_size
                    ext = target.suffix.lower()
                    if ext in IMAGE_EXTS:
                        if size > MAX_IMAGE_PREVIEW:
                            self._send_json(200, {"kind": "too_large", "size": size, "path": rel})
                            return
                        mime = mimetypes.guess_type(str(target))[0] or "image/png"
                        b64 = base64.b64encode(target.read_bytes()).decode("ascii")
                        self._send_json(200, {"kind": "image", "path": rel, "abs_path": str(target),
                                              "size": size, "data_url": f"data:{mime};base64,{b64}"})
                        return
                    if size > MAX_TEXT_PREVIEW:
                        self._send_json(200, {"kind": "too_large", "size": size, "path": rel, "abs_path": str(target)})
                        return
                    raw = target.read_bytes()
                    if b"\x00" in raw[:4096]:
                        self._send_json(200, {"kind": "binary", "size": size, "path": rel, "abs_path": str(target)})
                        return
                    text = raw.decode("utf-8-sig", errors="replace")
                    self._send_json(200, {
                        "kind": "markdown" if ext in (".md", ".markdown") else "text",
                        "path": rel, "abs_path": str(target), "size": size, "text": text,
                    })
                    return

                if sub == "/git":
                    self._send_json(200, _git_info(Path(runner.agent.workdir)))
                    return

                self._send_json(404, {"error": "unknown endpoint"})

            def do_POST(self) -> None:  # noqa: N802
                if not self._check_token():
                    return
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                try:
                    body = self._read_json()
                except Exception as exc:  # noqa: BLE001
                    self._send_json(400, {"error": str(exc)})
                    return

                if path == "/api/sessions":
                    raw_cwd = str(body.get("workdir") or app.default_cwd).strip()
                    work = Path(raw_cwd).expanduser().resolve()
                    if not work.is_dir():
                        self._send_json(400, {"error": f"working directory does not exist: {work}"})
                        return
                    sdir = _session.new_session_dir(work)
                    ag = _agent.Agent(sdir, workdir=work)
                    settings = _config.load_settings()
                    ag.cfg.update({k: v for k, v in settings.items() if k not in ("trusted", "channels")})
                    ag.cfg["workdir"] = str(work)
                    req_channel = body.get("channel")
                    req_preset = body.get("preset")
                    if req_channel:
                        ch = _config.get_channel(str(req_channel))
                        if ch:
                            ag.cfg = _config.apply_channel(ag.cfg, ch)
                    elif req_preset and (
                        body.get("force_preset") or (req_preset != settings.get("preset") and not body.get("api_base"))
                    ):
                        ag.cfg = _config.apply_preset(ag.cfg, str(req_preset))
                    for k in ("model", "shell", "reasoning_effort", "api_base", "api_key_env", "provider"):
                        if k in body and body[k] is not None:
                            ag.cfg[k] = _config.normalize_env_name(body[k]) if k == "api_key_env" else body[k]
                    try:
                        _shell.resolve(ag.cfg.get("shell"))
                    except ValueError as exc:
                        shutil.rmtree(sdir, ignore_errors=True)
                        self._send_json(400, {"error": str(exc)})
                        return
                    ag.save_config()
                    ag.start()
                    ag.save_meta()
                    runner = app.runner(sdir.name)
                    assert runner is not None
                    self._send_json(201, {"id": sdir.name, "workdir": str(work)})
                    return

                if path == "/api/models":
                    settings = _config.load_settings()
                    ch = _config.get_channel(body.get("channel")) if body.get("channel") else None
                    base_src = ch or settings
                    api_base = str(body.get("api_base") or base_src.get("api_base") or "").strip()
                    provider = str(body.get("provider") or base_src.get("provider") or _config.CHAT).strip()
                    if "api_key_env" in body:
                        env_name = _config.normalize_env_name(body.get("api_key_env"))
                    else:
                        env_name = _config.normalize_env_name(base_src.get("api_key_env"))
                    raw_key = str(body.get("api_key") or "").strip()
                    if not raw_key and not env_name:
                        preset_name = str(body.get("preset") or base_src.get("preset") or "")
                        if preset_name != "ollama" and not _providers._is_loopback(api_base):
                            fallback_env = _config.normalize_env_name(
                                (_config.PRESETS.get(preset_name) or {}).get("api_key_env")
                            )
                            if fallback_env and _config.api_key(fallback_env):
                                env_name = fallback_env
                    key = raw_key or (_config.api_key(env_name) if env_name else None)
                    try:
                        models, endpoint = _providers.fetch_models(
                            api_base, provider=provider, api_key=key,
                            extra_headers=settings.get("extra_headers"),
                        )
                    except Exception as exc:  # noqa: BLE001
                        self._send_json(502, {"error": str(exc)})
                        return
                    self._send_json(200, {"models": models, "endpoint": endpoint, "key_env_used": env_name})
                    return

                if path == "/api/channels":
                    api_base = str(body.get("api_base") or "").strip().rstrip("/")
                    if not api_base:
                        self._send_json(400, {"error": "API Base URL is required"})
                        return
                    provider = str(body.get("provider") or _config.CHAT).strip()
                    if provider not in _config.PROVIDER_TYPES:
                        self._send_json(400, {"error": f"invalid provider: {provider}"})
                        return
                    preset_name = str(body.get("preset") or "").strip() or None
                    env_name = _config.normalize_env_name(body.get("api_key_env"))
                    inline_key = str(body.get("api_key") or "").strip()
                    ch_name = str(body.get("name") or "").strip()
                    if not env_name and inline_key:
                        slug = _config.channel_slug(ch_name, api_base).upper().replace("-", "_")
                        env_name = f"CH_{slug}_API_KEY"
                    elif not env_name and preset_name and preset_name != "ollama" and not _providers._is_loopback(api_base):
                        fallback_env = _config.normalize_env_name(
                            (_config.PRESETS.get(preset_name) or {}).get("api_key_env")
                        )
                        if fallback_env and _config.api_key(fallback_env):
                            env_name = fallback_env
                    if inline_key and env_name:
                        _config.save_key(env_name, inline_key)
                    saved_ch = _config.upsert_channel({
                        "id": body.get("id"),
                        "name": ch_name,
                        "preset": preset_name,
                        "provider": provider,
                        "api_base": api_base,
                        "api_key_env": env_name,
                        "model": str(body.get("model") or "").strip(),
                    })
                    if body.get("activate", True):
                        _config.save_settings({
                            "channel": saved_ch["id"],
                            "preset": saved_ch.get("preset") or _config.load_settings().get("preset"),
                            "provider": saved_ch["provider"],
                            "api_base": saved_ch["api_base"],
                            "api_key_env": saved_ch.get("api_key_env"),
                            "model": saved_ch.get("model") or _config.load_settings().get("model"),
                        })
                    self._send_json(200, {
                        "ok": True,
                        "channel": saved_ch,
                        "channels": _config.load_channels(),
                        "settings": _config.load_settings(),
                    })
                    return

                if path == "/api/keys":
                    env_name = str(body.get("env_name") or "").strip().upper()
                    key = str(body.get("key") or "").strip()
                    if not env_name or not key:
                        self._send_json(400, {"error": "env_name and key are required"})
                        return
                    _config.save_key(env_name, key)
                    self._send_json(200, {"ok": True, "env_name": env_name})
                    return

                if path == "/api/trust":
                    raw_dir = str(body.get("workdir") or app.default_cwd).strip()
                    work = Path(raw_dir).resolve()
                    if not work.is_dir():
                        self._send_json(400, {"error": "directory does not exist"})
                        return
                    _session.trust_dir(work)
                    self._send_json(200, {"ok": True, "workdir": str(work)})
                    return

                m = re.match(r"^/api/sessions/([^/]+)(/.*)$", path)
                if not m:
                    self._send_json(404, {"error": "unknown endpoint"})
                    return
                sid = urllib.parse.unquote(m.group(1))
                sub = m.group(2)
                runner = app.runner(sid)
                if not runner:
                    self._send_json(404, {"error": "session not found"})
                    return

                if sub == "/send":
                    text = str(body.get("text") or "").strip()
                    raw_images = body.get("images") or []
                    images: list[tuple[str, str]] = []
                    for item in raw_images[:8]:
                        url = str(item.get("data_url") if isinstance(item, dict) else item)
                        match = DATA_URL_RE.match(url.strip())
                        if match:
                            images.append((match.group(1), re.sub(r"\s+", "", match.group(2))))
                    if not text and not images:
                        self._send_json(400, {"error": "message cannot be empty"})
                        return
                    try:
                        runner.send(text or "(attached image)", images)
                    except RuntimeError as exc:
                        self._send_json(409, {"error": str(exc)})
                        return
                    self._send_json(202, {"ok": True})
                    return

                if sub == "/stop":
                    runner.stop()
                    self._send_json(200, {"ok": True})
                    return

                if sub == "/reveal":
                    rel = str(body.get("path") or "")
                    action = str(body.get("action") or "reveal")
                    work = Path(runner.agent.workdir)
                    try:
                        target = _safe_path(work, rel)
                    except ValueError as exc:
                        self._send_json(400, {"error": str(exc)})
                        return
                    if not target.exists():
                        self._send_json(404, {"error": "path not found"})
                        return
                    try:
                        if os.name == "nt":
                            if action == "open":
                                os.startfile(str(target))  # type: ignore[attr-defined]
                            else:
                                if target.is_dir():
                                    subprocess.Popen(["explorer", str(target)])
                                else:
                                    subprocess.Popen(["explorer", f"/select,{target}"])
                        self._send_json(200, {"ok": True})
                    except OSError as exc:
                        self._send_json(500, {"error": str(exc)})
                    return

                if sub == "/terminal":
                    cmd = str(body.get("command") or "").strip()
                    if not cmd:
                        self._send_json(400, {"error": "command is required"})
                        return
                    timeout = min(300, max(1, int(body.get("timeout_s") or 60)))
                    out_file = runner.agent.out_dir / f"web_term_{int(time.time() * 1000)}.txt"
                    rc, killed, dur = _shell.run(
                        runner.agent.shell, cmd, cwd=runner.agent.workdir, timeout=timeout,
                        outfile=out_file, env=dict(os.environ),
                    )
                    text = _shell.decode(out_file.read_bytes()).replace("\r\n", "\n") if out_file.is_file() else ""
                    if len(text) > 100_000:
                        text = text[:50_000] + "\n…[output truncated]…\n" + text[-50_000:]
                    self._send_json(200, {"exit_code": rc, "killed": killed, "duration_s": round(dur, 2), "output": text})
                    return

                self._send_json(404, {"error": "unknown endpoint"})

            def do_PUT(self) -> None:  # noqa: N802
                if not self._check_token():
                    return
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                try:
                    body = self._read_json()
                except Exception as exc:  # noqa: BLE001
                    self._send_json(400, {"error": str(exc)})
                    return

                if path == "/api/settings":
                    settings = _config.load_settings()
                    updates: dict[str, Any] = {}
                    if body.get("channel") and not body.get("api_base"):
                        ch = _config.get_channel(str(body["channel"]))
                        if not ch:
                            self._send_json(404, {"error": f"channel not found: {body['channel']}"})
                            return
                        applied = _config.apply_channel(settings, ch)
                        for k in ("channel", "preset", "provider", "api_base", "api_key_env", "model"):
                            updates[k] = applied.get(k)
                    elif body.get("preset"):
                        applied = _config.apply_preset(settings, str(body["preset"]))
                        for k in ("channel", "preset", "provider", "api_base", "api_key_env", "model"):
                            updates[k] = applied.get(k)
                    allowed = set(_config.DEFAULT_SETTINGS.keys())
                    for k, v in body.items():
                        if k in allowed and k not in ("preset", "channel"):
                            updates[k] = _config.normalize_env_name(v) if k == "api_key_env" else v
                    if "shell" in updates:
                        try:
                            _shell.resolve(str(updates["shell"]))
                        except ValueError as exc:
                            self._send_json(400, {"error": str(exc)})
                            return
                    eff_preset = str(updates.get("preset") or settings.get("preset") or "")
                    eff_base = str(updates.get("api_base") or settings.get("api_base") or "").strip()
                    inline_key = str(body.get("api_key") or "").strip()
                    has_env_update = "api_key_env" in updates
                    key_env = _config.normalize_env_name(
                        updates["api_key_env"] if has_env_update else settings.get("api_key_env")
                    )
                    if not key_env and eff_preset != "ollama" and not _providers._is_loopback(eff_base):
                        preset_env = _config.normalize_env_name(
                            (_config.PRESETS.get(eff_preset) or {}).get("api_key_env")
                        )
                        if inline_key:
                            ch_name = str(body.get("channel_name") or "").strip()
                            if ch_name:
                                slug = _config.channel_slug(ch_name, eff_base).upper().replace("-", "_")
                                key_env = f"CH_{slug}_API_KEY"
                            else:
                                key_env = preset_env or _config.normalize_env_name(settings.get("api_key_env")) or "OPENAI_API_KEY"
                        elif preset_env and _config.api_key(preset_env):
                            key_env = preset_env
                    if (has_env_update or inline_key or body.get("save_channel")) and key_env is not None:
                        updates["api_key_env"] = key_env
                    if inline_key and key_env:
                        _config.save_key(key_env, inline_key)

                    saved_ch = None
                    if body.get("save_channel") and eff_base:
                        saved_ch = _config.upsert_channel({
                            "id": body.get("channel_id") or body.get("channel"),
                            "name": str(body.get("channel_name") or "").strip(),
                            "preset": eff_preset if eff_preset in _config.PRESETS else None,
                            "provider": str(updates.get("provider") or settings.get("provider") or _config.CHAT),
                            "api_base": eff_base,
                            "api_key_env": key_env,
                            "model": str(updates.get("model") or settings.get("model") or "").strip(),
                        })
                        updates["channel"] = saved_ch["id"]
                    elif "channel" in body and body.get("channel") is None:
                        updates["channel"] = None

                    _config.save_settings(updates)
                    self._send_json(200, {
                        "ok": True,
                        "settings": _config.load_settings(),
                        "channels": _config.load_channels(),
                        "channel": saved_ch,
                    })
                    return

                m = re.match(r"^/api/sessions/([^/]+)/transcript$", path)
                if m:
                    sid = urllib.parse.unquote(m.group(1))
                    runner = app.runner(sid)
                    if not runner:
                        self._send_json(404, {"error": "session not found"})
                        return
                    if runner.running:
                        self._send_json(409, {"error": "cannot save transcript while a turn is running"})
                        return
                    raw_text = str(body.get("text") or "")
                    try:
                        parsed_json = json.loads(raw_text)
                        items = parsed_json["items"] if isinstance(parsed_json, dict) else parsed_json
                        if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
                            raise ValueError('expected {"items": [ {...}, ... ]}')
                    except Exception as exc:  # noqa: BLE001
                        self._send_json(400, {"error": f"Invalid transcript JSON: {exc}"})
                        return
                    (runner.dir / "transcript.json").write_text(
                        json.dumps({"items": items}, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
                    )
                    self._send_json(200, {"ok": True, "items_count": len(items)})
                    return

                self._send_json(404, {"error": "unknown endpoint"})

            def do_PATCH(self) -> None:  # noqa: N802
                if not self._check_token():
                    return
                parsed = urllib.parse.urlparse(self.path)
                m = re.match(r"^/api/sessions/([^/]+)/config$", parsed.path)
                if not m:
                    self._send_json(404, {"error": "unknown endpoint"})
                    return
                sid = urllib.parse.unquote(m.group(1))
                runner = app.runner(sid)
                if not runner:
                    self._send_json(404, {"error": "session not found"})
                    return
                if runner.running:
                    self._send_json(409, {"error": "stop the active turn before changing session config"})
                    return
                try:
                    body = self._read_json()
                except Exception as exc:  # noqa: BLE001
                    self._send_json(400, {"error": str(exc)})
                    return
                ag = runner.agent
                updated = dict(ag.cfg)
                if body.get("channel"):
                    ch = _config.get_channel(str(body["channel"]))
                    if not ch:
                        self._send_json(404, {"error": f"channel not found: {body['channel']}"})
                        return
                    updated = _config.apply_channel(updated, ch)
                elif body.get("preset"):
                    try:
                        updated = _config.apply_preset(updated, str(body["preset"]))
                    except ValueError as exc:
                        self._send_json(400, {"error": str(exc)})
                        return
                for k in ("model", "provider", "api_base", "api_key_env", "reasoning_effort", "shell", "stream",
                          "shell_timeout_s", "max_turns"):
                    if k in body:
                        updated[k] = _config.normalize_env_name(body[k]) if k == "api_key_env" else body[k]
                if "channel" in body and body["channel"] is None:
                    updated["channel"] = None
                if updated["provider"] != ag.cfg["provider"] and ag.items:
                    self._send_json(409, {"error": "API format cannot change mid-session; start a new conversation"})
                    return
                try:
                    ag.shell = _shell.resolve(updated.get("shell"))
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                ag.cfg = updated
                ag.provider = _providers.get(ag.cfg.get("provider"))
                ag.save_config()
                ag.load_prompt()
                ag.save_meta()
                self._send_json(200, {"ok": True, "cfg": {k: v for k, v in ag.cfg.items() if not k.startswith("_")},
                                      "shell": {"kind": ag.shell.kind, "label": ag.shell.label, "exe": ag.shell.exe}})

            def do_DELETE(self) -> None:  # noqa: N802
                if not self._check_token():
                    return
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path

                m_ch = re.match(r"^/api/channels/([^/]+)$", path)
                if m_ch:
                    cid = urllib.parse.unquote(m_ch.group(1))
                    if not _config.delete_channel(cid):
                        self._send_json(404, {"error": "channel not found"})
                        return
                    self._send_json(200, {
                        "ok": True,
                        "channels": _config.load_channels(),
                        "settings": _config.load_settings(),
                    })
                    return

                m_key = re.match(r"^/api/keys/([^/]+)$", path)
                if m_key:
                    env_name = urllib.parse.unquote(m_key.group(1))
                    _config.delete_key(env_name)
                    self._send_json(200, {"ok": True})
                    return

                m_sess = re.match(r"^/api/sessions/([^/]+)$", path)
                if m_sess:
                    sid = urllib.parse.unquote(m_sess.group(1))
                    sdir = _session.find_session(sid)
                    if not sdir:
                        self._send_json(404, {"error": "session not found"})
                        return
                    app.drop_runner(sdir.name)
                    last_exc: Exception | None = None
                    for _ in range(20):
                        if not sdir.exists():
                            break
                        try:
                            shutil.rmtree(sdir)
                            break
                        except OSError as exc:
                            last_exc = exc
                            time.sleep(0.1)
                    if sdir.exists():
                        self._send_json(500, {"error": f"Failed to delete session folder: {last_exc}"})
                        return
                    self._send_json(200, {"ok": True})
                    return

                self._send_json(404, {"error": "unknown endpoint"})

        self.httpd = http.server.ThreadingHTTPServer((self.host, self.port), Handler)
        self.port = self.httpd.server_address[1]
        return self.httpd

    @property
    def url(self) -> str:
        host = "127.0.0.1" if self.host in ("0.0.0.0", "") else self.host
        return f"http://{host}:{self.port}"

    def serve_forever(self) -> None:
        if self.httpd is None:
            self.build_server()
        assert self.httpd is not None
        try:
            self.httpd.serve_forever()
        finally:
            self.httpd.server_close()

    def close(self) -> None:
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
