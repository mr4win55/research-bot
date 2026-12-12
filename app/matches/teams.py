"""توحيد أسماء الفرق والدوريات إلى الإنجليزية.

الهدف: نفس الفريق يظهر باسم عربي في وصف المنشور وباسم لاتيني في صورة
التذكرة. نطبّع الاثنين إلى اسم إنجليزي واحد حتى يبقى الجدول نظيفاً.

الجدول يدوي ومحدود: أي اسم غير معروف يبقى كما هو ويُعلَّم كحقل يحتاج
مراجعة، ولا نخمّنه أبداً.
"""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from typing import Optional, Tuple

from app.matches import aliases as alias_table
from app.text import norm

# كلمات نزيلها من بداية الاسم قبل المطابقة
_NOISE = (
    "نادي كرة القدم",
    "نادي كرة football",
    "نادي كره القدم",
    "فريق كرة القدم",
    "فريق",
    "نادي",
    "club",
    "football club",
    "fc",
    "cf",
    "sc",
    "ac",
    "as",
    "ss",
    "cd",
    "rc",
)

_PUNCT = re.compile(r"[^\w\u0600-\u06FF ]+")
_SPACES = re.compile(r"\s+")

# كلمات وصل تختلف بين الصيغ: Atlético de Madrid = Atletico Madrid
_CONNECTORS = {"de", "del", "do", "da", "dos", "das", "el", "la", "the", "of"}

