#!/usr/bin/env python3
"""Refresh PropEdge's NBA schedule and recent player game logs from Big Balls Sports Data.

Uses only the free NBA leaderboard, match-list and player game-log routes.
The API key is read from SPORTS_DATA_API_KEY (GitHub Actions secret).
"""
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

BASE = "https://api.bigballsdata.com"
KEY = os.environ.get("SPORTS_DATA_API_KEY")
DATA = Path("data")
STATS_OUT = DATA / "nba_recent_stats.json"
SCHEDULE_OUT = DATA / "nba_schedule.json"
LEADER_STATS = ("pts", "reb", "ast", "per", "fg_pct", "ts_pct")
PLAYER_CAP = 150
SLEEP_SECONDS = 0.66  # keep below the documented 100 requests/minute burst
MARKETS = {
    "points": "pts", "rebounds": "reb", "assists": "ast",
    "steals": "stl", "blocks": "blk", "three_pointers": "fg3m",
}
TEAM_ABBR = {
    "Atlanta Hawks":"ATL", "Boston Celtics":"BOS", "Brooklyn Nets":"BKN",
    "Charlotte Hornets":"CHA", "Chicago Bulls":"CHI", "Cleveland Cavaliers":"CLE",
    "Dallas Mavericks":"DAL", "Denver Nuggets":"DEN", "Detroit Pistons":"DET",
    "Golden State Warriors":"GSW", "Houston Rockets":"HOU", "Indiana Pacers":"IND",
    "Los Angeles Clippers":"LAC", "LA Clippers":"LAC", "Los Angeles Lakers":"LAL",
    "Memphis Grizzlies":"MEM", "Miami Heat":"MIA", "Milwaukee Bucks":"MIL",
    "Minnesota Timberwolves":"MIN", "New Orleans Pelicans":"NOP", "New York Knicks":"NYK",
    "Oklahoma City Thunder":"OKC", "Orlando Magic":"ORL", "Philadelphia 76ers":"PHI",
    "Phoenix Suns":"PHX", "Portland Trail Blazers":"POR", "Sacramento Kings":"SAC",
    "San Antonio Spurs":"SAS", "Toronto Raptors":"TOR", "Utah Jazz":"UTA",
    "Washington Wizards":"WAS",
}

def get_json(path, params=None):
    if not KEY:
        raise RuntimeError("SPORTS_DATA_API_KEY is not configured in GitHub Actions secrets.")
    url = BASE + path + (("?" + urlencode(params)) if params else "")
    req = Request(url, headers={"Authorization": f"Bearer {KEY}", "Accept":"application/json", "User-Agent":"PropEdge-NBA/1.1"})
    try:
        with urlopen(req, timeout=35) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        raise RuntimeError(f"API returned HTTP {e.code} for {path}: {body[:500]}") from e
    except URLError as e:
        raise RuntimeError(f"Could not reach Big Balls API: {e}") from e

def data_object(payload):
    return payload.get("data", {}) if isinstance(payload, dict) else {}

def list_rows(payload, keys=()):
    data = data_object(payload)
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in keys:
            if isinstance(data.get(key), list):
                return data[key]
    return []

def get_team(team):
    if isinstance(team, str):
        name = team
        abbr = TEAM_ABBR.get(name, "")
    elif isinstance(team, dict):
        name = team.get("name") or team.get("full_name") or team.get("display_name") or ""
        abbr = team.get("abbreviation") or team.get("abbr") or team.get("short_name") or TEAM_ABBR.get(name, "")
    else:
        name, abbr = "", ""
    return {"name": name, "abbr": abbr}

def normalize_schedule(match):
    home = get_team(match.get("home") or match.get("home_team"))
    away = get_team(match.get("away") or match.get("away_team"))
    when = (
        match.get("kickoff_utc") or match.get("start_time") or
        match.get("scheduled_at") or match.get("tipoff") or
        match.get("date") or match.get("game_date") or
        match.get("commence_time") or ""
    )
    status_value = match.get("status") or "scheduled"
    if isinstance(status_value, dict):
        status_value = status_value.get("description") or status_value.get("name") or "scheduled"
    league_value = match.get("league") or "nba"
    if isinstance(league_value, dict):
        league_value = league_value.get("name") or league_value.get("code") or "nba"
    return {
        "id": match.get("id") or match.get("match_id"),
        "date_time": when,
        "status": str(status_value),
        "home": home,
        "away": away,
        "league": str(league_value).lower(),
    }
