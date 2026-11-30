# RFU Club History

This standalone pipeline extracts fixtures from englandrugby.com by team ID and
season, then fetches each past match page for team-scoped player lineups. It does
not modify the EGRFC backend, league history or existing match exports. No Google
Sheets credentials are required. Use the project's dependencies and Python 3.10+.

## Team Registry

Maintain `TEAMS_OF_INTEREST` in [the extractor](../python/rfu_club_history.py).
Each squad needs its own RFU team ID; dictionary keys are the canonical names
used in all exported tables. RFU fixture links and match headers identify each
side by team ID, so a team can have any published name without maintaining aliases.
For example, every fixture for ID `10450` exports as `Horsham II`, whether RFU
calls it `Horsham II`, `Horsham Lions (2nd XV)` or another name. Published names
are used only to locate that ID's lineup within a match page. Conflicting team
IDs override name matches; ambiguous alignment raises an error rather than
assigning the opposition's lineup.

Older caches without fixture-side IDs are upgraded on the next online run by
refreshing their season summaries. Adding IDs alone does not refetch cached old
match pages. Offline runs cannot discover IDs absent from their cached sources.

## Commands

Run from the repository root:

```bash
python -m python.rfu_club_history --teams Ditchling --start-year 2025 --end-year 2026
```

Season years are inclusive start years: `2025` means `2025-2026`. Omit `--teams`
to process every dictionary entry. The default start year is 2003, and the default
end year is the current July-to-June rugby season. Only fixtures dated today or
earlier with a non-empty recorded lineup for the tracked team enter final tables.
Partial lineups qualify; an opposition-only lineup does not. Future fixtures and
games without tracked-team lineups remain cached. Once a past match page has been
successfully checked and has no tracked-team lineup, routine runs do not recheck it.

Repeat the same command for incremental refreshes. The pipeline revisits seasons
overlapping the last successful update minus 30 days, discovers new match IDs,
upserts changed fixture summaries and refreshes recent match pages. Past matches
with a confirmed empty tracked-team lineup are skipped even if their summary
changes or they fall in the recent-game window. Unfetched matches are still fetched.
Expanding the season range
also discovers previously unscanned historical seasons. Match pages shared by
multiple tracked teams are fetched at most once in a run.

```bash
python -m python.rfu_club_history --start-year 2025 --overlap-days 60
python -m python.rfu_club_history --start-year 2003 --full-refresh
python -m python.rfu_club_history --offline
```

## Bulk Updates and Dashboard

```bash
python -m python.rfu_club_history --all
python -m python.rfu_club_history --all --leagues-only
python -m python.rfu_club_history --all --offline
python -m http.server 8765
```

`--all` updates every registry entry, including new fixtures and season league
standings. Archived standings are fetched once; current-season tables refresh
on subsequent runs. `--full-refresh` explicitly revisits archived standings.
`--leagues-only` never fetches match pages. With `--teams`, add `--leagues` to
include standings. `--start-year` and `--end-year` also scope league collection.
The initial historical standings backfill may make hundreds of requests; each
successful team-season response is cached so interrupted runs can resume.

Updates preserve other cached teams in the combined exports, even when only
one team is refreshed. `--all --offline` rebuilds the dashboard without requests
and includes teams without cached fixtures as having no player data.

Open [Club & Player Explorer](../club-player-explorer.html) through the local
server at `http://localhost:8765/club-player-explorer.html`. It reads the compact
`dashboard.json` export, with club/squad/season filters, player search,
multi-club name matches, recorded positions by team and season, chronological
team-season timelines, within-club squad shares and historical standings. Position
counts are distinct recorded games in each starting-position group; substitute
listings are separate and do not identify the position played. JSON/CSV downloads are local
exports. The generated directory is git-ignored; GitHub Pages deployment would
need these assets published separately.

