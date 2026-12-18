"""The one tool's machinery on Windows: run a command in PowerShell (or cmd / Git Bash), kill its whole process tree
after a timeout, and decode what it printed.

Why a script file rather than `-Command`: multi-line commands, here-strings and quotes survive unchanged, and there is
no 32K command-line limit. The file is written with a BOM because Windows PowerShell 5.1 reads BOM-less scripts in the
ANSI code page.
"""
from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

# One line, so that line numbers in PowerShell's error messages are off by exactly one.
PS_PRELUDE = (
    "$ProgressPreference='SilentlyContinue'; "
    "try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false } catch {}; "
    "$OutputEncoding = New-Object System.Text.UTF8Encoding $false; "
    "if ($PSStyle) { try { $PSStyle.OutputRendering = 'PlainText' } catch {} }; "
    "$global:LASTEXITCODE = 0\n"
)
# Like bash, the exit code is that of the last statement: a failed native command gives its own code, a failed cmdlet 1.
PS_EPILOGUE = (
    "\n$__fh4w_ok = $?; if (-not $__fh4w_ok) { if ($global:LASTEXITCODE) { exit $global:LASTEXITCODE } "
    "else { exit 1 } }; exit 0\n"
)
CMD_PRELUDE = "@echo off\r\nchcp 65001 >nul\r\n"
CMD_EPILOGUE = "\r\nexit /b %errorlevel%\r\n"


@dataclass
class Shell:
    kind: str          # powershell | pwsh | cmd | bash
    exe: str
    label: str         # how the model is told which shell it has

    def background_hint(self) -> str:
        if self.kind in ("powershell", "pwsh"):
            return ("For a job that should keep running (a server, a watcher), start it detached and log to a file: "
                    "Start-Process -WindowStyle Hidden -FilePath " + self.kind + " -ArgumentList "
                    "'-NoProfile','-Command','CMD *> LOG'  then read LOG later; stop it with Stop-Process.")
        if self.kind == "cmd":
            return ('For a job that should keep running, start it detached and log to a file: '
                    'start "" /b cmd /c "CMD > LOG 2>&1"  then read LOG later.')
        return "For a job that should keep running, start it detached and log to a file: nohup CMD > LOG 2>&1 &"


def _git_bash() -> str | None:
    # Not C:\Windows\System32\bash.exe: that is WSL, a different machine as far as paths go.
    git = shutil.which("git")
    candidates = []
    if git:
        root = Path(git).resolve().parent.parent
        candidates += [root / "bin" / "bash.exe", root.parent / "bin" / "bash.exe"]
    for env in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(env)
        if base:
            candidates += [Path(base) / "Git" / "bin" / "bash.exe", Path(base) / "Programs" / "Git" / "bin" / "bash.exe"]
    for c in candidates:
        if c.is_file():
            return str(c)
    return None


def _is_windowsapps(path: str) -> bool:
    norm = path.replace("/", "\\").lower()
    return "\\windowsapps\\" in norm


def _find_pwsh(*, allow_third_party_windowsapps: bool = False) -> str | None:
    """Locate pwsh.exe, preferring standard installs over ephemeral WindowsApps sandbox bundles."""
    std_candidates: list[Path] = []
    for env in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
        base = os.environ.get(env)
        if base:
            std_candidates.append(Path(base) / "PowerShell" / "7" / "pwsh.exe")
    for c in std_candidates:
        if c.is_file():
            return str(c)

    winapps_ms: str | None = None
    winapps_other: str | None = None
    exe_names = ("pwsh.exe", "pwsh.EXE", "pwsh") if os.name == "nt" else ("pwsh",)
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        d = entry.strip().strip('"')
        if not d:
            continue
        for name in exe_names:
            cand = Path(d) / name
            try:
                if not cand.is_file():
                    continue
            except OSError:
                continue
            s = str(cand)
            if not _is_windowsapps(s):
                return s
            if "microsoft.powershell" in s.lower():
                winapps_ms = winapps_ms or s
            else:
                winapps_other = winapps_other or s

    if winapps_ms:
        return winapps_ms
    if allow_third_party_windowsapps and winapps_other:
        return winapps_other
    found = shutil.which("pwsh")
    if found and (allow_third_party_windowsapps or not _is_windowsapps(found) or "microsoft.powershell" in found.lower()):
        return found
    return None


