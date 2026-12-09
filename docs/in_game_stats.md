# In-game statistics source

Video-analysis sources may be native Google Sheets or Excel workbooks hosted on
Google Drive. `python.in_game_stats` reads either as an in-memory XLSX snapshot
using the read-only Drive API. The source is not edited or converted in place.

## Access

The existing service account in `python/client_secret.json` already has download
access (verified against the live source). Credentials remain untracked. The
loader requests only the `drive.readonly` OAuth scope. This does not grant new
permissions: a workbook owner must share any replacement file with the service
account's `client_email` as Viewer. Do not publish the workbook or commit keys.
Paths passed with `--credentials` are relative to the calling directory; the
default credential path is resolved relative to the Python module.

## Register a match

Add an entry to `data/metadata/in_game_reports.json` with the Drive sheet or
workbook ID, match date in `YYYY-MM-DD` format, and either the squad (`1st` or
`2nd`) or opposition as named in `data/backend/games.json`:

```json
{
  "file_id": "YOUR_GOOGLE_SHEET_ID",
  "date": "2026-10-17",
  "squad": "1st"
}
```

Add the object to the existing `reports` array. Use `"opposition": "Horsham II"`
instead of `squad` when appropriate, or supply both if required to identify the
match. The ID is the part of the Google URL between `/d/` and the next slash;
it is not the `gid` of an individual tab. The code resolves the canonical game ID,
date, score, home/away and squad from the backend. An absent or ambiguous match
fails with the candidates listed; add the missing discriminator or update the
backend first. The match needs completed scores and set-piece data for both teams.
The workbook owner must share each new file with the service account as Viewer.

## Fetch and report

The notebook fetches a missing snapshot automatically. To refresh one explicitly
from the repository root, select the registered match by date and squad or by
canonical game ID:

```bash
python -m python.in_game_stats --date 2026-10-17 --squad 1st
python -m python.in_game_stats --report 2026-10-17_1st_Horsham
```

Run `python/in_game_stats_exploration.ipynb` from top to bottom in the project's
Python environment. If the selected sheet has no local snapshot, the notebook
automatically fetches and saves it; a separate command is optional.
It selects the newest registry entry by default; set `REPORT_ID` to a registered
canonical game ID to regenerate an older report. Set `REFRESH_FROM_DRIVE = True` to fetch
and save a fresh read-only snapshot, or leave it `False` to reuse an existing
snapshot. The notebook checks that the snapshot belongs to
the selected file and fixture before generating anything.

Per-match outputs are kept under the ignored
`reports/generated/in_game_stats/GAME_ID/` directory:

- `raw_workbook.json`: cell values, worksheet titles and merged ranges.
- `in_game_stats.json`: source metadata, fetch time, warnings and normalized tables.
- `summary.csv`, `possession.csv`, `events.csv`: the same normalized records.
- `charts/`: standalone Vega-Lite specifications for that report.
- `notebook/GAME_ID.html` and `notebook/GAME_ID.json`: the match dashboard and
  its underlying values and provenance.
- `GAME_ID.pdf`: a single-page landscape PDF in the game folder, generated when
  the notebook runs. Notebook execution does not create a PNG.

Each notebook run also refreshes `reports/generated/in_game_stats/all_in_game_reports.pdf`,
combining existing registered match PDFs in match-date order. Registered matches
without an available PDF or without a resolvable canonical fixture are listed in
the output and omitted until their individual reports are generated. To rebuild
the combined PDF without regenerating an individual report, run:

```bash
python -m python.in_game_stats_pdf --combine
```

PDF export uses the Python `playwright` package and Chromium. Install the project
dependencies and, if no Chromium-based browser is installed, run
`python -m playwright install chromium` in the same environment. An installed
Chrome or Edge is also supported; set `CHROME_BIN` to its executable if it is not
automatically detected. To recreate a PDF from an existing dashboard without
rerunning the notebook:

```bash
python -m python.in_game_stats_pdf reports/generated/in_game_stats/GAME_ID/notebook/GAME_ID.html reports/generated/in_game_stats/GAME_ID/GAME_ID.pdf
```

CLI options include `--credentials PATH`, `--registry PATH` and `--output-dir
PATH`. The old `--file-id` and `--game-id` options remain available without
registered report selectors, for ad-hoc extraction; that mode is not used by the
report notebook. Use `--date` with `--squad` or `--opposition`; supply both if
needed to disambiguate. Use `--report GAME_ID` instead when the canonical ID is
known. Previously generated file-ID directories are left intact; when a matching
snapshot exists there the notebook verifies and copies it into the new directory.

Each normalized row includes the source file ID, worksheet, one-based row number
and optional `game_id`. Missing values remain null; numeric zero is preserved.
The command overwrites that match's snapshot on each run; different matches
have different directories. Date cells are exported as strings;
formulas use Excel's stored results, not recalculated values.

## Observed structure

- **Stats Summary**: three vertically stacked blocks, `Full Game`, `Halves`,
  `Quarters`. Each has a `Name` header followed by team/period columns and `Total`.
  Named rows are metric counts; subsequent `+`, `-` and `Miss` rows belong to the
  preceding metric. The normalized table keeps metric, outcome, team, period,
  section and count separate. Total rows have `is_total=true`, no team and
  `period=all_periods`. Totals repeat across sections; never sum all sections or
  combine totals with team records.
- **Possession & Time**: introductory rows, then a `Measure` header. Rows measure
  team possession/territory, ball out of play and total ball in play. Columns
  represent full game, halves and quarters. `MM:SS` values become integer seconds,
  including durations above 59 minutes. Measure and period labels are preserved.
- **Events**: one header row (`Code`, `Labels`, `Start`, `End`, `Notes`, `Clip ID`,
  `Team`), then individual tagged video clips. Start/end values are retained as
  seconds; their difference is a **clip duration**, not ruck speed or time in play.
  Blank tackle labels are valid and are not automatically classified as negative
  or missed tackles. Events are not necessarily globally sorted by time.

Observed metrics: Scrum, Ruck Speed, Tackles, Red Zone Entry Def, Red Zone Entry,
Lineout. Observed team names: EG and Horsham. No match date or squad is supplied,
so canonical match linking uses the date and squad or opposition supplied in the
registry, not information inferred from the workbook. Ruck speed `+` means
under three seconds and `-` means three seconds or more. Other `+`/`-` labels
and red-zone outcomes should be checked against the tagging conventions.
Rounded possession durations may not sum exactly across periods.

## Analysis

```python
import pandas as pd
from python.in_game_stats import InGameStatsSource, parse_workbook

stats = parse_workbook(InGameStatsSource().read_workbook())
events = pd.DataFrame(stats["events"])
summary = pd.DataFrame(stats["summary"])
full_game = summary[(summary.section == "Full Game") & ~summary.is_total]
print(events.groupby(["team", "code", "label"], dropna=False).size())
```

This is a standalone ingestion step. It does not rebuild the canonical backend
or replace existing statistics. Unexpected extra worksheets are reported;
missing/empty required tables or malformed values raise errors with source
locations. Do not treat the summary blocks as independent matches.

Offline tests: `python -m unittest discover -s tests -p 'test_in_game_stats.py'`.