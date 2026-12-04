"""Adapt PitchAPI's documented v1 responses to the f-stats data files."""

import json
import re
import threading
import time
import urllib.error
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

COMPETITIONS = {
    "pl": ("ENG", "Premier League"), "ll": ("ESP", "La Liga", "LaLiga"),
    "sa": ("ITA", "Serie A"), "bl": ("GER", "Bundesliga"),
    "l1": ("FRA", "Ligue 1"), "pt": ("POR", "Primeira Liga", "Liga Portugal"),
    "cl": ("", "Champions League", "UEFA Champions League"),
    "el": ("", "Europa League", "UEFA Europa League"),
    "efl": ("ENG", "EFL Cup", "Carabao Cup", "League Cup"),
    "fa": ("ENG", "FA Cup"), "cdr": ("ESP", "Copa del Rey"),
    "cit": ("ITA", "Coppa Italia"), "dfb": ("GER", "DFB Pokal"), "cdf": ("FRA", "Coupe de France"),
    "rpl": ("RUS", "Premier League", "Russian Premier League"),
    "nl": ("", "UEFA Nations League A", "Nations League A", "UEFA Nations League", "Nations League"),
    "nlb": ("", "UEFA Nations League B", "Nations League B"),
    "nlc": ("", "UEFA Nations League C", "Nations League C"),
    "nld": ("", "UEFA Nations League D", "Nations League D"),
}
COUNTRY_CODES = {"GB-ENG": "ENG", "GB": "ENG", "ES": "ESP", "IT": "ITA", "DE": "GER",
                 "FR": "FRA", "PT": "POR", "RU": "RUS"}
DOMESTIC = ("pl", "ll", "sa", "bl", "l1", "pt", "rpl")
STATS = {
    "xg": ("expected_goals", "xG"),
    "sot": ("shots_on_target", "shots_on_goal"),
    "c": ("corners", "corner_kicks"),
    "y": ("yellow_cards",),
    "f": ("fouls", "fouls_committed"),
    "o": ("offsides",),
    "pos": ("ball_possession", "possession"),
}


def normalized(value):
    return re.sub(r"[^a-z0-9]", "", str(value).lower())


class Client:
    def __init__(self, key):
        self.key = key
        self.lock = threading.Lock()
        self.next_request = 0

    def get(self, path):
        req = urllib.request.Request("https://api.pitchapi.dev/v1" + path,
                                     headers={"X-API-KEY": self.key, "User-Agent": "f-stats/1"})
        for attempt in range(2):
            with self.lock:
                time.sleep(max(0, self.next_request - time.monotonic()))
                self.next_request = time.monotonic() + 0.14
            try:
                with urllib.request.urlopen(req, timeout=15) as response:
                    return json.load(response)["data"]
            except urllib.error.HTTPError as error:
                if attempt or not (error.code == 429 or 500 <= error.code < 600):
                    raise
                retry_after = error.headers.get("Retry-After", "")
                time.sleep(min(int(retry_after), 60) if retry_after.isdigit() else 2)


def leagues_by_code(catalogue):
    selected = {}
    for code, (country, *names) in COMPETITIONS.items():
        aliases = {normalized(name) for name in names}
        candidates = [league for league in catalogue if normalized(league["name"]) in aliases
                      and (not country or COUNTRY_CODES.get(league["country_code"], league["country_code"]) == country)]
        if len(candidates) == 1:
            selected[code] = candidates[0]
    return selected


def period_stats(response, num):
    periods = {}
    for period in response["periods"]:
        values = {}
        for group in period["groups"]:
            for item in group["items"]:
                pair = (num(item["home"]), num(item["away"]))
                for label in (item["key"], item["title"]):
                    values.setdefault(normalized(label), pair)
        periods[normalized(period["period"])] = values
    result = {"h": {}, "a": {}}
    for stat, names in STATS.items():
        for side, index in (("h", 0), ("a", 1)):
            trio = []
            for aliases in (("all", "fulltime", "match"), ("firsthalf", "1sthalf", "1h"), ("secondhalf", "2ndhalf", "2h")):
                values = next((periods[n] for n in aliases if n in periods), {})
                trio.append(next((values[normalized(n)][index] for n in names if normalized(n) in values), None))
            if any(value is not None for value in trio):
                result[side][stat] = trio
    return result


def details(client, match, num):
    path = "/matches/" + match["id"]
    stats = period_stats(client.get(path + "/stats"), num)
    home, away = match["home_team"]["id"], match["away_team"]["id"]
    score = (match["score_home"], match["score_away"])
    split = {home: [0, 0], away: [0, 0]}
    regulation = score
    has_regulation_score = match["status"] == "finished"
    shots = []
    if any(score):
        try:
            shots = client.get(path + "/shots")["periods"]
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise
            shots = []
        goal_count = 0
        for period in shots:
            label = normalized(period["period"])
            if "shootout" in label or "penalties" in label:
                continue
            for shot in period["shots"]:
                team = shot.get("team_id")
                if normalized(shot["event_type"]) != "goal" or team not in split:
                    continue
                goal_count += 1
                credited = (away if team == home else home) if shot.get("is_own_goal") else team
                if label in ("firsthalf", "secondhalf"):
                    split[credited][label == "secondhalf"] += 1
        if goal_count == sum(score) and any("extra" in normalized(p["period"]) for p in shots):
            regulation = (sum(split[home]), sum(split[away]))
            has_regulation_score = True
    if not has_regulation_score:
        return None
    for side, team, goals in (("h", home, regulation[0]), ("a", away, regulation[1])):
        halves = split[team] if sum(split[team]) == goals and (shots if any(score) else True) else [None, None]
        stats[side]["g"] = [goals, *halves]
    return stats


