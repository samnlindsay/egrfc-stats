import csv
import requests
import os
import json
import pandas as pd
import argparse
import logging
from bs4 import BeautifulSoup
import time
import random
import re
import glob
from datetime import datetime
from io import StringIO
from urllib.parse import parse_qs, urlparse
from pathlib import Path

from python.utils.normalization import season_to_dash_label, season_to_short_label as normalize_season_short_label

# Configure logging
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

# Use __file__-relative path so this works regardless of working directory
_DATA_DIR = Path(__file__).resolve().parent.parent / "data"
os.makedirs(_DATA_DIR / "match_data", exist_ok=True)

LEGACY_COMPETITION_IDS = {
    "London & SE Division": 261,
    "Harvey's Brewery Sussex Leagues": 206,
    "Women": 1782,
}

LEGACY_DIVISION_IDS = {
    "Counties 1 Surrey/Sussex": {
        "2026-2027": 75869,
        "2025-2026": 66548,
        "2024-2025": 56612,
        "2023-2024": 47017,
    },
    "Counties 2 Sussex": {
        "2026-2027": 75873,
        "2025-2026": 66676,
        "2024-2025": 56914,
        "2023-2024": 47022,
        "2022-2023": 39123,
    },
    "Counties 3 Sussex": {
        "2026-2027": 76490,
        "2025-2026": 70706,
        "2024-2025": 57767,
    },
    "Counties 4 Sussex": {
        "2023-2024": 56757,
        "2022-2023": 39812,
    },
    "Sussex 1": {
        "2021-2022": 31791,
        "2019-2020": 21526,
        "2018-2019": 14030,
        "2017-2018": 11128,
    },
    "Sussex 3 Premier": {
        "2021-2022": 37770,
    }
}

LEGACY_DIVISIONS = {
    1: {
        "2025/26": "Counties 2 Sussex",
        "2024/25": "Counties 1 Surrey/Sussex",
        "2023/24": "Counties 1 Surrey/Sussex",
        "2022/23": "Counties 2 Sussex",
        "2021/22": "Sussex 1",
        "2019/20": "Sussex 1",
        "2018/19": "Sussex 1",
        "2017/18": "Sussex 1",
    },
    2: {
        "2025/26": "Counties 3 Sussex",
        "2024/25": "Counties 3 Sussex",
        "2023/24": "Counties 4 Sussex",
        "2022/23": "Counties 4 Sussex",
        "2021/22": "Sussex 3 Premier"
    }
}    

RFU_LEAGUE_PREFIXES = (
    "Harvey’s Brewery ",
    "Harvey's Brewery ",
    "Harvey’s Olympia ",
    "Harvey's Olympia ",
)

base_url = 'https://www.englandrugby.com/fixtures-and-results/'


def build_division_lookup(league_history_df):
    """Build RFU URL lookup dicts from extracted League History rows.

        Primary expected columns (League History sheet schema):
      season, squad, league, team_id, competition_id, division_id

        Backward compatibility is retained for older extracted columns:
      rfu_division_id, rfu_competition_name

    Returns (division_map, season_lookup) where:
            - division_map shape: {squad_num: {season_short: league_name}}
      - season_lookup is keyed by (squad_num, season_short) and contains ids used
        to construct RFU URLs.
    """
    if league_history_df is None or league_history_df.empty:
        return None, None
    if "season" not in league_history_df.columns or "squad" not in league_history_df.columns:
        return None, None

    built_divisions: dict[int, dict[str, str]] = {}
    season_lookup: dict[tuple[int, str], dict[str, int | None]] = {}

    has_new_ids = {
        "team_id", "competition_id", "division_id"
    }.issubset(set(league_history_df.columns))
    has_legacy_ids = "rfu_division_id" in league_history_df.columns

    usable = league_history_df.copy()
    if has_new_ids:
        usable = usable[usable["division_id"].notna() & usable["competition_id"].notna()].copy()
    elif has_legacy_ids:
        usable = usable[usable["rfu_division_id"].notna()].copy()
    else:
        usable = usable.iloc[0:0].copy()

    if usable.empty:
        return None, None

    for _, row in usable.iterrows():
        squad_raw = str(row["squad"]).strip()
        try:
            squad_num = int(squad_raw[0])
        except (ValueError, IndexError):
            continue

        season = str(row["season"]).strip()
        if not season:
            continue
        league = str(row["league"]).strip() if row.get("league") else ""
        team_id_val = pd.to_numeric(row.get("team_id"), errors="coerce") if has_new_ids else pd.NA
        comp_id_val = pd.to_numeric(row.get("competition_id"), errors="coerce") if has_new_ids else pd.NA
        division_id_val = pd.to_numeric(row.get("division_id"), errors="coerce") if has_new_ids else pd.NA

        if pd.isna(division_id_val) and has_legacy_ids:
            division_id_val = pd.to_numeric(row.get("rfu_division_id"), errors="coerce")

        if pd.isna(division_id_val):
            continue

        if pd.isna(comp_id_val):
            # Legacy fallback: infer competition id from league family.
            if league in ["Counties 3 Sussex", "Counties 4 Sussex", "Sussex 3 Premier"]:
                comp_id_val = LEGACY_COMPETITION_IDS["Harvey's Brewery Sussex Leagues"]
            else:
                comp_id_val = LEGACY_COMPETITION_IDS["London & SE Division"]

        if league:
            built_divisions.setdefault(squad_num, {})[season] = league
        season_lookup[(squad_num, season)] = {
            "team_id": int(team_id_val) if pd.notna(team_id_val) else None,
            "competition_id": int(comp_id_val) if pd.notna(comp_id_val) else None,
            "division_id": int(division_id_val),
        }

    return built_divisions, season_lookup


def get_url(squad=1, season="2025/26", league_history_df=None, include_team=True):
    """Generate URL for fetching match data.

    Looks up RFU IDs for the given squad/season.

    Canonical source is the Google Sheets League History data (A-I schema).
    Legacy in-module dicts are retained as fallback for historical resilience.
    """
    built_divisions, season_lookup = build_division_lookup(league_history_df)
    active_divisions = built_divisions if built_divisions is not None else LEGACY_DIVISIONS

    division = active_divisions.get(squad, {}).get(season, None)

    season_str = season.replace("/", "-20")
    direct_ids = season_lookup.get((int(squad), season)) if season_lookup is not None else None

    if direct_ids and direct_ids.get("competition_id") and direct_ids.get("division_id"):
        competition_id = int(direct_ids["competition_id"])
        division_id = int(direct_ids["division_id"])
        team_id = direct_ids.get("team_id")
        team_part = f"&team={int(team_id)}" if team_id and include_team else ""
        return f"{base_url}search-results?competition={competition_id}&season={season_str}&division={division_id}{team_part}"

    if division is not None:
        division_id = LEGACY_DIVISION_IDS[division][season_str]

        if division in ["Counties 3 Sussex", "Counties 4 Sussex", "Sussex 3 Premier"]:
            competition_id = LEGACY_COMPETITION_IDS["Harvey's Brewery Sussex Leagues"]
        else:
            competition_id = LEGACY_COMPETITION_IDS["London & SE Division"]

        return f'{base_url}search-results?competition={competition_id}&season={season_str}&division={division_id}'

    raise ValueError(
        f"No League History ID mapping found for squad={squad}, season={season}. "
        "Populate League History columns G/H/I (team_id/competition_id/division_id)."
    )

# Add headers to mimic a real browser
headers = {
    'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
    'Accept-Language': 'en-US,en;q=0.5',
    'Accept-Encoding': 'gzip, deflate',
    'DNT': '1',
    'Connection': 'keep-alive',
    'Upgrade-Insecure-Requests': '1',
    'Sec-Fetch-Dest': 'document',
    'Sec-Fetch-Mode': 'navigate',
    'Sec-Fetch-Site': 'none',
    'Cache-Control': 'max-age=0'
}


def normalize_league_name(league):
    """Normalize RFU league names to the division labels used in this project."""
    if league is None:
        return ""

    league_name = " ".join(str(league).strip().split())
    for prefix in RFU_LEAGUE_PREFIXES:
        if league_name.startswith(prefix):
            return league_name[len(prefix):].strip()
    return league_name


def season_to_short_label(season):
    """Convert season labels to canonical YYYY/YY format."""
    return normalize_season_short_label(season)


def _parse_lineup_shirt_number(raw_number):
    """Convert RFU lineup keys like 15 or S1 into shirt numbers."""
    if raw_number is None:
        return None

    value = str(raw_number).strip().upper()
    if not value:
        return None

    if value.isdigit():
        return int(value)

    sub_match = re.match(r"^S(\d+)$", value)
    if sub_match:
        return 15 + int(sub_match.group(1))

    return None


