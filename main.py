"""نقطة تشغيل بديلة: ``python main.py`` (تستدعي نفس الدالة)."""

from app.app import main

if __name__ == "__main__":
    raise SystemExit(main())
