"""The three APIs freehand4win speaks, standard library only: OpenAI Responses, Anthropic Messages, and OpenAI-compatible
Chat Completions (DeepSeek, Kimi, Qwen, GLM, Gemini, OpenRouter, Ollama, ...).

transcript.json holds the conversation in the native format of the session's API, so that what the model edits is
exactly what is sent. Each provider turns a reply into transcript items and tool calls, and writes tool results and
harness notes in its own format.
"""
from __future__ import annotations

import base64
import http.client
import json
import mimetypes
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Iterator

from .config import ANTHROPIC, CHAT, RESPONSES


class APIError(Exception):
    """The service answered with an error. status 200: an error event inside a stream."""

    def __init__(self, status: int, body: str, retry_after: float | None = None) -> None:
        super().__init__(f"HTTP {status}: {body[:1500]}")
        self.status = status
        self.body = body
        self.retry_after = retry_after


class StreamCut(ConnectionError):
    """The stream ended before the reply was complete."""


# ---- HTTP with sockets that another thread can cut (Ctrl+C) ------------------------------------------------------ #
def _is_loopback(url: str) -> bool:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return host in ("localhost", "::1", "0.0.0.0") or host.startswith("127.")


def _opener(agent: Any, url: str = "") -> urllib.request.OpenerDirector:
    track = getattr(agent, "track_socket", None) or (lambda s: None)

    class Conn(http.client.HTTPConnection):
        def connect(self) -> None:
            super().connect()
            track(self.sock)

    class SConn(http.client.HTTPSConnection):
        def connect(self) -> None:
            super().connect()
            track(self.sock)

    class Handler(urllib.request.HTTPHandler):
        def http_open(self, req: urllib.request.Request) -> Any:
            return self.do_open(Conn, req)

    class SHandler(urllib.request.HTTPSHandler):
        def https_open(self, req: urllib.request.Request) -> Any:
            return self.do_open(SConn, req, context=ssl.create_default_context())

    class SafeAuthRedirectHandler(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req: urllib.request.Request, fp: Any, code: int, msg: str, headers: Any,
                             newurl: str) -> urllib.request.Request | None:
            new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
            if new_req is None:
                return None
            old_p = urllib.parse.urlparse(req.full_url)
            new_p = urllib.parse.urlparse(new_req.full_url)
            same_host = (old_p.hostname or "").lower() == (new_p.hostname or "").lower()
            no_downgrade = not (old_p.scheme == "https" and new_p.scheme == "http")
            if same_host and no_downgrade:
                for hk in ("Authorization", "x-api-key", "anthropic-version"):
                    val = req.get_header(hk)
                    if val and not new_req.has_header(hk):
                        new_req.add_unredirected_header(hk, val)
            return new_req

    # Remote calls honor HTTP(S)_PROXY and Windows Internet Options; local servers (e.g. Ollama) bypass the proxy.
    handlers: list[Any] = [SafeAuthRedirectHandler, Handler, SHandler]
    if _is_loopback(url):
        handlers.insert(0, urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


def _retry_after(headers: Any) -> float | None:
    try:
        v = headers.get("retry-after") if headers else None
        return float(v) if v else None
    except (TypeError, ValueError):
        return None


def post(agent: Any, url: str, headers: dict[str, str], body: dict[str, Any]) -> Any:
    extra = agent.cfg.get("request_extra")
    if isinstance(extra, dict):
        body = {**body, **extra}
    hdrs = {"Content-Type": "application/json", "User-Agent": f"freehand4win/{agent.version}", **headers}
    if isinstance(agent.cfg.get("extra_headers"), dict):
        hdrs.update({str(k): str(v) for k, v in agent.cfg["extra_headers"].items()})
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    agent.trace_request(url, body)
    req = urllib.request.Request(url, data=data, headers=hdrs, method="POST")
    try:
        return _opener(agent, url).open(req, timeout=float(agent.cfg.get("request_timeout_s") or 300))
    except urllib.error.HTTPError as exc:
        try:
            text = exc.read().decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            text = str(exc)
        raise APIError(exc.code, text, _retry_after(exc.headers)) from None


def sse(resp: Any) -> Iterator[tuple[str | None, str]]:
    """(event, data) pairs of a server-sent event stream."""
    event: str | None = None
    data: list[str] = []
    for raw in resp:
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        if not line:
            if data:
                yield event, "\n".join(data)
            event, data = None, []
        elif line.startswith(":"):
            continue
        elif line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip(" "))
    if data:
        yield event, "\n".join(data)