def _rfu_position_from_shirt_number(shirt_number):
    """Map shirt numbers to canonical positions."""
    position_map = {
        1: "Prop",
        2: "Hooker",
        3: "Prop",
        4: "Second Row",
        5: "Second Row",
        6: "Flanker",
        7: "Flanker",
        8: "Number 8",
        9: "Scrum Half",
        10: "Fly Half",
        11: "Wing",
        12: "Centre",
        13: "Centre",
        14: "Wing",
        15: "Full Back",
    }
    return position_map.get(shirt_number, "Bench")


def _rfu_unit_from_shirt_number(shirt_number):
    """Map shirt numbers to canonical units."""
    if shirt_number is None:
        return None
    if shirt_number <= 8:
        return "Forwards"
    if shirt_number <= 15:
        return "Backs"
    return "Bench"


def _tracked_squad_label(squad):
    """Normalize squad numbers or labels to the backend's ordinal labels."""
    match = re.match(r"^\s*([123])", str(squad or ""))
    if not match:
        return None
    number = int(match.group(1))
    suffix = {1: "st", 2: "nd", 3: "rd"}[number]
    return f"{number}{suffix}"


def _coerce_rfu_score_value(value):
    """Return numeric score and walkover flag from consolidated RFU score values."""
    if value is None:
        return pd.NA, False

    text = str(value).strip().upper()
    if not text:
        return pd.NA, False
    if text == "WO":
        return pd.NA, True

    numeric_value = pd.to_numeric(value, errors="coerce")
    if pd.notna(numeric_value):
        return int(numeric_value), False

    return pd.NA, False


def build_rfu_games_dataframe(matches=None, consolidated_file=None):
    if consolidated_file is None:
        consolidated_file = str(_DATA_DIR / "matches.json")
    """Build a normalized RFU games dataframe from consolidated scrape output."""
    if matches is None:
        matches = load_consolidated_matches(consolidated_file)

    rows = []
    for match in matches:
        match_id = str(match.get("match_id", "")).strip()
        teams = match.get("teams", []) or []
        if not match_id or len(teams) < 2:
            continue

        season = season_to_short_label(match.get("season"))
        league = normalize_league_name(match.get("league"))
        date_value = pd.to_datetime(match.get("date"), errors="coerce")
        if not season or pd.isna(date_value):
            continue

        score = match.get("score", []) or []
        home_score, home_walkover = _coerce_rfu_score_value(score[0] if len(score) > 0 else None)
        away_score, away_walkover = _coerce_rfu_score_value(score[1] if len(score) > 1 else None)

        players = match.get("players", []) or []
        home_players = players[0] if len(players) > 0 and isinstance(players[0], dict) else {}
        if date_value.normalize() > pd.Timestamp.today().normalize():
            home_score, away_score = pd.NA, pd.NA
            home_walkover, away_walkover = False, False
        away_players = players[1] if len(players) > 1 and isinstance(players[1], dict) else {}

        tracked_squad = match.get("tracked_squad") or (squad_lookup(season, league) if league else None)
        tracked_squad_label = _tracked_squad_label(tracked_squad)

        rows.append(
            {
                "match_id": match_id,
                "season": season,
                "league": league,
                "tracked_squad": tracked_squad_label,
                "date": date_value.date(),
                "home_team": str(teams[0]).strip(),
                "away_team": str(teams[1]).strip(),
                "home_score": home_score,
                "away_score": away_score,
                "home_walkover": bool(home_walkover),
                "away_walkover": bool(away_walkover),
                "lineup_available_home": bool(home_players),
                "lineup_available_away": bool(away_players),
            }
        )

    columns = [
        "match_id",
        "season",
        "league",
        "tracked_squad",
        "date",
        "home_team",
        "away_team",
        "home_score",
        "away_score",
        "home_walkover",
        "away_walkover",
        "lineup_available_home",
        "lineup_available_away",
    ]
    if not rows:
        return pd.DataFrame(columns=columns)

    df = pd.DataFrame(rows, columns=columns).drop_duplicates(subset=["match_id"]).sort_values(["season", "date", "match_id"])
    df["home_score"] = pd.to_numeric(df["home_score"], errors="coerce").astype("Int64")
    df["away_score"] = pd.to_numeric(df["away_score"], errors="coerce").astype("Int64")
    return df


def build_rfu_player_appearances_dataframe(matches=None, consolidated_file=None, games_df=None):
    if consolidated_file is None:
        consolidated_file = str(_DATA_DIR / "matches.json")
    """Build normalized RFU player appearance rows from consolidated scrape output."""
    if matches is None:
        matches = load_consolidated_matches(consolidated_file)
    if games_df is None:
        games_df = build_rfu_games_dataframe(matches=matches, consolidated_file=consolidated_file)

    game_lookup = {}
    for game in games_df.to_dict("records"):
        game_lookup[str(game["match_id"])] = game

    rows = []
    for match in matches:
        match_id = str(match.get("match_id", "")).strip()
        game = game_lookup.get(match_id)
        teams = match.get("teams", []) or []
        players = match.get("players", []) or []
        if game is None or len(teams) < 2 or len(players) < 2:
            continue

        for team_index, home_away in enumerate(["H", "A"]):
            lineup = players[team_index] if isinstance(players[team_index], dict) else {}
            if not lineup:
                continue

            team = str(teams[team_index]).strip()
            opposition = str(teams[1 - team_index]).strip()
            sorted_lineup = sorted(
                lineup.items(),
                key=lambda item: (_parse_lineup_shirt_number(item[0]) is None, _parse_lineup_shirt_number(item[0]) or 999, str(item[0])),
            )

            for raw_number, raw_player in sorted_lineup:
                player = " ".join(str(raw_player).split()).strip()
                shirt_number = _parse_lineup_shirt_number(raw_number)
                if not player or shirt_number is None:
                    continue

                rows.append(
                    {
                        "match_id": match_id,
                        "season": game["season"],
                        "league": game["league"],
                        "tracked_squad": game["tracked_squad"],
                        "date": game["date"],
                        "team": team,
                        "opposition": opposition,
                        "home_away": home_away,
                        "player": player,
                        "shirt_number": shirt_number,
                        "position": _rfu_position_from_shirt_number(shirt_number),
                        "unit": _rfu_unit_from_shirt_number(shirt_number),
                        "is_starter": shirt_number <= 15,
                    }
                )

    columns = [
        "match_id",
        "season",
        "league",
        "tracked_squad",
        "date",
        "team",
        "opposition",
        "home_away",
        "player",
        "shirt_number",
        "position",
        "unit",
        "is_starter",
        "previous_match_id",
        "played_previous_game",
    ]
    if not rows:
        return pd.DataFrame(columns=columns)

    appearances_df = pd.DataFrame(rows)

    team_games = pd.concat(
        [
            games_df[["match_id", "season", "date", "home_team", "away_team", "home_walkover", "away_walkover", "lineup_available_home"]].rename(
                columns={
                    "home_team": "team",
                    "away_team": "opposition",
                    "lineup_available_home": "lineup_available",
                }
            ).assign(home_away="H"),
            games_df[["match_id", "season", "date", "home_team", "away_team", "home_walkover", "away_walkover", "lineup_available_away"]].rename(
                columns={
                    "away_team": "team",
                    "home_team": "opposition",
                    "lineup_available_away": "lineup_available",
                }
            ).assign(home_away="A"),
        ],
        ignore_index=True,
    ).sort_values(["season", "team", "date", "match_id"])

    team_games["previous_match_id"] = team_games["match_id"].where(
        ~(team_games["home_walkover"] | team_games["away_walkover"])
    )
    team_games["previous_match_id"] = team_games.groupby(["season", "team"])["previous_match_id"].transform(
        lambda match_ids: match_ids.ffill().shift(1)
    )
    previous_lineups = team_games[["season", "team", "match_id", "lineup_available"]].rename(
        columns={
            "match_id": "previous_match_id",
            "lineup_available": "previous_lineup_available",
        }
    )
    team_games = team_games.merge(previous_lineups, on=["season", "team", "previous_match_id"], how="left")

    appearances_df = appearances_df.merge(
        team_games[["match_id", "season", "team", "previous_match_id", "previous_lineup_available"]],
        on=["match_id", "season", "team"],
        how="left",
    )

    previous_player_keys = {
        (row.match_id, row.team, row.player)
        for row in appearances_df[["match_id", "team", "player"]].itertuples(index=False)
    }

    def _played_previous_game(row):
        previous_match_id = row["previous_match_id"]
        if pd.isna(previous_match_id):
            return pd.NA
        if not bool(row.get("previous_lineup_available")):
            return pd.NA
        return (previous_match_id, row["team"], row["player"]) in previous_player_keys

    appearances_df["played_previous_game"] = appearances_df.apply(_played_previous_game, axis=1)
    appearances_df["shirt_number"] = pd.to_numeric(appearances_df["shirt_number"], errors="coerce").astype("Int64")

    return appearances_df[columns].drop_duplicates(subset=["match_id", "team", "player"]).sort_values(
        ["season", "team", "date", "match_id", "shirt_number", "player"]
    )

