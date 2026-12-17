"""Where freehand4win keeps its files, the person's settings, API keys (encrypted with Windows DPAPI) and the
provider presets."""
from __future__ import annotations

import base64
import ctypes
import json
import os
from ctypes import wintypes
from pathlib import Path
from typing import Any


def home() -> Path:
    p = Path(os.environ.get("FREEHAND4WIN_HOME") or (Path.home() / ".freehand4win"))
    p.mkdir(parents=True, exist_ok=True)
    return p


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (FileNotFoundError, ValueError):
        return default


def write_json(path: Path, data: Any) -> bytes:
    raw = (json.dumps(data, indent=1, ensure_ascii=False) + "\n").encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(raw)
    # os.replace can fail with a sharing violation while another process (an editor, antivirus) has the file open.
    for _ in range(20):
        try:
            os.replace(tmp, path)
            break
        except PermissionError:
            import time
            time.sleep(0.05)
    else:
        path.write_bytes(raw)
        tmp.unlink(missing_ok=True)
    return raw


# ---- provider presets ------------------------------------------------------------------------------------------ #
RESPONSES, ANTHROPIC, CHAT = "openai-responses", "anthropic", "openai-chat"

PRESETS: dict[str, dict[str, Any]] = {
    "openai": {"provider": RESPONSES, "api_base": "https://api.openai.com/v1", "api_key_env": "OPENAI_API_KEY",
               "model": "gpt-6-astra"},
    "anthropic": {"provider": ANTHROPIC, "api_base": "https://api.anthropic.com/v1",
                  "api_key_env": "ANTHROPIC_API_KEY", "model": "claude-opus-5-5"},
    "gemini": {"provider": CHAT, "api_base": "https://generativelanguage.googleapis.com/v1beta/openai",
               "api_key_env": "GEMINI_API_KEY", "model": "gemini-4-carbon"},
    "deepseek": {"provider": CHAT, "api_base": "https://api.deepseek.com/v1", "api_key_env": "DEEPSEEK_API_KEY",
                 "model": "deepseek-v4-pro"},
    "kimi": {"provider": CHAT, "api_base": "https://api.moonshot.cn/v1", "api_key_env": "MOONSHOT_API_KEY",
             "model": "kimi-k3"},
    "qwen": {"provider": CHAT, "api_base": "https://dashscope.aliyuncs.com/compatible-mode/v1",
             "api_key_env": "DASHSCOPE_API_KEY", "model": "qwen3.8-max"},
    "glm": {"provider": CHAT, "api_base": "https://open.bigmodel.cn/api/paas/v4", "api_key_env": "ZHIPUAI_API_KEY",
            "model": "glm-5.3"},
    "openrouter": {"provider": CHAT, "api_base": "https://openrouter.ai/api/v1", "api_key_env": "OPENROUTER_API_KEY",
                   "model": "openai/gpt-6-astra"},
    "ollama": {"provider": CHAT, "api_base": "http://localhost:11434/v1", "api_key_env": None, "model": "gpt-oss:120b"},
}
PROVIDER_TYPES = (RESPONSES, ANTHROPIC, CHAT)

DEFAULT_SETTINGS: dict[str, Any] = {
    **PRESETS["openai"],
    "preset": "openai",
    "reasoning_effort": "high",
    "shell": "auto",
    "shell_timeout_s": 120,
    "tool_output_max_chars": 40000,
    "max_turns": 1000,
    "max_cost_usd": None,
    "context_window": None,
    "max_output_tokens": None,
    "stream": True,
    "status_line": True,
    "parallel_tool_calls": True,
    "request_max_retries": 6,
    "request_timeout_s": 300,
    "extra_headers": None,
    "request_extra": None,
    "pricing_per_token": None,
}

