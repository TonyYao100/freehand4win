from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from freehand4win import shell


class TestWindowsShell(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_powershell_utf8_and_multiline(self) -> None:
        sh = shell.resolve("powershell")
        out = self.root / "ps_utf8.txt"
        cmd = "Write-Output '你好 Windows'\n$x = 6 * 7\nWrite-Output \"ans=$x\""
        rc, killed, dur = shell.run(sh, cmd, str(self.root), 15, out, dict(os.environ))
        self.assertEqual(rc, 0)
        self.assertFalse(killed)
        self.assertGreaterEqual(dur, 0.0)
        text = shell.decode(out.read_bytes()).replace("\r\n", "\n")
        self.assertIn("你好 Windows", text)
        self.assertIn("ans=42", text)

    def test_powershell_exit_codes(self) -> None:
        sh = shell.resolve("powershell")
        # Native command non-zero exit code
        rc, killed, _ = shell.run(sh, "cmd /c exit 7", str(self.root), 15, self.root / "e1.txt", dict(os.environ))
        self.assertEqual(rc, 7)
        self.assertFalse(killed)

        # Failed cmdlet at end of script -> exit 1
        rc, killed, _ = shell.run(sh, "Get-Item 'C:\\definitely_not_existing_fh4w_999'", str(self.root), 15,
                                  self.root / "e2.txt", dict(os.environ))
        self.assertEqual(rc, 1)
        self.assertFalse(killed)

        # Explicit exit code
        rc, killed, _ = shell.run(sh, "exit 3", str(self.root), 15, self.root / "e3.txt", dict(os.environ))
        self.assertEqual(rc, 3)

    def test_cmd_shell(self) -> None:
        sh = shell.resolve("cmd")
        out = self.root / "cmd.txt"
        rc, killed, _ = shell.run(sh, "echo hello_cmd\r\nexit /b 0", str(self.root), 15, out, dict(os.environ))
        self.assertEqual(rc, 0)
        self.assertFalse(killed)
        self.assertIn("hello_cmd", shell.decode(out.read_bytes()))

    def test_timeout_kills_process_tree(self) -> None:
        sh = shell.resolve("powershell")
        pid_file = self.root / "child.pid"
        out = self.root / "timeout.txt"
        py = sys.executable.replace("'", "''")
        pf = str(pid_file).replace("'", "''")
        cmd = (
            f"& '{py}' -c \"import os, time; open(r'{pf}', 'w').write(str(os.getpid())); "
            "print('started', flush=True); time.sleep(60)\""
        )
        t0 = time.monotonic()
        rc, killed, _ = shell.run(sh, cmd, str(self.root), 2.0, out, dict(os.environ))
        elapsed = time.monotonic() - t0
        self.assertTrue(killed)
        self.assertLess(elapsed, 15.0)
        # Verify the grandchild Python process was actually killed as part of the tree.
        if pid_file.exists():
            child_pid = int(pid_file.read_text().strip())
            time.sleep(0.3)
            # On Windows, os.kill(pid, 0) succeeds only if the process is still alive.
            with self.assertRaises(OSError):
                os.kill(child_pid, 0)

    def test_cancel_stops_running_command(self) -> None:
        sh = shell.resolve("powershell")
        out = self.root / "cancel.txt"
        flag = threading.Event()
        timer = threading.Timer(1.0, flag.set)
        timer.start()
        try:
            t0 = time.monotonic()
            _, killed, _ = shell.run(sh, "Start-Sleep -Seconds 30", str(self.root), 30, out,
                                     dict(os.environ), cancelled=flag.is_set)
            elapsed = time.monotonic() - t0
        finally:
            timer.cancel()
        self.assertFalse(killed)
        self.assertLess(elapsed, 10.0)

    def test_invalid_shell_raises(self) -> None:
        with self.assertRaises(ValueError):
            shell.resolve("nonexistent_shell_xyz")

    def test_auto_skips_third_party_windowsapps_pwsh(self) -> None:
        fake_codex = self.root / "WindowsApps" / "OpenAI.CodexPrimaryRuntime" / "pwsh.exe"
        fake_codex.parent.mkdir(parents=True)
        fake_codex.write_bytes(b"")
        fake_std = self.root / "ProgramFiles" / "PowerShell" / "7" / "pwsh.exe"
        fake_std.parent.mkdir(parents=True)
        fake_std.write_bytes(b"")

        # Prefers standard ProgramFiles\PowerShell\7 over WindowsApps earlier in PATH
        env_both = {
            "ProgramFiles": str(self.root / "ProgramFiles"),
            "ProgramW6432": "",
            "ProgramFiles(x86)": "",
            "PATH": f"{fake_codex.parent}{os.pathsep}{fake_std.parent}",
        }
        with mock.patch.dict(os.environ, env_both, clear=False):
            sh = shell.resolve("auto")
            self.assertEqual(Path(sh.exe).resolve(), fake_std.resolve())

        # If ONLY a third-party WindowsApps pwsh exists, auto falls back to Windows PowerShell 5.1
        env_only_codex = {
            "ProgramFiles": str(self.root / "empty_pf"),
            "ProgramW6432": "",
            "ProgramFiles(x86)": "",
            "PATH": str(fake_codex.parent),
        }
        with mock.patch.dict(os.environ, env_only_codex, clear=False):
            with mock.patch("freehand4win.shell.shutil.which", side_effect=lambda name: str(fake_codex) if name == "pwsh" else None):
                sh = shell.resolve("auto")
                self.assertEqual(sh.kind, "powershell")

    def test_pwsh_missing_exe_falls_back_to_powershell(self) -> None:
        broken = shell.Shell("pwsh", str(self.root / "gone_pwsh.exe"), "PowerShell 7 (pwsh)")
        out = self.root / "fallback.txt"
        rc, killed, _ = shell.run(broken, "Write-Output 'fallback_ok'", str(self.root), 15, out, dict(os.environ))
        self.assertEqual(rc, 0)
        self.assertFalse(killed)
        self.assertEqual(broken.kind, "powershell")
        self.assertIn("fallback_ok", shell.decode(out.read_bytes()))


if __name__ == "__main__":
    unittest.main()
