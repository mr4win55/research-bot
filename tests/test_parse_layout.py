"""اختبارات تخطيط صور التذاكر: VS في سطر وحده، اسم مقطوع، وأودد ملبوسة."""

from __future__ import annotations

from app.matches.parse import parse_ticket

SCORE_SPLIT = """Odds: 2.152
Bet: 808 $
Status: Accepted

Football: Indonesia, Super League
08.12.2026 (10:30)

PSM Makassar 0:0
Persik Kediri

Total Over (1.5)
2.152
Status: Accepted
"""

VS_ALONE = """Football: UEFA Youth League
08.12.2026 (13:00)

Barcelona U19
VS
Manchester City U19

Total: Over (3.5)
1.58
"""

SPLIT_NAME = """Football. Saudi Arabia. Saudi Professional League
10.12.2026 (16:45)

Al-Faisaly
Harmah

VS

Al-Khaleej

Total: 1.704
Over (2.5)
"""

MISREAD = """FOOTBALL . SPAIN . LA LIGA
06.12.2026 (13:00)
OSRISUNA CF VS ELCHE CF
TOTAL 3.5 UNDER 1.59
"""


def test_score_line_with_away_on_next_line() -> None:
    """النتيجة في سطر والفريق الثاني في السطر التالي: لا تُفقد التذكرة."""
    tickets = parse_ticket("", SCORE_SPLIT, "t", "m")
    assert len(tickets) == 1
    ticket = tickets[0]
    assert (ticket.home, ticket.away) == ("PSM Makassar", "Persik Kediri")
    assert (ticket.date, ticket.time) == ("2026-12-08", "10:30")
    assert ticket.pick == "O1.5"
    assert ticket.odds == "2.15"


def test_vs_on_its_own_line() -> None:
    """OCR يضع VS في سطر وحده بين الفريقين."""
    tickets = parse_ticket("", VS_ALONE, "t", "m")
    assert len(tickets) == 1
    ticket = tickets[0]
    assert (ticket.home, ticket.away) == ("Barcelona U19", "Manchester City U19")
    assert ticket.pick == "O3.5"
    assert ticket.odds == "1.58"


def test_team_name_split_over_two_lines() -> None:
    """اسم من سطرين يُجمع، والأودد لا تُقرأ من خط السوق بين قوسين."""
    tickets = parse_ticket("", SPLIT_NAME, "t", "m")
    assert len(tickets) == 1
    ticket = tickets[0]
    assert ticket.home == "Al-Faisaly Harmah"
    assert ticket.away == "Al-Khaleej"
    assert ticket.pick == "O2.5"
    assert ticket.odds == "1.70"


def test_misread_known_team_is_corrected() -> None:
    """اسم فريق معروف قرأه OCR بحرف خطأ يُصحح إلى الاسم الرسمي."""
    tickets = parse_ticket("", MISREAD, "t", "m")
    assert len(tickets) == 1
    ticket = tickets[0]
    assert ticket.home == "Osasuna"
    assert ticket.away == "Elche"
    assert ticket.odds == "1.59"


def test_odds_taken_from_top_odds_line() -> None:
    """إذا لم يكرر OCR الأودد في سطر السوق، نأخذها من سطر Odds في أعلى الصورة."""
    text = (
        "Odds: 1.58\nBet: 1238.82 $\nPotential returns: 1957.34 $\nStatus: Accepted\n\n"
        "Football: UEFA Youth League\n08.12.2026 (13:00)\n\n"
        "Barcelona\nVS\nManchester City\n\nTotal: Over (3.5)\nStatus: Accepted\n"
    )
    tickets = parse_ticket("", text, "t", "m")
    assert len(tickets) == 1
    assert tickets[0].odds == "1.58"
    assert tickets[0].pick == "O3.5"


def test_two_similar_teams_are_not_merged() -> None:
    """فريقان مختلفان لا يُدمجان في اسم واحد بعد التصحيح."""
    text = "Football: Test League\n08.12.2026 (13:00)\nBarcelona U19 VS Manchester City U19\nTotal Over (3.5) 1.58\n"
    tickets = parse_ticket("", text, "t", "m")
    assert len(tickets) == 1
    assert tickets[0].home != tickets[0].away