def collect_schedule():
    # League-scoped requests support page pagination. The first 100 rows
    # were not enough to reliably cover the currently selected date.
    by_id = {}
    anonymous = []
    page_size = 200

    for page in range(1, 11):
        payload = get_json(
            "/v1/matches",
            {
                "sport": "basketball",
                "league": "nba",
                "limit": page_size,
                "page": page,
            },
        )
        rows = list_rows(payload, ("matches", "games", "results", "rows"))

        for row in rows:
            if not isinstance(row, dict):
                continue

            league_value = row.get("league") or "nba"
            if isinstance(league_value, dict):
                league_value = league_value.get("name") or league_value.get("code") or "nba"
            league = str(league_value).strip().lower()
            if league not in ("nba", "national basketball association"):
                continue

            game = normalize_schedule(row)
            if not game["home"]["name"] or not game["away"]["name"] or not game["date_time"]:
                continue

            game_id = game.get("id")
            if game_id:
                by_id[str(game_id)] = game
            else:
                anonymous.append(game)

        # A short page means there are no more rows to fetch.
        if len(rows) < page_size:
            break

        time.sleep(0.2)

    normalized = list(by_id.values()) + anonymous
    normalized.sort(key=lambda g: g.get("date_time") or "")

    return {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "source": "Big Balls Sports Data",
        "games": normalized,
        "note": "NBA schedule fetched from league-scoped, paginated match results. Website filters by the selected local date.",
    }

def collect_leaders():
    players = {}
    errors = []
    for stat in LEADER_STATS:
        try:
            payload = get_json("/v1/nba/leaders", {"stat":stat, "limit":50})
            leaders = list_rows(payload, ("leaders", "players", "results", "rows"))
            for row in leaders:
                p = row.get("player") if isinstance(row.get("player"), dict) else row
                pid = p.get("id") or p.get("uuid") or p.get("player_id")
                name = p.get("name")
                if pid and name:
                    team = get_team(row.get("team") or p.get("team"))
                    players[str(pid)] = {"id":str(pid), "name":name, "team":team, "leader_stats":{stat:row.get("value")}}
        except Exception as exc:
            errors.append({"leader_stat":stat, "error":str(exc)})
        time.sleep(0.15)
    # Preserve broader stat-category coverage while keeping the free daily quota safe.
    return list(players.values())[:PLAYER_CAP], errors

def collect_player_log(player):
    payload = get_json(f"/v1/players/{player['id']}/gamelog")
    games = list_rows(payload, ("games", "gamelog", "results", "rows"))
    games = [g for g in games if g.get("min_played") not in (None, 0, "0")]
    games.sort(key=lambda g: str(g.get("date", "")), reverse=True)
    markets = {}
    for market, field in MARKETS.items():
        values = [g.get(field) for g in games[:20] if isinstance(g.get(field), (int,float))]
        markets[market] = {
            "average_l5": round(sum(values[:5])/len(values[:5]), 2) if values[:5] else None,
            "average_l10": round(sum(values[:10])/len(values[:10]), 2) if values[:10] else None,
            "average_l20": round(sum(values[:20])/len(values[:20]), 2) if values[:20] else None,
            "game_values": values[:20],
            "dates": [g.get("date") for g in games[:20]],
        }
    return {
        "player":player["name"], "player_id":player["id"],
        "team":player["team"].get("name"), "team_abbr":player["team"].get("abbr"),
        "games_available":len(games), "markets":markets,
    }

def main():
    DATA.mkdir(parents=True, exist_ok=True)
    errors = []
    schedule = collect_schedule()
    SCHEDULE_OUT.write_text(json.dumps(schedule, indent=2), encoding="utf-8")
    players, leader_errors = collect_leaders()
    errors.extend(leader_errors)
    results = []
    for i, player in enumerate(players, 1):
        try:
            results.append(collect_player_log(player))
        except Exception as exc:
            errors.append({"player":player["name"], "error":str(exc)})
        if i < len(players):
            time.sleep(SLEEP_SECONDS)
    stats_payload = {
        "updated_at":datetime.now(timezone.utc).isoformat(),
        "source":"Big Balls Sports Data",
        "player_pool":"Qualified NBA statistical leaders across points, rebounds, assists, PER, FG% and TS%; not a complete roster list.",
        "players":results, "errors":errors,
        "note":"Recent averages are calculated from actual player game logs. No sportsbook lines or model probabilities are inferred."
    }
    STATS_OUT.write_text(json.dumps(stats_payload, indent=2), encoding="utf-8")
    print(f"Saved {len(schedule['games'])} NBA schedule rows to {SCHEDULE_OUT}")
    print(f"Saved {len(results)} qualified NBA players; {len(errors)} errors to {STATS_OUT}")
    if not schedule["games"]:
        print("WARNING: API returned no normalized NBA schedule rows; inspect response schema/coverage.")
    if not results:
        print(json.dumps(errors, indent=2))
        sys.exit(1)

if __name__ == "__main__":
    main()