def squad_lookup(season, league):
    """Return the squad number based on season and league."""
    season_key = season_to_short_label(season)
    league_normalized = normalize_league_name(league)
    for div, seasons in LEGACY_DIVISIONS.items():
        expected_league = seasons.get(season_key)
        if league_normalized == expected_league:
            return int(div)
    return 1  # Default to squad 1 if not found


def _parse_score_text(score_text):
    """Parse score strings from England Rugby pages, including walkovers."""
    if not score_text:
        return [None, None]

    text = score_text.strip().upper()

    if text == "HWO":
        return ["WO", ""]
    if text == "AWO":
        return ["", "WO"]

    score_match = re.fullmatch(r"(\d+)\s*[-–]\s*(\d+)", text)
    if score_match:
        return [int(score_match.group(1)), int(score_match.group(2))]

    return [None, None]


def _extract_match_id_from_href(href):
    """Extract matchId from href robustly, handling query strings/fragments."""
    if not href:
        return None

    parsed = urlparse(href)
    query_match_ids = parse_qs(parsed.query).get("matchId")
    if query_match_ids and query_match_ids[0].isdigit():
        return query_match_ids[0]

    match = re.search(r"(?:\?|&)matchId=(\d+)", href)
    if match:
        return match.group(1)

    return None


def _normalize_season(season):
    """Normalize season labels to YYYY-YYYY format."""
    return season_to_dash_label(season)


def _parse_results_card_score(score_box):
    """Extract score pair from a results card score container."""
    if not score_box:
        return [None, None]

    home_score_node = score_box.select_one('a.coh-style-numeric-score')
    away_score_node = score_box.select_one('a.coh-style-numeric-right')
    if home_score_node and away_score_node:
        home_text = home_score_node.get_text(strip=True)
        away_text = away_score_node.get_text(strip=True)

        # Numeric score first (normal played fixture)
        parsed_pair = _parse_score_text(f"{home_text} - {away_text}")
        if parsed_pair != [None, None]:
            return parsed_pair

        # Explicit walkover encoding only (HWO/AWO) from visible score cells
        home_token = re.sub(r"[^A-Z0-9]", "", home_text.upper())
        away_token = re.sub(r"[^A-Z0-9]", "", away_text.upper())
        if home_token in {"HWO", "AWO"}:
            return _parse_score_text(home_token)
        if away_token in {"HWO", "AWO"}:
            return _parse_score_text(away_token)

        # Support historic visible WO cell format ['', 'WO'] / ['WO', '']
        if home_token in {"WO", "WO"} and not away_token:
            return ["WO", ""]
        if away_token in {"WO", "WO"} and not home_token:
            return ["", "WO"]

    raw_score_text = score_box.get_text(" ", strip=True)
    raw_token = re.sub(r"[^A-Z0-9]", "", raw_score_text.upper())
    if raw_token in {"HWO", "AWO"}:
        return _parse_score_text(raw_token)

    parsed_raw_score = _parse_score_text(raw_score_text)
    if parsed_raw_score != [None, None]:
        return parsed_raw_score

    return [None, None]


def _parse_results_card_date(card):
    """Extract normalized match date from a results card class list."""
    for class_name in card.get('class', []):
        if not class_name.startswith('cardContainer_'):
            continue

        raw_date = class_name.replace('cardContainer_', '')
        for date_format in ("%A,%d%b%Y", "%a,%d%b%Y"):
            try:
                return pd.to_datetime(raw_date, format=date_format).strftime("%Y-%m-%d")
            except ValueError:
                continue

        return None

    return None


def _score_indicates_played(score):
    """Return True when a score payload indicates the fixture has been played."""
    if not score or len(score) < 2:
        return False

    home, away = score[0], score[1]
    home_text = "" if home is None else str(home).strip().upper()
    away_text = "" if away is None else str(away).strip().upper()

    if home_text == "WO" or away_text == "WO":
        return True

    return home is not None and away is not None


def _has_both_lineups(match_data):
    """Return True when both home/away lineups are present and non-empty."""
    players = match_data.get("players", []) if isinstance(match_data, dict) else []
    if len(players) < 2:
        return False
    return isinstance(players[0], dict) and bool(players[0]) and isinstance(players[1], dict) and bool(players[1])


def _merge_matchcentre_with_results_fallback(matchcentre_match, results_match):
    """Merge match-centre and results-page rows, preferring match-centre where present."""
    if not results_match:
        return matchcentre_match
    if not matchcentre_match:
        return results_match

    merged = dict(matchcentre_match)

    if not _score_indicates_played(merged.get("score")) and _score_indicates_played(results_match.get("score")):
        merged["score"] = results_match.get("score")

    if not merged.get("date") and results_match.get("date"):
        merged["date"] = results_match.get("date")

    if not merged.get("league") and results_match.get("league"):
        merged["league"] = results_match.get("league")

    if not merged.get("teams") and results_match.get("teams"):
        merged["teams"] = results_match.get("teams")
    for field in ("season", "tracked_squad"):
        if not merged.get(field) and results_match.get(field):
            merged[field] = results_match[field]

    matchcentre_players = merged.get("players", []) or []
    fallback_players = results_match.get("players", []) or []
    if matchcentre_players or fallback_players:
        merged["players"] = [
            (matchcentre_players[index] if index < len(matchcentre_players) else None)
            or (fallback_players[index] if index < len(fallback_players) else None)
            or {}
            for index in range(2)
        ]

    return merged


def update_league_wide_data(
    squad=1,
    season="2025/26",
    consolidated_file=None,
    league_history_df=None,
):
    """Fetch every division fixture and available home/away lineup for one EG league."""
    if consolidated_file is None:
        consolidated_file = str(_DATA_DIR / "matches.json")

    summaries = fetch_matches_from_results_page(
        squad=squad,
        season=season,
        league_history_df=league_history_df,
        include_all_teams=True,
    )
    if not summaries:
        logging.warning("No league-wide fixtures found for %s squad %s", season, squad)
        return load_consolidated_matches(consolidated_file), []

    existing_matches = load_consolidated_matches(consolidated_file)
    existing_by_id = {
        str(match.get("match_id")): match
        for match in existing_matches
        if isinstance(match, dict) and match.get("match_id") is not None
    }
    refreshed_matches = []

    for index, summary in enumerate(summaries, start=1):
        match_id = str(summary.get("match_id", ""))
        if not match_id:
            continue

        existing = existing_by_id.get(match_id)
        merged = _merge_matchcentre_with_results_fallback(existing, summary)
        match_date = pd.to_datetime(summary.get("date"), errors="coerce")
        is_future = pd.notna(match_date) and match_date.normalize() > pd.Timestamp.today().normalize()
        if is_future:
            merged.update(
                {
                    "season": summary.get("season"),
                    "league": summary.get("league"),
                    "tracked_squad": summary.get("tracked_squad"),
                    "date": summary.get("date"),
                    "teams": summary.get("teams"),
                    "score": [None, None],
                }
            )
            merged["players"] = (existing or {}).get("players") or summary.get("players") or [{}, {}]
            refreshed_matches.append(merged)
            continue

        if _score_indicates_played(summary.get("score")) and not _has_both_lineups(merged):
            logging.info("Fetching league-wide lineup %d/%d: %s", index, len(summaries), match_id)
            matchcentre_match = fetch_match_data(match_id, tracked_squad=squad)
            merged = _merge_matchcentre_with_results_fallback(matchcentre_match, merged)
            if index < len(summaries):
                time.sleep(random.uniform(2, 5))

        merged["match_id"] = match_id
        refreshed_matches.append(merged)

    all_matches = update_consolidated_file(refreshed_matches, consolidated_file)
    logging.info(
        "League-wide refresh complete for %s squad %s: %d fixtures, %d refreshed records",
        season,
        squad,
        len(summaries),
        len(refreshed_matches),
    )
    return all_matches, refreshed_matches


