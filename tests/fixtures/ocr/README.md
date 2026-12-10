# صور اختبار OCR

- `ticket-01.png` و`ticket-02.png`: صورتان **اصطناعيتان** بخط بسيط وكبير،
  للتحقق من أن أداة القياس تعمل من البداية للنهاية فقط. ليستا دليلاً على
  دقة OCR على صور القنوات الحقيقية.
- `reference.jsonl`: الحقول الصحيحة لكل صورة (من نص الصورة نفسه).

## إضافة صور حقيقية

1. ضع الصور في هذا المجلد (أو أي مجلد آخر).
2. أضف سطراً لكل صورة في `reference.jsonl` (أو ملف مرجعي جديد):

```json
{"image": "real-01.jpg", "expected": {"date": "2026-12-06", "time": "20:00",
  "league": "La Liga", "home": "Real Madrid", "away": "Barcelona",
  "pick": "1", "odds": "1.85"}}
```

3. شغّل الأداة:

```bash
python scripts/eval_ocr.py --images tests/fixtures/ocr --ref tests/fixtures/ocr/reference.jsonl
```

كل حقل في `expected` اختياري: الحقل الغائب لا يُحسب في الدقة.
