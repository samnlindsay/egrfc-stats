let squadTriesData = null;
let squadTriesLoadError = null;

const TRIES_FORMATION = [
    { name: 'Front Row', width: 50, centre: 0.3 },
    { name: 'Second Row', width: 35, centre: 0.3 },
    { name: 'Back Row', width: 50, centre: 0.3 },
    { name: 'Half Backs', width: 35, centre: 0.45 },
    { name: 'Centres', width: 35, centre: 0.6 },
    { name: 'Back Three', width: 80, centre: 0.5 },
    { name: 'Bench', width: 30, centre: 0.8 },
];
const TRIES_POSITIONS = ['Prop', 'Hooker', 'Second Row', 'Flanker', 'Number 8',
    'Scrum Half', 'Fly Half', 'Centre', 'Wing', 'Full Back', 'Bench'];

function hasSquadTryPosition(row) {
    return row.position_group && row.position_group !== 'Unknown'
        && row.position && row.position !== 'Unknown' && ['Forwards', 'Backs'].includes(row.unit);
}

function getTriesFormation(field) {
    if (field === 'unit') {
        return [
            [{ name: 'Forwards', width: 50, centre: 0.3, unit: 'forwards' }],
            [{ name: 'Backs', width: 80, centre: 0.5, unit: 'backs' }],
        ];
    }
    if (field === 'position') {
        return [
            [{ name: 'Prop', width: 30, centre: 0.2, unit: 'forwards' },
                { name: 'Hooker', width: 25, centre: 0.575, unit: 'forwards' }],
            [{ name: 'Second Row', width: 35, centre: 0.3, unit: 'forwards' }],
            [{ name: 'Flanker', width: 30, centre: 0.2, unit: 'forwards' },
                { name: 'Number 8', width: 25, centre: 0.575, unit: 'forwards' }],
            [{ name: 'Scrum Half', width: 27, centre: 0.235, unit: 'backs' },
                { name: 'Fly Half', width: 27, centre: 0.605, unit: 'backs' }],
            [{ name: 'Centre', width: 35, centre: 0.6, unit: 'backs' }],
            [{ name: 'Wing', width: 35, centre: 0.225, unit: 'backs' },
                { name: 'Full Back', width: 30, centre: 0.65, unit: 'backs' }],
            [{ name: 'Bench', width: 30, centre: 0.8, unit: 'bench' }],
        ];
    }
    return TRIES_FORMATION.map((group, index) => [{
        ...group, unit: group.name === 'Bench' ? 'bench' : index < 3 ? 'forwards' : 'backs',
    }]);
}

async function loadSquadTriesData() {
    if (!document.getElementById('tries-by-position')) return;
    try {
        const response = await fetch('data/backend/v_tries_by_position.json');
        if (!response.ok) throw new Error(`Try position export returned ${response.status}`);
        const rows = await response.json();
        if (!Array.isArray(rows)) throw new Error('Try position export must contain an array');
        squadTriesData = rows;
        squadTriesLoadError = null;
    } catch (error) {
        console.error('Unable to load tries by position:', error);
        squadTriesLoadError = 'Unable to load try positions. Rebuild the backend exports and reload this page.';
    }
    ['squadTriesSquad', 'squadTriesAggregation'].forEach(id => {
        const select = document.getElementById(id);
        const segment = document.getElementById(`${id}Segment`);
        const update = () => {
            segment.querySelectorAll('button[data-value]').forEach(button => {
                const active = button.dataset.value === select.value;
                button.classList.toggle('is-active', active);
                button.setAttribute('aria-pressed', String(active));
            });
            renderSquadTriesSection(getSquadStatsSelectedSeasonValue(), getSquadStatsGameTypeMode());
        };
        select.addEventListener('change', update);
        segment.addEventListener('click', event => {
            const button = event.target.closest('button[data-value]');
            if (!button || !segment.contains(button)) return;
            select.value = button.dataset.value;
            update();
        });
    });
}