def get_active_season_squad_pairs(league_history_df=None, seasons=None, squads=None):
    """Return ordered (season, squad_num) pairs from canonical League History when available."""
    if league_history_df is not None and not league_history_df.empty:
        required = {"season", "squad", "league"}
        if required.issubset(set(league_history_df.columns)):
            df = league_history_df.copy()
            df["season"] = df["season"].astype(str).str.strip()
            df["squad"] = df["squad"].astype(str).str.strip()
            df["league"] = df["league"].astype(str).str.strip()

            # Skip non-league seasons (e.g. not entered, pandemic).
            df = df[df["league"] != "-"]

            df["squad_num"] = pd.to_numeric(df["squad"].str.extract(r"^(\d+)", expand=False), errors="coerce")
            df = df[df["squad_num"].notna()].copy()
            df["squad_num"] = df["squad_num"].astype(int)

            if seasons:
                normalized = {normalize_season_arg(season) for season in seasons}
                df = df[df["season"].isin(normalized)]
            if squads:
                df = df[df["squad_num"].isin(set(squads))]

            pairs = sorted({(row.season, int(row.squad_num)) for row in df[["season", "squad_num"]].itertuples(index=False)})
            if pairs:
                return pairs

    # Legacy fallback when League History is unavailable.
    active_squads = squads if squads is not None else sorted(LEGACY_DIVISIONS.keys())
    active_seasons = seasons if seasons is not None else sorted({season for mapping in LEGACY_DIVISIONS.values() for season in mapping.keys()})

    pairs = []
    for season in active_seasons:
        for squad in active_squads:
            if season in LEGACY_DIVISIONS.get(squad, {}):
                pairs.append((season, squad))
    return pairs

def is_match_complete(match_data):
    """Check if match has complete data (score, both team lineups, date)."""
    if not match_data:
        return False
    if not match_data.get('score') or None in match_data.get('score', []):
        return False
    teams = match_data.get('teams', [])
    if not teams or len(teams) < 2:
        return False
    if not match_data.get('date'):
        return False

    season = match_data.get('season')
    league = match_data.get('league')
    squad = squad_lookup(season, league) if season and league else 1
    teams = match_data.get('teams', [])
    includes_eg = any("East Grinstead" in team for team in teams if isinstance(team, str))

    if squad == 1 and includes_eg:
        if not match_data.get('players') or len(match_data.get('players', [])) < 2:
            return False
        if not match_data['players'][0] or not match_data['players'][1]:
            return False

    return True

def get_existing_match_ids_from_consolidated(consolidated_file=None):
    if consolidated_file is None:
        consolidated_file = str(_DATA_DIR / "matches.json")
    """Get set of match IDs from the consolidated matches.json file."""
    existing_ids = set()
    
    if not os.path.exists(consolidated_file):
        logging.info(f"Consolidated file {consolidated_file} doesn't exist yet")
        return existing_ids
    
    try:
        with open(consolidated_file, 'r') as f:
            matches = json.load(f)
        
        for match in matches:
            if 'match_id' in match:
                existing_ids.add(match['match_id'])
        
        logging.info(f"Found {len(existing_ids)} existing matches in consolidated file")
        return existing_ids
        
    except Exception as e:
        logging.error(f"Error reading consolidated file: {e}")
        return existing_ids

def load_consolidated_matches(consolidated_file=None):
    if consolidated_file is None:
        consolidated_file = str(_DATA_DIR / "matches.json")
    """Load all matches from consolidated file."""
    if not os.path.exists(consolidated_file):
        logging.info(f"Consolidated file {consolidated_file} doesn't exist yet")
        return []
    
    try:
        with open(consolidated_file, 'r') as f:
            matches = json.load(f)
        logging.info(f"Loaded {len(matches)} matches from consolidated file")
        return matches
    except Exception as e:
        logging.error(f"Error loading consolidated file: {e}")
        return []

def get_incomplete_match_ids(consolidated_file=None):
    if consolidated_file is None:
        consolidated_file = str(_DATA_DIR / "matches.json")
    """Get match IDs that exist but have incomplete data."""
    incomplete_ids = []
    
    matches = load_consolidated_matches(consolidated_file)
    for match in matches:
        if not is_match_complete(match):
            incomplete_ids.append(match['match_id'])
    
    logging.info(f"Found {len(incomplete_ids)} matches with incomplete data")
    return incomplete_ids

def save_consolidated_matches(matches, consolidated_file=None):
    if consolidated_file is None:
        consolidated_file = str(_DATA_DIR / "matches.json")
    """Save matches to consolidated file, sorted by date."""
    try:
        # Sort by date for consistency
        matches.sort(key=lambda x: x.get('date', ''))
        
        with open(consolidated_file, 'w') as f:
            json.dump(matches, f, indent=4)
        
        logging.info(f"Saved {len(matches)} matches to consolidated file: {consolidated_file}")
        return True
    except Exception as e:
        logging.error(f"Error saving consolidated file: {e}")
        return False

def generate_bootstrap_table(df, title="League Table"):
    # Generate table headers
    headers = ''.join(f'<th id="table{col}">{col}</th>' for col in df.columns)

    # Generate table rows
    rows = ''.join(
        f'<tr{""" class="table-primary fw-bold" """ if row["TEAM"] == "East Grinstead" else ""}>' +
        ''.join(f'<td class="p-1" id="table{{col}}">{row[col]}</td>' for col in df.columns) +
        '</tr>'
        for _, row in df.iterrows()
    )

    # Combine headers and rows into the final HTML table
    table_html = f'''
    <table class="table table-striped table-borderless mx-auto text-center align-middle small" id="leagueTable">
        <thead class="table-danger">
        <tr>{headers}</tr>
        </thead>
        <tbody>
        {rows}
        </tbody>
    </table>
    '''
    return table_html

def get_team_stats_from_table(squad=1, season="2025/26"):
    """Load league table and return dict of team stats."""
    csv_file = f"data/league_table_{season.replace('/', '_')}_squad_{squad}.csv"
    
    if not os.path.exists(csv_file):
        logging.debug(f"No league table found: {csv_file}")
        return {}
    
    try:
        df = pd.read_csv(csv_file)
        
        # Create lookup dict: team name -> {position, points, PD, etc}
        team_stats = {}
        for _, row in df.iterrows():
            team_stats[row['TEAM']] = {
                'position': row.get('#', None),
                'points': row.get('Pts', None),
                'played': row.get('P', None),
                'won': row.get('W', None),
                'drawn': row.get('D', None),
                'lost': row.get('L', None),
                'points_for': row.get('PF', None),
                'points_against': row.get('PA', None),
                'points_difference': row.get('PD', None)
            }
        
        return team_stats
    except Exception as e:
        logging.error(f"Error reading league table {csv_file}: {e}")
        return {}

def fetch_league_table(squad=1, season="2025/26", league_history_df=None):
    """Fetch league table from the England Rugby website."""

    url = f"{get_url(squad=squad, season=season, league_history_df=league_history_df)}#tables"
    
    # Add a random delay to avoid being detected as a bot
    time.sleep(random.uniform(1, 3))
    
    try:
        response = requests.get(url, headers=headers, timeout=10)
        response.raise_for_status()
        
        soup = BeautifulSoup(response.text, 'html.parser')
        table = soup.find_all('table')[0]
        df = pd.read_html(StringIO(str(table)))[0]
        df.rename(columns={"+/-": "PD"}, inplace=True)
    except requests.RequestException as e:
        print(f"Error fetching data: {e}")
        return None
    except IndexError:
        print("No table found on the page")
        return None   

    return df

def fetch_match_ids(squad=1, season="2025/26", league_history_df=None):
    """Fetch match IDs from the England Rugby website."""

    url = f"{get_url(squad=squad, season=season, league_history_df=league_history_df)}#results"
    
    # Add a random delay to avoid being detected as a bot
    time.sleep(random.uniform(1, 3))

    try:
        response = requests.get(url, headers=headers, timeout=30)
        response.raise_for_status()
    except requests.RequestException as e:
        logging.error(f"Error fetching match list: {e}")
        return []

    soup = BeautifulSoup(response.text, 'html.parser')
    links = {
        match_id
        for a in soup.find_all('a', href=True)
        if '/fixtures-and-results/match-centre-community' in a['href']
        for match_id in [_extract_match_id_from_href(a['href'])]
        if match_id
    }
    
    logging.info(f"Found {len(links)} match IDs for {season} squad {squad}")
    return list(links)


