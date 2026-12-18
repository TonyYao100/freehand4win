"""Command-line interface and interactive terminal REPL for freehand4win (native Windows, stdlib only)."""
from __future__ import annotations

import argparse
import ctypes
import getpass
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

from . import __version__
from . import agent as _agent
from . import config as _config
from . import session as _session
from . import shell as _shell


# ---- Windows console UTF-8 & ANSI escape support ---------------------------------------------------------------- #
def _enable_console() -> bool:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:  # noqa: BLE001
                pass
    if os.environ.get("NO_COLOR"):
        return False
    if os.name != "nt":
        return sys.stdout.isatty()
    try:
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        ok = False
        for handle_id in (-11, -12):  # STD_OUTPUT_HANDLE, STD_ERROR_HANDLE
            h = kernel32.GetStdHandle(handle_id)
            mode = ctypes.c_uint32()
            if kernel32.GetConsoleMode(h, ctypes.byref(mode)):
                kernel32.SetConsoleMode(h, mode.value | 0x0004)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
                ok = True
        return ok
    except Exception:  # noqa: BLE001
        return False


class _Style:
    def __init__(self, color: bool) -> None:
        self.color = color

    def _w(self, code: str, text: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if self.color else text

    def dim(self, t: str) -> str:
        return self._w("2", t)

    def bold(self, t: str) -> str:
        return self._w("1", t)

    def cyan(self, t: str) -> str:
        return self._w("36", t)

    def green(self, t: str) -> str:
        return self._w("32", t)

    def yellow(self, t: str) -> str:
        return self._w("33", t)

    def red(self, t: str) -> str:
        return self._w("31", t)

    def magenta(self, t: str) -> str:
        return self._w("35", t)


# ---- terminal observer for streaming replies, tool calls and edits ---------------------------------------------- #
class _TerminalDisplay:
    def __init__(self, style: _Style, out: Any, err: Any, *, headless: bool = False) -> None:
        self.s = style
        self.out = out
        self.err = err
        self.headless = headless
        self._mode: str | None = None   # None | "reasoning" | "text"
        self._lock = threading.Lock()

    def _stream_dest(self) -> Any:
        return self.err if self.headless else self.out

    def _finish_line(self) -> None:
        if self._mode is not None:
            dest = self._stream_dest()
            dest.write("\x1b[0m\n" if self.s.color else "\n")
            dest.flush()
            self._mode = None

    def __call__(self, kind: str, data: dict[str, Any]) -> None:
        with self._lock:
            if kind == "stream":
                ev = data.get("event")
                delta = str(data.get("delta") or "")
                dest = self._stream_dest()
                if ev == "reasoning" and delta:
                    if self._mode != "reasoning":
                        self._finish_line()
                        dest.write(self.s.dim("thinking: "))
                        if self.s.color:
                            dest.write("\x1b[2m")
                        self._mode = "reasoning"
                    dest.write(delta)
                    dest.flush()
                elif ev == "reasoning_end":
                    if self._mode == "reasoning":
                        self._finish_line()
                elif ev == "text" and delta:
                    if self.headless:
                        return  # headless prints the final reply cleanly to stdout at the end
                    if self._mode != "text":
                        self._finish_line()
                        self._mode = "text"
                    dest.write(delta)
                    dest.flush()
                return

            self._finish_line()
            dest = self.err if self.headless else self.out
            if kind == "tool_start":
                args = data.get("args") or {}
                desc = str(args.get("description") or "").strip()
                cmd = str(args.get("command") or "").strip().splitlines()
                preview = cmd[0][:100] + ("…" if len(cmd) > 1 or len(cmd[0]) > 100 else "") if cmd else ""
                label = desc or preview
                dest.write(f"\n{self.s.cyan('▶ shell')} {self.s.bold(label)}\n")
                if desc and preview:
                    dest.write(f"  {self.s.dim(preview)}\n")
                dest.flush()
            elif kind == "tool_end":
                result = str(data.get("result") or "")
                lines = result.splitlines()
                tail = lines[-1] if lines else ""
                preview_lines = lines[:-1]
                if not self.headless and preview_lines:
                    shown = preview_lines[:6]
                    for ln in shown:
                        dest.write(f"  {self.s.dim(ln[:160])}\n")
                    if len(preview_lines) > 6:
                        dest.write(f"  {self.s.dim(f'… ({len(preview_lines) - 6} more lines)')}\n")
                color = self.s.red if ("exit 0" not in tail and "killed" in tail or (
                    tail.startswith("[exit ") and not tail.startswith("[exit 0,"))) else self.s.green
                dest.write(f"  {color(tail)}\n")
                dest.flush()
            elif kind == "transcript_edit":
                dest.write(self.s.magenta(
                    f"[context] model edited transcript.json ({data.get('before')} → {data.get('after')} items)\n"
                ))
                dest.flush()
            elif kind == "transcript_revert":
                dest.write(self.s.yellow(
                    f"[context] API rejected edited transcript; restored last good copy ({data.get('error')})\n"
                ))
                dest.flush()
            elif kind == "retry":
                dest.write(self.s.yellow(
                    f"[retry {data.get('attempt')}/{data.get('max_retries')}] waiting {data.get('wait_s'):.1f}s: "
                    f"{data.get('detail')}\n"
                ))
                dest.flush()


# ---- subcommands ------------------------------------------------------------------------------------------------ #
def _cmd_login(args: argparse.Namespace, style: _Style) -> int:
    target = (args.provider or "").strip().lower()
    if not target:
        print("Available provider presets:")
        for name, preset in _config.PRESETS.items():
            env = preset.get("api_key_env") or "(no key)"
            print(f"  {style.cyan(f'{name:12}')} model={preset['model']:20} env={env}")
        target = input("Provider preset or env var name [openai]: ").strip() or "openai"

    if target in _config.PRESETS:
        preset = _config.PRESETS[target]
        env_name = preset.get("api_key_env")
        if not env_name:
            _config.save_settings({**preset, "preset": target})
            print(style.green(f"Switched default provider to {target} (no API key needed)."))
            return 0
        key = getpass.getpass(f"Enter API key for {target} ({env_name}): ").strip()
        if not key:
            print(style.red("Aborted: empty key."))
            return 1
        _config.save_key(env_name, key)
        _config.save_settings({**preset, "preset": target})
        print(style.green(f"Saved {env_name} (encrypted with Windows DPAPI) and set default preset to '{target}'."))
        return 0

    env_name = target.upper()
    key = getpass.getpass(f"Enter API key for {env_name}: ").strip()
    if not key:
        print(style.red("Aborted: empty key."))
        return 1
    _config.save_key(env_name, key)
    print(style.green(f"Saved {env_name} (encrypted with Windows DPAPI)."))
    return 0


def _cmd_logout(args: argparse.Namespace, style: _Style) -> int:
    target = (args.provider or "").strip()
    if not target:
        keys = _config.saved_keys()
        if not keys:
            print("No saved API keys.")
            return 0
        print("Saved keys:", ", ".join(keys))
        target = input("Key or preset to remove: ").strip()
    if target.lower() in _config.PRESETS:
        target = str(_config.PRESETS[target.lower()].get("api_key_env") or "")
    if target and _config.delete_key(target):
        print(style.green(f"Removed saved key {target}."))
        return 0
    print(style.yellow(f"No saved key found for {target!r}."))
    return 1


def _cmd_sessions(args: argparse.Namespace, style: _Style) -> int:
    cwd = None if args.all else Path.cwd()
    rows = _session.list_sessions(cwd=cwd, limit=30)
    if not rows:
        print("No sessions found." + ("" if args.all else " (Use --all to list across all directories.)"))
        return 0
    for r in rows:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["mtime"]))
        print(f"{style.cyan(r['id'])}  {when}  turns={r['turn']:<3} ${r['cost_usd']:<6.2f} "
              f"{r['model']:<22} {style.dim(r['workdir'])}")
    return 0