def standings_for(fixtures):
    table = defaultdict(lambda: [0, 0, 0, 0])
    for m in fixtures:
        goals = (m.get("score_home"), m.get("score_away"))
        if m["status"] != "finished" or None in goals:
            continue
        for i, side in enumerate(("home_team", "away_team")):
            points, played, diff, forward = table[m[side]["id"]]
            own, opp = goals[i], goals[1 - i]
            table[m[side]["id"]] = [points + (3 if own > opp else int(own == opp)), played + 1,
                                    diff + own - opp, forward + own]
    ordered = sorted(table, key=lambda team: (table[team][0], *table[team][2:]), reverse=True)
    return {team: [i, *table[team][:2]] for i, team in enumerate(ordered, 1)}


def run(key, update):
    client = Client(key)
    chosen = leagues_by_code(client.get("/leagues")["leagues"])
    print("PitchAPI: найденные турниры " + ", ".join(sorted(chosen)))
    if not set(DOMESTIC[:5] + ("cl", "el")).issubset(chosen):
        raise ValueError("PitchAPI: в каталоге не найдены основные турниры")
    teams, upcoming, standings, finished = {}, {}, {}, {}
    match_cache = update.load_json("matches.json", {"matches": []})
    known = {m["id"]: m for m in match_cache["matches"] if str(m["id"]).startswith("m_")}
    cutoff = update.NOW - timedelta(days=update.KEEP_DAYS)
    with ThreadPoolExecutor(max_workers=8) as pool:
        tasks = {code: pool.submit(client.get, f"/leagues/{league['id']}/matches?status=all")
                 for code, league in chosen.items()}
        for code, task in tasks.items():
            fixtures = task.result()["matches"]
            if not fixtures and code in DOMESTIC[:5] + ("cl", "el"):
                raise ValueError("PitchAPI: пустой сезон " + code)
            if code in DOMESTIC:
                standings[code] = standings_for(fixtures)
            ahead = []
            for m in fixtures:
                if not m.get("time_utc"):
                    continue
                date = update.parse_time(m["time_utc"])
                h, a = m["home_team"], m["away_team"]
                for team in (h, a):
                    teams[team["id"]] = {"name": team["name"], "image": team.get("image_url")}
                if m["status"] in ("finished", "after_extra_time", "after_penalties") and cutoff <= date <= update.NOW:
                    if None not in (m.get("score_home"), m.get("score_away")):
                        finished[m["id"]] = (code, m)
                elif m["status"] in ("not_started", "started") and update.NOW - timedelta(hours=2) <= date:
                    ahead.append({"id": m["id"], "t": m["time_utc"], "h": h["id"], "a": a["id"],
                                  "live": m["status"] == "started"})
            if code in update.MAIN:
                ahead.sort(key=lambda m: m["t"])
                groups = []
                for _ in range(2):
                    if not ahead:
                        break
                    end = update.parse_time(ahead[0]["t"]) + timedelta(days=4)
                    groups.append({"round": "", "matches": [m for m in ahead if update.parse_time(m["t"]) < end]})
                    ahead = ahead[len(groups[-1]["matches"]):]
                upcoming[code] = {**(groups[0] if groups else {"round": "", "matches": []}),
                                  "next": groups[1] if len(groups) > 1 else None}
        tasks = {}
        for mid, (_, m) in finished.items():
            if mid not in known or not known[mid].get("s"):
                tasks[mid] = pool.submit(details, client, m, update.num)
        result = []
        for mid, (code, m) in finished.items():
            if mid in known and known[mid].get("s"):
                result.append(known[mid])
                continue
            try:
                stats = tasks[mid].result()
            except (OSError, KeyError, ValueError):
                stats = None
            score = [m["score_home"], m["score_away"]] if m["status"] == "finished" else None
            result.append({"id": mid, "c": code, "r": "", "t": m["time_utc"], "h": m["home_team"]["id"],
                           "a": m["away_team"]["id"], "s": stats, "score": score})
    detailed = [m for m in result if m["s"] and any(key != "g" for key in m["s"]["h"])]
    if not detailed:
        raise ValueError("PitchAPI: не получена статистика команд")
    for code in sorted(chosen):
        sample = [m for m in detailed if m["c"] == code]
        halves = sum(any(any(v is not None for v in m["s"]["h"].get(stat, [None]*3)[1:]) for stat in STATS) for m in sample)
        print(f"PitchAPI {code}: {len(sample)} со статистикой, {halves} с разбивкой по таймам")
    comps = {c: title for c, (_, title) in {**update.MAIN, **update.CUPS, **update.EXTRA}.items()}
    meta = {"updated": update.NOW.isoformat(timespec="seconds"), "source": "PitchAPI", "comps": comps,
            "sourceNames": {c: league["name"] for c, league in chosen.items()},
            "order": [c for c in update.MAIN if c in upcoming], "upcoming": upcoming,
            "standings": standings, "teams": teams, "mainTeams": list(teams)}
    update.save_json("matches.json", {"matches": sorted(result, key=lambda m: m["t"])})
    update.save_json("meta.json", meta)
    return 0
