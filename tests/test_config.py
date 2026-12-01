from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

from app.config import ConfigError, load_config


BASE_CONFIG = {
    "telegram": {
        "target_channel": "https://t.me/lazy_loot",
        "sources": ["https://t.me/+Pyaaiu4HQpYzYTdi", "https://t.me/steamborisov"],
        "min_interval_seconds": 30,
    },
    "gemini": {"model": "gemini-2.5-flash"},
    "network": {"use_proxy_for_gemini": True},
    "app": {"data_dir": "data"},
}

ENV = {
    "TG_API_ID": "123456",
    "TG_API_HASH": "a" * 32,
    "GEMINI_API_KEY": "test-key",
}


class LoadConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.config_path = self.root / "config.yaml"
        self.config_path.write_text(
            yaml.safe_dump(BASE_CONFIG, allow_unicode=True), encoding="utf-8"
        )
        self.env_path = self.root / ".env"
        self.env_path.write_text("", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_minimal_config(self) -> None:
        with mock.patch.dict(os.environ, ENV, clear=False):
            for key in ("TG_PROXY_URL", "GEMINI_PROXY_URL", "TG_SESSION"):
                os.environ.pop(key, None)
            cfg = load_config(self.config_path, self.env_path)
        self.assertEqual(cfg.telegram.target_channel, "https://t.me/lazy_loot")
        self.assertEqual(len(cfg.telegram.sources), 2)
        self.assertIsNone(cfg.network.tg_proxy)
        self.assertIsNone(cfg.network.gemini_proxy)
        self.assertTrue(str(cfg.db_path).endswith("reposter.db"))

    def test_socks_proxy_used_for_gemini(self) -> None:
        with mock.patch.dict(
            os.environ, {**ENV, "TG_PROXY_URL": "socks5://u:p@127.0.0.1:1080"}, clear=False
        ):
            os.environ.pop("GEMINI_PROXY_URL", None)
            cfg = load_config(self.config_path, self.env_path)
        self.assertIsNotNone(cfg.network.tg_proxy)
        self.assertIsNotNone(cfg.network.gemini_proxy)
        self.assertEqual(cfg.network.gemini_proxy.kind, "socks5")

    def test_mtproxy_not_used_for_gemini(self) -> None:
        with mock.patch.dict(
            os.environ, {**ENV, "TG_PROXY_URL": "mtproxy://secret@1.2.3.4:443"}, clear=False
        ):
            os.environ.pop("GEMINI_PROXY_URL", None)
            cfg = load_config(self.config_path, self.env_path)
        self.assertIsNotNone(cfg.network.tg_proxy)
        self.assertIsNone(cfg.network.gemini_proxy)

    def test_separate_gemini_proxy(self) -> None:
        with mock.patch.dict(
            os.environ,
            {
                **ENV,
                "TG_PROXY_URL": "mtproxy://secret@1.2.3.4:443",
                "GEMINI_PROXY_URL": "http://127.0.0.1:8080",
            },
            clear=False,
        ):
            cfg = load_config(self.config_path, self.env_path)
        self.assertEqual(cfg.network.gemini_proxy.kind, "http")

    def test_missing_api_key(self) -> None:
        env = {key: value for key, value in ENV.items() if key != "GEMINI_API_KEY"}
        with mock.patch.dict(os.environ, env, clear=False):
            os.environ.pop("GEMINI_API_KEY", None)
            with self.assertRaises(ConfigError):
                load_config(self.config_path, self.env_path)

    def test_missing_api_key_allowed_for_login(self) -> None:
        env = {key: value for key, value in ENV.items() if key != "GEMINI_API_KEY"}
        with mock.patch.dict(os.environ, env, clear=False):
            os.environ.pop("GEMINI_API_KEY", None)
            cfg = load_config(self.config_path, self.env_path, require_gemini=False)
        self.assertEqual(cfg.gemini.api_key, "")

    def test_placeholder_target_rejected(self) -> None:
        data = yaml.safe_load(self.config_path.read_text(encoding="utf-8"))
        data["telegram"]["target_channel"] = "@your_channel"
        self.config_path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
        with mock.patch.dict(os.environ, ENV, clear=False):
            with self.assertRaises(ConfigError):
                load_config(self.config_path, self.env_path)


if __name__ == "__main__":
    unittest.main()
