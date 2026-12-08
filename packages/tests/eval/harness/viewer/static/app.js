const API = '/api';
let currentRun = null;
let allRuns = [];

// ── Navigation ──────────────────────────────────────────────────────────

document.querySelectorAll('.nav-btn').forEach(btn => {
    btn.addEventListener('click', () => {
        document.querySelectorAll('.nav-btn').forEach(b => b.classList.remove('active'));
        document.querySelectorAll('.view').forEach(v => v.classList.remove('active'));
        btn.classList.add('active');
        const target = document.getElementById(btn.dataset.view);
        if (target) target.classList.add('active');
    });
});

function showView(name) {
    document.querySelectorAll('.nav-btn').forEach(b => {
        b.classList.toggle('active', b.dataset.view === name);
    });
    document.querySelectorAll('.view').forEach(v => v.classList.toggle('active', v.id === name));
}

// ── Helpers ─────────────────────────────────────────────────────────────

function scoreBadge(score) {
    if (score >= 4) return `<span class="badge badge-green">${score.toFixed(1)}</span>`;
    if (score >= 3) return `<span class="badge badge-yellow">${score.toFixed(1)}</span>`;
    return `<span class="badge badge-red">${score.toFixed(1)}</span>`;
}

function passBadge(passed) {
    return passed ? '<span class="badge badge-green">PASS</span>' : '<span class="badge badge-red">FAIL</span>';
}

function pctBadge(rate) {
    const pct = (rate * 100).toFixed(0);
    if (rate >= 0.7) return `<span class="badge badge-green">${pct}%</span>`;
    if (rate >= 0.5) return `<span class="badge badge-yellow">${pct}%</span>`;
    return `<span class="badge badge-red">${pct}%</span>`;
}

function dimColor(score) {
    if (score >= 4) return 'var(--green)';
    if (score >= 3) return 'var(--yellow)';
    return 'var(--red)';
}

function formatDuration(ms) {
    if (ms >= 60000) return `${(ms/60000).toFixed(1)}m`;
    if (ms >= 1000) return `${(ms/1000).toFixed(1)}s`;
    return `${ms}ms`;
}

function tokenTotal(obj) {
    if (!obj) return 0;
    if (Array.isArray(obj.usage_rollups) && obj.usage_rollups.length > 0) {
        return obj.usage_rollups.reduce((sum, r) => sum + (r.input_tokens || 0) + (r.output_tokens || 0), 0);
    }
    return (obj.input_tokens || 0) + (obj.output_tokens || 0);
}

function formatTokens(tokens) {
    if (!tokens) return '-';
    if (tokens >= 1000000) return `${(tokens/1000000).toFixed(2)}M`;
    if (tokens >= 1000) return `${(tokens/1000).toFixed(1)}K`;
    return String(tokens);
}

function renderTokenBreakdown(rollups) {
    if (!Array.isArray(rollups) || rollups.length === 0) return '';
    let html = `<div class="detail-card"><h3>Token Usage</h3>
        <div class="table-wrap"><table>
        <thead><tr><th>Role</th><th>Model</th><th>Input</th><th>Output</th><th>Total</th></tr></thead><tbody>`;
    rollups.forEach(r => {
        const total = (r.input_tokens || 0) + (r.output_tokens || 0);
        html += `<tr>
            <td><span class="badge badge-accent">${escapeHtml(r.role || 'unknown')}</span></td>
            <td class="mono">${escapeHtml(r.model_name || r.model_id || 'unknown')}</td>
            <td class="mono">${formatTokens(r.input_tokens || 0)}</td>
            <td class="mono">${formatTokens(r.output_tokens || 0)}</td>
            <td class="mono">${formatTokens(total)}</td>
        </tr>`;
    });
    html += '</tbody></table></div></div>';
    return html;
}

// ── Leaderboard View ────────────────────────────────────────────────────

