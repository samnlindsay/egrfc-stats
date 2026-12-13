"""Offline checks for the observed in-game workbook layouts and read-only access."""

from io import BytesIO, StringIO
from contextlib import redirect_stdout
import base64
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from typing import Any, Dict
from unittest.mock import Mock, patch

from openpyxl import Workbook
from pypdf import PdfReader, PdfWriter
from requests import HTTPError

from python.in_game_stats import InGameStatsSource, GOOGLE_SHEETS_MIME_TYPE, XLSX_MIME_TYPE, fetch_report_snapshot, load_report_registry, load_report_snapshot, main, parse_workbook, report_output_directory, resolve_report_fixture, select_registered_report, validate_report_snapshot
from python.in_game_stats_pdf import browser_executable, combine_registered_reports, export_dashboard_pdf
from python.in_game_instagram_layout import build_instagram_html


def sample_snapshot() -> Dict[str, Any]:
    """Represent all observed layouts without depending on live credentials."""
    return {
        "source": {"id": "test-file", "name": "Stats.xlsx"},
        "worksheets": [
            {"title": "Stats Summary", "rows": [
                ["Full Game"], ["Name", "EG", "Horsham", "Total"],
                ["Tackles", 136, 55, 191], ["+", 26, 5, 31], ["Miss", 21, 17, 38],
                [None], ["Halves"], ["Name", "EG 1st", "Horsham 1st", "EG 2nd", "Horsham 2nd", "Total"],
                ["Tackles", 70, 34, 66, 21, 191],
                ["Quarters"], ["Name", "EG Q1", "Horsham Q1", "Total"],
                ["Tackles", 26, 16, 42],
            ]},
            {"title": "Possession & Time", "rows": [
                ["Possession & Time - Minutes:Seconds"],
                ["Measure", "Full game", "First half"],
                ["Ball out of play", "60:33", "28:56"],
            ]},
            {"title": "Events", "rows": [
                ["Code", "Labels", "Start", "End", "Notes", "Clip ID", "Team"],
                ["Tackles", "", 662.667, 670.468, "", "clip-1", "EG"],
                ["Scrum", "+", 634.973, 646.477, "note", "clip-2", "EG"],
            ]},
        ],
    }


