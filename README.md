# egrfc-stats

## Standalone RFU club histories

Extract historic results and published player lineups for arbitrary RFU team IDs,
independently of the EGRFC backend:

```bash
python -m python.rfu_club_history --teams Ditchling --start-year 2025
```

Repeat the command for incremental updates. Maintain `TEAMS_OF_INTEREST` in
[python/rfu_club_history.py](python/rfu_club_history.py).
See [the extraction guide](docs/rfu-club-history.md) and
[the analysis notebook](python/rfu_club_history_exploration.ipynb).

The [Club & Player Explorer](club-player-explorer.html) investigates squad sizes,
cross-club player careers, squad shares and league history. Build all cached data
with `python -m python.rfu_club_history --all --offline`, then serve the repository
with `python -m http.server 8765` and open `/club-player-explorer.html`.
Use `python -m python.rfu_club_history --all` for a bulk match and league update,
or add `--leagues-only` to collect standings without revisiting match pages.

## Canonical backend build

This repo now includes a canonical DuckDB backend pipeline focused on stable, queryable tables for frontend features.

Build it from project root:

```bash
./env/bin/python python/build_backend.py
```

Default behavior is cache-first:
- Uses Google Sheets for current operational data.
- Uses local Pitchero cache files for historic/season Pitchero data.
- Does not scrape Pitchero web pages unless explicitly requested.
If the default DB file is locked by another process (for example an open notebook), either close that process or build to an alternate DB path:

```bash
./env/bin/python python/build_backend.py --db-path data/egrfc_backend_alt.duckdb
```

If you intentionally want to refresh Pitchero-derived caches from the web:

```bash
./env/bin/python python/build_backend.py --refresh-pitchero
```

## DuckDB lock-safe workflow (chat + CLI + notebooks)

DuckDB allows a single writer process per database file. To avoid lock conflicts:

- Use notebooks/read-only exploration against `data/egrfc_backend.duckdb` (or fallback `data/egrfc_backend_alt.duckdb`) in read-only mode.
- When the main DB is locked by an active notebook/chat process, build to the alternate file:

```bash
./env/bin/python python/build_backend.py --db-path data/egrfc_backend_alt.duckdb
```

- Point ad-hoc exploration to the same file you most recently built.

Recommended pattern:
1) Keep long-running notebooks read-only.
2) Run writes/builds in short-lived CLI commands.
3) If a lock appears, rebuild to `data/egrfc_backend_alt.duckdb` and continue reading from that file.

Main outputs:
- `data/egrfc_backend.duckdb`$$
- `data/backend/*.json`

Notable frontend-facing backend exports:
- `data/backend/season_summary_enriched.json` (season-level summary metrics and leaders)
- `data/backend/player_profiles_canonical.json` (Player Profiles page)
- `data/backend/player_awards.json` (Player Stats Awards section and Data Explorer)
- `data/backend/squad_position_profiles_enriched.json` (position-level squad usage analysis)

Backend schema and usage notes:
- `python/backend.md`
- `docs/backend-user-guide.md`
- `docs/player-report-generation.md`

## Operational workflow

### 1) Regular update (single entry point)

```bash
./env/bin/python 
```

This one command now runs, in order:
- RFU refresh for the current season (all active squads from League History) into `data/matches.json`
- canonical backend build/export
- headshot sync/recrop
- chart generation and frontend league table JSON export (current season refresh only; existing historic seasons are preserved)

Default behavior is intentionally incremental: once historic seasons are complete, routine updates only attempt current-season RFU league results/team sheets/tables.

### 2) RFU refresh options (still via update.py)

Refresh all seasons/squads from RFU before backend build:

```bash
./env/bin/python python/update.py --backend-mode canonical --rfu-all
```

Use this when you want to refresh historic seasons as well as the current season.

Refresh one season only:

```bash
./env/bin/python python/update.py --backend-mode canonical --rfu-season 2025/26
```

Refresh one squad only:

```bash
./env/bin/python python/update.py --backend-mode canonical --rfu-squad 1
```

Refresh one season+squad:

```bash
./env/bin/python python/update.py --backend-mode canonical --rfu-season 2025/26 --rfu-squad 1
```

Retry played fixtures missing lineups (improves league-wide squad-size/returners where RFU lineups exist):

