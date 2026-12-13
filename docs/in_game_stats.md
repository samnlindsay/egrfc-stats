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

## Generate a report

From the repository root, generate a dashboard, individual PDF and combined PDF:

```bash
python -m python.in_game_report
python -m python.in_game_report --date 2026-10-17 --squad 1st
python -m python.in_game_report --report 2026-10-17_1st_Horsham
python -m python.in_game_report --report 2026-10-17_1st_Horsham --refresh
```

With no selector, the last entry in the registry is used. A missing snapshot is
fetched automatically; `--refresh` fetches it again. Cached snapshots are checked
against the selected source and fixture. Use `--date` with `--squad` or
`--opposition` (or both to disambiguate), or use `--report GAME_ID`.
Options `--credentials PATH`, `--registry PATH` and `--output-dir PATH` override
the credentials, registry and **root** directory for all match and combined
outputs. The notebook is optional and intended only for interactive exploration.

Per-match outputs are kept under the ignored
`reports/generated/in_game_stats/GAME_ID/` directory:

- `raw_workbook.json`: cell values, worksheet titles and merged ranges.
- `in_game_stats.json`: source metadata, fetch time, warnings and normalized tables.
- `summary.csv`, `possession.csv`, `events.csv`: the same normalized records.
- `charts/`: standalone Vega-Lite specifications for that report.
- `dashboard/GAME_ID.html` and `dashboard/GAME_ID.json`: the match dashboard and
  its underlying values and provenance. This directory also contains standalone
  chart previews and the tackle summary CSV.
- `GAME_ID.pdf`: a single-page landscape PDF in the game folder, generated when
  the command runs. No PNG is generated.
- `GAME_ID-instagram.png`: a 1080×1350 portrait graphic with the score and key
  in-game stats, generated from the existing dashboard summary. It uses home on
  the left, away on the right, full-width territory/possession bars, and paired
  tackle, ruck-speed, scrum and lineout donuts. Available club logos are included.

Each report run also refreshes `reports/generated/in_game_stats/all_in_game_reports.pdf`,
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
regenerating the report:

```bash
python -m python.in_game_stats_pdf reports/generated/in_game_stats/GAME_ID/dashboard/GAME_ID.html reports/generated/in_game_stats/GAME_ID/GAME_ID.pdf
```

Generate Instagram PNGs for every registered match with a generated dashboard:

```bash
python -m python.in_game_stats_instagram
```

Use `--game-id CANONICAL_GAME_ID` to generate one match. Each PNG is saved
directly in its game folder; a same-size HTML preview is saved in `notebook/`.
The graphic is 1080×1350 (4:5), suitable for an Instagram portrait post.

For extraction without generating a report, the existing
`python -m python.in_game_stats` CLI still supports registered selectors and the
legacy `--file-id` / `--game-id` options. Previously generated file-ID directories
are left intact; the report command verifies and copies a matching legacy
snapshot into the game-ID directory. Existing `notebook/` output directories are
not removed; newly generated dashboards go into `dashboard/`.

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

Offline tests: `python -m unittest discover -s tests -p 'test_in_game*.py'`.