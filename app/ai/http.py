"""عميل HTTP مشترك لكل العملية.

في النسخة السابقة كان يُنشأ ``httpx.AsyncClient`` جديد لكل استدعاء ذكاء
اصطناعي، فيُعاد فتح اتصالات TLS في كل مرة. هنا عميل واحد يُعاد استخدامه مع
حدود اتصالات ومهلات واضحة، ويُغلق عند الإيقاف.
"""

from __future__ import annotations

import logging
import threading
from typing import Optional

import httpx

logger = logging.getLogger(__name__)

_USER_AGENT = "research-bot/3.0 (+telegram)"
_client: Optional[httpx.AsyncClient] = None
_client_loop = None
_lock = threading.Lock()


def _new_client() -> httpx.AsyncClient:
    """ينشئ العميل المشترك بإعدادات مناسبة للاستضافة الصغيرة."""
    return httpx.AsyncClient(
        timeout=httpx.Timeout(45.0, connect=10.0, read=45.0, write=15.0, pool=10.0),
        limits=httpx.Limits(max_connections=8, max_keepalive_connections=4, keepalive_expiry=30.0),
        follow_redirects=True,
        headers={"User-Agent": _USER_AGENT},
    )


def get_client() -> httpx.AsyncClient:
    """يعيد العميل المشترك، وينشئه عند أول استخدام.

    إن أُغلق العميل (بعد إيقاف الحلقة) أو تغيّرت حلقة الأحداث، يُنشأ عميل
    جديد تلقائياً حتى لا تُستخدم اتصالات مرتبطة بحلقة ميتة.
    """
    global _client, _client_loop
    import asyncio

    loop = asyncio.get_running_loop()
    with _lock:
        if _client is None or _client.is_closed or _client_loop is not loop:
            _client = _new_client()
            _client_loop = loop
        return _client


async def close_client() -> None:
    """يغلق العميل المشترك (يُستدعى عند الإيقاف الآمن)."""
    global _client, _client_loop
    with _lock:
        client = _client
        _client = None
        _client_loop = None
    if client is not None and not client.is_closed:
        try:
            await client.aclose()
        except Exception as exc:  # noqa: BLE001 - الإغلاق لا يجب أن يُسقط العملية
            logger.warning("تعذر إغلاق عميل HTTP: %s", exc)


__all__ = ["get_client", "close_client"]
