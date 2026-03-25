// ---- Auth State ----
let currentUser = null; // { uid, email, first_name, last_name, role }

function getToken() {
    return localStorage.getItem('auth_token');
}

function setToken(token) {
    localStorage.setItem('auth_token', token);
}

function clearToken() {
    localStorage.removeItem('auth_token');
}

// Wrapper for authenticated API calls
async function authFetch(url, options = {}) {
    const token = getToken();
    if (!token) {
        handleLogout();
        throw new Error('Not authenticated');
    }
    options.headers = options.headers || {};
    options.headers['Authorization'] = `Bearer ${token}`;
    const res = await fetch(url, options);
    if (res.status === 401) {
        handleLogout();
        throw new Error('Session expired. Please log in again.');
    }
    return res;
}

// ---- Login / Logout ----
async function attemptLogin(token) {
    try {
        const res = await fetch('/api/auth/me', {
            headers: { 'Authorization': `Bearer ${token}` }
        });
        if (!res.ok) {
            return null;
        }
        return await res.json();
    } catch (e) {
        return null;
    }
}

async function handleLogin() {
    const tokenInput = document.getElementById('token-input');
    const token = tokenInput.value.trim();
    if (!token) return;

    const user = await attemptLogin(token);
    if (!user) {
        tokenInput.style.borderColor = '#dc2626';
        tokenInput.value = '';
        tokenInput.placeholder = 'Invalid token - try again';
        setTimeout(() => {
            tokenInput.style.borderColor = '';
            tokenInput.placeholder = 'Enter your token';
        }, 2000);
        return;
    }

    setToken(token);
    currentUser = user;
    updateAuthUI();
    loadLeaderboard();
}

function handleLogout() {
    clearToken();
    currentUser = null;
    updateAuthUI();
    // Switch back to leaderboard
    switchTab('leaderboard');
}

function updateAuthUI() {
    const loginSection = document.getElementById('auth-login');
    const infoSection = document.getElementById('auth-info');
    const userInfoSpan = document.getElementById('user-info');

    if (currentUser) {
        loginSection.style.display = 'none';
        infoSection.style.display = 'flex';
        const roleBadge = currentUser.role === 'admin'
            ? '<span class="role-badge role-admin">admin</span>'
            : '<span class="role-badge role-student">student</span>';
        userInfoSpan.innerHTML = `Logged in as: <strong>${escHtml(currentUser.first_name)} ${escHtml(currentUser.last_name)}</strong> ${roleBadge}`;
    } else {
        loginSection.style.display = 'flex';
        infoSection.style.display = 'none';
        document.getElementById('token-input').value = '';
    }

    // Show/hide auth-required tabs
    document.querySelectorAll('.tab.auth-required').forEach(tab => {
        tab.style.display = currentUser ? '' : 'none';
    });

    // Show/hide admin-only tabs and elements
    const isAdmin = currentUser && currentUser.role === 'admin';
    document.querySelectorAll('.tab.admin-only').forEach(tab => {
        tab.style.display = isAdmin ? '' : 'none';
    });
    document.querySelectorAll('.admin-only').forEach(el => {
        if (!el.classList.contains('tab')) {
            el.style.display = isAdmin ? '' : 'none';
        }
    });
    document.querySelectorAll('.admin-only-inline').forEach(el => {
        el.style.display = isAdmin ? 'inline' : 'none';
    });

    // Student-specific: cap episode input
    const epInput = document.getElementById('episodes_1v1');
    const epHint = document.getElementById('episodes-limit-hint');
    if (currentUser && currentUser.role !== 'admin') {
        epInput.max = 3;
        if (parseInt(epInput.value) > 3) epInput.value = 3;
        epHint.style.display = 'inline';
    } else {
        epInput.max = 20;
        epHint.style.display = 'none';
    }
}

// Login button + Enter key
document.getElementById('login-btn').addEventListener('click', handleLogin);
document.getElementById('token-input').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') handleLogin();
});
document.getElementById('logout-btn').addEventListener('click', handleLogout);

// ---- Tab switching ----
function switchTab(tabName) {
    document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
    document.querySelectorAll('.tab-content').forEach(c => c.classList.remove('active'));
    const tab = document.querySelector(`.tab[data-tab="${tabName}"]`);
    if (tab) tab.classList.add('active');
    document.getElementById(tabName).classList.add('active');
    // location.hash = tabName;
    history.replaceState(null, '', '#' + tabName);

    if (tabName === 'leaderboard') loadLeaderboard();
    if (tabName === 'highlights') loadHighlights();
    if (tabName === 'matches') loadMatches();
    if (tabName === 'race') loadSubmissionsForRace();
    if (tabName === 'admin') loadAdminLeaderboard();
}

document.querySelectorAll('.tab').forEach(tab => {
    tab.addEventListener('click', () => {
        switchTab(tab.dataset.tab);
    });
});

// ---- Status message helper ----
function showStatus(elementId, msg, type) {
    const el = document.getElementById(elementId);
    el.className = 'status-msg ' + type;
    el.textContent = msg;
    el.style.display = 'block';
}

function hideStatus(elementId) {
    document.getElementById(elementId).style.display = 'none';
}

// ---- Status pill helper ----
function statusPill(status) {
    const s = (status || '').toLowerCase();
    const cls = 'status-pill status-' + (s.startsWith('failed') ? 'failed' : s);
    const label = s.startsWith('failed') ? 'Failed' : (status || 'unknown');
    return `<span class="${cls}">${escHtml(label)}</span>`;
}

// ---- Ranked/Friendly badge helper ----
function rankedBadge(ranked) {
    if (ranked === 1 || ranked === true) {
        return '<span class="badge badge-ranked">Ranked</span>';
    }
    return '<span class="badge badge-friendly">Friendly</span>';
}

