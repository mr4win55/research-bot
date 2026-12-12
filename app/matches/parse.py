"""استخراج التذاكر من نص الأرشيف.

المدخل رسالتان في رسالة واحدة غالباً:

* وصف عربي فيه التوقع وأكواد الكوبون والبرومو (إعلان).
* نص مستخرج من صورة التذكرة فيه التاريخ والدوري والفريقان والأودد.

نستخرج الحقول من الاثنين، ونطرح كل ما ليس تذكرة: الأكواد، روابط التسجيل،
البونص، وعبارات الدعاية. العمل محلي بالكامل بلا أي استدعاء خارجي.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from app.matches.model import Ticket
from app.matches.teams import (
    canonical_country,
    canonical_league,
    canonical_team,
    infer_country_league,
    team_aliases,
)

# ------------------------------------------------------------------ أنماط

_MONTHS = {
    "janv": 1, "jan": 1, "fevr": 2, "févr": 2, "feb": 2, "mars": 3, "mar": 3,
    "avr": 4, "avril": 4, "apr": 4, "mai": 5, "may": 5, "juin": 6, "jun": 6,
    "juil": 7, "juillet": 7, "jul": 7, "aout": 8, "août": 8, "aug": 8,
    "sept": 9, "sep": 9, "oct": 10, "nov": 11, "dec": 12, "déc": 12,
}

_DATE_NUM = re.compile(r"(\d{1,2})\s*[./-]\s*(\d{1,2})\s*[./-]\s*(\d{4})\s*(?:\(([^)\n]{1,12})\))?")
_DATE_FR = re.compile(r"(\d{1,2})\s+([A-Za-zéûôàèÉ]{3,10})\.?\s+(\d{4})\s*(?:\(([^)\n]{1,12})\))?")
_TIME = re.compile(r"(\d{1,2}[:.]\d{2})\s*(AM|PM|am|pm|م|ص)?", re.U)

_LEAGUE = re.compile(
    r"(Football|Soccer|كرة\s*القدم)\s*[.٫:|\-]\s*([^.٫:\n|\-]{2,30}?)\s*[.٫:|\-]\s*([A-Za-z\u0600-\u06FF0-9 '\-]{3,45})",
    re.I,
)
_LETTER = r"A-Za-zÀ-ÿ\u0600-\u06FF"
# الأرقام مسموحة في أسماء الفرق (U19، 1899)، والفصل بمسافة نفس السطر فقط
# حتى لا يُختار فريق من سطر آخر عند وجود VS في سطر وحده.
_VS = re.compile(
    rf"([{_LETTER}0-9][{_LETTER}0-9 .'’\-]{{1,34}}?)[ \t]+(?:VS|vs|Vs|ضد)[ \t]+"
    rf"([{_LETTER}0-9][{_LETTER}0-9 .'’\-]{{1,34}})"
)
_SCORE_LINE = re.compile(
    rf"^\s*([{_LETTER}][{_LETTER} .'’\-]{{1,34}}?)\s+"
    rf"(\d{{1,2}})\s*[:：]\s*(\d{{1,2}})\s+"
    rf"([{_LETTER}][{_LETTER} .'’\-]{{1,34}})\s*$"
)
_ODDS_EXPLICIT = re.compile(
    r"(?:Cotes?|Cote|Odds?|الفرص|فرص|الأودد|اودد)\s*[:：]?\s*([0-9]{1,2}[.,][0-9]{1,2})", re.I
)
_DECIMAL = re.compile(r"(?<!\d)([1-9]\d?[.,]\d{1,3})(?!\d)")
_MARKET_LINE = re.compile(
    r"(Total|Handicap|1X2|Double Chance|Double|Both teams|BTTS|Over|Under|Moins de|Plus de|"
    r"More than|Less than|مجموع|أكثر من|اقل من|أقل من|اكثر من|فارق|تعادل|كلا الفريقين)",
    re.I,
)
_SCORE_TAIL = re.compile(r"\s*\(?\d{1,2}\s*[:：]\s*\d{1,2}\)?\s*$")
# سطر يحمل "VS" وحده بين اسمي الفريقين (OCR يفصل الأعمدة)
_VS_ALONE = re.compile(r"^\s*(?:VS|vs|Vs|ضد)\s*$")
# سطر نتيجة في آخره اسم الفريق الأول فقط، والثاني في السطر التالي
_SCORE_HEAD = re.compile(
    rf"^\s*([{_LETTER}][{_LETTER} .'’\-]{{1,34}}?)\s+\d{{1,2}}\s*[:：]\s*\d{{1,2}}\s*$"
)
# سطور ليست أسماء فرق: أودد، رهان، حالة، وقت
_NOT_TEAM = re.compile(
    r"^\s*(?:Odds?|Cotes?|Bet|Stake|Potential|Returns?|Status|time elapsed|الفرص|الرهان)",
    re.I,
)

# عبارات الإعلان التي تُحذف قبل الاستخراج
_AD_PHRASES = (
    "كود", "كوبون", "coupon", "code", "برومو", "promo", "بونص", "بونيص", "bonus",
    "رابط التسجيل", "رابط تحميل", "تسجل", "تسجيل", "ايداع", "إيداع", "deposit",
    "تحميل", "اندرويد", "أندرويد", "ايفون", "آيفون", "android", "iphone",
    "سجل الان", "سجل الآن", "register", "المكافأة", "هدية", "هديه",
)

_COUNTRY_HINT = re.compile(
    r"(Espagne|Spain|España|Angleterre|England|Italie|Italy|Italia|Allemagne|Germany|"
    r"France|Pays-Bas|Netherlands|Portugal|Turquie|Turkey|Maroc|Morocco|Egypt|Egypte|"
    r"Saudi|Qatar|Emirates|USA|Brazil|Argentina|Belgique|Belgium|Ecosse|Scotland|"
    r"اسبانيا|إسبانيا|انجلترا|إنجلترا|ايطاليا|إيطاليا|المانيا|ألمانيا|فرنسا|هولندا|"
    r"المغرب|مصر|السعودية)",
    re.I,
)


def _clean(text: str) -> str:
    """يوحّد المسافات ويقصّ النص."""
    return re.sub(r"\s+", " ", (text or "")).strip()


def _is_ad(line: str) -> bool:
    """هل السطر إعلان أو كود أو رابط؟"""
    low = line.lower()
    if any(phrase in low for phrase in _AD_PHRASES):
        return True
    if re.search(r"https?://|t\.me/|@\w{4,}", low):
        return True
    # كود كوبون قصير من حروف وأرقام لاتينية فقط
    if re.fullmatch(r"[A-Z0-9]{4,7}", line.strip()):
        return True
    return False


def _odds(value: str) -> str:
    """يوحّد الأودد إلى صيغة ``1.90``."""
    raw = (value or "").replace(",", ".").strip()
    try:
        number = float(raw)
    except ValueError:
        return ""
    if not 1.01 <= number <= 60:
        return ""
    return f"{number:.2f}"


def _time(value: Optional[str]) -> str:
    """ينسّق الوقت إلى 24 ساعة، ويحوّل ص/م (AM/PM) بشكل صحيح.

    «05:15 م» تصبح 17:15 وليست 05:15، و«12:30 ص» تصبح 00:30،
    و«12:30 م» تبقى 12:30. الفاصل يقبل النقطة أو النقطتين.
    """
    if not value:
        return ""
    text = value.replace(".", ":").strip()
    match = re.fullmatch(r"(\d{1,2}):(\d{2})\s*(AM|PM|am|pm|ص|م)?", text)
    if not match:
        return ""
    hour, minute = int(match.group(1)), int(match.group(2))
    meridiem = (match.group(3) or "").lower()
    if meridiem in ("م", "pm"):
        if hour < 12:
            hour += 12
    elif meridiem in ("ص", "am"):
        if hour == 12:
            hour = 0
    if hour > 23 or minute > 59:
        return ""
    return f"{hour:02d}:{minute:02d}"


def _find_date(text: str) -> List[Tuple[int, int, str, str]]:
    """يعيد كل تواريخ النص: ``(بداية، نهاية، تاريخ ISO، وقت)``."""
    found: List[Tuple[int, int, str, str]] = []
    for match in _DATE_NUM.finditer(text):
        day, month, year = int(match.group(1)), int(match.group(2)), int(match.group(3))
        if not (1 <= month <= 12 and 1 <= day <= 31):
            continue
        found.append((match.start(), match.end(), f"{year:04d}-{month:02d}-{day:02d}", _time(match.group(4))))
    for match in _DATE_FR.finditer(text):
        month = _MONTHS.get(match.group(2).lower()[:4])
        if not month:
            continue
        found.append((
            match.start(), match.end(),
            f"{int(match.group(3)):04d}-{month:02d}-{int(match.group(1)):02d}",
            _time(match.group(4)),
        ))
    found.sort(key=lambda item: item[0])
    return found


def _parse_market(line: str) -> Tuple[str, str, str]:
    """يحوّل سطر السوق إلى ``(السوق، التوقع الموحّد، الأودد)``."""
    text = _clean(line)
    lowered = text.lower()
    odds = ""
    numbers = _odds_numbers(text)
    if numbers:
        odds = _odds(numbers[-1])

    pick = ""
    market = ""
    limit = ""
    total = re.search(r"\(\s*(\d(?:[.,]\d)?)\s*\)", text) or re.search(
        r"(?:Total|مجموع|Handicap)[^\d]{0,10}(\d(?:[.,]\d)?)", text, re.I
    )
    if "handicap" in lowered or "فارق" in lowered:
        market = "AH"
        side = re.search(r"\b([12])\b", text)
        sign = re.search(r"\(([-+]?\d(?:[.,]\d)?)\)", text)
        if side:
            pick = f"AH{side.group(1)}"
        if sign:
            pick += f" {sign.group(1).replace(',', '.')}"
    elif "نتيجة صحيحة" in text or "correct score" in lowered or "score exact" in lowered:
        market = "CS"
        cs = re.search(r"(\d)\s*[-:]\s*(\d)", text)
        if cs:
            pick = f"CS {cs.group(1)}-{cs.group(2)}"
    elif "double" in lowered:
        market = "DC"
        dc = re.search(r"\b(1X|X2|12)\b", text, re.I)
        pick = f"DC{dc.group(1).upper()}" if dc else "DC"
    elif "both" in lowered or "btts" in lowered or "كلا الفريقين" in text:
        market = "BTTS"
        pick = "BTTS"
    elif any(word in lowered for word in ("total", "over", "under", "moins", "plus")) or any(
        word in text for word in ("مجموع", "أكثر من", "اقل من", "أقل من", "اكثر من")
    ):
        market = "TOTAL"
        if total:
            limit = total.group(1).replace(",", ".")
        under = any(word in lowered for word in ("under", "moins", "less")) or any(
            word in text for word in ("أقل من", "اقل من")
        )
        over = any(word in lowered for word in ("over", "plus", "more")) or any(
            word in text for word in ("أكثر من", "اكثر من")
        )
        if limit and under:
            pick = f"U{limit}"
        elif limit and over:
            pick = f"O{limit}"
        elif under:
            pick = "U"
        elif over:
            pick = "O"
    elif "1x2" in lowered:
        market = "1X2"
        side = re.search(r"\b(V?[12X])\b", text.replace("1X2", " "))
        if side:
            value = side.group(1).upper().replace("V", "")
            pick = value
    elif "تعادل" in text:
        market = "1X2"
        pick = "X"
    elif re.search(r"فوز|تربح|يفوز|win", text, re.I):
        market = "1X2"
        pick = ""
    if not market:
        market = "OTHER"
    return market, pick, odds


def _odds_numbers(text: str) -> List[str]:
    """أرقام الأودد في سطر: نتجاهل ما بين قوسين لأنه خط السوق (Over 2.5) لا أودد."""
    return _DECIMAL.findall(re.sub(r"\([^)]*\)", " ", text or ""))


def _is_team_line(line: str) -> bool:
    """هل يصلح السطر اسماً لفريق (لا تاريخ ولا سوق ولا أودد)؟"""
    clean = line.strip()
    if not clean or len(clean) > 45:
        return False
    if _is_ad(clean) or _VS_ALONE.match(clean) or _find_date(clean):
        return False
    if _MARKET_LINE.search(clean) or _NOT_TEAM.match(clean):
        return False
    if "$" in clean or ":" in clean or "：" in clean:
        return False
    return bool(re.search(rf"[{_LETTER}]", clean))


def _team_block(lines: Sequence[str], index: int, step: int) -> str:
    """يجمع اسم فريق من سطر أو سطرين متجاورين (اسم مقطوع عبر سطرين)."""
    parts: List[str] = []
    cursor = index + step
    while 0 <= cursor < len(lines) and len(parts) < 3:
        line = lines[cursor]
        if not line.strip():
            if parts:
                break
            cursor += step
            continue
        if not _is_team_line(line):
            break
        parts.append(_clean(line))
        cursor += step
    if step < 0:
        parts.reverse()
    return " ".join(parts).strip(" .-")


def _teams_around_vs_line(text: str) -> Tuple[str, str]:
    """يستخرج الفريقين عندما يكون ``VS`` في سطر وحده."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if not _VS_ALONE.match(line):
            continue
        home = _team_block(lines, index, -1)
        away = _team_block(lines, index, 1)
        if home and away:
            return home, away
    return "", ""