function filterSquadTries(rows, season, gameTypeMode, squad) {
    const matchesGameType = _squadResultsGameTypeFilter(gameTypeMode);
    return rows.filter(row => (season === ALL_SQUAD_STATS_SEASON_VALUE || row.season === season)
        && (squad === 'All' || row.squad === squad) && matchesGameType(row));
}

function aggregateSquadTries(rows, field) {
    const order = field === 'unit' ? ['Forwards', 'Backs']
        : field === 'position_group' ? TRIES_FORMATION.map(group => group.name)
            : TRIES_POSITIONS;
    const totals = new Map(order.map(name => [name, 0]));
    rows.filter(hasSquadTryPosition).forEach(row => {
        const name = row[field];
        totals.set(name, (totals.get(name) || 0) + row.tries);
    });
    return [...totals].map(([position, tries]) => ({ position, tries }));
}

function buildSquadTriesBarSpec(rows, field, squad) {
    const values = aggregateSquadTries(rows, field);
    const segments = new Map();
    rows.filter(hasSquadTryPosition).forEach(row => {
        const bench = row.position_group === 'Bench';
        const key = JSON.stringify([row[field], row.squad, row.unit, bench]);
        if (!segments.has(key)) segments.set(key, {
            position: row[field], squad: row.squad === '1st' ? '1st XV' : '2nd XV',
            unit: row.unit, bench, tries: 0,
            stack_order: (row.squad === '1st' ? 0 : 4) + (row.unit === 'Forwards' ? 0 : 2) + Number(bench),
        });
        segments.get(key).tries += row.tries;
    });
    const maximum = Math.max(1, ...values.map(row => row.tries));
    const magnitude = 10 ** Math.floor(Math.log10(maximum / 5));
    const step = Math.max(1, [1, 2, 5, 10].find(value => value * magnitude >= maximum / 5) * magnitude);
    const upperBound = Math.ceil(maximum / step) * step;
    const ticks = Array.from({ length: upperBound / step + 1 }, (_, index) => index * step);
    return {
        $schema: 'https://vega.github.io/schema/vega-lite/v5.json',
        width: 'container',
        height: { step: 28 },
        data: { values: [...segments.values()] },
        encoding: {
            y: { field: 'position', type: 'nominal', sort: values.map(row => row.position),
                axis: { title: null, labelLimit: 140 } },
            x: { field: 'tries', type: 'quantitative',
                axis: { title: 'Tries', tickMinStep: 1, format: 'd', values: ticks },
                scale: { domain: [0, upperBound], nice: false } },
        },
        layer: [
            { mark: { type: 'bar', stroke: null }, encoding: {
                x: { field: 'tries', type: 'quantitative', stack: 'zero' },
                fill: { field: 'squad', type: 'nominal',
                    scale: { domain: ['1st XV', '2nd XV'], range: ['#202946', '#7d96e8'] },
                    legend: { title: null, orient: 'bottom' } },
                fillOpacity: { condition: { test: 'datum.bench', value: 0.4 }, value: 1 },
                order: { field: 'stack_order', type: 'quantitative' },
                tooltip: [{ field: 'squad', title: 'Squad' }, { field: 'unit', title: 'Unit' },
                    { field: 'bench', title: 'Bench' }, { field: 'tries', title: 'Tries', format: 'd' }],
            } },
            { data: { values }, mark: { type: 'text', align: 'left', dx: 5, fontSize: 14 }, encoding: {
                text: { field: 'tries', type: 'quantitative', format: 'd' },
            } },
        ],
        config: typeof squadSizeTrendTemplateSpec !== 'undefined' && squadSizeTrendTemplateSpec?.config
            ? JSON.parse(JSON.stringify(squadSizeTrendTemplateSpec.config))
            : { background: 'transparent', font: 'PT Sans Narrow',
                axis: { labelFontSize: 13, titleFontSize: 24, gridColor: '#202947', gridOpacity: 0.2 },
                legend: { labelFontSize: 14, titleFontSize: 16 },
                view: { stroke: null, background: 'transparent' } },
        padding: { left: 5, right: 30, top: 5, bottom: 5 },
    };
}

