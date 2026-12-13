import sys
from pathlib import Path

# Add project root to Python path
project_root = Path(__file__).parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

import json
from collections import defaultdict
import math
import altair as alt
import pandas as pd
import re
import duckdb
from python.appearance_estimates import historic_appearance_seasons
from python.chart_helpers import alt_theme, get_embed_options

pitchero_caveat = f"Using Pitchero data from 2017 to 2019/20. Manually updated records from 2021 onwards"


def _text_color_for_bg(hex_color: str) -> str:
    """Return '#111111' or '#ffffff' based on WCAG relative luminance of the background colour."""
    h = hex_color.lstrip('#')
    if len(h) == 3:
        h = ''.join(c * 2 for c in h)
    r, g, b = (int(h[i:i+2], 16) / 255.0 for i in (0, 2, 4))

    def _linearize(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    lum = 0.2126 * _linearize(r) + 0.7152 * _linearize(g) + 0.0722 * _linearize(b)
    return '#111111' if lum > 0.179 else '#ffffff'

alt.themes.register("my_custom_theme", alt_theme)
alt.themes.enable("my_custom_theme")

game_type_scale = alt.Scale(
    domain=["League", "Cup", "Friendly", "NA"],
    range=["#202947", "#981515", "#146f14", "#20294780"]                
)

squad_scale = alt.Scale(
    domain=["1st", "2nd"],
    range=["#202947", "#146f14"]
)

FULL_PROFILE_POSITION_PALETTE_BY_RANK = ['#202946', '#7d96e8', '#146f14', '#991515', '#333333', '#000000']
FULL_PROFILE_POSITION_BENCH_COLOR = '#6b7280'
FULL_PROFILE_POSITION_UNKNOWN_COLOR = '#99151520'

def lineout_success_by_zone(df=None, squad="1st", min_total=20, file=None):

    if df is None or len(df) == 0:
        return alt.Chart(pd.DataFrame({"x": [], "y": []})).mark_point()

    data = df.copy()

    rename_map = {
        "area": "Area",
        "won": "Won",
        "squad": "Squad",
        "jumper": "Jumper",
        "hooker": "Hooker",
        "thrower": "Hooker",
    }
    for src, dst in rename_map.items():
        if src in data.columns and dst not in data.columns:
            data[dst] = data[src]

    required = ["Area", "Won", "Squad", "Jumper", "Hooker"]
    missing = [col for col in required if col not in data.columns]
    if missing:
        raise ValueError(f"lineout_success_by_zone missing columns: {missing}")

    zone_map = {"Front": 1, "Middle": 2, "Back": 3}

    data = data.copy()
    data["Area"] = data["Area"].astype(str).str.strip().str.title()
    data = data[data["Squad"].astype(str).str.strip() == str(squad)]
    data = data[data["Area"].isin(zone_map.keys())].copy()
    data["zone"] = data["Area"].map(zone_map)
    data["Won"] = data["Won"].fillna(False).astype(bool)

    if data.empty:
        return alt.Chart(pd.DataFrame({"x": [], "y": []})).mark_point()

    zone = (
        data.groupby("zone", as_index=False)
        .agg(total=("Won", "size"), won=("Won", "sum"))
    )
    zone["pct_won"] = zone["won"] / zone["total"]

    def _player_agg(frame, column, player_type):
        out = (
            frame.dropna(subset=[column])
            .groupby(column, as_index=False)
            .agg(
                total=("Won", "size"),
                won=("Won", "sum"),
                zone_sum=("zone", "sum"),
            )
            .rename(columns={column: "player"})
        )
        out = out[out["total"] >= min_total].copy()
        out["player_type"] = player_type
        out["pct_won"] = out["won"] / out["total"]
        out["error_margin"] = ((out["pct_won"] * (1 - out["pct_won"])) / out["total"]).pow(0.5)
        out["avg_zone"] = out["zone_sum"] / out["total"]
        return out[["player_type", "player", "total", "won", "pct_won", "error_margin", "avg_zone"]]

    jumpers = _player_agg(data, "Jumper", "Jumper")
    throwers = _player_agg(data, "Hooker", "Thrower")
    players = pd.concat([jumpers, throwers], ignore_index=True)

    size_scale = alt.Scale(domain=[10, 1000], range=[10, 400])

    base = alt.Chart(zone).encode(
        x=alt.X(
            "zone:Q",
            title="Average Lineout Zone",
            axis=alt.Axis(
                tickCount=3,
                values=[1, 2, 3],
                labelExpr="datum.value == 1 ? 'Front' : datum.value == 2 ? 'Middle' : 'Back'",
                grid=False,
                ticks=False,
                labelFontSize=16,
            ),
            scale=alt.Scale(domain=[0.75, 3.25], nice=False),
        ),
        y=alt.Y(
            "pct_won:Q",
            title="Success Rate",
            scale=alt.Scale(domain=[0.5, 1.0]),
            axis=alt.Axis(format="%", tickCount=5),
        ),
    )

    avg_points = base.encode(size=alt.Size("total:Q", legend=None, scale=size_scale)).mark_point(color="#991515", fill="red", fillOpacity=0.9)
    avg_line = base.mark_line(color="#991515")
    avg_total_labels = avg_points.encode(text="total:Q", size=alt.value(12)).mark_text(align="right", dx=-10, dy=5, opacity=0.5, color="#991515")

    points = alt.Chart(players).encode(
        x=alt.X("avg_zone:Q", title="Average Lineout Zone"),
        y=alt.Y("pct_won:Q", title="Success Rate"),
        size=alt.Size("total:Q", legend=None, scale=size_scale),
        color=alt.Color(
            "player_type:N",
            scale=alt.Scale(domain=["Thrower", "Jumper"], range=["#146f14", "#202946"]),
            title=None,
            legend=alt.Legend(orient="top-right"),
        ),
        tooltip=["player_type", "player", "total", "won", alt.Tooltip("pct_won:Q", format=".1%"), "avg_zone"],
    )

    errorbars = points.mark_errorbar(opacity=0.5).encode(
        x="avg_zone:Q",
        y=alt.Y("ymin:Q", scale=alt.Scale(clamp=True), title="Success Rate"),
        y2=alt.Y2("ymax:Q", title=None),
    ).transform_calculate(
        ymin="datum.pct_won - datum.error_margin",
        ymax="datum.pct_won + datum.error_margin",
    )

    labels = points.encode(text="player:N", size=alt.value(12)).mark_text(align="left", dx=10)
    total_labels = points.encode(text="total:Q", size=alt.value(12), color=alt.value("black")).mark_text(align="right", dx=-10, opacity=0.5)

    chart = (
        avg_line
        + avg_points
        + avg_total_labels
        + errorbars
        + points.mark_circle(size=100, opacity=1.0, fillOpacity=0.9)
        + labels
        + total_labels
    ).resolve_scale(
        y="shared", x="shared"
    ).properties(
        title=alt.Title(
            text="Lineout Success by Zone",
            subtitle=[
                f"{squad} XV average success rate by zone (red), with individual players by their average zone.",
                "Size and numbers indicate total lineouts taken. Error bars show uncertainty based on sample size.",
            ],
        ),
        width=500,
        height=600,
    )

    if file:
        chart.save(file, embed_options=get_embed_options())

    return chart



def points_scorers_chart(db, output_file='data/charts/point_scorers.json'):
    """Canonical Player Stats scoring chart.

    Supported filters in the generated Vega spec:
        seasonParam     – [] (all seasons) or an array of season labels
        gameTypesParam  – [] (all) or an array of allowed game_type strings
        squadParam      – 'All', '1st', or '2nd'
        scoreTypeParam  – 'Total', 'Tries', or 'Kicks'
    """

    base_df = db.con.execute(
        """
        SELECT
            squad,
            season,
            player,
            COALESCE(game_type, 'Unknown') AS game_type,
            COALESCE(tries, 0) AS tries,
            COALESCE(conversions, 0) AS conversions,
            COALESCE(penalties, 0) AS penalties,
            COALESCE(drop_goals, 0) AS drop_goals,
            COALESCE(points, 0) AS total_points
        FROM season_scorers
        """
    ).df()

    if base_df.empty:
        base_df = pd.DataFrame(
            columns=['player', 'squad', 'season', 'score_type', 'component', 'value', 'component_order']
        )

    total_rows = pd.concat([
        base_df.assign(
            score_type='Total',
            component='Tries',
            value=base_df['tries'] * 5,
            component_order=1,
        ),
        base_df.assign(
            score_type='Total',
            component='Conversions',
            value=base_df['conversions'] * 2,
            component_order=2,
        ),
        base_df.assign(
            score_type='Total',
            component='Penalties',
            value=base_df['penalties'] * 3,
            component_order=3,
        ),
        base_df.assign(
            score_type='Total',
            component='Drop Goals',
            value=base_df['drop_goals'] * 3,
            component_order=4,
        ),
    ], ignore_index=True)

    tries_rows = base_df.assign(
        score_type='Tries',
        component='Tries',
        value=base_df['tries'],
        component_order=1,
    )

    kicks_rows = pd.concat([
        base_df.assign(
            score_type='Kicks',
            component='Conversions',
            value=base_df['conversions'] * 2,
            component_order=2,
        ),
        base_df.assign(
            score_type='Kicks',
            component='Penalties',
            value=base_df['penalties'] * 3,
            component_order=3,
        ),
        base_df.assign(
            score_type='Kicks',
            component='Drop Goals',
            value=base_df['drop_goals'] * 3,
            component_order=4,
        ),
    ], ignore_index=True)

    df = pd.concat([total_rows, tries_rows, kicks_rows], ignore_index=True)
    df = df[df['value'] > 0].copy()

    season_param = alt.param(name='seasonParam', value=[])
    game_types_param = alt.param(name='gameTypesParam', value=[])
    # Optional companion param for frontend compatibility; filtering is driven by gameTypesParam.
    game_type_param = alt.param(name='gameTypeParam', value='All games')
    squad_param = alt.param(name='squadParam', value='All')
    score_type_param = alt.param(name='scoreTypeParam', value='Total')

    value_axis = alt.Axis(orient='top', title='Points')

    color_scale = alt.Scale(
        domain=['Tries', 'Conversions', 'Penalties', 'Drop Goals'],
        range=[ '#981515', '#202946', '#7d96e8', '#4b5563']
    )

    bars = alt.Chart(df).mark_bar().encode(
        x=alt.X('sum(value):Q', axis=value_axis),
        y=alt.Y(
            'player:N',
            sort=alt.EncodingSortField(field='player_total', order='descending', op='max'),
            title=None,
        ),
        color=alt.Color(
            'component:N',
            scale=color_scale,
            legend=alt.Legend(title=None, orient='bottom-right')
        ),
        order=alt.Order('component_order:Q', sort='ascending'),
        tooltip=[
            alt.Tooltip('player:N', title='Player'),
            alt.Tooltip('game_type:N', title='Game Type'),
            alt.Tooltip('component:N', title='Score Type'),
            alt.Tooltip('sum(value):Q', title='Value'),
            alt.Tooltip('max(player_total):Q', title='Total'),
        ]
    )

    total_labels = alt.Chart(df).transform_aggregate(
        total_value='sum(value)',
        player_total='max(player_total)',
        groupby=['player']
    ).mark_text(
        align='left',
        baseline='middle',
        dx=4,
        fontSize=11,
        color='black'
    ).encode(
        x=alt.X('total_value:Q', axis=value_axis),
        y=alt.Y(
            'player:N',
            sort=alt.EncodingSortField(field='player_total', order='descending', op='max'),
            title=None,
        ),
        text=alt.Text('total_value:Q', format='.0f')
    )

    chart = (
        alt.layer(bars, total_labels)
        .transform_filter('length(seasonParam) === 0 || indexof(seasonParam, datum.season) >= 0')
        .transform_filter('length(gameTypesParam) === 0 || indexof(gameTypesParam, datum.game_type) >= 0')
        .transform_filter('squadParam === "All" || datum.squad === squadParam')
        .transform_filter('scoreTypeParam === datum.score_type')
        .transform_joinaggregate(player_total='sum(value)', groupby=['player'])
        .transform_filter('datum.player_total > 0')
        .add_params(season_param, game_types_param, game_type_param, squad_param, score_type_param)
        .properties(
            title=alt.Title(
                'Top Scorers'
            ),
            width=400,
            height=alt.Step(15)
        )
    )

    chart.save(output_file)
    return chart

def captains_chart(db, output_file='data/charts/player_stats_captains.json'):
    """Captains and vice-captains in a single chart. Captain=full opacity, VC=reduced opacity."""

    df = db.con.execute(
        """
        WITH base AS (
            SELECT
                P.player,
                G.squad,
                G.season,
                G.game_type,
                CASE
                    WHEN P.is_captain THEN 'Captain'
                    ELSE 'VC'
                END AS role,
                COUNT(*) AS games
            FROM player_appearances P
            LEFT JOIN games G USING (game_id)
            WHERE P.is_captain OR P.is_vice_captain
            GROUP BY P.player, G.squad, G.season, G.game_type, role
        )
        SELECT player, squad, season, game_type, role, games
        FROM base

        UNION ALL

        SELECT
            player,
            squad,
            'Total' AS season,
            game_type,
            role,
            SUM(games) AS games
        FROM base
        GROUP BY player, squad, game_type, role
        """
    ).df()

    stack_order_map = {
        ('1st', 'Captain'): 1,
        ('1st', 'VC'): 2,
        ('2nd', 'Captain'): 3,
        ('2nd', 'VC'): 4,
    }
    df['stack_order'] = df.apply(
        lambda row: stack_order_map.get((row.get('squad'), row.get('role')), 99),
        axis=1
    )

    color_enc = alt.Color(
        'squad:N',
        sort=['1st', '2nd'],
        scale=alt.Scale(domain=['1st', '2nd'], range=['#202946', '#7d96e8']),
        legend=alt.Legend(title="Squad", orient="right", labelExpr="datum.value + ' XV'")
    )
    y_enc = alt.Y(
        'player:N',
        sort=alt.EncodingSortField(field='player_total', op='max', order='descending'),
        title=None,
    )
    tooltip = [
        alt.Tooltip('player:N', title='Player'),
        alt.Tooltip('squad:N', title='Squad'),
        alt.Tooltip('role:N', title='Role'),
        alt.Tooltip('games_agg:Q', title='Games'),
    ]

    bars = (
        alt.Chart(df)
        .transform_aggregate(
            games_agg='sum(games)',
            player_total='max(player_total)',
            groupby=['player', 'squad', 'role', 'stack_order']
        )
        .mark_bar()
        .encode(
            x=alt.X('games_agg:Q', axis=alt.Axis(title="Appearances", orient='top'), stack='zero'),
            y=y_enc,
            color=color_enc,
            opacity=alt.Opacity(
                'role:N',
                sort=['Captain', 'VC'],
                scale=alt.Scale(domain=['Captain', 'VC'], range=[1.0, 0.45]),
                legend=alt.Legend(title=None, orient='none', legendX=250, legendY=50)
            ),
            order=alt.Order('stack_order:Q', sort='ascending'),
            tooltip=tooltip,
        )
    )

    segment_labels = (
        alt.Chart(df)
        .transform_aggregate(
            games_agg='sum(games)',
            player_total='max(player_total)',
            groupby=['player', 'squad', 'role', 'stack_order']
        )
        .transform_stack(
            stack='games_agg',
            groupby=['player'],
            sort=[alt.SortField(field='stack_order', order='ascending')],
            as_=['x0', 'x1']
        )
        .transform_calculate(
            x_mid='(datum.x0 + datum.x1) / 2',
            label_color="datum.squad === '1st' && datum.role === 'Captain' ? '#ffffff' : '#111111'"
        )
        .mark_text(align='center', baseline='middle', fontSize=11, opacity=0.8)
        .encode(
            x=alt.X('x_mid:Q'),
            y=y_enc,
            text=alt.Text('games_agg:Q', format='.0f'),
            color=alt.Color('label_color:N', scale=None, legend=None)
        )
    )

    chart = (
        alt.layer(bars, segment_labels)
        .transform_joinaggregate(player_total='sum(games)', groupby=['player'])
        .properties(width=400, height=alt.Step(15))
        .properties(
            title=alt.Title(
                'Captains and Vice-Captains',
                subtitle='Named captains and vice-captains, since Pitchero records began in 2016/17.',
            )
        )
    )

    chart.save(output_file)
    return chart


def player_stats_motm_chart(db, output_file='data/charts/player_stats_motm.json', units_output_file='data/charts/player_stats_motm_units.json'):
    """Man of the Match awards from the games.motm column.

    Supported filters in the generated Vega spec:
        seasonParam     - [] (all seasons) or an array of season labels
        gameTypesParam  - [] (all) or an array of allowed game_type strings
        squadParam      - 'All', '1st', or '2nd'
    """

    base_df = db.con.execute(
        """
        SELECT
            G.squad,
            G.season,
            COALESCE(G.game_type, 'Unknown') AS game_type,
            G.motm,
            P.position
        FROM games G
        LEFT JOIN players P ON G.motm = P.name
        WHERE motm IS NOT NULL AND TRIM(motm) <> ''
        """
    ).df()

    if base_df.empty:
        df = pd.DataFrame(
            columns=[
                'player', 'position', 'squad', 'season', 'game_type',
                'motm_awards', 'unit', 'unit_sort', 'position_sort', 'position_opacity',
                'label_color'
            ]
        )
    else:
        motm_df = base_df.copy()
        motm_df['motm'] = motm_df['motm'].astype(str).str.replace(r'\s+', ' ', regex=True).str.strip()

        invalid_names = {'', 'none', 'null', 'nan', 'n/a', 'na', 'tbc', '-', 'unknown'}
        motm_df = motm_df[~motm_df['motm'].str.lower().isin(invalid_names)].copy()

        # Some records include joint awards in one string.
        motm_df['player'] = motm_df['motm'].str.split(r'\s*(?:,|/|&|\band\b|\+)\s*', regex=True)
        motm_df = motm_df.explode('player', ignore_index=True)
        motm_df['player'] = motm_df['player'].astype(str).str.strip()
        motm_df = motm_df[motm_df['player'] != ''].copy()
        motm_df['player'] = motm_df['player'].map(lambda name: other_names.get(name, name))

        df = (
            motm_df
            .groupby(['player', 'position', 'squad', 'season', 'game_type'], as_index=False)
            .size()
            .rename(columns={'size': 'motm_awards'})
        )

        df['position'] = df['position'].fillna('Bench')

        unit_map = {
            'Prop': 'Forwards',
            'Hooker': 'Forwards',
            'Second Row': 'Forwards',
            'Flanker': 'Forwards',
            'Number 8': 'Forwards',
            'Scrum Half': 'Backs',
            'Fly Half': 'Backs',
            'Centre': 'Backs',
            'Wing': 'Backs',
            'Full Back': 'Backs',
            'Bench': 'Bench',
        }
        position_order = [
            'Prop', 'Hooker', 'Second Row', 'Flanker', 'Number 8',
            'Scrum Half', 'Fly Half', 'Centre', 'Wing', 'Full Back', 'Bench',
        ]
        position_sort_map = {pos: idx + 1 for idx, pos in enumerate(position_order)}
        opacity_map = {
            'Prop': 1.00,
            'Hooker': 0.88,
            'Second Row': 0.76,
            'Flanker': 0.64,
            'Number 8': 0.52,
            'Scrum Half': 1.00,
            'Fly Half': 0.88,
            'Centre': 0.76,
            'Wing': 0.64,
            'Full Back': 0.52,
            'Bench': 0.65,
        }

        segment_color_map = {
            'Prop': '#202946',
            'Hooker': '#2e4b8c',
            'Second Row': '#4667b0',
            'Flanker': '#6f8fda',
            'Number 8': '#9eb6ee',
            'Scrum Half': '#000000',
            'Fly Half': '#1a1a1a',
            'Centre': '#2a2a2a',
            'Wing': '#3a3a3a',
            'Full Back': '#4a4a4a',
        }
        label_color_map = {pos: _text_color_for_bg(color) for pos, color in segment_color_map.items()}

        df['unit'] = df['position'].map(unit_map).fillna('Bench')
        df['unit_sort'] = df['unit'].map({'Forwards': 1, 'Backs': 2, 'Bench': 3}).fillna(99)
        df['position_sort'] = df['position'].map(position_sort_map).fillna(999)
        df['position_opacity'] = df['position'].map(opacity_map).fillna(0.55)
        df['label_color'] = df['position'].map(label_color_map).fillna('#111111')

    season_param = alt.param(name='seasonParam', value=[])
    game_types_param = alt.param(name='gameTypesParam', value=[])
    squad_param = alt.param(name='squadParam', value='All')

    bars = alt.Chart(df).mark_bar().encode(
        x=alt.X('sum(motm_awards):Q', axis=alt.Axis(title='MOTM Awards', orient='top')),
        y=alt.Y(
            'player:N',
            sort=alt.EncodingSortField(field='player_total', order='descending', op='max'),
            title=None,
        ),
        color=alt.Color(
            'squad:N',
            sort=['1st', '2nd'],
            scale=alt.Scale(domain=['1st', '2nd'], range=['#202946', '#7d96e8']),
            legend=alt.Legend(
                title="Squad", 
                offset=20,
                orient="right",
                labelExpr="datum.value + ' XV'"
            )
        ),
        tooltip=[
            alt.Tooltip('player:N', title='Player'),
            alt.Tooltip('squad:N', title='Squad'),
            alt.Tooltip('position:N', title='Position'),
            alt.Tooltip('unit:N', title='Unit'),
            alt.Tooltip('sum(motm_awards):Q', title='MOTM Awards'),
            alt.Tooltip('max(player_total):Q', title='Total'),
        ]
    )

    total_labels = alt.Chart(df).transform_aggregate(
        total_awards='sum(motm_awards)',
        player_total='max(player_total)',
        groupby=['player']
    ).mark_text(
        align='left',
        baseline='middle',
        dx=4,
        fontSize=11,
        color='black'
    ).encode(
        x=alt.X('total_awards:Q', axis=alt.Axis(title='MOTM Awards', orient='top', tickCount=3, format='.0f')),
        y=alt.Y(
            'player:N',
            sort=alt.EncodingSortField(field='player_total', order='descending', op='max'),
            title=None,
        ),
        text=alt.Text('total_awards:Q', format='.0f')
    )

    player_panel = (
        alt.layer(bars, total_labels)
        .transform_filter('length(seasonParam) === 0 || indexof(seasonParam, datum.season) >= 0')
        .transform_filter('length(gameTypesParam) === 0 || indexof(gameTypesParam, datum.game_type) >= 0')
        .transform_filter('squadParam === "All" || datum.squad === squadParam')
        .transform_joinaggregate(player_total='sum(motm_awards)', groupby=['player'])
        .transform_filter('datum.player_total > 0')
        .add_params(season_param, game_types_param, squad_param)
        .properties(
            title=alt.Title(text='Man of the Match', subtitle='Number of MOTM awards per player (of those on record).'),
            width=300,
            height=alt.Step(15)
        )
    )

    unit_base = (
        alt.Chart(df)
        .transform_filter('length(seasonParam) === 0 || indexof(seasonParam, datum.season) >= 0')
        .transform_filter('length(gameTypesParam) === 0 || indexof(gameTypesParam, datum.game_type) >= 0')
        .transform_filter('squadParam === "All" || datum.squad === squadParam')
        .transform_aggregate(
            motm_awards='sum(motm_awards)',
            position_sort='min(position_sort)',
            position_opacity='max(position_opacity)',
            label_color='max(label_color)',
            groupby=['unit', 'unit_sort', 'position']
        )
        .transform_joinaggregate(unit_total='sum(motm_awards)', groupby=['unit'])
        .transform_calculate(segment_share='datum.unit_total > 0 ? datum.motm_awards / datum.unit_total : 0')
        .transform_calculate(
            segment_color=(
                "datum.unit === 'Forwards' ? "
                "(datum.position === 'Prop' ? '#202946' : "
                " datum.position === 'Hooker' ? '#2e4b8c' : "
                " datum.position === 'Second Row' ? '#4667b0' : "
                " datum.position === 'Flanker' ? '#6f8fda' : '#9eb6ee') : "
                "datum.unit === 'Backs' ? "
                "(datum.position === 'Scrum Half' ? 'black' : "
                " datum.position === 'Fly Half' ? '#1a1a1a' : "
                " datum.position === 'Centre' ? '#2a2a2a' : "
                " datum.position === 'Wing' ? '#3a3a3a' : '#4a4a4a') : '#9ca3af'"
            )
        )
        .transform_filter('datum.motm_awards > 0')
    )

    unit_bars = unit_base.mark_bar(strokeWidth=0.8).encode(
        x=alt.X('motm_awards:Q', axis=alt.Axis(title='MOTM Awards', orient='top', tickCount=3, format='.0f')),
        y=alt.Y('unit:N', sort=['Forwards', 'Backs', 'Bench'], title=None),
        color=alt.Color(
            'segment_color:N',
            scale=None,
            legend=None
        ),
        opacity=alt.Opacity(
            'position_opacity:Q',
            scale=None,
            legend=None
        ),
        order=alt.Order('position_sort:Q', sort='ascending'),
        tooltip=[
            alt.Tooltip('unit:N', title='Unit'),
            alt.Tooltip('position:N', title='Position'),
            alt.Tooltip('motm_awards:Q', title='MOTM Awards'),
            alt.Tooltip('unit_total:Q', title='Unit Total'),
            alt.Tooltip('segment_share:Q', title='Share', format='.0%'),
        ]
    )

    segment_labels = (
        unit_base
        .transform_stack(
            stack='motm_awards',
            groupby=['unit'],
            sort=[alt.SortField(field='position_sort', order='ascending')],
            as_=['x0', 'x1']
        )
        .transform_calculate(x_mid='(datum.x0 + datum.x1) / 2')
        .transform_calculate(
            position_label_multiline=(
                "datum.position === 'Second Row' ? 'Second\\nRow' : "
                "datum.position === 'Number 8' ? 'No.\\n8' : "
                "datum.position === 'Scrum Half' ? 'Scrum\\nHalf' : "
                "datum.position === 'Fly Half' ? 'Fly\\nHalf' : "
                "datum.position === 'Full Back' ? 'Full\\nBack' : datum.position"
            )
        )
        .transform_calculate(
            position_label_compact=(
                "datum.position === 'Second Row' ? 'Lock' : "
                "datum.position === 'Number 8' ? '8' : "
                "datum.position === 'Scrum Half' ? '9' : "
                "datum.position === 'Fly Half' ? '10' : "
                "datum.position === 'Full Back' ? '15' : datum.position"
            )
        )
        .transform_calculate(
            position_label_display=(
                "(datum.segment_share < 0.2 || datum.motm_awards < 4) ? "
                "datum.position_label_compact : datum.position_label_multiline"
            )
        )
        .mark_text(fontSize=14, fontWeight='bold', align='center', baseline='middle', font='PT Sans Narrow', lineBreak='\n')
        .encode(
            x=alt.X('x_mid:Q'),
            y=alt.Y('unit:N', sort=['Forwards', 'Backs', 'Bench'], title=None),
            text=alt.condition(
                "datum.unit !== 'Bench' && (datum.motm_awards >= 2 || datum.segment_share >= 0.16)",
                alt.Text('position_label_display:N'),
                alt.value('')
            ),
            color=alt.Color('label_color:N', scale=None, legend=None),
            opacity=alt.condition(
                "datum.unit !== 'Bench' && (datum.motm_awards >= 2 || datum.segment_share >= 0.16)",
                alt.value(1),
                alt.value(0)
            )
        )
    )

    aggregated_panel = (
        alt.layer(unit_bars, segment_labels)
        .add_params(season_param, game_types_param, squad_param)
        .properties(
            width=300,
            height=alt.Step(40)
        )
    )

    player_panel.save(output_file)

    aggregated_panel.save(units_output_file)

    return player_panel, aggregated_panel

def player_stats_appearances_chart(db, output_file='data/charts/player_stats_appearances.json'):
    """Player appearances split by start/bench for each squad.

    Filtering and sort-order are computed entirely within Vega-Lite using params and transforms,
    so the JS only needs to set param values before calling vegaEmbed — no manual dataset
    manipulation required.  The five params are:
        seasonParam     – [] (all seasons) or an array of season labels
        gameTypesParam  – [] (all) or an array of allowed game_type strings
        squadParam      – 'All', '1st', or '2nd'
        positionsParam  – [] (all) or an array of position strings
        minAppsParam    – minimum total appearances threshold (integer)
    """
    df = db.con.execute(
        """
        SELECT
            P.player,
            COALESCE(G.squad, P.squad) AS squad,
            COALESCE(G.season, P.season) AS season,
            G.game_type,
            COALESCE(P.position, 'Unknown') AS position,
            CASE WHEN P.is_starter THEN 'Start' ELSE 'Bench' END AS start,
            COUNT(*) AS games
        FROM player_appearances P
        LEFT JOIN games G USING (game_id)
        GROUP BY
            P.player,
            COALESCE(G.squad, P.squad),
            COALESCE(G.season, P.season),
            G.game_type,
            COALESCE(P.position, 'Unknown'),
            CASE WHEN P.is_starter THEN 'Start' ELSE 'Bench' END
        """
    ).df()

    stack_order_map = {
        ('1st', 'Start'): 1,
        ('1st', 'Bench'): 2,
        ('2nd', 'Start'): 3,
        ('2nd', 'Bench'): 4,
    }
    df['stack_order'] = df.apply(
        lambda row: stack_order_map.get((row['squad'], row['start']), 99),
        axis=1
    )

    # Vega-Lite params — JS updates `.value` on these before calling vegaEmbed.
    season_param = alt.param(name='seasonParam', value=[])
    game_types_param = alt.param(name='gameTypesParam', value=[])
    squad_param = alt.param(name='squadParam', value='All')
    positions_param = alt.param(name='positionsParam', value=[])
    min_apps_param = alt.param(name='minAppsParam', value=5)

    bars = alt.Chart(df).mark_bar().encode(
        x=alt.X('sum(games):Q', axis=alt.Axis(title="Appearances", orient='top')),
        y=alt.Y(
            'player:N',
            sort=alt.EncodingSortField(field='player_total', order='descending', op='max'),
            title=None,
        ),
        color=alt.Color(
            'squad:N',
            sort=['1st', '2nd'],
            scale=alt.Scale(domain=['1st', '2nd'], range=['#202946', '#7d96e8']),
            legend=alt.Legend(title="Squad", offset=20, orient="right", direction='vertical', labelExpr="datum.value + ' XV'")
        ),
        opacity=alt.Opacity(
            'start:N',
            sort=['Start', 'Bench'],
            scale=alt.Scale(domain=['Start', 'Bench'], range=[1.0, 0.6]),
            legend=alt.Legend(title=None, offset=20, orient='right', direction='vertical')
        ),
        order=alt.Order('stack_order:Q', sort='ascending'),
        tooltip=[
            alt.Tooltip('player:N', title='Player'),
            alt.Tooltip('squad:N', title='Squad'),
            alt.Tooltip('start:N', title='Selection'),
            alt.Tooltip('sum(games):Q', title='Games'),
            alt.Tooltip('max(player_total):Q', title='Total'),
        ]
    ).properties(
        width=400,
        height=alt.Step(15)
    )

    # One row per player after per-layer aggregate; sort matches bars layer.
    total_labels = alt.Chart(df).transform_aggregate(
        total_games='sum(games)',
        player_total='max(player_total)',
        groupby=['player']
    ).mark_text(
        align='left',
        baseline='middle',
        dx=4,
        fontSize=11,
        color='black'
    ).encode(
        x=alt.X('total_games:Q', axis=alt.Axis(title="Appearances", orient='top')),
        y=alt.Y(
            'player:N',
            sort=alt.EncodingSortField(field='player_total', order='descending', op='max'),
            title=None,
        ),
        text=alt.Text('total_games:Q', format='.0f')
    )

    # Top-level transforms run before any layer-level transforms.
    # Vega therefore filters → joins → filters again, then both layers sort by the
    # explicit post-filter player_total field.
    chart = (
        alt.layer(bars, total_labels)
        .transform_filter('length(seasonParam) === 0 || indexof(seasonParam, datum.season) >= 0')
        .transform_filter('length(gameTypesParam) === 0 || indexof(gameTypesParam, datum.game_type) >= 0')
        .transform_filter('squadParam === "All" || datum.squad === squadParam')
        .transform_filter('length(positionsParam) === 0 || indexof(positionsParam, datum.position) >= 0')
        .transform_joinaggregate(player_total='sum(games)', groupby=['player'])
        .transform_filter('datum.player_total >= minAppsParam')
        .add_params(season_param, game_types_param, squad_param, positions_param, min_apps_param)
        .properties(
            title=alt.Title('Appearances', subtitle='Since Pitchero data began in 2016/17 season')
        )
    )

    chart.save(output_file)
    return chart


def player_stats_starting_combinations_chart(db, output_file='data/charts/player_stats_starting_combinations.json'):
    """Starting XV sub-unit combinations for Player Stats.

    Supported filters in the generated Vega spec:
        seasonParam       – [] (all seasons) or an array of season labels
        gameTypesParam    – [] (all) or an array of allowed game_type strings
        gameTypeParam     – optional companion param for frontend compatibility
        squadParam        – 'All', '1st', or '2nd'
        combinationParam  – tactical unit key (front_row, second_row, back_row, half_backs, centres, back_three)
        minAppsParam      – minimum combination frequency threshold (integer)
    """

    df = db.con.execute(
        """
        SELECT
            P.game_id,
            COALESCE(G.squad, P.squad) AS squad,
            COALESCE(G.season, P.season) AS season,
            COALESCE(G.game_type, 'Unknown') AS game_type,
            P.number,
            P.player
        FROM player_appearances P
        LEFT JOIN games G USING (game_id)
        WHERE P.is_starter = TRUE
          AND P.number BETWEEN 1 AND 15
        """
    ).df()

    if df.empty:
        chart_rows = pd.DataFrame(
            columns=['game_id', 'squad', 'season', 'game_type', 'unit_key', 'unit_label', 'combination']
        )
    else:
        unit_lookup = {
            1: ('front_row', 'Front Row'),
            2: ('front_row', 'Front Row'),
            3: ('front_row', 'Front Row'),
            4: ('second_row', 'Second Row'),
            5: ('second_row', 'Second Row'),
            6: ('back_row', 'Back Row'),
            7: ('back_row', 'Back Row'),
            8: ('back_row', 'Back Row'),
            9: ('half_backs', 'Half Backs'),
            10: ('half_backs', 'Half Backs'),
            11: ('back_three', 'Back Three'),
            12: ('centres', 'Centre'),
            13: ('centres', 'Centre'),
            14: ('back_three', 'Back Three'),
            15: ('back_three', 'Back Three'),
        }

        df = df.copy()
        df['number'] = pd.to_numeric(df['number'], errors='coerce')
        df = df[df['number'].between(1, 15)].copy()
        df['number'] = df['number'].astype(int)
        df['unit_key'] = df['number'].map(lambda n: unit_lookup.get(n, (None, None))[0])
        df['unit_label'] = df['number'].map(lambda n: unit_lookup.get(n, (None, None))[1])
        df = df[df['unit_key'].notna()].copy()
        df['player_short'] = df['player'].map(clean_name)

        grouped = []
        for (game_id, squad, season, game_type, unit_key, unit_label), chunk in df.groupby(
            ['game_id', 'squad', 'season', 'game_type', 'unit_key', 'unit_label'],
            dropna=False
        ):
            ordered = chunk.sort_values('number')
            names = [name for name in ordered['player_short'].tolist() if isinstance(name, str) and name.strip()]
            if not names:
                continue
            canonical_names = tuple(sorted(names))
            grouped.append(
                {
                    'game_id': game_id,
                    'squad': squad,
                    'season': season,
                    'game_type': game_type,
                    'unit_key': unit_key,
                    'unit_label': unit_label,
                    'combination_ordered': ' / '.join(names),
                    'combination_canonical': ' / '.join(canonical_names),
                }
            )

        grouped_df = pd.DataFrame(grouped)
        if grouped_df.empty:
            chart_rows = pd.DataFrame(
                columns=['game_id', 'squad', 'season', 'game_type', 'unit_key', 'unit_label', 'combination']
            )
        else:
            label_records = []
            for (unit_key, combination_canonical), chunk in grouped_df.groupby(
                ['unit_key', 'combination_canonical'],
                dropna=False,
            ):
                counts = chunk.groupby('combination_ordered').size().reset_index(name='n')
                max_n = counts['n'].max()
                # Deterministic tie-break: alphabetical among equally common orderings.
                preferred_label = sorted(counts.loc[counts['n'] == max_n, 'combination_ordered'].tolist())[0]
                label_records.append(
                    {
                        'unit_key': unit_key,
                        'combination_canonical': combination_canonical,
                        'combination': preferred_label,
                    }
                )

            label_df = pd.DataFrame(label_records)
            chart_rows = grouped_df.merge(
                label_df,
                on=['unit_key', 'combination_canonical'],
                how='left',
            )[
                ['game_id', 'squad', 'season', 'game_type', 'unit_key', 'unit_label', 'combination']
            ]

    season_param = alt.param(name='seasonParam', value=[])
    game_types_param = alt.param(name='gameTypesParam', value=[])
    game_type_param = alt.param(name='gameTypeParam', value='All')
    squad_param = alt.param(name='squadParam', value='All')
    combination_param = alt.param(name='combinationParam', value='front_row')
    min_apps_param = alt.param(name='minAppsParam', value=10)

    bars = alt.Chart(chart_rows).mark_bar().encode(
        x=alt.X('frequency:Q', title='Starts', axis=alt.Axis(orient='top', tickMinStep=5)),
        y=alt.Y('combination:N', sort='-x', title=None, axis=alt.Axis(labelLimit=360)),
        color=alt.Color(
            'squad:N',
            scale=alt.Scale(domain=['1st', '2nd'], range=['#202946', '#7d96e8']),
            legend=alt.Legend(title='Squad', labelExpr="datum.value + ' XV'")
        ),
        tooltip=[
            alt.Tooltip('combination:N', title='Combination'),
            alt.Tooltip('frequency:Q', title='Starts'),
            alt.Tooltip('squad:N', title='Squad'),
        ]
    )

    chart = (
        bars
        .transform_filter('length(seasonParam) === 0 || indexof(seasonParam, datum.season) >= 0')
        .transform_filter('length(gameTypesParam) === 0 || indexof(gameTypesParam, datum.game_type) >= 0')
        .transform_filter('squadParam === "All" || datum.squad === squadParam')
        .transform_filter('datum.unit_key === combinationParam')
        .transform_aggregate(
            frequency='count()',
            groupby=['combination', 'squad']
        )
        .transform_filter('datum.frequency >= minAppsParam')
        .add_params(
            season_param,
            game_types_param,
            game_type_param,
            squad_param,
            combination_param,
            min_apps_param,
        )
        .properties(
            title=alt.Title('Starting Combinations'),
            width=500,
            height=alt.Step(20)
        )
    )

    chart.save(output_file)
    return chart


def player_full_profile_appearances_per_season_chart(db, output_file='data/charts/player_full_profile_appearances_per_season'):
    """Generate per-player appearances-by-season specs for the full profile page.

    Writes three standalone Vega-Lite specs with fixed colour scales:
        *_squad.json
        *_result.json
        *_position.json
    Frontend code filters the chosen spec to a single player based on the Colour By selector.
    """

    base_df = db.con.execute(
        """
        SELECT
            P.player,
            COALESCE(G.season, P.season) AS season,
            COALESCE(G.squad, P.squad, 'Unknown') AS squad,
            CASE
                WHEN COALESCE(G.result, '') = 'W' THEN 'Win'
                WHEN COALESCE(G.result, '') = 'L' THEN 'Loss'
                WHEN COALESCE(G.result, '') = 'D' THEN 'Draw'
                ELSE 'Unknown'
            END AS result,
            COALESCE(P.position, 'Unknown') AS position,
            COUNT(*) AS apps
        FROM player_appearances P
        LEFT JOIN games G USING (game_id)
        GROUP BY 1, 2, 3, 4, 5
        """
    ).df()

    base_df = pd.concat([base_df, historic_appearance_seasons()], ignore_index=True)

    if base_df.empty:
        base_df = pd.DataFrame(columns=['player', 'season', 'squad', 'result', 'position', 'apps', 'season_sort'])

    def season_sort_key(value):
        text = str(value or '')
        match = re.match(r'^(\d{4})/(\d{2}|\d{4})$', text)
        if not match:
            return 0
        return int(match.group(1))

    base_df['season_sort'] = base_df['season'].map(season_sort_key)

    by_squad = base_df[['player', 'season', 'season_sort', 'apps']].copy()
    by_squad['color_mode'] = 'Squad'
    by_squad['color_value'] = base_df['squad'].map(
        lambda v: f"{v} XV" if str(v) in {'1st', '2nd'} else str(v)
    )

    by_result = base_df[['player', 'season', 'season_sort', 'apps']].copy()
    by_result['color_mode'] = 'Result'
    by_result['color_value'] = base_df['result']

    by_position = base_df[['player', 'season', 'season_sort', 'apps', 'position']].copy()
    by_position['color_mode'] = 'Position'
    by_position['color_value'] = by_position['position']

    palette_by_rank = FULL_PROFILE_POSITION_PALETTE_BY_RANK
    bench_color = FULL_PROFILE_POSITION_BENCH_COLOR
    unknown_color = FULL_PROFILE_POSITION_UNKNOWN_COLOR

    position_totals = (
        by_position
        .groupby(['player', 'position'], as_index=False)['apps']
        .sum()
        .rename(columns={'apps': 'total_apps'})
    )

    position_color_rows = []
    for player, player_df in position_totals.groupby('player', sort=False):
        ranked_df = player_df[
            ~player_df['position'].fillna('').str.lower().isin(['bench', 'unknown', ''])
        ].copy()
        ranked_df = ranked_df.sort_values(['total_apps', 'position'], ascending=[False, True]).reset_index(drop=True)

        for idx, row in ranked_df.iterrows():
            color = palette_by_rank[min(idx, len(palette_by_rank) - 1)]
            position_color_rows.append({
                'player': player,
                'position': row['position'],
                'color_hex': color,
                'sort_order': idx + 1,
            })

        bench_df = player_df[player_df['position'].fillna('').str.lower() == 'bench']
        for _, row in bench_df.iterrows():
            position_color_rows.append({
                'player': player,
                'position': row['position'],
                'color_hex': bench_color,
                'sort_order': 100,
            })

        unknown_df = player_df[player_df['position'].fillna('').str.lower().isin(['unknown', ''])]
        for _, row in unknown_df.iterrows():
            position_color_rows.append({
                'player': player,
                'position': row['position'],
                'color_hex': unknown_color,
                'sort_order': 101,
            })

    position_color_map = pd.DataFrame(position_color_rows)
    if position_color_map.empty:
        position_color_map = pd.DataFrame(columns=['player', 'position', 'color_hex', 'sort_order'])

    by_position = by_position.merge(position_color_map, on=['player', 'position'], how='left')
    by_position['color_hex'] = by_position['color_hex'].fillna(unknown_color)
    by_position['sort_order'] = by_position['sort_order'].fillna(101).astype(int)
    by_position['color_key'] = by_position.apply(
        lambda row: f"{row['player']}|||{row['color_value']}",
        axis=1,
    )

    df = pd.concat([
        by_squad,
        by_result,
        by_position[['player', 'season', 'season_sort', 'apps', 'color_mode', 'color_value']]
    ], ignore_index=True)

    chart_configs = {
        'Squad': {
            'sort': ['1st XV', '2nd XV', 'Unknown'],
            'colors': ['#202946', '#7d96e8', '#99151520'],
        },
        'Result': {
            'sort': ['Win', 'Loss', 'Draw', 'Estimated'],
            'colors': ['#146f14', '#981515', 'goldenrod', '#6b7280'],
            'allowed': ['Win', 'Loss', 'Draw', 'Estimated'],
        },
    }

    def build_mode_chart(mode, sort_values, color_values, allowed_values=None):
        mode_df = df[df['color_mode'] == mode].copy()
        if allowed_values:
            mode_df = mode_df[mode_df['color_value'].isin(allowed_values)].copy()
        
        # Filter sort and color values to only those present in the data
        unique_values = sorted(mode_df['color_value'].unique())
        filtered_sort = [v for v in sort_values if v in unique_values]
        color_map = dict(zip(sort_values, color_values))
        filtered_colors = [color_map[v] for v in filtered_sort]
        
        return (
            alt.Chart(mode_df)
            .mark_bar()
            .encode(
                x=alt.X('sum(apps):Q', title='Appearances'),
                y=alt.Y(
                    'season:N',
                    title='Season',
                    sort=alt.EncodingSortField(field='season_sort', order='descending', op='max')
                ),
                color=alt.Color(
                    'color_value:N',
                    sort=alt.EncodingSortField(field='sum(apps)', op='sum', order='descending'),
                    scale=alt.Scale(domain=filtered_sort, range=filtered_colors),
                    legend=alt.Legend(orient='bottom', title=None)
                ),
                tooltip=[
                    alt.Tooltip('player:N', title='Player'),
                    alt.Tooltip('season:N', title='Season'),
                    alt.Tooltip('color_value:N', title='Group'),
                    alt.Tooltip('sum(apps):Q', title='Appearances')
                ]
            )
            .properties(
                title=alt.Title('Appearances Breakdown', subtitle=f'Games per season, coloured by {mode.lower()}'),
                width=400,
                height=alt.Step(30),
            )
            .configure_view(
                strokeWidth=0
            )
            .configure(
                background='transparent'
            )
        )

    def build_position_chart():
        position_df = by_position.copy()
        
        # Build global position-to-color mapping (deduplicated across all players)
        position_totals = position_df.groupby('color_value')['apps'].sum().reset_index(name='total_apps')
        # Separate bench from regular positions
        regular_positions = position_totals[~position_totals['color_value'].str.lower().isin(['bench', 'unknown', ''])]
        regular_positions = regular_positions.sort_values('total_apps', ascending=False).reset_index(drop=True)
        
        bench_positions = position_totals[position_totals['color_value'].str.lower() == 'bench']
        unknown_positions = position_totals[position_totals['color_value'].str.lower().isin(['unknown', ''])]
        
        # Assign colors: regular positions by frequency, then bench, then unknown
        pos_to_color = {}
        for idx, row in regular_positions.iterrows():
            color = palette_by_rank[min(idx, len(palette_by_rank) - 1)]
            pos_to_color[row['color_value']] = color
        
        for _, row in bench_positions.iterrows():
            pos_to_color[row['color_value']] = bench_color
        
        for _, row in unknown_positions.iterrows():
            pos_to_color[row['color_value']] = unknown_color
        
        # Build sorted domain and range
        color_domain = list(pos_to_color.keys())
        color_range = [pos_to_color[pos] for pos in color_domain]
        
        # Calculate stack order per position based on total appearances
        stack_order_map = {}
        stacked = 0
        for _, row in regular_positions.iterrows():
            stack_order_map[row['color_value']] = stacked
            stacked += 1
        # Bench always comes last
        for _, row in bench_positions.iterrows():
            stack_order_map[row['color_value']] = 1000
        for _, row in unknown_positions.iterrows():
            stack_order_map[row['color_value']] = 1001
        
        position_df['stack_order'] = position_df['color_value'].map(stack_order_map)
        
        return (
            alt.Chart(position_df)
            .mark_bar()
            .encode(
                x=alt.X('sum(apps):Q', title='Appearances'),
                y=alt.Y(
                    'season:N',
                    title='Season',
                    sort=alt.EncodingSortField(field='season_sort', order='descending', op='max')
                ),
                color=alt.Color(
                    'color_value:N',
                    scale=alt.Scale(domain=color_domain, range=color_range),
                    legend=alt.Legend(orient='bottom', title=None)
                ),
                order=alt.Order('stack_order:Q'),
                tooltip=[
                    alt.Tooltip('player:N', title='Player'),
                    alt.Tooltip('season:N', title='Season'),
                    alt.Tooltip('color_value:N', title='Position'),
                    alt.Tooltip('sum(apps):Q', title='Appearances')
                ]
            )
            .properties(
                title=alt.Title('Appearances Breakdown', subtitle='Games per season, coloured by position'),
                width=400,
                height=alt.Step(30),
            )
            .configure_view(
                stroke=None
            )
            .configure(
                background='transparent'
            )
        )

    output_path = Path(output_file)
    output_dir = output_path.parent
    output_stem = output_path.stem
    charts = {}
    for mode, config in chart_configs.items():
        chart = build_mode_chart(mode, config['sort'], config['colors'], config.get('allowed'))
        chart.save(output_dir / f'{output_stem}_{mode.lower()}.json')
        charts[mode] = chart

    position_chart = build_position_chart()
    position_chart.save(output_dir / f'{output_stem}_position.json')
    charts['Position'] = position_chart

    return charts


def _parse_profile_scorer_payload(value):
    if value is None:
        return {}
    if isinstance(value, dict):
        return {
            str(key).strip(): int(count)
            for key, count in value.items()
            if str(key).strip() and pd.notna(count)
        }

    raw = str(value or '').strip()
    if not raw or raw in {'{}', '[]', 'null', 'None'}:
        return {}

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}

    if not isinstance(parsed, dict):
        return {}

    payload = {}
    for key, count in parsed.items():
        name = str(key).strip()
        if not name:
            continue
        try:
            payload[name] = int(count)
        except (TypeError, ValueError):
            continue
    return payload


def player_full_profile_position_donut_chart(db, output_file='data/charts/player_full_profile_position_donut.json'):
    """Generate a per-player position breakdown donut chart for the full profile page."""

    df = db.con.execute(
        """
        SELECT
            player,
            COALESCE(NULLIF(position, ''), 'Unknown') AS position,
            COUNT(*) AS appearances,
        FROM player_appearances
        GROUP BY 1, 2
        """
    ).df()

    df['position'] = df['position'].astype(str).str.strip()
    totals = (
        df.groupby('position', as_index=False)['appearances']
        .sum()
        .sort_values(['appearances', 'position'], ascending=[False, True])
        .reset_index(drop=True)
    )
    palette_by_rank = FULL_PROFILE_POSITION_PALETTE_BY_RANK
    bench_color = FULL_PROFILE_POSITION_BENCH_COLOR
    unknown_color = FULL_PROFILE_POSITION_UNKNOWN_COLOR

    regular_positions = [
        position for position in totals['position'].tolist()
        if position.lower() not in {'bench', 'unknown'}
    ]
    bench_positions = [position for position in totals['position'].tolist() if position.lower() == 'bench']
    unknown_positions = [position for position in totals['position'].tolist() if position.lower() == 'unknown']

    color_domain = regular_positions + bench_positions + unknown_positions
    color_range = (
        [palette_by_rank[min(idx, len(palette_by_rank) - 1)] for idx, _ in enumerate(regular_positions)]
        + [bench_color for _ in bench_positions]
        + [unknown_color for _ in unknown_positions]
    )

    sort_order_map = {}
    for idx, position in enumerate(regular_positions, start=1):
        sort_order_map[position] = idx
    for position in bench_positions:
        sort_order_map[position] = 100
    for position in unknown_positions:
        sort_order_map[position] = 101

    df['sort_order'] = df['position'].map(sort_order_map).fillna(101).astype(int)

    base = alt.Chart(df).encode(
        order=alt.Order('appearances:Q', sort='ascending'),
        theta=alt.Theta('appearances:Q', title='Appearances', sort="descending", stack=True)
    )

    arc = (
        base
        .mark_arc(innerRadius=40, outerRadius=120, stroke='#ffffff', strokeWidth=2)
        .encode(
            color=alt.Color(
                'position:N',
                sort=alt.EncodingSortField(field='sort_order', op='min', order='ascending'),
                scale=alt.Scale(domain=color_domain, range=color_range),
                legend=None,
            ),
            tooltip=[
                alt.Tooltip('player:N', title='Player'),
                alt.Tooltip('position:N', title='Position'),
                alt.Tooltip('appearances:Q', title='Appearances'),
            ],
        )
    )

    position_labels = base.mark_text(
        font='PT Sans Narrow',
        fontSize=18,
        fontWeight='bold',
        radius=145,
        dy=-5
    ).encode(
        color=alt.Color('position:N', scale=alt.Scale(domain=color_domain, range=color_range), legend=None),
        text=alt.Text('position_label:N'),
        opacity=alt.condition("datum.appearances > 2", alt.value(1), alt.value(0))
    ).transform_calculate(
        position_label="split(datum.position, ' ')"
    )

    count_labels = base.mark_text(
        fontSize=18,
        color='white',
        radius=80
    ).encode(
        text=alt.Text('appearances:N')
    )

    chart = (
        arc + position_labels + count_labels
    ).resolve_scale(
        color='shared'
    ).configure_view(
        stroke=None
    ).configure(
        background='transparent'
    ).properties(
        title="Position",
        width=300,
        height=300
    )


    chart.save(output_file)
    return chart


def player_full_profile_career_timeline_chart(db, output_file='data/charts/player_full_profile_career_timeline.json'):
    """Generate a per-player career milestone timeline for the full profile page.

    Two tracks:
      • Appearance milestones (debut, 25/50/100 club + 1st XV, last game)
        joined by a subtle horizontal connecting line.
      • Event milestones (first try, first 1st XV try, first captaincy,
        first 1st XV captaincy, MOTM) offset above the appearance track.
    """
    appearances_df = db.con.execute(
        """
        SELECT
            pa.player,
            pa.squad,
            pa.date,
            pa.is_captain,
            pa.club_appearance_number,
            g.opposition,
            g.home_away,
            g.game_id,
            g.result,
            g.score_for,
            g.score_against
        FROM player_appearances pa
        LEFT JOIN games g USING (game_id)
        ORDER BY pa.player, pa.date, pa.game_id
        """
    ).df()

    games_df = db.con.execute(
        """
        SELECT
            game_id, date, opposition, home_away, squad,
            tries_scorers, motm, result, score_for, score_against
        FROM games
        ORDER BY date, game_id
        """
    ).df()

    milestone_counts = {25, 50, 100}
    rows = []

    if not appearances_df.empty:
        appearances_df['date'] = pd.to_datetime(appearances_df['date'], errors='coerce')
        appearances_df = appearances_df.dropna(subset=['date']).copy()

    if not games_df.empty:
        games_df['date'] = pd.to_datetime(games_df['date'], errors='coerce')
        games_df = games_df.dropna(subset=['date']).copy()

    def _fmt_result(result, sf, sa):
        if not result or pd.isna(result):
            return ''
        letter = str(result)[0].upper()
        try:
            return f"{letter} {int(sf)}-{int(sa)}"
        except (TypeError, ValueError):
            return letter

    for player, player_apps in appearances_df.groupby('player', sort=False):
        player_apps = player_apps.sort_values(['date', 'game_id']).reset_index(drop=True)
        if player_apps.empty:
            continue

        player_key = clean_name(player)
        player_game_ids = set(player_apps['game_id'])
        player_1st_game_ids = set(player_apps[player_apps['squad'].astype(str).eq('1st')]['game_id'])

        def add_event(event_key, label, row_type, date_value, detail,
                      squad='', game_id='', result='', score_for=None, score_against=None):
            dt = pd.to_datetime(date_value, errors='coerce')
            if pd.isna(dt):
                return
            rows.append({
                'player': player,
                'event_key': event_key,
                'event_label': label,
                'row_type': row_type,
                'date': dt,
                'detail': detail,
                'squad': str(squad) if squad and pd.notna(squad) else '',
                'game_id': game_id,
                'result_label': _fmt_result(result, score_for, score_against),
                'event_rank': len(rows) + 1,
            })

        # ── Appearance milestones ──────────────────────────────────────────
        debut = player_apps.iloc[0]
        add_event('debut', 'Club debut', 'appearance',
                  debut['date'], f"v {debut['opposition']} ({debut['home_away']})",
                  debut['squad'], debut['game_id'],
                  debut.get('result'), debut.get('score_for'), debut.get('score_against'))

        first_xv_apps = player_apps[player_apps['squad'].astype(str).eq('1st')].reset_index(drop=True)

        if not first_xv_apps.empty:
            xv_debut = first_xv_apps.iloc[0]
            if xv_debut['game_id'] != debut['game_id']:
                add_event('first_xv_debut', '1st XV debut', 'appearance',
                          xv_debut['date'], f"v {xv_debut['opposition']} ({xv_debut['home_away']})",
                          xv_debut['squad'], xv_debut['game_id'],
                          xv_debut.get('result'), xv_debut.get('score_for'), xv_debut.get('score_against'))

        # Club appearance milestones (25, 50, 100)
        club_milestone_game_ids = {}
        for _, app_row in player_apps.iterrows():
            try:
                n = int(app_row['club_appearance_number'])
            except (TypeError, ValueError):
                continue
            if n in milestone_counts:
                club_milestone_game_ids[n] = app_row['game_id']
                add_event(f'milestone_{n}', f'{n} appearances', 'appearance',
                          app_row['date'], f"v {app_row['opposition']} ({app_row['home_away']})",
                          app_row['squad'], app_row['game_id'],
                          app_row.get('result'), app_row.get('score_for'), app_row.get('score_against'))

        # 1st XV appearance milestones — skip if coincides with club milestone
        for xv_idx, xv_row in first_xv_apps.iterrows():
            n = xv_idx + 1
            if n in milestone_counts and club_milestone_game_ids.get(n) != xv_row['game_id']:
                add_event(f'milestone_{n}_1st', f'{n} 1st XV appearances', 'appearance',
                          xv_row['date'], f"v {xv_row['opposition']} ({xv_row['home_away']})",
                          xv_row['squad'], xv_row['game_id'],
                          xv_row.get('result'), xv_row.get('score_for'), xv_row.get('score_against'))

        last_row = player_apps.iloc[-1]
        add_event('last_game', 'Last appearance', 'appearance',
                  last_row['date'], f"v {last_row['opposition']} ({last_row['home_away']})",
                  last_row['squad'], last_row['game_id'],
                  last_row.get('result'), last_row.get('score_for'), last_row.get('score_against'))

        # ── Event milestones ───────────────────────────────────────────────
        player_games_sorted = (
            games_df[games_df['game_id'].isin(player_game_ids)]
            .sort_values('date')
            .copy()
        )

        # Try milestones
        first_try_game = None
        first_xv_try_game = None
        for _, game in player_games_sorted.iterrows():
            payload = _parse_profile_scorer_payload(game.get('tries_scorers'))
            is_scorer = any(clean_name(nm) == player_key and c > 0 for nm, c in payload.items())
            if is_scorer:
                if first_try_game is None:
                    first_try_game = game
                if first_xv_try_game is None and game['game_id'] in player_1st_game_ids:
                    first_xv_try_game = game
            if first_try_game is not None and first_xv_try_game is not None:
                break

        if first_try_game is not None:
            g = first_try_game
            add_event('first_try', 'First try', 'event',
                      g['date'], f"v {g['opposition']} ({g['home_away']})",
                      '', g['game_id'], g.get('result'), g.get('score_for'), g.get('score_against'))

        if first_xv_try_game is not None and (
            first_try_game is None or first_xv_try_game['game_id'] != first_try_game['game_id']
        ):
            g = first_xv_try_game
            add_event('first_xv_try', 'First 1st XV try', 'event',
                      g['date'], f"v {g['opposition']} ({g['home_away']})",
                      '1st', g['game_id'], g.get('result'), g.get('score_for'), g.get('score_against'))

        # Captaincy milestones
        cap_rows = player_apps[player_apps['is_captain'] == True]
        if not cap_rows.empty:
            cap = cap_rows.iloc[0]
            add_event('first_captaincy', 'First captaincy', 'event',
                      cap['date'], f"v {cap['opposition']} ({cap['home_away']})",
                      cap['squad'], cap['game_id'],
                      cap.get('result'), cap.get('score_for'), cap.get('score_against'))

        # MOTM (all known occurrences, including joint awards in one field)
        invalid_motm_names = {'', 'none', 'null', 'nan', 'n/a', 'na', 'tbc', '-', 'unknown'}
        for _, game in player_games_sorted.iterrows():
            motm_val = game.get('motm')
            if not motm_val or pd.isna(motm_val):
                continue

            motm_raw = str(motm_val).strip()
            if not motm_raw or motm_raw.lower() in invalid_motm_names:
                continue

            # Match the splitter used in player_stats_motm_chart.
            motm_parts = [
                part.strip() for part in re.split(r'\s*(?:,|/|&|\band\b|\+)\s*', motm_raw)
                if part and part.strip()
            ]

            matched_player = False
            for motm_name in motm_parts:
                canonical_name = other_names.get(motm_name, motm_name)
                try:
                    if clean_name(canonical_name) == player_key:
                        matched_player = True
                        break
                except Exception:
                    # Ignore malformed names; they should not block valid MOTM records.
                    continue

            if matched_player:
                g = game
                add_event('motm', 'Man of the Match', 'event',
                          g['date'], f"v {g['opposition']} ({g['home_away']})",
                          g['squad'], g['game_id'], g.get('result'), g.get('score_for'), g.get('score_against'))

    # ── Build timeline DataFrame ──────────────────────────────────────────
    timeline_df = pd.DataFrame(rows)
    if timeline_df.empty:
        timeline_df = pd.DataFrame(columns=[
            'player', 'event_key', 'event_label', 'row_type', 'date',
            'detail', 'squad', 'game_id', 'result_label', 'event_rank',
            'event_date_label', 'event_sort', 'squad_label', 'row_y',
            'symbol_text', 'symbol_fill', 'symbol_stroke', 'symbol_text_color',
        ])
    else:
        timeline_df = timeline_df.sort_values(['player', 'date', 'event_rank']).reset_index(drop=True)
        timeline_df['event_date_label'] = timeline_df['date'].dt.strftime('%-d %b %Y')
        timeline_df['event_sort'] = timeline_df['date'].astype('int64')
        timeline_df['squad_label'] = timeline_df['squad'].map(
            {'1st': '1st XV', '2nd': '2nd XV'}
        ).fillna('Club')
        # row_y: 1 = appearance track (lower, near x-axis), 0 = event track (upper)
        timeline_df['row_y'] = timeline_df['row_type'].map({'appearance': 1, 'event': 0}).fillna(0)
        event_style_map = {
            # ── Appearance milestones ─────────────────────────────────────
            'debut':             {'symbol_text': '1',   'fill': '#ffffff', 'stroke': '#202946', 'text_color': '#202946'},
            'first_xv_debut':    {'symbol_text': '1',   'fill': '#202946', 'stroke': '#7d96e8', 'text_color': '#ffffff'},
            'milestone_25':      {'symbol_text': '25',  'fill': '#c6894a', 'stroke': 'transparent',    'text_color': '#3d230f'},
            'milestone_50':      {'symbol_text': '50',  'fill': '#b9c2cf', 'stroke': 'transparent',    'text_color': '#1f2833'},
            'milestone_100':     {'symbol_text': '100', 'fill': '#c6894a', 'stroke': 'transparent',    'text_color': '#4a3500'},
            'milestone_25_1st':  {'symbol_text': '25',  'fill': '#c6894a', 'stroke': '#9f6b37', 'text_color': '#3d230f'},
            'milestone_50_1st':  {'symbol_text': '50',  'fill': '#b9c2cf', 'stroke': '#8e98a8', 'text_color': '#1f2833'},
            'milestone_100_1st': {'symbol_text': '100', 'fill': '#c6894a', 'stroke': '#d39d00', 'text_color': '#4a3500'},
            'last_game':         {'symbol_text': '',    'fill': '#ffffff', 'stroke': '#000000', 'text_color': '#000000'},
            # ── Event milestones ──────────────────────────────────────────
            'first_try':         {'symbol_text': 'T',  'fill': '#991515', 'stroke': 'transparent',    'text_color': '#991515'},
            'first_xv_try':      {'symbol_text': 'T',  'fill': '#991515', 'stroke': 'transparent',    'text_color': '#991515'},
            'first_captaincy':   {'symbol_text': 'C',  'fill': '#7d96e8', 'stroke': 'transparent',    'text_color': '#7d96e8'},
            'motm':              {'symbol_text': '',    'fill': '#c6894a', 'stroke': '#202946', 'text_color': '#c6894a'},
        }
        timeline_df['symbol_text']       = timeline_df['event_key'].map(lambda k: event_style_map.get(k, {}).get('symbol_text', ''))
        timeline_df['symbol_fill']       = timeline_df['event_key'].map(lambda k: event_style_map.get(k, {}).get('fill', '#202946'))
        timeline_df['symbol_stroke']     = timeline_df['event_key'].map(lambda k: event_style_map.get(k, {}).get('stroke', 'none'))
        timeline_df['symbol_text_color'] = timeline_df['event_key'].map(lambda k: event_style_map.get(k, {}).get('text_color', ''))
        timeline_df['symbol_shape']      = timeline_df['event_key'].map(lambda k: 'M-.5206-6.2483-.3929-6.5554-.277-6.834C-.1745-7.0804.1745-7.0804.277-6.834L.3929-6.5554.5206-6.2483.5415-6.198 1.9134-2.8996C1.9566-2.7957 2.0543-2.7248 2.1664-2.7158L5.7274-2.4303 5.7816-2.426 6.1132-2.3994 6.414-2.3753C6.68-2.354 6.7878-2.022 6.5852-1.8484L6.356-1.6521 6.1034-1.4357 6.062-1.4003 3.349.9237C3.2636.9969 3.2263 1.1117 3.2524 1.2211L4.0812 4.6959 4.0939 4.7489 4.171 5.0724 4.2411 5.3659C4.303 5.6255 4.0206 5.8307 3.7929 5.6916L3.5354 5.5343 3.2515 5.3609 3.205 5.3325.1564 3.4704C.0604 3.4118-.0603 3.4118-.1563 3.4704L-3.2049 5.3325-3.2514 5.3609-3.5352 5.5343-3.7927 5.6916C-4.0204 5.8307-4.3028 5.6255-4.2409 5.3659L-4.1709 5.0724-4.0937 4.7489-4.0811 4.6959-3.2522 1.2211C-3.2261 1.1117-3.2634.9968-3.3488.9237L-6.0618-1.4003-6.1032-1.4357-6.3558-1.6521-6.585-1.8484C-6.7877-2.022-6.6798-2.354-6.4138-2.3753L-6.113-2.3994-5.7815-2.426-5.7272-2.4303-2.1663-2.7158C-2.0542-2.7248-1.9565-2.7958-1.9133-2.8996L-.5414-6.198-.5205-6.2483Z' if k == 'motm' else 'circle')   

    # ── Chart ─────────────────────────────────────────────────────────────
    tooltip_encoding = [
        alt.Tooltip('player:N',           title='Player'),
        alt.Tooltip('event_label:N',      title='Milestone'),
        alt.Tooltip('event_date_label:N', title='Date'),
        alt.Tooltip('detail:N',           title='Match'),
        alt.Tooltip('result_label:N',     title='Result'),
        alt.Tooltip('squad_label:N',      title='Squad'),
    ]
    year_axis = alt.Axis(
        format='%Y',
        grid=False,
        labelAngle=0,
        labelFlush=False,
        tickCount='year',
        tickSize=10,
        labelFontSize=18,
        domainWidth=3,
        tickWidth=2,
        title=None
    )
    # y scale: row_y=1 → appearance track (lower), row_y=0 → event track (upper)
    y_enc = alt.Y(
        'row_type:N', 
        scale=alt.Scale(
            domain=['event', 'appearance'], 
            range=[0, 1]
        ), 
        axis=alt.Axis(title=None, values=['event', 'appearance'], labels=False, ticks=False, domain=False)  
    )

    source = alt.Chart(timeline_df).encode(
        x=alt.X('date:T', axis=year_axis),
        y=alt.Y('row_type:N', axis=None),
        tooltip=tooltip_encoding,
    )

    # Connecting line through appearance milestones (debut → last_game)
    connecting_line = (
        source
        .transform_filter(alt.datum.row_type == 'appearance')
        .mark_line(color='#202946', strokeWidth=5, opacity=0.1)
    )
    # Circles for appearance milestones
    appearance_circles = (
        source
        .transform_filter(alt.datum.row_type == 'appearance')
        .mark_point(filled=True, shape='circle', size=600, strokeWidth=2.2, opacity=1)
        .encode(
            color=alt.Color('symbol_fill:N', scale=None, legend=None),
            stroke=alt.Stroke('symbol_stroke:N', scale=None, legend=None)
        )
    )
    # Numbers/label inside circles
    circle_text = (
        source
        .transform_filter(
            (alt.datum.row_type == 'appearance') & (alt.datum.symbol_text != '')
        )
        .mark_text(
            align='center', baseline='middle',
            font='PT Sans Narrow', fontWeight='bold', fontSize=13,
        )
        .encode(
            text=alt.Text('symbol_text:N'),
            color=alt.Color('symbol_text_color:N', scale=None, legend=None),
        )
    )
    # Bold letter glyphs for event milestones (T, C)
    event_letters = (
        source
        .transform_filter(
            (alt.datum.row_type == 'event') & (alt.datum.event_key != 'motm')
        )
        .mark_text(
            align='center', baseline='middle',
            font='PT Sans Narrow', fontWeight='bold', fontSize=20,
        )
        .encode(
            text=alt.Text('symbol_text:N'),
            color=alt.Color('symbol_text_color:N', scale=None, legend=None),
        )
    )

    # Star for MOTM
    motm_stars = (
        source
        .transform_filter(alt.datum.event_key == 'motm')
        .mark_point(size=10, strokeWidth=1, opacity=1)
        .encode(
            fill=alt.Color('symbol_fill:N', scale=None, legend=None),
            stroke=alt.Stroke('symbol_stroke:N', scale=None, legend=None),
            shape=alt.Shape('symbol_shape:N', scale=None, legend=None)

        )
    )
    # Diagonal detail labels (match reference, e.g. "v Horsham (A)")
    detail_text = (
        source
        .mark_text(
            align='left', baseline='bottom', angle=300, color='#4a5568',
            font='PT Sans Narrow', fontSize=12,
            yOffset=-15, xOffset=15,
        )
        .encode(
            text=alt.Text('detail:N'),
            color=alt.Color('symbol_text_color:N', scale=None, legend=None)
        )
    )
    chart = (
        alt.layer(
            connecting_line, 
            appearance_circles, 
            circle_text,
            event_letters, 
            motm_stars, 
            detail_text,
        )
        .properties(width='container', height=60)
        .resolve_scale(y='shared', x='shared', shape='independent')
        .configure_view(stroke=None)
        .configure(background='transparent')
    )

    chart.save(output_file)
    return chart

seasons = ["2021/22", "2022/23", "2023/24", "2024/25", "2025/26"]
seasons_hist = ["2016/17", "2017/18", "2018/19", "2019/20"]

turnover_filter = alt.selection_point(fields=["Turnover"], bind="legend")
put_in_filter = alt.selection_point(fields=["Team"], bind="legend")
team_filter = alt.selection_point(fields=["Opposition"])

color_scale = alt.Scale(domain=["EG", "Opposition"], range=["#202946", "#981515"])
opacity_scale = alt.Scale(domain=["Turnover", "Retained"], range=[1, 0.5])

# Text labels anchored per-facet at the maximum point of each line.
def _unit_label(base, unit, color, value_field):
    label_dy = {
        "Total": -20,
        "Forwards": -12,
        "Backs": 10,
    }
    label_dx = {
        "Total": 0,
        "Forwards": 0,
        "Backs": 0,
    }

    aggregate_field = "min_value" if unit == "Backs" else "max_value"
    baseline = "top" if unit == "Backs" else "bottom"

    return (
        base.transform_filter(alt.datum.unit == unit)
        .transform_calculate(season_order="toNumber(split(datum.season, '/')[0])")
        .transform_joinaggregate(
            max_value=f"max({value_field})",
            min_value=f"min({value_field})",
            groupby=["squad"],
        )
        .transform_filter(f"datum.{value_field} > 0")
        .transform_filter(f"datum.{value_field} == datum.{aggregate_field}")
        .transform_window(
            rank="row_number()",
            groupby=["squad"],
            sort=[alt.SortField("season_order", order="descending")],
        )
        .transform_filter("datum.rank == 1")
        .mark_text(
            align="center",
            baseline=baseline,
            dy=label_dy.get(unit, -8),
            dx=label_dx.get(unit, 0),
            fontSize=14 if unit == "Total" else 12,
            color=color,
            fontWeight="bold" if unit == "Total" else "normal",
        )
        .encode(
            x=alt.X("season:O"),
            y=alt.Y(f"{value_field}:Q"),
            text=alt.value(unit),
        )
    )

def squad_continuity_average_chart(db, output_file='data/charts/squad_continuity_average.json'):
    """Generate squad continuity average chart (avg players retained per season) from canonical backend data."""

    # Get all player appearances ordered by game date
    appearances_df = db.con.execute(
        """
        SELECT 
            pa.game_id,
            pa.player,
            pa.squad,
            pa.unit,
            g.date,
            g.season
        FROM player_appearances pa
        JOIN games g ON pa.game_id = g.game_id
        WHERE pa.is_starter = TRUE
        ORDER BY pa.squad, g.season, g.date, g.game_id
        """
    ).df()

    if appearances_df.empty:
        print("No starter appearance data found for continuity chart.")
        return None

    # Calculate retention for each consecutive game pair
    retention_records = []
    
    for squad in ['1st', '2nd']:
        squad_data = appearances_df[appearances_df['squad'] == squad].copy()
        
        # Group by season and game
        for season in squad_data['season'].unique():
            season_data = squad_data[squad_data['season'] == season]
            games = season_data.groupby('game_id')
            game_list = list(games)
            
            if len(game_list) < 2:
                continue
            
            # Calculate retention between consecutive games
            retentions_by_unit = {'Total': [], 'Forwards': [], 'Backs': []}
            
            for i in range(1, len(game_list)):
                prev_game_id, prev_game_data = game_list[i - 1]
                curr_game_id, curr_game_data = game_list[i]
                
                # Get players from each game by unit
                prev_players = {
                    'Total': set(prev_game_data['player'].unique()),
                    'Forwards': set(prev_game_data[prev_game_data['unit'] == 'Forwards']['player'].unique()),
                    'Backs': set(prev_game_data[prev_game_data['unit'] == 'Backs']['player'].unique()),
                }
                
                curr_players = {
                    'Total': set(curr_game_data['player'].unique()),
                    'Forwards': set(curr_game_data[curr_game_data['unit'] == 'Forwards']['player'].unique()),
                    'Backs': set(curr_game_data[curr_game_data['unit'] == 'Backs']['player'].unique()),
                }
                
                # Count retained players
                for unit in ['Total', 'Forwards', 'Backs']:
                    if len(prev_players[unit]) > 0:
                        retained = len(prev_players[unit] & curr_players[unit])
                        retentions_by_unit[unit].append(retained)
            
            # Average retention for the season
            for unit in ['Total', 'Forwards', 'Backs']:
                if retentions_by_unit[unit]:
                    avg_retention = sum(retentions_by_unit[unit]) / len(retentions_by_unit[unit])
                    retention_records.append({
                        'season': season,
                        'squad': squad,
                        'unit': unit,
                        'retained': avg_retention
                    })
    
    df = pd.DataFrame(retention_records)
    
    if df.empty:
        print("No continuity data calculated.")
        return None

    base = alt.Chart(df).encode(
        x=alt.X(
            "season:O",
            sort=alt.SortOrder("ascending"),
            title="Season",
            axis=alt.Axis(
                labelAngle=0,
                labelOverlap="parity"
            )
        ),
        y=alt.Y(
            "retained:Q",
            title="Average Players Retained",
            scale=alt.Scale(zero=True),
            axis=alt.Axis(tickMinStep=1),
        ),
        detail=[alt.Detail("unit:N")],
        tooltip=[
            alt.Tooltip("season:O", title="Season"),
            alt.Tooltip("squad:N", title="Squad"),
            alt.Tooltip("unit:N", title="Unit"),
            alt.Tooltip("retained:Q", title="Avg Retained", format=".1f"),
        ],
    )

    total_line = (
        base.transform_filter(alt.datum.unit == "Total")
        .mark_line(opacity=0.8, color="#202946", point={"filled": True, "color": "#7d96e8", "stroke":"#202946", "size": 75, "strokeWidth":2}, strokeWidth=3)
    )

    forwards_line = (
        base.transform_filter(alt.datum.unit == "Forwards")
        .mark_line(opacity=0.8, color="blue", point={"filled": True, "color": "blue", "stroke":"darkblue", "size": 50, "strokeWidth":2}, strokeWidth=2)
    )

    backs_line = (
        base.transform_filter(alt.datum.unit == "Backs")
        .mark_line(opacity=0.8, color="black", point={"filled": True, "color": "white", "stroke": "black", "size": 50, "strokeWidth": 2}, strokeWidth=2)
    )

    label_total    = _unit_label(base, "Total", "#202946", "retained")
    label_forwards = _unit_label(base, "Forwards", "darkblue", "retained")
    label_backs    = _unit_label(base, "Backs", "black", "retained")

    # Selected-season highlight layers (isSelected injected by JavaScript at render time).
    total_selected = (
        base.transform_filter("datum.unit === 'Total' && datum.isSelected")
        .mark_point(filled=True, size=250, color="#7d96e8", stroke="#202946", strokeWidth=3)
    )
    forwards_selected = (
        base.transform_filter("datum.unit === 'Forwards' && datum.isSelected")
        .mark_point(filled=True, size=180, color="blue", stroke="darkblue", strokeWidth=3)
    )
    backs_selected = (
        base.transform_filter("datum.unit === 'Backs' && datum.isSelected")
        .mark_point(filled=True, size=180, color="white", stroke="black", strokeWidth=3)
    )

    chart = (
        alt.layer(
            total_line, forwards_line, backs_line,
            label_total, label_forwards, label_backs,
            total_selected, forwards_selected, backs_selected,
        )
        .properties(width=200, height=400)
        .facet(
            column=alt.Column(
                "squad:N",
                sort=["1st", "2nd"],
                title=None,
                header=alt.Header(
                    labelFontSize=20,
                    labelPadding=6,
                    labelExpr="datum.value + ' XV'",
                ),
            ),
            spacing=10
        )
        .properties(
            title=alt.Title(
                text="Squad Continuity",
                subtitle=["Average number of players retained from game to game."],
            )
        )
    )

    chart.save(output_file)
    return chart


def squad_size_trend_chart(db, output_file='data/charts/squad_size_trend.json'):
    """Generate squad size trend chart template from canonical backend data."""

    df = db.con.execute(
        """
        SELECT season, squad, unit, COUNT(DISTINCT player) AS players
        FROM player_appearances
        WHERE unit IN ('Forwards', 'Backs')
        GROUP BY season, squad, unit

        UNION ALL

        SELECT season, squad, 'Total' AS unit, COUNT(DISTINCT player) AS players
        FROM player_appearances
        GROUP BY season, squad

        UNION ALL

        SELECT season, 'Total' AS squad, unit, COUNT(DISTINCT player) AS players
        FROM player_appearances
        WHERE unit IN ('Forwards', 'Backs')
        GROUP BY season, unit

        UNION ALL

        SELECT season, 'Total' AS squad, 'Total' AS unit, COUNT(DISTINCT player) AS players
        FROM player_appearances
        GROUP BY season

        ORDER BY season, squad, unit
        """
    ).df()

    if df.empty:
        print("No player appearance data found for squad size trend chart.")
        return None

    base = alt.Chart(df).encode(
        x=alt.X(
            "season:O",
            sort=alt.SortOrder("ascending"),
            title="Season",
            axis=alt.Axis(
                labelAngle=0,
                labelOverlap="parity"
            )
        ),
        y=alt.Y(
            "players:Q",
            title="Players",
            scale=alt.Scale(zero=True),
            axis=alt.Axis(tickMinStep=1),
        ),
        detail=[alt.Detail("unit:N")],
        tooltip=[
            alt.Tooltip("season:O", title="Season"),
            alt.Tooltip("squad:N", title="Squad"),
            alt.Tooltip("unit:N", title="Unit"),
            alt.Tooltip("players:Q", title="Players"),
        ],
    )

    total_line = (
        base.transform_filter(alt.datum.unit == "Total")
        .mark_line(opacity=0.8,color="#202946", point={"filled": True, "color": "#7d96e8", "stroke":"#202946", "size": 75, "strokeWidth":2}, strokeWidth=3)
    )

    forwards_line = (
        base.transform_filter(alt.datum.unit == "Forwards")
        .mark_line(opacity=0.8, color="blue", point={"filled": True, "color": "blue", "stroke":"darkblue", "size": 50, "strokeWidth":2}, strokeWidth=2)
    )

    backs_line = (
        base.transform_filter(alt.datum.unit == "Backs")
        .mark_line(opacity=0.8, color="black",point={"filled": True, "color":"white", "stroke": "black", "size": 50, "strokeWidth": 2}, strokeWidth=2)
    )

    label_total    = _unit_label(base, "Total", "#202946", "players")
    label_forwards = _unit_label(base, "Forwards", "darkblue", "players")
    label_backs    = _unit_label(base, "Backs", "black", "players")

    # Selected-season highlight layers (isSelected injected by JavaScript at render time).
    # Larger point overlays for the selected season per unit, drawn on top.
    total_selected = (
        base.transform_filter("datum.unit === 'Total' && datum.isSelected")
        .mark_point(filled=True, size=250, color="#7d96e8", stroke="#202946", strokeWidth=3)
    )
    forwards_selected = (
        base.transform_filter("datum.unit === 'Forwards' && datum.isSelected")
        .mark_point(filled=True, size=180, color="blue", stroke="darkblue", strokeWidth=3)
    )
    backs_selected = (
        base.transform_filter("datum.unit === 'Backs' && datum.isSelected")
        .mark_point(filled=True, size=180, color="white", stroke="black", strokeWidth=3)
    )

    chart = (
        alt.layer(
            total_line, forwards_line, backs_line,
            label_total, label_forwards, label_backs,
            total_selected, forwards_selected, backs_selected,
        )
        .properties(width=200, height=400)
        .facet(
            column=alt.Column(
                "squad:N",
                sort=["1st", "2nd", "Total"],
                title=None,
                header=alt.Header(
                    labelFontSize=20,
                    labelPadding=6,
                    labelExpr="datum.value == 'Total' ? 'Total' : datum.value + ' XV'",
                ),
            ),
            spacing=10
        )
        .properties(
            title=alt.Title(
                text="Squad Size",
                subtitle=["Total, forwards and backs representing each squad each season.", "Select Game Type or Min Apps to filter which games count towards the totals."],
            )
        )
    )

    chart.save(output_file)
    return chart


def squad_position_composition_chart(db, output_file='data/charts/squad_position_composition.json'):
    """Generate squad position composition chart template.

    Aggregates player appearance data by (season, squad, unit, position, games, gameTypeMode).
    Each game type mode is pre-aggregated so players are counted once per mode,
    avoiding double counting when combining League and Cup records.
    
    This approach is ~78x more efficient than pre-computing all filter combinations.
    Instead of 21k rows, generates ~300 rows that Vega-Lite filters dynamically.
    """

    starter_df = db.con.execute(
        """
        SELECT
            g.season,
            pa.squad,
            pa.unit,
            pa.position,
            COALESCE(g.game_type, 'Unknown') AS game_type,
            pa.player,
            pa.game_id
        FROM player_appearances pa
        JOIN games g ON pa.game_id = g.game_id
        WHERE pa.is_starter = TRUE
          AND pa.unit IN ('Forwards', 'Backs')
          AND pa.position IS NOT NULL
        """
    ).df()

    if starter_df.empty:
        print("No starter position data found for squad position composition chart.")
        return None

    position_order = [
        'Prop', 'Hooker', 'Second Row', 'Flanker', 'Number 8',
        'Scrum Half', 'Fly Half', 'Centre', 'Wing', 'Full Back'
    ]
    position_order_map = {name: idx + 1 for idx, name in enumerate(position_order)}

    all_seasons_label = 'All'

    game_type_mode_filters = {
        'All games': lambda frame: pd.Series(True, index=frame.index),
        'League + Cup': lambda frame: frame['game_type'].isin(['League', 'Cup']),
        'League only': lambda frame: frame['game_type'] == 'League',
    }

    def _aggregate_players(frame, group_cols):
        grouped = (
            frame.groupby(group_cols, as_index=False)
            .agg(players=('player', 'nunique'))
        )

        single_player = (
            frame.groupby(group_cols + ['player'], as_index=False)
            .size()
            .drop(columns=['size'])
        )
        single_player = (
            single_player.groupby(group_cols, as_index=False)
            .agg(singlePlayer=('player', lambda names: names.iloc[0] if len(names) == 1 else None))
        )

        return grouped.merge(single_player, on=group_cols, how='left')

    rows = []

    for game_type_mode, mode_filter in game_type_mode_filters.items():
        mode_df = starter_df[mode_filter(starter_df)].copy()
        if mode_df.empty:
            continue

        # Appearance-position mode: count appearances per player, then bucket players by that games count.
        appearance_player_season = (
            mode_df
            .groupby(['season', 'squad', 'unit', 'position', 'player'], as_index=False)
            .agg(games=('game_id', 'nunique'))
        )
        grouped_appearance = (
            _aggregate_players(
                appearance_player_season,
                ['season', 'squad', 'unit', 'position', 'games'],
            )
        )
        grouped_appearance['gameTypeMode'] = game_type_mode
        grouped_appearance['countMode'] = 'appearance_position'
        grouped_appearance['countModeLabel'] = 'Appearance position'
        rows.append(grouped_appearance)

        appearance_player_all = (
            mode_df
            .groupby(['squad', 'unit', 'position', 'player'], as_index=False)
            .agg(games=('game_id', 'nunique'))
        )
        grouped_appearance_all = (
            _aggregate_players(
                appearance_player_all,
                ['squad', 'unit', 'position', 'games'],
            )
        )
        grouped_appearance_all['season'] = all_seasons_label
        grouped_appearance_all['gameTypeMode'] = game_type_mode
        grouped_appearance_all['countMode'] = 'appearance_position'
        grouped_appearance_all['countModeLabel'] = 'Appearance position'
        rows.append(grouped_appearance_all)

        # Primary-position mode: pick one primary position per player per season/squad for this mode.
        ranked = appearance_player_season.copy()
        ranked['position_order'] = ranked['position'].map(position_order_map).fillna(999).astype(int)
        ranked = ranked.sort_values(
            by=['season', 'squad', 'player', 'games', 'position_order'],
            ascending=[True, True, True, False, True],
        )
        primary_positions = ranked.drop_duplicates(['season', 'squad', 'player'], keep='first')[
            ['season', 'squad', 'player', 'position', 'unit', 'games']
        ]
        grouped_primary = (
            _aggregate_players(
                primary_positions,
                ['season', 'squad', 'unit', 'position', 'games'],
            )
        )
        grouped_primary['gameTypeMode'] = game_type_mode
        grouped_primary['countMode'] = 'primary_position'
        grouped_primary['countModeLabel'] = 'Player primary position'
        rows.append(grouped_primary)

        ranked_all = appearance_player_all.copy()
        ranked_all['position_order'] = ranked_all['position'].map(position_order_map).fillna(999).astype(int)
        ranked_all = ranked_all.sort_values(
            by=['squad', 'player', 'games', 'position_order'],
            ascending=[True, True, False, True],
        )
        primary_positions_all = ranked_all.drop_duplicates(['squad', 'player'], keep='first')[
            ['squad', 'player', 'position', 'unit', 'games']
        ]
        grouped_primary_all = (
            _aggregate_players(
                primary_positions_all,
                ['squad', 'unit', 'position', 'games'],
            )
        )
        grouped_primary_all['season'] = all_seasons_label
        grouped_primary_all['gameTypeMode'] = game_type_mode
        grouped_primary_all['countMode'] = 'primary_position'
        grouped_primary_all['countModeLabel'] = 'Player primary position'
        rows.append(grouped_primary_all)

    if not rows:
        print("No grouped rows generated for squad position composition chart.")
        return None

    df = pd.concat(rows, ignore_index=True)
    df['position_order'] = df['position'].map(position_order_map).fillna(999).astype(int)
    squad_color_scale = alt.Scale(domain=['1st', '2nd'], range=['#202946', '#7d96e8'])

    base_chart = alt.Chart(df).encode(
        y=alt.Y(
            'position:N',
            sort=alt.EncodingSortField(field='position_order', op='min', order='ascending'),
            title=None,
        ),
        yOffset=alt.YOffset(
            'squad:N',
            sort=['1st', '2nd'],
            scale=alt.Scale(paddingInner=0.05, paddingOuter=0.01),
        ),
        color=alt.Color('squad:N', scale=squad_color_scale, legend=alt.Legend(title="Squad", orient='bottom-right', labelExpr="datum.value + ' XV'")),
    )

    bars = (
        base_chart
        .mark_bar()
        .encode(
            x=alt.X('players:Q', stack='zero', title='Players', axis=alt.Axis(tickMinStep=1, grid=False)),
            detail=alt.Detail('games:Q'),
            opacity=alt.Opacity(
                'games:Q',
                scale=alt.Scale(domain=[1, 10], range=[0.5, 1]),
                legend=alt.Legend(title='Games', orient='top', titleOrient='top', values=[1, 5, 10]),
            ),
            order=alt.Order('games:Q', sort='descending'),
            tooltip=[
                alt.Tooltip('season:N', title='Season'),
                alt.Tooltip('squad:N', title='Squad'),
                alt.Tooltip('unit:N', title='Unit'),
                alt.Tooltip('position:N', title='Position'),
                alt.Tooltip('players:Q', title='Players'),
                alt.Tooltip('games:Q', title='Appearances per player'),
                alt.Tooltip('singlePlayer:N', title='Player'),
            ],
        )
    )

    total_labels = (
        base_chart
        .transform_aggregate(
            total_players='sum(players)',
            groupby=[
                'season',
                'countMode',
                'countModeLabel',
                'squad',
                'unit',
                'position',
                'position_order',
            ],
        )
        .mark_text(align='left', baseline='middle', dx=4, fontSize=11, fontWeight='bold')
        .encode(
            x=alt.X('total_players:Q', axis=alt.Axis(tickMinStep=1, grid=False)),
            text=alt.Text('total_players:Q', format='.0f'),
            tooltip=[
                alt.Tooltip('season:N', title='Season'),
                alt.Tooltip('countModeLabel:N', title='Position Count Mode'),
                alt.Tooltip('squad:N', title='Squad'),
                alt.Tooltip('unit:N', title='Unit'),
                alt.Tooltip('position:N', title='Position'),
                alt.Tooltip('total_players:Q', title='Total Players'),
                alt.Tooltip('singlePlayer:N', title='Player'),
            ],
        )
    )

    chart = (
        alt.layer(bars, total_labels)
        .properties(width=250, height=alt.Step(16))
        .facet(column=alt.Column("unit:N", title=None, sort=['Forwards', 'Backs']), spacing=20) 
        .resolve_scale(x='shared', y='independent')
        .properties(
            title=alt.Title(
                text='Squad Composition by Position',
                subtitle=['Bar length = players used. Stack segments group players by appearances in each position bucket.'],
            )
        )
    )

    chart.save(output_file)
    return chart


def squad_overlap_chart(db, output_file='data/charts/squad_overlap.json'):
    """Generate a diverging stacked bar chart showing player squad overlap by season.
    
    Categorizes players by their squad appearances in each season:
    - Left: "2nd XV"
    - Neutral: "Both"
    - Right: "1st XV"
    
    The chart diverges from a center zero line with the neutral category centered on zero.
    """

    # Get unique players per season/unit and their squads with appearance counts.
    # Emit both unit-specific rows (Forwards/Backs) and overall Total rows.
    df = db.con.execute(
        """
        SELECT
            season,
            player,
            squad,
            unit,
            COUNT(*) AS appearances
        FROM player_appearances
        WHERE season IS NOT NULL
          AND player IS NOT NULL
          AND unit IN ('Forwards', 'Backs')
          AND season != '2016/17' -- Exclude first season with incomplete data
        GROUP BY season, player, squad, unit

        UNION ALL

        SELECT
            season,
            player,
            squad,
            'Total' AS unit,
            COUNT(*) AS appearances
        FROM player_appearances
        WHERE season IS NOT NULL
          AND player IS NOT NULL
          AND season != '2016/17' -- Exclude first season with incomplete data
        GROUP BY season, player, squad
        """
    ).df()

    if df.empty:
        print("No player appearance data found for squad overlap chart.")
        return None

    # For each player-season-unit combo, determine overlap category
    overlap_data = []
    for (season, unit, player), group_df in df.groupby(['season', 'unit', 'player']):
        squads = group_df['squad'].unique()
        
        if len(squads) == 1:
            # Player only appeared in one squad
            squad = squads[0]
            category = f"{squad} XV"
        else:
            # Any appearances in both squads count as overlap
            category = "Both"
        
        overlap_data.append({
            'season': season,
            'unit': unit,
            'player': player,
            'category': category
        })
    
    overlap_df = pd.DataFrame(overlap_data)
    
    # Count players per category per season/unit
    summary_df = (
        overlap_df
        .groupby(['season', 'unit', 'category'], as_index=False)
        .size()
        .rename(columns={'size': 'players'})
    )
    
    # Define category order and mapping
    category_map = {
        "1st XV": 1,
        "Both": 0,
        "2nd XV": -1,
    }
    
    category_colors = {
        "1st XV": "#202946",
        "Both": "#000000",
        "2nd XV": "#7d96e8",
    }
    
    summary_df['type_code'] = summary_df['category'].map(category_map)
    summary_df['category_group'] = summary_df['category'].map(
        lambda value: 'Both squads' if str(value).startswith('Both') else 'One squad'
    )
    
    # Assign render priority: "One squad" segments render underneath (0), "Both squads" segments on top (1)
    summary_df['render_priority'] = summary_df['category_group'].map(
        {'One squad': 0, 'Both squads': 1}
    )
    
    # Compute percentages and diverging positions per season/unit
    def compute_diverging_positions(group):
        # Sort by type_code to ensure correct order
        group = group.set_index('type_code').sort_index()
        
        # Compute percentage within season
        perc = group['players'] / group['players'].sum()
        group['percentage'] = perc
        
        # Center the neutral category (type_code 0) around zero
        # Offset = sum of left side (-2, -1) + half of neutral (0)
        offset = perc.get(-2, 0) + perc.get(-1, 0) + perc.get(0, 0) / 2
        
        # Compute cumulative sum and apply offset to center on zero
        group['percentage_end'] = perc.cumsum() - offset
        group['percentage_start'] = group['percentage_end'] - perc
        
        return group
    
    # Group by season+unit and compute positions
    summary_df = (
        summary_df.set_index(['season', 'unit'])
        .groupby(level=['season', 'unit'], group_keys=True)
        .apply(compute_diverging_positions)
        .reset_index()
    )

    summary_df['label_position'] = (summary_df['percentage_start'] + summary_df['percentage_end']) / 2
    summary_df['label_color'] = summary_df['category'].map(
        {
            "1st XV": "white",
            "Both": "white",
            "2nd XV": "#111827",
        }
    )
    
    # Sort for consistent rendering
    unit_order = {'Total': 0, 'Forwards': 1, 'Backs': 2}
    summary_df['unit_order'] = summary_df['unit'].map(unit_order).fillna(99)
    summary_df = summary_df.sort_values(['season', 'unit_order', 'type_code'])
    
    # Shared encodings for all three bar layers
    _bar_radius = 5
    _shared_encode = dict(
        x=alt.X(
            'percentage_start:Q',
            title='Percentage',
            axis=alt.Axis(format='%', grid=False, labelExpr="format(abs(datum.value), '.0%')"),
            scale=alt.Scale(nice=False)
        ),
        x2=alt.X2('percentage_end:Q'),
        y=alt.Y(
            'season:O',
            sort=alt.SortOrder('descending'),
            title='Season'
        ),
        color=alt.Color(
            'category:N',
            scale=alt.Scale(
                domain=list(category_colors.keys()),
                range=list(category_colors.values())
            ),
            legend=alt.Legend(title="Squad", orient='top', values=list(["2nd XV", "Both", "1st XV"]))
        ),
        order=alt.Order('render_priority:Q', sort='ascending'),
        tooltip=[
            alt.Tooltip('season:O', title='Season'),
            alt.Tooltip('unit:N', title='Unit'),
            alt.Tooltip('category:N', title='Pattern'),
            alt.Tooltip('category_group:N', title='Appearance'),
            alt.Tooltip('players:Q', title='Players'),
            alt.Tooltip('percentage:Q', title='Percentage', format='.1%')
        ]
    )

    # Create three filtered bar layers so corner radius can be applied
    # only to the outer edges of the leftmost (2nd XV) and rightmost (1st XV) segments.
    bars_left = (
        alt.Chart(summary_df)
        .transform_filter("datum.category === '2nd XV'")
        .mark_bar(
            cornerRadiusTopLeft=_bar_radius,
            cornerRadiusBottomLeft=_bar_radius,
            cornerRadiusTopRight=0,
            cornerRadiusBottomRight=0,
        )
        .encode(**_shared_encode)
    )

    bars_center = (
        alt.Chart(summary_df)
        .transform_filter("datum.category === 'Both'")
        .mark_bar(
            cornerRadiusTopLeft=0,
            cornerRadiusBottomLeft=0,
            cornerRadiusTopRight=0,
            cornerRadiusBottomRight=0,
        )
        .encode(**_shared_encode)
    )

    bars_right = (
        alt.Chart(summary_df)
        .transform_filter("datum.category === '1st XV'")
        .mark_bar(
            cornerRadiusTopLeft=0,
            cornerRadiusBottomLeft=0,
            cornerRadiusTopRight=_bar_radius,
            cornerRadiusBottomRight=_bar_radius,
        )
        .encode(**_shared_encode)
    )

    bars = alt.layer(bars_left, bars_center, bars_right)

    # Zero line
    zero_line = alt.Chart(pd.DataFrame({'x': [0]})).mark_rule(
        color='#000000',
        strokeDash=[2, 2],
        opacity=0.3,
        size=1
    ).encode(x='x:Q')
    
    # Data labels on bars
    labels = alt.Chart(summary_df).transform_filter(
        'datum.percentage >= 0.035'
    ).mark_text(
        align='center',
        baseline='middle',
        fontSize=14,
        fontWeight='bold'
    ).encode(
        x=alt.X('label_position:Q'),
        y=alt.Y(
            'season:O',
            sort=alt.SortOrder('descending'),
            title='Season'
        ),
        text=alt.Text('players:Q', format='.0f'),
        color=alt.Color('label_color:N', scale=None, legend=None)
    )

    # Combine layers
    plot_area = alt.layer(zero_line, bars, labels).properties(
        width=300,
        height=alt.Step(30),
        title=alt.Title(
            text='Squad Overlap',
            subtitle=[
                'How much players overlap between the 1st and 2nd XV each season.',
                'Bigger bars at either end indicate lots of players only appearing for one squad.',
                'Bigger bars in the middle indicate more players appearing for both squads.',
            ]
        )
    ).resolve_scale(x='shared')

    plot_area.save(output_file)
    
    return plot_area


# ===== MIGRATED FROM update.py ===== (Helper functions and chart generation)
other_names = {
    "A Moffatt": "Ali Moffatt",
    "B Beanland": "Bertie Beanland",
    "S Cooke": "Steve Cooke",
    "R Andrews": "Ruari Andrews",
    "R Perry": "Ross Perry",
    "J Stokes": "James Stokes",
    "C Champain": "Callum Champain",
    "M Dewing": "Max Dewing",
    "A Schofield": "Ali Schofield",
    "J Gibbs": "Johnny Gibbs",
    "M Taylor": "Mark Taylor",
    "M Evans": "Max Evans",
    "J Carr": "Josh Carr",
    "Z Roberts": "Zach Roberts",
    "W Blackledge": "Will Blackledge",
    "T Sandys": "Tom Sandys",
    "B Swadling": "Ben Swadling",
    "O Waite": "Oscar Waite",
    "S Anderson": "Scott Anderson",
    "M Ansboro": "Martyn Ansboro",
    "M Tomkinson": "Matt Tomkinson",
    "B Meyerratken": "Ben Meyerratken",
    "L Cammish": "Leo Cammish",
    "C Lear": "Charlie Lear",
}

def clean_name(name):

    name_dict = {
        "Sam Lindsay": "S Lindsay 2",
        "Sam Lindsay-McCall": "S Lindsay-McCall",
        "James Mitchell": "T Mitchell",
    }

    if name in name_dict:
        return name_dict[name]

    initial = name.split(" ")[0][0]
    surname = " ".join(name.split(" ")[1:])
    surname = surname.replace("’", "'")
    name_clean = f"{initial} {surname}"
    # trim and title case
    return name_clean.strip().title()


def _table_exists(con, table_name: str) -> bool:
    query = """
    SELECT COUNT(*)
    FROM information_schema.tables
    WHERE table_name = ?
    """
    return con.execute(query, [table_name]).fetchone()[0] > 0


def _using_canonical_backend(db) -> bool:
    con = db.con
    return _table_exists(con, "season_scorers") and _table_exists(con, "players")


def team_sheets_chart(db, output_file='data/charts/team_sheets.json'):
    if _using_canonical_backend(db):
        df = db.con.execute(
            """
            SELECT DISTINCT
                P.player,
                P.number AS shirt_number,
                P.position,
                P.game_id,
                G.date,
                G.opposition,
                G.season,
                G.game_type,
                G.squad,
                G.home_away,
                strftime(G.date, '%Y %m %d') || ' ' || G.squad || ' ' || G.opposition || ' (' || G.home_away || ')' AS game_label,
                CONCAT_WS(' ', G.opposition, CONCAT('(', G.home_away, ')')) AS game_label_short,
                CONCAT_WS(' ', P.position, CONCAT('(', P.number, ')')) AS position_label,
                CONCAT_WS(
                    ' ',
                    SPLIT_PART(P.player, ' ', 1),
                    ARRAY_TO_STRING(
                        [SUBSTR(x, 1, 1) FOR x IN SPLIT(SPLIT_PART(P.player, ' ', 2), '-')],
                        ''
                    )
                ) AS player_label
            FROM player_appearances P
            LEFT JOIN games G USING (game_id)
            ORDER BY G.date DESC, P.number ASC
            """
        ).df()
    else:
        df = db.con.execute(
            """
            SELECT DISTINCT
                P.*,
                G.game_id,
                G.date,
                G.opposition,
                G.season,
                G.game_type,
                G.squad,
                G.home_away,
                strftime(G.date, '%Y %m %d') || ' ' || G.squad || ' ' || G.opposition || ' (' || G.home_away || ')' AS game_label,
                CONCAT_WS(' ', G.opposition, CONCAT('(', G.home_away, ')')) AS game_label_short,
                CONCAT_WS(' ', P.position, CONCAT('(', P.shirt_number, ')')) AS position_label,
                CONCAT_WS(
                    ' ',
                    SPLIT_PART(P.player, ' ', 1), -- FIRST NAME
                    ARRAY_TO_STRING(
                        [SUBSTR(x, 1, 1) FOR x IN SPLIT(SPLIT_PART(P.player, ' ', 2), '-')],
                        ''
                    )
                ) AS player_label
            FROM player_appearances P
            LEFT JOIN games G USING (game_id)
            ORDER BY G.date DESC, P.shirt_number ASC
            """
        ).df()

    player_position_agg = df.groupby(['player', 'position']).size().reset_index(name='count')
    player_primary_position = player_position_agg.loc[player_position_agg.groupby('player')['count'].idxmax()][['player', 'position']]

    # Merge primary position back into main df
    df = df.merge(player_primary_position, on=['player'], how='left', suffixes=('', '_primary'))

    # Selection for player highlighting
    player_highlight = alt.selection_point(
        fields=['player'], 
        on="mouseover",
        clear='mouseout',
        empty='all'
    )
    click_player_highlight = alt.selection_point(
        fields=['player'], 
        on="click",
        clear='dblclick',
        empty='all'
    )

    # Format date as string (e.g., '2024-08-23' -> '23 Aug 2024')
    df['date_str'] = df['date'].dt.strftime('%d %b %Y')

    # Use .encode() with explicit types and field names, avoid ambiguous axis titles
    chart = alt.Chart(df).mark_rect().encode(
        x=alt.X(
            'shirt_number:O',  # Use ordinal for shirt numbers
            title='Shirt Number',
            axis=alt.Axis(labelAngle=0, orient='top', ticks=False)
        ),
        y=alt.Y(
            'game_label:N',
            sort=alt.EncodingSortField(field='date', order='descending'),
            axis=alt.Axis(labelExpr="slice(datum.value,15)", ticks=False, labelAngle=0, labelPadding=10, labelFontSize=11),
            title=None
        ),
        detail='game_id:N',
        color=alt.Color('player:N', scale=alt.Scale(scheme='category20c', domain=player_primary_position.sort_values('position', ascending=True)["player"].unique()), legend=None),
        opacity=alt.condition(click_player_highlight, alt.value(1.0), alt.value(0)),
        stroke=alt.condition(click_player_highlight, alt.value('black'), alt.value(None)),
        tooltip=[
            alt.Tooltip('player:N', title='Player'),
            alt.Tooltip('position_label:N', title='Position'),
            alt.Tooltip('game_type:N', title='Competition'),
            alt.Tooltip('date_str:N', title='Date'),
            alt.Tooltip('game_label_short:N', title='Opposition'),
        ]
    ).add_params(
        player_highlight, click_player_highlight
    )

    # Player name text
    text = alt.Chart(df).mark_text(
        fontSize=12,
        baseline='middle',
        align='center',
        font='PT Sans Narrow'
    ).encode(
        x=alt.X('shirt_number:O', title=None),
        y=alt.Y('game_label:N', sort=alt.EncodingSortField(field='date', order='descending')),
        text=alt.Text('player_label:N'),
        color=alt.value('black'),
        opacity=alt.condition(click_player_highlight, alt.value(1.0), alt.value(0.5)),
        strokeWidth=alt.value(0.5),
        detail='game_id:N'
    )

    team_sheets = (chart + text).properties(
        width=alt.Step(45),
        height=alt.Step(20),
    ).facet(
        row=alt.Row('season:N', title=None, sort=alt.EncodingSortField(field='season', order='descending')),
        column=alt.Column('squad:N', title=None, header=alt.Header(title=None, labelFontSize=36, labelExpr="datum.value + ' XV'", labelAnchor="start")),
        spacing=10
    ).resolve_scale(y='independent', x='independent').configure_view(stroke=None)

    team_sheets.save(output_file)

    return team_sheets


def opposition_profile_team_sheets_chart(db, output_file='data/charts/opposition_profile_team_sheets.json'):
    """Team sheets chart for Opposition Profile page: merged 1st/2nd XV, faceted by season only."""
    if _using_canonical_backend(db):
        df = db.con.execute(
            """
            SELECT DISTINCT
                P.player,
                P.number AS shirt_number,
                P.position,
                P.game_id,
                G.date,
                G.opposition,
                G.season,
                G.game_type,
                G.squad,
                G.home_away,
                strftime(G.date, '%Y %m %d') || ' ' || G.squad || ' ' || G.opposition || ' (' || G.home_away || ')' AS game_label,
                CONCAT_WS(' ', G.opposition, CONCAT('(', G.home_away, ')')) AS game_label_short,
                CONCAT_WS(' ', P.position, CONCAT('(', P.number, ')')) AS position_label,
                CONCAT_WS(
                    ' ',
                    SPLIT_PART(P.player, ' ', 1),
                    ARRAY_TO_STRING(
                        [SUBSTR(x, 1, 1) FOR x IN SPLIT(SPLIT_PART(P.player, ' ', 2), '-')],
                        ''
                    )
                ) AS player_label
            FROM player_appearances P
            LEFT JOIN games G USING (game_id)
            ORDER BY G.date DESC, P.number ASC
            """
        ).df()
    else:
        df = db.con.execute(
            """
            SELECT DISTINCT
                P.*,
                G.game_id,
                G.date,
                G.opposition,
                G.season,
                G.game_type,
                G.squad,
                G.home_away,
                strftime(G.date, '%Y %m %d') || ' ' || G.squad || ' ' || G.opposition || ' (' || G.home_away || ')' AS game_label,
                CONCAT_WS(' ', G.opposition, CONCAT('(', G.home_away, ')')) AS game_label_short,
                CONCAT_WS(' ', P.position, CONCAT('(', P.shirt_number, ')')) AS position_label,
                CONCAT_WS(
                    ' ',
                    SPLIT_PART(P.player, ' ', 1),
                    ARRAY_TO_STRING(
                        [SUBSTR(x, 1, 1) FOR x IN SPLIT(SPLIT_PART(P.player, ' ', 2), '-')],
                        ''
                    )
                ) AS player_label
            FROM player_appearances P
            LEFT JOIN games G USING (game_id)
            ORDER BY G.date DESC, P.shirt_number ASC
            """
        ).df()

    player_position_agg = df.groupby(['player', 'position']).size().reset_index(name='count')
    player_primary_position = player_position_agg.loc[player_position_agg.groupby('player')['count'].idxmax()][['player', 'position']]

    # Merge primary position back into main df
    df = df.merge(player_primary_position, on=['player'], how='left', suffixes=('', '_primary'))

    # Selection for player highlighting
    player_highlight = alt.selection_point(
        fields=['player'], 
        on="mouseover",
        clear='mouseout',
        empty='all'
    )
    click_player_highlight = alt.selection_point(
        fields=['player'], 
        on="click",
        clear='dblclick',
        empty='all'
    )

    # Format date as string (e.g., '2024-08-23' -> '23 Aug 2024')
    df['date_str'] = df['date'].dt.strftime('%d %b %Y')
    
    # Create merged game label: "1st XV v Opposition (home/away)"
    df['game_label_merged'] = df.apply(
        lambda row: f"{row['squad']} XV v {row['opposition']} ({row['home_away']})",
        axis=1
    )

    # Create a unique identifier combining game_id with label for display
    df['game_id_with_label'] = df['game_id'].astype(str) + '|' + df['game_label_merged']
    
    # Use .encode() with explicit types and field names, avoid ambiguous axis titles
    chart = alt.Chart(df).mark_rect().encode(
        x=alt.X(
            'shirt_number:O',  # Use ordinal for shirt numbers
            title='Shirt Number',
            axis=alt.Axis(labelAngle=0, orient='top', ticks=False)
        ),
        y=alt.Y(
            'game_id_with_label:N',
            sort=alt.EncodingSortField(field='date', order='descending'),
            axis=alt.Axis(
                ticks=False, 
                labelAngle=0, 
                labelPadding=10, 
                labelFontSize=11,
                labelExpr="split(datum.value, '|')[1]"  # Extract label part after |
            ),
            title=None
        ),
        color=alt.Color('player:N', scale=alt.Scale(scheme='category20c', domain=player_primary_position.sort_values('position', ascending=True)["player"].unique()), legend=None),
        opacity=alt.condition(click_player_highlight, alt.value(1.0), alt.value(0)),
        stroke=alt.condition(click_player_highlight, alt.value('black'), alt.value(None)),
        tooltip=[
            alt.Tooltip('player:N', title='Player'),
            alt.Tooltip('position_label:N', title='Position'),
            alt.Tooltip('game_type:N', title='Competition'),
            alt.Tooltip('date_str:N', title='Date'),
            alt.Tooltip('game_label_short:N', title='Opposition'),
        ]
    ).add_params(
        player_highlight, click_player_highlight
    )

    # Player name text
    text = alt.Chart(df).mark_text(
        fontSize=12,
        baseline='middle',
        align='center',
        font='PT Sans Narrow'
    ).encode(
        x=alt.X('shirt_number:O', title=None),
        y=alt.Y('game_id_with_label:N', sort=alt.EncodingSortField(field='date', order='descending')),
        text=alt.Text('player_label:N'),
        color=alt.value('black'),
        opacity=alt.condition(click_player_highlight, alt.value(1.0), alt.value(0.5)),
        strokeWidth=alt.value(0.5),
        detail='game_id:N'
    )

    opposition_team_sheets = (chart + text).properties(
        width=alt.Step(45),
        height=alt.Step(20),
    ).facet(
        row=alt.Row('season:N', title=None, sort=alt.EncodingSortField(field='season', order='descending'), header=alt.Header(labelFontSize=12)),
        spacing=10
    ).resolve_scale(y='independent').resolve_axis(x='shared').configure_view(strokeWidth=0)

    opposition_team_sheets.save(output_file)

    return opposition_team_sheets


def results_chart(db, output_file='data/charts/results.json', facet_by_season=False):
    if _using_canonical_backend(db):
        df = db.con.execute(
            """
            SELECT
                game_id,
                date,
                squad,
                opposition,
                home_away,
                CONCAT_WS(' ', squad, 'XV v ', opposition, CONCAT('(', home_away, ')')) AS game_label,
                season,
                score_for AS pf,
                score_against AS pa,
                result,
                competition,
                game_type,
                CASE
                    WHEN score_for >= score_against THEN score_for
                    ELSE score_against
                END AS winner,
                CASE
                    WHEN score_for < score_against THEN score_for
                    ELSE score_against
                END AS loser,
                ABS(score_for - score_against) AS margin
            FROM games
            """
        ).df()
    else:
        df = db.con.execute(
            """
            SELECT
                game_id,
                date,
                squad,
                opposition,
                home_away,
                CONCAT_WS(' ', squad, 'XV v ', opposition, CONCAT('(', home_away, ')')) AS game_label,
                season,
                pf,
                pa,
                result,
                competition,
                game_type,
                CASE
                    WHEN pf >= pa THEN pf
                    ELSE pa
                END AS winner,
                CASE
                    WHEN pf < pa THEN pf
                    ELSE pa
                END AS loser,
                ABS(pf - pa) AS margin
            FROM games
            """
        ).df()

    squad_highlight = alt.selection_point(fields=['squad'], on='hover', clear='mouseout', empty='all')
        
    df = df.copy()
    # Exclude fixtures without a confirmed result (e.g. future games entered in Google Sheets)
    df = df[df['result'].isin(['W', 'L', 'D'])]
    df['date'] = pd.to_datetime(df['date'], errors='coerce')
    df['game_label'] = df['game_label'].fillna('Unknown').astype(str)
    df['date_label'] = df['date'].dt.strftime('%d %b %Y').fillna('Unknown')
    df['game_axis_key'] = df.apply(
        lambda row: f"{row['date_label']}||{row['game_label']}||{row['game_id']}",
        axis=1,
    )

    df = df.sort_values(['date', 'game_id'], ascending=[False, False]).reset_index(drop=True)
    df['game_sort_key'] = df.index

    base = alt.Chart(df).encode(
        detail='game_id:N',
        color=alt.Color(
            'result:N',
            scale=alt.Scale(domain=['W', 'L'], range=['#146f14', '#981515']),
            legend=alt.Legend(orient='bottom', title='Result'),
        ),
        opacity=alt.condition(squad_highlight, alt.value(1.0), alt.value(0.2)),
        tooltip=[
            alt.Tooltip('game_label:N', title='Game'),
            alt.Tooltip('date_label:N', title='Date'),
            alt.Tooltip('pf:Q', title='Points For'),
            alt.Tooltip('pa:Q', title='Points Against'),
            alt.Tooltip('margin:Q', title='Margin'),
            alt.Tooltip('result:N', title='Result'),
            alt.Tooltip('competition:N', title='Competition'),
        ]
    )

    bar = base.mark_bar().encode(
        x=alt.X('pf:Q', title='Points', axis=alt.Axis(orient='bottom', offset=5)),
        x2=alt.X2('pa:Q'),
        y=alt.Y(
            'game_axis_key:N',
            title=None,
            sort=alt.EncodingSortField(field='game_sort_key', order='ascending'),
            axis=alt.Axis(
                title=None,
                orient='left',
                labelExpr="split(datum.label, '||')[1]",
                labelLimit=260,
                labelPadding=10,
                ticks=False,
                domain=False,
            ),
        )
    )

    loser = base.mark_text(align='right', dx=-2, dy=0).encode(
        x=alt.X('loser:Q', title=None, axis=alt.Axis(orient='top', offset=5)),
        y=alt.Y('game_axis_key:N', sort=alt.EncodingSortField(field='game_sort_key', order='ascending'), axis=None),
        text='loser:N',
        color=alt.value('black'),
    )
        
    winner = base.mark_text(align='left', dx=2, dy=0).encode(
        x=alt.X('winner:Q', title=None, axis=alt.Axis(orient='top', offset=5)),
        y=alt.Y(
            'game_axis_key:N',
            sort=alt.EncodingSortField(field='game_sort_key', order='ascending'),
            axis=alt.Axis(
                title=None,
                orient='right',
                labelExpr="split(datum.label, '||')[0]",
                labelLimit=120,
                labelPadding=10,
                ticks=False,
                domain=False,
            ),
        ),
        text='winner:N',
        color=alt.value('black'),
    )

    layer = (bar + loser + winner).add_params(squad_highlight).properties(
        width=400,
        height=alt.Step(18),
    )

    if facet_by_season:
        chart = layer.facet(
            row=alt.Row(
                'season:N',
                sort='descending',
                header=alt.Header(title=None, labelOrient='left', labelFontSize=14),
            ),
        ).resolve_scale(
            y='independent'
        ).properties(
            title=alt.Title(
                'Results',
                subtitle=[
                    'Results of all games, highlighting size of winning margin and the result.',
                    'Hover to highlight games for a specific squad.'],
            )
        ).configure_view(strokeWidth=0)
    else:
        chart = layer.properties(
            title=alt.Title(
                'Results',
                subtitle=[
                    'Results of all games, highlighting size of winning margin and the result.',
                    'Hover to highlight games for a specific squad.'],
            )
        ).configure_view(strokeWidth=0)

    chart.save(output_file)

    return chart


def team_stats_results_chart(
    db,
    output_file_game='data/charts/team_stats_results_game.json',
    output_file_aggregated='data/charts/team_stats_results_season_aggregate.json',
    output_file_game_pd='data/charts/team_stats_results_game_pd.json',
    output_file_aggregated_pd='data/charts/team_stats_results_season_aggregate_pd.json',
):
    """Generate four pre-built Squad Stats results specs with full theme config.
    
    Generates:
    1. Game-level spec (team_stats_results_game.json) - all games, faceted by squad
    2. Aggregated spec (team_stats_results_season_aggregate.json) - by-season averages, faceted by squad
    3. Game-level PD spec (team_stats_results_game_pd.json) - PA-shifted x positions
    4. Aggregated PD spec (team_stats_results_season_aggregate_pd.json) - PA-shifted x positions
    
    Both specs include all data and full theme config. JavaScript selects the appropriate
    spec based on season selection and filters data accordingly.
    """
    
    if _using_canonical_backend(db):
        df = db.con.execute(
            """
            SELECT
                game_id,
                date,
                squad,
                opposition,
                home_away,
                season,
                score_for AS pf,
                score_against AS pa,
                result,
                competition,
                game_type
            FROM games
                        WHERE result IN ('W', 'L', 'D')
                            AND date <= CURRENT_DATE
            ORDER BY date DESC
            """
        ).df()
    else:
        df = db.con.execute(
            """
            SELECT
                game_id,
                date,
                squad,
                opposition,
                home_away,
                season,
                pf,
                pa,
                result,
                competition,
                game_type
            FROM games
                        WHERE result IN ('W', 'L', 'D')
                            AND date <= CURRENT_DATE
            ORDER BY date DESC
            """
        ).df()

    if df.empty:
        print("Skipping team_stats_results_chart: no results data available.")
        return None

    df = df.copy()
    df['date'] = pd.to_datetime(df['date'], errors='coerce')
    df['date_label'] = df['date'].dt.strftime('%d %b %Y').fillna('Unknown')
    home_away_map = {
        'HOME': 'H',
        'AWAY': 'A',
        'H': 'H',
        'A': 'A',
    }
    df['home_away_label'] = (
        df['home_away']
        .fillna('')
        .astype(str)
        .str.strip()
        .str.upper()
        .map(home_away_map)
        .fillna('')
    )
    df['game_label'] = df.apply(
        lambda row: f"{row['opposition']} ({row['home_away_label']})" if row['home_away_label'] else str(row['opposition']),
        axis=1,
    )
    df['winner'] = df[['pf', 'pa']].max(axis=1)
    df['loser'] = df[['pf', 'pa']].min(axis=1)
    df['margin'] = (df['pf'] - df['pa']).abs()

    # Game-level chart: one row per game, faceted by squad.
    game_df = df.sort_values(['squad', 'date', 'game_id'], ascending=[True, False, False]).reset_index(drop=True)
    game_df['game_sort_key'] = game_df.groupby('squad').cumcount()
    game_df['game_axis_key'] = game_df.apply(
        lambda row: f"{row['date_label']}||{row['game_label']}||{row['game_id']}",
        axis=1,
    )

    def _build_game_chart(use_pd: bool = False):
        chart_df = game_df.copy()
        if use_pd:
            chart_df['x_start'] = chart_df['pf'] - chart_df['pa']
            chart_df['x_end'] = 0.0
            chart_df['x_loser'] = chart_df['loser'] - chart_df['pa']
            chart_df['x_winner'] = chart_df['winner'] - chart_df['pa']
            x_title = 'PD'
            chart_title = 'Results (PD)'
            chart_subtitle = ['All games by season, split by squad', 'PA-shifted view (PD from zero)']
        else:
            chart_df['x_start'] = chart_df['pf']
            chart_df['x_end'] = chart_df['pa']
            chart_df['x_loser'] = chart_df['loser']
            chart_df['x_winner'] = chart_df['winner']
            x_title = 'Points'
            chart_title = 'Results'
            chart_subtitle = ['All games by season, split by squad']

        game_base = alt.Chart(chart_df).encode(
            detail='game_id:N',
            color=alt.Color(
                'result:N',
                scale=alt.Scale(domain=['W', 'L', 'D'], range=['#146f14', '#981515', '#6b7280']),
                legend=alt.Legend(orient='bottom', title='Result'),
            ),
            tooltip=[
                alt.Tooltip('squad:N', title='Squad'),
                alt.Tooltip('game_label:N', title='Game'),
                alt.Tooltip('date_label:N', title='Date'),
                alt.Tooltip('pf:Q', title='Points For'),
                alt.Tooltip('pa:Q', title='Points Against'),
                alt.Tooltip('margin:Q', title='Margin'),
                alt.Tooltip('result:N', title='Result'),
                alt.Tooltip('competition:N', title='Competition'),
            ],
        )

        game_bar = game_base.mark_bar().encode(
            x=alt.X('x_start:Q', title=x_title, axis=alt.Axis(orient='bottom', offset=5, grid=False)),
            x2=alt.X2('x_end:Q'),
            y=alt.Y(
                'game_axis_key:N',
                title=None,
                sort=alt.EncodingSortField(field='game_sort_key', op='min', order='ascending'),
                axis=alt.Axis(
                    orient='left',
                    offset=8,
                    labelExpr="split(datum.label, '||')[1]",
                    labelLimit=260,
                    labelPadding=12,
                    ticks=False,
                    domain=False,
                ),
            ),
        )

        game_loser = game_base.mark_text(align='right', dx=-2, dy=0).encode(
            x=alt.X('x_loser:Q', title=x_title, axis=alt.Axis(orient='top', offset=5)),
            y=alt.Y('game_axis_key:N', sort=alt.EncodingSortField(field='game_sort_key', op='min', order='ascending'), axis=None),
            text=alt.Text('loser:Q', format='.0f'),
            color=alt.value('black'),
        )

        game_winner = game_base.mark_text(align='left', dx=2, dy=0).encode(
            x=alt.X('x_winner:Q', title=None, axis=alt.Axis(orient='top', offset=5)),
            y=alt.Y(
                'game_axis_key:N',
                sort=alt.EncodingSortField(field='game_sort_key', op='min', order='ascending'),
                axis=alt.Axis(
                    orient='right',
                    offset=8,
                    labelExpr="split(datum.label, '||')[0]",
                    labelLimit=120,
                    labelPadding=12,
                    ticks=False,
                    domain=False,
                    title=None,
                ),
            ),
            text=alt.Text('winner:Q', format='.0f'),
            color=alt.value('black'),
        )

        return (game_bar + game_loser + game_winner).facet(
            row=alt.Facet(
                'squad:N',
                sort=['1st', '2nd'],
                title=None,
                header=alt.Header(labelExpr="datum.value + ' XV'", labelOrient='left'),
            ),
        ).resolve_scale(
            y='independent'
        ).properties(
            title=alt.Title(chart_title, subtitle=chart_subtitle),
        ).configure_view(
            strokeWidth=0
        )

    game_chart = _build_game_chart(use_pd=False)
    game_chart_pd = _build_game_chart(use_pd=True)

    # Pre-aggregate each UI game-type scope so League + Cup averages combine both types.
    aggregate_frames = []
    for game_type_mode, allowed_game_types in (
        ('All', None),
        ('League + Cup', {'League', 'Cup'}),
        ('League only', {'League'}),
    ):
        mode_df = df if allowed_game_types is None else df[df['game_type'].isin(allowed_game_types)]
        if mode_df.empty:
            continue
        mode_agg_df = (
            mode_df.groupby(['season', 'squad'], as_index=False)
            .agg(
                avg_pf=('pf', 'mean'),
                avg_pa=('pa', 'mean'),
                wins=('result', lambda s: (s == 'W').sum()),
                losses=('result', lambda s: (s == 'L').sum()),
                draws=('result', lambda s: (s == 'D').sum()),
                total_games=('result', 'size'),
            )
        )
        mode_agg_df['gameTypeMode'] = game_type_mode
        aggregate_frames.append(mode_agg_df)

    agg_df = pd.concat(aggregate_frames, ignore_index=True)
    agg_df['margin'] = agg_df['avg_pf'] - agg_df['avg_pa']
    agg_df['avg_min'] = agg_df[['avg_pf', 'avg_pa']].min(axis=1)
    agg_df['avg_max'] = agg_df[['avg_pf', 'avg_pa']].max(axis=1)
    agg_df['dominant_result'] = agg_df.apply(
        lambda row: 'W' if row['wins'] > row['losses'] else ('L' if row['losses'] > row['wins'] else 'D'),
        axis=1,
    )
    max_abs_margin = float(agg_df['margin'].abs().max())

    agg_df['season_start'] = pd.to_numeric(agg_df['season'].astype(str).str.extract(r'^(\d{4})')[0], errors='coerce').fillna(0)
    squad_order = {'1st': 0, '2nd': 1}
    agg_df['squad_order'] = agg_df['squad'].map(squad_order).fillna(99)
    agg_df = agg_df.sort_values(['gameTypeMode', 'squad_order', 'season_start', 'season'], ascending=[True, True, False, False]).reset_index(drop=True)
    agg_df['sort_key'] = agg_df.groupby(['squad', 'gameTypeMode']).cumcount()
    agg_x_max = float(agg_df['avg_max'].max())

    # Add league level context for subtle background shading in seasonal aggregate view.
    try:
        league_level_df = db.con.execute(
            """
            SELECT season, squad, level, league
            FROM league_history
            WHERE squad IN ('1st', '2nd')
            """
        ).df()
        league_level_df['level'] = pd.to_numeric(league_level_df['level'], errors='coerce')

        non_rfu_seasons = {'2012/13', '2013/14', '2014/15', '2015/16'}
        mask_non_rfu = (
            (league_level_df['squad'] == '2nd')
            & (league_level_df['season'].isin(non_rfu_seasons))
        )
        shield2_mask = mask_non_rfu & league_level_df['league'].astype(str).str.contains('Shield 2', case=False, na=False)
        league_level_df.loc[shield2_mask, 'level'] = 7
        league_level_df.loc[mask_non_rfu & ~shield2_mask, 'level'] = 8

        mask_no_league = (
            (league_level_df['season'] == '2016/17')
            & (league_level_df['squad'].isin(['1st', '2nd']))
        )
        league_level_df.loc[mask_no_league, 'level'] = 8

        league_level_df['league_level_label'] = league_level_df['level'].map(
            lambda v: f"Level {int(v)}" if pd.notna(v) else None
        )
        league_level_df.loc[mask_non_rfu, 'league_level_label'] = 'Non-RFU league'
        league_level_df.loc[mask_no_league, 'league_level_label'] = 'No league'

        league_level_df = league_level_df.dropna(subset=['level']).copy()
        league_level_df['level'] = league_level_df['level'].astype(int)
        league_level_df = league_level_df.drop_duplicates(subset=['season', 'squad'], keep='first')
    except Exception:
        league_level_df = pd.DataFrame(columns=['season', 'squad', 'level', 'league_level_label'])

    if not league_level_df.empty:
        agg_df = agg_df.merge(league_level_df, on=['season', 'squad'], how='left')
    else:
        agg_df['level'] = pd.NA
        agg_df['league_level_label'] = pd.NA

    if 'league_level_label' not in agg_df.columns:
        agg_df['league_level_label'] = pd.NA
    agg_df.loc[
        agg_df['league_level_label'].isna() & agg_df['level'].notna(),
        'league_level_label',
    ] = agg_df.loc[
        agg_df['league_level_label'].isna() & agg_df['level'].notna(),
        'level',
    ].map(lambda v: f"Level {int(v)}")

    agg_color_scale = alt.Scale(
        domain=[-max_abs_margin, 0, max_abs_margin],
        range=['#981515', 'lightgray', '#146f14'],
    )

    agg_tooltip = [
        alt.Tooltip('squad:N', title='Squad'),
        alt.Tooltip('season:N', title='Season'),
        alt.Tooltip('avg_pf:Q', title='Avg Points For', format='.1f'),
        alt.Tooltip('avg_pa:Q', title='Avg Points Against', format='.1f'),
        alt.Tooltip('margin:Q', title='Avg Margin', format='+.1f'),
        alt.Tooltip('wins:Q', title='Wins'),
        alt.Tooltip('losses:Q', title='Losses'),
        alt.Tooltip('draws:Q', title='Draws'),
        alt.Tooltip('total_games:Q', title='Games'),
    ]

    def _build_level_blocks(squad_df: pd.DataFrame, squad_label: str) -> pd.DataFrame:
        """Build contiguous same-level season blocks for full-width background rects."""
        if squad_df.empty:
            return pd.DataFrame(columns=['squad', 'season_start', 'season_end', 'level'])

        level_rows = (
            squad_df[['season', 'sort_key', 'level', 'league_level_label']]
            .drop_duplicates()
            .dropna(subset=['level'])
            .copy()
            .sort_values('sort_key')
        )
        if level_rows.empty:
            return pd.DataFrame(columns=['squad', 'season_start', 'season_end', 'level'])

        season_lookup = squad_df.drop_duplicates('sort_key').set_index('sort_key')['season'].to_dict()

        blocks = []
        current_start = None
        current_end = None
        current_level = None
        current_level_label = None
        current_start_sort_key = None
        current_end_sort_key = None
        prev_sort_key = None

        for row in level_rows.itertuples(index=False):
            season = row.season
            sort_key = int(row.sort_key)
            level = int(row.level)
            level_label = row.league_level_label if pd.notna(row.league_level_label) else f"Level {level}"
            is_new_block = (
                current_level is None
                or level != current_level
                or level_label != current_level_label
                or prev_sort_key is None
                or sort_key != prev_sort_key + 1
            )

            if is_new_block:
                if current_level is not None:
                    label_sort_key = (current_start_sort_key + current_end_sort_key) // 2
                    blocks.append(
                        {
                            'squad': squad_label,
                            'season_start': current_start,
                            'season_end': current_end,
                            'sort_key_start': current_start_sort_key,
                            'sort_key_end': current_end_sort_key,
                            'label_sort_key': label_sort_key,
                            'label_season': season_lookup.get(label_sort_key, current_start),
                            'level': current_level,
                            'league_level_label': current_level_label,
                        }
                    )
                current_start = season
                current_end = season
                current_level = level
                current_level_label = level_label
                current_start_sort_key = sort_key
                current_end_sort_key = sort_key
            else:
                current_end = season
                current_end_sort_key = sort_key

            prev_sort_key = sort_key

        if current_level is not None:
            label_sort_key = (current_start_sort_key + current_end_sort_key) // 2
            blocks.append(
                {
                    'squad': squad_label,
                    'season_start': current_start,
                    'season_end': current_end,
                    'sort_key_start': current_start_sort_key,
                    'sort_key_end': current_end_sort_key,
                    'label_sort_key': label_sort_key,
                    'label_season': season_lookup.get(label_sort_key, current_start),
                    'level': current_level,
                    'league_level_label': current_level_label,
                }
            )

        block_df = pd.DataFrame(blocks)
        if block_df.empty:
            return block_df

        block_df['x_start'] = 0.0
        block_df['x_end'] = float(agg_x_max)
        block_df['level_label'] = block_df['league_level_label']
        # Keep a common y field name across layers to avoid shared-scale sort conflicts.
        block_df['season'] = block_df['label_season']
        # season_start is the NEWEST season in the block, season_end the OLDEST
        block_df['from_season'] = block_df['season_end']   # chronologically earlier
        block_df['to_season'] = block_df['season_start']   # chronologically later
        return block_df

    def _build_agg_squad_chart(
        squad_label: str,
        *,
        show_legend: bool = False,
        axis_orient: str = 'top',
        use_pd: bool = False,
    ):
        squad_df = agg_df[agg_df['squad'] == squad_label].copy()
        if use_pd:
            squad_df['x_start'] = squad_df['avg_pf'] - squad_df['avg_pa']
            squad_df['x_end'] = 0.0
            squad_df['x_loser'] = squad_df['avg_min'] - squad_df['avg_pa']
            squad_df['x_winner'] = squad_df['avg_max'] - squad_df['avg_pa']
            x_axis_min = int(math.floor(min(float(squad_df['margin'].min()), 0.0) / 10.0) * 10)
            x_axis_max = int(math.ceil(max(float(squad_df['margin'].max()), 0.0) / 10.0) * 10)
            x_axis_title = 'Average PD'
        else:
            squad_df['x_start'] = squad_df['avg_pf']
            squad_df['x_end'] = squad_df['avg_pa']
            squad_df['x_loser'] = squad_df['avg_min']
            squad_df['x_winner'] = squad_df['avg_max']
            x_axis_min = 0
            x_axis_max = int(math.ceil(float(agg_x_max) / 10.0) * 10) if float(agg_x_max) > 0 else 10
            x_axis_title = 'Average Points'

        if x_axis_max <= x_axis_min:
            x_axis_max = x_axis_min + 10

        x_tick_values = list(range(x_axis_min, x_axis_max + 1, 10))
        season_domain = squad_df.sort_values(['season_start', 'season'], ascending=[False, False])['season'].drop_duplicates().tolist()
        level_blocks_df = _build_level_blocks(squad_df, squad_label)
        level_blocks_df = level_blocks_df.copy()
        if not level_blocks_df.empty:
            level_blocks_df['x_start'] = float(x_axis_min)
            level_blocks_df['x_end'] = float(x_axis_max)

        squad_base = alt.Chart(squad_df).encode(
            detail='season:N',
            color=alt.Color(
                'margin:Q',
                scale=agg_color_scale,
                legend=alt.Legend(orient='bottom', title='Average PD') if show_legend else None,
            ),
            tooltip=agg_tooltip,
        )

        # Build per-season level data (with block-level tooltip fields merged in)
        level_bg_df = (
            squad_df[['season', 'sort_key', 'level']]
            .dropna(subset=['level'])
            .copy()
            .merge(
                level_blocks_df[['from_season', 'to_season', 'level', 'level_label',
                                  'sort_key_start', 'sort_key_end']],
                on='level',
                how='left',
            )
        )
        # Keep only the block each season actually belongs to
        level_bg_df = level_bg_df[
            (level_bg_df['sort_key'] >= level_bg_df['sort_key_start']) &
            (level_bg_df['sort_key'] <= level_bg_df['sort_key_end'])
        ].copy()
        level_bg_df = level_bg_df[level_bg_df['level_label'] != 'No league'].copy()
        level_bg_df['x_start'] = float(x_axis_min)
        level_bg_df['x_end'] = float(x_axis_max)
        level_bg_df['bg_color'] = pd.NA 
        level_bg_df.loc[level_bg_df['level_label'] == 'Non-RFU league', 'bg_color'] = '#2d4268'
        level_bg_df.loc[
            (level_bg_df['bg_color'].isna()) & (level_bg_df['level'] >= 9),
            'bg_color',
        ] = '#7d96e8'
        level_bg_df.loc[
            (level_bg_df['bg_color'].isna()) & (level_bg_df['level'].between(5, 8)),
            'bg_color',
        ] = '#202946'
        level_bg_df['bg_opacity'] = level_bg_df['level'].map(
            {
                12: 0.05,
                11: 0.1,
                10: 0.15,
                9: 0.2,
                8: 0.05,
                7: 0.1,
                6: 0.15,
                5: 0.2,
            }
        )
        level_bg_df = level_bg_df[
            level_bg_df['bg_color'].notna() & level_bg_df['bg_opacity'].notna()
        ].copy()

        level_background = alt.Chart(level_bg_df).mark_rect().encode(
            x=alt.X(
                'x_start:Q',
                scale=alt.Scale(domain=[x_axis_min, x_axis_max]),
                axis=alt.Axis(labels=False, ticks=False, domain=False, title=None, grid=False, values=x_tick_values, tickMinStep=10),
            ),
            x2=alt.X2('x_end:Q'),
            y=alt.Y(
                'season:N',
                sort=season_domain,
                scale=alt.Scale(domain=season_domain),
                axis=None
            ),
            opacity=alt.Opacity('bg_opacity:Q', scale=None, legend=None),
            color=alt.Color('bg_color:N', scale=None, legend=None),
            tooltip=[
                alt.Tooltip('level:Q', title='League Level'),
                alt.Tooltip('from_season:N', title='From'),
                alt.Tooltip('to_season:N', title='To'),
            ],
        )

        level_labels = alt.Chart(level_blocks_df).mark_text(
            align='left',
            baseline='middle',
            dx=5,
            fontSize=11,
            font='PT Sans Narrow',
            opacity=0.5,
            color="black",
        ).encode(
            x=alt.X(
                'x_start:Q',
                scale=alt.Scale(domain=[x_axis_min, x_axis_max]),
                axis=alt.Axis(labels=False, ticks=False, domain=False, title=None, grid=False, values=x_tick_values, tickMinStep=10),
            ),
            y=alt.Y(
                'season:N',
                sort=season_domain,
                scale=alt.Scale(domain=season_domain),
                axis=None,
            ),
            text=alt.Text('level_label:N'),
        )

        squad_bar = squad_base.mark_bar(size=16).encode(
            x=alt.X(
                'x_start:Q',
                title=x_axis_title,
                scale=alt.Scale(domain=[x_axis_min, x_axis_max]),
                axis=alt.Axis(orient=axis_orient, offset=5, grid=True, values=x_tick_values, tickCount=len(x_tick_values), tickMinStep=10),
            ),
            x2=alt.X2('x_end:Q'),
            y=alt.Y(
                'season:N',
                title=squad_label + ' XV',
                sort=season_domain,
                scale=alt.Scale(domain=season_domain),
                axis=alt.Axis(
                    orient='left',
                    offset=8,
                    labelLimit=120,
                    labelPadding=12,
                    ticks=False,
                    domain=False,
                ),
            ),
        )

        squad_loser = squad_base.mark_text(align='right', dx=-2, dy=0).encode(
            x=alt.X(
                'x_loser:Q',
                title=x_axis_title,
                scale=alt.Scale(domain=[x_axis_min, x_axis_max]),
                axis=alt.Axis(labels=False, ticks=False, domain=False, title=None, grid=False, values=x_tick_values, tickMinStep=10),
            ),
            y=alt.Y(
                'season:N',
                sort=season_domain,
                scale=alt.Scale(domain=season_domain),
                axis=None,
            ),
            text=alt.Text('avg_min:Q', format='.0f'),
            color=alt.value('black'),
        )

        squad_winner = squad_base.mark_text(align='left', dx=2, dy=0).encode(
            x=alt.X(
                'x_winner:Q',
                title=None,
                scale=alt.Scale(domain=[x_axis_min, x_axis_max]),
                axis=alt.Axis(labels=False, ticks=False, domain=False, title=None, grid=False, values=x_tick_values, tickMinStep=10),
            ),
            y=alt.Y(
                'season:N',
                sort=season_domain,
                scale=alt.Scale(domain=season_domain),
                axis=alt.Axis(
                    title=None,
                    orient='right',
                    offset=8,
                    ticks=False,
                    domain=False,
                    labels=False,
                ),
            ),
            text=alt.Text('avg_max:Q', format='.0f'),
            color=alt.value('black'),
        )

        return alt.layer(level_background, level_labels, squad_bar, squad_loser, squad_winner).resolve_scale(
            x='independent', 
        ).properties(
            title=alt.TitleParams(text=f'{squad_label} XV', anchor='start', fontSize=24),
            width=400,
        )

    def _build_agg_chart(use_pd: bool = False):
        title_text = 'Results by Season (Average PD)' if use_pd else 'Results by Season (Average)'
        subtitle = ['All seasons aggregated', 'PA-shifted view (PD from zero)'] if use_pd else ['All seasons aggregated']
        return alt.vconcat(
            _build_agg_squad_chart('1st', show_legend=True, axis_orient='top', use_pd=use_pd),
            _build_agg_squad_chart('2nd', show_legend=False, axis_orient='bottom', use_pd=use_pd),
            spacing=24,
        ).resolve_scale(
            y='independent',
            x='independent',
            color='shared',
            opacity='independent',
        ).properties(
            title=alt.Title(title_text, subtitle=subtitle),
        ).configure_view(
            strokeWidth=0
        )

    agg_chart = _build_agg_chart(use_pd=False)
    agg_chart_pd = _build_agg_chart(use_pd=True)

    game_chart.save(output_file_game)
    agg_chart.save(output_file_aggregated)
    game_chart_pd.save(output_file_game_pd)
    agg_chart_pd.save(output_file_aggregated_pd)

    print("Saved Squad Stats results specs:")
    print(f"  Game-level: {output_file_game}")
    print(f"  Aggregated: {output_file_aggregated}")
    print(f"  Game-level (PD): {output_file_game_pd}")
    print(f"  Aggregated (PD): {output_file_aggregated_pd}")

    return game_chart, agg_chart, game_chart_pd, agg_chart_pd


def set_piece_success_by_season_chart(
    db,
    output_file="data/charts/set_piece_success_by_season.json",
    output_dir="data/charts",
    layout="separate",
):
    """Generate seasonal set-piece success charts with crossover-aware area shading.

    layout="faceted" writes one faceted chart to output_file.
    layout="separate" writes one chart per set piece type. The chart structure stays
    the same as the original implementation; the backing dataset now includes
    precomputed variants for season and game-type filters used by the frontend.
    """

    if _using_canonical_backend(db):
        raw_df = db.con.execute(
            """
            SELECT
                CASE WHEN sp.team = 'EGRFC' THEN 'EGRFC' ELSE 'Opposition' END AS team,
                COALESCE(sp.season, g.season) AS season,
                COALESCE(sp.squad, g.squad) AS squad,
                COALESCE(g.game_type, 'Unknown') AS game_type,
                COALESCE(sp.lineouts_won, 0) AS lineouts_won,
                COALESCE(sp.lineouts_total, 0) AS lineouts_total,
                COALESCE(sp.scrums_won, 0) AS scrums_won,
                COALESCE(sp.scrums_total, 0) AS scrums_total
            FROM set_piece sp
            LEFT JOIN games g USING (game_id)
            """
        ).df()
    else:
        raw_df = pd.DataFrame(
            columns=[
                "team",
                "season",
                "squad",
                "game_type",
                "lineouts_won",
                "lineouts_total",
                "scrums_won",
                "scrums_total",
            ]
        )

    if raw_df.empty:
        print("Skipping set_piece_success_by_season_chart: no set piece data available.")
        return None

    raw_df["team"] = raw_df["team"].fillna("Opposition").astype(str)
    raw_df["season"] = raw_df["season"].fillna("Unknown").astype(str)
    raw_df["squad"] = raw_df["squad"].fillna("Unknown").astype(str).str.replace(r"\s*XV$", "", regex=True)
    raw_df["game_type"] = raw_df["game_type"].fillna("Unknown").astype(str)

    def _season_sort_key(value):
        season_text = str(value)
        year_prefix = "".join(ch for ch in season_text[:4] if ch.isdigit())
        return (int(year_prefix) if year_prefix else 0, season_text)

    season_order = sorted(raw_df["season"].unique().tolist(), key=_season_sort_key)
    season_pos = {season: i for i, season in enumerate(season_order)}
    season_ticks = list(season_pos.values())
    season_label_expr = " : ".join(
        [f"datum.value == {idx} ? '{season}'" for season, idx in season_pos.items()] + ["''"]
    )

    expanded_rows = []
    for _, row in raw_df.iterrows():
        squad_label = f"{row['squad']} XV"
        expanded_rows.append(
            {
                "team": row["team"],
                "squad": squad_label,
                "season": row["season"],
                "game_type": row["game_type"],
                "set_piece_type": "Lineout",
                "won": float(row.get("lineouts_won", 0) or 0),
                "lineouts_total": float(row.get("lineouts_total", 0) or 0),
            }
        )
        expanded_rows.append(
            {
                "team": row["team"],
                "squad": squad_label,
                "season": row["season"],
                "game_type": row["game_type"],
                "set_piece_type": "Scrum",
                "won": float(row.get("scrums_won", 0) or 0),
                "lineouts_total": float(row.get("scrums_total", 0) or 0),
            }
        )

    expanded_df = pd.DataFrame(expanded_rows)
    expanded_df = expanded_df[expanded_df["lineouts_total"] > 0].copy()

    if expanded_df.empty:
        print("Skipping set_piece_success_by_season_chart: no valid success-rate rows available.")
        return None

    game_type_modes = {
        "All": lambda df: df,
        "League + Cup": lambda df: df[df["game_type"].isin(["League", "Cup"])],
        "League only": lambda df: df[df["game_type"].eq("League")],
    }

    seasonal_frames = []
    for mode_label, mode_filter in game_type_modes.items():
        mode_df = mode_filter(expanded_df).copy()
        if mode_df.empty:
            continue

        for season_filter in ["All", *season_order]:
            season_df = mode_df if season_filter == "All" else mode_df[mode_df["season"].eq(season_filter)].copy()
            if season_df.empty:
                continue

            grouped = (
                season_df.groupby(["team", "season", "squad", "set_piece_type"], as_index=False)
                .agg(lineouts_total=("lineouts_total", "sum"), won=("won", "sum"))
            )
            grouped["success_rate"] = grouped["won"] / grouped["lineouts_total"]
            grouped["game_type_mode"] = mode_label
            grouped["season_filter"] = season_filter
            seasonal_frames.append(grouped)

    if not seasonal_frames:
        print("Skipping set_piece_success_by_season_chart: no grouped rows available.")
        return None

    set_piece_df = pd.concat(seasonal_frames, ignore_index=True)
    set_piece_df = set_piece_df.dropna(subset=["success_rate"]).copy()
    if set_piece_df.empty:
        print("Skipping set_piece_success_by_season_chart: no valid success-rate rows available.")
        return None

    color_scale = alt.Scale(domain=["EGRFC", "Opposition"], range=["#202946", "#991515"])

    wide_rates = (
        set_piece_df
        .pivot_table(
            index=["game_type_mode", "season_filter", "squad", "set_piece_type", "season"],
            columns="team",
            values="success_rate",
            aggfunc="first",
        )
        .reset_index()
    )

    wide_lineouts = (
        set_piece_df
        .pivot_table(
            index=["game_type_mode", "season_filter", "squad", "set_piece_type", "season"],
            columns="team",
            values="lineouts_total",
            aggfunc="first",
        )
        .reset_index()
        .rename(columns={"EGRFC": "EGRFC_lineouts", "Opposition": "Opposition_lineouts"})
    )

    wide = wide_rates.merge(
        wide_lineouts,
        on=["game_type_mode", "season_filter", "squad", "set_piece_type", "season"],
        how="left",
    )
    wide["season"] = wide["season"].astype(str)
    wide["season_pos"] = wide["season"].map(season_pos)
    wide = wide.dropna(subset=["EGRFC", "Opposition"]).sort_values(
        ["game_type_mode", "season_filter", "squad", "set_piece_type", "season_pos"]
    )

    long_rows = []
    steps_per_segment = 30

    for (game_type_mode, season_filter, squad, set_piece_type), grp in wide.groupby(
        ["game_type_mode", "season_filter", "squad", "set_piece_type"],
        sort=False,
    ):
        grp = grp.sort_values("season_pos").reset_index(drop=True)
        if grp.empty:
            continue

        if len(grp) == 1:
            anchors = [(grp.iloc[0], grp.iloc[0], 0, 1)]
        else:
            anchors = []
            for i in range(len(grp) - 1):
                a = grp.iloc[i]
                b = grp.iloc[i + 1]
                start = 0 if i == 0 else 1
                anchors.append((a, b, start, steps_per_segment))

        for a, b, start, end in anchors:
            for t_i in range(start, end + 1):
                t = 0.0 if end == 0 else (t_i / end)
                season_pos_i = float(a["season_pos"] + t * (b["season_pos"] - a["season_pos"]))
                egrfc_i = float(a["EGRFC"] + t * (b["EGRFC"] - a["EGRFC"]))
                opposition_i = float(a["Opposition"] + t * (b["Opposition"] - a["Opposition"]))
                egrfc_lineouts = float(a["EGRFC_lineouts"] + t * (b["EGRFC_lineouts"] - a["EGRFC_lineouts"]))
                opposition_lineouts = float(a["Opposition_lineouts"] + t * (b["Opposition_lineouts"] - a["Opposition_lineouts"]))
                y_high = max(egrfc_i, opposition_i)
                y_low = min(egrfc_i, opposition_i)
                leading_team = "EGRFC" if egrfc_i >= opposition_i else "Opposition"
                is_anchor = (t_i == 0) or (t_i == end)

                long_rows.append(
                    {
                        "game_type_mode": game_type_mode,
                        "season_filter": season_filter,
                        "squad": squad,
                        "set_piece_type": set_piece_type,
                        "season_pos": season_pos_i,
                        "team": "EGRFC",
                        "success_rate": egrfc_i,
                        "lineouts_total": egrfc_lineouts,
                        "y_high": y_high,
                        "y_low": y_low,
                        "leading_team": leading_team,
                        "is_anchor": is_anchor,
                    }
                )
                long_rows.append(
                    {
                        "game_type_mode": game_type_mode,
                        "season_filter": season_filter,
                        "squad": squad,
                        "set_piece_type": set_piece_type,
                        "season_pos": season_pos_i,
                        "team": "Opposition",
                        "success_rate": opposition_i,
                        "lineouts_total": opposition_lineouts,
                        "y_high": y_high,
                        "y_low": y_low,
                        "leading_team": leading_team,
                        "is_anchor": is_anchor,
                    }
                )

    dense_long_df = pd.DataFrame(long_rows)
    if dense_long_df.empty:
        print("Skipping set_piece_success_by_season_chart: insufficient grouped rows for charting.")
        return None

    def _build_chart(df, width=220, height=260):
        base = alt.Chart(df).properties(width=width, height=height)

        between_areas = base.transform_filter(
            alt.datum.team == "EGRFC"
        ).mark_area(opacity=0.28).encode(
            x=alt.X(
                "season_pos:Q",
                title="Season",
                scale=alt.Scale(domain=[min(season_ticks), max(season_ticks)]),
                axis=alt.Axis(values=season_ticks, labelExpr=season_label_expr, grid=False),
            ),
            y=alt.Y(
                "y_high:Q",
                title="Success Rate",
                scale=alt.Scale(domain=[0.0, 1.0]),
                axis=alt.Axis(format="%", orient="left"),
            ),
            y2="y_low:Q",
            color=alt.Color(
                "leading_team:N",
                title="Team",
                scale=color_scale,
                legend=None,
            ),
        )

        lines = base.mark_line(size=2).encode(
            x=alt.X(
                "season_pos:Q",
                title="Season",
                scale=alt.Scale(domain=[min(season_ticks), max(season_ticks)]),
                axis=alt.Axis(values=season_ticks, labelExpr=season_label_expr),
            ),
            y=alt.Y(
                "success_rate:Q",
                title=None,
                scale=alt.Scale(domain=[0.0, 1.0]),
                axis=alt.Axis(format="%", orient="right"),
            ),
            color=alt.Color("team:N", title="Team", scale=color_scale, legend=None),
        )

        points = base.transform_filter(
            alt.datum.is_anchor
        ).mark_point(size=55, filled=True, opacity=1.0).encode(
            x=alt.X("season_pos:Q", title="Season"),
            y=alt.Y("success_rate:Q", title="Success Rate", scale=alt.Scale(domain=[0.0, 1.0]), axis=None),
            color=alt.Color("team:N", title="Team", scale=color_scale, legend=None),
            tooltip=[
                alt.Tooltip("team:N", title="Team"),
                alt.Tooltip("squad:N", title="Squad"),
                alt.Tooltip("set_piece_type:N", title="Set Piece"),
                alt.Tooltip("lineouts_total:Q", title="Total", format=",.0f"),
                alt.Tooltip("success_rate:Q", title="Success Rate", format=".0%"),
            ],
        )

        return between_areas + lines + points

    layout_value = str(layout).strip().lower()
    if layout_value == "faceted":
        faceted_df = dense_long_df[
            dense_long_df["game_type_mode"].eq("All") & dense_long_df["season_filter"].eq("All")
        ].copy()
        chart = _build_chart(faceted_df, width=150, height=220).facet(
            row=alt.Row("set_piece_type:N", title=None),
            column=alt.Column("squad:N", title=None, header=alt.Header(labelFontSize=24)),
        ).properties(
            title=alt.Title(
                text="Set Piece Success",
                subtitle="Percentage of lineouts and scrums won for EGRFC and their opposition.",
            )
        )
        chart.save(output_file)
        return chart

    if layout_value != "separate":
        raise ValueError("layout must be either 'separate' or 'faceted'")

    output_root = Path(output_dir)
    output_root.mkdir(parents=True, exist_ok=True)

    type_targets = [
        ("Lineout", "set_piece_success_lineout.json"),
        ("Scrum", "set_piece_success_scrum.json"),
    ]

    squad_param = alt.param(name="spSquadParam", value="1st")
    season_param = alt.param(name="spSeasonParam", value="All")
    game_type_param = alt.param(name="spGameTypeParam", value="League + Cup")
    subtitle_text = "Seasonal success for EGRFC and opposition, with the performance gap highlighted.."

    charts = {}
    for set_piece_type, filename in type_targets:
        type_df = dense_long_df[dense_long_df["set_piece_type"].eq(set_piece_type)].copy()

        if type_df.empty:
            print(f"Skipping {filename}: no rows for {set_piece_type}.")
            continue

        chart = (
            _build_chart(type_df, width=200, height=300)
            .add_params(squad_param, season_param, game_type_param)
            .transform_filter("datum.squad == (spSquadParam + ' XV')")
            .transform_filter("datum.season_filter == spSeasonParam")
            .transform_filter("datum.game_type_mode == spGameTypeParam")
            .properties(title=alt.Title(text=set_piece_type, subtitle=subtitle_text))
        )

        chart_path = output_root / filename
        chart.save(str(chart_path))
        charts[set_piece_type.lower()] = chart

    return charts


def lineout_success_by_zone_chart(db, output_file='data/charts/lineout_success_by_zone.json'):
    if _using_canonical_backend(db):
        df = db.con.execute(
            """
            SELECT
                squad AS Squad,
                area AS Area,
                thrower AS Hooker,
                jumper AS Jumper,
                won AS Won
            FROM lineouts
            """
        ).df()
    else:
        df = db.con.execute(
            """
            SELECT
                G.squad AS Squad,
                L.area AS Area,
                L.hooker AS Hooker,
                L.jumper AS Jumper,
                L.won AS Won
            FROM lineouts L
            JOIN games G ON G.game_id = L.game_id
            """
        ).df()

    return lineout_success_by_zone(df=df, file=output_file)


_HC_PLAYER_PALETTE = ["#202946", "#3a6fcc", "#146f14", "#cc8800", "#991515"]
_HC_OTHER_COLOR = "#9ca3af"


def _compute_hc_tiers(df, field, top_n=4, min_attempts=20):
    """Compute ordered player tiers for high-cardinality lineout dimensions.

    Returns (top_players, color_domain, color_range) for consistent color assignment
    between breakdown and trend charts.
    """
    totals = (
        df.groupby(field, as_index=False)
        .size()
        .rename(columns={"size": "total_attempts"})
        .sort_values("total_attempts", ascending=False)
    )
    top_players = totals[totals["total_attempts"] >= min_attempts].head(top_n)[field].tolist()
    color_domain = top_players + ["Other"]
    color_range = list(_HC_PLAYER_PALETTE[: len(top_players)]) + [_HC_OTHER_COLOR]
    return top_players, color_domain, color_range


LINEOUT_BREAKDOWN_CONFIG = {
    "numbers": {
        "field": "numbers",
        "field_label": "Numbers",
        "sort": ["4", "5", "6", "7"],
        "step": 60,
        "point_size": 50,
        "scale": alt.Scale(domain=["4", "5", "6", "7"], range=["#7d96e8", "#202946", "#994C4C", "#991515"]),
    },
    "area": {
        "field": "area",
        "field_label": "Zone",
        "sort": ["Front", "Middle", "Back"],
        "step": 90,
        "point_size": 75,
        "scale": alt.Scale(domain=["Front", "Middle", "Back"], range=["#991515", "goldenrod", "#146f14"]),
    },
    "jumper": {
        "field": "jumper",
        "field_label": "Jumper",
        "sort": "-y",
        "step": 35,
        "point_size": 30,
        "label_angle": -30,
        "tooltip_field": "jumper_name",
        "scale": alt.Scale(scheme="category20c"),
    },
    "thrower": {
        "field": "thrower",
        "field_label": "Thrower",
        "sort": "-y",
        "step": 60,
        "point_size": 50,
        "label_angle": -30,
        "tooltip_field": "thrower_name",
        "scale": alt.Scale(scheme="category20c"),
    },
    "play": {
        "field": "play",
        "field_label": "Play",
        "sort": ["Hot", "Flyby", "Cold", "Lost"],
        "step": 90,
        "point_size": 75,
        "scale": alt.Scale(domain=["Hot", "Flyby", "Cold", "Lost"], range=["#991515", "#6f42c1", "blue", "#000000"]),
        "stroke_scale": alt.Scale(domain=["Hot", "Flyby", "Cold", "Lost"], range=["transparent", "transparent", "transparent", "transparent"]),
    },
    "season": {
        "field": "season",
        "field_label": "Season",
        "sort": "season_asc",
        "step": 60,
        "point_size": 50,
        "scale": alt.Scale(scheme="category10"),
    },
}


def _lineout_analysis_source_df(db):
    df = db.con.execute(
        """
        SELECT
            L.game_id,
            G.date,
            G.squad,
            G.season,
            COALESCE(G.game_type, 'Unknown') AS game_type,
            COALESCE(G.opposition, 'Unknown') AS opposition,
            COALESCE(L.numbers, 'Unknown') AS numbers,
            COALESCE(L.area, 'Unknown') AS area,
            COALESCE(L.call, 'Unknown') AS call,
            COALESCE(L.call_type, 'Unknown') AS call_type,
            CASE
                WHEN COALESCE(L.flyby, FALSE) AND COALESCE(L.won, FALSE) THEN 'Flyby'
                WHEN (COALESCE(L.drive, FALSE) OR COALESCE(L.crusaders, FALSE)) AND COALESCE(L.won, FALSE) THEN 'Cold'
                WHEN COALESCE(L.won, FALSE) THEN 'Hot'
                ELSE 'Lost'
            END AS play,
            COALESCE(J.name, L.jumper, 'Unknown') AS jumper_name,
            COALESCE(T.name, L.thrower, 'Unknown') AS thrower_name,
            COALESCE(J.short_name, L.jumper, 'Unknown') AS jumper,
            COALESCE(T.short_name, L.thrower, 'Unknown') AS thrower,
            L.won
        FROM lineouts L
        JOIN games G USING (game_id)
        LEFT JOIN players J ON L.jumper = J.name
        LEFT JOIN players T ON L.thrower = T.name
        WHERE L.won IS NOT NULL
        """
    ).df()

    if df.empty:
        return df

    fill_columns = [
        "squad",
        "season",
        "game_type",
        "opposition",
        "numbers",
        "area",
        "call",
        "call_type",
        "play",
        "jumper",
        "thrower",
        "jumper_name",
        "thrower_name",
    ]
    for column in fill_columns:
        df[column] = df[column].fillna("Unknown").astype(str)
    df["won"] = df["won"].fillna(False).astype(int)

    return df


def export_lineout_breakdown_source_data(db, output_file="data/charts/lineout_breakdown_source.json"):
    df = _lineout_analysis_source_df(db)
    output_path = Path(output_file)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    if df.empty:
        output_path.write_text("[]", encoding="utf-8")
        return df

    export_df = df.copy()
    export_df["date"] = export_df["date"].astype(str)
    output_path.write_text(json.dumps(export_df.to_dict(orient="records"), indent=2), encoding="utf-8")
    return df


def _lineout_breakdown_sort_values(df, config, field):
    sort_value = config.get("sort")
    if sort_value == "season_asc":
        return sorted(
            df[field].dropna().astype(str).unique().tolist(),
            key=lambda season: int(str(season).split("/")[0]) if str(season).split("/")[0].isdigit() else str(season),
        )
    return sort_value


def lineout_breakdown_chart(db=None, df=None, breakdown="numbers", output_file=None, bind_params=False, min_attempts=10):
    breakdown_key = "area" if breakdown == "zone" else breakdown
    if breakdown_key not in LINEOUT_BREAKDOWN_CONFIG:
        raise ValueError(f"Unsupported breakdown '{breakdown}'.")

    config = LINEOUT_BREAKDOWN_CONFIG[breakdown_key]
    field = config["field"]
    field_label = config["field_label"]

    if output_file is None:
        output_file = f"data/charts/lineout_breakdown_{breakdown_key}.json"

    if df is None:
        if db is None:
            raise ValueError("lineout_breakdown_chart requires either db or df")
        df = _lineout_analysis_source_df(db)

    if df.empty:
        print(f"Skipping lineout_breakdown_chart ({breakdown_key}): no rows available.")
        return None

    def _opts(column_name):
        values = sorted(df[column_name].dropna().astype(str).unique().tolist())
        if column_name == "area":
            ordered = [value for value in ["Front", "Middle", "Back"] if value in values]
            values = ordered + [value for value in values if value not in ordered]
        if column_name == "numbers":
            ordered = [value for value in ["4", "5", "6", "7"] if value in values]
            values = ordered + [value for value in values if value not in ordered]
        if column_name == "season":
            values = _lineout_breakdown_sort_values(df, {"sort": "season_asc"}, column_name)
        return ["All", *values]

    def _param(name, value, options=None, label=None):
        bind = alt.binding_select(options=options, name=label) if bind_params and options is not None else None
        if bind is not None:
            return alt.param(name=name, bind=bind, value=value)
        return alt.param(name=name, value=value)

    squad_param = _param("loSquad", "All", _opts("squad"), "Squad ")
    season_param = _param("loSeason", "All", _opts("season"), "Season ")
    game_type_param = _param("loGameType", "All", ["All", "League + Cup", "League only", *_opts("game_type")[1:]], "Game Type ")
    thrower_param = _param("loThrower", "All", _opts("thrower"), "Thrower ")
    jumper_param = _param("loJumper", "All", _opts("jumper"), "Jumper ")
    area_param = _param("loArea", "All", _opts("area"), "Area ")
    numbers_param = _param("loNumbers", "All", _opts("numbers"), "Numbers ")

    params = [
        squad_param,
        season_param,
        game_type_param,
        thrower_param,
        jumper_param,
        area_param,
        numbers_param,
    ]

    filter_expr = (
        f"({squad_param.name} == 'All' || datum.squad == {squad_param.name})"
        f" && ({season_param.name} == 'All' || datum.season == {season_param.name})"
        f" && ("
        f"{game_type_param.name} == 'All'"
        f" || ({game_type_param.name} == 'League + Cup' && (datum.game_type == 'League' || datum.game_type == 'Cup'))"
        f" || ({game_type_param.name} == 'League only' && datum.game_type == 'League')"
        f" || datum.game_type == {game_type_param.name}"
        f")"
        f" && ({thrower_param.name} == 'All' || datum.thrower == {thrower_param.name})"
        f" && ({jumper_param.name} == 'All' || datum.jumper == {jumper_param.name})"
        f" && ({area_param.name} == 'All' || datum.area == {area_param.name})"
        f" && ({numbers_param.name} == 'All' || datum.numbers == {numbers_param.name})"
    )

    is_high_cardinality = breakdown_key in ("jumper", "thrower")
    label_angle = config.get("label_angle", 0)

    if is_high_cardinality:
        top_players, color_domain, color_range = _compute_hc_tiers(df, field, top_n=4, min_attempts=20)
        tier_field = f"{field}_tier"
        df = df.copy()
        top_player_set = set(top_players)
        df[tier_field] = df[field].apply(lambda x: x if x in top_player_set else "Other")
        name_field = f"{field}_name"
        tier_name_field = f"{field}_tier_name"
        df[tier_name_field] = df.apply(
            lambda row: row[name_field] if row[field] in top_player_set else "Other", axis=1
        )

        grouped = (
            alt.Chart(df)
            .add_params(*params)
            .transform_filter(filter_expr)
            .transform_aggregate(attempts="count()", won="sum(won)", groupby=[tier_field, tier_name_field])
            .transform_calculate(success_rate="datum.won / datum.attempts")
        )

        x_encoding = alt.X(
            f"{tier_field}:N",
            title=field_label,
            sort=color_domain,
            axis=alt.Axis(labelAngle=label_angle),
        )
        tooltip_dimension = alt.Tooltip(f"{tier_name_field}:N", title=field_label)
        color_encoding = alt.Color(
            f"{tier_field}:N",
            scale=alt.Scale(domain=color_domain, range=color_range),
            legend=None,
        )
        stroke_encoding = alt.value("transparent")
        bar_size = 60
        chart_step = 70
    else:
        group_columns = [field]
        tooltip_field = config.get("tooltip_field")
        if tooltip_field:
            group_columns.append(tooltip_field)

        x_sort = _lineout_breakdown_sort_values(df, config, field)

        grouped = (
            alt.Chart(df)
            .add_params(*params)
            .transform_filter(filter_expr)
            .transform_aggregate(attempts="count()", won="sum(won)", groupby=group_columns)
            .transform_filter(f"datum.attempts >= {int(min_attempts)}")
            .transform_calculate(success_rate="datum.won / datum.attempts")
        )

        x_encoding = alt.X(
            f"{field}:N",
            title=field_label,
            sort=x_sort,
            axis=alt.Axis(labelAngle=label_angle),
        )
        tooltip_dimension = alt.Tooltip(f"{tooltip_field or field}:N", title=field_label)
        color_encoding = alt.Color(f"{field}:N", scale=config["scale"], legend=None)
        stroke_encoding = (
            alt.Stroke(f"{field}:N", scale=config["stroke_scale"], legend=None)
            if "stroke_scale" in config
            else alt.value("transparent")
        )
        bar_size = config.get("point_size", 40)
        chart_step = config.get("step", 40)

        if breakdown_key == "numbers":
            grouped = grouped.transform_calculate(numbers_display="datum.numbers + '-man'")
            tooltip_dimension = alt.Tooltip("numbers_display:N", title=field_label)

    bar_color = alt.value("#7d96e8") if breakdown_key == "season" else color_encoding

    bar = grouped.mark_bar(opacity=0.9, size=bar_size).encode(
        x=x_encoding,
        y=alt.Y("attempts:Q", title="Lineouts Taken"),
        color=bar_color,
        stroke=stroke_encoding,
        tooltip=[
            tooltip_dimension,
            alt.Tooltip("attempts:Q", title="Attempts", format=",.0f"),
            alt.Tooltip("won:Q", title="Won", format=",.0f"),
            alt.Tooltip("success_rate:Q", title="Success Rate", format=".1%"),
        ],
    )

    success_rate_axis = alt.Axis(format="%", orient="right")

    line = grouped.mark_line(
        point=alt.OverlayMarkDef(
            filled=False,
            fill="white",
            stroke="#202946",
            size=bar_size * 2,
        ),
        stroke="#202946",
        strokeWidth=2.5,
    ).encode(
        x=x_encoding,
        y=alt.Y(
            "success_rate:Q",
            title="Success Rate",
            axis=success_rate_axis,
            scale=alt.Scale(domain=[0, 1]),
        ),
        tooltip=[
            tooltip_dimension,
            alt.Tooltip("attempts:Q", title="Attempts", format=",.0f"),
            alt.Tooltip("won:Q", title="Won", format=",.0f"),
            alt.Tooltip("success_rate:Q", title="Success Rate", format=".1%"),
        ],
    )

    text = grouped.mark_text(
        align="left",
        baseline="middle",
        dx=5,
        dy=-10,
        fontSize=12,
        color="#202946",
    ).encode(
        x=x_encoding,
        y=alt.Y(
            "success_rate:Q",
            title="Success Rate",
            axis=success_rate_axis,
            scale=alt.Scale(domain=[0, 1]),
        ),
        text=alt.Text("success_rate:Q", format=".0%"),
    )

    if breakdown_key == "play":
        chart = bar.properties(
            width=alt.Step(chart_step),
            height=300,
            title=alt.Title(
                text=f"{field_label} Breakdown",
                subtitle=f"Minimum {int(min_attempts)} attempts. Hover for details. Adjust filters to explore different subsets.",
            ),
        )
    else:
        chart = (
            alt.layer(bar, line, text)
            .resolve_scale(y="independent")
            .properties(
                width=alt.Step(chart_step),
                height=300,
                title=alt.Title(text=f"{field_label} Breakdown", subtitle=f"Minimum {int(min_attempts)} attempts. Hover for details. Adjust filters to explore different subsets."),
            )
        )

    chart.save(output_file)
    return chart


def lineout_breakdown_chart_suite(db, output_dir="data/charts", source_output_file="data/charts/lineout_breakdown_source.json"):
    """Generate simple lineout breakdown charts and export their shared source rows."""
    output_root = Path(output_dir)
    output_root.mkdir(parents=True, exist_ok=True)

    df = export_lineout_breakdown_source_data(db, output_file=source_output_file)
    if df.empty:
        return {}

    breakdowns = ["numbers", "area", "jumper", "thrower", "play", "season"]
    charts = {}
    for breakdown in breakdowns:
        output_file = output_root / f"lineout_breakdown_{breakdown}.json"
        chart = lineout_breakdown_chart(
            df=df,
            breakdown=breakdown,
            output_file=str(output_file),
            bind_params=False,
        )
        if chart is not None:
            charts[breakdown] = chart

    return charts


def lineout_trend_chart(db=None, df=None, breakdown="numbers", output_file=None, bind_params=False):
    """Generate a season-over-season trend chart for a single lineout breakdown dimension.

    Low-cardinality dimensions (numbers, area, play) use 100% stacked bars so each
    season occupies one bar of fixed width — avoids the X-values × Y-seasons blowout.

    High-cardinality dimensions (jumper, thrower) use grouped bars limited to the top N
    players by total attempts, with an embedded slider to adjust N, plus dashed success
    rate lines overlaid on a secondary y-axis.

    The season filter param is intentionally excluded from the trend filter expression so
    the chart always shows the full season history regardless of the season dropdown.
    The dimension's own filter is also excluded (e.g., the Area filter is not applied
    when drawing the Area trend) so all values are always visible.
    """
    breakdown_key = "area" if breakdown == "zone" else breakdown
    if breakdown_key not in LINEOUT_BREAKDOWN_CONFIG:
        raise ValueError(f"Unsupported breakdown '{breakdown}'.")
    if breakdown_key == "season":
        raise ValueError("Season trend chart is not supported; use lineout_breakdown_chart with breakdown='season'.")

    config = LINEOUT_BREAKDOWN_CONFIG[breakdown_key]
    field = config["field"]
    field_label = config["field_label"]
    is_high_cardinality = breakdown_key in ("jumper", "thrower")

    if output_file is None:
        output_file = f"data/charts/lineout_trend_{breakdown_key}.json"

    if df is None:
        if db is None:
            raise ValueError("lineout_trend_chart requires either db or df")
        df = _lineout_analysis_source_df(db)

    if df.empty:
        print(f"Skipping lineout_trend_chart ({breakdown_key}): no rows available.")
        return None

    def _opts(column_name):
        values = sorted(df[column_name].dropna().astype(str).unique().tolist())
        if column_name == "area":
            ordered = [v for v in ["Front", "Middle", "Back"] if v in values]
            values = ordered + [v for v in values if v not in ordered]
        if column_name == "numbers":
            ordered = [v for v in ["4", "5", "6", "7"] if v in values]
            values = ordered + [v for v in values if v not in ordered]
        if column_name == "season":
            values = _lineout_breakdown_sort_values(df, {"sort": "season_asc"}, column_name)
        return ["All", *values]

    def _param(name, value, options=None, label=None):
        bind = alt.binding_select(options=options, name=label) if bind_params and options is not None else None
        if bind is not None:
            return alt.param(name=name, bind=bind, value=value)
        return alt.param(name=name, value=value)

    squad_param = _param("loSquad", "All", _opts("squad"), "Squad ")
    season_param = _param("loSeason", "All", _opts("season"), "Season ")
    game_type_param = _param("loGameType", "All", ["All", "League + Cup", "League only", *_opts("game_type")[1:]], "Game Type ")
    thrower_param = _param("loThrower", "All", _opts("thrower"), "Thrower ")
    jumper_param = _param("loJumper", "All", _opts("jumper"), "Jumper ")
    area_param = _param("loArea", "All", _opts("area"), "Area ")
    numbers_param = _param("loNumbers", "All", _opts("numbers"), "Numbers ")

    params = [squad_param, season_param, game_type_param, thrower_param, jumper_param, area_param, numbers_param]

    # Season filter intentionally omitted — trend shows full history.
    # The dimension's own filter is also omitted so all its values remain visible.
    filter_parts = [
        f"({squad_param.name} == 'All' || datum.squad == {squad_param.name})",
        (
            f"({game_type_param.name} == 'All'"
            f" || ({game_type_param.name} == 'League + Cup' && (datum.game_type == 'League' || datum.game_type == 'Cup'))"
            f" || ({game_type_param.name} == 'League only' && datum.game_type == 'League')"
            f" || datum.game_type == {game_type_param.name})"
        ),
    ]
    if field != "thrower":
        filter_parts.append(f"({thrower_param.name} == 'All' || datum.thrower == {thrower_param.name})")
    if field != "jumper":
        filter_parts.append(f"({jumper_param.name} == 'All' || datum.jumper == {jumper_param.name})")
    if field != "area":
        filter_parts.append(f"({area_param.name} == 'All' || datum.area == {area_param.name})")
    if field != "numbers":
        filter_parts.append(f"({numbers_param.name} == 'All' || datum.numbers == {numbers_param.name})")
    filter_expr = " && ".join(filter_parts)

    season_order = _lineout_breakdown_sort_values(df, {"sort": "season_asc"}, "season")
    season_x = alt.X("season:N", title="Season", sort=season_order, axis=alt.Axis(labelAngle=-30))

    value_sort = config.get("sort")
    if value_sort in ("season_asc", "-y"):
        value_sort = None

    # Use in-chart labels for low-cardinality options (numbers/area/play) instead of a legend.
    color_legend = None if breakdown_key in ("numbers", "area", "play") else alt.Legend(title=field_label)
    color_encoding = alt.Color(
        f"{field}:N",
        scale=config["scale"],
        legend=color_legend,
        sort=value_sort,
    )
    stroke_encoding = (
        alt.Stroke(f"{field}:N", scale=config["stroke_scale"], legend=None)
        if "stroke_scale" in config
        else alt.value("transparent")
    )
    interaction_subtitle = "Click a line or bar segment to highlight it. Double-click to reset."

    if is_high_cardinality:
        top_n = 4 if breakdown_key == "thrower" else 5

        top_players, color_domain, color_range = _compute_hc_tiers(df, field, top_n=top_n, min_attempts=20)
        tier_field = f"{field}_tier"
        top_player_set = set(top_players)
        highlight_param = alt.selection_point(fields=[tier_field], on="click", clear="dblclick", empty="all")
        df = df.copy()
        df[tier_field] = df[field].apply(lambda x: x if x in top_player_set else "Other")
        name_field = f"{field}_name"
        tier_name_field = f"{field}_tier_name"
        df[tier_name_field] = df.apply(
            lambda row: row[name_field] if row[field] in top_player_set else "Other", axis=1
        )
        tier_sort_expr = " : ".join(
            f"datum.{tier_field} == '{p}' ? {i}" for i, p in enumerate(top_players)
        ) + " : 999"

        grouped = (
            alt.Chart(df)
            .add_params(*params)
            .transform_filter(filter_expr)
            .transform_aggregate(attempts="count()", won="sum(won)", groupby=["season", tier_field, tier_name_field])
            .transform_joinaggregate(season_attempts="sum(attempts)", groupby=["season"])
            .transform_calculate(
                norm_count="datum.attempts / datum.season_attempts",
                success_rate="datum.won / datum.attempts",
                won_attempts_label="datum.won + '/' + datum.attempts",
                tier_sort_order=tier_sort_expr,
            )
        )

        trend_color = alt.Color(
            f"{tier_field}:N",
            title=field_label,
            scale=alt.Scale(domain=color_domain, range=color_range),
        )

        options_bar = grouped.mark_bar(opacity=0.85).encode(
            x=season_x,
            y=alt.Y(
                "attempts:Q",
                title="Proportion",
                axis=alt.Axis(format="%", orient="left"),
                stack="normalize",
            ),
            color=trend_color,
            order=alt.Order("tier_sort_order:Q", sort="ascending"),
            opacity=alt.condition(highlight_param, alt.value(1.0), alt.value(0.2)),
            tooltip=[
                alt.Tooltip("season:N", title="Season"),
                alt.Tooltip(f"{tier_name_field}:N", title=field_label),
                alt.Tooltip("attempts:Q", title="Attempts", format=",.0f"),
                alt.Tooltip("won:Q", title="Won", format=",.0f"),
                alt.Tooltip("success_rate:Q", title="Success Rate", format=".1%"),
            ],
        ).properties(
            width=alt.Step(55),
            height=280,
        )

        outcome_y = alt.Y(
            "success_rate:Q",
            title="Success Rate",
            axis=alt.Axis(format="%", orient="right"),
            scale=alt.Scale(domainMax=1, nice=True),
        )
        outcome_line = grouped.mark_line(
            point=alt.OverlayMarkDef(filled=False, fill="white", size=60),
            strokeWidth=2.5,
        ).encode(
            x=season_x,
            y=outcome_y,
            color=trend_color,
            detail=alt.Detail(f"{tier_field}:N"),
            opacity=alt.condition(highlight_param, alt.value(1.0), alt.value(0.2)),
            tooltip=[
                alt.Tooltip("season:N", title="Season"),
                alt.Tooltip(f"{tier_name_field}:N", title=field_label),
                alt.Tooltip("attempts:Q", title="Attempts", format=",.0f"),
                alt.Tooltip("won:Q", title="Won", format=",.0f"),
                alt.Tooltip("success_rate:Q", title="Success Rate", format=".1%"),
            ],
        )
        outcome_text = grouped.mark_text(
            align="center",
            baseline="bottom",
            dy=-8,
            fontSize=10,
        ).encode(
            x=season_x,
            y=outcome_y,
            color=trend_color,
            detail=alt.Detail(f"{tier_field}:N"),
            text=alt.Text("won_attempts_label:N"),
            opacity=alt.condition(highlight_param, alt.value(1.0), alt.value(0.2)),
        )
        outcome_chart = alt.layer(outcome_line, outcome_text).properties(
            width=alt.Step(55),
            height=280,
        )

        chart = alt.hconcat(options_bar, outcome_chart, spacing=8).add_params(highlight_param).resolve_scale(color="shared").properties(
            title=alt.Title(text=f"{field_label} Trend", subtitle=interaction_subtitle),
        )
    else:
        # 100% stacked bars for option distribution, plus a separate line chart
        # for outcomes so both trend stories remain visible.
        grouped = (
            alt.Chart(df)
            .add_params(*params)
            .transform_filter(filter_expr)
            .transform_aggregate(attempts="count()", won="sum(won)", groupby=["season", field])
        )

        if breakdown_key != "play":
            grouped = grouped.transform_calculate(
                success_rate="datum.won / datum.attempts",
                won_attempts_label="datum.won + '/' + datum.attempts",
            )

        stack_order_expr = "0"
        if isinstance(value_sort, list) and value_sort:
            cases = [f"datum.{field} == '{str(value).replace(chr(39), chr(92) + chr(39))}' ? {index}" for index, value in enumerate(value_sort)]
            stack_order_expr = " : ".join(cases) + " : 999"
        if breakdown_key == "numbers":
            grouped = grouped.transform_calculate(numbers_display="datum.numbers + '-man'")
        display_field = "numbers_display" if breakdown_key == "numbers" else field


        grouped_with_order = grouped.transform_calculate(stack_order=stack_order_expr)
        highlight_param = alt.selection_point(fields=[field], on="click", clear="dblclick", empty="all")

        options_tooltip = [
            alt.Tooltip("season:N", title="Season"),
            alt.Tooltip(f"{display_field}:N", title=field_label),
            alt.Tooltip("attempts:Q", title="Attempts", format=",.0f"),
        ]
        if breakdown_key != "play":
            options_tooltip.extend(
                [
                    alt.Tooltip("won:Q", title="Won", format=",.0f"),
                    alt.Tooltip("success_rate:Q", title="Success Rate", format=".1%"),
                ]
            )

        options_bar = grouped_with_order.mark_bar(opacity=0.85).encode(
            x=season_x,
            y=alt.Y(
                "attempts:Q",
                title="Proportion",
                axis=alt.Axis(format="%", orient="left"),
                stack="normalize",
            ),
            color=color_encoding,
            stroke=stroke_encoding,
            order=alt.Order("stack_order:Q", sort="ascending"),
            opacity=alt.condition(highlight_param, alt.value(1.0), alt.value(0.2)),
            tooltip=options_tooltip,
        ).properties(
            width=alt.Step(55),
            height=280,
        )

        options_overlay = options_bar
        if breakdown_key in ("numbers", "area", "play"):
            # Contrasting text color per category so labels are legible over their bar segment.
            _lc_text_clr = {
                "numbers": {"4": "#0a1a4a", "5": "#c8d4f5", "6": "#fce8e8", "7": "#fce8e8"},
                "area": {"Front": "#fce8e8", "Middle": "#3d2000", "Back": "#d4f5d4"},
                "play": {"Hot": "white", "Cold": "white", "Flyby": "white", "Lost": "white"},
            }
            text_clr_map = _lc_text_clr.get(breakdown_key, {})
            text_clr_expr = (
                " : ".join(f"datum.{field} == '{v}' ? '{c}'" for v, c in text_clr_map.items())
                + " : 'black'"
            ) if text_clr_map else "'black'"

            options_labels = (
                grouped_with_order
                # Step 1: compute each segment's proportion of its season total
                .transform_joinaggregate(season_total="sum(attempts)", groupby=["season"])
                .transform_calculate(proportion="datum.attempts / datum.season_total")
                # Step 2: running cumulative proportion (bottom → top, matching stack order)
                .transform_window(
                    cum_prop="sum(proportion)",
                    sort=[alt.SortField("stack_order", order="ascending")],
                    groupby=["season"],
                    frame=[None, 0],
                )
                # Step 3: midpoint of this segment + contrasting text color
                .transform_calculate(
                    mid_y="datum.cum_prop - datum.proportion / 2",
                    text_label_color=text_clr_expr,
                )
                # Step 4: filter to the most recent season only
                .transform_calculate(
                    season_order_num="toNumber(split(datum.season, '/')[0])"
                )
                .transform_window(
                    season_rank="row_number()",
                    groupby=[field],
                    sort=[alt.SortField("season_order_num", order="descending")],
                )
                .transform_filter("datum.season_rank == 1")
                .mark_text(align="center", baseline="middle", fontSize=12, fontStyle="italic")
                .encode(
                    x=season_x,
                    y=alt.Y("mid_y:Q", scale=alt.Scale(domain=[0, 1])),
                    text=alt.Text(f"{display_field}:N"),
                    color=alt.Color("text_label_color:N", scale=None, legend=None),
                    opacity=alt.condition(highlight_param, alt.value(0.9), alt.value(0.3)),
                )
            )
            options_overlay = alt.layer(options_bar, options_labels)

        if breakdown_key == "play":
            # Play trend shows only the options distribution — no outcome line.
            chart = options_overlay.add_params(highlight_param).properties(
                title=alt.Title(text=f"{field_label} Trend", subtitle=interaction_subtitle),
            )
        else:
            outcome_y = alt.Y(
                "success_rate:Q",
                title="Success Rate",
                axis=alt.Axis(format="%", orient="right"),
                scale=alt.Scale(domainMax=1, nice=True),
            )
            outcome_line = grouped.mark_line(
                point=alt.OverlayMarkDef(filled=False, fill="white", size=60),
                strokeWidth=2.5,
            ).encode(
                x=season_x,
                y=outcome_y,
                color=color_encoding,
                detail=alt.Detail(f"{field}:N"),
                opacity=alt.condition(highlight_param, alt.value(1.0), alt.value(0.2)),
                tooltip=[
                    alt.Tooltip("season:N", title="Season"),
                    alt.Tooltip(f"{display_field}:N", title=field_label),
                    alt.Tooltip("attempts:Q", title="Attempts", format=",.0f"),
                    alt.Tooltip("won:Q", title="Won", format=",.0f"),
                    alt.Tooltip("success_rate:Q", title="Success Rate", format=".1%"),
                ],
            )
            outcome_text = grouped.mark_text(
                align="center",
                baseline="bottom",
                dy=-8,
                fontSize=10,
            ).encode(
                x=season_x,
                y=outcome_y,
                color=color_encoding,
                detail=alt.Detail(f"{field}:N"),
                text=alt.Text("won_attempts_label:N"),
                opacity=alt.condition(highlight_param, alt.value(1.0), alt.value(0.2)),
            )
            outcome_chart = alt.layer(outcome_line, outcome_text).properties(
                width=alt.Step(55),
                height=280,
            )

            chart = alt.hconcat(options_overlay, outcome_chart, spacing=8).add_params(highlight_param).resolve_scale(color="shared").properties(
                title=alt.Title(text=f"{field_label} Trend", subtitle=interaction_subtitle),
            )

    chart.save(output_file)
    return chart


def lineout_trend_chart_suite(db, output_dir="data/charts"):
    """Generate season trend charts for all applicable lineout breakdown dimensions.

    Season is excluded because it is the grouping axis of the trend chart itself.
    """
    output_root = Path(output_dir)
    output_root.mkdir(parents=True, exist_ok=True)

    df = _lineout_analysis_source_df(db)
    if df.empty:
        return {}

    breakdowns = ["numbers", "area", "jumper", "thrower", "play"]
    charts = {}
    for breakdown in breakdowns:
        output_file = output_root / f"lineout_trend_{breakdown}.json"
        chart = lineout_trend_chart(
            df=df,
            breakdown=breakdown,
            output_file=str(output_file),
            bind_params=False,
        )
        if chart is not None:
            charts[breakdown] = chart

    return charts


def lineout_analysis_panel_chart(db, breakdown="numbers", panel="breakdown", output_file=None, bind_params=False):
    """Export one legacy lineout panel chart as a standalone Vega-Lite spec.

    These outputs back the Lineout Deep Dive page and follow the historical file
    contract: lineout_breakdown_<dimension>.json and lineout_trend_<dimension>.json.
    """
    breakdown_map = {
        "numbers": ("numbers", "Numbers", ["4", "5", "6", "7"]),
        "area": ("area", "Zone", ["Front", "Middle", "Back"]),
        "call": ("call", "Call", None),
        "call_type": ("call_type", "Call Type", None),
        "jumper": ("jumper", "Jumper", None),
        "thrower": ("thrower", "Thrower", None),
    }
    width_map = {
        "numbers": 60,
        "area": 75,
        "dummy": 100,
        "jumper": 25,
        "thrower": 40,
    }

    if breakdown not in breakdown_map:
        raise ValueError(f"Unsupported breakdown '{breakdown}'.")
    if panel not in {"breakdown", "trend"}:
        raise ValueError("panel must be 'breakdown' or 'trend'")

    field, field_label, sort_order = breakdown_map[breakdown]
    if output_file is None:
        output_file = f"data/charts/lineout_{panel}_{breakdown}.json"

    df = db.con.execute(
        """
        SELECT
            L.game_id,
            G.date,
            G.squad,
            G.season,
            G.game_type,
            G.opposition,
            L.numbers,
            L.area,
            L.call,
            L.call_type,
            L.jumper,
            L.thrower,
            L.won
        FROM lineouts L
        JOIN games G USING (game_id)
        WHERE L.won IS NOT NULL
        """
    ).df()

    if df.empty:
        print(f"Skipping lineout_analysis_panel_chart ({breakdown}, {panel}): no rows available.")
        return None

    for column in ["squad", "season", "game_type", "opposition", "numbers", "area", "call", "call_type", "jumper", "thrower"]:
        df[column] = df[column].fillna("Unknown").astype(str)
    df["won"] = df["won"].astype(int)

    def _opts(column_name):
        return ["All", *sorted(df[column_name].unique().tolist())]

    def _param(name, value, options=None, label=None):
        bind = alt.binding_select(options=options, name=label) if bind_params and options is not None else None
        if bind is not None:
            return alt.param(name=name, bind=bind, value=value)
        return alt.param(name=name, value=value)

    squad_param = _param("loSquad", "All", _opts("squad"), "Squad ")
    season_param = _param("loSeason", "All", _opts("season"), "Season ")
    game_type_param = _param("loGameType", "All", ["All", "League + Cup", "League only", *_opts("game_type")[1:]], "Game Type ")
    opposition_param = _param("loOpposition", "All", _opts("opposition"), "Opposition ")
    thrower_param = _param("loThrower", "All", _opts("thrower"), "Thrower ")
    jumper_param = _param("loJumper", "All", _opts("jumper"), "Jumper ")
    area_param = _param("loArea", "All", _opts("area"), "Area ")
    numbers_param = _param("loNumbers", "All", _opts("numbers"), "Numbers ")
    call_type_param = _param("loCallType", "All", _opts("call_type"), "Call Type ")

    params = [
        squad_param,
        season_param,
        game_type_param,
        opposition_param,
        thrower_param,
        jumper_param,
        area_param,
        numbers_param,
        call_type_param,
    ]

    shared_filter_expr = (
        f"({squad_param.name} == 'All' || datum.squad == {squad_param.name})"
        f" && ("
        f"{game_type_param.name} == 'All'"
        f" || ({game_type_param.name} == 'League + Cup' && (datum.game_type == 'League' || datum.game_type == 'Cup'))"
        f" || ({game_type_param.name} == 'League only' && datum.game_type == 'League')"
        f" || datum.game_type == {game_type_param.name}"
        f")"
        f" && ({opposition_param.name} == 'All' || datum.opposition == {opposition_param.name})"
        f" && ({thrower_param.name} == 'All' || datum.thrower == {thrower_param.name})"
        f" && ({jumper_param.name} == 'All' || datum.jumper == {jumper_param.name})"
        f" && ({area_param.name} == 'All' || datum.area == {area_param.name})"
        f" && ({numbers_param.name} == 'All' || datum.numbers == {numbers_param.name})"
        f" && ({call_type_param.name} == 'All' || datum.call_type == {call_type_param.name})"
    )
    season_filter_expr = f"({season_param.name} == 'All' || datum.season == {season_param.name})"

    if panel == "breakdown":
        grouped = (
            alt.Chart(df)
            .add_params(*params)
            .transform_filter(shared_filter_expr)
            .transform_filter(season_filter_expr)
            .transform_aggregate(attempts="count()", won="sum(won)", groupby=[field])
            .transform_calculate(success_rate="datum.won / datum.attempts")
        )

        x_encoding = alt.X(
            f"{field}:N",
            title=field_label,
            sort=sort_order if sort_order is not None else "-y",
            axis=alt.Axis(labelAngle=-30),
        )

        chart = alt.layer(
            grouped.mark_bar(color="#7d96e8", opacity=0.55).encode(
                x=x_encoding,
                y=alt.Y("attempts:Q", title="Count", axis=alt.Axis(format=",.0f", orient="left")),
                tooltip=[
                    alt.Tooltip(f"{field}:N", title=field_label),
                    alt.Tooltip("won:Q", title="Won", format=",.0f"),
                    alt.Tooltip("attempts:Q", title="Attempts", format=",.0f"),
                    alt.Tooltip("success_rate:Q", title="Success Rate", format=".1%"),
                ],
            ),
            grouped.mark_line(point=True, color="#202946", strokeWidth=2.5).encode(
                x=x_encoding,
                y=alt.Y("success_rate:Q", title="Success Rate", axis=alt.Axis(format="%", orient="right"), scale=alt.Scale(domain=[0, 1])),
                tooltip=[
                    alt.Tooltip(f"{field}:N", title=field_label),
                    alt.Tooltip("won:Q", title="Won", format=",.0f"),
                    alt.Tooltip("attempts:Q", title="Attempts", format=",.0f"),
                    alt.Tooltip("success_rate:Q", title="Success Rate", format=".1%"),
                ],
            ),
        ).resolve_scale(y="independent").properties(
            width=alt.Step(width_map.get(breakdown, 40)),
            height=250,
            title=alt.Title(text=f"{field_label} Breakdown", subtitle="Usage count (bars) and success rate (line)"),
        )
    else:
        season_order = sorted(df["season"].unique().tolist())
        grouped = (
            alt.Chart(df)
            .add_params(*params)
            .transform_filter(shared_filter_expr)
            .transform_aggregate(attempts="count()", won="sum(won)", groupby=["season", field])
            .transform_joinaggregate(season_attempts="sum(attempts)", groupby=["season"])
            .transform_calculate(norm_count="datum.attempts / datum.season_attempts", success_rate="datum.won / datum.attempts")
        )

        chart = alt.layer(
            grouped.mark_bar(opacity=0.35).encode(
                x=alt.X("season:N", title="Season", sort=season_order),
                xOffset=alt.XOffset(f"{field}:N", sort=sort_order),
                y=alt.Y("norm_count:Q", title="Norm Count", axis=alt.Axis(format="%", orient="left"), scale=alt.Scale(domain=[0, 1])),
                color=alt.Color(f"{field}:N", title=field_label, sort=sort_order),
                tooltip=[
                    alt.Tooltip("season:N", title="Season"),
                    alt.Tooltip(f"{field}:N", title=field_label),
                    alt.Tooltip("won:Q", title="Won", format=",.0f"),
                    alt.Tooltip("attempts:Q", title="Attempts", format=",.0f"),
                    alt.Tooltip("norm_count:Q", title="Norm Count", format=".1%"),
                    alt.Tooltip("success_rate:Q", title="Success Rate", format=".1%"),
                ],
            ),
            grouped.mark_line(point=True, strokeWidth=2).encode(
                x=alt.X("season:N", title="Season", sort=season_order),
                y=alt.Y("success_rate:Q", title="Success Rate", axis=alt.Axis(format="%", orient="right"), scale=alt.Scale(domainMax=1, nice=True, zero=False)),
                color=alt.Color(f"{field}:N", title=field_label, sort=sort_order),
                detail=alt.Detail(f"{field}:N"),
                tooltip=[
                    alt.Tooltip("season:N", title="Season"),
                    alt.Tooltip(f"{field}:N", title=field_label),
                    alt.Tooltip("won:Q", title="Won", format=",.0f"),
                    alt.Tooltip("attempts:Q", title="Attempts", format=",.0f"),
                    alt.Tooltip("norm_count:Q", title="Norm Count", format=".1%"),
                    alt.Tooltip("success_rate:Q", title="Success Rate", format=".1%"),
                ],
            ),
        ).resolve_scale(y="independent").properties(
            width=430,
            height=260,
            title=alt.Title(text=f"{field_label} Trend", subtitle="Relative usage (bars) and success rate (line)"),
        )

    chart.save(output_file)
    return chart


def lineout_analysis_panel_chart_suite(db, output_dir="data/charts"):
    """Generate the legacy per-dimension lineout breakdown/trend chart family."""
    output_root = Path(output_dir)
    output_root.mkdir(parents=True, exist_ok=True)

    breakdowns = ["numbers", "area", "call", "thrower", "jumper"]
    charts = {}
    for breakdown in breakdowns:
        for panel in ("breakdown", "trend"):
            output_file = output_root / f"lineout_{panel}_{breakdown}.json"
            chart = lineout_analysis_panel_chart(
                db,
                breakdown=breakdown,
                panel=panel,
                output_file=str(output_file),
                bind_params=False,
            )
            if chart is not None:
                charts[(breakdown, panel)] = chart

    return charts


def _build_mt_shared_parameters(ordered_seasons):
    """Build shared Altair parameters and selections for match trends charts.
    
    Args:
        ordered_seasons: List of seasons in order
        
    Returns dict with: mt_squad, mt_season, mt_game_type, mt_metrics, hover, season_hover
    """
    latest_season = ordered_seasons[-1] if ordered_seasons else "2025/26"
    default_metrics = [
        "points_difference",
        "retained_starters",
        "avg_squad_apps",
        "lineout_success_pct",
        "points_per_entry",
    ]
    
    return {
        "mt_squad": alt.param(name="mtSquad", value="1st"),
        "mt_season": alt.param(name="mtSeason", value=latest_season),
        "mt_game_type": alt.param(name="mtGameType", value="League + Cup"),
        "mt_metrics": alt.param(name="mtMetrics", value=default_metrics),
        "hover": alt.selection_point(name="mtHover", nearest=True, on="pointerover", fields=["game_id"], empty=False, clear="pointerout"),
        "season_hover": alt.selection_point(name="mtSeasonHover", nearest=True, on="pointerover", fields=["season"], empty=False, clear="pointerout"),
        "latest_season": latest_season,
    }


def _build_mt_metric_domains():
    """Build hard-coded domain ranges for match trend metrics."""
    return {
        "points_for_against": [0, 55],
        "points_difference": [-35, 35],
        "total_match_points": [0, 105],
        "retained_starters": [0, 15],
        "avg_squad_apps": [0, 50],
        "lineouts_taken": [0, 25],
        "lineouts_won": [0, 20],
        "lineout_turnovers": [0, 10],
        "lineout_success_pct": [20, 100],
        "lineout_success_diff_pct": [-60, 60],
        "scrums_taken": [0, 20],
        "scrums_won": [0, 15],
        "scrum_turnovers": [0, 10],
        "scrum_success_pct": [20, 100],
        "scrum_success_diff_pct": [-60, 60],
        "entries_22m": [0, 30],
        "entries_22m_diff": [-15, 15],
        "points_per_entry": [0, 4],
        "points_per_entry_diff": [-2, 2],
        "try_efficiency_pct": [0, 100],
        "try_efficiency_diff_pct": [-100, 100],
    }


def _build_mt_game_type_filter(mt_game_type_param):
    """Build game type filter expression for match trends."""
    return (
        f"("
        f"{mt_game_type_param.name} == 'All'"
        f" || ({mt_game_type_param.name} == 'League + Cup' && (datum.game_type == 'League' || datum.game_type == 'Cup'))"
        f" || ({mt_game_type_param.name} == 'League only' && datum.game_type == 'League')"
        f" || datum.game_type == {mt_game_type_param.name}"
        f")"
    )


def season_match_metric_trends_chart(db, output_file="data/charts/season_match_metric_trends.json", bind_params=False):
    """Export a faceted per-game metric trend chart for a selected squad and season.

    The exported spec carries a long-form dataset so the frontend can drive:
    - squad filtering via `mtSquad`
    - season filtering via `mtSeason`
    - game-type filtering via `mtGameType`
    - metric multi-select via `mtMetrics`
    """

    del bind_params

    def _season_sort_key(value):
        text = str(value or "")
        head = text[:4]
        return int(head) if head.isdigit() else -1

    def _clean_opposition_name(value):
        text = str(value or "").strip()
        if not text:
            return "Unknown"
        text = re.sub(r"\s+(?:I{1,6}|[1-6](?:st|nd|rd|th)?|A|B)(?:\s+XV)?$", "", text).strip()
        return text or "Unknown"

    def _safe_rate(numerator, denominator, multiplier=1.0):
        if pd.isna(numerator) or pd.isna(denominator) or float(denominator) <= 0:
            return None
        return (float(numerator) / float(denominator)) * multiplier

    def _format_metric_value(value, value_format):
        if pd.isna(value):
            return "-"
        numeric_value = float(value)
        if value_format == "int":
            return f"{numeric_value:.0f}"
        if value_format == "signed_int":
            return f"{numeric_value:+.0f}"
        if value_format == "float1":
            return f"{numeric_value:.1f}"
        if value_format == "float2":
            return f"{numeric_value:.2f}"
        if value_format == "percent1":
            return f"{numeric_value:.1f}%"
        if value_format == "signed_percent1":
            return f"{numeric_value:+.1f}%"
        return f"{numeric_value}"

    def _safe_difference(minuend, subtrahend):
        if pd.isna(minuend) or pd.isna(subtrahend):
            return None
        return float(minuend) - float(subtrahend)

    base_df = db.con.execute(
        """
        WITH appearance_avg AS (
            SELECT
                game_id,
                AVG(club_appearance_number)::DOUBLE AS avg_squad_club_apps,
                AVG(first_xv_appearance_number)::DOUBLE AS avg_squad_first_xv_apps,
                COUNT(*)::DOUBLE AS squad_size
            FROM player_appearances
            WHERE game_id IS NOT NULL
              AND COALESCE(is_backfill, FALSE) = FALSE
            GROUP BY game_id
        )
        SELECT
            g.game_id,
            g.date,
            g.squad,
            g.season,
            COALESCE(g.game_type, 'Unknown') AS game_type,
            g.opposition,
            COALESCE(g.home_away, '?') AS home_away,
            COALESCE(g.result, '?') AS result,
            g.score_for::DOUBLE AS score_for,
            g.score_against::DOUBLE AS score_against,
            eg.lineouts_total::DOUBLE AS egrfc_lineouts_taken,
            eg.lineouts_won::DOUBLE AS egrfc_lineouts_won,
            opp.lineouts_total::DOUBLE AS opposition_lineouts_taken,
            opp.lineouts_won::DOUBLE AS opposition_lineouts_won,
            eg.scrums_total::DOUBLE AS egrfc_scrums_taken,
            eg.scrums_won::DOUBLE AS egrfc_scrums_won,
            opp.scrums_total::DOUBLE AS opposition_scrums_taken,
            opp.scrums_won::DOUBLE AS opposition_scrums_won,
            rz_eg.entries_22m::DOUBLE AS egrfc_entries_22m,
            rz_eg.points_per_entry::DOUBLE AS egrfc_points_per_entry,
            rz_eg.tries_per_entry::DOUBLE AS egrfc_try_efficiency,
            rz_opp.entries_22m::DOUBLE AS opposition_entries_22m,
            rz_opp.points_per_entry::DOUBLE AS opposition_points_per_entry,
            rz_opp.tries_per_entry::DOUBLE AS opposition_try_efficiency,
            appearance_avg.avg_squad_club_apps,
            appearance_avg.avg_squad_first_xv_apps
        FROM games g
        LEFT JOIN set_piece eg
            ON eg.game_id = g.game_id
           AND eg.team = 'EGRFC'
        LEFT JOIN set_piece opp
            ON opp.game_id = g.game_id
           AND opp.team = 'Opposition'
        LEFT JOIN v_red_zone rz_eg
            ON rz_eg.game_id = g.game_id
           AND rz_eg.team = 'EGRFC'
        LEFT JOIN v_red_zone rz_opp
            ON rz_opp.game_id = g.game_id
           AND rz_opp.team = 'Opposition'
        LEFT JOIN appearance_avg
            ON appearance_avg.game_id = g.game_id
        WHERE g.season IS NOT NULL
        ORDER BY g.squad, g.season, g.date, g.game_id
        """
    ).df()

    if base_df.empty:
        print("Skipping season_match_metric_trends_chart: no games available.")
        return None

    for column in ["game_id", "squad", "season", "game_type", "opposition", "home_away", "result"]:
        base_df[column] = base_df[column].fillna("Unknown").astype(str)

    base_df["date"] = pd.to_datetime(base_df["date"], errors="coerce")
    base_df["opposition_short"] = base_df["opposition"].apply(_clean_opposition_name)
    base_df["fixture_label"] = base_df["opposition_short"] + " (" + base_df["home_away"] + ")"
    base_df["scoreline"] = (
        base_df["score_for"].fillna(0).astype(int).astype(str)
        + " - "
        + base_df["score_against"].fillna(0).astype(int).astype(str)
    )

    base_df = base_df.sort_values(["squad", "season", "date", "game_id"], kind="stable").reset_index(drop=True)
    base_df["game_sort"] = base_df.groupby(["squad", "season"]).cumcount() + 1

    starters_df = db.con.execute(
        """
        SELECT
            pa.game_id,
            pa.player,
            pa.squad,
            pa.unit,
            g.season,
            g.date
        FROM player_appearances pa
        JOIN games g
            ON g.game_id = pa.game_id
        WHERE pa.is_starter = TRUE
          AND pa.game_id IS NOT NULL
          AND COALESCE(pa.is_backfill, FALSE) = FALSE
          AND g.season IS NOT NULL
        ORDER BY pa.squad, g.season, g.date, pa.game_id, pa.player
        """
    ).df()

    retained_maps = {
        "Total": {},
        "Forwards": {},
        "Backs": {},
    }
    if not starters_df.empty:
        starters_df["date"] = pd.to_datetime(starters_df["date"], errors="coerce")
        grouped_rows = []
        for (squad, season, game_id, date), group in starters_df.groupby(["squad", "season", "game_id", "date"], sort=False):
            group = group.copy()
            grouped_rows.append(
                {
                    "squad": squad,
                    "season": season,
                    "game_id": game_id,
                    "date": date,
                    "players_total": set(group["player"].dropna().astype(str)),
                    "players_forwards": set(group.loc[group["unit"] == "Forwards", "player"].dropna().astype(str)),
                    "players_backs": set(group.loc[group["unit"] == "Backs", "player"].dropna().astype(str)),
                }
            )

        grouped_starters = pd.DataFrame(grouped_rows).sort_values(["squad", "season", "date", "game_id"], kind="stable")

        for (_, _), group in grouped_starters.groupby(["squad", "season"], sort=False):
            previous_sets = None
            for row in group.itertuples(index=False):
                current_sets = {
                    "Total": row.players_total,
                    "Forwards": row.players_forwards,
                    "Backs": row.players_backs,
                }
                for unit, players in current_sets.items():
                    retained_maps[unit][row.game_id] = None if previous_sets is None else float(len(previous_sets[unit] & players))
                previous_sets = current_sets

    base_df["retained_total_starters"] = base_df["game_id"].map(retained_maps["Total"])
    base_df["retained_forwards_starters"] = base_df["game_id"].map(retained_maps["Forwards"])
    base_df["retained_backs_starters"] = base_df["game_id"].map(retained_maps["Backs"])
    base_df["points_difference"] = base_df["score_for"] - base_df["score_against"]
    base_df["total_match_points"] = base_df["score_for"] + base_df["score_against"]
    base_df["egrfc_lineout_turnovers"] = base_df.apply(lambda row: _safe_difference(row["opposition_lineouts_taken"], row["opposition_lineouts_won"]), axis=1)
    base_df["opposition_lineout_turnovers"] = base_df.apply(lambda row: _safe_difference(row["egrfc_lineouts_taken"], row["egrfc_lineouts_won"]), axis=1)
    base_df["egrfc_scrum_turnovers"] = base_df.apply(lambda row: _safe_difference(row["opposition_scrums_taken"], row["opposition_scrums_won"]), axis=1)
    base_df["opposition_scrum_turnovers"] = base_df.apply(lambda row: _safe_difference(row["egrfc_scrums_taken"], row["egrfc_scrums_won"]), axis=1)

    base_df["egrfc_lineout_success_pct"] = base_df.apply(
        lambda row: _safe_rate(row["egrfc_lineouts_won"], row["egrfc_lineouts_taken"], 100.0),
        axis=1,
    )
    base_df["opposition_lineout_success_pct"] = base_df.apply(
        lambda row: _safe_rate(row["opposition_lineouts_won"], row["opposition_lineouts_taken"], 100.0),
        axis=1,
    )
    base_df["lineout_success_diff_pct"] = base_df["egrfc_lineout_success_pct"] - base_df["opposition_lineout_success_pct"]

    base_df["egrfc_scrum_success_pct"] = base_df.apply(
        lambda row: _safe_rate(row["egrfc_scrums_won"], row["egrfc_scrums_taken"], 100.0),
        axis=1,
    )
    base_df["opposition_scrum_success_pct"] = base_df.apply(
        lambda row: _safe_rate(row["opposition_scrums_won"], row["opposition_scrums_taken"], 100.0),
        axis=1,
    )
    base_df["scrum_success_diff_pct"] = base_df["egrfc_scrum_success_pct"] - base_df["opposition_scrum_success_pct"]

    base_df["egrfc_try_efficiency_pct"] = base_df["egrfc_try_efficiency"] * 100.0
    base_df["opposition_try_efficiency_pct"] = base_df["opposition_try_efficiency"] * 100.0
    base_df["entries_22m_diff"] = base_df["egrfc_entries_22m"] - base_df["opposition_entries_22m"]
    base_df["points_per_entry_diff"] = base_df["egrfc_points_per_entry"] - base_df["opposition_points_per_entry"]
    base_df["try_efficiency_diff_pct"] = base_df["egrfc_try_efficiency_pct"] - base_df["opposition_try_efficiency_pct"]

    facet_definitions = [
        {
            "facet_key": "points_for_against",
            "facet_label": "Points For / Against",
            "facet_group": "Results",
            "value_format": "int",
            "series": [
                ("egrfc", "EGRFC", "#202946", "solid", lambda row: row.score_for),
                ("opposition", "Opposition", "#991515", "solid", lambda row: row.score_against),
            ],
        },
        {
            "facet_key": "points_difference",
            "facet_label": "Points Difference",
            "facet_group": "Results",
            "value_format": "signed_int",
            "series": [
                ("points_difference", "Difference", "#111111", "solid", lambda row: row.points_difference),
            ],
        },
        {
            "facet_key": "total_match_points",
            "facet_label": "Total Match Points",
            "facet_group": "Results",
            "value_format": "int",
            "series": [
                ("total_match_points", "Total", "#111111", "solid", lambda row: row.total_match_points),
            ],
        },
        {
            "facet_key": "retained_starters",
            "facet_label": "Retained Starters",
            "facet_group": "Continuity",
            "value_format": "int",
            "series": [
                ("retained_total", "Total", "#111111", "solid", lambda row: row.retained_total_starters),
                ("retained_forwards", "Forwards", "#202946", "dash", lambda row: row.retained_forwards_starters),
                ("retained_backs", "Backs", "#7d96e8", "dot", lambda row: row.retained_backs_starters),
            ],
        },
        {
            "facet_key": "avg_squad_apps",
            "facet_label": "Average Player Experience",
            "facet_group": "Experience",
            "value_format": "float1",
            "series": [
                ("club_apps", "Total Apps", "#111111", "solid", lambda row: row.avg_squad_club_apps),
                ("first_xv_apps", "1st XV Apps", "#202946", "dash", lambda row: row.avg_squad_first_xv_apps),
            ],
        },
        {
            "facet_key": "lineouts_taken",
            "facet_label": "Lineouts Taken",
            "facet_group": "Lineout",
            "value_format": "int",
            "series": [
                ("egrfc_lineouts_taken", "EGRFC", "#202946", "solid", lambda row: row.egrfc_lineouts_taken),
                ("opposition_lineouts_taken", "Opposition", "#991515", "solid", lambda row: row.opposition_lineouts_taken),
            ],
        },
        {
            "facet_key": "lineouts_won",
            "facet_label": "Lineouts Won",
            "facet_group": "Lineout",
            "value_format": "int",
            "series": [
                ("egrfc_lineouts_won", "EGRFC", "#202946", "solid", lambda row: row.egrfc_lineouts_won),
                ("opposition_lineouts_won", "Opposition", "#991515", "solid", lambda row: row.opposition_lineouts_won),
            ],
        },
        {
            "facet_key": "lineout_turnovers",
            "facet_label": "Lineout Turnovers",
            "facet_group": "Lineout",
            "value_format": "int",
            "series": [
                ("egrfc_lineout_turnovers", "EGRFC", "#202946", "solid", lambda row: row.egrfc_lineout_turnovers),
                ("opposition_lineout_turnovers", "Opposition", "#991515", "solid", lambda row: row.opposition_lineout_turnovers),
            ],
        },
        {
            "facet_key": "lineout_success_pct",
            "facet_label": "Lineout Success %",
            "facet_group": "Lineout",
            "value_format": "percent1",
            "series": [
                ("egrfc_lineout_success_pct", "EGRFC", "#202946", "solid", lambda row: row.egrfc_lineout_success_pct),
                ("opposition_lineout_success_pct", "Opposition", "#991515", "solid", lambda row: row.opposition_lineout_success_pct),
            ],
        },
        {
            "facet_key": "lineout_success_diff_pct",
            "facet_label": "Lineout Success Diff (pp)",
            "facet_group": "Lineout",
            "value_format": "signed_percent1",
            "series": [
                ("lineout_success_diff_pct", "Difference", "#111111", "solid", lambda row: row.lineout_success_diff_pct),
            ],
        },
        {
            "facet_key": "scrums_taken",
            "facet_label": "Scrums Taken",
            "facet_group": "Scrum",
            "value_format": "int",
            "series": [
                ("egrfc_scrums_taken", "EGRFC", "#202946", "solid", lambda row: row.egrfc_scrums_taken),
                ("opposition_scrums_taken", "Opposition", "#991515", "solid", lambda row: row.opposition_scrums_taken),
            ],
        },
        {
            "facet_key": "scrums_won",
            "facet_label": "Scrums Won",
            "facet_group": "Scrum",
            "value_format": "int",
            "series": [
                ("egrfc_scrums_won", "EGRFC", "#202946", "solid", lambda row: row.egrfc_scrums_won),
                ("opposition_scrums_won", "Opposition", "#991515", "solid", lambda row: row.opposition_scrums_won),
            ],
        },
        {
            "facet_key": "scrum_turnovers",
            "facet_label": "Scrum Turnovers",
            "facet_group": "Scrum",
            "value_format": "int",
            "series": [
                ("egrfc_scrum_turnovers", "EGRFC", "#202946", "solid", lambda row: row.egrfc_scrum_turnovers),
                ("opposition_scrum_turnovers", "Opposition", "#991515", "solid", lambda row: row.opposition_scrum_turnovers),
            ],
        },
        {
            "facet_key": "scrum_success_pct",
            "facet_label": "Scrum Success %",
            "facet_group": "Scrum",
            "value_format": "percent1",
            "series": [
                ("egrfc_scrum_success_pct", "EGRFC", "#202946", "solid", lambda row: row.egrfc_scrum_success_pct),
                ("opposition_scrum_success_pct", "Opposition", "#991515", "solid", lambda row: row.opposition_scrum_success_pct),
            ],
        },
        {
            "facet_key": "scrum_success_diff_pct",
            "facet_label": "Scrum Success Diff (pp)",
            "facet_group": "Scrum",
            "value_format": "signed_percent1",
            "series": [
                ("scrum_success_diff_pct", "Difference", "#111111", "solid", lambda row: row.scrum_success_diff_pct),
            ],
        },
        {
            "facet_key": "entries_22m",
            "facet_label": "22m Entries",
            "facet_group": "22m",
            "value_format": "int",
            "series": [
                ("egrfc_entries_22m", "EGRFC", "#202946", "solid", lambda row: row.egrfc_entries_22m),
                ("opposition_entries_22m", "Opposition", "#991515", "solid", lambda row: row.opposition_entries_22m),
            ],
        },
        {
            "facet_key": "entries_22m_diff",
            "facet_label": "22m Entries Diff",
            "facet_group": "22m",
            "value_format": "signed_int",
            "series": [
                ("entries_22m_diff", "Difference", "#111111", "solid", lambda row: row.entries_22m_diff),
            ],
        },
        {
            "facet_key": "points_per_entry",
            "facet_label": "Points per 22m Entry",
            "facet_group": "22m",
            "value_format": "float2",
            "series": [
                ("egrfc_points_per_entry", "EGRFC", "#202946", "solid", lambda row: row.egrfc_points_per_entry),
                ("opposition_points_per_entry", "Opposition", "#991515", "solid", lambda row: row.opposition_points_per_entry),
            ],
        },
        {
            "facet_key": "points_per_entry_diff",
            "facet_label": "Points / Entry Diff",
            "facet_group": "22m",
            "value_format": "float2",
            "series": [
                ("points_per_entry_diff", "Difference", "#111111", "solid", lambda row: row.points_per_entry_diff),
            ],
        },
        {
            "facet_key": "try_efficiency_pct",
            "facet_label": "Try Efficiency %",
            "facet_group": "22m",
            "value_format": "percent1",
            "series": [
                ("egrfc_try_efficiency_pct", "EGRFC", "#202946", "solid", lambda row: row.egrfc_try_efficiency_pct),
                ("opposition_try_efficiency_pct", "Opposition", "#991515", "solid", lambda row: row.opposition_try_efficiency_pct),
            ],
        },
        {
            "facet_key": "try_efficiency_diff_pct",
            "facet_label": "Try Efficiency Diff (pp)",
            "facet_group": "22m",
            "value_format": "signed_percent1",
            "series": [
                ("try_efficiency_diff_pct", "Difference", "#111111", "solid", lambda row: row.try_efficiency_diff_pct),
            ],
        },
    ]

    long_records = []
    for facet_order, facet in enumerate(facet_definitions, start=1):
        for series_order, (series_key, series_label, series_color, series_dash, accessor) in enumerate(facet["series"], start=1):
            for row in base_df.itertuples(index=False):
                metric_value = accessor(row)
                if pd.isna(metric_value):
                    continue
                long_records.append(
                    {
                        "game_id": row.game_id,
                        "date": row.date.strftime("%Y-%m-%d") if not pd.isna(row.date) else "Unknown",
                        "season": row.season,
                        "squad": row.squad,
                        "game_type": row.game_type,
                        "game_sort": int(row.game_sort),
                        "game_axis_label": row.fixture_label,
                        "fixture_label": row.fixture_label,
                        "opposition": row.opposition,
                        "home_away": row.home_away,
                        "result": row.result,
                        "scoreline": row.scoreline,
                        "facet_key": facet["facet_key"],
                        "facet_label": facet["facet_label"],
                        "facet_group": facet["facet_group"],
                        "facet_order": facet_order,
                        "series_key": series_key,
                        "series_label": series_label,
                        "series_order": series_order,
                        "series_color": series_color,
                        "series_dash": series_dash,
                        "metric_value": float(metric_value),
                        "metric_value_text": _format_metric_value(metric_value, facet["value_format"]),
                        "metric_format": facet["value_format"],
                    }
                )

    long_df = pd.DataFrame(long_records)
    if long_df.empty:
        print("Skipping season_match_metric_trends_chart: no metric rows available.")
        return None

    zero_crossing = (
        long_df.groupby(["squad", "season", "facet_key"], as_index=False)["metric_value"]
        .agg(metric_min="min", metric_max="max")
    )
    zero_crossing["has_zero_line"] = (
        (zero_crossing["metric_min"] <= 0.0) & (zero_crossing["metric_max"] >= 0.0)
    )
    long_df = long_df.merge(
        zero_crossing[["squad", "season", "facet_key", "has_zero_line"]],
        on=["squad", "season", "facet_key"],
        how="left",
    )
    long_df["has_zero_line"] = long_df["has_zero_line"].fillna(False)
    long_df["zero_reference"] = 0.0

    ordered_seasons = sorted(long_df["season"].dropna().unique().tolist(), key=_season_sort_key)
    
    # Build shared parameters using helper
    params = _build_mt_shared_parameters(ordered_seasons)
    mt_squad = params["mt_squad"]
    mt_season = params["mt_season"]
    mt_game_type = params["mt_game_type"]
    mt_metrics = params["mt_metrics"]
    hover = params["hover"]
    season_hover = params["season_hover"]
    latest_season = params["latest_season"]

    game_type_filter_expr = _build_mt_game_type_filter(mt_game_type)

    filter_expr = (
        f"datum.squad == {mt_squad.name}"
        f" && datum.season == {mt_season.name}"
        f" && indexof({mt_metrics.name}, datum.facet_key) >= 0"
        f" && {game_type_filter_expr}"
    )

    aggregate_filter_expr = (
        f"datum.squad == {mt_squad.name}"
        f" && indexof({mt_metrics.name}, datum.facet_key) >= 0"
        f" && {game_type_filter_expr}"
    )

    # Build game_id → fixture label mapping for axis labelExpr so that
    # game_id:O is used as the x key (guaranteeing uniqueness when the same
    # fixture appears twice in a season) while the tick labels still show the
    # human-readable fixture name.
    _label_map_entries = ", ".join(
        f'"{gid}": "{lbl.replace(chr(34), chr(39))}"'
        for gid, lbl in base_df.drop_duplicates(subset=["game_id"])[["game_id", "fixture_label"]].itertuples(index=False)
    )
    _label_expr = "{" + _label_map_entries + "}[datum.value] || datum.value"

    bottom_x_encoding = alt.X(
        "game_id:O",
        sort=alt.SortField(field="game_sort", order="ascending"),
        title=None,
        axis=alt.Axis(orient="bottom", labelAngle=-40, labelAlign="right", labelLimit=120, ticks=True, domain=True, labelExpr=_label_expr),
    )
    top_x_encoding = alt.X(
        "game_id:O",
        sort=alt.SortField(field="game_sort", order="ascending"),
        title=None,
        axis=alt.Axis(
            orient="top",
            labelAngle=-40,
            labelAlign="left",
            labelLimit=120,
            ticks=True,
            domain=True,
            offset=10,
            labelExpr=_label_expr,
        ),
    )
    plot_x_encoding = alt.X(
        "game_id:O",
        sort=alt.SortField(field="game_sort", order="ascending"),
        title=None,
        axis=None,
    )
    plot_y_encoding = alt.Y(
        "metric_value:Q",
        title="Value",
        scale=alt.Scale(zero=True, nice=True),
        axis=alt.Axis(
            grid=True,  
            gridColor="#9ca3af",
            gridOpacity=0.35,
            gridWidth=0.7,
            tickCount=3,
            domain=True,
            domainColor="#6b7280",
            domainOpacity=0.35,
            ticks=True,
            tickColor="#6b7280",
            tickOpacity=0.35,
            tickSize=3,
            labelLimit=70,
            labelFontSize=11,
            titleFontSize=12,
            titlePadding=8,
        ),
    )

    tooltip = [
        alt.Tooltip("fixture_label:N", title="Fixture"),
        alt.Tooltip("date:N", title="Date"),
        alt.Tooltip("scoreline:N", title="Score"),
        alt.Tooltip("result:N", title="Result"),
        alt.Tooltip("facet_label:N", title="Metric"),
        alt.Tooltip("series_label:N", title="Series"),
        alt.Tooltip("metric_value_text:N", title="Value"),
    ]

    root_base = (
        alt.Chart(long_df)
        .add_params(mt_squad, mt_season, mt_game_type, mt_metrics, hover, season_hover)
    )

    base = (
        root_base
        .transform_filter(filter_expr)
    )

    aggregate_base = (
        root_base
        .transform_filter(aggregate_filter_expr)
    )

    selectors = base.mark_point(opacity=0, size=160).encode(
        x=plot_x_encoding,
        y=plot_y_encoding,
        tooltip=tooltip,
    )

    top_axis = base.mark_point(opacity=0, size=1).encode(
        x=top_x_encoding,
        y=alt.Y("metric_value:Q", title=None),
    )

    bottom_axis = base.mark_point(opacity=0, size=1).encode(
        x=bottom_x_encoding,
        y=alt.Y("metric_value:Q", title=None),
    )

    y_axis_layer = base.mark_point(opacity=0, size=1).encode(
        x=alt.X("game_id:O", sort=alt.SortField(field="game_sort", order="ascending"), title=None, axis=None),
        y=plot_y_encoding,
    )

    rule = base.transform_filter(hover).mark_rule(color="#6b7280", strokeDash=[4, 4], opacity=0.8).encode(
        x=plot_x_encoding,
    )

    zero_rule = (
        base.transform_filter("datum.has_zero_line")
        .mark_rule(color="#111111", strokeWidth=2.0, opacity=0.85)
        .encode(y=alt.Y("zero_reference:Q"))
    )

    line = base.mark_line(strokeWidth=2.5).encode(
        x=plot_x_encoding,
        y=plot_y_encoding,
        color=alt.Color("series_color:N", scale=None, legend=None),
        strokeDash=alt.StrokeDash("series_dash:N", scale=alt.Scale(domain=["solid", "dash", "dot"], range=[[1, 0], [8, 4], [2, 4]]), legend=None),
        detail=alt.Detail("series_key:N"),
    )

    points = base.mark_point(filled=True, size=52, opacity=0.9, stroke="white", strokeWidth=1.4).encode(
        x=plot_x_encoding,
        y=plot_y_encoding,
        color=alt.Color("series_color:N", scale=None, legend=None),
        tooltip=tooltip,
    )

    highlighted = base.transform_filter(hover).mark_point(filled=True, size=180, stroke="white", strokeWidth=2.4).encode(
        x=plot_x_encoding,
        y=plot_y_encoding,
        color=alt.Color("series_color:N", scale=None, legend=None),
        tooltip=tooltip,
    )

    text_labels = base.mark_text(
        dx=8,
        dy=-10,
        align="left",
        baseline="bottom",
        fontSize=10,
        opacity=0.1,
    ).encode(
        x=plot_x_encoding,
        y=plot_y_encoding,
        text=alt.Text("metric_value_text:N"),
        color=alt.Color("series_color:N", scale=None, legend=None),
    )

    highlighted_text = base.transform_filter(hover).mark_text(dx=8, dy=-10, align="left", baseline="bottom", fontSize=11, fontWeight="bold").encode(
        x=plot_x_encoding,
        y=plot_y_encoding,
        text=alt.Text("metric_value_text:N"),
        color=alt.Color("series_color:N", scale=None, legend=None),
    )

    row_facet = alt.Row(
        "facet_label:N",
        sort=alt.SortField(field="facet_order", order="ascending"),
        title=None,
        header=alt.Header(
            labelOrient="top",
            labelAnchor="start",
            labelFontSize=14,
            labelLimit=260,
            labelPadding=-5,
        )
    )

    game_trend_chart = (
        alt.layer(y_axis_layer, top_axis, bottom_axis, zero_rule, rule, line, points, text_labels, highlighted, highlighted_text, selectors)
        .properties(
            width=alt.Step(35),
            height=100,
        )
        .facet(
            row=row_facet,
        )
        .resolve_scale(y="independent")
    )

    # Hard-coded domains per metric for consistency with main chart
    metric_domains = _build_mt_metric_domains()

    # Build domain lookup case statement
    domain_min_cases = "".join(
        f"datum.facet_key === '{fk}' ? {domain[0]} : "
        for fk, domain in metric_domains.items()
    ) + "0"
    
    domain_max_cases = "".join(
        f"datum.facet_key === '{fk}' ? {domain[1]} : "
        for fk, domain in metric_domains.items()
    ) + "100"

    aggregate_season_stats = aggregate_base.transform_aggregate(
        season_min="min(metric_value)",
        season_max="max(metric_value)",
        season_avg="mean(metric_value)",
        groupby=[
            "season",
            "facet_key",
            "facet_label",
            "facet_order",
            "series_key",
            "series_label",
            "series_order",
            "series_color",
            "series_dash",
            "has_zero_line",
        ],
    ).transform_calculate(
        is_selected=f"datum.season == {mt_season.name}",
        domain_min=domain_min_cases,
        domain_max=domain_max_cases,
        zero_reference="0",
    )

    agg_x_axis = alt.X(
        "season:N",
        sort=ordered_seasons,
        title=None,
        axis=alt.Axis(labels=True, ticks=True, domain=True, labelAngle=-40, labelAlign="right", labelLimit=70, labelFontSize=11),
    )

    agg_x_plot = alt.X(
        "season:N",
        sort=ordered_seasons,
        title=None,
        axis=None,
    )

    agg_y = alt.Y(
        "season_avg:Q",
        title="Value",
        axis=alt.Axis(
            orient="left",
            grid=True,
            gridColor="#9ca3af",
            gridOpacity=0.35,
            gridWidth=0.7,
            tickCount=3,
            domain=True,
            domainColor="#6b7280",
            domainOpacity=0.35,
            ticks=True,
            tickColor="#6b7280",
            tickOpacity=0.35,
            tickSize=3,
            labelLimit=70,
            labelFontSize=11,
            titleFontSize=12,
            titlePadding=8,
        ),
        scale=alt.Scale(zero=True, nice=True),
    )

    season_band = aggregate_season_stats.copy().mark_area(opacity=0.16).encode(
        x=agg_x_plot,
        y=alt.Y("season_min:Q", title=None),
        y2="season_max:Q",
        color=alt.Color("series_color:N", scale=None, legend=None),
        detail=alt.Detail("series_key:N"),
        tooltip=[
            alt.Tooltip("season:N", title="Season"),
            alt.Tooltip("facet_label:N", title="Metric"),
            alt.Tooltip("series_label:N", title="Series"),
            alt.Tooltip("season_min:Q", title="Season Min", format=".2f"),
            alt.Tooltip("season_avg:Q", title="Season Avg", format=".2f"),
            alt.Tooltip("season_max:Q", title="Season Max", format=".2f"),
        ],
    )

    season_avg_line = aggregate_season_stats.copy().mark_line(strokeWidth=2.2).encode(
        x=agg_x_axis,
        y=agg_y,
        color=alt.Color("series_color:N", scale=None, legend=None),
        strokeDash=alt.StrokeDash(
            "series_dash:N",
            scale=alt.Scale(domain=["solid", "dash", "dot"], range=[[1, 0], [8, 4], [2, 4]]),
            legend=None,
        ),
        detail=alt.Detail("series_key:N"),
    )

    season_avg_points = aggregate_season_stats.copy().mark_point(filled=True, size=36, stroke="white", strokeWidth=1.0).encode(
        x=agg_x_plot,
        y=agg_y,
        color=alt.Color("series_color:N", scale=None, legend=None),
        detail=alt.Detail("series_key:N"),
        tooltip=[
            alt.Tooltip("season:N", title="Season"),
            alt.Tooltip("facet_label:N", title="Metric"),
            alt.Tooltip("series_label:N", title="Series"),
            alt.Tooltip("season_min:Q", title="Season Min", format=".2f"),
            alt.Tooltip("season_avg:Q", title="Season Avg", format=".2f"),
            alt.Tooltip("season_max:Q", title="Season Max", format=".2f"),
        ],
    )

    season_text_labels = aggregate_season_stats.copy().mark_text(
        dx=6,
        dy=-8,
        align="left",
        baseline="bottom",
        fontSize=10,
        opacity=0.1,
    ).encode(
        x=agg_x_plot,
        y=agg_y,
        text=alt.Text("season_avg:Q", format=".2f"),
        color=alt.Color("series_color:N", scale=None, legend=None),
        detail=alt.Detail("series_key:N"),
    )

    season_selected_point = aggregate_season_stats.copy().transform_filter("datum.is_selected").mark_point(
        filled=True,
        size=120,
        stroke="#7d96e8",
        strokeWidth=2.2,
    ).encode(
        x=agg_x_plot,
        y=agg_y,
        color=alt.Color("series_color:N", scale=None, legend=None),
        detail=alt.Detail("series_key:N"),
    )

    season_hover_rule = aggregate_season_stats.copy().transform_filter(season_hover).mark_rule(
        color="#6b7280",
        strokeDash=[4, 4],
        opacity=0.8,
    ).encode(
        x=agg_x_plot,
    )

    season_hover_points = aggregate_season_stats.copy().transform_filter(season_hover).mark_point(
        filled=True,
        size=180,
        stroke="white",
        strokeWidth=2.4,
    ).encode(
        x=agg_x_plot,
        y=agg_y,
        color=alt.Color("series_color:N", scale=None, legend=None),
        detail=alt.Detail("series_key:N"),
        tooltip=[
            alt.Tooltip("season:N", title="Season"),
            alt.Tooltip("facet_label:N", title="Metric"),
            alt.Tooltip("series_label:N", title="Series"),
            alt.Tooltip("season_min:Q", title="Season Min", format=".2f"),
            alt.Tooltip("season_avg:Q", title="Season Avg", format=".2f"),
            alt.Tooltip("season_max:Q", title="Season Max", format=".2f"),
        ],
    )

    season_hover_text = aggregate_season_stats.copy().transform_filter(season_hover).mark_text(
        dx=6,
        dy=-8,
        align="left",
        baseline="bottom",
        fontSize=11,
        fontWeight="bold",
    ).encode(
        x=agg_x_plot,
        y=agg_y,
        text=alt.Text("season_avg:Q", format=".2f"),
        color=alt.Color("series_color:N", scale=None, legend=None),
        detail=alt.Detail("series_key:N"),
    )

    agg_zero_rule = (
        aggregate_season_stats.copy()
        .transform_filter("datum.has_zero_line")
        .mark_rule(color="#111111", strokeWidth=2.0, opacity=0.85)
        .encode(y=alt.Y("zero_reference:Q"))
    )

    # Top and bottom x-axes for seasonal chart (matching game_trend_chart pattern)
    agg_top_axis = aggregate_season_stats.copy().mark_point(opacity=0, size=1).encode(
        x=alt.X(
            "season:N",
            sort=ordered_seasons,
            title=None,
            axis=alt.Axis(
                orient="top",
                labels=True,
                ticks=True,
                domain=True,
                labelAngle=-40,
                labelAlign="left",
                labelLimit=70,
                labelFontSize=11,
                offset=10,
            ),
        ),
        y=alt.Y("season_avg:Q", title=None),
    )

    agg_bottom_axis = aggregate_season_stats.copy().mark_point(opacity=0, size=1).encode(
        x=alt.X(
            "season:N",
            sort=ordered_seasons,
            title=None,
            axis=alt.Axis(
                orient="bottom",
                labels=True,
                ticks=True,
                domain=True,
                labelAngle=-40,
                labelAlign="right",
                labelLimit=70,
                labelFontSize=11,
            ),
        ),
        y=alt.Y("season_avg:Q", title=None),
    )

    agg_y_axis_layer = aggregate_season_stats.copy().mark_point(opacity=0, size=1).encode(
        x=agg_x_plot,
        y=agg_y,
    )

    seasonal_context_chart = (
        alt.layer(
            agg_y_axis_layer,
            agg_top_axis,
            agg_bottom_axis,
            agg_zero_rule,
            season_hover_rule,
            season_band,
            season_avg_line,
            season_avg_points,
            season_text_labels,
            season_selected_point,
            season_hover_points,
            season_hover_text,
        )
        .properties(width=alt.Step(30), height=100)
        .facet(
            facet=alt.Facet(
                "facet_label:N",
                sort=alt.SortField(field="facet_order", order="ascending"),
                title=None,
                header=alt.Header(
                    labelOrient="top",
                    labelAnchor="start",
                    labelFontSize=14,
                    labelLimit=260,
                    labelPadding=-5,
                )
            ),
            columns=3
        )
        .resolve_scale(y="independent")
    )

    # Export in-season chart separately
    in_season_output = output_file.replace(".json", "").replace("season_match_metric_trends", "season_match_metric_trends_in_season") + ".json"
    game_trend_chart.properties(
        title=alt.Title(
            text="Match Trends - In Season",
            subtitle=["Per-game metrics for selected season with shared hover and per-metric scales."],
        ),
    ).save(in_season_output)
    
    # Export aggregate chart separately
    agg_output = output_file.replace(".json", "").replace("season_match_metric_trends", "season_match_metric_trends_aggregate") + ".json"
    seasonal_context_chart.properties(
        title=alt.Title(
            text="Match Trends - Season Aggregate",
            subtitle=["Per-season min-max band and average line across all seasons, with selected season highlighted."],
        ),
    ).save(agg_output)

    return game_trend_chart, seasonal_context_chart


def set_piece_h2h_chart_backend(db, set_piece="Lineout", output_file=None):
    """Game-by-game set piece chart using canonical backend data.

    Exports a head-to-head view with mirrored retained vs turnover bars for
    each team, plus per-team success-rate markers and an aggregate summary.
    Opposition filtering is handled by the frontend by trimming the exported
    datasets before embedding the spec.
    """
    if output_file is None:
        output_file = f"data/charts/{set_piece.lower()}_h2h.json"

    if str(set_piece).strip().lower() not in {"lineout", "scrum"}:
        raise ValueError("set_piece must be 'Lineout' or 'Scrum'")

    metric_won = "lineouts_won" if set_piece.lower() == "lineout" else "scrums_won"
    metric_total = "lineouts_total" if set_piece.lower() == "lineout" else "scrums_total"

    df = db.con.execute(
        f"""
        SELECT
            G.game_id,
            G.date,
            G.squad,
            G.season,
            G.game_type,
            G.opposition,
            G.home_away,
            CASE WHEN S.team = 'EGRFC' THEN 'EGRFC' ELSE 'Opposition' END AS team,
            S.{metric_won}::DOUBLE AS won,
            (S.{metric_total} - S.{metric_won})::DOUBLE AS lost,
            S.{metric_total}::DOUBLE AS total
        FROM set_piece S
        JOIN games G USING (game_id)
        WHERE S.{metric_total} > 0
        ORDER BY G.date DESC
        """
    ).df()

    if df.empty:
        print(f"Skipping set_piece_h2h_chart_backend ({set_piece}): no rows available.")
        return None

    df["season"] = df["season"].astype(str)
    df["squad"] = df["squad"].astype(str)
    df["game_type"] = df["game_type"].fillna("Unknown").astype(str)
    df["opposition"] = df["opposition"].fillna("Unknown").astype(str)
    df["opposition_club"] = (
        df["opposition"]
        .str.replace(r"\s+(?:I{1,6}|[1-6](?:st|nd|rd|th)?|A|B)(?:\s+XV)?$", "", regex=True)
        .str.strip()
    )
    df.loc[df["opposition_club"] == "", "opposition_club"] = "Unknown"

    def _ordinal_date_label(value):
        d = pd.to_datetime(value)
        day = int(d.day)
        if 11 <= (day % 100) <= 13:
            suffix = "th"
        else:
            suffix = {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
        return f"{day}{suffix} {d.strftime('%b %Y')}"

    success_df = df.copy()
    success_df["won"] = success_df["won"].clip(lower=0)
    success_df["total"] = success_df[["total", "won"]].max(axis=1)
    success_df["lost"] = (success_df["total"] - success_df["won"]).clip(lower=0)
    success_df["success_rate"] = success_df.apply(
        lambda row: (row["won"] / row["total"]) if row["total"] else 0.0,
        axis=1,
    )
    success_df["game_axis_key"] = success_df.apply(
        lambda row: f"{row['game_id']}__{row['squad']} XV v {row['opposition']} ({row['home_away']})",
        axis=1,
    )
    success_df["game_label"] = success_df["opposition"] + " (" + success_df["home_away"].astype(str) + ")"
    success_df["team_label"] = success_df["team"].map({"EGRFC": "East Grinstead", "Opposition": "Opposition"})
    success_df["fixture_label"] = success_df["game_axis_key"].str.split("__").str[1]
    success_df["date_label"] = success_df["date"].apply(_ordinal_date_label)
    success_df["y_axis"] = success_df["date_label"] + "||" + success_df["fixture_label"]

    segment_rows = []
    for row in success_df.itertuples(index=False):
        segments = [
            ("Retained", row.won if row.team == "EGRFC" else -row.won, row.won),
            ("Turnover", -row.lost if row.team == "EGRFC" else row.lost, row.lost),
        ]
        for outcome, signed_value, count in segments:
            segment_rows.append(
                {
                    "game_id": row.game_id,
                    "date": row.date,
                    "game_axis_key": row.game_axis_key,
                    "game_label": row.game_label,
                    "y_axis": row.y_axis,
                    "squad": row.squad,
                    "season": row.season,
                    "game_type": row.game_type,
                    "opposition": row.opposition,
                    "opposition_club": row.opposition_club,
                    "team": row.team,
                    "team_label": row.team_label,
                    "outcome": outcome,
                    "count": count,
                    "segment_start": 0.0,
                    "segment_end": signed_value,
                }
            )

    segment_df = pd.DataFrame(segment_rows)

    connector_df = (
        success_df.pivot_table(
            index=["game_id", "game_axis_key", "game_label", "date", "y_axis", "squad", "season", "game_type", "opposition", "opposition_club"],
            columns="team",
            values="success_rate",
            aggfunc="mean",
        )
        .reset_index()
        .rename_axis(None, axis=1)
    )
    connector_df["eg_rate"] = connector_df.get("EGRFC", pd.Series(index=connector_df.index, dtype=float)).fillna(0.0)
    connector_df["opp_rate"] = connector_df.get("Opposition", pd.Series(index=connector_df.index, dtype=float)).fillna(0.0)
    connector_df["success_diff"] = connector_df["eg_rate"] - connector_df["opp_rate"]
    connector_df["winner"] = connector_df["success_diff"].apply(
        lambda diff: "EGRFC" if diff > 0 else ("Opposition" if diff < 0 else "Level")
    )
    success_df = success_df.merge(connector_df[["game_id", "eg_rate", "opp_rate"]], on="game_id", how="left")
    success_df["is_lower"] = (
        ((success_df["team"] == "EGRFC") & (success_df["eg_rate"] < success_df["opp_rate"]))
        | ((success_df["team"] == "Opposition") & (success_df["opp_rate"] < success_df["eg_rate"]))
    )

    count_max = max(1.0, float(segment_df["segment_end"].abs().max()) if not segment_df.empty else 1.0)
    count_domain = [-count_max, count_max]

    color_scale = alt.Scale(domain=["EGRFC", "Opposition"], range=["#202946", "#991515"])
    y_sort = alt.EncodingSortField(field="date", order="descending")

    count_axis_top = alt.Axis(format="d", labelExpr="abs(datum.value)", orient="top", labelPadding=15, titlePadding=8)
    count_axis_bottom = alt.Axis(format="d", labelExpr="abs(datum.value)", orient="bottom")

    zone_df = pd.DataFrame(
        {
            "x1": [-count_max, 0.0],
            "x2": [0.0, count_max],
            "x_mid": [-count_max / 2, count_max / 2],
            "label": ["← Opposition wins", "East Grinstead wins →"],
            "fill": ["#991515", "#202946"],
        }
    )

    outcome_opacity_scale = alt.Scale(domain=["Retained", "Turnover"], range=[0.5, 1.0])

    segment_base = alt.Chart(segment_df)

    bg_rects = alt.Chart(zone_df).mark_rect(opacity=0.1).encode(
        x=alt.X("x1:Q", scale=alt.Scale(domain=count_domain)),
        x2="x2:Q",
        color=alt.Color("fill:N", scale=None, legend=None),
    )

    bg_text = alt.Chart(zone_df).mark_text(
        align="center",
        baseline="middle",
        fontSize=12,
        fontWeight="bold",
        fontStyle="italic",
        opacity=0.7,
    ).encode(
        x=alt.X("x_mid:Q", scale=alt.Scale(domain=count_domain)),
        y=alt.value(-15),
        text="label:N",
        color=alt.Color("fill:N", scale=None, legend=None),
    )

    flow_chart = segment_base.mark_bar(size=12).encode(
        y=alt.Y(
            "y_axis:N",
            sort=y_sort,
            title=None,
            axis=alt.Axis(labelLimit=220, ticks=False, domain=False, labelExpr="split(datum.label, '||')[1]", labelPadding=10),
        ),
        yOffset=alt.YOffset("team:N", sort=["Opposition", "EGRFC"]),
        x=alt.X("segment_start:Q", title=f"{set_piece}s", scale=alt.Scale(domain=count_domain), axis=count_axis_top),
        x2="segment_end:Q",
        color=alt.Color("team:N", scale=color_scale, legend=alt.Legend(title="Attacking Team", titleOrient="left",orient="bottom", direction="horizontal", columns=2)),
        opacity=alt.Opacity(
            "outcome:N",
            scale=outcome_opacity_scale,
            legend=None,
        ),
        tooltip=[
            alt.Tooltip("team_label:N", title="Attacking Team"),
            alt.Tooltip("outcome:N", title="Outcome"),
            alt.Tooltip("count:Q", title="Count", format=",.1f"),
        ],
    ).properties(width=320, height=alt.Step(12))

    success_base = alt.Chart(success_df)

    success_connectors = alt.Chart(connector_df).mark_rule(strokeWidth=3, opacity=0.6).encode(
        y=alt.Y(
            "y_axis:N",
            sort=y_sort,
            title=None,
            axis=alt.Axis(orient="right", labelLimit=220, ticks=False, domain=False, labelExpr="split(datum.label, '||')[0]", labelPadding=10),
        ),
        x=alt.X("eg_rate:Q", title="Success Rate", scale=alt.Scale(domain=[0, 1]), axis=alt.Axis(format="%", orient="top")),
        x2="opp_rate:Q",
        color=alt.Color(
            "winner:N",
            scale=color_scale,
            legend=None,
        ),
        tooltip=[
            alt.Tooltip("eg_rate:Q", title="EGRFC Success", format=".1%"),
            alt.Tooltip("opp_rate:Q", title="Opposition Success", format=".1%"),
        ],
    ).properties(width=200, height=alt.Step(12))

    success_points_higher = success_base.transform_filter("datum.is_lower == false").mark_point(size=170, filled=True, stroke="transparent", strokeWidth=1.4, opacity=1).encode(
        y=alt.Y("y_axis:N", sort=y_sort, title=None, axis=alt.Axis(orient="right")),
        x=alt.X("success_rate:Q", title="Success Rate", scale=alt.Scale(domain=[0, 1]), axis=alt.Axis(format="%", orient="top")),
        color=alt.Color("team:N", scale=color_scale, legend=alt.Legend(title="Attacking Team", titleOrient="left", orient="bottom", direction="horizontal", columns=2)),
        tooltip=[
            alt.Tooltip("team_label:N", title="Attacking Team"),
            alt.Tooltip("won:Q", title="Won", format=",.0f"),
            alt.Tooltip("lost:Q", title="Lost", format=",.0f"),
            alt.Tooltip("success_rate:Q", title="Success", format=".1%"),
        ],
    ).properties(width=200, height=alt.Step(12))

    success_points_lower = success_base.transform_filter("datum.is_lower == true").mark_point(size=170, filled=False, strokeWidth=2, opacity=1).encode(
        y=alt.Y("y_axis:N", sort=y_sort, title=None, axis=alt.Axis(orient="right")),
        x=alt.X("success_rate:Q", scale=alt.Scale(domain=[0, 1]), axis=alt.Axis(format="%", orient="top")),
        stroke=alt.Stroke("team:N", scale=color_scale, legend=None),
        tooltip=[
            alt.Tooltip("team_label:N", title="Attacking Team"),
            alt.Tooltip("won:Q", title="Won", format=",.0f"),
            alt.Tooltip("lost:Q", title="Lost", format=",.0f"),
            alt.Tooltip("success_rate:Q", title="Success", format=".1%"),
        ],
    ).properties(width=200, height=alt.Step(12))

    main_chart = alt.hconcat(
        bg_rects + flow_chart,
        success_connectors + success_points_higher + success_points_lower,
        spacing=10,
    ).resolve_scale(y="shared", color="independent").properties(
        title=alt.Title(
            text=f"{set_piece} Head-to-Head", 
            subtitle=[
                f"{set_piece}s won and lost in each game, with success rates and overall performance gap.",
                "Attacking team is indicated by color (EG in blue, Opposition in red).",
                "Darker shaded bars indicate turnovers, lighter shaded bars indicate retained possession.",
            ]
        ),
    )

    aggregate_segment_base = alt.Chart(segment_df).transform_aggregate(
        count="mean(count)",
        groupby=["team", "team_label", "outcome"],
    ).transform_calculate(
        y_axis="'AVERAGE||AVERAGE'",
        segment_start="0",
        segment_end="((datum.team == 'Opposition' && datum.outcome == 'Turnover') || (datum.team == 'EGRFC' && datum.outcome == 'Retained')) ? datum.count : -datum.count",
    )

    aggregate_flow_chart = aggregate_segment_base.mark_bar(size=14).encode(
        y=alt.Y(
            "y_axis:N",
            title=None,
            axis=alt.Axis(labelExpr="split(datum.label, '||')[1]", labelFontWeight="bold", ticks=False, domain=False, labelPadding=10),
        ),
        yOffset=alt.YOffset("team:N", sort=["Opposition", "EGRFC"]),
        x=alt.X("segment_start:Q", title=f"{set_piece}s", scale=alt.Scale(domain=count_domain), axis=count_axis_bottom),
        x2="segment_end:Q",
        color=alt.Color("team:N", scale=color_scale, legend=alt.Legend(title="Attacking Team", titleOrient="left", orient="right", direction="horizontal", columns=2)),
        opacity=alt.Opacity("outcome:N", scale=outcome_opacity_scale, legend=None),
        tooltip=[
            alt.Tooltip("team_label:N", title="Attacking Team"),
            alt.Tooltip("outcome:N", title="Outcome"),
            alt.Tooltip("count:Q", title="Average Count", format=",.1f"),
        ],
    ).properties(width=320, height=alt.Step(16))

    aggregate_success_base = alt.Chart(success_df).transform_aggregate(
        won="mean(won)",
        lost="mean(lost)",
        total="mean(total)",
        groupby=["team", "team_label"],
    ).transform_calculate(
        y_axis="'AVERAGE||AVERAGE'",
        success_rate="datum.total > 0 ? datum.won / datum.total : 0",
        eg_rate="datum.team == 'EGRFC' ? datum.success_rate : null",
        opp_rate="datum.team == 'Opposition' ? datum.success_rate : null",
    ).transform_joinaggregate(
        aggregate_eg_rate="max(eg_rate)",
        aggregate_opp_rate="max(opp_rate)",
    ).transform_calculate(
        is_lower=(
            "((datum.team == 'EGRFC') && (datum.aggregate_eg_rate < datum.aggregate_opp_rate))"
            " || ((datum.team == 'Opposition') && (datum.aggregate_opp_rate < datum.aggregate_eg_rate))"
        ),
    )

    aggregate_connector = alt.Chart(success_df).transform_calculate(
        eg_won="datum.team == 'EGRFC' ? datum.won : 0",
        eg_total="datum.team == 'EGRFC' ? datum.total : 0",
        opp_won="datum.team == 'Opposition' ? datum.won : 0",
        opp_total="datum.team == 'Opposition' ? datum.total : 0",
    ).transform_aggregate(
        eg_won="mean(eg_won)",
        eg_total="mean(eg_total)",
        opp_won="mean(opp_won)",
        opp_total="mean(opp_total)",
    ).transform_calculate(
        eg_rate="datum.eg_total > 0 ? datum.eg_won / datum.eg_total : 0",
        opp_rate="datum.opp_total > 0 ? datum.opp_won / datum.opp_total : 0",
        success_diff="datum.eg_rate - datum.opp_rate",
        winner="datum.success_diff >= 0 ? 'EGRFC' : 'Opposition'",
        y_axis="'AVERAGE||AVERAGE'",
    ).mark_rule(strokeWidth=3, opacity=0.6).encode(
        y=alt.Y(
            "y_axis:N",
            title=None,
            axis=alt.Axis(orient="right", labelExpr="split(datum.label, '||')[0]", labelFontWeight="bold", ticks=False, domain=False, labelPadding=10),
        ),
        x=alt.X("eg_rate:Q", title="Success Rate", scale=alt.Scale(domain=[0, 1]), axis=alt.Axis(format="%", orient="bottom")),
        x2="opp_rate:Q",
        color=alt.Color("winner:N", legend=None, scale=color_scale),
        tooltip=[
            alt.Tooltip("eg_rate:Q", title="EGRFC Success", format=".1%"),
            alt.Tooltip("opp_rate:Q", title="Opposition Success", format=".1%"),
        ],
    ).properties(width=200, height=alt.Step(16))

    aggregate_success_points_higher = aggregate_success_base.transform_filter("datum.is_lower == false").mark_point(size=180, filled=True, stroke="transparent", opacity=1).encode(
        x=alt.X("success_rate:Q", scale=alt.Scale(domain=[0, 1])),
        y=alt.Y(
            "y_axis:N",
            title=None,
            axis=alt.Axis(labelExpr="split(datum.label, '||')[1]", labelFontWeight="bold", ticks=False, domain=False, labelPadding=10),
        ),
        color=alt.Color("team:N", scale=color_scale, legend=alt.Legend(title="Attacking Team", titleOrient="left", orient="right", direction="horizontal", columns=2)),
        tooltip=[
            alt.Tooltip("team_label:N", title="Attacking Team"),
            alt.Tooltip("won:Q", title="Avg Won", format=",.1f"),
            alt.Tooltip("lost:Q", title="Avg Lost", format=",.1f"),
            alt.Tooltip("success_rate:Q", title="Avg Success", format=".1%"),
        ],
    ).properties(width=200, height=alt.Step(16))

    aggregate_success_points_lower = aggregate_success_base.transform_filter("datum.is_lower == true").mark_point(size=180, filled=False, strokeWidth=2, opacity=1).encode(
        x=alt.X("success_rate:Q", scale=alt.Scale(domain=[0, 1])),
        stroke=alt.Stroke("team:N", scale=color_scale, legend=None),
        y=alt.Y(
            "y_axis:N",
            title=None,
            axis=alt.Axis(labelExpr="split(datum.label, '||')[1]", labelFontWeight="bold", ticks=False, domain=False, labelPadding=10),
        ),
        tooltip=[
            alt.Tooltip("team_label:N", title="Attacking Team"),
            alt.Tooltip("won:Q", title="Avg Won", format=",.1f"),
            alt.Tooltip("lost:Q", title="Avg Lost", format=",.1f"),
            alt.Tooltip("success_rate:Q", title="Avg Success", format=".1%"),
        ],
    ).properties(width=200, height=alt.Step(16))

    aggregate_chart = alt.hconcat(
        bg_rects + bg_text + aggregate_flow_chart,
        aggregate_connector + aggregate_success_points_higher + aggregate_success_points_lower,
        spacing=10,
    ).resolve_scale(y="shared", color="independent", stroke="independent")

    chart = alt.vconcat(main_chart, aggregate_chart, spacing=10)

    chart.save(output_file)
    return chart
    

def red_zone_performance_chart(db, metric="points", output_file=None, bind_params=False):
    """Generate notebook-style red-zone game scatter chart from canonical backend data.

    metric:
    - "points" -> color by points-per-entry difference (EGRFC - Opposition)
    - "tries" -> color by tries-per-entry difference (EGRFC - Opposition)
    """
    metric_key = str(metric).strip().lower()
    if metric_key not in {"points", "tries"}:
        raise ValueError("metric must be 'points' or 'tries'")

    if output_file is None:
        output_file = "data/charts/red_zone_points.json" if metric_key == "points" else "data/charts/red_zone_tries.json"

    df = db.con.execute(
        """
        SELECT
            g.game_id,
            g.date,
            g.squad,
            g.season,
            COALESCE(g.game_type, 'Unknown') AS game_type,
            g.opposition || ' (' || COALESCE(g.home_away, '?') || ')' AS label,
            CAST(g.score_for AS VARCHAR) || ' - ' || CAST(g.score_against AS VARCHAR) AS score,
            CASE WHEN r.team = 'EGRFC' THEN 'EGRFC' ELSE 'Opposition' END AS team,
            r.entries_22m::DOUBLE AS entries_22m,
            r.points::DOUBLE AS points,
            r.tries::DOUBLE AS tries,
            r.points_per_entry::DOUBLE AS points_per_entry,
            r.tries_per_entry::DOUBLE AS tries_per_entry
        FROM v_red_zone r
        LEFT JOIN games g USING (game_id)
        WHERE r.entries_22m IS NOT NULL
        ORDER BY g.date DESC, g.squad, r.team
        """
    ).df()

    if df.empty:
        print(f"Skipping red_zone_performance_chart ({metric_key}): no rows available.")
        return None

    df = df.dropna(subset=["entries_22m", "points", "points_per_entry", "tries_per_entry"]).copy()
    if df.empty:
        print(f"Skipping red_zone_performance_chart ({metric_key}): no valid rows after null filtering.")
        return None

    df["squad"] = df["squad"].fillna("Unknown").astype(str)
    df["season"] = df["season"].fillna("Unknown").astype(str)
    df["game_type"] = df["game_type"].fillna("Unknown").astype(str)
    df["label"] = df["label"].fillna("Unknown").astype(str)
    df["score"] = df["score"].fillna("?").astype(str)

    df_wide = (
        df.pivot_table(
            index=["game_id", "date", "squad", "season", "game_type", "label", "score"],
            values=["entries_22m", "points", "tries", "points_per_entry", "tries_per_entry"],
            columns=["team"],
            aggfunc="first",
        )
        .reset_index()
    )
    df_wide.columns = ["_".join([str(part) for part in col if str(part) != ""]).strip("_") if isinstance(col, tuple) else str(col) for col in df_wide.columns]

    required_cols = [
        "entries_22m_EGRFC",
        "entries_22m_Opposition",
        "points_EGRFC",
        "points_Opposition",
        "points_per_entry_EGRFC",
        "points_per_entry_Opposition",
        "tries_per_entry_EGRFC",
        "tries_per_entry_Opposition",
    ]
    for col in required_cols:
        if col not in df_wide.columns:
            df_wide[col] = None

    df_wide = df_wide.dropna(
        subset=[
            "entries_22m_EGRFC",
            "entries_22m_Opposition",
            "points_EGRFC",
            "points_Opposition",
            "points_per_entry_EGRFC",
            "points_per_entry_Opposition",
        ]
    ).copy()

    if df_wide.empty:
        print(f"Skipping red_zone_performance_chart ({metric_key}): no complete game rows after pivot.")
        return None

    df_wide["PD"] = df_wide["points_EGRFC"] - df_wide["points_Opposition"]
    df_wide["entries_diff"] = df_wide["entries_22m_EGRFC"] - df_wide["entries_22m_Opposition"]
    df_wide["pp22_diff"] = df_wide["points_per_entry_EGRFC"] - df_wide["points_per_entry_Opposition"]
    df_wide["tp22_diff"] = df_wide["tries_per_entry_EGRFC"] - df_wide["tries_per_entry_Opposition"]

    def _linear_trend_rows(source_df, squad_value, game_type_mode, n_points=60):
        if source_df is None or source_df.empty:
            return []

        trend_df = source_df[["entries_diff", "PD"]].dropna().copy()
        if len(trend_df) < 2:
            return []

        x_values = trend_df["entries_diff"].astype(float)
        y_values = trend_df["PD"].astype(float)
        x_denom = float((x_values ** 2).sum())
        if x_denom <= 0:
            return []

        # Fit a constrained linear model through the origin: y = slope * x
        slope = float(((x_values * y_values).sum()) / x_denom)

        # Ensure the rendered segment includes (0, 0) as part of the trend line.
        x_min = min(0.0, float(x_values.min()))
        x_max = max(0.0, float(x_values.max()))
        if x_max <= x_min:
            return []

        step_count = max(2, int(n_points))
        x_points = [x_min + ((x_max - x_min) * i / (step_count - 1)) for i in range(step_count)]
        return [
            {
                "entries_diff": float(x_point),
                "PD": float(slope * x_point),
                "squad": squad_value,
                "game_type_mode": game_type_mode,
            }
            for x_point in x_points
        ]

    trend_rows = []
    squad_modes = ["All", *sorted(df_wide["squad"].dropna().unique().tolist())]
    game_type_modes = ["All", "League + Cup", "League only"]

    for squad_mode in squad_modes:
        if squad_mode == "All":
            squad_df = df_wide
        else:
            squad_df = df_wide[df_wide["squad"] == squad_mode]

        for game_type_mode in game_type_modes:
            if game_type_mode == "All":
                mode_df = squad_df
            elif game_type_mode == "League + Cup":
                mode_df = squad_df[squad_df["game_type"].isin(["League", "Cup"])]
            else:
                mode_df = squad_df[squad_df["game_type"] == "League"]
            trend_rows.extend(_linear_trend_rows(mode_df, squad_mode, game_type_mode))

    trend_df = pd.DataFrame(trend_rows)

    x_extent = max(5.0, float(df_wide["entries_diff"].abs().max()) * 1.15)
    y_extent = max(20.0, float(df_wide["PD"].abs().max()) * 1.15)

    seasons = sorted(df_wide["season"].dropna().unique().tolist(), reverse=True)

    def _param(name, value, options=None, label=None):
        bind = alt.binding_select(options=options, name=label) if bind_params and options is not None else None
        if bind is not None:
            return alt.param(name=name, bind=bind, value=value)
        return alt.param(name=name, value=value)

    squad_param = _param("rzSquad", "All", ["All", "1st", "2nd"], "Squad ")
    # Season param is now an array for multi-select support
    season_param = _param("rzSeason", list(seasons) if seasons else ["2024/25", "2025/26"], None, "Season ")
    game_type_param = _param("rzGameType", "All", ["All", "League + Cup", "League only"], "Game Type ")

    filter_expr = (
        f"({squad_param.name} == 'All' || datum.squad == {squad_param.name})"
        f" && (indexof({season_param.name}, datum.season) >= 0)"
        f" && ("
        f"{game_type_param.name} == 'All'"
        f" || ({game_type_param.name} == 'League + Cup' && (datum.game_type == 'League' || datum.game_type == 'Cup'))"
        f" || ({game_type_param.name} == 'League only' && datum.game_type == 'League')"
        f" || datum.game_type == {game_type_param.name}"
        f")"
    )

    color_field = "pp22_diff:Q" if metric_key == "points" else "tp22_diff:Q"
    color_title = "Points per entry difference" if metric_key == "points" else "Tries per entry difference"
    color_domain = [-3, 3] if metric_key == "points" else [-1, 1]

    point = (
        alt.Chart(df_wide)
        .transform_filter(filter_expr)
        .mark_circle(size=150, stroke="black", strokeWidth=1, fillOpacity=1.0, strokeOpacity=0.7)
        .encode(
            x=alt.X(
                "entries_diff:Q",
                title="Difference in 22m Entries",
                scale=alt.Scale(type="symlog", constant=5, domain=[-x_extent, x_extent], nice=True),
                axis=alt.Axis(tickCount=5, grid=False),
            ),
            y=alt.Y(
                "PD:Q",
                title="Points Difference",
                scale=alt.Scale(type="symlog", constant=20, domain=[-y_extent, y_extent], nice=True),
                axis=alt.Axis(tickCount=8, grid=False, format="+d"),
            ),
            color=alt.Color(
                color_field,
                scale=alt.Scale(scheme="redyellowgreen", domain=color_domain, zero=True, clamp=True),
                legend=alt.Legend(
                    title=color_title,
                    format="+.2f",
                    padding=5,
                    offset=40,
                ),
            ),
            tooltip=[
                alt.Tooltip("label:N", title="Game"),
                alt.Tooltip("score:N", title="Score"),
                alt.Tooltip("PD:Q", title="Points Difference", format="+d"),
                alt.Tooltip("entries_22m_EGRFC:Q", title="EG 22m Entries"),
                alt.Tooltip("entries_22m_Opposition:Q", title="Opp 22m Entries"),
                alt.Tooltip("points_per_entry_EGRFC:Q", title="EG pts per entry", format=".2f"),
                alt.Tooltip("points_per_entry_Opposition:Q", title="Opp pts per entry", format=".2f"),
                alt.Tooltip("pp22_diff:Q", title="Points per Entry Diff", format="+.2f"),
                alt.Tooltip("tries_EGRFC:Q", title="EG tries"),
                alt.Tooltip("tries_Opposition:Q", title="Opp tries"),
                alt.Tooltip("tries_per_entry_EGRFC:Q", title="EG tries per entry", format=".0%"),
                alt.Tooltip("tries_per_entry_Opposition:Q", title="Opp tries per entry", format=".0%"),
                alt.Tooltip("tp22_diff:Q", title="Tries per Entry Diff", format="+.2f"),
            ],
        )
    )

    trend_filter_expr = (
        f"(({squad_param.name} == 'All' && datum.squad == 'All') || datum.squad == {squad_param.name})"
        f" && (({game_type_param.name} == 'All' && datum.game_type_mode == 'All') || datum.game_type_mode == {game_type_param.name})"
    )

    trend_line = (
        alt.Chart(trend_df)
        .transform_filter(trend_filter_expr)
        .mark_line(color="#111111", strokeWidth=2, opacity=0.65)
        .encode(
            x=alt.X("entries_diff:Q"),
            y=alt.Y("PD:Q"),
        )
    )

    zero_x = alt.Chart(pd.DataFrame({"x": [0]})).mark_rule(color="black", strokeWidth=1, strokeDash=[10, 5], opacity=0.5).encode(x="x:Q")
    zero_y = alt.Chart(pd.DataFrame({"y": [0]})).mark_rule(color="black", strokeWidth=1, strokeDash=[10, 5], opacity=0.5).encode(y="y:Q")

    labels = (
        alt.Chart(df_wide)
        .transform_filter(filter_expr)
        .mark_text(align="left", baseline="middle", dx=8, dy=8, fontSize=9, opacity=0.7)
        .encode(
            x=alt.X("entries_diff:Q"),
            y=alt.Y("PD:Q"),
            text=alt.Text("label:N"),
        )
    )

    text_y = alt.Chart(
        pd.DataFrame(
            {
                "x": [-x_extent * 0.9, -x_extent * 0.9],
                "y": [y_extent * 0.02, -y_extent * 0.02],
                "label": ["↑ Won", "↓ Lost"],
            }
        )
    ).mark_text(align="center", baseline="middle", fontSize=14, opacity=0.5).encode(
        x=alt.X("x:Q"),
        y=alt.Y("y:Q"),
        text=alt.Text("label:N"),
        color=alt.condition(alt.datum.y > 0, alt.value("green"), alt.value("red")),
    )

    text_x = alt.Chart(
        pd.DataFrame(
            {
                "x": [x_extent * 0.1, -x_extent * 0.1],
                "y": [y_extent * 0.9, y_extent * 0.9],
                "label": [["→ More", "chances"], ["Fewer ←", "chances"]],
            }
        )
    ).mark_text(align="center", baseline="middle", fontSize=12, opacity=0.5).encode(
        x=alt.X("x:Q"),
        y=alt.Y("y:Q"),
        text=alt.Text("label:N"),
        color=alt.condition(alt.datum.x > 0, alt.value("green"), alt.value("red")),
    )

    title_text = "Red Zone Performance"
    subtitle_text = "Difference in attacking chances vs points difference by game"

    chart = (
        alt.layer(zero_x, zero_y, trend_line, point, labels, text_y, text_x)
        .add_params(squad_param, season_param, game_type_param)
        .properties(
            title=alt.TitleParams(text=title_text, subtitle=[subtitle_text]),
            width=400,
            height=500,
        )
        .resolve_scale(x="shared", y="shared", color="independent")
    )

    chart.save(output_file)
    return chart


def match_metric_compare_scatter_chart(db, output_file="data/charts/match_metric_compare_scatter.json", bind_params=False):
    """Flexible game-level metric-vs-metric scatter with selectable x/y/color fields."""
    del bind_params

    def _clean_opposition_name(value):
        text = str(value or "").strip()
        if not text:
            return "Unknown"
        text = re.sub(r"\s+(?:I{1,6}|[1-6](?:st|nd|rd|th)?|A|B)(?:\s+XV)?$", "", text).strip()
        return text or "Unknown"

    def _safe_rate(numerator, denominator, multiplier=1.0):
        if pd.isna(numerator) or pd.isna(denominator) or float(denominator) <= 0:
            return None
        return (float(numerator) / float(denominator)) * multiplier

    base_df = db.con.execute(
        """
        WITH appearance_avg AS (
            SELECT
                pa.game_id,
                AVG(NULLIF(pa.club_appearance_number, 0)) AS avg_squad_club_apps,
                AVG(NULLIF(pa.first_xv_appearance_number, 0)) AS avg_squad_first_xv_apps
            FROM player_appearances pa
            WHERE pa.is_starter = TRUE
              AND pa.game_id IS NOT NULL
              AND COALESCE(pa.is_backfill, FALSE) = FALSE
            GROUP BY pa.game_id
        ),
        set_piece_base AS (
            SELECT
                game_id,
                team,
                lineouts_won,
                lineouts_total,
                scrums_won,
                scrums_total
            FROM set_piece
        )
        SELECT
            g.game_id,
            g.date,
            g.season,
            g.squad,
            COALESCE(g.game_type, 'Unknown') AS game_type,
            g.opposition,
            COALESCE(g.home_away, '?') AS home_away,
            COALESCE(g.result, '?') AS result,
            g.score_for::DOUBLE AS score_for,
            g.score_against::DOUBLE AS score_against,
            eg.lineouts_total::DOUBLE AS egrfc_lineouts_taken,
            eg.lineouts_won::DOUBLE AS egrfc_lineouts_won,
            opp.lineouts_total::DOUBLE AS opposition_lineouts_taken,
            opp.lineouts_won::DOUBLE AS opposition_lineouts_won,
            eg.scrums_total::DOUBLE AS egrfc_scrums_taken,
            eg.scrums_won::DOUBLE AS egrfc_scrums_won,
            opp.scrums_total::DOUBLE AS opposition_scrums_taken,
            opp.scrums_won::DOUBLE AS opposition_scrums_won,
            rz_eg.entries_22m::DOUBLE AS egrfc_entries_22m,
            rz_eg.points_per_entry::DOUBLE AS egrfc_points_per_entry,
            rz_opp.entries_22m::DOUBLE AS opposition_entries_22m,
            rz_opp.points_per_entry::DOUBLE AS opposition_points_per_entry,
            appearance_avg.avg_squad_club_apps,
            appearance_avg.avg_squad_first_xv_apps
        FROM games g
        LEFT JOIN set_piece_base eg
            ON eg.game_id = g.game_id
           AND eg.team = 'EGRFC'
        LEFT JOIN set_piece_base opp
            ON opp.game_id = g.game_id
           AND opp.team = 'Opposition'
        LEFT JOIN v_red_zone rz_eg
            ON rz_eg.game_id = g.game_id
           AND rz_eg.team = 'EGRFC'
        LEFT JOIN v_red_zone rz_opp
            ON rz_opp.game_id = g.game_id
           AND rz_opp.team = 'Opposition'
        LEFT JOIN appearance_avg
            ON appearance_avg.game_id = g.game_id
        WHERE g.season IS NOT NULL
        ORDER BY g.squad, g.season, g.date, g.game_id
        """
    ).df()

    if base_df.empty:
        print("Skipping match_metric_compare_scatter_chart: no games available.")
        return None

    base_df["date"] = pd.to_datetime(base_df["date"], errors="coerce")
    base_df["opposition_clean"] = base_df["opposition"].apply(_clean_opposition_name)
    base_df["fixture_label"] = base_df.apply(
        lambda row: f"{row['opposition_clean']} ({row['home_away']})",
        axis=1,
    )
    base_df["scoreline"] = base_df.apply(
        lambda row: (
            f"{int(row['score_for'])}-{int(row['score_against'])}"
            if pd.notna(row["score_for"]) and pd.notna(row["score_against"])
            else "?-?"
        ),
        axis=1,
    )

    base_df["points_difference"] = base_df["score_for"] - base_df["score_against"]
    base_df["total_match_points"] = base_df["score_for"] + base_df["score_against"]

    base_df["lineouts_taken_diff"] = base_df["egrfc_lineouts_taken"] - base_df["opposition_lineouts_taken"]
    base_df["lineouts_won_diff"] = base_df["egrfc_lineouts_won"] - base_df["opposition_lineouts_won"]
    base_df["scrums_taken_diff"] = base_df["egrfc_scrums_taken"] - base_df["opposition_scrums_taken"]
    base_df["scrums_won_diff"] = base_df["egrfc_scrums_won"] - base_df["opposition_scrums_won"]

    base_df["lineout_success_pct_egrfc"] = base_df.apply(
        lambda row: _safe_rate(row.egrfc_lineouts_won, row.egrfc_lineouts_taken, 100.0),
        axis=1,
    )
    base_df["lineout_success_pct_opp"] = base_df.apply(
        lambda row: _safe_rate(row.opposition_lineouts_won, row.opposition_lineouts_taken, 100.0),
        axis=1,
    )
    base_df["scrum_success_pct_egrfc"] = base_df.apply(
        lambda row: _safe_rate(row.egrfc_scrums_won, row.egrfc_scrums_taken, 100.0),
        axis=1,
    )
    base_df["scrum_success_pct_opp"] = base_df.apply(
        lambda row: _safe_rate(row.opposition_scrums_won, row.opposition_scrums_taken, 100.0),
        axis=1,
    )
    base_df["lineout_success_diff_pct"] = base_df["lineout_success_pct_egrfc"] - base_df["lineout_success_pct_opp"]
    base_df["scrum_success_diff_pct"] = base_df["scrum_success_pct_egrfc"] - base_df["scrum_success_pct_opp"]

    base_df["entries_22m_diff"] = base_df["egrfc_entries_22m"] - base_df["opposition_entries_22m"]
    base_df["points_per_entry_diff"] = base_df["egrfc_points_per_entry"] - base_df["opposition_points_per_entry"]

    starters_df = db.con.execute(
        """
        SELECT
            pa.game_id,
            pa.player,
            pa.squad,
            pa.unit,
            g.season,
            g.date
        FROM player_appearances pa
        JOIN games g
            ON g.game_id = pa.game_id
        WHERE pa.is_starter = TRUE
          AND pa.game_id IS NOT NULL
          AND COALESCE(pa.is_backfill, FALSE) = FALSE
          AND g.season IS NOT NULL
        ORDER BY pa.squad, g.season, g.date, pa.game_id, pa.player
        """
    ).df()

    retained_maps = {"Total": {}, "Forwards": {}, "Backs": {}}
    if not starters_df.empty:
        starters_df["date"] = pd.to_datetime(starters_df["date"], errors="coerce")
        grouped_rows = []
        for (squad, season, game_id, date), group in starters_df.groupby(["squad", "season", "game_id", "date"], sort=False):
            group = group.copy()
            grouped_rows.append(
                {
                    "squad": squad,
                    "season": season,
                    "game_id": game_id,
                    "date": date,
                    "players_total": set(group["player"].dropna().astype(str)),
                    "players_forwards": set(group.loc[group["unit"] == "Forwards", "player"].dropna().astype(str)),
                    "players_backs": set(group.loc[group["unit"] == "Backs", "player"].dropna().astype(str)),
                }
            )

        grouped_df = pd.DataFrame(grouped_rows)
        grouped_df = grouped_df.sort_values(["squad", "season", "date", "game_id"])

        for (squad, season), season_games in grouped_df.groupby(["squad", "season"], sort=False):
            prev_total = None
            prev_forwards = None
            prev_backs = None
            for _, row in season_games.iterrows():
                game_id = row["game_id"]
                current_total = row["players_total"]
                current_forwards = row["players_forwards"]
                current_backs = row["players_backs"]

                retained_maps["Total"][game_id] = len(current_total.intersection(prev_total)) if prev_total is not None else None
                retained_maps["Forwards"][game_id] = len(current_forwards.intersection(prev_forwards)) if prev_forwards is not None else None
                retained_maps["Backs"][game_id] = len(current_backs.intersection(prev_backs)) if prev_backs is not None else None

                prev_total = current_total
                prev_forwards = current_forwards
                prev_backs = current_backs

    base_df["retained_total"] = base_df["game_id"].map(retained_maps["Total"])
    base_df["retained_forwards"] = base_df["game_id"].map(retained_maps["Forwards"])
    base_df["retained_backs"] = base_df["game_id"].map(retained_maps["Backs"])

    metric_meta = [
        ("points_difference", "Points Difference", "diverging"),
        ("total_match_points", "Total Match Points", "sequential"),
        ("egrfc_lineouts_taken", "Lineouts Taken (EGRFC)", "sequential"),
        ("opposition_lineouts_taken", "Lineouts Taken (Opposition)", "sequential"),
        ("lineouts_taken_diff", "Lineouts Taken Diff", "diverging"),
        ("egrfc_lineouts_won", "Lineouts Won (EGRFC)", "sequential"),
        ("opposition_lineouts_won", "Lineouts Won (Opposition)", "sequential"),
        ("lineouts_won_diff", "Lineouts Won Diff", "diverging"),
        ("egrfc_scrums_taken", "Scrums Taken (EGRFC)", "sequential"),
        ("opposition_scrums_taken", "Scrums Taken (Opposition)", "sequential"),
        ("scrums_taken_diff", "Scrums Taken Diff", "diverging"),
        ("egrfc_scrums_won", "Scrums Won (EGRFC)", "sequential"),
        ("opposition_scrums_won", "Scrums Won (Opposition)", "sequential"),
        ("scrums_won_diff", "Scrums Won Diff", "diverging"),
        ("lineout_success_pct_egrfc", "Lineout Success % (EGRFC)", "sequential"),
        ("lineout_success_pct_opp", "Lineout Success % (Opposition)", "sequential"),
        ("lineout_success_diff_pct", "Lineout Success Diff (pp)", "diverging"),
        ("scrum_success_pct_egrfc", "Scrum Success % (EGRFC)", "sequential"),
        ("scrum_success_pct_opp", "Scrum Success % (Opposition)", "sequential"),
        ("scrum_success_diff_pct", "Scrum Success Diff (pp)", "diverging"),
        ("egrfc_entries_22m", "22m Entries (EGRFC)", "sequential"),
        ("opposition_entries_22m", "22m Entries (Opposition)", "sequential"),
        ("entries_22m_diff", "22m Entries Diff", "diverging"),
        ("egrfc_points_per_entry", "Points per Entry (EGRFC)", "sequential"),
        ("opposition_points_per_entry", "Points per Entry (Opposition)", "sequential"),
        ("points_per_entry_diff", "Points per Entry Diff", "diverging"),
        ("retained_total", "Retained Starters (Total)", "sequential"),
        ("retained_forwards", "Retained Starters (Forwards)", "sequential"),
        ("retained_backs", "Retained Starters (Backs)", "sequential"),
        ("avg_squad_club_apps", "Average Club Apps", "sequential"),
        ("avg_squad_first_xv_apps", "Average 1st XV Apps", "sequential"),
    ]

    metric_label_expr = "{" + ",".join([f"'{key}':'{label}'" for key, label, _ in metric_meta]) + "}"

    ordered_seasons = sorted(base_df["season"].dropna().astype(str).unique().tolist(), key=lambda s: int(str(s)[:4]) if str(s)[:4].isdigit() else 0)
    latest_season = ordered_seasons[-1] if ordered_seasons else "2025/26"

    mc_squad = alt.param(name="mcSquad", value="1st")
    mc_season = alt.param(name="mcSeason", value=latest_season)
    mc_game_type = alt.param(name="mcGameType", value="League + Cup")
    mc_x_field = alt.param(name="mcXField", value="scrum_success_diff_pct")
    mc_y_field = alt.param(name="mcYField", value="lineout_success_diff_pct")
    mc_color_field = alt.param(name="mcColorField", value="points_difference")
    mc_show_labels = alt.param(name="mcShowLabels", value=True)

    game_type_filter_expr = (
        f"("
        f"{mc_game_type.name} == 'All'"
        f" || ({mc_game_type.name} == 'League + Cup' && (datum.game_type == 'League' || datum.game_type == 'Cup'))"
        f" || ({mc_game_type.name} == 'League only' && datum.game_type == 'League')"
        f" || datum.game_type == {mc_game_type.name}"
        f")"
    )

    filter_expr = (
        f"datum.squad == {mc_squad.name}"
        f" && datum.season == {mc_season.name}"
        f" && {game_type_filter_expr}"
    )

    base = (
        alt.Chart(base_df)
        .add_params(mc_squad, mc_season, mc_game_type, mc_x_field, mc_y_field, mc_color_field, mc_show_labels)
        .transform_filter(filter_expr)
        .transform_calculate(
            x_value=f"datum[{mc_x_field.name}]",
            y_value=f"datum[{mc_y_field.name}]",
            color_value=f"datum[{mc_color_field.name}]",
            x_label=f"{metric_label_expr}[{mc_x_field.name}]",
            y_label=f"{metric_label_expr}[{mc_y_field.name}]",
            color_label=f"{metric_label_expr}[{mc_color_field.name}]",
        )
        .transform_filter("isValid(datum.x_value) && isValid(datum.y_value) && isValid(datum.color_value)")
    )

    x_encoding = alt.X(
        "x_value:Q",
        title="X metric",
        axis=alt.Axis(grid=False, tickCount=6),
    )
    y_encoding = alt.Y(
        "y_value:Q",
        title="Y metric",
        axis=alt.Axis(grid=False, tickCount=6),
    )

    points = base.mark_circle(
        size=130,
        stroke="#111111",
        strokeWidth=1.0,
        fillOpacity=0.92,
    ).encode(
        x=x_encoding,
        y=y_encoding,
        color=alt.Color(
            "color_value:Q",
            title="Color metric",
            scale=alt.Scale(scheme="blues"),
            legend=alt.Legend(format=".0f"),
        ),
        tooltip=[
            alt.Tooltip("fixture_label:N", title="Fixture"),
            alt.Tooltip("date:T", title="Date"),
            alt.Tooltip("scoreline:N", title="Score"),
            alt.Tooltip("result:N", title="Result"),
            alt.Tooltip("x_label:N", title="X Metric"),
            alt.Tooltip("x_value:Q", title="X Value", format=".2f"),
            alt.Tooltip("y_label:N", title="Y Metric"),
            alt.Tooltip("y_value:Q", title="Y Value", format=".2f"),
            alt.Tooltip("color_label:N", title="Color Metric"),
            alt.Tooltip("color_value:Q", title="Color Value", format=".2f"),
        ],
    )

    labels = base.mark_text(align="left", baseline="middle", dx=8, dy=-7, fontSize=9).encode(
        x=alt.X("x_value:Q"),
        y=alt.Y("y_value:Q"),
        text=alt.Text("fixture_label:N"),
        opacity=alt.condition(mc_show_labels, alt.value(0.85), alt.value(0)),
    )

    x_zero = alt.Chart(pd.DataFrame({"x": [0]})).mark_rule(color="#111111", strokeDash=[3, 2], strokeWidth=2.0, opacity=0.85).encode(x="x:Q")
    y_zero = alt.Chart(pd.DataFrame({"y": [0]})).mark_rule(color="#111111", strokeDash=[3, 2], strokeWidth=2.0, opacity=0.85).encode(y="y:Q")

    chart = (
        alt.layer(x_zero, y_zero, points, labels)
        .properties(
            title=alt.TitleParams(
                text="Flexible Metric Compare",
                subtitle=[
                    "Select x/y/color metrics from the chart controls to compare game-level relationships.",
                ],
            ),
            width=640,
            height=420,
        )
        .resolve_scale(color="independent")
    )

    chart.save(output_file)
    return chart


def set_piece_attacking_volume_chart(
    db,
    output_file="data/charts/set_piece_attacking_volume.json",
    output_dir="data/charts",
    layout="separate",
    bind_params=False,
):
    """Average attacking lineout/scrum volume by season for EGRFC vs opposition.

    layout="separate" writes one chart per set-piece type:
    - data/charts/set_piece_attacking_volume_lineout.json
    - data/charts/set_piece_attacking_volume_scrum.json

    layout="faceted" writes a single faceted chart to output_file.
    """
    df = db.con.execute(
        """
        SELECT
            g.game_id,
            g.squad,
            g.season,
            COALESCE(g.game_type, 'Unknown') AS game_type,
            CASE WHEN sp.team = 'EGRFC' THEN 'EGRFC' ELSE 'Opposition' END AS team,
            sp.lineouts_total::DOUBLE AS lineouts_total,
            sp.scrums_total::DOUBLE AS scrums_total
        FROM set_piece sp
        LEFT JOIN games g USING (game_id)
        WHERE g.game_id IS NOT NULL
        ORDER BY g.season, g.squad, g.game_id, sp.team
        """
    ).df()

    if df.empty:
        print("Skipping set_piece_attacking_volume_chart: no rows available.")
        return None

    for col in ["squad", "season", "game_type", "team"]:
        df[col] = df[col].fillna("Unknown").astype(str)

    season_order = sorted(df["season"].dropna().unique().tolist(), key=lambda s: int(str(s)[:4]) if str(s)[:4].isdigit() else 0)

    lineout_df = df[["squad", "season", "game_type", "team", "lineouts_total"]].copy()
    lineout_df["set_piece"] = "Lineout"
    lineout_df["attempts"] = lineout_df["lineouts_total"].fillna(0.0)

    scrum_df = df[["squad", "season", "game_type", "team", "scrums_total"]].copy()
    scrum_df["set_piece"] = "Scrum"
    scrum_df["attempts"] = scrum_df["scrums_total"].fillna(0.0)

    long_df = pd.concat(
        [
            lineout_df[["squad", "season", "game_type", "team", "set_piece", "attempts"]],
            scrum_df[["squad", "season", "game_type", "team", "set_piece", "attempts"]],
        ],
        ignore_index=True,
    )

    game_type_modes = {
        "All": lambda d: d,
        "League + Cup": lambda d: d[d["game_type"].isin(["League", "Cup"])],
        "League only": lambda d: d[d["game_type"].eq("League")],
    }

    mode_frames = []
    for mode_label, mode_filter in game_type_modes.items():
        mode_df = mode_filter(long_df).copy()
        if mode_df.empty:
            continue
        grouped = (
            mode_df.groupby(["squad", "season", "team", "set_piece"], as_index=False)
            .agg(avg_attempts=("attempts", "mean"))
        )
        grouped["game_type_mode"] = mode_label
        mode_frames.append(grouped)

    if not mode_frames:
        print("Skipping set_piece_attacking_volume_chart: no grouped rows available.")
        return None

    agg = pd.concat(mode_frames, ignore_index=True)

    if agg.empty:
        print("Skipping set_piece_attacking_volume_chart: no aggregated rows available.")
        return None

    def _param(name, value, options=None, label=None):
        bind = alt.binding_select(options=options, name=label) if bind_params and options is not None else None
        if bind is not None:
            return alt.param(name=name, bind=bind, value=value)
        return alt.param(name=name, value=value)

    squad_param = _param("spSquadParam", "1st", ["1st", "2nd"], "Squad ")
    season_param = _param("spSeasonParam", "All", ["All", *sorted(agg["season"].unique().tolist(), reverse=True)], "Season ")
    game_type_param = _param("spGameTypeParam", "League + Cup", ["All", "League + Cup", "League only"], "Game Type ")

    filter_expr = (
        f"datum.squad == {squad_param.name}"
        f" && ({season_param.name} == 'All' || datum.season == {season_param.name})"
        f" && datum.game_type_mode == {game_type_param.name}"
    )

    team_scale = alt.Scale(domain=["EGRFC", "Opposition"], range=["#202946", "#981515"])

    def _base_chart(chart_df, y_title, title_text, subtitle_text):
        return (
            alt.Chart(chart_df)
            .transform_filter(filter_expr)
            .mark_bar()
            .encode(
                x=alt.X("season:N", title="Season", sort=season_order, axis=alt.Axis(labelAngle=0)),
                xOffset=alt.XOffset("team:N", sort=["EGRFC", "Opposition"]),
                y=alt.Y("avg_attempts:Q", title=y_title, axis=alt.Axis(format=".0f")),
                color=alt.Color("team:N", title="Team", scale=team_scale, legend=None),
                tooltip=[
                    alt.Tooltip("set_piece:N", title="Set Piece"),
                    alt.Tooltip("season:N", title="Season"),
                    alt.Tooltip("team:N", title="Team"),
                    alt.Tooltip("avg_attempts:Q", title="Avg Attempts", format=".2f"),
                ],
            )
            .add_params(squad_param, season_param, game_type_param)
            .properties(
                title=alt.TitleParams(text=title_text, subtitle=[subtitle_text]),
                width=300,
                height=300,
            )
        )

    layout_value = str(layout).strip().lower()
    if layout_value == "faceted":
        chart = (
            alt.Chart(agg)
            .transform_filter(filter_expr)
            .mark_bar()
            .encode(
                x=alt.X("season:N", title="Season", sort=season_order, axis=alt.Axis(labelAngle=0)),
                xOffset=alt.XOffset("team:N", sort=["EGRFC", "Opposition"]),
                y=alt.Y("avg_attempts:Q", title="Average attacking set pieces", axis=alt.Axis(format=".0f")),
                color=alt.Color("team:N", title="Team", scale=team_scale, legend=None),
                column=alt.Column("set_piece:N", title=None, sort=["Lineout", "Scrum"], header=alt.Header(labelFontSize=16)),
                tooltip=[
                    alt.Tooltip("set_piece:N", title="Set Piece"),
                    alt.Tooltip("season:N", title="Season"),
                    alt.Tooltip("team:N", title="Team"),
                    alt.Tooltip("avg_attempts:Q", title="Avg Attempts", format=".2f"),
                ],
            )
            .add_params(squad_param, season_param, game_type_param)
            .properties(
                title=alt.TitleParams(
                    text="Average Attacking Set Piece Volume",
                    subtitle=["Average attacking lineout and scrum volume per game by season"],
                ),
                width=250,
                height=300,
            )
        )
        chart.save(output_file)
        return chart

    if layout_value != "separate":
        raise ValueError("layout must be either 'separate' or 'faceted'")

    output_root = Path(output_dir)
    output_root.mkdir(parents=True, exist_ok=True)

    type_targets = [
        ("Lineout", "set_piece_attacking_volume_lineout.json", "Average attacking lineouts", "Average attacking lineout volume per game by season"),
        ("Scrum", "set_piece_attacking_volume_scrum.json", "Average attacking scrums", "Average attacking scrum volume per game by season"),
    ]

    charts = {}
    for set_piece_type, filename, y_title, subtitle in type_targets:
        type_df = agg[agg["set_piece"].eq(set_piece_type)].copy()
        if type_df.empty:
            print(f"Skipping {filename}: no rows for {set_piece_type}.")
            continue

        chart = _base_chart(
            type_df,
            y_title=y_title,
            title_text=f"{set_piece_type} Volume",
            subtitle_text=subtitle,
        )
        chart_path = output_root / filename
        chart.save(str(chart_path))
        charts[set_piece_type.lower()] = chart

    return charts if charts else None


def red_zone_entries_efficiency_chart(db, output_file="data/charts/red_zone_entries_efficiency.json", bind_params=False):
    """Seasonal red-zone entries (bars) and efficiency (line+point) by team.

    Efficiency metric is toggled via `rzEfficiencyMetricParam` between:
    - Points per 22m entry
    - Try-scoring efficiency (%)
    """
    df = db.con.execute(
        """
        SELECT
            g.game_id,
            g.squad,
            g.season,
            COALESCE(g.game_type, 'Unknown') AS game_type,
            CASE WHEN r.team = 'EGRFC' THEN 'EGRFC' ELSE 'Opposition' END AS team,
            r.entries_22m::DOUBLE AS entries_22m,
            r.points::DOUBLE AS points,
            r.tries::DOUBLE AS tries
        FROM v_red_zone r
        LEFT JOIN games g USING (game_id)
        WHERE g.game_id IS NOT NULL
          AND r.entries_22m IS NOT NULL
        ORDER BY g.season, g.game_id, r.team
        """
    ).df()

    if df.empty:
        print("Skipping red_zone_entries_efficiency_chart: no rows available.")
        return None

    for col in ["squad", "season", "game_type", "team"]:
        df[col] = df[col].fillna("Unknown").astype(str)

    df["entries_22m"] = df["entries_22m"].fillna(0.0)
    df["points"] = df["points"].fillna(0.0)
    df["tries"] = df["tries"].fillna(0.0)

    game_type_modes = {
        "All": lambda d: d,
        "League + Cup": lambda d: d[d["game_type"].isin(["League", "Cup"])],
        "League only": lambda d: d[d["game_type"].eq("League")],
    }

    mode_frames = []
    for mode_label, mode_filter in game_type_modes.items():
        mode_df = mode_filter(df).copy()
        if mode_df.empty:
            continue

        grouped = (
            mode_df.groupby(["squad", "season", "team"], as_index=False)
            .agg(
                games=("game_id", "nunique"),
                sum_entries=("entries_22m", "sum"),
                sum_points=("points", "sum"),
                sum_tries=("tries", "sum"),
            )
        )
        grouped["avg_entries"] = grouped["sum_entries"] / grouped["games"].where(grouped["games"] > 0, float("nan"))
        grouped["avg_points_per_entry"] = grouped["sum_points"] / grouped["sum_entries"].where(grouped["sum_entries"] > 0, float("nan"))
        grouped["avg_tries_eff_pct"] = (grouped["sum_tries"] / grouped["sum_entries"].where(grouped["sum_entries"] > 0, float("nan"))) * 100.0
        grouped["game_type_mode"] = mode_label
        mode_frames.append(grouped[["squad", "season", "team", "avg_entries", "avg_points_per_entry", "avg_tries_eff_pct", "game_type_mode"]])

    if not mode_frames:
        print("Skipping red_zone_entries_efficiency_chart: no grouped rows available.")
        return None

    agg = pd.concat(mode_frames, ignore_index=True)

    if agg.empty:
        print("Skipping red_zone_entries_efficiency_chart: no aggregated rows available.")
        return None

    entries_max = float(agg["avg_entries"].max()) if not agg["avg_entries"].dropna().empty else 0.0
    points_eff_max = float(agg["avg_points_per_entry"].max()) if not agg["avg_points_per_entry"].dropna().empty else 0.0
    entries_axis_max = max(5.0, math.ceil(entries_max / 5.0) * 5.0)
    points_axis_max = max(1.0, math.ceil(points_eff_max / 0.5) * 0.5)
    aligned_tick_count = 6

    seasons = sorted(agg["season"].dropna().unique().tolist(), key=lambda s: int(str(s)[:4]) if str(s)[:4].isdigit() else 0)

    def _param(name, value, options=None, label=None):
        bind = alt.binding_select(options=options, name=label) if bind_params and options is not None else None
        if bind is not None:
            return alt.param(name=name, bind=bind, value=value)
        return alt.param(name=name, value=value)

    squad_param = _param("rzSquad", "All", ["All", "1st", "2nd"], "Squad ")
    season_param = _param("rzSeason", list(reversed(seasons)) if seasons else ["2024/25", "2025/26"], None, "Season ")
    game_type_param = _param("rzGameType", "All", ["All", "League + Cup", "League only"], "Game Type ")
    efficiency_metric_param = _param(
        "rzEfficiencyMetricParam",
        "Points per 22m entry",
        ["Points per 22m entry", "Try-scoring efficiency (%)"],
        "Efficiency Metric ",
    )

    filter_expr = (
        f"({squad_param.name} == 'All' || datum.squad == {squad_param.name})"
        f" && (indexof({season_param.name}, datum.season) >= 0)"
        f" && datum.game_type_mode == {game_type_param.name}"
    )

    team_scale = alt.Scale(domain=["EGRFC", "Opposition"], range=["#202946", "#981515"])

    base = (
        alt.Chart(agg)
        .transform_filter(filter_expr)
        .transform_calculate(
            efficiency_value=(
                f"{efficiency_metric_param.name} == 'Points per 22m entry'"
                " ? datum.avg_points_per_entry"
                " : datum.avg_tries_eff_pct"
            ),
            efficiency_plot=(
                f"{efficiency_metric_param.name} == 'Points per 22m entry'"
                f" ? datum.avg_points_per_entry * (100 / {points_axis_max})"
                " : datum.avg_tries_eff_pct"
            ),
            efficiency_label=(
                f"{efficiency_metric_param.name} == 'Points per 22m entry'"
                " ? 'Pts/entry'"
                " : 'Try efficiency (%)'"
            ),
            efficiency_text=(
                f"{efficiency_metric_param.name} == 'Points per 22m entry'"
                " ? format(datum.avg_points_per_entry, '.1f')"
                " : format(datum.avg_tries_eff_pct, '.0f') + '%'"
            ),
            entries_text="format(datum.avg_entries, '.1f')",
            efficiency_text_y="datum.team == 'EGRFC' ? datum.efficiency_plot + 5 : datum.efficiency_plot - 5",
        )
    )

    bars = base.mark_bar(opacity=0.5).encode(
        x=alt.X("season:N", title="Season", sort=seasons, axis=alt.Axis(labelAngle=0)),
        xOffset=alt.XOffset("team:N", sort=["EGRFC", "Opposition"]),
        y=alt.Y(
            "avg_entries:Q",
            title="Average 22m entries",
            scale=alt.Scale(domain=[0, entries_axis_max], nice=False),
            axis=alt.Axis(format=".0f", tickCount=aligned_tick_count, grid=True),
        ),
        color=alt.Color("team:N", title="Team", scale=team_scale, legend=None),
        tooltip=[
            alt.Tooltip("season:N", title="Season"),
            alt.Tooltip("team:N", title="Team"),
            alt.Tooltip("avg_entries:Q", title="Avg 22m Entries", format=".2f"),
            alt.Tooltip("avg_points_per_entry:Q", title="Avg Pts/Entry", format=".2f"),
            alt.Tooltip("avg_tries_eff_pct:Q", title="Avg Try Efficiency", format=".1f"),
        ],
    )

    bars_text = base.mark_text(fontSize=14, fontWeight="bold", dy=-8, opacity=0.5).encode(
        x=alt.X("season:N", sort=seasons),
        xOffset=alt.XOffset("team:N", sort=["EGRFC", "Opposition"]),
        y=alt.Y("avg_entries:Q", scale=alt.Scale(domain=[0, entries_axis_max], nice=False), axis=None),
        text=alt.Text("entries_text:N"),
        color=alt.Color("team:N", scale=team_scale, legend=None),
    )

    line = base.mark_line(size=3).encode(
        x=alt.X("season:N", sort=seasons),
        y=alt.Y(
            "efficiency_plot:Q",
            title="Average efficiency",
            scale=alt.Scale(domain=[0, 100], nice=False),
            axis=alt.Axis(
                orient="right",
                tickCount=aligned_tick_count,
                grid=False,
                labelExpr=(
                    f"{efficiency_metric_param.name} == 'Try-scoring efficiency (%)'"
                    " ? format(datum.value, '.0f') + '%'"
                    f" : format(datum.value * ({points_axis_max} / 100), '.1f')"
                ),
            ),
        ),
        color=alt.Color("team:N", scale=team_scale, legend=None),
        detail=alt.Detail("team:N"),
        tooltip=[
            alt.Tooltip("season:N", title="Season"),
            alt.Tooltip("team:N", title="Team"),
            alt.Tooltip("efficiency_label:N", title="Metric"),
            alt.Tooltip("efficiency_value:Q", title="Efficiency", format=".2f"),
        ],
    )

    points = base.mark_point(filled=True, size=100, opacity=1.0).encode(
        x=alt.X("season:N", sort=seasons),
        y=alt.Y(
            "efficiency_plot:Q",
            title="Average efficiency",
            scale=alt.Scale(domain=[0, 100], nice=False),
            axis=alt.Axis(
                orient="right",
                tickCount=aligned_tick_count,
                grid=False,
                labelExpr=(
                    f"{efficiency_metric_param.name} == 'Try-scoring efficiency (%)'"
                    " ? format(datum.value, '.0f') + '%'"
                    f" : format(datum.value * ({points_axis_max} / 100), '.1f')"
                ),
            ),
        ),
        color=alt.Color("team:N", scale=team_scale, legend=None),
        tooltip=[
            alt.Tooltip("season:N", title="Season"),
            alt.Tooltip("team:N", title="Team"),
            alt.Tooltip("efficiency_label:N", title="Metric"),
            alt.Tooltip("efficiency_value:Q", title="Efficiency", format=".2f"),
        ],
    )

    points_text = base.mark_text(fontSize=14, fontWeight="bold").encode(
        x=alt.X("season:N", sort=seasons),
        y=alt.Y("efficiency_text_y:Q", scale=alt.Scale(domain=[0, 100], nice=False), axis=None),
        yOffset=alt.YOffset("team:N", sort=["EGRFC", "Opposition"], scale=alt.Scale(range=[-20, 20])),
        text=alt.Text("efficiency_text:N"),
        color=alt.Color("team:N", scale=team_scale, legend=None),
        detail=alt.Detail("team:N"),
    )

    chart = (
        alt.layer(bars, bars_text, line, points, points_text)
        .add_params(squad_param, season_param, game_type_param, efficiency_metric_param)
        .resolve_scale(y="independent")
        .properties(
            title=alt.TitleParams(
                text="22m Entries and Seasonal Efficiency",
                subtitle=["Bars show average entries; line/points show selected efficiency metric"],
            ),
            width=alt.Step(40),
            height=350,
        )
    )

    chart.save(output_file)
    return chart


def lineout_analysis_chart(db, breakdown="numbers", output_file=None, bind_params=True):
    """Lineout analysis explorer for one breakdown field with combined filters.

    Includes:
    - selected-slice bars (normalised attempts) + line (success rate)
    - season trend for normalised attempts and success rate
    """
    breakdown_map = {
        "numbers": ("numbers", "Numbers"),
        "area": ("area", "Area"),
        "zone": ("area", "Area"),
        "call": ("call", "Call"),
        "call_type": ("call_type", "Call Type"),
        "dummy": ("dummy", "Dummy"),
        "jumper": ("jumper", "Jumper"),
        "thrower": ("thrower", "Thrower"),
    }

    # Define a c
    color_scale = alt.Scale(
        domain=["Home Win", "Home Win (LBP)", "Away Win", "Away Win (LBP)", "Draw", "To be played", "N/A"],
        range=["#146f14", "#146f14a0", "#991515", "#991515a0", "goldenrod", "white", "#202946"],
    )

    if breakdown not in breakdown_map:
        raise ValueError(f"Unsupported breakdown '{breakdown}'. Expected one of: {', '.join(breakdown_map)}")

    field, field_label = breakdown_map[breakdown]
    if output_file is None:
        output_file = f"data/charts/lineout_analysis_{breakdown}.json"

    df = db.con.execute(
        """
        SELECT
            L.game_id,
            G.date,
            G.squad,
            G.season,
            G.game_type,
            G.opposition,
            L.numbers,
            L.area,
            L.call,
            L.call_type,
            L.dummy,
            L.jumper,
            L.thrower,
            L.won
        FROM lineouts L
        JOIN games G USING (game_id)
        WHERE won IS NOT NULL
        """
    ).df()

    if df.empty:
        print(f"Skipping lineout_analysis_chart ({breakdown}): no lineout rows available.")
        return None

    for col in ["squad", "season", "game_type", "opposition", "numbers", "area", "call", "call_type", "jumper", "thrower"]:
        df[col] = df[col].fillna("Unknown").astype(str)
    df["dummy"] = df["dummy"].fillna(False).astype(bool).map({True: "Dummy", False: "Live"})
    df["won"] = df["won"].astype(int)

    def _opts(column_name):
        return ["All", *sorted(df[column_name].unique().tolist())]

    # Primary slice filters
    def _param(name, value, options=None, label=None):
        bind = alt.binding_select(options=options, name=label) if bind_params and options is not None else None
        if bind is not None:
            return alt.param(name=name, bind=bind, value=value)
        return alt.param(name=name, value=value)

    squad_param = _param("loSquad", "All", _opts("squad"), "Squad ")
    season_param = _param("loSeason", "All", _opts("season"), "Season ")
    game_type_param = _param("loGameType", "All", ["All", "League + Cup", "League only", *_opts("game_type")[1:]], "Game Type ")
    opposition_param = _param("loOpposition", "All", _opts("opposition"), "Opposition ")

    # Combination filters for detailed slicing
    thrower_param = _param("loThrower", "All", _opts("thrower"), "Thrower ")
    jumper_param = _param("loJumper", "All", _opts("jumper"), "Jumper ")
    area_param = _param("loArea", "All", _opts("area"), "Area ")
    numbers_param = _param("loNumbers", "All", _opts("numbers"), "Numbers ")
    call_param = _param("loCall", "All", _opts("call"), "Call ")
    call_type_param = _param("loCallType", "All", _opts("call_type"), "Call Type ")

    shared_filter_expr = (
        f"({squad_param.name} == 'All' || datum.squad == {squad_param.name})"
        f" && ("
        f"{game_type_param.name} == 'All'"
        f" || ({game_type_param.name} == 'League + Cup' && (datum.game_type == 'League' || datum.game_type == 'Cup'))"
        f" || ({game_type_param.name} == 'League only' && datum.game_type == 'League')"
        f" || datum.game_type == {game_type_param.name}"
        f")"
        f" && ({opposition_param.name} == 'All' || datum.opposition == {opposition_param.name})"
        f" && ({thrower_param.name} == 'All' || datum.thrower == {thrower_param.name})"
        f" && ({jumper_param.name} == 'All' || datum.jumper == {jumper_param.name})"
        f" && ({area_param.name} == 'All' || datum.area == {area_param.name})"
        f" && ({numbers_param.name} == 'All' || datum.numbers == {numbers_param.name})"
        f" && ({call_param.name} == 'All' || datum.call == {call_param.name})"
        f" && ({call_type_param.name} == 'All' || datum.call_type == {call_type_param.name})"
    )
    season_filter_expr = f"({season_param.name} == 'All' || datum.season == {season_param.name})"

    params = [
        squad_param,
        season_param,
        game_type_param,
        opposition_param,
        thrower_param,
        jumper_param,
        area_param,
        numbers_param,
        call_param,
        call_type_param,
    ]

    snapshot_base = (
        alt.Chart(df)
        .add_params(*params)
        .transform_filter(shared_filter_expr)
        .transform_filter(season_filter_expr)
        .transform_aggregate(attempts="count()", won="sum(won)", groupby=[field])
        .transform_joinaggregate(total_attempts="sum(attempts)")
        .transform_calculate(share="datum.attempts / datum.total_attempts", success_rate="datum.won / datum.attempts")
    )

    snapshot_counts = snapshot_base.mark_bar(color="#7d96e8").encode(
        x=alt.X(f"{field}:N", title=field_label, sort="-y"),
        y=alt.Y("share:Q", title="Normalised Count", axis=alt.Axis(format="%"), scale=alt.Scale(domain=[0, 1])),
        tooltip=[
            alt.Tooltip(f"{field}:N", title=field_label),
            alt.Tooltip("attempts:Q", title="Lineouts", format=",.0f"),
            alt.Tooltip("share:Q", title="Normalised Count", format=".1%"),
        ],
    ).properties(width=320, height=240, title="Selected Slice: Normalised Counts")

    snapshot_success = snapshot_base.mark_line(point=True, color="#202946", strokeWidth=2.5).encode(
        x=alt.X(f"{field}:N", title=field_label, sort="-y"),
        y=alt.Y("success_rate:Q", title="Success Rate", axis=alt.Axis(format="%"), scale=alt.Scale(domain=[0, 1])),
        tooltip=[
            alt.Tooltip(f"{field}:N", title=field_label),
            alt.Tooltip("won:Q", title="Won", format=",.0f"),
            alt.Tooltip("attempts:Q", title="Lineouts", format=",.0f"),
            alt.Tooltip("success_rate:Q", title="Success Rate", format=".1%"),
        ],
    ).properties(width=alt.Step(30), height=250, title="Selected Slice: Success Rate")

    trend_base = (
        alt.Chart(df)
        .add_params(*params)
        .transform_filter(shared_filter_expr)
        .transform_aggregate(attempts="count()", won="sum(won)", groupby=["season", field])
        .transform_joinaggregate(season_attempts="sum(attempts)", groupby=["season"])
        .transform_calculate(norm_count="datum.attempts / datum.season_attempts", success_rate="datum.won / datum.attempts")
    )

    trend_counts = trend_base.mark_line(point=True, strokeWidth=2).encode(
        x=alt.X("season:N", title="Season", sort="-x"),
        y=alt.Y("norm_count:Q", title="Normalised Count", axis=alt.Axis(format="%"), scale=alt.Scale(domain=[0, 1])),
        color=alt.Color(f"{field}:N", title=field_label),
        tooltip=[
            alt.Tooltip("season:N", title="Season"),
            alt.Tooltip(f"{field}:N", title=field_label),
            alt.Tooltip("attempts:Q", title="Lineouts", format=",.0f"),
            alt.Tooltip("norm_count:Q", title="Normalised Count", format=".1%"),
        ],
    ).properties(width=320, height=250, title="Trend: Normalised Count")

    trend_success = trend_base.mark_line(point=True, strokeWidth=2).encode(
        x=alt.X("season:N", title="Season", sort="-x"),
        y=alt.Y("success_rate:Q", title="Success Rate", axis=alt.Axis(format="%"), scale=alt.Scale(domain=[0, 1])),
        color=alt.Color(f"{field}:N", title=field_label),
        tooltip=[
            alt.Tooltip("season:N", title="Season"),
            alt.Tooltip(f"{field}:N", title=field_label),
            alt.Tooltip("won:Q", title="Won", format=",.0f"),
            alt.Tooltip("attempts:Q", title="Lineouts", format=",.0f"),
            alt.Tooltip("success_rate:Q", title="Success Rate", format=".1%"),
        ],
    ).properties(width=320, height=250, title="Trend: Success Rate")

    chart = alt.vconcat(
        alt.hconcat(snapshot_counts, snapshot_success, spacing=16),
        alt.hconcat(trend_counts, trend_success, spacing=16),
        spacing=22,
    ).properties(
        title=alt.Title(
            text=f"Lineout Analysis by {field_label}",
            subtitle="Use filter controls to slice by squad/season/game type and combine thrower/jumper/area/call filters.",
        )
    )

    chart.save(output_file)
    return chart


def lineout_analysis_chart_suite(db, output_dir="data/charts"):
    """Generate backend-native lineout analysis charts for key breakdown variables."""
    output_root = Path(output_dir)
    output_root.mkdir(parents=True, exist_ok=True)

    breakdowns = ["numbers", "area", "call", "call_type", "dummy", "jumper", "thrower"]
    charts = {}
    for breakdown in breakdowns:
        output_file = output_root / f"lineout_analysis_{breakdown}.json"
        chart = lineout_analysis_chart(db, breakdown=breakdown, output_file=str(output_file), bind_params=False)
        if chart is not None:
            charts[breakdown] = chart

    return charts


#################################
# League Analysis Charts
#################################
def league_history_progression_chart(db, output_file="data/charts/league_history_progression.json"):
    """Plot squad movement through league levels by season."""

    df = db.con.execute(
        """
        SELECT
            season,
            season_start_year,
            squad,
            league,
            level,
            rank
        FROM league_history
        WHERE squad IN ('1st', '2nd', '3rd')
        ORDER BY season_start_year, season, squad
        """
    ).df()

    if df.empty:
        print("No league_history rows found; skipping league history chart export.")
        return None

    df["level"] = pd.to_numeric(df["level"], errors="coerce")
    df["rank"] = pd.to_numeric(df["rank"], errors="coerce")

    non_rfu_seasons = {'2012/13', '2013/14', '2014/15', '2015/16'}
    df['is_non_rfu'] = (df['squad'] == '2nd') & (df['season'].isin(non_rfu_seasons))
    df['is_no_league'] = df['season'] == '2016/17'
    df['is_special'] = df['is_non_rfu'] | df['is_no_league']

    shield2_mask = df['is_non_rfu'] & df['league'].astype(str).str.contains('Shield 2', case=False, na=False)
    df.loc[shield2_mask, 'level'] = 7
    df.loc[df['is_non_rfu'] & ~shield2_mask, 'level'] = 8
    df.loc[df['is_no_league'], 'level'] = 8

    df = df.dropna(subset=["level"]).copy()
    if df.empty:
        print("No valid league_history levels after applying special-case rules; skipping league history chart export.")
        return None

    df["level"] = df["level"].astype(int)
    df = df[df['level'].between(5, 12)].copy()
    if df.empty:
        print("No league_history rows in level range after special-case rules; skipping league history chart export.")
        return None

    df["rank"] = df["rank"].astype("Int64")
    df = df.sort_values(["season_start_year", "season", "squad"]).copy()
    season_order = df["season"].drop_duplicates().tolist()

    # Add 2020/21 placeholder for visual gap during COVID-19 disruption
    if "2020/21" not in season_order:
        season_order.insert(season_order.index("2019/20") + 1, "2020/21")

    star_shape = "M-.1041-1.3497-.0786-1.4111-.0554-1.4668C-.0349-1.5161.0349-1.5161.0554-1.4668L.0786-1.4111.1041-1.3497.1083-1.3396.3827-.6799C.3913-.6591.4109-.645.4333-.6432L1.1455-.5861 1.1563-.5852 1.2226-.5799 1.2828-.5751C1.336-.5708 1.3576-.5044 1.317-.4697L1.2712-.4304 1.2207-.3871 1.2124-.3801.6698.0847C.6527.0994.6453.1223.6505.1442L.8162.8392.8188.8498.8342.9145.8482.9732C.8606 1.0251.8041 1.0661.7586 1.0383L.7071 1.0069.6503.9722.641.9665.0313.5941C.0121.5824-.0121.5824-.0313.5941L-.641.9665-.6503.9722-.707 1.0069-.7585 1.0383C-.8041 1.0661-.8606 1.0251-.8482.9732L-.8342.9145-.8187.8498-.8162.8392-.6504.1442C-.6452.1223-.6527.0994-.6698.0847L-1.2124-.3801-1.2206-.3871-1.2712-.4304-1.317-.4697C-1.3575-.5044-1.336-.5708-1.2828-.5751L-1.2226-.5799-1.1563-.5852-1.1454-.5861-.4333-.6432C-.4108-.645-.3913-.6592-.3827-.6799L-.1083-1.3396-.1041-1.3497Z"

    df["marker_shape"] = df["rank"].map(lambda value: star_shape if pd.notna(value) and int(value) == 1 else "circle")
    df["rank_label"] = df["rank"].map(lambda value: str(int(value)) if pd.notna(value) else "")
    df["rank_text_color"] = df["squad"].map({"1st": "#ffffff", "2nd": "#202946", "3rd": "#202946"}).fillna("#ffffff")
    df['special_label'] = ''
    df.loc[df['is_non_rfu'], 'special_label'] = 'Non-RFU league'
    df.loc[df['is_no_league'], 'special_label'] = 'No league'
    df['level_display_label'] = df['level'].map(lambda value: f"Level {int(value)}")
    df.loc[df['special_label'] != '', 'level_display_label'] = df.loc[df['special_label'] != '', 'special_label']
    plot_df = df[~df['is_no_league']].copy()

    level_name_df = pd.DataFrame(
        [
            {"level": 5, "historic": "National 3", "current": "Regional 1"},
            {"level": 6, "historic": "London 1", "current": "Regional 2"},
            {"level": 7, "historic": "London 2", "current": "Counties 1"},
            {"level": 8, "historic": "London 3", "current": "Counties 2"},
            {"level": 9, "historic": "Sussex 1", "current": "Counties 3"},
            {"level": 10, "historic": "Sussex 2", "current": "Counties 4"},
            {"level": 11, "historic": "Sussex 3", "current": "Counties 5"},
            {"level": 12, "historic": "Sussex 4", "current": "Counties 6"},
        ]
    )
    level_name_df["left_anchor"] = season_order[0]
    level_name_df["right_anchor"] = season_order[-1]

    color_scale = alt.Scale(domain=["1st", "2nd", "3rd"], range=["#202946", "#7d96e8", "#9ca3af"])

    base = alt.Chart(plot_df).encode(
        x=alt.X(
            "season:O",
            title="Season", 
            axis=alt.Axis(
                labelAngle=-45, 
                labelAlign="right", 
                offset=10,
            ),
            scale=alt.Scale(domain=season_order)
        ),
        y=alt.Y(
            "level:O",
            title=None,
            axis=alt.Axis(labelExpr="'Level ' + datum.value", grid=True, gridOpacity=0.5, gridColor="#d1d5db", gridWidth=2, ticks=False, domain=False, labelFontWeight="bold", labelFontSize=14),
        ),
        color=alt.Color("squad:N", scale=color_scale, legend=None),
        tooltip=[
            alt.Tooltip("season:N", title="Season"),
            alt.Tooltip("squad:N", title="Squad"),
            alt.Tooltip("league:N", title="League"),
            alt.Tooltip("level_display_label:N", title="Level"),
            alt.Tooltip("rank:O", title="Position"),
        ],
    )

    non_rfu_2nd_filter = "datum.is_non_rfu && datum.squad == '2nd'"

    lines = base.mark_line(strokeWidth=3).transform_filter(f"!({non_rfu_2nd_filter})")
    non_rfu_lines = base.mark_line(strokeWidth=3, yOffset=25).transform_filter(non_rfu_2nd_filter)
    points = base.mark_point(filled=True, strokeWidth=2, opacity=1, size=800).encode(
        fill=alt.condition("datum.squad == '3rd'", alt.value("#ffffff"), alt.Color("squad:N", scale=color_scale, legend=None)),
        stroke=alt.condition("datum.squad == '1st'", alt.value("#7d96e8"), alt.value("#202946")),
        shape=alt.Shape("marker_shape:N", scale=None, legend=None),
    ).transform_filter(f"!({non_rfu_2nd_filter})")
    non_rfu_points = base.mark_point(filled=True, strokeWidth=2, opacity=1, size=800, yOffset=25).encode(
        fill=alt.condition("datum.squad == '3rd'", alt.value("#ffffff"), alt.Color("squad:N", scale=color_scale, legend=None)),
        stroke=alt.condition("datum.squad == '1st'", alt.value("#7d96e8"), alt.value("#202946")),
        shape=alt.Shape("marker_shape:N", scale=None, legend=None),
    ).transform_filter(non_rfu_2nd_filter)

    special_cluster = plot_df[plot_df['is_non_rfu'] & (plot_df['squad'] == '2nd')].copy()
    if not special_cluster.empty:
        season_index = {season: idx for idx, season in enumerate(season_order)}
        special_cluster['season_idx'] = special_cluster['season'].map(season_index)
        season_start = season_order[int(special_cluster['season_idx'].min())]
        season_end = season_order[int(special_cluster['season_idx'].max())]
        level_start = int(special_cluster['level'].min())
        level_end = int(special_cluster['level'].max())
        special_enclosure_df = pd.DataFrame(
            [
                {
                    'season_start': season_start,
                    'season_end': season_end,
                    'level_start': level_start,
                    'level_end': level_end,
                    'label': 'Non-RFU leagues',
                }
            ]
        )
    else:
        special_enclosure_df = pd.DataFrame(columns=['season_start', 'season_end', 'level_start', 'level_end', 'label'])

    special_outline = alt.Chart(special_enclosure_df).mark_rect(
        fill="white",
        fillOpacity=0.5,
        stroke='#111111',
        strokeWidth=2,
        xOffset=-20,
        x2Offset=25,
        yOffset=0,
        y2Offset=50,
        cornerRadius=10,
    ).encode(
        x=alt.X('season_start:O', scale=alt.Scale(domain=season_order)),
        x2=alt.X2('season_end:O'),
        y=alt.Y('level_start:O'),
        y2=alt.Y2('level_end:O'),
    )

    special_outline_label = alt.Chart(special_enclosure_df).mark_text(
        align='right',
        baseline='top',
        color='#111111',
        fontSize=12,
        font='PT Sans Narrow',
        fontWeight='bold',
        dx=10,
        dy=5,
    ).encode(
        x=alt.X('season_end:O', scale=alt.Scale(domain=season_order)),
        y=alt.Y('level_start:O'),
        text=alt.Text('label:N'),
    )

    point_text = base.mark_text(font="PT Sans Narrow", fontSize=18, fontWeight="bold").encode(
        text=alt.Text("rank_label:N"),
        color=alt.Color("rank_text_color:N", scale=None, legend=None),
    ).transform_filter(f"!({non_rfu_2nd_filter})").transform_filter("!isValid(datum.is_current) || !datum.is_current")
    current_point_text = base.mark_text(font="PT Sans Narrow", fontSize=18, fontWeight="bold", fontStyle="italic").encode(
        text=alt.Text("rank_label:N"),
        color=alt.Color("rank_text_color:N", scale=None, legend=None),
    ).transform_filter(f"!({non_rfu_2nd_filter})").transform_filter("datum.is_current")
    non_rfu_text = base.mark_text(font="PT Sans Narrow", fontSize=18, fontWeight="bold", yOffset=25).encode(
        text=alt.Text("rank_label:N"),
        color=alt.Color("rank_text_color:N", scale=None, legend=None),
    ).transform_filter(non_rfu_2nd_filter).transform_filter("!isValid(datum.is_current) || !datum.is_current")
    non_rfu_current_text = base.mark_text(font="PT Sans Narrow", fontSize=18, fontWeight="bold", yOffset=25, fontStyle="italic").encode(
        text=alt.Text("rank_label:N"),
        color=alt.Color("rank_text_color:N", scale=None, legend=None),
    ).transform_filter(non_rfu_2nd_filter).transform_filter("datum.is_current")

    left_level_labels = alt.Chart(level_name_df).mark_text(
        align="left", baseline="middle", dx=-12, dy=10, color="#6b7280", fontSize=10, opacity=1.0, fontStyle="italic"
    ).encode(
        x=alt.X("left_anchor:N", sort=season_order),
        y=alt.Y("level:O"),
        text=alt.Text("historic:N"),
    )

    right_level_labels = alt.Chart(level_name_df).mark_text(
        align="right", baseline="middle", dx=12, dy=10, color="#6b7280", fontSize=10, opacity=1.0, fontStyle="italic"
    ).encode(
        x=alt.X("right_anchor:N", sort=season_order),
        y=alt.Y("level:O"),
        text=alt.Text("current:N"),
    )

    chart = alt.layer(left_level_labels, right_level_labels, lines, non_rfu_lines, special_outline, special_outline_label, points, non_rfu_points, point_text, current_point_text, non_rfu_text, non_rfu_current_text).properties(
        width=alt.Step(35),
        height=alt.Step(50),
        title=alt.Title(
            text="League History",
            subtitle="League level by season for 1st, 2nd, and 3rd XV.",
        ),
    ).resolve_scale(color="independent")

    chart.save(output_file)
    return chart


def _infer_egr_squad(team_name):
    if not isinstance(team_name, str):
        return None
    team = re.sub(r"[^a-z0-9]+", " ", team_name.strip().lower())
    team = re.sub(r"\s+", " ", team).strip()
    if not any(alias in team for alias in ("east grinstead", "e grinstead", "eg men", "egrfc")):
        return None
    if re.search(r"\b(ii|2nd|second)\b", team):
        return 2
    return 1


def _is_truthy_walkover(value):
    """Return True only for explicit walkover flags, not NaN/None placeholders."""

    if value is None:
        return False
    try:
        if pd.isna(value):
            return False
    except (TypeError, ValueError):
        pass

    if isinstance(value, bool):
        return value

    if isinstance(value, (int, float)):
        return value == 1

    token = re.sub(r"[^A-Z0-9]", "", str(value).upper())
    return token in {"TRUE", "T", "YES", "Y", "1", "HWO", "AWO", "WO", "WALKOVER"}


def _is_future_unplayed_fixture(row):
    """Treat any future fixture as unplayed, even if the source has placeholder scores."""
    match_date = pd.to_datetime(row.get("date"), errors="coerce")
    if pd.isna(match_date):
        return False

    if match_date.normalize() > pd.Timestamp.today().normalize():
        return True

    if _is_truthy_walkover(row.get("home_walkover")) or _is_truthy_walkover(row.get("away_walkover")):
        return False

    home_score = row.get("home_score")
    away_score = row.get("away_score")
    return pd.isna(home_score) or pd.isna(away_score)


def _load_league_table_rank_map(squad, season):
    """Load team->rank mapping from the same CSV league tables used by league_stats.py."""

    if squad not in (1, 2):
        return {}

    season_text = _normalize_rfu_season_label(season)
    season_match = re.match(r"^(\d{4})-(\d{4})$", season_text)
    if season_match:
        start_year, end_year = season_match.groups()
        season_token = f"{start_year}_{end_year[-2:]}"
    else:
        short_match = re.match(r"^(\d{4})-(\d{2})$", season_text)
        if not short_match:
            return {}
        start_year, end_short = short_match.groups()
        season_token = f"{start_year}_{end_short}"

    csv_file = Path(__file__).resolve().parent.parent / "data" / f"league_table_{season_token}_squad_{squad}.csv"
    if not csv_file.exists():
        return {}

    try:
        table_df = pd.read_csv(csv_file)
    except Exception:
        return {}

    if table_df.empty:
        return {}

    sample_cols = set(table_df.columns)
    team_col = "TEAM" if "TEAM" in sample_cols else "Team" if "Team" in sample_cols else None
    rank_col = "#" if "#" in sample_cols else "Rank" if "Rank" in sample_cols else "Pos" if "Pos" in sample_cols else None
    if not team_col or not rank_col:
        return {}

    rank_map = {}
    for _, row in table_df.iterrows():
        team_name = row.get(team_col)
        rank_value = pd.to_numeric(row.get(rank_col), errors="coerce")
        if pd.isna(rank_value) or not team_name:
            continue
        rank_map[str(team_name)] = int(rank_value)

    return rank_map


def _derive_league_result(row):
    if row["home_team"] == row["away_team"]:
        return "N/A"

    if _is_future_unplayed_fixture(row):
        return "To be played"

    if _is_truthy_walkover(row.get("home_walkover")):
        return "Home Win"
    if _is_truthy_walkover(row.get("away_walkover")):
        return "Away Win"

    home_score = row.get("home_score")
    away_score = row.get("away_score")
    if pd.isna(home_score) or pd.isna(away_score):
        return "To be played"

    pdiff = int(home_score) - int(away_score)
    if pdiff > 0:
        return "Home Win (LBP)" if pdiff <= 7 else "Home Win"
    if pdiff < 0:
        return "Away Win (LBP)" if abs(pdiff) <= 7 else "Away Win"
    return "Draw"


def _derive_unexpected_result(row, rank_map):
    """Classify result novelty based on pre-match table ranking expectations."""

    if row["home_team"] == row["away_team"]:
        return "N/A"

    result_simple = row.get("result_simple")
    if result_simple == "To be played":
        return "To be played"
    if result_simple == "Draw":
        return "Draw"
    if result_simple not in {"Home Win", "Away Win"}:
        return "N/A"

    home_rank = rank_map.get(row.get("home_team"))
    away_rank = rank_map.get(row.get("away_team"))
    if home_rank is None or away_rank is None:
        return "Expected result"

    if home_rank == away_rank:
        return "Expected result"

    higher_ranked_side = "home" if home_rank < away_rank else "away"
    winner_side = "home" if result_simple == "Home Win" else "away"

    if winner_side == higher_ranked_side:
        return "Expected result"

    return "Upset (Away Win)" if winner_side == "away" else "Upset (Home Win)"


def _normalize_rfu_season_label(season):
    """Normalise RFU season labels for stable filenames/index keys.

    Examples:
    - 2021/22 -> 2021-2022
    - 2021-22 -> 2021-2022
    - 2024-2025 -> 2024-2025
    """

    text = str(season or "").strip()
    match_short = re.match(r"^(\d{4})[/-](\d{2})$", text)
    if match_short:
        start = int(match_short.group(1))
        end = int(match_short.group(2))
        end_full = (start // 100) * 100 + end
        if end_full < start:
            end_full += 100
        return f"{start}-{end_full}"

    match_long = re.match(r"^(\d{4})[/-](\d{4})$", text)
    if match_long:
        return f"{match_long.group(1)}-{match_long.group(2)}"

    return text.replace("/", "-")


def _league_score_coverage(con):
    """Return (total_league_rows, rows_with_scores) for games_rfu in a connection."""

    total_rows, with_scores = con.execute(
        """
        SELECT
            COUNT(*) AS total_rows,
            SUM(CASE WHEN home_score IS NOT NULL AND away_score IS NOT NULL THEN 1 ELSE 0 END) AS with_scores
        FROM games_rfu
        WHERE league IS NOT NULL
        """
    ).fetchone()

    return int(total_rows or 0), int(with_scores or 0)


def _select_league_source_connection(db):
    """Pick the backend DB connection with the best games_rfu score coverage.

    This prevents league chart specs being generated from a stale primary DB when
    the fallback backend DB has fresher RFU scores.
    """

    active_con = db.con
    best_con = active_con
    best_label = "active"
    best_total, best_scores = _league_score_coverage(active_con)
    opened_connections = []

    root = Path(__file__).resolve().parent.parent
    candidate_paths = [
        root / "data" / "egrfc_backend.duckdb",
        root / "data" / "egrfc_backend_alt.duckdb",
    ]

    active_db_path = None
    if hasattr(db, "config") and getattr(db.config, "db_path", None):
        active_db_path = (root / db.config.db_path).resolve()

    for candidate in candidate_paths:
        try:
            resolved_candidate = candidate.resolve()
        except FileNotFoundError:
            continue

        if active_db_path is not None and resolved_candidate == active_db_path:
            continue
        if not candidate.exists():
            continue

        try:
            con = duckdb.connect(str(candidate), read_only=True)
            opened_connections.append(con)
            total_rows, with_scores = _league_score_coverage(con)
        except Exception:
            continue

        if with_scores > best_scores:
            best_con = con
            best_label = candidate.name
            best_total = total_rows
            best_scores = with_scores

    return best_con, best_label, best_total, best_scores, opened_connections


def league_results_chart(db, season="2024-2025", league="Counties 1 Surrey/Sussex", output_file="data/charts/league_results.json", squad=None):
    """Create league results matrix chart from canonical backend data."""

    df = db.con.execute(
        """
        SELECT
            match_id,
            date,
            home_team,
            away_team,
            home_score,
            away_score,
            home_walkover,
            away_walkover
        FROM games_rfu
        WHERE season = ? AND league = ?
        ORDER BY date DESC
        """,
        [season, league],
    ).df()

    if df.empty:
        print(f"No league data found for {season} {league}")
        return None

    teams = sorted(set(df["home_team"].dropna().unique()) | set(df["away_team"].dropna().unique()))

    import itertools

    matrix_df = pd.DataFrame(list(itertools.product(teams, repeat=2)), columns=["home_team", "away_team"])
    matrix_df = matrix_df.merge(df, on=["home_team", "away_team"], how="left")

    matrix_df["result"] = matrix_df.apply(_derive_league_result, axis=1)

    def _score_parts(row):
        if row["home_team"] == row["away_team"]:
            return ("", "", "")

        if _is_future_unplayed_fixture(row):
            return ("", "", "")

        if _is_truthy_walkover(row.get("home_walkover")):
            return ("WO", "", "HWO")
        if _is_truthy_walkover(row.get("away_walkover")):
            return ("", "WO", "AWO")

        home_score = row.get("home_score")
        away_score = row.get("away_score")
        if pd.notna(home_score) and pd.notna(away_score):
            return (str(int(home_score)), str(int(away_score)), "")

        return ("", "", "")

    score_parts = matrix_df.apply(_score_parts, axis=1)
    matrix_df[["home_score_text", "away_score_text", "wo_result"]] = pd.DataFrame(
        score_parts.tolist(), index=matrix_df.index
    )
    matrix_df["score_text"] = matrix_df.apply(
        lambda row: f"{row['home_score_text']}-{row['away_score_text']}"
        if row["home_score_text"] and row["away_score_text"]
        else row["home_score_text"] or row["away_score_text"],
        axis=1,
    )

    completed_df = df.dropna(subset=["home_score", "away_score"]).copy()
    if completed_df.empty:
        pd_map = {}
    else:
        completed_df["home_pd"] = completed_df["home_score"] - completed_df["away_score"]
        completed_df["away_pd"] = completed_df["away_score"] - completed_df["home_score"]
        home_pd = completed_df.groupby("home_team", as_index=True)["home_pd"].sum()
        away_pd = completed_df.groupby("away_team", as_index=True)["away_pd"].sum()
        pd_map = pd.concat([home_pd, away_pd]).groupby(level=0).sum().to_dict()

    matrix_df["display_text"] = matrix_df["score_text"]
    matrix_df["is_diagonal"] = matrix_df["home_team"] == matrix_df["away_team"]
    diagonal_mask = matrix_df["home_team"] == matrix_df["away_team"]
    matrix_df.loc[diagonal_mask, "display_text"] = matrix_df.loc[diagonal_mask, "home_team"].map(
        lambda team: f"{int(pd_map.get(team, 0)):+d}"
    )

    matrix_df["result_simple"] = matrix_df["result"].map(
        lambda value: "Home Win" if str(value).startswith("Home Win")
        else "Away Win" if str(value).startswith("Away Win")
        else "Draw" if value == "Draw"
        else "To be played" if value == "To be played"
        else "N/A"
    )

    rank_map = _load_league_table_rank_map(squad, season)
    matrix_df["unexpected_result"] = matrix_df.apply(lambda row: _derive_unexpected_result(row, rank_map), axis=1)
    matrix_df["unexpected_opacity"] = matrix_df["unexpected_result"].map(
        {
            "Expected result": 0.25,
            "Upset (Home Win)": 0.75,
            "Upset (Away Win)": 1.0,
            "Draw": 0.75,
            "To be played": 1.,
            "N/A": 1.,
        }
    ).fillna(0.25)

    highlight = alt.selection_point(fields=["home_team"], on="click", clear="dblclick", empty="none", value=None)
    predicate = f"datum.home_team == {highlight.name}.home_team || datum.away_team == {highlight.name}.home_team"
    visible_predicate = f"{predicate} || !isValid({highlight.name}.home_team)"
    text_color = alt.condition(
        f"({visible_predicate}) && datum.unexpected_result == 'Expected result'",
        alt.value("black"),
        alt.value("white"),
    )

    if rank_map:
        team_order = sorted(teams, key=lambda team: (rank_map.get(team, 999), team))
    else:
        team_order = sorted(teams)

    title_text = f"{league} Results"

    base = alt.Chart(matrix_df)
    heatmap = base.mark_rect().encode(
        x=alt.X("away_team:N", title="Away Team", sort=team_order[::-1], axis=alt.Axis(labelAngle=30, orient="top", ticks=False, domain=False, grid=False)),
        y=alt.Y("home_team:N", title="Home Team", sort=team_order, axis=alt.Axis(ticks=False, domain=False, grid=False)),
        color=alt.Color(
            "unexpected_result:N",
            scale=alt.Scale(
                domain=["Expected result", "Upset (Home Win)", "Upset (Away Win)", "Draw", "To be played", "N/A"],
                range=["#146f1444", "#991515bb", "#991515", "goldenrod", "white", "black"],
            ),
            title=None,
            legend=alt.Legend(
                orient="bottom",
                symbolStrokeColor="black",
                symbolStrokeWidth=1,
                values=["Upset (Away Win)", "Draw", "Expected result"],
                labelExpr="datum.value === 'Upset (Away Win)' ? 'Upset' : datum.value",
                offset=16,
                labelLimit=220,
            )
        ),
        opacity=alt.condition(visible_predicate, alt.value(1.0), alt.value(0.1), legend=None),
        tooltip=[
            alt.Tooltip("home_team:N", title="Home"),
            alt.Tooltip("away_team:N", title="Away"),
            alt.Tooltip("home_score_text:N", title="Home Score"),
            alt.Tooltip("away_score_text:N", title="Away Score"),
            alt.Tooltip("result:N", title="Result"),
            alt.Tooltip("unexpected_result:N", title="Unexpectedness"),
            alt.Tooltip("date:T", title="Date", format="%d %b %Y"),
        ],
    )

    text_base = base.encode(
        x=alt.X("away_team:N", sort=team_order[::-1]),
        y=alt.Y("home_team:N", sort=team_order),
        color=text_color
    )   

    text_home_regular = text_base.transform_filter("datum.home_score_text != '' && datum.home_score_text != 'WO'").mark_text(
        size=15,
        xOffset=-10,
        yOffset=5,
        fontWeight="bold",
    ).encode(
        text=alt.Text("home_score_text:N"),
    )

    text_home_wo = text_base.transform_filter("datum.home_score_text == 'WO'").mark_text(
        size=12,
        xOffset=-10,
        yOffset=5,
    ).encode(
        text=alt.Text("home_score_text:N"),
    )

    text_away_regular = text_base.transform_filter("datum.away_score_text != '' && datum.away_score_text != 'WO'").mark_text(
        size=14,
        xOffset=10,
        yOffset=-5,
        fontStyle="italic",
    ).encode(
        text=alt.Text("away_score_text:N"),
    )

    text_away_wo = text_base.transform_filter("datum.away_score_text == 'WO'").mark_text(
        size=12,
        xOffset=10,
        yOffset=-5,
    ).encode(
        text=alt.Text("away_score_text:N"),
    )

    diagonal_df = matrix_df[matrix_df["is_diagonal"]].copy()
    diagonal_df = diagonal_df.where(pd.notna(diagonal_df), None)
    text_pd = alt.Chart(diagonal_df).mark_text(size=16, color="white", fontWeight="bold").encode(
        x=alt.X("away_team:N", sort=team_order[::-1]),
        y=alt.Y("home_team:N", sort=team_order),
        text=alt.Text("display_text:N"),
        tooltip=[
            alt.Tooltip("home_team:N", title="Team"),
            alt.Tooltip("display_text:N", title="Points Difference"),
        ],
    )

    chart = alt.layer(
        heatmap,
        text_away_regular,
        text_away_wo,
        text_home_regular,
        text_home_wo,
        text_pd,
    ).properties(
        width=alt.Step(50),
        height=alt.Step(35),
        title=alt.Title(
            text=title_text,
            subtitle=[
                "Summary of every league result with teams sorted by current table position.",
                "Diagonal values are total points difference by team.",
                "Upsets (where the lower-ranked team won) are shaded red, darker for away wins."
            ],
        )
    ).configure_view(stroke=None).add_params(highlight)

    chart.save(output_file)
    return chart


def export_league_context_chart_specs(db, output_dir="data/charts", squads=("1st",)):
    """Export league squad-size and continuity context specs for squad-stats page."""

    def _parse_squad(value):
        text = str(value).strip().lower()
        if text in {"1", "1st", "first"}:
            return 1, "1st"
        if text in {"2", "2nd", "second"}:
            return 2, "2nd"
        raise ValueError(f"Unsupported squad value: {value}")

    output_root = Path(output_dir)
    output_root.mkdir(parents=True, exist_ok=True)

    exports = {}

    for squad in squads:
        squad_num, squad_label = _parse_squad(squad)

        players_per_team = db.con.execute(
            """
            SELECT
                season AS Season,
                team AS Team,
                unit AS Unit,
                players AS "Total Players"
            FROM v_rfu_squad_size
            WHERE squad = ?
            ORDER BY season, team, unit
            """,
            [squad_label],
        ).df()

        average_retention = db.con.execute(
            """
            SELECT
                season AS Season,
                team AS Team,
                unit AS Unit,
                average_retention AS "Average Retention"
            FROM v_rfu_average_retention
            WHERE squad = ?
            ORDER BY season, team, unit
            """,
            [squad_label],
        ).df()

        if players_per_team.empty or average_retention.empty:
            print(f"Skipping league comparison chart specs for {squad_label}: no RFU context rows available.")
            continue

        players_per_team["IsEGR"] = players_per_team["Team"].astype(str).str.startswith("East Grinstead")
        average_retention["IsEGR"] = average_retention["Team"].astype(str).str.startswith("East Grinstead")

        eg_players = players_per_team[players_per_team["IsEGR"]].copy()
        eg_retention = average_retention[average_retention["IsEGR"]].copy()
        if eg_players.empty or eg_retention.empty:
            print(f"Skipping league comparison chart specs for {squad_label}: no East Grinstead rows available.")
            continue

        squad_size_trend = (
            players_per_team
            .groupby(["Season", "Unit"], as_index=False)
            .agg(
                **{
                    "League Min": ("Total Players", "min"),
                    "League Max": ("Total Players", "max"),
                    "League Average": ("Total Players", "mean"),
                }
            )
            .merge(
                eg_players[["Season", "Unit", "Team", "Total Players", "IsEGR"]],
                on=["Season", "Unit"],
                how="inner",
            )
        )

        continuity_trend = (
            average_retention
            .groupby(["Season", "Unit"], as_index=False)
            .agg(
                **{
                    "League Min": ("Average Retention", "min"),
                    "League Max": ("Average Retention", "max"),
                    "League Average": ("Average Retention", "mean"),
                }
            )
            .merge(
                eg_retention[["Season", "Unit", "Team", "Average Retention", "IsEGR"]],
                on=["Season", "Unit"],
                how="inner",
            )
        )

        squad_size_y = alt.Y(
            "Team:N",
            sort=alt.SortField(field="Total Players", order="descending"),
            title=None,
            axis=alt.Axis(labels=False, ticks=False, domain=False),
        )

        continuity_y = alt.Y(
            "Team:N",
            sort=alt.SortField(field="Average Retention", order="descending"),
            title=None,
            axis=alt.Axis(labels=False, ticks=False, domain=False),
        )

        squad_size_chart = alt.layer(
            alt.Chart(players_per_team)
            .mark_bar(strokeWidth=2)
            .encode(
                x=alt.X("Total Players:Q", title="Squad Size"),
                y=squad_size_y,
                color=alt.condition(
                    alt.datum.IsEGR,
                    alt.value("#202946"),
                    alt.value("#991515"),
                ),
                tooltip=["Team", "Season", "Unit", alt.Tooltip("Total Players:Q", title="Total Players")],
            ),
            alt.Chart(players_per_team)
            .mark_text(align="left", baseline="middle", dx=6, fontSize=13, color="white")
            .encode(
                x=alt.XDatum(0),
                y=squad_size_y,
                text="Team:N",
                opacity=alt.condition(
                    alt.datum.IsEGR,
                    alt.value(1),
                    alt.value(0.5),
                ),
            ),
        ).properties(width=180, height=400)

        continuity_chart = alt.layer(
            alt.Chart(average_retention)
            .mark_bar(strokeWidth=2)
            .encode(
                x=alt.X("Average Retention:Q", title="Average Returners"),
                y=continuity_y,
                color=alt.condition(
                    alt.datum.IsEGR,
                    alt.value("#202946"),
                    alt.value("#991515"),
                ),
                tooltip=[
                    "Team",
                    "Season",
                    "Unit",
                    alt.Tooltip("Average Retention:Q", title="Average Returners", format=".2f"),
                ],
            ),
            alt.Chart(average_retention)
            .mark_text(align="left", baseline="middle", dx=6, fontSize=13, color="white")
            .encode(
                x=alt.XDatum(0),
                y=continuity_y,
                text="Team:N",
                opacity=alt.condition(
                    alt.datum.IsEGR,
                    alt.value(1),
                    alt.value(0.5),
                ),
            ),
        ).properties(width=180, height=400)

        squad_size_trend_chart = alt.layer(
            # Background rule highlights the selected season column (isSelected injected by JS).
            alt.Chart(squad_size_trend)
            .transform_filter("datum.isSelected && datum.Unit === 'Total'")
            .mark_rule(strokeWidth=32, color="rgba(125, 150, 232, 0.18)")
            .encode(x=alt.X("Season:N")),
            alt.Chart(squad_size_trend)
            .mark_area(color="#991515", opacity=0.2)
            .encode(
                x=alt.X("Season:N", title="Season"),
                y=alt.Y("League Min:Q", title="Squad Size"),
                y2="League Max:Q",
                tooltip=[
                    alt.Tooltip("Season:N", title="Season"),
                    alt.Tooltip("Unit:N", title="Unit"),
                    alt.Tooltip("League Min:Q", title="League Min", format=".0f"),
                    alt.Tooltip("League Max:Q", title="League Max", format=".0f"),
                    alt.Tooltip("League Average:Q", title="League Average", format=".1f"),
                ],
            ),
            alt.Chart(squad_size_trend)
            .mark_line(color="gray", strokeDash=[5, 5], strokeWidth=2)
            .encode(
                x=alt.X("Season:N"),
                y=alt.Y("League Average:Q", axis=alt.Axis(orient="right")),
                detail="Unit:N",
            ),
            alt.Chart(squad_size_trend)
            .mark_line(point={"size": 100}, strokeWidth=3)
            .encode(
                x=alt.X("Season:N"),
                y=alt.Y("Total Players:Q"),
                color=alt.condition(
                    alt.datum.IsEGR,
                    alt.value("#202946"),
                    alt.value("#991515"),
                ),
                detail="Unit:N",
                tooltip=[
                    alt.Tooltip("Season:N", title="Season"),
                    alt.Tooltip("Unit:N", title="Unit"),
                    alt.Tooltip("Total Players:Q", title="East Grinstead", format=".0f"),
                ],
            ),
            # Selected-season EGR point overlay.
            alt.Chart(squad_size_trend)
            .transform_filter("datum.isSelected && datum.IsEGR")
            .mark_point(filled=True, size=200, color="#202946", stroke="#7d96e8", strokeWidth=3)
            .encode(
                x=alt.X("Season:N"),
                y=alt.Y("Total Players:Q"),
                detail="Unit:N",
            ),
        ).properties(width=alt.Step(45), height=400)

        continuity_trend_chart = alt.layer(
            alt.Chart(continuity_trend)
            .mark_area(color="#991515", opacity=0.2)
            .encode(
                x=alt.X("Season:N", title="Season"),
                y=alt.Y("League Min:Q", title="Average Returners"),
                y2="League Max:Q",
                tooltip=[
                    alt.Tooltip("Season:N", title="Season"),
                    alt.Tooltip("Unit:N", title="Unit"),
                    alt.Tooltip("League Min:Q", title="League Min", format=".2f"),
                    alt.Tooltip("League Max:Q", title="League Max", format=".2f"),
                    alt.Tooltip("League Average:Q", title="League Average", format=".2f"),
                ],
            ),
            alt.Chart(continuity_trend)
            .mark_line(color="gray", strokeDash=[5, 5], strokeWidth=2)
            .encode(
                x=alt.X("Season:N"),
                y=alt.Y("League Average:Q", axis=alt.Axis(orient="right")),
                detail="Unit:N",
            ),
            alt.Chart(continuity_trend)
            .mark_line(point={"size": 100}, strokeWidth=3)
            .encode(
                x=alt.X("Season:N"),
                y=alt.Y("Average Retention:Q"),
                color=alt.condition(
                    alt.datum.IsEGR,
                    alt.value("#202946"),
                    alt.value("#991515"),
                ),
                opacity=alt.condition(
                    alt.datum.IsEGR,
                    alt.value(1),
                    alt.value(0.5),
                ),
                detail="Unit:N",
                tooltip=[
                    alt.Tooltip("Season:N", title="Season"),
                    alt.Tooltip("Unit:N", title="Unit"),
                    alt.Tooltip("Average Returners:Q", title="East Grinstead", format=".2f"),
                ],
            ),
            # Background rule highlights the selected season column (isSelected injected by JS).
            alt.Chart(continuity_trend)
            .transform_filter("datum.isSelected && datum.Unit === 'Total'")
            .mark_rule(strokeWidth=32, color="rgba(125, 150, 232, 0.18)")
            .encode(x=alt.X("Season:N")),
            # Selected-season EGR point overlay.
            alt.Chart(continuity_trend)
            .transform_filter("datum.isSelected && datum.IsEGR")
            .mark_point(filled=True, size=200, color="#202946", stroke="#7d96e8", strokeWidth=3)
            .encode(
                x=alt.X("Season:N"),
                y=alt.Y("Average Retention:Q"),
                detail="Unit:N",
            ),
        ).properties(width=alt.Step(45), height=400)

        squad_size_context_chart = alt.hconcat(
            squad_size_chart,
            squad_size_trend_chart,
            spacing=18,
        ).resolve_scale(y="independent").properties(
            title=alt.Title(
                text="League Squad Size",
                subtitle="Comparison for the selected season alongside East Grinstead trend by unit.",
            )
        )

        continuity_context_chart = alt.hconcat(
            continuity_chart,
            continuity_trend_chart,
            spacing=18,
        ).resolve_scale(y="independent").properties(
            title=alt.Title(
                text="League Squad Returners",
                subtitle="Comparison for the selected season alongside East Grinstead trend by unit.",
            )
        )

        size_file = output_root / f"league_squad_size_context_{squad_num}s.json"
        continuity_file = output_root / f"league_continuity_context_{squad_num}s.json"
        squad_size_context_chart.save(str(size_file))
        continuity_context_chart.save(str(continuity_file))

        exports[f"{squad_num}s"] = {
            "squad_size_file": size_file.name,
            "continuity_file": continuity_file.name,
        }

    return exports


def export_league_results_chart_specs(db, output_dir="data/charts"):
    """Export season/squad league results matrix specs from backend data."""

    source_con, source_label, total_rows, scored_rows, opened_connections = _select_league_source_connection(db)
    if source_label != "active":
        print(
            "League chart export is using "
            f"{source_label} for games_rfu scores ({scored_rows}/{total_rows} scored fixtures)."
        )

    try:
        league_rows = source_con.execute(
        """
        SELECT season, league, home_team, away_team
        FROM games_rfu
        WHERE league IS NOT NULL
        """
        ).df()

        if league_rows.empty:
            print("No league fixtures found in games_rfu; skipping league results chart exports.")
            return {}

        pairs = []
        for _, row in league_rows.iterrows():
            season = row["season"]
            league = row["league"]
            squads = {
                _infer_egr_squad(row["home_team"]),
                _infer_egr_squad(row["away_team"]),
            }
            for squad in squads:
                if squad in (1, 2):
                    pairs.append({"season": season, "league": league, "squad": squad})

        if not pairs:
            print("No East Grinstead league fixtures found; skipping league results chart exports.")
            return {}

        pair_df = pd.DataFrame(pairs)
        pair_df = (
            pair_df.groupby(["season", "squad", "league"], as_index=False)
            .size()
            .rename(columns={"size": "egr_matches"})
            .sort_values(["season", "squad", "egr_matches"], ascending=[True, True, False])
        )
        selected_pairs = pair_df.drop_duplicates(["season", "squad"], keep="first")

        output_root = Path(output_dir)
        output_root.mkdir(parents=True, exist_ok=True)
        exports = {}

        # Build a thin proxy so league_results_chart can use the selected connection.
        source_db = db if source_con is db.con else type("_LeagueSourceDB", (), {"con": source_con})()

        for _, row in selected_pairs.iterrows():
            season = row["season"]
            season_key = _normalize_rfu_season_label(season)
            squad = int(row["squad"])
            league = row["league"]

            filename = f"league_results_{squad}s_{season_key}.json"
            output_file = output_root / filename

            chart = league_results_chart(
                source_db,
                season=season,
                league=league,
                output_file=str(output_file),
                squad=squad,
            )

            if chart is not None:
                exports.setdefault(season_key, {})[str(squad)] = {
                    "league": league,
                    "file": filename,
                }

        if exports:
            index_file = output_root / "league_results_index.json"
            with open(index_file, "w", encoding="utf-8") as f:
                json.dump(exports, f, indent=2)

        return exports
    finally:
        for con in opened_connections:
            try:
                con.close()
            except Exception:
                pass