def _cmd_config(args: argparse.Namespace, style: _Style) -> int:
    settings = _config.load_settings()
    if not args.key:
        print(f"Settings file: {_config.settings_path()}")
        print(f"Saved keys:    {', '.join(_config.saved_keys()) or '(none)'}\n")
        for k in _config.DEFAULT_SETTINGS:
            print(f"  {style.cyan(f'{k:22}')} = {json.dumps(settings.get(k), ensure_ascii=False)}")
        return 0
    if args.value is None:
        print(json.dumps(settings.get(args.key), ensure_ascii=False))
        return 0
    if args.key == "preset":
        updated = _config.apply_preset(settings, args.value)
        _config.save_settings({k: updated[k] for k in ("preset", "provider", "api_base", "api_key_env", "model")})
        print(style.green(f"Applied preset {args.value!r}."))
        return 0
    raw = args.value
    try:
        val = json.loads(raw)
    except ValueError:
        val = raw
    _config.save_settings({args.key: val})
    print(style.green(f"Set {args.key} = {json.dumps(val, ensure_ascii=False)}"))
    return 0


def _cmd_trust(args: argparse.Namespace, style: _Style) -> int:
    target = Path(args.path or ".").resolve()
    _session.trust_dir(target)
    print(style.green(f"Trusted {target} (AGENTS.md and project skills will load here)."))
    return 0