// ---- Leaderboard (with sortable columns) ----
let leaderboardData = [];
let leaderboardSortKey = 'win_rate';
let leaderboardSortAsc = false;
const REF_AGENTS = {
    '_Baseline_Agent_': { label: 'Ref: Easy', tier: 'easy' },
    '_Easy_Agent_':     { label: 'Ref: Easy',     tier: 'easy' },
    '_Medium_Agent_':   { label: 'Ref: Medium',   tier: 'medium' },
    '_Hard_Agent_':     { label: 'Ref: Hard',      tier: 'hard' },
};
// const REF_AGENTS = {
//     '_Baseline_Agent_': { label: 'Ref: Easy', tier: 'easy' },
//     '_Easy_Agent_':     { label: 'Ref: Easy',     tier: 'easy' },
//     '_Medium_Agent_':   { label: 'Ref: Medium',   tier: 'medium' },
//     '_Hard_Agent_':     { label: 'Ref: Hard',      tier: 'hard' },
// };

// Build badge HTML for an agent name (ref badge + "You" badge)
function nameBadge(name, myAgent) {
    let badge = '';
    const ref = REF_AGENTS[name];
    if (ref) badge += ` <span class="ref-badge ref-badge-${ref.tier}">${ref.label}</span>`;
    if (myAgent && name === myAgent) badge += ' <span class="ref-badge ref-badge-you">You</span>';
    return badge;
}

async function loadLeaderboard() {
    try {
        const res = await fetch('/api/leaderboard');
        leaderboardData = await res.json();

        // Fetch user's agent name if logged in (fresh each time)
        let myAgent = null;
        if (currentUser) {
            try {
                const agentRes = await authFetch('/api/agents');
                const agentData = await agentRes.json();
                myAgent = agentData.my_agent || null;
            } catch (_) { /* ignore */ }
        }
        renderLeaderboard(myAgent);
        computeAndRenderScore(myAgent);
    } catch (e) {
        console.error('Failed to load leaderboard:', e);
    }
    // Load site stats (non-blocking)
    loadSiteStats();
}

async function loadSiteStats() {
    try {
        const res = await fetch('/api/stats');
        const s = await res.json();
        const el = document.getElementById('site-stats');
        let html = `<span><strong>${s.total_agents}</strong> Submitted Agents</span>`;
        html += `<span><strong>${s.total_matches}</strong> Total Matches</span>`;
        html += `<span><strong>${s.queued_matches}</strong> Queued</span>`;
        if (s.avg_runtime !== null) {
            html += `<span>Avg Runtime: <strong>${s.avg_runtime}s</strong> <small>(last ${s.runtime_sample_size})</small></span>`;
        }
        if (s.avg_wait !== null) {
            const mins = (s.avg_wait / 60).toFixed(1);
            html += `<span>Avg Wait: <strong>${mins}m</strong> <small>(queue to finish)</small></span>`;
        }
        el.innerHTML = html;
    } catch (e) {
        console.error('Failed to load site stats:', e);
    }
}

function renderLeaderboard(myAgent) {
    const tbody = document.getElementById('leaderboard-body');
    const empty = document.getElementById('leaderboard-empty');
    const isAdmin = currentUser && currentUser.role === 'admin';

    // Show/hide admin-only score column header
    const scoreHeader = document.getElementById('th-est-score');
    if (scoreHeader) scoreHeader.style.display = isAdmin ? '' : 'none';

    if (leaderboardData.length === 0) {
        tbody.innerHTML = '';
        empty.style.display = 'block';
        return;
    }
    empty.style.display = 'none';

    const sorted = [...leaderboardData].sort((a, b) => {
        let va = a[leaderboardSortKey];
        let vb = b[leaderboardSortKey];
        if (typeof va === 'string') {
            va = va.toLowerCase();
            vb = (vb || '').toLowerCase();
            return leaderboardSortAsc ? va.localeCompare(vb) : vb.localeCompare(va);
        }
        return leaderboardSortAsc ? va - vb : vb - va;
    });

    tbody.innerHTML = sorted.map((row, i) => {
        const rankClass = i < 3 ? `rank-${i + 1}` : '';
        const ref = REF_AGENTS[row.name];
        const winRate = row.total_episodes > 0
            ? ((row.total_wins / row.total_episodes) * 100).toFixed(1) + '%'
            : 'N/A';

        let scoreCell = '';
        if (isAdmin) {
            if (ALL_REF_NAMES.has(row.name)) {
                scoreCell = '<td class="est-score-cell" style="color:#64748b;">ref</td>';
            } else {
                const s = computeScoreForAgent(row.name);
                scoreCell = s
                    ? `<td class="est-score-cell" title="B:${s.baseline} P:${s.perf.toFixed(1)} +${s.bonus}">${s.total.toFixed(1)}</td>`
                    : '<td class="est-score-cell">-</td>';
            }
        }

        return `<tr class="${ref ? 'ref-agent ref-' + ref.tier : ''}">
            <td class="${rankClass}">${i + 1}</td>
            <td>${escHtml(row.name)}${nameBadge(row.name, myAgent)}</td>
            <td>${winRate}</td>
            <td>${row.total_episodes || 0}</td>
            <td>${row.total_wins || 0}</td>
            <td>${row.total_losses || 0}</td>
            <td>${row.elo_rating.toFixed(1)}</td>
            <td>${(row.avg_route_completion * 100).toFixed(1)}%</td>
            ${scoreCell}
        </tr>`;
    }).join('');

    document.querySelectorAll('#leaderboard-table th.sortable').forEach(th => {
        th.classList.remove('sorted-asc', 'sorted-desc');
        const arrow = th.querySelector('.sort-arrow');
        if (arrow) arrow.remove();
        if (th.dataset.sort === leaderboardSortKey) {
            const cls = leaderboardSortAsc ? 'sorted-asc' : 'sorted-desc';
            th.classList.add(cls);
            const span = document.createElement('span');
            span.className = 'sort-arrow';
            span.textContent = leaderboardSortAsc ? ' \u25B2' : ' \u25BC';
            th.appendChild(span);
        }
    });
}