def resolve(setting: str | None = None) -> Shell:
    """The shell named by *setting* (auto | powershell | pwsh | cmd | bash, or a path to one of them)."""
    want = (setting or "auto").strip()
    low = want.lower()
    if low in ("auto", ""):
        pwsh = _find_pwsh(allow_third_party_windowsapps=False)
        if pwsh:
            return Shell("pwsh", pwsh, "PowerShell 7 (pwsh)")
        low = "powershell"
    if low in ("powershell", "windows-powershell"):
        exe = shutil.which("powershell") or os.path.join(
            os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
        return Shell("powershell", exe, "Windows PowerShell 5.1")
    if low == "pwsh":
        exe = _find_pwsh(allow_third_party_windowsapps=True)
        if not exe:
            raise ValueError("pwsh (PowerShell 7) is not installed; use shell=powershell or install it")
        return Shell("pwsh", exe, "PowerShell 7 (pwsh)")
    if low == "cmd":
        return Shell("cmd", os.environ.get("ComSpec") or "cmd.exe", "cmd.exe")
    if low in ("bash", "git-bash", "gitbash"):
        exe = _git_bash()
        if not exe:
            raise ValueError("Git Bash was not found; install Git for Windows or use shell=powershell")
        return Shell("bash", exe, "Git Bash (bash -lc)")
    p = Path(want)
    if p.is_file():
        name = p.stem.lower()
        kind = "pwsh" if name == "pwsh" else "powershell" if name == "powershell" else "cmd" if name == "cmd" else "bash"
        return Shell(kind, str(p), f"{p.name}")
    raise ValueError(f"unknown shell {want!r}: use auto, powershell, pwsh, cmd or bash")


def argv_for(shell: Shell, command: str, script_base: Path) -> list[str]:
    """The process to start for *command*; PowerShell and cmd get a script file next to *script_base*."""
    if shell.kind in ("powershell", "pwsh"):
        script = script_base.with_suffix(".ps1")
        script.write_text(PS_PRELUDE + command + PS_EPILOGUE, encoding="utf-8-sig")
        return [shell.exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                "-File", str(script)]
    if shell.kind == "cmd":
        script = script_base.with_suffix(".cmd")
        script.write_bytes((CMD_PRELUDE + command.replace("\r\n", "\n").replace("\n", "\r\n") + CMD_EPILOGUE)
                           .encode("utf-8"))
        return [shell.exe, "/d", "/c", str(script)]
    return [shell.exe, "-lc", command]


def child_env(env: dict[str, str]) -> dict[str, str]:
    out = dict(env)
    out.setdefault("PYTHONIOENCODING", "utf-8")
    out.setdefault("PYTHONUTF8", "1")
    out["CHERE_INVOKING"] = "1"      # Git Bash's login profile would otherwise cd to $HOME
    out.setdefault("GIT_PAGER", "cat")
    out.setdefault("PAGER", "cat")
    out.setdefault("NO_COLOR", "1")
    return out


def kill_tree(pid: int) -> None:
    """Kill *pid* and every process it started. Windows has no process groups to signal; taskkill walks the tree."""
    try:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW,
                       timeout=30)
    except (OSError, subprocess.SubprocessError):
        pass


def oem_encoding() -> str:
    try:
        return f"cp{ctypes.windll.kernel32.GetOEMCP()}"     # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        return "mbcs"


def decode(raw: bytes) -> str:
    """UTF-8 when it is (the prelude asks for it); otherwise the console code page native tools still use, e.g. GBK."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    for enc in (oem_encoding(), "mbcs"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


def run(shell: Shell, command: str, cwd: str, timeout: float, outfile: Path, env: dict[str, str],
        on_start: Callable[[subprocess.Popen], None] | None = None,
        cancelled: Callable[[], bool] | None = None) -> tuple[int, bool, float]:
    """Run *command*, writing combined stdout+stderr to *outfile*. Returns (exit code, killed by timeout, seconds).

    Output goes to a file, not a pipe: a detached grandchild that keeps a pipe open would otherwise hang the wait.
    The command gets its own process group so that Ctrl+C in the console reaches this program, not the command.
    """
    argv = argv_for(shell, command, outfile)
    t0 = time.monotonic()
    with open(outfile, "wb") as f:
        try:
            p = subprocess.Popen(argv, cwd=cwd, stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                 env=child_env(env), creationflags=CREATE_NEW_PROCESS_GROUP)
        except FileNotFoundError as exc:
            if shell.kind == "pwsh":
                fallback = resolve("powershell")
                if fallback.exe.lower() != shell.exe.lower():
                    fb_argv = [fallback.exe, *argv[1:]]
                    try:
                        p = subprocess.Popen(fb_argv, cwd=cwd, stdout=f, stderr=subprocess.STDOUT,
                                             stdin=subprocess.DEVNULL, env=child_env(env),
                                             creationflags=CREATE_NEW_PROCESS_GROUP)
                        shell.kind, shell.exe, shell.label = fallback.kind, fallback.exe, fallback.label
                    except FileNotFoundError as exc2:
                        raise FileNotFoundError(
                            f"{exc2} (shell executable not found: {argv[0]}; fallback failed: {fb_argv[0]})"
                        ) from None
                else:
                    raise FileNotFoundError(f"{exc} (shell executable not found: {argv[0]})") from None
            else:
                raise FileNotFoundError(f"{exc} (shell executable not found: {argv[0]})") from None
        if on_start:
            on_start(p)
        deadline = t0 + timeout
        killed = False
        try:
            while True:
                try:
                    rc = p.wait(timeout=0.1)
                    break
                except subprocess.TimeoutExpired:
                    pass
                if cancelled and cancelled():
                    kill_tree(p.pid)
                    rc = p.wait()
                    break
                if time.monotonic() >= deadline:
                    killed = True
                    kill_tree(p.pid)
                    try:
                        rc = p.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        p.kill()
                        rc = p.wait()
                    break
        except BaseException:
            kill_tree(p.pid)
            raise
    return rc, killed, time.monotonic() - t0
