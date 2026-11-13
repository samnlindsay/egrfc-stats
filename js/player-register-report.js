(() => {
    "use strict";

    const data = JSON.parse(document.getElementById("register-data").textContent);
    const controls = Object.fromEntries([
        "search", "position", "activity", "squad", "minimum", "highlight-position", "highlight-active",
    ].map(id => [id, document.getElementById(id)]));
    const escape = value => String(value).replace(/[&<>"']/g, character => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    })[character]);
    const dateLabel = value => new Date(`${value}T12:00:00Z`).toLocaleDateString("en-GB", {
        day: "numeric", month: "short", year: "numeric", timeZone: "UTC",
    });
    const positionNames = [...new Set([...data.positions, ...data.players.flatMap(player => Object.keys(player.positions))])];
    for (const id of ["position", "highlight-position"]) {
        for (const name of positionNames) controls[id].add(new Option(name, name));
    }
    for (const name of data.activity_groups) controls.activity.add(new Option(name, name));
    let view = "position";
    const hasPosition = (player, position) => position === "Unknown"
        ? Object.keys(player.positions).length === 0 : Object.hasOwn(player.positions, position);
    const visiblePlayers = () => data.players.filter(player =>
        player.player.toLocaleLowerCase().includes(controls.search.value.trim().toLocaleLowerCase()) &&
        (!controls.position.value || hasPosition(player, controls.position.value)) &&
        (!controls.activity.value || (controls.activity.value === "inactive"
            ? player.activity !== data.activity_groups[0] : player.activity === controls.activity.value)) &&
        (!controls.squad.value || player[controls.squad.value] > 0) &&
        player.games >= Math.max(1, Number(controls.minimum.value) || 1)
    );

    const activityLabel = player => player.activity === data.activity_groups[0] ? "Active"
        : player.activity === "Within the last year" ? "<1 year" : player.activity;
    const rowClass = player => [
        player.activity === data.activity_groups[0] && controls["highlight-active"].checked ? "active-row" : "",
        controls["highlight-position"].value && hasPosition(player, controls["highlight-position"].value) ? "position-highlight" : "",
    ].join(" ");
    const activityCell = player => `<td class="${player.activity === data.activity_groups[0] && controls["highlight-active"].checked ? "active" : ""}" title="${escape(player.activity)}">${escape(activityLabel(player))}</td>`;

    function table(players) {
        const highlight = controls["highlight-position"].value;
        return `<div class="table-scroll" tabindex="0" role="region" aria-label="Player appearances"><table>
            <colgroup><col class="rank"><col class="player"><col class="positions"><col class="games"><col class="career"><col class="last-game"><col class="activity"></colgroup>
            <thead><tr><th scope="col">#</th><th scope="col">Player</th><th scope="col">Positions / starts</th>
            <th scope="col" class="numeric">Games</th><th scope="col" class="numeric">Career</th><th scope="col">Last club game</th><th scope="col">Activity</th></tr></thead>
            <tbody>${players.map((player, index) => {
                const positions = Object.entries(player.positions).map(([name, count]) => {
                    const label = `${escape(name)} (${count})`;
                    return `<span class="position-entry" title="${escape(name)}: ${count} starts">${name === highlight ? `<mark>${label}</mark>` : label}</span>`;
                }).join(" ") || "Unknown";
                return `<tr class="${rowClass(player)}">
                    <td>${index + 1}</td><td><strong>${escape(player.player)}</strong></td><td>${positions}</td>
                    <td class="numeric"><strong>${player.games}</strong></td><td class="numeric">${player.career_games}</td>
                    <td class="date">${dateLabel(player.last_appearance)}</td>${activityCell(player)}</tr>`;
            }).join("")}</tbody></table></div>`;
    }

    function coverTable(players, position) {
        return `<h4>Other players with starts at ${escape(position)} <span>(${players.length})</span></h4>
            <div class="table-scroll" tabindex="0" role="region" aria-label="${escape(position)} secondary cover"><table class="cover-table">
            <thead><tr><th scope="col">Player</th><th scope="col">Main position</th><th scope="col" class="numeric">Starts at ${escape(position)}</th><th scope="col">Last club game</th><th scope="col">Activity</th></tr></thead>
            <tbody>${players.map(player => `<tr class="${rowClass(player)}"><td><strong>${escape(player.player)}</strong></td>
                <td>${escape(player.primary_position)}</td><td class="numeric">${player.positions[position]}</td>
                <td class="date">${dateLabel(player.last_appearance)}</td>${activityCell(player)}</tr>`).join("")}</tbody></table></div>`;
    }

    function content(players, mode) {
        if (!players.length) return '<p class="empty">No players match these filters.</p>';
        if (mode === "ranking") return table(players);
        const groups = mode === "position" ? positionNames : data.activity_groups;
        return groups.map(group => {
            if (mode === "position" && controls.position.value && controls.position.value !== group) return "";
            const members = players.filter(player => mode === "position" ? player.primary_position === group : player.activity === group);
            const cover = mode === "position" ? players.filter(player => player.primary_position !== group && hasPosition(player, group))
                .sort((first, second) => second.positions[group] - first.positions[group] || second.games - first.games || first.player.localeCompare(second.player)) : [];
            return members.length || cover.length ? `<section class="player-group"><h3>${escape(group)}<span>${members.length} ${mode === "position" ? "primary " : ""}player${members.length === 1 ? "" : "s"}</span></h3>${members.length ? table(members) : ""}${cover.length ? coverTable(cover, group) : ""}</section>` : "";
        }).join("");
    }

    function render() {
        const players = visiblePlayers();
        const active = players.filter(player => player.activity === data.activity_groups[0]).length;
        document.getElementById("summary").textContent = `${players.length} of ${data.players.length} players · ${active} active · ${players.length - active} inactive`;
        const filters = [
            controls.search.value.trim() ? `Name: ${controls.search.value.trim()}` : "",
            controls.position.value || "All positions", controls.activity.value === "inactive" ? "Inactive this season" : controls.activity.value || "All activity",
            controls.squad.selectedOptions[0].textContent, `Minimum ${Math.max(1, Number(controls.minimum.value) || 1)} period games`,
        ];
        document.getElementById("filter-summary").textContent = filters.filter(Boolean).join(" · ");
        document.getElementById("results").innerHTML = content(players, view);
        document.getElementById("results").setAttribute("aria-labelledby", `tab-${view}`);
        document.getElementById("print-views").innerHTML = [
            ["position", "Players by position"], ["activity", "Players by activity"], ["ranking", "Games played ranking"],
        ].map(([mode, title]) => `<section class="print-section"><h2>${title}</h2>${content(players, mode)}</section>`).join("");
    }

    document.addEventListener("input", event => {
        if (event.target.id in controls) render();
    });
    document.addEventListener("change", event => {
        if (event.target.id in controls) render();
    });
    document.addEventListener("keydown", event => {
        if (!event.target.matches('[role="tab"]') || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
        event.preventDefault();
        const tabs = [...document.querySelectorAll('[role="tab"]')];
        const index = tabs.indexOf(event.target);
        const next = event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1
            : (index + (event.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
        tabs[next].focus();
        tabs[next].click();
    });
    document.addEventListener("click", event => {
        const tab = event.target.closest("[data-view]");
        if (tab) {
            view = tab.dataset.view;
            document.querySelectorAll("[data-view]").forEach(button => {
                button.setAttribute("aria-selected", String(button === tab));
                button.tabIndex = button === tab ? 0 : -1;
            });
            render();
        }
        if (event.target.id === "reset") {
            Object.values(controls).forEach(control => { control.value = ""; });
            controls.minimum.value = "1";
            controls["highlight-active"].checked = true;
            render();
        }
        if (event.target.id === "print") window.print();
        if (event.target.id === "csv") {
            const rows = [["Player", "Period games", "Career games as of", "Positions (starts in period)", "Last club appearance", "Activity", "Period start", "Period end", "As of"],
                ...visiblePlayers().map(player => [player.player, player.games,
                    player.career_games, Object.entries(player.positions).map(([name, count]) => `${name} (${count})`).join(", ") || "Unknown",
                    player.last_appearance, player.activity, data.start, data.end, data.as_of])];
            const csv = rows.map(row => row.map(value => {
                const text = String(value);
                const safe = /^[=+@\-\t\r\n]/.test(text) ? `'${text}` : text;
                return `"${safe.replaceAll('"', '""')}"`;
            }).join(",")).join("\r\n");
            const url = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
            const link = document.createElement("a");
            link.href = url;
            link.download = `egrfc-player-register-${data.start}-${data.end}.csv`;
            link.click();
            setTimeout(() => URL.revokeObjectURL(url), 1000);
        }
    });
    render();
})();