// ---- Score Computation ----
const SCORE_REF_NAMES = {
    easy:   ['_Baseline_Agent_', '_Easy_Agent_'],
    medium: ['_Medium_Agent_'],
    hard:   ['_Hard_Agent_'],
};
const ALL_REF_NAMES = new Set(Object.values(SCORE_REF_NAMES).flat());

function getWinRate(row) {
    return row.total_episodes > 0 ? row.total_wins / row.total_episodes : 0;
}

/**
 * Compute the estimated score for an agent by name.
 * Returns { baseline, perf, bonus, total, rank, baselineNote, perfNote, bonusNote } or null.
 */
function computeScoreForAgent(agentName) {
    if (!leaderboardData.length) return null;

    const row = leaderboardData.find(r => r.name === agentName);
    if (!row || row.total_episodes === 0) return null;

    const wr = getWinRate(row);

    // Reference agent win rates
    function findRefWR(names) {
        for (const n of names) {
            const r = leaderboardData.find(x => x.name === n);
            if (r && r.total_episodes > 0) return getWinRate(r);
        }
        return null;
    }
    const b1 = findRefWR(SCORE_REF_NAMES.easy);
    const b2 = findRefWR(SCORE_REF_NAMES.medium);
    const b3 = findRefWR(SCORE_REF_NAMES.hard);

    // Non-ref agents sorted by win rate desc
    const nonRefAgents = leaderboardData
        .filter(r => !ALL_REF_NAMES.has(r.name) && r.total_episodes > 0)
        .sort((a, b) => getWinRate(b) - getWinRate(a));

    // r_max from full leaderboard
    const allWRs = leaderboardData.filter(r => r.total_episodes > 0).map(r => getWinRate(r));
    const rMax = allWRs.length > 0 ? Math.max(...allWRs) : 0;

    // 1. Baseline (40 pts)
    let baseline = 0;
    let baselineNote = '';
    if (b1 !== null && wr > b1) {
        baseline = 40;
        baselineNote = `${(wr * 100).toFixed(1)}% > Easy ${(b1 * 100).toFixed(1)}%`;
    } else if (b1 !== null) {
        baseline = 20;
        baselineNote = `${(wr * 100).toFixed(1)}% \u2264 Easy ${(b1 * 100).toFixed(1)}%`;
    } else {
        baselineNote = 'Easy ref not found';
    }

    // 2. Performance (up to 40 pts)
    let perf = 0;
    let perfNote = '';
    if (b1 !== null && b2 !== null && b3 !== null) {
        if (wr <= 0) {
            perf = 0;
        } else if (wr <= b1) {
            perf = 10 * (wr / b1);
        } else if (wr <= b2) {
            perf = 10 + 10 * ((wr - b1) / (b2 - b1));
        } else if (wr <= b3) {
            perf = 20 + 10 * ((wr - b2) / (b3 - b2));
        } else if (rMax > b3) {
            perf = 30 + 10 * ((wr - b3) / (rMax - b3));
        } else {
            perf = 40;
        }
        perf = Math.min(40, Math.max(0, perf));

        const beatLabels = [];
        if (wr > b3) beatLabels.push('Hard');
        else if (wr > b2) beatLabels.push('Medium');
        else if (wr > b1) beatLabels.push('Easy');
        perfNote = beatLabels.length > 0 ? `Beats ${beatLabels.join(', ')}` : 'Below Easy';
    } else {
        perfNote = 'Refs incomplete';
    }

    // 3. Bonus (up to 20 pts)
    let bonus = 0;
    let bonusNote = '';
    const rank = nonRefAgents.findIndex(r => r.name === agentName) + 1;
    if (rank > 0) {
        if (rank <= 5) { bonus = 20; bonusNote = `#${rank} (Top 5)`; }
        else if (rank <= 10) { bonus = 10; bonusNote = `#${rank} (Top 10)`; }
        else if (rank <= 20) { bonus = 5; bonusNote = `#${rank} (Top 20)`; }
        else { bonusNote = `#${rank}/${nonRefAgents.length}`; }
    } else {
        bonusNote = 'Not ranked';
    }

    const total = baseline + perf + bonus;
    return { baseline, perf, bonus, total, rank, baselineNote, perfNote, bonusNote };
}

function computeAndRenderScore(myAgent) {
    const card = document.getElementById('score-card');
    if (!card) return;
    if (!currentUser || !myAgent || leaderboardData.length === 0) {
        card.style.display = 'none';
        return;
    }

    const s = computeScoreForAgent(myAgent);
    if (!s) { card.style.display = 'none'; return; }
    card.style.display = '';

    card.innerHTML = `
        <h3>Your Estimated Score (except report score of 20)</h3>
        <div class="score-breakdown">
            <div class="score-row">
                <span class="score-label">Baseline</span>
                <span class="score-detail">${s.baselineNote}</span>
                <span class="score-value">${s.baseline} / 40</span>
            </div>
            <div class="score-row">
                <span class="score-label">Performance</span>
                <span class="score-detail">${s.perfNote} \u2192 ${s.perf.toFixed(1)} pts</span>
                <span class="score-value">${s.perf.toFixed(1)} / 40</span>
            </div>
            <div class="score-row">
                <span class="score-label">Bonus</span>
                <span class="score-detail">${s.bonusNote}</span>
                <span class="score-value">${s.bonus} / 20</span>
            </div>
            <div class="score-row score-total">
                <span class="score-label">Total</span>
                <span class="score-detail"></span>
                <span class="score-value">${s.total.toFixed(1)} / 80</span>
            </div>
        </div>
    `;
}

// <p class="score-disclaimer">Estimated from current leaderboard. Final scores based on post-deadline round-robin.</p>

document.querySelectorAll('#leaderboard-table th.sortable').forEach(th => {
    th.addEventListener('click', () => {
        const key = th.dataset.sort;
        if (leaderboardSortKey === key) {
            leaderboardSortAsc = !leaderboardSortAsc;
        } else {
            leaderboardSortKey = key;
            leaderboardSortAsc = (key === 'name');
        }
        renderLeaderboard();
    });
});