def _cmd_web(args: argparse.Namespace, style: _Style) -> int:
    import webbrowser
    from . import server as _server

    cwd = Path(args.cwd or ".").resolve()
    if not cwd.is_dir():
        print(style.red(f"Working directory does not exist: {cwd}"), file=sys.stderr)
        return 1
    app = _server.WebApp(default_cwd=cwd, host=args.host, port=args.port)
    app.build_server()
    print(style.bold(f"freehand4win {__version__}") + style.dim(" — Web UI"))
    print(f"  URL:     {style.cyan(app.url)}")
    print(f"  Workdir: {style.dim(str(cwd))}")
    print(style.dim("  Press Ctrl+C to stop."))
    if not args.no_browser:
        threading.Timer(0.3, lambda: webbrowser.open(app.url)).start()
    try:
        app.serve_forever()
    except KeyboardInterrupt:
        print(style.dim("\nStopping web server..."))
        app.close()
    return 0


# ---- building an Agent from CLI options + saved settings -------------------------------------------------------- #
def _resolve_overrides(args: argparse.Namespace, base_cfg: dict[str, Any]) -> dict[str, Any]:
    cfg = dict(base_cfg)
    if args.provider:
        cfg = _config.apply_preset(cfg, args.provider)
    if args.model:
        cfg["model"] = args.model
    if args.api_base:
        cfg["api_base"] = args.api_base
    if args.api_key_env is not None:
        cfg["api_key_env"] = args.api_key_env or None
    if args.shell:
        cfg["shell"] = args.shell
    if args.effort:
        cfg["reasoning_effort"] = args.effort
    if args.max_turns is not None:
        cfg["max_turns"] = args.max_turns
    if args.max_cost is not None:
        cfg["max_cost_usd"] = args.max_cost
    if args.no_stream:
        cfg["stream"] = False
    return cfg


def _open_agent(args: argparse.Namespace, cwd: Path, style: _Style, *, interactive: bool) -> tuple[_agent.Agent, bool]:
    resumed_dir: Path | None = None
    if args.session:
        resumed_dir = Path(args.session).resolve()
    elif args.resume:
        resumed_dir = _session.find_session(args.resume)
        if not resumed_dir:
            raise SystemExit(f"Session not found: {args.resume}")
    elif args.continue_last:
        resumed_dir = _session.latest_session(cwd)
        if not resumed_dir:
            print(style.dim("No previous session in this directory; starting a new one."), file=sys.stderr)

    sdir = resumed_dir or _session.new_session_dir(cwd)
    ag = _agent.Agent(sdir, workdir=cwd)
    is_existing = (sdir / ".state" / "meta.json").is_file()
    if not is_existing:
        settings = _config.load_settings()
        ag.cfg.update({k: v for k, v in settings.items() if k not in ("trusted", "channels")})
        ag.cfg["workdir"] = str(cwd)
        ag.cfg = _resolve_overrides(args, ag.cfg)
        ag.save_config()
    ag.start()
    if is_existing:
        changed = _resolve_overrides(args, ag.cfg)
        if changed != ag.cfg:
            ag.cfg = changed
            ag.shell = _shell.resolve(ag.cfg.get("shell"))
            ag.save_config()
            ag.load_prompt()
    return ag, is_existing


def _maybe_trust(cwd: Path, style: _Style, interactive: bool) -> bool:
    if _session.is_trusted(cwd):
        return True
    has_files = bool(_session.project_agents_files(cwd) or _session.discover_skills(cwd, project=True))
    if not has_files:
        return False
    if not interactive or not sys.stdin.isatty():
        return False
    print(style.yellow(f"This folder contains AGENTS.md or skills: {cwd}"))
    ans = input("Trust this folder and load its project instructions? [y/N]: ").strip().lower()
    if ans in ("y", "yes"):
        _session.trust_dir(cwd)
        return True
    return False


