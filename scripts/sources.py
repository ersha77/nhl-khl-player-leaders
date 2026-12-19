"""Local cache and normalization for the two approved sources."""

import csv
import hashlib
import json
from datetime import datetime, timezone
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from time import sleep
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
YEARS = range(2006, 2026)
RAW = ROOT / "data/raw"
MONEYPUCK = "https://moneypuck.com/moneypuck/playerData/seasonSummary/{}/regular/skaters.csv"
WIKIDATA = "https://query.wikidata.org/sparql"
USER_AGENT = "NHL-Country-Study/1.0 (https://github.com/ersha77/nhl-khl-player-leaders)"
DATABANK = ("https://raw.githubusercontent.com/rippinrobr/hockey-databank/"
            "de5944312d2e64944cfd7f61459f4c24938a387b/")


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


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def snapshot(path, url):
    return dict(url=url, sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                snapshot_date_utc=datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).date().isoformat())


def wikidata(query):
    digest = hashlib.sha256(query.encode()).hexdigest()[:16]
    url = WIKIDATA + "?" + urlencode({"query": query, "format": "json"})
    path = download(url, RAW / f"wikidata-{digest}.json", "application/sparql-results+json")
    return json.loads(path.read_text())["results"]["bindings"]


def databank():
    master_file = download(DATABANK + "Master.csv", RAW / "databank-Master.csv")
    scoring_file = download(DATABANK + "Scoring.csv", RAW / "databank-Scoring.csv")
    master = {r["playerID"]: r for r in read_csv(master_file)}
    stints = defaultdict(dict)
    for row in read_csv(scoring_file):
        if row["lgID"] != "NHL" or row["year"] not in {"2006", "2007", "2008"} or int(row["GP"] or 0) <= 0:
            continue
        key = int(row["year"]), row["playerID"]
        position = row["pos"] or master[row["playerID"]]["pos"]
        if position == "G":
            continue
        stint = row["stint"]
        if stint in stints[key] or row["tmID"] in {x[0] for x in stints[key].values()}:
            raise ValueError(f"Duplicate Databank stint or club: {key}, {stint}")
        metrics = tuple(int(row[field]) for field in ("GP", "G", "A", "Pts"))
        if not row["tmID"] or min(metrics) < 0 or metrics[3] != metrics[1] + metrics[2]:
            raise ValueError(f"Invalid Databank row: {key}, {metrics}")
        stints[key][stint] = (row["tmID"], position, metrics)
    seasons = {}
    for key, clubs in stints.items():
        name = f'{master[key[1]]["firstName"]} {master[key[1]]["lastName"]}'
        positions = {value[1] for value in clubs.values()}
        if positions <= {"C", "L", "R", "LW", "RW", "F"}:
            position = next(iter(positions)) if len(positions) == 1 else "F"
        else:
            position = next(iter(positions)) if len(positions) == 1 else "?"
        seasons[key] = (name, position, *map(sum, zip(*(value[2] for value in clubs.values()))))
    return master, seasons, [snapshot(master_file, DATABANK + "Master.csv"),
                             snapshot(scoring_file, DATABANK + "Scoring.csv")]


def load_crosswalk(master, ids):
    path = ROOT / "data/processed/databank_ids.csv"
    saved = {r["databank_id"]: r for r in read_csv(path)} if path.exists() else {}
    requested = [key for key in sorted(ids) if key not in saved]
    for start in range(0, len(requested), 125):
        batch = requested[start:start + 125]
        hrefs = {key: f"{value[0]}/{value}" for key in batch if (value := master[key]["hrefID"])}
        values = json.dumps(list(hrefs.values()))[1:-1].replace(", ", " ")
        query = (f"SELECT DISTINCT ?href ?person ?nhl WHERE {{VALUES ?href {{ {values} }} "
                 "?person wdt:P3598 ?href ; wdt:P3522 ?nhl .}")
        matches = defaultdict(set)
        for row in wikidata(query) if hrefs else []:
            matches[row["href"]["value"]].add((row["nhl"]["value"], row["person"]["value"].rsplit("/", 1)[-1]))
        for key in batch:
            matches_for_key = matches[hrefs.get(key)]
            player, person = next(iter(matches_for_key)) if len(matches_for_key) == 1 else ("", "")
            saved[key] = dict(databank_id=key, nhl_id=player, person=person,
                              evidence=f"https://www.wikidata.org/wiki/{person}" if person else "")
    manual = ROOT / "data/databank_id_corrections.csv"
    if manual.exists():
        for row in read_csv(manual):
            existing = saved[row["databank_id"]]["nhl_id"]
            if existing and existing != row["nhl_id"]:
                raise ValueError(f"Crosswalk correction conflicts: {row['databank_id']}")
            saved[row["databank_id"]] = row
    players = [r["nhl_id"] for r in saved.values() if r["nhl_id"]]
    if len(players) != len(set(players)):
        raise ValueError("Crosswalk collides on NHL ID")
    persons = [r["person"] for r in saved.values() if r["person"]]
    if len(persons) != len(set(persons)):
        raise ValueError("Crosswalk collides on Wikidata ID")
    return saved