document.getElementById('refresh-leaderboard').addEventListener('click', loadLeaderboard);

// ---- Upload ----
document.getElementById('upload-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    if (!currentUser) return;
    const form = e.target;
    const formData = new FormData(form);

    showStatus('upload-status', 'Uploading...', 'loading');

    try {
        const res = await authFetch('/api/upload', {
            method: 'POST',
            body: formData,
        });
        const data = await res.json();

        if (res.ok) {
            showStatus('upload-status', data.message, 'success');
            form.reset();
            if (data.auto_races_queued > 0) {
                startMatchPolling();
            }
        } else {
            showStatus('upload-status', `Error: ${data.detail || 'Upload failed'}`, 'error');
        }
    } catch (e) {
        showStatus('upload-status', `Error: ${e.message}`, 'error');
    }
});

// ---- Race ----
async function loadSubmissionsForRace() {
    if (!currentUser) return;
    try {
        const res = await authFetch('/api/agents');
        const data = await res.json();
        const agents = data.agents;
        const myAgent = data.my_agent;

        const selects = ['uid_a', 'uid_b'];
        selects.forEach(id => {
            const sel = document.getElementById(id);
            sel.innerHTML = agents.map(a =>
                `<option value="${escHtml(a.name)}">${escHtml(a.name)}</option>`
            ).join('');
        });

        // Pre-select the current user's own agent in Agent A
        if (myAgent) {
            const selA = document.getElementById('uid_a');
            for (const opt of selA.options) {
                if (opt.value === myAgent) {
                    opt.selected = true;
                    break;
                }
            }
        }
    } catch (e) {
        console.error('Failed to load submissions:', e);
    }
}

// 1v1 race
document.getElementById('race-1v1-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    if (!currentUser) return;
    document.getElementById('race-results').innerHTML = '';

    const formData = new FormData();
    formData.append('agent_a', document.getElementById('uid_a').value);
    formData.append('agent_b', document.getElementById('uid_b').value);
    formData.append('num_episodes', document.getElementById('episodes_1v1').value);
    formData.append('seed', document.getElementById('seed_1v1').value);
    formData.append('map_name', document.getElementById('map_1v1').value);

    try {
        const res = await authFetch('/api/race/1v1', { method: 'POST', body: formData });
        const data = await res.json();

        if (res.ok) {
            showStatus('race-status', data.message, 'success');
            startMatchPolling();
        } else {
            showStatus('race-status', `Error: ${data.detail || 'Race failed'}`, 'error');
        }
    } catch (e) {
        showStatus('race-status', `Error: ${e.message}`, 'error');
    }
});

// Round-robin (admin only, but form may not exist for students)
const rrForm = document.getElementById('race-rr-form');
if (rrForm) {
    // Select All / Deselect All toggle
    const selectAllBtn = document.getElementById('rr-select-all');
    if (selectAllBtn) {
        selectAllBtn.addEventListener('click', () => {
            const checkboxes = document.querySelectorAll('input[name="rr_map"]');
            const allChecked = Array.from(checkboxes).every(cb => cb.checked);
            checkboxes.forEach(cb => cb.checked = !allChecked);
            selectAllBtn.textContent = allChecked ? 'Select All' : 'Deselect All';
        });
    }

    rrForm.addEventListener('submit', async (e) => {
        e.preventDefault();
        if (!currentUser) return;
        document.getElementById('race-results').innerHTML = '';

        // Collect selected maps and their episode counts
        const checkedMaps = document.querySelectorAll('input[name="rr_map"]:checked');
        if (checkedMaps.length === 0) {
            showStatus('race-status', 'Error: Select at least one map', 'error');
            return;
        }

        const maps = [];
        checkedMaps.forEach(cb => {
            const mapName = cb.value;
            const epInput = document.querySelector(`.rr-map-episodes[data-map="${mapName}"]`);
            const episodes = epInput ? parseInt(epInput.value) || 3 : 3;
            maps.push({ map_name: mapName, episodes: episodes });
        });

        try {
            const res = await authFetch('/api/race/round-robin', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ maps: maps, seed: 0 }),
            });
            const data = await res.json();

            if (res.ok) {
                showStatus('race-status', data.message, 'success');
                startMatchPolling();
            } else {
                showStatus('race-status', `Error: ${data.detail || 'Race failed'}`, 'error');
            }
        } catch (e) {
            showStatus('race-status', `Error: ${e.message}`, 'error');
        }
    });
}

// ---- Match History (with pagination, filtering, polling) ----
let matchPollInterval = null;
let currentPage = 1;
const perPage = 20;
let lastMatchesData = [];
let matchesLoading = false;  // guard against overlapping loadMatches calls

function startMatchPolling() {
    if (matchPollInterval) return;
    loadMatches();
    matchPollInterval = setInterval(async () => {
        // Use lightweight status-only poll to avoid any DOM rebuild
        // that could interfere with the match detail panel
        await pollMatchStatuses();
        if (!hasActiveMatches()) {
            stopMatchPolling();
            loadMatches();  // one final full refresh to get final state
            loadLeaderboard();
        }
    }, 5000);
}

async function pollMatchStatuses() {
    // Lightweight poll: only update status pills in existing rows.
    // Never rebuilds the table or touches the match detail panel.
    if (!currentUser || matchesLoading) return;
    matchesLoading = true;
    try {
        const params = getFilterParams();
        const res = await authFetch(`/api/matches?${params}`);
        const data = await res.json();
        const matches = data.matches || [];
        lastMatchesData = matches;

        const tbody = document.getElementById('matches-body');
        matches.forEach(m => {
            const row = tbody.querySelector(`.match-row[data-match-id="${m.id}"]`);
            if (row && row.cells && row.cells[4]) {
                row.cells[4].innerHTML = statusPill(m.status);
            }
        });
    } catch (e) {
        console.error('Failed to poll match statuses:', e);
    } finally {
        matchesLoading = false;
    }
}

