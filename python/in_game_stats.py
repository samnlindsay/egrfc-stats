"""Read the externally maintained in-game statistics workbook without modifying it."""

import argparse
import csv
import json
import math
import re
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, Optional, Union

from google.auth.transport.requests import AuthorizedSession
from google.oauth2.service_account import Credentials
from openpyxl import load_workbook
from requests import HTTPError


DEFAULT_FILE_ID = "1anXzVX7sC1Z5fFJIKLttb2vqsKaruSLY"
DEFAULT_CREDENTIALS = Path(__file__).with_name("client_secret.json")
DRIVE_READONLY_SCOPE = "https://www.googleapis.com/auth/drive.readonly"
XLSX_MIME_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
GOOGLE_SHEETS_MIME_TYPE = "application/vnd.google-apps.spreadsheet"
DEFAULT_REPORT_REGISTRY = Path(__file__).resolve().parents[1] / "data/metadata/in_game_reports.json"
DEFAULT_REPORT_ROOT = Path(__file__).resolve().parents[1] / "reports/generated/in_game_stats"


def load_report_registry(path: Union[str, Path] = DEFAULT_REPORT_REGISTRY) -> Dict[str, Dict[str, str]]:
    """Load report entries keyed by their Drive file IDs."""
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("reports"), list):
        raise ValueError("Report registry must contain a reports list.")
    reports = {}
    for entry in payload["reports"]:
        if not isinstance(entry, dict):
            raise ValueError("Every report must be an object.")
        file_id = entry.get("file_id")
        if not isinstance(file_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", file_id):
            raise ValueError("Every report requires a valid Drive file_id.")
        date = entry.get("date")
        try:
            if not isinstance(date, str) or datetime.strptime(date, "%Y-%m-%d").strftime("%Y-%m-%d") != date:
                raise ValueError()
        except ValueError as error:
            raise ValueError(f"Report {file_id!r} requires a date in YYYY-MM-DD format.") from error
        squad = entry.get("squad")
        opposition = entry.get("opposition")
        if squad is not None and squad not in ("1st", "2nd"):
            raise ValueError(f"Report {file_id!r} squad must be 1st or 2nd.")
        if opposition is not None and (not isinstance(opposition, str) or not opposition.strip()):
            raise ValueError(f"Report {file_id!r} has an invalid opposition.")
        if not squad and not opposition:
            raise ValueError(f"Report {file_id!r} requires squad or opposition.")
        if file_id in reports:
            raise ValueError(f"Duplicate file_id: {file_id!r}.")
        reports[file_id] = entry
    return reports


def validate_report_snapshot(stats: Dict[str, Any], report: Dict[str, str]) -> None:
    """Reject snapshots belonging to a different source, game or opponent."""
    if stats.get("source", {}).get("id") != report["file_id"]:
        raise ValueError("Snapshot source does not match the selected report.")
    for table in ("summary", "possession", "events"):
        if not stats.get(table) or any(row.get("game_id") != report["game_id"] for row in stats[table]):
            raise ValueError(f"Snapshot {table} game IDs do not match the selected report.")
    teams = {row.get("team") for row in stats["summary"] if not row.get("is_total") and row.get("team")}
    if len(teams) != 2 or "EG" not in teams:
        raise ValueError("Snapshot requires EG and exactly one opposition team.")


def report_output_directory(report_id: str, root: Path = DEFAULT_REPORT_ROOT) -> Path:
    """Keep generated reports in separate directories beneath the report root."""
    if not isinstance(report_id, str) or not report_id or report_id in (".", "..") or any(
        character in "/\\" or not character.isprintable() for character in report_id
    ):
        raise ValueError(f"Invalid report identifier: {report_id!r}")
    return root / report_id


def resolve_report_fixture(report: Dict[str, str], games: list) -> Dict[str, Any]:
    """Resolve a report's date and squad or opposition to one canonical match."""
    def normalized(value: Any) -> str:
        return " ".join(str(value or "").casefold().split())

    matches = [game for game in games if game.get("date") == report["date"]
               and (not report.get("squad") or normalized(game.get("squad")) == normalized(report["squad"]))
               and (not report.get("opposition") or normalized(report["opposition"]) in
                    {normalized(game.get("opposition")), normalized(game.get("opposition_club"))})]
    if len(matches) != 1:
        candidates = [f"{game.get('game_id')} ({game.get('squad')}, {game.get('opposition')})" for game in matches]
        raise ValueError(f"Expected exactly one canonical fixture for {report['date']} with the selected squad/opposition; found {len(matches)}: {candidates}. Provide both squad and exact opposition if needed.")
    fixture = matches[0]
    game_id = fixture.get("game_id")
    if not game_id:
        raise ValueError("The matching fixture has no canonical game_id.")
    if fixture.get("home_away") not in ("H", "A") or not fixture.get("opposition") or not fixture.get("squad"):
        raise ValueError(f"Fixture {game_id!r} requires opposition, squad and home/away.")
    scores = (fixture.get("score_for"), fixture.get("score_against"))
    if any(not isinstance(score, int) or isinstance(score, bool) or score < 0 for score in scores):
        raise ValueError(f"Fixture {game_id!r} requires valid final scores.")
    try:
        date = datetime.strptime(fixture["date"], "%Y-%m-%d")
    except (ValueError, KeyError, TypeError) as error:
        raise ValueError(f"Fixture {game_id!r} requires an ISO match date.") from error
    opposition = fixture.get("opposition_club") or fixture["opposition"]
    home = ("East Grinstead", scores[0], opposition, scores[1])
    away = (opposition, scores[1], "East Grinstead", scores[0])
    first, first_score, second, second_score = home if fixture["home_away"] == "H" else away
    return {"fixture": fixture, "game_id": game_id, "date": date.strftime("%d/%m/%Y"),
            "title": f"{first} {first_score} - {second_score} {second}"}


def select_registered_report(reports: Dict[str, Dict[str, str]], games: list,
                             game_id: Optional[str] = None) -> Dict[str, Any]:
    """Resolve a canonical game ID to its unique registered workbook and fixture."""
    if not reports:
        raise ValueError("No in-game reports are registered.")
    if game_id is None:
        entry = next(reversed(reports.values()))
        match = resolve_report_fixture(entry, games)
        game_id = match["game_id"]
    game_rows = [game for game in games if game.get("game_id") == game_id]
    if len(game_rows) != 1:
        raise ValueError(f"Expected exactly one canonical fixture for {game_id!r}.")
    candidates = []
    for entry in reports.values():
        if entry["date"] != game_rows[0].get("date"):
            continue
        match = resolve_report_fixture(entry, games)
        if match["game_id"] == game_id:
            candidates.append((entry, match))
    if len(candidates) != 1:
        raise ValueError(f"Expected one registered sheet for {game_id!r}; found {len(candidates)}.")
    entry, match = candidates[0]
    return {"report": {**entry, "game_id": game_id}, "match": match}


class InGameStatsSource:
    """Access the Excel source through Drive using a read-only service account."""

    def __init__(
        self,
        credentials_path: Union[str, Path] = DEFAULT_CREDENTIALS,
        file_id: str = DEFAULT_FILE_ID,
        session: Optional[AuthorizedSession] = None,
    ) -> None:
        """Use existing project credentials, or an injected authenticated session."""
        self.file_id = file_id
        if session is None:
            credentials = Credentials.from_service_account_file(
                str(credentials_path), scopes=[DRIVE_READONLY_SCOPE]
            )
            session = AuthorizedSession(credentials)
        self.session = session

    def metadata(self) -> Dict[str, Any]:
        """Return the source name, format and download permission."""
        response = self.session.get(
            f"https://www.googleapis.com/drive/v3/files/{self.file_id}",
            params={
                "fields": "id,name,mimeType,capabilities(canDownload)",
                "supportsAllDrives": "true",
            },
            timeout=30,
        )
        try:
            response.raise_for_status()
        except HTTPError as error:
            if response.status_code in (403, 404):
                raise PermissionError(
                    f"Cannot access Drive file {self.file_id!r}. Check its ID and share it "
                    "with the service account in python/client_secret.json as Viewer."
                ) from error
            raise
        return response.json()

    def read_workbook(self) -> Dict[str, Any]:
        """Download an in-memory snapshot, preserving row and column positions."""
        metadata = self.metadata()
        if metadata["mimeType"] not in (XLSX_MIME_TYPE, GOOGLE_SHEETS_MIME_TYPE):
            raise ValueError(f"Expected an Excel workbook, got {metadata['mimeType']}")
        if not metadata.get("capabilities", {}).get("canDownload", False):
            raise PermissionError("The service account cannot download this workbook.")
        native_sheet = metadata["mimeType"] == GOOGLE_SHEETS_MIME_TYPE
        response = self.session.get(
            f"https://www.googleapis.com/drive/v3/files/{self.file_id}" + ("/export" if native_sheet else ""),
            params={"mimeType": XLSX_MIME_TYPE} if native_sheet else {"alt": "media", "supportsAllDrives": "true"},
            timeout=60,
        )
        response.raise_for_status()
        workbook = load_workbook(BytesIO(response.content), data_only=True)
        try:
            return {
                "source": metadata,
                "worksheets": [
                    {
                        "title": worksheet.title,
                        "merged_ranges": [str(area) for area in worksheet.merged_cells.ranges],
                        "rows": [list(row) for row in worksheet.iter_rows(values_only=True)],
                    }
                    for worksheet in workbook.worksheets
                ],
            }
        finally:
            workbook.close()


def _text(value: Any) -> str:
    """Normalize cell whitespace without assigning meaning to source labels."""
    return "" if value is None else str(value).strip()


def _number(value: Any) -> float:
    """Require finite numeric data rather than silently replacing missing values."""
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"Non-finite numeric value: {value!r}")
    return number


