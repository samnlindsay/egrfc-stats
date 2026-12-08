import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { runInNewContext } from 'node:vm';

const source = await readFile(new URL('../js/squad-tries.js', import.meta.url), 'utf8');

function fixture() {
    const makeElement = () => ({
        children: [], style: {}, value: '', className: '', classList: { toggle() {} },
        handlers: {},
        addEventListener(type, handler) { this.handlers[type] = handler; },
        setAttribute(name, value) { this[name] = value; },
        querySelectorAll() { return this.children; },
        contains(node) { return this.children.includes(node); },
        append(...nodes) { this.children.push(...nodes); },
        replaceChildren() { this.children = []; },
    });
    const ids = ['tries-by-position', 'squadTriesFormation', 'squadTriesStatus',
        'squadTriesSquad', 'squadTriesAggregation', 'squadTriesSquadSegment', 'squadTriesAggregationSegment'];
    const elements = Object.fromEntries(ids.map(id => [id, makeElement()]));
    elements.squadTriesSquad.value = 'All';
    elements.squadTriesAggregation.value = 'position_group';
    const context = {
        document: { getElementById: id => elements[id], createElement: makeElement },
        ALL_SQUAD_STATS_SEASON_VALUE: '__all__',
        _squadResultsGameTypeFilter: mode => row => mode === 'All games'
            || (mode === 'League only' ? row.game_type === 'League' : ['League', 'Cup'].includes(row.game_type)),
        renderStaticSpecChart() {}, renderSquadStatsActiveFilterChips() {},
    };
    runInNewContext(source, context);
    return { context, elements };
}

const rows = [
    { season: '2024/25', game_type: 'League', squad: '1st', position: 'Prop', position_group: 'Front Row', unit: 'Forwards', tries: 2 },
    { season: '2024/25', game_type: 'Cup', squad: '2nd', position: 'Bench', position_group: 'Bench', unit: 'Backs', tries: 3 },
    { season: '2023/24', game_type: 'Friendly', squad: '1st', position: 'Centre', position_group: 'Centres', unit: 'Backs', tries: 4 },
    { season: '2024/25', game_type: 'League', squad: '1st', position: 'Unknown', position_group: 'Unknown', unit: 'Unknown', tries: 1 },
];

test('season, game type and squad filters compose without losing all-season records', () => {
    const { context: c } = fixture();
    assert.equal(c.filterSquadTries(rows, '2024/25', 'League + Cup', 'All').length, 3);
    assert.equal(c.filterSquadTries(rows, '__all__', 'All games', '1st').length, 3);
    assert.equal(c.filterSquadTries(rows, '2024/25', 'League only', '2nd').length, 0);
});

test('all aggregations preserve totals and bench backs count as backs only in unit mode', () => {
    const { context: c } = fixture();
    for (const field of ['position', 'position_group', 'unit']) {
        const totals = c.aggregateSquadTries(rows, field);
        assert.equal(totals.reduce((sum, row) => sum + row.tries, 0), 9);
        assert.ok(totals.every(row => row.position !== 'Unknown'));
    }
    assert.equal(c.aggregateSquadTries(rows, 'position_group').find(row => row.position === 'Bench').tries, 3);
    assert.equal(c.aggregateSquadTries(rows, 'unit').find(row => row.position === 'Backs').tries, 7);
    const spec = c.buildSquadTriesBarSpec(rows, 'unit', '2nd');
    assert.equal(spec.encoding.x.field, 'tries');
    assert.equal(spec.encoding.y.field, 'position');
    assert.equal(spec.encoding.x.axis.tickMinStep, 1);
});

test('formation has the seven requested widths and centres, including bench', () => {
    const { context: c, elements } = fixture();
    c.fixtureRows = rows;
    runInNewContext('squadTriesData = fixtureRows;', c);
    c.renderSquadTriesSection('2024/25', 'League + Cup');
    const lines = elements.squadTriesFormation.children;
    assert.equal(lines.length, 7);
    const widths = [50, 35, 50, 35, 35, 80, 30];
    const centres = [0.3, 0.3, 0.3, 0.45, 0.6, 0.5, 0.8];
    lines.forEach((line, index) => {
        const shape = line.children[0];
        assert.equal(parseFloat(shape.style.width), widths[index]);
        assert.equal((parseFloat(shape.style.left) + widths[index] / 2) / 100, centres[index]);
    });
    assert.equal(lines[0].children[1].textContent, '2');
    assert.equal(elements.squadTriesStatus.textContent, '');
    assert.ok(parseFloat(lines[0].children[1].style.fontSize) > parseFloat(lines[1].children[1].style.fontSize));
    assert.match(lines[0].className, /--forwards/);
    assert.match(lines[3].className, /--backs/);
    assert.match(lines[6].className, /--bench/);
    assert.equal(lines[6].children[1].textContent, '3');
    assert.equal(lines[6].children[1].style.right, '37%');
    const groups = c.aggregateSquadTries(rows, 'position_group');
    assert.equal(groups.filter(row => row.position === 'Bench').length, 1);
    c.renderSquadTriesSection('2000/01', 'League + Cup');
    assert.equal(elements.squadTriesFormation.children.length, 0);
    assert.equal(elements.squadTriesStatus.textContent, '');
});

test('axis ticks and labels use whole numbers for zero, small and large totals', () => {
    const { context: c } = fixture();
    for (const maximum of [0, 1, 2, 3, 7, 11, 99, 345, 1292]) {
        const spec = c.buildSquadTriesBarSpec([{ ...rows[0], tries: maximum }], 'position', 'All');
        const ticks = spec.encoding.x.axis.values;
        assert.equal(spec.encoding.x.axis.format, 'd');
        assert.ok(ticks.every(Number.isInteger));
        assert.ok(ticks.every((value, index) => !index || value - ticks[index - 1] >= 1));
        assert.ok(ticks.at(-1) >= maximum);
        assert.ok(ticks.length <= 6);
    }
});