# ---- running a turn with responsive Ctrl+C cancellation on Windows ---------------------------------------------- #
def _run_submit(ag: _agent.Agent, text: str) -> tuple[str, str]:
    result: dict[str, Any] = {}

    def worker() -> None:
        try:
            result["val"] = ag.submit(text)
        except BaseException as exc:  # noqa: BLE001
            result["exc"] = exc

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    try:
        while t.is_alive():
            t.join(0.1)
    except KeyboardInterrupt:
        ag.cancel()
        t.join(5.0)
        raise
    if "exc" in result:
        raise result["exc"]
    return result["val"]


def _print_help(style: _Style) -> None:
    cmds = [
        ("/help", "Show this help"),
        ("/model [name]", "Show or change the model"),
        ("/provider [preset]", "Switch provider preset (" + ", ".join(_config.PRESETS) + ")"),
        ("/effort [level]", "Set reasoning effort (none | low | medium | high | xhigh)"),
        ("/shell [shell]", "Switch shell (auto | powershell | pwsh | cmd | bash)"),
        ("/context", "Show editable transcript.json path and stats"),
        ("/status", "Show session usage, cost, and directories"),
        ("/new", "Start a fresh session in this directory"),
        ("/sessions", "List recent sessions for this directory"),
        ("/export [file.md]", "Export this session to Markdown"),
        ("!<command>", "Run a shell command directly and add its output to context"),
        ("/clear", "Clear the terminal screen"),
        ("/exit", "Exit freehand4win"),
    ]
    print()
    for name, desc in cmds:
        print(f"  {style.cyan(f'{name:20}')} {desc}")
    print()


