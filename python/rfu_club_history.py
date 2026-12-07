"""Extract reusable RFU club histories without changing the EGRFC backend."""

from __future__ import annotations

import argparse
import csv
import json
import logging
import re
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import duckdb
import requests
from bs4 import BeautifulSoup

from .rfu_team_data import (
    BASE_URL,
    HEADERS,
    _extract_team_id,
    _iter_seasons,
    fetch_team_results_for_season,
)

logger = logging.getLogger(__name__)
TEAMS_OF_INTEREST: dict[str, int] = {
    "Barns Green": 1452,
    "Bognor": 2677,
    "Bognor II": 2679,
    "Brighton": 3206,
    "Brighton II": 3218,
    "Burgess Hill": 3659,
    "Chichester": 4753,
    "Crawley": 5807,
    "Crowborough": 5917,
    "Crowborough II": 5919,
    "Ditchling": 6541,
    "Ealing Trailfinders 1871": 26562,
    "Ealing Trailfinders 1871 II": 26638,
    "Ealing Men's 2nds": 7082,
    "East Grinstead": 7134,
    "East Grinstead II": 7136,
    "East Grinstead Women": 7139,
    "Eastbourne": 7209,
    "Eastbourne II": 7213,
    "Hastings & Bexhill": 9653,
    "Hastings & Bexhill II": 9654,
    "Haywards Heath": 9776,
    "Haywards Heath II": 9777,
    "Heathfield & Waldron": 9826,
    "Heathfield & Waldron II": 9828,
    "Hellingly": 9891,
    "Holbrook": 10282,
    "Horsham": 10447,
    "Horsham II": 10450,
    "Hove": 10503,
    "Hove II": 10504,
    "Lewes": 12206,
    "Littlehampton": 12394,
    "Midhurst": 13824,
    "Newick": 14523,
    "Pulborough": 17255,
    "Pulborough II": 17257,
    "Royals": 94051,
    "Rye": 18463,
    "St. Francis": 20374,
    "Seaford": 18868,
    "Shoreham": 19257,
    "Shoreham II": 19262,
    "Uckfield": 23445,
    "Worthing": 26122,
    "Worthing II": 26131,
    "Worthing III": 127674,
}
DEFAULT_OUTPUT = Path(__file__).resolve().parents[1] / "data" / "rfu_club_history"
DASHBOARD_EXCLUDED_TEAM_IDS = {7139, 26638, 26562, 7082}
MATCH_URL = "https://www.englandrugby.com/fixtures-and-results/match-centre-community"
PLACEHOLDERS = {"name withheld", "no lineup to show.", "no lineup to show"}
PLAYER_COLUMNS = ["match_id", "player_name", "season", "date", "team_name", "team_id", "position"]
PLAYER_SUMMARY_COLUMNS = [
    "player_name", "team_name", "debut_date", "number_of_seasons",
    "number_of_appearances", "number_of_starts", "most_frequent_position",
]
POSITION_GROUPS = {
    "1": "prop", "3": "prop", "2": "hooker", "4": "second row", "5": "second row",
    "6": "flanker", "7": "flanker", "8": "number 8", "9": "scrum half",
    "10": "fly half", "12": "centre", "13": "centre", "11": "wing",
    "14": "wing", "15": "full back",
}
GAME_COLUMNS = [
    "match_id", "team_name", "team_id", "season", "date", "competition_name",
    "opposition", "home_away", "PF", "PA", "status", "lineup_available", "players",
]
LEAGUE_COLUMNS = [
    "team_name", "team_id", "season", "league_name", "league_level", "position",
    "is_final", "played", "points", "source_url", "checked_date",
]
LEAGUE_LEVEL_OVERRIDES: dict[str, int] = {}


def is_league_competition(name: str) -> bool:
    """Exclude cup/knockout fixtures without rejecting genuine Final Standings tables."""
    return re.search(
        r"\b(cup|plate|bowl|shield|round|championship|knock[\s-]*out|play[\s-]*offs?|"
        r"friendl(?:y|ies)|quarter[\s-]*finals?|semi[\s-]*finals?)\b|"
        r"\bfinals?\b(?!\s+standings\b)", name, re.IGNORECASE,
    ) is None