def _duration_seconds(value: Any) -> int:
    """Parse the source's minutes:seconds format, including minutes above 59."""
    match = re.fullmatch(r"(\d+):([0-5]\d)", _text(value))
    if match is None:
        raise ValueError(f"Expected minutes:seconds, got {value!r}")
    return int(match.group(1)) * 60 + int(match.group(2))


def parse_workbook(
    snapshot: Dict[str, Any], game_id: Optional[str] = None
) -> Dict[str, Any]:
    """Normalize the three observed layouts into separate analysis-ready tables."""
    tables: Dict[str, Any] = {"summary": [], "possession": [], "events": []}
    warnings = []
    recognized = set()
    for sheet in snapshot["worksheets"]:
        title = sheet["title"]
        if title not in {"Stats Summary", "Possession & Time", "Events"}:
            warnings.append(f"Unparsed worksheet: {title}")
            continue
        recognized.add(title)
        headers = []
        section = None
        metric = None
        for row_number, row in enumerate(sheet["rows"], 1):
            cells = [_text(value) for value in row]
            if not any(cells):
                continue
            first = cells[0]
            origin = {
                "source_file_id": snapshot["source"]["id"],
                "worksheet": title,
                "source_row": row_number,
                "game_id": game_id,
            }
            try:
                if title == "Stats Summary":
                    if first in {"Full Game", "Halves", "Quarters"}:
                        section, metric, headers = first, None, []
                        continue
                    if first == "Name":
                        headers = cells
                        continue
                    if not headers or section is None:
                        raise ValueError("Summary data has no section/header")
                    outcome = first if first in {"+", "-", "Miss"} else None
                    if outcome is None:
                        metric = first
                    if metric is None:
                        raise ValueError("Outcome has no parent metric")
                    for column, header in enumerate(headers[1:], 1):
                        if not header or column >= len(cells) or not cells[column]:
                            continue
                        team, period = header, "full_game"
                        if section == "Halves" and header != "Total":
                            match = re.fullmatch(r"(.+) (1st|2nd)", header)
                            if match is None:
                                raise ValueError(f"Unknown half header: {header}")
                            team, half = match.groups()
                            period = {"1st": "first_half", "2nd": "second_half"}[half]
                        elif section == "Quarters" and header != "Total":
                            match = re.fullmatch(r"(.+) Q([1-4])", header)
                            if match is None:
                                raise ValueError(f"Unknown quarter header: {header}")
                            team, quarter = match.groups()
                            period = f"quarter_{quarter}"
                        tables["summary"].append({
                            **origin, "section": section, "metric": metric,
                            "outcome": outcome, "team": None if header == "Total" else team,
                            "period": "all_periods" if header == "Total" else period,
                            "is_total": header == "Total", "source_header": header,
                            "count": _number(cells[column]),
                        })
                elif title == "Possession & Time":
                    if first == "Measure":
                        headers = cells
                        continue
                    if not headers:
                        continue
                    for column, header in enumerate(headers[1:], 1):
                        if not header or column >= len(cells) or not cells[column]:
                            continue
                        tables["possession"].append({
                            **origin, "measure": first, "period": header,
                            "duration_text": cells[column],
                            "duration_seconds": _duration_seconds(cells[column]),
                        })
                else:
                    if first == "Code":
                        headers = cells
                        if not {"Code", "Labels", "Start", "End", "Notes", "Clip ID", "Team"}.issubset(headers):
                            raise ValueError("Missing required event columns")
                        continue
                    if not headers:
                        raise ValueError("Events have no header")
                    values = dict(zip(headers, cells))
                    start = _number(values["Start"])
                    end = _number(values["End"])
                    if start < 0 or end < start:
                        raise ValueError("Invalid event clip interval")
                    tables["events"].append({
                        **origin, "code": values["Code"], "label": values["Labels"] or None,
                        "team": values["Team"] or None, "start_seconds": start,
                        "end_seconds": end, "clip_duration_seconds": round(end - start, 6),
                        "notes": values["Notes"] or None, "clip_id": values["Clip ID"] or None,
                    })
            except (ValueError, KeyError) as error:
                raise ValueError(f"{title}, row {row_number}: {error}") from error
    for title, table in [("Stats Summary", "summary"), ("Possession & Time", "possession"), ("Events", "events")]:
        if title not in recognized or not tables[table]:
            raise ValueError(f"Missing or empty required worksheet: {title}")
    if game_id is None:
        warnings.append("No game_id supplied; match date and squad are not inferred.")
    return {"source": snapshot["source"], "warnings": warnings, **tables}