def load_stats():
    players = {}
    manifest = []
    controls = {
        (2016, "8470144"): (79, 17, 24, 41),
        (2016, "8470724"): (73, 6, 9, 15),
        (2024, "8478047"): (76, 19, 19, 38),
        (2025, "8478975"): (68, 19, 26, 45),
    }
    for year in range(2008, 2026):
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
        manifest.append(dict(season=year, skaters=source_rows, **snapshot(path, url)))
    if not controls.keys() <= players.keys():
        raise ValueError("Missing official control rows")
    return players, manifest


def load_study_stats():
    players, manifest = load_stats()
    master, historical, files = databank()
    counts = {year: sum(y == year for y, _ in historical) for year in (2006, 2007)}
    if counts != {2006: 858, 2007: 852}:
        raise ValueError(f"Databank counts differ from NHL controls: {counts}")
    crosswalk = load_crosswalk(master, {key for year, key in historical if year < 2008})
    if any(not row["nhl_id"] for row in crosswalk.values()):
        raise ValueError("Unresolved Hockey Databank IDs")
    controls = {(2006, "ovechal01"): (82, 46, 46, 92), (2007, "ovechal01"): (82, 65, 47, 112),
                (2006, "zubruda01"): (79, 24, 36, 60)}
    if any(historical[key][2:] != expected for key, expected in controls.items()):
        raise ValueError("Databank control row differs from NHL")
    overlap = [(row[2:], players[(2008, nhl)][2:]) for (year, key), row in historical.items()
               if year == 2008 and (nhl := crosswalk.get(key, {}).get("nhl_id")) and (2008, nhl) in players]
    overlap_ovechkin = historical[(2008, "ovechal01")][2:]
    if overlap_ovechkin != players[(2008, "8471214")][2:] or overlap_ovechkin != (79, 56, 54, 110):
        raise ValueError("Ovechkin 2008/09 does not match across sources")
    for (year, key), row in historical.items():
        if year < 2008:
            players[(year, crosswalk[key]["nhl_id"])] = row
    if len(players) != sum(row["skaters"] for row in manifest) + sum(counts.values()):
        raise ValueError("One or more player-seasons were lost when joining the sources")
    for row in read_csv(ROOT / "data/stat_corrections.csv"):
        key = int(row["season"]), row["player_id"]
        original = tuple(int(v) for v in row["original"].split("/"))
        corrected = tuple(int(v) for v in row["corrected"].split("/"))
        if players[key][2:] != original or corrected[3] != sum(corrected[1:3]):
            raise ValueError(f"Stat correction needs review: {key}")
        players[key] = (*players[key][:2], *corrected)
    if sum(row[3] for (_, player), row in players.items() if player == "8471214") != 877:
        raise ValueError("Ovechkin's period goal total disagrees with NHL")
    linked = sum(bool(row["nhl_id"]) for row in crosswalk.values())
    metadata = dict(databank_files=files, historical_skaters=counts, linked_players=linked,
                    overlap_2008_players=len(overlap),
                    overlap_2008_stat_differences=sum(a != b for a, b in overlap), moneypuck=manifest)
    return players, crosswalk, metadata


def load_countries(ids):
    snapshot = ROOT / "data/processed/birth_countries.csv"
    if snapshot.exists():
        with snapshot.open(encoding="utf-8", newline="") as file:
            rows = {row["player_id"]: row for row in csv.DictReader(file)}
    else:
        rows = {}
    ordered = sorted(ids - rows.keys())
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
        bindings = wikidata(query)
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