SETTINGS_DOC: dict[str, str] = {
    "preset": "the provider preset the settings came from: " + ", ".join(PRESETS),
    "provider": "openai-responses | anthropic | openai-chat: the API, and the format of transcript.json",
    "api_base": "the API base URL including the version, e.g. https://api.openai.com/v1",
    "api_key_env": "the environment variable holding the API key (or a key saved with `freehand4win login`)",
    "model": "the model name sent to the API",
    "reasoning_effort": "none | low | medium | high | xhigh: reasoning effort of every model call",
    "shell": "auto | powershell | pwsh | cmd | bash: the shell the tool runs (auto = pwsh if installed, else "
             "Windows PowerShell)",
    "shell_timeout_s": "default seconds before a command's process tree is killed (the model may pass timeout_s)",
    "tool_output_max_chars": "longer tool output is cut in the middle; the full text is saved under log/outputs/",
    "max_turns": "maximum loop iterations per message; null = unlimited",
    "max_cost_usd": "the loop stops when the session's cost exceeds this; null = unlimited",
    "context_window": "the model's context window in tokens for the status line; null = the built-in table",
    "max_output_tokens": "cap on output tokens per call; null = the provider default",
    "stream": "stream replies (server-sent events)",
    "status_line": "append the usage status line after every turn",
    "parallel_tool_calls": "allow several tool calls in one reply",
    "request_max_retries": "retries of a failed request (network errors, 429, 5xx)",
    "request_timeout_s": "seconds without data from the API before the request is retried",
    "extra_headers": "extra HTTP headers for every request, e.g. {\"api-key\": \"...\"} for Azure",
    "request_extra": "extra JSON fields merged into every request body",
    "pricing_per_token": "USD per token: {input, cached_input, cache_write, output}; null = the built-in table",
}


def settings_path() -> Path:
    return home() / "settings.json"


def load_settings() -> dict[str, Any]:
    data = read_json(settings_path(), {})
    out = dict(DEFAULT_SETTINGS)
    if isinstance(data, dict):
        out.update({k: v for k, v in data.items() if not k.startswith("_")})
        out["trusted"] = data.get("trusted") or []
    else:
        out["trusted"] = []
    return out


def save_settings(updates: dict[str, Any]) -> None:
    data = read_json(settings_path(), {})
    if not isinstance(data, dict):
        data = {}
    data.update(updates)
    data["_doc"] = SETTINGS_DOC
    write_json(settings_path(), data)


def apply_preset(cfg: dict[str, Any], name: str) -> dict[str, Any]:
    """*cfg* switched to preset *name*, or to a bare provider type (which keeps the address and key)."""
    if name in PRESETS:
        return {**cfg, **PRESETS[name], "preset": name}
    if name in PROVIDER_TYPES:
        return {**cfg, "provider": name, "preset": None}
    raise ValueError(f"unknown provider {name!r}: use one of {', '.join(list(PRESETS) + list(PROVIDER_TYPES))}")


# ---- API keys, encrypted for this Windows user with DPAPI ------------------------------------------------------- #
class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi(data: bytes, protect: bool) -> bytes:
    crypt32 = ctypes.windll.crypt32            # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32          # type: ignore[attr-defined]
    buf = ctypes.create_string_buffer(data, len(data))
    src = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    dst = _Blob()
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    ok = fn(ctypes.byref(src), None, None, None, None, 0x1, ctypes.byref(dst))  # 0x1: CRYPTPROTECT_UI_FORBIDDEN
    if not ok:
        raise OSError("DPAPI call failed")
    try:
        return ctypes.string_at(dst.pbData, dst.cbData)
    finally:
        kernel32.LocalFree(dst.pbData)


def _auth_path() -> Path:
    return home() / "auth.json"


def save_key(env_name: str, key: str) -> None:
    data = read_json(_auth_path(), {})
    keys = data.setdefault("keys", {}) if isinstance(data, dict) else {}
    try:
        keys[env_name] = "dpapi:" + base64.b64encode(_dpapi(key.encode("utf-8"), True)).decode("ascii")
    except Exception:  # noqa: BLE001  (not Windows, or DPAPI unavailable: the file is still only the user's)
        keys[env_name] = "plain:" + key
    write_json(_auth_path(), {"keys": keys})


def delete_key(env_name: str) -> bool:
    data = read_json(_auth_path(), {})
    keys = data.get("keys", {}) if isinstance(data, dict) else {}
    if env_name in keys:
        del keys[env_name]
        write_json(_auth_path(), {"keys": keys})
        return True
    return False


def saved_keys() -> list[str]:
    data = read_json(_auth_path(), {})
    return sorted((data.get("keys") or {}) if isinstance(data, dict) else {})