def export_snapshot(snapshot: Dict[str, Any], parsed: Dict[str, Any], output_dir: Path) -> None:
    """Write a validated workbook snapshot and its normalized tables."""
    output_dir.mkdir(parents=True, exist_ok=True)
    for filename, payload in [("raw_workbook.json", snapshot), ("in_game_stats.json", parsed)]:
        (output_dir / filename).write_text(
            json.dumps(payload, indent=2, default=str, allow_nan=False) + "\n", encoding="utf-8"
        )
    for table in ["summary", "possession", "events"]:
        records = parsed[table]
        with (output_dir / f"{table}.csv").open("w", newline="", encoding="utf-8") as output:
            writer = csv.DictWriter(output, fieldnames=list(records[0]))
            writer.writeheader()
            writer.writerows(records)


def fetch_report_snapshot(report: Dict[str, str], output_dir: Path,
                          source: Optional[InGameStatsSource] = None) -> Dict[str, Any]:
    """Fetch, verify and save a registered match's read-only snapshot."""
    source = source or InGameStatsSource(file_id=report["file_id"])
    snapshot = source.read_workbook()
    parsed = parse_workbook(snapshot, game_id=report["game_id"])
    validate_report_snapshot(parsed, report)
    parsed["fetched_at"] = datetime.now(timezone.utc).isoformat()
    export_snapshot(snapshot, parsed, output_dir)
    return parsed


