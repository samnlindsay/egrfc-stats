"""Regression tests for the squad overlap chart."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import duckdb

from python.charts import squad_overlap_chart


class SquadOverlapChartTests(unittest.TestCase):
    def test_summary_retains_groups_and_diverging_positions(self) -> None:
        """Keep season and unit labels while positioning each squad category."""
        with duckdb.connect() as con, tempfile.TemporaryDirectory() as directory:
            con.execute(
                """CREATE TABLE player_appearances (
                    season VARCHAR, player VARCHAR, squad VARCHAR, unit VARCHAR
                )"""
            )
            con.execute(
                """INSERT INTO player_appearances VALUES
                    ('2024/25', 'First', '1st', 'Forwards'),
                    ('2024/25', 'Both', '1st', 'Forwards'),
                    ('2024/25', 'Both', '2nd', 'Forwards'),
                    ('2024/25', 'Second', '2nd', 'Backs'),
                    ('2023/24', 'Another', '1st', 'Backs')"""
            )
            output = Path(directory) / "overlap.json"
            squad_overlap_chart(SimpleNamespace(con=con), output_file=str(output))
            spec = json.loads(output.read_text())
            rows = next(
                dataset for dataset in spec["datasets"].values()
                if dataset and "category" in dataset[0]
            )
            summaries = {
                (row["season"], row["unit"], row["category"]): row for row in rows
            }
            self.assertEqual(len(summaries), 8)
            for category, start, end in (
                ("2nd XV", -0.5, -1 / 6),
                ("Both", -1 / 6, 1 / 6),
                ("1st XV", 1 / 6, 0.5),
            ):
                row = summaries[("2024/25", "Total", category)]
                self.assertEqual(row["players"], 1)
                self.assertAlmostEqual(row["percentage_start"], start)
                self.assertAlmostEqual(row["percentage_end"], end)
            self.assertEqual(summaries[("2024/25", "Forwards", "Both")]["players"], 1)
            self.assertEqual(summaries[("2024/25", "Backs", "2nd XV")]["players"], 1)
            self.assertEqual(summaries[("2023/24", "Backs", "1st XV")]["players"], 1)


if __name__ == "__main__":
    unittest.main()