# الاسم الإنجليزي الرسمي ← كل الأسماء التي تعني نفس الفريق
_TEAMS = {
    "Real Madrid": ("ريال مدريد", "real madrid", "ريال مدريدى"),
    "Barcelona": ("برشلونة", "برشلونه", "بارسلونا", "barcelona", "barcelone", "fc barcelona"),
    "Atletico Madrid": ("اتلتيكو مدريد", "اتليتيكو مدريد", "atletico madrid", "atlético madrid"),
    "Peru": ("بيرو", "peru", "pérou", "perou"),
    "Panama": ("بنما", "panama", "panamá"),
    "Athletic Bilbao": ("اتلتيك بيلباو", "اتلتيك بلباو", "athletic bilbao", "athletic club"),
    "Real Sociedad": ("ريال سوسيداد", "real sociedad"),
    "Real Betis": ("ريال بيتيس", "betis", "real betis", "real betis balompie", "real betis balompié"),
    "Sevilla": ("اشبيلية", "إشبيلية", "sevilla", "séville", "seville"),
    "Malaga": ("مالقا", "malaga", "málaga"),
    "Basel": ("بازل", "basel", "bâle", "bale"),
    "Sassuolo": ("ساسولو", "sassuolo"),
    "Venezia": ("فينيسيا", "venezia", "unione venezia"),
    "Esteghlal": ("استقلال", "esteghlal"),
    "Neftchi": ("نفتسي", "neftchi", "neftchi baku"),
    "Tractor": ("تراكتور", "tractor", "tractor sazi"),
    "Rodez Aveyron": ("روديز", "rodez aveyron", "rodez"),
    "Valencia": ("فالنسيا", "valencia"),
    "Villarreal": ("فياريال", "villarreal", "فيليازيال"),
    "Rijeka": ("رييكا", "rijeka", "نادي كرة Football رييكا", "نادي كرة football رييكا"),
    "Viborg": ("فيبورغ", "viborg", "نادي كرة Football فيبورغ", "نادي كرة football فيبورغ"),
    "Osasuna": ("اوساسونا", "أوساسونا", "osasuna"),
    "Elche": ("ايلتشي", "إلتشي", "elche"),
    "Cadiz": ("كاديز", "cadiz", "cádiz"),
    "Mallorca": ("مايوركا", "mallorca"),
    "Girona": ("جيرونا", "girona"),
    "Celta Vigo": ("سيلتا فيغو", "celta vigo", "celta"),
    "Getafe": ("خيتافي", "getafe"),
    "Rayo Vallecano": ("رايو فاييكانو", "rayo vallecano"),
    "Alaves": ("الافيس", "deportivo alaves", "alavés"),
    "Las Palmas": ("لاس بالماس", "las palmas"),
    "Espanyol": ("اسبانيول", "espanyol"),
    "Newcastle United": ("نيوكاسل", "نيوكاسل يونايتد", "newcastle", "newcastle united"),
    "Sunderland": ("سندرلاند", "sunderland"),
    "Manchester United": ("مانشستر يونايتد", "manchester united", "man utd"),
    "Manchester City": ("مانشستر سيتي", "manchester city", "man city"),
    "Liverpool": ("ليفربول", "liverpool"),
    "Arsenal": ("ارسنال", "أرسنال", "arsenal", "ارسنال arsenal", "fifa ارسنال arsenal"),
    "Chelsea": ("تشيلسي", "chelsea"),
    "Tottenham Hotspur": ("توتنهام", "tottenham", "tottenham hotspur", "spurs"),
    "Aston Villa": ("استون فيلا", "aston villa"),
    "Brighton": ("برايتون", "brighton", "brighton hove albion"),
    "West Ham United": ("وست هام", "west ham", "west ham united"),
    "Everton": ("ايفرتون", "everton"),
    "Fulham": ("فولهام", "fulham"),
    "Crystal Palace": ("كريستال بالاس", "crystal palace"),
    "Brentford": ("برينتفورد", "brentford"),
    "Wolves": ("ولفرهامبتون", "wolves", "wolverhampton"),
    "Nottingham Forest": ("نوتنغهام فورست", "nottingham forest"),
    "Leicester City": ("ليستر سيتي", "leicester", "leicester city"),
    "Leeds United": ("ليدز يونايتد", "leeds", "leeds united"),
    "Bournemouth": ("بورنموث", "bournemouth", "afc bournemouth"),
    "Burnley": ("بيرنلي", "burnley"),
    "Juventus": ("يوفنتوس", "juventus", "juve"),
    "Udinese": ("اودينيزي", "udinese", "udinese calcio"),
    "Milan": ("ميلان", "ac milan", "milan"),
    "Inter Milan": ("انتر ميلان", "inter", "inter milan", "internazionale"),
    "Napoli": ("نابولي", "napoli", "naples", "ssc naples", "ssc napoli"),
    "Roma": ("روما", "roma", "as roma"),
    "Lazio": ("لاتسيو", "lazio"),
    "Atalanta": ("اتالانتا", "atalanta"),
    "Fiorentina": ("فيورنتينا", "fiorentina"),
    "Bologna": ("بولونيا", "bologna"),
    "Torino": ("تورينو", "torino"),
    "Parma": ("بارما", "parma"),
    "Genoa": ("جنوى", "genoa"),
    "Cagliari": ("كالياري", "cagliari"),
    "Lecce": ("ليتشي", "lecce"),
    "Verona": ("هيلاس فيرونا", "verona", "hellas verona"),
    "Bayern Munich": ("بايرن ميونخ", "بايرن", "bayern", "bayern munich"),
    "Borussia Dortmund": ("بوروسيا دورتموند", "دورتموند", "dortmund", "borussia dortmund"),
    "Borussia Monchengladbach": ("بوروسيا مونشنغلادباخ", "مونشنغلادباخ", "gladbach", "borussia monchengladbach", "borussia mönchengladbach"),
    "RB Leipzig": ("لايبزيغ", "لايبزيج", "leipzig", "rb leipzig", "rasenballsport leipzig"),
    "Bayer Leverkusen": ("باير ليفركوزن", "ليفركوزن", "leverkusen", "bayer leverkusen"),
    "Eintracht Frankfurt": ("اينتراخت فرانكفورت", "frankfurt", "eintracht frankfurt", "انتراخت فرانكفورت"),
    "Union Berlin": ("يونيون برلين", "union berlin"),
    "Wolfsburg": ("فولفسبورغ", "wolfsburg"),
    "Freiburg": ("فرايبورغ", "freiburg"),
    "Stuttgart": ("شتوتغارت", "stuttgart"),
    "Werder Bremen": ("فيردر بريمن", "werder bremen"),
    "Paris Saint-Germain": ("باريس سان جيرمان", "psg", "paris saint germain", "paris sg"),
    "Marseille": ("مارسيليا", "marseille", "olympique marseille"),
    "Lyon": ("ليون", "lyon", "olympique lyonnais"),
    "Monaco": ("موناكو", "monaco", "as monaco"),
    "Lille": ("ليل", "lille", "losc"),
    "Nice": ("نيس", "nice", "ogc nice"),
    "Lens": ("لانس", "lens", "rc lens"),
    "Rennes": ("رين", "rennes", "stade rennais"),
    "Ajax": ("اياكس", "ajax"),
    "PSV Eindhoven": ("ايندهوفن", "psv", "psv eindhoven"),
    "Feyenoord": ("فينورد", "feyenoord"),
    "Twente": ("توينتي", "twente", "fc twente"),
    "Go Ahead Eagles": ("جو اهد ايغلز", "go ahead eagles"),
    "AZ Alkmaar": ("از الكمار", "az alkmaar", "az"),
    "Benfica": ("بنفيكا", "benfica"),
    "Porto": ("بورتو", "porto", "fc porto"),
    "Sporting CP": ("سبورتينغ لشبونة", "سبورتينغ كلوب دي برتغال", "sporting", "sporting cp", "sporting lisbon", "sporting clube de portugal"),
    "Braga": ("براغا", "braga"),
    "Galatasaray": ("غلطة سراي", "galatasaray", "غالاتاساراي"),
    "Fenerbahce": ("فنربخشة", "fenerbahce", "fenerbahçe"),
    "Besiktas": ("بشكتاش", "besiktas", "beşiktaş"),
    "Zamalek": ("الزمالك", "zamalek"),
    "Al Ahly": ("الاهلي", "الأهلي", "al ahly"),
    "Wydad Athletic Club": ("الوداد", "الوداد الرياضي", "wydad", "wydad athletic club"),
    "Raja Casablanca": ("الرجاء", "الرجاء البيضاوي", "raja", "raja casablanca"),
    "Renaissance Zemamra": ("نهضة الزمامرة", "renaissance zemamra", "zemamra"),
    "Como": ("كومو", "como", "calcio como"),
    "AEK Athens": ("أيك أثينا", "ايك اثينا", "aek athens", "aek athènes", "aek athenes", "aek"),
    "Bodo/Glimt": ("بودو غليمت", "بودو-غليمت", "bodo glimt", "bodø/glimt", "bodo-glimt"),
    "Shakhtar Donetsk": ("شاختار دونيتسك", "شاختار", "shakhtar", "shakhtar donetsk"),
    "Slovan Bratislava": ("سلوفان", "سلوفان براتيسلافا", "slovan", "slovan bratislava"),
    "Deportivo Cali": ("ديبورتيفو كالي", "deportivo cali"),
    "Atletico Bucaramanga": ("اتليتيكو بوكارامنغا", "أتلتيكو بوكارامنغا", "atletico bucaramanga"),
    "Nacional": ("ناسيونال", "nacional", "nacional sa"),
    "Once Caldas": ("اونس كالداس", "once caldas", "أولِي كالداس", "أولى كالداس"),
    "Inter Miami": ("إنتر ميامي", "inter miami", "إنتر ميامي إنتري ميامي"),
    "Antofagasta": ("أنتوفاغاستا", "antofagasta"),
    "San Luis": ("سان لويس", "san luis"),
    "Sabah Baku": ("صباح باكو", "sabah baku", "sabah"),
    "Gremio": ("غريميو", "gremio", "grêmio", "gremio porto alegrense"),
    "Vitoria Guimaraes": ("فيتوريا غيماريش", "vitoria guimaraes", "vitória guimarães"),
    "Estoril": ("إستوريل", "estoril", "estoril praia"),
    "Elversberg": ("إلفرسبيرغ", "elversberg", "sv elversberg"),
    "Atletico Nacional": ("اتليتيكو ناسيونال", "أتليتيكو ناسيونال", "atletico nacional"),
    "Santa Fe": ("سانتا في", "santa fe", "independiente santa fe"),
    "America de Cali": ("امريكا كالي", "أمريكا دي كالي", "america de cali"),
    "Millonarios": ("ميلوناريوس", "millonarios"),
    "VfB Stuttgart": ("شتوتغارت", "vfb stuttgart", "stuttgart"),
    "FAR Rabat": ("الجيش الملكي", "far rabat", "as far"),
    "Maghreb de Fes": ("المغرب الفاسي", "maghreb de fes", "mas fes"),
    "RS Berkane": ("النهضة البركانية", "rs berkane", "renaissance berkane"),
    "Moghreb Tetouan": ("المغرب التطواني", "moghreb tetouan"),
    "Olympic Safi": ("اولمبيك اسفي", "olympic safi"),
    "Difaâ El Jadidi": ("الدفاع الجديدي", "difaa el jadidi", "difaâ el jadidi"),
    "Ittihad Tanger": ("اتحاد طنجة", "ittihad tanger"),
    "Hassania Agadir": ("حسنية اكادير", "hassania agadir"),
    "Chabab Mohammedia": ("شباب المحمدية", "chabab mohammedia"),
    "Al Hilal": ("الهلال", "al hilal", "al-hilal", "hilal", "al hilal riyad", "al hilal riyadh", "al-hilal riyad", "al-hilal riyadh"),
    "Al Nassr": ("النصر", "al nassr"),
    "Al Ittihad": ("الاتحاد", "al ittihad", "al-ittihad", "ittihad", "ittihad fc", "al-ittihad jeddah"),
    "Al Ahli Jeddah": ("الاهلي السعودي", "al ahli jeddah"),
    "Abha": ("أبها", "ابها", "abha"),
    "Al Kholood": ("الخلود", "al kholood", "kholood"),
    "Al Wasl": ("الوصل", "al wasl"),
    "Al Ittihad Kalba": ("الاتحاد كلباء", "al ittihad kalba"),
    "Ittihad Kalba": ("الاتحاد كلباء", "al ittihad kalba", "ittihad fc"),
    "Al-Qadisiyah": ("القادسية", "al qadisiyah", "qadisiyah"),
    "Al Shabab": ("الشباب", "al shabab"),
    "Kasimpasa": ("قاسم باشا", "kasimpasa", "kasımpaşa", "قاسمباشا"),
    "Goztepe": ("جوزتيبي", "goztepe", "göztepe", "غوزتيبي"),
    "Internacional": ("إنترناسيونال", "internacional", "sport club internacional", "إنترناسيونال"),
    "Lokomotiva": ("لوكوموتيفا", "lokomotiva"),
    "ASK Voitsberg": ("ask voitsberg",),
    "Academia Dragones": ("academia dragones",),
    "CAR Toros": ("car toros",),
    "Cavalier": ("cavalier",),
    "Cuauhtemoc": ("cuauhtemoc",),
    "Floridsdorfer AC": ("floridsdorfer ac",),
    "Heat de Miami": ("heat de miami",),
    "Humble Lions": ("humble lions",),
    "Iguanas": ("iguanas",),
    "Molynes United": ("molynes united",),
    "Nogoom": ("nogoom",),
    "Orange Sport FSI": ("orange sport fsi",),
    "Pacers de l'Indiana": ("pacers de l'indiana",),
    "Pittsburgh Penguins": ("pittsburgh penguins",),
    "Racing United": ("racing united",),
    "Sharks de San Jose": ("sharks de san jose", "sharks de san josé"),
    "Zorya Luhansk": ("سيونييريوسك", "zorya luhansk"),
    "Italy": ("إيطاليا", "italy", "italia"),
    "Argentina": ("الأرجنتين", "argentina"),
    "Rosario Central": ("روزاريو سنترال", "rosario central"),
    "Pakhtakor": ("باختاكور", "pakhtakor", "pakhtakor tashkent"),
    "Boca Juniors": ("بوكا جونيورز", "boca juniors"),
    "River Plate": ("ريفر بليت", "river plate"),
    "Flamengo": ("فلامنغو", "flamengo"),
    "Palmeiras": ("بالميراس", "palmeiras", "sociedade esportiva palmeiras", "se palmeiras"),
    "Toluca": ("تولوكا", "toluca", "deportivo toluca"),
    "Independiente Medellin": ("إنديبيندينت ميديلين", "انديبيندينت ميديلين", "independiente medellin", "medellin"),
    "Slavia Prague": ("سلافيا براغ", "slavia prague", "slavia"),
    "Al Ain": ("العين", "al ain"),
    "Al Ettifaq": ("الاتفاق", "al ettifaq", "al-ettifaq", "al ettifaq dammam"),
    "Al Shamal": ("الشمال", "al shamal", "al-shamal"),
    "Al-Gharafa": ("الغرافة", "al-gharafa", "al gharafa"),
    "Al-Wehda": ("الوحدة", "al-wehda", "al wehda", "al-wehda mecca"),
    "Almere City": ("المير", "almere city"),
    "Alverca": ("الفيركا", "alverca", "fc alverca"),
    "Club Brugge": ("كلوب بروج", "club brugge", "club bruges"),
    "Como": ("كومو", "como", "como como"),
    "Dinamo Bucuresti": ("دينامو بوخارست", "dinamo bucuresti"),
    "Hajer": ("هاجر", "hajer", "hajer club"),
    "Hibernian": ("هيبرنيان", "hibernian", "هيبيرنيان"),
    "Independiente Petrolero": ("انديبندينتي", "independiente petrolero"),
    "Kazma": ("كاظمة", "kazma"),
    "LASK": ("لاسك", "lask", "lask linz"),
    "Lille": ("ليل", "lille", "lille osc"),
    "Moreirense": ("مورييرينسي", "moreirense"),
    "Otelul Galati": ("أوتيلول", "otelul galati"),
    "Rangers": ("رينجرز", "rangers"),
    "San Luis de Quillota": ("سان لويس", "san luis de quillota"),
    "Shabab Al-Ahli": ("شباب الاهلي", "shabab al-ahli", "shabab al ahli dubai"),
    "Stade de Reims": ("ريمس", "stade de reims", "reims"),
    "The Strongest": ("ذا سترونغيست", "the strongest"),
    "Utrecht": ("أوتريخت", "utrecht", "utrecht ii"),
    "Viking": ("فايكنغ", "viking", "vikings", "فيكينغ"),
    "Cagliari": ("كالياري", "cagliari", "cagliari calcio", "كالياري كالتشيو"),
    "Sassuolo": ("ساسولو", "sassuolo", "sassuolo calcio"),
    "Neftchi": ("نفتسي", "neftchi", "neftchi baku", "neftchi fergana"),
    "Tractor": ("تراكتور", "tractor", "tractor sazi", "tractor tabriz"),
}

