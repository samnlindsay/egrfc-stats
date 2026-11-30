(() => {
    'use strict';
    const element = id => document.getElementById(id);
    const escape = value => String(value ?? '').replace(/[&<>"']/g, character => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[character]));
    const number = value => Number(value || 0).toLocaleString('en-GB');
    const state = { view: 'players', club: '', squad: '', seasonFrom: '', seasonTo: '', search: '', multi: false, player: '', limit: 80 };
    let data;
    let profiles;
    let people;
    let comparedTeams = new Set([7134, 7136]);
    let leagueChartView;
    let leagueFocus = 0;
    let leagueChartVersion = 0;
    let leaguePage = 1;
    let leagueRecords = [];
    const leaguePageSize = 15;
    const clubColours = ['#166b42', '#a32b35', '#295c98', '#925b24', '#745296', '#008477', '#b34418', '#44505c', '#9c386b', '#547717', '#205567', '#b13f5d', '#555e9c', '#6a5825', '#007b87', '#7d462d', '#48693b', '#704665', '#2067a4', '#806633'];
    const CLUB_COLOUR_SCHEMES = {
        'East Grinstead': { primary: '#202946', secondary: '#7d96e8', text: '#ffffff', secondaryText: '#202946' },
        "Horsham": {primary: '#00bb00', secondary: '#ffffff', text: '#000000', secondaryText: '#00bb00'},
        "Eastbourne": {primary: '#110055', secondary: '#ffcc00', text: '#000000', secondaryText: '#ffcc00'},
        "Brighton": {primary: '#001155', secondary: '#aa0000', text: '#ffffff', secondaryText: '#0055aa'},
        "Lewes": {primary: '#000088', secondary: '#ffffff', text: '#ffffff', secondaryText: '#000088'},
        "Burgess Hill": {primary: '#000000', secondary: '#ff8800', text: '#ffffff', secondaryText: '#000000'},
        "Pulborough": {primary: '#000000', secondary: '#ffffff', text: '#ffffff', secondaryText: '#000000'}
    };
    const teamScheme = team => {
        const fallback = clubColours[[...new Set(data.teams.map(row => row.club_name))].sort().indexOf(team.club_name) % clubColours.length];
        const scheme = { primary: fallback, secondary: fallback, text: '#ffffff', secondaryText: '#ffffff', ...CLUB_COLOUR_SCHEMES[team.club_name] };
        return team.squad === '2nd XV' ? { fill: scheme.secondary, stroke: scheme.primary, text: scheme.secondaryText } : { fill: scheme.primary, stroke: scheme.secondary, text: scheme.text };
    };
    const teamColour = team => { const scheme = teamScheme(team); return /^#(?:fff|ffffff)$/i.test(scheme.fill) ? scheme.stroke : scheme.fill; };
    const matchesSeason = row => (!state.seasonFrom || row.season >= state.seasonFrom) && (!state.seasonTo || row.season <= state.seasonTo);
    const matches = row => (!state.club || row.club_name === state.club) && (!state.squad || row.squad === state.squad) && matchesSeason(row);
    const logo = team => `<img class="team-logo" src="https://images.englandrugby.com/club_images/${Number(team.team_id)}.png" alt="${escape(team.club_name)} logo" loading="lazy">`;
    const teamCell = team => `<div class="team-cell">${logo(team)}<span>${escape(team.team_name)}</span></div>`;
    const shortSeason = season => season.replace(/^(\d{4})-(\d{2})(\d{2})$/, '$1/$3');
    const positionOrder = ['prop', 'hooker', 'second row', 'flanker', 'number 8', 'scrum half', 'fly half', 'centre', 'wing', 'full back', 'substitute'];
    const positionLabel = position => position.charAt(0).toUpperCase() + position.slice(1);

    function setView(view) {
        state.view = ['players', 'leagues'].includes(view) ? view : 'players';
        for (const button of document.querySelectorAll('[data-view]')) {
            const active = button.dataset.view === state.view;
            button.setAttribute('aria-selected', String(active));
            button.tabIndex = active ? 0 : -1;
            element(`view-${button.dataset.view}`).hidden = !active;
        }
        const url = new URL(location.href);
        url.hash = state.view;
        if (state.player) url.searchParams.set('player', state.player);
        else url.searchParams.delete('player');
        history.replaceState(null, '', url);
    }

    function renderMetrics() {
        const rows = data.player_seasons.filter(matches);
        const seasonRows = data.club_seasons.filter(matches);
        const values = [
            [new Set(rows.map(row => row.player_key)).size, 'Named players'],
            [seasonRows.reduce((total, row) => total + row.recorded_games, 0), 'Recorded team-games'],
            [new Set(seasonRows.map(row => row.season)).size, 'Seasons'],
            [new Set(rows.filter(row => people.get(row.player_key).clubs.size > 1).map(row => row.player_key)).size, 'Multi-club name matches'],
        ];
        element('metrics').innerHTML = values.map(([value, label]) => `<div class="metric"><strong>${number(value)}</strong><span>${label}</span></div>`).join('');
    }

    function renderPlayerList() {
        const candidates = new Map();
        for (const row of data.player_seasons.filter(matches)) {
            const person = people.get(row.player_key);
            if (state.multi && person.clubs.size < 2) continue;
            if (state.search && !person.name.toLocaleLowerCase().includes(state.search.toLocaleLowerCase())) continue;
            candidates.set(row.player_key, person);
        }
        const list = [...candidates.entries()].sort((first, second) => second[1].appearances - first[1].appearances || first[1].name.localeCompare(second[1].name));
        element('playerCount').textContent = `${number(list.length)} player${list.length === 1 ? '' : 's'}`;
        element('playerList').innerHTML = list.slice(0, state.limit).map(([key, person]) => `<button class="player-option ${key === state.player ? 'active' : ''}" data-player="${escape(key)}" aria-pressed="${key === state.player}"><strong>${escape(person.name)}</strong><span>${number(person.appearances)} appearances · ${person.clubs.size} club${person.clubs.size === 1 ? '' : 's'}</span></button>`).join('') || '<p class="empty-state">No matching players.</p>';
        element('morePlayers').hidden = list.length <= state.limit;
        if (!state.player && list.length) {
            state.player = list[0][0];
            renderPlayerProfile();
        }
    }

    function renderPlayerProfile() {
        const person = people.get(state.player);
        if (!person) {
            element('playerProfile').innerHTML = '<p class="empty-state">No recorded player selected.</p>';
            element('positionBreakdown').innerHTML = '';
            element('careerTimeline').innerHTML = '';
            element('squadSplit').innerHTML = '';
            return;
        }
        const rows = person.rows;
        const recordedSeasons = [...new Set(rows.map(row => row.season))].sort();
        const firstYear = Number(recordedSeasons[0].slice(0, 4));
        const lastYear = Number(recordedSeasons[recordedSeasons.length - 1].slice(0, 4));
        const seasons = Array.from({ length: lastYear - firstYear + 1 }, (_, index) => `${firstYear + index}-${firstYear + index + 1}`);
        const teams = [...new Set(rows.map(row => row.team_id))].map(identifier => profiles.get(identifier)).sort((first, second) => first.club_name.localeCompare(second.club_name) || first.squad.localeCompare(second.squad));
        const firstDate = rows.reduce((first, row) => row.first_date < first ? row.first_date : first, rows[0].first_date);
        const clubs = [...person.clubs];
        element('playerProfile').innerHTML = `<div class="profile-heading"><p class="eyebrow">RECORDED CAREER</p><h2>${escape(person.name)}</h2><div class="profile-meta"><span><strong>${number(person.appearances)}</strong> appearances</span><span><strong>${number(rows.reduce((total, row) => total + row.starts, 0))}</strong> starts</span><span><strong>${recordedSeasons.length}</strong> season${recordedSeasons.length === 1 ? '' : 's'}</span><span>First recorded: ${escape(firstDate)}</span></div><div class="profile-clubs">${clubs.map(club => { const team = teams.find(team => team.club_name === club); return `<span class="profile-club">${logo(team)}${escape(club)}</span>`; }).join('')}</div></div>`;
        const totals = {};
        for (const row of rows) for (const [position, count] of Object.entries(row.positions || {})) totals[position] = (totals[position] || 0) + count;
        const formatPositions = positions => positionOrder.filter(position => positions[position]).map(position => `${escape(positionLabel(position))} <strong>${number(positions[position])}</strong>`).join('<span class="position-separator" aria-hidden="true"> / </span>') || 'Not recorded';
        element('positionBreakdown').innerHTML = `<div class="section-heading"><h2>Positions</h2><span class="muted">All recorded teams and seasons</span></div><p class="position-totals">${formatPositions(totals)}</p><p class="data-note">Starting lineup positions are grouped; substitute listings do not identify the position played.</p><div class="table-scroll position-table"><table><thead><tr><th>Season</th><th>Team</th><th>Recorded positions</th></tr></thead><tbody>${[...rows].sort((first, second) => second.season.localeCompare(first.season) || first.team_name.localeCompare(second.team_name)).map(row => `<tr><td>${shortSeason(row.season)}</td><td>${teamCell(row)}</td><td>${formatPositions(row.positions || {})}</td></tr>`).join('')}</tbody></table></div>`;
        const maximum = Math.max(...rows.map(row => row.appearances), 1);
        element('careerTimeline').innerHTML = `<div class="section-heading"><h2>Career Timeline</h2><span class="muted">All recorded teams and seasons</span></div><div class="table-scroll timeline"><table style="min-width:${190 + seasons.length * 75}px"><thead><tr><th>Team</th>${seasons.map(season => `<th>${shortSeason(season)}</th>`).join('')}</tr></thead><tbody>${teams.map(team => `<tr><td>${teamCell(team)}</td>${seasons.map(season => {
            const record = rows.find(row => row.team_id === team.team_id && row.season === season);
            return `<td>${record ? `<span class="heat-cell" style="background:rgba(20,111,20,${0.08 + record.appearances / maximum * 0.42})" title="${record.appearances} appearances, ${record.starts} starts">${record.appearances}</span>` : '<span class="muted" title="No recorded appearances">&ndash;</span>'}</td>`;
        }).join('')}</tr>`).join('')}</tbody></table></div>`;
        const clubTotals = new Map();
        for (const row of rows) clubTotals.set(row.club_name, (clubTotals.get(row.club_name) || 0) + row.appearances);
        element('squadSplit').innerHTML = `<div class="section-heading"><h2>Club & Squad Split</h2></div><div class="table-scroll"><table><thead><tr><th>Team</th><th>Squad</th><th>Appearances</th><th>Starts</th><th>Share at club</th></tr></thead><tbody>${teams.map(team => {
            const teamRows = rows.filter(row => row.team_id === team.team_id);
            const appearances = teamRows.reduce((total, row) => total + row.appearances, 0);
            const starts = teamRows.reduce((total, row) => total + row.starts, 0);
            const share = Math.round(appearances / clubTotals.get(team.club_name) * 100);
            return `<tr><td>${teamCell(team)}</td><td>${escape(team.squad)}</td><td>${appearances}</td><td>${starts}</td><td>${share}%<div class="share-track"><div class="share-fill" style="width:${share}%"></div></div></td></tr>`;
        }).join('')}</tbody></table></div>`;
        setView(state.view);
    }

    function renderLeagueProgression(rows) {
        const available = [...new Set(rows.map(row => row.team_id))].map(identifier => profiles.get(identifier));
        element('leagueTeamOptions').innerHTML = available.map(team => `<label><input type="checkbox" value="${team.team_id}" ${comparedTeams.has(team.team_id) ? 'checked' : ''}>${logo(team)}<span class="league-team-swatch" style="background:${teamColour(team)}"></span>${escape(team.team_name)}</label>`).join('');
        const selected = available.filter(team => comparedTeams.has(team.team_id));
        element('leagueTeamSummary').textContent = `${selected.length} team${selected.length === 1 ? '' : 's'} selected`;
        if (!selected.some(team => team.team_id === leagueFocus)) leagueFocus = 0;
        element('leagueChartLegend').innerHTML = selected.map(team => `<button type="button" data-league-focus="${team.team_id}" aria-pressed="${team.team_id === leagueFocus}" title="Focus ${escape(team.team_name)}">${logo(team)}<i class="league-team-swatch" style="background:${teamColour(team)}" aria-hidden="true"></i>${escape(team.team_name)}</button>`).join('');
        const records = rows.filter(row => comparedTeams.has(row.team_id));
        const known = records.filter(row => row.league_level != null && Number.isFinite(Number(row.league_level)));
        const unknownCount = records.length - known.length;
        element('leagueChartNote').textContent = unknownCount ? `${unknownCount} record${unknownCount === 1 ? '' : 's'} shown in the Non-RFU leagues band ${unknownCount === 1 ? 'has an unclassified tier' : 'have unclassified tiers'}.` : '';
        const chartVersion = ++leagueChartVersion;
        if (leagueChartView) { leagueChartView.finalize(); leagueChartView = null; }
        element('leagueProgressionChart').replaceChildren();
        if (!records.length) {
            element('leagueProgressionChart').innerHTML = '<p class="empty-state">No league records for the selected teams and filters.</p>';
            return;
        }
        const years = records.map(row => Number(row.season.slice(0, 4)));
        const firstYear = Math.min(...years);
        const lastYear = Math.max(...years);
        const plottedTeams = selected.filter(team => records.some(row => row.team_id === team.team_id));
        const minimumLevel = known.length ? Math.min(...known.map(row => Number(row.league_level))) : 0;
        const lastKnownLevel = known.length ? Math.max(...known.map(row => Number(row.league_level))) : -1;
        const unknownLevel = lastKnownLevel + 1;
        const maximumLevel = unknownCount ? unknownLevel : lastKnownLevel;
        const bandHeight = 120;
        const chartHeight = Math.max((maximumLevel - minimumLevel + 1) * bandHeight, plottedTeams.length * 28 + 20);
        const points = [];
        const endpoints = [];
        const leagueSizes = new Map();
        for (const row of data.team_seasons) {
            const key = `${row.season}:${row.league_name}`;
            leagueSizes.set(key, Math.max(leagueSizes.get(key) || 10, Number(row.position) || 0));
        }
        for (const team of plottedTeams) {
            const scheme = teamScheme(team);
            const teamRows = records.filter(row => row.team_id === team.team_id).sort((first, second) => first.season.localeCompare(second.season) || first.league_name.localeCompare(second.league_name));
            let segment = 0;
            let previousYear;
            let previousUnknown;
            for (const row of teamRows) {
                const year = Number(row.season.slice(0, 4));
                const unknown = row.league_level == null || !Number.isFinite(Number(row.league_level));
                const position = row.position == null ? null : Number(row.position);
                const leagueSize = leagueSizes.get(`${row.season}:${row.league_name}`);
                const offset = position != null && Number.isFinite(position) && position > 0 ? 0.9 * ((position - 1) / (leagueSize - 1) - 0.5) : 0;
                if (previousYear != null && (year !== previousYear + 1 || unknown !== previousUnknown)) segment += 1;
                points.push({ ...row, year, plot_level: (unknown ? unknownLevel : Number(row.league_level)) + offset, segment: `${team.team_id}:${segment}`, colour: teamColour(team), fill_colour: scheme.fill, stroke_colour: scheme.stroke, text_colour: scheme.text, rank_label: row.position == null ? '' : String(row.position), status_label: row.is_final ? 'Final position' : 'Current position' });
                previousYear = year;
                previousUnknown = unknown;
            }
            const last = points[points.length - 1];
            endpoints.push({ ...last, label_year: lastYear + 0.8, name_year: lastYear + 1.15, logo_url: `https://images.englandrugby.com/club_images/${team.team_id}.png` });
        }
        const labelStep = 28 * (maximumLevel - minimumLevel + 1.1) / chartHeight;
        endpoints.sort((first, second) => first.plot_level - second.plot_level);
        for (const [index, endpoint] of endpoints.entries()) {
            endpoint.label_level = Math.max(endpoint.plot_level, index ? endpoints[index - 1].label_level + labelStep : minimumLevel - 0.55 + labelStep / 2);
        }
        endpoints[endpoints.length - 1].label_level = Math.min(endpoints[endpoints.length - 1].label_level, maximumLevel + 0.55 - labelStep / 2);
        for (let index = endpoints.length - 2; index >= 0; index -= 1) endpoints[index].label_level = Math.min(endpoints[index].label_level, endpoints[index + 1].label_level - labelStep);
        const x = { field: 'year', type: 'quantitative', scale: { domain: [firstYear - 0.4, lastYear + 3.6], nice: false }, axis: { title: 'Season', values: Array.from({ length: lastYear - firstYear + 1 }, (_, index) => firstYear + index), labelExpr: "datum.value + '/' + substring(toString(datum.value + 1), 2)", labelAngle: -45, grid: false, labelFontSize: 13 } };
        const y = { field: 'plot_level', type: 'quantitative', scale: { domain: [minimumLevel - 0.55, maximumLevel + 0.55], reverse: true, nice: false }, axis: { title: null, values: Array.from({ length: maximumLevel - minimumLevel + 1 }, (_, index) => minimumLevel + index), labelExpr: unknownCount ? `datum.value === ${unknownLevel} ? 'Non-RFU leagues' : 'Level ' + datum.value` : "'Level ' + datum.value", grid: true, gridColor: '#d8dce4', labelFontWeight: 'bold', labelFontSize: 14, domain: false, ticks: false } };
        const tooltip = [{ field: 'team_name', title: 'Team' }, { field: 'season', title: 'Season' }, { field: 'league_name', title: 'League' }, { field: 'league_level', title: 'Level' }, { field: 'position', title: 'Position' }, { field: 'status_label', title: 'Status' }];
        const opacity = { condition: { test: '!leagueFocus || datum.team_id === leagueFocus', value: 1 }, value: 0.15 };
        const layers = [
            { data: { values: points }, mark: { type: 'line', strokeWidth: 2.5 }, encoding: { x, y, detail: { field: 'segment' }, color: { field: 'colour', scale: null, legend: null }, strokeDash: { field: 'squad', scale: { domain: ['1st XV', '2nd XV', '3rd XV', '4th XV', 'Women'], range: [[1, 0], [6, 3], [2, 3], [6, 3, 2, 3], [3, 3]] }, legend: null }, order: { field: 'year' } } },
            { data: { values: points }, mark: { type: 'point', filled: true, shape: 'circle', strokeWidth: 1.5, opacity: 1 }, encoding: { x, y, size: { condition: { test: 'datum.position === 1', value: 400 }, value: 196 }, fill: { condition: { test: 'datum.is_final', field: 'fill_colour', scale: null }, value: '#ffffff' }, stroke: { condition: { test: 'datum.is_final', field: 'stroke_colour', scale: null }, field: 'colour', scale: null }, tooltip } },
            { data: { values: endpoints }, mark: { type: 'rule', strokeDash: [3, 3], opacity: 0.4 }, encoding: { x, x2: { field: 'label_year' }, y, y2: { field: 'label_level' }, color: { field: 'colour', scale: null } } },
            { data: { values: endpoints }, mark: { type: 'image', width: 25, height: 28 }, encoding: { x: { ...x, field: 'label_year' }, y: { ...y, field: 'label_level' }, url: { field: 'logo_url' }, tooltip } },
            { data: { values: endpoints }, mark: { type: 'text', align: 'left', fontSize: 14, fontWeight: 'bold', limit: 155 }, encoding: { x: { ...x, field: 'name_year' }, y: { ...y, field: 'label_level' }, text: { field: 'team_name' }, color: { field: 'colour', scale: null }, tooltip } },
        ];
        if (element('leagueRankLabels').checked) layers.splice(2, 0, { data: { values: points }, mark: { type: 'text', fontWeight: 'bold', baseline: 'middle' }, encoding: { x, y, size: { condition: { test: 'datum.position === 1', value: 13 }, value: 8 }, text: { field: 'rank_label' }, color: { condition: { test: 'datum.is_final', field: 'text_colour', scale: null }, value: '#333333' }, tooltip } });
        for (const layer of layers) { delete layer.mark.opacity; layer.encoding.opacity = opacity; }
        if (unknownCount) layers.unshift({ data: { values: [{}] }, mark: { type: 'rect', color: '#eef2ef', interactive: false }, encoding: { y: { datum: unknownLevel - 0.5, type: 'quantitative', scale: y.scale }, y2: { datum: unknownLevel + 0.55 } } });
        const spec = { $schema: 'https://vega.github.io/schema/vega-lite/v5.json', width: Math.max(680, Math.min(1100, (lastYear - firstYear + 4) * 70)), height: chartHeight, params: [{ name: 'leagueFocus', value: leagueFocus }], layer: layers, config: { font: 'PT Sans Narrow', view: { stroke: null }, axis: { labelColor: '#333333', titleColor: '#333333' }, background: '#ffffff' } };
        if (typeof vegaEmbed !== 'function') { element('leagueChartNote').textContent = 'The chart library could not be loaded. League records remain available below.'; return; }
        vegaEmbed('#leagueProgressionChart', spec, { renderer: 'svg', actions: { export: true, source: false, compiled: false, editor: false }, tooltip: !matchMedia('(pointer: coarse)').matches }).then(result => {
            if (chartVersion !== leagueChartVersion) { result.view.finalize(); return; }
            leagueChartView = result.view;
            leagueChartView.addEventListener('click', (event, item) => { if (item?.datum?.team_id != null) focusLeagueTeam(Number(item.datum.team_id)); });
            leagueChartView.signal('leagueFocus', leagueFocus).runAsync();
        }).catch(error => { if (chartVersion === leagueChartVersion) element('leagueChartNote').textContent = `League chart could not be rendered: ${error.message}`; });
    }

    function focusLeagueTeam(identifier) {
        leagueFocus = leagueFocus === identifier ? 0 : identifier;
        for (const button of element('leagueChartLegend').querySelectorAll('[data-league-focus]')) button.setAttribute('aria-pressed', String(Number(button.dataset.leagueFocus) === leagueFocus));
        if (leagueChartView) leagueChartView.signal('leagueFocus', leagueFocus).runAsync();
    }

    function renderLeagues() {
        const rows = data.team_seasons.map(row => ({ ...row, ...profiles.get(row.team_id) })).filter(row => matches(row) && (!element('leagueSeasonFrom').value || row.season >= element('leagueSeasonFrom').value)).sort((first, second) => first.team_name.localeCompare(second.team_name) || second.season.localeCompare(first.season));
        renderLeagueProgression(rows);
        leagueRecords = rows;
        renderLeagueRecords(leagueRecords);
    }

    function renderLeagueRecords(rows) {
        const pages = Math.max(1, Math.ceil(rows.length / leaguePageSize));
        leaguePage = Math.min(Math.max(leaguePage, 1), pages);
        const start = (leaguePage - 1) * leaguePageSize;
        element('leagueRows').innerHTML = rows.slice(start, start + leaguePageSize).map(row => `<tr><td>${teamCell(row)}</td><td>${shortSeason(row.season)}</td><td>${escape(row.league_name)}</td><td>${row.league_level ?? 'Unknown'}</td><td>${row.position ?? 'Unknown'}</td><td><span class="status-pill ${row.is_final ? '' : 'current'}">${row.is_final ? 'Final' : 'Current'}</span></td><td>${row.played ?? 'Unknown'}</td><td>${row.points ?? 'Unknown'}</td><td><a href="${escape(row.source_url)}" target="_blank" rel="noopener" title="RFU league table" aria-label="Open RFU league table"><i class="bi bi-box-arrow-up-right" aria-hidden="true"></i></a></td></tr>`).join('');
        element('leagueNotice').hidden = rows.length > 0;
        element('leaguePagination').hidden = rows.length === 0;
        element('leaguePageSummary').textContent = rows.length ? `${number(start + 1)}–${number(Math.min(start + leaguePageSize, rows.length))} of ${number(rows.length)} records` : '';
        element('leaguePageNumber').textContent = `${leaguePage} / ${pages}`;
        element('leaguePagePrevious').disabled = leaguePage === 1;
        element('leaguePageNext').disabled = leaguePage === pages;
    }

    function render() { renderMetrics(); renderPlayerList(); renderPlayerProfile(); renderLeagues(); }

    async function init() {
        try {
            const response = await fetch('data/rfu_club_history/dashboard.json');
            if (!response.ok) throw new Error(`Data request failed (${response.status})`);
            data = await response.json();
            profiles = new Map(data.teams.map(team => [team.team_id, team]));
            people = new Map();
            for (const row of data.player_seasons) {
                if (!people.has(row.player_key)) people.set(row.player_key, { name: row.player_name, rows: [], clubs: new Set(), appearances: 0 });
                const person = people.get(row.player_key);
                person.rows.push(row); person.clubs.add(row.club_name); person.appearances += row.appearances;
            }
            element('dataStamp').textContent = `${data.teams.length} tracked teams · Updated ${data.updated_at}`;
            const seasons = [...new Set([...data.club_seasons, ...data.team_seasons, ...data.player_seasons].map(row => row.season))].sort().reverse();
            for (const [id, values] of [ ['clubFilter', [...new Set(data.teams.map(team => team.club_name))].sort()], ['squadFilter', [...new Set(data.teams.map(team => team.squad))].sort()], ['seasonFrom', seasons], ['seasonTo', seasons], ['leagueSeasonFrom', seasons] ]) {
                element(id).insertAdjacentHTML('beforeend', values.map(value => `<option value="${escape(value)}">${escape(id.toLowerCase().includes('season') ? shortSeason(value) : value)}</option>`).join(''));
            }
            if (seasons.includes('2021-2022')) element('leagueSeasonFrom').value = '2021-2022';
            for (const [id, field] of [['clubFilter', 'club'], ['squadFilter', 'squad'], ['seasonFrom', 'seasonFrom'], ['seasonTo', 'seasonTo']]) element(id).addEventListener('change', event => {
                state[field] = event.target.value;
                if (state.seasonFrom && state.seasonTo && state.seasonFrom > state.seasonTo) {
                    const other = field === 'seasonFrom' ? 'seasonTo' : 'seasonFrom';
                    state[other] = state[field];
                    element(other).value = state[field];
                }
                state.limit = 80; leaguePage = 1; render();
            });
            element('resetFilters').addEventListener('click', () => { for (const [id, field] of [['clubFilter', 'club'], ['squadFilter', 'squad'], ['seasonFrom', 'seasonFrom'], ['seasonTo', 'seasonTo']]) { state[field] = ''; element(id).value = ''; } state.limit = 80; leaguePage = 1; render(); });
            document.querySelector('.view-tabs').addEventListener('click', event => { const button = event.target.closest('[data-view]'); if (button) setView(button.dataset.view); });
            document.querySelector('.view-tabs').addEventListener('keydown', event => { if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return; event.preventDefault(); const tabs = [...document.querySelectorAll('[data-view]')]; const index = tabs.indexOf(document.activeElement); const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 : (index + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length; tabs[next].focus(); setView(tabs[next].dataset.view); });
            element('playerSearch').addEventListener('input', event => { state.search = event.target.value; state.limit = 80; renderPlayerList(); });
            element('multiClubOnly').addEventListener('change', event => { state.multi = event.target.checked; state.limit = 80; renderPlayerList(); });
            element('playerList').addEventListener('click', event => { const button = event.target.closest('[data-player]'); if (button) { state.player = button.dataset.player; renderPlayerList(); renderPlayerProfile(); } });
            element('morePlayers').addEventListener('click', () => { state.limit += 80; renderPlayerList(); });
            element('leagueTeamOptions').addEventListener('change', event => { if (event.target.type !== 'checkbox') return; const identifier = Number(event.target.value); if (event.target.checked) comparedTeams.add(identifier); else comparedTeams.delete(identifier); renderLeagues(); });
            element('leagueSeasonFrom').addEventListener('change', () => { leaguePage = 1; renderLeagues(); });
            for (const [id, direction] of [['leaguePagePrevious', -1], ['leaguePageNext', 1]]) element(id).addEventListener('click', () => {
                leaguePage += direction;
                renderLeagueRecords(leagueRecords);
            });
            element('leagueChartLegend').addEventListener('click', event => { const button = event.target.closest('[data-league-focus]'); if (button) focusLeagueTeam(Number(button.dataset.leagueFocus)); });
            element('leagueRankLabels').addEventListener('change', renderLeagues);
            document.addEventListener('error', event => { if (event.target.matches?.('.team-logo')) { event.target.src = 'img/logos/EastGrinstead.png'; event.target.alt = 'Club logo unavailable'; } }, true);
            state.player = new URL(location.href).searchParams.get('player') || '';
            element('status').hidden = true; element('dashboard').hidden = false;
            setView(location.hash.slice(1)); render();
        } catch (error) { element('status').textContent = `Club history could not be loaded. ${error.message}`; }
    }
    init();
})();