test('Total retains stacked squad fills and bench opacity without outlines', () => {
    const { context: c } = fixture();
    const combined = [...rows, { ...rows[0], squad: '2nd', tries: 5 },
        { ...rows[0], position: 'Bench', position_group: 'Bench', tries: 1 }];
    const spec = c.buildSquadTriesBarSpec(combined, 'unit', 'All');
    const bar = spec.layer[0];
    assert.equal(bar.encoding.fill.field, 'squad');
    assert.equal(bar.encoding.stroke, undefined);
    assert.equal(bar.mark.stroke, null);
    assert.equal(bar.encoding.x.stack, 'zero');
    assert.equal(bar.encoding.fillOpacity.condition.test, 'datum.bench');
    assert.equal(bar.encoding.fillOpacity.condition.value, 0.4);
    assert.equal(spec.data.values.reduce((sum, row) => sum + row.tries, 0), 15);
    assert.equal(spec.layer[1].data.values.reduce((sum, row) => sum + row.tries, 0), 15);
    assert.equal(new Set(spec.data.values.map(row => row.squad)).size, 2);
    assert.ok(spec.data.values.some(row => row.bench));
    assert.ok(!spec.data.values.some(row => row.position === 'Unknown'));
    assert.equal(spec.config.background, 'transparent');
});

test('squad and grouping toggles update values, active state and both views', async () => {
    const { context: c, elements } = fixture();
    c.fetch = async () => ({ ok: true, json: async () => rows });
    c.getSquadStatsSelectedSeasonValue = () => '2024/25';
    c.getSquadStatsGameTypeMode = () => 'League + Cup';
    for (const [id, values] of [
        ['squadTriesSquad', ['1st', '2nd', 'All']],
        ['squadTriesAggregation', ['position', 'position_group', 'unit']],
    ]) {
        const segment = elements[`${id}Segment`];
        segment.children = values.map(value => ({
            dataset: { value }, classList: { toggle(name, active) { this[name] = active; } },
            setAttribute(name, value) { this[name] = value; },
        }));
    }
    await c.loadSquadTriesData();
    for (const [id, index] of [['squadTriesSquad', 1], ['squadTriesAggregation', 2]]) {
        const segment = elements[`${id}Segment`];
        const clicked = segment.children[index];
        segment.handlers.click({ target: { closest: () => clicked } });
        assert.equal(elements[id].value, clicked.dataset.value);
        segment.children.forEach(button => {
            assert.equal(button['aria-pressed'], String(button === clicked));
            assert.equal(button.classList['is-active'], button === clicked);
        });
    }
    assert.equal(elements.squadTriesStatus.textContent, '');
    assert.equal(elements.squadTriesFormation.children.length, 2);
});

test('all formation groupings match bar totals without double-counting bench', () => {
    const { context: c, elements } = fixture();
    c.fixtureRows = rows;
    runInNewContext('squadTriesData = fixtureRows;', c);
    for (const field of ['position', 'position_group', 'unit']) {
        elements.squadTriesAggregation.value = field;
        c.renderSquadTriesSection('2024/25', 'League + Cup');
        const layout = c.getTriesFormation(field);
        const names = layout.flat().map(group => group.name);
        assert.equal(new Set(names).size, names.length);
        const totals = c.aggregateSquadTries(c.filterSquadTries(rows, '2024/25', 'League + Cup', 'All'), field);
        assert.equal(totals.filter(row => names.includes(row.position)).reduce((sum, row) => sum + row.tries, 0), 5);
        assert.equal(elements.squadTriesFormation.children.length, field === 'unit' ? 2 : 7);
        if (field === 'position') {
            assert.deepEqual(Array.from(layout[0], group => group.name), ['Prop', 'Hooker']);
            assert.equal(elements.squadTriesFormation.children[0].children[0].children.length, 2);
            const widths = [50, 35, 50, 35, 35, 80];
            const centres = [0.3, 0.3, 0.3, 0.45, 0.6, 0.5];
            elements.squadTriesFormation.children.forEach((line, index) => {
                const parent = line.children[0];
                const contained = index < 6;
                if (contained) {
                    assert.equal(parent.className, 'tries-formation-parent');
                    assert.equal(parseFloat(parent.style.width), widths[index]);
                    assert.equal((parseFloat(parent.style.left) + widths[index] / 2) / 100, centres[index]);
                }
                const holders = contained ? parent.children : [line];
                for (const holder of holders) {
                    const [shape, count] = holder.children;
                    assert.equal(shape.className, 'tries-formation-shape');
                    assert.equal(shape.children.length, 0);
                    assert.equal(count.className, 'tries-formation-count');
                    if (contained) {
                        assert.equal(count.style.position, 'static');
                        assert.equal(shape.style.width, undefined);
                        assert.equal(holder.style.flexGrow, ['Prop', 'Flanker', 'Wing'].includes(shape.textContent) ? '2' : '1');
                    }
                }
            });
        }
        if (field === 'unit') {
            assert.deepEqual(Array.from(names), ['Forwards', 'Backs']);
            assert.equal(elements.squadTriesFormation.children[1].children[1].textContent, '3');
        }
    }
});

test('load failures are explicit and clear both graphical outputs', () => {
    const { context: c, elements } = fixture();
    runInNewContext("squadTriesLoadError = 'Unable to load try positions.';", c);
    c.renderSquadTriesSection('__all__', 'All games');
    assert.match(elements.squadTriesStatus.textContent, /Unable to load/);
    assert.equal(elements.squadTriesFormation.children.length, 0);
});
