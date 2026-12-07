let allMatches = [];
let filteredMatches = [];
let pagination = { page: 1, pageSize: 10 };
let isInitialisingControls = false;
let appearancesByGameId = new Map();
let profilesByName = new Map();
let setPieceByGameId = new Map();
let lineoutsByGameId = new Map();
const TEAM_SHEET_MODES = ['bold', 'compact', 'pitch'];
let teamSheetDisplayMode = 'bold';
let clubLogosManifest = {}; // Will be populated by loadLogosManifest()
let matchInfoAnalysisRailInitialised = false;

const MATCH_INFO_FILTERS_OFFCANVAS_ID = 'matchInfoFiltersOffcanvas';

// Load the logos manifest on page load
async function loadLogosManifest() {
    try {
        const response = await fetch('data/logos.json');
        if (response.ok) {
            clubLogosManifest = await response.json();
        }
    } catch (_error) {
        console.warn('Could not load logos manifest', _error);
    }
}

function isSelectPickerEnabled() {
    return !!(window.jQuery && window.jQuery.fn && window.jQuery.fn.selectpicker);
}

function escapeHtml(value) {
    return String(value ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#039;');
}

function escapeAttribute(value) {
    return String(value ?? '')
        .replace(/&/g, '&amp;')
        .replace(/"/g, '&quot;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;');
}

// Normalise a player name for loose matching: lowercase, single spaces, trimmed.
// Intentionally keeps non-alphanumeric characters (hyphens, apostrophes) so that
// "O'Brien" and "Smith-Jones" match correctly in display contexts.
// NOT equivalent to Python's normalize_lookup_key() (which strips all non-alnum).
// Use this for player name lookups in JS; use normalize_lookup_key() in Python.
function canonicalizeName(value) {
    return String(value || '').trim().toLowerCase().replace(/\s+/g, ' ');
}

function choosePreferredProfile(existing, candidate) {
    if (!existing) return candidate;
    if (!candidate) return existing;

    const existingPhoto = String(existing?.photo_url || '').trim();
    const candidatePhoto = String(candidate?.photo_url || '').trim();
    if (!existingPhoto && candidatePhoto) return candidate;
    if (existingPhoto && !candidatePhoto) return existing;

    const existingApps = Number(existing?.totalAppearances || 0);
    const candidateApps = Number(candidate?.totalAppearances || 0);
    if (candidateApps > existingApps) return candidate;
    return existing;
}

function formatDisplayDate(value) {
    const raw = String(value || '').trim();
    if (!raw) return '-';
    const isoDateMatch = raw.match(/^(\d{4})-(\d{2})-(\d{2})$/);
    const parsed = isoDateMatch
        ? new Date(Number(isoDateMatch[1]), Number(isoDateMatch[2]) - 1, Number(isoDateMatch[3]))
        : new Date(raw);
    if (Number.isNaN(parsed.getTime())) return raw;

    const day = parsed.getDate();
    const month = parsed.toLocaleDateString('en-GB', { month: 'long' });
    const year = parsed.getFullYear();
    return `${ordinalSuffix(day)} ${month} ${year}`;
}

function normaliseResult(row) {
    const result = String(row?.result || '').toUpperCase();
    const pfRaw = row?.score_for;
    const paRaw = row?.score_against;
    const pf = Number(pfRaw);
    const pa = Number(paRaw);
    const prefix = result || '-';
    const hasScores = pfRaw != null && pfRaw !== '' && Number.isFinite(pf)
        && paRaw != null && paRaw !== '' && Number.isFinite(pa);
    if (hasScores) return `${prefix} ${pf}-${pa}`;
    return prefix;
}

function resultBadgeHtml(score) {
    const text = String(score || '-').trim();
    const first = text.charAt(0).toUpperCase();
    const cls = first === 'W' ? 'result-badge--win' : first === 'L' ? 'result-badge--loss' : first === 'D' ? 'result-badge--draw' : '';
    if (!cls) return escapeHtml(text);
    return `<span class="result-badge ${cls}">${escapeHtml(text)}</span>`;
}

function formatSquadLabel(value) {
    const squad = String(value || '').trim();
    if (squad === '1st') return '1st XV';
    if (squad === '2nd') return '2nd XV';
    return squad || 'Unknown';
}

function fixtureLabel(row) {
    const dateLabel = formatDisplayDate(row?.date);
    return `${dateLabel} - ${formatSquadLabel(row?.squad)} v ${String(row?.opposition || 'Unknown')}`;
}

function parseMatchDateValue(value) {
    const raw = String(value || '').trim();
    if (!raw) return null;
    const isoDateMatch = raw.match(/^(\d{4})-(\d{2})-(\d{2})$/);
    const parsed = isoDateMatch
        ? new Date(Number(isoDateMatch[1]), Number(isoDateMatch[2]) - 1, Number(isoDateMatch[3]))
        : new Date(raw);
    if (Number.isNaN(parsed.getTime())) return null;
    parsed.setHours(0, 0, 0, 0);
    return parsed;
}

function hasRecordedResult(row) {
    const result = String(row?.result || '').trim().toUpperCase();
    if (result === 'W' || result === 'L' || result === 'D') return true;
    const pfRaw = row?.score_for;
    const paRaw = row?.score_against;
    return pfRaw != null && pfRaw !== '' && paRaw != null && paRaw !== '';
}

function limitUpcomingMatchesPerSquad(rows) {
    const today = new Date();
    today.setHours(0, 0, 0, 0);
    const nextBySquad = new Map();
    rows.forEach(row => {
        const date = parseMatchDateValue(row?.date);
        if (!date || date <= today || hasRecordedResult(row)) return;
        const squad = String(row?.squad || '').trim();
        const current = nextBySquad.get(squad);
        if (!current || date < current.date) nextBySquad.set(squad, { row, date });
    });
    const keptUpcoming = new Set([...nextBySquad.values()].map(item => item.row));
    return rows.filter(row => {
        const date = parseMatchDateValue(row?.date);
        const isUpcoming = date && date > today && !hasRecordedResult(row);
        return !isUpcoming || keptUpcoming.has(row);
    });
}

function findSquadRecentAndNextMatch(squad) {
    const squadMatches = allMatches
        .filter(row => String(row?.squad || '').trim() === squad)
        .map(row => ({ row, date: parseMatchDateValue(row?.date) }))
        .filter(item => item.date instanceof Date)
        .sort((a, b) => a.date - b.date);

    if (!squadMatches.length) return { recent: null, next: null };

    const today = new Date();
    today.setHours(0, 0, 0, 0);

    const completed = squadMatches
        .filter(item => item.date <= today || hasRecordedResult(item.row))
        .sort((a, b) => b.date - a.date);
    const recent = completed[0]?.row || null;

    const upcoming = squadMatches
        .filter(item => item.date > today && !hasRecordedResult(item.row))
        .sort((a, b) => a.date - b.date);
    const next = upcoming[0]?.row || null;

    return { recent, next };
}

function renderHeroMatchAction(row) {
    if (!row) {
        return '<span class="match-info-hero-action-card is-empty">No fixture</span>';
    }

    const gameId = String(row?.game_id || '').trim();
    const opposition = String(row?.opposition || 'Unknown').trim() || 'Unknown';
    const venue = String(row?.home_away || '').trim().toUpperCase() === 'A' ? 'A' : 'H';
    const dateText = formatDisplayDate(row?.date);
    const detail = `${opposition} (${venue})`;

    return `<button type="button" class="match-info-hero-action-card" data-match-hero-jump="${escapeAttribute(gameId)}"><span class="match-info-hero-action-date">${escapeHtml(dateText)}</span><span class="match-info-hero-action-detail">${escapeHtml(detail)}</span></button>`;
}

function renderMatchInfoHeroQuickLinks() {
    const firstLastHost = document.getElementById('matchInfoHero1stLast');
    const firstNextHost = document.getElementById('matchInfoHero1stNext');
    const secondLastHost = document.getElementById('matchInfoHero2ndLast');
    const secondNextHost = document.getElementById('matchInfoHero2ndNext');
    if (!firstLastHost || !firstNextHost || !secondLastHost || !secondNextHost) return;

    const first = findSquadRecentAndNextMatch('1st');
    const second = findSquadRecentAndNextMatch('2nd');

    firstLastHost.innerHTML = renderHeroMatchAction(first.recent);
    firstNextHost.innerHTML = renderHeroMatchAction(first.next);
    secondLastHost.innerHTML = renderHeroMatchAction(second.recent);
    secondNextHost.innerHTML = renderHeroMatchAction(second.next);
}

function eastGrinsteadTeamName(row) {
    const squadLabel = formatSquadLabel(row?.squad);
    return squadLabel ? `East Grinstead ${squadLabel}` : 'East Grinstead';
}

function buildMatchHeroData(row) {
    const isHome = String(row?.home_away || '').trim().toUpperCase() !== 'A';
    const egTeam = eastGrinsteadTeamName(row);
    const opposition = String(row?.opposition || 'Unknown').trim() || 'Unknown';
    const scoreFor = Number(row?.score_for);
    const scoreAgainst = Number(row?.score_against);
    const squad = String(row?.squad || '').trim();

    const resultClass = String(row?.result || '').toUpperCase() === 'W'
        ? 'match-info-hero--win'
        : String(row?.result || '').toUpperCase() === 'L'
            ? 'match-info-hero--loss'
            : String(row?.result || '').toUpperCase() === 'D'
                ? 'match-info-hero--draw'
                : '';

    const squadClass = squad === '1st' ? 'match-info-hero--1st' : squad === '2nd' ? 'match-info-hero--2nd' : '';
    const egSideClass = isHome ? 'match-info-hero--eg-home' : 'match-info-hero--eg-away';

    return {
        homeTeam: isHome ? egTeam : opposition,
        awayTeam: isHome ? opposition : egTeam,
        homeLogoSrc: getClubLogoSrc(isHome ? egTeam : opposition),
        awayLogoSrc: getClubLogoSrc(isHome ? opposition : egTeam),
        homeScore: Number.isFinite(isHome ? scoreFor : scoreAgainst) ? String(isHome ? scoreFor : scoreAgainst) : '-',
        awayScore: Number.isFinite(isHome ? scoreAgainst : scoreFor) ? String(isHome ? scoreAgainst : scoreFor) : '-',
        date: formatDisplayDate(row?.date),
        competition: String(row?.competition || row?.game_type || '-'),
        resultClass: `${squadClass} ${resultClass} ${egSideClass}`.trim(),
    };
}

function pickFirstScorerValue(row, keys) {
    if (!row || !Array.isArray(keys)) return undefined;
    for (const key of keys) {
        if (!(key in row)) continue;
        const value = row[key];
        if (value === null || value === undefined) continue;
        if (typeof value === 'string' && !value.trim()) continue;
        if (Array.isArray(value) && value.length === 0) continue;
        if (value && typeof value === 'object' && !Array.isArray(value) && Object.keys(value).length === 0) continue;
        return value;
    }
    return undefined;
}

function parseScorerToken(rawToken) {
    const token = String(rawToken || '').replace(/^[-*\u2022\s]+/, '').trim();
    if (!token || !/[A-Za-z]/.test(token)) return null;

    let match = token.match(/^(.+?)\s*\((\d+)\)\s*$/);
    if (match) {
        return {
            name: match[1].trim(),
            count: Math.max(1, Number.parseInt(match[2], 10) || 1),
        };
    }

    match = token.match(/^(.+?)\s*[xX]\s*(\d+)\s*$/);
    if (match) {
        return {
            name: match[1].trim(),
            count: Math.max(1, Number.parseInt(match[2], 10) || 1),
        };
    }

    match = token.match(/^(.+?)\s*[:\-]\s*(\d+)\s*$/);
    if (match) {
        return {
            name: match[1].trim(),
            count: Math.max(1, Number.parseInt(match[2], 10) || 1),
        };
    }

    return { name: token, count: 1 };
}

function scorerEntriesFromUnknown(raw) {
    if (raw === null || raw === undefined) return [];

    if (Array.isArray(raw)) {
        return raw.flatMap(item => scorerEntriesFromUnknown(item));
    }

    if (typeof raw === 'object') {
        const namedFields = ['player', 'name', 'scorer'];
        const countFields = ['count', 'tries', 'conversions', 'penalties', 'value'];
        const hasNamedField = namedFields.some(field => field in raw);
        if (hasNamedField) {
            const playerName = String(
                raw.player || raw.name || raw.scorer || ''
            ).trim();
            if (!playerName || !/[A-Za-z]/.test(playerName)) return [];
            const countValue = countFields
                .map(field => Number(raw[field]))
                .find(Number.isFinite);
            return [{ name: playerName, count: Math.max(1, countValue || 1) }];
        }

        return Object.entries(raw).flatMap(([name, value]) => {
            const cleanName = String(name || '').trim();
            if (!cleanName || !/[A-Za-z]/.test(cleanName)) return [];

            if (Number.isFinite(Number(value))) {
                return [{ name: cleanName, count: Math.max(1, Number(value) || 1) }];
            }

            if (value && typeof value === 'object') {
                const nestedCount = Number(value.count ?? value.value ?? value.total);
                if (Number.isFinite(nestedCount)) {
                    return [{ name: cleanName, count: Math.max(1, nestedCount || 1) }];
                }
            }

            const parsed = parseScorerToken(`${cleanName} ${String(value || '').trim()}`);
            return parsed ? [parsed] : [];
        });
    }

    if (typeof raw === 'string') {
        const text = raw.trim();
        if (!text) return [];

        if ((text.startsWith('[') && text.endsWith(']')) || (text.startsWith('{') && text.endsWith('}'))) {
            try {
                const parsed = JSON.parse(text);
                return scorerEntriesFromUnknown(parsed);
            } catch (_error) {
                // Fall through to token parsing when the value is not valid JSON.
            }
        }

        return text
            .split(/\r?\n|,|;|\|/)
            .map(token => parseScorerToken(token))
            .filter(Boolean);
    }

    return [];
}

function resolveScorerNameToCanonical(scorerName) {
    const nameKey = canonicalizeName(scorerName);
    const profile = profilesByName.get(nameKey);
    if (profile && profile.name) {
        return profile.name;
    }
    return scorerName;
}

function collapseScorerEntries(entries) {
    const byPlayer = new Map();
    entries.forEach(entry => {
        const rawName = String(entry?.name || '').trim();
        if (!rawName) return;
        const key = canonicalizeName(rawName);
        if (!key) return;
        const canonicalName = resolveScorerNameToCanonical(rawName);
        const existing = byPlayer.get(key) || { name: canonicalName, count: 0 };
        existing.count += Math.max(1, Number(entry?.count) || 1);
        byPlayer.set(key, existing);
    });

    return [...byPlayer.values()]
        .sort((a, b) => {
            if (b.count !== a.count) return b.count - a.count;
            return a.name.localeCompare(b.name);
        });
}

function scorerCategoryHtml(title, entries) {
    if (!entries.length) return '';
    const rows = entries
        .map(entry => {
            const playerName = String(entry?.name || '').trim();
            const link = profileLinkHref(playerName);
            const safeName = escapeHtml(playerName);
            const count = entry.count > 1 ? ` (${entry.count})` : '';
            return `<li class="match-info-scorers-item"><a class="match-team-sheet-player-link" href="${escapeAttribute(link)}">${safeName}</a>${count}</li>`;
        })
        .join('');

    return `
        <div class="match-info-scorers-group">
            <h4 class="match-info-scorers-group-title">${escapeHtml(title)}</h4>
            <ul class="match-info-scorers-list">${rows}</ul>
        </div>
    `;
}

function scorerEntryInlineHtml(entry) {
    const name = String(entry?.name || '').trim();
    const safeName = escapeHtml(name);
    const link = profileLinkHref(name);
    const count = Math.max(1, Number(entry?.count) || 1);
    const countHtml = count > 1
        ? `<span class="match-info-score-multiplier" aria-label="scored ${count} times">${count}</span>`
        : '<span class="match-info-score-multiplier match-info-score-multiplier--empty" aria-hidden="true"></span>';
    return `<span class="match-info-scorer-line"><a class="match-team-sheet-player-link" href="${escapeAttribute(link)}" style="border-bottom: none;"><span class="match-info-scorer-name">${safeName}</span></a>${countHtml}</span>`;
}

function scorerEntriesInlineHtml(entries, multiline = false) {
    if (!Array.isArray(entries) || !entries.length) return '-';
    const tokens = entries.map(entry => scorerEntryInlineHtml(entry));
    return multiline
    ? `<span class="match-info-scorer-lines">${tokens.join('')}</span>`
        : tokens.join(', ');
}

function scorerCategoriesForRow(row) {
    const categorySources = [
        {
            title: 'Tries',
            keys: ['try_scorers', 'tries_scorers', 'tries_by_player', 'triesScorers', 'tryScorers', 'tries'],
        },
        {
            title: 'Conversions',
            keys: ['conversion_scorers', 'conversions_scorers', 'conversions_by_player', 'conversionScorers', 'conversionsScorers', 'conversions', 'converters'],
        },
        {
            title: 'Penalties',
            keys: ['penalty_scorers', 'penalties_scorers', 'penalties_by_player', 'penaltyScorers', 'penaltiesScorers', 'penalties', 'penalty_kickers'],
        },
    ];

    return categorySources.map(category => {
        const raw = pickFirstScorerValue(row, category.keys);
        const entries = collapseScorerEntries(scorerEntriesFromUnknown(raw));
        return {
            title: category.title,
            entries,
            total: entries.reduce((sum, entry) => sum + (Number(entry?.count) || 0), 0),
        };
    });
}

function renderScorerMetaRow(row) {
    const categories = scorerCategoriesForRow(row);
    const hasAnyScorers = categories.some(category => category.entries.length > 0);
    if (!hasAnyScorers) return '';

    const itemBlocks = categories.map(category => `
        <div class="match-info-meta-item">
            <span class="match-info-meta-label">${escapeHtml(category.title)}</span>
            <span class="match-info-meta-value match-info-meta-value--scorers">${scorerEntriesInlineHtml(category.entries, true)}</span>
        </div>
    `);

    const itemsHtml = itemBlocks
        .map((itemHtml, index) => index < itemBlocks.length - 1
            ? `${itemHtml}<div class="match-info-meta-divider" aria-hidden="true"></div>`
            : itemHtml)
        .join('');

    return `<div class="match-info-meta-row match-info-meta-row--scoring">${itemsHtml}</div>`;
}

function renderLeadershipMetaRow(row) {
    const captain = String(row?.captain || '').trim();
    const motm = String(row?.motm || '').trim();

    if (!captain && !motm) return '';

    const items = [];

    if (captain) {
        const captainLink = profileLinkHref(captain);
        items.push(`
            <div class="match-info-meta-item">
                <span class="match-info-meta-label">Captain</span>
                <span class="match-info-meta-value"><a class="match-team-sheet-player-link" href="${escapeAttribute(captainLink)}">${escapeHtml(captain)}</a></span>
            </div>
        `);
    }

    if (motm) {
        const motmLink = profileLinkHref(motm);
        items.push(`
            <div class="match-info-meta-item">
                <span class="match-info-meta-label">Man of the Match</span>
                <span class="match-info-meta-value"><a class="match-team-sheet-player-link" href="${escapeAttribute(motmLink)}">${escapeHtml(motm)}</a></span>
            </div>
        `);
    }

    const itemsHtml = items
        .map((itemHtml, index) => index < items.length - 1
            ? `${itemHtml}<div class="match-info-meta-divider" aria-hidden="true"></div>`
            : itemHtml)
        .join('');

    const rowClass = items.length > 1 ? 'match-info-meta-row match-info-meta-row--paired' : 'match-info-meta-row';
    return `<div class="${rowClass}">${itemsHtml}</div>`;
}

function pitcheroLinkButtonHtml(row) {
    const url = String(row?.pitchero_match_url || '').trim();
    if (!url) return '';
    return `<a class="match-info-external-link" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer"><i class="bi bi-box-arrow-up-right" aria-hidden="true"></i><span>Open Pitchero Match Centre</span></a>`;
}

function profileLinkHref(playerName) {
    return `player-profile.html?player=${encodeURIComponent(String(playerName || '').trim())}`;
}

function formatPositionLabel(position) {
    return String(position || '')
        .trim()
    .toUpperCase()
    .replace(/\s+/g, ' ');
}

function captainBadgeHtml(isCaptain, isViceCaptain) {
    const badges = [];
    if (isCaptain) {
        badges.push('<span class="match-team-sheet-badge match-team-sheet-badge--captain"><span class="match-team-sheet-badge-label-full">Captain</span><span class="match-team-sheet-badge-label-short">C</span></span>');
    }
    if (isViceCaptain) {
        badges.push('<span class="match-team-sheet-badge match-team-sheet-badge--vice"><span class="match-team-sheet-badge-label-full">VC</span><span class="match-team-sheet-badge-label-short">VC</span></span>');
    }
    return badges.join('');
}

function ordinalSuffix(value) {
    const n = Number(value || 0);
    if (!Number.isFinite(n) || n <= 0) return String(value || '');
    const mod100 = n % 100;
    if (mod100 >= 11 && mod100 <= 13) return `${n}th`;
    const mod10 = n % 10;
    if (mod10 === 1) return `${n}st`;
    if (mod10 === 2) return `${n}nd`;
    if (mod10 === 3) return `${n}rd`;
    return `${n}th`;
}

function milestoneBadgeHtml(row) {
    const markers = [];
    const clubCount = Number(row?.club_appearance_number || 0);
    const firstXVCount = Number(row?.first_xv_appearance_number || 0);

    const markerMeta = {
        1: { levelClass: 'match-team-sheet-milestone--debut', iconText: '1' },
        25: { levelClass: 'match-team-sheet-milestone--25', iconText: '25' },
        50: { levelClass: 'match-team-sheet-milestone--50', iconText: '50' },
        100: { levelClass: 'match-team-sheet-milestone--100', iconText: '100' },
    };

    const pushMarker = (count, scopeClass, scopeLabel) => {
        const meta = markerMeta[count];
        if (!meta) return;
        const milestoneLabel = count === 1 ? 'debut' : `${ordinalSuffix(count)} appearance`;
        const title = `${scopeLabel} ${milestoneLabel}`;
        const markerInner = `<span class="match-team-sheet-milestone-text">${meta.iconText}</span>`;
        markers.push(
            `<span class="match-team-sheet-milestone ${scopeClass} ${meta.levelClass}" title="${escapeHtml(title)}" aria-label="${escapeHtml(title)}"><span class="match-team-sheet-milestone-core">${markerInner}</span></span>`
        );
    };

    if ([1, 25, 50, 100].includes(clubCount)) {
        pushMarker(clubCount, 'match-team-sheet-milestone--scope-club', 'Club');
    }

    if ([1, 25, 50, 100].includes(firstXVCount)) {
        pushMarker(firstXVCount, 'match-team-sheet-milestone--scope-first-xv', '1st XV');
    }

    return markers.join('');
}

function appearanceCountHtml(row, showFirstXVCount = false) {
    const clubCount = Number(row?.club_appearance_number || 0);
    const firstXVCount = Number(row?.first_xv_appearance_number || 0);
    if (!clubCount && (!showFirstXVCount || !firstXVCount)) return '';
    const profile = profilesByName.get(canonicalizeName(row?.player));
    const estimateNote = Number(profile?.historicEstimatedAppearances || 0) > 0
        ? ' (includes estimated historic appearances)'
        : '';

    if (showFirstXVCount) {
        const title = `1st XV appearances: ${firstXVCount}; Total club appearances: ${clubCount}${estimateNote}`;
        const countLine = `<span class="match-team-sheet-appearance-count-line"><span style="margin-right: 2px; font-weight: bold; color:var(--primary-color);">${escapeHtml(firstXVCount)}</span><span style="opacity: 0.5;">${escapeHtml(clubCount)}</span></span>`;
        return `<span class="match-team-sheet-appearance-count" title="${escapeHtml(title)}" aria-label="${escapeHtml(title)}">${countLine}</span>`;
    }

    const title = `Club appearance #${clubCount}${estimateNote}`;
    const clubLine = `<span class="match-team-sheet-appearance-count-line" style="opacity: 0.5;">${escapeHtml(clubCount)}</span>`;
    return `<span class="match-team-sheet-appearance-count" title="${escapeHtml(title)}" aria-label="${escapeHtml(title)}">${clubLine}</span>`;
}

function hasAnyMilestone(rows) {
    return rows.some(row => [1, 25, 50, 100].includes(Number(row?.club_appearance_number || 0))
        || [1, 25, 50, 100].includes(Number(row?.first_xv_appearance_number || 0)));
}

function milestoneLegendHtml(showLegend) {
    if (!showLegend) return '';

    const icon = (scopeClass, levelClass, text, title) => {
        const inner = `<span class="match-team-sheet-milestone-text">${text}</span>`;
        return `<span class="match-team-sheet-milestone ${scopeClass} ${levelClass}" aria-hidden="true" title="${escapeHtml(title)}"><span class="match-team-sheet-milestone-core">${inner}</span></span>`;
    };

    const pairedIcon = (levelClass, text, label) => `
        <span class="match-team-sheet-legend-pair" aria-hidden="true">
            <span class="match-team-sheet-legend-pair-icon match-team-sheet-legend-pair-icon--club">${icon('match-team-sheet-milestone--scope-club', levelClass, text, `Club ${label}`)}</span>
            <span class="match-team-sheet-legend-pair-icon match-team-sheet-legend-pair-icon--first-xv">${icon('match-team-sheet-milestone--scope-first-xv', levelClass, text, `1st XV ${label}`)}</span>
        </span>
    `;

    return `
        <div class="match-team-sheet-legend" aria-label="Appearance milestone key">
            <h4 class="match-team-sheet-legend-title">Milestone Appearances</h4>
            <div class="match-team-sheet-legend-row">
                <span class="match-team-sheet-legend-scopes">Club<br><strong>1st XV</strong></span>
                <span class="match-team-sheet-legend-item">${pairedIcon('match-team-sheet-milestone--debut', '1', 'debut')}<span class="match-team-sheet-legend-text">Debut</span></span>
                <span class="match-team-sheet-legend-item">${pairedIcon('match-team-sheet-milestone--25', '25', '25th appearance')}<span class="match-team-sheet-legend-text">25th</span></span>
                <span class="match-team-sheet-legend-item">${pairedIcon('match-team-sheet-milestone--50', '50', '50th appearance')}<span class="match-team-sheet-legend-text">50th</span></span>
                <span class="match-team-sheet-legend-item">${pairedIcon('match-team-sheet-milestone--100', '100', '100th appearance')}<span class="match-team-sheet-legend-text">100th</span></span>
            </div>
        </div>
    `;
}

function playerIdentityHtml(playerName, profile, isCaptain, isViceCaptain, row, showFirstXVCount = false) {
    const safeName = escapeHtml(playerName || 'Unknown');
    const photoUrl = String(profile?.photo_url || '').trim();
    const hasProfile = !!profile;
    const milestoneMarkup = milestoneBadgeHtml(row);
    const trailingMetaMarkup = milestoneMarkup || appearanceCountHtml(row, showFirstXVCount);

    const avatar = photoUrl
        ? `<img class="match-team-sheet-avatar" src="${escapeHtml(photoUrl)}" alt="${safeName}" loading="lazy">`
        : '<span class="match-team-sheet-avatar-placeholder" aria-hidden="true"><i class="bi bi-person-fill"></i></span>';

    const nameMarkup = hasProfile
        ? `<a class="match-team-sheet-player-link" href="${profileLinkHref(playerName)}">${safeName}</a>`
        : `<span class="match-team-sheet-player-name">${safeName}</span>`;

    return `
        <span class="match-team-sheet-player-wrap">
            ${avatar}
            <span class="match-team-sheet-player-text">
                ${nameMarkup}
                ${trailingMetaMarkup}
                ${captainBadgeHtml(isCaptain, isViceCaptain)}
            </span>
        </span>
    `;
}

function positionLabelHtml(position) {
    const raw = String(position || '').trim().toUpperCase();
    if (!raw) return '';
    return `<span class="match-team-sheet-position-label" aria-label="${escapeHtml(raw)}"><span class="match-team-sheet-position-label-text">${formatPositionLabel(raw)}</span></span>`;
}

function teamSheetModeTitle(mode) {
    if (mode === 'compact') return 'Compact';
    if (mode === 'pitch') return 'Pitch';
    return 'Bold';
}

function nextTeamSheetMode(mode) {
    const currentIndex = TEAM_SHEET_MODES.indexOf(mode);
    if (currentIndex < 0) return TEAM_SHEET_MODES[0];
    return TEAM_SHEET_MODES[(currentIndex + 1) % TEAM_SHEET_MODES.length];
}

function teamSheetModeClass() {
    if (teamSheetDisplayMode === 'compact') return 'match-team-sheet--compact';
    if (teamSheetDisplayMode === 'pitch') return 'match-team-sheet--pitch';
    return 'match-team-sheet--bold';
}

function teamSheetModeToggleLabel() {
    return `View: ${teamSheetModeTitle(teamSheetDisplayMode)}`;
}

function teamSheetModeToggleTitle() {
    return `Switch to ${teamSheetModeTitle(nextTeamSheetMode(teamSheetDisplayMode))} view`;
}

function buildTeamSheetRows(rows, startNumber, endNumberInclusive, showFirstXVCount) {
    const byNumber = new Map(rows.map(row => [Number(row?.number), row]));
    const htmlRows = [];

    for (let number = startNumber; number <= endNumberInclusive; number += 1) {
        const row = byNumber.get(number);
        const playerName = String(row?.player || '').trim();
        const profile = profilesByName.get(canonicalizeName(playerName));

        htmlRows.push(`
            <li class="match-team-sheet-item${row ? '' : ' match-team-sheet-item--empty'}">
                <span class="match-team-sheet-number-wrap">
                    <span class="match-team-sheet-number">${number}</span>
                    ${positionLabelHtml(row?.position)}
                </span>
                <span class="match-team-sheet-content">
                    ${row
                        ? `${playerIdentityHtml(playerName, profile, !!row?.is_captain, !!row?.is_vice_captain, row, showFirstXVCount)}`
                        : '<span class="match-team-sheet-empty">Not listed</span>'}
                </span>
            </li>
        `);
    }

    return htmlRows.join('');
}

function buildReplacementsRows(rows, showFirstXVCount) {
    const replacements = rows
        .filter(row => Number(row?.number) >= 16)
        .sort((a, b) => Number(a?.number || 0) - Number(b?.number || 0));

    if (!replacements.length) {
        return '<li class="match-team-sheet-item match-team-sheet-item--empty"><span class="match-team-sheet-number-wrap"><span class="match-team-sheet-number">16+</span></span><span class="match-team-sheet-content"><span class="match-team-sheet-empty">No replacements listed</span></span></li>';
    }

    return replacements.map(row => {
        const number = Number(row?.number || 0);
        const playerName = String(row?.player || '').trim();
        const profile = profilesByName.get(canonicalizeName(playerName));
        return `
            <li class="match-team-sheet-item">
                <span class="match-team-sheet-number-wrap">
                    <span class="match-team-sheet-number">${number}</span>
                    ${positionLabelHtml(row?.position)}
                </span>
                <span class="match-team-sheet-content">
                    ${playerIdentityHtml(playerName, profile, !!row?.is_captain, !!row?.is_vice_captain, row, showFirstXVCount)}
                </span>
            </li>
        `;
    }).join('');
}

function playerNameMarkup(playerName, profile, linkClass = 'match-team-sheet-player-link', nameClass = 'match-team-sheet-player-name') {
    const safeName = escapeHtml(playerName || 'Unknown');
    if (profile) {
        return `<a class="${linkClass}" href="${profileLinkHref(playerName)}">${safeName}</a>`;
    }
    return `<span class="${nameClass}">${safeName}</span>`;
}

function splitPitchDisplayName(playerName) {
    const tokens = String(playerName || '').trim().split(/\s+/).filter(Boolean);
    if (!tokens.length) {
        return { firstName: 'Not', surname: 'listed' };
    }
    if (tokens.length === 1) {
        return { firstName: tokens[0], surname: '' };
    }
    return {
        firstName: tokens[0],
        surname: tokens.slice(1).join(' '),
    };
}

function pitchNameHtml(playerName, profile) {
    const { firstName, surname } = splitPitchDisplayName(playerName);
    const firstLine = `<span class="match-team-sheet-pitch-name-line match-team-sheet-pitch-name-line--first">${escapeHtml(firstName)}</span>`;
    const secondLine = surname
        ? `<span class="match-team-sheet-pitch-name-line match-team-sheet-pitch-name-line--surname">${escapeHtml(surname)}</span>`
        : '';
    const inner = `${firstLine}${secondLine}`;

    if (profile) {
        return `<a class="match-team-sheet-pitch-name-link" href="${profileLinkHref(playerName)}">${inner}</a>`;
    }
    return `<span class="match-team-sheet-pitch-name">${inner}</span>`;
}

function captainOverlayHtml(isCaptain, isViceCaptain) {
    const badges = captainBadgeHtml(isCaptain, isViceCaptain);
    if (!badges) return '';
    return `<span class="match-team-sheet-pitch-captain-overlay">${badges}</span>`;
}

function pitchStarterTileHtml(row, fallbackNumber, options = {}) {
    const { isReplacement = false, showFirstXVCount = false } = options;
    const number = Number(row?.number || fallbackNumber || 0);
    const playerName = String(row?.player || '').trim();
    const profile = profilesByName.get(canonicalizeName(playerName));
    const safeName = escapeHtml(playerName || 'Not listed');
    const photoUrl = String(profile?.photo_url || '').trim();
    const avatar = row
        ? (photoUrl
            ? `<img class="match-team-sheet-pitch-avatar" src="${escapeHtml(photoUrl)}" alt="${safeName}" loading="lazy">`
            : '<span class="match-team-sheet-pitch-avatar-placeholder" aria-hidden="true"><i class="bi bi-person-fill"></i></span>')
        : '<span class="match-team-sheet-pitch-avatar-placeholder" aria-hidden="true"><i class="bi bi-dash"></i></span>';

    const milestoneBadges = row ? milestoneBadgeHtml(row) : '';
    const captainOverlay = row ? captainOverlayHtml(!!row?.is_captain, !!row?.is_vice_captain) : '';
    const appearanceOverlay = row ? appearanceCountHtml(row, showFirstXVCount) : '';
    const trailingOverlay = milestoneBadges
        ? `<span class="match-team-sheet-pitch-milestones">${milestoneBadges}</span>`
        : (appearanceOverlay
            ? `<span class="match-team-sheet-pitch-appearance-overlay">${appearanceOverlay}</span>`
            : '');
    const numberDisplay = number > 0 ? String(number) : '-';
    const positionLabel = row ? positionLabelHtml(row?.position) : '';
    const replacementClass = isReplacement ? ' match-team-sheet-pitch-player--replacement' : '';
    const numberClass = number > 0 ? ` match-team-sheet-pitch-player--n${number}` : '';

    return `
        <li class="match-team-sheet-pitch-player${replacementClass}${numberClass}${row ? '' : ' match-team-sheet-pitch-player--empty'}">
            <span class="match-team-sheet-pitch-avatar-wrap">
                ${avatar}
                ${captainOverlay}
                ${trailingOverlay}
            </span>
            <span class="match-team-sheet-pitch-body">
                    <span class="match-team-sheet-number">${escapeHtml(numberDisplay)}</span>
                <span class="match-team-sheet-pitch-name-wrap">
                    ${row ? pitchNameHtml(playerName, profile) : '<span class="match-team-sheet-pitch-name"><span class="match-team-sheet-pitch-name-line match-team-sheet-pitch-name-line--first">Not</span><span class="match-team-sheet-pitch-name-line match-team-sheet-pitch-name-line--surname">listed</span></span>'}
                </span>
            </span>
        </li>
    `;
}

function pitchFormationHtml(rows, showFirstXVCount) {
    const rowsByNumber = new Map(rows.map(row => [Number(row?.number), row]));
    return `
        <div class="match-team-sheet-pitch-wrap">
            <ol class="match-team-sheet-pitch" role="group" aria-label="Starting XV pitch formation">
                ${Array.from({ length: 15 }, (_value, index) => {
                    const number = index + 1;
                    return pitchStarterTileHtml(rowsByNumber.get(number), number, { showFirstXVCount });
                }).join('')}
            </ol>
        </div>
    `;
}

function pitchReplacementsHtml(rows, showFirstXVCount) {
    const replacements = rows
        .filter(row => Number(row?.number) >= 16)
        .sort((a, b) => Number(a?.number || 0) - Number(b?.number || 0));

    if (!replacements.length) {
        return '<p class="match-team-sheet-empty-note">No replacements listed.</p>';
    }

    return `
        <ol class="match-team-sheet-pitch-replacements">
            ${replacements.map(row => pitchStarterTileHtml(row, Number(row?.number || 0), { isReplacement: true, showFirstXVCount })).join('')}
        </ol>
    `;
}

function teamSheetMainContentHtml(rows, showFirstXVCount) {
    if (teamSheetDisplayMode === 'pitch') {
        return `
            <div class="match-team-sheet-starting-header">
                <h3 class="match-team-sheet-title">Starting XV</h3>
            </div>
            <div class="match-team-sheet-pitch-layout">
                ${pitchFormationHtml(rows, showFirstXVCount)}
                <div class="match-team-sheet-panel match-team-sheet-panel--replacements match-team-sheet-panel--pitch-replacements">
                    <div class="match-team-sheet-replacements-header-wrap">
                        <h3 class="match-team-sheet-title">Replacements</h3>
                    </div>
                    ${pitchReplacementsHtml(rows, showFirstXVCount)}
                </div>
            </div>
        `;
    }

    return `
        <div class="match-team-sheet-starting-header">
            <h3 class="match-team-sheet-title">Starting XV</h3>
        </div>
        <div class="match-team-sheet-top-grid">
            <div class="match-team-sheet-panel match-team-sheet-panel--forwards">
                <h4 class="match-team-sheet-subtitle">Forwards</h4>
                <ol class="match-team-sheet-list" start="1">
                    ${buildTeamSheetRows(rows, 1, 8, showFirstXVCount)}
                </ol>
            </div>
            <div class="match-team-sheet-panel match-team-sheet-panel--backs">
                <h4 class="match-team-sheet-subtitle">Backs</h4>
                <ol class="match-team-sheet-list" start="9">
                    ${buildTeamSheetRows(rows, 9, 15, showFirstXVCount)}
                </ol>
            </div>
        </div>
        <div class="match-team-sheet-panel match-team-sheet-panel--replacements">
            <div class="match-team-sheet-replacements-header-wrap">
                <h3 class="match-team-sheet-title">Replacements</h3>
            </div>
            <ol class="match-team-sheet-list" start="16">
                ${buildReplacementsRows(rows, showFirstXVCount)}
            </ol>
        </div>
    `;
}

function teamSheetSectionHtml(gameId) {
    const rows = (appearancesByGameId.get(String(gameId || '').trim()) || [])
        .slice()
        .sort((a, b) => Number(a?.number || 0) - Number(b?.number || 0));
    const showMilestoneLegend = hasAnyMilestone(rows);
    const selectedMatch = allMatches.find(
        row => String(row?.game_id || '').trim() === String(gameId || '').trim(),
    );
    const squad = String(selectedMatch?.squad || rows[0]?.squad || '').trim();
    const squadClass = squad === '2nd' ? 'match-team-sheet--squad-2nd' : 'match-team-sheet--squad-1st';

    if (!rows.length) {
        return `
            <section class="match-team-sheet ${teamSheetModeClass()} match-team-sheet--squad-1st" aria-label="Team sheet">
                <div class="match-team-sheet-header-wrap">
                    <div class="match-team-sheet-header">Team Sheet</div>
                    <button type="button" class="match-team-sheet-mode-toggle" data-team-sheet-mode-toggle title="${escapeAttribute(teamSheetModeToggleTitle())}" aria-label="${escapeAttribute(teamSheetModeToggleTitle())}">${teamSheetModeToggleLabel()}</button>
                </div>
                <p class="match-team-sheet-empty-note">No team-sheet data is available for this match.</p>
            </section>
        `;
    }

    return `
        <section class="match-team-sheet ${teamSheetModeClass()} ${squadClass}" aria-label="Team sheet">
            <div class="match-team-sheet-header-wrap">
                <div class="match-team-sheet-header">Team Sheet</div>
                <button type="button" class="match-team-sheet-mode-toggle" data-team-sheet-mode-toggle title="${escapeAttribute(teamSheetModeToggleTitle())}" aria-label="${escapeAttribute(teamSheetModeToggleTitle())}">${teamSheetModeToggleLabel()}</button>
            </div>
            ${teamSheetMainContentHtml(rows, squad === '1st')}
            ${milestoneLegendHtml(showMilestoneLegend)}
        </section>
    `;
}

function numberIfFinite(value) {
    const n = Number(value);
    return Number.isFinite(n) ? n : null;
}

function optionalNumberIfFinite(value) {
    if (value === null || value === undefined) return null;
    if (typeof value === 'string' && value.trim() === '') return null;
    const n = Number(value);
    return Number.isFinite(n) ? n : null;
}

function normalizeSuccessRate(won, total, fallbackRate) {
    if (won !== null && total !== null && total > 0) {
        return won / total;
    }
    return numberIfFinite(fallbackRate);
}

function formatVideoStatValue(value, formatter) {
    if (value === null || value === undefined || Number.isNaN(value)) return '-';
    if (formatter === 'percent') return `${Math.round(Number(value) * 100)}%`;
    if (formatter === 'fixed1') return Number(value).toFixed(1);
    return String(Math.round(Number(value)));
}

function metricRowHtml(label, homeValue, awayValue, formatter = 'integer', higherIsBetter = true) {
    const homeNum = numberIfFinite(homeValue);
    const awayNum = numberIfFinite(awayValue);
    if (homeNum === null && awayNum === null) return '';

    let homeLead = false;
    let awayLead = false;
    if (homeNum !== null && awayNum !== null && homeNum !== awayNum) {
        if (higherIsBetter) {
            homeLead = homeNum > awayNum;
            awayLead = awayNum > homeNum;
        } else {
            homeLead = homeNum < awayNum;
            awayLead = awayNum < homeNum;
        }
    }

    return `
        <tr>
            <td class="video-analysis-value video-analysis-value--home ${homeLead ? 'video-analysis-value--lead' : ''}">${escapeHtml(formatVideoStatValue(homeNum, formatter))}</td>
            <th scope="row" class="video-analysis-label">${escapeHtml(label)}</th>
            <td class="video-analysis-value video-analysis-value--away ${awayLead ? 'video-analysis-value--lead' : ''}">${escapeHtml(formatVideoStatValue(awayNum, formatter))}</td>
        </tr>
    `;
}

function buildVideoAnalysisRows(homeStats, awayStats) {
    const scrumRows = [
        metricRowHtml('Won', homeStats?.scrums_won, awayStats?.scrums_won),
        metricRowHtml('Lost', homeStats?.scrums_lost, awayStats?.scrums_lost, 'integer', false),
        metricRowHtml('Success', homeStats?.scrums_success_rate, awayStats?.scrums_success_rate, 'percent'),
    ].filter(Boolean).join('');

    const lineoutRows = [
        metricRowHtml('Won', homeStats?.lineouts_won, awayStats?.lineouts_won),
        metricRowHtml('Lost', homeStats?.lineouts_lost, awayStats?.lineouts_lost, 'integer', false),
        metricRowHtml('Success', homeStats?.lineouts_success_rate, awayStats?.lineouts_success_rate, 'percent'),
    ].filter(Boolean).join('');

    const hasRedZoneData = [
        homeStats?.entries_22m,
        homeStats?.tries,
        homeStats?.tries_per_entry,
        homeStats?.points_per_entry,
        awayStats?.entries_22m,
        awayStats?.tries,
        awayStats?.tries_per_entry,
        awayStats?.points_per_entry,
    ].some(value => value !== null && value !== undefined);

    const redZoneRows = hasRedZoneData
        ? [
            metricRowHtml('22m entries', homeStats?.entries_22m, awayStats?.entries_22m),
            metricRowHtml('Tries', homeStats?.tries, awayStats?.tries),
            metricRowHtml('Efficiency', homeStats?.tries_per_entry, awayStats?.tries_per_entry, 'percent'),
            metricRowHtml('Points per entry', homeStats?.points_per_entry, awayStats?.points_per_entry, 'fixed1'),
        ].filter(Boolean).join('')
        : '';

    return { scrumRows, lineoutRows, redZoneRows };
}

function lineoutDetailValue(value) {
    const text = String(value ?? '').trim();
    return text || '-';
}

function getPlayerShortName(fullName) {
    if (!fullName) return '-';
    const name = String(fullName).trim();
    const canonicalName = canonicalizeName(name);
    const parts = name.split(/\s+/).filter(Boolean);

    if (parts.length >= 2) {
        const firstName = parts[0];
        const surname = parts[parts.length - 1];
        if (surname.includes('-')) {
            const hyphenInitials = surname
                .split('-')
                .map(part => String(part || '').trim())
                .filter(Boolean)
                .map(part => part[0]?.toUpperCase() || '')
                .join('');
            if (hyphenInitials) {
                return `${firstName} ${hyphenInitials}`;
            }
        }
    }

    const profile = profilesByName.get(canonicalName);
    if (profile && String(profile?.short_name || '').trim()) {
        return String(profile.short_name).trim();
    }
    return name || '-';
}

function playerShortNameLinkHtml(fullName) {
    const name = String(fullName || '').trim();
    if (!name) return '-';
    const shortName = getPlayerShortName(name);
    const href = profileLinkHref(name);
    return `<a class="player-link" href="${escapeAttribute(href)}">${escapeHtml(shortName)}</a>`;
}

function lineoutResultWithNote(row, includeNote = true) {
    const won = row?.won;
    const isWon = won === true || won === 1 || String(won || '').toLowerCase() === 'true';
    if (isWon) return 'Won';

    const isLost = won === false || won === 0 || String(won || '').toLowerCase() === 'false';
    if (!isLost) return '-';

    if (!includeNote) return 'Lost';

    // Prefer explicit backend notes; fall back to derived context
    const backendNote = String(row?.notes || '').trim();
    if (backendNote) return `Lost - ${backendNote}`;

    const noteParts = [];
    const half = String(row?.half || '').trim();
    if (half) noteParts.push(`H${half}`);
    const area = String(row?.area || '').trim();
    if (area && area.toLowerCase() !== 'unknown') noteParts.push(area);

    return noteParts.length ? `Lost (${noteParts.join(', ')})` : 'Lost';
}

function buildLineoutDetailRows(gameId) {
    const rows = (lineoutsByGameId.get(String(gameId || '').trim()) || [])
        .slice()
        .sort((a, b) => Number(a?.seq_id || 0) - Number(b?.seq_id || 0));

    if (!rows.length) return '';

    const numbersClass = (numbersValue) => {
        const match = String(numbersValue || '').match(/\d+/);
        if (!match) return 'video-analysis-lineout-numbers--other';
        const n = Number(match[0]);
        if (n <= 4) return 'video-analysis-lineout-numbers--4';
        if (n === 5) return 'video-analysis-lineout-numbers--5';
        if (n === 6) return 'video-analysis-lineout-numbers--6';
        if (n >= 7) return 'video-analysis-lineout-numbers--7';
        return 'video-analysis-lineout-numbers--other';
    };

    const numbersLabel = (numbersValue) => {
        const raw = String(numbersValue || '').trim();
        const match = raw.match(/^\d+$/);
        if (!match) return raw || '-';
        return `${Number(match[0])}-man`;
    };

    return rows.map((row, idx) => {
        const won = row?.won === true || row?.won === 1 || String(row?.won || '').toLowerCase() === 'true';
        const rowClass = won ? 'video-analysis-lineout-row--won' : 'video-analysis-lineout-row--lost';
        const flyby = row?.flyby === true || row?.flyby === 1 || String(row?.flyby || '').toLowerCase() === 'true';
        const drive = row?.drive === true || row?.drive === 1 || String(row?.drive || '').toLowerCase() === 'true';
        const crusaders = row?.crusaders === true || row?.crusaders === 1 || String(row?.crusaders || '').toLowerCase() === 'true';
        const playValue = !won ? '' : flyby ? 'Flyby' : drive || crusaders ? 'Cold' : 'Hot';
        const playClass = playValue ? `video-analysis-lineout-play--${playValue.toLowerCase()}` : '';
        const numbersValue = lineoutDetailValue(row?.numbers);
        const setupValue = lineoutDetailValue(row?.setup);
        const callRaw = lineoutDetailValue(row?.call);
        const isBangCall = callRaw === '*';
        const callValue = isBangCall ? 'Bang' : callRaw;
        const notesRaw = String(row?.notes ?? '').trim();
        const notesHtml = notesRaw
            ? escapeHtml(notesRaw)
            : `<span class="video-analysis-lineout-notes-placeholder ${won ? 'video-analysis-lineout-notes-placeholder--won' : 'video-analysis-lineout-notes-placeholder--lost'}">${won ? 'WON' : 'LOST'}</span>`;
        return `
            <tr class="${rowClass}">
                <td>${idx + 1}</td>
                <td class="video-analysis-lineout-numbers"><span class="video-analysis-lineout-numbers-pill ${numbersClass(numbersValue)}">${escapeHtml(numbersLabel(numbersValue))}</span></td>
                <td class="video-analysis-lineout-setup">${escapeHtml(setupValue)}</td>
                <td class="video-analysis-lineout-call ${isBangCall ? 'video-analysis-lineout-call--bang' : ''}">${escapeHtml(callValue)}</td>
                <td class="video-analysis-lineout-play ${playClass}">${playValue}</td>
                <td class="video-analysis-lineout-thrower">${playerShortNameLinkHtml(row?.thrower)}</td>
                <td class="video-analysis-lineout-jumper">${playerShortNameLinkHtml(row?.jumper)}</td>
                <td class="video-analysis-lineout-notes ${notesRaw ? '' : 'video-analysis-lineout-notes--placeholder'}">${notesHtml}</td>
            </tr>
        `;
    }).join('');
}

function renderVideoAnalysisSection(row) {
    const gameId = String(row?.game_id || '').trim();
    if (!gameId) return '';

    const pair = setPieceByGameId.get(gameId);
    if (!pair) return '';

    const isEgHome = String(row?.home_away || '').trim().toUpperCase() !== 'A';
    const homeStats = isEgHome ? pair.egrfc : pair.opposition;
    const awayStats = isEgHome ? pair.opposition : pair.egrfc;
    if (!homeStats && !awayStats) return '';

    const homeTeam = isEgHome ? eastGrinsteadTeamName(row) : String(row?.opposition || 'Home').trim();
    const awayTeam = isEgHome ? String(row?.opposition || 'Away').trim() : eastGrinsteadTeamName(row);
    const homeLogo = getClubLogoSrc(homeTeam);
    const awayLogo = getClubLogoSrc(awayTeam);
    const homeScore = Number.isFinite(isEgHome ? Number(row?.score_for) : Number(row?.score_against))
        ? String(isEgHome ? Number(row?.score_for) : Number(row?.score_against))
        : '-';
    const awayScore = Number.isFinite(isEgHome ? Number(row?.score_against) : Number(row?.score_for))
        ? String(isEgHome ? Number(row?.score_against) : Number(row?.score_for))
        : '-';
    const squadClass = String(row?.squad || '').trim() === '2nd' ? 'video-analysis--2nd' : 'video-analysis--1st';
    const sideClass = isEgHome ? 'video-analysis--eg-home' : 'video-analysis--eg-away';
    const resultClass = String(row?.result || '').toUpperCase() === 'W' ? 'video-analysis--win'
        : String(row?.result || '').toUpperCase() === 'L' ? 'video-analysis--loss'
        : String(row?.result || '').toUpperCase() === 'D' ? 'video-analysis--draw' : '';
    const homeRoleClass = isEgHome ? 'video-analysis-team-head--eg' : 'video-analysis-team-head--opp';
    const awayRoleClass = isEgHome ? 'video-analysis-team-head--opp' : 'video-analysis-team-head--eg';

    const rows = buildVideoAnalysisRows(homeStats || {}, awayStats || {});
    const lineoutDetailRows = buildLineoutDetailRows(gameId);
    const hasLineoutDetails = !!lineoutDetailRows;
    if (!rows.scrumRows && !rows.lineoutRows && !rows.redZoneRows && !hasLineoutDetails) return '';

    const scrumSection = rows.scrumRows
        ? `
            <tbody>
                <tr class="video-analysis-section-row"><th colspan="3">Scrum</th></tr>
                ${rows.scrumRows}
            </tbody>
        `
        : '';

    const lineoutSection = rows.lineoutRows
        ? `
            <tbody>
                <tr class="video-analysis-section-row"><th colspan="3">Lineout</th></tr>
                ${rows.lineoutRows}
            </tbody>
        `
        : '';

    const redZoneSection = rows.redZoneRows
        ? `
            <tbody>
                <tr class="video-analysis-section-row"><th colspan="3">Red Zone</th></tr>
                ${rows.redZoneRows}
            </tbody>
        `
        : '';

    return `
        <section class="video-analysis ${squadClass} ${sideClass} ${resultClass}" aria-label="Video analysis">
            <div class="match-team-sheet-header-wrap video-analysis-panel-header">
                <div class="match-team-sheet-header">Video Analysis</div>
            </div>
            <div class="video-analysis-notes" aria-label="Video analysis notes">
                <ul>
                    <li>Only filmed games include video analysis stats.</li>
                    <li>Lost lineouts and scrums are defined by who has possession when the set piece ends (for example after a steal, knock-on, or infringement by the team in possession).</li>
                </ul>
            </div>
            <div class="video-analysis-tables">
                <div class="table-responsive video-analysis-table-wrap">
                    <table class="table video-analysis-table align-middle">
                        <thead>
                            <tr class="video-analysis-matchup-row">
                                <th scope="col" class="video-analysis-team-head ${homeRoleClass}">
                                    <span class="video-analysis-team-head-inner">
                                        ${homeLogo ? `<img class="video-analysis-team-logo" src="${escapeAttribute(homeLogo)}" alt="${escapeAttribute(homeTeam)} logo" loading="lazy">` : ''}
                                        <span class="video-analysis-team-name">${escapeHtml(homeTeam)}</span>
                                    </span>
                                </th>
                                <th scope="col" class="video-analysis-score-head">
                                    <span class="video-analysis-score">${escapeHtml(homeScore)}<span class="video-analysis-score-separator">-</span>${escapeHtml(awayScore)}</span>
                                </th>
                                <th scope="col" class="video-analysis-team-head ${awayRoleClass}">
                                    <span class="video-analysis-team-head-inner video-analysis-team-head-inner--away">
                                        ${awayLogo ? `<img class="video-analysis-team-logo" src="${escapeAttribute(awayLogo)}" alt="${escapeAttribute(awayTeam)} logo" loading="lazy">` : ''}
                                        <span class="video-analysis-team-name">${escapeHtml(awayTeam)}</span>
                                    </span>
                                </th>
                            </tr>
                        </thead>
                        ${scrumSection}
                        ${lineoutSection}
                        ${redZoneSection}
                    </table>
                </div>
                ${hasLineoutDetails ? `
                <div class="video-analysis-lineout-detail-section">
                    <div class="table-responsive video-analysis-lineout-detail-wrap">
                        <table class="table video-analysis-lineout-detail-table align-middle">
                            <thead>
                            <tr class="video-analysis-lineout-detail-title-row">
                                <th scope="col" colspan="8">Lineout Detail</th>
                            </tr>
                            <tr>
                                <th scope="col"></th>
                                <th scope="col">Numbers</th>
                                <th scope="col">Setup</th>
                                <th scope="col">Call</th>
                                <th scope="col">Play</th>
                                <th scope="col">Thrower</th>
                                <th scope="col">Jumper</th>
                                <th scope="col">Notes</th>
                            </tr>
                        </thead>
                        <tbody>
                            ${lineoutDetailRows}
                        </tbody>
                    </table>
                    </div>
                </div>` : ''}
            </div>
        </section>
    `;
}

// Strip trailing roman numeral / ordinal suffixes to get the base club name.
// e.g. "Hove III" → "Hove", "Eastbourne II" → "Eastbourne", "Crawley" → "Crawley"
function baseClubName(name) {
    return String(name || '').trim()
        .replace(/\s+(I{1,3}|IV|VI{0,3}|IX|XI{0,3}|[23456789](?:st|nd|rd|th)?|2nds?|3rds?|4ths?)$/i, '')
        .trim();
}

function normaliseLogoKey(name) {
    return String(name || '')
        .toLowerCase()
        .normalize('NFKD')
        .replace(/[\u0300-\u036f]/g, '')
        .replace(/&/g, ' and ')
        .replace(/\b(?:rugby football club|football club|rugby club|rfc|fc|club)\b/g, ' ')
        .replace(/\b(?:1st|2nd|3rd|4th|5th|ii|iii|iv|v|vi|vii|viii|ix|x)\b/g, ' ')
        .replace(/\b(?:xv|xvii?)\b/g, ' ')
        .replace(/\band\b/g, ' ')
        .replace(/[^a-z0-9]+/g, '');
}

function getClubLogoSrc(name) {
    const clubName = String(name || '').trim();
    if (!clubName) return '';

    // Try normalized variations of the club name (with and without roman numerals removed)
    const keys = [
        normaliseLogoKey(clubName),
        normaliseLogoKey(baseClubName(clubName)),
    ].filter(Boolean);

    // Find the first key that exists in the manifest
    for (const key of keys) {
        if (key in clubLogosManifest) {
            return `img/logos/${clubLogosManifest[key]}`;
        }
    }

    return '';
}

function teamLogoSlotHtml(src, name, side) {
    const safeSide = side === 'away' ? 'away' : 'home';
    if (!src) {
        return `<span class="match-info-team-logo-wrap match-info-team-logo-wrap--${safeSide} match-info-team-logo-wrap--empty" aria-hidden="true"></span>`;
    }

    return `
        <span class="match-info-team-logo-wrap match-info-team-logo-wrap--${safeSide}">
            <img class="match-info-team-logo" src="${escapeHtml(src)}" alt="${escapeHtml(name)} club logo" loading="lazy">
        </span>
    `;
}

function scoreLogoSlotHtml(src, name, side) {
    const safeSide = side === 'away' ? 'away' : 'home';
    if (!src) {
        return `<span class="match-info-score-logo-wrap match-info-score-logo-wrap--${safeSide} match-info-score-logo-wrap--empty" aria-hidden="true"></span>`;
    }

    return `
        <span class="match-info-score-logo-wrap match-info-score-logo-wrap--${safeSide}">
            <img class="match-info-team-logo" src="${escapeHtml(src)}" alt="${escapeHtml(name)} club logo" loading="lazy">
        </span>
    `;
}

function oppositionProfileLinkHref(oppositionName) {
    const club = baseClubName(oppositionName);
    return `opposition-profile.html?opposition=${encodeURIComponent(club || "Unknown")}#opposition-profile`;
}

function oppositionTeamLinkHtml(teamName) {
    const text = String(teamName || '').trim();
    if (!text) return '-';
    if (baseClubName(text) === 'EGRFC') return escapeHtml(text);
    const href = oppositionProfileLinkHref(text);
    return `<a href="${escapeAttribute(href)}" class="table-link">${escapeHtml(text)}</a>`;
}

function syncMatchInfoSquadSegmentFromSelect() {
    const select = document.getElementById('matchFilterSquad');
    const segment = document.getElementById('matchFilterSquadSegment');
    if (!select || !segment) return;
    const value = select.value;
    if (window.sharedUi?.syncSegmentButtons) {
        window.sharedUi.syncSegmentButtons(segment, value);
        return;
    }
    segment.querySelectorAll('.squad-filter-segment-btn').forEach(btn => {
        btn.classList.toggle('is-active', btn.dataset.value === value);
    });
}

function getFilterValues() {
    const squad = String(document.getElementById('matchFilterSquad')?.value || 'All');
    const seasonSelect = document.getElementById('matchFilterSeason');
    // Get all selected seasons from multi-select
    const selectedSeasons = seasonSelect ? Array.from(seasonSelect.selectedOptions).map(opt => opt.value) : [];
    const opposition = String(document.getElementById('matchFilterOpposition')?.value || 'All');
    return { squad, selectedSeasons, opposition };
}

function renderMatchInfoActiveFilters() {
    const target = document.getElementById('matchInfoActiveFilters');
    if (!target) return;

    const { squad, selectedSeasons, opposition } = getFilterValues();
    const squadLabel = squad === 'All' ? 'All' : formatSquadLabel(squad);
    const seasonLabel = selectedSeasons.length === 0 ? 'All' : selectedSeasons.length === 1 ? selectedSeasons[0] : `${selectedSeasons.length} seasons`;
    const oppositionLabel = opposition === 'All' ? 'All' : opposition;

    if (window.sharedUi?.renderOffcanvasFilterChips) {
        window.sharedUi.renderOffcanvasFilterChips({
            host: target,
            offcanvasId: MATCH_INFO_FILTERS_OFFCANVAS_ID,
            chips: [
                { label: 'Squad', value: squadLabel },
                { label: 'Season', value: seasonLabel },
                { label: 'Opposition', value: oppositionLabel },
            ],
        });
        return;
    }

    const chips = [
        `<button type="button" class="squad-stats-filter-chip squad-stats-filter-chip-btn" data-bs-toggle="offcanvas" data-bs-target="#${MATCH_INFO_FILTERS_OFFCANVAS_ID}" aria-controls="${MATCH_INFO_FILTERS_OFFCANVAS_ID}"><strong>Squad</strong> ${escapeHtml(squadLabel)}</button>`,
        `<button type="button" class="squad-stats-filter-chip squad-stats-filter-chip-btn" data-bs-toggle="offcanvas" data-bs-target="#${MATCH_INFO_FILTERS_OFFCANVAS_ID}" aria-controls="${MATCH_INFO_FILTERS_OFFCANVAS_ID}"><strong>Season</strong> ${escapeHtml(seasonLabel)}</button>`,
        `<button type="button" class="squad-stats-filter-chip squad-stats-filter-chip-btn" data-bs-toggle="offcanvas" data-bs-target="#${MATCH_INFO_FILTERS_OFFCANVAS_ID}" aria-controls="${MATCH_INFO_FILTERS_OFFCANVAS_ID}"><strong>Opposition</strong> ${escapeHtml(oppositionLabel)}</button>`
    ];
    target.innerHTML = chips.join('');
}

function applyFilters() {
    const { squad, selectedSeasons, opposition } = getFilterValues();
    const seasonSet = new Set(selectedSeasons);
    filteredMatches = allMatches.filter(row => {
        if (squad !== 'All' && String(row?.squad || '') !== squad) return false;
        if (seasonSet.size > 0 && !seasonSet.has(String(row?.season || ''))) return false;
        if (opposition !== 'All' && baseClubName(String(row?.opposition || '')) !== opposition) return false;
        return true;
    });

    filteredMatches.sort((a, b) => String(b?.date || '').localeCompare(String(a?.date || '')));
    pagination.page = 1;
}

function updateSelectPicker(selectEl) {
    if (!selectEl || !isSelectPickerEnabled()) return;
    rebuildBootstrapSelect(selectEl);
}

function populateBaseFilters() {
    const seasonSelect = document.getElementById('matchFilterSeason');
    const oppositionSelect = document.getElementById('matchFilterOpposition');

    if (!seasonSelect || !oppositionSelect) return;

    const seasons = [...new Set(allMatches.map(row => String(row?.season || '').trim()).filter(Boolean))]
        .sort((a, b) => b.localeCompare(a));
    const oppositions = [...new Set(allMatches.map(row => baseClubName(row?.opposition)).filter(Boolean))]
        .sort((a, b) => a.localeCompare(b));

    seasonSelect.innerHTML = '<option value="">All</option>'
        + seasons.map(value => `<option value="${escapeHtml(value)}">${escapeHtml(value)}</option>`).join('');
    oppositionSelect.innerHTML = '<option value="All" selected>All</option>'
        + oppositions.map(value => `<option value="${escapeHtml(value)}">${escapeHtml(value)}</option>`).join('');

    // Initialize selectpicker for multi-select
    if (window.jQuery && window.jQuery.fn && window.jQuery.fn.selectpicker) {
        window.jQuery(seasonSelect).selectpicker('refresh');
    }
    updateSelectPicker(oppositionSelect);
}

function updateMatchSelectOptions(preferredGameId) {
    const matchSelect = document.getElementById('matchSelect');
    if (!matchSelect) return;

    const previousValue = String(preferredGameId || matchSelect.value || '').trim();

    matchSelect.innerHTML = '<option value="">Select match...</option>' + filteredMatches
        .map(row => {
            const gameId = String(row?.game_id || '').trim();
            const label = fixtureLabel(row);
            return `<option value="${escapeHtml(gameId)}">${escapeHtml(label)}</option>`;
        })
        .join('');

    const hasPrevious = filteredMatches.some(row => String(row?.game_id || '').trim() === previousValue);
    matchSelect.value = hasPrevious ? previousValue : '';

    // Rebuild selectpicker to reflect new options and selection
    updateSelectPicker(matchSelect);
}

function pagedRows() {
    const pageSize = pagination.pageSize;
    const pageCount = Math.max(1, Math.ceil(filteredMatches.length / pageSize));
    const page = Math.min(pageCount, Math.max(1, pagination.page));
    pagination.page = page;
    const start = (page - 1) * pageSize;
    return {
        page,
        pageCount,
        rows: filteredMatches.slice(start, start + pageSize),
    };
}

function renderTable() {
    const tbody = document.getElementById('matchDataTableBody');
    if (!tbody) return;

    const paged = pagedRows();
    const rowsHtml = paged.rows.map(row => {
        const gameId = String(row?.game_id || '').trim();
        const captain = String(row?.captain || '').trim();
        const captainLink = captain ? profileLinkHref(captain) : '';
        const captainHtml = captain
            ? `<a class="table-link" href="${escapeAttribute(captainLink)}">${escapeHtml(captain)}</a>`
            : '-';
        const squadKey = String(row?.squad || '').trim();
        const rowClass = 'full-profile-appearance-row';
        const squadPillClass = squadKey === '1st' ? 'squad-pill squad-pill--1st'
            : squadKey === '2nd' ? 'squad-pill squad-pill--2nd'
            : 'squad-pill squad-pill--unknown';
        const squadLabel = formatSquadLabel(row?.squad);
        const homeAway = String(row?.home_away || '').trim().toUpperCase();
        const venueText = homeAway === 'A' ? 'A' : 'H';
        const oppositionText = String(row?.opposition || '-');
        const oppositionCell = oppositionText === '-'
            ? '-'
            : `<a href="${escapeAttribute(oppositionProfileLinkHref(oppositionText))}" class="opposition-link">${escapeHtml(oppositionText)}</a>`;

        return `
            <tr class="${rowClass}">
                <td>${escapeHtml(formatDisplayDate(row?.date))}</td>
                <td><span class="${squadPillClass}">${escapeHtml(squadLabel)}</span></td>
                <td>${oppositionCell}</td>
                <td class="match-table-venue">${escapeHtml(venueText)}</td>
                <td>${escapeHtml(String(row?.game_type || '-'))}</td>
                <td>${resultBadgeHtml(normaliseResult(row))}</td>
                <td>${captainHtml}</td>
                <td class="match-table-open-cell"><button type="button" class="btn btn-outline-primary btn-sm rounded-circle p-0 d-inline-flex align-items-center justify-content-center match-open-btn" data-game-id="${escapeAttribute(gameId)}" aria-label="View match detail"><i class="bi bi-search" aria-hidden="true"></i></button></td>
            </tr>
        `;
    }).join('');

    tbody.innerHTML = rowsHtml || '<tr><td colspan="8" class="text-muted">No matches found for these filters.</td></tr>';

    const summary = document.getElementById('matchDataPaginationSummary');
    if (summary) {
        if (!filteredMatches.length) {
            summary.textContent = '0 matches';
        } else {
            const start = (paged.page - 1) * pagination.pageSize + 1;
            const end = Math.min(filteredMatches.length, paged.page * pagination.pageSize);
            summary.textContent = `${start}-${end} of ${filteredMatches.length} matches`;
        }
    }

    const prev = document.getElementById('matchDataPrev');
    const next = document.getElementById('matchDataNext');
    if (prev) prev.disabled = paged.page <= 1;
    if (next) next.disabled = paged.page >= paged.pageCount;
    bindMatchOpenButtons();
}

function updateUrlGame(gameId) {
    const url = new URL(window.location.href);
    if (gameId) url.searchParams.set('game', gameId);
    else url.searchParams.delete('game');
    window.history.replaceState({}, '', url.toString());
}

function toggleMatchInfoDetailRail(hasSelection, options = {}) {
    const {
        hasVideoAnalysis = true,
    } = options;
    const detailLinks = document.querySelectorAll('.match-info-rail-detail');
    detailLinks.forEach((link) => link.classList.toggle('d-none', !hasSelection));

    const videoLink = document.querySelector('.match-info-rail-detail[href="#match-video-analysis"]');
    if (videoLink) {
        videoLink.classList.toggle('d-none', !hasSelection || !hasVideoAnalysis);
    }

    // Trigger shared rail recalculation after visibility change.
    window.dispatchEvent(new Event('resize'));
}

function renderMatchInfo(gameId) {
    const body = document.getElementById('matchDataInfoBody');
    const headerAction = document.getElementById('matchDataInfoHeaderAction');
    if (!body) return;

    const selected = allMatches.find(row => String(row?.game_id || '').trim() === String(gameId || '').trim());
    if (!selected) {
        toggleMatchInfoDetailRail(false);
        body.innerHTML = '<p class="text-muted" style="margin: 0;">Select a match to load full match information.</p>';
        if (headerAction) headerAction.innerHTML = '';
        updateUrlGame('');
        return;
    }

    if (headerAction) headerAction.innerHTML = pitcheroLinkButtonHtml(selected);

    updateUrlGame(String(selected.game_id || ''));

    const hero = buildMatchHeroData(selected);
    const teamSheetHtml = teamSheetSectionHtml(selected.game_id);
    const videoAnalysisHtml = renderVideoAnalysisSection(selected);
    toggleMatchInfoDetailRail(true, {
        hasVideoAnalysis: !!videoAnalysisHtml,
    });

    body.innerHTML = `
        <section id="match-hero" class="match-info-hero match-info-subsection ${hero.resultClass}">
            <div class="match-info-hero-grid">
                <div class="match-info-team match-info-team--home">
                    <div class="match-info-team-shell match-info-team-shell--home">
                        ${teamLogoSlotHtml(hero.homeLogoSrc, hero.homeTeam, 'home')}
                        <div class="match-info-team-text">
                            <div class="match-info-team-label">Home</div>
                            <div class="match-info-team-name">${oppositionTeamLinkHtml(hero.homeTeam)}</div>
                        </div>
                    </div>
                </div>
                <div class="match-info-score-wrap" aria-label="Final score ${escapeHtml(hero.homeScore)} to ${escapeHtml(hero.awayScore)}">
                    <div class="match-info-score-line">
                        ${scoreLogoSlotHtml(hero.homeLogoSrc, hero.homeTeam, 'home')}
                        <div class="match-info-score">${escapeHtml(hero.homeScore)}<span class="match-info-score-separator">-</span>${escapeHtml(hero.awayScore)}</div>
                        ${scoreLogoSlotHtml(hero.awayLogoSrc, hero.awayTeam, 'away')}
                    </div>
                </div>
                <div class="match-info-team match-info-team--away">
                    <div class="match-info-team-shell match-info-team-shell--away">
                        ${teamLogoSlotHtml(hero.awayLogoSrc, hero.awayTeam, 'away')}
                        <div class="match-info-team-text">
                            <div class="match-info-team-label">Away</div>
                            <div class="match-info-team-name">${oppositionTeamLinkHtml(hero.awayTeam)}</div>
                        </div>
                    </div>
                </div>
            </div>
            <div class="match-info-meta">
                <div class="match-info-meta-row match-info-meta-row--paired">
                    <div class="match-info-meta-item">
                        <span class="match-info-meta-label">Date</span>
                        <span class="match-info-meta-value">${escapeHtml(hero.date)}</span>
                    </div>
                    <div class="match-info-meta-divider" aria-hidden="true"></div>
                    <div class="match-info-meta-item">
                        <span class="match-info-meta-label">Competition</span>
                        <span class="match-info-meta-value">${escapeHtml(hero.competition)}</span>
                    </div>
                </div>
                ${renderLeadershipMetaRow(selected)}
                ${renderScorerMetaRow(selected)}
            </div>
        </section>
        ${teamSheetHtml ? `<div id="match-team-sheet" class="match-info-subsection">${teamSheetHtml}</div>` : ''}
        ${videoAnalysisHtml ? `<div id="match-video-analysis" class="match-info-subsection">${videoAnalysisHtml}</div>` : ''}
    `;

    // Collapse the Filtered Matches panel when a game is selected
    collapseFilteredMatchesPanel();
}

function refreshFromFilters(preferredGameId) {
    applyFilters();
    renderMatchInfoActiveFilters();
    updateMatchSelectOptions(preferredGameId);
    renderTable();

    const matchSelect = document.getElementById('matchSelect');
    const selectedGameId = String(matchSelect?.value || '').trim();
    renderMatchInfo(selectedGameId);
}

function bindMatchOpenButtons() {
    const wrap = document.getElementById('matchDataTableWrap');
    if (!wrap || wrap.__matchOpenBound) return;
    wrap.addEventListener('click', event => {
        const btn = event.target.closest('.match-open-btn');
        if (!btn) return;
        const gameId = btn.dataset.gameId || '';
        const matchSelect = document.getElementById('matchSelect');
        if (matchSelect) {
            matchSelect.value = gameId;
            matchSelect.dispatchEvent(new Event('change', { bubbles: true }));
        } else {
            renderMatchInfo(gameId);
        }
        const detail = document.getElementById('match-detail');
        if (detail) detail.scrollIntoView({ behavior: 'smooth', block: 'start' });
    });
    wrap.__matchOpenBound = true;
}

function openMatchFromQuickLink(gameId) {
    const safeId = String(gameId || '').trim();
    if (!safeId) return;
    const matchSelect = document.getElementById('matchSelect');
    if (matchSelect) {
        matchSelect.value = safeId;
        matchSelect.dispatchEvent(new Event('change', { bubbles: true }));
    } else {
        renderMatchInfo(safeId);
    }
    const detail = document.getElementById('match-detail');
    if (detail) detail.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function bindMatchInfoHeroQuickLinks() {
    const hero = document.querySelector('.match-info-hero-matrix');
    if (!hero || hero.__quickLinksBound) return;

    hero.addEventListener('click', event => {
        const trigger = event.target.closest('[data-match-hero-jump]');
        if (!trigger) return;
        const gameId = String(trigger.getAttribute('data-match-hero-jump') || '').trim();
        openMatchFromQuickLink(gameId);
    });

    hero.__quickLinksBound = true;
}

function collapseFilteredMatchesPanel() {
    const toggle = document.querySelector('.chart-panel-toggle[data-target="match-list-panel"]');
    const panel = document.getElementById('match-list-panel');
    if (!toggle || !panel) return;
    const isExpanded = toggle.getAttribute('aria-expanded') !== 'false';
    if (isExpanded) toggle.click();
}

function initialiseMatchInfoAnalysisRail() {
    if (matchInfoAnalysisRailInitialised) return;
    matchInfoAnalysisRailInitialised = initialiseAnalysisRail({
        railId: 'matchInfoAnalysisRail',
        sectionSelector: '.analysis-section[id], .match-info-subsection[id]',
        initialHashDelay: 60,
    });
}

function bindTeamSheetModeToggle() {
    const infoBody = document.getElementById('matchDataInfoBody');
    if (!infoBody || infoBody.__teamSheetToggleBound) return;

    infoBody.addEventListener('click', event => {
        const toggle = event.target.closest('[data-team-sheet-mode-toggle]');
        if (!toggle) return;
        teamSheetDisplayMode = nextTeamSheetMode(teamSheetDisplayMode);
        const matchSelect = document.getElementById('matchSelect');
        const selectedGameId = String(matchSelect?.value || '').trim();
        renderMatchInfo(selectedGameId);
    });

    infoBody.__teamSheetToggleBound = true;
}

function bindControls(initialGameId) {
    const squad = document.getElementById('matchFilterSquad');
    const season = document.getElementById('matchFilterSeason');
    const opposition = document.getElementById('matchFilterOpposition');
    const matchSelect = document.getElementById('matchSelect');
    const prev = document.getElementById('matchDataPrev');
    const next = document.getElementById('matchDataNext');

    const squadSegment = document.getElementById('matchFilterSquadSegment');
    if (window.sharedUi?.bindSegmentToSelect && squadSegment && squad) {
        window.sharedUi.bindSegmentToSelect({
            segment: squadSegment,
            select: squad,
        });
    }

    // Hidden select change listeners for squad and season
    if (squad) {
        squad.addEventListener('change', () => {
            syncMatchInfoSquadSegmentFromSelect();
            if (!isInitialisingControls) refreshFromFilters('');
        });
    }
    if (season) {
        season.addEventListener('change', () => {
            if (!isInitialisingControls) refreshFromFilters('');
        });
    }

    // Opposition - selectpicker dropdown
    if (opposition) {
        if (isSelectPickerEnabled()) {
            window.jQuery(opposition)
                .off('changed.bs.select.matchFilters')
                .on('changed.bs.select.matchFilters', () => {
                    if (isInitialisingControls) return;
                    refreshFromFilters('');
                });
        } else {
            opposition.addEventListener('change', () => {
                if (isInitialisingControls) return;
                refreshFromFilters('');
            });
        }
    }

    // Handle match select changes - single unified listener
    if (matchSelect) {
        // Remove all existing listeners to prevent stacking
        matchSelect.removeEventListener('change', null);
        if (window.jQuery && window.jQuery.fn && window.jQuery.fn.selectpicker) {
            window.jQuery(matchSelect).off('changed.bs.select.matchSelect');
        }

        // Add single change listener (works for both selectpicker and native select)
        matchSelect.addEventListener('change', () => {
            if (isInitialisingControls) return;
            const selectedGameId = String(matchSelect.value || '').trim();
            renderMatchInfo(selectedGameId);
        });

        // Also bind Bootstrap Select event if available
        if (isSelectPickerEnabled()) {
            window.jQuery(matchSelect)
                .on('changed.bs.select.matchSelect', () => {
                    if (isInitialisingControls) return;
                    const selectedGameId = String(matchSelect.value || '').trim();
                    renderMatchInfo(selectedGameId);
                });
        }
    }

    if (prev) {
        prev.addEventListener('click', () => {
            pagination.page = Math.max(1, pagination.page - 1);
            renderTable();
        });
    }

    if (next) {
        next.addEventListener('click', () => {
            pagination.page += 1;
            renderTable();
        });
    }

    isInitialisingControls = true;
    refreshFromFilters(initialGameId);
    isInitialisingControls = false;
}

async function loadPage() {
    const errorEl = document.getElementById('matchDataError');
    try {
        const [gamesResponse, appearancesResponse, profilesResponse] = await Promise.all([
            fetch('data/backend/games.json'),
            fetch('data/backend/player_appearances.json'),
            fetch('data/backend/player_profiles_canonical.json'),
        ]);
        if (!gamesResponse.ok) throw new Error(`Failed to load games (${gamesResponse.status})`);

        // Optional assets should never block the page from loading.
        loadLogosManifest().catch(error => {
            console.warn('Could not load logos manifest', error);
        });

        let setPiece = [];
        let lineouts = [];
        try {
            const setPieceResponse = await fetch('data/backend/set_piece.json');
            if (setPieceResponse.ok) {
                setPiece = await setPieceResponse.json();
            }
        } catch (error) {
            console.warn('Could not load set-piece data; Video Analysis section will be hidden.', error);
        }

        try {
            const lineoutResponse = await fetch('data/backend/lineouts.json');
            if (lineoutResponse.ok) {
                lineouts = await lineoutResponse.json();
            }
        } catch (error) {
            console.warn('Could not load lineout detail data; lineout table will be hidden.', error);
        }

        const games = await gamesResponse.json();
        const appearances = appearancesResponse.ok ? await appearancesResponse.json() : [];
        const profiles = profilesResponse.ok ? await profilesResponse.json() : [];

        allMatches = Array.isArray(games) ? limitUpcomingMatchesPerSquad(games.filter(row => row && row.game_id)) : [];
        allMatches.sort((a, b) => String(b?.date || '').localeCompare(String(a?.date || '')));

        renderMatchInfoHeroQuickLinks();
        bindMatchInfoHeroQuickLinks();

        appearancesByGameId = new Map();
        (Array.isArray(appearances) ? appearances : []).forEach(row => {
            const gameId = String(row?.game_id || '').trim();
            if (!gameId) return;
            if (!appearancesByGameId.has(gameId)) appearancesByGameId.set(gameId, []);
            appearancesByGameId.get(gameId).push(row);
        });

        profilesByName = new Map();
        (Array.isArray(profiles) ? profiles : []).forEach(profile => {
            const key = canonicalizeName(profile?.name);
            if (!key) return;
            const existing = profilesByName.get(key);
            profilesByName.set(key, choosePreferredProfile(existing, profile));
        });

        setPieceByGameId = new Map();
        (Array.isArray(setPiece) ? setPiece : []).forEach(row => {
            const gameId = String(row?.game_id || '').trim();
            if (!gameId) return;
            const team = String(row?.team || '').trim();
            const lineoutsWon = numberIfFinite(row?.lineouts_won);
            const lineoutsTotal = numberIfFinite(row?.lineouts_total);
            const scrumsWon = numberIfFinite(row?.scrums_won);
            const scrumsTotal = numberIfFinite(row?.scrums_total);

            const normalized = {
                lineouts_won: lineoutsWon,
                lineouts_total: lineoutsTotal,
                lineouts_lost: lineoutsWon !== null && lineoutsTotal !== null ? Math.max(0, lineoutsTotal - lineoutsWon) : null,
                lineouts_success_rate: normalizeSuccessRate(lineoutsWon, lineoutsTotal, row?.lineouts_success_rate),
                scrums_won: scrumsWon,
                scrums_total: scrumsTotal,
                scrums_lost: scrumsWon !== null && scrumsTotal !== null ? Math.max(0, scrumsTotal - scrumsWon) : null,
                scrums_success_rate: normalizeSuccessRate(scrumsWon, scrumsTotal, row?.scrums_success_rate),
                entries_22m: optionalNumberIfFinite(row?.entries_22m),
                tries: optionalNumberIfFinite(row?.tries),
                tries_per_entry: optionalNumberIfFinite(row?.tries_per_entry),
                points_per_entry: optionalNumberIfFinite(row?.points_per_entry),
            };

            const existing = setPieceByGameId.get(gameId) || { egrfc: null, opposition: null };
            if (team === 'EGRFC') existing.egrfc = normalized;
            if (team === 'Opposition') existing.opposition = normalized;
            setPieceByGameId.set(gameId, existing);
        });

        lineoutsByGameId = new Map();
        (Array.isArray(lineouts) ? lineouts : []).forEach(row => {
            const gameId = String(row?.game_id || '').trim();
            if (!gameId) return;
            if (!lineoutsByGameId.has(gameId)) lineoutsByGameId.set(gameId, []);
            lineoutsByGameId.get(gameId).push(row);
        });

        populateBaseFilters();

        const url = new URL(window.location.href);
        const initialGameId = String(url.searchParams.get('game') || '').trim();
        bindControls(initialGameId);
        bindTeamSheetModeToggle();
        initialiseMatchInfoAnalysisRail();

        

        if (initialGameId && allMatches.some(row => String(row?.game_id || '').trim() === initialGameId)) {
            collapseFilteredMatchesPanel();
        }

        if (errorEl) {
            errorEl.classList.add('d-none');
            errorEl.textContent = '';
        }
    } catch (error) {
        console.error(error);
        if (errorEl) {
            errorEl.classList.remove('d-none');
            const protocol = String(window.location.protocol || '').toLowerCase();
            const detail = String(error?.message || 'Unknown error');
            if (protocol === 'file:') {
                errorEl.textContent = 'Unable to load match data from file://. Start a local server (for example: python3 -m http.server 8000 in the repo root) and open http://localhost:8000/match-detail.html.';
            } else {
                errorEl.textContent = `Unable to load match data (${detail}). Ensure data/backend/games.json exists, then run python/update.py and refresh.`;
            }
        }
    }
}

document.addEventListener('DOMContentLoaded', loadPage);