function stopMatchPolling() {
    if (matchPollInterval) {
        clearInterval(matchPollInterval);
        matchPollInterval = null;
    }
}

function hasActiveMatches() {
    return lastMatchesData.some(m =>
        m.status === 'queued' || m.status === 'running'
    );
}

function getFilterParams() {
    const type = document.getElementById('filter-type').value;
    const uidEl = document.getElementById('filter-uid');
    const uid = uidEl ? uidEl.value.trim() : '';
    let params = `page=${currentPage}&per_page=${perPage}`;
    if (type) params += `&match_type=${encodeURIComponent(type)}`;
    if (uid && currentUser && currentUser.role === 'admin') {
        params += `&uid=${encodeURIComponent(uid)}`;
    }
    return params;
}

async function loadMatches() {
    if (!currentUser) return;
    if (matchesLoading) return;  // skip if previous call still in-flight
    matchesLoading = true;
    try {
        const params = getFilterParams();
        const res = await authFetch(`/api/matches?${params}`);
        const data = await res.json();

        const matches = data.matches || [];
        const total = data.total || 0;
        const totalPages = data.total_pages || 1;
        lastMatchesData = matches;

        const tbody = document.getElementById('matches-body');
        const empty = document.getElementById('matches-empty');

        if (matches.length === 0) {
            tbody.innerHTML = '';
            empty.style.display = 'block';
        } else {
            empty.style.display = 'none';

            // Incremental update: only rebuild rows whose status changed,
            // to avoid DOM thrashing that can cause the detail panel to disappear.
            const existingRows = tbody.querySelectorAll('.match-row');
            const existingById = {};
            existingRows.forEach(row => {
                existingById[row.dataset.matchId] = row;
            });

            const matchIds = matches.map(m => String(m.id));
            const existingIds = Object.keys(existingById);
            const needsFullRebuild = (
                matchIds.length !== existingIds.length ||
                matchIds.some((id, i) => id !== existingIds[i])
            );

            if (needsFullRebuild) {
                tbody.innerHTML = matches.map(m => `<tr class="match-row" data-match-id="${m.id}">
                    <td>${m.id}</td>
                    <td>${escHtml(m.match_type)}${rankedBadge(m.ranked)}</td>
                    <td>${escHtml(m.participants || 'N/A')}</td>
                    <td>${m.num_episodes}</td>
                    <td>${statusPill(m.status)}</td>
                    <td>${new Date(m.match_time).toLocaleString()}</td>
                </tr>`).join('');

                document.querySelectorAll('.match-row').forEach(row => {
                    row.addEventListener('click', () => {
                        loadMatchDetail(row.dataset.matchId);
                    });
                });
            } else {
                // Same rows in same order — just update the status column (index 4)
                matches.forEach(m => {
                    const row = existingById[String(m.id)];
                    if (row) {
                        row.cells[4].innerHTML = statusPill(m.status);
                    }
                });
            }
        }

        updatePagination(currentPage, totalPages, total);
    } catch (e) {
        console.error('Failed to load matches:', e);
    } finally {
        matchesLoading = false;
    }
}

function updatePagination(page, totalPages, total) {
    document.getElementById('page-info').textContent =
        `Page ${page} of ${totalPages} (${total} matches)`;
    document.getElementById('prev-page').disabled = (page <= 1);
    document.getElementById('next-page').disabled = (page >= totalPages);
}

document.getElementById('prev-page').addEventListener('click', () => {
    if (currentPage > 1) {
        currentPage--;
        loadMatches();
    }
});

document.getElementById('next-page').addEventListener('click', () => {
    currentPage++;
    loadMatches();
});

document.getElementById('apply-filters').addEventListener('click', () => {
    currentPage = 1;
    loadMatches();
});

document.getElementById('clear-filters').addEventListener('click', () => {
    document.getElementById('filter-type').value = '';
    const uidEl = document.getElementById('filter-uid');
    if (uidEl) uidEl.value = '';
    currentPage = 1;
    loadMatches();
});

const filterUidEl = document.getElementById('filter-uid');
if (filterUidEl) {
    filterUidEl.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
            currentPage = 1;
            loadMatches();
        }
    });
}

// ---- Match Detail ----
let currentDetailMatchId = null;

