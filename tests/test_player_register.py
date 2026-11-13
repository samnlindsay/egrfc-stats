"""Regression checks for the club player register."""

from datetime import date
import json
from pathlib import Path
import re
import unittest

import duckdb

from python.player_register import activity_group, register_data, register_html


class PlayerRegisterTests(unittest.TestCase):
    """Keep period counts independent of club-wide activity."""

    def setUp(self) -> None:
        """Create a minimal canonical appearance fixture."""
        self.connection = duckdb.connect(":memory:")
        self.connection.execute(
            """CREATE TABLE player_appearances (
                player TEXT, game_id TEXT, date DATE, squad TEXT,
                position TEXT, is_starter BOOLEAN)"""
        )
        self.connection.executemany(
            "INSERT INTO player_appearances VALUES (?, ?, ?, ?, ?, ?)",
            [
                ("Current", "g1", "2024-10-01", "1st", "Prop", True),
                ("Current", "g2", "2024-10-08", "2nd", "Hooker", True),
                ("Current", "g3", "2026-09-01", "2nd", "Bench", False),
                ("Current", "future", "2027-01-01", "1st", "Prop", True),
                ("Inactive", "g4", "2024-10-01", "2nd", "Bench", False),
                ("Outside", "g5", "2020-01-01", "1st", "Wing", True),
            ],
        )

    def tearDown(self) -> None:
        """Close the isolated database."""
        self.connection.close()

    def test_period_counts_and_positions_use_period_but_recency_uses_as_of(self) -> None:
        """Later games update activity, not period totals or positions."""
        result = register_data(self.connection, date(2024, 1, 1), date(2024, 12, 31), date(2026, 11, 9))
        current, inactive = result["players"]
        self.assertEqual(current["games"], 2)
        self.assertEqual((current["first_games"], current["second_games"]), (1, 1))
        self.assertEqual(current["career_games"], 3)
        self.assertEqual(current["positions"], {"Prop": 1, "Hooker": 1})
        self.assertEqual(current["activity"], "Active this season")
        self.assertEqual(current["last_appearance"], "2026-09-01")
        self.assertEqual(inactive["activity"], "2-3 years")
        self.assertEqual(inactive["primary_position"], "Unknown")

    def test_activity_boundaries(self) -> None:
        """Use season boundaries first, then completed calendar years."""
        as_of = date(2026, 11, 9)
        for last, expected in (
            (date(2026, 7, 1), "Active this season"),
            (date(2026, 6, 30), "Within the last year"),
            (date(2025, 11, 10), "Within the last year"),
            (date(2025, 11, 9), "1-2 years"),
            (date(2021, 11, 10), "4-5 years"),
            (date(2021, 11, 9), "5 years +"),
        ):
            with self.subTest(last=last):
                self.assertEqual(activity_group(last, as_of), expected)
        self.assertEqual(activity_group(date(2026, 6, 1), date(2026, 6, 30)), "Active this season")
        self.assertEqual(activity_group(date(2024, 2, 29), date(2025, 2, 28)), "Within the last year")

    def test_invalid_dates_and_empty_period(self) -> None:
        """Reject reversed or future ranges and allow an empty register."""
        with self.assertRaises(ValueError):
            register_data(self.connection, date(2026, 1, 1), date(2027, 1, 1), date(2026, 11, 9))
        result = register_data(self.connection, date(2010, 1, 1), date(2010, 12, 31), date(2026, 11, 9))
        self.assertEqual(result["players"], [])

    def test_portable_html_embeds_assets_and_safely_serializes_names(self) -> None:
        """Player names cannot terminate the data script or inject markup."""
        name = '</script><img src=x onerror="alert(1)">'
        self.connection.execute(
            "INSERT INTO player_appearances VALUES (?, ?, ?, ?, ?, ?)",
            [name, "unsafe", "2024-10-01", "1st", "Wing", True],
        )
        data = register_data(self.connection, date(2024, 1, 1), date(2024, 12, 31), date(2026, 11, 9))
        root = Path(__file__).resolve().parents[1]
        rendered = register_html(data, root)
        self.assertNotIn(name, rendered)
        payload = re.search(r'<script id="register-data" type="application/json">(.*?)</script>', rendered, re.DOTALL).group(1)
        self.assertEqual(json.loads(payload), data)
        self.assertIn((root / "js" / "player-register-report.js").read_text(encoding="utf-8"), rendered)
        self.assertIn((root / "css" / "player-register-report.css").read_text(encoding="utf-8"), rendered)
        self.assertIn('id="print-views"', rendered)

    def test_duplicate_rows_do_not_inflate_counts_and_bounds_are_inclusive(self) -> None:
        """Count both endpoint dates once, including bench appearances."""
        self.connection.execute("INSERT INTO player_appearances SELECT * FROM player_appearances WHERE game_id = 'g1'")
        result = register_data(self.connection, date(2024, 10, 1), date(2024, 10, 8), date(2026, 11, 9))
        current = next(player for player in result["players"] if player["player"] == "Current")
        self.assertEqual(current["games"], 2)
        self.assertEqual(current["positions"], {"Prop": 1, "Hooker": 1})


if __name__ == "__main__":
    unittest.main()