from __future__ import annotations

import base64
import http.server
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from freehand4win import agent as _agent
from freehand4win import cli as _cli
from freehand4win import config as _config
from freehand4win import providers as _providers
from freehand4win import session as _session
from freehand4win import shell as _shell

# Minimal 1x1 valid PNG
PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


class _FakeServer:
    """In-process HTTP server returning scripted responses and recording every request body."""

    def __init__(self, handler_fn: Any) -> None:
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self._handler_fn = handler_fn

        server_ref = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                server_ref.requests.append((self.path, body))
                try:
                    status, ctype, payload = server_ref._handler_fn(self.path, body, len(server_ref.requests))
                except Exception as exc:  # noqa: BLE001
                    status, ctype, payload = 400, "application/json", json.dumps({"error": {"message": f"TEST_ERR: {exc}"}})
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.end_headers()
                self.wfile.write(payload.encode("utf-8"))

            def log_message(self, fmt: str, *args: Any) -> None:
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/v1"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


class TestAgentAndProviders(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.work = self.root / "work"
        self.work.mkdir(parents=True)
        self.env_patch = mock.patch.dict(os.environ, {"FREEHAND4WIN_HOME": str(self.home)}, clear=False)
        self.env_patch.start()

    def tearDown(self) -> None:
        self.env_patch.stop()
        self.tmp.cleanup()

    def test_responses_react_loop_and_midturn_transcript_edit(self) -> None:
        """Verifies the signature FreeHand feature: the model edits its own transcript.json via the shell tool."""
        sdir = self.root / "sess_resp"
        tp = str(sdir / "transcript.json").replace("'", "''")

        def script(path: str, body: dict[str, Any], n: int) -> tuple[int, str, str]:
            self.assertEqual(path, "/v1/responses")
            if n == 1:
                # Ask the shell tool to write a file AND shorten transcript.json by replacing item 0's text.
                ps_cmd = (
                    "Set-Content -Path hello.txt -Value 'from_freehand4win' -Encoding UTF8; "
                    f"$t = Get-Content -Raw '{tp}' | ConvertFrom-Json; "
                    "$t.items[0].content[0].text = 'SHORTENED_TASK'; "
                    f"$t | ConvertTo-Json -Depth 10 | Set-Content -Path '{tp}' -Encoding UTF8; "
                    "Write-Output 'edited_ok'"
                )
                call_args = json.dumps({"command": ps_cmd, "description": "Create hello.txt and prune transcript"})
                final = {
                    "status": "completed",
                    "output": [
                        {"type": "function_call", "call_id": "call_1", "name": "shell", "arguments": call_args}
                    ],
                    "usage": {"input_tokens": 1000, "output_tokens": 120,
                              "input_tokens_details": {"cached_tokens": 200}},
                }
                sse_body = (
                    "event: response.completed\n"
                    f"data: {json.dumps({'type': 'response.completed', 'response': final})}\n\n"
                )
                return 200, "text/event-stream", sse_body

            # Turn 2: confirm the edited transcript arrived at the API, plus the tool result & harness note!
            items = body["input"]
            self.assertEqual(items[0]["content"][0]["text"], "SHORTENED_TASK")
            joined = json.dumps(items)
            self.assertIn("edited_ok", joined)
            self.assertIn("loaded your edited transcript.json", joined)
            self.assertIn("[harness] turn 1", joined)

            final = {
                "status": "completed",
                "output": [
                    {"type": "message", "role": "assistant",
                     "content": [{"type": "output_text", "text": "Created hello.txt and trimmed context."}]}
                ],
                "usage": {"input_tokens": 600, "output_tokens": 40, "input_tokens_details": {"cached_tokens": 100}},
            }
            sse_body = (
                f"data: {json.dumps({'type': 'response.output_text.delta', 'delta': 'Created hello.txt'})}\n\n"
                f"data: {json.dumps({'type': 'response.completed', 'response': final})}\n\n"
            )
            return 200, "text/event-stream", sse_body

        srv = _FakeServer(script)
        try:
            ag = _agent.Agent(sdir, workdir=self.work)
            ag.cfg.update({"provider": _config.RESPONSES, "api_base": srv.url, "api_key_env": None,
                           "model": "gpt-6-astra", "shell": "powershell", "stream": True})
            ag.save_config()
            ag.start()
            status, reply = ag.submit("Long initial task statement that will be shortened.")
            self.assertEqual(status, "replied")
            self.assertIn("Created hello.txt", reply)
            self.assertEqual((self.work / "hello.txt").read_text(encoding="utf-8-sig").strip(), "from_freehand4win")
            self.assertEqual(ag.meta["transcript_edits"], 1)
            self.assertEqual(ag.meta["turn"], 2)
            self.assertGreater(ag.meta["cost_usd"], 0.0)
        finally:
            srv.close()

    def test_rejected_transcript_edit_reverts_to_last_good(self) -> None:
        sdir = self.root / "sess_revert"
        tp = str(sdir / "transcript.json").replace("'", "''")

        def script(path: str, body: dict[str, Any], n: int) -> tuple[int, str, str]:
            if n == 1:
                ps_cmd = (
                    f"Set-Content -Path '{tp}' -Value '{{\"items\": [{{\"type\": \"bad_item\"}}]}}' -Encoding UTF8"
                )
                call_args = json.dumps({"command": ps_cmd, "description": "Write invalid transcript"})
                final = {
                    "status": "completed",
                    "output": [{"type": "function_call", "call_id": "c1", "name": "shell", "arguments": call_args}],
                    "usage": {"input_tokens": 500, "output_tokens": 50},
                }
                return 200, "application/json", json.dumps(final)
            if n == 2:
                # Reject the bad edited transcript with HTTP 400
                return 400, "application/json", json.dumps({"error": {"message": "invalid input item: bad_item"}})
            # Call 3: must have reverted to last_good and include revert notice
            self.assertTrue(all(it.get("type") != "bad_item" for it in body["input"]))
            joined = json.dumps(body["input"])
            self.assertIn("the last accepted transcript was restored", joined)
            final = {
                "status": "completed",
                "output": [{"type": "message", "role": "assistant",
                            "content": [{"type": "output_text", "text": "Recovered!"}]}],
                "usage": {"input_tokens": 520, "output_tokens": 20},
            }
            return 200, "application/json", json.dumps(final)

        srv = _FakeServer(script)
        try:
            ag = _agent.Agent(sdir, workdir=self.work)
            ag.cfg.update({"provider": _config.RESPONSES, "api_base": srv.url, "api_key_env": None,
                           "model": "gpt-6-astra", "shell": "powershell", "stream": False})
            ag.save_config()
            ag.start()
            status, reply = ag.submit("Test revert")
            self.assertEqual(status, "replied")
            self.assertEqual(reply, "Recovered!")
            self.assertEqual(len(srv.requests), 3)
        finally:
            srv.close()

    def test_chat_completions_streaming_and_retry_on_429(self) -> None:
        sdir = self.root / "sess_chat"

        def script(path: str, body: dict[str, Any], n: int) -> tuple[int, str, str]:
            self.assertEqual(path, "/v1/chat/completions")
            if n == 1:
                return 429, "application/json", json.dumps({"error": {"message": "rate limited"}})
            if n == 2:
                chunks = [
                    {"choices": [{"delta": {"reasoning_content": "Let me check."}, "finish_reason": None}]},
                    {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "tc_1", "type": "function",
                                                            "function": {"name": "shell", "arguments": '{"command":'}}]},
                                  "finish_reason": None}]},
                    {"choices": [{"delta": {"tool_calls": [{"index": 0,
                                                            "function": {"arguments": ' "Write-Output 123", "description": "Print 123"}'}}]},
                                  "finish_reason": "tool_calls"}]},
                    {"choices": [], "usage": {"prompt_tokens": 400, "completion_tokens": 50}},
                ]
                sse_body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
                return 200, "text/event-stream", sse_body
            chunks = [
                {"choices": [{"delta": {"content": "Output was 123."}, "finish_reason": "stop"}]},
                {"choices": [], "usage": {"prompt_tokens": 480, "completion_tokens": 12}},
            ]
            sse_body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
            return 200, "text/event-stream", sse_body

        srv = _FakeServer(script)
        try:
            ag = _agent.Agent(sdir, workdir=self.work)
            ag.cfg.update({"provider": _config.CHAT, "api_base": srv.url, "api_key_env": None,
                           "model": "deepseek-v4-pro", "shell": "powershell", "stream": True})
            ag.save_config()
            ag.start()
            status, reply = ag.submit("Print 123")
            self.assertEqual(status, "replied")
            self.assertEqual(reply, "Output was 123.")
            self.assertEqual(len(srv.requests), 3)
        finally:
            srv.close()

    def test_anthropic_streaming_tool_use_and_image_path(self) -> None:
        sdir = self.root / "sess_anth"
        (self.work / "dot.png").write_bytes(PNG_1X1)

        def script(path: str, body: dict[str, Any], n: int) -> tuple[int, str, str]:
            self.assertEqual(path, "/v1/messages")
            if n == 1:
                events = [
                    ("message_start", {"type": "message_start", "message": {"usage": {"input_tokens": 300,
                                                                                      "cache_read_input_tokens": 50}}}),
                    ("content_block_start", {"type": "content_block_start", "index": 0,
                                             "content_block": {"type": "thinking", "thinking": ""}}),
                    ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                             "delta": {"type": "thinking_delta", "thinking": "Inspecting."}}),
                    ("content_block_stop", {"type": "content_block_stop", "index": 0}),
                    ("content_block_start", {"type": "content_block_start", "index": 1,
                                             "content_block": {"type": "tool_use", "id": "tu_1", "name": "shell"}}),
                    ("content_block_delta", {"type": "content_block_delta", "index": 1,
                                             "delta": {"type": "input_json_delta",
                                                       "partial_json": json.dumps({"command": "Write-Output ok",
                                                                                   "description": "Echo ok"})}}),
                    ("content_block_stop", {"type": "content_block_stop", "index": 1}),
                    ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "tool_use"},
                                       "usage": {"output_tokens": 30}}),
                    ("message_stop", {"type": "message_stop"}),
                ]
                return 200, "text/event-stream", "".join(f"event: {e}\ndata: {json.dumps(d)}\n\n" for e, d in events)

            # Verify local image block was materialized into base64
            events = [
                ("message_start", {"type": "message_start", "message": {"usage": {"input_tokens": 450}}}),
                ("content_block_start", {"type": "content_block_start", "index": 0,
                                         "content_block": {"type": "text", "text": ""}}),
                ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                         "delta": {"type": "text_delta", "text": "Done via Anthropic."}}),
                ("content_block_stop", {"type": "content_block_stop", "index": 0}),
                ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn"},
                                   "usage": {"output_tokens": 15}}),
                ("message_stop", {"type": "message_stop"}),
            ]
            return 200, "text/event-stream", "".join(f"event: {e}\ndata: {json.dumps(d)}\n\n" for e, d in events)

        srv = _FakeServer(script)
        try:
            ag = _agent.Agent(sdir, workdir=self.work)
            ag.cfg.update({"provider": _config.ANTHROPIC, "api_base": srv.url, "api_key_env": None,
                           "model": "claude-opus-5-5", "shell": "powershell", "stream": True})
            ag.save_config()
            ag.start()
            # Test local image resolution directly on Anthropic provider
            prepared = ag.provider.prepare(
                [{"role": "user", "content": [{"type": "image", "source": {"type": "path", "path": "dot.png"}}]}],
                str(self.work),
            )
            self.assertEqual(prepared[0]["content"][0]["source"]["type"], "base64")
            self.assertEqual(prepared[0]["content"][0]["source"]["media_type"], "image/png")

            status, reply = ag.submit("Run echo")
            self.assertEqual(status, "replied")
            self.assertEqual(reply, "Done via Anthropic.")
        finally:
            srv.close()

    def test_session_lock_context_block_and_headless_cli(self) -> None:
        # Context block with trust + AGENTS.md + SKILL.md
        (self.work / "AGENTS.md").write_text("Follow repo rules.", encoding="utf-8")
        skill_dir = self.work / ".freehand4win" / "skills" / "demo"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\nname: demo\ndescription: Demo skill\n---\nSteps.\n", encoding="utf-8")
        sh = _shell.resolve("powershell")

        untrusted_ctx = _session.context_block(self.work, sh, project=False)
        self.assertNotIn("Follow repo rules.", untrusted_ctx)
        self.assertNotIn("Demo skill", untrusted_ctx)

        trusted_ctx = _session.context_block(self.work, sh, project=True)
        self.assertIn("Follow repo rules.", trusted_ctx)
        self.assertIn("Demo skill", trusted_ctx)
        self.assertIn("Windows", trusted_ctx)

        # Windows msvcrt session lock prevents concurrent use
        sdir = self.root / "sess_lock"
        a1 = _agent.Agent(sdir, workdir=self.work)
        a2 = _agent.Agent(sdir, workdir=self.work)
        with a1._session_lock():
            with self.assertRaises(_agent.SessionBusy):
                with a2._session_lock():
                    pass

        # Headless CLI -p end-to-end
        def script(path: str, body: dict[str, Any], n: int) -> tuple[int, str, str]:
            return 200, "application/json", json.dumps({
                "status": "completed",
                "output": [{"type": "message", "role": "assistant",
                            "content": [{"type": "output_text", "text": "HEADLESS_OK"}]}],
                "usage": {"input_tokens": 100, "output_tokens": 10},
            })

        srv = _FakeServer(script)
        try:
            buf_out = io.StringIO()
            buf_err = io.StringIO()
            with mock.patch.object(sys, "stdout", buf_out), mock.patch.object(sys, "stderr", buf_err):
                code = _cli.main([
                    "--cwd", str(self.work),
                    "--provider", "openai-responses",
                    "--api-base", srv.url,
                    "--api-key-env", "",
                    "--model", "gpt-6-astra",
                    "--no-stream",
                    "-p", "Say ok",
                ])
            self.assertEqual(code, 0)
            self.assertEqual(buf_out.getvalue().strip(), "HEADLESS_OK")
            self.assertIn("turn 1", buf_err.getvalue())

            # Export session to Markdown
            sessions = _session.list_sessions(cwd=self.work)
            self.assertEqual(len(sessions), 1)
            md = _session.export_markdown(sessions[0]["path"], self.root / "out.md")
            self.assertIn("HEADLESS_OK", md.read_text(encoding="utf-8"))
        finally:
            srv.close()

    def test_anthropic_bearer_fallback_and_fetch_models_retry(self) -> None:
        seen_auth: list[tuple[str | None, str | None]] = []
        get_attempts = 0

        class GatewayHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                nonlocal get_attempts
                if self.path == "/v1/models":
                    get_attempts += 1
                    auth = self.headers.get("Authorization")
                    if auth != "Bearer sk-aigw-xyz":
                        self.send_response(401)
                        self.send_header("Content-Type", "application/json")
                        self.end_headers()
                        self.wfile.write(b'{"message":"missing Authorization: Bearer sk-aigw-..."}')
                        return
                    if get_attempts == 1:
                        self.send_response(502)
                        self.end_headers()
                        self.wfile.write(b"bad gateway")
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"data": [{"id": "claude-opus-5-5"}, {"id": "gpt-6.3-astra"}]}).encode())
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                auth = self.headers.get("Authorization")
                xkey = self.headers.get("x-api-key")
                seen_auth.append((xkey, auth))
                if auth != "Bearer sk-aigw-xyz":
                    self.send_response(401)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"error":{"message":"missing Authorization: Bearer sk-aigw-..."}}')
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "content": [{"type": "text", "text": "GATEWAY_BEARER_OK"}],
                    "stop_reason": "end_turn",
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                }).encode("utf-8"))

            def log_message(self, fmt: str, *args: Any) -> None:
                pass

        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), GatewayHandler)
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}/v1"
        try:
            # 1) fetch_models strips accidental /chat/completions suffix and retries once on 502
            models, ep = _providers.fetch_models(base + "/chat/completions", provider=_config.CHAT, api_key="sk-aigw-xyz")
            self.assertEqual(models, ["claude-opus-5-5", "gpt-6.3-astra"])
            self.assertEqual(ep, base + "/models")
            self.assertEqual(get_attempts, 2)

            # 2) fetch_models preserves real 401 instead of overwriting with fallback 404
            with self.assertRaises(_providers.APIError) as ctx:
                _providers.fetch_models(base.removesuffix("/v1"), provider=_config.CHAT, api_key=None)
            self.assertIn(ctx.exception.status, (401, 404))
            with self.assertRaises(_providers.APIError) as ctx2:
                _providers.fetch_models(base, provider=_config.CHAT, api_key=None)
            self.assertEqual(ctx2.exception.status, 401)

            # 3) Anthropic provider falls back from x-api-key to Authorization: Bearer on 401
            _config.save_key("AIGW_KEY", "sk-aigw-xyz")
            sdir = self.root / "sess_aigw"
            ag = _agent.Agent(sdir, workdir=self.work)
            ag.cfg.update({"provider": _config.ANTHROPIC, "api_base": base, "api_key_env": "AIGW_KEY",
                           "model": "claude-opus-5-5", "shell": "powershell", "stream": False})
            ag.save_config()
            ag.start()
            status, reply = ag.submit("Hello gateway")
            self.assertEqual(status, "replied")
            self.assertEqual(reply, "GATEWAY_BEARER_OK")
            self.assertEqual(seen_auth, [("sk-aigw-xyz", None), (None, "Bearer sk-aigw-xyz")])
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    unittest.main()