def api_key(env_name: str | None) -> str | None:
    """The key in the environment variable *env_name*, else the one saved under that name with `login`."""
    if not env_name:
        return None
    if os.environ.get(env_name):
        return os.environ[env_name].strip()
    data = read_json(_auth_path(), {})
    stored = ((data.get("keys") or {}) if isinstance(data, dict) else {}).get(env_name)
    if not isinstance(stored, str):
        return None
    if stored.startswith("plain:"):
        return stored[6:]
    if stored.startswith("dpapi:"):
        try:
            return _dpapi(base64.b64decode(stored[6:]), False).decode("utf-8")
        except Exception:  # noqa: BLE001
            return None
    return None


# ---- prices and context windows (from Freehand's tables, MIT) --------------------------------------------------- #
def _pm(inp: float, cached: float, write: float, out: float) -> dict[str, float]:
    return {"input": inp / 1e6, "cached_input": cached / 1e6, "cache_write": write / 1e6, "output": out / 1e6}


PRICING: dict[str, dict[str, float]] = {
    "gpt-6.2-astra": _pm(8, 0.40, 10, 40), "gpt-6.2-sol": _pm(2, 0.10, 2.50, 10), "gpt-6.1-sol": _pm(2, 0.10, 2.50, 10),
    "gpt-6.1-terra": _pm(1, 0.05, 1.25, 5), "gpt-6-astra": _pm(10, 1, 12.50, 50), "gpt-6-sol": _pm(2, 0.20, 2.50, 10),
    "gpt-6-luna": _pm(0.10, 0.01, 0.125, 0.50), "gpt-5.6-sol": _pm(4, 0.40, 5, 20), "gpt-5.6-terra": _pm(2, 0.20, 2.50, 12),
    "gpt-5.6-luna": _pm(0.20, 0.02, 0.25, 1.20),
    "claude-fable-5-2": _pm(8, 0.20, 10, 40), "claude-fable-5-1": _pm(10, 0.25, 12.50, 50),
    "claude-fable-5": _pm(10, 1, 12.50, 50), "claude-opus-5-5": _pm(4, 0.20, 5, 20), "claude-opus-5": _pm(5, 0.50, 6.25, 25),
    "claude-opus-4-8": _pm(5, 0.50, 6.25, 25), "claude-opus-4-7": _pm(5, 0.50, 6.25, 25),
    "claude-opus-4-6": _pm(5, 0.50, 6.25, 25), "claude-sonnet-4-6": _pm(3, 0.30, 3.75, 15),
    "claude-sonnet-5-5": _pm(2, 0.20, 2.50, 10), "claude-sonnet-5": _pm(2, 0.20, 2.50, 10),
    "claude-haiku-5-5": _pm(0.10, 0.01, 0.125, 0.50), "claude-haiku-4-5": _pm(1, 0.10, 1.25, 5),
    "claude-sonnet-4-5": _pm(3, 0.30, 3.75, 15), "claude-opus-4-5": _pm(5, 0.50, 6.25, 25),
    "gemini-4-neon": _pm(3.00, 0.15, 3.00, 15.00), "gemini-4-hydrogen": _pm(1.50, 0.075, 1.50, 7.50),
    "gemini-4-carbon": _pm(2.00, 0.10, 2.00, 10.00), "gemini-4-argon": _pm(2.00, 0.10, 2.00, 10.00),
    "gemini-2.5-pro": _pm(1.25, 0.125, 1.25, 10), "gemini-2.5-flash": _pm(0.30, 0.03, 0.30, 2.50),
    "deepseek-v4-pro": _pm(0.66, 0.022, 0.66, 1.98), "deepseek-v4.1-flash": _pm(0.15, 0.003, 0.15, 0.60),
    "deepseek-v4-flash": _pm(0.15, 0.003, 0.15, 0.60), "deepseek-chat": _pm(0.28, 0.028, 0.28, 0.42),
    "deepseek-reasoner": _pm(0.28, 0.028, 0.28, 0.42), "kimi-k3.1-pro": _pm(2.00, 0.20, 2.00, 10.00),
    "kimi-k3": _pm(2.00, 0.20, 3.00, 10.00), "kimi-k2.7-code": _pm(0.60, 0.10, 0.60, 3.50),
    "kimi-k2.6": _pm(0.60, 0.10, 0.60, 3.00), "qwen3.8-max": _pm(2.00, 0.25, 2.50, 6.00),
    "qwen3.8-flash": _pm(0.15, 0.016, 0.20, 0.47), "glm-5.3": _pm(1.40, 0.26, 1.40, 4.40),
    "glm-5": _pm(1.00, 0.20, 1.00, 3.20), "glm-4.7": _pm(0.60, 0.11, 0.60, 2.20),
    "minimax-m3": _pm(0.30, 0.06, 0.30, 1.20), "mistral-large-4": _pm(0.70, 0.07, 0.70, 2.10),
    "gpt-oss-120b": _pm(0.15, 0.075, 0.15, 0.60), "grok-4.7": _pm(2.00, 0.50, 2.00, 6.00),
    "grok-4": _pm(3.00, 0.75, 3.00, 15.00),
}

