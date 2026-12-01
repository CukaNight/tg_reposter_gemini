from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from app.errors import FatalError
from main import _ask_phone


def cfg_with_phone(phone):
    return SimpleNamespace(telegram=SimpleNamespace(phone=phone))


class AskPhoneTests(unittest.TestCase):
    def test_uses_env_phone(self) -> None:
        with mock.patch("builtins.input") as fake_input:
            self.assertEqual(_ask_phone(cfg_with_phone("+79991234567")), "+79991234567")
            fake_input.assert_not_called()

    def test_prompts_when_empty(self) -> None:
        with mock.patch("builtins.input", return_value="  +79997654321  "):
            self.assertEqual(_ask_phone(cfg_with_phone(None)), "+79997654321")

    def test_empty_input_raises(self) -> None:
        with mock.patch("builtins.input", return_value="   "):
            with self.assertRaises(FatalError):
                _ask_phone(cfg_with_phone(None))

    def test_eof_raises(self) -> None:
        with mock.patch("builtins.input", side_effect=EOFError):
            with self.assertRaises(FatalError):
                _ask_phone(cfg_with_phone(None))


if __name__ == "__main__":
    unittest.main()
