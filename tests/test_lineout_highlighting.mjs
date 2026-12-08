import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';

const source = await readFile(new URL('../js/lineout-performance.js', import.meta.url), 'utf8');

function harness() {
    const context = vm.createContext({
        document: { addEventListener() {} },
        console,
    });
    const instrumented = source.replace(/\}\)\(\);\s*$/, `
        globalThis.testApi = { addSectionHighlightParam, registerSectionViews, wireSectionInteractivity, views };
    })();`);
    vm.runInContext(instrumented, context);
    return context.testApi;
}

function mockView() {
    const listeners = {};
    return {
        listeners,
        signals: [],
        addEventListener(type, callback) { listeners[type] = callback; },
        signal(name, value) { this.signals.push({ name, value: Array.from(value) }); },
        runAsync() { return Promise.resolve(); },
    };
}

test('highlights multiple values across views and restores them on deselect or clear', () => {
    const api = harness();
    const first = mockView();
    const second = mockView();
    api.views.set('first', first);
    api.views.set('second', second);
    const panel = { field: 'play', linkField: 'play' };
    api.registerSectionViews(panel, ['first', 'second']);
    api.wireSectionInteractivity(panel);
    const click = (view, value) => view.listeners.click({}, value === null ? null : { datum: { play: value } });

    click(first, 'Hot');
    click(second, 'Flyby');
    assert.deepEqual(first.signals.at(-1).value, ['Hot', 'Flyby']);
    assert.deepEqual(second.signals.at(-1).value, ['Hot', 'Flyby']);
    click(first, 'Hot');
    assert.deepEqual(second.signals.at(-1).value, ['Flyby']);
    click(second, 'Flyby');
    assert.deepEqual(first.signals.at(-1).value, []);
    click(first, 'Cold');
    second.listeners.dblclick();
    assert.deepEqual(first.signals.at(-1).value, []);
    click(second, 'Hot');
    click(first, null);
    assert.deepEqual(second.signals.at(-1).value, []);
});

test('linked opacity ignores the independent Vega selection after clearing', () => {
    const api = harness();
    const spec = {
        layer: [{
            encoding: {
                opacity: { condition: { param: 'pointSelection', value: 0.9 }, value: 0.3 },
            },
        }],
    };
    api.addSectionHighlightParam(spec, 'play');
    const opacity = spec.layer[0].encoding.opacity;
    assert.equal(opacity.value, 0.9);
    assert.equal(opacity.condition.length, 2);
    assert.match(opacity.condition[0].test, /indexof\(.*toString\(datum\["play"\]\)/);
    assert.match(opacity.condition[1].test, /length\(.*\) > 0/);
    assert.deepEqual(Array.from(spec.params[0].value), []);
});
