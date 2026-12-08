"""Canonical data backend for EGRFC stats.
"""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import date, datetime
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd

from python.appearance_estimates import load_appearance_estimates
from python.data import (
    HISTORIC_PITCHERO_SEASON_IDS,
    PITCHERO_OPPOSITION_CANONICAL_NAMES,
    DataExtractor,
    canonical_pitchero_opposition,
    clean_name,
)
from python.league_data import (
    build_rfu_games_dataframe,
    build_rfu_player_appearances_dataframe,
    load_consolidated_matches,
)
from python.utils.normalization import (
    is_egrfc_team_name,
    normalize_lookup_key,
    normalize_team_name,
    season_start_year,
)
from python.utils.opposition import (
    opposition_club_name,
    split_opposition_components,
    team_number_to_ordinal_label,
)

logger = logging.getLogger(__name__)


PITCHERO_TO_GOOGLE_CANONICAL_NAMES = {
    "Daniel Arnold": "Dan Arnold",
    "Christopher Pentney": "Chris Pentney",
    "Joshua Brimecombe": "Josh Brimecombe",
    "Matthew EDWARDS": "Matthew Edwards",
    "Oliver Adams": "Ollie Adams",
    "Peter Morley": "Pete Morley",
    "Thomas Byron": "Tom Byron",
    "Thomas Halligey": "Tom Halligey",
    "Alistair Moffatt": "Ali Moffatt",
    "Bertram Beanland": "Bertie Beanland",
    "Olivier Hodge": "Oli Hodge",
    "Oliver Hodge": "Oli Hodge",
    "Benjamin Green": "Ben Green",
    "Benjamin Tottman": "Ben Tottman",
    "Aaronn Boczek": "Aaron Boczek",
    "Samuel Spriddell": "Sam Spriddell",
    "S Lindsay": "Sam Lindsay-McCall",
    "Benjamin Saunders": "Ben Saunders",
    "David Bridges": "Dave Bridges",
    "Oliver Billin": "Oli Billin",
    "Benjamin Beard": "Ben Beard",
    "E O'Donoghue": "Eoin O'Donoghue",
    "E O\u2019Donoghue": "Eoin O'Donoghue",
    "E O\u00e2\u0080\u0099Donoghue": "Eoin O'Donoghue",
    "Christopher May-Miller": "Chris May-Miller",
    "D Arnold": "Dan Arnold",
    "J Skipworth": "Jack Skipworth",
    "William Roberts": "Will Roberts",
    "M Brooke": "Matt Brooke",
    "Samuel Musgrave": "Sam Musgrave",
    "Alexander Jackson": "Alex Jackson",
    "B Gray": "Ben Gray",
    "Charles Pullen": "Charlie Pullen",
    "Daniel Billin": "Dan Billin",
    "H Weller": "Henry Weller",
    "R Thomas": "Ryland Thomas",
    "Titch Mitchell": "James Mitchell",
    "Benjamin Slingsby": "Ben Slingsby",
    "Daniel Poulton": "Dan Poulton",
    "Dante maynard": "Dante Maynard",
    "Eoin O’Donoghue": "Eoin O'Donoghue",
    "John Lear": "Jon Lear",
    "Jonathan Martin": "Jonny Martin",
    "Josh Brimmecombe": "Josh Brimecombe",
    "Jozef Boczek": "Joe Boczek",
    "Jose Eduardo Fernandez-Oliva Fernandez": "Edu Fernandez",
    "Edward Arundell": "Ed Arundell",
    "mark lewis": "Mark Lewis",
    "Oliver Johnston": "Ollie Johnston",
    "PATRICK THOMSON": "Patrick Thomson",
    "Owen R Jones": "Owen Jones",
    "Samuel Johnston": "Sam Johnston",
    "Zach Bradbury": "Zack Bradbury",
    "Artemus Maynard": "Artemis Maynard",
    "Barley O’Conor": "Barley O'Conor",
}



# Some players appear under multiple display names across sources.
# We only collapse aliases within the same game_id to avoid merging genuinely
# distinct players who share similar names.
IN_GAME_PLAYER_ALIAS_CANONICAL = {
    "Sam Lindsay": "Sam Lindsay-McCall",
}

MANUAL_PITCHERO_URL_OVERRIDES = {
    "2025-03-01_2nd_Trinity": "https://www.egrfc.com/teams/142069/match-centre/0-6179893/events",
}

# Pitchero fixtures listed under their original date after being rescheduled.
MANUAL_PITCHERO_DATE_OVERRIDES = {
    "2022-09-24_2nd_Haywards_Heath": "2022-10-01",
}
PITCHERO_GAME_ID_DATE_ALIASES = {
    old_id: f"{new_date}{old_id[10:]}" for old_id, new_date in MANUAL_PITCHERO_DATE_OVERRIDES.items()
}


PITCHERO_PRIMARY_SOURCE_SEASONS = {
    season
    for season in HISTORIC_PITCHERO_SEASON_IDS.keys()
    if re.match(r"^\d{4}/\d{2}$", str(season)) and int(str(season)[:4]) <= 2023
}

# Source precedence: lower rank = higher priority.
#
# This constant is the single definition of which source wins in all conflict
# resolution logic across the build pipeline. It is applied in four places:
#
#   _build_int_game_candidates()  — assigns source_rank; flags conflicts vs best source
#   _build_int_games_resolved()   — picks lowest-rank winner per match_group_key
#   _build_games()                — _quality_score uses _source_priority to dominate dedup
#   _build_player_appearances()   — keeps only the highest-priority lineup per game_id
#   _build_season_scorers()       — keeps only the highest-priority scorer row per game+player
#
# "google"   (0): Google Sheets. Canonical for all seasons from 2021/22 onwards.
#                  Manual corrections live here; always preferred when present.
# "pitchero" (1): Pitchero fixture/event scrape cache. Primary for historic seasons
#                  (see PITCHERO_PRIMARY_SOURCE_SEASONS). Provides URLs and scorer data
#                  that Google Sheets does not capture for modern seasons.
# "rfu"      (2): RFU results feed. Lowest priority; used only to fill gaps that
#                  neither Google nor Pitchero covers.
SOURCE_PRECEDENCE = {
    "google": 0,
    "pitchero": 1,
    "rfu": 2,
}

SCORER_STAGE_COLUMNS = [
    "game_id",
    "squad",
    "date",
    "season",
    "game_type",
    "player",
    "tries",
    "conversions",
    "penalties",
    "drop_goals",
    "points",
    "source",
]

GAMES_STAGE_COLUMNS = [
    "game_id",
    "date",
    "season",
    "squad",
    "competition",
    "game_type",
    "opposition",
    "opposition_club",
    "opposition_squad",
    "home_away",
    "pf",
    "pa",
    "result",
    "captain",
    "motm",
    "vc1",
    "vc2",
    "tries_scorers",
    "conversions_scorers",
    "penalties_scorers",
    "drop_goals_scorers",
    "pitchero_match_url",
    "source",
]

APPEARANCE_STAGE_COLUMNS = [
    "game_id",
    "squad",
    "date",
    "season",
    "game_type",
    "player",
    "shirt_number",
    "position",
    "unit",
    "is_captain",
    "is_vc",
    "is_starter",
    "source",
]

EXPORT_JSON_COLUMNS = {
    "games": {
        "tries_scorers": "object",
        "conversions_scorers": "object",
        "penalties_scorers": "object",
        "drop_goals_scorers": "object",
    },
    "season_summary_enriched": {
        "topPointScorerPlayers": "array",
        "topTryScorerPlayers": "array",
        "topAppearancePlayers": "array",
    },
    "squad_stats_enriched": {
        "playerCounts": "object",
    },
    "squad_position_profiles_enriched": {
        "playerCounts": "object",
    },
    "player_profiles_canonical": {
        "scoringCareer": "object",
        "scoringThisSeason": "object",
        "otherPositions": "array",
    },
}

EXPORT_TABLE_NAMES = [
    "ref_pitchero_player_name_overrides",
    "ref_pitchero_opposition_overrides",
    "ref_pitchero_match_url_overrides",
    "league_history",
    "league_table_standings",
    "games_stage_google",
    "games_stage_pitchero",
    "games_stage_rfu",
    "int_game_candidates",
    "int_games_resolved",
    "player_appearances_stage_google",
    "player_appearances_stage_pitchero",
    "player_appearances_stage_rfu",
    "scorers_stage_google",
    "scorers_stage_pitchero",
    "scorers_stage_rfu",
    "games",
    "games_rfu",
    "player_appearances",
    "player_appearances_rfu",
    "lineouts",
    "set_piece",
    "season_scorers",
    "players",
    "player_awards",
    "season_summary_enriched",
    "squad_stats_enriched",
    "squad_position_profiles_enriched",
    "squad_continuity_enriched",
    "squad_stats_with_thresholds_enriched",
    "player_profiles_canonical",
]

EXPORT_VIEW_NAMES = [
    "v_tries_by_position",
    "v_season_results",
    "v_rfu_team_games",
    "v_rfu_squad_size",
    "v_rfu_match_retention",
    "v_rfu_average_retention",
    "v_rfu_lineup_coverage",
    "v_red_zone",
]


@dataclass(frozen=True)
class SourceStageBundle:
    source: str
    games: pd.DataFrame
    appearances: pd.DataFrame
    scorers: pd.DataFrame


def _mode_or_none(series: pd.Series) -> str | None:
    values = series.dropna()
    if values.empty:
        return None
    modes = values.mode()
    if modes.empty:
        return None
    return str(modes.iloc[0])


def _safe_date(series: pd.Series) -> pd.Series:
    parsed = pd.to_datetime(series, errors="coerce", format="%Y-%m-%d")
    missing = parsed.isna()
    if missing.any():
        parsed.loc[missing] = pd.to_datetime(series.loc[missing], errors="coerce", dayfirst=True)
    return parsed.dt.date


def _normalise_dates_for_json(df: pd.DataFrame) -> pd.DataFrame:
    """Render all date-like values as YYYY-MM-DD strings for JSON exports."""
    if df.empty:
        return df

    normalized = df.copy()
    for column in normalized.columns:
        series = normalized[column]

        if pd.api.types.is_datetime64_any_dtype(series):
            normalized[column] = series.dt.strftime("%Y-%m-%d").where(series.notna(), None)
            continue

        if series.dtype == "object":
            # Handle Python date/datetime objects and ISO datetime strings in object columns.
            if series.map(lambda value: isinstance(value, (date, datetime))).any():
                normalized[column] = series.map(
                    lambda value: value.strftime("%Y-%m-%d") if isinstance(value, (date, datetime)) else value
                )
            elif str(column).lower() == "date" or str(column).lower().endswith("_date"):
                parsed = pd.to_datetime(series, errors="coerce")
                if parsed.notna().any():
                    normalized[column] = parsed.dt.strftime("%Y-%m-%d").where(parsed.notna(), series)

    return normalized


def _yes_no_to_bool(series: pd.Series) -> pd.Series:
    return series.fillna("").astype(str).str.strip().str.upper().isin(["Y", "YES", "TRUE", "X", "1"])


def _split_opposition_club_team(name: Any) -> tuple[str, int | None]:
    """Split opposition display name into (club_name, team_number).

    Examples:
    - "Haywards Heath" -> ("Haywards Heath", None)
    - "Haywards Heath II" -> ("Haywards Heath", 2)
    - "Pulborough 2s" -> ("Pulborough", 2)
    """
    return split_opposition_components(name)


def _opposition_club_name(name: Any) -> str:
    return opposition_club_name(name)


def _team_number_to_label(team_number: int | None) -> str | None:
    return team_number_to_ordinal_label(team_number)


def _canonical_game_id(match_date: Any, squad: Any, opposition: Any) -> str:
    club = _opposition_club_name(opposition)
    return f"{match_date}_{squad}_{club}".replace(" ", "_").replace("/", "")


def _canonicalize_game_id(
    game_id: Any,
    match_date: Any | None = None,
    squad: Any | None = None,
    opposition: Any | None = None,
) -> str:
    """Return canonical club-only game_id from available row fields or legacy id text."""
    if match_date is not None and squad and opposition:
        return _canonical_game_id(match_date, squad, opposition)

    game_id_text = str(game_id or "").strip()
    if not game_id_text:
        return ""

    # Legacy shape: YYYY-MM-DD_<squad>_<opposition_with_optional_team_suffix>
    match = re.match(r"^(\d{4}-\d{2}-\d{2})_([^_]+)_(.+)$", game_id_text)
    if not match:
        return game_id_text

    date_text, squad_text, opposition_text = match.groups()
    opposition_text = opposition_text.replace("_", " ").strip()
    return _canonical_game_id(date_text, squad_text, opposition_text)


def _season_sort_key(season: Any) -> tuple[int, str]:
    season_text = str(season or "").strip()
    match = re.match(r"^(\d{4})-(\d{4})$", season_text)
    if match:
        return (int(match.group(1)), season_text)
    return (-1, season_text)


def _season_start_year(season: Any) -> int | None:
    return season_start_year(season)


def _canonical_player_name(name: Any) -> Any:
    if pd.isna(name):
        return name
    return PITCHERO_TO_GOOGLE_CANONICAL_NAMES.get(str(name).strip(), str(name).strip())


def _canonical_player_name_for_season(name: Any, season: Any) -> Any:
    """Resolve scorer aliases that are ambiguous across eras.

    Pitchero uses "S Lindsay" for two different players:
    - pre-2021/22: Sam Lindsay
    - 2021/22 onward: Sam Lindsay-McCall
    """
    canonical = _canonical_player_name(name)
    text = str(name or "").strip()
    if text != "S Lindsay":
        return canonical

    season_text = str(season or "").strip()
    if season_text and season_text < "2021/22":
        return "Sam Lindsay"
    return "Sam Lindsay-McCall"


def _canonical_pitchero_opposition_name(name: Any) -> Any:
    return canonical_pitchero_opposition(name)


def _is_empty_jsonish(value: Any) -> bool:
    if value is None or pd.isna(value):
        return True
    text = str(value).strip()
    return text in {"", "{}", "null", "None"}


def _parse_scorer_payload(value: Any) -> dict[str, int]:
    if value is None or pd.isna(value):
        return {}

    if isinstance(value, dict):
        payload = value
    elif isinstance(value, str):
        text = value.strip()
        if text in {"", "{}", "null", "None"}:
            return {}
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            return {}
    else:
        return {}

    parsed: dict[str, int] = {}
    for name, count in payload.items():
        player_name = str(name).strip()
        if not player_name:
            continue
        numeric_count = pd.to_numeric(count, errors="coerce")
        if pd.isna(numeric_count):
            continue
        parsed_count = int(numeric_count)
        if parsed_count <= 0:
            continue
        parsed[player_name] = parsed_count
    return parsed


def _normalise_scorer_payload_names(
    value: Any,
    player_lookup: dict[tuple[str, str], str] | None = None,
) -> str | None:
    payload = _parse_scorer_payload(value)
    if not payload:
        return None if _is_empty_jsonish(value) else json.dumps({})

    player_lookup = player_lookup or {}
    normalized: dict[str, int] = {}
    for raw_name, count in payload.items():
        player_name = player_lookup.get((str(raw_name).strip(), clean_name(raw_name)))
        if not player_name:
            player_name = player_lookup.get((clean_name(raw_name), clean_name(raw_name)))
        if not player_name:
            player_name = _canonical_player_name(raw_name)

        player_name = str(player_name).strip()
        if not player_name:
            continue
        normalized[player_name] = normalized.get(player_name, 0) + count

    return json.dumps(normalized)


def _apply_pitchero_supplemental_enrichment(db_path: Path, project_root: Path) -> dict[str, int]:
    """Apply URL/scorer supplements from optional artefact files to the ``games`` table.

    Why this runs after ``build()``
    --------------------------------
    The main build pipeline sources game data from Google Sheets, the Pitchero cache
    JSON, and the RFU feed.  None of those sources have complete Pitchero match page
    URLs or full scorer payloads for every historical fixture.  A separate, on-demand
    scraping workflow (``python/merge_rfu_backend_games.py`` and related scripts) can
    produce richer artefact CSV/JSON files, but those files only exist when the
    scraping workflow has been run — they are *not* always present.

    This function is therefore deliberately post-build and optional: the main build
    produces a correct, internally consistent database without it.  When the artefact
    files are available, running this function backfills additional metadata that the
    main pipeline cannot supply.

    It is safe to re-run: every UPDATE checks that the target field is NULL before
    writing, so it will never overwrite data that the main build already populated.

    After this function returns, ``rebuild_post_enrichment()`` must be called to
    propagate backfilled scorer data into ``season_scorers``, ``players``,
    and ``player_profiles_canonical``.

    Sub-steps
    ---------
    1. **Manual URL overrides** — hard-coded ``MANUAL_PITCHERO_URL_OVERRIDES`` dict.
       No external files required.  Applied unconditionally.

    2. **Candidate URL backfill** — reads one of:
       - ``data/full_scrape_remaining_best_candidates.csv``  (preferred)
       - ``data/full_scrape_reconcile_candidates.csv``  (fallback)
       Generated by the full-scrape reconciliation workflow.  Skipped if neither
       file exists.  Only rows with ``candidate_score >= 0.90`` (or score+opposition
       match above threshold) are applied.

    3. **Scorer backfill from scrape artefact** — reads:
       - ``data/full_scrape_pitchero_games.csv``
       Matches games by ``pitchero_match_url`` (populated in step 1/2) and fills in
       empty scorer JSON columns.  Skipped if the file does not exist.

    4. **Historic Pitchero cache backfill** — reads:
       - ``data/pitchero_historic_team_sheets_cache.json``
       Matches games by canonical ``game_id`` and fills in empty scorer JSON,
       captain, MOTM, vice-captain, and URL fields.  Skipped if the file does not
       exist or is unreadable.

    Returns
    -------
    dict with integer counts of records updated per step, useful for logging/auditing.
    """
    report = {
        "manual_url_overrides_applied": 0,
        "candidate_url_updates_applied": 0,
        "scorer_backfills_applied": 0,
        "historic_cache_rows_updated": 0,
        "historic_cache_scorer_backfills_applied": 0,
        "historic_cache_captain_backfills_applied": 0,
    }

    if not db_path.exists():
        return report

    con = duckdb.connect(str(db_path))
    try:
        # 1) Manual one-off overrides approved via review.
        for game_id, url in MANUAL_PITCHERO_URL_OVERRIDES.items():
            con.execute(
                """
                UPDATE games
                SET pitchero_match_url = ?
                WHERE game_id = ?
                  AND pitchero_match_url IS NULL
                """,
                [url, game_id],
            )

        manual_after = con.execute(
            """
            SELECT COUNT(*)
            FROM games
            WHERE game_id IN ({placeholders})
              AND pitchero_match_url IS NOT NULL
            """.format(placeholders=", ".join(["?"] * len(MANUAL_PITCHERO_URL_OVERRIDES))),
            list(MANUAL_PITCHERO_URL_OVERRIDES.keys()),
        ).fetchone()[0] if MANUAL_PITCHERO_URL_OVERRIDES else 0
        report["manual_url_overrides_applied"] = int(manual_after)

        # 2) Candidate URL backfill from generated reconciliation artifacts.
        candidate_files = [
            project_root / "data" / "full_scrape_remaining_best_candidates.csv",
            project_root / "data" / "full_scrape_reconcile_candidates.csv",
        ]

        candidates_df = None
        for candidate_file in candidate_files:
            if candidate_file.exists():
                candidates_df = pd.read_csv(candidate_file)
                break

        if candidates_df is not None and not candidates_df.empty:
            if {"game_id", "pitchero_url"}.issubset(set(candidates_df.columns)):
                filtered = candidates_df.copy()
                if "status" in filtered.columns:
                    filtered = filtered[filtered["status"] == "HAS_CANDIDATE"]
                score_match = filtered.get("score_match", pd.Series(False, index=filtered.index))
                opp_similarity = pd.to_numeric(filtered.get("opp_similarity", 0), errors="coerce").fillna(0)
                candidate_score = pd.to_numeric(filtered.get("candidate_score", 0), errors="coerce").fillna(0)
                filtered = filtered[(candidate_score >= 0.90) | ((score_match == True) & (opp_similarity >= 0.35))]
                filtered = filtered[["game_id", "pitchero_url"]].dropna().drop_duplicates(subset=["game_id"], keep="first")
            elif {"canon_game_id", "pitchero_url", "candidate_score"}.issubset(set(candidates_df.columns)):
                filtered = candidates_df.copy()
                filtered["candidate_score"] = pd.to_numeric(filtered["candidate_score"], errors="coerce").fillna(0)
                filtered = filtered[filtered["candidate_score"] >= 0.90]
                filtered = filtered[["canon_game_id", "pitchero_url"]].dropna().drop_duplicates(subset=["canon_game_id"], keep="first")
                filtered = filtered.rename(columns={"canon_game_id": "game_id"})
            else:
                filtered = pd.DataFrame(columns=["game_id", "pitchero_url"])

            for row in filtered.itertuples(index=False):
                con.execute(
                    """
                    UPDATE games
                    SET pitchero_match_url = ?
                    WHERE game_id = ?
                      AND pitchero_match_url IS NULL
                    """,
                    [str(row.pitchero_url), str(row.game_id)],
                )

            report["candidate_url_updates_applied"] = int(
                con.execute("SELECT COUNT(*) FROM games WHERE pitchero_match_url IS NOT NULL").fetchone()[0]
            )

        # 3) Scorer backfill by URL from fresh scrape games artifact.
        scraped_games_file = project_root / "data" / "full_scrape_pitchero_games.csv"
        scorer_cols = ["tries_scorers", "conversions_scorers", "penalties_scorers", "drop_goals_scorers"]
        if scraped_games_file.exists():
            scraped_games = pd.read_csv(scraped_games_file)
            if "pitchero_match_url" in scraped_games.columns:
                for col in scorer_cols:
                    if col not in scraped_games.columns:
                        scraped_games[col] = None

                lookup: dict[str, dict[str, Any]] = {}
                for row in scraped_games.itertuples(index=False):
                    url = getattr(row, "pitchero_match_url", None)
                    if isinstance(url, str) and url.strip():
                        lookup[url.strip()] = {
                            col: getattr(row, col, None)
                            for col in scorer_cols
                        }

                rows = con.execute(
                    """
                    SELECT game_id, pitchero_match_url,
                           tries_scorers, conversions_scorers, penalties_scorers, drop_goals_scorers
                    FROM games
                    WHERE pitchero_match_url IS NOT NULL
                    """
                ).fetchall()

                scorer_updates = 0
                for game_id, url, tries, conv, pen, dg in rows:
                    payload = lookup.get(str(url).strip())
                    if not payload:
                        continue

                    new_tries, new_conv, new_pen, new_dg = tries, conv, pen, dg
                    if _is_empty_jsonish(new_tries) and not _is_empty_jsonish(payload.get("tries_scorers")):
                        new_tries = payload.get("tries_scorers")
                    if _is_empty_jsonish(new_conv) and not _is_empty_jsonish(payload.get("conversions_scorers")):
                        new_conv = payload.get("conversions_scorers")
                    if _is_empty_jsonish(new_pen) and not _is_empty_jsonish(payload.get("penalties_scorers")):
                        new_pen = payload.get("penalties_scorers")
                    if _is_empty_jsonish(new_dg) and not _is_empty_jsonish(payload.get("drop_goals_scorers")):
                        new_dg = payload.get("drop_goals_scorers")

                    if (new_tries, new_conv, new_pen, new_dg) != (tries, conv, pen, dg):
                        con.execute(
                            """
                            UPDATE games
                            SET tries_scorers = ?,
                                conversions_scorers = ?,
                                penalties_scorers = ?,
                                drop_goals_scorers = ?
                            WHERE game_id = ?
                            """,
                            [new_tries, new_conv, new_pen, new_dg, game_id],
                        )
                        scorer_updates += 1

                report["scorer_backfills_applied"] = int(scorer_updates)

        # 4) Backfill from historic Pitchero cache by game_id.
        # This path avoids network calls and preserves scorer/captain data
        # extracted previously from Pitchero events pages.
        historic_cache_file = project_root / "data" / "pitchero_historic_team_sheets_cache.json"
        if historic_cache_file.exists():
            try:
                with historic_cache_file.open("r", encoding="utf-8") as handle:
                    cache_payload = json.load(handle)
            except Exception:
                cache_payload = {}

            cache_games = cache_payload.get("games", []) if isinstance(cache_payload, dict) else []
            if isinstance(cache_games, list) and cache_games:
                scorer_cols = ["tries_scorers", "conversions_scorers", "penalties_scorers", "drop_goals_scorers"]
                cache_lookup: dict[str, dict[str, Any]] = {}
                for row in cache_games:
                    if not isinstance(row, dict):
                        continue
                    # Rebuild a canonical (club-only) game_id so the lookup matches
                    # the games table, which normalises team-suffix variants away.
                    raw_date = str(row.get("date") or "").strip()
                    raw_squad = str(row.get("squad") or "").strip()
                    raw_opposition = str(row.get("opposition") or "").strip()
                    if raw_date and raw_squad and raw_opposition:
                        game_id = _canonical_game_id(raw_date, raw_squad, raw_opposition)
                    else:
                        game_id = str(row.get("game_id") or "").strip()
                    if not game_id:
                        continue
                    cache_lookup[game_id] = {
                        "captain": row.get("captain"),
                        "motm": row.get("motm"),
                        "vc1": row.get("vc1"),
                        "vc2": row.get("vc2"),
                        "pitchero_match_url": row.get("pitchero_match_url"),
                        **{col: row.get(col) for col in scorer_cols},
                    }

                existing_rows = con.execute(
                    """
                    SELECT game_id,
                           captain,
                           motm,
                           vice_captain_1,
                           vice_captain_2,
                           tries_scorers,
                           conversions_scorers,
                           penalties_scorers,
                           drop_goals_scorers,
                           pitchero_match_url
                    FROM games
                    """
                ).fetchall()

                rows_updated = 0
                scorer_updates = 0
                captain_updates = 0

                for (
                    game_id,
                    captain,
                    motm,
                    vc1,
                    vc2,
                    tries,
                    conv,
                    pen,
                    dg,
                    url,
                ) in existing_rows:
                    payload = cache_lookup.get(str(game_id))
                    if not payload:
                        continue

                    new_captain, new_motm = captain, motm
                    new_vc1, new_vc2 = vc1, vc2
                    new_tries, new_conv, new_pen, new_dg = tries, conv, pen, dg
                    new_url = url

                    if _is_empty_jsonish(new_captain) and not _is_empty_jsonish(payload.get("captain")):
                        new_captain = payload.get("captain")
                        captain_updates += 1
                    if _is_empty_jsonish(new_motm) and not _is_empty_jsonish(payload.get("motm")):
                        new_motm = payload.get("motm")
                    if _is_empty_jsonish(new_vc1) and not _is_empty_jsonish(payload.get("vc1")):
                        new_vc1 = payload.get("vc1")
                    if _is_empty_jsonish(new_vc2) and not _is_empty_jsonish(payload.get("vc2")):
                        new_vc2 = payload.get("vc2")

                    if _is_empty_jsonish(new_tries) and not _is_empty_jsonish(payload.get("tries_scorers")):
                        new_tries = payload.get("tries_scorers")
                        scorer_updates += 1
                    if _is_empty_jsonish(new_conv) and not _is_empty_jsonish(payload.get("conversions_scorers")):
                        new_conv = payload.get("conversions_scorers")
                        scorer_updates += 1
                    if _is_empty_jsonish(new_pen) and not _is_empty_jsonish(payload.get("penalties_scorers")):
                        new_pen = payload.get("penalties_scorers")
                        scorer_updates += 1
                    if _is_empty_jsonish(new_dg) and not _is_empty_jsonish(payload.get("drop_goals_scorers")):
                        new_dg = payload.get("drop_goals_scorers")
                        scorer_updates += 1

                    if _is_empty_jsonish(new_url) and not _is_empty_jsonish(payload.get("pitchero_match_url")):
                        new_url = payload.get("pitchero_match_url")

                    if (
                        new_captain,
                        new_motm,
                        new_vc1,
                        new_vc2,
                        new_tries,
                        new_conv,
                        new_pen,
                        new_dg,
                        new_url,
                    ) != (
                        captain,
                        motm,
                        vc1,
                        vc2,
                        tries,
                        conv,
                        pen,
                        dg,
                        url,
                    ):
                        con.execute(
                            """
                            UPDATE games
                            SET captain = ?,
                                motm = ?,
                                vice_captain_1 = ?,
                                vice_captain_2 = ?,
                                tries_scorers = ?,
                                conversions_scorers = ?,
                                penalties_scorers = ?,
                                drop_goals_scorers = ?,
                                pitchero_match_url = ?
                            WHERE game_id = ?
                            """,
                            [
                                new_captain,
                                new_motm,
                                new_vc1,
                                new_vc2,
                                new_tries,
                                new_conv,
                                new_pen,
                                new_dg,
                                new_url,
                                game_id,
                            ],
                        )
                        rows_updated += 1

                report["historic_cache_rows_updated"] = int(rows_updated)
                report["historic_cache_scorer_backfills_applied"] = int(scorer_updates)
                report["historic_cache_captain_backfills_applied"] = int(captain_updates)
    finally:
        con.close()

    return report


