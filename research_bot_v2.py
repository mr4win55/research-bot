"""واجهة توافق رقيقة للاسم القديم.

بعض إعدادات النشر (Render وغيرها) قد تشغّل البوت بالأمر القديم:

    python research_bot_v2.py

كل المنطق الآن في حزمة :mod:`app`، وهذا الملف يستدعي نفس نقطة التشغيل
التي يستدعيها ``bot.py`` و``main.py`` — لا نسخ ولا منطق مكرر هنا.
"""

from app.app import main

if __name__ == "__main__":
    raise SystemExit(main())
