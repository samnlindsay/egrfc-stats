"""Offline checks for match-level try attribution and bench classification."""

import json
import tempfile
import unittest
from pathlib import Path

from python.backend import BackendConfig, BackendDatabase, EXPORT_VIEW_NAMES, _canonical_player_name


class TriesByPositionTests(unittest.TestCase):
    """Keep actual selections distinct from inferred bench units."""

    def setUp(self) -> None:
        """Create a fresh canonical schema without contacting data sources."""
        self.temp_dir = tempfile.TemporaryDirectory()
        self.backend = BackendDatabase(BackendConfig(
            db_path=str(Path(self.temp_dir.name) / "tries.duckdb"),
            export_dir=str(Path(self.temp_dir.name) / "exports"),
        ))
        self.backend.reset_schema()
        self.backend.con.execute(
            """
            INSERT INTO games (game_id, date, season, squad, game_type, tries_scorers)
            VALUES ('match', '2025-01-01', '2024/25', '1st', 'League',
                '{"Prop":2,"Half":1,"Bench Back":3,"Bench Only":1,"Tie":1,"Missing":2,"Synthetic":1}'),
                ('other', '2025-01-02', '2024/25', '2nd', 'Cup', '{"Prop":1}'),
                ('empty', '2025-01-03', '2024/25', '1st', 'Friendly', NULL)
            """
        )
        for player, number, position, backfill in [
            ("Prop", 1, "Prop", False), ("Half", 9, "Scrum Half", False),
            ("Bench Back", 20, "Bench", False), ("Bench Only", 16, "Bench", False),
            ("Tie", 17, "Bench", False), ("Synthetic", 1, "Prop", True),
        ]:
            self.backend.con.execute(
                """INSERT INTO player_appearances
                    (game_id, date, season, squad, player, number, position, is_backfill)
                    VALUES ('match', '2025-01-01', '2024/25', '1st', ?, ?, ?, ?)""",
                [player, number, position, backfill],
            )
        for date, player, number in [
            ("2024-01-01", "Bench Back", 14), ("2024-01-01", "Tie", 8),
            ("2024-01-02", "Tie", 10),
        ]:
            self.backend.con.execute(
                """INSERT INTO player_appearances (date, squad, player, number, game_id)
                    VALUES (?, '2nd', ?, ?, ?)""",
                [date, player, number, date],
            )
        self.backend.create_tries_by_position_view()

    def tearDown(self) -> None:
        """Close the in-memory connection."""
        self.backend.close()
        self.temp_dir.cleanup()

    def test_selected_position_and_counts_are_match_specific(self) -> None:
        """Use the game lineup, not a player's primary position or another match."""
        rows = self.backend.query("SELECT * FROM v_tries_by_position")
        self.assertEqual(int(rows.tries.sum()), 12)
        prop = rows[(rows.player == "Prop") & (rows.game_id == "match")].iloc[0]
        self.assertEqual((prop.starting_number, prop.position_group, prop.unit), (1, "Front Row", "Forwards"))
        other = rows[rows.game_id == "other"].iloc[0]
        self.assertEqual(other.position_group, "Unknown")
        self.assertEqual(other.game_type, "Cup")
        self.assertEqual(rows[rows.player == "Half"].iloc[0].position_group, "Half Backs")

    def test_bench_units_and_unknown_lineups(self) -> None:
        """Infer bench units only; default ties/no starts, retain missing evidence."""
        rows = self.backend.query("SELECT * FROM v_tries_by_position WHERE game_id = 'match'").set_index("player")
        self.assertEqual(rows.loc["Bench Back", "position_group"], "Bench")
        self.assertEqual(rows.loc["Bench Back", "unit"], "Backs")
        self.assertEqual(rows.loc["Bench Only", "unit"], "Forwards")
        self.assertEqual(rows.loc["Tie", "unit"], "Forwards")
        for player in ["Missing", "Synthetic"]:
            self.assertEqual(rows.loc[player, "unit"], "Unknown")

    def test_all_starting_groups_and_export_registration(self) -> None:
        """Cover every shirt number and keep the view in normal JSON exports."""
        expected = ["Front Row"] * 3 + ["Second Row"] * 2 + ["Back Row"] * 3 + [
            "Half Backs", "Half Backs", "Back Three", "Centres", "Centres", "Back Three", "Back Three",
        ]
        for number, group in enumerate(expected, 1):
            self.backend.con.execute(
                "UPDATE player_appearances SET number = ? WHERE game_id = 'match' AND player = 'Prop'",
                [number],
            )
            actual = self.backend.query(
                "SELECT position_group FROM v_tries_by_position WHERE game_id = 'match' AND player = 'Prop'"
            ).iloc[0, 0]
            self.assertEqual(actual, group, number)
        self.assertIn("v_tries_by_position", EXPORT_VIEW_NAMES)
        self.backend.reset_schema()
        self.backend.create_views()
        self.assertTrue(self.backend.query("SELECT * FROM v_tries_by_position").empty)

    def test_normal_export_contains_match_level_position_evidence(self) -> None:
        """Publish the new view through the standard export pipeline."""
        self.backend.create_views()
        self.backend.export_tables()
        rows = json.loads((self.backend.export_root / "v_tries_by_position.json").read_text())
        self.assertEqual(sum(row["tries"] for row in rows), 12)
        prop = next(row for row in rows if row["game_id"] == "match" and row["player"] == "Prop")
        self.assertEqual(prop["starting_number"], 1)
        self.assertEqual(prop["date"], "2025-01-01")
        self.assertEqual(prop["position"], "Prop")

    def test_known_aliases_resolve_without_guessing_other_players(self) -> None:
        """Resolve explicit aliases on both sides while preserving scorer totals."""
        self.backend.con.execute(
            """UPDATE games SET tries_scorers =
                '{"Benjamin Tottman":2,"Aaronn Boczek":1,"Ben Someone":1}'
                WHERE game_id = 'match'"""
        )
        for player, number, position in [
            ("Ben Tottman", 2, "Hooker"), ("Aaron Boczek", 8, "Number 8"),
        ]:
            self.backend.con.execute(
                """INSERT INTO player_appearances (game_id,date,squad,player,number,position)
                    VALUES ('match','2025-01-01','1st',?,?,?)""",
                [player, number, position],
            )
        rows = self.backend.query("SELECT * FROM v_tries_by_position WHERE game_id='match'").set_index("player")
        self.assertEqual(rows.loc["Benjamin Tottman", "matched_player"], "Ben Tottman")
        self.assertEqual(rows.loc["Aaronn Boczek", "starting_number"], 8)
        self.assertEqual(rows.loc["Ben Someone", "position_group"], "Unknown")
        self.assertEqual(rows.tries.sum(), 4)
        self.backend.con.execute(
            """INSERT INTO player_appearances (game_id,date,squad,player,number,position)
                VALUES ('match','2025-01-01','1st','Benjamin Tottman',16,'Bench')"""
        )
        ambiguous = self.backend.query(
            "SELECT * FROM v_tries_by_position WHERE game_id='match' AND player='Benjamin Tottman'"
        )
        self.assertEqual(len(ambiguous), 1)
        self.assertEqual(ambiguous.iloc[0].position_group, "Unknown")

    def test_confirmed_scorer_aliases_use_shared_resolution(self) -> None:
        """Resolve confirmed aliases consistently in ingestion and match joins."""
        aliases = {
            "Samuel Spriddell": "Sam Spriddell", "S Lindsay": "Sam Lindsay-McCall",
            "Benjamin Saunders": "Ben Saunders", "David Bridges": "Dave Bridges",
            "Oliver Billin": "Oli Billin", "Benjamin Beard": "Ben Beard",
            "E O'Donoghue": "Eoin O'Donoghue",
            "E O\u00e2\u0080\u0099Donoghue": "Eoin O'Donoghue",
            "Christopher May-Miller": "Chris May-Miller", "D Arnold": "Dan Arnold",
            "J Skipworth": "Jack Skipworth", "William Roberts": "Will Roberts",
            "M Brooke": "Matt Brooke", "Samuel Musgrave": "Sam Musgrave",
            "Alexander Jackson": "Alex Jackson", "B Gray": "Ben Gray",
            "Charles Pullen": "Charlie Pullen", "Daniel Billin": "Dan Billin",
            "H Weller": "Henry Weller", "R Thomas": "Ryland Thomas",
        }
        for index, (alias, canonical) in enumerate(aliases.items()):
            self.assertEqual(_canonical_player_name(alias), canonical)
            game_id = f"alias-{index}"
            self.backend.con.execute(
                """INSERT INTO games (game_id,date,squad,tries_scorers)
                    VALUES (?, '2025-01-02','1st',?)""",
                [game_id, json.dumps({alias: 1})],
            )
            self.backend.con.execute("DELETE FROM player_appearances WHERE player = ?", [canonical])
            self.backend.con.execute(
                """INSERT INTO player_appearances (game_id,date,squad,player,number,position)
                    VALUES (?,'2025-01-02','1st',?,2,'Hooker')""",
                [game_id, canonical],
            )
            row = self.backend.query("SELECT * FROM v_tries_by_position WHERE game_id = ?", [game_id]).iloc[0]
            self.assertEqual(row.matched_player, canonical, alias)
            self.assertEqual(row.position_group, "Front Row", alias)


if __name__ == "__main__":
    unittest.main()
