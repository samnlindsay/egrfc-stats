# Player Report Generation

## Download From A Player Profile

Each Player Profile has a **Download PDF** button. The browser generates the report
on demand from the selected player's loaded data and chart specifications, then
downloads `<player-slug>-report.pdf`. No pre-generated PDFs, Python process, or
server-side PDF endpoint are required for this feature on GitHub Pages.

The browser first builds report HTML using the Python report's structure and the
shared `css/player-report.css` stylesheet. It includes the branded photo header,
career summaries, position bar, print-specific timeline and League History charts,
grouped playing record, season and scoring summaries, teammate rankings, and
conditional scrum, jumping and throwing records. Historic estimates retain their
asterisk and footnote. Match history is not limited by the page's search or pagination.

Position-specific teammate sections require at least five documented career starts
in that position. Grouped partner sections (such as Front Row) require five starts
across the unit. Positional rankings count starts only; the Overall ranking continues
to include all appearances. The same rule applies to Python-generated reports.

`js/player-report-html.js` loads the additional backend JSON sources on demand;
`js/player-report-charts.js` applies the Python report's print chart transformations.
Pinned jsPDF and html2canvas modules are lazy-loaded from jsDelivr. An internet
connection is required for the first download. The button shows generation progress
and can be retried on failure. HTML pages are split at section and table-row boundaries,
with repeated table headers, then captured into the PDF. Browser PDF pages are images;
the Python/Chrome export below retains native PDF text. Pagination can differ between
the two renderers, but they share report styling rather than separate PDF themes.

Run report regression checks with:

```bash
node --test tests/test_player_report.mjs
python -m unittest tests.test_player_report_set_piece
```

## Python Reports

`python/reports.py` generates branded player reports from the canonical DuckDB backend.

## Club Player Register

Generate a recruitment-oriented register of all players with recorded appearances:

```bash
python -m python.reports register
```

Select an inclusive appearance period and an activity reference date:

```bash
python -m python.reports register --start 2020-07-01 --end 2026-11-09 --as-of 2026-11-09
python -m python.reports register --start 2020-07-01 --end 2026-11-09 --as-of 2026-11-09 --format pdf
```

HTML is the default. Outputs are under `reports/generated/register/`; `--output PATH`
overrides the destination. `--start` defaults to the earliest recorded appearance;
`--end` and `--as-of` default to today. Dates must satisfy start <= end <= as-of.
Use the project Python environment with the dependencies listed below installed.

Open the generated HTML directly in a browser. Data, styles, scripts and the club
crest are embedded, so it works offline without a server. Three views show players
by position, by activity, or ranked by period games. Search and filters support
position, activity, squad participation and minimum period games. Active players
and a selected position can be highlighted independently. CSV export includes the
filtered players once each, together with the reporting dates.

Print / PDF prints all three views with the current filters and highlighting.
Each view begins on a new page and long tables repeat their headers. The CLI PDF
uses the same print layout with default filters and retains an interactive HTML copy.
Google Chrome or Chromium is required only for automatic CLI PDF export.

Counting and grouping rules:

- Inclusion, game totals, squad participation and position starts use the selected period.
- Squad filters select players who appeared for that squad in the period; displayed
	totals still cover all their club appearances in that period, without squad subtotals.
- Each position's main table lists players with the most starts at that position in
	the period. Ties use the report's position order (front row through full back),
	then alphabetical order for unrecognised positions. A compact secondary-cover
	table lists other players with starts there, showing their main position and
	starts at the grouped position, ordered by those starts. Position filters still
	include both primary players and secondary cover. Ranking and activity views
	list each player once.
- Period and career counts have separate columns, with squads combined in both
	the tables and CSV export. Positions use full names and bracketed start counts,
	for example Prop (8). Active-player highlighting adds a subtle green background
	to the entire row, including when a position is also highlighted.
- Bench appearances count as games, but not position starts. Players without a known
	starting position in the period appear under Unknown.
- Activity and last appearance use all club records up to the as-of date, even if the
	selected period ends earlier. Future records are excluded.
- Active this season means a recorded appearance since 1 July. Other players are
	grouped by completed calendar years since their last appearance: within the last
	year, 1-2, 2-3, 3-4, 4-5, or 5 years +.
- Career counts are recorded games through the as-of date, not historical appearance
	estimates. The report displays the latest recorded appearance date to expose data
	freshness; absence of a recent record does not confirm availability or retirement.

Run the focused checks with `python -m unittest tests.test_player_register`.
Check interactive grouping with `node --test tests/test_player_register.mjs`.

## Requirements

- The project virtual environment at `.venv/`.
- `vl-convert-python` for rendering Vega-Lite chart specifications.
- Google Chrome for PDF export. Set `CHROME_BIN` if Chrome is installed at a non-standard path.
- A current `data/egrfc_backend.duckdb`.

## Generate A Report

Run from the project root:

```bash
./.venv/bin/python python/reports.py player "Tim Morris"
```

PDF generation is the default. The command also writes the intermediate HTML file under `reports/generated/player/`.

To generate HTML only:

```bash
./.venv/bin/python python/reports.py player "Tim Morris" --format html
```

Optional arguments:

- `--db-path PATH` selects an alternate DuckDB database.
- `--output PATH` selects the report output path.
- `--top-n N` controls the number of common teammates shown.

## Outputs

Default player outputs are:

```text
reports/generated/player/<player-slug>.html
reports/generated/player/<player-slug>.pdf
```

The report reuses the website Vega-Lite specifications for the career timeline and League History chart. Player-specific filtering, labels, legends, and print layout are applied during report generation.

## Validation

Compile the report generator before exporting:

```bash
./.venv/bin/python -m py_compile python/reports.py
```

For a generated report, verify that the HTML contains the expected player and that the PDF begins with `%PDF-`. The PDF exporter uses a fresh temporary PDF before replacing the target file.

## Notes

- Data updates require access to the canonical backend database; report generation does not refresh Google Sheets or RFU data.
- Generated reports are local artifacts and should be reviewed before being added to a commit.
- If DuckDB reports a lock, use a read-only connection for inspection or pass `--db-path` to an alternate database.
