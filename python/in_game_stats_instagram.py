"""Create portrait, Instagram-ready PNG summaries from generated match reports."""

import argparse
import json
from pathlib import Path
from typing import Optional, Tuple

from playwright.sync_api import sync_playwright

from python.in_game_instagram_layout import CREST_PATH, GAMES_PATH, build_instagram_html
from python.in_game_stats import DEFAULT_REPORT_ROOT, load_report_registry, resolve_report_fixture
from python.in_game_stats_pdf import browser_executable


def export_instagram_png(
    game_id: str,
    report_root: Path = DEFAULT_REPORT_ROOT,
    games_path: Path = GAMES_PATH,
    crest_path: Path = CREST_PATH,
) -> Tuple[Path, Path]:
    """Render a selected game's home/away Instagram PNG and save its HTML preview."""
    game_dir = report_root / game_id
    dashboard_json = game_dir / "notebook" / f"{game_id}.json"
    if not dashboard_json.is_file():
        raise FileNotFoundError(f"Generate the standard report first: {dashboard_json}")
    payload = json.loads(dashboard_json.read_text(encoding="utf-8"))
    if payload.get("game_id") != game_id:
        raise ValueError("Dashboard JSON game ID does not match the selected game.")
    games = json.loads(games_path.read_text(encoding="utf-8"))
    fixtures = [game for game in games if game.get("game_id") == game_id]
    if len(fixtures) != 1:
        raise ValueError(f"Expected one canonical fixture for {game_id!r}.")
    source_snapshot = json.loads((game_dir / "in_game_stats.json").read_text(encoding="utf-8"))
    html_content = build_instagram_html(
        payload, fixtures[0], b"", source_snapshot["summary"], crest_path=crest_path
    )
    preview_path = game_dir / "notebook" / f"{game_id}-instagram.html"
    image_path = game_dir / f"{game_id}-instagram.png"
    preview_path.write_text(html_content, encoding="utf-8")
    with sync_playwright() as playwright:
        executable = browser_executable(playwright.chromium.executable_path)
        if executable is None:
            raise RuntimeError("No Chromium browser found. Install Playwright Chromium or set CHROME_BIN.")
        browser = playwright.chromium.launch(executable_path=executable, headless=True)
        try:
            page = browser.new_page(viewport={"width": 1080, "height": 1350}, device_scale_factor=1)
            page.goto(preview_path.resolve().as_uri(), wait_until="load")
            page.evaluate("document.fonts.ready")
            size = page.locator(".poster").bounding_box()
            if not size or round(size["width"]) != 1080 or round(size["height"]) != 1350:
                raise RuntimeError(f"Unexpected Instagram canvas size: {size}")
            page.screenshot(path=str(image_path), full_page=False, animations="disabled")
        finally:
            browser.close()
    return image_path, preview_path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--game-id", help="Generate one match poster; default is every registered report")
    parser.add_argument("--report-root", type=Path, default=DEFAULT_REPORT_ROOT)
    parser.add_argument("--games", type=Path, default=GAMES_PATH)
    parser.add_argument("--crest", type=Path, default=CREST_PATH)
    arguments = parser.parse_args()
    games = json.loads(arguments.games.read_text(encoding="utf-8"))
    if arguments.game_id:
        game_ids = [arguments.game_id]
    else:
        registry = load_report_registry()
        game_ids = sorted({resolve_report_fixture(report, games)["game_id"] for report in registry.values()})
    for game_id in game_ids:
        image, preview = export_instagram_png(game_id, arguments.report_root, arguments.games, arguments.crest)
        print(f"Saved Instagram PNG: {image}")
        print(f"Saved HTML preview: {preview}")


if __name__ == "__main__":
    main()
