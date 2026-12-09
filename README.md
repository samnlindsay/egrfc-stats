# EGRFC Stats

East Grinstead RFC's statistics project combines Google Sheets, RFU and
Pitchero data into a DuckDB backend, static website and on-demand reports.

## What this repository produces

| Output | Entry point | Guide |
| --- | --- | --- |
| [Stats website](https://eg-stats.uk) | [index.html](index.html) | [Backend and website update](docs/backend-user-guide.md) |
| In-game statistics reports | `python -m python.in_game_report` | [In-game reports](docs/in_game_stats.md) |
| Club & Player Explorer | [club-player-explorer.html](club-player-explorer.html) | [RFU club history and explorer](docs/rfu-club-history.md) |
| Individual player reports | `python -m python.reports player "Player Name"` | [Player reports](docs/player-report-generation.md) |

The website's canonical backend supplies the in-game report's fixture and
set-piece data and the individual player reports. The Explorer uses its own RFU
history cache and exports; it does not rebuild or depend on the EGRFC backend.
The [player profile](player-profile.html) also offers browser-generated PDFs.

## Setup

Use Python 3.10 or newer for all four workflows; Python 3.12 is a suitable
choice. From the repository root, create and use the single `.venv`:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

For interactive notebooks, also run `python -m pip install ipykernel` and select
`.venv` as the notebook kernel. Notebooks are not required to generate reports.

The main data update requires the service-account credentials at
`python/client_secret.json` and access to the club's Google Sheets. In-game
reports require Drive read access to registered workbooks, and PDF exports need
a Chromium-based browser. See the relevant guides before running updates.

## Common tasks

```bash
# Refresh the website backend, exports and charts.
python -m python.update

# Generate the latest registered in-game report and the combined PDF.
python -m python.in_game_report

# Generate an individual player report.
python -m python.reports player "Tim Morris"

# Rebuild the Explorer from existing RFU caches, then serve the site.
python -m python.rfu_club_history --all --offline
python -m http.server 8765
```

The Explorer's generated `data/rfu_club_history/` assets are ignored by Git;
publishing them requires a separate deployment step. Do not delete the tracked
backend JSON, charts, RFU match caches or historical source files: they are
used by the website, update pipeline or recovery workflows.

## Repository map

- `python/`: ingestion, backend, chart generation and report CLI modules.
- `data/`: website exports, chart specifications, source caches and metadata.
- Root HTML pages, `js/`, `css/`, `img/`: static website and Explorer.
- `reports/generated/`: ignored local report outputs.
- `tests/`: Python and Node regression tests.
- `docs/`: workflow guides, backend references, retained plans and historical
  refactoring notes. Notebooks in `python/` are for interactive exploration.

## Documentation

- [Backend and website update guide](docs/backend-user-guide.md): data flow,
  update commands, verification and deployment.
- [Backend table contract](docs/reference/backend.md) and
  [historical data-flow walkthrough](docs/reference/data-flow.md).
- [Player and squad style guide](docs/player-squad-style-guide.md).
- [Frontend plans](docs/plans/); [historical pipeline notes](docs/history/).

## Tests

```bash
python -m unittest discover -s tests -p 'test_*.py' -v
node --test tests/*.mjs
```

The Python CI workflow runs the Python suite; the Pages workflow publishes on
pushes to `master` or manual dispatch. The CI workflow targets `main` and pull
requests. See the [update guide](docs/backend-user-guide.md) for details.
