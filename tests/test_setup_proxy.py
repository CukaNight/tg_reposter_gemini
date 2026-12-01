from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from setup_proxy import _read_lines, _set_key, _write_lines, main


class SetKeyTests(unittest.TestCase):
    def test_replaces_existing_key(self) -> None:
        lines = ["A=1", "TG_PROXY_URL=old", "B=2"]
        self.assertEqual(
            _set_key(lines, "TG_PROXY_URL", "socks5://h:1080"),
            ["A=1", "TG_PROXY_URL=socks5://h:1080", "B=2"],
        )

    def test_adds_missing_key(self) -> None:
        lines = ["A=1"]
        self.assertEqual(
            _set_key(lines, "TG_PROXY_URL", "socks5://h:1080"),
            ["A=1", "", "TG_PROXY_URL=socks5://h:1080"],
        )

    def test_empty_value_removes_key(self) -> None:
        lines = ["A=1", "TG_PROXY_URL=old", "B=2"]
        self.assertEqual(_set_key(lines, "TG_PROXY_URL", ""), ["A=1", "B=2"])

    def test_does_not_duplicate_key(self) -> None:
        lines = ["TG_PROXY_URL=old"]
        self.assertEqual(
            _set_key(lines, "TG_PROXY_URL", "socks5://h:1080"),
            ["TG_PROXY_URL=socks5://h:1080"],
        )


class MainTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.env = Path(self._tmp.name) / ".env"
        self.env.write_text(
            "TG_API_ID=1\nTG_API_HASH=a\nGEMINI_API_KEY=k\n", encoding="utf-8"
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_writes_proxy(self) -> None:
        code = main(["--env", str(self.env), "--tg", "socks5://u:p@127.0.0.1:1080"])
        self.assertEqual(code, 0)
        lines = _read_lines(self.env)
        self.assertIn("TG_PROXY_URL=socks5://u:p@127.0.0.1:1080", lines)
        self.assertFalse(any(line.startswith("GEMINI_PROXY_URL=") for line in lines))

    def test_clear_removes_proxies(self) -> None:
        _write_lines(
            self.env,
            _read_lines(self.env)
            + ["", "TG_PROXY_URL=socks5://h:1080", "GEMINI_PROXY_URL=http://h:8080"],
        )
        code = main(["--env", str(self.env), "--clear"])
        self.assertEqual(code, 0)
        text = self.env.read_text(encoding="utf-8")
        self.assertNotIn("TG_PROXY_URL", text)
        self.assertNotIn("GEMINI_PROXY_URL", text)

    def test_missing_env_returns_error(self) -> None:
        missing = Path(self._tmp.name) / "nope.env"
        self.assertEqual(main(["--env", str(missing), "--clear"]), 2)


if __name__ == "__main__":
    unittest.main()
