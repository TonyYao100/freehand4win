from __future__ import annotations

import base64
import json
import os
import re
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from unittest import mock

from freehand4win import config as _config
from freehand4win import server as _server
from tests.test_agent_and_providers import PNG_1X1, _FakeServer

NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _req(url: str, method: str = "GET", body: dict[str, Any] | None = None, token: str | None = None) -> tuple[int, Any]:
    headers: dict[str, str] = {}
    if token is not None:
        headers["X-FH4W-Token"] = token
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with NO_PROXY_OPENER.open(req, timeout=15) as resp:
            raw = resp.read()
            ctype = resp.headers.get("Content-Type", "")
            return resp.status, (json.loads(raw.decode("utf-8")) if "application/json" in ctype else raw)
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw.decode("utf-8"))
        except ValueError:
            return exc.code, raw


class TestWebUI(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.work = self.root / "work"
        self.work.mkdir(parents=True)
        (self.work / "readme.md").write_text("# Demo\nHello Windows\n", encoding="utf-8")
        (self.work / "dot.png").write_bytes(PNG_1X1)
        self.env_patch = mock.patch.dict(os.environ, {"FREEHAND4WIN_HOME": str(self.home)}, clear=False)
        self.env_patch.start()

        self.app = _server.WebApp(default_cwd=self.work, host="127.0.0.1", port=0)
        self.app.build_server()
        self.srv_thread = threading.Thread(target=self.app.serve_forever, daemon=True)
        self.srv_thread.start()
        self.base = self.app.url
        self.tok = self.app.token

    def tearDown(self) -> None:
        self.app.close()
        self.env_patch.stop()
        self.tmp.cleanup()

    def test_static_assets_and_csrf(self) -> None:
        code, html_b = _req(f"{self.base}/")
        self.assertEqual(code, 200)
        html = html_b.decode("utf-8")
        self.assertIn(f'content="{self.tok}"', html)
        self.assertNotIn("__FH4W_TOKEN__", html)

        for asset in ("/app.css", "/md.js", "/app.js", "/favicon.svg"):
            c, _ = _req(f"{self.base}{asset}")
            self.assertEqual(c, 200, asset)

        # Static path traversal blocked
        c, _ = _req(f"{self.base}/../server.py")
        self.assertEqual(c, 404)

        # CSRF check blocks mutating call without token
        c, _ = _req(f"{self.base}/api/sessions", method="POST", body={"workdir": str(self.work)})
        self.assertEqual(c, 403)

    def test_workbench_files_transcript_terminal_and_keys(self) -> None:
        # Save DPAPI key through API
        c, res = _req(f"{self.base}/api/keys", "POST", {"env_name": "TEST_WEB_KEY", "key": "sk-web-123"}, self.tok)
        self.assertEqual(c, 200)
        self.assertEqual(_config.api_key("TEST_WEB_KEY"), "sk-web-123")

        c, st = _req(f"{self.base}/api/state")
        self.assertEqual(c, 200)
        self.assertEqual(st["key_status"]["TEST_WEB_KEY"], "dpapi")

        # Delete key
        c, _ = _req(f"{self.base}/api/keys/TEST_WEB_KEY", "DELETE", token=self.tok)
        self.assertEqual(c, 200)
        self.assertIsNone(_config.api_key("TEST_WEB_KEY"))

        # Create session
        c, created = _req(f"{self.base}/api/sessions", "POST", {"workdir": str(self.work), "shell": "powershell"}, self.tok)
        self.assertEqual(c, 201)
        sid = created["id"]

        # Files browser & preview
        c, files = _req(f"{self.base}/api/sessions/{sid}/files")
        self.assertEqual(c, 200)
        names = [e["name"] for e in files["entries"]]
        self.assertIn("readme.md", names)
        self.assertIn("dot.png", names)

        c, md_file = _req(f"{self.base}/api/sessions/{sid}/file?path=readme.md")
        self.assertEqual(c, 200)
        self.assertEqual(md_file["kind"], "markdown")
        self.assertIn("Hello Windows", md_file["text"])

        c, img_file = _req(f"{self.base}/api/sessions/{sid}/file?path=dot.png")
        self.assertEqual(c, 200)
        self.assertEqual(img_file["kind"], "image")
        self.assertTrue(img_file["data_url"].startswith("data:image/png;base64,"))

        # Path traversal rejected
        c, _ = _req(f"{self.base}/api/sessions/{sid}/file?path=../home/settings.json")
        self.assertEqual(c, 400)

        # Git endpoint on non-git folder
        c, git = _req(f"{self.base}/api/sessions/{sid}/git")
        self.assertEqual(c, 200)
        self.assertFalse(git["is_repo"])

        # Integrated terminal runs Windows shell without touching transcript.json
        c, term = _req(f"{self.base}/api/sessions/{sid}/terminal", "POST",
                       {"command": "Write-Output 'term_hello'"}, self.tok)
        self.assertEqual(c, 200)
        self.assertEqual(term["exit_code"], 0)
        self.assertIn("term_hello", term["output"])

        # Transcript viewer & editor
        c, tr = _req(f"{self.base}/api/sessions/{sid}/transcript")
        self.assertEqual(c, 200)
        c, bad = _req(f"{self.base}/api/sessions/{sid}/transcript", "PUT", {"text": "not json"}, self.tok)
        self.assertEqual(c, 400)
        edited = json.dumps({"items": [{"type": "message", "role": "user",
                                        "content": [{"type": "input_text", "text": "manual edit"}]}]})
        c, ok = _req(f"{self.base}/api/sessions/{sid}/transcript", "PUT", {"text": edited}, self.tok)
        self.assertEqual(c, 200)
        self.assertEqual(ok["items_count"], 1)

        # Export markdown & delete session
        c, md_bytes = _req(f"{self.base}/api/sessions/{sid}/export")
        self.assertEqual(c, 200)
        self.assertIn(sid, md_bytes.decode("utf-8"))

        c, _ = _req(f"{self.base}/api/sessions/{sid}", "DELETE", token=self.tok)
        self.assertEqual(c, 200)

    def test_live_sse_turn_with_tool_and_image(self) -> None:
        def script(path: str, body: dict[str, Any], n: int) -> tuple[int, str, str]:
            if n == 1:
                # Confirm image attachment arrived in the first user message
                parts = body["input"][0]["content"]
                self.assertTrue(any(p.get("type") == "input_image" for p in parts))
                call_args = json.dumps({"command": "Write-Output 'web_shell_ok'", "description": "Print confirmation"})
                final = {
                    "status": "completed",
                    "output": [{"type": "function_call", "call_id": "wc1", "name": "shell", "arguments": call_args}],
                    "usage": {"input_tokens": 300, "output_tokens": 40},
                }
                return 200, "text/event-stream", (
                    f"data: {json.dumps({'type': 'response.completed', 'response': final})}\n\n"
                )
            final = {
                "status": "completed",
                "output": [{"type": "message", "role": "assistant",
                            "content": [{"type": "output_text", "text": "All done on Windows!"}]}],
                "usage": {"input_tokens": 420, "output_tokens": 25},
            }
            return 200, "text/event-stream", (
                f"data: {json.dumps({'type': 'response.output_text.delta', 'delta': 'All done on Windows!'})}\n\n"
                f"data: {json.dumps({'type': 'response.completed', 'response': final})}\n\n"
            )

        fake = _FakeServer(script)
        try:
            c, created = _req(f"{self.base}/api/sessions", "POST", {
                "workdir": str(self.work), "provider": "openai-responses",
                "api_base": fake.url, "api_key_env": "", "model": "gpt-6-astra", "shell": "powershell",
            }, self.tok)
            self.assertEqual(c, 201)
            sid = created["id"]

            # Subscribe to SSE stream in background thread
            seen: list[tuple[str, dict[str, Any]]] = []
            done_evt = threading.Event()
            ready_evt = threading.Event()

            def read_sse() -> None:
                with NO_PROXY_OPENER.open(f"{self.base}/api/sessions/{sid}/events", timeout=15) as resp:
                    ev_name = None
                    for raw in resp:
                        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                        if line.startswith("event:"):
                            ev_name = line[6:].strip()
                        elif line.startswith("data:") and ev_name:
                            payload = json.loads(line[5:].strip())
                            seen.append((ev_name, payload))
                            if ev_name == "hello":
                                ready_evt.set()
                            if ev_name == "turn_done":
                                done_evt.set()
                                return

            t = threading.Thread(target=read_sse, daemon=True)
            t.start()
            self.assertTrue(ready_evt.wait(5.0))

            data_url = "data:image/png;base64," + base64.b64encode(PNG_1X1).decode("ascii")
            c, _ = _req(f"{self.base}/api/sessions/{sid}/send", "POST", {
                "text": "Check image and echo", "images": [{"name": "dot.png", "data_url": data_url}],
            }, self.tok)
            self.assertEqual(c, 202)
            self.assertTrue(done_evt.wait(15.0))

            names = [ev for ev, _ in seen]
            self.assertIn("turn_start", names)
            self.assertIn("tool_start", names)
            self.assertIn("tool_end", names)
            self.assertIn("stream", names)
            self.assertIn("turn_done", names)
            done_payload = [d for ev, d in seen if ev == "turn_done"][-1]
            self.assertEqual(done_payload["status"], "replied")
            self.assertEqual(done_payload["summary"], "All done on Windows!")

            # Reloading the session restores the parsed timeline
            c, detail = _req(f"{self.base}/api/sessions/{sid}")
            self.assertEqual(c, 200)
            kinds = [e["kind"] for e in detail["timeline"]]
            self.assertEqual(kinds, ["user", "tool", "assistant"])
            self.assertIn("web_shell_ok", detail["timeline"][1]["output"])
        finally:
            fake.close()

    def test_custom_api_base_preserved_inline_key_fetch_models_and_delete_running(self) -> None:
        import http.server

        class ModelsHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/v1/models":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({
                        "data": [{"id": "gpt-6.3-astra"}, {"id": "claude-opus-5-5"}, {"id": "deepseek-v4-pro"}]
                    }).encode("utf-8"))
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:  # noqa: N802
                # Block long enough to test deleting while a turn is in flight
                time.sleep(2.0)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, fmt: str, *args: Any) -> None:
                pass

        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), ModelsHandler)
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        custom_base = f"http://127.0.0.1:{httpd.server_address[1]}/v1"
        try:
            # 1) Save settings with custom api_base + inline api_key under preset "openai"
            c, res = _req(f"{self.base}/api/settings", "PUT", {
                "preset": "openai",
                "provider": "openai-chat",
                "api_base": custom_base,
                "model": "gpt-6.3-astra",
                "api_key_env": "TEST_INLINE_KEY",
                "api_key": "sk-inline-999",
            }, self.tok)
            self.assertEqual(c, 200)
            self.assertEqual(_config.api_key("TEST_INLINE_KEY"), "sk-inline-999")

            # 2) Fetch models automatically from custom_base
            c, mres = _req(f"{self.base}/api/models", "POST", {}, self.tok)
            self.assertEqual(c, 200)
            self.assertEqual(mres["models"], ["claude-opus-5-5", "deepseek-v4-pro", "gpt-6.3-astra"])

            # 3) Creating a new session preserves custom_base even when preset is passed as "openai"
            c, created = _req(f"{self.base}/api/sessions", "POST", {
                "workdir": str(self.work), "preset": "openai", "model": "gpt-6.3-astra",
            }, self.tok)
            self.assertEqual(c, 201)
            sid = created["id"]
            c, detail = _req(f"{self.base}/api/sessions/{sid}")
            self.assertEqual(detail["cfg"]["api_base"], custom_base)
            self.assertEqual(detail["cfg"]["provider"], "openai-chat")

            # 4) Delete session while a turn is actively running (must stop, wait, and remove folder cleanly)
            c, _ = _req(f"{self.base}/api/sessions/{sid}/send", "POST", {"text": "hello"}, self.tok)
            self.assertEqual(c, 202)
            time.sleep(0.15)
            c, _ = _req(f"{self.base}/api/sessions/{sid}", "DELETE", token=self.tok)
            self.assertEqual(c, 200)
            time.sleep(0.2)
            c, listing = _req(f"{self.base}/api/sessions")
            self.assertEqual([s["id"] for s in listing["sessions"]], [])
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    unittest.main()
