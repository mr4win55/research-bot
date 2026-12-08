# المساعد البحثي وأرشيف السكرتير 🤖

بوت تيليجرام شخصي (عربي أولاً) يعمل «أرشيفاً سرياً»: يبحث في أرشيفك المحلي
(SQLite أو ملف نصي) **بدون أي حصة ذكاء اصطناعي**، ثم يعرض قراءة تنفيذية
وإحصائية وتحليلية، ويستعين بالبحث الخارجي عند طلبك فقط.

---

## ما يفعله البوت

1. **أي رسالة عادية** = بحث في الأرشيف المحلي فقط (لا يستهلك أي حصة).
2. **بادئات البحث الإجباري** (`بحث:` ، `بحث ويب:` ، `ابحث:` ، `/web`) = بحث
   خارجي في الويب عبر Gemini مع ذكر المصادر والروابط.
3. **عند عدم وجود نتيجة كافية** يرسل زرّين: «✅ ابحث خارجياً» و«❌ لا»، بحيث
   لا يُستهلك أي حصة إلا بموافقتك.
4. **منشورات قناة الأرشيف** تُحفظ تلقائياً في جدول `archive_messages`.
5. **ملفات النسخ الاحتياطية** (`.db` ، `.sqlite` ، `.sqlite3` ، `.txt`) المرسلة
   إلى القناة تُستورد إلى `archive_import/latest_backup.db|txt` بعد التحقق
   من أنها SQLite صالحة (أو نص).
6. **عدّادات حصص** في `bot_state.db`: Cloudflare neurons/يوم، Gemini
   طلبات/يوم وشهر، مع كاش للبحث الخارجي والتحليل.

## الأوامر

| الأمر | الوظيفة |
|---|---|
| `/start` أو `/help` | تعريف سريع بالبوت |
| `/status` أو `/quota` | الحصص المستهلكة وحالة المزوّدين |
| `/diag` | تشخيص: هل يقرأ البوت بيانات حقيقية أم إشعار نسخة فقط؟ |
| `/web <سؤال>` | إجبار البحث الخارجي |
| أي نص آخر | بحث في الأرشيف المحلي |

## متغيرات البيئة

كل الأسماء كما كانت سابقاً، ولا حاجة لأي مزوّد جديد.

| المتغير | إلزامي | الافتراضي | الوصف |
|---|---|---|---|
| `TELEGRAM_BOT_TOKEN` | ✅ | — | توكن البوت من BotFather |
| `GEMINI_API_KEY` | ⛔ | فارغ | مفتاح Gemini للبحث الخارجي والتحليل |
| `GEMINI_MODEL` | ⛔ | `gemini-4-hydrogen` | الموديل الأساسي |
| `GEMINI_FALLBACK_MODELS` | ⛔ | `gemini-3.8-flash,gemini-4-hydrogen` | بدائل مفصولة بفواصل |
| `CLOUDFLARE_ACCOUNT_ID` | ⛔ | فارغ | حساب Cloudflare (اختياري) |
| `CLOUDFLARE_AI_TOKEN` | ⛔ | فارغ | توكن Workers AI |
| `CLOUDFLARE_AI_MODEL` | ⛔ | `@cf/zai-org/glm-4.7-flash` | موديل التنسيق |
| `CLOUDFLARE_FALLBACK_MODELS` | ⛔ | نموذجان | بدائل Cloudflare |
| `USE_CF_FORMAT` | ⛔ | `1` | تفعيل تنسيق Cloudflare |
| `ALLOWED_CHAT_ID` | ⛔ | فارغ = الجميع | معرّفات محادثات مسموحة مفصولة بفواصل |
| `ARCHIVE_CHANNEL_ID` | ⛔ | فارغ | معرّف قناة الأرشيف |
| `ARCHIVE_DB_PATH` | ⛔ | `secretary.db` | قاعدة الأرشيف الأساسية |
| `ARCHIVE_TXT_PATH` | ⛔ | `archive_dump.txt` | ملف الأرشيف النصي |
| `STATE_DB_PATH` | ⛔ | `bot_state.db` | قاعدة الحصص والكاش |
| `ARCHIVE_IMPORT_DIR` | ⛔ | `archive_import` | مجلد النسخ المستوردة |
| `ARCHIVE_SCAN_LIMIT` | ⛔ | `5000` | أقصى صفوف لكل جدول عند الفهرسة |
| `CF_DAILY_NEURON_LIMIT` | ⛔ | `10000` | حد Cloudflare اليومي |
| `GEMINI_DAILY_REQ_LIMIT` | ⛔ | `250` | حد Gemini اليومي |
| `GEMINI_MONTHLY_REQ_LIMIT` | ⛔ | `5000` | حد Gemini الشهري |
| `EXT_CACHE_TTL` | ⛔ | `21600` | عمر كاش البحث الخارجي (ثانية) |
| `ANALYSIS_CACHE_TTL` | ⛔ | `7200` | عمر كاش التحليل (ثانية) |
| `PORT` | ⛔ | `10000` | منفذ الصحة (وwebhook) |
| `WEBHOOK_URL` | ⛔ | فارغ | فارغ = long polling |

