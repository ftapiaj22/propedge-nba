#!/usr/bin/env python3
"""Fetch NBA player game logs and calculate recent hit rates for PropEdge.

The API key is read only from the SPORTS_DATA_API_KEY environment variable.
This first integration deliberately seeds the players already shown in the prototype.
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
OUT = Path("data/nba_recent_stats.json")
PLAYERS = [
    "Tyrese Maxey", "Joel Embiid", "Anthony Black", "Desmond Bane",
    "Jalen Suggs", "Wendell Carter Jr."
]
MARKETS = {
    "points": ("pts",),
    "rebounds": ("reb",),
    "assists": ("ast",),
    "steals": ("stl",),
    "blocks": ("blk",),
    "three_pointers": ("fg3m",),
}
WINDOWS = (5, 10, 20)

def get_json(path, params=None):
    if not KEY:
        raise RuntimeError("SPORTS_DATA_API_KEY is not configured.")
    url = BASE + path
    if params:
        url += "?" + urlencode(params)
    req = Request(url, headers={
        "Authorization": f"Bearer {KEY}",
        "Accept": "application/json",
        "User-Agent": "PropEdge-NBA/1.0"
    })
    try:
        with urlopen(req, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        raise RuntimeError(f"API returned HTTP {e.code}: {body[:800]}") from e
    except URLError as e:
        raise RuntimeError(f"Could not reach Big Balls API: {e}") from e

def rows_from(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        data = payload.get("data", [])
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            for key in ("players", "games", "results", "rows"):
                if isinstance(data.get(key), list):
                    return data[key]
    return []

def player_id(player):
    for key in ("id", "uuid", "player_id"):
        if player.get(key):
            return str(player[key])
    return None

def main():
    results = []
    errors = []
    for name in PLAYERS:
        try:
            search = get_json("/v1/players", {
                "sport": "basketball", "league": "nba", "name": name
            })
            candidates = rows_from(search)
            # Match the requested name as closely as possible.
            exact = [p for p in candidates if str(p.get("name", "")).casefold() == name.casefold()]
            player = (exact or candidates or [None])[0]
            if not player or not player_id(player):
                errors.append({"player": name, "error": "No player UUID returned by /v1/players"})
                continue

            pid = player_id(player)
            log_payload = get_json(f"/v1/players/{pid}/gamelog")
            games = rows_from(log_payload)
            games = [g for g in games if g.get("min_played") not in (None, 0, "0")]
            games.sort(key=lambda g: str(g.get("date", "")), reverse=True)

            market_data = {}
            for market, fields in MARKETS.items():
                values = []
                for g in games[:20]:
                    value = g.get(fields[0])
                    if isinstance(value, (int, float)):
                        values.append(value)
                market_data[market] = {
                    "average_l5": round(sum(values[:5]) / len(values[:5]), 2) if values[:5] else None,
                    "average_l10": round(sum(values[:10]) / len(values[:10]), 2) if values[:10] else None,
                    "average_l20": round(sum(values[:20]) / len(values[:20]), 2) if values[:20] else None,
                    "game_values": values[:20],
                    "dates": [g.get("date") for g in games[:20]],
                }
            results.append({
                "player": name,
                "player_id": pid,
                "team": player.get("team") or player.get("team_name"),
                "games_available": len(games),
                "markets": market_data,
            })
            time.sleep(0.15)
        except Exception as e:
            errors.append({"player": name, "error": str(e)})

    OUT.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "source": "Big Balls Sports Data",
        "season_scope": "API default; verify season parameter before expanding",
        "players": results,
        "errors": errors,
        "note": "Rolling averages are real game-log summaries. Hit rates versus a prop line are calculated by the app once a line is supplied."
    }
    OUT.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Saved {len(results)} players; {len(errors)} lookup errors to {OUT}")
    if not results:
        print(json.dumps(errors, indent=2))
        sys.exit(1)

if __name__ == "__main__":
    main()
