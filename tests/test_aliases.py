"""اختبارات جدول الأسماء المستعارة للفرق والدوريات والبلدان."""

from __future__ import annotations

import json

from app.config import Settings
from app.matches import aliases as alias_table
from app.matches.store import MatchStore
from app.matches.teams import (
    canonical_country,
    canonical_league,
    canonical_team,
    name_key,
    same_team,
)


def test_arabic_latin_and_short_forms_are_one_team() -> None:
    """«ريال مدريد» و«Real Madrid» و«ريال» فريق واحد."""
    assert canonical_team("ريال مدريد")[0] == "Real Madrid"
    assert canonical_team("Real Madrid")[0] == "Real Madrid"
    assert canonical_team("ريال")[0] == "Real Madrid"
    assert canonical_team("real  madrid")[0] == "Real Madrid"
    assert canonical_team("الريال")[0] == "Real Madrid"
    assert name_key("ريال مدريد") == name_key("Real Madrid") == name_key("ريال")
    assert same_team("ريال", "Real Madrid")


def test_common_misspellings_and_connectors() -> None:
    """التهجئات البديلة والأخطاء الشائعة وأدوات الوصل."""
    assert canonical_team("برشلونه")[0] == "Barcelona"
    assert canonical_team("برسا")[0] == "Barcelona"
    assert canonical_team("Atlético de Madrid")[0] == "Atletico Madrid"
    assert canonical_team("نادي كرة القدم أتلتيك بيلباو")[0] == "Athletic Bilbao"
    assert canonical_team("بايرن ميونيخ")[0] == "Bayern Munich"
    assert canonical_team("باريس")[0] == "Paris Saint-Germain"


def test_leagues_and_countries_are_unified() -> None:
    """الدوري والبلد يُوحّدان من العربية والفرنسية والإنجليزية."""
    assert canonical_league("LaLiga") == "La Liga"
    assert canonical_league("الليغا") == "La Liga"
    assert canonical_league("الدوري الإنجليزي") == "Premier League"
    assert canonical_country("Espagne") == "Spain"
    assert canonical_country("إسبانيا") == "Spain"


def test_seed_file_has_ids_and_aliases() -> None:
    """ملف البذرة داخل الحزمة فيه معرّفات ثابتة وتهجئات."""
    raw = json.loads(alias_table.SEED_PATH.read_text(encoding="utf-8"))
    teams = {item["name"]: item for item in raw["teams"]}
    assert teams["Real Madrid"]["id"] == "real-madrid"
    assert "ريال" in teams["Real Madrid"]["aliases"]
    assert len(teams) >= 150
    assert all(item.get("id") and item.get("name") for item in raw["teams"])


def test_db_alias_override_without_code_change(settings: Settings) -> None:
    """إضافة اسم من قاعدة البيانات تعمل فوراً وتسبق البذرة."""
    store = MatchStore(settings)
    try:
        assert canonical_team("نادي تجريبي")[1] is False
        store.set_alias("team", "نادي تجريبي", "Test United", "test-united")
        assert canonical_team("نادي تجريبي")[0] == "Test United"
        assert canonical_team("Test United")[0] == "Test United"
        # التعديل يستبدل الصف نفسه (لا تكرار)
        store.set_alias("team", "نادي تجريبي", "Test City")
        assert canonical_team("نادي تجريبي")[0] == "Test City"
        rows = store.alias_rows()
        assert len(rows) == 1 and rows[0]["canonical"] == "Test City"
    finally:
        store.close()
        alias_table.set_db_path("")


def test_alias_override_beats_seed(settings: Settings) -> None:
    """تجاوز القاعدة يغلب ملف البذرة لنفس المفتاح."""
    store = MatchStore(settings)
    try:
        store.set_alias("team", "ريال مدريد", "Real Madrid Castilla")
        assert canonical_team("ريال مدريد")[0] == "Real Madrid Castilla"
        # بقية الأسماء لا تتأثر
        assert canonical_team("برشلونة")[0] == "Barcelona"
    finally:
        store.close()
        alias_table.set_db_path("")
        alias_table.reload()


def test_unknown_team_is_not_invented() -> None:
    """الاسم غير المعروف يبقى كما هو ويُعلَّم غير مؤكد."""
    canonical, known = canonical_team("نادي خيالي 2030")
    assert known is False
    assert canonical == "نادي خيالي 2030"
