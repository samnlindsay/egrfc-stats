import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, mock_open, patch

import pandas as pd

from python.backend import BackendConfig, BackendDatabase
from python.charts import _derive_league_result, _is_future_unplayed_fixture, league_results_chart
from python.league_data import (
    build_rfu_games_dataframe,
    build_rfu_player_appearances_dataframe,
    fetch_match_data,
    fetch_matches_from_results_page,
    get_url,
    fetch_league_table,
    load_consolidated_matches,
    _parse_score_text,
    build_league_tables_json,
    update_consolidated_file,
    update_league_wide_data,
    update_multiple_seasons_and_squads,
)


LEAGUE_HISTORY = pd.DataFrame(
    [
        {
            "season": "2026/27",
            "squad": "2nd",
            "league": "Counties 3 Sussex",
            "team_id": 7135,
            "competition_id": 261,
            "division_id": 76490,
        }
    ]
)


class LeagueWideRfuTests(unittest.TestCase):
    @patch("python.rfu_team_data.requests.get")
    def test_table_refresh_parses_rfu_html_and_replaces_stale_standings(self, request_get):
        response = Mock()
        response.text = (
            "<table><tr><th>#</th><th>TEAM</th><th>P</th><th>W</th>"
            "<th>D</th><th>L</th><th>PF</th><th>PA</th><th>+/-</th><th>Pts</th></tr>"
            "<tr><td>1</td><td>East Grinstead</td><td>9</td><td>9</td>"
            "<td>0</td><td>0</td><td>400</td><td>80</td><td>320</td><td>42</td></tr></table>"
        )
        request_get.return_value = response
        history = pd.DataFrame([{
            "season": "2026/27", "squad": "1st", "league": "Counties 2 Sussex",
            "competition_id": 261, "division_id": 75873,
        }])
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "league_tables.json"
            output.write_text(json.dumps({
                "seasons": ["2026/27"],
                "2026/27": {"1": {"tables": [{"team": "Old", "played": 8}]}},
            }))
            result = build_league_tables_json(
                output_file=str(output), league_history_df=history, seasons=["2026/27"]
            )
            row = result["2026/27"]["1"]["tables"][0]
            self.assertEqual((row["team"], row["played"], row["pointsDifference"]), ("East Grinstead", 9, 320))
            self.assertEqual(row["bonusPoints"], 0)
            self.assertEqual(json.loads(output.read_text()), result)

    @patch("python.league_data.time.sleep")
    @patch("python.league_data.get_url", return_value="https://example.test")
    @patch("python.league_data.requests.get")
    def test_csv_league_table_parser_accepts_html(self, request_get, _get_url, _sleep):
        request_get.return_value.text = (
            "<table><tr><th>TEAM</th><th>+/-</th></tr>"
            "<tr><td>East Grinstead</td><td>320</td></tr></table>"
        )
        result = fetch_league_table(squad=1, season="2026/27")
        self.assertEqual(result.loc[0, "TEAM"], "East Grinstead")
        self.assertEqual(result.loc[0, "PD"], 320)

    @patch("python.charts._load_league_table_rank_map", return_value={})
    def test_results_matrix_handles_uneven_home_and_away_coverage(self, _rank_map):
        with tempfile.TemporaryDirectory() as temp_dir:
            backend = BackendDatabase(
                BackendConfig(
                    db_path=str(Path(temp_dir) / "test.duckdb"),
                    export_dir=str(Path(temp_dir) / "exports"),
                )
            )
            try:
                backend.reset_schema()
                first = {
                    "match_id": "first",
                    "season": "2024-2025",
                    "league": "Counties 2 Sussex",
                    "tracked_squad": "1st",
                    "date": "2024-09-07",
                    "teams": ["Club A", "Club B"],
                    "score": [24, 14],
                    "players": [{}, {}],
                }
                games = build_rfu_games_dataframe(matches=[
                    first,
                    {**first, "match_id": "second", "date": "2024-09-14", "teams": ["Club A", "Club C"], "score": [17, 7]},
                    {**first, "match_id": "third", "date": "2024-09-21", "teams": ["Club B", "Club A"], "score": [12, 7]},
                    {**first, "match_id": "unplayed", "date": "2024-09-21", "teams": ["Club B", "Club C"], "score": [None, None]},
                ])
                backend._insert("games_rfu", games)
                output = Path(temp_dir) / "matrix.json"
                league_results_chart(
                    backend, season="2024/25", league="Counties 2 Sussex", output_file=str(output), squad=1
                )
                spec = json.loads(output.read_text(encoding="utf-8"))
                rows = [row for values in spec["datasets"].values() for row in values]
                diagonals = {row["home_team"]: row["display_text"] for row in rows if row["is_diagonal"]}
                self.assertEqual(diagonals, {"Club A": "+15", "Club B": "-5", "Club C": "-10"})
                latest = next(row for row in rows if row.get("match_id") == "second")
                self.assertEqual(latest["display_text"], "17-7")
                self.assertEqual(latest["result"], "Home Win")
                unplayed = next(row for row in rows if row.get("match_id") == "unplayed")
                self.assertEqual(unplayed["result"], "To be played")
                self.assertEqual(unplayed["display_text"], "")
            finally:
                backend.close()

    def test_returners_skip_walkovers_but_not_missing_lineups(self):
        for intervening_score, expected_previous, expected_retention in [
            (["WO", ""], "first", 1),
            (["", "WO"], "first", 1),
            ([12, 7], "intervening", None),
        ]:
            with self.subTest(score=intervening_score), tempfile.TemporaryDirectory() as temp_dir:
                first = {
                    "match_id": "first",
                    "season": "2024-2025",
                    "league": "Counties 2 Sussex",
                    "tracked_squad": "1st",
                    "date": "2024-09-07",
                    "teams": ["Lewes", "Horsham II"],
                    "score": [24, 17],
                    "players": [{"1": "Home Forward", "9": "Home Back"}, {"1": "Away Forward", "9": "Away Back"}],
                }
                matches = [
                    first,
                    {**first, "match_id": "intervening", "date": "2024-09-14", "score": intervening_score, "players": [{}, {}]},
                    {**first, "match_id": "walkover", "date": "2024-09-21", "score": ["", "WO"], "players": [{}, {}]},
                    {
                        **first,
                        "match_id": "after",
                        "date": "2024-09-28",
                        "players": [{"1": "Home Forward", "9": "New Home Back"}, {"1": "Away Forward", "9": "New Away Back"}],
                    },
                    {**first, "match_id": "next-season", "season": "2025-2026", "date": "2025-09-06"},
                ]
                games = build_rfu_games_dataframe(matches=matches)
                appearances = build_rfu_player_appearances_dataframe(matches=matches, games_df=games)
                after = appearances[appearances["match_id"] == "after"]
                self.assertEqual(set(after["previous_match_id"]), {expected_previous})
                if expected_retention is None:
                    self.assertTrue(after["played_previous_game"].isna().all())
                else:
                    self.assertEqual(int(after["played_previous_game"].sum()), 2)
                self.assertTrue(
                    appearances.loc[appearances["match_id"] == "next-season", "previous_match_id"].isna().all()
                )

                backend = BackendDatabase(
                    BackendConfig(
                        db_path=str(Path(temp_dir) / "test.duckdb"),
                        export_dir=str(Path(temp_dir) / "exports"),
                    )
                )
                try:
                    backend.reset_schema()
                    backend._insert("games_rfu", games)
                    backend._insert("player_appearances_rfu", appearances)
                    backend.create_views()
                    pointers = backend.query(
                        "SELECT previous_match_id FROM v_rfu_team_games WHERE match_id = ?",
                        ["after"],
                    )
                    self.assertEqual(pointers["previous_match_id"].tolist(), [expected_previous] * 2)
                    retention = backend.query(
                        "SELECT team, average_retention, game_pairs FROM v_rfu_average_retention WHERE unit = ?",
                        ["Total"],
                    )
                    if expected_retention is None:
                        self.assertTrue(retention.empty)
                    else:
                        self.assertEqual(set(retention["team"]), {"Lewes", "Horsham II"})
                        self.assertEqual(retention["average_retention"].tolist(), [expected_retention] * 2)
                        self.assertEqual(retention["game_pairs"].tolist(), [1, 1])
                    self.assertEqual(backend.query("SELECT COUNT(*) AS n FROM games_rfu").iloc[0]["n"], 5)
                finally:
                    backend.close()

    def test_score_parser_does_not_treat_kickoff_time_as_score(self):
        self.assertEqual(_parse_score_text("15:00"), [None, None])
        self.assertEqual(_parse_score_text("14:00"), [None, None])
        self.assertEqual(_parse_score_text("15:00 - 0"), [None, None])
        self.assertEqual(_parse_score_text("15:00 - 14:00"), [None, None])
        self.assertEqual(_parse_score_text("15 - 0"), [15, 0])

    def test_empty_refresh_persists_clearing_future_placeholder_scores(self):
        future_date = (pd.Timestamp.today().normalize() + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
        past_date = (pd.Timestamp.today().normalize() - pd.Timedelta(days=1)).strftime("%Y-%m-%d")
        with tempfile.TemporaryDirectory() as temp_dir:
            matches_path = Path(temp_dir) / "matches.json"
            matches_path.write_text(
                json.dumps(
                    [
                        {"match_id": "future", "date": future_date, "score": [15, 0]},
                        {"match_id": "past", "date": past_date, "score": [15, 0]},
                    ]
                ),
                encoding="utf-8",
            )

            update_consolidated_file([], str(matches_path))
            stored = {row["match_id"]: row for row in load_consolidated_matches(str(matches_path))}

            self.assertEqual(stored["future"]["score"], [None, None])
            self.assertEqual(stored["past"]["score"], [15, 0])

    def test_get_url_can_query_division_without_eg_team_filter(self):
        team_url = get_url(2, "2026/27", LEAGUE_HISTORY)
        league_url = get_url(2, "2026/27", LEAGUE_HISTORY, include_team=False)

        self.assertIn("division=76490", league_url)
        self.assertIn("team=7135", team_url)
        self.assertNotIn("team=", league_url)

    @patch("python.league_data.requests.get")
    def test_results_page_returns_all_division_fixtures_with_squad_context(self, request_get):
        request_get.return_value = Mock(
            text='''
                <div class="dataContainer cardContainer_Saturday,12Sep2026">
                    <a href="/fixtures-and-results/match-centre-community?matchId=12345">Match</a>
                    <div class="coh-style-hometeam"><a>Club A</a></div>
                    <div class="coh-style-away-team"><a>Club B</a></div>
                    <div class="fnr-scores">
                        <a class="coh-style-numeric-score">24</a>
                        <a class="coh-style-numeric-right">17</a>
                    </div>
                </div>
            '''
        )

        rows = fetch_matches_from_results_page(
            squad=2,
            season="2026/27",
            league_history_df=LEAGUE_HISTORY,
            include_all_teams=True,
        )

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["teams"], ["Club A", "Club B"])
        self.assertEqual(rows[0]["score"], [24, 17])
        self.assertEqual(rows[0]["tracked_squad"], "2nd")
        self.assertNotIn("team=7135", request_get.call_args.args[0])

    @patch("python.league_data.requests.get")
    def test_results_page_discards_future_placeholder_score(self, request_get):
        future_date = pd.Timestamp.today().normalize() + pd.Timedelta(days=1)
        card_date = future_date.strftime("%A,%d%b%Y")
        request_get.return_value = Mock(
            text=f'''
                <div class="dataContainer cardContainer_{card_date}">
                    <a href="/fixtures-and-results/match-centre-community?matchId=12347">Match</a>
                    <div class="coh-style-hometeam"><a>Club A</a></div>
                    <div class="coh-style-away-team"><a>Club B</a></div>
                    <div class="fnr-scores">
                        <a class="coh-style-numeric-score">15</a>
                        <a class="coh-style-numeric-right">0</a>
                    </div>
                </div>
            '''
        )

        rows = fetch_matches_from_results_page(
            squad=2,
            season="2026/27",
            league_history_df=LEAGUE_HISTORY,
            include_all_teams=True,
        )

        self.assertEqual(rows[0]["score"], [None, None])

    @patch("builtins.open", new_callable=mock_open)
    @patch("python.league_data.time.sleep")
    @patch("python.league_data.get_players", return_value=[{"9": "Home Player"}, {"12": "Away Player"}])
    @patch("python.league_data.requests.get")
    def test_match_centre_extracts_both_lineups_for_second_xv_division(
        self, request_get, get_players, _sleep, _open
    ):
        request_get.return_value = Mock(
            text='''
                <div class="c042-match-score">24 - 17</div>
                <div id="c042-event-date">Saturday 12 September 2026</div>
                <div id="c042-event-champion">Counties 3 Sussex</div>
                <div class="c042-team-name">Club A</div>
                <div class="c042-team-name">Club B</div>
            '''
        )

        match = fetch_match_data("12345", tracked_squad=2)

        self.assertEqual(match["tracked_squad"], "2nd")
        self.assertEqual(match["players"], [{"9": "Home Player"}, {"12": "Away Player"}])
        get_players.assert_called_once()

    @patch("python.league_data.time.sleep")
    @patch("python.league_data.fetch_match_data")
    @patch("python.league_data.fetch_matches_from_results_page")
    def test_refresh_persists_results_and_both_teams_lineups(
        self, fetch_summaries, fetch_match, _sleep
    ):
        with tempfile.TemporaryDirectory() as temp_dir:
            matches_path = Path(temp_dir) / "matches.json"
            played_summary = {
                "match_id": "12345",
                "season": "2026-2027",
                "league": "Counties 3 Sussex",
                "tracked_squad": "2nd",
                "date": "2026-09-12",
                "teams": ["Club A", "Club B"],
                "score": [24, 17],
                "players": [{}, {}],
            }
            upcoming_summary = {
                **played_summary,
                "match_id": "12346",
                "date": (pd.Timestamp.today().normalize() + pd.Timedelta(days=1)).strftime("%Y-%m-%d"),
                "score": [15, 0],
            }
            fetch_summaries.return_value = [played_summary, upcoming_summary]
            fetch_match.return_value = {
                **played_summary,
                "players": [{"9": "Home Scrumhalf"}, {"12": "Away Centre"}],
            }

            update_league_wide_data(
                squad=2,
                season="2026/27",
                consolidated_file=str(matches_path),
                league_history_df=LEAGUE_HISTORY,
            )

            stored = load_consolidated_matches(str(matches_path))
            games = build_rfu_games_dataframe(matches=stored)
            appearances = build_rfu_player_appearances_dataframe(matches=stored, games_df=games)

            self.assertEqual(len(stored), 2)
            self.assertEqual(fetch_match.call_count, 1)
            self.assertEqual(set(games["tracked_squad"]), {"2nd"})
            self.assertEqual(set(appearances["team"]), {"Club A", "Club B"})
            self.assertEqual(set(appearances["player"]), {"Home Scrumhalf", "Away Centre"})
            future_stored = next(match for match in stored if match["match_id"] == "12346")
            self.assertEqual(future_stored["score"], [None, None])

    def test_future_placeholder_score_is_classified_as_unplayed(self):
        future_match = {
            "home_team": "Club A",
            "away_team": "Club B",
            "date": pd.Timestamp.today().normalize() + pd.Timedelta(days=1),
            "home_score": 15,
            "away_score": 0,
            "home_walkover": False,
            "away_walkover": False,
        }

        self.assertTrue(_is_future_unplayed_fixture(future_match))
        self.assertEqual(_derive_league_result(future_match), "To be played")

    def test_past_walkover_is_classified_as_a_completed_result(self):
        past_date = pd.Timestamp.today().normalize() - pd.Timedelta(days=1)
        away_walkover = {
            "home_team": "Club A",
            "away_team": "Club B",
            "date": past_date,
            "home_score": None,
            "away_score": None,
            "home_walkover": False,
            "away_walkover": True,
        }
        home_walkover = {
            **away_walkover,
            "home_walkover": True,
            "away_walkover": False,
        }

        self.assertFalse(_is_future_unplayed_fixture(away_walkover))
        self.assertEqual(_derive_league_result(away_walkover), "Away Win")
        self.assertFalse(_is_future_unplayed_fixture(home_walkover))
        self.assertEqual(_derive_league_result(home_walkover), "Home Win")

    @patch("python.rfu_team_data.fetch_league_table_for_season", return_value=[])
    def test_failed_table_refresh_preserves_existing_seasons(self, _fetch_table):
        with tempfile.TemporaryDirectory() as temp_dir:
            output_file = Path(temp_dir) / "league_tables.json"
            existing = {
                "seasons": ["2025/26", "2026/27"],
                "2025/26": {"1": {"squad": "1st Team", "division": "Old League", "tables": []}},
                "2026/27": {"1": {"squad": "1st Team", "division": "Counties 2 Sussex", "tables": [{"team": "East Grinstead"}] }},
            }
            output_file.write_text(json.dumps(existing), encoding="utf-8")

            result = build_league_tables_json(
                output_file=str(output_file),
                league_history_df=pd.DataFrame(
                    [
                        {
                            "season": "2026/27",
                            "squad": "1st",
                            "league": "Counties 2 Sussex",
                            "competition_id": 261,
                            "division_id": 75873,
                        }
                    ]
                ),
                seasons=["2026/27"],
                squads=[1],
            )

            expected = {**existing, "seasons": ["2026/27", "2025/26"]}
            self.assertEqual(result, expected)
            self.assertEqual(json.loads(output_file.read_text(encoding="utf-8")), expected)

    @patch("python.league_data.build_league_tables_json")
    @patch("python.league_data.load_consolidated_matches", return_value=[])
    @patch("python.league_data.update_league_data", return_value=([], []))
    @patch("python.league_data.get_active_season_squad_pairs", return_value=[("2026/27", 1)])
    def test_multi_update_scopes_table_refresh_to_requested_season_and_squad(
        self, _get_pairs, _update_league, _load_matches, build_tables
    ):
        update_multiple_seasons_and_squads(
            seasons=["2026/27"],
            squads=[1],
            consolidated_file="unused.json",
            league_history_df=LEAGUE_HISTORY,
        )

        self.assertEqual(build_tables.call_args.kwargs["seasons"], ["2026/27"])
        self.assertEqual(build_tables.call_args.kwargs["squads"], [1])
        self.assertTrue(build_tables.call_args.kwargs["preserve_existing"])

    def test_opposition_lineups_do_not_enter_canonical_eg_appearances(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            backend = BackendDatabase(
                BackendConfig(
                    db_path=str(Path(temp_dir) / "test.duckdb"),
                    export_dir=str(Path(temp_dir) / "exports"),
                )
            )
            try:
                raw_appearances = pd.DataFrame(
                    [
                        {
                            "team": "East Grinstead",
                            "opposition": "Club B",
                            "tracked_squad": "2nd",
                            "match_id": "12345",
                            "date": "2026-09-12",
                            "season": "2026/27",
                            "player": "EG Player",
                            "shirt_number": 9,
                            "unit": "Backs",
                            "is_starter": True,
                        },
                        {
                            "team": "Club B",
                            "opposition": "East Grinstead",
                            "tracked_squad": "2nd",
                            "match_id": "12345",
                            "date": "2026-09-12",
                            "season": "2026/27",
                            "player": "Opponent Player",
                            "shirt_number": 12,
                            "unit": "Backs",
                            "is_starter": True,
                        },
                    ]
                )

                canonical = backend._build_canonical_appearances_from_rfu(raw_appearances)
                self.assertEqual(canonical["player"].tolist(), ["EG Player"])
            finally:
                backend.close()


if __name__ == "__main__":
    unittest.main()