def _teams_from_score_split(text: str) -> Tuple[str, str]:
    """يستخرج الفريقين عندما تكون النتيجة في سطر والاسم الثاني في التالي."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        head = _SCORE_HEAD.match(line)
        if not head:
            continue
        home = _clean(head.group(1)).strip(" .-")
        away = _team_block(lines, index, 1)
        if home and away:
            return home, away
    return "", ""


def _teams_from_text(text: str) -> Tuple[str, str]:
    """يستخرج الفريقين من نص يحتوي ``VS`` أو سطر نتيجة."""
    match = _VS.search(text)
    if match:
        home = _clean(match.group(1)).strip(" .-")
        away = _clean(match.group(2)).strip(" .-")
        # إزالة بادئة "FIFA" وترتيبات الفرق
        home = re.sub(r"^\s*FIFA\s*", "", home, flags=re.I).strip(" .-")
        away = re.sub(r"^\s*FIFA\s*", "", away, flags=re.I).strip(" .-")
        # OCR يدمج عمودين أحياناً: "A VS B A VS B"
        away = re.split(r"\s+(?:VS|vs|Vs|ضد)\b", away)[0].strip(" .-")
        if home and away.startswith(home):
            away = away[len(home) :].strip(" .-")
        # إزالة تكرار اسم الفريق الأصلي في نهاية away (عمود مدمج)
        if home and home in away:
            away = away.split(home)[0].strip(" .-")
        if home and away and not _is_ad(home):
            return home, away
    home, away = _teams_around_vs_line(text)
    if home and away:
        return home, away
    best: Tuple[int, int, str, str] = (-1, -1, "", "")
    for line in text.splitlines():
        score = _SCORE_LINE.match(line.strip())
        if not score:
            continue
        home = _clean(score.group(1)).strip(" .-")
        away = _clean(score.group(4)).strip(" .-")
        if not home or not away or _is_ad(home) or _is_ad(away):
            continue
        # الأفضل هو السطر الذي يقع قبل سطر السوق
        if score.start() > best[0]:
            best = (score.start(), score.end(), home, away)
    if best[2]:
        return best[2], best[3]
    return _teams_from_score_split(text)


_LEAGUE_COUNTRY = {
    "Bundesliga": "Germany", "Categoria Primera A": "Colombia",
    "Copa do Brasil": "Brazil", "Eerste Divisie": "Netherlands",
    "Eredivisie": "Netherlands", "La Liga": "Spain",
    "Liga 1": "Romania", "Ligue 2": "France",
    "National Premier League": "Jamaica", "Premier League": "England",
    "Primeira Liga": "Portugal", "Primera B": "Chile",
    "Primera Division": "Bolivia", "Second Division B": "Egypt",
    "Serie A": "Italy", "دوري السوبر": "Turkey",
}

def _league_of(segment: str, before: str) -> Tuple[str, str]:
    """يعيد ``(البلد، الدوري)`` من المقطع أو من السطر الذي قبله مباشرة.

    ``before`` مرفوض إذا كان فيه تاريخ آخر، لأن ذلك يعني أنه يخص مباراة
    سابقة في نفس التذكرة، وهو سبب أخطاء الدوري.
    """
    sources = [segment]
    if before and not _find_date(before):
        sources.append(before)
    for source in sources:
        match = _LEAGUE.search(source)
        if match:
            country = canonical_country(_clean(match.group(2)))
            league = canonical_league(_clean(match.group(3)))
            if not country and league:
                country = canonical_country(_LEAGUE_COUNTRY.get(league, ""))
            return country, league
    # محاولة: تلميح بلد متبوعاً بدوري في السطر التالي
    hint = _COUNTRY_HINT.search(segment)
    if hint:
        country = canonical_country(hint.group(1))
        # ابحث عن كلمة big-caps بعد التلميح
        return country, ""
    return "", ""


def _pick_from_caption(text: str, home: str, away: str) -> Tuple[str, str]:
    """يستخرج التوقع من الوصف العربي عندما لا تحتوي الصورة توقعاً واضحاً.

    يطابق أسماء الفرق بالعربية والإنجليزية معاً، لأن الوصف عربي والصورة
    غالباً باللاتينية.
    """
    lowered = text.lower()
    target = ""
    for name, side in ((home, "1"), (away, "2")):
        if not name:
            continue
        for alias in team_aliases(name):
            if alias and alias in lowered:
                target = side
                break
        if target:
            break
    if any(word in text for word in ("كلا الفريقين", "يسجلان", "يسجل الفريقان")) or "btts" in lowered:
        return "BTTS", "BTTS"
    if "تعادل" in text:
        return "1X2", "X"
    total = re.search(r"(?:أقل|اقل|أكثر|اكثر)\s+من\s*\(?\s*(\d(?:[.,]\d)?)", text)
    if total:
        limit = total.group(1).replace(",", ".")
        under = bool(re.search(r"أقل|اقل", text))
        return "TOTAL", f"{'U' if under else 'O'}{limit}"
    if re.search(r"فارق\s+هدفين|(-|\b)2\b.*فارق", text):
        return "AH", f"AH{target or ''} -1.5".strip()
    if re.search(r"فارق\s+هدف", text):
        return "AH", f"AH{target or ''} -1".strip()
    if re.search(r"تربح|يفوز|فوز|win", text) and target:
        return "1X2", target
    return "", ""


def _confidence(ticket: Ticket) -> str:
    """درجة الثقة: عدد الحقول الأساسية المكتوبة صراحة."""
    score = 0
    if ticket.home and ticket.away:
        score += 2
    if ticket.date:
        score += 1
    if ticket.odds:
        score += 1
    if ticket.pick:
        score += 1
    if ticket.league:
        score += 1
    if score >= 6:
        return "high"
    if score >= 4:
        return "medium"
    return "low"


def _ticket_from_segment(
    segment: str,
    before: str,
    caption: str,
    channel: str,
    msg_key: str,
    fallback_date: str,
) -> Optional[Ticket]:
    """يبني تذكرة من مقطع يحتوي مباراة واحدة."""
    dates = _find_date(segment)
    date = dates[0][2] if dates else fallback_date
    time = dates[0][3] if dates else ""
    country, league = _league_of(segment, before)
    home, away = _teams_from_text(segment)
    market, pick, odds = _parse_market(segment)

    if not odds:
        explicit = _ODDS_EXPLICIT.search(segment)
        if explicit:
            odds = _odds(explicit.group(1))
    if not odds and before:
        # الأودد غالباً في أعلى الصورة (سطر Odds) قبل سطر التاريخ
        explicit = _ODDS_EXPLICIT.search(before)
        if explicit:
            odds = _odds(explicit.group(1))
        else:
            for line in before.splitlines():
                if re.search(r"Odds?|Cotes?|الفرص", line, re.I):
                    numbers = _odds_numbers(line)
                    if numbers:
                        odds = _odds(numbers[-1])
                        break
    if not odds:
        # سطر السوق قد يحمل الأودد في نهايته
        for line in segment.splitlines():
            if _MARKET_LINE.search(line):
                numbers = _odds_numbers(line)
                if numbers:
                    odds = _odds(numbers[-1])
                    break

    if not pick:
        cap_market, cap_pick = _pick_from_caption(caption, home, away)
        if cap_pick:
            market, pick = (market if market not in ("", "OTHER") else cap_market), cap_pick

    if not home or not away:
        return None
    # أسماء وهمية من OCR أو من نص عام: ليست تذكرة حقيقية
    if _is_junk_team(home) or _is_junk_team(away):
        return None
    if not date and not pick:
        return None
    if not pick:
        return None

    home_en, home_known = canonical_team(home)
    away_en, away_known = canonical_team(away)
    # قراءة OCR قد تشوّه اسم فريق معروف؛ إن أدّى التصحيح إلى نفس الفريق
    # للطرفين نُبقي النص المقروء كما هو بدل تذكرة خاطئة.
    if home_en and home_en == away_en and _clean(home) != _clean(away):
        home_en, away_en = _clean(home), _clean(away)
        home_known = away_known = False
    if (not country or not league) and home_en and away_en:
        inf_country, inf_league = infer_country_league(home_en, away_en)
        if not country and inf_country:
            country = inf_country
        if not league and inf_league:
            league = inf_league
    if league.strip().startswith(("مثال", "example")):
        league = ""
    note = ""
    # أكثر من سطر دوري في نفس المقطع = تذكرة تراكمية أو قصّ خاطئ
    if len(_LEAGUE.findall(segment)) > 1:
        note = "دوري غير مؤكد"
    if re.search(r"1st half|1ère mi-temps|first half|الشوط الأول|شوط الاول", segment, re.I):
        note = "الشوط الأول"
    ticket = Ticket(
        date=date,
        time=time,
        country=country,
        league=league,
        note=note,
        home=home_en,
        away=away_en,
        market=market,
        pick=pick,
        odds=odds,
        channel=channel,
        msg_key=msg_key,
        raw=_clean(segment),
    )
    notes: List[str] = []
    if ticket.note:
        notes.append(ticket.note)
    if not (home_known and away_known):
        notes.append("اسم فريق غير مؤكد")
    try:
        if odds and float(odds) >= 8:
            notes.append("أودد مرتفعة (ورقة تراكمية؟)")
    except ValueError:
        pass
    ticket.note = " | ".join(notes)
    ticket.confidence = _confidence(ticket)
    return ticket


_JUNK_TEAM = re.compile(
    r"^(?:لاعب|لاعبين|مصرفي|مصرفيين|فريق ?[12]|player|players|unknown|غير معروف)$",
    re.I,
)


def _is_junk_team(name: str) -> bool:
    """هل الاسم اسم وهمي (OCR أو نص عام) لا يصلح كفريق؟"""
    return bool(_JUNK_TEAM.match(" ".join(str(name or "").split())))


def _ticket_from_caption(
    caption: str, channel: str, msg_key: str, fallback_date: str
) -> Optional[Ticket]:
    """تذكرة من وصف نصي فقط: فريق مذكور + توقع، بلا صورة."""
    if _is_ad(caption):
        return None
    market, pick = _pick_from_caption(caption, "", "")
    if not pick:
        return None
    home, away = "", ""
    teams = _VS.search(caption)
    if teams:
        home, away = canonical_team(_clean(teams.group(1)))[0], canonical_team(_clean(teams.group(2)))[0]
    if not home:
        return None
    return Ticket(
        date=fallback_date,
        home=home,
        away=away,
        market=market,
        pick=pick,
        channel=channel,
        msg_key=msg_key,
        confidence="low",
        note="من الوصف فقط",
        raw=_clean(caption)[:400],
    )


def parse_ticket(raw: str, image: str, channel: str, msg_key: str, posted: str = "") -> List[Ticket]:
    """يعيد كل التذاكر الموجودة في رسالة واحدة."""
    tickets: List[Ticket] = []
    caption = (raw or "").strip()
    body = (image or "").strip()
    fallback_date = (posted or "")[:10]

    if body:
        dates = _find_date(body)
        starts = [start for start, _end, _d, _t in dates] or [0]
        for index, start in enumerate(starts):
            end = starts[index + 1] if index + 1 < len(starts) else len(body)
            segment = body[start:end]
            # التذكرة الأولى: كل ما قبلها جزء منها (سطر Odds أعلى الصورة)
            before = body[:start] if index == 0 else body[max(0, start - 90) : start]
            ticket = _ticket_from_segment(
                segment, before, caption, channel, f"{msg_key}:{index}", fallback_date
            )
            if ticket:
                tickets.append(ticket)

    if not tickets and caption:
        ticket = _ticket_from_caption(caption, channel, msg_key, fallback_date)
        if ticket:
            tickets.append(ticket)
    # كل تذكرة تحتفظ بمصدرها الكامل (قناة + رسالة + وقت النشر)
    for ticket in tickets:
        ticket.extra["posted"] = posted
        ticket.sources = [ticket.source()]
    return tickets


_FILL_FIELDS = ("time", "country", "league", "home", "away", "market", "pick", "odds")


def append_channel(current: str, channel: str, limit: int = 200) -> str:
    """يضيف اسم قناة إلى قائمة القنوات بلا تكرار."""
    channel = (channel or "").strip()
    if not channel:
        return current
    parts = [part.strip() for part in (current or "").split("،") if part.strip()]
    if channel in parts:
        return current
    parts.append(channel)
    return "، ".join(parts)[:limit]


def merge_duplicate(base: Ticket, extra: Ticket) -> None:
    """يدمج تذكرة مكرّرة: يجمع القنوات والمصادر ويكمل الحقول الفارغة."""
    base.channel = append_channel(base.channel, extra.channel)
    for source in extra.sources or [extra.source()]:
        if source not in base.sources:
            base.sources.append(source)
    for name in _FILL_FIELDS:
        if name == "home" or name == "away":
            continue
        if not str(getattr(base, name) or "").strip() and str(getattr(extra, name) or "").strip():
            setattr(base, name, getattr(extra, name))
    if base.confidence != "high" and extra.confidence == "high":
        base.confidence = "high"


def parse_messages(messages: Iterable[Dict[str, Any]]) -> List[Ticket]:
    """يحوّل رسائل الأرشيف إلى تذاكر، بتذكرة واحدة لكل مباراة وتوقع."""
    by_key: Dict[str, Ticket] = {}
    out: List[Ticket] = []
    for message in messages:
        channel = str(message.get("channel") or "")
        msg_key = str(message.get("msg_key") or "")
        for ticket in parse_ticket(
            str(message.get("raw") or ""),
            str(message.get("image") or ""),
            channel,
            msg_key,
            str(message.get("posted") or ""),
        ):
            key = ticket.dedupe_key()
            existing = by_key.get(key)
            if existing is not None:
                merge_duplicate(existing, ticket)
                continue
            by_key[key] = ticket
            out.append(ticket)
    return out


__all__ = ["parse_ticket", "parse_messages"]
