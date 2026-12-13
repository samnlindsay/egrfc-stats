"""Build the two-column, Instagram portrait layout for in-game match reports."""

import base64
import html
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CREST_PATH = PROJECT_ROOT / "img/logos/EastGrinstead.png"
GAMES_PATH = PROJECT_ROOT / "data/backend/games.json"


def _scoreboard(fixture: Dict[str, Any]) -> Tuple[str, int, str, int]:
    """Return canonical home and away names with their match scores."""
    opposition = fixture.get("opposition_club") or fixture["opposition"]
    scores = (_integer(fixture["score_for"]), _integer(fixture["score_against"]))
    if fixture.get("home_away") == "H":
        return "East Grinstead", scores[0], opposition, scores[1]
    if fixture.get("home_away") == "A":
        return opposition, scores[1], "East Grinstead", scores[0]
    raise ValueError("Fixture must have canonical home_away metadata.")


def _label_color(color: str) -> str:
    return "#202946" if color.lower() in {"#d8dce4", "#e2e5eb", "#aab2c0", "#d2a6a6"} else "#fff"


def _donut(segments: List[Tuple[str, int, str]], center: str, subtitle: str = "") -> str:
    """Draw a segmented SVG donut with counts inside each segment."""
    total = sum(value for _, value, _ in segments)
    circumference = 2 * math.pi * 43
    offset = 0.0
    arcs, counts = [], []
    for label, value, color in segments:
        length = circumference * value / total if total else 0
        if length <= 0:
            continue
        midpoint = -math.pi / 2 + 2 * math.pi * (offset + length / 2) / circumference
        x = 58 + 43 * math.cos(midpoint)
        y = 58 + 43 * math.sin(midpoint)
        arcs.append(
            f'<circle cx="58" cy="58" r="43" fill="none" stroke="{color}" stroke-width="26" '
            f'stroke-dasharray="{length:.3f} {circumference - length:.3f}" '
            f'stroke-dashoffset="{-offset:.3f}" transform="rotate(-90 58 58)"/>'
        )
        counts.append(
            f'<text x="{x:.2f}" y="{y:.2f}" text-anchor="middle" '
            f'fill="{_label_color(color)}"><tspan class="donut-count" x="{x:.2f}" dy="-2">{value}</tspan>'
            f'<tspan class="donut-segment-label" x="{x:.2f}" dy="9">{html.escape(label)}</tspan></text>'
        )
        offset += length
    subtitle_text = (
        f'<text x="58" y="69" text-anchor="middle" class="donut-sub">{html.escape(subtitle)}</text>'
        if subtitle else ""
    )
    return (
        f'<svg class="donut" viewBox="0 0 116 116" role="img" '
        f'aria-label="{html.escape(center)} {html.escape(subtitle)}; '
        f'{html.escape(", ".join(f"{label}: {value}" for label, value, _ in segments))}">'
        f'{"".join(arcs)}{"".join(counts)}'
        f'<text x="58" y="{53 if subtitle else 58}" text-anchor="middle" '
        f'dominant-baseline="{ "auto" if subtitle else "central" }" class="donut-value">{html.escape(center)}</text>'
        f'{subtitle_text}</svg>'
    )


def _integer(value: Any) -> int:
    number = float(value)
    if number < 0 or not number.is_integer():
        raise ValueError(f"Expected a non-negative integer, got {value!r}.")
    return int(number)


