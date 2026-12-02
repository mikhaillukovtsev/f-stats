"""Статистика сыгранных матчей из открытых CSV Football-Data.co.uk."""

import csv
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from update import num, save_json
from value import norm, ru2lat

LEAGUES = {"pl": "E0", "ll": "SP1", "sa": "I1", "bl": "D1", "l1": "F1", "pt": "P1"}
NAMES = {
    "Борнмут": "Bournemouth", "Брайтон": "Brighton", "Ипсвич Таун": "Ipswich",
    "Ковентри Сити": "Coventry", "Кристал Пэлас": "Crystal Palace", "Ливерпуль": "Liverpool",
    "Лидс": "Leeds", "Манчестер Сити": "Man City", "Манчестер Юнайтед": "Man United",
    "Ноттингем Форест": "Nott'm Forest", "Ньюкасл": "Newcastle", "Сандерленд": "Sunderland",
    "Тоттенхэм": "Tottenham", "Фулхэм": "Fulham", "Халл Сити": "Hull", "Челси": "Chelsea",
    "Атлетик Бильбао": "Ath Bilbao", "Атлетико Мадрид": "Ath Madrid", "Барселона": "Barcelona",
    "Бетис": "Betis", "Депортиво Ла-Корунья": "La Coruna", "Райо Вальекано": "Vallecano",
    "Расинг Сантандер": "Santander", "Реал Мадрид": "Real Madrid", "Реал Сосьедад": "Sociedad",
    "Сельта": "Celta", "Эспаньол": "Espanol", "Болонья": "Bologna", "Венеция": "Venezia",
    "Дженоа": "Genoa", "Интер Милан": "Inter", "Кальяри": "Cagliari", "Комо": "Como",
    "Лечче": "Lecce", "Монца": "Monza", "Удинезе": "Udinese", "Фрозиноне": "Frosinone",
    "Айнтрахт Франкфурт": "Ein Frankfurt", "Бавария": "Bayern Munich",
    "Байер Леверкузен": "Leverkusen", "Боруссия Дортмунд": "Dortmund",
    "Боруссия Менхенгладбах": "M'gladbach", "Гамбург": "Hamburg", "Лейпциг": "RB Leipzig",
    "Шальке 04": "Schalke 04", "Ле Ман": "Le Mans", "Монако": "Monaco",
    "ПСЖ": "Paris SG", "Париж": "Paris FC", "Страсбур": "Strasbourg", "Труа": "Troyes",
}


def download(division, season):
    path = f"/mmz4281/{season}/{division}.csv"
    for host, query in (("football-data.co.uk", ""), ("www.football-data.co.uk", "?download=1")):
        try:
            with urllib.request.urlopen(f"https://{host}{path}{query}", timeout=12) as response:
                body = response.read().decode("utf-8-sig", errors="replace")
            return list(csv.DictReader(body.splitlines()))
        except OSError as error:
            print(f"Football-Data {division}: {error}")
    return []


def stats(row, side):
    goals, half = num(row.get(f"FT{side}G")), num(row.get(f"HT{side}G"))
    result = {"g": [goals, half, goals - half if goals is not None and half is not None else None]}
    for key, suffix in (("xg", "xG"), ("sot", "ST"), ("c", "C"), ("y", "Y"), ("f", "F"), ("o", "O")):
        value = num(row.get(side + suffix))
        if value is not None:
            result[key] = [value, None, None]
    return result


def collect(fixtures, now):
    year = now.year if now.month >= 7 else now.year - 1
    season = f"{year % 100:02d}{(year + 1) % 100:02d}"
    cutoff = now - timedelta(days=90)
    teams, matches, links = {}, [], {}
    with ThreadPoolExecutor(max_workers=len(LEAGUES)) as pool:
        tasks = {code: pool.submit(download, division, season) for code, division in LEAGUES.items()}
        for code, task in tasks.items():
            for row in task.result():
                home, away = row.get("HomeTeam"), row.get("AwayTeam")
                if not home or not away:
                    continue
                try:
                    raw_date = row["Date"]
                    date_format = "%d/%m/%Y" if len(raw_date.rsplit("/", 1)[-1]) == 4 else "%d/%m/%y"
                    date = datetime.strptime(raw_date, date_format).replace(tzinfo=timezone.utc)
                except (KeyError, ValueError):
                    continue
                h, a = stats(row, "H"), stats(row, "A")
                if not cutoff.date() <= date.date() <= now.date() or h["g"][0] is None or a["g"][0] is None:
                    continue
                hid, aid = (f"csv-{code}-{norm(name).replace(' ', '-')}" for name in (home, away))
                teams[hid], teams[aid] = home, away
                matches.append({"id": f"{hid}-{aid}-{date:%Y%m%d}", "c": code, "t": date.isoformat(),
                                "h": hid, "a": aid, "s": {"h": h, "a": a}})
    for f in fixtures:
        for side in ("n1", "n2"):
            name = f[side]
            canonical = norm(NAMES.get(name, ru2lat(name))).replace(" ", "-")
            direct = f"csv-{f['c']}-{canonical}"
            if direct in teams:
                links[f"{f['fid']}-{side}"] = direct
            elif f["c"] in {"cl", "el", "efl"}:
                candidates = [f"csv-{code}-{canonical}" for code in LEAGUES if f"csv-{code}-{canonical}" in teams]
                if len(candidates) == 1:
                    links[f"{f['fid']}-{side}"] = candidates[0]
    return {"updated": now.isoformat(timespec="seconds"), "teams": teams, "matches": matches, "links": links}


def update_statistics(fixtures, now):
    data = collect(fixtures, now)
    save_json("football-data.json", data)
    print(f"Football-Data: {len(data['matches'])} матчей, {len(data['links'])} сопоставлений команд")