async function loadMatchDetail(matchId) {
    if (!currentUser) return;
    currentDetailMatchId = matchId;
    const panel = document.getElementById('match-detail');
    const titleEl = document.getElementById('match-detail-title');
    const resultsEl = document.getElementById('match-detail-results');
    const episodesEl = document.getElementById('match-detail-episodes');

    panel.classList.add('detail-visible');
    titleEl.textContent = `Match #${matchId} Details`;
    resultsEl.innerHTML = '<p class="loading-text">Loading...</p>';
    episodesEl.innerHTML = '';

    try {
        const res = await authFetch(`/api/matches/${matchId}`);
        const data = await res.json();

        if (!res.ok) {
            resultsEl.innerHTML = `<p class="error-text">Error: ${data.detail || 'Failed to load'}</p>`;
            return;
        }

        const match = data.match;
        const results = data.results || [];
        const videos = data.videos;
        const queuePosition = data.queue_position;
        const status = (match.status || '').toLowerCase();

        // Parse map info from config_json
        let mapLabel = 'circuit';
        try {
            const cfg = JSON.parse(match.config_json || '{}');
            if (cfg.map_schedule) {
                // Multi-map match: show unique maps
                const uniqueMaps = [...new Set(cfg.map_schedule)];
                mapLabel = uniqueMaps.join(', ');
            } else if (cfg.map_name) {
                mapLabel = cfg.map_name;
            }
        } catch (e) {}

        let infoHtml = `
            <div class="detail-info">
                <span>Type: <strong>${escHtml(match.match_type)}</strong></span>
                <span>Episodes: <strong>${match.num_episodes}</strong></span>
                <span>Map: <strong>${escHtml(mapLabel)}</strong></span>
                <span>Status: ${statusPill(match.status)}</span>
                <span>${rankedBadge(match.ranked)}</span>
                <span>Time: <strong>${new Date(match.match_time).toLocaleString()}</strong></span>
            </div>`;

        if (status === 'queued') {
            const posText = queuePosition !== null && queuePosition !== undefined
                ? `Position in queue: ${queuePosition + 1}` : '';
            infoHtml += `<p class="loading-text">Match is queued and waiting to run. ${posText}</p>`;
            resultsEl.innerHTML = infoHtml;
            return;
        }

        if (status === 'running') {
            infoHtml += `<p class="loading-text">Match is currently running...</p>`;
            resultsEl.innerHTML = infoHtml;
            return;
        }

        if (status.startsWith('failed')) {
            const errMsg = match.error_message || 'Unknown error';
            infoHtml += `<p class="error-text">Match failed: ${escHtml(errMsg)}</p>`;
            resultsEl.innerHTML = infoHtml;
            return;
        }

        if (status === 'cancelled') {
            infoHtml += `<p class="error-text">Match was cancelled (likely due to agent re-upload).</p>`;
            resultsEl.innerHTML = infoHtml;
            return;
        }

        if (results.length === 0) {
            resultsEl.innerHTML = infoHtml + '<p class="loading-text">No results available.</p>';
            return;
        }

        resultsEl.innerHTML = infoHtml + `
            <table>
                <thead><tr>
                    <th>Rank</th><th>Name</th><th>Avg Ep Reward</th>
                    <th>Avg Route</th><th>Avg Speed</th><th>Ep Wins</th><th>Ep Losses</th>
                </tr></thead>
                <tbody>${results.map(r => {
                    const c = (r.details || {}).color || r.color || '';
                    const rank = r.rank != null ? r.rank : '-';
                    const avgReward = r.avg_reward != null ? r.avg_reward.toFixed(2) : 'N/A';
                    const avgRoute = r.avg_route_completion != null
                        ? (r.avg_route_completion * 100).toFixed(1) + '%' : 'N/A';
                    const avgSpeed = r.avg_speed != null ? r.avg_speed.toFixed(1) + ' km/h' : 'N/A';
                    const winCount = r.win_count != null ? r.win_count : 0;
                    const loseCount = r.lose_count != null ? r.lose_count : 0;
                    return `<tr>
                    <td class="${rank <= 3 ? 'rank-' + rank : ''}">${rank}</td>
                    <td>${colorDot(c)}${escHtml(r.name)}</td>
                    <td>${avgReward}</td>
                    <td>${avgRoute}</td>
                    <td>${avgSpeed}</td>
                    <td>${winCount}</td>
                    <td>${loseCount}</td>
                </tr>`;
                }).join('')}</tbody>
            </table>`;

        let episodesHtml = '<h4>Episode Details</h4>';
        const numEpisodes = match.num_episodes;

        // Get per-episode map schedule from results details (if available)
        const epMapSchedule = (results[0] && results[0].details && results[0].details.map_schedule)
            ? results[0].details.map_schedule : null;

        for (let ep = 0; ep < numEpisodes; ep++) {
            const epMapLabel = epMapSchedule ? ` <span class="badge badge-friendly">${escHtml(epMapSchedule[ep])}</span>` : '';
            episodesHtml += `<div class="episode-card">`;
            episodesHtml += `<h5>Episode ${ep + 1}${epMapLabel}</h5>`;

            const epResults = results.map(r => {
                const d = r.details || {};
                return {
                    name: r.name,
                    color: d.color || '',
                    reward: d.rewards ? d.rewards[ep] : null,
                    route: d.route_completions ? d.route_completions[ep] : null,
                    speed: d.speeds ? d.speeds[ep] : null,
                };
            });

            episodesHtml += `<table class="episode-table">
                <thead><tr><th>Name</th><th>Episode Reward</th><th>Route Completion</th><th>Avg Speed</th></tr></thead>
                <tbody>${epResults.map(er => `<tr>
                    <td>${colorDot(er.color)}${escHtml(er.name)}</td>
                    <td>${er.reward != null ? er.reward.toFixed(2) : 'N/A'}</td>
                    <td>${er.route != null ? (er.route * 100).toFixed(1) + '%' : 'N/A'}</td>
                    <td>${er.speed != null ? er.speed.toFixed(1) + ' km/h' : 'N/A'}</td>
                </tr>`).join('')}</tbody>
            </table>`;

            const epKey = `episode_${ep}`;
            if (videos && videos[epKey]) {
                const vtoken = encodeURIComponent(getToken());
                episodesHtml += `<div class="video-row">`;
                if (videos[epKey].bev) {
                    episodesHtml += `<div class="video-container">
                        <label>Bird's Eye View</label>
                        <video controls preload="metadata">
                            <source src="${escHtml(videos[epKey].bev)}?token=${vtoken}" type="video/mp4">
                        </video>
                    </div>`;
                }
                if (videos[epKey].cam) {
                    episodesHtml += `<div class="video-container">
                        <label>3D Camera View</label>
                        <video controls preload="metadata">
                            <source src="${escHtml(videos[epKey].cam)}?token=${vtoken}" type="video/mp4">
                        </video>
                    </div>`;
                }
                episodesHtml += `</div>`;
            }

            episodesHtml += `</div>`;
        }

        episodesEl.innerHTML = episodesHtml;

        // Log viewer (collapsible)
        if (status === 'completed' || status.startsWith('failed')) {
            episodesEl.innerHTML += `
                <div class="log-section">
                    <h4>
                        <button class="btn btn-small" onclick="
                            var c = document.getElementById('match-log-container');
                            if (c.style.display === 'none') { c.style.display = 'block'; loadMatchLog(${matchId}); this.textContent = 'Hide Log'; }
                            else { c.style.display = 'none'; this.textContent = 'Show Log'; }
                        ">Show Log</button>
                        Evaluator Output
                    </h4>
                    <div id="match-log-container" style="display:none;"></div>
                </div>`;
        }
    } catch (e) {
        console.error('Failed to load match detail:', e);
        resultsEl.innerHTML = `<p class="error-text">Error: ${e.message}</p>`;
    }

}

