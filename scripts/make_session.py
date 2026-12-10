"""توليد STRING_SESSION لـ Telethon.

الاستخدام (محلياً):
  python scripts/make_session.py

سيطلب API_ID و API_HASH (من https://my.telegram.org) ثم رقم الهاتف
وكود التحقق. انسخ القيمة المطبوعة إلى متغير Render: TELEGRAM_STRING_SESSION.
"""

from __future__ import annotations

import asyncio


async def main() -> None:
    api_id = int(input("API_ID: ").strip())
    api_hash = input("API_HASH: ").strip()
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    client = TelegramClient(StringSession(), api_id, api_hash)
    await client.start()
    print("\nSTRING_SESSION=")
    print(client.session.save())
    await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
EOF