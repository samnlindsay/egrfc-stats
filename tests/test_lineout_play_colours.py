"""Verify Play colours in generated Lineout Deep Dive charts."""

import json
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from python.charts import lineout_breakdown_chart, lineout_trend_chart


class LineoutPlayColourTests(unittest.TestCase):
    """Keep Play charts consistent across breakdown and trend views."""

    def test_play_chart_colours_and_trend_labels(self):
        """Each play category uses its designated colour and readable labels."""
        rows = pd.DataFrame([
            {
                "play": play,
                "squad": "1st",
                "season": "2025/26",
                "game_type": "League",
                "thrower": "Thrower",
                "jumper": "Jumper",
                "area": "Front",
                "numbers": "5",
                "won": int(play != "Lost"),
            }
            for play in ("Hot", "Cold", "Flyby", "Lost")
        ])
        with tempfile.TemporaryDirectory() as directory:
            breakdown_path = Path(directory) / "breakdown.json"
            trend_path = Path(directory) / "trend.json"
            lineout_breakdown_chart(df=rows, breakdown="play", output_file=breakdown_path)
            lineout_trend_chart(df=rows, breakdown="play", output_file=trend_path)
            breakdown = json.loads(breakdown_path.read_text())
            trend = json.loads(trend_path.read_text())

        expected = {
            "domain": ["Hot", "Flyby", "Cold", "Lost"],
            "range": ["#991515", "#6f42c1", "blue", "#000000"],
        }
        self.assertEqual(breakdown["encoding"]["color"]["scale"], expected)
        self.assertEqual(breakdown["encoding"]["x"]["sort"], expected["domain"])
        self.assertEqual(trend["layer"][0]["encoding"]["color"]["scale"], expected)
        self.assertEqual(trend["layer"][0]["encoding"]["color"]["sort"], expected["domain"])
        expected_stack_order = (
            "datum.play == 'Hot' ? 0 : datum.play == 'Flyby' ? 1 : "
            "datum.play == 'Cold' ? 2 : datum.play == 'Lost' ? 3 : 999"
        )
        for layer in trend["layer"]:
            stack_order = next(
                transform["calculate"]
                for transform in layer["transform"]
                if transform.get("as") == "stack_order"
            )
            self.assertEqual(stack_order, expected_stack_order)
        labels = next(
            transform["calculate"]
            for transform in trend["layer"][1]["transform"]
            if transform.get("as") == "text_label_color"
        )
        for play in expected["domain"]:
            self.assertIn(f"datum.play == '{play}' ? 'white'", labels)


if __name__ == "__main__":
    unittest.main()