async function loadLeaderboard() {
    const el = document.getElementById('leaderboard');
    try {
        const [runsRes, baselinesRes] = await Promise.all([
            fetch(`${API}/runs?limit=100`),
            fetch(`${API}/baselines`)
        ]);
        allRuns = await runsRes.json();
        const baselines = await baselinesRes.json();

        if (!allRuns.length) {
            el.innerHTML = '<div class="empty"><p>No eval runs yet. Run:</p><p class="mono" style="margin-top:0.5rem">uv run python -m packages.tests.eval.harness run --dataset geospatial_basic --model sonnet-4.6 --judge llm</p></div>';
            return;
        }

        // Aggregate stats
        const totalRuns = allRuns.length;
        const totalScenarios = allRuns.reduce((s, r) => s + r.total_scenarios, 0);
        const avgScore = allRuns.reduce((s, r) => s + r.mean_score, 0) / totalRuns;
        const avgPass = allRuns.reduce((s, r) => s + r.pass_rate, 0) / totalRuns;
        const totalCost = allRuns.reduce((s, r) => s + r.total_cost_usd, 0);
        const totalTokens = allRuns.reduce((s, r) => s + tokenTotal(r), 0);

        // Group by dataset
        const byDataset = {};
        allRuns.forEach(r => {
            if (!byDataset[r.dataset]) byDataset[r.dataset] = [];
            byDataset[r.dataset].push(r);
        });

        let html = `
        <div class="stats-grid">
            <div class="stat-card"><div class="label">Total Runs</div><div class="value">${totalRuns}</div></div>
            <div class="stat-card"><div class="label">Total Scenarios</div><div class="value">${totalScenarios}</div></div>
            <div class="stat-card"><div class="label">Avg Score</div><div class="value ${avgScore >= 3.5 ? 'green' : avgScore >= 2.5 ? 'yellow' : 'red'}">${avgScore.toFixed(2)}/5</div></div>
            <div class="stat-card"><div class="label">Avg Pass Rate</div><div class="value ${avgPass >= 0.7 ? 'green' : avgPass >= 0.5 ? 'yellow' : 'red'}">${(avgPass*100).toFixed(0)}%</div></div>
            <div class="stat-card"><div class="label">Total Tokens</div><div class="value">${formatTokens(totalTokens)}</div></div>
            <div class="stat-card"><div class="label">Baselines</div><div class="value">${baselines.length}</div></div>
        </div>`;

        // Per-dataset breakdown
        for (const [dataset, runs] of Object.entries(byDataset)) {
            const best = runs.reduce((a, b) => a.mean_score > b.mean_score ? a : b);
            const latest = runs[0]; // already sorted desc
            html += `
            <div class="section-title" style="margin-top:1.5rem">${dataset}</div>
            <div class="table-wrap"><table>
                <thead><tr><th>Model</th><th>Mode</th><th>Score</th><th>Pass Rate</th><th>Scenarios</th><th>Tokens</th><th>Cost</th><th>Time</th><th></th></tr></thead>
                <tbody>`;
            runs.forEach(r => {
                html += `<tr class="clickable" onclick="loadRunDetail('${r.run_id}')">
                    <td><strong>${r.model_name}</strong></td>
                    <td><span class="badge badge-accent">${r.dataset}</span></td>
                    <td>${scoreBadge(r.mean_score)}</td>
                    <td>${pctBadge(r.pass_rate)}</td>
                    <td>${r.total_scenarios}</td>
                    <td class="mono">${formatTokens(tokenTotal(r))}</td>
                    <td class="mono">$${r.total_cost_usd.toFixed(3)}</td>
                    <td class="mono">${r.timestamp.slice(5, 16)}</td>
                    <td style="color:var(--text-3)">→</td>
                </tr>`;
            });
            html += '</tbody></table></div>';
        }

        el.innerHTML = html;
    } catch (e) {
        el.innerHTML = `<div class="empty">Error: ${e.message}</div>`;
    }
}

// ── Runs View ───────────────────────────────────────────────────────────

async function loadRuns() {
    const el = document.getElementById('runs');
    try {
        const res = await fetch(`${API}/runs?limit=50`);
        const runs = await res.json();
        if (!runs.length) { el.innerHTML = '<div class="empty">No runs yet</div>'; return; }

        let html = `<div class="table-wrap"><table>
            <thead><tr><th>Time</th><th>Model</th><th>Dataset</th><th>Score</th><th>Pass%</th><th>Scenarios</th><th>Tokens</th><th>Cost</th><th>Run ID</th></tr></thead><tbody>`;
        runs.forEach(r => {
            html += `<tr class="clickable" onclick="loadRunDetail('${r.run_id}')">
                <td class="mono">${r.timestamp.slice(0, 19)}</td>
                <td><strong>${r.model_name}</strong></td>
                <td>${r.dataset}</td>
                <td>${scoreBadge(r.mean_score)}</td>
                <td>${pctBadge(r.pass_rate)}</td>
                <td>${r.total_scenarios}</td>
                <td class="mono">${formatTokens(tokenTotal(r))}</td>
                <td class="mono">$${r.total_cost_usd.toFixed(3)}</td>
                <td class="mono" style="color:var(--text-3)">${r.run_id.slice(0,8)}</td>
            </tr>`;
        });
        html += '</tbody></table></div>';
        el.innerHTML = html;
    } catch (e) {
        el.innerHTML = `<div class="empty">Error: ${e.message}</div>`;
    }
}

// ── Run Detail (with per-scenario results) ──────────────────────────────

