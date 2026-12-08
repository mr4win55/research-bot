"""نقطة تشغيل البوت (نفس أمر التشغيل السابق).

كل المنطق يعيش في حزمة :mod:`app`. هذا الملف رقيق عن قصد:

    python bot.py
"""

from app.app import main

if __name__ == "__main__":
    raise SystemExit(main())