document.getElementById('match-detail-close').addEventListener('click', () => {
    const panel = document.getElementById('match-detail');
    panel.classList.remove('detail-visible');
    panel.style.display = 'none';
    currentDetailMatchId = null;
});

document.getElementById('refresh-matches').addEventListener('click', loadMatches);

// ---- Admin Panel ----

// Export
document.getElementById('export-btn').addEventListener('click', async () => {
    if (!currentUser || currentUser.role !== 'admin') return;
    const table = document.getElementById('export-table').value;
    const fmt = document.getElementById('export-format').value;
    try {
        const res = await authFetch(`/api/admin/export?table=${table}&format=${fmt}`);
        if (!res.ok) {
            const data = await res.json();
            alert(`Export failed: ${data.detail || 'Unknown error'}`);
            return;
        }
        const blob = await res.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = `${table}.${fmt}`;
        a.click();
        URL.revokeObjectURL(url);
    } catch (e) {
        alert(`Export failed: ${e.message}`);
    }
});

// Export leaderboard + users
document.getElementById('export-lb-btn').addEventListener('click', async () => {
    if (!currentUser || currentUser.role !== 'admin') return;
    const fmt = document.getElementById('export-lb-format').value;
    try {
        const res = await authFetch(`/api/admin/export-leaderboard?format=${fmt}`);
        if (!res.ok) {
            const data = await res.json();
            alert(`Export failed: ${data.detail || 'Unknown error'}`);
            return;
        }
        const blob = await res.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = `leaderboard_users.${fmt}`;
        a.click();
        URL.revokeObjectURL(url);
    } catch (e) {
        alert(`Export failed: ${e.message}`);
    }
});

// Admin Leaderboard
async function loadAdminLeaderboard() {
    if (!currentUser || currentUser.role !== 'admin') return;
    try {
        const res = await authFetch('/api/admin/leaderboard');
        if (!res.ok) throw new Error('Failed to load');
        const data = await res.json();
        const table = document.getElementById('admin-leaderboard-table');
        const tbody = document.getElementById('admin-leaderboard-body');
        const empty = document.getElementById('admin-leaderboard-empty');

        if (data.length === 0) {
            table.style.display = 'none';
            empty.style.display = 'block';
            return;
        }
        empty.style.display = 'none';
        table.style.display = '';

        tbody.innerHTML = data.map((row, i) => {
            const winRate = row.total_episodes > 0
                ? ((row.total_wins / row.total_episodes) * 100).toFixed(1) + '%'
                : 'N/A';
            const ref = REF_AGENTS[row.name];
            let scoreCell = '';
            if (ALL_REF_NAMES.has(row.name)) {
                scoreCell = '<td style="color:#64748b;">ref</td>';
            } else if (row.total_score != null) {
                scoreCell = `<td title="B:${row.baseline_score} P:${row.performance_score} +${row.bonus_score}">${row.total_score}</td>`;
            } else {
                scoreCell = '<td>-</td>';
            }
            return `<tr class="${ref ? 'ref-agent ref-' + ref.tier : ''}">
                <td>${i + 1}</td>
                <td>${escHtml(row.uid || '')}</td>
                <td>${escHtml(row.student_name || '')}</td>
                <td>${escHtml(row.name)}</td>
                <td>${winRate}</td>
                ${scoreCell}
                <td>${row.total_episodes || 0}</td>
                <td>${row.total_wins || 0}</td>
                <td>${row.total_losses || 0}</td>
                <td>${row.elo_rating.toFixed(1)}</td>
                <td>${(row.avg_route_completion * 100).toFixed(1)}%</td>
            </tr>`;
        }).join('');
    } catch (e) {
        console.error('Failed to load admin leaderboard:', e);
    }
}

document.getElementById('refresh-admin-leaderboard').addEventListener('click', loadAdminLeaderboard);

// Rerun match
document.getElementById('rerun-match-btn').addEventListener('click', async () => {
    if (!currentUser || currentUser.role !== 'admin') return;
    const matchId = document.getElementById('admin-match-id').value;
    if (!matchId) return;
    if (!confirm(`Rerun match #${matchId}? This will clear its existing results and re-queue it.`)) return;

    try {
        const res = await authFetch(`/api/admin/matches/${matchId}/rerun`, { method: 'POST' });
        const data = await res.json();
        if (res.ok) {
            showStatus('admin-match-status', data.message, 'success');
            document.getElementById('admin-match-id').value = '';
        } else {
            showStatus('admin-match-status', `Error: ${data.detail || 'Rerun failed'}`, 'error');
        }
    } catch (e) {
        showStatus('admin-match-status', `Error: ${e.message}`, 'error');
    }
});

// Delete match
document.getElementById('delete-match-btn').addEventListener('click', async () => {
    if (!currentUser || currentUser.role !== 'admin') return;
    const matchId = document.getElementById('admin-match-id').value;
    if (!matchId) return;
    if (!confirm(`Are you sure you want to delete match #${matchId}? This cannot be undone.`)) return;

    try {
        const res = await authFetch(`/api/admin/matches/${matchId}`, { method: 'DELETE' });
        const data = await res.json();
        if (res.ok) {
            showStatus('admin-match-status', data.message, 'success');
            document.getElementById('admin-match-id').value = '';
        } else {
            showStatus('admin-match-status', `Error: ${data.detail || 'Delete failed'}`, 'error');
        }
    } catch (e) {
        showStatus('admin-match-status', `Error: ${e.message}`, 'error');
    }
});

