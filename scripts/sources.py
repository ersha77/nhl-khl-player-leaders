"""Local cache and normalization for the two approved sources."""

import csv
import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from time import sleep
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
YEARS = range(2016, 2026)
RAW = ROOT / "data/raw"
MONEYPUCK = "https://moneypuck.com/moneypuck/playerData/seasonSummary/{}/regular/skaters.csv"
WIKIDATA = "https://query.wikidata.org/sparql"
USER_AGENT = "NHL-Country-Study/1.0 (https://github.com/ersha77/nhl-khl-player-leaders)"


def download(url, path, accept="*/*"):
    if not path.exists():
        request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
        for attempt in range(4):
            try:
                with urlopen(request, timeout=75) as response:
                    content = response.read()
                break
            except HTTPError as error:
                if error.code not in {429, 502, 503, 504} or attempt == 3:
                    raise
                retry_after = error.headers.get("Retry-After", "")
                delay = max(15 * (2 ** attempt), int(retry_after)) if retry_after.isdecimal() else 15 * (2 ** attempt)
                print(f"{error.code} от {request.host}; повтор через {delay} с.", flush=True)
                sleep(delay)
        path.parent.mkdir(parents=True, exist_ok=True)
        pending = path.with_suffix(".part")
        pending.write_bytes(content)
        pending.replace(path)
    return path


def integer(row, field):
    value = Decimal(row[field])
    if value != value.to_integral_value() or value < 0:
        raise ValueError(f"Invalid {field} for player {row['playerId']}: {value}")
    return int(value)


def load_stats():
    players = {}
    manifest = []
    controls = {
        (2016, "8470144"): (79, 17, 24, 41),
        (2016, "8470724"): (73, 6, 9, 15),
        (2024, "8478047"): (76, 19, 19, 38),
        (2025, "8478975"): (68, 19, 26, 45),
    }
    for year in YEARS:
        url = MONEYPUCK.format(year)
        path = download(url, RAW / f"{year}-skaters.csv", "text/csv")
        source_rows = 0
        with path.open(encoding="utf-8-sig", newline="") as file:
            for row in csv.DictReader(file):
                if row["situation"] != "all":
                    continue
                key = (year, row["playerId"])
                games = integer(row, "games_played")
                goals = integer(row, "I_F_goals")
                assists = integer(row, "I_F_primaryAssists") + integer(row, "I_F_secondaryAssists")
                points = integer(row, "I_F_points")
                metrics = (games, goals, assists, points)
                if key in players or int(row["season"]) != year or not games or points != goals + assists:
                    raise ValueError(f"Invalid or duplicate skater-season: {key}, {metrics}")
                if key in controls and metrics != controls[key]:
                    raise ValueError(f"Official control mismatch: {key}, {metrics}")
                players[key] = (row["name"], row["position"], *metrics)
                source_rows += 1
        if not source_rows:
            raise ValueError(f"Missing skaters for {year}")
        manifest.append({
            "season": year, "url": url, "skaters": source_rows,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "snapshot_date_utc": datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).date().isoformat(),
        })
    if not controls.keys() <= players.keys():
        raise ValueError("Missing official control rows")
    return players, manifest


def load_countries(ids):
    snapshot = ROOT / "data/processed/birth_countries.csv"
    if snapshot.exists():
        with snapshot.open(encoding="utf-8", newline="") as file:
            rows = {row["player_id"]: row for row in csv.DictReader(file)}
        if rows.keys() >= ids:
            return rows
    rows = {}
    ordered = sorted(ids)
    for start in range(0, len(ordered), 125):
        batch = ordered[start:start + 125]
        values = " ".join(f'"{player}"' for player in batch)
        query = f"""
SELECT DISTINCT ?id ?person ?place ?country ?countryLabel WHERE {{
  VALUES ?id {{ {values} }}
  ?person wdt:P3522 ?id .
  OPTIONAL {{
    ?person wdt:P19 ?place .
    OPTIONAL {{
      {{ ?place wdt:P17 ?country . }}
      UNION {{
        FILTER NOT EXISTS {{ ?place wdt:P17 ?directCountry . }}
        ?place wdt:P131/wdt:P17 ?country .
      }}
      FILTER EXISTS {{ ?country wdt:P297 ?iso . }}
    }}
  }}
  SERVICE wikibase:label {{ bd:serviceParam wikibase:language "ru,en". }}
}}
"""
        digest = hashlib.sha256(query.encode()).hexdigest()[:16]
        url = WIKIDATA + "?" + urlencode({"query": query, "format": "json"})
        path = download(url, RAW / f"wikidata-{digest}.json", "application/sparql-results+json")
        bindings = json.loads(path.read_text())["results"]["bindings"]
        for player in batch:
            matches = {
                tuple(row.get(key, {}).get("value", "").rsplit("/", 1)[-1] for key in (
                    "person", "place", "country", "countryLabel"
                ))
                for row in bindings if row["id"]["value"] == player
            }
            person, place, country, label = next(iter(matches)) if len(matches) == 1 else ("", "", "", "")
            rows[player] = dict(player_id=player, person=person, place=place, country=country, country_name=label)
    return rows