_LEAGUES = {
    "La Liga": ("laliga", "la liga", "الليغا", "الدوري الاسباني", "الدوري الإسباني"),
    "Premier League": ("premier league", "الدوري الانجليزي", "الدوري الإنجليزي", "epl"),
    "Serie A": ("serie a", "الدوري الايطالي", "الدوري الإيطالي"),
    "Bundesliga": ("bundesliga", "الدوري الالماني", "الدوري الألماني"),
    "Ligue 1": ("ligue 1", "الدوري الفرنسي"),
    "Eredivisie": ("eredivisie", "الدوري الهولندي"),
    "Primeira Liga": ("primeira liga", "الدوري البرتغالي"),
    "Süper Lig": ("super lig", "süper lig", "الدوري التركي"),
    "Botola": ("botola", "البطولة الوطنية", "الدوري المغربي"),
    "Saudi Pro League": ("saudi pro league", "الدوري السعودي", "roshn"),
    "Egyptian Premier League": ("egyptian premier league", "الدوري المصري"),
    "Champions League": ("champions league", "دوري ابطال اوروبا", "دوري أبطال أوروبا"),
    "Europa League": ("europa league", "الدوري الاوروبي"),
}

_COUNTRIES = {
    "Spain": ("spain", "espagne", "españa", "اسبانيا", "إسبانيا", "بطولة اسبانيا", "بطولة إسبانيا", "الليغا"),
    "England": ("england", "angleterre", "انجلترا", "إنجلترا"),
    "Italy": ("italy", "italie", "italia", "ايطاليا", "إيطاليا"),
    "Germany": ("germany", "allemagne", "deutschland", "المانيا", "ألمانيا"),
    "France": ("france", "فرنسا"),
    "Netherlands": ("netherlands", "pays-bas", "pays bas", "هولندا"),
    "Portugal": ("portugal", "البرتغال"),
    "Turkey": ("turkey", "turquie", "تركيا", "بطولة تركيا"),
    "Chile": ("chile", "chili", "championnat du chili", "championnat d u chili", "championnat du chile"),
    "Scotland": ("scotland", "ecosse", "championnat d ecosse", "championnat d'ecosse"),
    "Jamaica": ("jamaica", "jamaique"),
    "Denmark": ("denmark", "danemark", "بطولة الدنمارك"),
    "Colombia": ("colombia", "colombie", "بطولة كولومبية"),
    "Morocco": ("morocco", "maroc", "المغرب"),
    "Saudi Arabia": ("saudi arabia", "arabie saoudite", "السعودية"),
    "Egypt": ("egypt", "egypte", "مصر"),
    "Qatar": ("qatar", "قطر"),
    "UAE": ("uae", "emirates", "الامارات"),
    "USA": ("usa", "united states", "الولايات المتحدة"),
    "Brazil": ("brazil", "bresil", "البرازيل"),
    "Argentina": ("argentina", "الارجنتين"),
}