def league_level(league_name: str) -> int | None:
    """Map recognized men's RFU tiers; leave ambiguous or women's competitions unknown."""
    if league_name in LEAGUE_LEVEL_OVERRIDES:
        return LEAGUE_LEVEL_OVERRIDES[league_name]
    name = " ".join(league_name.casefold().split())
    if "women" in name or not is_league_competition(name):
        return None
    for pattern, offset in ((r"counties\s+([1-9])", 6), (r"regional\s+([12])", 4),
                            (r"london\s+([1-4])\b", 5),
                            (r"sussex\s+(?:(?:div(?:ision)?\.?|spitfire)\s+)?([1-4])(?:\b|[ab]\b)", 8),
                            (r"\bkent\s+([1-5])\b", 8)):
        match = re.search(pattern, name)
        if match:
            return int(match.group(1)) + offset
    if re.search(r"\blondon\s+(?:&|and)\s+(?:south\s+east|s\.?\s*e\.?)\s+premier\b", name):
        return 5
    if re.search(r"\bnational\s+(?:league\s+)?(?:3|three)\b", name):
        return 5
    return None


def parse_team_leagues(html: str, team_name: str, team_id: int, season: str, today: date) -> list[dict[str, Any]]:
    """Parse every league-table fragment and match the tracked club by its RFU ID."""
    soup = BeautifulSoup(html, "html.parser")
    results = {}
    for table in soup.select("table"):
        headers = [node.get_text(" ", strip=True) for node in table.select("thead th")]
        if "TEAM" not in headers or "#" not in headers:
            continue
        container = table.find_parent(class_="coh-style-league-table") or table.parent
        heading = container.select_one(".league-name, h2, h3, h4, .coh-style-league-title")
        name = heading.get_text(" ", strip=True) if heading else "Unknown league"
        if not is_league_competition(name):
            continue
        for row in table.select("tbody tr"):
            cells = row.find_all("td", recursive=False)
            if len(cells) != len(headers):
                continue
            team_cell = cells[headers.index("TEAM")]
            if not any(_extract_team_id(str(link.get("href", ""))) == team_id for link in team_cell.select("a[href]")):
                continue
            fields = dict(zip(headers, (cell.get_text(" ", strip=True) for cell in cells)))
            result = {
                "team_name": team_name, "team_id": team_id, "season": season,
                "league_name": name, "league_level": league_level(name), "position": _score(fields["#"]),
                "is_final": today >= date(int(season[5:]), 7, 1), "played": _score(fields.get("P")),
                "points": _score(fields.get("Pts")), "source_url": f"{BASE_URL}?team={team_id}&season={season}#tables",
                "checked_date": today.isoformat(),
            }
            results[name] = result
    return list(results.values())


def fetch_team_leagues(team_name: str, team_id: int, season: str, today: date) -> list[dict[str, Any]]:
    """Fetch standings with explicit request failures instead of caching blocked pages."""
    response = requests.get(BASE_URL, params={"team": team_id, "season": season}, headers=HEADERS, timeout=30)
    response.raise_for_status()
    if response.status_code == 202 or "we need to verify that you're not a robot" in response.text.casefold():
        raise requests.HTTPError(f"RFU verification challenge fetching leagues for {team_name}, {season}", response=response)
    return parse_team_leagues(response.text, team_name, team_id, season, today)