def _json(resp: Any) -> dict[str, Any]:
    raw = resp.read().decode("utf-8", errors="replace")
    try:
        data = json.loads(raw)
    except ValueError:
        raise APIError(200, f"not a JSON reply: {raw[:500]}") from None
    if not isinstance(data, dict):
        raise APIError(200, f"unexpected reply: {raw[:500]}")
    if data.get("error"):
        raise APIError(200, json.dumps(data))
    return data


# ---- images: the model may name a local file; it is read when the request is sent -------------------------------- #
def _image_bytes(ref: str, workdir: str) -> tuple[str, str] | None:
    """(mime, base64) for a local file path or file: URL; None for a data: or http(s) URL (sent as it is)."""
    if ref.startswith(("data:", "http://", "https://")):
        return None
    path = ref[5:].lstrip("/") if ref.startswith("file:") else ref
    if ref.startswith("file:///"):
        path = urllib.request.url2pathname(ref[5:])
    p = Path(os.path.expandvars(os.path.expanduser(path)))
    if not p.is_absolute():
        p = Path(workdir) / p
    data = p.read_bytes()
    mime = mimetypes.guess_type(str(p))[0] or "image/png"
    return mime, base64.b64encode(data).decode("ascii")


def _image_or_note(ref: str, workdir: str) -> tuple[str, str] | str | None:
    try:
        return _image_bytes(ref, workdir)
    except OSError as exc:
        return f"[harness] image {ref} could not be read: {exc.__class__.__name__}: {exc}"


