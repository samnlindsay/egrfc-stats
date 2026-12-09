"""Generate a registered in-game dashboard and combined PDF without a notebook."""

import argparse
import json
from pathlib import Path
from typing import Optional, Sequence

from python.in_game_report_dashboard import build_dashboard
from python.in_game_stats import (
    DEFAULT_CREDENTIALS,
    DEFAULT_REPORT_REGISTRY,
    DEFAULT_REPORT_ROOT,
    InGameStatsSource,
    fetch_report_snapshot,
    load_report_registry,
    load_report_snapshot,
    report_output_directory,
    resolve_report_fixture,
    select_registered_report,
)
from python.in_game_stats_pdf import combine_registered_reports, export_dashboard_pdf

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def main(argv: Optional[Sequence[str]] = None) -> None:
    """Generate an individual report and refresh the combined registered PDF."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", metavar="GAME_ID", help="Canonical game ID of a registered report")
    parser.add_argument("--date", help="Match date (YYYY-MM-DD)")
    parser.add_argument("--squad", choices=("1st", "2nd"))
    parser.add_argument("--opposition", help="Exact match opposition")
    parser.add_argument("--refresh", action="store_true", help="Fetch a fresh snapshot from Drive")
    parser.add_argument("--credentials", type=Path, default=DEFAULT_CREDENTIALS)
    parser.add_argument("--registry", type=Path, default=DEFAULT_REPORT_REGISTRY)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_REPORT_ROOT,
                        help="Root directory for match reports and the combined PDF")
    args = parser.parse_args(argv)
    if args.report and (args.date or args.squad or args.opposition):
        parser.error("Use --report GAME_ID or --date with --squad/--opposition, not both")
    if (args.date or args.squad or args.opposition) and not (
        args.date and (args.squad or args.opposition)
    ):
        parser.error("Use --date with --squad or --opposition")

    reports = load_report_registry(args.registry)
    games = json.loads((PROJECT_ROOT / "data/backend/games.json").read_text(encoding="utf-8"))
    try:
        game_id = args.report
        if args.date:
            game_id = resolve_report_fixture(
                {"date": args.date, "squad": args.squad, "opposition": args.opposition}, games
            )["game_id"]
        selection = select_registered_report(reports, games, game_id)
    except ValueError as error:
        parser.error(str(error))

    report, match = selection["report"], selection["match"]
    directory = report_output_directory(match["game_id"], args.output_dir)
    stats = None if args.refresh else load_report_snapshot(report, directory, args.output_dir)
    if stats is None:
        source = InGameStatsSource(args.credentials, report["file_id"])
        stats = fetch_report_snapshot(report, directory, source)
    print(f"Report: {match['game_id']} | Source: {stats['source']['name']} | Fetched: {stats.get('fetched_at', 'unknown')}")
    for warning in stats.get("warnings", []):
        print(f"Source warning: {warning}")
    html = build_dashboard(stats, match, directory, PROJECT_ROOT)
    pdf = export_dashboard_pdf(html, directory / f"{match['game_id']}.pdf")
    print(f"Saved PDF: {pdf}")
    combined, included, missing = combine_registered_reports(reports, games, args.output_dir)
    print(f"Saved combined PDF: {combined} ({len(included)} reports)")
    if missing:
        print(f"Not yet generated: {', '.join(missing)}")


if __name__ == "__main__":
    main()
