from __future__ import annotations

import unittest
from types import SimpleNamespace

from app.telegram_app import group_messages, parse_ref


class ParseRefTests(unittest.TestCase):
    def test_username(self) -> None:
        self.assertEqual(parse_ref("@durov"), ("username", "durov"))
        self.assertEqual(parse_ref("https://t.me/steamborisov"), ("username", "steamborisov"))
        self.assertEqual(parse_ref("t.me/steamborisov"), ("username", "steamborisov"))

    def test_invite(self) -> None:
        self.assertEqual(
            parse_ref("https://t.me/+Pyaaiu4HQpYzYTdi"),
            ("invite", "Pyaaiu4HQpYzYTdi"),
        )
        self.assertEqual(
            parse_ref("https://t.me/joinchat/AbCdEf123"),
            ("invite", "AbCdEf123"),
        )

    def test_numeric_id(self) -> None:
        self.assertEqual(parse_ref("-1001234567890"), ("id", -1001234567890))
        self.assertEqual(parse_ref("123456"), ("id", 123456))


class GroupMessagesTests(unittest.TestCase):
    def msg(self, msg_id: int, grouped_id=None):
        return SimpleNamespace(id=msg_id, grouped_id=grouped_id)

    def test_groups_album(self) -> None:
        messages = [self.msg(1), self.msg(2, 99), self.msg(3, 99), self.msg(4)]
        groups = group_messages(messages)
        self.assertEqual(len(groups), 3)
        self.assertEqual([m.id for m in groups[0]], [1])
        self.assertEqual([m.id for m in groups[1]], [2, 3])
        self.assertEqual([m.id for m in groups[2]], [4])

    def test_two_albums(self) -> None:
        messages = [self.msg(1, 10), self.msg(2, 10), self.msg(3, 20), self.msg(4, 20)]
        groups = group_messages(messages)
        self.assertEqual(len(groups), 2)


if __name__ == "__main__":
    unittest.main()