def load_report_snapshot(report: Dict[str, str], output_dir: Path,
                         legacy_root: Path = DEFAULT_REPORT_ROOT) -> Optional[Dict[str, Any]]:
    """Load a verified cached snapshot, preserving caches from the old layout."""
    path = output_dir / "in_game_stats.json"
    legacy = report_output_directory(report["file_id"], legacy_root) / "in_game_stats.json"
    source_path = path if path.exists() else legacy
    if not source_path.exists():
        return None
    data = source_path.read_text(encoding="utf-8")
    parsed = json.loads(data)
    validate_report_snapshot(parsed, report)
    if source_path != path:
        output_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(data, encoding="utf-8")
    return parsed


def main() -> None:
    """Fetch a read-only snapshot and export JSON plus one CSV per normalized table."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--credentials", type=Path, default=DEFAULT_CREDENTIALS)
    parser.add_argument("--file-id", help="Drive file ID (legacy single-workbook mode)")
    parser.add_argument("--game-id", help="Explicit canonical match ID; never inferred")
    parser.add_argument("--report", metavar="GAME_ID", help="Canonical game ID of a registered report")
    parser.add_argument("--date", help="Match date (YYYY-MM-DD) for a registered report")
    parser.add_argument("--squad", choices=("1st", "2nd"), help="Match squad for a registered report")
    parser.add_argument("--opposition", help="Match opposition for a registered report")
    parser.add_argument("--registry", type=Path, default=DEFAULT_REPORT_REGISTRY)
    parser.add_argument("--output-dir", type=Path)
    arguments = parser.parse_args()
    registered = bool(arguments.report or arguments.date or arguments.squad or arguments.opposition)
    if registered:
        if arguments.file_id or arguments.game_id:
            parser.error("Registered report options cannot be combined with --file-id or --game-id")
        if arguments.report and (arguments.date or arguments.squad or arguments.opposition):
            parser.error("Use --report GAME_ID or --date with --squad/--opposition, not both")
        if not arguments.report and (not arguments.date or not (arguments.squad or arguments.opposition)):
            parser.error("Use --date with --squad or --opposition")
        reports = load_report_registry(arguments.registry)
        games_path = Path(__file__).resolve().parents[1] / "data/backend/games.json"
        games = json.loads(games_path.read_text(encoding="utf-8"))
        try:
            game_id = arguments.report
            if not game_id:
                game_id = resolve_report_fixture({"date": arguments.date, "squad": arguments.squad,
                                                  "opposition": arguments.opposition}, games)["game_id"]
            selection = select_registered_report(reports, games, game_id)
        except ValueError as error:
            parser.error(str(error))
        entry = selection["report"]
        arguments.file_id, arguments.game_id = entry["file_id"], entry["game_id"]
        arguments.output_dir = arguments.output_dir or report_output_directory(arguments.game_id)
    else:
        arguments.file_id = arguments.file_id or DEFAULT_FILE_ID
        arguments.output_dir = arguments.output_dir or Path("reports/generated/in_game_stats")
    source = InGameStatsSource(arguments.credentials, arguments.file_id)
    if registered:
        parsed = fetch_report_snapshot(entry, arguments.output_dir, source)
    else:
        snapshot = source.read_workbook()
        parsed = parse_workbook(snapshot, game_id=arguments.game_id)
        parsed["fetched_at"] = datetime.now(timezone.utc).isoformat()
        export_snapshot(snapshot, parsed, arguments.output_dir)
    for table in ["summary", "possession", "events"]:
        print(f"{table}: {len(parsed[table])} rows")
    for warning in parsed["warnings"]:
        print(f"Warning: {warning}")
    print(f"Exported to {arguments.output_dir}")


if __name__ == "__main__":
    main()