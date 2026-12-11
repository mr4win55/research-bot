"""قنوات المصدر: دمج متغيرات البيئة + القنوات المكتشفة عبر Telethon.

القائمة النهائية تُبنى من أربعة مصادر بالترتيب: ``CHANNEL_USERNAMES`` ثم
``SOURCE_CHANNEL_IDS`` ثم جدول ``discovered_channels`` في ``bot_state.db``
ثم ملف ``data/channels.json``. التكرار يُحذف بمقارنة بلا حساسية لحالة الحروف.

ملف ``data/channels.json`` نسخة بشرية من الجدول فقط (دون متغيرات البيئة)،
ويُعاد كتابته بعد كل إضافة أو حذف.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from typing import Any, Iterable, List, Optional, Tuple

from app.config import Settings
from app.storage.state import StateManager

logger = logging.getLogger(__name__)

CHANNELS_FILE = os.path.join("data", "channels.json")
SOURCE_ENV = "بيئة"
SOURCE_DISCOVERED = "مكتشفة"
SOURCE_FILE = "ملف"

# أكواد فشل الاكتشاف ومعناها بالعربية (بلا نص استثناء ولا تفاصيل حساسة)
DISCOVERY_ERRORS = {
    "not_configured": (
        "Telethon غير مضبوط: اضبط TELEGRAM_API_ID وTELEGRAM_API_HASH "
        "وTELEGRAM_STRING_SESSION."
    ),
    "no_library": "مكتبة Telethon غير مثبتة على الخادم.",
    "not_authorized": "جلسة Telethon غير مخوّلة. جدّد TELEGRAM_STRING_SESSION.",
    "connection": "تعذر الاتصال بتيليجرام عبر Telethon.",
}


def normalize_username(value: str) -> str:
    """ينظّف اسم القناة: بلا @ وبلا فراغات."""
    return (value or "").strip().lstrip("@").strip()


def _dedupe(items: Iterable[str]) -> List[str]:
    """يحذف الفارغ والمكرر (بلا حساسية لحالة الحروف) ويحفظ الترتيب."""
    seen = set()
    out: List[str] = []
    for raw in items:
        name = normalize_username(str(raw))
        if not name:
            continue
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(name)
    return out


def read_channels_file(path: str) -> List[str]:
    """يقرأ ``data/channels.json``. يعيد قائمة فارغة إن لم يوجد أو تلف."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return []
    if isinstance(data, dict):
        data = data.get("channels") or []
    if not isinstance(data, list):
        return []
    return _dedupe(str(item) for item in data)


@dataclass
class ChannelEntry:
    """قناة واحدة في القائمة النهائية مع مصدرها."""

    name: str
    source: str


def telethon_ready(settings: Settings) -> bool:
    """هل مفاتيح Telethon الثلاثة مضبوطة؟"""
    return bool(
        getattr(settings, "telegram_api_id", 0)
        and (getattr(settings, "telegram_api_hash", "") or "").strip()
        and (getattr(settings, "telegram_string_session", "") or "").strip()
    )