League History includes a multi-team progression chart with seasons on the
horizontal axis and league tiers on the vertical axis. The chart-specific team
selector compares multiple clubs/squads within the page filters. Colours remain
stable per club; line patterns distinguish squads, position numbers are optional,
and logo/name endpoints identify each team. Filled markers show final positions,
outlined markers show current positions, and larger circles identify first places.
Missing seasons break the lines. Unclassified league records appear in the
shaded Non-RFU leagues band rather than being assigned an inferred tier; the
label does not verify whether each unclassified league is outside the RFU system.

The men's East Grinstead teams use IDs `7134` and `7136`. The women's team is
retained in extraction caches but excluded from the dashboard through
`DASHBOARD_EXCLUDED_TEAM_IDS`. Registered teams reuse ID-matched fixtures already
cached through opposition searches; a normal online update discovers additional
fixtures missing from that shared cache.

The progression chart defaults to East Grinstead and East Grinstead II from
2021/22 onwards. Its league-specific season control can show earlier years without
changing filters in the other views. League position gives a bounded vertical
offset centered on the midpoint of the league. Since the RFU table fragments do
not provide the full league size, offsets assume at least 10 teams and expand to
the lowest recorded position for that competition and season; actual sizes may
differ. Points may overlap;
logo/name endpoints remain separated with connecting leader lines. Click a line,
marker or team in the legend to focus it and fade the others; click it again to
clear the focus.

Define club playing colours in `CLUB_COLOUR_SCHEMES` near the top of
[js/club-player-explorer.js](../js/club-player-explorer.js), keyed by `club_name`:

```javascript
'Horsham': {
  primary: '#146f14', secondary: '#ffffff',
  text: '#ffffff', secondaryText: '#146f14'
}
```

First teams use primary fill and secondary outlines; second teams reverse those
colours. `text` and `secondaryText` set position-number colours. Current standings
keep outlined markers. Clubs without a custom scheme retain the default palette.
Reload the dashboard after changing schemes; no data extraction is required.

Team/squad metadata derives from registry names (`II`, `III`, `IV`, `Women`);
clubs with only a reserve team in the registry still count as one club. Player
name comparisons normalize case and whitespace only. Matching names at different
clubs may be different people, so cross-club links are not verified transfers.
Counts use distinct games and exclude walkovers. Empty or incomplete lineups
limit coverage; the dashboard shows recorded games against scored fixtures.

`team_seasons` is exported to DuckDB, CSV and JSON. It includes canonical team
name/ID, season, league name, inferred level, position, final/current status,
played games, league points, RFU source URL and collection date. League names
and positions come from team-ID links across all table fragments. Cup/plate/bowl
tables are excluded. A rank is labelled final only once the July-to-June season
has ended; active-season standings remain current. Recognized men's Counties,
Regional and London tiers map to pyramid levels. Historical Sussex and Kent
numbered divisions map from level 9 for Division 1; London 4 is level 9, and
London & SE Premier / National League 3 are level 5. Sponsor prefixes and regional
suffixes do not change the tier. Women's leagues and generic Division 1/2/3
labels without a region remain unknown. Championship, knockout, playoff, friendly
and final-stage competitions are excluded; genuine Final Standings are retained.
Cached standings are reclassified on every export, including offline rebuilds.
Add verified labels to `LEAGUE_LEVEL_OVERRIDES` when needed. Missing
standings are distinguished from standings not yet collected.

`--full-refresh` revisits all requested seasons and past match pages, including
older result or lineup corrections and explicitly rechecks past empty lineups.
`--offline` regenerates outputs without HTTP
requests. `--output-dir` selects an independent cache/database directory. `--delay`
sets the pause between requests (default one second); keep requests polite.

Request and parse failures stop the run without advancing successful-update
checkpoints. Parsed source data is saved after each successful fetch, so rerunning
can recover. Interrupted backfills reuse already scanned historical seasons and
completed older match pages even before their first successful-update checkpoint.
Recent matches still refresh within the overlap window. Existing final outputs
are retained on extraction failure. The CLI
uses the system certificate store through `truststore` when installed and never
disables TLS verification. Run one writer per output directory.