def build_instagram_html(
    payload: Dict[str, Any], fixture: Dict[str, Any], crest_bytes: bytes,
    source_summary: List[Dict[str, Any]], opposition_logo_path: Optional[Path] = None,
    crest_path: Optional[Path] = None,
) -> str:
    """Compose a symmetric home-left/away-right 1080×1350 Instagram graphic."""
    if payload.get("game_id") != fixture.get("game_id"):
        raise ValueError("Dashboard payload and canonical fixture game IDs differ.")
    if fixture.get("home_away") not in ("H", "A"):
        raise ValueError("Fixture must have canonical home_away metadata.")
    home_key, away_key = ("EG", "Opposition") if fixture["home_away"] == "H" else ("Opposition", "EG")
    home_name = "East Grinstead" if home_key == "EG" else str(fixture.get("opposition_club") or fixture["opposition"])
    away_name = "East Grinstead" if away_key == "EG" else str(fixture.get("opposition_club") or fixture["opposition"])
    home_score = _integer(fixture["score_for"] if home_key == "EG" else fixture["score_against"])
    away_score = _integer(fixture["score_for"] if away_key == "EG" else fixture["score_against"])
    colors = {"EG": "#202946", "Opposition": "#991515"}
    color = {team: colors[team] for team in (home_key, away_key)}
    stat_color = {"EG": "#ffffff", "Opposition": "#ffd7d7"}

    def team_records(key: str) -> Dict[str, Dict[str, Any]]:
        records = {row.get("team"): row for row in payload[key]}
        if set(records) != {"EG", "Opposition"}:
            raise ValueError(f"{key} data must include one EG and one Opposition record.")
        return records

    tackle = team_records("tackles")
    ruck = team_records("ruck_speed")
    scrums = team_records("scrums")
    lineouts = team_records("lineouts")
    if set(payload.get("attacking", {})) != {"EG", "Opposition"}:
        raise ValueError("Attacking data must include both teams.")

    source_opponents = {
        row.get("team") for row in source_summary
        if row.get("team") not in (None, "EG") and not row.get("is_total")
    }
    if len(source_opponents) != 1:
        raise ValueError("Stats Summary must contain EG and exactly one opposition team.")
    source_opposition = next(iter(source_opponents))
    tackle_segments: Dict[str, List[Tuple[str, int, str]]] = {}
    tackle_palette = {
        "EG": ["#202946", "#68748c", "#aab2c0", "#e2e5eb"],
        "Opposition": ["#991515", "#b87373", "#d2a6a6", "#e2e5eb"],
    }
    labels = ("Dominant", "Neutral", "Passive", "Missed")
    for team, source_team in (("EG", "EG"), ("Opposition", source_opposition)):
        rows = [row for row in source_summary if row.get("section") == "Full Game"
                and row.get("period") == "full_game" and row.get("metric") == "Tackles"
                and row.get("team") == source_team and not row.get("is_total")]
        outcomes = {row.get("outcome"): _integer(row["count"]) for row in rows}
        if None not in outcomes or not {"+", "-", "Miss"}.issubset(outcomes):
            raise ValueError(f"Incomplete whole-match tackle outcomes for {source_team}.")
        total = outcomes[None]
        values = [outcomes["+"], total-outcomes["+"]-outcomes["-"]-outcomes["Miss"],
                  outcomes["-"], outcomes["Miss"]]
        if min(values) < 0:
            raise ValueError(f"Tackle categories exceed the total for {source_team}.")
        tackle_segments[team] = [(label, value, tackle_palette[team][index])
                                 for index, (label, value) in enumerate(zip(labels, values))]

    def donut_pair(title: str, section_class: str, segments: Dict[str, List[Tuple[str, int, str]]],
                   centers: Dict[str, Tuple[str, str]]) -> str:
        home_segments, away_segments = segments[home_key], segments[away_key]
        if [item[0] for item in home_segments] != [item[0] for item in away_segments]:
            raise ValueError(f"{title} labels differ between home and away.")
        heading = "<br>".join(html.escape(part) for part in title.rsplit(" ", 1))
        return (
            f'<section class="metric-section {section_class}"><div class="metric-compare">'
            f'<div class="metric-side">{_donut(home_segments,*centers[home_key])}</div>'
            f'<div class="metric-label"><h2 aria-label="{html.escape(title)}">{heading}</h2></div>'
            f'<div class="metric-side">{_donut(away_segments,*centers[away_key])}</div>'
            '</div></section>'
        )

    tackle_segments_by_side = {team: tackle_segments[team] for team in (home_key, away_key)}
    tackle_centers = {
        team: (f'{float(tackle[team]["tackle_percentage"]):.0%}', "")
        for team in (home_key, away_key)
    }
    ruck_segments, ruck_centers = {}, {}
    for team in (home_key, away_key):
        row = ruck[team]
        total, quick, slow = _integer(row["total"]), _integer(row["under_3_secs"]), _integer(row["over_3_secs"])
        if quick + slow != total:
            raise ValueError(f"Ruck speed counts do not sum to total for {team}.")
        ruck_segments[team] = [("<3 secs", quick, color[team]), ("3+ secs", slow, "#d8dce4")]
        ruck_centers[team] = (f"{quick/total:.0%}" if total else "--", "")

    set_piece = {}
    for key, title in (("scrums", "Scrum"), ("lineouts", "Lineout")):
        segments, centers = {}, {}
        for team in (home_key, away_key):
            row = (scrums if key == "scrums" else lineouts)[team]
            won, lost, total = _integer(row["won"]), _integer(row["lost"]), _integer(row["total"])
            if won + lost != total:
                raise ValueError(f"{title} counts do not sum to total for {team}.")
            segments[team] = [("Won", won, color[team]), ("Lost", lost, "#d8dce4")]
            centers[team] = (f"{won/total:.0%}" if total else "--", "")
        set_piece[key] = (title, segments, centers)

    def set_piece_side(team: str) -> str:
        return '<div class="set-piece-side">' + "".join(
            f'<div class="set-piece-item"><b>{title}</b>{_donut(segments[team], *centers[team])}</div>'
            for title, segments, centers in set_piece.values()
        ) + '</div>'

    def share_row(metric: str, values: Dict[str, Any]) -> str:
        home_pct = min(100.0, max(0.0, 100 * float(values[home_key])))
        away_pct = min(100.0, max(0.0, 100 * float(values[away_key])))
        return (
            f'<div class="share-metric"><div class="share-row"><span style="color:{stat_color[home_key]}">{home_pct:.0f}%</span>'
            f'<b>{html.escape(metric)}</b><span style="color:{stat_color[away_key]}">{away_pct:.0f}%</span></div>'
            f'<div class="share-track"><i style="width:{home_pct:.3f}%;background:{color[home_key]}"></i>'
            f'<i style="width:{away_pct:.3f}%;background:{color[away_key]}"></i></div></div>'
        )

    attack_rows = []
    for metric, label, formatter in (("tries", "Tries", lambda value: str(_integer(value))),
                                    ("entries_22m", "22m entries", lambda value: str(_integer(value))),
                                    ("points_per_entry", "Points per entry", lambda value: f"{float(value):.1f}")):
        attack_rows.append(
            f'<div class="attack-row"><span style="color:{stat_color[home_key]}">{formatter(payload["attacking"][home_key][metric])}</span>'
            f'<b>{html.escape(label)}</b>'
            f'<span style="color:{stat_color[away_key]}">{formatter(payload["attacking"][away_key][metric])}</span></div>'
        )

    background = base64.b64encode((PROJECT_ROOT / "img/EGRFC Background.png").read_bytes()).decode("ascii")
    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=1080, initial-scale=1"><style>