def _repl(ag: _agent.Agent, cwd: Path, args: argparse.Namespace, style: _Style, resumed: bool) -> int:
    trusted = _maybe_trust(cwd, style, interactive=True)
    display = _TerminalDisplay(style, sys.stdout, sys.stderr, headless=False)
    ag.observer = display
    first_message = not resumed and not ag.items

    print(style.bold(f"freehand4win {__version__}") + style.dim(" — give the model a Windows shell, its memory, and a meter"))
    print(style.dim(f"  model:   {ag.cfg['model']} ({ag.cfg['provider']})  effort={ag.cfg.get('reasoning_effort')}"))
    print(style.dim(f"  shell:   {ag.shell.label}"))
    print(style.dim(f"  workdir: {ag.workdir}"))
    print(style.dim(f"  session: {ag.h}"))
    print(style.yellow("  Note: No sandbox — commands run with your Windows user privileges."))
    print(style.dim("  Type a message, !<cmd> to run a command, /help for commands, Ctrl+C to interrupt.\n"))

    while True:
        try:
            line = input(style.cyan("you> "))
        except EOFError:
            print()
            return 0
        except KeyboardInterrupt:
            print()
            continue

        text = line.strip()
        if not text:
            continue

        # Multi-line paste/input helper: end a line with '\' to keep typing.
        while text.endswith("\\"):
            try:
                nxt = input(style.dim("...> "))
            except (EOFError, KeyboardInterrupt):
                break
            text = text[:-1] + "\n" + nxt

        if text.startswith("!"):
            cmd = text[1:].strip()
            if not cmd:
                continue
            out_file = ag.out_dir / f"user_{int(time.time())}.txt"
            rc, killed, dur = _shell.run(ag.shell, cmd, cwd=ag.workdir, timeout=120,
                                         outfile=out_file, env=dict(os.environ))
            output = _shell.decode(out_file.read_bytes()).replace("\r\n", "\n")
            if output.strip():
                print(output.rstrip("\n"))
            print(style.dim(f"[exit {rc}, {dur:.1f}s] (added to session context)"))
            ag.add_user_context(f"The user ran `{cmd}` directly:\n```\n{output[:12000]}\n```\n[exit {rc}]")
            continue

        if text.startswith("/"):
            parts = text.split(None, 1)
            cmd = parts[0].lower()
            arg = parts[1].strip() if len(parts) > 1 else ""
            if cmd in ("/exit", "/quit", "/q"):
                return 0
            if cmd == "/help":
                _print_help(style)
                continue
            if cmd == "/clear":
                os.system("cls" if os.name == "nt" else "clear")
                continue
            if cmd == "/status":
                print(style.dim(ag.status_line()))
                print(style.dim(f"session:    {ag.h}"))
                print(style.dim(f"transcript: {ag.h / 'transcript.json'} ({len(ag.items)} items)"))
                print(style.dim(f"model:      {ag.cfg['model']} ({ag.cfg['provider']} @ {ag.cfg['api_base']})"))
                print(style.dim(f"shell:      {ag.shell.label} ({ag.shell.exe})"))
                continue
            if cmd == "/context":
                tp = ag.h / "transcript.json"
                sz = tp.stat().st_size if tp.exists() else 0
                print(f"transcript: {tp}")
                print(f"items:      {len(ag.items)} | size: {sz:,} bytes | edits: {ag.meta.get('transcript_edits', 0)}")
                continue
            if cmd == "/model":
                if not arg:
                    print(f"model: {ag.cfg['model']} ({ag.cfg['provider']})")
                else:
                    ag.cfg["model"] = arg
                    ag.save_config()
                    print(style.green(f"Model set to {arg}."))
                continue
            if cmd == "/provider":
                if not arg:
                    print(f"provider: {ag.cfg['provider']} @ {ag.cfg['api_base']}")
                    print("presets:  " + ", ".join(_config.PRESETS))
                else:
                    try:
                        updated = _config.apply_preset(ag.cfg, arg)
                    except ValueError as exc:
                        print(style.red(str(exc)))
                        continue
                    if updated["provider"] != ag.cfg["provider"] and ag.items:
                        print(style.yellow(
                            f"Switching API format ({ag.cfg['provider']} -> {updated['provider']}) requires a fresh "
                            "session; starting /new with the new provider."
                        ))
                        ag = _agent.Agent(_session.new_session_dir(cwd), workdir=cwd)
                        ag.cfg.update(updated)
                        ag.save_config()
                        ag.start()
                        ag.observer = display
                        first_message = True
                    else:
                        ag.cfg = updated
                        ag.save_config()
                        ag.load_prompt()
                    print(style.green(f"Provider set to {ag.cfg['provider']} (model={ag.cfg['model']})."))
                continue
            if cmd == "/effort":
                if not arg:
                    print(f"reasoning_effort: {ag.cfg.get('reasoning_effort')}")
                else:
                    ag.cfg["reasoning_effort"] = None if arg in ("off", "none") else arg
                    ag.save_config()
                    print(style.green(f"Reasoning effort set to {ag.cfg['reasoning_effort']}."))
                continue
            if cmd == "/shell":
                if not arg:
                    print(f"shell: {ag.shell.label} ({ag.shell.exe})")
                else:
                    try:
                        ag.shell = _shell.resolve(arg)
                    except ValueError as exc:
                        print(style.red(str(exc)))
                        continue
                    ag.cfg["shell"] = arg
                    ag.save_config()
                    ag.load_prompt()
                    print(style.green(f"Shell set to {ag.shell.label}."))
                continue
            if cmd == "/new":
                ag = _agent.Agent(_session.new_session_dir(cwd), workdir=cwd)
                settings = _config.load_settings()
                ag.cfg.update({k: v for k, v in settings.items() if k not in ("trusted", "channels")})
                ag.cfg["workdir"] = str(cwd)
                ag.cfg = _resolve_overrides(args, ag.cfg)
                ag.save_config()
                ag.start()
                ag.observer = display
                first_message = True
                print(style.green(f"Started new session: {ag.h.name}"))
                continue
            if cmd == "/sessions":
                for r in _session.list_sessions(cwd=cwd, limit=15):
                    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["mtime"]))
                    print(f"  {style.cyan(r['id'])}  {when}  turns={r['turn']:<3} ${r['cost_usd']:<6.2f} {r['model']}")
                continue
            if cmd == "/export":
                dest = Path(arg) if arg else (cwd / f"{ag.h.name}.md")
                _session.export_markdown(ag.h, dest)
                print(style.green(f"Exported to {dest}"))
                continue
            print(style.yellow(f"Unknown command {cmd}. Type /help for commands."))
            continue

        payload = text
        if first_message:
            payload = _session.context_block(cwd, ag.shell, project=trusted) + text
            first_message = False

        try:
            status, summary = _run_submit(ag, payload)
        except (KeyboardInterrupt, _agent.Cancelled):
            print(style.yellow("\n[interrupted]"))
            continue
        except _agent.SessionBusy as exc:
            print(style.red(str(exc)))
            continue

        if status not in ("replied", "done"):
            print(style.red(f"\n[{status}] {summary}"))
        elif not ag.cfg.get("stream", True) and summary:
            print(summary)
        print(style.dim(f"\n{ag.status_line()}\n"))