class InGameStatsTests(unittest.TestCase):
    """Keep source distinctions and fail explicitly when the layout is invalid."""

    def test_dashboard_pdf_uses_print_layout(self) -> None:
        """Print the generated HTML in landscape with background colours."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            html = root / "notebook" / "match.html"
            html.parent.mkdir()
            html.write_text("<html></html>", encoding="utf-8")
            output = root / "match.pdf"
            playwright = Mock()
            browser = playwright.chromium.launch.return_value
            page = browser.new_page.return_value
            with patch("python.in_game_stats_pdf.sync_playwright") as manager, \
                    patch("python.in_game_stats_pdf.browser_executable", return_value="/browser"):
                manager.return_value.__enter__.return_value = playwright
                self.assertEqual(export_dashboard_pdf(html, output), output.resolve())
            page.goto.assert_called_once_with(html.resolve().as_uri(), wait_until="load")
            page.emulate_media.assert_called_once_with(media="print")
            self.assertEqual(page.pdf.call_args.kwargs["path"], str(output.resolve()))
            self.assertTrue(page.pdf.call_args.kwargs["print_background"])
            self.assertEqual(page.pdf.call_args.kwargs["width"], "1600px")
            self.assertEqual(page.pdf.call_args.kwargs["height"], "900px")
            browser.close.assert_called_once()

    def test_dashboard_pdf_finds_browser_override(self) -> None:
        """Allow CHROME_BIN to select an installed Chromium-based browser."""
        with TemporaryDirectory() as directory:
            browser = Path(directory) / "browser"
            browser.touch()
            with patch.dict("os.environ", {"CHROME_BIN": str(browser)}):
                self.assertEqual(browser_executable("/nonexistent"), str(browser))

    def test_instagram_html_contains_all_match_stats(self) -> None:
        """Keep the poster in 4:5 format with the fixture score and all key stats."""
        payload = {
            "game_id": "fixture",
            "territory": {"Opposition": 0.4, "EG": 0.6}, "possession": {"Opposition": 0.3, "EG": 0.7},
            "tackles": [
                {"team": "Opposition", "Made": 8, "Missed": 2, "tackle_percentage": 0.8},
                {"team": "EG", "Made": 9, "Missed": 1, "tackle_percentage": 0.9},
            ],
            "ruck_speed": [
                {"team": "Opposition", "total": 10, "under_3_secs": 4, "over_3_secs": 6},
                {"team": "EG", "total": 12, "under_3_secs": 5, "over_3_secs": 7},
            ],
            "scrums": [
                {"team": "Opposition", "won": 1, "lost": 1, "total": 2}, {"team": "EG", "won": 2, "lost": 0, "total": 2},
            ],
            "lineouts": [
                {"team": "Opposition", "won": 3, "lost": 1, "total": 4}, {"team": "EG", "won": 4, "lost": 1, "total": 5},
            ],
            "attacking": {
                "Opposition": {"entries_22m": 3, "tries": 1, "tries_per_entry": 0.3, "points_per_entry": 2.0},
                "EG": {"entries_22m": 5, "tries": 3, "tries_per_entry": 0.6, "points_per_entry": 4.0},
            },
        }
        fixture = {
            "game_id": "fixture", "date": "2026-10-17", "squad": "1st", "opposition": "Horsham II",
            "opposition_club": "Horsham", "home_away": "A", "score_for": 60, "score_against": 33,
            "competition": "League",
        }
        summary = []
        for team, source_team, values in [
            ("EG", "EG", {None: 10, "+": 4, "-": 3, "Miss": 1}),
            ("Opposition", "Horsham II", {None: 10, "+": 2, "-": 4, "Miss": 2}),
        ]:
            summary.extend({"section": "Full Game", "period": "full_game", "metric": "Tackles",
                            "team": source_team, "outcome": outcome, "count": count, "is_total": False}
                           for outcome, count in values.items())
        rendered = build_instagram_html(payload, fixture, b"club-crest", summary)
        for expected in ["width:1080px;height:1350px", "Horsham", "60", "33", "Territory", "Possession", "Tackle Success", "Ruck Speed", "Set Piece Success"]:
            self.assertIn(expected, rendered)
        self.assertNotIn("BALL IN PLAY", rendered)
        self.assertNotIn(">Attacking<", rendered)
        self.assertNotIn(">METRIC<", rendered)
        self.assertIn('y="58" text-anchor="middle" dominant-baseline="central" class="donut-value"', rendered)
        self.assertIn('stroke-width="26"', rendered)
        self.assertIn('<h2 aria-label="Tackle Success">Tackle<br>Success</h2>', rendered)
        self.assertIn('<h2 aria-label="Ruck Speed">Ruck<br>Speed</h2>', rendered)
        self.assertIn('<h2 aria-label="Set Piece Success">Set Piece<br>Success</h2>', rendered)
        self.assertNotIn('class="shared-legend"', rendered)
        for label in ("Dominant", "Neutral", "Passive", "Missed", "Won", "Lost", "&lt;3 secs", "3+ secs"):
            self.assertIn(f'>{label}</tspan>', rendered)
        self.assertIn('Dominant: 2, Neutral: 2, Passive: 4, Missed: 2', rendered)
        self.assertEqual(rendered.count('class="set-piece-item"'), 4)
        self.assertEqual(rendered.count('<b>Scrum</b>'), 2)
        self.assertEqual(rendered.count('<b>Lineout</b>'), 2)
        self.assertLess(rendered.index('<b>Scrum</b>'), rendered.index('<b>Lineout</b>'))
        self.assertIn('.set-piece-side { height:100%;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));align-items:start }', rendered)
        self.assertIn('.set-piece-item:last-child { align-self:end }', rendered)
        self.assertIn('.set-piece-label { align-self:center }', rendered)
        self.assertIn('.metric-section--tackle .metric-compare { transform:translateY(16px) }', rendered)
        self.assertIn('.metric-section--ruck .metric-compare { transform:translateY(-16px) }', rendered)
        self.assertIn('.set-piece-side:last-child { direction:rtl }', rendered)
        self.assertIn('padding:0;display:grid;grid-template-rows:165px 182px 210px 264px 269px 260px', rendered)
        self.assertIn('.metric-side .donut { width:224px;height:224px }', rendered)
        self.assertLess(rendered.index('Points per entry</b>'), rendered.index('<h2 aria-label="Tackle Success">'))
        self.assertIn('.set-piece-item:first-child>b { order:1 }', rendered)
        self.assertIn('.score { text-align:center;font-size:96px;', rendered)
        self.assertNotIn('class="score-label"', rendered)
        self.assertIn('grid-template-rows:1fr 30px;padding-bottom:7px', rendered)
        self.assertIn('.metric-section h2 { margin:0;text-align:center;font-size:32px;', rendered)
        self.assertIn('.metric-section--tackle h2,.metric-section--ruck h2 { font-size:38px }', rendered)
        self.assertIn('.metric-compare { width:90%;height:100%;margin:0 auto;', rendered)
        self.assertIn('.attack-row { width:90%;margin:0 auto;', rendered)
        background = Path(__file__).resolve().parents[1] / "img" / "EGRFC Background.png"
        self.assertIn(base64.b64encode(background.read_bytes()).decode("ascii"), rendered)
        self.assertIn('.poster::before { content:"";position:absolute;inset:165px 0 0;', rendered)
        self.assertIn('.donut-count { font:bold 14px', rendered)
        self.assertIn('.donut-segment-label { font:8px', rendered)
        self.assertIn('.share-row { width:90%;margin:0 auto;', rendered)
        self.assertIn('.share-row span { justify-self:center }', rendered)
        self.assertIn('track.style.width = `${right - left}px`;', rendered)
        self.assertIn('.share-track { width:calc(45% + 125px);height:30px;margin:0 auto;', rendered)
        self.assertNotIn('<img ', rendered)
        self.assertNotIn('class="team-logo', rendered)
        self.assertEqual(rendered.count('class="share-metric"'), 2)
        self.assertEqual(rendered.count('class="attack-row"'), 3)
        self.assertNotIn('background:rgba(235,240,246', rendered)
        self.assertNotIn('background:rgba(255,255,255,.50)', rendered)
        self.assertNotIn('box-shadow:inset 0 1px', rendered)
        self.assertIn('filter:drop-shadow(0 0 3px rgba(255,255,255,.65))', rendered)
        self.assertIn('text-shadow:0 1px 3px #10172a', rendered)
        self.assertIn('.donut { width:172px;height:172px;', rendered)
        self.assertIn("flex-direction:column", rendered)
        self.assertIn("align-items:center", rendered)
        self.assertIn('class="donut-value">40%</text>', rendered)
        self.assertIn('class="donut-value">42%</text>', rendered)
        self.assertNotIn('class="donut-sub">made', rendered)
        self.assertNotIn('class="donut-sub">won rate', rendered)
        self.assertIn("Dominant", rendered)
        self.assertIn("Neutral", rendered)
        self.assertIn("Missed", rendered)
        self.assertNotIn("Try rate", rendered)
        self.assertLess(rendered.index("Tries</b>"), rendered.index("22m entries</b>"))
        self.assertLess(rendered.index("22m entries</b>"), rendered.index("Points per entry</b>"))
        self.assertEqual(rendered.count('class="donut"'), 8)
        self.assertIn('<b class="score">33 - 60</b>', rendered)
        self.assertLess(rendered.index('>Horsham</span>'), rendered.index('>East Grinstead</span>'))
        fixture["home_away"] = "H"
        home_rendered = build_instagram_html(payload, fixture, b"club-crest", summary)
        self.assertIn('>East Grinstead</span><b class="score">60 - 33</b>', home_rendered)

        fixture.update({"opposition": "Lewes", "opposition_club": "Lewes", "home_away": "H",
                "score_for": 33, "score_against": 3})
        lewes_summary = [dict(row, team="Lewes") if row["team"] == "Horsham II" else row
                 for row in summary]
        lewes_rendered = build_instagram_html(payload, fixture, b"club-crest", lewes_summary)
        self.assertIn('<b class="score">33 - 3</b>', lewes_rendered)
        self.assertNotIn('<img ', lewes_rendered)

    def test_combine_registered_pdfs_in_match_order(self) -> None:
        """Combine existing pages chronologically and disclose missing reports."""
        games = [
            {"game_id": "game_later", "date": "2026-12-05", "squad": "1st", "opposition": "Lewes", "home_away": "H", "score_for": 33, "score_against": 3},
            {"game_id": "game_earlier", "date": "2026-10-17", "squad": "1st", "opposition": "Horsham", "home_away": "A", "score_for": 60, "score_against": 33},
            {"game_id": "game_missing", "date": "2026-12-12", "squad": "1st", "opposition": "Test", "home_away": "H", "score_for": 10, "score_against": 5},
        ]
        reports = {str(index): {"date": game["date"], "squad": game["squad"]} for index, game in enumerate(games)}
        reports["unresolved"] = {"date": "2030-01-01", "squad": "2nd"}
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for game, width in [("game_earlier", 300), ("game_later", 600)]:
                path = root / game / f"{game}.pdf"
                path.parent.mkdir()
                writer = PdfWriter()
                writer.add_blank_page(width=width, height=200)
                with path.open("wb") as stream:
                    writer.write(stream)
                writer.close()
            output, included, missing = combine_registered_reports(reports, games, root)
            self.assertEqual(included, ["game_earlier", "game_later"])
            self.assertEqual(missing[0], "game_missing")
            self.assertIn("2030-01-01", missing[1])
            self.assertEqual([int(page.mediabox.width) for page in PdfReader(output).pages], [300, 600])
            self.assertTrue((root / "game_earlier" / "game_earlier.pdf").is_file())
            with self.assertRaises(FileNotFoundError):
                combine_registered_reports({"missing": reports["2"]}, games, root)

    def test_report_registry_validation(self) -> None:
        """Bind each source to one fixture and a safe output directory."""
        with TemporaryDirectory() as directory:
            path = Path(directory) / "reports.json"
            reports = [{"file_id": "file_1", "date": "2026-10-17", "squad": "1st"}]
            path.write_text(json.dumps({"reports": reports}), encoding="utf-8")
            self.assertEqual(load_report_registry(path), {"file_1": reports[0]})
            self.assertEqual(report_output_directory("2026-10-17_1st_Horsham", Path(directory)), Path(directory) / "2026-10-17_1st_Horsham")
            with self.assertRaises(ValueError):
                report_output_directory("../other", Path(directory))
            reports.append({"file_id": "file_1", "date": "2026-10-17", "squad": "2nd"})
            path.write_text(json.dumps({"reports": reports}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                load_report_registry(path)

    def test_select_registered_report_by_game_id(self) -> None:
        """Select reports by canonical game without exposing the source ID."""
        games = [{"game_id": "2026-10-17_1st_Horsham", "date": "2026-10-17", "squad": "1st", "opposition": "Horsham", "home_away": "A", "score_for": 60, "score_against": 33}]
        entry = {"file_id": "file_1", "date": "2026-10-17", "squad": "1st"}
        selection = select_registered_report({"file_1": entry}, games, "2026-10-17_1st_Horsham")
        self.assertEqual(selection["report"]["file_id"], "file_1")
        self.assertEqual(selection["match"]["game_id"], "2026-10-17_1st_Horsham")
        with self.assertRaisesRegex(ValueError, "found 2"):
            select_registered_report({"file_1": entry, "file_2": {**entry, "file_id": "file_2"}}, games, "2026-10-17_1st_Horsham")
        with self.assertRaises(ValueError):
            select_registered_report({"file_1": entry}, games, "file_1")

    def test_cli_match_selectors_use_game_named_output(self) -> None:
        """Both CLI selector styles pass a game-named directory to the fetcher."""
        game_id = "2026-10-17_1st_Horsham"
        entry = {"file_id": "file_1", "game_id": game_id}
        parsed = {"summary": [{}], "possession": [{}], "events": [{}], "warnings": []}
        for arguments in (["--report", game_id], ["--date", "2026-10-17", "--squad", "1st"]):
            with self.subTest(arguments=arguments), patch.object(sys, "argv", ["in_game_stats", *arguments]), \
                    patch("python.in_game_stats.load_report_registry", return_value={"file_1": entry}), \
                    patch.object(Path, "read_text", return_value="[]"), \
                    patch("python.in_game_stats.resolve_report_fixture", return_value={"game_id": game_id}), \
                    patch("python.in_game_stats.select_registered_report", return_value={"report": entry, "match": {}}) as select, \
                    patch("python.in_game_stats.InGameStatsSource"), \
                    patch("python.in_game_stats.fetch_report_snapshot", return_value=parsed) as fetch, \
                    redirect_stdout(StringIO()):
                main()
                self.assertEqual(select.call_args.args[2], game_id)
                self.assertEqual(fetch.call_args.args[1].name, game_id)

    def test_match_ambiguity_can_be_resolved_with_both_fields(self) -> None:
        """Require both squad and opposition when either alone is ambiguous."""
        games = [
            {"game_id": "one", "date": "2026-10-17", "squad": "1st", "opposition": "Horsham II", "opposition_club": "Horsham", "home_away": "A", "score_for": 60, "score_against": 33},
            {"game_id": "two", "date": "2026-10-17", "squad": "2nd", "opposition": "Horsham III", "opposition_club": "Horsham", "home_away": "H", "score_for": 12, "score_against": 7},
        ]
        with self.assertRaisesRegex(ValueError, "found 2"):
            resolve_report_fixture({"date": "2026-10-17", "opposition": "Horsham"}, games)
        self.assertEqual(resolve_report_fixture({"date": "2026-10-17", "opposition": "Horsham", "squad": "1st"}, games)["game_id"], "one")
        self.assertEqual(resolve_report_fixture({"date": "2026-10-17", "opposition": "horsham iii"}, games)["game_id"], "two")

    def test_resolve_fixture_home_and_away(self) -> None:
        """Derive title and date from the canonical match, respecting venue."""
        fixture = {"game_id": "fixture", "date": "2026-10-17", "squad": "1st", "opposition": "Horsham II", "opposition_club": "Horsham", "home_away": "A", "score_for": 60, "score_against": 33}
        report = {"date": "2026-10-17", "squad": "1st"}
        self.assertEqual(resolve_report_fixture(report, [fixture])["title"], "Horsham 33 - 60 East Grinstead")
        fixture["home_away"] = "H"
        result = resolve_report_fixture({"date": "2026-10-17", "opposition": "horsham ii"}, [fixture])
        self.assertEqual(result["title"], "East Grinstead 60 - 33 Horsham")
        self.assertEqual(result["date"], "17/10/2026")
        with self.assertRaises(ValueError):
            resolve_report_fixture({"date": "2026-10-18", "squad": "1st"}, [fixture])
        with self.assertRaisesRegex(ValueError, "found 2"):
            resolve_report_fixture(report, [fixture, {**fixture, "game_id": "fixture-2"}])

    def test_report_snapshot_identity(self) -> None:
        """Refuse to mix a registered fixture with another source or opponent."""
        parsed = parse_workbook(sample_snapshot(), game_id="fixture")
        report = {"game_id": "fixture", "file_id": "test-file"}
        validate_report_snapshot(parsed, report)
        for field, value in [("game_id", "wrong"), ("file_id", "wrong")]:
            with self.assertRaises(ValueError):
                validate_report_snapshot(parsed, {**report, field: value})

    def test_registered_fetch_checks_source_before_writing(self) -> None:
        """Persist a linked snapshot only after its Drive file ID is verified."""
        source = Mock()
        source.read_workbook.return_value = sample_snapshot()
        report = {"game_id": "fixture", "file_id": "test-file"}
        with TemporaryDirectory() as directory:
            output_dir = Path(directory) / "report"
            result = fetch_report_snapshot(report, output_dir, source)
            self.assertEqual(result["summary"][0]["game_id"], "fixture")
            self.assertEqual(json.loads((output_dir / "in_game_stats.json").read_text())["source"]["id"], "test-file")
            with self.assertRaises(ValueError):
                fetch_report_snapshot({**report, "file_id": "wrong"}, Path(directory) / "wrong", source)
            self.assertFalse((Path(directory) / "wrong").exists())

    def test_reuse_verified_legacy_snapshot_without_overwriting(self) -> None:
        """Copy only a matching cached snapshot into the game-ID directory."""
        report = {"game_id": "2026-10-17_1st_Horsham", "file_id": "test-file"}
        parsed = parse_workbook(sample_snapshot(), game_id=report["game_id"])
        with TemporaryDirectory() as directory:
            root = Path(directory)
            old_path = root / "test-file" / "in_game_stats.json"
            old_path.parent.mkdir()
            old_path.write_text(json.dumps(parsed), encoding="utf-8")
            new_dir = report_output_directory(report["game_id"], root)
            self.assertEqual(load_report_snapshot(report, new_dir, root), parsed)
            self.assertEqual(json.loads((new_dir / "in_game_stats.json").read_text()), parsed)
            self.assertTrue(old_path.exists())
            with self.assertRaises(ValueError):
                load_report_snapshot({**report, "game_id": "wrong"}, root / "wrong", root)
            self.assertFalse((root / "wrong").exists())

    def test_native_sheet_is_exported_read_only(self) -> None:
        """Export native Google Sheets as XLSX using read-only Drive requests."""
        workbook = Workbook()
        workbook.active.append(["Name", "EG"])
        content = BytesIO()
        workbook.save(content)
        workbook.close()
        session = Mock()
        metadata = Mock()
        metadata.json.return_value = {"id": "file", "mimeType": GOOGLE_SHEETS_MIME_TYPE, "capabilities": {"canDownload": True}}
        session.get.side_effect = [metadata, Mock(content=content.getvalue())]
        snapshot = InGameStatsSource(file_id="file", session=session).read_workbook()
        self.assertEqual(snapshot["worksheets"][0]["rows"][0], ["Name", "EG"])
        self.assertTrue(session.get.call_args.args[0].endswith("/file/export"))
        self.assertEqual(session.get.call_args.kwargs["params"], {"mimeType": XLSX_MIME_TYPE})

    def test_inaccessible_sheet_explains_sharing(self) -> None:
        """Explain Drive's 404 response without hiding other HTTP failures."""
        response = Mock(status_code=404)
        response.raise_for_status.side_effect = HTTPError("Not found")
        session = Mock()
        session.get.return_value = response
        with self.assertRaisesRegex(PermissionError, "share it.*Viewer"):
            InGameStatsSource(file_id="missing", session=session).metadata()

    def test_summary_parent_metrics_periods_totals_and_zero(self) -> None:
        """Keep subrows linked to metrics and totals distinct from team records."""
        snapshot = sample_snapshot()
        snapshot["worksheets"][0]["rows"][3][1] = 0
        parsed = parse_workbook(snapshot, game_id="fixture")
        summary = parsed["summary"]
        self.assertEqual(summary[3]["metric"], "Tackles")
        self.assertEqual(summary[3]["outcome"], "+")
        self.assertEqual(summary[3]["count"], 0)
        self.assertEqual(summary[6]["outcome"], "Miss")
        self.assertTrue(summary[2]["is_total"])
        self.assertIsNone(summary[2]["team"])
        self.assertEqual(summary[9]["period"], "first_half")
        self.assertEqual(summary[11]["period"], "second_half")
        self.assertEqual(summary[14]["period"], "quarter_1")
        self.assertEqual(summary[0]["game_id"], "fixture")
        self.assertEqual(parsed["warnings"], [])

    def test_durations_and_unlabelled_events(self) -> None:
        """Convert elapsed time without treating clip times as the match clock."""
        parsed = parse_workbook(sample_snapshot())
        self.assertEqual(parsed["possession"][0]["duration_seconds"], 3633)
        event = parsed["events"][0]
        self.assertIsNone(event["label"])
        self.assertEqual(event["clip_duration_seconds"], 7.801)
        self.assertEqual(event["source_row"], 2)
        self.assertEqual(len(parsed["warnings"]), 1)

    def test_invalid_duration_has_source_location(self) -> None:
        """Reject malformed source values instead of silently discarding them."""
        snapshot = sample_snapshot()
        snapshot["worksheets"][1]["rows"][2][1] = "01:75"
        with self.assertRaisesRegex(ValueError, "Possession & Time, row 3"):
            parse_workbook(snapshot)

    def test_invalid_event_interval_is_rejected(self) -> None:
        """Do not emit negative clip durations."""
        snapshot = sample_snapshot()
        snapshot["worksheets"][2]["rows"][1][3] = 1
        with self.assertRaisesRegex(ValueError, "Events, row 2"):
            parse_workbook(snapshot)

    def test_unknown_and_missing_sheets(self) -> None:
        """Report extra tabs, but fail if a required tab disappears."""
        snapshot = sample_snapshot()
        snapshot["worksheets"].append({"title": "Extra", "rows": []})
        self.assertIn("Unparsed worksheet: Extra", parse_workbook(snapshot)["warnings"])
        snapshot["worksheets"] = snapshot["worksheets"][:2]
        with self.assertRaisesRegex(ValueError, "Missing or empty required worksheet: Events"):
            parse_workbook(snapshot)

    def test_download_uses_only_get_and_preserves_cells(self) -> None:
        """Check the Drive download path using an in-memory Excel fixture."""
        workbook = Workbook()
        workbook.active.append(["Name", None, "EG"])
        workbook.active.append(["Scrum", None, 0])
        content = BytesIO()
        workbook.save(content)
        workbook.close()
        session = Mock()
        metadata = Mock()
        metadata.json.return_value = {
            "id": "file", "mimeType": XLSX_MIME_TYPE,
            "capabilities": {"canDownload": True},
        }
        download = Mock(content=content.getvalue())
        session.get.side_effect = [metadata, download]
        snapshot = InGameStatsSource(file_id="file", session=session).read_workbook()
        self.assertEqual(snapshot["worksheets"][0]["rows"][1], ["Scrum", None, 0])
        self.assertEqual(session.get.call_count, 2)
        session.post.assert_not_called()
        session.patch.assert_not_called()


if __name__ == "__main__":
    unittest.main()