def fetch_matches_from_results_page(squad=2, season="2025/26", league_history_df=None, include_all_teams=False):
    """Fetch match summaries for an EG team or the full division results page."""

    url = f"{get_url(squad=squad, season=season, league_history_df=league_history_df, include_team=not include_all_teams)}#results"

    try:
        response = requests.get(url, headers=headers, timeout=30)
        response.raise_for_status()
    except requests.RequestException as e:
        logging.error(f"Error fetching results page for squad {squad}, season {season}: {e}")
        return []

    soup = BeautifulSoup(response.text, 'html.parser')
    cards = soup.find_all('div', class_=lambda class_list: class_list and 'dataContainer' in class_list)

    league = LEGACY_DIVISIONS.get(squad, {}).get(season, f"Squad {squad}")
    if league_history_df is not None and not league_history_df.empty:
        try:
            squad_label = f"{squad}st" if squad == 1 else f"{squad}nd" if squad == 2 else f"{squad}rd"
            match = league_history_df[
                (league_history_df["season"].astype(str) == str(season))
                & (league_history_df["squad"].astype(str) == squad_label)
            ]
            if not match.empty:
                league_val = str(match.iloc[0].get("league", "")).strip()
                if league_val and league_val != "-":
                    league = league_val
        except Exception:
            # Keep legacy fallback when metadata cannot be resolved.
            pass
    season_dash = _normalize_season(season)
    match_data_list = []

    for card in cards:
        match_link = card.find('a', href=lambda href: href and 'match-centre-community' in href)
        if not match_link:
            continue

        match_id = _extract_match_id_from_href(match_link.get('href', ''))
        if not match_id:
            continue

        home_node = card.select_one('.coh-style-hometeam a')
        away_node = card.select_one('.coh-style-away-team a')
        if not home_node or not away_node:
            continue

        teams = [home_node.get_text(strip=True), away_node.get_text(strip=True)]

        score_box = card.select_one('.fnr-scores')
        score = _parse_results_card_score(score_box)

        match_date = _parse_results_card_date(card)
        parsed_match_date = pd.to_datetime(match_date, errors="coerce")
        if pd.notna(parsed_match_date) and parsed_match_date.normalize() > pd.Timestamp.today().normalize():
            score = [None, None]

        match_data_list.append({
            "match_id": match_id,
            "season": season_dash,
            "league": league,
            "tracked_squad": _tracked_squad_label(squad),
            "date": match_date,
            "teams": teams,
            "score": score,
            "logos": [],
            "players": [{}, {}]
        })

    logging.info(f"Parsed {len(match_data_list)} match rows from results page for {season} squad {squad}")
    return match_data_list

def get_players(soup):
    """Extract player lineup from the match page."""
    numbers = [num.text.strip() for num in soup.find_all(class_='c085-lineup-table-player-number')]
    players = [player.text.strip() for player in soup.find_all(class_='c085-lineup-table-player-name-text')]
    
    # Remove duplicates
    players = list(dict.fromkeys(players))

    # Find split index between home and away players
    try:
        split_index = len(numbers) - numbers[::-1].index('15') - 1
        home_players = {n: " ".join(p.split()) for n, p in zip(numbers[:split_index], players[:split_index])}
        away_players = {n: " ".join(p.split()) for n, p in zip(numbers[split_index:], players[split_index:])}
        return [home_players, away_players]
    except ValueError:
        logging.warning("Could not determine team split index.")
        return [{}, {}]

def fetch_match_data(match_id, tracked_squad=None):
    """Fetch and process match details."""
    url = f'{base_url}match-centre-community?matchId={match_id}#lineup'
    
    logging.info(f"Fetching match data for ID {match_id}")

    # Enhanced headers to mimic a real browser
    match_headers = {
        'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
        'Accept-Language': 'en-US,en;q=0.5',
        'Accept-Encoding': 'gzip, deflate, br',
        'DNT': '1',
        'Connection': 'keep-alive',
        'Upgrade-Insecure-Requests': '1',
        'Sec-Fetch-Dest': 'document',
        'Sec-Fetch-Mode': 'navigate',
        'Sec-Fetch-Site': 'none',
        'Cache-Control': 'max-age=0',
        'Sec-Ch-Ua': '"Not_A Brand";v="8", "Chromium";v="120", "Google Chrome";v="120"',
        'Sec-Ch-Ua-Mobile': '?0',
        'Sec-Ch-Ua-Platform': '"macOS"'
    }
    
    # Add a random delay to avoid being detected as a bot
    time.sleep(random.uniform(2, 5))

    try:
        response = requests.get(url, headers=match_headers, timeout=30)
        response.raise_for_status()
    except requests.RequestException as e:
        logging.error(f"Error fetching match {match_id}: {e}")
        return None

    soup = BeautifulSoup(response.text, 'html.parser')

    # Extract score — normal matches use c042-match-score; walkovers use c042-score
    score_tag = soup.find(class_='c042-match-score') or soup.find(class_='c042-score')
    if not score_tag:
        logging.warning(f"Match {match_id} has no score available yet.")
        return None
    
    score = _parse_score_text(score_tag.text.strip())
    if score == [None, None]:
        logging.warning(f"Match {match_id} has invalid score format.")
        return None

    # Extract date
    date_tag = soup.find(id='c042-event-date')
    if not date_tag:
        logging.warning(f"Match {match_id} has no date available.")
        return None
    
    try:
        date_text = date_tag.text.strip()
        date = pd.to_datetime(date_text[:date_text.rfind('202') + 4], format="%A %d %B %Y").strftime("%Y-%m-%d")
    except (ValueError, AttributeError):
        logging.warning(f"Match {match_id} has invalid date format.")
        return None

    if pd.Timestamp(date).normalize() > pd.Timestamp.today().normalize():
        score = [None, None]

    # Calculate season (July to June)
    if date[5:] < "07-01":
        season = f"{int(date[:4])-1}-{date[:4]}"
    else:
        season = f"{date[:4]}-{int(date[:4])+1}"

    # Extract competition
    league_tag = soup.find(id='c042-event-champion')
    if not league_tag:
        logging.warning(f"Match {match_id} has no league information.")
        return None
    league = league_tag.text.strip()

    # Extract team names & logos
    teams = [team.text.strip() for team in soup.find_all(class_='c042-team-name')]
    logos = [img['src'] for img in soup.find_all('img', class_='c042-team-logo')]

    if len(teams) != 2:
        logging.warning(f"Match {match_id} doesn't have exactly 2 teams.")
        return None

    players = get_players(soup)
    tracked_squad_label = _tracked_squad_label(tracked_squad or squad_lookup(season, league))

    match_data = {
        "match_id": match_id,
        "season": season,
        "league": league,
        "tracked_squad": tracked_squad_label,
        "date": date,
        "teams": teams,
        "score": score,
        "logos": logos,
        "players": players
    }

    # Save individual match file as backup
    match_file = str(_DATA_DIR / "match_data" / f"{match_id}.json")
    try:
        with open(match_file, "w") as f:
            json.dump(match_data, f, indent=4)
        logging.info(f"Saved individual match file: {match_file}")
    except Exception as e:
        logging.warning(f"Could not save individual file for {match_id}: {e}")

    return match_data


def _get_match_sources(squad=1, season="2025/26", league_history_df=None):
    """Return match ids and optional prefetched match dict for a squad/season."""
    all_match_ids = fetch_match_ids(squad=squad, season=season, league_history_df=league_history_df)

    # Always parse the results page as a score/date fallback for all squads.
    results_page_matches = fetch_matches_from_results_page(
        squad=squad,
        season=season,
        league_history_df=league_history_df,
    )
    results_by_id = {match["match_id"]: match for match in results_page_matches}

    if results_by_id:
        all_match_ids = sorted(set(all_match_ids) | set(results_by_id.keys()))

    return all_match_ids, results_by_id


def _fetch_match_for_squad(match_id, squad, results_by_id):
    """Fetch one match with match-centre as primary and results page as fallback."""
    _ = squad  # maintained for signature compatibility with existing callers
    matchcentre_match = fetch_match_data(match_id, tracked_squad=squad)
    results_match = results_by_id.get(match_id)
    return _merge_matchcentre_with_results_fallback(matchcentre_match, results_match)

