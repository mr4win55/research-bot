"""اختبارات إدارة قنوات المصدر: الدمج، الإضافة، الحذف، التصدير، وTelethon."""

from __future__ import annotations

import asyncio
from pathlib import Path

from app.channels import (
    SOURCE_DISCOVERED,
    SOURCE_ENV,
    SOURCE_FILE,
    ChannelRegistry,
    discover_subscribed,
    read_channels_file,
    telethon_ready,
)
from app.config import Settings
from app.storage.state import StateManager


def _registry(
    settings: Settings, tmp_path: Path, **changes: object
) -> tuple[ChannelRegistry, StateManager]:
    """مدير قنوات معزول على قاعدة الحالة المؤقتة."""
    local = settings.replace(**changes)
    state = StateManager(local)
    registry = ChannelRegistry(local, state, path=str(tmp_path / "data" / "channels.json"))
    return registry, state


def test_merge_sources_without_duplicates(settings: Settings, tmp_path: Path) -> None:
    """البيئة والمعرّفات والجدول والملف تُدمج بلا تكرار وبترتيب ثابت."""
    registry, state = _registry(
        settings,
        tmp_path,
        channel_usernames=("Alpha", "beta"),
        source_channel_ids=frozenset({-1001234567890}),
    )
    try:
        # beta مكرّرة بحالة حروف مختلفة، وgamma جديدة
        added = registry.add(["BETA", "gamma", "@gamma"])
        assert added == ["gamma"]
        # ملف قديم فيه اسم غير موجود في الجدول
        Path(registry.path).write_text(
            '{"channels": ["fromfile", "Gamma"]}', encoding="utf-8"
        )
        entries = registry.entries()
        names = [entry.name for entry in entries]
        assert names == ["Alpha", "beta", "-1001234567890", "gamma", "fromfile"]
        assert len({name.lower() for name in names}) == len(names)
        by_name = {entry.name: entry.source for entry in entries}
        assert by_name["Alpha"] == SOURCE_ENV
        assert by_name["gamma"] == SOURCE_DISCOVERED
        assert by_name["fromfile"] == SOURCE_FILE
        assert registry.merged() == names
    finally:
        state.close()


def test_add_only_new_and_writes_file(settings: Settings, tmp_path: Path) -> None:
    """الإضافة لا تكرّر الموجود، والملف يُكتب بعد كل إضافة."""
    registry, state = _registry(settings, tmp_path)
    try:
        assert registry.add(["one", "two"]) == ["one", "two"]
        assert registry.add(["two", "three"]) == ["three"]
        assert registry.discovered() == ["one", "two", "three"]
        assert read_channels_file(registry.path) == ["one", "two", "three"]
    finally:
        state.close()


def test_remove_touches_table_and_file_only(settings: Settings, tmp_path: Path) -> None:
    """الحذف يزيل من الجدول والملف، ولا يمس القنوات القادمة من البيئة."""
    registry, state = _registry(settings, tmp_path, channel_usernames=("keepme",))
    try:
        registry.add(["dropme", "stayme"])
        assert registry.remove("@DROPME") is True
        assert registry.discovered() == ["stayme"]
        assert read_channels_file(registry.path) == ["stayme"]
        assert registry.merged() == ["keepme", "stayme"]
        assert registry.remove("dropme") is False
        assert registry.merged() == ["keepme", "stayme"]
    finally:
        state.close()


def test_export_line_has_names_only(settings: Settings, tmp_path: Path) -> None:
    """التصدير: أسماء بلا @ بفواصل، وبلا معرّفات رقمية."""
    registry, state = _registry(
        settings,
        tmp_path,
        channel_usernames=("Alpha", "@Beta"),
        source_channel_ids=frozenset({-1009876543210}),
    )
    try:
        registry.add(["gamma"])
        assert registry.export_line() == "Alpha,Beta,gamma"
    finally:
        state.close()


def test_discovery_reports_missing_telethon(settings: Settings) -> None:
    """بلا مفاتيح Telethon: كود واضح ورسالة عربية بلا انهيار."""
    assert telethon_ready(settings) is False
    result = asyncio.run(discover_subscribed(settings))
    assert result.ok is False
    assert result.error == "not_configured"
    assert result.usernames == []
    assert "TELEGRAM_API_ID" in result.message


def test_discovery_rejects_bad_session(settings: Settings) -> None:
    """جلسة غير صالحة تعود بخطأ واضح بلا استثناء، ولا تُضاف أي قناة."""
    local = settings.replace(
        telegram_api_id=12345,
        telegram_api_hash="hash",
        telegram_string_session="not-a-real-session",
    )
    result = asyncio.run(discover_subscribed(local, limit=1))
    assert result.ok is False
    assert result.error in ("connection", "not_authorized")
    assert result.usernames == []
