import unittest
import json
import tempfile
from datetime import date
from pathlib import Path
from unittest.mock import patch

import duckdb
import requests

from python.rfu_club_history import (
    build_player_summary,
    build_tables,
    export_tables,
    fetch_match_lineups,
    parse_match_lineups,
    parse_team_leagues,
    league_level,
    is_league_competition,
    export_dashboard,
    update_history,
)
from python.rfu_team_data import _extract_match_row, fetch_team_results_for_season
from bs4 import BeautifulSoup


class ClubHistoryTests(unittest.TestCase):
    def test_historic_league_levels_and_cup_exclusions(self):
        for name, expected in (
            ("Harvey's Olympia Sussex 3 East", 11), ("Sussex Div. 3 East", 11), ("Sussex 3 'Forwards Choice'", 11),
            ("Harvey's Wharf IPA Sussex 2 Premier", 10), ("Sussex 2 Reserves 'Olympia Ale'", 10),
            ("Sussex Spitfire 1", 9), ("Harvey's of Sussex 1 Final Standings", 9),
            ("Harvey's of Sussex Division 1A", 9), ("London 4 South East", 9),
            ("Shepherd Neame Kent 1 Final Standings", 9), ("Kent 1", 9), ("Kent 2", 10),
            ("London & SE Premier", 5), ("London & South East Premier", 5),
            ("National League 3 London & SE", 5), ("National League Three South", 5),
        ):
            with self.subTest(name=name):
                self.assertEqual(league_level(name), expected)
        for name in ("Counties 2 Championship - Quarter Finals", "Surrey Championship 2026-2027",
                     "Sussex 3 Championship", "Regional 2 Knockout Stages", "London Play Offs",
                     "Division 3 play-offs", "Sussex 1 Semi-Final", "Sussex 2 Final", "Sussex Friendlies"):
            with self.subTest(name=name):
                self.assertFalse(is_league_competition(name))
                self.assertIsNone(league_level(name))
        self.assertTrue(is_league_competition("London 1 South Final Standings"))
        self.assertIsNone(league_level("Division 1"))

    def test_offline_export_reclassifies_cached_leagues_and_removes_cups(self):
        with tempfile.TemporaryDirectory() as directory:
            cache_dir = Path(directory) / "cache"
            cache_dir.mkdir()
            row = {"team_name": "Ditchling", "team_id": 6541, "season": "2025-2026",
                   "league_name": "Harvey's of Sussex 1 Final Standings", "league_level": None,
                   "position": 3, "is_final": True}
            (cache_dir / "state.json").write_text(json.dumps({
                "fixtures": {"6541": []}, "details": {}, "updated": {},
                "leagues": {"6541:2025-2026": [row, {**row, "league_name": "Counties 2 Championship - Quarter Finals"}]},
            }))
            update_history(teams={"Ditchling": 6541}, output_dir=Path(directory), offline=True)
            rows = json.loads((Path(directory) / "team_seasons.json").read_text())
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["league_level"], 9)
            self.assertEqual(rows[0]["league_name"], "Harvey's of Sussex 1 Final Standings")

    def test_dashboard_excludes_women_but_includes_both_east_grinstead_mens_squads(self):
        teams = {"East Grinstead": 7134, "East Grinstead II": 7136, "East Grinstead Women": 7139}
        fixture = {"match_id": "1", "season": "2026-2027", "date": "2026-11-20",
                   "competition": "League", "home_score": "24", "away_score": "12"}
        fixtures = {str(identifier): [{**fixture, "match_id": str(identifier)}] for identifier in teams.values()}
        games = [{"match_id": str(identifier), "team_id": identifier, "season": "2026-2027", "status": "played"}
                 for identifier in teams.values()]
        players = [{"match_id": str(identifier), "team_id": identifier, "team_name": name,
                    "season": "2026-2027", "date": "2026-11-20", "player_name": "A Player", "position": "1"}
                   for name, identifier in teams.items()]
        with tempfile.TemporaryDirectory() as directory:
            export_dashboard(Path(directory), fixtures, games, players, teams, [], date(2026, 11, 27))
            data = json.loads((Path(directory) / "dashboard.json").read_text())
            self.assertEqual({row["team_id"] for row in data["teams"]}, {7134, 7136})
            self.assertEqual({row["team_id"] for row in data["player_seasons"]}, {7134, 7136})
            self.assertEqual(data["club_totals"][0]["players_used"], 1)

    @patch("python.rfu_club_history.fetch_team_leagues")
    @patch("python.rfu_club_history.fetch_match_lineups")
    @patch("python.rfu_club_history.fetch_team_results_for_season")
    def test_leagues_only_caches_final_seasons_and_refreshes_current(self, fetch_fixtures, fetch_details, fetch_leagues):
        def standings(team_name, team_id, season, today):
            return [{"team_name": team_name, "team_id": team_id, "season": season,
                     "league_name": "Counties 2 Sussex", "league_level": 8, "position": 5,
                     "is_final": season == "2025-2026", "played": 18, "points": 56,
                     "source_url": "https://www.englandrugby.com", "checked_date": today.isoformat()}]
        fetch_leagues.side_effect = standings
        with tempfile.TemporaryDirectory() as directory:
            options = dict(teams={"Ditchling": 6541}, start_year=2025, end_year=2026,
                           output_dir=Path(directory), delay_seconds=0, today=date(2026, 11, 26), leagues_only=True)
            update_history(**options)
            update_history(**options)
            self.assertEqual([call.args[2] for call in fetch_leagues.call_args_list],
                             ["2025-2026", "2026-2027", "2026-2027"])
            fetch_fixtures.assert_not_called()
            fetch_details.assert_not_called()
            with duckdb.connect(str(Path(directory) / "history.duckdb"), read_only=True) as connection:
                self.assertEqual(connection.execute("SELECT COUNT(*), MIN(position) FROM team_seasons").fetchone(), (2, 5))

    def test_dashboard_deduplicates_slots_and_keeps_club_squad_metadata(self):
        fixture = {"match_id": "1", "season": "2026-2027", "date": "2026-11-20",
                   "competition": "Counties 2 Sussex", "home_score": "24", "away_score": "12"}
        game = {"match_id": "1", "team_id": 10450, "season": "2026-2027", "status": "played"}
        player = {"match_id": "1", "team_id": 10450, "team_name": "Horsham II", "season": "2026-2027",
                  "date": "2026-11-20", "player_name": "A Player", "position": "1"}
        with tempfile.TemporaryDirectory() as directory:
            export_dashboard(Path(directory), {"10450": [fixture]}, [game],
                             [player, {**player, "position": "3"},
                              {**player, "position": "S1", "player_name": "a player"},
                              {**player, "position": "S2"}],
                             {"Horsham II": 10450}, [], date(2026, 11, 26))
            data = json.loads((Path(directory) / "dashboard.json").read_text())
            self.assertEqual(data["teams"][0]["club_name"], "Horsham")
            self.assertEqual(data["teams"][0]["squad"], "2nd XV")
            self.assertEqual(data["club_seasons"][0]["players_used"], 1)
            self.assertEqual(data["player_seasons"][0]["appearances"], 1)
            self.assertEqual(data["player_seasons"][0]["starts"], 1)
            self.assertEqual(data["player_seasons"][0]["positions"], {"prop": 1, "substitute": 1})
            self.assertEqual(data["club_totals"][0]["players_used"], 1)

    @patch("python.rfu_club_history.TEAMS_OF_INTEREST", {"Ditchling": 6541, "Visitors": 123})
    def test_single_team_update_preserves_other_cached_teams_in_exports(self):
        fixture = {"match_id": "1", "season": "2026-2027", "date": "2026-11-20",
                   "competition": "League", "home_team": "Ditchling", "away_team": "Visitors",
                   "home_team_id": 6541, "away_team_id": 123, "home_score": "24", "away_score": "12"}
        with tempfile.TemporaryDirectory() as directory:
            cache_dir = Path(directory) / "cache"
            cache_dir.mkdir()
            (cache_dir / "state.json").write_text(json.dumps({
                "fixtures": {"6541": [fixture]}, "updated": {},
                "details": {"1": {"lineups": {"Ditchling": {"1": "A Player"}, "Visitors": {"1": "B Player"}}}},
            }))
            games, _ = update_history(teams={"Ditchling": 6541}, start_year=2026, end_year=2026,
                                      output_dir=Path(directory), offline=True, today=date(2026, 11, 26))
            self.assertEqual({game["team_name"] for game in games}, {"Ditchling", "Visitors"})

    def test_league_fragments_match_team_id_and_keep_current_rank_provisional(self):
        html = '<div class="coh-style-league-table"><span class="league-name">Counties 2 Sussex</span>'
        for identifier, rank, name in ((123, 1, "Visitors"), (10450, 5, "Historic name")):
            html += ('<table><thead><tr><th>#</th><th>TEAM</th><th>P</th><th>Pts</th></tr></thead>'
                     f'<tbody><tr><td>{rank}</td><td><a href="?team={identifier}">{name}</a></td>'
                     '<td>18</td><td>56</td></tr></tbody></table>')
        html += '</div>'
        rows = parse_team_leagues(html, "Horsham II", 10450, "2025-2026", date(2026, 11, 26))
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["team_name"], rows[0]["position"], rows[0]["league_level"]), ("Horsham II", 5, 8))
        self.assertTrue(rows[0]["is_final"])
        self.assertFalse(parse_team_leagues(html, "Horsham II", 10450, "2026-2027", date(2026, 11, 26))[0]["is_final"])
        self.assertIsNone(league_level("Women's Counties 2"))
        self.assertIsNone(league_level("Unclassified competition"))

    @patch("python.rfu_club_history.requests.get")
    def test_verification_challenge_is_not_parsed_or_cached_as_an_empty_lineup(self, request_get):
        for http_status in (202, 200):
            with self.subTest(http_status=http_status):
                response = requests.Response()
                response.status_code = http_status
                response._content = b"JavaScript is disabled. We need to verify that you're not a robot."
                request_get.return_value = response
                with self.assertRaisesRegex(requests.HTTPError, "verification challenge for match 64706"):
                    fetch_match_lineups("64706")

    @patch("python.rfu_club_history.fetch_team_results_for_season")
    @patch("python.rfu_club_history.requests.get")
    def test_verification_challenge_does_not_advance_ingestion_state(self, request_get, fetch_fixtures):
        fetch_fixtures.return_value = [{"match_id": "64706", "season": "2003-2004", "date": "2003-09-13",
                                       "home_team": "Hastings & Bexhill", "away_team": "Visitors",
                                       "home_team_id": 9653, "away_team_id": 123}]
        response = requests.Response()
        response.status_code = 202
        response._content = b"We need to verify that you're not a robot."
        request_get.return_value = response
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(requests.HTTPError):
                update_history(teams={"Hastings & Bexhill": 9653}, start_year=2003, end_year=2003,
                               output_dir=Path(directory), delay_seconds=0, today=date(2026, 11, 25))
            state = json.loads((Path(directory) / "cache" / "state.json").read_text())
            self.assertNotIn("64706", state["details"])
            self.assertNotIn("9653", state["updated"])

    def test_fixture_and_match_headers_capture_team_ids_without_name_assumptions(self):
        card = BeautifulSoup(
            '<div><a class="coh-style-right-comp-name fnr-align-right c065-link" '
            'href="/fixtures-and-results/search-results?team=10450">Historic Name</a>'
            '<a class="coh-style-right-comp-name fnr-align-left c065-link" '
            'href="/fixtures-and-results/search-results?team=123">Visitors</a></div>',
            "html.parser",
        ).div
        row = _extract_match_row(card, "2023-2024")
        self.assertEqual((row["home_team_id"], row["away_team_id"]), (10450, 123))
        detail = parse_match_lineups(
            '<a href="/fixtures-and-results/search-results?team=10450">'
            '<span class="c042-team-name">Historic Name</span></a>'
            '<a href="/fixtures-and-results/search-results?team=123">'
            '<span class="c042-team-name">Visitors</span></a>'
        )
        self.assertEqual(detail["team_ids"], {"Historic Name": "10450", "Visitors": "123"})

    def test_explicit_team_ids_override_configured_names(self):
        fixture = {"match_id": "ids", "season": "2026-2027", "date": "2026-11-20",
                   "competition": "League", "home_team": "Horsham II", "away_team": "Different Name",
                   "home_team_id": 999, "away_team_id": 10450, "home_score": "24", "away_score": "12"}
        detail = {"lineups": {"Horsham II": {"1": "Opposition Player"}, "Different Name": {"1": "Tracked Player"}}}
        games, players = build_tables({"10450": [fixture]}, {"ids": detail},
                                     {"Horsham II": 10450}, date(2026, 11, 25))
        self.assertEqual(games[0]["home_away"], "Away")
        self.assertEqual(players[0]["player_name"], "Tracked Player")

    @patch("python.rfu_club_history.fetch_match_lineups")
    @patch("python.rfu_club_history.fetch_team_results_for_season")
    def test_old_fixture_id_migration_reuses_cached_lineups(self, fetch_fixtures, fetch_details):
        fixture = {"match_id": "migration", "season": "2023-2024", "date": "2023-11-20",
                   "competition": "League", "home_team": "Historic Name", "away_team": "Visitors",
                   "home_score": "24", "away_score": "12"}
        fetch_fixtures.return_value = [{**fixture, "home_team_id": 10450, "away_team_id": 123}]
        with tempfile.TemporaryDirectory() as directory:
            cache_dir = Path(directory) / "cache"
            cache_dir.mkdir()
            state = {"fixtures": {"10450": [fixture]},
                     "details": {"migration": {"lineups": {"Historic Name": {"1": "A Player"}}}},
                     "updated": {"10450": "2026-11-24"}, "scanned_seasons": {"10450": ["2023-2024"]}}
            (cache_dir / "state.json").write_text(json.dumps(state))
            options = dict(teams={"Horsham II": 10450}, start_year=2023, end_year=2023,
                           output_dir=Path(directory), delay_seconds=0, today=date(2026, 11, 25))
            games, _ = update_history(**options)
            self.assertEqual(games[0]["team_name"], "Horsham II")
            fetch_details.assert_not_called()
            fetch_fixtures.assert_called_once()
            fetch_fixtures.reset_mock()
            update_history(**options)
            fetch_fixtures.assert_not_called()

    def test_player_summary_counts_distinct_games_and_combines_position_groups(self):
        base = {"player_name": "A Player", "team_name": "Ditchling", "team_id": 6541,
                "match_id": "first", "season": "2025-2026", "date": "2025-10-01", "position": "1"}
        rows = [base, base.copy(), {**base, "position": "S1"}, {**base, "position": "3"},
                {**base, "match_id": "second", "position": "3"},
                {**base, "match_id": "third", "season": "2026-2027", "date": "2026-10-01", "position": "2"},
                {**base, "match_id": "fourth", "position": "S2"},
                {**base, "team_name": "Visitors", "team_id": 123, "position": "15"},
                {**base, "player_name": "Bench Player", "position": "S1"},
                {**base, "player_name": "Tied Player", "position": "2"},
                {**base, "player_name": "Tied Player", "match_id": "second", "position": "1"}]
        summaries = {(row["player_name"], row["team_name"]): row for row in build_player_summary(rows)}
        self.assertEqual(summaries[("A Player", "Ditchling")], {
            "player_name": "A Player", "team_name": "Ditchling", "debut_date": "2025-10-01",
            "number_of_seasons": 2, "number_of_appearances": 4, "number_of_starts": 3,
            "most_frequent_position": "prop",
        })
        self.assertEqual(summaries[("A Player", "Visitors")]["most_frequent_position"], "full back")
        self.assertIsNone(summaries[("Bench Player", "Ditchling")]["most_frequent_position"])
        self.assertEqual(summaries[("Bench Player", "Ditchling")]["number_of_starts"], 0)
        self.assertEqual(summaries[("Tied Player", "Ditchling")]["most_frequent_position"], "prop")
        self.assertEqual(build_player_summary([]), [])

    @patch("python.rfu_team_data.requests.get", side_effect=requests.Timeout("timeout"))
    def test_strict_fixture_fetch_raises_on_failure(self, request_get):
        with self.assertRaises(requests.Timeout):
            fetch_team_results_for_season(6541, "2026-2027", strict=True)

    @patch("python.rfu_team_data.requests.get", side_effect=requests.Timeout("timeout"))
    def test_legacy_fixture_fetch_still_returns_empty_on_failure(self, request_get):
        self.assertEqual(fetch_team_results_for_season(6541, "2026-2027"), [])

    def test_lineups_keep_nested_names_and_shared_players_aligned(self):
        html = '<span class="c042-team-name">Ditchling</span><span class="c042-team-name">Visitors</span>'
        for team in ("Ditchling", "Visitors"):
            html += f'<div class="c085-lineup-table-content"><a class="c085-lineup-table-team-title-text">{team}</a>'
            for position, name in (("15", "Shared Player"), ("S1", f"{team} Sub")):
                html += f'<div class="c085-lineup-table-player"><div class="c085-lineup-table-player-number">{position}</div><div class="c085-lineup-table-player-name-text"><a class="c085-lineup-table-player-name-text">{name}</a></div></div>'
            html += '</div>'
        details = parse_match_lineups(html)
        self.assertEqual(details["lineups"]["Visitors"], {"15": "Shared Player", "S1": "Visitors Sub"})
        self.assertEqual(details["lineups"]["Ditchling"]["S1"], "Ditchling Sub")

    def test_games_require_a_recorded_tracked_team_lineup(self):
        fixture = {"match_id": "recorded", "season": "2026-2027", "date": "2026-10-01",
                   "competition": "League", "home_team": "Ditchling", "away_team": "Visitors",
                   "home_score": "24", "away_score": "12"}
        rows = [{**fixture, "match_id": identifier} for identifier in
                ("recorded", "missing", "empty", "opposition-only")]
        details = {
            "recorded": {"lineups": {"Ditchling": {"S1": "A Sub"}}},
            "empty": {"lineups": {"Ditchling": {}}},
            "opposition-only": {"lineups": {"Visitors": {"1": "Away Player"}}},
        }
        games, players = build_tables({"6541": rows}, details, {"Ditchling": 6541}, date(2026, 11, 24))
        self.assertEqual([game["match_id"] for game in games], ["recorded"])
        self.assertTrue(games[0]["lineup_available"])
        self.assertEqual([player["player_name"] for player in players], ["A Sub"])

    def test_empty_historic_alias_lineup_is_excluded_before_team_alignment(self):
        fixture = {"match_id": "1073715", "season": "2023-2024", "date": "2023-09-16",
                   "competition": "London Counties & South Coast Premiership",
                   "home_team": "Horsham Lions (2nd XV)", "away_team": "To be arranged 7",
                   "home_score": None, "away_score": None}
        detail = {"teams": [fixture["home_team"], fixture["away_team"]], "team_ids": {},
                  "lineups": {fixture["home_team"]: {}, fixture["away_team"]: {}}}
        self.assertEqual(build_tables({"10450": [fixture]}, {"1073715": detail},
                                      {"Horsham II": 10450}, date(2026, 11, 25)), ([], []))
        fixture["home_team"] = "Horsham"
        detail["lineups"]["Horsham II"] = {"1": "A Player"}
        with self.assertRaisesRegex(ValueError, "cannot be aligned"):
            build_tables({"10450": [fixture]}, {"1073715": detail},
                         {"Horsham II": 10450}, date(2026, 11, 25))

    def test_team_ids_match_any_published_name_with_canonical_output_name(self):
        for side in ("Home", "Away"):
            with self.subTest(side=side):
                fixture = {"match_id": "historic", "season": "2023-2024", "date": "2023-09-16",
                           "competition": "League", "home_team": "Visitors", "away_team": "Visitors",
                           "home_score": "24", "away_score": "12"}
                fixture["home_team" if side == "Home" else "away_team"] = "Horsham Lions (2nd XV)"
                fixture["home_team_id" if side == "Home" else "away_team_id"] = 10450
                fixture["away_team_id" if side == "Home" else "home_team_id"] = 123
                detail = {"lineups": {" horsham  lions (2nd XV) ": {"1": "A Player"},
                                      "Visitors": {"1": "Away Player"}}}
                games, players = build_tables({"10450": [fixture]}, {"historic": detail},
                                             {"Horsham II": 10450}, date(2026, 11, 25))
                self.assertEqual(games[0]["team_name"], "Horsham II")
                self.assertEqual(games[0]["home_away"], side)
                self.assertEqual(games[0]["PF"], 24 if side == "Home" else 12)
                self.assertEqual(players[0]["team_name"], "Horsham II")
                self.assertEqual(players[0]["player_name"], "A Player")
                detail["lineups"] = {"Horsham II": {"1": "A Player"}}
                self.assertEqual(len(build_tables({"10450": [fixture]}, {"historic": detail},
                                                 {"Horsham II": 10450}, date(2026, 11, 25))[0]), 1)
                fixture["home_team" if side == "Home" else "away_team"] = "Entirely Different RFU Name"
                detail["lineups"] = {"Entirely Different RFU Name": {"1": "A Player"}}
                games, players = build_tables({"10450": [fixture]}, {"historic": detail},
                                             {"Horsham II": 10450}, date(2026, 11, 25))
                self.assertEqual(games[0]["team_name"], "Horsham II")
                self.assertEqual(players[0]["team_name"], "Horsham II")

    @patch("python.rfu_club_history.fetch_match_lineups")
    @patch("python.rfu_club_history.fetch_team_results_for_season")
    def test_recent_cached_alias_lineup_is_refreshed_not_treated_as_empty(self, fetch_fixtures, fetch_details):
        fixture = {"match_id": "alias", "season": "2026-2027", "date": "2026-11-20",
                   "competition": "League", "home_team": "Horsham Lions (2nd XV)", "away_team": "Visitors",
                   "home_team_id": 10450, "away_team_id": 123,
                   "home_score": "24", "away_score": "12"}
        fetch_fixtures.return_value = [fixture]
        fetch_details.return_value = {"lineups": {"Horsham Lions (2nd XV)": {"1": "A Player"}}}
        with tempfile.TemporaryDirectory() as directory:
            options = dict(teams={"Horsham II": 10450}, start_year=2026, end_year=2026,
                           output_dir=Path(directory), delay_seconds=0, today=date(2026, 11, 25))
            update_history(**options)
            fetch_details.reset_mock()
            update_history(**options)
            fetch_details.assert_called_once_with("alias")

    def test_game_orientation_walkovers_placeholders_and_database(self):
        fixture = {"match_id": "1", "season": "2026-2027", "date": "2026-10-01", "competition": "League",
                   "home_team": "Visitors", "away_team": "Ditchling", "home_score": "12", "away_score": "24"}
        rows = [fixture, {**fixture, "match_id": "2", "away_score": "WO"},
                {**fixture, "match_id": "3", "date": "2026-12-01"}]
        detail = {"lineups": {"Ditchling": {"1": "A Player", "15": "Name withheld", "S5": "A Sub"}}}
        games, players = build_tables({"6541": rows}, {"1": detail, "2": detail}, {"Ditchling": 6541}, date(2026, 11, 24))
        self.assertEqual(len(games), 2)
        self.assertEqual((games[0]["home_away"], games[0]["PF"], games[0]["PA"]), ("Away", 24, 12))
        self.assertIsNone(games[1]["PF"])
        self.assertEqual([row["position"] for row in players], ["1", "S5"])
        with tempfile.TemporaryDirectory() as directory:
            export_tables(Path(directory), games, players)
            with duckdb.connect(str(Path(directory) / "history.duckdb"), read_only=True) as connection:
                self.assertEqual(connection.execute('SELECT "S5", PF, typeof(date) FROM games WHERE match_id = ?', ["1"]).fetchone(), ("A Sub", 24, "DATE"))
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM player_appearances").fetchone()[0], 2)
                self.assertEqual(connection.execute(
                    "SELECT number_of_appearances, number_of_starts, most_frequent_position, typeof(debut_date) "
                    "FROM player_summary WHERE player_name = ?", ["A Player"]
                ).fetchone(), (1, 1, "prop", "DATE"))
            summary_json = json.loads((Path(directory) / "player_summary.json").read_text())
            self.assertEqual(len(summary_json), 2)
            self.assertEqual(summary_json[0]["debut_date"], "2026-10-01")
            self.assertTrue((Path(directory) / "player_summary.csv").exists())
            export_tables(Path(directory), [], [])
            with duckdb.connect(str(Path(directory) / "history.duckdb"), read_only=True) as connection:
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM games").fetchone()[0], 0)
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM player_summary").fetchone()[0], 0)

    @patch("python.rfu_club_history.fetch_match_lineups")
    @patch("python.rfu_club_history.fetch_team_results_for_season")
    def test_incremental_refresh_skips_past_empty_lineups_and_preserves_history(self, fetch_fixtures, fetch_details):
        old = {"match_id": "old", "season": "2025-2026", "date": "2025-10-01", "competition": "League",
               "home_team": "Ditchling", "away_team": "Visitors", "home_score": "24", "away_score": "12"}
        old.update(home_team_id=6541, away_team_id=123)
        recent = {**old, "match_id": "recent", "season": "2026-2027", "date": "2026-11-20"}
        missing = {**old, "match_id": "missing"}
        fetch_fixtures.side_effect = [[old, missing], [recent], [recent, {**recent, "match_id": "new", "date": "2026-11-24"}]]
        fetch_details.side_effect = [{"lineups": {"Ditchling": {"1": "Old Player"}}}, {"lineups": {}},
                                     {"lineups": {"Ditchling": {"1": "Recent Player"}}},
                                     {"lineups": {"Ditchling": {"1": "Recent Player"}}},
                                     {"lineups": {"Ditchling": {"1": "New Player"}}}]
        with tempfile.TemporaryDirectory() as directory:
            options = dict(teams={"Ditchling": 6541}, start_year=2025, end_year=2026,
                           output_dir=Path(directory), delay_seconds=0)
            initial_games, _ = update_history(**options, today=date(2026, 11, 23))
            self.assertEqual({game["match_id"] for game in initial_games}, {"old", "recent"})
            cached = json.loads((Path(directory) / "cache" / "state.json").read_text())
            self.assertIn("missing", {row["match_id"] for row in cached["fixtures"]["6541"]})
            fetch_details.reset_mock()
            games, players = update_history(**options, today=date(2026, 11, 24))
            self.assertEqual([call.args[0] for call in fetch_details.call_args_list], ["recent", "new"])
            self.assertEqual(len(games), 3)
            self.assertEqual(len(players), 3)
            self.assertEqual(fetch_fixtures.call_args.args, (6541, "2026-2027"))
            fetch_fixtures.reset_mock()
            fetch_details.reset_mock()
            update_history(**options, today=date(2026, 11, 24), offline=True)
            fetch_fixtures.assert_not_called()
            fetch_details.assert_not_called()

    @patch("python.rfu_club_history.fetch_match_lineups")
    @patch("python.rfu_club_history.fetch_team_results_for_season")
    def test_past_empty_lineup_skipped_after_score_change_unless_full_refresh(self, fetch_fixtures, fetch_details):
        fixture = {"match_id": "empty", "season": "2026-2027", "date": "2026-11-20",
                   "competition": "League", "home_team": "Ditchling", "away_team": "Visitors",
                   "home_score": "24", "away_score": "12"}
        fetch_fixtures.return_value = [fixture]
        fetch_details.return_value = {"lineups": {"Ditchling": {}, "Visitors": {"1": "Away Player"}}}
        with tempfile.TemporaryDirectory() as directory:
            options = dict(teams={"Ditchling": 6541}, start_year=2026, end_year=2026,
                           output_dir=Path(directory), delay_seconds=0, today=date(2026, 11, 24))
            self.assertEqual(update_history(**options), ([], []))
            fetch_details.assert_called_once_with("empty")
            fetch_details.reset_mock()
            fetch_fixtures.return_value = [{**fixture, "home_score": "25"}]
            self.assertEqual(update_history(**options), ([], []))
            fetch_details.assert_not_called()
            update_history(**options, full_refresh=True)
            fetch_details.assert_called_once_with("empty")

    @patch("python.rfu_club_history.fetch_match_lineups")
    @patch("python.rfu_club_history.fetch_team_results_for_season")
    def test_shared_fixture_fetches_once_and_exports_both_team_perspectives(self, fetch_fixtures, fetch_details):
        fixture = {"match_id": "shared", "season": "2026-2027", "date": "2026-10-01",
                   "competition": "League", "home_team": "Ditchling", "away_team": "Visitors",
                   "home_score": "24", "away_score": "12"}
        fetch_fixtures.return_value = [fixture]
        fetch_details.return_value = {"lineups": {"Ditchling": {"1": "Home Player"}, "Visitors": {"1": "Away Player"}}}
        with tempfile.TemporaryDirectory() as directory:
            games, players = update_history(
                teams={"Ditchling": 6541, "Visitors": 123}, start_year=2026, end_year=2026,
                output_dir=Path(directory), delay_seconds=0, today=date(2026, 11, 24),
            )
            fetch_details.assert_called_once_with("shared")
            self.assertEqual({game["team_name"]: (game["PF"], game["PA"]) for game in games},
                             {"Ditchling": (24, 12), "Visitors": (12, 24)})
            self.assertEqual({row["player_name"] for row in players}, {"Home Player", "Away Player"})

    @patch("python.rfu_club_history.fetch_match_lineups")
    @patch("python.rfu_club_history.fetch_team_results_for_season")
    @patch("python.rfu_club_history.logger.info")
    def test_match_progress_is_logged_before_and_after_fetch(self, log_info, fetch_fixtures, fetch_details):
        fixture = {"match_id": "123", "season": "2026-2027", "date": "2026-11-20",
                   "competition": "League", "home_team": "Ditchling", "away_team": "Visitors",
                   "home_score": "24", "away_score": "12"}
        fetch_fixtures.return_value = [fixture]

        def checked_fetch(match_id):
            self.assertEqual(match_id, "123")
            self.assertIn("fetching match %d/%d", log_info.call_args.args[0])
            return {"lineups": {"Ditchling": {"1": "A Player"}}}

        fetch_details.side_effect = checked_fetch
        with tempfile.TemporaryDirectory() as directory:
            update_history(teams={"Ditchling": 6541}, start_year=2026, end_year=2026,
                           output_dir=Path(directory), delay_seconds=0, today=date(2026, 11, 24))
        messages = [call.args[0] for call in log_info.call_args_list]
        self.assertTrue(any("match pages pending" in message for message in messages))
        self.assertTrue(any("saved match %d/%d" in message for message in messages))
        self.assertTrue(any("Writing tables" in message for message in messages))

    @patch("python.rfu_club_history.fetch_match_lineups")
    @patch("python.rfu_club_history.fetch_team_results_for_season")
    def test_interrupted_backfill_resumes_without_refetching_completed_old_matches(self, fetch_fixtures, fetch_details):
        fixture = {"match_id": "saved", "season": "2025-2026", "date": "2025-11-20",
                   "competition": "League", "home_team": "Ditchling", "away_team": "Visitors",
                   "home_team_id": 6541, "away_team_id": 123,
                   "home_score": "24", "away_score": "12"}
        fetch_fixtures.return_value = [fixture, {**fixture, "match_id": "pending"}]
        detail = {"lineups": {"Ditchling": {"1": "A Player"}}}
        fetch_details.side_effect = [detail, requests.Timeout("timeout"), detail]
        with tempfile.TemporaryDirectory() as directory:
            options = dict(teams={"Ditchling": 6541}, start_year=2025, end_year=2025,
                           output_dir=Path(directory), delay_seconds=0, today=date(2026, 11, 24))
            with self.assertRaises(requests.Timeout):
                update_history(**options)
            games, _ = update_history(**options)
            self.assertEqual(len(games), 2)
            self.assertEqual([call.args[0] for call in fetch_details.call_args_list], ["saved", "pending", "pending"])
            fetch_fixtures.assert_called_once()

    @patch("python.rfu_club_history.fetch_match_lineups")
    @patch("python.rfu_club_history.fetch_team_results_for_season", return_value=[])
    def test_extended_season_range_and_failures_do_not_skip_history(self, fetch_fixtures, fetch_details):
        with tempfile.TemporaryDirectory() as directory:
            options = dict(teams={"Ditchling": 6541}, end_year=2026,
                           output_dir=Path(directory), delay_seconds=0, today=date(2026, 11, 24))
            update_history(**options, start_year=2026)
            fetch_fixtures.reset_mock()
            update_history(**options, start_year=2025)
            self.assertEqual([call.args[1] for call in fetch_fixtures.call_args_list], ["2025-2026", "2026-2027"])
            state_path = Path(directory) / "cache" / "state.json"
            before = json.loads(state_path.read_text())["updated"]
            fetch_fixtures.side_effect = requests.Timeout("timeout")
            with self.assertRaises(requests.Timeout):
                update_history(**{**options, "today": date(2026, 11, 25)}, start_year=2025)
            self.assertEqual(json.loads(state_path.read_text())["updated"], before)
            fetch_details.assert_not_called()