@page {{ size:1080px 1350px; margin:0 }} * {{ box-sizing:border-box }} html,body {{ width:1080px;height:1350px;margin:0 }}
body {{ background:#202946;color:#fff;font-family:'PT Sans Narrow','Arial Narrow',sans-serif }}
.poster {{ position:relative;isolation:isolate;width:1080px;height:1350px;padding:0;display:grid;grid-template-rows:165px 182px 210px 264px 269px 260px;gap:0;background:#202946 }}
.poster::before {{ content:"";position:absolute;inset:165px 0 0;z-index:-1;background:url("data:image/png;base64,{background}") center top/cover no-repeat }}
.scoreboard {{ display:grid;grid-template-columns:minmax(0,1fr) 250px minmax(0,1fr);align-items:center;background:#202946;color:white;padding:0 5%;gap:0 }}
.score-team-name {{ min-width:0;padding:0 12px;text-align:center;font-size:60px;font-weight:700;line-height:1;overflow-wrap:anywhere }}
.score {{ text-align:center;font-size:96px;font-weight:700;white-space:nowrap }}
.section {{ min-height:0 }}
.share-section {{ position:relative;display:grid;grid-template-rows:repeat(2,1fr) }} .share-metric {{ display:grid;grid-template-rows:1fr 30px;padding-bottom:7px }}
.share-row {{ width:90%;margin:0 auto;display:grid;grid-template-columns:minmax(0,1fr) 250px minmax(0,1fr);align-items:center;font-size:46px;font-weight:700 }}
.share-row span {{ justify-self:center }} .share-row b {{ text-align:center;font-size:32px;font-weight:700;text-transform:uppercase }}
.share-track {{ width:calc(45% + 125px);height:30px;margin:0 auto;display:flex;overflow:hidden;background:#d8dce4;box-shadow:0 0 4px rgba(255,255,255,.7) }}
.metric-section {{ min-height:0 }}
.metric-section h2 {{ margin:0;text-align:center;font-size:32px;line-height:1.1;font-weight:700;text-transform:uppercase }}
.metric-section--tackle h2,.metric-section--ruck h2 {{ font-size:38px }}
.metric-compare {{ width:90%;height:100%;margin:0 auto;display:grid;grid-template-columns:minmax(0,1fr) 250px minmax(0,1fr);align-items:center;gap:0;min-height:0 }}
.metric-section--tackle .metric-compare {{ transform:translateY(16px) }}
.metric-section--ruck .metric-compare {{ transform:translateY(-16px) }}
.metric-label {{ display:flex;flex-direction:column;justify-content:center;align-items:center;min-width:0 }}
.metric-side {{ display:grid;place-items:center;min-width:0 }}
.metric-side .donut {{ width:224px;height:224px }}
.set-piece-side {{ height:100%;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));align-items:start }}
.set-piece-side:last-child {{ direction:rtl }}
.set-piece-item {{ direction:ltr;display:flex;flex-direction:column;align-items:center;font-size:30px;font-weight:700;text-transform:uppercase;line-height:1 }}
.set-piece-item:first-child>b {{ order:1 }}
.set-piece-item:last-child {{ align-self:end }}
.set-piece-label {{ align-self:center }}
.donut {{ width:172px;height:172px;display:block;overflow:visible;filter:drop-shadow(0 0 3px rgba(255,255,255,.65)) }} .donut-value {{ fill:#fff;font:bold 25px 'PT Sans Narrow','Arial Narrow',sans-serif;paint-order:stroke;stroke:#202946;stroke-width:3px;stroke-linejoin:round }} .donut-sub {{ fill:#fff;font:bold 19px 'PT Sans Narrow','Arial Narrow',sans-serif }} .donut-count {{ font:bold 14px 'PT Sans Narrow','Arial Narrow',sans-serif }} .donut-segment-label {{ font:8px 'PT Sans Narrow','Arial Narrow',sans-serif }}
.attack-table {{ height:100%;display:grid;grid-template-rows:repeat(3,1fr) }} .attack-row {{ width:90%;margin:0 auto;display:grid;grid-template-columns:minmax(0,1fr) 250px minmax(0,1fr);align-items:center }}
.attack-row>* {{ text-align:center;font-size:46px;font-weight:700 }} .attack-row b {{ font-size:32px;text-transform:uppercase }}
.share-row span,.share-row b,.metric-section h2,.set-piece-item>b,.attack-row>* {{ text-shadow:0 1px 3px #10172a,0 0 6px #10172a }}
</style></head><body><main class="poster">
<header class="scoreboard"><span class="score-team-name">{html.escape(home_name)}</span><b class="score">{home_score} - {away_score}</b><span class="score-team-name">{html.escape(away_name)}</span></header>
<section class="section share-section">{share_row('Territory', payload['territory'])}{share_row('Possession', payload['possession'])}</section>
<section class="section"><div class="attack-table">{''.join(attack_rows)}</div></section>
{donut_pair('Tackle Success','metric-section--tackle',tackle_segments_by_side,tackle_centers)}
{donut_pair('Ruck Speed','metric-section--ruck',ruck_segments,ruck_centers)}
<section class="metric-section"><div class="metric-compare">{set_piece_side(home_key)}<div class="metric-label set-piece-label"><h2 aria-label="Set Piece Success">Set Piece<br>Success</h2></div>{set_piece_side(away_key)}</div></section>
</main><script>
function alignShareBars() {{
    document.querySelectorAll('.share-metric').forEach(section => {{
        const values = section.querySelectorAll('.share-row span');
        const sectionBounds = section.getBoundingClientRect();
        const left = values[0].getBoundingClientRect().left - sectionBounds.left;
        const right = values[1].getBoundingClientRect().right - sectionBounds.left;
        const track = section.querySelector('.share-track');
        track.style.marginLeft = `${{left}}px`;
        track.style.width = `${{right - left}}px`;
    }});
}}
alignShareBars();
document.fonts.ready.then(alignShareBars);
window.addEventListener('resize', alignShareBars);
</script></body></html>'''
