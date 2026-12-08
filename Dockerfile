# صورة تشغيل صغيرة للبوت (Python 3.12 + SQLite مع FTS5)
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# تبعيات التشغيل فقط
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# الشيفرة
COPY app ./app
COPY bot.py main.py ./
COPY scripts ./scripts

# مجلد البيانات (قواعد الأرشيف والحالة) — اربطه بمخزن دائم عند الحاجة
RUN mkdir -p /app/archive_import
VOLUME ["/app/archive_import"]

CMD ["python", "bot.py"]