```bash
./env/bin/python python/update.py --backend-mode canonical --rfu-all-teams
```

Fetch every fixture in the selected EG league division, including matches between other clubs, and scrape both available lineups from each played match:

```bash
./env/bin/python python/update.py --backend-mode canonical --rfu-league-wide --rfu-season 2026/27
```

Use `--rfu-squad 1` or `--rfu-squad 2` to restrict the refresh to one EG division. To refresh every configured division across all League History seasons, add `--rfu-all` instead of `--rfu-season`; this can make many RFU requests. RFU lineup availability varies by match. All fixtures are stored in the existing `data/matches.json` source and exposed through the league-context backend tables; opponent players do not enter EG's canonical player statistics.

The Results Matrix files are regenerated after the backend build, including historical seasons. Allow the command to finish with `All charts and data generated.` before reloading the page; a chart-generation exception can leave older matrix files in place. Matrix diagonal points differences sum all available scored home and away fixtures, including teams with uneven home/away coverage.

On Squad Stats, the current season's league tables have a **Show form** toggle (off by default). It adds one column showing each team's last five available league results, oldest to newest from left to right: green for wins, red for losses, and amber for draws. Awarded walkovers keep the win/loss colour and show a subtle **WO** label. Blank spaces on the left indicate fewer than five available results. Form uses the RFU league-match export, excludes unscored and future fixtures, and is unavailable for historical seasons; refresh league-wide data to keep all teams' form up to date.

`--rfu-all-teams` only retries missing lineups on EG-tracked fixtures. Use `--rfu-league-wide` when you need all clubs' results and lineups in those divisions.

On an approved managed network that uses HTTPS inspection, Python's default CA bundle may reject a certificate chain already trusted by macOS. With Python 3.10 or newer, install the project dependencies in your active environment (`python -m pip install -e .`) and opt into native system trust:

```bash
python python/update.py --backend-mode canonical --rfu-league-wide --rfu-season 2026/27 --system-certificates
```

This uses `truststore` for HTTPS verification throughout the update process; it does not disable certificate or hostname checks, and the default certificate behavior is unchanged without the flag. Only use this on an expected network with approved certificates installed in the system trust store. An HTTP 403 after successful certificate verification is a separate website/network access issue, not a TLS error. On older Python versions, configure `REQUESTS_CA_BUNDLE` with an approved CA bundle instead.

Skip RFU refresh and build from existing `data/matches.json`:

```bash
./env/bin/python python/update.py --backend-mode canonical --skip-rfu-refresh
```

This skips RFU league results/team-sheet scraping and skips RFU league table scraping for that run.

Use an alternate consolidated RFU matches file:

```bash
./env/bin/python python/update.py --backend-mode canonical --rfu-matches-file data/matches_alt.json
```

### 3) Optional: refresh Pitchero caches only when needed

```bash
./env/bin/python python/update.py --backend-mode canonical --refresh-pitchero
```

Use this only when intentionally changing Pitchero-derived inputs (or after scraper changes).

### 4) Optional: run headshot sync only

```bash
sync-headshots --write
```

Use this for quick headshot-only maintenance without a full data/chart rebuild.

### update.py CLI reference

```bash
./env/bin/python python/update.py --help
```

Key options:
- `--refresh-pitchero`: force Pitchero web cache refresh
- `--skip-rfu-refresh`: do not scrape RFU before build
- `--rfu-all`: refresh all League History seasons/squads
- `--rfu-season`: constrain RFU refresh to one season (`YYYY/YY` or `YYYY-YYYY`)
- `--rfu-squad`: constrain RFU refresh to one squad number
- `--rfu-all-teams`: retry EG-tracked fixtures missing one/both lineups
- `--rfu-league-wide`: fetch every fixture and available lineup in the selected EG league divisions
- `--rfu-matches-file`: path to consolidated RFU match JSON used by backend

## Tests and CI

Run fast local checks:

```bash
./env/bin/python -m py_compile python/backend.py python/build_backend.py python/update.py python/league_data.py python/league_stats.py
./env/bin/python -m unittest discover -s tests -p "test_*.py" -v
```

GitHub Actions workflow:
- `.github/workflows/ci.yml`
- triggers on `push` to `main` and on pull requests
- runs compile checks + unit tests (no Google Sheets/Pitchero web calls)