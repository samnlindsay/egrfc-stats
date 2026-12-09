"""Offline regression checks for the notebook-free in-game report workflow."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pypdf import PdfReader, PdfWriter

from python import in_game_report


def fixture_snapshot(game_id: str) -> dict:
    """Create complete, predictable normalized data for a small match."""
    summary = []
    periods = [
        ("Full Game", "full_game"), ("Halves", "first_half"), ("Halves", "second_half"),
        ("Quarters", "quarter_1"), ("Quarters", "quarter_2"),
        ("Quarters", "quarter_3"), ("Quarters", "quarter_4"),
    ]
    for section, period in periods:
        for team in ("EG", "Visitors"):
            for outcome, count in ((None, 10), ("+", 3), ("-", 2), ("Miss", 1)):
                summary.append({
                    "game_id": game_id, "section": section, "period": period,
                    "metric": "Tackles", "team": team, "outcome": outcome,
                    "count": count, "is_total": False, "source_header": team, "source_row": 1,
                })
    for team in ("EG", "Visitors"):
        for outcome, count in ((None, 10), ("+", 6), ("-", 4)):
            summary.append({
                "game_id": game_id, "section": "Full Game", "period": "full_game",
                "metric": "Ruck Speed", "team": team, "outcome": outcome,
                "count": count, "is_total": False, "source_header": team, "source_row": 1,
            })
    possession = []
    for period in ("Full game", "Start-20", "20-HT", "2nd-60", "60-End"):
        for measure, seconds in (
            ("EG in opposition half (Visitors)", 60), ("EG in own half", 30),
            ("Visitors in EG's half", 40), ("Visitors in own half", 70),
            ("Total ball in play", 200),
        ):
            possession.append({
                "game_id": game_id, "measure": measure, "period": period,
                "duration_seconds": seconds, "duration_text": f"{seconds // 60:02d}:{seconds % 60:02d}",
            })
    return {
        "source": {"id": "test-file", "name": "Example"},
        "summary": summary, "possession": possession, "events": [{"game_id": game_id}],
        "warnings": [],
    }


def write_pdf(html: Path, pdf: Path) -> Path:
    """Replace browser printing with a real, small PDF for offline tests."""
    if not html.is_file():
        raise FileNotFoundError(html)
    writer = PdfWriter()
    writer.add_blank_page(width=1200, height=675)
    with pdf.open("wb") as stream:
        writer.write(stream)
    writer.close()
    return pdf


class InGameReportTests(unittest.TestCase):
    """Check the complete cached report workflow and CLI selection."""

    def test_cached_report_generates_dashboard_charts_and_combined_pdf(self) -> None:
        game_id = "fixture"
        fixture = {
            "game_id": game_id, "date": "2026-10-17", "squad": "1st",
            "opposition": "Visitors", "home_away": "H", "score_for": 20, "score_against": 10,
        }
        registry = {"reports": [{"file_id": "test-file", "date": "2026-10-17", "squad": "1st"}]}
        set_piece = [
            {"game_id": game_id, "team": team, "scrums_total": 10, "scrums_won": 8,
             "lineouts_total": 12, "lineouts_won": 9, "entries_22m": 4,
             "tries": 2, "tries_per_entry": 0.5, "points_per_entry": 5}
            for team in ("EGRFC", "Opposition")
        ]
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "data/backend").mkdir(parents=True)
            (root / "data/backend/games.json").write_text(json.dumps([fixture]), encoding="utf-8")
            (root / "data/backend/set_piece.json").write_text(json.dumps(set_piece), encoding="utf-8")
            (root / "css").mkdir()
            (root / "img/logos").mkdir(parents=True)
            shutil.copy(in_game_report.PROJECT_ROOT / "css/variables.css", root / "css/variables.css")
            shutil.copy(in_game_report.PROJECT_ROOT / "img/logos/EastGrinstead.png", root / "img/logos/EastGrinstead.png")
            registry_path = root / "registry.json"
            registry_path.write_text(json.dumps(registry), encoding="utf-8")
            reports = root / "reports"
            match_dir = reports / game_id
            match_dir.mkdir(parents=True)
            (match_dir / "in_game_stats.json").write_text(json.dumps(fixture_snapshot(game_id)), encoding="utf-8")
            with patch.object(in_game_report, "PROJECT_ROOT", root), \
                    patch.object(in_game_report, "InGameStatsSource") as source, \
                    patch.object(in_game_report, "export_dashboard_pdf", side_effect=write_pdf), \
                    redirect_stdout(StringIO()):
                in_game_report.main(["--date", "2026-10-17", "--squad", "1st",
                                     "--registry", str(registry_path), "--output-dir", str(reports)])
                source.assert_not_called()
            dashboard = match_dir / "dashboard"
            payload = json.loads((dashboard / f"{game_id}.json").read_text(encoding="utf-8"))
            self.assertEqual(payload["title"], "East Grinstead 20 - 10 Visitors")
            self.assertEqual(payload["tackles"][0]["Made"], 9)
            self.assertEqual(payload["ruck_speed"][0]["under_3_secs"], 6)
            self.assertEqual(payload["territory"]["EG"], 0.65)
            html = (dashboard / f"{game_id}.html").read_text(encoding="utf-8")
            self.assertIn("East Grinstead 20 - 10 Visitors", html)
            self.assertIn("<svg", html)
            self.assertEqual(len(list((match_dir / "charts").glob("*.json"))), 7)
            self.assertEqual(len(list(dashboard.glob("in_game_*.html"))), 7)
            self.assertEqual(len(PdfReader(reports / "all_in_game_reports.pdf").pages), 1)

    def test_refresh_and_selectors(self) -> None:
        report = {"game_id": "fixture", "file_id": "test-file"}
        match = {"game_id": "fixture"}
        stats = {"source": {"name": "Example"}, "warnings": []}
        with TemporaryDirectory() as directory, \
                patch.object(in_game_report, "load_report_registry", return_value={"test-file": report}), \
                patch.object(Path, "read_text", return_value="[]"), \
                patch.object(in_game_report, "select_registered_report", return_value={"report": report, "match": match}) as select, \
                patch.object(in_game_report, "load_report_snapshot", return_value=stats) as load, \
                patch.object(in_game_report, "InGameStatsSource") as source, \
                patch.object(in_game_report, "fetch_report_snapshot", return_value=stats) as fetch, \
                patch.object(in_game_report, "build_dashboard", return_value=Path("dashboard.html")), \
                patch.object(in_game_report, "export_dashboard_pdf", return_value=Path("fixture.pdf")), \
                patch.object(in_game_report, "combine_registered_reports", return_value=(Path("all.pdf"), ["fixture"], [])), \
                redirect_stdout(StringIO()):
            in_game_report.main(["--refresh", "--credentials", "credentials.json", "--output-dir", directory])
            load.assert_not_called()
            source.assert_called_once_with(Path("credentials.json"), "test-file")
            fetch.assert_called_once()
            self.assertIsNone(select.call_args.args[2])

    def test_missing_cache_is_fetched_and_fetch_errors_propagate(self) -> None:
        report = {"game_id": "fixture", "file_id": "test-file"}
        match = {"game_id": "fixture"}
        stats = {"source": {"name": "Example"}, "warnings": ["Source warning"]}
        with TemporaryDirectory() as directory, \
                patch.object(in_game_report, "load_report_registry", return_value={"test-file": report}), \
                patch.object(Path, "read_text", return_value="[]"), \
                patch.object(in_game_report, "select_registered_report", return_value={"report": report, "match": match}), \
                patch.object(in_game_report, "load_report_snapshot", return_value=None), \
                patch.object(in_game_report, "InGameStatsSource") as source, \
                patch.object(in_game_report, "fetch_report_snapshot", return_value=stats) as fetch, \
                patch.object(in_game_report, "build_dashboard", return_value=Path("dashboard.html")) as build, \
                patch.object(in_game_report, "export_dashboard_pdf", return_value=Path("fixture.pdf")), \
                patch.object(in_game_report, "combine_registered_reports", return_value=(Path("all.pdf"), ["fixture"], ["other"])), \
                redirect_stdout(StringIO()) as output:
            args = ["--report", "fixture", "--output-dir", directory]
            in_game_report.main(args)
            source.assert_called_once()
            fetch.assert_called_once()
            self.assertIn("Source warning: Source warning", output.getvalue())
            self.assertIn("Not yet generated: other", output.getvalue())
            fetch.side_effect = RuntimeError("Drive unavailable")
            build.reset_mock()
            with self.assertRaisesRegex(RuntimeError, "Drive unavailable"):
                in_game_report.main(args)
            build.assert_not_called()

    def test_invalid_selector_combinations_are_rejected(self) -> None:
        for args in (["--date", "2026-10-17"], ["--squad", "1st"],
                     ["--report", "fixture", "--date", "2026-10-17", "--squad", "1st"]):
            with self.subTest(args=args), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                in_game_report.main(args)


if __name__ == "__main__":
    unittest.main()