انسخ `.env.example` إلى `.env` واملأ القيم. **لا ترفع `.env` إلى Git أبداً.**

## كيف يعمل الأرشيف والنسخ الاحتياطي

```
قناة الأرشيف ──▶ archive_messages (SQLite) ──┐
نسخة .db مرسلة للقناة ──▶ latest_backup.db ──┼──▶ فهرس FTS5 ──▶ البحث
ملف .txt ──────────────▶ latest_backup.txt ──┘        (archive_index.db)
```

- يقرأ البوت القاعدة الرئيسية والنسخة المستوردة وملفات TXT، ويستبعد جداول
  الحالة وجداول الفهرس تلقائياً.
- الجداول التي تحتوي `ai_records` تُفضّل على جدول `messages` القديم.
- السجلات التي تحتوي علامة النسخة (`secretarydbbackup`) لا تُعرض كسجلات، بل
  تُعرض كإشعار نسخة احتياطية.
- للقراءة فقط: تُفتح قواعد الأرشيف بوضع `mode=ro`، ولا يُكتب فيها إلا جدول
  `archive_messages` الذي ينشئه البوت.

### الفهرس والأداء

- عند أول تشغيل (أو عند تغيّر حجم/تاريخ أي ملف أرشيف) يُبنى فهرس FTS5 في
  `archive_index.db` بجانب `STATE_DB_PATH`.
- كل البحث العادي يصبح استعلام FULL-TEXT مع ترتيب `bm25`، بدل مسح آلاف
  الصفوف في كل رسالة.
- رسائل القناة الجديدة تُضاف للفهرس فوراً (بدون إعادة بناء).
- إن كانت SQLite بدون FTS5 أو تعذّر بناء الفهرس، يعود البوت تلقائياً إلى
  مسار المسح الكامل القديم (بدون أي فقدان وظيفة).

### نتائج القياس الفعلية

`python scripts/bench_search.py --rows 20000` (أرشيف اصطناعي: 20,000 صف في
`messages` و5,000 في `notes`، حد المسح 5,000 لكل جدول ⇒ 10,000 سجل مفهرس):

| الاستعلام | قبل (مسح كامل) | بعد (FTS5) | التسريع |
|---|---|---|---|
| «مياه الشبكة صيانة» | 574.9 ms | 32.3 ms | **17.8×** |
| «ملخص الأرشيف» (نظرة شاملة) | 530.4 ms | 11.3 ms | **47.0×** |

بناء الفهرس مرة واحدة: ~1.1 ثانية لهذا الحجم، على خيط منفصل عن حلقة الأحداث.

## البنية

```
bot.py / main.py        نقطة تشغيل رقيقة → app.app.main
app/
  config.py             قراءة متغيرات البيئة (Settings)
  text.py               تطبيع عربي، تجذيع، تحليل الاستعلام
  formatting.py         تنسيق الردود العربية وتقسيمها
  telegram_io.py        إرسال آمن + RetryAfter + رجوع لنص عادي
  concurrency.py        تنفيذ SQLite خارج الحلقة + قفل لكل محادثة
  app.py                تركيب التطبيق، منفذ الصحة، الإيقاف الآمن
  storage/state.py      الحصص، الكاش، الطلبات المعلّقة
  archive/              introspect + scan + index (FTS5) + reader
  ai/                   عميل HTTP مشترك + Gemini + Cloudflare + الطلبات
  handlers/             الأوامر، الرسائل، الأزرار، وخط المعالجة
scripts/bench_search.py مقياس الأداء
tests/                  اختبارات pytest بلا شبكة
```

