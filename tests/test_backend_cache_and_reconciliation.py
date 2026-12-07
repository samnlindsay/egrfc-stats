import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import pandas as pd

from python.backend import BackendConfig, BackendDatabase
from python.data import DataExtractor


class _ExtractorShouldNotBeCalled:
    def extract_pitchero_historic_team_sheets(self, *args, **kwargs):
        raise AssertionError("extract_pitchero_historic_team_sheets should not be called in cache-first mode")


class BackendCacheAndReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.temp_path = Path(self.temp_dir.name)
        self.db_path = self.temp_path / "test_backend.duckdb"
        self.backend = BackendDatabase(BackendConfig(db_path=str(self.db_path), export_dir="data/backend"))

    def tearDown(self):
        self.backend.close()
        self.temp_dir.cleanup()

    def test_historic_estimates_offset_counters_without_fabricating_matches(self):
        appearances = pd.DataFrame([
            {
                "player": "Mark Oliver", "date": pd.Timestamp("2025-01-01") + pd.Timedelta(days=index),
                "is_backfill": False, "game_id": f"game-{index}",
                "squad": "1st" if index < 65 else "2nd", "shirt_number": 1,
                "season": "2024/25", "game_type": "League", "position": "Prop",
                "is_starter": True, "is_captain": False, "is_vice_captain": False,
            }
            for index in range(87)
        ])
        annotated = self.backend._annotate_appearance_numbers(appearances)
        self.assertEqual(len(annotated), 87)
        self.assertEqual(annotated["club_appearance_number"].max(), 207)
        self.assertEqual(annotated["first_xv_appearance_number"].max(), 77)
        self.assertEqual(annotated.iloc[0]["club_appearance_number"], 121)
        self.assertEqual(annotated.iloc[0]["first_xv_appearance_number"], 13)
        self.assertTrue(annotated.loc[annotated["squad"] == "2nd", "first_xv_appearance_number"].isna().all())
        unchanged = appearances.iloc[:1].assign(player="Another Player")
        self.assertEqual(self.backend._annotate_appearance_numbers(unchanged).iloc[0]["club_appearance_number"], 1)
        games = appearances[["game_id", "date", "season"]].assign(opposition="Hove", home_away="H")
        lineouts = pd.DataFrame(columns=["jumper", "won"])
        scorers = pd.DataFrame(columns=["player", "season", "tries", "conversions", "penalties", "drop_goals", "points"])
        players = self.backend._build_players(annotated, games, lineouts, scorers)
        self.assertEqual(players.iloc[0]["total_appearances"], 207)
        self.assertEqual(players.iloc[0]["total_starts"], 87)
        profiles = self.backend._build_player_profiles_canonical(
            self.backend._build_player_profiles_base(players, annotated, games, scorers)
        )
        self.assertEqual(profiles.iloc[0]["totalAppearances"], 207)
        self.assertEqual(profiles.iloc[0]["firstXVAppearances"], 77)
        self.assertEqual(profiles.iloc[0]["seasonAppearances"], 87)
        self.assertEqual(profiles.iloc[0]["historicEstimatedAppearances"], 120)
        self.assertEqual(profiles.iloc[0]["historicEstimatedFirstXVAppearances"], 12)
        self.backend.con.register("estimated_appearances", annotated)
        average = self.backend.con.execute(
            "SELECT AVG(club_appearance_number) FROM estimated_appearances WHERE game_id = ?", ["game-86"]
        ).fetchone()[0]
        self.assertEqual(average, 207)

    def test_historic_season_in_all_profile_chart_modes(self):
        from python.charts import player_full_profile_appearances_per_season_chart

        self.backend.reset_schema()
        charts = player_full_profile_appearances_per_season_chart(
            self.backend, output_file=str(self.temp_path / "appearances")
        )
        for mode, chart in charts.items():
            spec = chart.to_dict()
            rows = [row for dataset in spec["datasets"].values() for row in dataset]
            historic = [row for row in rows if row["player"] == "Mark Oliver" and row["season"] == "Historic"]
            self.assertEqual(sum(row["apps"] for row in historic), 120, mode)
            self.assertTrue(all(row["season_sort"] == 0 for row in historic))
        squad_rows = [row for dataset in charts["Squad"].to_dict()["datasets"].values() for row in dataset]
        self.assertEqual({row["color_value"]: row["apps"] for row in squad_rows}, {"1st XV": 12, "2nd XV": 108})

    def test_historic_loader_uses_cache_without_scrape(self):
        cache_file = self.temp_path / "historic_cache.json"
        payload = {
            "games": [
                {
                    "game_id": "2018-09-01_1st_Hove",
                    "date": "2018-09-01",
                    "season": "2018/19",
                    "squad": "1st",
                    "competition": "League",
                    "game_type": "League",
                    "opposition": "Hove",
                    "home_away": "H",
                    "pf": 25,
                    "pa": 10,
                    "result": "W",
                    "margin": 15,
                    "captain": "Jake Radcliffe",
                    "vc1": None,
                    "vc2": None,
                }
            ],
            "appearances": [
                {
                    "appearance_id": "2018-09-01_1st_Hove_10",
                    "game_id": "2018-09-01_1st_Hove",
                    "player": "Jake Radcliffe",
                    "shirt_number": 10,
                    "position": "Fly Half",
                    "position_group": "Backs",
                    "unit": "Backs",
                    "is_starter": True,
                    "is_captain": False,
                    "is_vc": False,
                    "player_join": "J Radcliffe",
                }
            ],
        }
        cache_file.write_text(json.dumps(payload), encoding="utf-8")

        self.backend.historic_pitchero_cache_file = cache_file
        games, appearances = self.backend._load_historic_pitchero_team_sheets(
            extractor=_ExtractorShouldNotBeCalled(),
            refresh_pitchero=False,
        )

        self.assertEqual(len(games), 1)
        self.assertEqual(len(appearances), 1)
        self.assertEqual(games.iloc[0]["season"], "2018/19")
        self.assertEqual(appearances.iloc[0]["player_join"], "J Radcliffe")

    def test_historic_loader_filters_out_non_historic_cache_rows(self):
        cache_file = self.temp_path / "historic_cache_with_modern_rows.json"
        payload = {
            "games": [
                {
                    "game_id": "2018-09-01_1st_Hove",
                    "date": "2018-09-01",
                    "season": "2018/19",
                    "squad": "1st",
                    "competition": "League",
                    "game_type": "League",
                    "opposition": "Hove",
                    "home_away": "H",
                    "pf": 25,
                    "pa": 10,
                    "result": "W",
                    "margin": 15,
                    "captain": "Jake Radcliffe",
                    "vc1": None,
                    "vc2": None,
                },
                {
                    "game_id": "2025-03-22_2nd_Horsham_Barbarians",
                    "date": "2025-03-22",
                    "season": "2030/31",
                    "squad": "2nd",
                    "competition": "League",
                    "game_type": "League",
                    "opposition": "Horsham Barbarians",
                    "home_away": "H",
                    "pf": 58,
                    "pa": 14,
                    "result": "W",
                    "margin": 44,
                    "captain": "Someone",
                    "vc1": None,
                    "vc2": None,
                },
            ],
            "appearances": [
                {
                    "appearance_id": "2018-09-01_1st_Hove_10",
                    "game_id": "2018-09-01_1st_Hove",
                    "player": "Jake Radcliffe",
                    "shirt_number": 10,
                    "position": "Fly Half",
                    "position_group": "Backs",
                    "unit": "Backs",
                    "is_starter": True,
                    "is_captain": False,
                    "is_vc": False,
                    "player_join": "J Radcliffe",
                },
                {
                    "appearance_id": "2025-03-22_2nd_Horsham_Barbarians_9",
                    "game_id": "2025-03-22_2nd_Horsham_Barbarians",
                    "player": "Titch Mitchell",
                    "shirt_number": 9,
                    "position": "Scrum Half",
                    "position_group": "Backs",
                    "unit": "Backs",
                    "is_starter": True,
                    "is_captain": False,
                    "is_vc": False,
                    "player_join": "T Mitchell",
                },
            ],
        }
        cache_file.write_text(json.dumps(payload), encoding="utf-8")

        self.backend.historic_pitchero_cache_file = cache_file
        games, appearances = self.backend._load_historic_pitchero_team_sheets(
            extractor=_ExtractorShouldNotBeCalled(),
            refresh_pitchero=False,
        )

        self.assertEqual(len(games), 1)
        self.assertEqual(games.iloc[0]["game_id"], "2018-09-01_1st_Hove")
        self.assertEqual(len(appearances), 1)
        self.assertEqual(appearances.iloc[0]["game_id"], "2018-09-01_1st_Hove")

    def test_build_games_blocks_pitchero_only_rows_in_google_covered_season(self):
        games_raw = pd.DataFrame(
            [
                {
                    "game_id": "g_google",
                    "date": "2025-03-22",
                    "season": "2024/25",
                    "squad": "2nd",
                    "competition": "League",
                    "game_type": "League",
                    "opposition": "Horsham",
                    "home_away": "H",
                    "pf": 30,
                    "pa": 20,
                    "result": "W",
                    "captain": "Cap",
                    "vc1": None,
                    "vc2": None,
                    "_source": "google",
                },
                {
                    "game_id": "g_pitchero_extra",
                    "date": "2025-03-08",
                    "season": "2024/25",
                    "squad": "2nd",
                    "competition": "League",
                    "game_type": "League",
                    "opposition": "Midhurst",
                    "home_away": "A",
                    "pf": 0,
                    "pa": 0,
                    "result": "D",
                    "captain": None,
                    "vc1": None,
                    "vc2": None,
                    "_source": "pitchero",
                },
            ]
        )

        games = self.backend._build_games(games_raw)
        self.assertEqual(len(games), 1)
        self.assertEqual(games.iloc[0]["opposition"], "Horsham")

    def test_reset_schema_creates_current_backend_contract_tables(self):
        self.backend.reset_schema()

        tables = set(self.backend.query("SHOW TABLES")["name"].tolist())

        self.assertIn("league_history", tables)
        self.assertIn("league_table_standings", tables)
        self.assertIn("season_summary_enriched", tables)
        self.assertIn("squad_position_profiles_enriched", tables)

    def test_export_tables_writes_backend_contract_files_for_empty_schema(self):
        self.backend.export_root = self.temp_path / "exports"
        self.backend.reset_schema()
        self.backend.create_views()

        self.backend.export_tables()

        self.assertTrue((self.backend.export_root / "league_history.json").exists())
        self.assertTrue((self.backend.export_root / "league_table_standings.json").exists())
        self.assertTrue((self.backend.export_root / "season_summary_enriched.json").exists())
        self.assertTrue((self.backend.export_root / "squad_position_profiles_enriched.json").exists())

    def test_historic_loader_raises_when_no_cache_and_no_bootstrap(self):
        self.backend.historic_pitchero_cache_file = self.temp_path / "missing_historic_cache.json"
        self.backend._bootstrap_historic_cache_from_local_backend = lambda: (pd.DataFrame(), pd.DataFrame())

        with self.assertRaises(FileNotFoundError):
            self.backend._load_historic_pitchero_team_sheets(
                extractor=_ExtractorShouldNotBeCalled(),
                refresh_pitchero=False,
            )

    def test_reconciliation_prefers_consistent_player_name(self):
        pitchero_raw = pd.DataFrame(
            [
                {
                    "Season": "2018/19",
                    "Squad": "2nd",
                    "Player_join": "J Radcliffe",
                    "A": 1,
                    "Event": "T",
                    "Count": 1,
                },
                {
                    "Season": "2019/20",
                    "Squad": "1st",
                    "Player_join": "J Radcliffe",
                    "A": 5,
                    "Event": "T",
                    "Count": 6,
                },
            ]
        )

        appearances = pd.DataFrame(
            [
                {
                    "game_id": "g1",
                    "player": "Jake Radcliffe",
                    "squad": "1st",
                    "season": "2019/20",
                    "date": pd.Timestamp("2019-09-01").date(),
                    "is_starter": True,
                    "is_captain": False,
                    "is_vice_captain": False,
                },
                {
                    "game_id": "g2",
                    "player": "Jake Radcliffe",
                    "squad": "1st",
                    "season": "2019/20",
                    "date": pd.Timestamp("2019-09-08").date(),
                    "is_starter": True,
                    "is_captain": False,
                    "is_vice_captain": False,
                },
            ]
        )

        reconciliation, _ = self.backend._build_pitchero_appearance_reconciliation(pitchero_raw, appearances)

        rows = reconciliation[reconciliation["player_join"] == "J Radcliffe"]
        self.assertFalse(rows.empty)
        self.assertTrue((rows["player"] == "Jake Radcliffe").all())

    def test_reconciliation_applies_canonical_google_name_mappings(self):
        pitchero_raw = pd.DataFrame(
            [
                {
                    "Season": "2019/20",
                    "Squad": "1st",
                    "Player_join": "T Byron",
                    "A": 3,
                    "Event": "T",
                    "Count": 2,
                }
            ]
        )

        appearances = pd.DataFrame(
            [
                {
                    "game_id": "g1",
                    "player": "Thomas Byron",
                    "squad": "1st",
                    "season": "2019/20",
                    "date": pd.Timestamp("2019-09-01").date(),
                    "is_starter": True,
                    "is_captain": False,
                    "is_vice_captain": False,
                },
                {
                    "game_id": "g2",
                    "player": "Tom Byron",
                    "squad": "1st",
                    "season": "2019/20",
                    "date": pd.Timestamp("2019-09-08").date(),
                    "is_starter": True,
                    "is_captain": False,
                    "is_vice_captain": False,
                },
            ]
        )

        reconciliation, _ = self.backend._build_pitchero_appearance_reconciliation(pitchero_raw, appearances)

        rows = reconciliation[reconciliation["player_join"] == "T Byron"]
        self.assertFalse(rows.empty)
        self.assertTrue((rows["player"] == "Tom Byron").all())

    def test_build_games_canonicalizes_historic_pitchero_oppositions(self):
        games_raw = pd.DataFrame(
            [
                {
                    "game_id": "g1",
                    "date": "2019-09-01",
                    "season": "2019/20",
                    "squad": "1st",
                    "competition": "League",
                    "game_type": "League",
                    "opposition": "CRAWLEY - CUP FINAL",
                    "home_away": "A",
                    "pf": 10,
                    "pa": 5,
                    "result": "W",
                    "captain": "Cap",
                    "vc1": None,
                    "vc2": None,
                },
                {
                    "game_id": "g2",
                    "date": "2019-09-08",
                    "season": "2019/20",
                    "squad": "2nd",
                    "competition": "League",
                    "game_type": "League",
                    "opposition": "Uckfield 2s",
                    "home_away": "H",
                    "pf": 8,
                    "pa": 12,
                    "result": "L",
                    "captain": "Cap",
                    "vc1": None,
                    "vc2": None,
                },
                {
                    "game_id": "g3",
                    "date": "2025-09-01",
                    "season": "2025/26",
                    "squad": "1st",
                    "competition": "Friendly",
                    "game_type": "Friendly",
                    "opposition": "Uckfield RFC",
                    "home_away": "A",
                    "pf": 14,
                    "pa": 14,
                    "result": "D",
                    "captain": "Cap",
                    "vc1": None,
                    "vc2": None,
                },
            ]
        )

        games = self.backend._build_games(games_raw)
        self.assertEqual(sorted(games["opposition"].tolist()), ["Crawley", "Uckfield", "Uckfield II"])

    def test_build_games_deduplicates_canonicalized_opposition_collisions(self):
        games_raw = pd.DataFrame(
            [
                {
                    "game_id": "g1",
                    "date": "2019-01-26",
                    "season": "2018/19",
                    "squad": "1st",
                    "competition": "League",
                    "game_type": "League",
                    "opposition": "DITCHLING RFC",
                    "home_away": "A",
                    "pf": 12,
                    "pa": 10,
                    "result": "W",
                    "captain": "Cap",
                    "vc1": None,
                    "vc2": None,
                },
                {
                    "game_id": "g2",
                    "date": "2019-01-26",
                    "season": "2018/19",
                    "squad": "1st",
                    "competition": "League",
                    "game_type": "League",
                    "opposition": "Ditchling",
                    "home_away": "A",
                    "pf": 12,
                    "pa": 10,
                    "result": "W",
                    "captain": "Cap",
                    "vc1": None,
                    "vc2": None,
                },
            ]
        )

        games = self.backend._build_games(games_raw)
        self.assertEqual(len(games), 1)
        self.assertEqual(games.iloc[0]["opposition"], "Ditchling")

    def test_int_game_candidates_include_source_and_grouping_fields(self):
        google_stage = pd.DataFrame(
            [
                {
                    "game_id": "2025-09-06_1st_Hove",
                    "date": "2025-09-06",
                    "season": "2025/26",
                    "squad": "1st",
                    "competition": "League",
                    "game_type": "League",
                    "opposition": "Hove",
                    "opposition_club": "Hove",
                    "home_away": "H",
                    "pf": 24,
                    "pa": 12,
                    "result": "W",
                    "source": "google",
                }
            ]
        )
        pitchero_stage = pd.DataFrame(
            [
                {
                    "game_id": "2025-09-06_1st_Hove",
                    "date": "2025-09-06",
                    "season": "2025/26",
                    "squad": "1st",
                    "competition": "League",
                    "game_type": "League",
                    "opposition": "Hove RFC",
                    "opposition_club": "Hove",
                    "home_away": "H",
                    "pf": 24,
                    "pa": 12,
                    "result": "W",
                    "source": "pitchero",
                }
            ]
        )
        rfu_stage = pd.DataFrame(
            [
                {
                    "game_id": "rfu_2025-09-06_1st_Hove",
                    "date": "2025-09-06",
                    "season": "2025/26",
                    "squad": "1st",
                    "competition": "League",
                    "game_type": "League",
                    "opposition": "Hove",
                    "opposition_club": "Hove",
                    "home_away": "H",
                    "pf": 24,
                    "pa": 12,
                    "result": "W",
                    "source": "rfu",
                }
            ]
        )

        candidates = self.backend._build_int_game_candidates(
            games_google_stage=google_stage,
            games_pitchero_stage=pitchero_stage,
            games_rfu_stage=rfu_stage,
        )

        self.assertEqual(len(candidates), 3)
        self.assertEqual(candidates["candidate_id"].tolist(), [1, 2, 3])
        self.assertEqual(set(candidates["source_system"].tolist()), {"google", "pitchero", "rfu"})
        self.assertEqual(len(candidates["match_group_key"].unique()), 1)

        by_source = candidates.set_index("source_system")
        self.assertLess(by_source.loc["google", "source_rank"], by_source.loc["pitchero", "source_rank"])
        self.assertLess(by_source.loc["pitchero", "source_rank"], by_source.loc["rfu", "source_rank"])

    def test_int_game_candidates_flags_score_and_opposition_conflicts(self):
        google_stage = pd.DataFrame(
            [
                {
                    "game_id": "2025-09-06_1st_Hove",
                    "date": "2025-09-06",
                    "season": "2025/26",
                    "squad": "1st",
                    "competition": "League",
                    "game_type": "League",
                    "opposition": "Hove",
                    "opposition_club": "Hove",
                    "home_away": "H",
                    "pf": 24,
                    "pa": 12,
                    "result": "W",
                    "source": "google",
                }
            ]
        )
        pitchero_stage = pd.DataFrame(
            [
                {
                    "game_id": "2025-09-06_1st_Hove",
                    "date": "2025-09-06",
                    "season": "2025/26",
                    "squad": "1st",
                    "competition": "League",
                    "game_type": "League",
                    "opposition": "Hove Rugby Club",
                    "opposition_club": "Hove",
                    "home_away": "H",
                    "pf": 21,  # score disagrees with google
                    "pa": 15,
                    "result": "W",
                    "source": "pitchero",
                }
            ]
        )

        candidates = self.backend._build_int_game_candidates(
            games_google_stage=google_stage,
            games_pitchero_stage=pitchero_stage,
            games_rfu_stage=pd.DataFrame(),
        )

        by_source = candidates.set_index("source_system")
        # Google (rank 0) is best; it should not flag itself as in conflict.
        self.assertFalse(by_source.loc["google", "has_score_conflict"])
        self.assertFalse(by_source.loc["google", "has_result_conflict"])
        # Pitchero disagrees on score; it should be flagged.
        self.assertTrue(by_source.loc["pitchero", "has_score_conflict"])
        self.assertFalse(by_source.loc["pitchero", "has_result_conflict"])

    def test_int_games_resolved_selects_best_and_aggregates_conflicts(self):
        google_stage = pd.DataFrame(
            [
                {
                    "game_id": "2025-09-06_1st_Hove",
                    "date": "2025-09-06",
                    "season": "2025/26",
                    "squad": "1st",
                    "competition": "League",
                    "game_type": "League",
                    "opposition": "Hove",
                    "opposition_club": "Hove",
                    "home_away": "H",
                    "pf": 24,
                    "pa": 12,
                    "result": "W",
                    "source": "google",
                }
            ]
        )
        pitchero_stage = pd.DataFrame(
            [
                {
                    "game_id": "2025-09-06_1st_Hove",
                    "date": "2025-09-06",
                    "season": "2025/26",
                    "squad": "1st",
                    "competition": "League",
                    "game_type": "League",
                    "opposition": "Hove",
                    "opposition_club": "Hove",
                    "home_away": "H",
                    "pf": 21,  # score conflict
                    "pa": 15,
                    "result": "W",
                    "source": "pitchero",
                }
            ]
        )

        candidates = self.backend._build_int_game_candidates(
            games_google_stage=google_stage,
            games_pitchero_stage=pitchero_stage,
            games_rfu_stage=pd.DataFrame(),
        )
        resolved = self.backend._build_int_games_resolved(candidates)

        self.assertEqual(len(resolved), 1)
        row = resolved.iloc[0]
        # Best source should win.
        self.assertEqual(row["source_system"], "google")
        self.assertEqual(row["pf"], 24)
        self.assertEqual(row["pa"], 12)
        # Conflict aggregated.
        self.assertTrue(row["has_any_score_conflict"])
        self.assertFalse(row["has_any_result_conflict"])
        self.assertEqual(row["source_count"], 2)
        self.assertEqual(row["conflict_count"], 1)

    def test_build_games_enriches_with_resolved_metadata(self):
        games_raw = pd.DataFrame(
            [
                {
                    "game_id": "2025-09-06_1st_Hove",
                    "date": "2025-09-06",
                    "season": "2025/26",
                    "squad": "1st",
                    "competition": "League",
                    "game_type": "League",
                    "opposition": "Hove",
                    "opposition_club": "Hove",
                    "home_away": "H",
                    "pf": 24,
                    "pa": 12,
                    "result": "W",
                    "captain": "Cap",
                    "vc1": None,
                    "vc2": None,
                    "_source": "google",
                }
            ]
        )
        google_stage = games_raw.rename(columns={"pf": "pf", "pa": "pa", "_source": "source"}).copy()
        candidates = self.backend._build_int_game_candidates(
            games_google_stage=google_stage,
            games_pitchero_stage=pd.DataFrame(),
            games_rfu_stage=pd.DataFrame(),
        )
        resolved = self.backend._build_int_games_resolved(candidates)

        games = self.backend._build_games(games_raw, int_games_resolved=resolved)

        self.assertIn("_resolved_source", games.columns)
        self.assertIn("_resolved_conflict_count", games.columns)
        row = games.iloc[0]
        self.assertEqual(row["_resolved_source"], "google")
        self.assertEqual(row["_resolved_conflict_count"], 0)

    def test_build_league_history_normalises_types_and_deduplicates(self):
        league_history_raw = pd.DataFrame(
            [
                {
                    "season": "2023/24",
                    "squad": "1st",
                    "league": "Counties 1 Surrey/Sussex",
                    "level": "7",
                    "rank": "2",
                },
                {
                    "season": "2023/24",
                    "squad": "1st",
                    "league": "Counties 1 Surrey/Sussex",
                    "level": 7,
                    "rank": 1,
                },
                {
                    "season": "2023/24",
                    "squad": "2nd",
                    "league": "Counties 4 Sussex",
                    "level": "10",
                    "rank": "4",
                },
            ]
        )

        result = self.backend._build_league_history(league_history_raw)

        self.assertEqual(len(result), 2)
        first_xv = result[result["squad"] == "1st"].iloc[0]
        self.assertEqual(first_xv["season_start_year"], 2023)
        self.assertEqual(first_xv["rank"], 1)
        self.assertEqual(first_xv["level"], 7)

    def test_extract_league_history_parses_wide_sheet(self):
        worksheet = Mock()
        # League History schema A-I:
        # [season, squad, league, level, rank, teams, team_id, competition_id, division_id]
        worksheet.get.return_value = [
            ["2023/24", "1st", "Counties 1 Surrey/Sussex", "7", "2", "12", "7134", "261", "47017"],
            ["2023/24", "2nd", "Counties 4 Sussex", "10", "4", "10", "7136", "206", "56757"],
            ["2024/25", "1st", "Regional 2 South East", "6", "11", "12", "7134", "261", "56612"],
            ["", "", "", "", ""],
        ]

        spreadsheet = Mock()
        spreadsheet.worksheet.return_value = worksheet

        extractor = DataExtractor.__new__(DataExtractor)
        extractor.client = Mock()
        extractor.client.open_by_url.return_value = spreadsheet
        extractor.sheet_url = "https://example.com/sheet"

        result = extractor.extract_league_history()

        # 2023/24 has 2 squads (1st and 2nd) + 2024/25 has 1 squad (1st) = 3 rows
        self.assertEqual(len(result), 3)
        self.assertEqual(
            list(result.columns),
            ["season", "squad", "league", "level", "rank", "teams", "team_id", "competition_id", "division_id"],
        )
        self.assertEqual(
            result.iloc[0].to_dict(),
            {
                "season": "2023/24",
                "squad": "1st",
                "league": "Counties 1 Surrey/Sussex",
                "level": 7,
                "rank": 2,
                "teams": 12,
                "team_id": 7134,
                "competition_id": 261,
                "division_id": 47017,
            },
        )
        last_row = result[result["season"] == "2024/25"].iloc[0].to_dict()
        self.assertEqual(
            last_row,
            {
                "season": "2024/25",
                "squad": "1st",
                "league": "Regional 2 South East",
                "level": 6,
                "rank": 11,
                "teams": 12,
                "team_id": 7134,
                "competition_id": 261,
                "division_id": 56612,
            },
        )

    def test_extract_lineouts_data_reads_explicit_setup_column(self):
        worksheet = Mock()
        worksheet.get_all_values.return_value = [
            ["meta"],
            ["meta"],
            [
                "Unused",
                "Half",
                "Squad",
                "Date",
                "Opposition",
                "Numbers",
                "Setup",
                "Call",
                "Unused2",
                "Front",
                "Middle",
                "Back",
                "Drive",
                "Crusaders",
                "Transfer",
                "Flyby",
                "Hooker",
                "Jumper",
                "Won",
                "Notes",
            ],
            ["", "1", "1st", "2025-09-20", "Haywards Heath", "7", "Spread", "C1", "", "x", "", "", "x", "", "", "2", "Hooker A", "Jumper A", "Y", "Clean take"],
            ["", "1", "1st", "2025-09-27", "Hove", "7", "Spread", "C1", "", "x", "", "", "", "", "", "1", "Hooker B", "Jumper B", "Y", "Flyby code 1"],
            ["", "1", "1st", "2025-10-04", "Lewes", "7", "Spread", "C1", "", "x", "", "", "", "", "", "x", "Hooker C", "Jumper C", "Y", "Flyby marker"],
        ]

        spreadsheet = Mock()
        spreadsheet.worksheet.return_value = worksheet

        extractor = DataExtractor.__new__(DataExtractor)
        extractor.client = Mock()
        extractor.client.open_by_url.return_value = spreadsheet
        extractor.sheet_url = "https://example.com/sheet"

        result = extractor.extract_lineouts_data()

        self.assertEqual(len(result), 3)
        self.assertEqual(result.iloc[0]["setup"], "Spread")
        self.assertEqual(result.iloc[0]["call"], "C1")
        self.assertEqual(result.iloc[0]["hooker"], "Hooker A")
        self.assertEqual(result.iloc[0]["jumper"], "Jumper A")
        self.assertTrue(bool(result.iloc[0]["drive"]))
        self.assertTrue(result["flyby"].all())
        self.assertTrue(bool(result.iloc[0]["won"]))

    def test_extract_lineouts_data_fallback_layout_uses_shifted_setup_columns(self):
        worksheet = Mock()
        worksheet.get_all_values.return_value = [
            ["meta"],
            ["meta"],
            ["meta"],
            ["meta"],
            ["", "2", "1st", "2026-09-12", "Heathfield & Waldron", "5", "Split", "", "", "", "x", "", "", "", "", "", "Tom McMahon", "John Peaty", "Y", "Clean take"],
        ]

        spreadsheet = Mock()
        spreadsheet.worksheet.return_value = worksheet

        extractor = DataExtractor.__new__(DataExtractor)
        extractor.client = Mock()
        extractor.client.open_by_url.return_value = spreadsheet
        extractor.sheet_url = "https://example.com/sheet"

        result = extractor.extract_lineouts_data()

        self.assertEqual(len(result), 1)
        self.assertEqual(result.iloc[0]["setup"], "Split")
        self.assertEqual(result.iloc[0]["call"], "")
        self.assertEqual(result.iloc[0]["hooker"], "Tom McMahon")
        self.assertEqual(result.iloc[0]["jumper"], "John Peaty")
        self.assertTrue(bool(result.iloc[0]["won"]))
        self.assertEqual(result.iloc[0]["notes"], "Clean take")
        self.assertEqual(result.iloc[0]["game_id"], "2026-09-12_1st_Heathfield_&_Waldron")

    def test_backend_extract_lineouts_delegates_to_shared_extractor(self):
        expected = pd.DataFrame(
            [
                {
                    "lineout_id": "L_g1_1",
                    "game_id": "g1",
                    "squad": "1st",
                    "date": "2025-09-20",
                    "opposition": "Haywards Heath",
                    "setup": "Spread",
                }
            ]
        )

        extractor = Mock()
        extractor.extract_lineouts_data.return_value = expected

        result = self.backend._extract_lineouts(extractor)

        extractor.extract_lineouts_data.assert_called_once_with()
        pd.testing.assert_frame_equal(result, expected)

    def test_extract_set_piece_stats_reads_dedicated_sheet(self):
        dedicated_sheet = Mock()
        dedicated_sheet.get_all_values.return_value = [
            ["", "", "EGRFC", "", "Opposition", "", "EGRFC", "", "Opposition", "", "EGRFC", "", "", "", "Opposition", "", "", ""],
            ["Date", "Opposition", "Lineout Won", "Lineout Total", "Lineout Won", "Lineout Total", "Scrum Won", "Scrum Total", "Scrum Won", "Scrum Total", "22m Entries", "Pts per visit", "Tries", "Try rate", "22m Entries", "Pts per visit", "Tries", "Try rate"],
            ["2025-09-20", "Haywards Heath", "10", "12", "8", "11", "7", "9", "5", "8", "6", "2.5", "3", "0.5", "4", "1.8", "2", "0.5"],
        ]
        fallback_sheet = Mock()

        spreadsheet = Mock()

        def worksheet_side_effect(name):
            if name == "1st XV Set piece":
                return dedicated_sheet
            if name == "1st XV Players":
                return fallback_sheet
            raise Exception(f"worksheet {name} not available")

        spreadsheet.worksheet.side_effect = worksheet_side_effect

        extractor = DataExtractor.__new__(DataExtractor)
        extractor.client = Mock()
        extractor.client.open_by_url.return_value = spreadsheet
        extractor.sheet_url = "https://example.com/sheet"
        extractor.extract_games_data = Mock(
            return_value=pd.DataFrame(
                [
                    {
                        "game_id": "2025-09-20_1st_Haywards_Heath",
                        "date": "2025-09-20",
                        "squad": "1st",
                        "opposition": "Haywards Heath",
                    }
                ]
            )
        )

        result = extractor.extract_set_piece_stats()

        self.assertEqual(len(result), 2)
        self.assertEqual(set(result["game_id"]), {"2025-09-20_1st_Haywards_Heath"})
        eg_row = result[result["team"] == "EG"].iloc[0]
        opp_row = result[result["team"] == "Opp"].iloc[0]
        self.assertEqual(eg_row["lineouts_won"], 10)
        self.assertEqual(eg_row["lineouts_total"], 12)
        self.assertEqual(eg_row["scrums_won"], 7)
        self.assertEqual(eg_row["scrums_total"], 9)
        self.assertEqual(opp_row["lineouts_won"], 8)
        self.assertEqual(opp_row["scrums_total"], 8)
        self.assertEqual(eg_row["entries_22m"], 6)
        self.assertAlmostEqual(float(eg_row["points_per_entry"]), 2.5)
        fallback_sheet.get_all_values.assert_not_called()

    def test_extract_set_piece_stats_reads_dedicated_sheet_with_actual_opposition_header(self):
        dedicated_sheet = Mock()
        dedicated_sheet.get_all_values.return_value = [
            ["", "", "EGRFC", "", "Heathfield & Waldron", "", "EGRFC", "", "Heathfield & Waldron", "", "EGRFC", "", "", "", "Heathfield & Waldron", "", "", ""],
            ["Date", "Opposition", "Lineout Won", "Lineout Total", "Lineout Won", "Lineout Total", "Scrum Won", "Scrum Total", "Scrum Won", "Scrum Total", "22m Entries", "Pts per visit", "Tries", "Try rate", "22m Entries", "Pts per visit", "Tries", "Try rate"],
            ["2026-09-12", "Heathfield & Waldron", "14", "16", "9", "13", "6", "8", "5", "7", "7", "2.8", "3", "0.43", "4", "1.5", "2", "0.5"],
        ]
        fallback_sheet = Mock()

        spreadsheet = Mock()

        def worksheet_side_effect(name):
            if name == "1st XV Set piece":
                return dedicated_sheet
            if name == "1st XV Players":
                return fallback_sheet
            raise Exception(f"worksheet {name} not available")

        spreadsheet.worksheet.side_effect = worksheet_side_effect

        extractor = DataExtractor.__new__(DataExtractor)
        extractor.client = Mock()
        extractor.client.open_by_url.return_value = spreadsheet
        extractor.sheet_url = "https://example.com/sheet"
        extractor.extract_games_data = Mock(
            return_value=pd.DataFrame(
                [
                    {
                        "game_id": "2026-09-12_1st_Heathfield_&_Waldron",
                        "date": "2026-09-12",
                        "squad": "1st",
                        "opposition": "Heathfield & Waldron",
                    }
                ]
            )
        )

        result = extractor.extract_set_piece_stats()

        self.assertEqual(len(result), 2)
        eg_row = result[result["team"] == "EG"].iloc[0]
        opp_row = result[result["team"] == "Opp"].iloc[0]
        self.assertEqual(eg_row["lineouts_won"], 14)
        self.assertEqual(eg_row["scrums_total"], 8)
        self.assertEqual(opp_row["lineouts_total"], 13)
        self.assertEqual(opp_row["scrums_won"], 5)
        fallback_sheet.get_all_values.assert_not_called()

    def test_extract_set_piece_stats_reads_grouped_headers_without_metric_subheaders(self):
        dedicated_sheet = Mock()
        dedicated_sheet.get_all_values.return_value = [
            ["" for _ in range(34)],
            ["", "", "", "", "", "", "", "", "Lineout", "", "", "", "", "", "", "", "Scrum", "", "", "", "", "", "", "", "Red Zone Efficiency"],
            ["", "Season", "Date", "Opposition", "H/A", "F", "A", "PD", "East Grinstead", "", "", "Opposition", "", "", "Overall", "", "East Grinstead", "", "", "Opposition", "", "", "Overall", "", "East Grinstead", "", "", "", "Opposition", "", "", "", "Difference", ""],
            ["", "2026/27", "2026-09-12", "Heathfield & Waldron", "A", "26", "34", "-8", "8", "11", "73%", "11", "13", "85%", "24", "-1", "8", "10", "80%", "6", "6", "100%", "16", "-2", "8", "", "4", "", "9", "", "6", "", "", ""],
        ]
        fallback_sheet = Mock()

        spreadsheet = Mock()

        def worksheet_side_effect(name):
            if name == "1st XV Set piece":
                return dedicated_sheet
            if name == "1st XV Players":
                return fallback_sheet
            raise Exception(f"worksheet {name} not available")

        spreadsheet.worksheet.side_effect = worksheet_side_effect

        extractor = DataExtractor.__new__(DataExtractor)
        extractor.client = Mock()
        extractor.client.open_by_url.return_value = spreadsheet
        extractor.sheet_url = "https://example.com/sheet"
        extractor.extract_games_data = Mock(
            return_value=pd.DataFrame(
                [
                    {
                        "game_id": "2026-09-12_1st_Heathfield_&_Waldron",
                        "date": "2026-09-12",
                        "squad": "1st",
                        "opposition": "Heathfield & Waldron",
                    }
                ]
            )
        )

        result = extractor.extract_set_piece_stats()

        eg_row = result[result["team"] == "EG"].iloc[0]
        opp_row = result[result["team"] == "Opp"].iloc[0]
        self.assertEqual(eg_row["lineouts_won"], 8)
        self.assertEqual(eg_row["lineouts_total"], 11)
        self.assertEqual(opp_row["lineouts_won"], 11)
        self.assertEqual(opp_row["lineouts_total"], 13)
        self.assertEqual(eg_row["scrums_won"], 8)
        self.assertEqual(opp_row["scrums_total"], 6)
        self.assertEqual(eg_row["entries_22m"], 8)
        self.assertEqual(eg_row["points"], 26)
        self.assertEqual(eg_row["tries"], 4)
        self.assertEqual(opp_row["entries_22m"], 9)
        self.assertEqual(opp_row["points"], 34)
        self.assertEqual(opp_row["tries"], 6)
        self.assertAlmostEqual(float(eg_row["tries_per_entry"]), 0.5)
        self.assertAlmostEqual(float(opp_row["tries_per_entry"]), 2 / 3)
        fallback_sheet.get_all_values.assert_not_called()

    def test_season_scorers_aggregate_match_level_scorer_payloads(self):
        appearances = pd.DataFrame(
            [
                {
                    "player": "Max Crawley-Moore",
                    "squad": "1st",
                    "season": "2019/20",
                    "date": pd.Timestamp("2019-09-14").date(),
                    "game_id": "g1",
                    "game_type": "League",
                },
                {
                    "player": "Ollie Adams",
                    "squad": "1st",
                    "season": "2019/20",
                    "date": pd.Timestamp("2019-09-14").date(),
                    "game_id": "g1",
                    "game_type": "League",
                },
                {
                    "player": "Ollie Adams",
                    "squad": "1st",
                    "season": "2019/20",
                    "date": pd.Timestamp("2019-09-21").date(),
                    "game_id": "g2",
                    "game_type": "League",
                },
            ]
        )

        games = pd.DataFrame(
            [
                {
                    "game_id": "g1",
                    "squad": "1st",
                    "date": "2019-09-14",
                    "season": "2019/20",
                    "game_type": "League",
                    "tries_scorers": '{"Max Crawley-Moore": 1}',
                    "conversions_scorers": '{"Ollie Adams": 2}',
                    "penalties_scorers": '{}',
                    "drop_goals_scorers": '{}',
                },
                {
                    "game_id": "g2",
                    "squad": "1st",
                    "date": "2019-09-21",
                    "season": "2019/20",
                    "game_type": "League",
                    "tries_scorers": '{"Ollie Adams": 1}',
                    "conversions_scorers": '{}',
                    "penalties_scorers": '{"Ollie Adams": 1}',
                    "drop_goals_scorers": '{}',
                },
            ]
        )

        # Build scorer stage rows from games (mirrors what build() does via _build_scorers_stage_from_games).
        scorers_stage = self.backend._build_scorers_stage_from_games(games, "games")
        scorers = self.backend._build_season_scorers(
            scorers_stage_raw=scorers_stage,
            appearances=appearances,
        )

        crawley_moore = scorers[scorers["player"] == "Max Crawley-Moore"].iloc[0]
        self.assertEqual(crawley_moore["tries"], 1)
        self.assertEqual(crawley_moore["points"], 5)

        adams = scorers[scorers["player"] == "Ollie Adams"].iloc[0]
        self.assertEqual(adams["tries"], 1)
        self.assertEqual(adams["conversions"], 2)
        self.assertEqual(adams["penalties"], 1)
        self.assertEqual(adams["drop_goals"], 0)
        self.assertEqual(adams["points"], 12)

    def test_build_games_prefers_scored_and_lineup_backed_duplicate(self):
        games_raw = pd.DataFrame(
            [
                {
                    "game_id": "g_no_score",
                    "date": "2019-01-26",
                    "season": "2018/19",
                    "squad": "1st",
                    "competition": "League",
                    "game_type": "League",
                    "opposition": "DITCHLING RFC",
                    "home_away": "A",
                    "pf": None,
                    "pa": None,
                    "result": None,
                    "captain": None,
                    "vc1": None,
                    "vc2": None,
                },
                {
                    "game_id": "g_scored",
                    "date": "2019-01-26",
                    "season": "2018/19",
                    "squad": "1st",
                    "competition": "League",
                    "game_type": "League",
                    "opposition": "Ditchling",
                    "home_away": "A",
                    "pf": 12,
                    "pa": 10,
                    "result": "W",
                    "captain": "Cap",
                    "vc1": None,
                    "vc2": None,
                },
            ]
        )

        appearances_raw = pd.DataFrame(
            [
                {
                    "appearance_id": "a1",
                    "game_id": "g_scored",
                    "player": "Test Player",
                    "shirt_number": 10,
                    "position": "Fly Half",
                    "position_group": "Backs",
                    "unit": "Backs",
                    "is_starter": True,
                    "is_captain": False,
                    "is_vc": False,
                    "player_join": "T Player",
                }
            ]
        )

        games = self.backend._build_games(games_raw, appearances_raw)
        self.assertEqual(len(games), 1)
        self.assertEqual(games.iloc[0]["opposition"], "Ditchling")
        self.assertEqual(int(games.iloc[0]["score_for"]), 12)
        self.assertEqual(int(games.iloc[0]["score_against"]), 10)

    def test_season_scorers_2526_sheet_rows_are_fallback_only(self):
        appearances = pd.DataFrame(
            [
                {
                    "player": "Ollie Adams",
                    "squad": "1st",
                    "season": "2025/26",
                    "date": pd.Timestamp("2025-09-13").date(),
                    "game_id": "g2526",
                    "game_type": "League",
                }
            ]
        )

        games = pd.DataFrame(
            [
                {
                    "game_id": "g2526",
                    "squad": "1st",
                    "season": "2025/26",
                    "game_type": "League",
                    "date": pd.Timestamp("2025-09-13").date(),
                    "opposition": "Hove",
                    "tries_scorers": '{"O Adams": 1}',
                    "conversions_scorers": "{}",
                    "penalties_scorers": "{}",
                    "drop_goals_scorers": "{}",
                }
            ]
        )

        scorers_2526_raw = pd.DataFrame(
            [
                {
                    "Squad": "1st",
                    "Date": "2025-09-13",
                    "Opposition": "Hove",
                    "Score": "TRY",
                    "Count": 1,
                    "Player": "O Adams",
                }
            ]
        )

        # Scorer stage built from games (Google source has scorer JSON); 2526 sheet is fallback.
        scorers_stage_from_games = self.backend._build_scorers_stage_from_games(games, "google")
        scorers_stage_from_sheet = self.backend._build_scorers_stage_from_sheet(scorers_2526_raw, games)
        scorers_stage = pd.concat([scorers_stage_from_games, scorers_stage_from_sheet], ignore_index=True)
        scorers = self.backend._build_season_scorers(
            scorers_stage_raw=scorers_stage,
            appearances=appearances,
        )

        adams = scorers[scorers["player"] == "Ollie Adams"]
        self.assertEqual(len(adams), 1)
        self.assertEqual(int(adams.iloc[0]["tries"]), 1)
        self.assertEqual(int(adams.iloc[0]["points"]), 5)

    def test_egrfc_alias_matching_accepts_abbreviated_pitchero_team_names(self):
        self.assertTrue(DataExtractor._is_egrfc_team_name("East Grinstead"))
        self.assertTrue(DataExtractor._is_egrfc_team_name("E. Grinstead 2"))
        self.assertTrue(DataExtractor._is_egrfc_team_name("EG Men 2"))
        self.assertTrue(DataExtractor._is_egrfc_team_name("EAST GRINSTEAD RFC"))

    def test_egrfc_alias_matching_rejects_non_egrfc_team_names(self):
        self.assertFalse(DataExtractor._is_egrfc_team_name("Rye"))
        self.assertFalse(DataExtractor._is_egrfc_team_name("Crowboro 2"))
        self.assertFalse(DataExtractor._is_egrfc_team_name("Heathfield 3"))

    def test_annotate_appearance_numbers_adds_club_and_first_xv_counters(self):
        appearances = pd.DataFrame(
            [
                {
                    "squad": "1st",
                    "date": pd.Timestamp("2024-09-14").date(),
                    "player": "Sam Example",
                    "shirt_number": 10,
                    "position": "Fly Half",
                    "unit": "Backs",
                    "is_captain": False,
                    "is_vice_captain": False,
                    "game_id": "g2",
                    "season": "2024/25",
                    "game_type": "League",
                    "is_starter": True,
                    "is_backfill": False,
                },
                {
                    "squad": "2nd",
                    "date": pd.Timestamp("2024-09-07").date(),
                    "player": "Sam Example",
                    "shirt_number": 15,
                    "position": "Full Back",
                    "unit": "Backs",
                    "is_captain": False,
                    "is_vice_captain": False,
                    "game_id": "g1",
                    "season": "2024/25",
                    "game_type": "League",
                    "is_starter": True,
                    "is_backfill": False,
                },
                {
                    "squad": "1st",
                    "date": pd.Timestamp("2024-09-21").date(),
                    "player": "Sam Example",
                    "shirt_number": 12,
                    "position": "Inside Centre",
                    "unit": "Backs",
                    "is_captain": False,
                    "is_vice_captain": False,
                    "game_id": "g3",
                    "season": "2024/25",
                    "game_type": "League",
                    "is_starter": True,
                    "is_backfill": False,
                },
            ]
        )

        annotated = self.backend._annotate_appearance_numbers(appearances)
        player_rows = annotated[annotated["player"] == "Sam Example"].sort_values("date")

        self.assertEqual(player_rows["club_appearance_number"].tolist(), [1, 2, 3])
        self.assertTrue(pd.isna(player_rows.iloc[0]["first_xv_appearance_number"]))
        self.assertEqual(player_rows.iloc[1]["first_xv_appearance_number"], 1)
        self.assertEqual(player_rows.iloc[2]["first_xv_appearance_number"], 2)

    def test_build_season_scorers_uses_count_column_for_2526_sheet(self):
        scorers_2526_raw = pd.DataFrame(
            [
                {
                    "Squad": "1st",
                    "Date": "2025-09-07",
                    "Opposition": "Hove",
                    "Score": "TRY",
                    "Count": 2,
                    "Player": "Alice Example",
                    "Points": "5",
                },
                {
                    "Squad": "1st",
                    "Date": "2025-09-07",
                    "Opposition": "Hove",
                    "Score": "CON",
                    "Count": 1,
                    "Player": "Alice Example",
                    "Points": "2",
                },
                {
                    "Squad": "1st",
                    "Date": "2025-09-07",
                    "Opposition": "Hove",
                    "Score": "PK",
                    "Count": 2,
                    "Player": "Bob Example",
                    "Points": "3",
                },
            ]
        )
        games = pd.DataFrame(
            [
                {
                    "game_id": "g1",
                    "squad": "1st",
                    "date": pd.Timestamp("2025-09-07").date(),
                    "season": "2025/26",
                    "competition": "League",
                    "game_type": "League",
                    "opposition": "Hove",
                    "home_away": "H",
                    "score_for": 22,
                    "score_against": 10,
                    "result": "W",
                    "captain": "Cap",
                    "vice_captain_1": None,
                    "vice_captain_2": None,
                }
            ]
        )
        scorers_stage = self.backend._build_scorers_stage_from_sheet(scorers_2526_raw, games)
        out = self.backend._build_season_scorers(
            scorers_stage_raw=scorers_stage,
            appearances=pd.DataFrame(columns=["player"]),
        )

        alice = out[(out["player"] == "Alice Example") & (out["squad"] == "1st")].iloc[0]
        bob = out[(out["player"] == "Bob Example") & (out["squad"] == "1st")].iloc[0]

        self.assertEqual(int(alice["tries"]), 2)
        self.assertEqual(int(alice["conversions"]), 1)
        self.assertEqual(int(alice["points"]), 12)
        self.assertEqual(int(bob["penalties"]), 2)
        self.assertEqual(int(bob["points"]), 6)

    def test_attach_match_scorers_merges_per_game_counts(self):
        games = pd.DataFrame(
            [
                {
                    "game_id": "g1",
                    "squad": "1st",
                    "date": pd.Timestamp("2025-09-07").date(),
                    "season": "2025/26",
                    "competition": "League",
                    "game_type": "League",
                    "opposition": "Hove",
                    "opposition_club": "Hove",
                    "home_away": "H",
                    "score_for": 22,
                    "score_against": 10,
                    "result": "W",
                    "captain": "Cap",
                    "vice_captain_1": None,
                    "vice_captain_2": None,
                }
            ]
        )
        scorers_2526_raw = pd.DataFrame(
            [
                {
                    "Squad": "1st",
                    "Date": "2025-09-07",
                    "Opposition": "Hove",
                    "Score": "TRY",
                    "Count": 2,
                    "Player": "Alice Example",
                    "Points": "5",
                },
                {
                    "Squad": "1st",
                    "Date": "2025-09-07",
                    "Opposition": "Hove",
                    "Score": "CON",
                    "Count": 1,
                    "Player": "Alice Example",
                    "Points": "2",
                },
                {
                    "Squad": "1st",
                    "Date": "2025-09-07",
                    "Opposition": "Hove",
                    "Score": "PK",
                    "Count": 2,
                    "Player": "Bob Example",
                    "Points": "3",
                },
            ]
        )

        out = self.backend._attach_match_scorers(games, scorers_2526_raw)
        row = out.iloc[0]

        self.assertEqual(json.loads(row["tries_scorers"]), {"Alice Example": 2})
        self.assertEqual(json.loads(row["conversions_scorers"]), {"Alice Example": 1})
        self.assertEqual(json.loads(row["penalties_scorers"]), {"Bob Example": 2})
        self.assertTrue(pd.isna(row["drop_goals_scorers"]))

    def test_build_league_history_preserves_rfu_identifiers(self):
        league_history_raw = pd.DataFrame(
            [
                {
                    "season": "2025/26",
                    "squad": "1st",
                    "league": "Counties 1 Sussex",
                    "level": "7",
                    "rank": "2",
                    "teams": "12",
                    "team_id": "101",
                    "competition_id": "202",
                    "division_id": "303",
                }
            ]
        )

        out = self.backend._build_league_history(league_history_raw)

        self.assertEqual(out.iloc[0]["season"], "2025/26")
        self.assertEqual(int(out.iloc[0]["team_id"]), 101)
        self.assertEqual(int(out.iloc[0]["competition_id"]), 202)
        self.assertEqual(int(out.iloc[0]["division_id"]), 303)

    def test_build_squad_position_profiles_accepts_canonical_number_column(self):
        appearances = pd.DataFrame(
            [
                {
                    "season": "2025/26",
                    "squad": "1st",
                    "player": "Alice Example",
                    "number": 1,
                    "game_id": "g1",
                    "game_type": None,
                    "is_starter": True,
                }
            ]
        )
        games = pd.DataFrame(
            [
                {
                    "game_id": "g1",
                    "game_type": "League",
                }
            ]
        )

        out = self.backend._build_squad_position_profiles(appearances, games)

        self.assertEqual(len(out), 3)
        self.assertEqual(set(out["gameTypeMode"]), {"All", "League + Cup", "League only"})
        self.assertEqual(set(out["position"]), {"Prop"})

    def test_build_lineouts_preserves_setup_value(self):
        lineouts_raw = pd.DataFrame(
            [
                {
                    "lineout_id": "L_g1_1",
                    "game_id": "g1",
                    "squad": "1st",
                    "date": "2025-09-20",
                    "opposition": "Haywards Heath",
                    "half": 1,
                    "numbers": "7",
                    "setup": "Split",
                    "call": "C1",
                    "call_type": "Sandy",
                    "dummy": False,
                    "area": "Front",
                    "hooker": "Hooker A",
                    "jumper": "Jumper A",
                    "won": True,
                    "notes": "",
                    "drive": False,
                    "crusaders": False,
                    "transfer": False,
                    "flyby": False,
                }
            ]
        )
        games = pd.DataFrame(
            [
                {
                    "game_id": "g1",
                    "squad": "1st",
                    "date": pd.Timestamp("2025-09-20").date(),
                    "season": "2025/26",
                    "opposition": "Haywards Heath",
                }
            ]
        )

        out = self.backend._build_lineouts(lineouts_raw, games)

        self.assertEqual(len(out), 1)
        self.assertEqual(out.iloc[0]["setup"], "Split")
        self.assertEqual(out.iloc[0]["game_id"], "g1")
        self.assertEqual(out.iloc[0]["season"], "2025/26")

    def test_build_lineouts_derives_missing_dummy_from_movement(self):
        lineouts_raw = pd.DataFrame(
            [
                {
                    "lineout_id": "L_g1_1",
                    "game_id": "g1",
                    "squad": "1st",
                    "date": "2025-09-20",
                    "opposition": "Haywards Heath",
                    "half": 1,
                    "numbers": "7",
                    "setup": "Split",
                    "call": "Dummy call",
                    "call_type": "Other",
                    "movement": "Dummy",
                    "area": "Front",
                    "hooker": "Hooker A",
                    "jumper": "Jumper A",
                    "notes": "",
                }
            ]
        )
        games = pd.DataFrame(
            [
                {
                    "game_id": "g1",
                    "squad": "1st",
                    "date": pd.Timestamp("2025-09-20").date(),
                    "season": "2025/26",
                    "opposition": "Haywards Heath",
                }
            ]
        )

        out = self.backend._build_lineouts(lineouts_raw, games)

        self.assertTrue(bool(out.iloc[0]["dummy"]))
        self.assertFalse(bool(out.iloc[0]["won"]))
        self.assertFalse(bool(out.iloc[0]["drive"]))


if __name__ == "__main__":
    unittest.main()
