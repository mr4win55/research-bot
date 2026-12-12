"""اختبارات قائمة الأوامر التي تظهر في تيليجرام."""

from __future__ import annotations

import asyncio
from typing import Any, List

from app.app import BOT_COMMANDS, publish_commands


class FakeBot:
    """بوت وهمي يسجّل الأوامر التي أُرسلت."""

    def __init__(self, fail: bool = False) -> None:
        self.commands: List[Any] = []
        self.fail = fail

    async def set_my_commands(self, commands: List[Any]) -> None:
        if self.fail:
            raise RuntimeError("no rights")
        self.commands = list(commands)


def test_command_list_is_valid_for_telegram() -> None:
    """الأسماء صغيرة وبلا / والوصف غير فارغ، وبلا تكرار."""
    names = [name for name, _desc in BOT_COMMANDS]
    assert len(names) == len(set(names))
    for name, desc in BOT_COMMANDS:
        assert name == name.lower()
        assert name.isascii() and name.replace("_", "").isalnum()
        assert 1 <= len(name) <= 32
        assert 1 <= len(desc) <= 256


def test_publish_commands_registers_every_command() -> None:
    """كل الأوامر تصل إلى تيليجرام بالترتيب."""
    bot = FakeBot()
    count = asyncio.run(publish_commands(bot))
    assert count == len(BOT_COMMANDS)
    assert [item.command for item in bot.commands] == [name for name, _ in BOT_COMMANDS]


def test_publish_commands_survives_telegram_error() -> None:
    """فشل الضبط لا يُسقط التشغيل."""
    bot = FakeBot(fail=True)
    assert asyncio.run(publish_commands(bot)) == 0
    assert bot.commands == []
