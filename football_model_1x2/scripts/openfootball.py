"""Second fixture source: openfootball/football.json (free, full season schedule).

The football-data.co.uk fixtures.csv sometimes stops updating. This module
reads the openfootball JSON files, which hold the whole season schedule, and
returns the matches as (league, date, home, away) with our team names.

usage:
  python scripts/openfootball.py                 # matches from today on
  python scripts/openfootball.py --start 2026-12-26 --days 1
"""
import argparse
import json
import os
import sys
import urllib.request
from datetime import date, timedelta

import pandas as pd

BASE = ("https://raw.githubusercontent.com/openfootball/football.json/"
        "master/{season}/{file}.json")
HEAD = {"User-Agent": "Mozilla/5.0"}

# openfootball file -> our league name (the name used in data/results.csv)
LEAGUES = {
    "en.1": "England-PL", "en.2": "England-Champ", "de.1": "Germany-BL",
    "es.1": "Spain-LL", "fr.1": "France-L1", "it.1": "Italy-SA",
    "nl.1": "Netherlands-ED", "pt.1": "Portugal-PL",
}

# openfootball team name -> team name in data/results.csv
NAMES = {
    # England
    "AFC Bournemouth": "Bournemouth", "Arsenal FC": "Arsenal",
    "Aston Villa FC": "Aston Villa", "Brentford FC": "Brentford",
    "Brighton & Hove Albion FC": "Brighton", "Chelsea FC": "Chelsea",
    "Coventry City FC": "Coventry", "Crystal Palace FC": "Crystal Palace",
    "Everton FC": "Everton", "Fulham FC": "Fulham", "Hull City AFC": "Hull",
    "Ipswich Town FC": "Ipswich", "Leeds United FC": "Leeds",
    "Liverpool FC": "Liverpool", "Manchester City FC": "Man City",
    "Manchester United FC": "Man United", "Newcastle United FC": "Newcastle",
    "Nottingham Forest FC": "Nott'm Forest", "Sunderland AFC": "Sunderland",
    "Tottenham Hotspur FC": "Tottenham", "Birmingham City FC": "Birmingham",
    "Blackburn Rovers FC": "Blackburn", "Bolton Wanderers FC": "Bolton",
    "Bristol City FC": "Bristol City", "Burnley FC": "Burnley",
    "Cardiff City FC": "Cardiff", "Charlton Athletic FC": "Charlton",
    "Derby County FC": "Derby", "Lincoln City FC": "Lincoln",
    "Middlesbrough FC": "Middlesbrough", "Millwall FC": "Millwall",
    "Norwich City FC": "Norwich", "Portsmouth FC": "Portsmouth",
    "Preston North End FC": "Preston", "Queens Park Rangers FC": "QPR",
    "Sheffield United FC": "Sheffield United", "Southampton FC": "Southampton",
    "Stoke City FC": "Stoke", "Swansea City AFC": "Swansea",
    "Watford FC": "Watford", "West Bromwich Albion FC": "West Brom",
    "West Ham United FC": "West Ham", "Wolverhampton Wanderers FC": "Wolves",
    "Wrexham AFC": "Wrexham",
    # Germany
    "1. FC Köln": "FC Koln", "1. FC Union Berlin": "Union Berlin",
    "1. FSV Mainz 05": "Mainz", "Bayer 04 Leverkusen": "Leverkusen",
    "Borussia Dortmund": "Dortmund",
    "Borussia Mönchengladbach": "M'gladbach",
    "Eintracht Frankfurt": "Ein Frankfurt", "FC Augsburg": "Augsburg",
    "FC Bayern München": "Bayern Munich", "FC Schalke 04": "Schalke 04",
    "Hamburger SV": "Hamburg", "RB Leipzig": "RB Leipzig",
    "SC Freiburg": "Freiburg", "SC Paderborn 07": "Paderborn",
    "SV 07 Elversberg": "Elversberg", "SV Werder Bremen": "Werder Bremen",
    "TSG 1899 Hoffenheim": "Hoffenheim", "VfB Stuttgart": "Stuttgart",
    # Spain
    "Athletic Club": "Ath Bilbao", "CA Osasuna": "Osasuna",
    "Club Atlético de Madrid": "Ath Madrid", "Deportivo Alavés": "Alaves",
    "Elche CF": "Elche", "FC Barcelona": "Barcelona", "Getafe CF": "Getafe",
    "Levante UD": "Levante", "Málaga CF": "Malaga",
    "RC Celta de Vigo": "Celta", "RC Deportivo La Coruña": "La Coruna",
    "RCD Espanyol de Barcelona": "Espanol",
    "Rayo Vallecano de Madrid": "Vallecano",
    "Real Betis Balompié": "Betis", "Real Madrid CF": "Real Madrid",
    "Real Racing Club de Santander": "Santander",
    "Real Sociedad de Fútbol": "Sociedad", "Sevilla FC": "Sevilla",
    "Valencia CF": "Valencia", "Villarreal CF": "Villarreal",
    # France
    "AJ Auxerre": "Auxerre", "AS Monaco FC": "Monaco", "Angers SCO": "Angers",
    "ES Troyes AC": "Troyes", "FC Lorient": "Lorient",
    "Le Havre AC": "Le Havre", "Le Mans FC": "Le Mans",
    "Lille OSC": "Lille", "OGC Nice": "Nice",
    "Olympique Lyonnais": "Lyon", "Olympique de Marseille": "Marseille",
    "Paris FC": "Paris FC", "Paris Saint-Germain FC": "Paris SG",
    "RC Strasbourg Alsace": "Strasbourg", "Racing Club de Lens": "Lens",
    "Stade Brestois 29": "Brest", "Stade Rennais FC 1901": "Rennes",
    "Toulouse FC": "Toulouse",
    # Italy
    "AC Milan": "Milan", "AC Monza": "Monza", "ACF Fiorentina": "Fiorentina",
    "AS Roma": "Roma", "Atalanta BC": "Atalanta", "Bologna FC 1909": "Bologna",
    "Cagliari Calcio": "Cagliari", "Como 1907": "Como",
    "FC Internazionale Milano": "Inter", "Frosinone Calcio": "Frosinone",
    "Genoa CFC": "Genoa", "Juventus FC": "Juventus",
    "Parma Calcio 1913": "Parma", "SS Lazio": "Lazio",
    "SSC Napoli": "Napoli", "Torino FC": "Torino", "US Lecce": "Lecce",
    "US Sassuolo Calcio": "Sassuolo", "Udinese Calcio": "Udinese",
    "Venezia FC": "Venezia",
    # Netherlands
    "ADO Den Haag": "Den Haag", "AFC Ajax": "Ajax", "AZ": "AZ Alkmaar",
    "FC Groningen": "Groningen", "FC Twente '65": "Twente",
    "FC Utrecht": "Utrecht", "Feyenoord Rotterdam": "Feyenoord",
    "Fortuna Sittard": "For Sittard", "Go Ahead Eagles": "Go Ahead Eagles",
    "NEC": "Nijmegen", "PEC Zwolle": "Zwolle", "PSV": "PSV Eindhoven",
    "SBV Excelsior": "Excelsior", "SC Cambuur-Leeuwarden": "Cambuur",
    "SC Heerenveen": "Heerenveen", "Sparta Rotterdam": "Sparta Rotterdam",
    "Telstar 1963": "Telstar", "Willem II Tilburg": "Willem II",
    # Portugal
    "Académico de Viseu FC": "Academico Viseu", "CD Nacional": "Nacional",
    "CD Santa Clara": "Santa Clara", "CF Estrela da Amadora": "Estrela",
    "CS Marítimo": "Maritimo", "Casa Pia AC": "Casa Pia",
    "FC Alverca": "Alverca", "FC Arouca": "Arouca",
    "FC Famalicão": "Famalicao", "FC Porto": "Porto",
    "GD Estoril Praia": "Estoril", "Gil Vicente FC": "Gil Vicente",
    "Moreirense FC": "Moreirense", "Rio Ave FC": "Rio Ave",
    "Sport Lisboa e Benfica": "Benfica",
    "Sporting Clube de Braga": "Sp Braga",
    "Sporting Clube de Portugal": "Sp Lisbon",
    "Vitória Guimarães": "Guimaraes",
}


