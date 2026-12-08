"""أدوات التزامن: تنفيذ عمل SQLite خارج حلقة الأحداث وقفل لكل محادثة.

كل استعلامات SQLite متزامنة بطبيعتها، لذلك تُنفَّذ في خيط منفصل حتى لا
تتوقف حلقة ``asyncio`` أثناء مسح الأرشيف أو كتابة الحصص.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import time
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Callable, Dict, Hashable, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")


async def run_db(func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """ينفّذ دالة متزامنة (SQLite) في خيط منفصل ويعيد نتيجتها."""
    if not args and not kwargs:
        return await asyncio.to_thread(func)
    return await asyncio.to_thread(functools.partial(func, *args, **kwargs))


class ChatGate:
    """قفل لكل محادثة + كشف الإرسال المكرر خلال نافذة قصيرة.

    * القفل يمنع تداخل ردود محادثة واحدة عند وصول رسالتين بسرعة.
    * كشف التكرار يمنع ردّين متطابقين عندما يعيد المستخدم إرسال نفس النص.
    """

    def __init__(self, duplicate_window: float = 1.5, max_chats: int = 500) -> None:
        self.duplicate_window = duplicate_window
        self.max_chats = max_chats
        self._locks: Dict[Hashable, asyncio.Lock] = {}
        self._recent: Dict[Hashable, float] = {}

    def _lock_for(self, key: Hashable) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            if len(self._locks) > self.max_chats:
                self._locks.clear()
                self._recent.clear()
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    def is_duplicate(self, key: Hashable) -> bool:
        """هل وصل نفس المفتاح (المحادثة + بصمة النص) قبل لحظات؟"""
        now = time.monotonic()
        last = self._recent.get(key)
        self._recent[key] = now
        if len(self._recent) > self.max_chats:
            cutoff = now - self.duplicate_window
            self._recent = {k: v for k, v in self._recent.items() if v >= cutoff}
        return last is not None and (now - last) <= self.duplicate_window

    @asynccontextmanager
    async def hold(self, chat_id: Hashable) -> AsyncIterator[None]:
        """يحجز المحادثة حتى نهاية الرد."""
        lock = self._lock_for(chat_id)
        async with lock:
            yield