CONTEXT_WINDOWS: dict[str, int] = {
    "gpt-6.2-astra": 921600, "gpt-6.2-sol": 921600, "gpt-6.1-sol": 1050000, "gpt-6.1-terra": 1050000,
    "gpt-6-astra": 1050000, "gpt-6-sol": 1050000, "gpt-6-luna": 1050000, "gpt-5.6-sol": 1050000,
    "gpt-5.6-terra": 1050000, "gpt-5.6-luna": 1050000, "claude-fable-5-2": 1000000, "claude-fable-5-1": 1000000,
    "claude-fable-5": 1000000, "claude-opus-5-5": 1000000, "claude-opus-5": 1000000, "claude-opus-4-8": 1000000,
    "claude-opus-4-7": 1000000, "claude-opus-4-6": 200000, "claude-sonnet-4-6": 200000, "claude-sonnet-5-5": 1000000,
    "claude-sonnet-5": 1000000, "claude-haiku-5-5": 1000000, "claude-haiku-4-5": 200000, "claude-sonnet-4-5": 200000,
    "claude-opus-4-5": 200000, "gemini-4-neon": 1000000, "gemini-4-hydrogen": 1000000, "gemini-4-carbon": 1000000,
    "gemini-4-argon": 1000000, "gemini-2.5-pro": 1000000, "gemini-2.5-flash": 1000000, "deepseek-v4-pro": 1000000,
    "deepseek-v4.1-flash": 1048576, "deepseek-v4-flash": 1000000, "deepseek-chat": 128000,
    "deepseek-reasoner": 128000, "kimi-k3.1-pro": 262144, "kimi-k3": 1048576, "kimi-k2.7-code": 262144,
    "kimi-k2.6": 262144, "qwen3.8-max": 983616, "qwen3.8-flash": 983616, "glm-5.3": 1048576, "glm-5": 202752,
    "glm-4.7": 200000, "minimax-m3": 512000, "mistral-large-4": 524288, "gpt-oss-120b": 128000, "grok-4.7": 500000,
    "grok-4": 256000,
}


def base_model(model: Any) -> str:
    """The model's own name without a gateway prefix: openai/gpt-6-astra -> gpt-6-astra."""
    slug = str(model or "").split("@", 1)[0].rsplit("/", 1)[-1].split(":", 1)[0].lower()
    if slug in PRICING:
        return slug
    for fam in ("claude-", "gemini-", "deepseek-", "kimi-", "qwen", "glm-", "minimax-", "grok-"):
        i = slug.find(fam)
        if i >= 0:
            return slug[i:]
    return max((k for k in PRICING if slug.endswith("-" + k)), key=len, default=slug)


def pricing(cfg: dict[str, Any]) -> dict[str, float] | None:
    own = cfg.get("pricing_per_token")
    if isinstance(own, dict):
        return {k: float(v) for k, v in own.items()}
    return PRICING.get(base_model(cfg.get("model")))


def context_window(cfg: dict[str, Any]) -> int | None:
    if cfg.get("context_window"):
        return int(cfg["context_window"])
    return CONTEXT_WINDOWS.get(base_model(cfg.get("model")))