## التشغيل محلياً

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env          # ثم ضع TELEGRAM_BOT_TOKEN
python bot.py                 # أو: python main.py
```

- بدون `WEBHOOK_URL` يعمل long polling مع منفذ صحة على `PORT`.
- إن كان `PORT` محجوزاً محلياً، غيّره أو أزل المتغير.

## النشر على Render

1. ارفع المستودع إلى GitHub ثم أنشئ **Blueprint** من `render.yaml`، أو
   أنشئ Web Service يدوياً:
   - Build: `pip install -r requirements.txt`
   - Start: `python bot.py`
   - Health Check Path: `/`
2. أضف المتغيرات السرية من لوحة Render (`TELEGRAM_BOT_TOKEN` وغيره).
3. **مهم للخطة المجانية:** نظام الملفات مؤقت، فتضيع قواعد البيانات عند كل
   نشر. أضف **Render Disk** واربطه بمجلد مثل `/data`، ثم اضبط:
   `ARCHIVE_DB_PATH=/data/secretary.db` و`STATE_DB_PATH=/data/bot_state.db`
   و`ARCHIVE_IMPORT_DIR=/data/archive_import` (ملف الفهرس يُنشأ تلقائياً
   بجانب `STATE_DB_PATH`).
4. لنسخة Docker: `docker build -t research-bot . && docker run --env-file .env research-bot`.

### بيئة تجريبية (staging) على Render

أضِف خدمة Web Service ثانية (أو استخدم خدمة `research-bot-staging` من
`render.yaml`) بنفس الكود، مع هذه الإعدادات:

| الإعداد | القيمة |
| --- | --- |
| Runtime | Python 3.12.3 (`PYTHON_VERSION=3.12.3`) |
| Build Command | `pip install -r requirements.txt` |
| Start Command | `python bot.py` (أو `python research_bot_v2.py` للتوافق) |
| Health Check Path | `/` |
| Instance Type | Free (أو Starter إن أردت قرصاً دائماً) |
| Instances | **1** فقط، لا تزدها أبداً |
| Auto-Deploy | مفعّل، أو أطفئه وانشر يدوياً |
| `TELEGRAM_BOT_TOKEN` | توكن **بوت تجريبي منفصل** — نفس التوكن على خدمتين = `Conflict` |
| `ALLOWED_CHAT_ID` | محادثتك التجريبية فقط |
| `ARCHIVE_CHANNEL_ID` | قناة تجريبية منفصلة أو فارغة |
| الحصص | `GEMINI_DAILY_REQ_LIMIT=50`، `GEMINI_MONTHLY_REQ_LIMIT=500`، `CF_DAILY_NEURON_LIMIT=1000`، `ARCHIVE_SCAN_LIMIT=1000` |

حدود Render المجانية التي تهمّ البوت:

- الخدمة المجانية **تتوقف بعد 15 دقيقة بلا أي طلب HTTP وارد**، والبوت لا
  يستقبل طلبات (هو من يبدأ الاتصال). أضف Ping خارجي (UptimeRobot مثلاً)
  على `https://<service>.onrender.com/` كل 10 دقائق ليبقى منفذ الصحة حياً.
- لا يمكن إرفاق **قرص دائم** بالخطة المجانية؛ الملفات (قواعد الأرشيف
  والحالة) تضيع عند كل إعادة نشر أو نوم. للبيانات الدائمة: خطة Starter
  (7$ شهرياً) + Disk على `/data` + المسارات الثلاثة أعلاه.
- الحد 750 ساعة تشغيل شهرياً لكل مساحة عمل، تُقتسم بين الإنتاج وstaging.

> ترقية من النسخة السابقة: أمر التشغيل المفضّل `python bot.py` (أو
> `python main.py`). ولو كان إعداد النشر القديم يستخدم
> `python research_bot_v2.py` فسيظل يعمل: الملف بقي كواجهة توافق رقيقة
> تستدعي `app.app.main` بلا أي منطق مكرر.

## الاختبارات

```bash
pytest -q          # 48 اختباراً، تعمل بلا إنترنت
```

تغطي: تحليل الاستعلام والتجذيع، بحث FTS والترتيب والسياق المجاور والمسار
الاحتياطي، عمر الكاش، حدود الحصص، تقسيم الرسائل والتهريب، تدفق زر البحث
الخارجي، ومسار الرسائل ومنشورات القناة، والتحقق من النسخ الاحتياطية.

## ملاحظات أمان

- لا تُطبع التوكنات ولا المفاتيح في السجلات، ولا تُسجَّل روابط تحتوي مفاتيح.
- كل النصوص الديناميكية (أرشيف/موديل) تُهرَّب قبل Markdown، وأي فشل في
  التحليل يعيد الإرسال نصاً عادياً.
- عند توقف غير متوقع، تُغلق قاعدة الحالة والفهرس وعميل HTTP بهدوء.