@dataclass
class BackendConfig:
    db_path: str = "data/egrfc_backend.duckdb"
    export_dir: str = "data/backend"
    pitchero_cache_path: str = "data/pitchero_stats_cache.json"
    historic_pitchero_cache_path: str = "data/pitchero_historic_team_sheets_cache.json"
    credentials_path: str = "client_secret.json"
    rfu_matches_path: str = "data/matches.json"


class BackendDatabase:
    def __init__(self, config: BackendConfig | None = None):
        self.config = config or BackendConfig()
        self.project_root = Path(__file__).resolve().parent.parent
        self.db_file = self.project_root / self.config.db_path
        self.export_root = self.project_root / self.config.export_dir
        self.pitchero_cache_file = self.project_root / self.config.pitchero_cache_path
        self.historic_pitchero_cache_file = self.project_root / self.config.historic_pitchero_cache_path
        self.rfu_matches_file = self.project_root / self.config.rfu_matches_path
        try:
            self.con = duckdb.connect(str(self.db_file))
        except duckdb.IOException as exc:
            if "Could not set lock on file" in str(exc):
                raise RuntimeError(
                    "Backend DB is locked by another process. Close notebooks/scripts using "
                    f"{self.db_file.as_posix()} or run with an alternate path using --db-path."
                ) from exc
            raise

    def close(self) -> None:
        self.con.close()

    @staticmethod
    def _empty_frame(columns: list[str]) -> pd.DataFrame:
        return pd.DataFrame(columns=columns)

    @staticmethod
    def _log_frame_counts(phase: str, **frames: pd.DataFrame) -> None:
        counts = ", ".join(f"{name}={len(frame)}" for name, frame in frames.items())
        logger.info("%s: %s", phase, counts)

    def _stage_games_source(self, df: pd.DataFrame, source_label: str) -> pd.DataFrame:
        if df.empty:
            return self._empty_frame(GAMES_STAGE_COLUMNS)

        staged = df.copy()
        if "score_for" in staged.columns and "pf" not in staged.columns:
            staged["pf"] = staged["score_for"]
        if "score_against" in staged.columns and "pa" not in staged.columns:
            staged["pa"] = staged["score_against"]
        if "vice_captain_1" in staged.columns and "vc1" not in staged.columns:
            staged["vc1"] = staged["vice_captain_1"]
        if "vice_captain_2" in staged.columns and "vc2" not in staged.columns:
            staged["vc2"] = staged["vice_captain_2"]
        if "opposition" not in staged.columns and "opposition_club" in staged.columns:
            staged["opposition"] = staged["opposition_club"]
        if "opposition_club" not in staged.columns and "opposition" in staged.columns:
            staged["opposition_club"] = staged["opposition"].map(_opposition_club_name)
        if "opposition_squad" not in staged.columns:
            staged["opposition_squad"] = staged.get("opposition", pd.Series(index=staged.index, dtype="object")).map(
                lambda value: _team_number_to_label(_split_opposition_club_team(value)[1])
            )
        for col in GAMES_STAGE_COLUMNS:
            if col not in staged.columns:
                staged[col] = None
        staged["source"] = source_label
        return staged[GAMES_STAGE_COLUMNS]

    def _stage_appearances_source(self, df: pd.DataFrame, source_label: str) -> pd.DataFrame:
        if df.empty:
            return self._empty_frame(APPEARANCE_STAGE_COLUMNS)

        staged = df.copy()
        if "number" in staged.columns and "shirt_number" not in staged.columns:
            staged["shirt_number"] = staged["number"]
        if "is_vice_captain" in staged.columns and "is_vc" not in staged.columns:
            staged["is_vc"] = staged["is_vice_captain"]
        if "_source" in staged.columns:
            staged = staged.drop(columns=["_source"])
        for col in APPEARANCE_STAGE_COLUMNS:
            if col not in staged.columns:
                staged[col] = None
        staged["source"] = source_label
        return staged[APPEARANCE_STAGE_COLUMNS]

    def _align_stage_game_ids(self, df: pd.DataFrame) -> pd.DataFrame:
        """Remap staged rows onto canonical game_ids/player names and backfill missing date/squad from the id."""
        if df.empty or "game_id" not in df.columns:
            return df
        aligned = df.copy()
        if "player" in aligned.columns:
            aligned["player"] = aligned["player"].map(_canonical_player_name)
        alias_map = getattr(self, "_game_id_alias_map", {})
        aligned["game_id"] = aligned["game_id"].map(lambda gid: alias_map.get(str(gid), gid) if pd.notna(gid) else gid)
        id_parts = aligned["game_id"].astype(str).str.extract(r"^(\d{4}-\d{2}-\d{2})_([^_]+)_")
        if "date" in aligned.columns:
            aligned["date"] = aligned["date"].where(aligned["date"].notna(), pd.to_datetime(id_parts[0], errors="coerce").dt.date)
        if "squad" in aligned.columns:
            aligned["squad"] = aligned["squad"].where(aligned["squad"].notna(), id_parts[1])
        return aligned

    def _build_google_scorers_stage(self, games_google_stage: pd.DataFrame, scorers_2526_raw: pd.DataFrame) -> pd.DataFrame:
        scorers_google_stage = pd.concat(
            [
                self._build_scorers_stage_from_games(games_google_stage, "google"),
                self._build_scorers_stage_from_sheet(scorers_2526_raw, games_google_stage),
            ],
            ignore_index=True,
        )
        if scorers_google_stage.empty:
            return self._empty_frame(SCORER_STAGE_COLUMNS)

        scorers_google_stage = (
            scorers_google_stage
            .groupby(["game_id", "squad", "date", "season", "game_type", "player", "source"], as_index=False, dropna=False)
            .agg(
                tries=("tries", "sum"),
                conversions=("conversions", "sum"),
                penalties=("penalties", "sum"),
                drop_goals=("drop_goals", "sum"),
                points=("points", "sum"),
            )
        )
        return scorers_google_stage.reindex(columns=SCORER_STAGE_COLUMNS)

    @staticmethod
    def _combine_games_raw(source_bundles: tuple[SourceStageBundle, ...]) -> pd.DataFrame:
        games_staged_all = pd.concat([bundle.games for bundle in source_bundles], ignore_index=True)
        return games_staged_all.rename(columns={"source": "_source"})

    @staticmethod
    def _combine_appearances_raw(source_bundles: tuple[SourceStageBundle, ...]) -> pd.DataFrame:
        appearances_staged_all = pd.concat([bundle.appearances for bundle in source_bundles], ignore_index=True)
        return appearances_staged_all[
            [
                "game_id",
                "player",
                "shirt_number",
                "position",
                "unit",
                "is_captain",
                "is_vc",
                "is_starter",
                "source",
            ]
        ].rename(columns={"source": "_source"})

    @staticmethod
    def _combine_scorers_stage(source_bundles: tuple[SourceStageBundle, ...]) -> pd.DataFrame:
        return pd.concat([bundle.scorers for bundle in source_bundles], ignore_index=True)

    def _insert_frames(self, frames: dict[str, pd.DataFrame]) -> None:
        for table_name, frame in frames.items():
            self._insert(table_name, frame)

    def reset_schema(self) -> None:
        self.con.execute("DROP VIEW IF EXISTS v_player_profiles")
        self.con.execute("DROP VIEW IF EXISTS v_pitchero_stats_cleaning_audit")
        self.con.execute("DROP VIEW IF EXISTS v_pitchero_player_appearances_cleaning_audit")
        self.con.execute("DROP VIEW IF EXISTS v_pitchero_games_cleaning_audit")
        self.con.execute("DROP VIEW IF EXISTS v_player_appearance_discrepancy_summary")
        self.con.execute("DROP VIEW IF EXISTS v_season_player_appearances_reconciled")
        self.con.execute("DROP VIEW IF EXISTS v_pitchero_appearance_mismatches")
        self.con.execute("DROP VIEW IF EXISTS v_red_zone")
        self.con.execute("DROP VIEW IF EXISTS v_tries_by_position")
        self.con.execute("DROP VIEW IF EXISTS v_lineout_summary")
        self.con.execute("DROP VIEW IF EXISTS v_set_piece_summary")
        self.con.execute("DROP VIEW IF EXISTS v_season_results")
        self.con.execute("DROP VIEW IF EXISTS v_rfu_lineup_coverage")
        self.con.execute("DROP VIEW IF EXISTS v_rfu_average_retention")
        self.con.execute("DROP VIEW IF EXISTS v_rfu_match_retention")
        self.con.execute("DROP VIEW IF EXISTS v_rfu_squad_size")
        self.con.execute("DROP VIEW IF EXISTS v_rfu_team_games")
        self.con.execute("DROP TABLE IF EXISTS squad_continuity_enriched")
        self.con.execute("DROP TABLE IF EXISTS squad_stats_enriched")
        self.con.execute("DROP TABLE IF EXISTS squad_stats_with_thresholds_enriched")
        self.con.execute("DROP TABLE IF EXISTS player_profiles_canonical")
        self.con.execute("DROP TABLE IF EXISTS pitchero_appearance_backfill")
        self.con.execute("DROP TABLE IF EXISTS pitchero_appearance_reconciliation")
        self.con.execute("DROP TABLE IF EXISTS pitchero_stats_clean")
        self.con.execute("DROP TABLE IF EXISTS pitchero_stats_raw")
        self.con.execute("DROP TABLE IF EXISTS pitchero_player_appearances_clean")
        self.con.execute("DROP TABLE IF EXISTS pitchero_player_appearances_raw")
        self.con.execute("DROP TABLE IF EXISTS pitchero_games_clean")
        self.con.execute("DROP TABLE IF EXISTS pitchero_games_raw")
        self.con.execute("DROP TABLE IF EXISTS ref_pitchero_match_url_overrides")
        self.con.execute("DROP TABLE IF EXISTS ref_pitchero_opposition_overrides")
        self.con.execute("DROP TABLE IF EXISTS ref_pitchero_player_name_overrides")
        self.con.execute("DROP TABLE IF EXISTS player_profiles_enriched")
        self.con.execute("DROP TABLE IF EXISTS player_awards")
        self.con.execute("DROP TABLE IF EXISTS league_table_standings")
        self.con.execute("DROP TABLE IF EXISTS league_history")
        self.con.execute("DROP TABLE IF EXISTS player_appearances_rfu")
        self.con.execute("DROP TABLE IF EXISTS season_summary_enriched")
        self.con.execute("DROP TABLE IF EXISTS players")
        self.con.execute("DROP TABLE IF EXISTS scorers_stage_google")
        self.con.execute("DROP TABLE IF EXISTS scorers_stage_pitchero")
        self.con.execute("DROP TABLE IF EXISTS scorers_stage_rfu")
        self.con.execute("DROP TABLE IF EXISTS squad_position_profiles_enriched")
        self.con.execute("DROP TABLE IF EXISTS season_scorers")
        self.con.execute("DROP TABLE IF EXISTS lineouts")
        self.con.execute("DROP TABLE IF EXISTS set_piece")
        self.con.execute("DROP TABLE IF EXISTS player_appearances_stage_google")
        self.con.execute("DROP TABLE IF EXISTS player_appearances_stage_pitchero")
        self.con.execute("DROP TABLE IF EXISTS player_appearances_stage_rfu")
        self.con.execute("DROP TABLE IF EXISTS player_appearances")
        self.con.execute("DROP TABLE IF EXISTS games_stage_google")
        self.con.execute("DROP TABLE IF EXISTS games_stage_pitchero")
        self.con.execute("DROP TABLE IF EXISTS games_stage_rfu")
        self.con.execute("DROP TABLE IF EXISTS int_game_candidates")
        self.con.execute("DROP TABLE IF EXISTS games_rfu")
        self.con.execute("DROP TABLE IF EXISTS games")

        self.con.execute(
            """
            CREATE TABLE ref_pitchero_player_name_overrides (
                pitchero_name TEXT PRIMARY KEY,
                canonical_name TEXT NOT NULL
            )
            """
        )

        self.con.execute(
            """
            CREATE TABLE ref_pitchero_opposition_overrides (
                opposition_key TEXT PRIMARY KEY,
                canonical_opposition TEXT NOT NULL
            )
            """
        )

        self.con.execute(
            """
            CREATE TABLE ref_pitchero_match_url_overrides (
                game_id TEXT PRIMARY KEY,
                pitchero_match_url TEXT NOT NULL
            )
            """
        )

        self.con.execute(
            """
            CREATE TABLE league_history (
                season TEXT NOT NULL,
                season_start_year INTEGER,
                squad TEXT NOT NULL,
                league TEXT,
                level INTEGER,
                rank INTEGER,
                teams INTEGER,
                team_id INTEGER,
                competition_id INTEGER,
                division_id INTEGER,
                PRIMARY KEY(season, squad)
            )
            """
        )

        self.con.execute(
            """
            CREATE TABLE league_table_standings (
                season TEXT NOT NULL,
                squad TEXT NOT NULL,
                level INTEGER,
                league TEXT,
                position INTEGER,
                team TEXT NOT NULL,
                played INTEGER,
                won INTEGER,
                drawn INTEGER,
                lost INTEGER,
                points_for INTEGER,
                points_against INTEGER,
                points_difference INTEGER,
                bonus_points INTEGER,
                points INTEGER,
                PRIMARY KEY(season, squad, team)
            )
            """
        )

        self.con.execute(
            """
            CREATE TABLE games (
                game_id TEXT PRIMARY KEY,
                squad TEXT NOT NULL,
                date DATE NOT NULL,
                season TEXT,
                competition TEXT,
                game_type TEXT,
                opposition TEXT,
                opposition_club TEXT,
                opposition_squad TEXT,
                home_away TEXT,
                score_for INTEGER,
                score_against INTEGER,
                result TEXT,
                captain TEXT,
                motm TEXT,
                vice_captain_1 TEXT,
                vice_captain_2 TEXT,
                tries_scorers TEXT,
                conversions_scorers TEXT,
                penalties_scorers TEXT,
                drop_goals_scorers TEXT,
                pitchero_match_url TEXT,
                _resolved_source TEXT,
                _resolved_winning_candidate_id TEXT,
                _resolved_conflict_count INTEGER,
                UNIQUE(squad, date, opposition_club)
            )
            """
        )

        # Source staging tables: standardised per-source game rows prior to canonical merge.
        self.con.execute(
            """
            CREATE TABLE games_stage_google (
                game_id TEXT,
                date DATE,
                season TEXT,
                squad TEXT,
                competition TEXT,
                game_type TEXT,
                opposition TEXT,
                opposition_club TEXT,
                opposition_squad TEXT,
                home_away TEXT,
                pf INTEGER,
                pa INTEGER,
                result TEXT,
                captain TEXT,
                motm TEXT,
                vc1 TEXT,
                vc2 TEXT,
                tries_scorers TEXT,
                conversions_scorers TEXT,
                penalties_scorers TEXT,
                drop_goals_scorers TEXT,
                pitchero_match_url TEXT,
                source TEXT
            )
            """
        )

        self.con.execute(
            """
            CREATE TABLE games_stage_pitchero (
                game_id TEXT,
                date DATE,
                season TEXT,
                squad TEXT,
                competition TEXT,
                game_type TEXT,
                opposition TEXT,
                opposition_club TEXT,
                opposition_squad TEXT,
                home_away TEXT,
                pf INTEGER,
                pa INTEGER,
                result TEXT,
                captain TEXT,
                motm TEXT,
                vc1 TEXT,
                vc2 TEXT,
                tries_scorers TEXT,
                conversions_scorers TEXT,
                penalties_scorers TEXT,
                drop_goals_scorers TEXT,
                pitchero_match_url TEXT,
                source TEXT
            )
            """
        )

        self.con.execute(
            """
            CREATE TABLE games_stage_rfu (
                game_id TEXT,
                date DATE,
                season TEXT,
                squad TEXT,
                competition TEXT,
                game_type TEXT,
                opposition TEXT,
                opposition_club TEXT,
                opposition_squad TEXT,
                home_away TEXT,
                pf INTEGER,
                pa INTEGER,
                result TEXT,
                captain TEXT,
                motm TEXT,
                vc1 TEXT,
                vc2 TEXT,
                tries_scorers TEXT,
                conversions_scorers TEXT,
                penalties_scorers TEXT,
                drop_goals_scorers TEXT,
                pitchero_match_url TEXT,
                source TEXT
            )
            """
        )

        self.con.execute(
            """
            CREATE TABLE int_game_candidates (
                candidate_id BIGINT PRIMARY KEY,
                source_system TEXT,
                source_record_id TEXT,
                match_date DATE,
                season TEXT,
                squad TEXT,
                competition TEXT,
                game_type TEXT,
                opposition TEXT,
                opposition_club TEXT,
                opposition_squad TEXT,
                home_away TEXT,
                pf INTEGER,
                pa INTEGER,
                result TEXT,
                captain TEXT,
                motm TEXT,
                vc1 TEXT,
                vc2 TEXT,
                tries_scorers TEXT,
                conversions_scorers TEXT,
                penalties_scorers TEXT,
                drop_goals_scorers TEXT,
                pitchero_match_url TEXT,
                match_group_key TEXT,
                source_rank INTEGER,
                confidence_score DOUBLE,
                -- Conflict flags (set relative to highest-priority sibling in same match_group_key)
                has_score_conflict BOOLEAN DEFAULT FALSE,
                has_result_conflict BOOLEAN DEFAULT FALSE,
                has_opposition_conflict BOOLEAN DEFAULT FALSE
            )
            """
        )

        # Intermediate resolved table: one best row per match_group_key.
        self.con.execute("DROP TABLE IF EXISTS int_games_resolved")
        self.con.execute(
            """
            CREATE TABLE int_games_resolved (
                resolved_id BIGINT PRIMARY KEY,
                match_group_key TEXT NOT NULL UNIQUE,
                winning_candidate_id BIGINT,
                source_system TEXT,
                match_date DATE,
                season TEXT,
                squad TEXT,
                competition TEXT,
                game_type TEXT,
                opposition TEXT,
                opposition_club TEXT,
                opposition_squad TEXT,
                home_away TEXT,
                pf INTEGER,
                pa INTEGER,
                result TEXT,
                captain TEXT,
                motm TEXT,
                vc1 TEXT,
                vc2 TEXT,
                tries_scorers TEXT,
                conversions_scorers TEXT,
                penalties_scorers TEXT,
                drop_goals_scorers TEXT,
                pitchero_match_url TEXT,
                -- Conflict summary across all candidates for this match
                conflict_count INTEGER DEFAULT 0,
                has_any_score_conflict BOOLEAN DEFAULT FALSE,
                has_any_result_conflict BOOLEAN DEFAULT FALSE,
                has_any_opposition_conflict BOOLEAN DEFAULT FALSE,
                source_count INTEGER DEFAULT 1
            )
            """
        )

        self.con.execute(
            """
            CREATE TABLE player_appearances (
                squad TEXT NOT NULL,
                date DATE NOT NULL,
                player TEXT NOT NULL,
                number INTEGER,
                position TEXT,
                unit TEXT,
                is_captain BOOLEAN,
                is_vice_captain BOOLEAN,
                game_id TEXT,
                season TEXT,
                game_type TEXT,
                is_starter BOOLEAN,
                is_backfill BOOLEAN DEFAULT FALSE,
                club_appearance_number INTEGER,
                first_xv_appearance_number INTEGER,
                PRIMARY KEY(squad, date, player)
            )
            """
        )

        # Source staging tables for player appearances before canonical merge.
        self.con.execute(
            """
            CREATE TABLE player_appearances_stage_google (
                game_id TEXT,
                squad TEXT,
                date DATE,
                season TEXT,
                game_type TEXT,
                player TEXT,
                shirt_number INTEGER,
                position TEXT,
                unit TEXT,
                is_captain BOOLEAN,
                is_vc BOOLEAN,
                is_starter BOOLEAN,
                source TEXT
            )
            """
        )

        self.con.execute(
            """
            CREATE TABLE player_appearances_stage_pitchero (
                game_id TEXT,
                squad TEXT,
                date DATE,
                season TEXT,
                game_type TEXT,
                player TEXT,
                shirt_number INTEGER,
                position TEXT,
                unit TEXT,
                is_captain BOOLEAN,
                is_vc BOOLEAN,
                is_starter BOOLEAN,
                source TEXT
            )
            """
        )

        self.con.execute(
            """
            CREATE TABLE player_appearances_stage_rfu (
                game_id TEXT,
                squad TEXT,
                date DATE,
                season TEXT,
                game_type TEXT,
                player TEXT,
                shirt_number INTEGER,
                position TEXT,
                unit TEXT,
                is_captain BOOLEAN,
                is_vc BOOLEAN,
                is_starter BOOLEAN,
                source TEXT
            )
            """
        )

        self.con.execute(
            """
            CREATE TABLE games_rfu (
                match_id TEXT PRIMARY KEY,
                season TEXT NOT NULL,
                league TEXT,
                tracked_squad TEXT,
                date DATE NOT NULL,
                home_team TEXT NOT NULL,
                away_team TEXT NOT NULL,
                home_score INTEGER,
                away_score INTEGER,
                home_walkover BOOLEAN,
                away_walkover BOOLEAN,
                lineup_available_home BOOLEAN,
                lineup_available_away BOOLEAN
            )
            """
        )

        self.con.execute(
            """
            CREATE TABLE player_appearances_rfu (
                match_id TEXT NOT NULL,
                season TEXT NOT NULL,
                league TEXT,
                tracked_squad TEXT,
                date DATE NOT NULL,
                team TEXT NOT NULL,
                opposition TEXT,
                home_away TEXT,
                player TEXT NOT NULL,
                shirt_number INTEGER,
                position TEXT,
                unit TEXT,
                is_starter BOOLEAN,
                previous_match_id TEXT,
                played_previous_game BOOLEAN,
                PRIMARY KEY(match_id, team, player)
            )
            """
        )

        self.con.execute(
            """
            CREATE TABLE lineouts (
                squad TEXT NOT NULL,
                date DATE NOT NULL,
                seq_id INTEGER NOT NULL,
                half TEXT,
                numbers TEXT,
                setup TEXT,
                call TEXT,
                call_type TEXT,
                dummy BOOLEAN,
                area TEXT,
                drive BOOLEAN,
                crusaders BOOLEAN,
                transfer BOOLEAN,
                flyby BOOLEAN,
                thrower TEXT,
                jumper TEXT,
                won BOOLEAN,
                notes TEXT,
                game_id TEXT,
                season TEXT,
                opposition TEXT,
                PRIMARY KEY(squad, date, seq_id)
            )
            """
        )

        self.con.execute(
            """
            CREATE TABLE set_piece (
                squad TEXT NOT NULL,
                date DATE NOT NULL,
                team TEXT NOT NULL,
                lineouts_won INTEGER,
                lineouts_total INTEGER,
                lineouts_success_rate DOUBLE,
                scrums_won INTEGER,
                scrums_total INTEGER,
                scrums_success_rate DOUBLE,
                entries_22m INTEGER,
                points INTEGER,
                tries INTEGER,
                points_per_entry DOUBLE,
                tries_per_entry DOUBLE,
                game_id TEXT,
                season TEXT,
                opposition TEXT,
                PRIMARY KEY(squad, date, team)
            )
            """
        )

        self.con.execute(
            """
            CREATE TABLE scorers_stage_google (
                game_id TEXT,
                squad TEXT,
                date DATE,
                season TEXT,
                game_type TEXT,
                player TEXT,
                tries BIGINT,
                conversions BIGINT,
                penalties BIGINT,
                drop_goals BIGINT,
                points BIGINT,
                source TEXT
            )
            """
        )

        self.con.execute(
            """
            CREATE TABLE scorers_stage_pitchero (
                game_id TEXT,
                squad TEXT,
                date DATE,
                season TEXT,
                game_type TEXT,
                player TEXT,
                tries BIGINT,
                conversions BIGINT,
                penalties BIGINT,
                drop_goals BIGINT,
                points BIGINT,
                source TEXT
            )
            """
        )

        self.con.execute(
            """
            CREATE TABLE scorers_stage_rfu (
                game_id TEXT,
                squad TEXT,
                date DATE,
                season TEXT,
                game_type TEXT,
                player TEXT,
                tries BIGINT,
                conversions BIGINT,
                penalties BIGINT,
                drop_goals BIGINT,
                points BIGINT,
                source TEXT
            )
            """
        )

        self.con.execute(
            """
            CREATE TABLE season_scorers (
                squad TEXT NOT NULL,
                season TEXT NOT NULL,
                player TEXT NOT NULL,
                game_type TEXT,
                tries BIGINT,
                conversions BIGINT,
                penalties BIGINT,
                drop_goals BIGINT,
                points BIGINT,
                source TEXT,
                PRIMARY KEY(squad, season, player, game_type)
            )
            """
        )

        self.con.execute(
            """
            CREATE TABLE players (
                name TEXT PRIMARY KEY,
                short_name TEXT,
                position TEXT,
                squad TEXT,
                first_appearance_date DATE,
                first_appearance_squad TEXT,
                first_appearance_opposition TEXT,
                photo_url TEXT,
                sponsor TEXT,
                total_appearances INTEGER,
                total_starts INTEGER,
                total_captaincies INTEGER,
                total_vc_appointments INTEGER,
                total_lineouts_jumped INTEGER,
                lineouts_won_as_jumper INTEGER,
                career_points BIGINT
            )
            """
        )

        self.con.execute(
            """
            CREATE TABLE player_awards (
                season TEXT NOT NULL,
                squad TEXT,
                award TEXT NOT NULL,
                winner TEXT NOT NULL,
                winner_photo_url TEXT,
                season_start_year INTEGER,
                PRIMARY KEY(season, squad, award, winner)
            )
            """
        )

        self.con.execute(
            """
            CREATE TABLE season_summary_enriched (
                season TEXT NOT NULL,
                gameTypeMode TEXT NOT NULL,
                squad TEXT NOT NULL,
                gamesPlayed INTEGER,
                gamesWon INTEGER,
                gamesLost INTEGER,
                gamesDrawn INTEGER,
                avgPointsForHome DOUBLE,
                avgPointsAgainstHome DOUBLE,
                avgPointsForAway DOUBLE,
                avgPointsAgainstAway DOUBLE,
                avgPointsForOverall DOUBLE,
                avgPointsAgainstOverall DOUBLE,
                topPointScorerValue BIGINT,
                topPointScorerPlayers TEXT,
                topTryScorerValue BIGINT,
                topTryScorerPlayers TEXT,
                topAppearanceValue INTEGER,
                topAppearancePlayers TEXT,
                avgLineoutSuccessRate DOUBLE,
                avgScrumSuccessRate DOUBLE,
                avgPointsPer22mEntry DOUBLE,
                avgTriesPer22mEntry DOUBLE,
                gamesWithSetPieceData INTEGER,
                PRIMARY KEY(season, gameTypeMode, squad)
            )
            """
        )

        self.con.execute(
            """
            CREATE TABLE squad_stats_enriched (
                season TEXT NOT NULL,
                gameTypeMode TEXT NOT NULL,
                squad TEXT NOT NULL,
                unit TEXT NOT NULL,
                playerCounts TEXT,
                playersUsed INTEGER,
                PRIMARY KEY(season, gameTypeMode, squad, unit)
            )
            """
        )

        self.con.execute(
            """
            CREATE TABLE squad_position_profiles_enriched (
                season TEXT NOT NULL,
                gameTypeMode TEXT NOT NULL,
                squad TEXT NOT NULL,
                position TEXT NOT NULL,
                playerCounts TEXT,
                playersUsed INTEGER,
                PRIMARY KEY(season, gameTypeMode, squad, position)
            )
            """
        )

        self.con.execute(
            """
            CREATE TABLE squad_continuity_enriched (
                season TEXT NOT NULL,
                gameTypeMode TEXT NOT NULL,
                squad TEXT NOT NULL,
                unit TEXT NOT NULL,
                retained DOUBLE,
                gamePairs INTEGER,
                PRIMARY KEY(season, gameTypeMode, squad, unit)
            )
            """
        )

        self.con.execute(
            """
            CREATE TABLE squad_stats_with_thresholds_enriched (
                season TEXT NOT NULL,
                gameTypeMode TEXT NOT NULL,
                squad TEXT NOT NULL,
                unit TEXT NOT NULL,
                minimumAppearances INTEGER NOT NULL,
                playerCount INTEGER,
                totalPlayed INTEGER,
                PRIMARY KEY(season, gameTypeMode, squad, unit, minimumAppearances)
            )
            """
        )

        self.con.execute(
            """
            CREATE TABLE player_profiles_canonical (
                name TEXT PRIMARY KEY,
                short_name TEXT,
                squad TEXT,
                position TEXT,
                photo_url TEXT,
                sponsor TEXT,
                totalAppearances INTEGER,
                totalStarts INTEGER,
                firstXVAppearances INTEGER,
                firstXVStarts INTEGER,
                historicEstimatedAppearances INTEGER,
                historicEstimatedFirstXVAppearances INTEGER,
                seasonAppearances INTEGER,
                seasonStarts INTEGER,
                seasonCompetitiveAppearances INTEGER,
                scoringCareer TEXT,
                scoringThisSeason TEXT,
                debutOverall TEXT,
                debutFirstXV TEXT,
                hasDifferentFirstXVDebut BOOLEAN,
                otherPositions TEXT,
                isActive BOOLEAN,
                lastAppearanceDate DATE
            )
            """
        )


    def build(self, refresh_pitchero: bool = False, export: bool = True, strict_duplicate_audit: bool = False) -> None:
        self.reset_schema()
        extractor = DataExtractor(credentials_path=self.config.credentials_path)

        logger.info("Phase 1/4: extract raw source datasets")
        games_google_raw = extractor.extract_games_data()
        games_google_raw["_source"] = "google"
        appearances_google_raw = extractor.extract_player_appearances().assign(_source="google")
        historic_games_raw, historic_appearances_raw = self._load_historic_pitchero_team_sheets(
            extractor=extractor,
            refresh_pitchero=refresh_pitchero,
        )
        if not historic_games_raw.empty:
            historic_games_raw["_source"] = "pitchero"
        lineouts_raw = self._extract_lineouts(extractor)
        set_piece_raw = extractor.extract_set_piece_stats()
        sponsors_raw = extractor.extract_sponsors()
        awards_raw = extractor.extract_awards()
        league_history_raw = extractor.extract_league_history()
        self._write_sponsors_json(sponsors_raw)
        pitchero_stats_source = self._load_pitchero(extractor, refresh_pitchero)
        scorers_2526_raw = self._extract_2526_scorers(extractor)
        rfu_matches_raw = load_consolidated_matches(self.rfu_matches_file.as_posix())
        self._log_frame_counts(
            "Extracted raw frames",
            games_google=games_google_raw,
            appearances_google=appearances_google_raw,
            historic_games=historic_games_raw,
            historic_appearances=historic_appearances_raw,
            lineouts=lineouts_raw,
            set_piece=set_piece_raw,
            league_history=league_history_raw,
            awards=awards_raw,
        )

        logger.info("Phase 2/4: clean and stage source data")
        pitchero_games_raw = self._build_pitchero_games_raw(historic_games_raw)
        pitchero_games_clean = self._build_pitchero_games_clean(pitchero_games_raw)
        pitchero_appearances_raw = self._build_pitchero_player_appearances_raw(historic_appearances_raw)
        pitchero_appearances_clean = self._build_pitchero_player_appearances_clean(pitchero_appearances_raw)
        pitchero_stats_raw = self._build_pitchero_stats_raw(pitchero_stats_source)
        _ = self._build_pitchero_stats_clean(pitchero_stats_raw)
        league_history = self._build_league_history(league_history_raw)
        league_table_standings = self._build_league_table_standings(league_history)
        ref_player_names = self._build_ref_pitchero_player_name_overrides()
        ref_opposition_names = self._build_ref_pitchero_opposition_overrides()
        ref_match_urls = self._build_ref_pitchero_match_url_overrides()

        games_google_stage = self._stage_games_source(games_google_raw, "google")
        games_pitchero_stage = self._stage_games_source(pitchero_games_clean, "pitchero")
        games_rfu = build_rfu_games_dataframe(
            matches=rfu_matches_raw,
            consolidated_file=self.rfu_matches_file.as_posix(),
        )
        historic_rfu_csv = self._load_rfu_historic_results_csvs()
        if not historic_rfu_csv.empty:
            games_rfu = pd.concat([games_rfu, historic_rfu_csv], ignore_index=True)
        appearances_rfu = build_rfu_player_appearances_dataframe(
            matches=rfu_matches_raw,
            consolidated_file=self.rfu_matches_file.as_posix(),
            games_df=games_rfu,
        )
        rfu_games_for_canonical = self._build_canonical_games_from_rfu(games_rfu)
        appearances_rfu_for_canonical = self._build_canonical_appearances_from_rfu(appearances_rfu)
        games_rfu_stage = self._stage_games_source(rfu_games_for_canonical, "rfu")
        appearances_google_stage = self._stage_appearances_source(appearances_google_raw, "google")
        appearances_pitchero_stage = self._stage_appearances_source(pitchero_appearances_clean, "pitchero")
        appearances_rfu_stage = self._stage_appearances_source(appearances_rfu_for_canonical, "rfu")
        source_bundles = (
            SourceStageBundle(
                source="google",
                games=games_google_stage,
                appearances=appearances_google_stage,
                scorers=self._build_google_scorers_stage(games_google_stage, scorers_2526_raw),
            ),
            SourceStageBundle(
                source="pitchero",
                games=games_pitchero_stage,
                appearances=appearances_pitchero_stage,
                scorers=self._build_scorers_stage_from_games(games_pitchero_stage, "pitchero"),
            ),
            SourceStageBundle(
                source="rfu",
                games=games_rfu_stage,
                appearances=appearances_rfu_stage,
                scorers=self._build_scorers_stage_from_games(games_rfu_stage, "rfu"),
            ),
        )
        self._log_frame_counts(
            "Staged source bundles",
            games_google=source_bundles[0].games,
            games_pitchero=source_bundles[1].games,
            games_rfu=source_bundles[2].games,
            appearances_google=source_bundles[0].appearances,
            appearances_pitchero=source_bundles[1].appearances,
            appearances_rfu=source_bundles[2].appearances,
            scorers_google=source_bundles[0].scorers,
            scorers_pitchero=source_bundles[1].scorers,
            scorers_rfu=source_bundles[2].scorers,
        )

        games_raw = self._combine_games_raw(source_bundles)
        appearances_raw = self._combine_appearances_raw(source_bundles)
        scorers_staged_all = self._combine_scorers_stage(source_bundles)

        int_game_candidates = self._build_int_game_candidates(
            games_google_stage=games_google_stage,
            games_pitchero_stage=games_pitchero_stage,
            games_rfu_stage=games_rfu_stage,
        )
        int_games_resolved = self._build_int_games_resolved(int_game_candidates)

        logger.info("Phase 3/4: build canonical and derived tables")
        games = self._build_games(games_raw, appearances_raw, int_games_resolved=int_games_resolved)
        games = self._attach_match_scorers(games, scorers_2526_raw)
        appearances = self._build_player_appearances(appearances_raw, games)
        lineouts = self._build_lineouts(lineouts_raw, games)
        set_piece = self._build_set_piece(set_piece_raw, games)
        season_scorers = self._build_season_scorers(scorers_staged_all, appearances)
        appearances = self._annotate_appearance_numbers(appearances)
        players = self._build_players(appearances, games, lineouts, season_scorers, sponsors_raw=sponsors_raw)
        player_awards = self._build_player_awards(awards_raw, players)
        player_profiles_base = self._build_player_profiles_base(players, appearances, games, season_scorers)
        season_summary_enriched = self._build_season_summary(games, appearances, season_scorers, set_piece)
        squad_stats_enriched = self._build_squad_stats(appearances, games)
        squad_position_profiles_enriched = self._build_squad_position_profiles(appearances, games)
        squad_continuity_enriched = self._build_squad_continuity(appearances, games)
        squad_stats_with_thresholds_enriched = self._build_squad_stats_with_thresholds(appearances, games)
        player_profiles_canonical = self._build_player_profiles_canonical(player_profiles_base)
        self._log_frame_counts(
            "Canonical outputs",
            league_history=league_history,
            league_table_standings=league_table_standings,
            games=games,
            appearances=appearances,
            lineouts=lineouts,
            set_piece=set_piece,
            season_scorers=season_scorers,
            players=players,
            season_summary=season_summary_enriched,
            squad_stats=squad_stats_enriched,
            squad_position_profiles=squad_position_profiles_enriched,
            squad_continuity=squad_continuity_enriched,
            squad_thresholds=squad_stats_with_thresholds_enriched,
            player_profiles=player_profiles_canonical,
        )

        logger.info("Phase 4/4: persist tables and exports")
        self._insert_frames(
            {
                "ref_pitchero_player_name_overrides": ref_player_names,
                "ref_pitchero_opposition_overrides": ref_opposition_names,
                "ref_pitchero_match_url_overrides": ref_match_urls,
                "league_history": league_history,
                "league_table_standings": league_table_standings,
                "games_stage_google": source_bundles[0].games,
                "games_stage_pitchero": source_bundles[1].games,
                "games_stage_rfu": source_bundles[2].games,
                "int_game_candidates": int_game_candidates,
                "int_games_resolved": int_games_resolved,
                "player_appearances_stage_google": self._align_stage_game_ids(source_bundles[0].appearances),
                "player_appearances_stage_pitchero": self._align_stage_game_ids(source_bundles[1].appearances),
                "player_appearances_stage_rfu": self._align_stage_game_ids(source_bundles[2].appearances),
                "scorers_stage_google": self._align_stage_game_ids(source_bundles[0].scorers),
                "scorers_stage_pitchero": self._align_stage_game_ids(source_bundles[1].scorers),
                "scorers_stage_rfu": self._align_stage_game_ids(source_bundles[2].scorers),
                "games": games,
                "games_rfu": games_rfu,
                "player_appearances": appearances,
                "player_appearances_rfu": appearances_rfu,
                "lineouts": lineouts,
                "set_piece": set_piece,
                "season_scorers": season_scorers,
                "players": players,
                "player_awards": player_awards,
                "season_summary_enriched": season_summary_enriched,
                "squad_stats_enriched": squad_stats_enriched,
                "squad_position_profiles_enriched": squad_position_profiles_enriched,
                "squad_continuity_enriched": squad_continuity_enriched,
                "squad_stats_with_thresholds_enriched": squad_stats_with_thresholds_enriched,
                "player_profiles_canonical": player_profiles_canonical,
            }
        )
        self.create_views()

        if export:
            self.export_tables()
    
        # Store for post-enrichment scorer rebuild.
        self._last_build_scorers_2526_raw = scorers_2526_raw
        self._last_build_sponsors_raw = sponsors_raw

    def rebuild_post_enrichment(self) -> None:
        """Rebuild scorer-dependent tables after Pitchero supplemental enrichment.

        ``_apply_pitchero_supplemental_enrichment`` writes try/conversion/penalty
        scorer JSON back onto the ``games`` table rows *after* the main ``build()``
        run has already populated ``season_scorers`` and the player tables.  This
        method re-reads the now-enriched ``games`` table and rebuilds every table
        whose content depends on scorer data:

        Tables rebuilt
        --------------
        - ``scorers_stage_google``      — re-derived from enriched canonical games
        - ``season_scorers``            — per-player season try/con/pen/dg totals
        - ``players``                   — career aggregates including scoring
        - ``season_summary_enriched``   — scorer-driven season leader summaries
        - ``player_profiles_canonical`` — full profile card payload per player

        Tables NOT rebuilt
        ------------------
        ``player_appearances``, ``lineouts``, ``set_piece``, ``squad_stats_*``,
        and ``squad_continuity_enriched`` are not affected by scorer data, so
        they are left intact.
        """
        scorers_2526_raw = getattr(self, "_last_build_scorers_2526_raw", pd.DataFrame())
        sponsors_raw = getattr(self, "_last_build_sponsors_raw", pd.DataFrame())

        games = self.con.execute("SELECT * FROM games").df()
        appearances = self.con.execute("SELECT * FROM player_appearances").df()
        lineouts = self.con.execute("SELECT * FROM lineouts").df()
        set_piece = self.con.execute("SELECT * FROM set_piece").df()

        games_stage = games.rename(
            columns={
                "score_for": "pf",
                "score_against": "pa",
                "vice_captain_1": "vc1",
                "vice_captain_2": "vc2",
            }
        ).copy()
        games_stage["source"] = "google"
        scorers_google_stage = self._build_scorers_stage_from_games(games_stage, "google")
        scorers_google_stage = pd.concat(
            [scorers_google_stage, self._build_scorers_stage_from_sheet(scorers_2526_raw, games_stage)],
            ignore_index=True,
        )
        scorers_staged_all = scorers_google_stage.reindex(columns=SCORER_STAGE_COLUMNS)
        season_scorers = self._build_season_scorers(scorers_staged_all, appearances)
        players = self._build_players(appearances, games, lineouts, season_scorers, sponsors_raw=sponsors_raw)
        player_profiles_base = self._build_player_profiles_base(players, appearances, games, season_scorers)
        season_summary_enriched = self._build_season_summary(games, appearances, season_scorers, set_piece)
        player_profiles_canonical = self._build_player_profiles_canonical(player_profiles_base)

        for table in ("season_scorers", "players", "season_summary_enriched", "player_profiles_canonical"):
            self.con.execute(f"DELETE FROM {table}")

        self.con.execute("DELETE FROM scorers_stage_google")

        self._insert("scorers_stage_google", scorers_google_stage)
        self._insert("season_scorers", season_scorers)
        self._insert("players", players)
        self._insert("season_summary_enriched", season_summary_enriched)
        self._insert("player_profiles_canonical", player_profiles_canonical)

    def create_views(self) -> None:
        self.create_tries_by_position_view()
        self.con.execute(
            """
            CREATE VIEW v_season_results AS
            SELECT
                season,
                squad,
                game_type,
                COUNT(*) AS played,
                SUM(CASE WHEN result = 'W' THEN 1 ELSE 0 END) AS won,
                SUM(CASE WHEN result = 'L' THEN 1 ELSE 0 END) AS lost,
                SUM(CASE WHEN result = 'D' THEN 1 ELSE 0 END) AS drawn,
                SUM(score_for) AS points_for,
                SUM(score_against) AS points_against
            FROM games
            WHERE result IS NOT NULL AND result IN ('W', 'L', 'D')
            GROUP BY season, squad, game_type
            """
        )

        self.con.execute(
            """
            CREATE VIEW v_red_zone AS
            SELECT
                sp.game_id,
                sp.season,
                sp.squad,
                sp.date,
                sp.opposition,
                g.game_type,
                sp.team,
                sp.entries_22m,
                sp.tries,
                sp.points,
                sp.tries_per_entry,
                sp.points_per_entry
            FROM set_piece sp
            LEFT JOIN games g ON sp.game_id = g.game_id
            WHERE sp.entries_22m IS NOT NULL
            ORDER BY sp.date DESC, sp.squad, sp.team
            """
        )

        self.con.execute(
            """
            CREATE VIEW v_rfu_team_games AS
            WITH team_games AS (
                SELECT
                    match_id,
                    season,
                    league,
                    tracked_squad AS squad,
                    date,
                    home_team AS team,
                    away_team AS opposition,
                    'H' AS home_away,
                    home_score AS score_for,
                    away_score AS score_against,
                    home_walkover AS team_walkover,
                    away_walkover AS opposition_walkover,
                    lineup_available_home AS lineup_available
                FROM games_rfu

                UNION ALL

                SELECT
                    match_id,
                    season,
                    league,
                    tracked_squad AS squad,
                    date,
                    away_team AS team,
                    home_team AS opposition,
                    'A' AS home_away,
                    away_score AS score_for,
                    home_score AS score_against,
                    away_walkover AS team_walkover,
                    home_walkover AS opposition_walkover,
                    lineup_available_away AS lineup_available
                FROM games_rfu
            )
            SELECT
                *,
                LAST_VALUE(
                    CASE WHEN NOT COALESCE(team_walkover, FALSE)
                              AND NOT COALESCE(opposition_walkover, FALSE)
                         THEN match_id END IGNORE NULLS
                ) OVER (
                    PARTITION BY season, team ORDER BY date, match_id
                    ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
                ) AS previous_match_id
            FROM team_games
            """
        )

        self.con.execute(
            """
            CREATE VIEW v_rfu_squad_size AS
            WITH player_units AS (
                SELECT
                    season,
                    league,
                    tracked_squad AS squad,
                    team,
                    player,
                    CASE
                        WHEN MAX(CASE WHEN unit = 'Forwards' THEN 1 ELSE 0 END) = 1 THEN 'Forwards'
                        WHEN MAX(CASE WHEN unit = 'Backs' THEN 1 ELSE 0 END) = 1 THEN 'Backs'
                        ELSE 'Bench'
                    END AS unit
                FROM player_appearances_rfu
                GROUP BY season, league, tracked_squad, team, player
            )
            SELECT season, league, squad, team, unit, COUNT(*) AS players
            FROM player_units
            WHERE unit IN ('Forwards', 'Backs')
            GROUP BY season, league, squad, team, unit

            UNION ALL

            SELECT season, league, squad, team, 'Total' AS unit, COUNT(*) AS players
            FROM player_units
            GROUP BY season, league, squad, team
            """
        )

        self.con.execute(
            """
            CREATE VIEW v_rfu_match_retention AS
            WITH starters AS (
                SELECT
                    match_id,
                    previous_match_id,
                    season,
                    league,
                    tracked_squad AS squad,
                    date,
                    team,
                    opposition,
                    player,
                    unit
                FROM player_appearances_rfu
                WHERE is_starter = TRUE
            ),
            starter_units AS (
                SELECT match_id, previous_match_id, season, league, squad, date, team, opposition, player, 'Total' AS unit
                FROM starters

                UNION ALL

                SELECT match_id, previous_match_id, season, league, squad, date, team, opposition, player, unit
                FROM starters
                WHERE unit IN ('Forwards', 'Backs')
            ),
            lineup_flags AS (
                SELECT match_id, team, COUNT(*) > 0 AS lineup_available
                FROM starters
                GROUP BY match_id, team
            )
            SELECT
                curr.season,
                curr.league,
                curr.squad,
                curr.team,
                curr.opposition,
                curr.date,
                curr.match_id,
                curr.previous_match_id,
                curr.unit,
                COALESCE(MAX(CASE WHEN prev_lineup.lineup_available THEN 1 ELSE 0 END), 0) AS previous_lineup_available,
                COUNT(DISTINCT CASE WHEN prev.player IS NOT NULL THEN curr.player END) AS retained
            FROM starter_units curr
            LEFT JOIN lineup_flags prev_lineup
                ON prev_lineup.match_id = curr.previous_match_id
                AND prev_lineup.team = curr.team
            LEFT JOIN starter_units prev
                ON prev.match_id = curr.previous_match_id
                AND prev.team = curr.team
                AND prev.unit = curr.unit
                AND prev.player = curr.player
            GROUP BY
                curr.season,
                curr.league,
                curr.squad,
                curr.team,
                curr.opposition,
                curr.date,
                curr.match_id,
                curr.previous_match_id,
                curr.unit
            """
        )

        self.con.execute(
            """
            CREATE VIEW v_rfu_average_retention AS
            SELECT
                season,
                league,
                squad,
                team,
                unit,
                AVG(retained) AS average_retention,
                COUNT(*) AS game_pairs
            FROM v_rfu_match_retention
            WHERE previous_match_id IS NOT NULL
              AND previous_lineup_available = 1
            GROUP BY season, league, squad, team, unit
            """
        )

        self.con.execute(
            """
            CREATE VIEW v_rfu_lineup_coverage AS
            SELECT
                season,
                league,
                squad,
                team,
                COUNT(*) AS total_games,
                SUM(CASE WHEN lineup_available THEN 1 ELSE 0 END) AS games_with_lineups
            FROM v_rfu_team_games
            GROUP BY season, league, squad, team
            """
        )

    def create_tries_by_position_view(self) -> None:
        """Join canonical match scorers to their selected position, retaining gaps."""
        aliases = ", ".join(
            "('" + source.replace("'", "''") + "', '" + target.replace("'", "''") + "')"
            for source, target in sorted(PITCHERO_TO_GOOGLE_CANONICAL_NAMES.items())
        )
        self.con.execute(
            f"""
            CREATE OR REPLACE VIEW v_tries_by_position AS
            WITH aliases(raw_name, canonical_name) AS (VALUES {aliases}),
            match_scorers AS (
                SELECT *,
                    UNNEST(map_entries(CAST(
                        COALESCE(NULLIF(TRIM(tries_scorers), ''), '{{}}')::JSON
                        AS MAP(VARCHAR, INTEGER)
                    ))) AS scorer
                FROM games
            ), canonical_appearances AS (
                SELECT a.*, COALESCE(n.canonical_name, TRIM(a.player)) AS canonical_player
                FROM player_appearances a
                LEFT JOIN aliases n ON n.raw_name = TRIM(a.player)
                WHERE NOT COALESCE(a.is_backfill, FALSE)
            ), unique_appearances AS (
                SELECT * FROM canonical_appearances
                QUALIFY COUNT(*) OVER (PARTITION BY game_id, canonical_player) = 1
            ), usual_units AS (
                SELECT canonical_player AS player,
                    CASE WHEN COUNT(*) FILTER (WHERE number BETWEEN 9 AND 15)
                                   > COUNT(*) FILTER (WHERE number BETWEEN 1 AND 8)
                         THEN 'Backs' ELSE 'Forwards' END AS usual_unit
                FROM canonical_appearances
                WHERE number BETWEEN 1 AND 15
                GROUP BY canonical_player
            )
            SELECT g.game_id, g.date, g.season, g.squad, g.game_type,
                g.scorer.key AS player, g.scorer.value AS tries,
                a.player AS matched_player,
                a.number AS starting_number,
                CASE WHEN a.number BETWEEN 1 AND 15 THEN a.position
                     WHEN a.number > 15 THEN 'Bench' ELSE 'Unknown' END AS position,
                CASE WHEN a.number BETWEEN 1 AND 3 THEN 'Front Row'
                     WHEN a.number BETWEEN 4 AND 5 THEN 'Second Row'
                     WHEN a.number BETWEEN 6 AND 8 THEN 'Back Row'
                     WHEN a.number BETWEEN 9 AND 10 THEN 'Half Backs'
                     WHEN a.number BETWEEN 12 AND 13 THEN 'Centres'
                     WHEN a.number IN (11, 14, 15) THEN 'Back Three'
                     WHEN a.number > 15 THEN 'Bench'
                     ELSE 'Unknown' END AS position_group,
                CASE WHEN a.number BETWEEN 1 AND 8 THEN 'Forwards'
                     WHEN a.number BETWEEN 9 AND 15 THEN 'Backs'
                     WHEN a.number > 15 THEN COALESCE(u.usual_unit, 'Forwards')
                     ELSE 'Unknown' END AS unit
            FROM match_scorers g
            LEFT JOIN aliases n ON n.raw_name = TRIM(g.scorer.key)
            LEFT JOIN unique_appearances a
                ON a.game_id = g.game_id
                   AND a.canonical_player = COALESCE(n.canonical_name, TRIM(g.scorer.key))
            LEFT JOIN usual_units u ON u.player = a.canonical_player
            WHERE g.scorer.value > 0
            """
        )

    def query(self, sql: str, params: list[Any] | None = None) -> pd.DataFrame:
        return self.con.execute(sql, params or []).df()

    def export_tables(self) -> None:
        self.export_root.mkdir(parents=True, exist_ok=True)

        expected_export_names = {f"{name}.json" for name in (EXPORT_TABLE_NAMES + EXPORT_VIEW_NAMES)}
        expected_export_names.update({"scorer_coverage_audit.json", "scorer_coverage_audit.csv"})
        for path in self.export_root.glob("*.*"):
            if path.name not in expected_export_names:
                path.unlink()

        for name in EXPORT_TABLE_NAMES + EXPORT_VIEW_NAMES:
            df = self.con.execute(f"SELECT * FROM {name}").df()
            export_df = _normalise_dates_for_json(df)

            if name in EXPORT_JSON_COLUMNS and not export_df.empty:
                for col, default_type in EXPORT_JSON_COLUMNS[name].items():
                    if col in export_df.columns:
                        default_value = [] if default_type == "array" else {}
                        export_df[col] = export_df[col].apply(
                            lambda value: json.loads(value) if isinstance(value, str) and value.strip() else default_value
                        )

            export_df.to_json(self.export_root / f"{name}.json", orient="records", date_format="iso")

        # Scorer coverage audit: identify game_ids still missing all scorer payloads.
        scorer_audit_df = self.con.execute(
            """
            SELECT
                game_id,
                date,
                season,
                squad,
                opposition,
                game_type,
                result,
                captain,
                motm,
                pitchero_match_url,
                tries_scorers,
                conversions_scorers,
                penalties_scorers,
                drop_goals_scorers,
                CASE
                    WHEN NULLIF(TRIM(COALESCE(tries_scorers, '')), '') IS NOT NULL
                      OR NULLIF(TRIM(COALESCE(conversions_scorers, '')), '') IS NOT NULL
                      OR NULLIF(TRIM(COALESCE(penalties_scorers, '')), '') IS NOT NULL
                      OR NULLIF(TRIM(COALESCE(drop_goals_scorers, '')), '') IS NOT NULL
                    THEN TRUE ELSE FALSE
                END AS has_any_scorers,
                CASE
                    WHEN NULLIF(TRIM(COALESCE(pitchero_match_url, '')), '') IS NOT NULL
                    THEN TRUE ELSE FALSE
                END AS has_pitchero_url
            FROM games
            ORDER BY date DESC, squad, opposition
            """
        ).df()
        scorer_audit_df = _normalise_dates_for_json(scorer_audit_df)
        scorer_audit_df.to_json(self.export_root / "scorer_coverage_audit.json", orient="records", date_format="iso")
        scorer_audit_df.to_csv(self.export_root / "scorer_coverage_audit.csv", index=False)

    def _insert(self, table_name: str, df: pd.DataFrame) -> None:
        if df.empty:
            return
        self.con.execute(f"INSERT INTO {table_name} SELECT * FROM df")

    def _build_int_game_candidates(
        self,
        games_google_stage: pd.DataFrame,
        games_pitchero_stage: pd.DataFrame,
        games_rfu_stage: pd.DataFrame,
    ) -> pd.DataFrame:
        columns = [
            "candidate_id",
            "source_system",
            "source_record_id",
            "match_date",
            "season",
            "squad",
            "competition",
            "game_type",
            "opposition",
            "opposition_club",
            "opposition_squad",
            "home_away",
            "pf",
            "pa",
            "result",
            "captain",
            "motm",
            "vc1",
            "vc2",
            "tries_scorers",
            "conversions_scorers",
            "penalties_scorers",
            "drop_goals_scorers",
            "pitchero_match_url",
            "match_group_key",
            "source_rank",
            "confidence_score",
            "has_score_conflict",
            "has_result_conflict",
            "has_opposition_conflict",
        ]

        staged = pd.concat(
            [games_google_stage, games_pitchero_stage, games_rfu_stage],
            ignore_index=True,
        )
        if staged.empty:
            return pd.DataFrame(columns=columns)

        df = staged.copy()
        df["source_system"] = df.get("source", "unknown").astype(str)
        df["source_record_id"] = df.get("game_id", pd.Series(index=df.index, dtype="object"))
        df["match_date"] = pd.to_datetime(df.get("date", pd.NaT), errors="coerce").dt.date

        for col in [
            "season",
            "squad",
            "competition",
            "game_type",
            "opposition",
            "opposition_club",
            "opposition_squad",
            "home_away",
            "result",
            "captain",
            "motm",
            "vc1",
            "vc2",
            "tries_scorers",
            "conversions_scorers",
            "penalties_scorers",
            "drop_goals_scorers",
            "pitchero_match_url",
            "pf",
            "pa",
        ]:
            if col not in df.columns:
                df[col] = None

        df["opposition_club"] = df["opposition_club"].fillna(df["opposition"]).astype(str).str.strip()
        df.loc[df["opposition_club"].str.lower().eq("nan"), "opposition_club"] = ""

        df["match_group_key"] = df.apply(
            lambda row: _canonical_game_id(
                row.get("match_date"),
                row.get("squad"),
                row.get("opposition_club") or row.get("opposition"),
            ),
            axis=1,
        )
        df["source_rank"] = df["source_system"].map(SOURCE_PRECEDENCE).fillna(99).astype(int)
        df["confidence_score"] = (
            1.0 - (df["source_rank"].clip(lower=0, upper=10) * 0.1)
        ).clip(lower=0.1)
        df["candidate_id"] = pd.RangeIndex(start=1, stop=len(df) + 1, step=1, dtype="int64")

        # Conflict flags: compare each candidate against the highest-priority sibling
        # within the same match_group_key.
        best = (
            df.sort_values("source_rank")
            .groupby("match_group_key", sort=False)
            .first()
            [["pf", "pa", "result", "opposition_club"]]
            .rename(columns=lambda c: f"_best_{c}")
        )
        df = df.join(best, on="match_group_key")

        df["pf"] = pd.to_numeric(df["pf"], errors="coerce")
        df["pa"] = pd.to_numeric(df["pa"], errors="coerce")

        df["has_score_conflict"] = (
            (df["pf"] != df["_best_pf"]) | (df["pa"] != df["_best_pa"])
        ) & (df["pf"].notna() & df["pa"].notna())
        df["has_result_conflict"] = (
            df["result"].fillna("") != df["_best_result"].fillna("")
        )
        df["has_opposition_conflict"] = (
            df["opposition_club"].str.lower().fillna("")
            != df["_best_opposition_club"].str.lower().fillna("")
        )

        return df[columns]

    def _build_int_games_resolved(self, candidates: pd.DataFrame) -> pd.DataFrame:
        """Select one best candidate per match_group_key and annotate with conflict summary.

        The winning row is the one with the lowest source_rank (highest source priority).
        Where multiple candidates share the same lowest rank (shouldn't happen normally),
        the first one encountered is kept. Conflict flags are aggregated across all
        candidates in the group so the resolved row knows if any source disagreed.
        """
        columns = [
            "resolved_id",
            "match_group_key",
            "winning_candidate_id",
            "source_system",
            "match_date",
            "season",
            "squad",
            "competition",
            "game_type",
            "opposition",
            "opposition_club",
            "opposition_squad",
            "home_away",
            "pf",
            "pa",
            "result",
            "captain",
            "motm",
            "vc1",
            "vc2",
            "tries_scorers",
            "conversions_scorers",
            "penalties_scorers",
            "drop_goals_scorers",
            "pitchero_match_url",
            "conflict_count",
            "has_any_score_conflict",
            "has_any_result_conflict",
            "has_any_opposition_conflict",
            "source_count",
        ]

        if candidates.empty:
            return pd.DataFrame(columns=columns)

        # Aggregate conflict summary per group.
        group_summary = candidates.groupby("match_group_key", sort=False).agg(
            source_count=("source_system", "count"),
            has_any_score_conflict=("has_score_conflict", "any"),
            has_any_result_conflict=("has_result_conflict", "any"),
            has_any_opposition_conflict=("has_opposition_conflict", "any"),
        )
        group_summary["conflict_count"] = (
            group_summary["has_any_score_conflict"].astype(int)
            + group_summary["has_any_result_conflict"].astype(int)
            + group_summary["has_any_opposition_conflict"].astype(int)
        )

        # Pick best (lowest source_rank) candidate per group.
        best = (
            candidates.sort_values(["match_group_key", "source_rank"])
            .groupby("match_group_key", sort=False)
            .first()
            .reset_index()
        )
        best = best.rename(columns={"candidate_id": "winning_candidate_id"})
        best = best.join(group_summary, on="match_group_key")

        best["resolved_id"] = pd.RangeIndex(start=1, stop=len(best) + 1, step=1, dtype="int64")

        return best[columns]

    def _build_ref_pitchero_player_name_overrides(self) -> pd.DataFrame:
        rows = [
            {"pitchero_name": pitchero_name, "canonical_name": canonical_name}
            for pitchero_name, canonical_name in sorted(PITCHERO_TO_GOOGLE_CANONICAL_NAMES.items())
        ]
        return pd.DataFrame(rows, columns=["pitchero_name", "canonical_name"])

    def _build_ref_pitchero_opposition_overrides(self) -> pd.DataFrame:
        rows = [
            {"opposition_key": opposition_key, "canonical_opposition": canonical_name}
            for opposition_key, canonical_name in sorted(PITCHERO_OPPOSITION_CANONICAL_NAMES.items())
        ]
        return pd.DataFrame(rows, columns=["opposition_key", "canonical_opposition"])

    def _build_ref_pitchero_match_url_overrides(self) -> pd.DataFrame:
        rows = [
            {"game_id": game_id, "pitchero_match_url": url}
            for game_id, url in sorted(MANUAL_PITCHERO_URL_OVERRIDES.items())
        ]
        return pd.DataFrame(rows, columns=["game_id", "pitchero_match_url"])

    def _build_league_history(self, league_history_raw: pd.DataFrame) -> pd.DataFrame:
        columns = [
            "season",
            "season_start_year",
            "squad",
            "league",
            "level",
            "rank",
            "teams",
            "team_id",
            "competition_id",
            "division_id",
        ]
        if league_history_raw.empty:
            return pd.DataFrame(columns=columns)

        df = league_history_raw.copy()
        for column in ("season", "squad", "league", "level", "rank", "teams", "team_id", "competition_id", "division_id"):
            if column not in df.columns:
                df[column] = None

        df["season"] = df["season"].fillna("").astype(str).str.strip()
        df["squad"] = df["squad"].fillna("").astype(str).str.strip()
        df["league"] = df["league"].where(df["league"].notna(), None)
        df["league"] = df["league"].map(lambda value: str(value).strip() if value is not None else None)
        df["league"] = df["league"].replace("", None)
        for integer_column in ("level", "rank", "teams", "team_id", "competition_id", "division_id"):
            df[integer_column] = pd.to_numeric(df[integer_column], errors="coerce").astype("Int64")
        df = df[(df["season"] != "") & (df["squad"] != "")].copy()
        df["season_start_year"] = df["season"].map(_season_start_year).astype("Int64")
        df = df.sort_values(["season_start_year", "season", "squad"], na_position="last")
        df = df.drop_duplicates(subset=["season", "squad"], keep="last")

        return df[columns]

    def _build_league_table_standings(self, league_history: pd.DataFrame) -> pd.DataFrame:
        """Build league_table_standings by loading RFU-scraped league table JSON files
        for each squad and enriching with season/squad/level/league from league_history.

        Expects files at data/east_grinstead_{squad}_league_tables.json where each file
        is a flat list of row dicts produced by rfu_team_data.fetch_league_tables_all_seasons.
        """
        from python.rfu_team_data import EGRFC_SQUAD_TEAM_IDS

        out_columns = [
            "season", "squad", "level", "league",
            "position", "team",
            "played", "won", "drawn", "lost",
            "points_for", "points_against", "points_difference",
            "bonus_points", "points",
        ]

        def _rfu_season_to_slash(season_str: str) -> str:
            """Convert RFU YYYY-YYYY season label to YYYY/YY."""
            m = re.match(r"^(\d{4})-(\d{4})$", str(season_str).strip())
            if m:
                return f"{m.group(1)}/{m.group(2)[2:]}"
            return str(season_str)

        # Build lookup: (season_slash, squad) -> (level, league)
        history_lookup: dict[tuple[str, str], tuple] = {}
        if not league_history.empty:
            for _, row in league_history.iterrows():
                key = (str(row["season"]), str(row["squad"]))
                history_lookup[key] = (
                    row.get("level") if pd.notna(row.get("level")) else None,
                    row.get("league") if pd.notna(row.get("league")) else None,
                )

        all_rows: list[dict] = []
        for squad_label, team_id in EGRFC_SQUAD_TEAM_IDS.items():
            json_path = self.project_root / "data" / f"east_grinstead_{squad_label}_league_tables.json"
            if not json_path.exists():
                continue

            try:
                with json_path.open("r", encoding="utf-8") as fh:
                    raw_rows = json.load(fh)
            except Exception as exc:
                logging.warning("Could not load %s: %s", json_path, exc)
                continue

            for row in raw_rows:
                season_slash = _rfu_season_to_slash(row.get("season", ""))
                if not season_slash:
                    continue

                level, league = history_lookup.get((season_slash, squad_label), (None, None))

                team_name = row.get("TEAM") or row.get("team") or ""
                if not team_name:
                    continue

                all_rows.append(
                    {
                        "season": season_slash,
                        "squad": squad_label,
                        "level": level,
                        "league": league,
                        "position": row.get("#"),
                        "team": str(team_name).strip(),
                        "played": row.get("P"),
                        "won": row.get("W"),
                        "drawn": row.get("D"),
                        "lost": row.get("L"),
                        "points_for": row.get("PF"),
                        "points_against": row.get("PA"),
                        "points_difference": row.get("PD"),
                        "bonus_points": row.get("BP"),
                        "points": row.get("Pts"),
                    }
                )

        if not all_rows:
            return pd.DataFrame(columns=out_columns)

        df = pd.DataFrame(all_rows, columns=out_columns)
        for int_col in ("level", "position", "played", "won", "drawn", "lost",
                        "points_for", "points_against", "points_difference",
                        "bonus_points", "points"):
            df[int_col] = pd.to_numeric(df[int_col], errors="coerce").astype("Int64")

        df = df.sort_values(["season", "squad", "position"], na_position="last")
        df = df.drop_duplicates(subset=["season", "squad", "team"], keep="last")
        return df

    def _build_player_awards(self, awards_raw: pd.DataFrame, players: pd.DataFrame) -> pd.DataFrame:
        columns = ["season", "squad", "award", "winner", "winner_photo_url", "season_start_year"]
        if awards_raw.empty:
            return pd.DataFrame(columns=columns)

        df = awards_raw.copy()
        for col in ("season", "squad", "award", "winner"):
            if col not in df.columns:
                df[col] = ""

        df["season"] = df["season"].fillna("").astype(str).str.strip()
        df["squad"] = df["squad"].fillna("").astype(str).str.strip()
        df["award"] = df["award"].fillna("").astype(str).str.strip()
        df["winner"] = df["winner"].fillna("").astype(str).str.strip()

        df = df[(df["season"] != "") & (df["award"] != "") & (df["winner"] != "")].copy()
        if df.empty:
            return pd.DataFrame(columns=columns)

        df["squad"] = df["squad"].map(
            lambda value: "1st" if str(value).lower().startswith("1") else (
                "2nd" if str(value).lower().startswith("2") else str(value)
            )
        )

        photo_lookup_exact: dict[str, str] = {}
        photo_lookup_normalized: dict[str, str] = {}
        if not players.empty and {"name", "photo_url"}.issubset(players.columns):
            for _, row in players[["name", "photo_url"]].dropna(subset=["name"]).iterrows():
                name = str(row.get("name") or "").strip()
                photo_url = row.get("photo_url")
                if not name or pd.isna(photo_url):
                    continue
                photo_text = str(photo_url).strip()
                if not photo_text:
                    continue
                photo_lookup_exact[name] = photo_text
                photo_lookup_normalized[normalize_lookup_key(name)] = photo_text

        def _resolve_photo(winner_name: str) -> str | None:
            direct = photo_lookup_exact.get(winner_name)
            if direct:
                return direct
            return photo_lookup_normalized.get(normalize_lookup_key(winner_name))

        df["winner_photo_url"] = df["winner"].map(_resolve_photo)
        df["season_start_year"] = df["season"].map(_season_start_year).astype("Int64")

        df = df.drop_duplicates(subset=["season", "squad", "award", "winner"], keep="last")
        df = df.sort_values(["season_start_year", "season", "squad", "award"], ascending=[False, False, True, True])
        return df[columns]

    def _build_pitchero_games_raw(self, historic_games_raw: pd.DataFrame) -> pd.DataFrame:
        columns = [
            "game_id",
            "date",
            "season",
            "squad",
            "competition",
            "game_type",
            "opposition",
            "opposition_club",
            "opposition_squad",
            "home_away",
            "pf",
            "pa",
            "result",
            "margin",
            "captain",
            "motm",
            "vc1",
            "vc2",
            "tries_scorers",
            "conversions_scorers",
            "penalties_scorers",
            "drop_goals_scorers",
            "pitchero_match_url",
        ]
        if historic_games_raw.empty:
            return pd.DataFrame(columns=columns)

        df = historic_games_raw.copy().reindex(columns=columns)
        df["date"] = _safe_date(df["date"])
        df["opposition"] = df["opposition"].map(_canonical_pitchero_opposition_name)
        df["opposition_club"] = df["opposition_club"].fillna(df["opposition"])
        df["opposition_club"] = df["opposition_club"].map(_canonical_pitchero_opposition_name).map(_opposition_club_name)
        inferred_opp_squad = df["opposition"].map(lambda value: _team_number_to_label(_split_opposition_club_team(value)[1]))
        df["opposition_squad"] = df["opposition_squad"].fillna(inferred_opp_squad)
        df["game_id"] = df.apply(
            lambda row: _canonicalize_game_id(
                row.get("game_id"),
                match_date=row.get("date"),
                squad=row.get("squad"),
                opposition=row.get("opposition_club") or row.get("opposition"),
            ),
            axis=1,
        )
        rescheduled = df["game_id"].isin(MANUAL_PITCHERO_DATE_OVERRIDES)
        if rescheduled.any():
            df.loc[rescheduled, "date"] = df.loc[rescheduled, "game_id"].map(
                lambda game_id: date.fromisoformat(MANUAL_PITCHERO_DATE_OVERRIDES[game_id])
            )
            df.loc[rescheduled, "game_id"] = df.loc[rescheduled, "game_id"].map(PITCHERO_GAME_ID_DATE_ALIASES)
        # Preserve raw score values to detect non-numeric values (e.g., "W-L") before conversion
        df["_raw_pf"] = df["pf"].astype(str)
        df["_raw_pa"] = df["pa"].astype(str)
        df["pf"] = pd.to_numeric(df["pf"], errors="coerce").astype("Int64")
        df["pa"] = pd.to_numeric(df["pa"], errors="coerce").astype("Int64")
        df["margin"] = pd.to_numeric(df["margin"], errors="coerce").astype("Int64")
        return df.drop_duplicates(subset=["game_id"])

    def _build_pitchero_games_clean(self, pitchero_games_raw: pd.DataFrame) -> pd.DataFrame:
        if pitchero_games_raw.empty:
            return pitchero_games_raw.copy()

        df = pitchero_games_raw.copy()
        historic_seasons = set(HISTORIC_PITCHERO_SEASON_IDS.keys())
        historic_mask = df["season"].isin(historic_seasons)
        df.loc[historic_mask, "opposition"] = df.loc[historic_mask, "opposition"].map(_canonical_pitchero_opposition_name)
        for col in ["captain", "motm", "vc1", "vc2"]:
            df[col] = df[col].map(_canonical_player_name)
        
        # Filter out unfulfilled fixtures (0-0 scores or non-numeric score values like "W-L").
        # A fixture is considered unfulfilled if:
        # 1. Both scores are 0 (0-0 draw)
        # 2. The raw score values couldn't be parsed as numeric (e.g., "W-L", walkover markers)
        def is_unfulfilled_fixture(row):
            # Check if both scores are 0 (unfulfilled fixture marker)
            if pd.notna(row.get("pf")) and pd.notna(row.get("pa")):
                if int(row["pf"]) == 0 and int(row["pa"]) == 0:
                    return True
            
            # Check if raw scores were non-numeric (couldn't parse to numbers)
            raw_pf = str(row.get("_raw_pf", "")).strip()
            raw_pa = str(row.get("_raw_pa", "")).strip()
            
            # If raw score contains non-numeric characters (except "."), it's likely unfulfilled
            if raw_pf and not raw_pf.replace(".", "").isdigit():
                return True
            if raw_pa and not raw_pa.replace(".", "").isdigit():
                return True
            
            return False
        
        initial_count = len(df)
        df = df[~df.apply(is_unfulfilled_fixture, axis=1)]
        filtered_count = initial_count - len(df)
        if filtered_count > 0:
            print(f"Removed {filtered_count} unfulfilled Pitchero fixtures (0-0 or non-numeric scores)")
        
        # Drop the temporary raw score columns
        df = df.drop(columns=["_raw_pf", "_raw_pa"], errors="ignore")
        
        return df

    def _build_pitchero_player_appearances_raw(self, historic_appearances_raw: pd.DataFrame) -> pd.DataFrame:
        columns = [
            "appearance_id",
            "game_id",
            "player",
            "shirt_number",
            "position",
            "position_group",
            "unit",
            "is_starter",
            "is_captain",
            "is_vc",
            "player_join",
        ]
        if historic_appearances_raw.empty:
            return pd.DataFrame(columns=columns)

        df = historic_appearances_raw.copy().reindex(columns=columns)
        df["game_id"] = df["game_id"].map(_canonicalize_game_id)
        df["game_id"] = df["game_id"].map(lambda game_id: PITCHERO_GAME_ID_DATE_ALIASES.get(game_id, game_id))
        df["shirt_number"] = pd.to_numeric(df["shirt_number"], errors="coerce").astype("Int64")
        for flag_col in ["is_starter", "is_captain", "is_vc"]:
            df[flag_col] = df[flag_col].fillna(False).astype(bool)
        return df.drop_duplicates(subset=["appearance_id"])

    def _build_pitchero_player_appearances_clean(self, pitchero_apps_raw: pd.DataFrame) -> pd.DataFrame:
        if pitchero_apps_raw.empty:
            return pitchero_apps_raw.copy()

        df = pitchero_apps_raw.copy()
        df["player"] = df["player"].map(_canonical_player_name)
        df["player_join"] = df["player"].map(clean_name)
        return df.drop_duplicates(subset=["appearance_id"])

    def _build_pitchero_stats_raw(self, pitchero_stats_source: pd.DataFrame) -> pd.DataFrame:
        expected_columns = ["Season", "Squad", "Player_join", "A", "Event", "Count"]
        if pitchero_stats_source.empty:
            return pd.DataFrame(columns=expected_columns)

        df = pitchero_stats_source.copy().reindex(columns=expected_columns)
        df["A"] = pd.to_numeric(df["A"], errors="coerce").fillna(0).astype(int)
        df["Count"] = pd.to_numeric(df["Count"], errors="coerce").fillna(0).astype(int)
        return df

    def _build_pitchero_stats_clean(self, pitchero_stats_raw: pd.DataFrame) -> pd.DataFrame:
        if pitchero_stats_raw.empty:
            return pitchero_stats_raw.copy()

        df = pitchero_stats_raw.copy()
        df["Squad"] = df["Squad"].astype(str).str.strip()
        df["Season"] = df["Season"].astype(str).str.strip()
        df["Event"] = df["Event"].astype(str).str.strip()
        df = df[df["Squad"].isin(["1st", "2nd"])].copy()
        df = df[df["Event"].isin(["T", "Con", "PK", "DG", "YC", "RC"])].copy()
        return df

    def _load_pitchero(self, extractor: DataExtractor, refresh: bool) -> pd.DataFrame:
        expected_columns = ["Season", "Squad", "Player_join", "A", "Event", "Count"]

        if self.pitchero_cache_file.exists() and not refresh:
            cached = pd.read_json(self.pitchero_cache_file)
            if all(c in cached.columns for c in expected_columns):
                return cached[expected_columns]

        pitchero = extractor.extract_pitchero_stats()[expected_columns]
        self.pitchero_cache_file.parent.mkdir(parents=True, exist_ok=True)
        pitchero.to_json(self.pitchero_cache_file, orient="records")
        return pitchero

    def _load_historic_pitchero_team_sheets(
        self,
        extractor: DataExtractor,
        refresh_pitchero: bool,
    ) -> tuple[pd.DataFrame, pd.DataFrame]:
        cache_games_cols = [
            "game_id",
            "date",
            "season",
            "squad",
            "competition",
            "game_type",
            "opposition",
            "home_away",
            "pf",
            "pa",
            "result",
            "margin",
            "captain",
            "motm",
            "vc1",
            "vc2",
            "tries_scorers",
            "conversions_scorers",
            "penalties_scorers",
            "drop_goals_scorers",
            "pitchero_match_url",
        ]
        cache_apps_cols = [
            "appearance_id",
            "game_id",
            "player",
            "shirt_number",
            "position",
            "position_group",
            "unit",
            "is_starter",
            "is_captain",
            "is_vc",
            "player_join",
        ]

        if refresh_pitchero:
            games_df, apps_df = extractor.extract_pitchero_historic_team_sheets(
                seasons=sorted(HISTORIC_PITCHERO_SEASON_IDS.keys()),
                squads=(1, 2),
            )
            games_df, apps_df = self._filter_to_historic_pitchero_seasons(games_df, apps_df)
            if not games_df.empty or not apps_df.empty:
                self._write_historic_pitchero_cache(games_df, apps_df)
            return games_df.reindex(columns=cache_games_cols), apps_df.reindex(columns=cache_apps_cols)

        if self.historic_pitchero_cache_file.exists():
            cached_games, cached_apps = self._read_historic_pitchero_cache()
            cached_games, cached_apps = self._filter_to_historic_pitchero_seasons(cached_games, cached_apps)
            return cached_games.reindex(columns=cache_games_cols), cached_apps.reindex(columns=cache_apps_cols)

        boot_games, boot_apps = self._bootstrap_historic_cache_from_local_backend()
        boot_games, boot_apps = self._filter_to_historic_pitchero_seasons(boot_games, boot_apps)
        if not boot_games.empty or not boot_apps.empty:
            self._write_historic_pitchero_cache(boot_games, boot_apps)
            return boot_games.reindex(columns=cache_games_cols), boot_apps.reindex(columns=cache_apps_cols)

        raise FileNotFoundError(
            "Historic Pitchero cache not found. Run with --refresh-pitchero once to create "
            f"{self.historic_pitchero_cache_file.as_posix()}"
        )

    def _read_historic_pitchero_cache(self) -> tuple[pd.DataFrame, pd.DataFrame]:
        with self.historic_pitchero_cache_file.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        games = pd.DataFrame(payload.get("games", []))
        appearances = pd.DataFrame(payload.get("appearances", []))
        return games, appearances

    def _filter_to_historic_pitchero_seasons(
        self,
        games_df: pd.DataFrame,
        apps_df: pd.DataFrame,
    ) -> tuple[pd.DataFrame, pd.DataFrame]:
        """Restrict cached Pitchero team-sheet data to configured historic seasons only."""
        historic_seasons = set(HISTORIC_PITCHERO_SEASON_IDS.keys())

        if games_df.empty:
            return games_df.copy(), apps_df.copy()

        filtered_games = games_df.copy()
        if "season" in filtered_games.columns:
            filtered_games["season"] = filtered_games["season"].astype(str).str.strip()
            filtered_games = filtered_games[filtered_games["season"].isin(historic_seasons)].copy()

        if apps_df.empty:
            return filtered_games, apps_df.copy()

        if "game_id" not in filtered_games.columns or "game_id" not in apps_df.columns:
            return filtered_games, apps_df.copy()

        historic_game_ids = set(filtered_games["game_id"].astype(str))
        filtered_apps = apps_df.copy()
        filtered_apps = filtered_apps[filtered_apps["game_id"].astype(str).isin(historic_game_ids)].copy()
        return filtered_games, filtered_apps

    def _write_historic_pitchero_cache(self, games_df: pd.DataFrame, apps_df: pd.DataFrame) -> None:
        payload = {
            "games": games_df.to_dict(orient="records"),
            "appearances": apps_df.to_dict(orient="records"),
        }
        self.historic_pitchero_cache_file.parent.mkdir(parents=True, exist_ok=True)
        with self.historic_pitchero_cache_file.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle)

    def _bootstrap_historic_cache_from_local_backend(self) -> tuple[pd.DataFrame, pd.DataFrame]:
        historic_seasons_sql = ", ".join([f"'{season}'" for season in HISTORIC_PITCHERO_SEASON_IDS.keys()])
        candidate_paths = [
            self.project_root / "data" / "egrfc_backend.duckdb",
            self.project_root / "data" / "egrfc_backend_reconcile.duckdb",
        ]

        for candidate in candidate_paths:
            if not candidate.exists() or candidate.resolve() == self.db_file.resolve():
                continue
            try:
                with duckdb.connect(str(candidate), read_only=True) as con:
                    games = con.execute(
                        f"""
                        SELECT
                            game_id,
                            CAST(date AS TEXT) AS date,
                            season,
                            squad,
                            competition,
                            game_type,
                            opposition,
                            home_away,
                            score_for AS pf,
                            score_against AS pa,
                            result,
                            ABS(score_for - score_against) AS margin,
                            captain,
                            motm,
                            vice_captain_1 AS vc1,
                            vice_captain_2 AS vc2,
                            tries_scorers,
                            conversions_scorers,
                            penalties_scorers,
                            drop_goals_scorers,
                            pitchero_match_url
                        FROM games
                        WHERE season IN ({historic_seasons_sql})
                        """
                    ).df()

                    appearances = con.execute(
                        f"""
                        SELECT
                            CONCAT(game_id, '_', number) AS appearance_id,
                            game_id,
                            player,
                            number AS shirt_number,
                            position,
                            NULL::TEXT AS position_group,
                            unit,
                            is_starter,
                            is_captain,
                            is_vice_captain AS is_vc,
                            player AS player_join
                        FROM player_appearances
                        WHERE season IN ({historic_seasons_sql})
                        """
                    ).df()
                    if not appearances.empty:
                        appearances["player_join"] = appearances["player"].map(clean_name)
                    if not games.empty or not appearances.empty:
                        return games, appearances
            except Exception:
                continue

        return pd.DataFrame(), pd.DataFrame()

    def _extract_2526_scorers(self, extractor: DataExtractor) -> pd.DataFrame:
        spreadsheet = extractor.client.open_by_url(extractor.sheet_url)
        try:
            worksheet = spreadsheet.worksheet("Scorers")
            start_index = 1  # firstRow=2 in metadata
        except Exception:
            # Backward compatibility with older workbooks.
            worksheet = spreadsheet.worksheet("25/26 Scorers")
            start_index = 1
        values = worksheet.get_all_values()
        if not values:
            return pd.DataFrame(columns=["Squad", "Date", "Opposition", "Score", "Count", "Player", "Points"])

        header = [str(cell).strip() for cell in values[0]]
        normalised_to_idx = {
            normalize_lookup_key(column): idx
            for idx, column in enumerate(header)
            if str(column).strip()
        }

        def _col_idx(*candidates: str) -> int | None:
            for candidate in candidates:
                idx = normalised_to_idx.get(normalize_lookup_key(candidate))
                if idx is not None:
                    return idx
            return None

        squad_idx = _col_idx("Squad")
        date_idx = _col_idx("Date")
        opposition_idx = _col_idx("Opposition")
        score_idx = _col_idx("Score", "Type")
        count_idx = _col_idx("Count")
        player_idx = _col_idx("Scorer", "Player")
        points_idx = _col_idx("Points")

        def _cell(row: list[Any], idx: int | None, fallback_idx: int | None = None) -> str:
            for candidate in [idx, fallback_idx]:
                if candidate is None:
                    continue
                if 0 <= candidate < len(row):
                    return str(row[candidate]).strip()
            return ""

        rows: list[dict[str, Any]] = []
        for row in values[start_index:]:
            if not row:
                continue

            # Positional fallbacks preserve legacy 25/26 sheet compatibility.
            squad = _cell(row, squad_idx, fallback_idx=1)
            date = _cell(row, date_idx, fallback_idx=2)
            opposition = _cell(row, opposition_idx, fallback_idx=3)
            score = _cell(row, score_idx, fallback_idx=4)
            count_raw = _cell(row, count_idx, fallback_idx=5)
            player = _cell(row, player_idx, fallback_idx=6 if count_idx is None else None)
            points = _cell(row, points_idx, fallback_idx=7 if count_idx is not None else 6)

            if not squad or not player:
                continue

            count = pd.to_numeric(count_raw, errors="coerce")
            count = int(count) if pd.notna(count) and int(count) > 0 else 1

            rows.append(
                {
                    "Squad": squad,
                    "Date": date,
                    "Opposition": opposition,
                    "Score": score,
                    "Count": count,
                    "Player": player,
                    "Points": points,
                }
            )

        return pd.DataFrame(rows)

    def _attach_match_scorers(self, games: pd.DataFrame, scorers_2526_raw: pd.DataFrame) -> pd.DataFrame:
        games_with_scorers = games.copy()
        # Preserve any audit/intermediate metadata columns
        preserved_cols = {col: games_with_scorers[col] for col in games_with_scorers.columns 
                         if col.startswith("_")}
        
        base_column_order = [
            "game_id",
            "squad",
            "date",
            "season",
            "competition",
            "game_type",
            "opposition",
            "opposition_club",
            "opposition_squad",
            "home_away",
            "score_for",
            "score_against",
            "result",
            "captain",
            "motm",
            "vice_captain_1",
            "vice_captain_2",
        ]
        scorer_columns = [
            "tries_scorers",
            "conversions_scorers",
            "penalties_scorers",
            "drop_goals_scorers",
        ]
        if "pitchero_match_url" not in games_with_scorers.columns:
            games_with_scorers["pitchero_match_url"] = None
        for col in scorer_columns:
            if col not in games_with_scorers.columns:
                games_with_scorers[col] = None

        final_column_order = base_column_order + scorer_columns + ["pitchero_match_url"] + [
            "_resolved_source",
            "_resolved_winning_candidate_id",
            "_resolved_conflict_count",
        ]

        def _order_game_columns(df: pd.DataFrame) -> pd.DataFrame:
            for col in final_column_order:
                if col not in df.columns:
                    df[col] = None
            return df[final_column_order]

        if scorers_2526_raw.empty:
            return _order_game_columns(games_with_scorers)

        scorers = scorers_2526_raw.copy().rename(
            columns={
                "Squad": "squad",
                "Date": "date",
                "Opposition": "opposition",
                "Score": "score_type",
                "Scorer": "player",
                "Player": "player",
                "Count": "count",
            }
        )
        required = {"squad", "date", "opposition", "score_type", "player"}
        if not required.issubset(set(scorers.columns)):
            return _order_game_columns(games_with_scorers)

        scorers["date"] = _safe_date(scorers["date"])
        scorers["opposition"] = scorers["opposition"].astype(str).str.strip()
        scorers["opposition_club"] = scorers["opposition"].map(_opposition_club_name)
        scorers["score_type"] = scorers["score_type"].astype(str).str.strip().str.upper()
        scorers["player"] = scorers["player"].astype(str).str.strip()
        scorers["count"] = pd.to_numeric(scorers.get("count", 1), errors="coerce").fillna(1).astype(int)
        scorers = scorers[(scorers["player"] != "") & (scorers["count"] > 0)]
        if scorers.empty:
            return _order_game_columns(games_with_scorers)

        scorer_type_to_column = {
            "TRY": "tries_scorers",
            "T": "tries_scorers",
            "CON": "conversions_scorers",
            "CONVERSION": "conversions_scorers",
            "PK": "penalties_scorers",
            "PEN": "penalties_scorers",
            "PENALTY": "penalties_scorers",
            "DG": "drop_goals_scorers",
            "DROP GOAL": "drop_goals_scorers",
        }
        scorers["target_column"] = scorers["score_type"].map(scorer_type_to_column)
        scorers = scorers[scorers["target_column"].notna()]
        if scorers.empty:
            return _order_game_columns(games_with_scorers)

        keyed_games = games_with_scorers[["game_id", "squad", "date", "opposition_club"]].copy()
        keyed_games["date"] = _safe_date(keyed_games["date"])
        keyed_games["opposition_club"] = keyed_games["opposition_club"].astype(str).str.strip()

        scored = scorers.merge(
            keyed_games,
            on=["squad", "date", "opposition_club"],
            how="left",
        )
        scored = scored[scored["game_id"].notna()]
        if scored.empty:
            return _order_game_columns(games_with_scorers)

        grouped = scored.groupby(["game_id", "target_column", "player"], as_index=False).agg(count=("count", "sum"))
        if grouped.empty:
            return _order_game_columns(games_with_scorers)

        per_game: dict[str, dict[str, dict[str, int]]] = {}
        for row in grouped.itertuples(index=False):
            game_bucket = per_game.setdefault(str(row.game_id), {})
            category_bucket = game_bucket.setdefault(str(row.target_column), {})
            category_bucket[str(row.player)] = int(row.count)

        payload_rows: list[dict[str, Any]] = []
        for game_id, category_payload in per_game.items():
            payload: dict[str, Any] = {"game_id": game_id}
            for col in scorer_columns:
                category_values = category_payload.get(col)
                payload[col] = json.dumps(category_values, ensure_ascii=True, sort_keys=True) if category_values else None
            payload_rows.append(payload)

        scorer_payload_df = pd.DataFrame(payload_rows)
        if scorer_payload_df.empty:
            return _order_game_columns(games_with_scorers)

        games_with_scorers = games_with_scorers.merge(scorer_payload_df, on="game_id", how="left", suffixes=("", "_sheet"))
        for col in scorer_columns:
            sheet_col = f"{col}_sheet"
            if sheet_col in games_with_scorers.columns:
                # Prefer explicit scorer rows from the 25/26 sheet when present,
                # but preserve existing Pitchero-derived scorers otherwise.
                games_with_scorers[col] = games_with_scorers[sheet_col].combine_first(games_with_scorers[col])
                games_with_scorers = games_with_scorers.drop(columns=[sheet_col])
            elif col not in games_with_scorers.columns:
                games_with_scorers[col] = None
        
        # Restore any preserved audit/intermediate columns at end
        result = _order_game_columns(games_with_scorers)
        for col, values in preserved_cols.items():
            if col not in result.columns:
                result[col] = values
        return result

    def _extract_lineouts(self, extractor: DataExtractor) -> pd.DataFrame:
        return extractor.extract_lineouts_data()

    def _build_games(self, games_raw: pd.DataFrame, appearances_raw: pd.DataFrame | None = None, int_games_resolved: pd.DataFrame | None = None) -> pd.DataFrame:
        df = games_raw.copy()
        # Reset per-build alias map used to remap appearances from duplicate raw game_ids
        # to the canonical game_id retained after deduplication.
        self._game_id_alias_map: dict[str, str] = {}
        if "_source" not in df.columns:
            df["_source"] = "unknown"
        if "pitchero_match_url" not in df.columns:
            df["pitchero_match_url"] = None
        if "motm" not in df.columns:
            df["motm"] = None
        scorer_columns = ["tries_scorers", "conversions_scorers", "penalties_scorers", "drop_goals_scorers"]
        for col in scorer_columns:
            if col not in df.columns:
                df[col] = None
        df["date"] = _safe_date(df["date"])
        pitchero_primary_source_seasons = PITCHERO_PRIMARY_SOURCE_SEASONS
        # Apply opposition canonicalization to all rows so Google Sheets entries
        # (e.g. "Heathfield II") are normalised the same way as Pitchero entries.
        df["opposition"] = df["opposition"].map(_canonical_pitchero_opposition_name)
        if "opposition_club" not in df.columns:
            df["opposition_club"] = df["opposition"].map(_opposition_club_name)
        else:
            df["opposition_club"] = df["opposition_club"].fillna(df["opposition"])
            df["opposition_club"] = df["opposition_club"].map(_canonical_pitchero_opposition_name).map(_opposition_club_name)

        if "opposition_squad" not in df.columns:
            df["opposition_squad"] = df["opposition"].map(lambda value: _team_number_to_label(_split_opposition_club_team(value)[1]))
        else:
            df["opposition_squad"] = df["opposition_squad"].astype("string")
            inferred_opposition_squad = df["opposition"].map(lambda value: _team_number_to_label(_split_opposition_club_team(value)[1]))
            df["opposition_squad"] = df["opposition_squad"].fillna(inferred_opposition_squad)

        df["opposition_club"] = df["opposition_club"].astype(str).str.strip()
        df.loc[df["opposition_club"].str.lower().eq("nan"), "opposition_club"] = ""
        df["opposition_squad"] = df["opposition_squad"].astype(str).str.strip()
        df.loc[df["opposition_squad"].isin(["", "nan", "None", "<NA>"]), "opposition_squad"] = pd.NA
        df["pf"] = pd.to_numeric(df["pf"], errors="coerce").astype("Int64")
        df["pa"] = pd.to_numeric(df["pa"], errors="coerce").astype("Int64")
        df["game_id"] = df["game_id"].astype(str)

        # Normalize game_id to date+squad+club opposition for all rows so
        # Google/Pitchero team-suffix variants (e.g. "Haywards Heath" vs
        # "Haywards Heath II") share the same canonical match key.
        _opposition_alias_map: dict[str, str] = {}
        if not df.empty:
            _old_ids = df["game_id"].astype(str)
            _new_ids = df.apply(
                lambda row: _canonical_game_id(row.get("date"), row.get("squad"), row.get("opposition_club") or row.get("opposition")),
                axis=1,
            )
            _opposition_alias_map = {
                str(old): str(new)
                for old, new in zip(_old_ids, _new_ids)
                if old != new
            }
            df["game_id"] = _new_ids

        # Merge metadata from int_games_resolved (intermediate game candidates resolution layer)
        # to enrich each row with information about what the intermediate layer chose as the
        # winning source for this match_group_key.
        if int_games_resolved is not None and not int_games_resolved.empty:
            # Compute match_group_key for each row to join against resolved.
            df["_match_group_key_local"] = df.apply(
                lambda row: _canonical_game_id(
                    row.get("date"),
                    row.get("squad"),
                    row.get("opposition_club") or row.get("opposition"),
                ),
                axis=1,
            )
            resolved_meta = int_games_resolved[
                ["match_group_key", "source_system", "winning_candidate_id", "conflict_count"]
            ].rename(columns={
                "match_group_key": "_match_group_key_local",
                "source_system": "_resolved_source",
                "winning_candidate_id": "_resolved_winning_candidate_id",
                "conflict_count": "_resolved_conflict_count",
            })
            df = df.merge(resolved_meta, on="_match_group_key_local", how="left")
            df = df.drop(columns=["_match_group_key_local"])
        else:
            df["_resolved_source"] = None
            df["_resolved_winning_candidate_id"] = None
            df["_resolved_conflict_count"] = 0

        if appearances_raw is not None and not appearances_raw.empty and "game_id" in appearances_raw.columns:
            appearance_counts: dict[str, int] = appearances_raw["game_id"].astype(str).value_counts().to_dict()
            # Carry appearance counts forward for any game_ids that were just remapped.
            if _opposition_alias_map:
                for _old_id, _new_id in _opposition_alias_map.items():
                    if _old_id in appearance_counts:
                        appearance_counts[_new_id] = appearance_counts.get(_new_id, 0) + appearance_counts[_old_id]
            df["appearance_count"] = df["game_id"].map(appearance_counts).fillna(0).astype(int)
        else:
            df["appearance_count"] = 0

        scorer_name_lookup: dict[str, dict[tuple[str, str], str]] = {}
        if appearances_raw is not None and not appearances_raw.empty and {"game_id", "player"}.issubset(set(appearances_raw.columns)):
            lookup_apps = appearances_raw[["game_id", "player"]].dropna().copy()
            lookup_apps["game_id"] = lookup_apps["game_id"].astype(str).map(
                lambda game_id: self._game_id_alias_map.get(game_id, game_id)
            )
            lookup_apps["player"] = lookup_apps["player"].map(_canonical_player_name)
            lookup_apps["player_join"] = lookup_apps["player"].map(clean_name)

            for row in lookup_apps.drop_duplicates(subset=["game_id", "player"]).itertuples(index=False):
                game_lookup = scorer_name_lookup.setdefault(str(row.game_id), {})
                game_lookup[(str(row.player).strip(), str(row.player_join).strip())] = str(row.player).strip()
                game_lookup[(str(row.player_join).strip(), str(row.player_join).strip())] = str(row.player).strip()

        df["has_score"] = (df["pf"].notna() & df["pa"].notna()).astype(int)
        df["has_pitchero_url"] = df["pitchero_match_url"].notna().astype(int)
        df["has_pitchero_scorers"] = df[scorer_columns].fillna("{}").astype(str).apply(
            lambda row: any(value.strip() not in {"", "{}", "null", "None"} for value in row),
            axis=1,
        ).astype(int)
        df["has_result"] = df["result"].notna().astype(int)
        df["_source_rank"] = df["_source"].astype(str).map(SOURCE_PRECEDENCE).fillna(len(SOURCE_PRECEDENCE)).astype(int)
        df["_source_priority"] = (len(SOURCE_PRECEDENCE) - df["_source_rank"]).astype(int)

        # Dedup by (squad, date, normalised opposition). This collapses Google/Pitchero naming
        # variants for the same opponent (e.g., "Croydon" vs "Croydon RFC") but preserves true
        # same-day double-headers against different opponents.
        # 1. Score each row by data quality (has_score, has_url, has_scorers, appearances)
        # 2. For each (squad, date, opposition_key), keep the highest-scoring row
        # 3. If tie, prefer longer opposition name (more likely canonical)
        df = df.dropna(subset=["squad", "date"])
        df = df[df["opposition_club"].astype(str).str.strip().ne("")]

        # Exclude Pitchero-source rows with null scores (walkovers, postponements, scrape
        # failures). Google-source rows with null scores are future fixtures — preserve them.
        df = df[~((df["_source"] == "pitchero") & df["pf"].isna() & df["pa"].isna())]

        # Quality score weights for game-row deduplication.
        # Source priority dominates (×10,000) so the highest-priority source always wins
        # unless the same source appears in multiple rows (rare). Appearance linkage is
        # the next-strongest signal (×100) so we never orphan player appearances by
        # selecting a metadata-rich alias row with a different game_id. The remaining
        # weights (url, scorers, score) are minor tiebreakers within the same source.
        _W_SOURCE   = 10_000  # source_priority (inverted rank: google=3, pitchero=2, rfu=1)
        _W_APPS     = 100     # number of linked appearance rows
        _W_URL      = 4       # has a Pitchero match page URL
        _W_SCORERS  = 3       # has at least one scorer payload column populated
        _W_SCORE    = 2       # has both pf and pa recorded
        df["_quality_score"] = (
            df["_source_priority"].astype(int) * _W_SOURCE
            + df["appearance_count"].astype(int) * _W_APPS
            + df["has_pitchero_url"].astype(int) * _W_URL
            + df["has_pitchero_scorers"].astype(int) * _W_SCORERS
            + df["has_score"].astype(int) * _W_SCORE
        )
        
        # Sort by (squad, date, match_key, quality_score DESC, opposition_length DESC, game_id)
        # Prefer score-based identity for duplicates on the same day; fall back to opposition key
        # when scores are unavailable. This keeps true double-headers while merging alias rows.
        df["_score_match_key"] = df.apply(
            lambda row: (
                f"{min(int(row['pf']), int(row['pa']))}:{max(int(row['pf']), int(row['pa']))}"
                if pd.notna(row.get("pf")) and pd.notna(row.get("pa"))
                else ""
            ),
            axis=1,
        )
        df["_opp_dedupe_key"] = df["opposition_club"].map(lambda value: normalize_lookup_key(str(value)))
        df["_match_dedupe_key"] = df.apply(
            lambda row: row["_score_match_key"] if row["_score_match_key"] else row["_opp_dedupe_key"],
            axis=1,
        )
        df["_opposition_length"] = df["opposition_club"].str.len()
        sorted_df = df.sort_values(
                [
                    "squad",
                    "date",
                    "_match_dedupe_key",
                    "_quality_score",
                    "_opposition_length",
                    "game_id",
                ],
                ascending=[True, True, True, False, False, True],
            )

        # Build alias->canonical game_id mapping per dedupe cluster so appearance rows
        # tied to alias IDs can be preserved by remapping before the games join.
        canonical_by_match = (
            sorted_df.drop_duplicates(subset=["squad", "date", "_match_dedupe_key"], keep="first")
            [["squad", "date", "_match_dedupe_key", "game_id"]]
            .rename(columns={"game_id": "canonical_game_id"})
        )
        alias_map_df = sorted_df[["game_id", "squad", "date", "_match_dedupe_key"]].merge(
            canonical_by_match,
            on=["squad", "date", "_match_dedupe_key"],
            how="left",
        )
        alias_map_df = alias_map_df[
            alias_map_df["canonical_game_id"].notna() & (alias_map_df["game_id"] != alias_map_df["canonical_game_id"])
        ]
        if not alias_map_df.empty:
            self._game_id_alias_map = {
                str(row.game_id): str(row.canonical_game_id)
                for row in alias_map_df.itertuples(index=False)
            }
        # Fold in opposition-canonicalization aliases. Dedup aliases take priority
        # (they may redirect to a different canonical ID entirely).
        if _opposition_alias_map:
            merged_aliases = dict(_opposition_alias_map)
            merged_aliases.update(self._game_id_alias_map)
            self._game_id_alias_map = merged_aliases

        df = sorted_df.drop_duplicates(subset=["squad", "date", "_match_dedupe_key"], keep="first")

        # If a single canonical game_id survives under multiple match keys (typically due
        # to source score disagreements), always keep the highest-quality/source-priority row.
        # This prevents retaining a Pitchero row that can later be pruned, orphaning the game.
        df = (
            df.sort_values(
                ["game_id", "_quality_score", "_source_priority", "_opposition_length"],
                ascending=[True, False, False, False],
            )
            .drop_duplicates(subset=["game_id"], keep="first")
            .drop_duplicates(subset=["squad", "date", "opposition_club"])
            .drop(columns=["_quality_score", "_source_rank", "_source_priority", "_opposition_length", "_opp_dedupe_key", "_score_match_key", "_match_dedupe_key"])
        )
        
        # Preserve resolved metadata columns through to final output
        for col in ["_resolved_source", "_resolved_winning_candidate_id", "_resolved_conflict_count"]:
            if col not in df.columns:
                df[col] = None

        # Rule: drop surviving Pitchero rows for any (squad, date) pair already represented
        # by a Google canonical game. This handles score discrepancies between sources
        # (e.g., Hove 7-47 from Google vs 7-57 from Pitchero) that prevent score-based merging.
        _google_squads_dates = set(
            df.loc[df["_source"] == "google", ["squad", "date"]].itertuples(index=False, name=None)
        )
        _pitchero_overlap = (df["_source"] == "pitchero") & df.apply(
            lambda row: (str(row["squad"]), row["date"]) in _google_squads_dates, axis=1
        )
        if _pitchero_overlap.any():
            print(f"Removing {_pitchero_overlap.sum()} Pitchero-only rows overlapping with Google games.")
            df = df[~_pitchero_overlap]

        # Google Sheets is authoritative for modern seasons it covers. Historic
        # seasons (Pitchero-era) can contain one-off manual Google additions, but
        # Pitchero must remain the primary source for unmatched fixtures.
        _google_seasons = set(
            df.loc[df["_source"] == "google", "season"].dropna().astype(str).str.strip().tolist()
        )
        _google_modern_seasons = {
            season for season in _google_seasons if season not in pitchero_primary_source_seasons
        }
        if _google_modern_seasons:
            _pitchero_google_season_rows = (
                (df["_source"] == "pitchero")
                & df["season"].astype(str).str.strip().isin(_google_modern_seasons)
            )
            if _pitchero_google_season_rows.any():
                print(
                    "Removing "
                    f"{_pitchero_google_season_rows.sum()} Pitchero rows in Google-covered seasons."
                )
                df = df[~_pitchero_google_season_rows]

        # Backfill missing URLs/scorers from Pitchero rows on the same squad/date.
        pitchero_lookup = games_raw.copy()
        if "pitchero_match_url" not in pitchero_lookup.columns:
            pitchero_lookup["pitchero_match_url"] = None
        for col in scorer_columns:
            if col not in pitchero_lookup.columns:
                pitchero_lookup[col] = None
        pitchero_lookup["date"] = _safe_date(pitchero_lookup["date"])
        pitchero_lookup = pitchero_lookup[pitchero_lookup["pitchero_match_url"].notna()].copy()
        if not pitchero_lookup.empty:
            pitchero_lookup["pf"] = pd.to_numeric(pitchero_lookup["pf"], errors="coerce")
            pitchero_lookup["pa"] = pd.to_numeric(pitchero_lookup["pa"], errors="coerce")
            _pitchero_opp_parts = pitchero_lookup["opposition"].map(_split_opposition_club_team)
            pitchero_lookup["opp_club_key"] = _pitchero_opp_parts.map(lambda parts: normalize_lookup_key(parts[0]))
            pitchero_lookup["opp_team_number"] = _pitchero_opp_parts.map(lambda parts: parts[1])

            def _score_match_quality(row: pd.Series, cand: pd.Series) -> float:
                row_club_value = row.get("opposition_club")
                row_club = "" if pd.isna(row_club_value) else str(row_club_value).strip()
                row_team_value = row.get("opposition_squad")
                row_team_label = "" if pd.isna(row_team_value) else str(row_team_value).strip().lower()
                row_team = None
                if row_team_label.startswith("1"):
                    row_team = 1
                elif row_team_label.startswith("2"):
                    row_team = 2
                elif row_team_label.startswith("3"):
                    row_team = 3
                row_key = normalize_lookup_key(row_club)
                cand_key = str(cand.get("opp_club_key") or "")
                quality = 0.0
                if row_key and cand_key:
                    if row_key == cand_key:
                        quality += 1.0
                    elif row_key in cand_key or cand_key in row_key:
                        quality += 0.6

                cand_team = cand.get("opp_team_number")
                if pd.notna(cand_team):
                    cand_team = int(cand_team)
                else:
                    cand_team = None
                if row_team is not None and cand_team is not None:
                    if row_team == cand_team:
                        quality += 0.35
                    else:
                        quality -= 0.25
                elif row_team is None and cand_team is not None:
                    # Google records often omit team suffixes (II/III).
                    quality += 0.2

                row_sf = row.get("pf") if pd.notna(row.get("pf")) else row.get("score_for")
                row_sa = row.get("pa") if pd.notna(row.get("pa")) else row.get("score_against")
                cand_pf = cand.get("pf")
                cand_pa = cand.get("pa")
                if pd.notna(row_sf) and pd.notna(row_sa) and pd.notna(cand_pf) and pd.notna(cand_pa):
                    if int(row_sf) == int(cand_pf) and int(row_sa) == int(cand_pa):
                        quality += 1.0
                return quality

            for idx, row in df.iterrows():
                needs_url = _is_empty_jsonish(row.get("pitchero_match_url"))
                needs_scorers = all(_is_empty_jsonish(row.get(col)) for col in scorer_columns)
                if not needs_url and not needs_scorers:
                    continue

                candidates = pitchero_lookup[
                    (pitchero_lookup["squad"].astype(str) == str(row.get("squad")))
                    & (pitchero_lookup["date"] == row.get("date"))
                ]
                if candidates.empty:
                    continue

                best_idx = None
                best_quality = -1.0
                for cand_idx, cand in candidates.iterrows():
                    quality = _score_match_quality(row, cand)
                    if quality > best_quality:
                        best_quality = quality
                        best_idx = cand_idx

                if best_idx is None or best_quality < 1.0:
                    continue

                best = candidates.loc[best_idx]
                if needs_url:
                    df.at[idx, "pitchero_match_url"] = best.get("pitchero_match_url")
                for col in scorer_columns:
                    if _is_empty_jsonish(df.at[idx, col]):
                        df.at[idx, col] = best.get(col)
                if _is_empty_jsonish(df.at[idx, "motm"]):
                    df.at[idx, "motm"] = best.get("motm")

        if scorer_name_lookup:
            for idx, row in df.iterrows():
                player_lookup = scorer_name_lookup.get(str(row.get("game_id")))
                if not player_lookup:
                    continue
                for col in scorer_columns:
                    df.at[idx, col] = _normalise_scorer_payload_names(row.get(col), player_lookup)

        # Replace generic league competition labels with the season/squad-specific
        # league name when one is available in the same group.
        competition_text = df["competition"].fillna("").astype(str).str.strip()
        game_type_text = df["game_type"].fillna("").astype(str).str.strip()
        generic_league_mask = game_type_text.eq("League") & competition_text.eq("League")
        if generic_league_mask.any():
            specific_comp = df.loc[
                game_type_text.eq("League")
                & competition_text.ne("")
                & competition_text.ne("League"),
                ["squad", "season", "competition"],
            ].copy()
            if not specific_comp.empty:
                preferred_by_group = (
                    specific_comp
                    .groupby(["squad", "season", "competition"], dropna=False)
                    .size()
                    .reset_index(name="rows")
                    .sort_values(["squad", "season", "rows", "competition"], ascending=[True, True, False, True])
                    .drop_duplicates(subset=["squad", "season"], keep="first")
                )
                preferred_lookup = {
                    (str(row.squad), str(row.season)): str(row.competition)
                    for row in preferred_by_group.itertuples(index=False)
                }
                mapped_competitions = df.loc[generic_league_mask, ["squad", "season"]].apply(
                    lambda row: preferred_lookup.get((str(row["squad"]), str(row["season"]))),
                    axis=1,
                )
                fill_indexes = mapped_competitions[mapped_competitions.notna()].index
                if len(fill_indexes) > 0:
                    df.loc[fill_indexes, "competition"] = mapped_competitions.loc[fill_indexes].values

        return df[
            [
                "game_id",
                "squad",
                "date",
                "season",
                "competition",
                "game_type",
                "opposition",
                "opposition_club",
                "opposition_squad",
                "home_away",
                "pf",
                "pa",
                "result",
                "captain",
                "motm",
                "vc1",
                "vc2",
                "tries_scorers",
                "conversions_scorers",
                "penalties_scorers",
                "drop_goals_scorers",
                "pitchero_match_url",
            ]
            + [c for c in ["_resolved_source", "_resolved_winning_candidate_id", "_resolved_conflict_count"] if c in df.columns]
        ].rename(
            columns={
                "pf": "score_for",
                "pa": "score_against",
                "vc1": "vice_captain_1",
                "vc2": "vice_captain_2",
            }
        )

    def _load_rfu_historic_results_csvs(self) -> pd.DataFrame:
        """Load pre-2016 RFU results from committed CSV files into games_rfu-compatible rows.

        The CSV files were generated by rfu_team_data.py and have columns:
        match_id, season, date, date_raw, competition, home_team, away_team,
        home_score, away_score

        Returns a DataFrame with the same schema as games_rfu so it can be
        concatenated before _build_canonical_games_from_rfu() processes it.
        """
        squad_csv_map = {
            "1st": self.project_root / "data" / "east_grinstead_1st_rfu_results.csv",
            "2nd": self.project_root / "data" / "east_grinstead_2nd_rfu_results.csv",
            "3rd": self.project_root / "data" / "east_grinstead_3rd_rfu_results.csv",
        }

        def _season_dash_to_slash(season: str) -> str:
            """Convert 2003-2004 → 2003/04."""
            import re as _re
            m = _re.match(r"^(\d{4})-(\d{4})$", str(season).strip())
            if m:
                return f"{m.group(1)}/{m.group(2)[2:]}"
            return str(season)

        dfs: list[pd.DataFrame] = []
        for squad_label, csv_path in squad_csv_map.items():
            if not csv_path.exists():
                continue
            try:
                df = pd.read_csv(csv_path, dtype=str)
            except Exception:
                continue
            if df.empty:
                continue
            df = df.rename(columns={"competition": "league"})
            df["tracked_squad"] = squad_label
            df["season"] = df["season"].map(_season_dash_to_slash)
            for col in ["home_walkover", "away_walkover", "lineup_available_home", "lineup_available_away"]:
                df[col] = None
            dfs.append(df)

        if not dfs:
            return pd.DataFrame()
        combined = pd.concat(dfs, ignore_index=True)
        # Drop CSV-only columns not present in games_rfu schema
        combined = combined.drop(columns=["date_raw"], errors="ignore")
        # Remove rows already covered by the live consolidated match data (2016/17+)
        season_starts = combined["season"].str.extract(r"^(\d{4})")[0].astype("Int64")
        combined = combined[season_starts < 2016].copy()
        return combined

    def _build_canonical_games_from_rfu(self, games_rfu: pd.DataFrame) -> pd.DataFrame:
        columns = [
            "game_id",
            "date",
            "season",
            "squad",
            "competition",
            "game_type",
            "opposition",
            "home_away",
            "pf",
            "pa",
            "result",
            "captain",
            "motm",
            "vc1",
            "vc2",
            "tries_scorers",
            "conversions_scorers",
            "penalties_scorers",
            "drop_goals_scorers",
            "pitchero_match_url",
            "_source",
        ]

        if games_rfu.empty:
            return pd.DataFrame(columns=columns)

        def _is_egrfc_team_name(value: Any) -> bool:
            return is_egrfc_team_name(value)

        def _squad_from_team_name(value: Any) -> str | None:
            normalized = normalize_team_name(value)
            if not _is_egrfc_team_name(normalized):
                return None
            if re.search(r"\biii\b|\b3rd\b|\b3\b", normalized):
                return "3rd"
            if re.search(r"\bii\b|\b2nd\b|\b2\b", normalized):
                return "2nd"
            return "1st"

        def _squad_from_tracked(value: Any) -> str | None:
            text = str(value or "").strip().lower()
            if text.startswith("1"):
                return "1st"
            if text.startswith("2"):
                return "2nd"
            if text.startswith("3"):
                return "3rd"
            return None

        def _infer_game_type(competition: Any) -> str:
            text = str(competition or "").strip().lower()
            if not text:
                return "League"
            if any(token in text for token in ("cup", "vase", "shield", "trophy", "plate")):
                return "Cup"
            if "friendly" in text:
                return "Friendly"
            return "League"

        rows: list[dict[str, Any]] = []
        for row in games_rfu.itertuples(index=False):
            home_team = str(getattr(row, "home_team", "") or "").strip()
            away_team = str(getattr(row, "away_team", "") or "").strip()
            if not home_team or not away_team:
                continue

            home_is_egrfc = _is_egrfc_team_name(home_team)
            away_is_egrfc = _is_egrfc_team_name(away_team)
            if not home_is_egrfc and not away_is_egrfc:
                continue

            home_away = "H" if home_is_egrfc else "A"
            opposition = away_team if home_away == "H" else home_team
            squad = (
                _squad_from_team_name(home_team if home_is_egrfc else away_team)
                or _squad_from_tracked(getattr(row, "tracked_squad", None))
                or "1st"
            )

            home_score = pd.to_numeric(getattr(row, "home_score", None), errors="coerce")
            away_score = pd.to_numeric(getattr(row, "away_score", None), errors="coerce")
            pf = int(home_score) if home_away == "H" and pd.notna(home_score) else int(away_score) if home_away == "A" and pd.notna(away_score) else pd.NA
            pa = int(away_score) if home_away == "H" and pd.notna(away_score) else int(home_score) if home_away == "A" and pd.notna(home_score) else pd.NA

            if pd.notna(pf) and pd.notna(pa):
                result = "W" if int(pf) > int(pa) else "L" if int(pf) < int(pa) else "D"
            else:
                result = None

            match_date = pd.to_datetime(getattr(row, "date", None), errors="coerce")
            if pd.isna(match_date):
                continue
            match_date = match_date.date()

            canonical_opposition = _canonical_pitchero_opposition_name(opposition)
            opposition_club, opposition_team_num = _split_opposition_club_team(canonical_opposition)
            game_id = _canonical_game_id(match_date, squad, canonical_opposition)
            competition = str(getattr(row, "league", "") or "").strip() or "League"

            rows.append(
                {
                    "game_id": game_id,
                    "date": match_date,
                    "season": str(getattr(row, "season", "") or "").strip(),
                    "squad": squad,
                    "competition": competition,
                    "game_type": _infer_game_type(competition),
                    "opposition": canonical_opposition,
                    "opposition_club": opposition_club,
                    "opposition_squad": _team_number_to_label(opposition_team_num),
                    "home_away": home_away,
                    "pf": pf,
                    "pa": pa,
                    "result": result,
                    "captain": None,
                    "motm": None,
                    "vc1": None,
                    "vc2": None,
                    "tries_scorers": None,
                    "conversions_scorers": None,
                    "penalties_scorers": None,
                    "drop_goals_scorers": None,
                    "pitchero_match_url": None,
                    "_source": "rfu",
                }
            )

        if not rows:
            return pd.DataFrame(columns=columns)

        df = pd.DataFrame(rows)
        df = df.sort_values(["date", "squad", "opposition"]).drop_duplicates(subset=["game_id"], keep="last")
        return df.reindex(columns=columns)

    def _build_canonical_appearances_from_rfu(self, appearances_rfu: pd.DataFrame) -> pd.DataFrame:
        """Convert RFU appearances rows to canonical appearance schema.

        These rows feed source staging and then canonical player_appearances merge.
        """
        columns = [
            "game_id",
            "squad",
            "date",
            "season",
            "game_type",
            "player",
            "shirt_number",
            "position",
            "unit",
            "is_captain",
            "is_vc",
            "is_starter",
            "_source",
        ]

        if appearances_rfu.empty:
            return pd.DataFrame(columns=columns)

        def _squad_from_tracked(value: Any) -> str:
            text = str(value or "").strip().lower()
            if text.startswith("1"):
                return "1st"
            if text.startswith("2"):
                return "2nd"
            if text.startswith("3"):
                return "3rd"
            return "1st"

        rows: list[dict[str, Any]] = []
        for row in appearances_rfu.itertuples(index=False):
            player = str(getattr(row, "player", "") or "").strip()
            if not player:
                continue
            team = str(getattr(row, "team", "") or "").strip()
            if not is_egrfc_team_name(team):
                continue
            squad = _squad_from_tracked(getattr(row, "tracked_squad", None))
            match_date = pd.to_datetime(getattr(row, "date", None), errors="coerce")
            if pd.isna(match_date):
                continue
            match_date = match_date.date()

            opposition = str(getattr(row, "opposition", "") or "").strip()
            canonical_opposition = _canonical_pitchero_opposition_name(opposition)
            game_id = _canonical_game_id(match_date, squad, canonical_opposition)

            rows.append(
                {
                    "game_id": game_id,
                    "squad": squad,
                    "date": match_date,
                    "season": str(getattr(row, "season", "") or "").strip(),
                    "game_type": "League",
                    "player": player,
                    "shirt_number": pd.to_numeric(getattr(row, "shirt_number", None), errors="coerce"),
                    "position": getattr(row, "position", None),
                    "unit": getattr(row, "unit", None),
                    "is_captain": False,
                    "is_vc": False,
                    "is_starter": bool(getattr(row, "is_starter", False)),
                    "_source": "rfu",
                }
            )

        if not rows:
            return pd.DataFrame(columns=columns)

        df = pd.DataFrame(rows)
        # Keep one row per player/game after canonical game_id mapping.
        df = df.drop_duplicates(subset=["game_id", "player"], keep="first")
        return df.reindex(columns=columns)

    def _build_player_appearances(self, appearances_raw: pd.DataFrame, games: pd.DataFrame) -> pd.DataFrame:
        if appearances_raw.empty:
            return pd.DataFrame(
                columns=[
                    "squad",
                    "date",
                    "player",
                    "shirt_number",
                    "position",
                    "unit",
                    "is_captain",
                    "is_vice_captain",
                    "game_id",
                    "season",
                    "game_type",
                    "is_starter",
                    "is_backfill",
                    "club_appearance_number",
                    "first_xv_appearance_number",
                ]
            )

        df = appearances_raw.copy()
        if "_source" not in df.columns:
            df["_source"] = "unknown"
        df["_row_order"] = range(len(df))
        df["_source_rank"] = df["_source"].astype(str).map(SOURCE_PRECEDENCE).fillna(len(SOURCE_PRECEDENCE)).astype(int)

        # Remap appearances from alias game_ids to canonical retained game_ids.
        alias_map = getattr(self, "_game_id_alias_map", {})
        if alias_map:
            df["game_id"] = df["game_id"].astype(str).map(lambda gid: alias_map.get(gid, gid))

        # Team sheets follow explicit source precedence per canonical game:
        # Google Sheets -> Pitchero -> RFU. Once a higher-priority source exists
        # for a game, discard lower-priority lineups for that same game.
        if df["game_id"].notna().any():
            game_source_rank = df.groupby("game_id")["_source_rank"].transform("min")
            df = df[df["game_id"].isna() | df["_source_rank"].eq(game_source_rank)]

        df = df.merge(games[["game_id", "squad", "date", "season", "game_type"]], on="game_id", how="left")
        df = df[df["player"].notna()]
        df["player"] = df["player"].map(_canonical_player_name)

        # Guarded alias cleanup: only remap alias -> canonical when the canonical
        # name is already present for the same game_id.
        if IN_GAME_PLAYER_ALIAS_CANONICAL:
            game_ids_text = df["game_id"].astype(str)
            for alias_name, canonical_name in IN_GAME_PLAYER_ALIAS_CANONICAL.items():
                canonical_game_ids = set(game_ids_text[df["player"] == canonical_name])
                if not canonical_game_ids:
                    continue
                alias_mask = (df["player"] == alias_name) & (game_ids_text.isin(canonical_game_ids))
                if alias_mask.any():
                    df.loc[alias_mask, "player"] = canonical_name

        df["shirt_number"] = pd.to_numeric(df["shirt_number"], errors="coerce").astype("Int64")
        df["is_captain"] = df["is_captain"].fillna(False).astype(bool)
        df["is_vc"] = df["is_vc"].fillna(False).astype(bool)
        df["is_starter"] = df["is_starter"].fillna(False).astype(bool)

        # RFU fallback lineups can contain conflicting names for the same shirt.
        # After source precedence is applied, retain a single canonical row per
        # game/number, preferring non-placeholder names and stable earlier rows.
        slot_mask = df["game_id"].notna() & df["shirt_number"].notna()
        if slot_mask.any():
            placeholder_names = {"name withheld", "unknown", "unnamed player"}
            df["_player_is_placeholder"] = (
                df["player"].astype(str).str.strip().str.lower().isin(placeholder_names)
            )
            slot_rows = (
                df.loc[slot_mask]
                .sort_values(
                    ["game_id", "shirt_number", "_player_is_placeholder", "_source_rank", "_row_order"],
                    kind="stable",
                )
                .drop_duplicates(subset=["game_id", "shirt_number"], keep="first")
            )
            df = pd.concat([slot_rows, df.loc[~slot_mask]], ignore_index=True)

        df["is_backfill"] = False
        df["club_appearance_number"] = pd.Series(pd.NA, index=df.index, dtype="Int64")
        df["first_xv_appearance_number"] = pd.Series(pd.NA, index=df.index, dtype="Int64")
        df = (
            df.dropna(subset=["squad", "date", "player"])
            .sort_values(["squad", "date", "player", "_source_rank", "_row_order"], kind="stable")
            .drop_duplicates(subset=["squad", "date", "player"], keep="first")
        )
        return df[
            [
                "squad",
                "date",
                "player",
                "shirt_number",
                "position",
                "unit",
                "is_captain",
                "is_vc",
                "game_id",
                "season",
                "game_type",
                "is_starter",
                "is_backfill",
                "club_appearance_number",
                "first_xv_appearance_number",
            ]
        ].rename(columns={"is_vc": "is_vice_captain"})

    def _annotate_appearance_numbers(self, appearances: pd.DataFrame) -> pd.DataFrame:
        """Add cumulative counters including estimated historic opening balances."""
        if appearances.empty:
            df = appearances.copy()
            df["club_appearance_number"] = pd.Series(dtype="Int64")
            df["first_xv_appearance_number"] = pd.Series(dtype="Int64")
            return df

        df = appearances.copy()

        sort_cols = ["player", "date", "is_backfill", "game_id", "squad", "shirt_number"]
        sorted_df = df.sort_values(sort_cols, kind="stable")

        estimates = load_appearance_estimates().set_index("player")
        club_counts = sorted_df.groupby("player").cumcount() + 1
        club_counts += sorted_df["player"].map(estimates["total"]).fillna(0).astype(int)
        df["club_appearance_number"] = pd.Series(index=sorted_df.index, data=club_counts).reindex(df.index).astype("Int64")

        df["first_xv_appearance_number"] = pd.Series(pd.NA, index=df.index, dtype="Int64")
        first_xv = sorted_df[sorted_df["squad"] == "1st"]
        if not first_xv.empty:
            first_xv_counts = first_xv.groupby("player").cumcount() + 1
            first_xv_counts += first_xv["player"].map(estimates["first_xv"]).fillna(0).astype(int)
            df.loc[first_xv.index, "first_xv_appearance_number"] = first_xv_counts.astype("Int64")

        return df

    def _apply_backfill_to_appearances(
        self,
        appearances: pd.DataFrame,
        backfill: pd.DataFrame,
        reconciliation: pd.DataFrame | None = None,
    ) -> pd.DataFrame:
        """Inject synthetic appearance rows for historic seasons where Pitchero recorded
        more games than were scraped.  Each synthetic row has is_backfill=True and no
        game_id/position/unit so it cannot distort per-game analysis, but it makes
        COUNT(*) on player_appearances return the correct authoritative total for every
        player and season without any downstream reconciliation CTE.
        """
        adjusted = appearances.copy()

        # Reconciliation is intentionally non-destructive: when Pitchero A counts are
        # lower than scraped lineups (negative delta), preserve scraped rows because
        # lineup-derived appearances are considered authoritative for match participation.

        if backfill.empty:
            return adjusted

        existing_cols = list(adjusted.columns)
        synthetic_rows = []
        used_dates_by_key: dict[tuple[str, str], set[str]] = {}
        next_offset_by_key: dict[tuple[str, str], int] = {}

        for (squad_value, player_value), group in adjusted.groupby(["squad", "player"]):
            key = (str(squad_value), str(player_value))
            used_dates_by_key[key] = set(group["date"].astype(str))
            next_offset_by_key[key] = 0

        for _, row in backfill.iterrows():
            squad = row["squad"]
            season = row["season"]
            player = row["player"]
            missing = int(row["missing_appearances"])
            if missing <= 0 or not player:
                continue
            key = (str(squad), str(player))
            used_dates = used_dates_by_key.setdefault(key, set())
            sentinel_offset = next_offset_by_key.setdefault(key, 0)
            # Use sentinel dates (1900-01-01 + index) that cannot clash with real dates.
            # The PK is (squad, date, player) so we must use unique dates per row.
            added = 0
            while added < missing:
                sentinel_date = pd.Timestamp("1900-01-01") + pd.Timedelta(days=sentinel_offset)
                sentinel_str = sentinel_date.date()
                date_key = str(sentinel_str)
                if date_key not in used_dates:
                    synthetic_rows.append({
                        "squad": squad,
                        "date": sentinel_str,
                        "player": player,
                        "shirt_number": None,
                        "position": None,
                        "unit": None,
                        "is_captain": False,
                        "is_vice_captain": False,
                        "game_id": None,
                        "season": season,
                        "game_type": None,
                        "is_starter": False,
                        "is_backfill": True,
                        "club_appearance_number": pd.NA,
                        "first_xv_appearance_number": pd.NA,
                    })
                    used_dates.add(date_key)
                    added += 1
                sentinel_offset += 1
            next_offset_by_key[key] = sentinel_offset

        if not synthetic_rows:
            return adjusted

        synthetic_df = pd.DataFrame(synthetic_rows)[existing_cols]
        return pd.concat([adjusted, synthetic_df], ignore_index=True)

    def _build_lineouts(self, lineouts_raw: pd.DataFrame, games: pd.DataFrame) -> pd.DataFrame:
        if lineouts_raw.empty:
            return pd.DataFrame(
                columns=[
                    "squad",
                    "date",
                    "seq_id",
                    "half",
                    "numbers",
                    "setup",
                    "call",
                    "call_type",
                    "dummy",
                    "area",
                    "drive",
                    "crusaders",
                    "transfer",
                    "flyby",
                    "thrower",
                    "jumper",
                    "won",
                    "notes",
                    "game_id",
                    "season",
                    "opposition",
                ]
            )

        df = lineouts_raw.copy()
        df["date"] = _safe_date(df["date"])
        if "setup" not in df.columns:
            df["setup"] = None
        if "dummy" not in df.columns:
            if "movement" in df.columns:
                df["dummy"] = df["movement"].astype(str).str.strip().str.casefold().eq("dummy")
            else:
                df["dummy"] = False
        for column in ["won", "drive", "crusaders", "transfer", "flyby"]:
            if column not in df.columns:
                df[column] = False
        game_lookup = games[["game_id", "squad", "date", "season", "opposition"]].copy()
        game_lookup["opposition"] = game_lookup["opposition"].astype(str).str.strip()
        df["opposition"] = df["opposition"].astype(str).str.strip()
        game_lookup["opposition_key"] = game_lookup["opposition"].map(_canonical_pitchero_opposition_name).map(_opposition_club_name)
        df["opposition_key"] = df["opposition"].map(_canonical_pitchero_opposition_name).map(_opposition_club_name)

        # New consolidated Lineouts sheet no longer stores season, so join on
        # squad/date/opposition and recover season from the matched game.
        if "season" not in df.columns:
            df["season"] = None

        has_season = df["season"].astype("string").str.strip().replace("", pd.NA).notna()

        with_season = df[has_season].merge(
            game_lookup,
            on=["squad", "date", "opposition_key", "season"],
            how="left",
            suffixes=("", "_game"),
        )
        without_season = df[~has_season].merge(
            game_lookup,
            on=["squad", "date", "opposition_key"],
            how="left",
            suffixes=("", "_game"),
        )
        without_season["season"] = without_season["season_game"]
        with_season = with_season.drop(columns=["opposition_key", "opposition_game"], errors="ignore")
        without_season = without_season.drop(columns=["season_game", "opposition_key", "opposition_game"], errors="ignore")
        df = pd.concat([with_season, without_season], ignore_index=True)
        if "game_id_game" in df.columns:
            df["game_id"] = df["game_id_game"].fillna(df["game_id"]) if "game_id" in df.columns else df["game_id_game"]
            df = df.drop(columns=["game_id_game"])

        df = df[df["squad"].notna() & df["date"].notna()].copy()
        df["dummy"] = df["dummy"].fillna(False).astype(bool)
        df["won"] = df["won"].fillna(False).astype(bool)
        df["drive"] = df["drive"].fillna(False).astype(bool)
        df["crusaders"] = df["crusaders"].fillna(False).astype(bool)
        df["transfer"] = df["transfer"].fillna(False).astype(bool)
        df["flyby"] = df["flyby"].fillna(False).astype(bool)
        df = df.sort_values(["squad", "date", "lineout_id"]).copy()
        df["seq_id"] = df.groupby(["squad", "date"]).cumcount() + 1
        return df[
            [
                "squad",
                "date",
                "seq_id",
                "half",
                "numbers",
                "setup",
                "call",
                "call_type",
                "dummy",
                "area",
                "drive",
                "crusaders",
                "transfer",
                "flyby",
                "hooker",
                "jumper",
                "won",
                "notes",
                "game_id",
                "season",
                "opposition",
            ]
        ].rename(columns={"hooker": "thrower"})

    def _build_set_piece(self, set_piece_raw: pd.DataFrame, games: pd.DataFrame) -> pd.DataFrame:
        if set_piece_raw.empty:
            return pd.DataFrame(
                columns=[
                    "squad",
                    "date",
                    "team",
                    "lineouts_won",
                    "lineouts_total",
                    "lineouts_success_rate",
                    "scrums_won",
                    "scrums_total",
                    "scrums_success_rate",
                    "entries_22m",
                    "points",
                    "tries",
                    "points_per_entry",
                    "tries_per_entry",
                    "game_id",
                    "season",
                    "opposition",
                ]
            )

        df_raw = set_piece_raw.copy()

        # Remap set-piece rows from alias game_ids to canonical retained game_ids.
        alias_map = getattr(self, "_game_id_alias_map", {})
        if alias_map and "game_id" in df_raw.columns:
            df_raw["game_id"] = df_raw["game_id"].astype(str).map(lambda gid: alias_map.get(gid, gid))

        merged = df_raw.merge(games[["game_id", "squad", "date", "season", "opposition"]], on="game_id", how="left")

        merged = merged[merged["squad"].notna()]

        df = merged.copy()
        df["team"] = df["team"].replace({"EG": "EGRFC", "Opp": "Opposition"})

        df["lineouts_won"] = pd.to_numeric(df["lineouts_won"], errors="coerce").fillna(0).astype(int)
        df["lineouts_total"] = pd.to_numeric(df["lineouts_total"], errors="coerce").fillna(0).astype(int)
        df["scrums_won"] = pd.to_numeric(df["scrums_won"], errors="coerce").fillna(0).astype(int)
        df["scrums_total"] = pd.to_numeric(df["scrums_total"], errors="coerce").fillna(0).astype(int)
        df["lineouts_success_rate"] = (df["lineouts_won"] / df["lineouts_total"].replace(0, pd.NA)).fillna(0.0)
        df["scrums_success_rate"] = (df["scrums_won"] / df["scrums_total"].replace(0, pd.NA)).fillna(0.0)
        # Preserve blanks as NULL so unrecorded red-zone rows can be filtered out downstream.
        # Explicit "0" values from the sheet remain numeric zero via _safe_int.
        df["entries_22m"] = pd.to_numeric(df.get("entries_22m"), errors="coerce").astype("Int64")
        df["points"] = pd.to_numeric(df.get("points"), errors="coerce").astype("Int64")
        df["tries"] = pd.to_numeric(df.get("tries"), errors="coerce").astype("Int64")
        df["points_per_entry"] = pd.to_numeric(df.get("points_per_entry"), errors="coerce")
        df["tries_per_entry"] = df["tries"] / df["entries_22m"].replace(0, pd.NA)

        return df[
            [
                "squad",
                "date",
                "team",
                "lineouts_won",
                "lineouts_total",
                "lineouts_success_rate",
                "scrums_won",
                "scrums_total",
                "scrums_success_rate",
                "entries_22m",
                "points",
                "tries",
                "points_per_entry",
                "tries_per_entry",
                "game_id",
                "season",
                "opposition",
            ]
        ].drop_duplicates(subset=["squad", "date", "team"])

    def _build_scorers_stage_from_games(self, games_stage: pd.DataFrame, source_label: str) -> pd.DataFrame:
        if games_stage.empty:
            return pd.DataFrame(columns=SCORER_STAGE_COLUMNS)

        scorer_columns = {
            "tries_scorers": ("tries", 5),
            "conversions_scorers": ("conversions", 2),
            "penalties_scorers": ("penalties", 3),
            "drop_goals_scorers": ("drop_goals", 3),
        }

        rows: list[dict[str, Any]] = []
        for game in games_stage.itertuples(index=False):
            squad = str(getattr(game, "squad", "") or "").strip()
            if not squad:
                continue

            season = str(getattr(game, "season", "") or "").strip()
            game_type = str(getattr(game, "game_type", "") or "Unknown").strip() or "Unknown"
            game_id = getattr(game, "game_id", None)
            game_date = pd.to_datetime(getattr(game, "date", None), errors="coerce")
            game_date = game_date.date() if pd.notna(game_date) else pd.NaT

            per_player: dict[str, dict[str, int]] = {}
            for column, (metric, multiplier) in scorer_columns.items():
                payload = _parse_scorer_payload(getattr(game, column, None))
                if not payload:
                    continue
                for raw_player, count in payload.items():
                    bucket = per_player.setdefault(
                        str(raw_player).strip(),
                        {
                            "tries": 0,
                            "conversions": 0,
                            "penalties": 0,
                            "drop_goals": 0,
                            "points": 0,
                        },
                    )
                    bucket[metric] += int(count)
                    bucket["points"] += int(count) * multiplier

            for player, metrics in per_player.items():
                if not player:
                    continue
                rows.append(
                    {
                        "game_id": game_id,
                        "squad": squad,
                        "date": game_date,
                        "season": season,
                        "game_type": game_type,
                        "player": player,
                        "tries": metrics["tries"],
                        "conversions": metrics["conversions"],
                        "penalties": metrics["penalties"],
                        "drop_goals": metrics["drop_goals"],
                        "points": metrics["points"],
                        "source": source_label,
                    }
                )

        if not rows:
            return pd.DataFrame(columns=SCORER_STAGE_COLUMNS)

        out = pd.DataFrame(rows)
        out = out.groupby(
            ["game_id", "squad", "date", "season", "game_type", "player", "source"],
            as_index=False,
            dropna=False,
        ).agg(
            tries=("tries", "sum"),
            conversions=("conversions", "sum"),
            penalties=("penalties", "sum"),
            drop_goals=("drop_goals", "sum"),
            points=("points", "sum"),
        )
        return out.reindex(columns=SCORER_STAGE_COLUMNS)

    def _build_scorers_stage_from_sheet(self, scorers_2526_raw: pd.DataFrame, games_stage_google: pd.DataFrame) -> pd.DataFrame:
        if scorers_2526_raw.empty:
            return pd.DataFrame(columns=SCORER_STAGE_COLUMNS)

        scorers = scorers_2526_raw.copy().rename(
            columns={
                "Squad": "squad",
                "Date": "date",
                "Opposition": "opposition",
                "Score": "score_type",
                "Scorer": "player",
                "Player": "player",
                "Count": "count",
            }
        )
        required = {"squad", "score_type", "player"}
        if not required.issubset(set(scorers.columns)):
            return pd.DataFrame(columns=SCORER_STAGE_COLUMNS)

        scorer_type_to_metric = {
            "TRY": ("tries", 5),
            "T": ("tries", 5),
            "CON": ("conversions", 2),
            "CONVERSION": ("conversions", 2),
            "PK": ("penalties", 3),
            "PEN": ("penalties", 3),
            "PENALTY": ("penalties", 3),
            "DG": ("drop_goals", 3),
            "DROP GOAL": ("drop_goals", 3),
        }

        scorers["squad"] = scorers["squad"].astype(str).str.strip()
        scorers["player"] = scorers["player"].astype(str).str.strip()
        scorers["score_type"] = scorers["score_type"].astype(str).str.strip().str.upper()
        scorers["count"] = pd.to_numeric(scorers.get("count", 1), errors="coerce").fillna(1).astype(int)
        scorers["date"] = _safe_date(scorers.get("date", pd.Series(index=scorers.index, dtype="object")))
        if "opposition" not in scorers.columns:
            scorers["opposition"] = ""
        scorers["opposition"] = scorers["opposition"].astype(str).str.strip().map(_canonical_pitchero_opposition_name)
        scorers["opposition_club"] = scorers["opposition"].map(_opposition_club_name)
        scorers = scorers[(scorers["player"] != "") & (scorers["count"] > 0)]
        scorers["metric_info"] = scorers["score_type"].map(scorer_type_to_metric)
        scorers = scorers[scorers["metric_info"].notna()].copy()
        if scorers.empty:
            return pd.DataFrame(columns=SCORER_STAGE_COLUMNS)

        games_lookup = games_stage_google.copy()
        if games_lookup.empty:
            games_lookup = pd.DataFrame(columns=["game_id", "squad", "date", "season", "game_type", "opposition", "opposition_club"])
        games_lookup["date"] = _safe_date(games_lookup.get("date", pd.Series(index=games_lookup.index, dtype="object")))
        games_lookup["squad"] = games_lookup.get("squad", "").astype(str).str.strip()
        games_lookup["opposition"] = games_lookup.get("opposition", "").astype(str).str.strip().map(_canonical_pitchero_opposition_name)
        games_lookup["opposition_club"] = games_lookup.get("opposition_club", games_lookup["opposition"]).astype(str).str.strip()
        games_lookup.loc[games_lookup["opposition_club"].eq(""), "opposition_club"] = games_lookup.loc[
            games_lookup["opposition_club"].eq(""), "opposition"
        ].map(_opposition_club_name)
        games_lookup = games_lookup[["game_id", "squad", "date", "season", "game_type", "opposition_club"]].drop_duplicates(
            subset=["squad", "date", "opposition_club"],
            keep="first",
        )

        scorers = scorers.merge(games_lookup, on=["squad", "date", "opposition_club"], how="left")

        rows: list[dict[str, Any]] = []
        for scorer in scorers.itertuples(index=False):
            metric, multiplier = scorer.metric_info
            season = str(getattr(scorer, "season", "") or "2025/26").strip() or "2025/26"
            game_type = str(getattr(scorer, "game_type", "") or "Unknown").strip() or "Unknown"
            count = int(getattr(scorer, "count", 0) or 0)

            rows.append(
                {
                    "game_id": getattr(scorer, "game_id", None),
                    "squad": str(getattr(scorer, "squad", "") or "").strip(),
                    "date": getattr(scorer, "date", pd.NaT),
                    "season": season,
                    "game_type": game_type,
                    "player": str(getattr(scorer, "player", "") or "").strip(),
                    "tries": count if metric == "tries" else 0,
                    "conversions": count if metric == "conversions" else 0,
                    "penalties": count if metric == "penalties" else 0,
                    "drop_goals": count if metric == "drop_goals" else 0,
                    "points": count * multiplier,
                    "source": "google",
                }
            )

        if not rows:
            return pd.DataFrame(columns=SCORER_STAGE_COLUMNS)

        out = pd.DataFrame(rows)
        out = out.groupby(
            ["game_id", "squad", "date", "season", "game_type", "player", "source"],
            as_index=False,
            dropna=False,
        ).agg(
            tries=("tries", "sum"),
            conversions=("conversions", "sum"),
            penalties=("penalties", "sum"),
            drop_goals=("drop_goals", "sum"),
            points=("points", "sum"),
        )
        return out.reindex(columns=SCORER_STAGE_COLUMNS)

    def _build_season_scorers(self, scorers_stage_raw: pd.DataFrame, appearances: pd.DataFrame) -> pd.DataFrame:
        empty = pd.DataFrame(
            columns=["squad", "season", "player", "game_type", "tries", "conversions", "penalties", "drop_goals", "points", "source"]
        )
        if scorers_stage_raw.empty:
            return empty

        df = scorers_stage_raw.copy().reindex(columns=SCORER_STAGE_COLUMNS)
        df["squad"] = df["squad"].astype(str).str.strip()
        df["season"] = df["season"].astype(str).str.strip()
        df.loc[df["season"].str.lower().eq("nan"), "season"] = ""
        df["game_type"] = df["game_type"].astype(str).str.strip().replace("", "Unknown")
        df.loc[df["game_type"].str.lower().eq("nan"), "game_type"] = "Unknown"
        df["player"] = df["player"].astype(str).str.strip()
        df["source"] = df["source"].astype(str).str.strip().str.lower()
        df["date"] = _safe_date(df["date"])

        for column in ["tries", "conversions", "penalties", "drop_goals", "points"]:
            df[column] = pd.to_numeric(df[column], errors="coerce").fillna(0).astype(int)

        df = df[(df["squad"] != "") & (df["player"] != "")]
        if df.empty:
            return empty

        appearance_names = appearances[["player"]].dropna().copy()
        if not appearance_names.empty:
            appearance_names["player"] = appearance_names["player"].map(_canonical_player_name)
            appearance_names["player_join"] = appearance_names["player"].map(clean_name)
            player_lookup = (
                appearance_names.groupby("player_join", as_index=False)
                .agg(player=("player", _mode_or_none))
                .set_index("player_join")["player"]
                .to_dict()
            )
        else:
            player_lookup = {}

        df["player"] = df.apply(
            lambda row: player_lookup.get(
                clean_name(_canonical_player_name_for_season(row["player"], row["season"])),
                _canonical_player_name_for_season(row["player"], row["season"]),
            ),
            axis=1,
        )
        df["player_join"] = df["player"].map(clean_name)

        df["source_rank"] = df["source"].map(SOURCE_PRECEDENCE).fillna(len(SOURCE_PRECEDENCE)).astype(int)
        df["game_identity"] = df["game_id"].astype(str)
        missing_game_id = df["game_id"].isna() | df["game_identity"].str.strip().eq("")
        if missing_game_id.any():
            df.loc[missing_game_id, "game_identity"] = df.loc[missing_game_id].apply(
                lambda row: f"{row['squad']}|{row['date']}|{row['season']}|{row['game_type']}",
                axis=1,
            )

        # Resolve scorer conflicts per game+player by explicit source precedence.
        df = (
            df.sort_values(["squad", "game_identity", "player_join", "source_rank"], kind="stable")
            .drop_duplicates(subset=["squad", "game_identity", "player_join"], keep="first")
        )

        out = df.groupby(["squad", "season", "player", "game_type"], as_index=False, dropna=False).agg(
            tries=("tries", "sum"),
            conversions=("conversions", "sum"),
            penalties=("penalties", "sum"),
            drop_goals=("drop_goals", "sum"),
            points=("points", "sum"),
            source=("source", lambda s: "+".join(sorted(set(v for v in s if str(v).strip())))),
        )

        out["source"] = out["source"].replace("", "unknown")
        return out

    def _build_players(
        self,
        appearances: pd.DataFrame,
        games: pd.DataFrame,
        lineouts: pd.DataFrame,
        season_scorers: pd.DataFrame,
        sponsors_raw: pd.DataFrame | None = None,
    ) -> pd.DataFrame:
        if appearances.empty:
            return pd.DataFrame(
                columns=[
                    "name",
                    "short_name",
                    "position",
                    "squad",
                    "first_appearance_date",
                    "first_appearance_squad",
                    "first_appearance_opposition",
                    "photo_url",
                    "sponsor",
                    "total_appearances",
                    "total_starts",
                    "total_captaincies",
                    "total_vc_appointments",
                    "total_lineouts_jumped",
                    "lineouts_won_as_jumper",
                    "career_points",
                ]
            )

        base = appearances.copy()
        base = base.merge(games[["game_id", "opposition"]], on="game_id", how="left")
        base = base.sort_values(["player", "date"])

        first = base.groupby("player", as_index=False).first()[["player", "date", "squad", "opposition"]]
        first = first.rename(
            columns={
                "player": "name",
                "date": "first_appearance_date",
                "squad": "first_appearance_squad",
                "opposition": "first_appearance_opposition",
            }
        )

        preferred_squad = pd.DataFrame(columns=["name", "squad"])
        season_values = [
            str(season).strip()
            for season in appearances.get("season", pd.Series(dtype="object")).dropna().unique().tolist()
            if str(season).strip()
        ]
        if season_values:
            ordered_seasons = sorted(set(season_values), key=_season_sort_key)
            current_season = ordered_seasons[-1]
            previous_season = ordered_seasons[-2] if len(ordered_seasons) > 1 else None

            _competitive = {"League", "Cup"}
            competitive_base = base[base["game_type"].isin(_competitive)]

            _cur = (
                competitive_base[competitive_base["season"].astype(str).str.strip() == current_season]
                .groupby(["player", "squad"], as_index=False)["game_id"]
                .count()
                .rename(columns={"game_id": "current_season_apps"})
            )
            _prev = (
                competitive_base[competitive_base["season"].astype(str).str.strip() == (previous_season or "")]
                .groupby(["player", "squad"], as_index=False)["game_id"]
                .count()
                .rename(columns={"game_id": "previous_season_apps"})
            ) if previous_season else pd.DataFrame(columns=["player", "squad", "previous_season_apps"])

            squad_counts = (
                base.groupby(["player", "squad"], as_index=False)
                .agg(total_apps=("game_id", lambda s: int(s.shape[0])), latest_date=("date", "max"))
                .merge(_cur, on=["player", "squad"], how="left")
                .merge(_prev, on=["player", "squad"], how="left")
            )
            squad_counts["current_season_apps"] = squad_counts["current_season_apps"].fillna(0).astype(int)
            squad_counts["previous_season_apps"] = squad_counts["previous_season_apps"].fillna(0).astype(int)
            squad_counts = squad_counts.sort_values(
                ["player", "current_season_apps", "previous_season_apps", "total_apps", "latest_date", "squad"],
                ascending=[True, False, False, False, False, True],
            )

            preferred_squad = squad_counts.drop_duplicates(subset=["player"]).rename(
                columns={"player": "name"}
            )[["name", "squad"]]

        agg = base.groupby("player", as_index=False).agg(
            short_name=("player", lambda s: str(s.iloc[0]).replace(" ", " ", 1)),
            position=("position", _mode_or_none),
            total_appearances=("game_id", lambda s: int(s.shape[0])),
            total_starts=("is_starter", "sum"),
            total_captaincies=("is_captain", "sum"),
            total_vc_appointments=("is_vice_captain", "sum"),
        ).rename(columns={"player": "name"})

        estimates = load_appearance_estimates().set_index("player")
        agg["total_appearances"] += agg["name"].map(estimates["total"]).fillna(0).astype(int)

        if not preferred_squad.empty:
            agg = agg.merge(preferred_squad, on="name", how="left")
        else:
            fallback_squad = base.groupby("player", as_index=False).first()[["player", "squad"]].rename(
                columns={"player": "name"}
            )
            agg = agg.merge(fallback_squad, on="name", how="left")

        jumper = lineouts.groupby("jumper", as_index=False).agg(
            total_lineouts_jumped=("won", "count"),
            lineouts_won_as_jumper=("won", "sum"),
        ).rename(columns={"jumper": "name"})

        points = season_scorers.groupby("player", as_index=False).agg(career_points=("points", "sum")).rename(columns={"player": "name"})

        players = agg.merge(first, on="name", how="left").merge(jumper, on="name", how="left").merge(points, on="name", how="left")

        players["short_name"] = players["name"].map(self._short_name)
        players["photo_url"] = players["name"].map(self._photo_for_player)

        # Build sponsor lookup from extracted sheet data; most recent season per player wins.
        sponsor_lookup: dict[str, str] = {}
        if sponsors_raw is not None and not sponsors_raw.empty:
            for _, srow in sponsors_raw.sort_values("season").iterrows():
                s_player = str(srow.get("player", "")).strip()
                s_name = str(srow.get("sponsor_name", "")).strip()
                if s_player and s_name:
                    sponsor_lookup[s_player] = s_name
        players["sponsor"] = players["name"].map(sponsor_lookup) if sponsor_lookup else None
        for c in ["total_lineouts_jumped", "lineouts_won_as_jumper", "career_points"]:
            players[c] = players[c].fillna(0).astype(int)

        return players[
            [
                "name",
                "short_name",
                "position",
                "squad",
                "first_appearance_date",
                "first_appearance_squad",
                "first_appearance_opposition",
                "photo_url",
                "sponsor",
                "total_appearances",
                "total_starts",
                "total_captaincies",
                "total_vc_appointments",
                "total_lineouts_jumped",
                "lineouts_won_as_jumper",
                "career_points",
            ]
        ].drop_duplicates(subset=["name"])

    @staticmethod
    def _format_debut_date(value: Any) -> str:
        if value is None or (isinstance(value, float) and pd.isna(value)):
            return "-"
        if isinstance(value, pd.Timestamp):
            d = value.date()
        elif isinstance(value, datetime):
            d = value.date()
        elif isinstance(value, date):
            d = value
        else:
            parsed = pd.to_datetime(value, errors="coerce")
            if pd.isna(parsed):
                return "-"
            d = parsed.date()

        day = d.day
        if day % 10 == 1 and day % 100 != 11:
            suffix = "st"
        elif day % 10 == 2 and day % 100 != 12:
            suffix = "nd"
        elif day % 10 == 3 and day % 100 != 13:
            suffix = "rd"
        else:
            suffix = "th"
        return f"{day}{suffix} {d.strftime('%b %Y')}"

    def _format_debut_label(self, appearance_row: pd.Series | None, games_by_id: dict[str, dict[str, Any]]) -> str:
        if appearance_row is None:
            return "-"
        game_id = str(appearance_row.get("game_id") or "")
        game = games_by_id.get(game_id, {}) if game_id else {}
        opposition = str(game.get("opposition") or appearance_row.get("opposition") or "Unknown")
        home_away = str(game.get("home_away") or "?")
        return f"{self._format_debut_date(appearance_row.get('date'))} v {opposition} ({home_away})"

    _GAME_TYPE_MODES = ["All", "League + Cup", "League only"]

    @staticmethod
    def _get_allowed_game_types(mode: str) -> set | None:
        if mode == "League + Cup":
            return {"League", "Cup"}
        if mode == "League only":
            return {"League"}
        return None

    @staticmethod
    def _resolve_starter_position(shirt_number) -> str | None:
        try:
            n = int(float(shirt_number))
        except (TypeError, ValueError):
            return None
        if n in (1, 3): return "Prop"
        if n == 2: return "Hooker"
        if n in (4, 5): return "Second Row"
        if n in (6, 7): return "Flanker"
        if n == 8: return "Number 8"
        if n == 9: return "Scrum Half"
        if n == 10: return "Fly Half"
        if n in (12, 13): return "Centre"
        if n in (11, 14): return "Wing"
        if n == 15: return "Full Back"
        return None

    def _build_squad_stats(self, appearances: pd.DataFrame, games: pd.DataFrame) -> pd.DataFrame:
        columns = ["season", "gameTypeMode", "squad", "unit", "playerCounts", "playersUsed"]
        if appearances.empty:
            return pd.DataFrame(columns=columns)

        df = appearances[
            appearances["squad"].isin(["1st", "2nd"]) &
            appearances["game_id"].notna() &
            appearances["player"].notna()
        ].copy()
        df["player"] = df["player"].astype(str).str.strip()
        df = df[df["player"] != ""]

        gt = games.set_index("game_id")["game_type"].to_dict()
        df["game_type"] = df["game_type"].where(
            df["game_type"].notna(), df["game_id"].map(gt)
        )

        rows = []
        for mode in self._GAME_TYPE_MODES:
            allowed = self._get_allowed_game_types(mode)
            filtered = df[df["game_type"].isin(allowed)] if allowed is not None else df

            for squad in ["1st", "2nd"]:
                squad_df = filtered[filtered["squad"] == squad]
                for season, grp in squad_df.groupby("season"):
                    for unit_label, unit_df in [
                        ("Total", grp),
                        ("Forwards", grp[grp["unit"] == "Forwards"]),
                        ("Backs", grp[grp["unit"] == "Backs"]),
                    ]:
                        pc = unit_df.groupby("player").size().to_dict()
                        rows.append({"season": season, "gameTypeMode": mode, "squad": squad, "unit": unit_label, "playerCounts": json.dumps(pc), "playersUsed": len(pc)})

            for season, grp in filtered.groupby("season"):
                for unit_label, unit_df in [
                    ("Total", grp),
                    ("Forwards", grp[grp["unit"] == "Forwards"]),
                    ("Backs", grp[grp["unit"] == "Backs"]),
                ]:
                    pc = unit_df.groupby("player").size().to_dict()
                    rows.append({"season": season, "gameTypeMode": mode, "squad": "Total", "unit": unit_label, "playerCounts": json.dumps(pc), "playersUsed": len(pc)})

        return pd.DataFrame(rows, columns=columns)

    def _build_squad_position_profiles(self, appearances: pd.DataFrame, games: pd.DataFrame) -> pd.DataFrame:
        columns = ["season", "gameTypeMode", "squad", "position", "playerCounts", "playersUsed"]
        if appearances.empty:
            return pd.DataFrame(columns=columns)

        df = appearances[
            appearances["squad"].isin(["1st", "2nd"]) &
            appearances["game_id"].notna() &
            appearances["player"].notna() &
            (appearances["is_starter"] == True)
        ].copy()
        df["player"] = df["player"].astype(str).str.strip()
        df = df[df["player"] != ""]
        shirt_number_column = "shirt_number" if "shirt_number" in df.columns else "number" if "number" in df.columns else None
        if shirt_number_column is None:
            return pd.DataFrame(columns=columns)
        df["canonical_position"] = pd.to_numeric(df[shirt_number_column], errors="coerce").apply(self._resolve_starter_position)
        df = df[df["canonical_position"].notna()]

        gt = games.set_index("game_id")["game_type"].to_dict()
        df["game_type"] = df["game_type"].where(
            df["game_type"].notna(), df["game_id"].map(gt)
        )

        rows = []
        for mode in self._GAME_TYPE_MODES:
            allowed = self._get_allowed_game_types(mode)
            filtered = df[df["game_type"].isin(allowed)] if allowed is not None else df

            for (season, squad, position), grp in filtered.groupby(["season", "squad", "canonical_position"]):
                pc = grp.groupby("player").size().to_dict()
                rows.append({"season": season, "gameTypeMode": mode, "squad": squad, "position": position, "playerCounts": json.dumps(pc), "playersUsed": len(pc)})

        return pd.DataFrame(rows, columns=columns)

    def _build_squad_continuity(self, appearances: pd.DataFrame, games: pd.DataFrame) -> pd.DataFrame:
        columns = ["season", "gameTypeMode", "squad", "unit", "retained", "gamePairs"]
        if appearances.empty:
            return pd.DataFrame(columns=columns)

        df = appearances[
            appearances["squad"].isin(["1st", "2nd"]) &
            appearances["game_id"].notna() &
            appearances["player"].notna() &
            (appearances["is_starter"] == True)
        ].copy()
        df["player"] = df["player"].astype(str).str.strip()
        df = df[df["player"] != ""]

        games_indexed = games.set_index("game_id")
        gt = games_indexed["game_type"].to_dict()
        dates = games_indexed["date"].to_dict()
        df["game_type"] = df["game_type"].where(
            df["game_type"].notna(), df["game_id"].map(gt)
        )
        df["date_resolved"] = pd.to_datetime(
            df["date"].where(df["date"].notna(), df["game_id"].map(dates)), errors="coerce"
        )

        rows = []
        for mode in self._GAME_TYPE_MODES:
            allowed = self._get_allowed_game_types(mode)
            filtered = df[df["game_type"].isin(allowed)] if allowed is not None else df

            for (season, squad), grp in filtered.groupby(["season", "squad"]):
                game_dates = grp.groupby("game_id")["date_resolved"].first().reset_index()
                game_dates = game_dates.sort_values("date_resolved")
                game_ids_sorted = game_dates["game_id"].tolist()
                if len(game_ids_sorted) < 2:
                    continue

                by_game: dict[str, dict[str, set]] = {}
                for _, row in grp.iterrows():
                    gid = row["game_id"]
                    player = row["player"]
                    unit = row.get("unit")
                    if gid not in by_game:
                        by_game[gid] = {"Total": set(), "Forwards": set(), "Backs": set()}
                    by_game[gid]["Total"].add(player)
                    if unit in ("Forwards", "Backs"):
                        by_game[gid][unit].add(player)

                retentions: dict[str, list[int]] = {"Total": [], "Forwards": [], "Backs": []}
                for i in range(1, len(game_ids_sorted)):
                    prev_id = game_ids_sorted[i - 1]
                    curr_id = game_ids_sorted[i]
                    if prev_id not in by_game or curr_id not in by_game:
                        continue
                    for unit in ["Total", "Forwards", "Backs"]:
                        prev_set = by_game[prev_id].get(unit, set())
                        curr_set = by_game[curr_id].get(unit, set())
                        retentions[unit].append(len(curr_set & prev_set))

                for unit in ["Total", "Forwards", "Backs"]:
                    if not retentions[unit]:
                        continue
                    avg = sum(retentions[unit]) / len(retentions[unit])
                    rows.append({"season": season, "gameTypeMode": mode, "squad": squad, "unit": unit, "retained": round(avg, 4), "gamePairs": len(retentions[unit])})

        return pd.DataFrame(rows, columns=columns)

    def _build_season_summary(
        self,
        games: pd.DataFrame,
        appearances: pd.DataFrame,
        season_scorers: pd.DataFrame,
        set_piece: pd.DataFrame,
    ) -> pd.DataFrame:
        columns = [
            "season",
            "gameTypeMode",
            "squad",
            "gamesPlayed",
            "gamesWon",
            "gamesLost",
            "gamesDrawn",
            "avgPointsForHome",
            "avgPointsAgainstHome",
            "avgPointsForAway",
            "avgPointsAgainstAway",
            "avgPointsForOverall",
            "avgPointsAgainstOverall",
            "topPointScorerValue",
            "topPointScorerPlayers",
            "topTryScorerValue",
            "topTryScorerPlayers",
            "topAppearanceValue",
            "topAppearancePlayers",
            "avgLineoutSuccessRate",
            "avgScrumSuccessRate",
            "avgPointsPer22mEntry",
            "avgTriesPer22mEntry",
            "gamesWithSetPieceData",
        ]
        if games.empty:
            return pd.DataFrame(columns=columns)

        games_df = games[games["squad"].isin(["1st", "2nd"])].copy()
        appearances_df = appearances[appearances["squad"].isin(["1st", "2nd"])].copy()
        scorers_df = season_scorers[season_scorers["squad"].isin(["1st", "2nd"])].copy()
        set_piece_df = set_piece.copy()

        game_type_by_id = games_df.set_index("game_id")["game_type"].to_dict()
        appearances_df["resolved_game_type"] = appearances_df.apply(
            lambda row: "Unknown" if bool(row.get("is_backfill")) else (row.get("game_type") or game_type_by_id.get(row.get("game_id"))),
            axis=1,
        )

        def round_or_none(value: float | int | None, digits: int = 2) -> float | None:
            if value is None or pd.isna(value):
                return None
            return round(float(value), digits)

        def build_top_summary(df: pd.DataFrame, value_col: str) -> tuple[int | None, str]:
            if df.empty or value_col not in df.columns:
                return None, json.dumps([])
            working = df[["player", value_col]].copy()
            working["player"] = working["player"].astype(str).str.strip()
            working = working[(working["player"] != "") & working[value_col].notna()]
            if working.empty:
                return None, json.dumps([])
            working[value_col] = pd.to_numeric(working[value_col], errors="coerce")
            working = working[working[value_col].notna()]
            if working.empty:
                return None, json.dumps([])
            # Aggregate per player to handle multiple rows per player (e.g., League and Cup games)
            aggregated = working.groupby("player")[value_col].sum().reset_index()
            max_value = int(aggregated[value_col].max())
            players = sorted(aggregated.loc[aggregated[value_col] == max_value, "player"].dropna().unique().tolist())
            return max_value, json.dumps(players)

        def build_appearance_leaders(df: pd.DataFrame) -> dict[tuple[str, str], tuple[int | None, str]]:
            if df.empty:
                return {}
            grouped = df.groupby(["season", "squad", "player"]).size().reset_index(name="appearances")
            leaders: dict[tuple[str, str], tuple[int | None, str]] = {}
            for (season, squad), group in grouped.groupby(["season", "squad"]):
                max_value = int(group["appearances"].max())
                players = sorted(group.loc[group["appearances"] == max_value, "player"].dropna().unique().tolist())
                leaders[(season, squad)] = (max_value, json.dumps(players))
            return leaders

        if "game_type" not in scorers_df.columns:
            scorers_df["game_type"] = "Unknown"
        scorers_df["game_type"] = scorers_df["game_type"].fillna("Unknown")

        set_piece_lookup: dict[tuple[str, str], dict[str, Any]] = {}
        if not set_piece_df.empty and "team" in set_piece_df.columns:
            set_piece_df = set_piece_df[set_piece_df["team"] == "EGRFC"].copy()
            if not set_piece_df.empty:
                set_piece_df = set_piece_df.merge(
                    games_df[["game_id", "season", "squad"]],
                    on="game_id",
                    how="left",
                    suffixes=("", "_game"),
                )
                if "season_game" in set_piece_df.columns:
                    set_piece_df["season"] = set_piece_df["season_game"].where(set_piece_df["season_game"].notna(), set_piece_df.get("season"))
                if "squad_game" in set_piece_df.columns:
                    set_piece_df["squad"] = set_piece_df["squad_game"].where(set_piece_df["squad_game"].notna(), set_piece_df.get("squad"))
                for (season, squad), group in set_piece_df.groupby(["season", "squad"]):
                    set_piece_lookup[(season, squad)] = {
                        "avgLineoutSuccessRate": round_or_none(group["lineouts_success_rate"].dropna().mean(), 3),
                        "avgScrumSuccessRate": round_or_none(group["scrums_success_rate"].dropna().mean(), 3),
                        "avgPointsPer22mEntry": round_or_none(group["points_per_entry"].dropna().mean(), 2),
                        "avgTriesPer22mEntry": round_or_none(group["tries_per_entry"].dropna().mean(), 2),
                        "gamesWithSetPieceData": int(group["game_id"].dropna().nunique()),
                    }

        rows: list[dict[str, Any]] = []
        for mode in self._GAME_TYPE_MODES:
            allowed = self._get_allowed_game_types(mode)
            filtered_games = games_df[games_df["game_type"].isin(allowed)] if allowed is not None else games_df
            filtered_apps = appearances_df[appearances_df["resolved_game_type"].isin(allowed)] if allowed is not None else appearances_df
            filtered_scorers = scorers_df[scorers_df["game_type"].isin(allowed)] if allowed is not None else scorers_df

            scorer_lookup: dict[tuple[str, str], dict[str, Any]] = {}
            for (season, squad), group in filtered_scorers.groupby(["season", "squad"]):
                point_value, point_players = build_top_summary(group, "points")
                try_value, try_players = build_top_summary(group, "tries")
                scorer_lookup[(season, squad)] = {
                    "topPointScorerValue": point_value,
                    "topPointScorerPlayers": point_players,
                    "topTryScorerValue": try_value,
                    "topTryScorerPlayers": try_players,
                }

            appearance_lookup = build_appearance_leaders(filtered_apps)

            for (season, squad), group in filtered_games.groupby(["season", "squad"]):
                scorer_data = scorer_lookup.get((season, squad), {})
                set_piece_data = set_piece_lookup.get((season, squad), {})
                top_appearance_value, top_appearance_players = appearance_lookup.get((season, squad), (None, json.dumps([])))
                # Only count games that have a valid result (W/L/D) for result-based stats.
                # Future fixtures (no result yet) are kept in the backend but excluded here.
                completed = group[group["result"].isin(["W", "L", "D"])]
                rows.append(
                    {
                        "season": season,
                        "gameTypeMode": mode,
                        "squad": squad,
                        "gamesPlayed": int(len(completed)),
                        "gamesWon": int((completed["result"] == "W").sum()),
                        "gamesLost": int((completed["result"] == "L").sum()),
                        "gamesDrawn": int((completed["result"] == "D").sum()),
                        "avgPointsForHome": round_or_none(completed.loc[completed["home_away"] == "H", "score_for"].mean(), 2),
                        "avgPointsAgainstHome": round_or_none(completed.loc[completed["home_away"] == "H", "score_against"].mean(), 2),
                        "avgPointsForAway": round_or_none(completed.loc[completed["home_away"] == "A", "score_for"].mean(), 2),
                        "avgPointsAgainstAway": round_or_none(completed.loc[completed["home_away"] == "A", "score_against"].mean(), 2),
                        "avgPointsForOverall": round_or_none(completed["score_for"].mean(), 2),
                        "avgPointsAgainstOverall": round_or_none(completed["score_against"].mean(), 2),
                        "topPointScorerValue": scorer_data.get("topPointScorerValue"),
                        "topPointScorerPlayers": scorer_data.get("topPointScorerPlayers", json.dumps([])),
                        "topTryScorerValue": scorer_data.get("topTryScorerValue"),
                        "topTryScorerPlayers": scorer_data.get("topTryScorerPlayers", json.dumps([])),
                        "topAppearanceValue": top_appearance_value,
                        "topAppearancePlayers": top_appearance_players,
                        "avgLineoutSuccessRate": set_piece_data.get("avgLineoutSuccessRate"),
                        "avgScrumSuccessRate": set_piece_data.get("avgScrumSuccessRate"),
                        "avgPointsPer22mEntry": set_piece_data.get("avgPointsPer22mEntry"),
                        "avgTriesPer22mEntry": set_piece_data.get("avgTriesPer22mEntry"),
                        "gamesWithSetPieceData": set_piece_data.get("gamesWithSetPieceData"),
                    }
                )

        return pd.DataFrame(rows, columns=columns)

    def _build_player_profiles_base(
        self,
        players: pd.DataFrame,
        appearances: pd.DataFrame,
        games: pd.DataFrame,
        season_scorers: pd.DataFrame,
    ) -> pd.DataFrame:
        columns = [
            "name",
            "short_name",
            "squad",
            "position",
            "photo_url",
            "sponsor",
            "totalAppearances",
            "totalStarts",
            "firstXVAppearances",
            "firstXVStarts",
            "seasonAppearances",
            "seasonStarts",
            "seasonCompetitiveAppearances",
            "scoringCareer",
            "scoringThisSeason",
            "debutOverall",
            "debutFirstXV",
            "hasDifferentFirstXVDebut",
            "otherPositions",
            "isActive",
            "lastAppearanceDate",
        ]
        if players.empty:
            return pd.DataFrame(columns=columns)

        games_for_season = games.copy()
        games_for_season["date"] = pd.to_datetime(games_for_season["date"], errors="coerce")
        if games_for_season.empty or games_for_season["date"].isna().all():
            current_season = ""
        else:
            latest_idx = games_for_season["date"].idxmax()
            current_season = str(games_for_season.loc[latest_idx, "season"] or "")

        scoring = season_scorers.copy()
        for col in ["tries", "conversions", "penalties", "drop_goals", "points"]:
            scoring[col] = pd.to_numeric(scoring.get(col), errors="coerce").fillna(0).astype(int)

        career_scoring = {}
        season_scoring = {}
        if not scoring.empty:
            career_df = scoring.groupby("player", as_index=False).agg(
                careerTries=("tries", "sum"),
                careerConversions=("conversions", "sum"),
                careerPenalties=("penalties", "sum"),
                careerDropGoals=("drop_goals", "sum"),
                careerPoints=("points", "sum"),
            )
            career_scoring = {
                str(row["player"]): {
                    "careerTries": int(row["careerTries"]),
                    "careerConversions": int(row["careerConversions"]),
                    "careerPenalties": int(row["careerPenalties"]),
                    "careerDropGoals": int(row["careerDropGoals"]),
                    "careerPoints": int(row["careerPoints"]),
                }
                for _, row in career_df.iterrows()
            }

            season_df = scoring[scoring["season"].astype(str).str.strip() == current_season]
            if not season_df.empty:
                season_df = season_df.groupby("player", as_index=False).agg(
                    seasonTries=("tries", "sum"),
                    seasonConversions=("conversions", "sum"),
                    seasonPenalties=("penalties", "sum"),
                    seasonDropGoals=("drop_goals", "sum"),
                    seasonPoints=("points", "sum"),
                )
                season_scoring = {
                    str(row["player"]): {
                        "seasonTries": int(row["seasonTries"]),
                        "seasonConversions": int(row["seasonConversions"]),
                        "seasonPenalties": int(row["seasonPenalties"]),
                        "seasonDropGoals": int(row["seasonDropGoals"]),
                        "seasonPoints": int(row["seasonPoints"]),
                    }
                    for _, row in season_df.iterrows()
                }

        games_by_id = {}
        if not games.empty:
            games_by_id = {
                str(row["game_id"]): {
                    "opposition": row.get("opposition"),
                    "home_away": row.get("home_away"),
                }
                for _, row in games.iterrows()
            }

        apps = appearances.copy()
        apps["date"] = pd.to_datetime(apps["date"], errors="coerce")
        if "is_backfill" not in apps.columns:
            apps["is_backfill"] = False

        rows = []
        today = pd.Timestamp.today().normalize()
        competitive_types = {"League", "Cup"}
        estimates = load_appearance_estimates().set_index("player")

        for _, p in players.iterrows():
            name = str(p.get("name") or "").strip()
            if not name:
                continue

            player_apps = apps[apps["player"] == name].copy().sort_values("date")
            real_apps = player_apps[player_apps["is_backfill"] == False].copy()

            first_overall = real_apps.iloc[0] if not real_apps.empty else None
            first_1st = real_apps[real_apps["squad"] == "1st"]
            first_1st_row = first_1st.iloc[0] if not first_1st.empty else None
            last_real = real_apps.iloc[-1] if not real_apps.empty else None

            first_xv_apps = player_apps[player_apps["squad"] == "1st"]
            first_xv_appearances = int(len(first_xv_apps))
            if name in estimates.index:
                first_xv_appearances += int(estimates.loc[name, "first_xv"])
            first_xv_starts = int(pd.to_numeric(first_xv_apps.get("is_starter"), errors="coerce").fillna(0).astype(int).sum()) if not first_xv_apps.empty else 0

            season_apps = player_apps[player_apps["season"].astype(str).str.strip() == current_season]
            season_appearances = int(len(season_apps))
            season_starts = int(pd.to_numeric(season_apps.get("is_starter"), errors="coerce").fillna(0).astype(int).sum()) if not season_apps.empty else 0
            season_competitive_apps = int(len(season_apps[season_apps["game_type"].isin(competitive_types)])) if not season_apps.empty else 0

            starting_positions = real_apps[(real_apps["is_starter"] == True) & (real_apps["position"].notna())]
            starting_positions = starting_positions[starting_positions["position"].astype(str).str.strip() != "Bench"]
            if not starting_positions.empty:
                primary_position = (
                    starting_positions.groupby("position", as_index=False)
                    .size()
                    .sort_values(["size", "position"], ascending=[False, True])
                    .iloc[0]["position"]
                )
            else:
                primary_position = p.get("position") or "Unknown"

            other_positions_df = (
                real_apps[real_apps["position"].notna()]
                .assign(position=lambda df: df["position"].astype(str).str.strip())
            )
            other_positions_df = other_positions_df[(other_positions_df["position"] != "") & (other_positions_df["position"] != "Bench")]
            other_positions = []
            if not other_positions_df.empty:
                other_counts = other_positions_df.groupby("position", as_index=False).size()
                other_positions = sorted([
                    str(pos)
                    for pos, count in zip(other_counts["position"], other_counts["size"])
                    if str(pos) != str(primary_position) and int(count) > 1
                ])

            last_date = pd.to_datetime(last_real.get("date"), errors="coerce") if last_real is not None else pd.NaT
            within_six_months = False
            if pd.notna(last_date):
                within_six_months = (today - last_date.normalize()).days <= 182
            is_active = bool(season_competitive_apps > 0 or within_six_months)

            career = career_scoring.get(name, {
                "careerTries": 0,
                "careerConversions": 0,
                "careerPenalties": 0,
                "careerDropGoals": 0,
                "careerPoints": int(p.get("career_points") or 0),
            })
            season_now = season_scoring.get(name, {
                "seasonTries": 0,
                "seasonConversions": 0,
                "seasonPenalties": 0,
                "seasonDropGoals": 0,
                "seasonPoints": 0,
            })

            scoring_career_payload = {
                "tries": int(career["careerTries"]),
                "conversions": int(career["careerConversions"]),
                "penalties": int(career["careerPenalties"]),
                "drop_goals": int(career["careerDropGoals"]),
                "points": int(career["careerPoints"]),
            }
            scoring_season_payload = {
                "tries": int(season_now["seasonTries"]),
                "conversions": int(season_now["seasonConversions"]),
                "penalties": int(season_now["seasonPenalties"]),
                "drop_goals": int(season_now["seasonDropGoals"]),
                "points": int(season_now["seasonPoints"]),
            }

            first_overall_label = self._format_debut_label(first_overall, games_by_id)
            first_xv_label = self._format_debut_label(first_1st_row, games_by_id)
            has_diff_1st = bool(
                first_overall is not None
                and first_1st_row is not None
                and str(first_overall.get("game_id") or "") != str(first_1st_row.get("game_id") or "")
            )

            rows.append({
                "name": name,
                "short_name": p.get("short_name"),
                "squad": p.get("squad"),
                "position": primary_position,
                "photo_url": p.get("photo_url"),
                "sponsor": p.get("sponsor"),
                "totalAppearances": int(p.get("total_appearances") or 0),
                "totalStarts": int(p.get("total_starts") or 0),
                "firstXVAppearances": first_xv_appearances,
                "firstXVStarts": first_xv_starts,
                "seasonAppearances": season_appearances,
                "seasonStarts": season_starts,
                "seasonCompetitiveAppearances": season_competitive_apps,
                "scoringCareer": json.dumps(scoring_career_payload),
                "scoringThisSeason": json.dumps(scoring_season_payload),
                "debutOverall": first_overall_label,
                "debutFirstXV": first_xv_label,
                "hasDifferentFirstXVDebut": has_diff_1st,
                "otherPositions": json.dumps(other_positions),
                "isActive": is_active,
                "lastAppearanceDate": last_date.date() if pd.notna(last_date) else None,
            })

        return pd.DataFrame(rows, columns=columns)

    def _build_squad_stats_with_thresholds(self, appearances: pd.DataFrame, games: pd.DataFrame) -> pd.DataFrame:
        """
        Pre-compute player counts at different appearance thresholds (0-20).
        Eliminates need for client-side recalculation of threshold filtering.
        """
        columns = ["season", "gameTypeMode", "squad", "unit", "minimumAppearances", "playerCount", "totalPlayed"]
        if appearances.empty:
            return pd.DataFrame(columns=columns)

        df = appearances[
            appearances["squad"].isin(["1st", "2nd"]) &
            appearances["game_id"].notna() &
            appearances["player"].notna()
        ].copy()
        df["player"] = df["player"].astype(str).str.strip()
        df = df[df["player"] != ""]

        gt = games.set_index("game_id")["game_type"].to_dict()
        df["game_type"] = df["game_type"].where(
            df["game_type"].notna(), df["game_id"].map(gt)
        )

        rows = []
        for mode in self._GAME_TYPE_MODES:
            allowed = self._get_allowed_game_types(mode)
            filtered = df[df["game_type"].isin(allowed)] if allowed is not None else df

            for squad in ["1st", "2nd"]:
                squad_df = filtered[filtered["squad"] == squad]
                for season, season_grp in squad_df.groupby("season"):
                    for unit_label, unit_df in [
                        ("Total", season_grp),
                        ("Forwards", season_grp[season_grp["unit"] == "Forwards"]),
                        ("Backs", season_grp[season_grp["unit"] == "Backs"]),
                    ]:
                        # Count appearances per player
                        player_counts = unit_df.groupby("player").size()
                        
                        # For each threshold 0-20, count players with >= that many appearances
                        for threshold in range(21):
                            player_count = (player_counts >= threshold).sum() if threshold > 0 else len(player_counts)
                            rows.append({
                                "season": season,
                                "gameTypeMode": mode,
                                "squad": squad,
                                "unit": unit_label,
                                "minimumAppearances": threshold,
                                "playerCount": int(player_count),
                                "totalPlayed": int(unit_df["game_id"].nunique()),
                            })

            # Total squad aggregates
            for season, season_grp in filtered.groupby("season"):
                for unit_label, unit_df in [
                    ("Total", season_grp),
                    ("Forwards", season_grp[season_grp["unit"] == "Forwards"]),
                    ("Backs", season_grp[season_grp["unit"] == "Backs"]),
                ]:
                    player_counts = unit_df.groupby("player").size()
                    for threshold in range(21):
                        player_count = (player_counts >= threshold).sum() if threshold > 0 else len(player_counts)
                        rows.append({
                            "season": season,
                            "gameTypeMode": mode,
                            "squad": "Total",
                            "unit": unit_label,
                            "minimumAppearances": threshold,
                            "playerCount": int(player_count),
                            "totalPlayed": int(season_grp["game_id"].nunique()),
                        })

        return pd.DataFrame(rows, columns=columns)

    def _build_player_profiles_canonical(self, player_profiles_base: pd.DataFrame) -> pd.DataFrame:
        """
        Deduplicate base player profile rows by selecting the record with most appearances
        when a player appears in both 1st and 2nd XV.
        """
        columns = [
            "name",
            "short_name",
            "squad",
            "position",
            "photo_url",
            "sponsor",
            "totalAppearances",
            "totalStarts",
            "firstXVAppearances",
            "firstXVStarts",
            "historicEstimatedAppearances",
            "historicEstimatedFirstXVAppearances",
            "seasonAppearances",
            "seasonStarts",
            "seasonCompetitiveAppearances",
            "scoringCareer",
            "scoringThisSeason",
            "debutOverall",
            "debutFirstXV",
            "hasDifferentFirstXVDebut",
            "otherPositions",
            "isActive",
            "lastAppearanceDate",
        ]
        if player_profiles_base.empty:
            return pd.DataFrame(columns=columns)

        # Group by player name, select record with most total appearances
        df = player_profiles_base.copy()
        df_sorted = df.sort_values("totalAppearances", ascending=False)
        df_dedup = df_sorted.drop_duplicates(subset=["name"], keep="first")

        estimates = load_appearance_estimates().set_index("player").to_dict("index")
        rows = []
        for _, row in df_dedup.iterrows():
            estimate = estimates.get(row.get("name"), {})
            rows.append({
                "name": row.get("name"),
                "short_name": row.get("short_name"),
                "squad": row.get("squad"),
                "position": row.get("position"),
                "photo_url": row.get("photo_url"),
                "sponsor": row.get("sponsor"),
                "totalAppearances": row.get("totalAppearances"),
                "totalStarts": row.get("totalStarts"),
                "firstXVAppearances": row.get("firstXVAppearances"),
                "firstXVStarts": row.get("firstXVStarts"),
                "historicEstimatedAppearances": estimate.get("total", 0),
                "historicEstimatedFirstXVAppearances": estimate.get("first_xv", 0),
                "seasonAppearances": row.get("seasonAppearances"),
                "seasonStarts": row.get("seasonStarts"),
                "seasonCompetitiveAppearances": row.get("seasonCompetitiveAppearances"),
                "scoringCareer": row.get("scoringCareer"),
                "scoringThisSeason": row.get("scoringThisSeason"),
                "debutOverall": row.get("debutOverall"),
                "debutFirstXV": row.get("debutFirstXV"),
                "hasDifferentFirstXVDebut": row.get("hasDifferentFirstXVDebut"),
                "otherPositions": row.get("otherPositions"),
                "isActive": row.get("isActive"),
                "lastAppearanceDate": row.get("lastAppearanceDate"),
            })

        return pd.DataFrame(rows, columns=columns)

    def _build_pitchero_appearance_reconciliation(
        self,
        pitchero_raw: pd.DataFrame,
        appearances: pd.DataFrame,
    ) -> tuple[pd.DataFrame, pd.DataFrame]:
        empty_reconciliation = pd.DataFrame(
            columns=[
                "squad",
                "season",
                "player_join",
                "player",
                "pitchero_appearances",
                "scraped_appearances",
                "delta",
                "abs_delta",
                "status",
                "fix_type",
            ]
        )
        empty_backfill = pd.DataFrame(
            columns=["squad", "season", "player_join", "player", "missing_appearances", "applied_fix"]
        )

        if pitchero_raw.empty:
            return empty_reconciliation, empty_backfill

        pitchero = pitchero_raw.copy()
        pitchero = pitchero.rename(columns={"Season": "season", "Squad": "squad", "Player_join": "player_join", "A": "A"})
        historic_seasons = set(HISTORIC_PITCHERO_SEASON_IDS.keys())
        pitchero = pitchero[pitchero["season"].isin(historic_seasons)].copy()
        if pitchero.empty:
            return empty_reconciliation, empty_backfill
        pitchero["A"] = pd.to_numeric(pitchero["A"], errors="coerce").fillna(0).astype(int)
        pitchero = (
            pitchero.groupby(["squad", "season", "player_join"], as_index=False)
            .agg(pitchero_appearances=("A", "max"))
        )

        # Backfill is only trusted for legacy seasons where Pitchero "A" totals are
        # historically stable and complete. Keep newer seasons as audit-only deltas.
        backfill_eligible_seasons = {
            season
            for season in historic_seasons
            if re.match(r"^\d{4}/\d{2}$", str(season)) and int(str(season)[:4]) <= 2019
        }

        scraped = appearances.copy()
        if scraped.empty:
            reconciliation = pitchero.copy()
            reconciliation["player"] = reconciliation["player_join"]
            reconciliation["scraped_appearances"] = 0
        else:
            scraped["player"] = scraped["player"].map(_canonical_player_name)
            scraped["player_join"] = scraped["player"].map(clean_name)

            preferred_name_lookup = (
                scraped.groupby("player_join", as_index=False)
                .agg(player=("player", _mode_or_none))
                .set_index("player_join")["player"]
                .to_dict()
            )

            scraped = scraped[scraped["season"].isin(historic_seasons)].copy()
            if scraped.empty:
                reconciliation = pitchero.copy()
                reconciliation["player"] = reconciliation["player_join"].map(
                    lambda pj: preferred_name_lookup.get(pj, pj)
                )
                reconciliation["scraped_appearances"] = 0
                reconciliation["pitchero_appearances"] = (
                    pd.to_numeric(reconciliation["pitchero_appearances"], errors="coerce").fillna(0).astype(int)
                )
                reconciliation["delta"] = reconciliation["pitchero_appearances"]
                reconciliation["abs_delta"] = reconciliation["delta"].abs()
                reconciliation["status"] = "missing_scraped_player"
                reconciliation["fix_type"] = "season_count_backfill"
                backfill = reconciliation[["squad", "season", "player_join", "player", "delta"]].copy()
                backfill = backfill.rename(columns={"delta": "missing_appearances"})
                backfill["applied_fix"] = True
                backfill["missing_appearances"] = backfill["missing_appearances"].astype(int)
                return reconciliation[
                    [
                        "squad",
                        "season",
                        "player_join",
                        "player",
                        "pitchero_appearances",
                        "scraped_appearances",
                        "delta",
                        "abs_delta",
                        "status",
                        "fix_type",
                    ]
                ], backfill

            scraped = (
                scraped.groupby(["squad", "season", "player_join"], as_index=False)
                .agg(
                    player=("player", _mode_or_none),
                    scraped_appearances=("game_id", "count"),
                )
            )

            reconciliation = pitchero.merge(scraped, on=["squad", "season", "player_join"], how="outer")
            reconciliation["player"] = reconciliation.apply(
                lambda row: row["player"]
                if pd.notna(row["player"]) and str(row["player"]).strip()
                else preferred_name_lookup.get(row["player_join"], row["player_join"]),
                axis=1,
            )
            reconciliation["pitchero_appearances"] = (
                pd.to_numeric(reconciliation["pitchero_appearances"], errors="coerce").fillna(0).astype(int)
            )
            reconciliation["scraped_appearances"] = (
                pd.to_numeric(reconciliation["scraped_appearances"], errors="coerce").fillna(0).astype(int)
            )

        reconciliation["delta"] = reconciliation["pitchero_appearances"] - reconciliation["scraped_appearances"]
        reconciliation["abs_delta"] = reconciliation["delta"].abs()

        reconciliation["status"] = "matched"
        reconciliation.loc[
            (reconciliation["delta"] > 0) & (reconciliation["scraped_appearances"] == 0),
            "status",
        ] = "missing_scraped_player"
        reconciliation.loc[
            (reconciliation["delta"] > 0) & (reconciliation["scraped_appearances"] > 0),
            "status",
        ] = "under_counted_scraped"
        reconciliation.loc[reconciliation["delta"] < 0, "status"] = "over_counted_scraped"

        reconciliation["fix_type"] = "none"
        reconciliation.loc[
            (reconciliation["delta"] > 0) & (reconciliation["season"].isin(backfill_eligible_seasons)),
            "fix_type",
        ] = "season_count_backfill"
        reconciliation.loc[
            (reconciliation["delta"] > 0) & (~reconciliation["season"].isin(backfill_eligible_seasons)),
            "fix_type",
        ] = "investigate_recent_mismatch"
        reconciliation.loc[reconciliation["delta"] < 0, "fix_type"] = "investigate_duplicate_or_mapping"

        reconciliation = reconciliation[
            [
                "squad",
                "season",
                "player_join",
                "player",
                "pitchero_appearances",
                "scraped_appearances",
                "delta",
                "abs_delta",
                "status",
                "fix_type",
            ]
        ].sort_values(["abs_delta", "season", "squad", "player_join"], ascending=[False, False, True, True])

        backfill = reconciliation[
            (reconciliation["delta"] > 0) & (reconciliation["season"].isin(backfill_eligible_seasons))
        ][
            ["squad", "season", "player_join", "player", "delta"]
        ].copy()
        if backfill.empty:
            return reconciliation, empty_backfill

        backfill = backfill.rename(columns={"delta": "missing_appearances"})
        backfill["applied_fix"] = True
        backfill["missing_appearances"] = backfill["missing_appearances"].astype(int)
        return reconciliation, backfill

    def _short_name(self, full_name: str) -> str:
        parts = str(full_name).strip().split()
        if len(parts) < 2:
            return full_name
        return f"{parts[0]} {parts[-1][0]}"

    def _photo_for_player(self, player_name: str) -> str | None:
        headshots_dir = self.project_root / "img" / "headshots"
        if not headshots_dir.exists():
            return None
        key = normalize_lookup_key(player_name)
        for photo_file in headshots_dir.glob("*.*"):
            if normalize_lookup_key(photo_file.stem) == key:
                return f"img/headshots/{photo_file.name}"
        return None

    def _write_sponsors_json(self, sponsors_raw: pd.DataFrame) -> None:
        """Write data/sponsors.json from extracted sponsors data.

        Converts the flat sponsors DataFrame (season, player, sponsor_name) into
        the nested ``{season: {player: sponsor_name}}`` structure consumed by the
        frontend player-profile page. Always writes the file (even if empty) so
        the frontend fetch doesn't 404.
        """
        sponsors_json_path = self.project_root / "data" / "sponsors.json"
        sponsors_by_season: dict[str, dict[str, str]] = {}
        if sponsors_raw is not None and not sponsors_raw.empty:
            for _, row in sponsors_raw.iterrows():
                season = str(row.get("season", "")).strip()
                player = str(row.get("player", "")).strip()
                sponsor_name = str(row.get("sponsor_name", "")).strip()
                if season and player and sponsor_name:
                    sponsors_by_season.setdefault(season, {})[player] = sponsor_name
        with sponsors_json_path.open("w", encoding="utf-8") as fh:
            json.dump(sponsors_by_season, fh, ensure_ascii=False, indent=2)