def _headless(ag: _agent.Agent, prompt: str, cwd: Path, style: _Style, resumed: bool) -> int:
    trusted = _session.is_trusted(cwd)
    display = _TerminalDisplay(style, sys.stdout, sys.stderr, headless=True)
    ag.observer = display
    payload = prompt if (resumed and ag.items) else (_session.context_block(cwd, ag.shell, project=trusted) + prompt)
    try:
        status, summary = _run_submit(ag, payload)
    except (KeyboardInterrupt, _agent.Cancelled):
        print("[interrupted]", file=sys.stderr)
        return 130
    except _agent.SessionBusy as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if status in ("replied", "done"):
        print(summary)
        print(style.dim(ag.status_line()), file=sys.stderr)
        return 0
    print(f"[{status}] {summary}", file=sys.stderr)
    return 1


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="freehand4win",
        description="Minimal Windows coding agent inspired by Microsoft FreeHand: one shell tool, editable transcript, usage meter.",
    )
    p.add_argument("-V", "--version", action="version", version=f"freehand4win {__version__}")
    p.add_argument("-p", "--prompt", help="Run non-interactively: progress to stderr, final reply to stdout.")
    p.add_argument("-c", "--continue", dest="continue_last", action="store_true",
                   help="Continue the latest session in this directory.")
    p.add_argument("-r", "--resume", help="Resume a session by ID, prefix, or directory path.")
    p.add_argument("--session", help="Use a specific session directory.")
    p.add_argument("--cwd", help="Working directory for the shell tool (default: current directory).")
    p.add_argument("--provider", help="Provider preset or API type: " + ", ".join(dict.fromkeys(list(_config.PRESETS) + list(_config.PROVIDER_TYPES))))
    p.add_argument("--model", help="Model name.")
    p.add_argument("--api-base", help="API base URL.")
    p.add_argument("--api-key-env", default=None, help="Environment variable holding the API key (empty string = none).")
    p.add_argument("--shell", help="Windows shell: auto | powershell | pwsh | cmd | bash.")
    p.add_argument("--effort", help="Reasoning effort: none | low | medium | high | xhigh.")
    p.add_argument("--max-turns", type=int, default=None, help="Max ReAct iterations per message.")
    p.add_argument("--max-cost", type=float, default=None, help="Stop when session cost reaches USD limit.")
    p.add_argument("--no-stream", action="store_true", help="Disable SSE streaming.")

    sub = p.add_subparsers(dest="subcommand")
    sp_login = sub.add_parser("login", help="Save an API key (encrypted with Windows DPAPI) and select a preset.")
    sp_login.add_argument("provider", nargs="?", help="Preset name (openai, anthropic, deepseek, ...) or env var.")

    sp_logout = sub.add_parser("logout", help="Delete a saved API key.")
    sp_logout.add_argument("provider", nargs="?", help="Preset name or env var.")

    sp_sess = sub.add_parser("sessions", help="List saved sessions.")
    sp_sess.add_argument("--all", action="store_true", help="List sessions across all directories.")

    sp_cfg = sub.add_parser("config", help="Show or update default settings.")
    sp_cfg.add_argument("key", nargs="?", help="Setting key (or 'preset').")
    sp_cfg.add_argument("value", nargs="?", help="New value.")

    sp_trust = sub.add_parser("trust", help="Trust a folder so its AGENTS.md and skills load automatically.")
    sp_trust.add_argument("path", nargs="?", help="Folder path (default: current directory).")

    sp_web = sub.add_parser("web", help="Open the browser workbench UI (shares sessions & keys with CLI).")
    sp_web.add_argument("--host", default="127.0.0.1", help="Host to bind (default: 127.0.0.1).")
    sp_web.add_argument("--port", type=int, default=0, help="Port to listen on (0 = auto free port).")
    sp_web.add_argument("--no-browser", action="store_true", help="Do not automatically open the browser.")
    return p


def main(argv: list[str] | None = None) -> int:
    style = _Style(_enable_console())
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.subcommand == "login":
        return _cmd_login(args, style)
    if args.subcommand == "logout":
        return _cmd_logout(args, style)
    if args.subcommand == "sessions":
        return _cmd_sessions(args, style)
    if args.subcommand == "config":
        return _cmd_config(args, style)
    if args.subcommand == "trust":
        return _cmd_trust(args, style)
    if args.subcommand == "web":
        return _cmd_web(args, style)

    cwd = Path(args.cwd or ".").resolve()
    if not cwd.is_dir():
        print(style.red(f"Working directory does not exist: {cwd}"), file=sys.stderr)
        return 1

    ag, resumed = _open_agent(args, cwd, style, interactive=args.prompt is None)
    if args.prompt is not None:
        return _headless(ag, args.prompt, cwd, style, resumed)
    return _repl(ag, cwd, args, style, resumed)