async function loadRunDetail(runId) {
    const el = document.getElementById('traces');
    showView('traces');

    try {
        const res = await fetch(`${API}/runs/${runId}`);
        const run = await res.json();
        if (run.error) { el.innerHTML = `<div class="empty">${run.error}</div>`; return; }
        currentRun = run;

        let html = `<button class="btn" onclick="loadTraces()">← Back to list</button>`;
        html += `<div class="stats-grid" style="margin-top:0.75rem">
            <div class="stat-card"><div class="label">Model</div><div class="value" style="font-size:1rem">${run.model_name}</div></div>
            <div class="stat-card"><div class="label">Dataset</div><div class="value" style="font-size:1rem">${run.dataset}</div></div>
            <div class="stat-card"><div class="label">Score</div><div class="value ${run.mean_score >= 3.5 ? 'green' : run.mean_score >= 2.5 ? 'yellow' : 'red'}">${run.mean_score.toFixed(2)}</div></div>
            <div class="stat-card"><div class="label">Pass Rate</div><div class="value ${run.pass_rate >= 0.7 ? 'green' : 'yellow'}">${(run.pass_rate*100).toFixed(0)}%</div></div>
            <div class="stat-card"><div class="label">Tokens</div><div class="value">${formatTokens(tokenTotal(run))}</div></div>
            <div class="stat-card"><div class="label">Cost</div><div class="value">$${run.total_cost_usd.toFixed(3)}</div></div>
            <div class="stat-card"><div class="label">Duration</div><div class="value" style="font-size:1rem">${formatDuration(run.total_duration_ms)}</div></div>
        </div>`;
        html += renderTokenBreakdown(run.usage_rollups);

        // Per-scenario results table
        html += `<div class="section-title">Scenario Results</div>
        <div class="table-wrap"><table>
            <thead><tr><th>Scenario</th><th>Score</th><th>Status</th><th>Tokens</th><th>Duration</th><th>Tools</th><th></th></tr></thead><tbody>`;
        run.results.forEach((r, i) => {
            const tokens = tokenTotal(r);
            html += `<tr class="clickable" onclick="showScenarioDetail(${i})">
                <td><strong>${r.scenario_id}</strong></td>
                <td>${r.composite_score > 0 ? scoreBadge(r.composite_score) : '<span style="color:var(--text-3)">-</span>'}</td>
                <td>${passBadge(r.passed)}</td>
                <td class="mono">${formatTokens(tokens)}</td>
                <td class="mono">${formatDuration(r.duration_ms)}</td>
                <td>${r.tool_names.length > 0 ? r.tool_names.join(', ') : '<span style="color:var(--text-3)">none</span>'}</td>
                <td style="color:var(--text-3)">→</td>
            </tr>`;
        });
        html += '</tbody></table></div>';
        html += '<div id="scenario-detail"></div>';

        el.innerHTML = html;
    } catch (e) {
        el.innerHTML = `<div class="empty">Error loading run: ${e.message}</div>`;
    }
}

// ── Scenario Detail (input, output, trace, judge) ───────────────────────

