"""Regression tests for team sheet player labels."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import duckdb

from python.charts import opposition_profile_team_sheets_chart, team_sheets_chart


class TeamSheetsChartTests(unittest.TestCase):
    def test_player_labels_for_both_schemas_and_charts(self) -> None:
        """Render both queries with ordinary and hyphenated surnames."""
        for canonical in (False, True):
            with self.subTest(canonical=canonical), duckdb.connect() as con:
                con.execute(
                    """CREATE TABLE games (
                        game_id VARCHAR, date DATE, opposition VARCHAR, season VARCHAR,
                        game_type VARCHAR, squad VARCHAR, home_away VARCHAR
                    )"""
                )
                con.execute(
                    """INSERT INTO games VALUES
                        ('game', '2025-01-01', 'Opposition', '2024/25', 'League', '1st', 'Home')"""
                )
                number_column = "number" if canonical else "shirt_number"
                con.execute(
                    f"""CREATE TABLE player_appearances (
                        game_id VARCHAR, player VARCHAR, position VARCHAR, {number_column} INTEGER
                    )"""
                )
                con.execute(
                    """INSERT INTO player_appearances VALUES
                        ('game', 'Alex Smith', 'Prop', 1),
                        ('game', 'Sam Smith-Jones', 'Hooker', 2)"""
                )
                if canonical:
                    con.execute("CREATE TABLE season_scorers (player VARCHAR)")
                    con.execute("CREATE TABLE players (player VARCHAR)")

                with tempfile.TemporaryDirectory() as directory:
                    for chart_fn in (team_sheets_chart, opposition_profile_team_sheets_chart):
                        with self.subTest(chart=chart_fn.__name__):
                            output = Path(directory) / "chart.json"
                            chart_fn(SimpleNamespace(con=con), output_file=str(output))
                            spec = json.loads(output.read_text())
                            rows = next(iter(spec["datasets"].values()))
                            labels = {row["player"]: row["player_label"] for row in rows}
                            self.assertEqual(labels, {
                                "Alex Smith": "Alex S",
                                "Sam Smith-Jones": "Sam SJ",
                            })


if __name__ == "__main__":
    unittest.main()