// Delete submission
document.getElementById('delete-sub-btn').addEventListener('click', async () => {
    if (!currentUser || currentUser.role !== 'admin') return;
    const uid = document.getElementById('delete-sub-uid').value.trim();
    if (!uid) return;
    if (!confirm(`Are you sure you want to delete submission for UID '${uid}'? This removes the agent and all leaderboard data.`)) return;

    try {
        const res = await authFetch(`/api/submissions/${encodeURIComponent(uid)}`, { method: 'DELETE' });
        const data = await res.json();
        if (res.ok) {
            showStatus('admin-sub-status', data.message, 'success');
            document.getElementById('delete-sub-uid').value = '';
        } else {
            showStatus('admin-sub-status', `Error: ${data.detail || 'Delete failed'}`, 'error');
        }
    } catch (e) {
        showStatus('admin-sub-status', `Error: ${e.message}`, 'error');
    }
});

// ---- Highlights ----
async function loadHighlights() {
    const container = document.getElementById('highlights-container');
    // Detach emptyMsg before any innerHTML writes so it doesn't get destroyed
    let emptyMsg = document.getElementById('highlights-empty');
    if (!emptyMsg) {
        // Re-create if previously destroyed (e.g. by error path)
        emptyMsg = document.createElement('p');
        emptyMsg.id = 'highlights-empty';
        emptyMsg.className = 'empty-msg';
        emptyMsg.textContent = 'No highlights yet. Highlights appear after ranked matches complete.';
    }
    emptyMsg.remove();

    try {
        const res = await fetch('/api/highlights');
        if (!res.ok) throw new Error('Failed to load highlights');
        const highlights = await res.json();

        if (!highlights || highlights.length === 0) {
            container.innerHTML = '';
            emptyMsg.style.display = 'block';
            container.appendChild(emptyMsg);
            return;
        }

        // Fetch user's agent name for "You" badge
        let myAgent = null;
        if (currentUser) {
            try {
                const agentRes = await authFetch('/api/agents');
                const agentData = await agentRes.json();
                myAgent = agentData.my_agent || null;
            } catch (_) { /* ignore */ }
        }

        emptyMsg.style.display = 'none';
        let html = '';
        highlights.forEach((h, idx) => {
            const agentBadge = nameBadge(h.agent_name, myAgent);
            const opponentBadge = nameBadge(h.opponent_name, myAgent);
            html += `<div class="highlight-card" data-idx="${idx}" onclick="toggleHighlight(this)">
                <div class="highlight-header">
                    <span class="highlight-name">${escHtml(h.agent_name)}${agentBadge}</span>
                </div>
                <div class="highlight-body" style="display:none;">
                    <div class="highlight-stats">
                        <span><strong>Map:</strong> ${escHtml(h.map_name)}</span>
                        <span><strong>Opponent:</strong> ${escHtml(h.opponent_name)}${opponentBadge}</span>
                        <span><strong>Match #${h.match_id}</strong>, Episode ${h.episode_idx + 1}</span>
                    </div>
                    <div class="highlight-videos">
                        ${h.bev_url ? `<div class="video-container">
                            <label>Bird's Eye View</label>
                            <video controls preload="metadata">
                                <source src="${escHtml(h.bev_url)}" type="video/mp4">
                            </video>
                        </div>` : ''}
                        ${h.cam_url ? `<div class="video-container">
                            <label>3D Camera View</label>
                            <video controls preload="metadata">
                                <source src="${escHtml(h.cam_url)}" type="video/mp4">
                            </video>
                        </div>` : ''}
                    </div>
                </div>
            </div>`;
        });
        container.innerHTML = html;
        container.appendChild(emptyMsg);
    } catch (e) {
        console.error('Failed to load highlights:', e);
        container.innerHTML = `<p class="error-text">Failed to load highlights: ${e.message}</p>`;
        container.appendChild(emptyMsg);
    }
}

function toggleHighlight(card) {
    const body = card.querySelector('.highlight-body');
    const isExpanded = card.classList.contains('expanded');
    if (isExpanded) {
        card.classList.remove('expanded');
        body.style.display = 'none';
        // Pause videos when collapsing
        card.querySelectorAll('video').forEach(v => v.pause());
    } else {
        card.classList.add('expanded');
        body.style.display = 'block';
    }
}

// ---- Helpers ----
function escHtml(str) {
    if (str === null || str === undefined) return '';
    const s = String(str);
    if (!s) return '';
    const div = document.createElement('div');
    div.textContent = s;
    return div.innerHTML;
}

function colorDot(cssColor) {
    if (!cssColor) return '';
    return `<span class="color-dot" style="background:${cssColor}"></span>`;
}

// ---- Datasette auth ----
async function openDatasette() {
    if (!currentUser || currentUser.role !== 'admin') return;
    try {
        const res = await authFetch('/api/admin/datasette-auth', { method: 'POST' });
        if (!res.ok) {
            alert('Failed to authenticate for Datasette');
            return;
        }
    } catch (e) {
        alert('Failed to authenticate for Datasette: ' + e.message);
        return;
    }
    window.open('/datasette/', '_blank');
}

// ---- Match log viewer ----
async function loadMatchLog(matchId) {
    const container = document.getElementById('match-log-container');
    if (!container) return;
    container.innerHTML = '<p class="loading-text">Loading log...</p>';
    try {
        const res = await authFetch(`/api/matches/${matchId}/log`);
        if (res.ok) {
            const data = await res.json();
            container.innerHTML = `<pre class="eval-log">${escHtml(data.log)}</pre>`;
        } else {
            container.innerHTML = '<p class="loading-text">No log available.</p>';
        }
    } catch (e) {
        container.innerHTML = '<p class="error-text">Failed to load log.</p>';
    }
}

// ---- Init: check for saved token ----
async function init() {
    const token = getToken();
    if (token) {
        const user = await attemptLogin(token);
        if (user) {
            currentUser = user;
        } else {
            clearToken();
        }
    }
    updateAuthUI();
    loadSiteStats();
    const hash = location.hash.replace('#', '');
    const validTabs = ['leaderboard', 'highlights', 'upload', 'race', 'matches', 'admin'];
    switchTab(validTabs.includes(hash) ? hash : 'leaderboard');
}

init();
