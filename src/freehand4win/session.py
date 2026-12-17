"""Session storage, project trust, environment context block, AGENTS.md and SKILL.md discovery, and Markdown export."""
from __future__ import annotations

import os
import platform
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from . import config as _config
from . import shell as _shell


def sessions_dir() -> Path:
    d = _config.home() / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    return d


def new_session_dir(cwd: Path) -> Path:
    slug = "".join(c if c.isalnum() or c in "-_" else "_" for c in cwd.name)[:24].strip("_") or "session"
    sid = f"{time.strftime('%Y%m%d-%H%M%S')}-{slug}-{uuid.uuid4().hex[:6]}"
    d = sessions_dir() / sid
    d.mkdir(parents=True, exist_ok=True)
    return d


def list_sessions(cwd: Path | None = None, limit: int = 20) -> list[dict[str, Any]]:
    want = os.path.normcase(str(cwd.resolve())) if cwd else None
    out: list[dict[str, Any]] = []
    base = sessions_dir()
    if not base.is_dir():
        return []
    for d in base.iterdir():
        if not d.is_dir():
            continue
        meta = _config.read_json(d / ".state" / "meta.json", None)
        if not isinstance(meta, dict):
            continue
        workdir = str(meta.get("workdir") or "")
        if want and os.path.normcase(workdir) != want:
            continue
        mtime = (d / ".state" / "meta.json").stat().st_mtime
        out.append({
            "id": d.name,
            "path": d,
            "workdir": workdir,
            "model": meta.get("model") or "",
            "provider": meta.get("provider") or "",
            "turn": int(meta.get("turn") or 0),
            "cost_usd": float(meta.get("cost_usd") or 0.0),
            "status": meta.get("status") or "idle",
            "mtime": mtime,
        })
    out.sort(key=lambda x: x["mtime"], reverse=True)
    return out[:limit]


def find_session(ref: str) -> Path | None:
    p = Path(ref)
    if p.is_dir() and (p / ".state" / "meta.json").is_file():
        return p.resolve()
    base = sessions_dir()
    exact = base / ref
    if exact.is_dir():
        return exact
    matches = [d for d in sorted(base.iterdir(), reverse=True) if d.is_dir() and (d.name.startswith(ref) or ref in d.name)]
    return matches[0] if matches else None


def latest_session(cwd: Path) -> Path | None:
    found = list_sessions(cwd=cwd, limit=1)
    return found[0]["path"] if found else None


# ---- project trust (untrusted folders do not load AGENTS.md or project skills) ---------------------------------- #
def _norm(p: Path) -> str:
    return os.path.normcase(str(p.resolve()))


def is_trusted(cwd: Path) -> bool:
    target = _norm(cwd)
    for raw in _config.load_settings().get("trusted") or []:
        try:
            root = _norm(Path(raw))
        except OSError:
            continue
        if target == root or target.startswith(root.rstrip("\\/") + os.sep):
            return True
    return False


def trust_dir(cwd: Path) -> None:
    settings = _config.load_settings()
    trusted = list(settings.get("trusted") or [])
    norm_path = str(cwd.resolve())
    if not is_trusted(cwd):
        trusted.append(norm_path)
        _config.save_settings({"trusted": trusted})


# ---- environment, AGENTS.md, SKILL.md -------------------------------------------------------------------------- #
def git_root(cwd: Path) -> Path | None:
    try:
        r = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=str(cwd), capture_output=True, text=True, timeout=3,
            creationflags=_shell.CREATE_NO_WINDOW,
        )
        if r.returncode == 0 and r.stdout.strip():
            return Path(r.stdout.strip()).resolve()
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def environment(cwd: Path, shell: _shell.Shell) -> str:
    os_name = f"Windows {platform.release()} ({platform.version()})" if platform.system() == "Windows" else (
        f"{platform.system()} {platform.release()}"
    )
    lines = [
        f"cwd: {cwd}",
        f"os: {os_name} ({platform.machine()})",
        f"shell: {shell.label} ({shell.exe})",
        f"date: {time.strftime('%Y-%m-%d')}",
    ]
    root = git_root(cwd)
    if root:
        lines.append(f"git repository: {root}")
    return "\n".join(lines)


def user_agents_file() -> Path | None:
    f = _config.home() / "AGENTS.md"
    return f if f.is_file() else None