def fetch_new_matches_only(
    squad=1,
    season="2025/26",
    consolidated_file=None,
    league_history_df=None,
    refresh_missing_lineups=False,
):
    if consolidated_file is None:
        consolidated_file = str(_DATA_DIR / "matches.json")
    """Fetch new matches AND re-fetch incomplete ones."""
    all_match_ids, results_by_id = _get_match_sources(squad=squad, season=season, league_history_df=league_history_df)
    
    if not all_match_ids:
        logging.warning("No match IDs found for the season.")
        return []
    
    # Get existing match IDs + rows from consolidated file
    existing_matches = load_consolidated_matches(consolidated_file)
    existing_by_id = {
        str(match.get("match_id")): match
        for match in existing_matches
        if isinstance(match, dict) and match.get("match_id") is not None
    }
    existing_match_ids = set(existing_by_id.keys())
    
    # Get incomplete match IDs (in file but missing data)
    incomplete_match_ids = get_incomplete_match_ids(consolidated_file)
    
    # New matches: not in consolidated file at all
    new_match_ids = [mid for mid in all_match_ids if mid not in existing_match_ids]
    
    # Incomplete matches: in file but missing required baseline data, and still on website
    retry_match_ids = [mid for mid in incomplete_match_ids if mid in all_match_ids]

    # Optional lineup backfill: re-check played fixtures that still lack one/both lineups.
    lineup_retry_ids = []
    if refresh_missing_lineups:
        for mid in all_match_ids:
            existing = existing_by_id.get(str(mid))
            if not existing:
                continue
            if not _score_indicates_played(existing.get("score")):
                continue
            if not _has_both_lineups(existing):
                lineup_retry_ids.append(mid)
    
    # Combine all candidate sets (remove duplicates)
    to_fetch = sorted(set(new_match_ids + retry_match_ids + lineup_retry_ids))

    logging.info(f"Season {season} squad {squad}: {len(all_match_ids)} total matches on website")
    logging.info(f"Found {len(existing_match_ids)} existing matches in consolidated file")
    logging.info(
        "Need to fetch: %d new + %d incomplete + %d lineup-backfill = %d total",
        len(new_match_ids),
        len(retry_match_ids),
        len(lineup_retry_ids),
        len(to_fetch),
    )
    
    if not to_fetch:
        logging.info("All matches already in consolidated file with complete data!")
        return []
    
    # Fetch matches
    fetched_matches = []
    for i, match_id in enumerate(to_fetch, 1):
        if match_id in new_match_ids:
            match_type = "new"
        elif match_id in lineup_retry_ids:
            match_type = "lineup-backfill"
        else:
            match_type = "retry"
        logging.info(f"Fetching ({match_type}) {i}/{len(to_fetch)}: {match_id}")

        match_data = _fetch_match_for_squad(match_id, squad, results_by_id)

        if match_data and is_match_complete(match_data):
            fetched_matches.append(match_data)

        if squad != 2 and i < len(to_fetch):
            time.sleep(random.uniform(3, 7))
    
    logging.info(f"Successfully fetched {len(fetched_matches)} matches ({len(fetched_matches)} complete)")
    return fetched_matches

def update_consolidated_file(new_matches, consolidated_file=None):
    if consolidated_file is None:
        consolidated_file = str(_DATA_DIR / "matches.json")
    """Add new matches or update existing ones in the consolidated file."""
    
    # Load existing matches
    existing_matches = load_consolidated_matches(consolidated_file)
    
    # Create dict for quick lookup and updating
    matches_dict = {match['match_id']: match for match in existing_matches if 'match_id' in match}
    
    # Update or add matches
    added_count = 0
    updated_count = 0
    
    for match in new_matches:
        match_id = match['match_id']
        if match_id in matches_dict:
            # Update existing match (in case we re-fetched incomplete data)
            matches_dict[match_id] = match
            updated_count += 1
        else:
            # Add new match
            matches_dict[match_id] = match
            added_count += 1

    sanitized_future_scores = 0
    today = pd.Timestamp.today().normalize()
    for match in matches_dict.values():
        match_date = pd.to_datetime(match.get("date"), errors="coerce")
        if pd.isna(match_date) or match_date.normalize() <= today:
            continue
        if match.get("score") != [None, None]:
            match["score"] = [None, None]
            sanitized_future_scores += 1
    
    # Convert back to list
    all_matches = list(matches_dict.values())
    
    if added_count == 0 and updated_count == 0 and sanitized_future_scores == 0:
        logging.info("No changes to consolidated file")
        return all_matches
    
    # Save
    if save_consolidated_matches(all_matches, consolidated_file):
        logging.info(
            "Updated consolidated file: %d added, %d updated, %d future placeholder scores cleared",
            added_count,
            updated_count,
            sanitized_future_scores,
        )
    else:
        logging.error("Failed to update consolidated file")
    
    return all_matches


def reconcile_consolidated_from_match_cache(consolidated_file=None, cache_dir=None):
    if consolidated_file is None:
        consolidated_file = str(_DATA_DIR / "matches.json")
    if cache_dir is None:
        cache_dir = str(_DATA_DIR / "match_data")
    """Reconcile consolidated matches using authoritative cached match-centre files."""
    existing_matches = load_consolidated_matches(consolidated_file)
    if not existing_matches:
        return 0

    matches_by_id = {str(match.get("match_id")): match for match in existing_matches if match.get("match_id")}
    cache_files = glob.glob(os.path.join(cache_dir, "*.json"))

    updates = 0
    for cache_file in cache_files:
        try:
            with open(cache_file, "r") as f:
                cached_match = json.load(f)
        except Exception:
            continue

        match_id = str(cached_match.get("match_id", ""))
        if not match_id or match_id not in matches_by_id:
            continue

        target = matches_by_id[match_id]

        if cached_match.get("teams") and target.get("teams") and cached_match.get("teams") != target.get("teams"):
            continue

        cached_score = cached_match.get("score")
        if not cached_score or len(cached_score) < 2:
            continue

        if target.get("score") != cached_score:
            target["score"] = cached_score
            if cached_match.get("league"):
                target["league"] = cached_match["league"]
            if cached_match.get("date"):
                target["date"] = cached_match["date"]
            if cached_match.get("logos"):
                target["logos"] = cached_match["logos"]
            updates += 1

    if updates > 0:
        save_consolidated_matches(list(matches_by_id.values()), consolidated_file)
        logging.info(f"Reconciled {updates} consolidated matches from cached match-centre files")

    return updates

def update_league_data(
    squad=1,
    season="2025/26",
    consolidated_file=None,
    league_history_df=None,
    refresh_missing_lineups=False,
):
    if consolidated_file is None:
        consolidated_file = str(_DATA_DIR / "matches.json")
    """Complete workflow: fetch new matches and update consolidated file."""
    
    # Step 1: Fetch only new matches
    new_matches = fetch_new_matches_only(
        squad=squad,
        season=season,
        consolidated_file=consolidated_file,
        league_history_df=league_history_df,
        refresh_missing_lineups=refresh_missing_lineups,
    )
    
    # Step 2: Update consolidated file with new matches
    all_matches = update_consolidated_file(new_matches, consolidated_file)

    # Step 2b: Reconcile cached match-centre files into consolidated scores
    reconcile_consolidated_from_match_cache(consolidated_file=consolidated_file)
    
    # Step 3: Also fetch/update league table
    try:
        table = fetch_league_table(squad=squad, season=season, league_history_df=league_history_df)
        if table is not None:
            table.to_csv(str(_DATA_DIR / f"league_table_{season.replace('/', '_')}_squad_{squad}.csv"), index=False)
            logging.info(f"Saved league table for {season} squad {squad}")
    except Exception as e:
        logging.error(f"Error fetching league table: {e}")
    
    return all_matches, new_matches

def update_multiple_seasons_and_squads(
    seasons=None,
    squads=None,
    consolidated_file=None,
    league_history_df=None,
    refresh_missing_lineups=False,
):
    """Update data for multiple seasons and squads."""
    if consolidated_file is None:
        consolidated_file = str(_DATA_DIR / "matches.json")
    
    normalized_seasons = [normalize_season_arg(season) for season in seasons] if seasons else None
    pairs = get_active_season_squad_pairs(
        league_history_df=league_history_df,
        seasons=normalized_seasons,
        squads=squads,
    )

    if not pairs:
        logging.warning("No season/squad combinations found to update.")
        return load_consolidated_matches(consolidated_file)
    
    total_new_matches = 0
    
    for season, squad in pairs:
        try:
            logging.info(f"\n=== Updating {season} Squad {squad} ===")
            all_matches, new_matches = update_league_data(
                squad=squad,
                season=season,
                consolidated_file=consolidated_file,
                league_history_df=league_history_df,
                refresh_missing_lineups=refresh_missing_lineups,
            )
            total_new_matches += len(new_matches)
        except Exception as e:
            logging.error(f"Error updating {season} squad {squad}: {e}")
    
    # Refresh only the requested divisions; keep existing table data for failed requests.
    build_league_tables_json(
        output_file=str(_DATA_DIR / "league_tables.json"),
        league_history_df=league_history_df,
        seasons=normalized_seasons,
        squads=squads,
        preserve_existing=True,
    )
    
    # Final summary
    final_matches = load_consolidated_matches(consolidated_file)
    logging.info(f"\n=== SUMMARY ===")
    logging.info(f"Total new matches fetched: {total_new_matches}")
    logging.info(f"Total matches in consolidated file: {len(final_matches)}")
    
    return final_matches