def _write_json(path: Path, value: Any) -> None:
    """Replace a JSON file only after its complete contents have been written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def _read_json(path: Path, default: Any) -> Any:
    """Read cached JSON, returning the default only when the file is absent."""
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def parse_match_lineups(html: str) -> dict[str, Any]:
    """Read team-scoped lineup rows, avoiding nested-name and cross-team deduplication."""
    soup = BeautifulSoup(html, "html.parser")
    teams = [node.get_text(" ", strip=True) for node in soup.select(".c042-team-name")]
    if len(teams) != 2:
        raise ValueError("RFU match page does not contain exactly two team names")
    lineups: dict[str, dict[str, str]] = {}
    team_ids: dict[str, str] = {}
    for node in soup.select(".c042-team-name"):
        link = node.find_parent("a", href=True)
        identifier = _extract_team_id(str(link.get("href", ""))) if link else None
        if identifier is not None:
            team_ids[node.get_text(" ", strip=True)] = str(identifier)
    for section in soup.select(".c085-lineup-table-content"):
        title = section.select_one(".c085-lineup-table-team-title-text")
        if title is None:
            continue
        team = title.get_text(" ", strip=True)
        query = parse_qs(urlparse(str(title.get("href", ""))).query)
        identifier = query.get("team", query.get("teamId", []))
        if identifier:
            team_ids[team] = identifier[0]
        lineup = lineups.setdefault(team, {})
        for row in section.select(".c085-lineup-table-player"):
            number = row.select_one(".c085-lineup-table-player-number")
            name = row.select_one(".c085-lineup-table-player-name-text")
            if number is None or name is None:
                continue
            position = number.get_text(strip=True).upper()
            player = " ".join(name.get_text(" ", strip=True).split())
            if (re.fullmatch(r"(?:[1-9]|1[0-5]|S[1-9][0-9]*)", position) and player
                    and player.casefold() not in {"no lineup to show.", "no lineup to show"}):
                lineup[position] = player
    return {"teams": teams, "team_ids": team_ids, "lineups": lineups}


def fetch_match_lineups(match_id: str, timeout: int = 30) -> dict[str, Any]:
    """Fetch one match detail page with TLS validation and a bounded timeout."""
    response = requests.get(MATCH_URL, params={"matchId": match_id}, headers=HEADERS, timeout=timeout)
    response.raise_for_status()
    if (response.status_code == 202
            or "we need to verify that you're not a robot" in response.text.casefold()):
        raise requests.HTTPError(
            f"RFU verification challenge for match {match_id} (HTTP {response.status_code}). "
            "No match data was cached. Open the RFU site in your browser to check access, "
            "then retry later; completed older matches will be reused.",
            response=response,
        )
    return parse_match_lineups(response.text)


def _score(value: Any) -> int | None:
    """Parse numeric scores without treating kickoff times or walkovers as points."""
    text = str(value).strip() if value is not None else ""
    return int(text) if re.fullmatch(r"[0-9]+", text) else None


def _team_name_key(name: str) -> str:
    """Normalize RFU name casing and whitespace without conflating squad names."""
    return " ".join(name.split()).casefold()


def _team_name_keys(
    team_name: str, team_id: int, detail: dict[str, Any], fixture: dict[str, Any]
) -> set[str]:
    """Resolve published names by RFU ID while keeping the configured output name."""
    names = {team_name}
    identifiers = dict(detail.get("team_ids", {}))
    for side in ("home", "away"):
        identifier = fixture.get(f"{side}_team_id")
        if identifier is not None:
            identifiers[fixture[f"{side}_team"]] = identifier
    names.update(name for name, identifier in identifiers.items() if str(identifier) == str(team_id))
    conflicts = {_team_name_key(name) for name, identifier in identifiers.items()
                 if str(identifier) != str(team_id)}
    return {_team_name_key(name) for name in names} - conflicts


def build_tables(
    fixtures: dict[str, list[dict[str, Any]]],
    details: dict[str, dict[str, Any]],
    teams: dict[str, int],
    today: date,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build game and player rows only where the tracked team has a recorded lineup."""
    games: dict[tuple[int, str], dict[str, Any]] = {}
    for team_name, team_id in teams.items():
        for fixture in fixtures.get(str(team_id), []):
            match_id = str(fixture["match_id"])
            if not fixture.get("date") or date.fromisoformat(fixture["date"]) > today:
                continue
            detail = details.get(match_id, {})
            home = fixture["home_team"]
            away = fixture["away_team"]
            aliases = _team_name_keys(team_name, team_id, detail, fixture)
            lineup = next(
                (players for name, players in detail.get("lineups", {}).items()
                 if _team_name_key(name) in aliases and players),
                {},
            )
            if not lineup:
                continue
            home_matches = _team_name_key(home) in aliases
            away_matches = _team_name_key(away) in aliases
            if home_matches and not away_matches:
                side, opposition = "Home", away
                points_for, points_against = fixture.get("home_score"), fixture.get("away_score")
            elif away_matches and not home_matches:
                side, opposition = "Away", home
                points_for, points_against = fixture.get("away_score"), fixture.get("home_score")
            else:
                raise ValueError(f"Team {team_name} ({team_id}) cannot be aligned to match {match_id}")
            walkover = any(str(value).strip().upper() == "WO" for value in (points_for, points_against))
            numeric_scores = _score(points_for), _score(points_against)
            status = "walkover" if walkover else "played" if None not in numeric_scores else "unplayed"
            game = {
                "match_id": match_id, "team_name": team_name, "team_id": team_id,
                "season": fixture["season"], "date": fixture["date"],
                "competition_name": fixture.get("competition"), "opposition": opposition,
                "home_away": side, "PF": None if walkover else numeric_scores[0],
                "PA": None if walkover else numeric_scores[1], "status": status,
                "lineup_available": bool(lineup), "players": lineup,
            }
            games[(team_id, match_id)] = game
    game_rows = sorted(games.values(), key=lambda row: (row["date"], row["team_id"], row["match_id"]))
    player_rows = []
    for game in game_rows:
        if game["status"] != "played":
            continue
        for position, player in game["players"].items():
            if player.casefold() in PLACEHOLDERS:
                continue
            player_rows.append({
                **{column: game[column] for column in ("match_id", "season", "date", "team_name", "team_id")},
                "player_name": player, "position": position,
            })
    return game_rows, player_rows