RFU may return an HTTP 202 JavaScript verification page instead of match data.
The extractor stops with a verification-challenge message and does not cache
that response as an empty lineup or advance its successful-update checkpoint.
Check access in a regular browser and retry later. The Requests-based extractor
cannot complete RFU's JavaScript verification; browser access does not guarantee
that automated requests will be accepted.

After season discovery, the pipeline logs the number of pending match pages,
then logs each request before it starts and after its parsed data is cached.
Full historical backfills can take many minutes: every pending page requires a
sequential HTTP request followed by the configured delay. Per-match elapsed times
and progress counters distinguish this phase from fixture discovery and export.

## Outputs

Default output directory: `data/rfu_club_history/` (git-ignored).

- `history.duckdb`: typed `games`, `player_appearances` and `player_summary` tables.
- `games.csv` and `games.json`: one row per `(team_id, match_id)`.
- `player_appearances.csv` and `player_appearances.json`: one row per
  `(team_id, match_id, position)` for a named lineup slot in a played game.
- `player_summary.csv` and `player_summary.json`: one row per
  `(player_name, team_name)`, with `debut_date`, `number_of_seasons`,
  `number_of_appearances`, `number_of_starts` and `most_frequent_position`.
- `cache/state.json`: parsed fixture summaries, match lineups, scanned seasons and
  last successful update date per team. Keep this file for incremental updates.

Games contain `match_id`, `team_name`, `team_id`, `season`, `date`,
`competition_name`, `opposition`, `home_away`, `PF`, `PA`, `status`,
`lineup_available`, a `players` mapping, and wide lineup columns `1` through `15`,
then `S1` through the largest observed substitute slot (at least `S3`). In DuckDB,
quote numeric column names, e.g. `SELECT "1", "S1" FROM games`.

Player rows contain `player_name`, `season`, `team_name`, `team_id`, `position`,
plus `match_id` and `date` for traceability. Join the tables on both `match_id` and
`team_id`. Exports include all cached history for selected teams, not just changed
rows or the most recently requested season range.

Player summaries use the earliest recorded appearance date as debut, distinct
season labels for seasons, distinct team/match pairs for appearances, and distinct
games with a starting slot for starts. Starting shirt numbers map to prop (1, 3),
hooker (2), second row (4, 5), flanker (6, 7), number 8 (8), scrum half (9), fly
half (10), centre (12, 13), wing (11, 14) and full back (15). The most frequent
group counts distinct games per group; ties use that listed group order.
Substitute slots count as appearances but do not imply a position, so players
with only substitute records have a null `most_frequent_position`. Summaries
are rebuilt automatically on every update or offline export and reflect only
available recorded history, not necessarily the player's actual career debut.

## Interpretation

`home_away` is `Home` or `Away` from the tracked team's perspective. `status` is
`played`, `walkover` or `unplayed`. Walkovers have null PF/PA and do not generate
appearance rows; kickoff times, blanks and other nonnumeric scores remain null.
Past postponed/unscored fixtures with tracked-team lineups remain in games as
`unplayed`; fixtures without those lineups are excluded from final tables.

Names retain published spelling and case, with whitespace normalized. The pipeline
does not apply EGRFC-specific aliases to other clubs. `Name withheld` remains in
the game lineup, but is omitted from player rows because it is not an identity.
Repeated names in different slots remain as source observations; count distinct
match IDs per player when calculating games named in. A substitute listing is not
proof that the player entered the field. Missing/partial lineups and RFU historical
availability limit coverage; do not interpret missing data as zero appearances.

Open [the notebook](../python/rfu_club_history_exploration.ipynb) for dataframe
loading, coverage checks, home/away summaries, a parameterized SQL join and CSV
loading. Connections are short-lived and read-only.