"""Export a generated in-game dashboard as a landscape PDF."""

import argparse
import json
import os
import shutil
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Dict, List, Optional, Tuple, Union

from playwright.sync_api import sync_playwright
from pypdf import PdfWriter

from python.in_game_stats import DEFAULT_REPORT_REGISTRY, DEFAULT_REPORT_ROOT, load_report_registry, report_output_directory, resolve_report_fixture


def browser_executable(managed_path: str) -> Optional[str]:
    """Use Playwright Chromium when available, otherwise find an installed browser."""
    candidates = [
        os.environ.get("CHROME_BIN"),
        managed_path,
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
        shutil.which("google-chrome"),
        shutil.which("msedge"),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    ]
    return next((candidate for candidate in candidates if candidate and Path(candidate).is_file()), None)


def export_dashboard_pdf(html_path: Union[str, Path], pdf_path: Union[str, Path]) -> Path:
    """Print the self-contained dashboard to a single 16:9 PDF page."""
    html = Path(html_path).resolve(strict=True)
    output = Path(pdf_path).resolve()
    if html.suffix.lower() != ".html" or output.suffix.lower() != ".pdf":
        raise ValueError("Expected an HTML dashboard and a PDF output path.")
    output.parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        executable = browser_executable(playwright.chromium.executable_path)
        if executable is None:
            raise RuntimeError("No Chromium browser found. Run 'python -m playwright install chromium' or set CHROME_BIN.")
        browser = playwright.chromium.launch(executable_path=executable, headless=True)
        try:
            page = browser.new_page(viewport={"width": 1600, "height": 900}, device_scale_factor=1)
            page.goto(html.as_uri(), wait_until="load")
            page.evaluate("document.fonts.ready")
            page.emulate_media(media="print")
            page.pdf(path=str(output), width="1600px", height="900px", print_background=True,
                     margin={"top": "0", "right": "0", "bottom": "0", "left": "0"})
        finally:
            browser.close()
    return output


def combine_registered_reports(
    reports: Dict[str, Dict[str, str]], games: list, root: Path = DEFAULT_REPORT_ROOT,
) -> Tuple[Path, List[str], List[str]]:
    """Combine generated registered match PDFs in date order, reporting missing games."""
    fixtures = []
    unresolved = []
    for report in reports.values():
        try:
            match = resolve_report_fixture(report, games)
        except ValueError as error:
            unresolved.append(f"{report['date']} {report.get('squad', '')} {report.get('opposition', '')}: {error}")
            continue
        fixtures.append((match["fixture"]["date"], match["game_id"]))
    fixtures.sort()
    if len({game_id for _, game_id in fixtures}) != len(fixtures):
        raise ValueError("Multiple registered sheets resolve to the same game.")
    output = root / "all_in_game_reports.pdf"
    available, missing = [], []
    for _, game_id in fixtures:
        path = report_output_directory(game_id, root) / f"{game_id}.pdf"
        (available if path.is_file() else missing).append((game_id, path))
    if not available:
        raise FileNotFoundError("No registered match PDFs found. Generate an individual report first.")
    writer = PdfWriter()
    for _, path in available:
        writer.append(str(path))
    root.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with NamedTemporaryFile(dir=root, suffix=".pdf", delete=False) as temporary:
            temp_path = Path(temporary.name)
            writer.write(temporary)
        os.replace(temp_path, output)
    finally:
        writer.close()
        if temp_path is not None and temp_path.exists():
            temp_path.unlink()
    return output, [game_id for game_id, _ in available], [game_id for game_id, _ in missing] + unresolved


def main() -> None:
    """Render a dashboard HTML file to the requested PDF path."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("html", type=Path, nargs="?")
    parser.add_argument("pdf", type=Path, nargs="?")
    parser.add_argument("--combine", action="store_true", help="Combine all generated registered game PDFs")
    arguments = parser.parse_args()
    if arguments.combine:
        if arguments.html or arguments.pdf:
            parser.error("--combine cannot be used with HTML or PDF arguments")
        games_path = Path(__file__).resolve().parents[1] / "data/backend/games.json"
        output, included, missing = combine_registered_reports(
            load_report_registry(DEFAULT_REPORT_REGISTRY), json.loads(games_path.read_text(encoding="utf-8"))
        )
        print(f"Saved combined PDF: {output} ({len(included)} reports)")
        if missing:
            print(f"Not yet generated: {', '.join(missing)}")
        return
    if not arguments.html or not arguments.pdf:
        parser.error("Provide HTML and PDF paths, or use --combine")
    print(f"Saved PDF: {export_dashboard_pdf(arguments.html, arguments.pdf)}")


if __name__ == "__main__":
    main()