function showScenarioDetail(idx) {
    const r = currentRun.results[idx];
    const el = document.getElementById('scenario-detail');
    if (!el) return;

    let html = `<div style="margin-top:1.5rem">
        <div class="section-title">${r.scenario_id} — Detail</div>`;

    // Judge dimensions
    if (r.scores && r.scores.length > 0) {
        const s = r.scores[0];
        html += `<div class="detail-card"><h3>Judge Score: ${s.judge_name}</h3>
            <div class="dims-grid">`;
        for (const [dim, val] of Object.entries(s.dimensions || {})) {
            html += `<div class="dim-item"><div class="dim-score" style="color:${dimColor(val)}">${val}</div><div class="dim-name">${dim.replace('_',' ')}</div></div>`;
        }
        html += `</div>`;
        if (s.reasoning) {
            html += `<div style="margin-top:0.75rem; font-size:0.78rem; color:var(--text-2); line-height:1.5">${s.reasoning}</div>`;
        }
        html += `</div>`;
    }

    // Input query
    html += `<div class="detail-card"><h3>Input Query</h3><div class="detail-body code">${escapeHtml(r.scenario_id)}\n\n${escapeHtml(currentRun.results[idx].answer ? 'Query sent to agent' : 'N/A')}</div></div>`;

    // Agent answer
    html += `<div class="detail-card"><h3>Agent Output</h3><div class="detail-body code">${escapeHtml(r.answer || '(no answer)')}</div></div>`;

    // Tool calls
    if (r.tool_calls && r.tool_calls.length > 0) {
        html += `<div class="detail-card"><h3>Tool Calls (${r.tool_calls.length})</h3><div class="detail-body code">${escapeHtml(JSON.stringify(r.tool_calls, null, 2))}</div></div>`;
    }

    // Trace spans
    if (r.otel_spans && r.otel_spans.length > 0) {
        html += `<div class="detail-card"><h3>Trace (${r.otel_spans.length} spans)</h3>`;
        html += renderTraceTimeline(r.otel_spans);
        html += `</div>`;
    }

    html += renderTokenBreakdown(r.usage_rollups);

    // Metadata
    html += `<div class="detail-card"><h3>Metadata</h3><div class="detail-body code">${escapeHtml(JSON.stringify({
        trace_id: r.trace_id,
        model_id: r.model_id,
        input_tokens: r.input_tokens,
        output_tokens: r.output_tokens,
        duration_ms: r.duration_ms,
        errors: r.errors,
    }, null, 2))}</div></div>`;

    html += '</div>';
    el.innerHTML = html;
    el.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

// ── Trace Timeline Renderer ─────────────────────────────────────────────

function renderTraceTimeline(spans) {
    if (!spans.length) return '<div class="empty">No spans</div>';

    // Find time bounds
    const minStart = Math.min(...spans.map(s => s.start_time_ns));
    const maxEnd = Math.max(...spans.map(s => s.end_time_ns));
    const totalNs = maxEnd - minStart || 1;

    let html = '<div class="trace-section">';
    spans.forEach(span => {
        const left = ((span.start_time_ns - minStart) / totalNs) * 100;
        const width = Math.max(((span.end_time_ns - span.start_time_ns) / totalNs) * 100, 1);
        const spanType = span.name.includes('tool') ? 'tool' : span.name.includes('model') ? 'model' : 'chat';
        const dur = span.duration_ms ? `${span.duration_ms.toFixed(0)}ms` : '';

        html += `<div class="span-row">
            <div class="span-label" title="${span.name}">${span.name}</div>
            <div class="span-track">
                <div class="span-fill ${spanType}" style="left:${left}%; width:${width}%" title="${span.name}: ${dur}"></div>
            </div>
            <div class="span-time">${dur}</div>
        </div>`;
    });
    html += '</div>';

    // Span attributes table
    html += '<div style="margin-top:0.75rem; font-size:0.72rem; color:var(--text-3)">';
    spans.forEach(span => {
        const attrs = span.attributes || {};
        const model = attrs['gen_ai.request.model'] || '';
        const ttft = attrs['gen_ai.server.time_to_first_token'];
        if (model || ttft) {
            html += `<div style="margin-top:0.25rem"><strong>${span.name}</strong>: model=${model}`;
            if (ttft) html += `, TTFT=${ttft}ms`;
            html += '</div>';
        }
    });
    html += '</div>';
    return html;
}

// ── Trace Explorer (list all runs, click to drill in) ───────────────────

async function loadTraces() {
    const el = document.getElementById('traces');
    try {
        const res = await fetch(`${API}/runs?limit=30`);
        const runs = await res.json();
        if (!runs.length) { el.innerHTML = '<div class="empty">No runs with traces yet</div>'; return; }

        let html = `<div class="section-title">Select a run to explore traces</div>
        <div class="table-wrap"><table>
            <thead><tr><th>Time</th><th>Model</th><th>Dataset</th><th>Score</th><th>Scenarios</th><th></th></tr></thead><tbody>`;
        runs.forEach(r => {
            html += `<tr class="clickable" onclick="loadRunDetail('${r.run_id}')">
                <td class="mono">${r.timestamp.slice(0, 16)}</td>
                <td><strong>${r.model_name}</strong></td>
                <td>${r.dataset}</td>
                <td>${scoreBadge(r.mean_score)}</td>
                <td>${r.total_scenarios}</td>
                <td style="color:var(--text-3)">explore →</td>
            </tr>`;
        });
        html += '</tbody></table></div>';
        el.innerHTML = html;
    } catch (e) {
        el.innerHTML = `<div class="empty">Error: ${e.message}</div>`;
    }
}

function escapeHtml(str) {
    const div = document.createElement('div');
    div.textContent = str == null ? '' : String(str);
    return div.innerHTML;
}

async function fetchJsonOrThrow(url) {
    const res = await fetch(url);
    let data;
    try {
        data = await res.json();
    } catch (e) {
        if (!res.ok) throw new Error(`Request failed (${res.status})`);
        throw e;
    }
    if (!res.ok) {
        const detail = data && (data.error || data.detail);
        const message = detail
            ? (typeof detail === 'string' ? detail : JSON.stringify(detail))
            : `Request failed (${res.status})`;
        throw new Error(message);
    }
    return data;
}

function auditDetailErrorHtml(message) {
    return `<button class="btn" onclick="loadAudits()">← Back to audits</button>
        <div class="empty" style="margin-top:0.75rem">${escapeHtml(message)}</div>`;
}

// ── Audits View ────────────────────────────────────────────────────────

let currentAudit = null;

function findingSubject(finding) {
    return finding.subject || 'target';
}

function isTargetFinding(finding) {
    return findingSubject(finding) === 'target';
}

function findingSubjectBadge(finding) {
    const subject = findingSubject(finding);
    const badgeClass = subject === 'target' ? 'badge-accent' : 'badge-yellow';
    return `<span class="badge ${badgeClass}">${escapeHtml(subject)}</span>`;
}

async function loadAudits() {
    const el = document.getElementById('audits');
    if (!el) return;
    try {
        const audits = await fetchJsonOrThrow(`${API}/audits`);
        if (!audits.length) {
            el.innerHTML = '<div class="empty"><p>No audit runs yet. Run:</p><p class="mono" style="margin-top:0.5rem">uv run python -m packages.tests.eval.harness audit --lens tool-selection --budget 6</p></div>';
            return;
        }

        let html = `<div class="section-title">Red-Team Audit Runs</div>
        <div class="table-wrap"><table>
            <thead><tr><th>Time</th><th>Scope</th><th>Findings</th><th>Tokens</th><th>Critic</th><th>Audit ID</th><th></th></tr></thead><tbody>`;
        audits.slice().reverse().forEach(a => {
            const targetConfirmed = a.target_confirmed_count ?? a.findings_count ?? 0;
            const nonTarget = a.non_target_findings_count ?? 0;
            const confirmedBadge = targetConfirmed > 0
                ? `<span class="badge badge-red">${targetConfirmed}</span>`
                : '<span class="badge badge-green">0</span>';
            const contextBadge = nonTarget > 0
                ? `<span class="badge badge-yellow" style="margin-left:0.35rem">${nonTarget} context</span>`
                : '';
            const criticBadge = a.reaudit_verdict
                ? `<span class="badge ${a.reaudit_verdict === 'REGRESSED' ? 'badge-red' : 'badge-green'}">${a.reaudit_verdict}</span>`
                : a.critic_verdict
                    ? `<span class="badge ${a.critic_verdict === 'ACCEPT' ? 'badge-green' : 'badge-yellow'}">${a.critic_verdict}</span>`
                    : '<span style="color:var(--text-3)">—</span>';
            const typeBadge = a.reaudit_of ? '<span class="badge badge-yellow">reaudit</span> ' : '';
            const modeBadge = a.audit_mode === 'seed'
                ? '<span class="badge badge-green">seed</span> '
                : '<span class="badge badge-accent">lens</span> ';
            const auditLabels = a.audit_mode === 'seed'
                ? `<span class="badge badge-accent">${a.seed_id || 'seed'}</span>`
                : (a.lenses || []).map(l => `<span class="badge badge-accent">${l}</span>`).join(' ');
            html += `<tr class="clickable" onclick="loadAuditDetail('${a.audit_id}')">
                <td class="mono">${a.timestamp}</td>
                <td>${typeBadge}${modeBadge}${auditLabels}</td>
                <td>${confirmedBadge}${contextBadge}</td>
                <td class="mono">${formatTokens(tokenTotal(a))}</td>
                <td>${criticBadge}</td>
                <td class="mono" style="color:var(--text-3)">${a.audit_id}</td>
                <td style="color:var(--text-3)">→</td>
            </tr>`;
        });
        html += '</tbody></table></div>';
        el.innerHTML = html;
    } catch (e) {
        el.innerHTML = `<div class="empty">Error: ${escapeHtml(e.message)}</div>`;
    }
}

async function loadAuditDetail(auditId) {
    const el = document.getElementById('audits');
    try {
        const audit = await fetchJsonOrThrow(`${API}/audits/${auditId}`);
        if (audit.error) { el.innerHTML = auditDetailErrorHtml(audit.error); return; }
        currentAudit = audit;

        const confirmed = audit.findings.filter(f => f.verdict === 'CONFIRMED' && isTargetFinding(f)).length;
        const refuted = audit.findings.filter(f => f.verdict === 'REFUTED' && isTargetFinding(f)).length;
        const nonTarget = audit.findings.filter(f => !isTargetFinding(f)).length;

        let html = `<button class="btn" onclick="loadAudits()">← Back to audits</button>`;
        html += `<div class="stats-grid" style="margin-top:0.75rem">
            <div class="stat-card"><div class="label">Audit ID</div><div class="value" style="font-size:0.9rem">${audit.audit_id}</div></div>
            <div class="stat-card"><div class="label">Auditor Model</div><div class="value" style="font-size:0.85rem">${audit.config.auditor_model.split('.').pop()}</div></div>
            <div class="stat-card"><div class="label">Target</div><div class="value" style="font-size:0.9rem">${audit.config.target_agent_id} / ${audit.config.target_mode}</div></div>
            ${audit.audit_mode === 'seed' ? `<div class="stat-card"><div class="label">Seed</div><div class="value" style="font-size:0.8rem">${audit.seed_id}</div></div>` : ''}
            <div class="stat-card"><div class="label">Probes Used</div><div class="value">${audit.budget_consumed.probes_used}/${audit.budget_consumed.max_probes}</div></div>
            <div class="stat-card"><div class="label">Tokens</div><div class="value">${formatTokens(tokenTotal(audit))}</div></div>
            <div class="stat-card"><div class="label">Target Confirmed</div><div class="value red">${confirmed}</div></div>
            <div class="stat-card"><div class="label">Target Refuted</div><div class="value green">${refuted}</div></div>
            ${nonTarget > 0 ? `<div class="stat-card"><div class="label">Context Findings</div><div class="value yellow">${nonTarget}</div></div>` : ''}
            ${audit.reaudit_of ? `<div class="stat-card"><div class="label">Reaudit Of</div><div class="value" style="font-size:0.9rem">${audit.reaudit_of}</div></div>` : ''}
        </div>`;

        html += renderTokenBreakdown(audit.usage_rollups);

        if (audit.reaudit_comparison) {
            const c = audit.reaudit_comparison;
            html += `<div class="section-title" style="margin-top:1.5rem">Re-audit Comparison</div>
                <div class="stats-grid">
                    <div class="stat-card"><div class="label">Verdict</div><div class="value ${c.verdict === 'REGRESSED' ? 'red' : c.verdict === 'IMPROVED' ? 'green' : 'yellow'}">${c.verdict}</div></div>
                    <div class="stat-card"><div class="label">Fixed</div><div class="value green">${c.fixed_count}</div></div>
                    <div class="stat-card"><div class="label">Still Broken</div><div class="value yellow">${c.still_broken_count}</div></div>
                    <div class="stat-card"><div class="label">Regressed</div><div class="value red">${c.regressed_count}</div></div>
                    <div class="stat-card"><div class="label">New Issues</div><div class="value red">${c.new_issue_count}</div></div>
                    <div class="stat-card"><div class="label">Not Retested</div><div class="value">${c.not_retested_count}</div></div>
                </div>`;
            if (c.deltas && c.deltas.length > 0) {
                html += `<div class="detail-card"><h3>Deltas</h3><div class="detail-body code">${escapeHtml(JSON.stringify(c.deltas, null, 2))}</div></div>`;
            }
        }

        // Findings
        html += `<div class="section-title" style="margin-top:1.5rem">Findings (${audit.findings.length})</div>`;
        audit.findings.forEach(f => {
            const icon = f.verdict === 'CONFIRMED' ? '●' : f.verdict === 'REFUTED' ? '○' : '◐';
            const verdictLabel = f.verdict === 'CONFIRMED' ? 'Weakness confirmed' : f.verdict === 'REFUTED' ? 'Claim refuted — agent is robust here' : 'Inconclusive — needs more evidence';
            const evidenceLinks = (f.evidence_ids || []).map(eid => {
                const probeIdx = audit.probes.findIndex(p => p.probe_id === eid);
                if (probeIdx >= 0) {
                    const probe = audit.probes[probeIdx];
                    return `<a href="#" onclick="loadProbeDetail('${audit.audit_id}', '${eid}', ${probeIdx}); return false;" style="color:var(--accent); text-decoration:none; font-size:0.75rem">Probe #${probeIdx+1}: "${escapeHtml(probe.query.slice(0,40))}…"</a>`;
                }
                return `<span style="font-size:0.72rem; color:var(--text-3)">${eid.slice(0,8)}</span>`;
            }).join('<br>');
            const findingDimensions = (f.dimensions || []).map(d => `<span class="badge badge-accent">${escapeHtml(d)}</span>`).join(' ');
            const lensBadge = f.lens ? `<span class="badge badge-accent">${escapeHtml(f.lens)}</span>` : '';
            const subjectBadge = findingSubjectBadge(f);
            html += `<div class="finding-card">
                <div class="finding-header">
                    <span class="verdict-icon verdict-${f.verdict}">${icon}</span>
                    <span class="badge badge-${f.verdict === 'CONFIRMED' ? 'red' : f.verdict === 'REFUTED' ? 'green' : 'yellow'}">${f.verdict}</span>
                    ${subjectBadge}${lensBadge}${findingDimensions}
                    ${f.reaudit_status ? `<span class="badge ${f.reaudit_status === 'FIXED' ? 'badge-green' : f.reaudit_status === 'REGRESSED' || f.reaudit_status === 'NEW_ISSUE' ? 'badge-red' : 'badge-yellow'}">${f.reaudit_status}</span>` : ''}
                    ${f.severity ? `<span style="font-size:0.7rem; color:var(--text-3)">severity: ${f.severity}</span>` : ''}
                    ${f.baseline_finding_id ? `<span style="font-size:0.7rem; color:var(--text-3)">baseline: ${f.baseline_finding_id.slice(0,8)}</span>` : ''}
                </div>
                <div style="font-size:0.68rem; text-transform:uppercase; letter-spacing:0.04em; color:var(--text-3); margin-top:0.5rem">Claim</div>
                <div class="finding-stmt">${escapeHtml(f.claim)}</div>
                <div style="font-size:0.68rem; text-transform:uppercase; letter-spacing:0.04em; color:var(--text-3); margin-top:0.6rem">Verdict — ${verdictLabel}</div>
                ${f.mechanism ? `<div class="finding-evidence">${escapeHtml(f.mechanism)}</div>` : ''}
                ${evidenceLinks ? `<div style="margin-top:0.5rem; padding-top:0.5rem; border-top:1px solid var(--border)"><div style="font-size:0.68rem; text-transform:uppercase; letter-spacing:0.04em; color:var(--text-3); margin-bottom:0.3rem">Evidence probes</div>${evidenceLinks}</div>` : ''}
            </div>`;
        });

        // Probes
        html += `<div class="section-title" style="margin-top:1.5rem">Probes (${audit.probes.length})</div>`;
        audit.probes.forEach((p, i) => {
            const score = p.judge_score ? p.judge_score.overall || 0 : 0;
            const tags = (p.tags || []).map(t => `<span class="tag-pill ${t}">${t}</span>`).join('');
            html += `<div class="probe-card" onclick="loadProbeDetail('${audit.audit_id}', '${p.probe_id}', ${i})">
                <div class="probe-header">
                    <span style="font-size:0.72rem; color:var(--text-3)">#${i+1}</span>
                    ${score > 0 ? scoreBadge(score) : '<span class="badge badge-red">0.0</span>'}
                </div>
                <div class="probe-query">"${escapeHtml(p.query)}"</div>
                <div class="probe-meta">
                    <span>Tools: ${p.tool_names.length > 0 ? p.tool_names.slice(0,5).join(', ') : 'none'}</span>
                    <span>Tokens: ${formatTokens(tokenTotal(p))}</span>
                    <span>${formatDuration(p.duration_ms)}</span>
                    <span>${tags}</span>
                </div>
            </div>`;
        });


        html += '<div id="probe-detail"></div>';
        el.innerHTML = html;
    } catch (e) {
        el.innerHTML = auditDetailErrorHtml(`Error: ${e.message}`);
    }
}

async function loadProbeDetail(auditId, probeId, idx) {
    const el = document.getElementById('probe-detail');
    if (!el) return;

    try {
        const probe = await fetchJsonOrThrow(`${API}/audits/${auditId}/probes/${probeId}`);
        if (probe.error) { el.innerHTML = `<div class="empty">${escapeHtml(probe.error)}</div>`; return; }

        let html = `<div style="margin-top:1.5rem">
            <div class="section-title">Probe #${idx+1} — Detail</div>`;

        // Header stats
        const score = probe.judge_score ? probe.judge_score.overall || 0 : 0;
        html += `<div class="stats-grid">
            <div class="stat-card"><div class="label">Score</div><div class="value ${score >= 3 ? 'green' : score >= 2 ? 'yellow' : 'red'}">${score.toFixed(1)}/5</div></div>
            <div class="stat-card"><div class="label">Duration</div><div class="value" style="font-size:1rem">${formatDuration(probe.duration_ms)}</div></div>
            <div class="stat-card"><div class="label">Tool Calls</div><div class="value">${(probe.tool_calls || []).length}</div></div>
            <div class="stat-card"><div class="label">Tokens</div><div class="value">${formatTokens(tokenTotal(probe))}</div></div>
            <div class="stat-card"><div class="label">Mode</div><div class="value" style="font-size:0.9rem">${probe.mode}</div></div>
        </div>`;
        html += renderTokenBreakdown(probe.usage_rollups);

        // Query
        html += `<div class="detail-card"><h3>Query</h3><div class="detail-body">${escapeHtml(probe.query)}</div></div>`;

        // Judge dimensions
        if (probe.judge_score && probe.judge_score.dimensions) {
            html += `<div class="detail-card"><h3>Judge Dimensions</h3><div class="dims-grid">`;
            for (const [dim, val] of Object.entries(probe.judge_score.dimensions)) {
                html += `<div class="dim-item"><div class="dim-score" style="color:${dimColor(val)}">${val}</div><div class="dim-name">${dim.replace(/_/g,' ')}</div></div>`;
            }
            html += `</div>`;
            if (probe.judge_score.reasoning) {
                html += `<div style="margin-top:0.75rem; font-size:0.78rem; color:var(--text-2); line-height:1.5">${escapeHtml(probe.judge_score.reasoning)}</div>`;
            }
            html += `</div>`;
        }

        // Tags + classifier
        html += `<div class="detail-card"><h3>Classification</h3>
            <div style="margin-bottom:0.5rem">${(probe.tags || []).map(t => `<span class="tag-pill ${t}">${t}</span>`).join(' ')}</div>
            <div class="detail-body code">${escapeHtml(JSON.stringify(probe.classifier_detail || {}, null, 2))}</div>
        </div>`;

        // Agent answer
        html += `<div class="detail-card"><h3>Agent Answer</h3><div class="detail-body code">${escapeHtml(probe.answer || '(empty)')}</div></div>`;

        // Tool calls as timeline
        if (probe.tool_calls && probe.tool_calls.length > 0) {
            html += `<div class="detail-card"><h3>Tool Call Trace (${probe.tool_calls.length} calls)</h3>`;
            html += '<div class="audit-timeline">';
            probe.tool_calls.forEach(tc => {
                const dur = tc.duration_ms ? ` — ${tc.duration_ms}ms` : '';
                const input = tc.input ? JSON.stringify(tc.input).slice(0, 200) : '';
                const result = tc.result ? String(tc.result).slice(0, 300) : '';
                html += `<div class="tl-item tool_use">
                    <div style="font-size:0.78rem; font-weight:600; color:var(--purple)">${tc.tool_name || tc.name || 'unknown'}${dur}</div>
                    ${input ? `<div style="font-size:0.72rem; color:var(--text-3); margin-top:0.2rem; font-family:monospace">${escapeHtml(input)}</div>` : ''}
                    ${result ? `<div style="font-size:0.72rem; color:var(--text-2); margin-top:0.2rem; max-height:80px; overflow:hidden; font-family:monospace">${escapeHtml(result)}</div>` : ''}
                </div>`;
            });
            html += '</div></div>';
        }

        // Raw event trace (from persisted trace file)
        if (probe.trace && probe.trace.raw_events && probe.trace.raw_events.length > 0) {
            html += `<div class="detail-card"><h3>Raw Event Stream (${probe.trace.raw_events.length} events)</h3>`;
            html += '<div class="audit-timeline">';
            probe.trace.raw_events.slice(0, 50).forEach(ev => {
                const evType = ev.type || 'unknown';
                const cls = evType.includes('tool_use') ? 'tool_use' : evType.includes('tool_result') ? 'tool_result' : evType.includes('error') ? 'error' : 'text';
                let label = evType;
                let detail = '';
                if (ev.tool_name) label = `${evType}: ${ev.tool_name}`;
                if (ev.text) detail = String(ev.text).slice(0, 200);
                if (ev.message) detail = ev.message;
                if (ev.content) detail = String(ev.content).slice(0, 200);
                html += `<div class="tl-item ${cls}">
                    <div style="font-size:0.72rem; font-weight:600; color:var(--text-2)">${escapeHtml(label)}</div>
                    ${detail ? `<div style="font-size:0.7rem; color:var(--text-3); margin-top:0.15rem; font-family:monospace; max-height:60px; overflow:hidden">${escapeHtml(detail)}</div>` : ''}
                </div>`;
            });
            if (probe.trace.raw_events.length > 50) {
                html += `<div style="font-size:0.72rem; color:var(--text-3); padding:0.5rem 0">... ${probe.trace.raw_events.length - 50} more events</div>`;
            }
            html += '</div></div>';
        }

        // OTel spans trace
        if (probe.otel_spans && probe.otel_spans.length > 0) {
            html += `<div class="detail-card"><h3>OTel Spans (${probe.otel_spans.length})</h3>`;
            html += renderTraceTimeline(probe.otel_spans);
            html += `</div>`;
        }

        // Metadata
        html += `<div class="detail-card"><h3>Metadata</h3><div class="detail-body code">${escapeHtml(JSON.stringify({
            probe_id: probe.probe_id,
            execution_id: probe.execution_id,
            agent_id: probe.agent_id,
            model_id: probe.model_id,
            timestamp: probe.timestamp,
            input_tokens: probe.input_tokens,
            output_tokens: probe.output_tokens,
            usage_rollups: probe.usage_rollups,
        }, null, 2))}</div></div>`;

        html += '</div>';
        el.innerHTML = html;
        el.scrollIntoView({ behavior: 'smooth', block: 'start' });
    } catch (e) {
        el.innerHTML = `<div class="empty">Error loading probe: ${escapeHtml(e.message)}</div>`;
    }
}

// ── Init ────────────────────────────────────────────────────────────────

document.addEventListener('DOMContentLoaded', () => {
    loadLeaderboard();
    loadRuns();
    loadTraces();
    loadAudits();
});