def season_tag(day):
    """'2026-27' for a date in 2026 after July, else the season before."""
    year = day.year if day.month >= 7 else day.year - 1
    return f"{year}-{str(year + 1)[2:]}"


def fetch(file, day):
    url = BASE.format(season=season_tag(day), file=file)
    req = urllib.request.Request(url, headers=HEAD)
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


def fixtures(start=None, days=0, quiet=False):
    """Matches from openfootball. Empty DataFrame on a total failure."""
    start = start or date.today()
    end = start + timedelta(days=days - 1) if days else None
    rows, unknown = [], set()
    for file, league in LEAGUES.items():
        try:
            data = fetch(file, start)
        except Exception as e:  # a file can be missing for a new season
            if not quiet:
                print(f"  openfootball skip {league}: {e}")
            continue
        for m in data.get("matches", []):
            try:
                day = date.fromisoformat(m["date"])
            except (KeyError, ValueError):
                continue
            if day < start or (end and day > end):
                continue
            home, away = NAMES.get(m.get("team1")), NAMES.get(m.get("team2"))
            if not home or not away:
                unknown.add(m.get("team1") if not home else m.get("team2"))
                continue
            rows.append((league, str(day), home, away))
    if unknown and not quiet:
        print(f"  openfootball: {len(unknown)} team(s) with no name map: "
              f"{sorted(unknown)[:5]}")
    df = pd.DataFrame(rows, columns=["league", "date", "home", "away"])
    if len(df):
        df["date"] = pd.to_datetime(df["date"])
        df = df.drop_duplicates(subset=["league", "date", "home", "away"])
    return df


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="")
    ap.add_argument("--days", type=int, default=0, help="0 = all later matches")
    a = ap.parse_args()
    start = date.fromisoformat(a.start) if a.start else date.today()
    df = fixtures(start, a.days)
    if df.empty:
        print(f"openfootball: no matches from {start}")
        return
    print(df.groupby("league").size().to_string())
    print(df.head(30).to_string(index=False))
    print(f"\ntotal {len(df)} matches, first {df.date.min().date()}")


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    main()