class ChannelRegistry:
    """يدير القنوات المكتشفة: الجدول + الملف + الدمج مع البيئة."""

    def __init__(
        self,
        settings: Settings,
        state: StateManager,
        path: Optional[str] = None,
    ) -> None:
        self.settings = settings
        self.state = state
        self.path = path or CHANNELS_FILE

    # ------------------------------------------------------------------ قراءة
    def discovered(self) -> List[str]:
        """القنوات المحفوظة في الجدول."""
        return _dedupe(self.state.list_channels())

    def entries(self) -> List[ChannelEntry]:
        """القائمة النهائية مع مصدر كل قناة، بلا تكرار وبترتيب ثابت."""
        out: List[ChannelEntry] = []
        seen = set()

        def add(name: str, source: str) -> None:
            cleaned = normalize_username(str(name))
            if not cleaned or cleaned.lower() in seen:
                return
            seen.add(cleaned.lower())
            out.append(ChannelEntry(cleaned, source))

        for name in getattr(self.settings, "channel_usernames", ()) or ():
            add(name, SOURCE_ENV)
        for channel_id in getattr(self.settings, "source_channel_ids", ()) or ():
            add(str(channel_id), SOURCE_ENV)
        for name in self.discovered():
            add(name, SOURCE_DISCOVERED)
        for name in read_channels_file(self.path):
            add(name, SOURCE_FILE)
        return out

    def merged(self) -> List[str]:
        """أسماء القنوات فقط، بترتيب :meth:`entries`."""
        return [entry.name for entry in self.entries()]

    # ------------------------------------------------------------------ كتابة
    def write_file(self) -> None:
        """يكتب ``data/channels.json`` من الجدول (نسخة بشرية)."""
        parent = os.path.dirname(self.path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        payload = {"channels": self.discovered()}
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(tmp, self.path)

    def add(self, names: Iterable[str]) -> List[str]:
        """يضيف الجديد فقط مقارنة بالقائمة الفعلية، ويعيد ما أُضيف فعلاً."""
        current = {entry.name.lower() for entry in self.entries()}
        fresh = [name for name in _dedupe(names) if name.lower() not in current]
        added = self.state.add_channels(fresh)
        if added:
            self.write_file()
        return added

    def remove(self, name: str) -> bool:
        """يحذف من الجدول والملف فقط. يعيد هل كانت موجودة."""
        removed = self.state.remove_channel(normalize_username(name))
        self.write_file()
        return removed

    # ------------------------------------------------------------------ تصدير
    def export_line(self) -> str:
        """سطر جاهز لـ ``CHANNEL_USERNAMES``: أسماء بلا @ مفصولة بفواصل.

        المعرّفات الرقمية لـ ``SOURCE_CHANNEL_IDS`` لا تُصدَّر هنا.
        """
        names = [name for name in self.merged() if not name.lstrip("-").isdigit()]
        return ",".join(names)


@dataclass
class DiscoveryResult:
    """نتيجة قراءة dialogs حساب Telethon."""

    usernames: List[str] = field(default_factory=list)
    skipped: int = 0
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error

    @property
    def message(self) -> str:
        """رسالة عربية واضحة لكود الفشل."""
        return DISCOVERY_ERRORS.get(self.error, "")


async def discover_subscribed(settings: Settings, limit: int = 500) -> DiscoveryResult:
    """يقرأ قنوات الحساب المشترك بها (broadcast/megagroup) ويعيد أسماءها.

    القنوات بلا username (الخاصة) تُتجاهل ويُحصى عددها. أي فشل يعود ككود
    في ``error`` بلا استثناء.
    """
    if not telethon_ready(settings):
        return DiscoveryResult(error="not_configured")
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
    except Exception:  # noqa: BLE001 - المكتبة قد تكون غير مثبتة
        return DiscoveryResult(error="no_library")

    try:
        client = TelegramClient(
            StringSession((settings.telegram_string_session or "").strip()),
            int(settings.telegram_api_id),
            (settings.telegram_api_hash or "").strip(),
        )
    except Exception:  # noqa: BLE001 - جلسة تالفة لا تُسقط المعالج
        return DiscoveryResult(error="not_authorized")
    usernames: List[str] = []
    skipped = 0
    try:
        await client.connect()
        try:
            authorized = await client.is_user_authorized()
        except Exception:  # noqa: BLE001
            authorized = False
        if not authorized:
            return DiscoveryResult(error="not_authorized")
        try:
            dialogs = await client.get_dialogs(limit=limit)
        except Exception:  # noqa: BLE001
            return DiscoveryResult(error="connection")
        for dialog in dialogs:
            entity = getattr(dialog, "entity", None)
            if entity is None:
                continue
            is_channel = bool(
                getattr(entity, "broadcast", False) or getattr(entity, "megagroup", False)
            )
            if not is_channel:
                continue
            username = normalize_username(getattr(entity, "username", "") or "")
            if not username:
                skipped += 1
                continue
            usernames.append(username)
    finally:
        try:
            await client.disconnect()
        except Exception:  # noqa: BLE001
            pass
    return DiscoveryResult(usernames=_dedupe(usernames), skipped=skipped)


__all__ = [
    "CHANNELS_FILE",
    "ChannelEntry",
    "ChannelRegistry",
    "DISCOVERY_ERRORS",
    "DiscoveryResult",
    "SOURCE_DISCOVERED",
    "SOURCE_ENV",
    "SOURCE_FILE",
    "discover_subscribed",
    "normalize_username",
    "read_channels_file",
    "telethon_ready",
]