def build_player_summary(players: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Aggregate distinct games and starting position groups per published player/team name."""
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for player in players:
        key = (player["player_name"], player["team_name"])
        group = groups.setdefault(key, {
            "debut_date": player["date"], "seasons": set(), "games": set(),
            "starts": set(), "positions": {},
        })
        game_key = (player["team_id"], player["match_id"])
        group["debut_date"] = min(group["debut_date"], player["date"])
        group["seasons"].add(player["season"])
        group["games"].add(game_key)
        position = POSITION_GROUPS.get(player["position"])
        if position is not None:
            group["starts"].add(game_key)
            group["positions"].setdefault(position, set()).add(game_key)
    position_order = list(dict.fromkeys(POSITION_GROUPS.values()))
    summaries = []
    for (player_name, team_name), group in sorted(groups.items()):
        positions = group["positions"]
        most_frequent = min(
            positions, key=lambda position: (-len(positions[position]), position_order.index(position))
        ) if positions else None
        summaries.append({
            "player_name": player_name, "team_name": team_name,
            "debut_date": group["debut_date"], "number_of_seasons": len(group["seasons"]),
            "number_of_appearances": len(group["games"]), "number_of_starts": len(group["starts"]),
            "most_frequent_position": most_frequent,
        })
    return summaries


def export_tables(
    output_dir: Path, games: list[dict[str, Any]], players: list[dict[str, Any]],
    leagues: list[dict[str, Any]] | None = None,
) -> None:
    """Write game, appearance and aggregate player tables to DuckDB, JSON and CSV."""
    output_dir.mkdir(parents=True, exist_ok=True)
    substitute_count = max(
        [3] + [int(position[1:]) for game in games for position in game["players"] if position.startswith("S")]
    )
    positions = [str(number) for number in range(1, 16)] + [f"S{number}" for number in range(1, substitute_count + 1)]
    wide_games = [{**game, **{position: game["players"].get(position) for position in positions}} for game in games]
    game_columns = GAME_COLUMNS + positions
    player_summary = build_player_summary(players)
    tables = (
        ("games", wide_games, game_columns),
        ("player_appearances", players, PLAYER_COLUMNS),
        ("player_summary", player_summary, PLAYER_SUMMARY_COLUMNS),
        ("team_seasons", leagues or [], LEAGUE_COLUMNS),
    )
    temporary_db = output_dir / "history.tmp.duckdb"
    with duckdb.connect(str(temporary_db)) as connection:
        types = {"team_id": "BIGINT", "date": "DATE", "PF": "INTEGER", "PA": "INTEGER",
                 "lineup_available": "BOOLEAN", "players": "JSON", "debut_date": "DATE",
                 "number_of_seasons": "BIGINT", "number_of_appearances": "BIGINT", "number_of_starts": "BIGINT"}
        types.update(league_level="INTEGER", position="VARCHAR", is_final="BOOLEAN", played="INTEGER",
                     points="INTEGER", checked_date="DATE")
        keys = {
            "games": "PRIMARY KEY (team_id, match_id)",
            "player_appearances": "PRIMARY KEY (team_id, match_id, position)",
            "player_summary": "PRIMARY KEY (player_name, team_name)",
            "team_seasons": "PRIMARY KEY (team_id, season, league_name)",
        }
        for table, rows, columns in tables:
            definitions = ", ".join(
                f'"{column}" {"INTEGER" if table == "team_seasons" and column == "position" else types.get(column, "VARCHAR")}'
                for column in columns
            )
            connection.execute(f'CREATE OR REPLACE TABLE {table} ({definitions}, {keys[table]})')
            if rows:
                values = [[json.dumps(row[column]) if column == "players" else row.get(column) for column in columns] for row in rows]
                connection.executemany(f'INSERT INTO {table} VALUES ({", ".join("?" for _ in columns)})', values)
    temporary_db.replace(output_dir / "history.duckdb")
    for name, rows, columns in tables:
        _write_json(output_dir / f"{name}.json", rows)
        temporary_csv = output_dir / f"{name}.csv.tmp"
        with temporary_csv.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=columns)
            writer.writeheader()
            writer.writerows({**row, "players": json.dumps(row["players"])} if name == "games" else row for row in rows)
        temporary_csv.replace(output_dir / f"{name}.csv")


def export_dashboard(
    output_dir: Path, fixtures: dict[str, list[dict[str, Any]]], games: list[dict[str, Any]],
    players: list[dict[str, Any]], teams: dict[str, int], leagues: list[dict[str, Any]], today: date,
    checked_leagues: set[str] | None = None,
) -> None:
    """Export compact distinct-game aggregates and explicit lineup coverage for investigation."""
    teams = {name: identifier for name, identifier in teams.items() if identifier not in DASHBOARD_EXCLUDED_TEAM_IDS}
    included = set(teams.values())
    games = [row for row in games if row["team_id"] in included]
    players = [row for row in players if row["team_id"] in included]
    leagues = [row for row in leagues if row["team_id"] in included]
    profiles = []
    for team_name, team_id in teams.items():
        match = re.fullmatch(r"(.+) (II|III|IV|Women)", team_name)
        club_name = match.group(1) if match else team_name
        suffix = match.group(2) if match else "I"
        squad = {"I": "1st XV", "II": "2nd XV", "III": "3rd XV", "IV": "4th XV", "Women": "Women"}[suffix]
        profiles.append({"team_id": team_id, "team_name": team_name, "club_name": club_name, "squad": squad})
    by_id = {row["team_id"]: row for row in profiles}
    seasons: dict[tuple[int, str], dict[str, Any]] = {}
    for profile in profiles:
        for fixture in fixtures.get(str(profile["team_id"]), []):
            if not fixture.get("date") or date.fromisoformat(fixture["date"]) > today:
                continue
            key = (profile["team_id"], fixture["season"])
            group = seasons.setdefault(key, {"played": set(), "recorded": set(), "players": set(), "competitions": {}})
            scores = (fixture.get("home_score"), fixture.get("away_score"))
            if all(_score(score) is not None for score in scores):
                group["played"].add(str(fixture["match_id"]))
            competition = fixture.get("competition")
            if competition and is_league_competition(competition):
                group["competitions"][competition] = group["competitions"].get(competition, 0) + 1
    for game in games:
        if game["status"] == "played":
            group = seasons.setdefault((game["team_id"], game["season"]),
                                       {"played": set(), "recorded": set(), "players": set(), "competitions": {}})
            group["recorded"].add(game["match_id"])
    player_groups: dict[tuple[str, int, str], dict[str, Any]] = {}
    for player in players:
        player_key = _team_name_key(player["player_name"])
        key = (player_key, player["team_id"], player["season"])
        group = player_groups.setdefault(key, {"player_name": player["player_name"], "games": set(), "starts": set(),
                                               "positions": {}, "first_date": player["date"], "last_date": player["date"]})
        group["games"].add(player["match_id"])
        if player["position"] in POSITION_GROUPS:
            group["starts"].add(player["match_id"])
        position = POSITION_GROUPS.get(player["position"])
        if position is None and player["position"].startswith("S"):
            position = "substitute"
        if position is not None:
            group["positions"].setdefault(position, set()).add(player["match_id"])
        group["first_date"] = min(group["first_date"], player["date"])
        group["last_date"] = max(group["last_date"], player["date"])
        seasons[(player["team_id"], player["season"])]["players"].add(player_key)
    club_seasons = []
    for (team_id, season), group in sorted(seasons.items()):
        standing = next((row for row in leagues if row["team_id"] == team_id and row["season"] == season), None)
        competition = max(group["competitions"], key=group["competitions"].get) if group["competitions"] else None
        name = standing["league_name"] if standing else competition
        club_seasons.append({
            **by_id[team_id], "season": season, "players_used": len(group["players"]),
            "recorded_games": len(group["recorded"]), "played_fixtures": len(group["played"]),
            "league_name": name, "league_level": standing["league_level"] if standing else league_level(name or ""),
            "league_position": standing["position"] if standing else None,
            "is_final": standing["is_final"] if standing else False,
            "standings_status": "collected" if standing else
                "unavailable" if f"{team_id}:{season}" in (checked_leagues or set()) else "not_collected",
        })
    player_seasons = [{
        **by_id[team_id], "player_key": player_key, "player_name": group["player_name"], "season": season,
        "appearances": len(group["games"]), "starts": len(group["starts"]),
        "positions": {position: len(matches) for position, matches in group["positions"].items()},
        "first_date": group["first_date"], "last_date": group["last_date"],
    } for (player_key, team_id, season), group in sorted(player_groups.items())]
    combined: dict[tuple[str, str], dict[str, Any]] = {}
    for (team_id, season), group in seasons.items():
        profile = by_id[team_id]
        total = combined.setdefault((profile["club_name"], season), {
            "profile": profile, "players": set(), "recorded_games": 0, "played_fixtures": 0,
        })
        total["players"].update(group["players"])
        total["recorded_games"] += len(group["recorded"])
        total["played_fixtures"] += len(group["played"])
    club_totals = [{
        **group["profile"], "team_name": f"{club} (all squads)", "squad": "All squads", "season": season,
        "players_used": len(group["players"]), "recorded_games": group["recorded_games"],
        "played_fixtures": group["played_fixtures"],
    } for (club, season), group in sorted(combined.items())]
    _write_json(output_dir / "dashboard.json", {
        "updated_at": today.isoformat(), "teams": sorted(profiles, key=lambda row: row["team_name"]),
        "club_seasons": club_seasons, "club_totals": club_totals,
        "player_seasons": player_seasons, "team_seasons": leagues,
    })


def update_history(
    teams: dict[str, int] | None = None,
    start_year: int = 2003,
    end_year: int | None = None,
    output_dir: Path = DEFAULT_OUTPUT,
    overlap_days: int = 30,
    delay_seconds: float = 1.0,
    full_refresh: bool = False,
    offline: bool = False,
    today: date | None = None,
    include_leagues: bool = False,
    leagues_only: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Discover fixtures and refresh history without routinely retrying past empty lineups."""
    teams = TEAMS_OF_INTEREST if teams is None else teams
    today = today or date.today()
    end_year = end_year if end_year is not None else today.year if today.month >= 7 else today.year - 1
    seasons = _iter_seasons(start_year, end_year)
    if not teams or any(not isinstance(identifier, int) or identifier <= 0 for identifier in teams.values()):
        raise ValueError("Provide a non-empty team-name dictionary with positive integer RFU IDs")
    if len(set(teams.values())) != len(teams):
        raise ValueError("Each tracked team must have a unique RFU ID")
    if overlap_days < 0 or delay_seconds < 0:
        raise ValueError("Overlap days and request delay must be non-negative")
    cache_dir = output_dir / "cache"
    state_path = cache_dir / "state.json"
    state = _read_json(state_path, {"fixtures": {}, "details": {}, "updated": {}})
    scanned = state.setdefault("scanned_seasons", {})
    league_cache = state.setdefault("leagues", {})
    for league_key, rows in league_cache.items():
        league_cache[league_key] = [{**row, "league_level": league_level(row["league_name"])}
                                   for row in rows if is_league_competition(row["league_name"])]
    fixtures, details = state["fixtures"], state["details"]
    cached_fixtures = [row for rows in fixtures.values() for row in rows]
    for identifier in set(TEAMS_OF_INTEREST.values()) | set(teams.values()):
        reusable = {str(row["match_id"]): row for row in cached_fixtures
                    if str(identifier) in (str(row.get("home_team_id")), str(row.get("away_team_id")))}
        if reusable:
            reusable.update({str(row["match_id"]): row for row in fixtures.get(str(identifier), [])})
            fixtures[str(identifier)] = list(reusable.values())
    fetched: set[str] = set()
    for team_name, team_id in teams.items():
        key = str(team_id)
        previous = state["updated"].get(key)
        cutoff = (date.fromisoformat(previous) if previous else today) - timedelta(days=overlap_days)
        refresh_year = cutoff.year if cutoff.month >= 7 else cutoff.year - 1
        old_rows = {str(row["match_id"]): row for row in fixtures.get(key, [])}
        if not offline and not leagues_only:
            for season in seasons:
                season_rows = [row for row in fixtures.get(key, []) if row["season"] == season]
                missing_side_ids = any(
                    row.get("home_team_id") is None or row.get("away_team_id") is None for row in season_rows
                )
                if (not full_refresh and int(season[:4]) < refresh_year
                        and season in scanned.get(key, []) and not missing_side_ids):
                    continue
                rows = fetch_team_results_for_season(team_id, season, strict=True)
                if any(not row.get("match_id") or not row.get("date") for row in rows):
                    raise ValueError(f"Incomplete fixture identifiers/dates for {team_name}, {season}")
                merged = {str(row["match_id"]): row for row in fixtures.get(key, [])}
                merged.update({str(row["match_id"]): row for row in rows})
                fixtures[key] = list(merged.values())
                scanned[key] = sorted(set(scanned.get(key, [])) | {season})
                _write_json(state_path, state)
                time.sleep(delay_seconds)
            pending = []
            for fixture in fixtures.get(key, []):
                match_id = str(fixture["match_id"])
                if not fixture.get("date") or date.fromisoformat(fixture["date"]) > today:
                    continue
                cached = details.get(match_id)
                aliases = _team_name_keys(team_name, team_id, cached or {}, fixture)
                missing = not cached or not any(
                    lineup for name, lineup in cached.get("lineups", {}).items()
                    if _team_name_key(name) in aliases
                )
                if (cached is not None and missing and date.fromisoformat(fixture["date"]) < today
                        and not full_refresh):
                    continue
                changed = any(
                    old_rows.get(match_id, {}).get(column) != fixture.get(column)
                    for column in ("season", "date", "competition", "home_team", "away_team", "home_score", "away_score")
                )
                recent = date.fromisoformat(fixture["date"]) >= cutoff
                if match_id not in fetched and (full_refresh or missing or changed or recent):
                    pending.append(fixture)
            logger.info("%s: %d match pages pending; fetching sequentially with %.1fs delay",
                        team_name, len(pending), delay_seconds)
            for index, fixture in enumerate(pending, start=1):
                match_id = str(fixture["match_id"])
                logger.info("%s: fetching match %d/%d, ID %s (%s, %s)",
                            team_name, index, len(pending), match_id, fixture["date"], fixture["season"])
                started = time.monotonic()
                details[match_id] = fetch_match_lineups(match_id)
                fetched.add(match_id)
                _write_json(state_path, state)
                lineup_slots = sum(len(lineup) for lineup in details[match_id].get("lineups", {}).values())
                logger.info("%s: saved match %d/%d, ID %s in %.1fs (%d lineup slots across both teams)",
                            team_name, index, len(pending), match_id, time.monotonic() - started, lineup_slots)
                time.sleep(delay_seconds)
        elif key not in fixtures and not leagues_only:
            if offline and len(teams) > 1:
                logger.warning("No cached fixtures for %s; exporting this team with no player data", team_name)
            else:
                raise FileNotFoundError(f"No cached fixtures for {team_name}; run an online extraction first")
        if (include_leagues or leagues_only) and not offline:
            for season in seasons:
                league_key = f"{team_id}:{season}"
                if league_key in league_cache and not full_refresh and today >= date(int(season[5:]), 7, 1):
                    continue
                logger.info("%s: fetching league standings for %s", team_name, season)
                league_cache[league_key] = fetch_team_leagues(team_name, team_id, season, today)
                _write_json(state_path, state)
                time.sleep(delay_seconds)
    export_teams = {name: identifier for name, identifier in TEAMS_OF_INTEREST.items()
                    if str(identifier) in fixtures}
    export_teams.update(teams)
    games, players = build_tables(fixtures, details, export_teams, today)
    leagues = [{**row, "team_name": name} for name, identifier in export_teams.items()
               for league_key, rows in league_cache.items() if league_key.startswith(f"{identifier}:") for row in rows]
    logger.info("Writing tables: %d team-games, %d appearance slots", len(games), len(players))
    export_tables(output_dir, games, players, leagues)
    export_dashboard(output_dir, fixtures, games, players, export_teams, leagues, today, set(league_cache))
    if not offline and not leagues_only:
        state["updated"].update({str(team_id): today.isoformat() for team_id in teams.values()})
        _write_json(state_path, state)
    logger.info("Exported %d team-games and %d appearance slots to %s", len(games), len(players), output_dir)
    return games, players


def main() -> None:
    """Run a configurable historic backfill or incremental refresh from the CLI."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--teams", nargs="+", choices=sorted(TEAMS_OF_INTEREST), help="Subset of dictionary entries")
    parser.add_argument("--all", action="store_true", help="Update every team in TEAMS_OF_INTEREST")
    parser.add_argument("--leagues", action="store_true", help="Also fetch historical and current league standings")
    parser.add_argument("--leagues-only", action="store_true", help="Fetch league standings without fetching match pages")
    parser.add_argument("--start-year", type=int, default=2003)
    parser.add_argument("--end-year", type=int)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--overlap-days", type=int, default=30)
    parser.add_argument("--delay", type=float, default=1.0)
    parser.add_argument("--full-refresh", action="store_true", help="Revisit all requested seasons and past match pages")
    parser.add_argument("--offline", action="store_true", help="Rebuild tables from cached source data without requests")
    args = parser.parse_args()
    if args.all and args.teams:
        parser.error("Use --all or --teams, not both")
    if not args.offline:
        try:
            import truststore
        except ImportError:
            pass
        else:
            truststore.inject_into_ssl()
    teams = {name: TEAMS_OF_INTEREST[name] for name in args.teams} if args.teams else TEAMS_OF_INTEREST
    try:
        update_history(teams, args.start_year, args.end_year, args.output_dir,
                       args.overlap_days, args.delay, args.full_refresh, args.offline,
                       include_leagues=args.leagues or args.all, leagues_only=args.leagues_only)
    except requests.HTTPError as exc:
        parser.exit(1, f"RFU extraction stopped: {exc}\n")


if __name__ == "__main__":
    main()