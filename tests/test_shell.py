from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