def get_current_season_label():
    """Return current season label in YYYY/YY format (season starts in July)."""
    now = datetime.now()
    start_year = now.year if now.month >= 7 else now.year - 1
    return f"{start_year}/{str((start_year + 1) % 100).zfill(2)}"

def normalize_season_arg(season):
    """Normalize CLI season argument to configured YYYY/YY labels (e.g., 2025/26)."""
    if not season:
        return None

    season = season.strip()

    if re.match(r"^\d{4}/\d{2}$", season):
        return season

    dash_match = re.match(r"^(\d{4})-(\d{4})$", season)
    if dash_match:
        start_year = int(dash_match.group(1))
        end_year = int(dash_match.group(2))
        if end_year == start_year + 1:
            return f"{start_year}/{str(end_year % 100).zfill(2)}"

    return season


def get_configured_seasons(squads=None):
    """Return sorted configured seasons, optionally constrained to specific squads."""
    if squads is None:
        squads = LEGACY_DIVISIONS.keys()

    configured = set()
    for squad in squads:
        configured.update(LEGACY_DIVISIONS.get(squad, {}).keys())
    return sorted(configured)

def ensure_historical_league_table_cache(current_season=None):
    """Ensure historical league table CSVs exist; fetch only missing historical files."""
    if current_season is None:
        current_season = get_current_season_label()

    for squad, squad_seasons in LEGACY_DIVISIONS.items():
        for season in sorted(squad_seasons.keys()):
            if season == current_season:
                continue

            csv_file = str(_DATA_DIR / f"league_table_{season.replace('/', '_')}_squad_{squad}.csv")
            if os.path.exists(csv_file):
                continue

            try:
                logging.info(f"Caching historical league table for {season} squad {squad}")
                table = fetch_league_table(squad=squad, season=season)
                if table is not None:
                    os.makedirs(str(_DATA_DIR), exist_ok=True)
                    table.to_csv(csv_file, index=False)
                    logging.info(f"Cached historical table: {csv_file}")
                else:
                    logging.warning(f"No historical table data returned for {season} squad {squad}")
            except Exception as e:
                logging.error(f"Error caching historical table for {season} squad {squad}: {e}")

def update_current_season_with_historical_cache(squads=None, consolidated_file=None):
    """Cache historical league tables once, then update current season only."""
    if consolidated_file is None:
        consolidated_file = str(_DATA_DIR / "matches.json")
    if squads is None:
        squads = [1, 2]

    current_season = get_current_season_label()
    logging.info(f"Current season resolved as {current_season}")

    league_history_df = None
    try:
        from python.data import DataExtractor

        extractor = DataExtractor()
        league_history_df = extractor.extract_league_history()
    except Exception as exc:
        logging.warning("Could not load League History for season/squad filtering: %s", exc)

    ensure_historical_league_table_cache(current_season=current_season)
    return update_multiple_seasons_and_squads(
        seasons=[current_season],
        squads=squads,
        consolidated_file=consolidated_file,
        league_history_df=league_history_df,
    )

def generate_data_report(consolidated_file=None):
    if consolidated_file is None:
        consolidated_file = str(_DATA_DIR / "matches.json")
    """Generate a report of data completeness."""
    matches = load_consolidated_matches(consolidated_file)
    
    if not matches:
        print("No matches found in consolidated file")
        return {}
    
    by_league = {}
    complete_count = 0
    
    for match in matches:
        league = match.get('league', 'Unknown')
        season = match.get('season', 'Unknown')
        key = f"{season} - {league}"
        
        if key not in by_league:
            by_league[key] = {'total': 0, 'complete': 0, 'teams': set()}
        
        by_league[key]['total'] += 1
        by_league[key]['teams'].update(match.get('teams', []))
        
        if is_match_complete(match):
            by_league[key]['complete'] += 1
            complete_count += 1
    
    print("\n=== DATA COMPLETENESS REPORT ===")
    print(f"Total matches: {len(matches)}")
    print(f"Complete matches: {complete_count} ({100*complete_count/len(matches) if matches else 0:.1f}%)")
    print(f"Incomplete matches: {len(matches) - complete_count}")
    print("\nBy league/season:")
    
    for key, stats in sorted(by_league.items()):
        completeness = 100 * stats['complete'] / stats['total'] if stats['total'] > 0 else 0
        print(f"\n{key}:")
        print(f"  Matches: {stats['complete']}/{stats['total']} complete ({completeness:.1f}%)")
        print(f"  Teams: {len(stats['teams'])}")
        team_list = sorted(stats['teams'])[:5]
        if len(stats['teams']) > 5:
            print(f"  Sample: {', '.join(team_list)}...")
        else:
            print(f"  Teams: {', '.join(team_list)}")
    
    return by_league

def save_summary_match_data(matches, output_file=None):
    if output_file is None:
        output_file = str(_DATA_DIR / "matches_summary.csv")
    """Save CSV summary with match results (without temporal league table data)."""
    
    rows = []
    for match in matches:
        home_team = match['teams'][0] if len(match.get('teams', [])) > 0 else ''
        away_team = match['teams'][1] if len(match.get('teams', [])) > 1 else ''
        
        rows.append({
            'match_id': match['match_id'],
            'season': match['season'],
            'league': match['league'],
            'date': match['date'],
            'home_team': home_team,
            'away_team': away_team,
            'home_score': match['score'][0] if match.get('score') and match['score'][0] is not None else '',
            'away_score': match['score'][1] if match.get('score') and match['score'][1] is not None else '',
        })
    
    df = pd.DataFrame(rows)
    df.to_csv(output_file, index=False)
    logging.info(f"Saved match summary with {len(df)} matches to {output_file}")
    print(f'Created CSV with {len(matches)} matches')
    print(f'Saved to {output_file}')
    print(f'League table data available separately in data/league_table_*.csv files')