_ALIAS_INDEX = {}


def _fold(text: str) -> str:
    """يزيل الحركات اللاتينية: Atlético ← Atletico."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _key(name: str) -> str:
    """يطبّع اسماً للمقارنة (نفس مفتاح جدول الأسماء المستعارة)."""
    return alias_table.alias_key(name)


def _build_index() -> None:
    """يبني فهرس الأسماء مرة واحدة."""
    if _ALIAS_INDEX:
        return
    for canonical, aliases in _TEAMS.items():
        _ALIAS_INDEX[_key(canonical)] = canonical
        for alias in aliases:
            key = _key(alias)
            if key:
                _ALIAS_INDEX[key] = canonical


def _fuzzy_lookup(key: str) -> Optional[str]:
    """يقترح أقرب اسم فريق معروف لقراءة OCR مشوّهة، بحذر شديد.

    يقبل فقط: حروف لاتينية، 3 كلمات أو أقل، فروق حرف واحد في الطول، نفس
    الحرف الأول، تشابه 0.80 أو أكثر، وأفضل مرشح بفارق واضح عن الثاني.
    هذا يصلح «OSRISUNA» ← «Osasuna» ويرفض دمج فرق مختلفة.
    """
    if len(key) < 6 or not re.fullmatch(r"[a-z ]+", key):
        return None
    words = key.split()
    if not 1 <= len(words) <= 3:
        return None
    best: dict = {}
    for candidate, canonical in _ALIAS_INDEX.items():
        if candidate == key or candidate[:1] != key[:1]:
            continue
        if len(candidate.split()) != len(words) or abs(len(candidate) - len(key)) > 1:
            continue
        ratio = SequenceMatcher(None, key, candidate).ratio()
        if ratio > best.get(canonical, 0.0):
            best[canonical] = ratio
    if not best:
        return None
    ranked = sorted(best.items(), key=lambda item: item[1], reverse=True)
    top_name, top_ratio = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else 0.0
    if top_ratio >= 0.80 and top_ratio - second >= 0.03:
        return top_name
    return None


def canonical_team(name: str) -> Tuple[str, bool]:
    """يعيد ``(الاسم الإنجليزي، هل هو معروف في القاموس)``.

    الاسم غير المعروف يبقى كما هو بعد تنظيف بسيط، ويُعلَّم للمراجعة.
    """
    _build_index()
    key = _key(name)
    if not key:
        return "", False
    # المصدر الأول: بذرة aliases.json ثم تجاوزات جدول aliases في matches.db
    record = alias_table.resolve("team", name)
    if record is not None:
        return record.name, True
    hit = _ALIAS_INDEX.get(key)
    if hit:
        return hit, True
    # محاولة مطابقة بدون لاحقة المدينة أو "United"
    for suffix in (" united", " city", " fc", " cf", " club"):
        if key.endswith(suffix) and key[: -len(suffix)] in _ALIAS_INDEX:
            return _ALIAS_INDEX[key[: -len(suffix)]], True
    # قراءة OCR مشوّهة لاسم معروف (OSRISUNA ← Osasuna)
    for candidate in (key, key[: -3] if key.endswith(" cf") else ""):
        fuzzy = _fuzzy_lookup(candidate)
        if fuzzy:
            return fuzzy, True
    # حروف لاتينية: نعيد صيغة مرتبة بأحرف كبيرة
    if re.search(r"[A-Za-z]", name or ""):
        return _SPACES.sub(" ", (name or "").strip()), False
    return _SPACES.sub(" ", (name or "").strip()), False


def name_key(name: str) -> str:
    """مفتاح مقارنة اسم الفريق بعد التوحيد وتفكيك الحركات."""
    canonical, _known = canonical_team(name)
    return _key(canonical or name)


def same_team(first: str, second: str) -> bool:
    """هل الاسمان لنفس الفريق ولو اختلفت الصيغة؟"""
    a, b = name_key(first), name_key(second)
    if not a or not b:
        return False
    if a == b:
        return True
    # فريقان معروفان مختلفان لا يُدمجان (Milan ≠ Inter Milan)
    from app.matches.teams import canonical_team

    ca, ka = canonical_team(first)
    cb, kb = canonical_team(second)
    if ka and kb and ca != cb:
        return False
    a_words, b_words = a.split(), b.split()
    # اسم داخل اسم فقط عندما يكون الاسم الأقصر من كلمتين أو أكثر،
    # حتى لا يُدمج Milan داخل Inter Milan
    if len(a_words) >= 2 and (set(a_words) <= set(b_words) or set(b_words) <= set(a_words)):
        return True
    from difflib import SequenceMatcher

    return SequenceMatcher(None, a, b).ratio() >= 0.87


def canonical_country(name: str) -> str:
    """يوحّد اسم البلد (Espagne/Spain/إسبانيا) إلى الإنجليزية."""
    key = _key(name)
    if not key:
        return ""
    record = alias_table.resolve("country", name)
    if record is not None:
        return record.name
    for canonical, aliases in _COUNTRIES.items():
        if key == _key(canonical) or key in {_key(a) for a in aliases}:
            return canonical
    return (name or "").strip()


def canonical_league(name: str) -> str:
    """يوحّد اسم الدوري (LaLiga/La Liga/الليغا)."""
    key = _key(name)
    if not key:
        return ""
    record = alias_table.resolve("league", name)
    if record is not None:
        return record.name
    for canonical, aliases in _LEAGUES.items():
        if key == _key(canonical) or key in {_key(a) for a in aliases}:
            return canonical
    return (name or "").strip()


def league_label(country: str, league: str) -> str:
    """يجمع البلد والدوري في وسم واحد قصير."""
    country = canonical_country(country)
    league = canonical_league(league)
    if league and country:
        return f"{league} ({country})"
    return league or country


def team_aliases(name: str) -> Tuple[str, ...]:
    """يعيد كل صيغ اسم الفريق (عربية ولاتينية) للمطابقة في نص عربي."""
    _build_index()
    canonical, _known = canonical_team(name)
    found = list(alias_table.aliases_for("team", canonical or name))
    for key, value in _TEAMS.items():
        if value == canonical or key == canonical:
            found.extend(_TEAMS[key])
            break
    return tuple(dict.fromkeys(a.lower() for a in found if a))


def known_team(name: str) -> Optional[str]:
    """يعيد الاسم الإنجليزي إن كان الفريق في القاموس، وإلا ``None``."""
    canonical, known = canonical_team(name)
    return canonical if known else None


__all__ = [
    "canonical_team",
    "canonical_country",
    "name_key",
    "same_team",
    "canonical_league",
    "league_label",
    "known_team",
    "team_aliases",
]
_TEAM_COUNTRY = {
    'ASK Voitsberg': "Championnat d'Autriche",
    'Al-Wehda': 'Saudi Arabia',
    'Almere City': 'Netherlands',
    'Alverca': 'Portugal',
    'Antofagasta': 'CHAMPIONNAT DU CHILI',
    'Arsenal': 'England',
    'Athletic Bilbao': 'Spain',
    'Atletico Madrid': 'Spain',
    'Boca Juniors': 'Argentina',
    'Cagliari': 'Italy',
    'Cavalier': 'Jamaique',
    'Deportivo Cali': 'Championnat de Colombie',
    'Dinamo Bucuresti': 'Romania',
    'Elche': 'Spain',
    'Elversberg': 'Germany',
    'Estoril': 'Portugal',
    'Fiorentina': 'Italy',
    'Floridsdorfer AC': "Championnat d'Autriche",
    'Go Ahead Eagles': 'Netherlands',
    'Goztepe': 'بطولة تركيا',
    'Gremio': 'Brazil',
    'Hajer': 'Saudi Arabia',
    'Hibernian': "CHAMPIONNAT D'ÉCOSSE",
    'Humble Lions': 'Jamaica',
    'Independiente Petrolero': 'Bolivia',
    'Juventus': 'Italy',
    'Kasimpasa': 'بطولة تركيا',
    'Malaga': "CHAMPIONNAT D'ÉCOSSE",
    'Milan': 'Italy',
    'Millonarios': 'Championnat de Colombie',
    'Molynes United': 'Jamaica',
    'Moreirense': 'Portugal',
    'Nacional': 'Colombia',
    'Newcastle United': 'England',
    'Nogoom': 'Egypt',
    'Once Caldas': 'Colombia',
    'Orange Sport FSI': 'Egypt',
    'Osasuna': 'Spain',
    'Otelul Galati': 'Romania',
    'Palmeiras': 'Brazil',
    'Parma': 'Italy',
    'Pittsburgh Penguins': 'Spain',
    'Racing United': 'Jamaique',
    'Rangers': "CHAMPIONNAT D'ÉCOSSE",
    'Real Betis': 'Spain',
    'Real Madrid': 'Spain',
    'Rodez Aveyron': 'France',
    'Rosario Central': 'Argentina',
    'San Luis de Quillota': 'CHAMPIONNAT DU CHILI',
    'Sassuolo': 'Italy',
    'Sevilla': "CHAMPIONNAT D'ÉCOSSE",
    'Sharks de San Jose': 'Spain',
    'Stade de Reims': 'France',
    'Sunderland': 'England',
    'The Strongest': 'Bolivia',
    'Tottenham Hotspur': 'England',
    'Twente': 'Netherlands',
    'Udinese': 'Italy',
    'Utrecht': 'Netherlands',
    'Venezia': 'Italy',
    'VfB Stuttgart': 'Germany',
    'Viborg': 'بطولة الدنمارك',
    'Vitoria Guimaraes': 'Portugal',
    'Zorya Luhansk': 'بطولة الدنمارك',
}

_TEAM_LEAGUE = {
    'ASK Voitsberg': 'Deuxi',
    'Al-Wehda': 'Division 1',
    'Almere City': 'Eerste Divisie',
    'Alverca': 'Primeira Liga',
    'Antofagasta': 'PRIMERA B',
    'Arsenal': 'Premier League',
    'Athletic Bilbao': 'La Liga',
    'Atletico Madrid': 'La Liga',
    'Boca Juniors': 'Primera Division',
    'Cagliari': 'Serie A',
    'Cavalier': 'Premi',
    'Deportivo Cali': 'Categoria Primera A',
    'Dinamo Bucuresti': 'Liga 1',
    'Elche': 'La Liga',
    'Elversberg': 'Bundesliga',
    'Estoril': 'Primeira Liga',
    'Fiorentina': 'Serie A',
    'Floridsdorfer AC': 'Deuxi',
    'Go Ahead Eagles': 'Eredivisie',
    'Goztepe': 'دوري السوبر',
    'Gremio': 'Copa do Brasil',
    'Hajer': 'Division 1',
    'Hibernian': 'PREMI',
    'Humble Lions': 'National Premier League',
    'Independiente Petrolero': 'Primera Division',
    'Juventus': 'Serie A',
    'Kasimpasa': 'دوري السوبر',
    'Malaga': 'PREMI',
    'Milan': 'Serie A',
    'Millonarios': 'Categoria Primera A',
    'Molynes United': 'National Premier League',
    'Moreirense': 'Primeira Liga',
    'Nacional': 'Categoria Primera A',
    'Newcastle United': 'Premier League',
    'Nogoom': 'Second Division B',
    'Once Caldas': 'Categoria Primera A',
    'Orange Sport FSI': 'Second Division B',
    'Osasuna': 'La Liga',
    'Otelul Galati': 'Liga 1',
    'Palmeiras': 'Copa do Brasil',
    'Parma': 'Serie A',
    'Pittsburgh Penguins': 'La Liga',
    'Racing United': 'Premi',
    'Rangers': 'PREMI',
    'Real Betis': 'La Liga',
    'Real Madrid': 'La Liga',
    'Rodez Aveyron': 'Ligue 2',
    'Rosario Central': 'Primera Division',
    'San Luis de Quillota': 'PRIMERA B',
    'Sassuolo': 'Serie A',
    'Sevilla': 'PREMI',
    'Sharks de San Jose': 'La Liga',
    'Stade de Reims': 'Ligue 2',
    'Sunderland': 'Premier League',
    'The Strongest': 'Primera Division',
    'Tottenham Hotspur': 'Premier League',
    'Twente': 'Eredivisie',
    'Udinese': 'Serie A',
    'Utrecht': 'Eerste Divisie',
    'Venezia': 'Serie A',
    'VfB Stuttgart': 'Bundesliga',
    'Viborg': 'دوري السوبر',
    'Vitoria Guimaraes': 'Primeira Liga',
    'Zorya Luhansk': 'دوري السوبر',
}

def infer_country_league(home: str, away: str) -> Tuple[str, str]:
    """يستنتج (البلد، الدوري) من خريطة الفرق (بلا بحث).

    يُستخدم في التحليل و /fill. يعيد ("","") إن لم يكن هناك تطابق.
    """
    home_c = canonical_country(_TEAM_COUNTRY.get(home, ""))
    home_l = canonical_league(_TEAM_LEAGUE.get(home, ""))
    away_c = canonical_country(_TEAM_COUNTRY.get(away, ""))
    away_l = canonical_league(_TEAM_LEAGUE.get(away, ""))
    # إذا اتفق الفريقان → استخدم القيمة المشتركة
    # Conservative: only fill when both teams are known and agree.
    if home in _TEAM_COUNTRY and away in _TEAM_COUNTRY:
        country = home_c if home_c == away_c else ""
    else:
        country = ""
    if home in _TEAM_LEAGUE and away in _TEAM_LEAGUE:
        league = home_l if home_l == away_l else ""
    else:
        league = ""
    return country, league