def project_agents_files(cwd: Path) -> list[Path]:
    root = git_root(cwd) or cwd
    seen: set[str] = set()
    files: list[Path] = []
    cur = cwd.resolve()
    chain = [cur]
    while cur != cur.parent:
        if _norm(cur) == _norm(root):
            break
        cur = cur.parent
        chain.append(cur)
    for d in reversed(chain):
        cand = d / "AGENTS.md"
        if cand.is_file():
            key = _norm(cand)
            if key not in seen:
                seen.add(key)
                files.append(cand)
    return files


def _front_matter(text: str) -> dict[str, str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    out: dict[str, str] = {}
    key: str | None = None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if key and line[:1] in (" ", "\t"):
            out[key] = (out[key] + " " + line.strip()).strip()
        elif ":" in line:
            k, v = line.split(":", 1)
            key = k.strip()
            v = v.strip()
            if v in (">", "|"):
                out[key] = ""
            else:
                out[key] = v.strip("\"'")
    return out


def discover_skills(cwd: Path, project: bool = True) -> list[dict[str, str]]:
    roots = [_config.home() / "skills"]
    if project:
        root = git_root(cwd) or cwd
        roots += [root / ".freehand4win" / "skills", root / ".agents" / "skills", cwd / "skills"]
    seen: set[str] = set()
    found: list[dict[str, str]] = []
    for base in roots:
        if not base.is_dir():
            continue
        for skill_md in sorted(base.glob("*/SKILL.md")):
            key = _norm(skill_md)
            if key in seen:
                continue
            seen.add(key)
            try:
                fm = _front_matter(skill_md.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
            name = fm.get("name") or skill_md.parent.name
            desc = fm.get("description") or ""
            if desc:
                found.append({"name": name, "description": desc, "path": str(skill_md)})
    return found


def context_block(cwd: Path, shell: _shell.Shell, project: bool = True, max_chars: int = 32000) -> str:
    """Sent once at the start of a session as part of the first user message."""
    parts = [f"<environment>\n{environment(cwd, shell)}\n</environment>"]
    mine = user_agents_file()
    files: list[tuple[Path, str]] = ([(mine, "user_instructions")] if mine else []) + [
        (f, "project_instructions") for f in (project_agents_files(cwd) if project else [])
    ]
    for f, tag in files:
        text = f.read_text(encoding="utf-8", errors="replace").strip()
        if len(text) > max_chars:
            text = text[:max_chars] + f"\n…[truncated; full file: {f}]"
        if text:
            parts.append(f'<{tag} path="{f}">\n{text}\n</{tag}>')
    skills = discover_skills(cwd, project=project)
    if skills:
        rows = "\n".join(f"- {s['name']}: {s['description']} ({s['path']})" for s in skills)
        parts.append(
            "<skills>\nInstructions kept for particular kinds of task, one file each. "
            f"Read a file when your task matches its description.\n{rows}\n</skills>"
        )
    return "<context>\n" + "\n".join(parts) + "\n</context>\n\n"


def export_markdown(session_dir: Path, out_path: Path) -> Path:
    """Export a session's journal to a readable Markdown file."""
    meta = _config.read_json(session_dir / ".state" / "meta.json", {})
    lines = [
        f"# freehand4win session `{session_dir.name}`",
        "",
        f"- **Model**: `{meta.get('model', '')}` (`{meta.get('provider', '')}`)",
        f"- **Workdir**: `{meta.get('workdir', '')}`",
        f"- **Turns**: {meta.get('turn', 0)} | **Cost**: ${float(meta.get('cost_usd') or 0.0):.4f}",
        "",
        "---",
        "",
    ]
    journal = session_dir / "log" / "journal.jsonl"
    if journal.is_file():
        import json
        for raw in journal.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                rec = json.loads(raw)
            except ValueError:
                continue
            kind = rec.get("kind")
            if kind == "user":
                lines += ["## User", "", str(rec.get("text") or ""), ""]
            elif kind == "assistant":
                lines += ["## Assistant", "", str(rec.get("text") or ""), ""]
            elif kind == "tool_call":
                lines += [f"### Tool Call: `{rec.get('tool')}`", "", "```json", str(rec.get("args") or ""), "```", ""]
            elif kind == "tool_result":
                lines += [
                    f"> Exit `{rec.get('exit_code')}` in `{rec.get('duration_s')}s` "
                    f"(`{rec.get('chars')} chars`, output: `{rec.get('output')}`)",
                    "",
                ]
            elif kind == "transcript_edit":
                lines += [
                    f"> *Model edited transcript.json ({rec.get('items_before')} → {rec.get('items_after')} items)*",
                    "",
                ]
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return out_path