def build_backend(
    refresh_pitchero: bool = False,
    export: bool = True,
    db_path: str | None = None,
    export_dir: str | None = None,
    strict_duplicate_audit: bool = False,
    apply_supplemental_enrichment: bool = True,
) -> None:
    """Build the canonical backend database.

    Phase 1 — ``backend.build()``
    Pulls data from Google Sheets, the Pitchero cache, and the RFU feed;
    resolves conflicts; and populates all canonical tables.  The resulting
    database is self-consistent and fully usable without phase 2.

    Phase 2 — ``_apply_pitchero_supplemental_enrichment()``  (optional)
    Backfills Pitchero match URLs and scorer payloads from optional artefact
    files produced by the full-scrape reconciliation workflow.  Skipped when
    ``apply_supplemental_enrichment=False`` or when the artefact files are
    absent.  See the function docstring for which files it reads.

    Phase 3 — ``backend.rebuild_post_enrichment()``  (only if phase 2 ran)
    Re-derives ``season_scorers``, ``players``, and ``player_profiles_canonical``
    from the now-enriched ``games`` table so that any scorer data written in phase 2
    is reflected in downstream tables.

    Phase 4 — ``backend.export_tables()``  (only if ``export=True``)
    Re-exports all tables to ``data/backend/*.json`` so the frontend sees the
    post-enrichment state.
    """
    config = BackendConfig(
        db_path=db_path or BackendConfig.db_path,
        export_dir=export_dir or BackendConfig.export_dir,
    )
    backend = BackendDatabase(config=config)
    try:
        backend.build(refresh_pitchero=refresh_pitchero, export=export, strict_duplicate_audit=strict_duplicate_audit)
        if apply_supplemental_enrichment:
            _apply_pitchero_supplemental_enrichment(db_path=backend.db_file, project_root=backend.project_root)
            # Rebuild scorer-dependent tables so that try/conversion/penalty data
            # backfilled by enrichment flows through to season_scorers, players,
            # and player_profiles_canonical.
            backend.rebuild_post_enrichment()
            # Re-export so all post-enrichment updates are in the JSON files.
            if export:
                backend.export_tables()
    finally:
        backend.close()


if __name__ == "__main__":
    refresh = os.getenv("EGRFC_REFRESH_PITCHERO", "false").lower() in {"1", "true", "yes"}
    build_backend(refresh_pitchero=refresh, export=True)