def _tool_text(spec: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    return spec["name"], spec["description"], spec["parameters"]


# ---- OpenAI Responses -------------------------------------------------------------------------------------------- #
class Responses:
    name = RESPONSES
    image_hint = ('an input_image part ({"type": "input_image", "image_url": "<local file path, data URL or https URL>"}) '
                  'in a user message')

    def user(self, parts: list[dict[str, Any]]) -> dict[str, Any]:
        return {"type": "message", "role": "user", "content": parts}

    def text_part(self, text: str) -> dict[str, Any]:
        return {"type": "input_text", "text": text}

    def image_part(self, mime: str, b64: str) -> dict[str, Any]:
        return {"type": "input_image", "image_url": f"data:{mime};base64,{b64}", "detail": "auto"}

    def note(self, text: str) -> dict[str, Any]:
        return {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": text}]}

    def tool_result(self, call_id: str, output: str) -> dict[str, Any]:
        return {"type": "function_call_output", "call_id": call_id, "output": output}

    def call_ids(self, item: dict[str, Any]) -> list[str]:
        return [item.get("call_id")] if item.get("type") == "function_call" else []

    def result_id(self, item: dict[str, Any]) -> str | None:
        return item.get("call_id") if item.get("type") == "function_call_output" else None

    def strip_reasoning(self, items: list[dict[str, Any]]) -> int:
        kept = [it for it in items if it.get("type") != "reasoning"]
        n = len(items) - len(kept)
        items[:] = kept
        return n

    def prepare(self, items: list[dict[str, Any]], workdir: str) -> list[dict[str, Any]]:
        out = []
        for it in items:
            # Without store, a reasoning item verifies only by its encrypted content; IDs refer to nothing.
            if it.get("type") == "reasoning" and not it.get("encrypted_content"):
                continue
            if it.get("type") in ("message", "reasoning", "function_call") and "id" in it:
                it = {k: v for k, v in it.items() if k != "id"}
            if isinstance(it.get("content"), list):
                parts = []
                for part in it["content"]:
                    if isinstance(part, dict) and part.get("type") == "input_image" and isinstance(
                            part.get("image_url"), str):
                        got = _image_or_note(part["image_url"], workdir)
                        if isinstance(got, str):
                            parts.append({"type": "input_text", "text": got})
                            continue
                        if got:
                            part = {**part, "image_url": f"data:{got[0]};base64,{got[1]}"}
                    parts.append(part)
                it = {**it, "content": parts}
            out.append(it)
        return out

    def body(self, agent: Any) -> dict[str, Any]:
        cfg = agent.cfg
        name, desc, params = _tool_text(agent.tool_spec)
        body: dict[str, Any] = {
            "model": cfg["model"], "instructions": agent.prompt,
            "input": self.prepare(agent.items, agent.workdir),
            "tools": [{"type": "function", "name": name, "description": desc, "parameters": params}],
            "parallel_tool_calls": bool(cfg.get("parallel_tool_calls", True)),
            "store": False, "include": ["reasoning.encrypted_content"],
            "stream": bool(cfg.get("stream", True)), "prompt_cache_key": agent.meta["session_id"],
        }
        if cfg.get("reasoning_effort"):
            body["reasoning"] = {"effort": cfg["reasoning_effort"], "summary": "auto"}
        if cfg.get("max_output_tokens"):
            body["max_output_tokens"] = int(cfg["max_output_tokens"])
        return body

    def send(self, agent: Any, key: str | None) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        body = self.body(agent)
        resp = post(agent, agent.cfg["api_base"].rstrip("/") + "/responses", headers, body)
        agent.set_response(resp)
        try:
            if not body["stream"]:
                final = _json(resp)
            else:
                final = None
                for _, data in sse(resp):
                    agent.check_cancel()
                    try:
                        ev = json.loads(data)
                    except ValueError:
                        continue
                    t = ev.get("type", "")
                    if t == "response.output_text.delta":
                        agent.stream_event("text", ev.get("delta") or "")
                    elif t == "response.reasoning_summary_text.delta":
                        agent.stream_event("reasoning", ev.get("delta") or "")
                    elif t == "response.reasoning_summary_part.done":
                        agent.stream_event("reasoning_end", "")
                    elif t in ("response.completed", "response.incomplete"):
                        final = ev.get("response") or {}
                    elif t in ("response.failed", "error"):
                        err = (ev.get("response") or {}).get("error") or ev.get("error") or ev
                        raise APIError(200, json.dumps({"error": err}))
                if final is None:
                    raise StreamCut("the stream ended before response.completed")
        finally:
            agent.set_response(None)
        u = final.get("usage") or {}
        incomplete = None
        if final.get("status") == "incomplete":
            incomplete = (final.get("incomplete_details") or {}).get("reason") or "incomplete"
        return {"output": final.get("output") or [], "incomplete": incomplete, "usage": {
            "input": int(u.get("input_tokens") or 0),
            "cached": int((u.get("input_tokens_details") or {}).get("cached_tokens") or 0),
            "cache_write": 0,
            "output": int(u.get("output_tokens") or 0),
            "reasoning": int((u.get("output_tokens_details") or {}).get("reasoning_tokens") or 0)}}

    def digest(self, resp: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
        kept: list[dict[str, Any]] = []
        calls: list[dict[str, Any]] = []
        text = ""
        for it in resp["output"]:
            t = it.get("type")
            if t == "reasoning":
                if it.get("encrypted_content"):
                    kept.append({k: it[k] for k in ("type", "summary", "encrypted_content") if k in it})
            elif t == "message":
                kept.append({"type": "message", "role": it.get("role", "assistant"), "content": it.get("content", [])})
                text += "".join(p.get("text", "") for p in it.get("content") or [] if isinstance(p, dict))
            elif t == "function_call":
                kept.append({k: it[k] for k in ("type", "call_id", "name", "arguments") if k in it})
                calls.append({"id": it.get("call_id"), "name": it.get("name"), "arguments": it.get("arguments") or "{}"})
            else:
                kept.append(it)
        return kept, calls, text


# ---- OpenAI-compatible Chat Completions --------------------------------------------------------------------------- #
class Chat:
    name = CHAT
    image_hint = ('an image_url part ({"type": "image_url", "image_url": {"url": "<local file path, data URL or https '
                  'URL>"}}) in a user message')

    def user(self, parts: list[dict[str, Any]]) -> dict[str, Any]:
        if all(p.get("type") == "text" for p in parts):
            return {"role": "user", "content": "".join(p["text"] for p in parts)}
        return {"role": "user", "content": parts}

    def text_part(self, text: str) -> dict[str, Any]:
        return {"type": "text", "text": text}

    def image_part(self, mime: str, b64: str) -> dict[str, Any]:
        return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}

    def note(self, text: str) -> dict[str, Any]:
        return {"role": "user", "content": text}

    def tool_result(self, call_id: str, output: str) -> dict[str, Any]:
        return {"role": "tool", "tool_call_id": call_id, "content": output}

    def call_ids(self, item: dict[str, Any]) -> list[str]:
        if item.get("role") != "assistant":
            return []
        return [c.get("id") for c in item.get("tool_calls") or [] if isinstance(c, dict)]

    def result_id(self, item: dict[str, Any]) -> str | None:
        return item.get("tool_call_id") if item.get("role") == "tool" else None

    def strip_reasoning(self, items: list[dict[str, Any]]) -> int:
        n = 0
        for it in items:
            for k in ("reasoning_content", "reasoning"):
                if k in it:
                    del it[k]
                    n += 1
        return n

    def prepare(self, items: list[dict[str, Any]], workdir: str) -> list[dict[str, Any]]:
        out = []
        for it in items:
            if isinstance(it.get("content"), list):
                parts = []
                for part in it["content"]:
                    url = part.get("image_url") if isinstance(part, dict) and part.get("type") == "image_url" else None
                    ref = url.get("url") if isinstance(url, dict) else url
                    if isinstance(ref, str):
                        got = _image_or_note(ref, workdir)
                        if isinstance(got, str):
                            parts.append({"type": "text", "text": got})
                            continue
                        if got:
                            part = {"type": "image_url", "image_url": {"url": f"data:{got[0]};base64,{got[1]}"}}
                    parts.append(part)
                it = {**it, "content": parts}
            out.append(it)
        return out

    def body(self, agent: Any) -> dict[str, Any]:
        cfg = agent.cfg
        name, desc, params = _tool_text(agent.tool_spec)
        stream = bool(cfg.get("stream", True))
        body: dict[str, Any] = {
            "model": cfg["model"],
            "messages": [{"role": "system", "content": agent.prompt}, *self.prepare(agent.items, agent.workdir)],
            "tools": [{"type": "function", "function": {"name": name, "description": desc, "parameters": params}}],
            "stream": stream,
        }
        if stream:
            body["stream_options"] = {"include_usage": True}
        if not cfg.get("parallel_tool_calls", True):
            body["parallel_tool_calls"] = False
        if cfg.get("max_output_tokens"):
            body["max_tokens"] = int(cfg["max_output_tokens"])
        base = str(cfg.get("api_base") or "")
        effort = cfg.get("reasoning_effort")
        # Only where the service is known to take it: elsewhere an unknown field can fail the request.
        if effort and "googleapis.com" in base:
            body["reasoning_effort"] = effort
        elif effort and "openrouter.ai" in base:
            body["reasoning"] = {"effort": effort}
        return body

    def send(self, agent: Any, key: str | None) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        body = self.body(agent)
        resp = post(agent, agent.cfg["api_base"].rstrip("/") + "/chat/completions", headers, body)
        agent.set_response(resp)
        try:
            if not body["stream"]:
                data = _json(resp)
                choice = (data.get("choices") or [{}])[0]
                msg = choice.get("message") or {}
                finish, usage = choice.get("finish_reason"), data.get("usage") or {}
                text = msg.get("content") or ""
                reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
                calls = msg.get("tool_calls") or []
            else:
                text, reasoning, finish, usage = "", "", None, {}
                acc: dict[int, dict[str, Any]] = {}
                done = False
                for _, data_s in sse(resp):
                    agent.check_cancel()
                    if data_s.strip() == "[DONE]":
                        done = True
                        break
                    try:
                        ev = json.loads(data_s)
                    except ValueError:
                        continue
                    if ev.get("error"):
                        raise APIError(200, json.dumps(ev))
                    if ev.get("usage"):
                        usage = ev["usage"]
                    for ch in ev.get("choices") or []:
                        d = ch.get("delta") or {}
                        r = d.get("reasoning_content") or d.get("reasoning")
                        if isinstance(r, str) and r:
                            reasoning += r
                            agent.stream_event("reasoning", r)
                        if d.get("content"):
                            text += d["content"]
                            agent.stream_event("text", d["content"])
                        for tc in d.get("tool_calls") or []:
                            slot = acc.setdefault(int(tc.get("index", len(acc))), {
                                "id": None, "type": "function", "function": {"name": "", "arguments": ""}})
                            if tc.get("id"):
                                slot["id"] = tc["id"]
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                slot["function"]["name"] += fn["name"]
                            if fn.get("arguments"):
                                slot["function"]["arguments"] += fn["arguments"]
                        if ch.get("finish_reason"):
                            finish = ch["finish_reason"]
                if not done and finish is None:
                    raise StreamCut("the stream ended before the reply was finished")
                calls = [acc[i] for i in sorted(acc)]
                for n, c in enumerate(calls):
                    c["id"] = c["id"] or f"call_{agent.meta['turn']}_{n}"
        finally:
            agent.set_response(None)
        if reasoning:
            agent.stream_event("reasoning_end", "")
        msg_out: dict[str, Any] = {"role": "assistant", "content": text or (None if calls else "")}
        if calls:
            msg_out["tool_calls"] = calls
        if reasoning:
            msg_out["reasoning_content"] = reasoning
        details = usage.get("prompt_tokens_details") or {}
        return {"output": msg_out, "incomplete": "max_output_tokens" if finish == "length" else None, "usage": {
            "input": int(usage.get("prompt_tokens") or 0),
            "cached": int(details.get("cached_tokens") or usage.get("prompt_cache_hit_tokens") or 0),
            "cache_write": 0,
            "output": int(usage.get("completion_tokens") or 0),
            "reasoning": int((usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0)}}

    def digest(self, resp: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
        msg = resp["output"]
        calls = [{"id": c.get("id"), "name": (c.get("function") or {}).get("name"),
                  "arguments": (c.get("function") or {}).get("arguments") or "{}"} for c in msg.get("tool_calls") or []]
        text = msg.get("content") or ""
        return ([msg] if (calls or text) else []), calls, text


# ---- Anthropic Messages ---------------------------------------------------------------------------------------- #
NO_ADAPTIVE_THINKING = ("claude-haiku-4-5", "claude-sonnet-4-5", "claude-opus-4-5", "claude-opus-4-1", "claude-opus-4-0",
                        "claude-sonnet-4-0", "claude-3")


class Anthropic:
    name = ANTHROPIC
    image_hint = ('an image block ({"type": "image", "source": {"type": "path", "path": "<local file path>"}}, or a '
                  'base64 source) in a user message')

    def user(self, parts: list[dict[str, Any]]) -> dict[str, Any]:
        return {"role": "user", "content": parts}

    def text_part(self, text: str) -> dict[str, Any]:
        return {"type": "text", "text": text}

    def image_part(self, mime: str, b64: str) -> dict[str, Any]:
        return {"type": "image", "source": {"type": "base64", "media_type": mime, "data": b64}}

    def note(self, text: str) -> dict[str, Any]:
        return {"role": "user", "content": [{"type": "text", "text": text}]}

    def tool_result(self, call_id: str, output: str) -> dict[str, Any]:
        return {"role": "user", "content": [{"type": "tool_result", "tool_use_id": call_id, "content": output}]}

    def call_ids(self, item: dict[str, Any]) -> list[str]:
        if item.get("role") != "assistant" or not isinstance(item.get("content"), list):
            return []
        return [b.get("id") for b in item["content"] if isinstance(b, dict) and b.get("type") == "tool_use"]

    def result_id(self, item: dict[str, Any]) -> str | None:
        if item.get("role") == "user" and isinstance(item.get("content"), list):
            for b in item["content"]:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    return b.get("tool_use_id")
        return None

    def result_ids(self, item: dict[str, Any]) -> list[str]:
        if item.get("role") == "user" and isinstance(item.get("content"), list):
            return [b.get("tool_use_id") for b in item["content"] if isinstance(b, dict) and b.get("type") == "tool_result"]
        return []

    def strip_reasoning(self, items: list[dict[str, Any]]) -> int:
        n = 0
        for it in items:
            if it.get("role") == "assistant" and isinstance(it.get("content"), list):
                kept = [b for b in it["content"] if not (isinstance(b, dict) and b.get("type") in (
                    "thinking", "redacted_thinking"))]
                n += len(it["content"]) - len(kept)
                it["content"] = kept
        return n

    def _block(self, b: Any, workdir: str) -> dict[str, Any] | None:
        if isinstance(b, str):
            return {"type": "text", "text": b} if b else None
        if not isinstance(b, dict):
            return None
        if b.get("type") == "text" and not b.get("text"):
            return None
        if b.get("type") == "image":
            src = b.get("source") or {}
            ref = src.get("path") if src.get("type") in ("path", "file") else (
                src.get("url") if src.get("type") == "url" else None)
            ref = ref or b.get("path")
            if isinstance(ref, str):
                got = _image_or_note(ref, workdir)
                if isinstance(got, str):
                    return {"type": "text", "text": got}
                if got:
                    return {"type": "image", "source": {"type": "base64", "media_type": got[0], "data": got[1]}}
                return {"type": "image", "source": {"type": "url", "url": ref}}
        b = {k: v for k, v in b.items() if k != "cache_control"}
        if b.get("type") == "tool_result" and isinstance(b.get("content"), list):
            b["content"] = [x for x in (self._block(c, workdir) for c in b["content"]) if x]
        return b

    def prepare(self, items: list[dict[str, Any]], workdir: str) -> list[dict[str, Any]]:
        """Messages that alternate roles: consecutive ones are joined, tool results first in a user message."""
        merged: list[dict[str, Any]] = []
        for it in items:
            role = "assistant" if it.get("role") == "assistant" else "user"
            content = it.get("content")
            blocks = [x for x in (self._block(b, workdir) for b in (content if isinstance(content, list) else [content]))
                      if x]
            if not blocks:
                continue
            if merged and merged[-1]["role"] == role:
                merged[-1]["content"].extend(blocks)
            else:
                merged.append({"role": role, "content": blocks})
        for m in merged:
            if m["role"] == "user":
                m["content"].sort(key=lambda b: 0 if b.get("type") == "tool_result" else 1)
        if merged and merged[-1]["content"]:
            last = merged[-1]["content"]
            last[-1] = {**last[-1], "cache_control": {"type": "ephemeral"}}
        return merged

    def body(self, agent: Any) -> dict[str, Any]:
        cfg = agent.cfg
        model = str(cfg["model"])
        short = model[model.find("claude-"):] if "claude-" in model else model
        old = short.startswith(NO_ADAPTIVE_THINKING)
        name, desc, params = _tool_text(agent.tool_spec)
        body: dict[str, Any] = {
            "model": model,
            "max_tokens": int(cfg.get("max_output_tokens") or (64000 if old else 128000)),
            "system": [{"type": "text", "text": agent.prompt, "cache_control": {"type": "ephemeral"}}],
            "messages": self.prepare(agent.items, agent.workdir),
            "tools": [{"name": name, "description": desc, "input_schema": params}],
            "stream": bool(cfg.get("stream", True)),
        }
        effort = str(cfg.get("reasoning_effort") or "")
        if not old and effort in ("none", "off"):
            body["thinking"] = {"type": "disabled"}
        elif not old and effort:
            body["thinking"] = {"type": "adaptive", "display": "summarized"}
            body["output_config"] = {"effort": effort}
        if not cfg.get("parallel_tool_calls", True):
            body["tool_choice"] = {"type": "auto", "disable_parallel_tool_use": True}
        return body

    def send(self, agent: Any, key: str | None) -> dict[str, Any]:
        headers = {"anthropic-version": "2023-06-01"}
        if key:
            headers["x-api-key"] = key
        body = self.body(agent)
        url = agent.cfg["api_base"].rstrip("/") + "/messages"
        try:
            resp = post(agent, url, headers, body)
        except APIError as exc:
            if (
                exc.status == 401
                and key
                and "api.anthropic.com" not in url.lower()
                and any(tok in (exc.body or "").lower() for tok in ("authorization", "bearer"))
            ):
                resp = post(agent, url, {"anthropic-version": "2023-06-01", "Authorization": f"Bearer {key}"}, body)
            else:
                raise
        agent.set_response(resp)
        try:
            if not body["stream"]:
                data = _json(resp)
                blocks, stop, usage = data.get("content") or [], data.get("stop_reason"), data.get("usage") or {}
            else:
                blocks, stop, usage = [], None, {}
                partial: dict[int, str] = {}
                for event, data_s in sse(resp):
                    agent.check_cancel()
                    try:
                        ev = json.loads(data_s)
                    except ValueError:
                        continue
                    t = ev.get("type") or event
                    if t == "message_start":
                        usage.update((ev.get("message") or {}).get("usage") or {})
                    elif t == "content_block_start":
                        i = int(ev.get("index", len(blocks)))
                        while len(blocks) <= i:
                            blocks.append({})
                        blocks[i] = dict(ev.get("content_block") or {})
                        if blocks[i].get("type") == "tool_use":
                            partial[i] = ""
                    elif t == "content_block_delta":
                        i, d = int(ev.get("index", 0)), ev.get("delta") or {}
                        b = blocks[i]
                        if d.get("type") == "text_delta":
                            b["text"] = b.get("text", "") + d.get("text", "")
                            agent.stream_event("text", d.get("text", ""))
                        elif d.get("type") == "thinking_delta":
                            b["thinking"] = b.get("thinking", "") + d.get("thinking", "")
                            agent.stream_event("reasoning", d.get("thinking", ""))
                        elif d.get("type") == "signature_delta":
                            b["signature"] = b.get("signature", "") + d.get("signature", "")
                        elif d.get("type") == "input_json_delta":
                            partial[i] = partial.get(i, "") + d.get("partial_json", "")
                    elif t == "content_block_stop":
                        i = int(ev.get("index", 0))
                        if i in partial:
                            try:
                                blocks[i]["input"] = json.loads(partial.pop(i) or "{}")
                            except ValueError as exc:
                                blocks[i]["input"] = {}
                                blocks[i]["_invalid"] = f"arguments are not valid JSON ({exc})"
                        if blocks[i].get("type") == "thinking":
                            agent.stream_event("reasoning_end", "")
                    elif t == "message_delta":
                        stop = (ev.get("delta") or {}).get("stop_reason") or stop
                        usage.update({k: v for k, v in (ev.get("usage") or {}).items() if v is not None})
                    elif t == "error":
                        raise APIError(200, json.dumps(ev))
                if stop is None:
                    raise StreamCut("the stream ended before message_stop")
        finally:
            agent.set_response(None)
        read, written = int(usage.get("cache_read_input_tokens") or 0), int(usage.get("cache_creation_input_tokens") or 0)
        return {"output": {"role": "assistant", "content": [b for b in blocks if b]},
                "incomplete": stop if stop in ("max_tokens", "model_context_window_exceeded") else None,
                "refusal": stop == "refusal",
                "usage": {"input": int(usage.get("input_tokens") or 0) + read + written, "cached": read,
                          "cache_write": written, "output": int(usage.get("output_tokens") or 0), "reasoning": 0}}

    def digest(self, resp: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
        msg = resp["output"]
        calls, text = [], ""
        for b in msg["content"]:
            if b.get("type") == "text":
                text += b.get("text", "")
            elif b.get("type") == "tool_use":
                calls.append({"id": b.get("id"), "name": b.get("name"), "arguments": json.dumps(b.get("input") or {}),
                              "invalid": b.pop("_invalid", None)})
        return ([msg] if msg["content"] else []), calls, text


def pair_calls(provider: Any, items: list[dict[str, Any]], text: str) -> int:
    """Give every tool call without a result an error result right after its run of calls and results, so that the
    next request is valid (after a crash or an edit that dropped a result). Returns how many were added."""
    answered: set[Any] = set()
    for it in items:
        answered.update(provider.result_ids(it) if hasattr(provider, "result_ids") else [provider.result_id(it)])
    out: list[dict[str, Any]] = []
    pending: list[Any] = []
    added = 0
    for it in items + [None]:
        is_result = it is not None and provider.result_id(it) is not None
        is_call = it is not None and bool(provider.call_ids(it)) and provider.name == RESPONSES
        if pending and not is_result and not is_call:
            out += [provider.tool_result(c, text) for c in pending]
            added += len(pending)
            pending = []
        if it is not None:
            out.append(it)
            pending += [c for c in provider.call_ids(it) if c not in answered]
    items[:] = out
    return added


def open_calls(provider: Any, items: list[dict[str, Any]]) -> list[str]:
    answered: set[Any] = set()
    for it in items:
        answered.update(provider.result_ids(it) if hasattr(provider, "result_ids") else [provider.result_id(it)])
    return [c for it in items for c in provider.call_ids(it) if c not in answered]


def get(name: str | None) -> Any:
    return {RESPONSES: Responses, ANTHROPIC: Anthropic, CHAT: Chat}.get(name or RESPONSES, Responses)()


def _parse_model_ids(data: Any) -> list[str]:
    """Extract sorted unique model IDs from OpenAI / Anthropic / Ollama / generic /models responses."""
    raw_list: list[Any] = []
    if isinstance(data, dict):
        d = data.get("data")
        if isinstance(d, list):
            raw_list = d
        elif isinstance(d, dict):
            for k in ("data", "models", "list", "items"):
                if isinstance(d.get(k), list):
                    raw_list = d[k]
                    break
        elif isinstance(data.get("models"), list):
            raw_list = data["models"]
        elif isinstance(data.get("items"), list):
            raw_list = data["items"]
    elif isinstance(data, list):
        raw_list = data

    ids: list[str] = []
    seen: set[str] = set()
    for item in raw_list:
        mid = None
        if isinstance(item, str):
            mid = item.strip()
        elif isinstance(item, dict):
            mid = str(item.get("id") or item.get("name") or item.get("model") or "").strip()
        if mid and mid not in seen:
            seen.add(mid)
            ids.append(mid)
    ids.sort(key=str.lower)
    return ids


def _normalize_models_base(api_base: str) -> str:
    base = (api_base or "").strip().rstrip("/")
    for suffix in ("/chat/completions", "/responses", "/messages", "/models"):
        if base.lower().endswith(suffix):
            base = base[:-len(suffix)].rstrip("/")
            break
    return base


def fetch_models(api_base: str, provider: str = CHAT, api_key: str | None = None,
                 extra_headers: dict[str, str] | None = None, timeout: float = 15.0) -> tuple[list[str], str]:
    """Fetch available model IDs from *api_base*. Returns (model_ids, endpoint_used)."""
    base = _normalize_models_base(api_base)
    if not base:
        raise ValueError("API Base URL is empty")

    # Build candidate endpoints: standard /models, plus /v1/models fallback, plus Ollama /api/tags fallback.
    candidates: list[str] = [base + "/models"]
    low = base.lower()
    if not low.endswith(("/v1", "/v1beta/openai", "/v4")):
        candidates.append(base + "/v1/models")
    parsed = urllib.parse.urlparse(base)
    origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else ""
    if origin and (parsed.port == 11434 or "ollama" in low):
        candidates.append(origin + "/api/tags")
    candidates = list(dict.fromkeys(candidates))

    key = (api_key or "").strip() or None

    def _headers(auth_mode: str) -> dict[str, str]:
        h = {"Accept": "application/json", "User-Agent": "freehand4win"}
        if key:
            if auth_mode == "anthropic":
                h["x-api-key"] = key
                h["anthropic-version"] = "2023-06-01"
            elif auth_mode == "bearer":
                h["Authorization"] = f"Bearer {key}"
        if isinstance(extra_headers, dict):
            h.update({str(k): str(v) for k, v in extra_headers.items()})
        return h

    if not key:
        auth_modes = ["none"]
    elif provider == ANTHROPIC:
        auth_modes = ["anthropic", "bearer"]
    else:
        auth_modes = ["bearer", "anthropic"]

    last_err: Exception | None = None
    for url in candidates:
        stop_candidates = False
        for idx_m, mode in enumerate(auth_modes):
            for attempt in range(2):
                req = urllib.request.Request(url, headers=_headers(mode), method="GET")
                try:
                    with _opener(None, url).open(req, timeout=timeout) as resp:
                        raw = resp.read().decode("utf-8", errors="replace")
                    data = json.loads(raw)
                    models = _parse_model_ids(data)
                    if models:
                        return models, url
                    last_err = RuntimeError(f"Endpoint {url} returned no models")
                    break
                except urllib.error.HTTPError as exc:
                    try:
                        detail = exc.read().decode("utf-8", errors="replace")[:300]
                    except Exception:  # noqa: BLE001
                        detail = str(exc)
                    last_err = APIError(exc.code, detail)
                    if exc.code in (429, 502, 503, 504) and attempt == 0:
                        time.sleep(0.35)
                        continue
                    if exc.code in (401, 403):
                        if idx_m < len(auth_modes) - 1:
                            break  # try next auth mode on same URL
                        stop_candidates = True
                        break
                    if exc.code != 404:
                        stop_candidates = True
                    break
                except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException, ssl.SSLError) as exc:
                    last_err = exc
                    if attempt == 0:
                        time.sleep(0.35)
                        continue
                    stop_candidates = True
                    break
                except Exception as exc:  # noqa: BLE001
                    last_err = exc
                    stop_candidates = True
                    break
            if stop_candidates:
                break
            if isinstance(last_err, APIError) and last_err.status == 404:
                break  # try next candidate URL
        if stop_candidates:
            break

    if last_err:
        raise last_err
    return [], candidates[0]