function renderSquadTriesSection(season, gameTypeMode) {
    const formation = document.getElementById('squadTriesFormation');
    if (!formation) return;
    renderSquadStatsActiveFilterChips('squadTriesActiveFilters', season, gameTypeMode, 0, {
        includeMinAppearances: false,
    });
    const status = document.getElementById('squadTriesStatus');
    if (squadTriesLoadError || !squadTriesData) {
        status.textContent = squadTriesLoadError || 'Try position data has not loaded.';
        renderStaticSpecChart('squadTriesBarChart', null, status.textContent);
        formation.replaceChildren();
        return;
    }
    const squad = document.getElementById('squadTriesSquad').value;
    const field = document.getElementById('squadTriesAggregation').value;
    const filteredRows = filterSquadTries(squadTriesData, season, gameTypeMode, squad);
    const rows = filteredRows.filter(hasSquadTryPosition);
    status.textContent = '';
    renderStaticSpecChart('squadTriesBarChart', rows.length ? buildSquadTriesBarSpec(rows, field, squad) : null,
        'No recorded try scorers for the selected filters.');
    formation.replaceChildren();
    if (!rows.length) return;
    const groups = new Map(aggregateSquadTries(rows, field).map(row => [row.position, row.tries]));
    const layout = getTriesFormation(field);
    const maximumGroupTries = Math.max(1, ...layout.flat().map(group => groups.get(group.name)));
    layout.forEach((formationRow, rowIndex) => {
        const line = document.createElement('div');
        const split = formationRow.length > 1;
        const contained = field === 'position' && formationRow[0].name !== 'Bench';
        line.className = 'tries-formation-row';
        let parent = line;
        if (contained) {
            const subUnit = TRIES_FORMATION[rowIndex];
            parent = document.createElement('div');
            parent.className = 'tries-formation-parent';
            parent.style.width = `${subUnit.width}%`;
            parent.style.left = `${subUnit.centre * 100 - subUnit.width / 2}%`;
            parent.setAttribute('aria-label', subUnit.name);
            line.className += ' tries-formation-row--contained';
            line.append(parent);
        }
        formationRow.forEach(group => {
            const holder = contained || split ? document.createElement('div') : line;
            holder.className += ` tries-formation-row--${group.unit}`;
            if (contained) {
                holder.className += ' tries-formation-position';
                holder.style.flexGrow = ['Prop', 'Flanker', 'Wing'].includes(group.name) ? '2' : '1';
            }
            const relativeSize = Math.sqrt(groups.get(group.name) / maximumGroupTries);
            const shape = document.createElement('span');
            shape.className = 'tries-formation-shape';
            if (!contained) {
                shape.style.width = `${group.width}%`;
                shape.style.left = `${group.centre * 100 - group.width / 2}%`;
            }
            shape.textContent = group.name;
            shape.setAttribute('aria-label', `${group.name}: ${groups.get(group.name)} tries`);
            shape.style.fontSize = `${(contained ? 10 : 13) + (contained ? 3 : 5) * relativeSize}px`;
            const count = document.createElement('strong');
            count.className = 'tries-formation-count';
            if (contained) {
                count.style.position = 'static';
            } else if (group.name === 'Bench') {
                count.style.right = `${100 - (group.centre * 100 - group.width / 2) + 2}%`;
            } else {
                count.style.left = `${group.centre * 100 + group.width / 2 + 2}%`;
            }
            count.textContent = String(groups.get(group.name));
            count.style.fontSize = `${(contained ? 12 : 14) + (contained ? 6 : 12) * relativeSize}px`;
            holder.append(shape, count);
            if (contained || split) {
                parent.append(holder);
            }
        });
        formation.append(line);
    });
}
