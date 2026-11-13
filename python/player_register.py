"""Build a recruitment-oriented player register from canonical appearances."""

from datetime import date
import html
import json
from pathlib import Path


POSITIONS = (
    "Prop", "Hooker", "Second Row", "Flanker", "Number 8", "Scrum Half",
    "Fly Half", "Centre", "Wing", "Full Back", "Unknown",
)
RECENCY_GROUPS = (
    "Active this season", "Within the last year", "1-2 years", "2-3 years",
    "3-4 years", "4-5 years", "5 years +",
)


def activity_group(last_appearance: date, as_of: date) -> str:
    """Classify activity using a July season boundary and calendar anniversaries."""
    season_start = date(as_of.year - (as_of.month < 7), 7, 1)
    if last_appearance >= season_start:
        return RECENCY_GROUPS[0]
    years = as_of.year - last_appearance.year - (
        (as_of.month, as_of.day) < (last_appearance.month, last_appearance.day)
    )
    return RECENCY_GROUPS[min(years + 1, 6)]


def register_data(connection, start: date, end: date, as_of: date) -> dict:
    """Count period appearances while measuring club-wide activity as of a date."""
    if not start <= end <= as_of:
        raise ValueError("Dates must satisfy start <= end <= as-of.")
    cursor = connection.execute(
        """WITH appearances AS (
               SELECT DISTINCT player, game_id, date, squad, position, is_starter
               FROM player_appearances WHERE date <= ? AND trim(player) <> ''
           ), period AS (
               SELECT * FROM appearances WHERE date BETWEEN ? AND ?
           ), totals AS (
               SELECT player, count(*) AS games,
                   count(*) FILTER (WHERE squad = '1st') AS first_games,
                   count(*) FILTER (WHERE squad = '2nd') AS second_games
               FROM period GROUP BY player
           ), career AS (
               SELECT player, count(*) AS career_games, max(date) AS last_appearance
               FROM appearances GROUP BY player
           )
           SELECT totals.*, career.career_games, career.last_appearance
           FROM totals JOIN career USING (player)
           ORDER BY games DESC, lower(player), player""",
        [as_of, start, end],
    )
    columns = [column[0] for column in cursor.description]
    players = [dict(zip(columns, row)) for row in cursor.fetchall()]
    position_rows = connection.execute(
        """SELECT player, trim(position), count(DISTINCT (game_id, date, squad))
           FROM player_appearances
           WHERE date BETWEEN ? AND ? AND is_starter
               AND position IS NOT NULL AND trim(position) NOT IN ('', 'Bench')
           GROUP BY player, trim(position)""",
        [start, end],
    ).fetchall()
    positions = {}
    for player, position, starts in position_rows:
        positions.setdefault(player, {})[position] = starts
    for player in players:
        player["positions"] = dict(sorted(
            positions.get(player["player"], {}).items(),
            key=lambda item: (-item[1], POSITIONS.index(item[0]) if item[0] in POSITIONS else len(POSITIONS), item[0]),
        ))
        player["primary_position"] = next(iter(player["positions"]), "Unknown")
        player["activity"] = activity_group(player["last_appearance"], as_of)
        player["last_appearance"] = player["last_appearance"].isoformat()
    latest = connection.execute(
        "SELECT max(date) FROM player_appearances WHERE date <= ?", [as_of],
    ).fetchone()[0]
    return {
        "start": start.isoformat(), "end": end.isoformat(), "as_of": as_of.isoformat(),
        "latest_data": latest.isoformat() if latest else None,
        "players": players, "positions": list(POSITIONS), "activity_groups": list(RECENCY_GROUPS),
    }


def register_html(data: dict, project_root: Path, crest: str = "") -> str:
    """Render a portable, offline report with embedded data, styles and controls."""
    styles = (project_root / "css" / "player-register-report.css").read_text(encoding="utf-8")
    script = (project_root / "js" / "player-register-report.js").read_text(encoding="utf-8")
    payload = json.dumps(data).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    image = f'<img src="{html.escape(crest, quote=True)}" alt="East Grinstead RFC" width="64" height="72">' if crest else ""
    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>EGRFC Club Player Register</title><style>{styles}</style></head>
<body><main><header>{image}<div><p class="brand">EAST GRINSTEAD RFC / EG-STATS.UK</p>
<h1>Club Player Register</h1><p>Appearances: <strong>{data['start']} to {data['end']}</strong>
<span class="metadata">Activity as of {data['as_of']} · Latest recorded appearance: {data['latest_data'] or 'None'}</span></p></div></header>
<div class="coverage">Recorded appearances only; historical records may be incomplete. Positions reflect starts in the selected period.
Activity uses all recorded club appearances up to the as-of date; seasons begin 1 July.</div>
<section class="controls" aria-label="Player filters">
<label class="search">Player<input id="search" type="search" placeholder="Name" autocomplete="off"></label>
<label>Position<select id="position"><option value="">All positions</option></select></label>
<label>Activity<select id="activity"><option value="">All activity</option><option value="inactive">Inactive this season</option></select></label>
<label>Squad<select id="squad"><option value="">All squads</option><option value="first_games">1st XV</option><option value="second_games">2nd XV</option></select></label>
<label>Minimum games<input id="minimum" type="number" min="1" step="1" value="1"></label>
<label>Highlight position<select id="highlight-position"><option value="">None</option></select></label>
<label class="checkbox"><input id="highlight-active" type="checkbox" checked>Highlight active players</label>
<div class="actions"><button id="reset" type="button">Reset</button><button id="csv" type="button">Export CSV</button><button id="print" type="button">Print / PDF</button></div>
</section>
<nav class="views" aria-label="Report view"><div role="tablist" aria-label="Group players">
<button id="tab-position" role="tab" aria-selected="true" aria-controls="results" data-view="position">By position</button>
<button id="tab-activity" role="tab" aria-selected="false" aria-controls="results" data-view="activity" tabindex="-1">By activity</button>
<button id="tab-ranking" role="tab" aria-selected="false" aria-controls="results" data-view="ranking" tabindex="-1">Games ranking</button>
</div><p id="summary" role="status" aria-live="polite"></p></nav>
<p id="filter-summary" class="filter-summary"></p>
<div id="results" role="tabpanel" aria-labelledby="tab-position"></div><div id="print-views"></div>
<noscript>JavaScript is required to display this interactive report.</noscript>
<footer>East Grinstead RFC · Player register · {data['as_of']}</footer></main>
<script id="register-data" type="application/json">{payload}</script><script>{script}</script></body></html>'''