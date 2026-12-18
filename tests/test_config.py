from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from freehand4win import config


class TestConfigAndDPAPI(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.env_patch = mock.patch.dict(os.environ, {"FREEHAND4WIN_HOME": self.tmp.name}, clear=False)
        self.env_patch.start()

    def tearDown(self) -> None:
        self.env_patch.stop()
        self.tmp.cleanup()

    def test_dpapi_key_roundtrip_and_not_plaintext(self) -> None:
        secret = "sk-test-secret-freehand4win-987654321"
        env_name = "TEST_FH4W_API_KEY"
        os.environ.pop(env_name, None)

        config.save_key(env_name, secret)
        raw_file = (Path(self.tmp.name) / "auth.json").read_text(encoding="utf-8")
        if os.name == "nt":
            self.assertIn("dpapi:", raw_file)
            self.assertNotIn(secret, raw_file)

        self.assertEqual(config.api_key(env_name), secret)
        self.assertIn(env_name, config.saved_keys())

        # Env var overrides stored key
        with mock.patch.dict(os.environ, {env_name: "from-env"}):
            self.assertEqual(config.api_key(env_name), "from-env")

        self.assertTrue(config.delete_key(env_name))
        self.assertIsNone(config.api_key(env_name))

    def test_presets_and_pricing(self) -> None:
        cfg = config.apply_preset(dict(config.DEFAULT_SETTINGS), "deepseek")
        self.assertEqual(cfg["provider"], config.CHAT)
        self.assertEqual(cfg["api_key_env"], "DEEPSEEK_API_KEY")
        self.assertIsNotNone(config.pricing(cfg))
        self.assertIsNotNone(config.context_window(cfg))

        self.assertEqual(config.base_model("openrouter/claude-opus-5-5"), "claude-opus-5-5")
        self.assertEqual(config.base_model("gw-gpt-6-astra@team"), "gpt-6-astra")

    def test_case_insensitive_key_and_channel_crud(self) -> None:
        config.save_key("my_gateway_key", "sk-aigw-123")
        self.assertEqual(config.api_key("my_gateway_key"), "sk-aigw-123")
        self.assertEqual(config.api_key("MY_GATEWAY_KEY"), "sk-aigw-123")

        ch1 = config.upsert_channel({
            "name": "TokenHub",
            "preset": "openai",
            "provider": config.CHAT,
            "api_base": "https://token-hub.example.com/v1/",
            "api_key_env": "my_gateway_key",
            "model": "gpt-6.3-astra",
        })
        self.assertEqual(ch1["api_base"], "https://token-hub.example.com/v1")
        self.assertEqual(ch1["api_key_env"], "MY_GATEWAY_KEY")
        self.assertEqual(len(config.load_channels()), 1)

        # Updating by same name updates in place rather than duplicating
        ch1_upd = config.upsert_channel({
            "name": "TokenHub",
            "provider": config.CHAT,
            "api_base": "https://token-hub.example.com/v1",
            "api_key_env": "MY_GATEWAY_KEY",
            "model": "gpt-6.4-astra",
        })
        self.assertEqual(ch1_upd["id"], ch1["id"])
        self.assertEqual(len(config.load_channels()), 1)
        self.assertEqual(config.get_channel(ch1["id"])["model"], "gpt-6.4-astra")

        cfg = config.apply_channel(dict(config.DEFAULT_SETTINGS), ch1_upd)
        self.assertEqual(cfg["channel"], ch1["id"])
        self.assertEqual(cfg["api_base"], "https://token-hub.example.com/v1")

        self.assertTrue(config.delete_channel(ch1["id"]))
        self.assertEqual(config.load_channels(), [])


if __name__ == "__main__":
    unittest.main()
