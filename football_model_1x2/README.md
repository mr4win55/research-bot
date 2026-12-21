# نموذج 1X2: Kalman + LightGBM

نموذج لتوقّع نتيجة مباراة كرة القدم (فوز الأرض / تعادل / فوز الخارج) بلا أسعار مراهنات.
يعمل على ستة دوريات: إنجلترا، فرنسا، ألمانيا، إيطاليا، إسبانيا، البرتغال.

## كيف يعمل
1. **Kalman (فضاء حالة):** قوة لكل فريق تتحدّث بعد كل مباراة.
2. **LightGBM:** 15 ميزة من الماضي (قوة Kalman، Elo، راحة، أهداف، نقاط، معدّل أهداف الدوري).
3. **المزيج:** متوسط مرجّح في فضاء اللوغ-لوج: LightGBM 0.65 + Kalman 0.35.

النموذج لا يحتاج GPU ولا أسعار مراهنات. التحديث اليومي رخيص: أضف نتائج اليوم، ثم شغّل التنبؤ.

## التركيب
```bash
git clone https://github.com/<USER>/<REPO>.git
cd <REPO>
python3 -m venv .venv
source .venv/bin/activate        # ويندوز: .venv\Scripts\activate
pip install -r requirements.txt
```

## التدريب
```bash
python scripts/train.py --results data/results.csv --cutoff 2026-07-01
```
- `--cutoff` يحدّد آخر تاريخ تدريب. استخدم تاريخًا قبل الموسم الذي تريد اختباره.
- ينتج `artifacts/model.pkl` (غير مرفوع إلى git، أعد توليده بأمر واحد).
- التدريب على 25,121 مباراة، 100 دورة، ثوانٍ قليلة.

## التنبؤ بمباريات قادمة
1. ضع المباريات في `data/fixtures.csv` بالأعمدة: `league,date,home,away`.
2. تأكد أن أسماء الدوريات والأندية مطابقة لتلك الموجودة في `data/results.csv`.
3. شغّل:
```bash
python scripts/predict.py --results data/results.csv --fixtures data/fixtures.csv
```
النتيجة في `predictions.csv`: `p_home, p_draw, p_away, pick, p_pick`.

مهم: `data/results.csv` يجب أن يحتوي **كل** المباريات التي لُعبت حتى اليوم، لأن حالة الفرق تُبنى منه.

## الاختبار بعد انتهاء المباريات
أضف النتائج إلى `data/results.csv` (عمودا `hg,ag`)، ثم:
```bash
python scripts/evaluate.py --pred predictions.csv --results data/results.csv
```

## الدقة المقاسة (خارج العينة)
- 825 مباراة من موسم 2026/27: دقة 53.6%، لوغ-لوس 0.9701.
- عند رفع حد الثقة إلى 0.56: دقة 71.7% على 286 مباراة.
- دوريات أقوى: إيطاليا 59.3%، البرتغال 56.5%. أضعف: إنجلترا 45.6%.
- **حدود النموذج:** ليس أفضل من معيارك (0.9653)، والشرائح 0.40–0.46 و0.54–0.56 غير معايَرة. استخدمه كإشارة مساعدة لا كأساس وحيد.

## بنية المشروع
```
src/model.py        فلتر Kalman + الميزات + المزيج
scripts/train.py    تدريب وحفظ النموذج
scripts/predict.py  تنبؤ لمباريات ملف
scripts/evaluate.py قياس الدقة بعد النتائج
data/results.csv    نتائج تاريخية (2014-08 حتى 2026-12-14)
data/fixtures.csv   مثال: جولة 12–14 ديسمبر 2026 بلا نتائج
```

## النشر على حسابك في GitHub
1. أنشئ مستودعًا فارغًا: github.com/new (بلا README).
2. من مجلد المشروع:
```bash
git init -b main
git add .
git commit -m "Kalman + LightGBM 1X2 model"
git remote add origin https://github.com/<USER>/<REPO>.git
git push -u origin main
```
3. عند طلب كلمة المرور، استخدم Personal Access Token (Settings → Developer settings → Tokens) لا كلمة مرور الحساب.
4. بديل أسهل: `gh auth login` ثم `gh repo create <REPO> --private --source=. --push`.
