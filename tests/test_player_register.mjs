import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { runInNewContext } from "node:vm";

const source = await readFile(new URL("../js/player-register-report.js", import.meta.url), "utf8");

function fixture() {
    const players = [
        { player: "Main Prop", positions: { Prop: 8, Hooker: 2 }, primary_position: "Prop", games: 10 },
        { player: "Main Hooker", positions: { Hooker: 6, Prop: 3 }, primary_position: "Hooker", games: 9 },
        { player: "Bench Only", positions: {}, primary_position: "Unknown", games: 4 },
    ].map(player => ({ ...player, first_games: player.games, second_games: 0, career_games: 20,
        last_appearance: "2026-09-01", activity: "Active this season" }));
    const data = { players, positions: ["Prop", "Hooker", "Unknown"], activity_groups: ["Active this season" ] };
    const elements = Object.fromEntries([
        "search", "position", "activity", "squad", "minimum", "highlight-position", "highlight-active",
        "register-data", "summary", "filter-summary", "results", "print-views",
    ].map(id => [id, { id, value: "", checked: id === "highlight-active", innerHTML: "",
        selectedOptions: [{ textContent: "All squads" }], add() {}, setAttribute() {} }]));
    elements.minimum.value = "1";
    elements["register-data"].textContent = JSON.stringify(data);
    const handlers = {};
    const document = {
        getElementById: id => elements[id],
        addEventListener: (type, handler) => { handlers[type] = handler; },
        querySelectorAll: () => [],
    };
    runInNewContext(source, { document, Option: function(text, value) { return { text, value }; } });
    return { elements, handlers };
}

test("position groups separate primary players from pared-down secondary cover", () => {
    const { elements } = fixture();
    const groups = elements.results.innerHTML.split('<section class="player-group">').slice(1);
    assert.equal(groups.length, 3);
    const [prop, hooker, unknown] = groups;
    const [propMain, propCover] = prop.split("<h4>");
    const [hookerMain, hookerCover] = hooker.split("<h4>");
    assert.match(propMain, /Main Prop/);
    assert.doesNotMatch(propMain, /Main Hooker/);
    assert.match(propCover, /Main Hooker/);
    assert.match(propCover, /<td>Hooker<\/td><td class="numeric">3<\/td>/);
    assert.match(hookerMain, /Main Hooker/);
    assert.doesNotMatch(hookerMain, /Main Prop/);
    assert.match(hookerCover, /Main Prop/);
    assert.match(unknown, /Bench Only/);
    assert.doesNotMatch(unknown, /cover-table/);
    assert.equal((propMain.match(/scope="col"/g) || []).length, 7);
    assert.match(propMain, />Prop \(8\)<\/span>/);
    assert.match(propCover, /Starts at Prop/);
    assert.doesNotMatch(elements.results.innerHTML, /Starts here|starts here|>1st<|>2nd</);
    assert.doesNotMatch(propMain, /<small>/);
    assert.match(elements["print-views"].innerHTML, /cover-table/);
});

test("position filter retains secondary cover and highlights both sets", () => {
    const { elements, handlers } = fixture();
    elements.position.value = "Prop";
    elements["highlight-position"].value = "Prop";
    handlers.change({ target: elements.position });
    assert.equal((elements.results.innerHTML.match(/player-group/g) || []).length, 1);
    assert.match(elements.results.innerHTML, /Main Prop/);
    assert.match(elements.results.innerHTML, /Main Hooker/);
    assert.doesNotMatch(elements.results.innerHTML, /Bench Only/);
    assert.equal((elements.results.innerHTML.match(/active-row position-highlight/g) || []).length, 2);
});

test("ranking lists every player once without secondary cover", () => {
    const { elements, handlers } = fixture();
    handlers.click({ target: { closest: () => ({ dataset: { view: "ranking" } }) } });
    assert.doesNotMatch(elements.results.innerHTML, /cover-table/);
    for (const name of ["Main Prop", "Main Hooker", "Bench Only"]) {
        assert.equal(elements.results.innerHTML.split(`<strong>${name}</strong>`).length - 1, 1);
    }
});

test("active row highlighting can be disabled for primary and secondary players", () => {
    const { elements, handlers } = fixture();
    assert.match(elements.results.innerHTML, /class="active-row /);
    elements["highlight-active"].checked = false;
    handlers.change({ target: elements["highlight-active"] });
    assert.doesNotMatch(elements.results.innerHTML, /active-row/);
    assert.doesNotMatch(elements["print-views"].innerHTML, /active-row/);
});