#!/usr/bin/env bash
# أمر التشغيل على Render.
#
# في صورة Render قد يكون python غير موجود، و python3 من النظام بلا
# المكتبات التي ثبّتها البناء. البناء يثبّت المكتبات داخل .venv،
# فنستخدم مفسّر .venv إن وُجد.
set -e

INTERPRETER="python3"
if [ -x ".venv/bin/python" ]; then
    INTERPRETER=".venv/bin/python"
fi

exec "$INTERPRETER" -u bot.py