def build_league_tables_json(
    output_file=None,
    db_path=None,
    con=None,
    league_history_df=None,
    seasons=None,
    squads=None,
    preserve_existing=True,
):
    """Build league_tables.json by fetching all league tables directly from the RFU website
    using division_id and competition_id from League History (canonical source).
    
    Seasons without a league entry are skipped (e.g., 2016/17 when not entered, 2020/21 covid).
    When seasons/squads filters are provided and preserve_existing=True, previously
    saved seasons are retained and only refreshed buckets are replaced.
    """
    if output_file is None:
        output_file = str(_DATA_DIR / "league_tables.json")
    
    import duckdb
    import pandas as pd
    from python.rfu_team_data import fetch_league_table_for_season, EGRFC_SQUAD_TEAM_IDS
    
    # Load League History metadata
    if league_history_df is None:
        try:
            from python.data import DataExtractor
            extractor = DataExtractor()
            league_history_df = extractor.extract_league_history()
            logging.info("Loaded League History with %d rows", len(league_history_df))
        except Exception as exc:
            logging.error("Could not load League History from Google Sheets: %s", exc)
            return {}
    
    if league_history_df.empty:
        logging.error("League History is empty")
        return {}
    
    target_seasons = None
    if seasons:
        target_seasons = {normalize_season_arg(season) for season in seasons}
    target_squads = None
    if squads:
        target_squads = {int(squad) for squad in squads}

    # Build league tables by fetching from RFU for each season/squad combination
    refreshed_data: dict = {"seasons": []}
    squad_num_map = {"1st": "1", "2nd": "2", "3rd": "3"}
    
    # Get unique season/squad combinations from League History
    season_squad_combos = league_history_df[['season', 'squad', 'league', 'competition_id', 'division_id']].drop_duplicates()
    if target_seasons is not None:
        season_squad_combos = season_squad_combos[season_squad_combos['season'].isin(target_seasons)]
    if target_squads is not None:
        season_squad_combos = season_squad_combos[
            season_squad_combos['squad'].astype(str).str.extract(r'^(\d+)', expand=False).astype('Int64').isin(target_squads)
        ]

    if season_squad_combos.empty:
        logging.warning("No league table season/squad combinations matched filters; leaving existing JSON unchanged")
        if preserve_existing and os.path.exists(output_file):
            try:
                with open(output_file, "r") as f:
                    return json.load(f)
            except Exception:
                return {}
        return {}

    logging.info("Processing %d season/squad combinations from League History", len(season_squad_combos))
    
    for _, row in season_squad_combos.iterrows():
        season_slash = row['season']
        squad_label = row['squad']
        league_name = row['league']
        competition_id = row['competition_id']
        division_id = row['division_id']
        
        # Skip seasons not entered in a league
        if league_name == '-' or pd.isna(league_name):
            logging.info("Skipping %s %s (not entered in league)", season_slash, squad_label)
            continue
        
        try:
            # Get team_id for this squad
            team_id = EGRFC_SQUAD_TEAM_IDS.get(squad_label)
            if not team_id:
                logging.warning("Unknown squad: %s", squad_label)
                continue
            
            # Convert season format YYYY/YY → YYYY-YYYY for RFU URL
            season_year = int(season_slash.split('/')[0])
            season_dash = f"{season_year}-{season_year + 1}"
            
            logging.info("Fetching from RFU: %s %s (competition_id=%s, division_id=%s, season=%s)",
                        season_slash, squad_label, competition_id, division_id, season_dash)
            
            # Fetch league table from RFU using competition/division IDs (preferred over team-based lookup)
            table_rows = fetch_league_table_for_season(
                team_id=team_id, 
                season=season_dash,
                competition_id=int(competition_id) if pd.notna(competition_id) else None,
                division_id=int(division_id) if pd.notna(division_id) else None
            )
            
            if not table_rows:
                logging.warning(
                    "No league table data returned for %s %s; existing standings will be retained if available",
                    season_slash,
                    squad_label,
                )
                continue
            
            # Add to league_data
            squad_num = squad_num_map.get(squad_label, squad_label)
            squad_name = f"{squad_label} Team"
            
            if season_slash not in refreshed_data:
                refreshed_data[season_slash] = {}
                refreshed_data["seasons"].append(season_slash)
            
            if squad_num not in refreshed_data[season_slash]:
                refreshed_data[season_slash][squad_num] = {
                    "squad": squad_name,
                    "division": league_name,
                    "tables": [],
                }
            
            # Convert RFU rows to our format
            for rfu_row in table_rows:
                refreshed_data[season_slash][squad_num]["tables"].append({
                    "position": int(rfu_row.get('#', 0)) if rfu_row.get('#') is not None else 0,
                    "team": rfu_row.get('TEAM', ''),
                    "played": int(rfu_row.get('P', 0)) if rfu_row.get('P') is not None else 0,
                    "won": int(rfu_row.get('W', 0)) if rfu_row.get('W') is not None else 0,
                    "drawn": int(rfu_row.get('D', 0)) if rfu_row.get('D') is not None else 0,
                    "lost": int(rfu_row.get('L', 0)) if rfu_row.get('L') is not None else 0,
                    "pointsFor": int(rfu_row.get('PF', 0)) if rfu_row.get('PF') is not None else 0,
                    "pointsAgainst": int(rfu_row.get('PA', 0)) if rfu_row.get('PA') is not None else 0,
                    "pointsDifference": int(rfu_row.get('PD', 0)) if rfu_row.get('PD') is not None else 0,
                    "bonusPoints": int(rfu_row.get('BP', 0)) if rfu_row.get('BP') is not None else 0,
                    "points": int(rfu_row.get('Pts', 0)) if rfu_row.get('Pts') is not None else 0,
                })
            
            logging.info("Added %d teams for %s %s", len(table_rows), season_slash, squad_label)
        
        except Exception as exc:
            logging.warning("Could not fetch %s %s from RFU: %s", season_slash, squad_label, exc)
            continue

    # Preserve existing seasons and failed divisions during both targeted and full refreshes.
    use_preserve = bool(preserve_existing and os.path.exists(output_file))
    if use_preserve:
        try:
            with open(output_file, "r") as f:
                final_data = json.load(f)
            if not isinstance(final_data, dict):
                final_data = {"seasons": []}
        except Exception:
            final_data = {"seasons": []}
    else:
        final_data = {"seasons": []}

    for season_key in refreshed_data.get("seasons", []):
        if season_key not in final_data:
            final_data[season_key] = {}
        for squad_key, payload in refreshed_data[season_key].items():
            final_data[season_key][squad_key] = payload
    
    # Sort seasons in descending order (newer first)
    final_data["seasons"] = sorted([key for key in final_data.keys() if key != "seasons"], reverse=True)
    
    # Save to JSON
    try:
        os.makedirs(os.path.dirname(output_file) or ".", exist_ok=True)
        with open(output_file, "w") as f:
            json.dump(final_data, f, indent=2)
        logging.info("Generated %s with %d seasons", output_file, len(final_data["seasons"]))
        print(f"Generated {output_file} ({len(final_data['seasons'])} seasons)")
        return final_data
    except Exception as exc:
        logging.error("Error saving %s: %s", output_file, exc)
        return {}


def main():
    """Main function to fetch and save match data."""
    parser = argparse.ArgumentParser(description="Scrape England Rugby match data.")
    parser.add_argument("--squad", required=False, help="Squad (1 or 2)", default=None, type=int)
    parser.add_argument("--season", required=False, help="Season (e.g., 2025/26)", default=None)
    parser.add_argument("--file", required=False, help="Consolidated match data file", default=str(_DATA_DIR / "matches.json"))
    parser.add_argument("--all", action="store_true", help="Full refresh for all configured seasons and squads")
    parser.add_argument(
        "--all-teams",
        action="store_true",
        help="Force lineup backfill for all played fixtures (all teams in each league where RFU lineups exist)",
    )

    args = parser.parse_args()

    league_history_df = None
    try:
        from python.data import DataExtractor

        extractor = DataExtractor()
        league_history_df = extractor.extract_league_history()
    except Exception as exc:
        logging.warning("Could not load League History from Google Sheets: %s", exc)

    valid_squads = sorted({s for _, s in get_active_season_squad_pairs(league_history_df=league_history_df)})
    if args.squad is not None and valid_squads and args.squad not in valid_squads:
        parser.error(f"Invalid --squad value '{args.squad}'. Valid options: {valid_squads}")

    normalized_season = normalize_season_arg(args.season)

    if normalized_season:
        valid_pairs = get_active_season_squad_pairs(
            league_history_df=league_history_df,
            squads=[args.squad] if args.squad else None,
        )
        valid_seasons = sorted({season for season, _ in valid_pairs})
        if normalized_season not in valid_seasons:
            parser.error(
                f"Invalid --season value '{args.season}'. "
                f"Valid options: {', '.join(valid_seasons)}"
            )

    if args.all:
        # Full refresh for all seasons and squads
        update_multiple_seasons_and_squads(
            consolidated_file=args.file,
            league_history_df=league_history_df,
            refresh_missing_lineups=args.all_teams,
        )
    elif args.squad is not None and normalized_season:
        # Update specific squad and season
        all_matches, new_matches = update_league_data(
            squad=args.squad,
            season=normalized_season,
            consolidated_file=args.file,
            league_history_df=league_history_df,
            refresh_missing_lineups=args.all_teams,
        )
        logging.info(f"Update complete: {len(new_matches)} new matches added")
    elif normalized_season:
        # Update all squads configured for a specific season
        logging.info(f"Updating all configured squads for season {normalized_season}")
        update_multiple_seasons_and_squads(
            seasons=[normalized_season],
            squads=None,
            consolidated_file=args.file,
            league_history_df=league_history_df,
            refresh_missing_lineups=args.all_teams,
        )
    elif args.squad is not None:
        # Update all seasons configured for a specific squad
        logging.info(f"Updating all configured seasons for squad {args.squad}")
        update_multiple_seasons_and_squads(
            seasons=None,
            squads=[args.squad],
            consolidated_file=args.file,
            league_history_df=league_history_df,
            refresh_missing_lineups=args.all_teams,
        )
    else:
        # Default: cache historical seasons once, then update current season only
        logging.info("No specific squad/season specified. Caching historical league tables and updating current season...")
        update_current_season_with_historical_cache(
            squads=None,
            consolidated_file=args.file,
        )

    # Generate data quality report
    print("\n" + "="*50)
    generate_data_report(args.file)
    print("="*50 + "\n")
    
    # Save summary CSV
    save_summary_match_data(load_consolidated_matches(args.file), output_file=str(_DATA_DIR / "matches_summary.csv"))
    
    # Generate frontend-ready league tables JSON
    print("="*50)
    print("Generating frontend league tables JSON...")
    build_league_tables_json(output_file=str(_DATA_DIR / "league_tables.json"), league_history_df=league_history_df)
    print("="*50 + "\n")

if __name__ == "__main__":
    main()