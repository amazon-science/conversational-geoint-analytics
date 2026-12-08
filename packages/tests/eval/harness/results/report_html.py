"""Render a ``TrendReport`` as one self-contained HTML file.

No external assets: inline CSS, inline SVG charts, and a small inline script
for hover tooltips, so the file opens straight from a CI artifact. Every
string from a run (scenario ids, judge reasoning, tool errors) is untrusted and
goes through ``html.escape``; the tooltip script inserts text with
``textContent`` only.

Colors follow the dataviz reference palette (categorical slots 1-5, validated
light and dark) and its fixed status palette; status is never color alone — each
cell also carries a glyph and its pass count.
"""

import json
from html import escape

from packages.tests.eval.harness.results.report import (
    FAILURE_RESOLVED,
    STATUS_STABLE,
    BrokenToolPass,
    DatasetReport,
    ScenarioCell,
    SweepPoint,
    TrendReport,
)

_W = 340
_H = 190
_PAD_L = 40
_PAD_R_MIN = 40
_LABEL_CHAR_W = 6.2
_PAD_T = 14
_PAD_B = 34

_CSS = """
.viz-root{color-scheme:light;--surface-1:#fcfcfb;--page:#f9f9f7;
--text-primary:#0b0b0b;--text-secondary:#52514e;--muted:#898781;--grid:#e1e0d9;
--axis:#c3c2b7;--ring:rgba(11,11,11,.10);--series-1:#2a78d6;--series-2:#eb6834;
--series-3:#1baf7a;--series-4:#eda100;--series-5:#e87ba4;--good:#0ca30c;
--warning:#fab219;--critical:#d03b3b}
@media (prefers-color-scheme:dark){:root:where(:not([data-theme="light"])) .viz-root{
color-scheme:dark;--surface-1:#1a1a19;--page:#0d0d0d;--text-primary:#f0efec;
--text-secondary:#c3c2b7;--grid:#2c2c2a;--axis:#383835;--ring:rgba(255,255,255,.10);
--series-1:#3987e5;--series-2:#d95926;--series-3:#199e70;--series-4:#c98500;
--series-5:#d55181}}
:root[data-theme="dark"] .viz-root{color-scheme:dark;--surface-1:#1a1a19;
--page:#0d0d0d;--text-primary:#f0efec;--text-secondary:#c3c2b7;--grid:#2c2c2a;
--axis:#383835;--ring:rgba(255,255,255,.10);--series-1:#3987e5;--series-2:#d95926;
--series-3:#199e70;--series-4:#c98500;--series-5:#d55181}
*{box-sizing:border-box}
body{margin:0}
.viz-root{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;
background:var(--page);color:var(--text-primary);padding:24px 32px 64px;
font-size:14px;line-height:1.45;min-height:100vh}
h1{font-size:22px;margin:0 0 4px}h2{font-size:18px;margin:40px 0 4px}
h3{font-size:15px;margin:28px 0 8px}
.sub{color:var(--text-secondary);margin:0 0 12px}
nav a{color:var(--text-secondary);margin-right:16px}
.tiles{display:flex;flex-wrap:wrap;gap:12px;margin:16px 0}
.tile{background:var(--surface-1);border:1px solid var(--ring);border-radius:8px;
padding:10px 14px;min-width:132px}
.tile .v{font-size:22px;font-weight:600}
.tile .k,.tile .d{color:var(--text-secondary);font-size:12px}
.charts{display:flex;flex-wrap:wrap;gap:12px}
.chart{background:var(--surface-1);border:1px solid var(--ring);border-radius:8px;
padding:10px 12px;position:relative}
.chart .t{font-weight:600;font-size:13px}
.legend{display:flex;flex-wrap:wrap;gap:10px;font-size:12px;
color:var(--text-secondary);margin-top:2px}
.legend i{display:inline-block;width:14px;height:2px;vertical-align:middle;
margin-right:4px;border-radius:1px}
svg text{fill:var(--muted);font-size:11px;font-variant-numeric:tabular-nums}
svg .lbl{fill:var(--text-secondary)}
svg .gl{stroke:var(--grid);stroke-width:1}svg .ax{stroke:var(--axis);stroke-width:1}
svg .hit{fill:transparent;cursor:crosshair;outline:none}
svg .xh{stroke:var(--axis);stroke-width:1;visibility:hidden}
.tip{position:absolute;pointer-events:none;background:var(--surface-1);
border:1px solid var(--ring);border-radius:6px;padding:6px 8px;font-size:12px;
box-shadow:0 2px 8px rgba(0,0,0,.12);visibility:hidden;white-space:nowrap;z-index:2}
.tip .h{color:var(--text-secondary);margin-bottom:2px}
.tip .r b{font-variant-numeric:tabular-nums;margin-right:6px}
.tip .r i{display:inline-block;width:10px;height:2px;vertical-align:middle;
margin-right:4px}
table{border-collapse:collapse;background:var(--surface-1);
border:1px solid var(--ring);border-radius:8px;font-size:13px;width:100%}
th,td{text-align:left;padding:6px 10px;border-bottom:1px solid var(--grid);
vertical-align:top}
th{color:var(--text-secondary);font-weight:600;font-size:12px;white-space:nowrap}
td.nw{white-space:nowrap}
td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}
tr:last-child td{border-bottom:none}
.cell{display:inline-block;border-left:4px solid var(--muted);padding-left:6px;
font-variant-numeric:tabular-nums;white-space:nowrap}
.cell.good{border-color:var(--good)}.cell.warning{border-color:var(--warning)}
.cell.critical{border-color:var(--critical)}
.cell small{color:var(--text-secondary)}
.status{font-size:12px;color:var(--text-secondary);white-space:nowrap}
code{font-size:12px}
.msg{font-family:ui-monospace,monospace;font-size:12px;
color:var(--text-secondary);word-break:break-word}
details{margin-top:6px}summary{cursor:pointer;color:var(--text-secondary)}
.why{color:var(--text-secondary);font-size:12px;margin:4px 0 0}
.two{display:grid;grid-template-columns:1fr 1fr;gap:16px}
@media (max-width:1000px){.two{grid-template-columns:1fr}}
.toggle{float:right}
.scroll{overflow-x:auto}
"""

_JS = """
document.querySelectorAll('.chart').forEach(function(chart){
  var tip=chart.querySelector('.tip'),xh=chart.querySelector('.xh');
  function show(e){
    var d=JSON.parse(e.currentTarget.getAttribute('data-tip'));
    tip.replaceChildren();
    var h=document.createElement('div');h.className='h';h.textContent=d.x;
    tip.appendChild(h);
    d.rows.forEach(function(r){
      var row=document.createElement('div');row.className='r';
      var k=document.createElement('i');k.style.background=r.c;
      var v=document.createElement('b');v.textContent=r.v;
      row.appendChild(k);row.appendChild(v);
      row.appendChild(document.createTextNode(r.n));tip.appendChild(row);
    });
    var cx=parseFloat(e.currentTarget.getAttribute('data-cx'));
    xh.setAttribute('x1',cx);xh.setAttribute('x2',cx);
    xh.style.visibility='visible';
    tip.style.left=(cx+20)+'px';tip.style.top='34px';
    tip.style.visibility='visible';
  }
  function hide(){tip.style.visibility='hidden';xh.style.visibility='hidden';}
  chart.querySelectorAll('.hit').forEach(function(h){
    h.addEventListener('pointerenter',show);h.addEventListener('focus',show);
    h.addEventListener('pointerleave',hide);h.addEventListener('blur',hide);
  });
});
document.querySelector('.toggle').addEventListener('click',function(){
  var r=document.documentElement,dark=r.getAttribute('data-theme')==='dark'||
  (!r.getAttribute('data-theme')&&matchMedia('(prefers-color-scheme: dark)').matches);
  r.setAttribute('data-theme',dark?'light':'dark');
});
"""

_STATUS_GLYPH = {"good": "✓", "warning": "◐", "critical": "✗"}


def render_html(report: TrendReport) -> str:
    """Render the report as a standalone HTML document.

    Args:
        report: The built report.

    Returns:
        A complete HTML document.
    """
    nav = " ".join(
        f'<a href="#ds-{_e(d.dataset)}">{_e(d.dataset)}</a>' for d in report.datasets
    )
    body = "".join(_dataset_section(d) for d in report.datasets) or (
        "<p>No exported runs found.</p>"
    )
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>Fangorn eval trend report</title><style>{_CSS}</style></head>"
        '<body><div class="viz-root">'
        '<button class="toggle" type="button">Toggle theme</button>'
        "<h1>Eval trend report</h1>"
        f'<p class="sub">Generated {_e(report.generated_at)} · '
        "scheduled sweeps on integ</p>"
        f"<nav>{nav}</nav>{body}</div><script>{_JS}</script></body></html>"
    )


def _dataset_section(d: DatasetReport) -> str:
    latest = d.sweeps[-1]
    previous = d.sweeps[-2] if len(d.sweeps) > 1 else None
    labels = [s.label for s in d.sweeps]
    dims = sorted(latest.dimensions)
    dim_chart = _line_chart(
        "Judge dimensions (1–5)",
        labels,
        [
            (name, [s.dimensions.get(name) for s in d.sweeps], i + 1)
            for i, name in enumerate(dims[:5])
        ],
        y_min=1,
        y_max=5,
        fmt="{:.2f}",
    )
    charts = (
        _line_chart(
            "Pass rate",
            labels,
            [("pass rate", [s.pass_rate * 100 for s in d.sweeps], 1)],
            y_min=0,
            y_max=100,
            fmt="{:.0f}%",
        )
        + _line_chart(
            "Mean score (1–5)",
            labels,
            [("mean score", [s.mean_score for s in d.sweeps], 1)],
            y_min=1,
            y_max=5,
            fmt="{:.2f}",
        )
        + _line_chart(
            "Passed on a broken tool",
            labels,
            [("scenario runs", [float(s.broken_tool_passes) for s in d.sweeps], 1)],
            y_min=0,
            y_max=None,
            fmt="{:.0f}",
        )
        + dim_chart
    )
    return (
        f'<section id="ds-{_e(d.dataset)}"><h2>{_e(d.dataset)}</h2>'
        f'<p class="sub">{_e(d.model_name)} · {len(d.sweeps)} sweep(s) · latest '
        f"{_e(latest.timestamp[:16].replace('T', ' '))} at "
        f"<code>{_e(latest.git_sha[:8])}</code> · {latest.results} scenario runs</p>"
        f"{_tiles(latest, previous)}<div class='charts'>{charts}</div>"
        f"<h3>Sweeps</h3>{_sweep_table(d.sweeps, dims)}"
        f"<h3>Scenarios</h3>{_scenario_table(d)}"
        f"<h3>Passed on a broken tool (latest sweep)</h3>{_broken_table(d)}"
        f"<h3>Tool failures</h3>{_failure_table(d)}"
        "<div class='two'>"
        f"<div><h3>Slowest scenarios (latest)</h3>{_slowest_table(d)}</div>"
        f"<div><h3>Context added by tool (latest, est. tokens)</h3>"
        f"{_context_table(d)}</div></div></section>"
    )


def _tiles(latest: SweepPoint, previous: SweepPoint | None) -> str:
    def tile(key: str, value: str, now: float, then: float | None, unit: str) -> str:
        delta = ""
        if then is not None:
            diff = now - then
            arrow = "▲" if diff > 0 else "▼" if diff < 0 else "="
            delta = f'<div class="d">{arrow} {_num(abs(diff), unit)}{_e(unit)} vs prev</div>'
        return (
            f'<div class="tile"><div class="v">{_e(value)}</div>'
            f'<div class="k">{_e(key)}</div>{delta}</div>'
        )

    p = previous
    return (
        '<div class="tiles">'
        + tile(
            "pass rate",
            f"{latest.pass_rate:.0%}",
            latest.pass_rate * 100,
            p.pass_rate * 100 if p else None,
            " pts",
        )
        + tile(
            "mean score",
            f"{latest.mean_score:.2f}",
            latest.mean_score,
            p.mean_score if p else None,
            "",
        )
        + tile(
            "passed on a broken tool",
            str(latest.broken_tool_passes),
            latest.broken_tool_passes,
            p.broken_tool_passes if p else None,
            "",
        )
        + tile(
            "runs w/ gating failure",
            str(latest.gating_tool_failure_runs),
            latest.gating_tool_failure_runs,
            p.gating_tool_failure_runs if p else None,
            "",
        )
        + tile(
            "invented tool calls",
            str(latest.unknown_tool_calls),
            latest.unknown_tool_calls,
            p.unknown_tool_calls if p else None,
            "",
        )
        + tile(
            "p95 duration",
            f"{latest.p95_duration_s:.0f}s",
            latest.p95_duration_s,
            p.p95_duration_s if p else None,
            "s",
        )
        + tile(
            "est. cost",
            f"${latest.total_cost_usd:,.0f}",
            latest.total_cost_usd,
            p.total_cost_usd if p else None,
            "",
        )
        + "</div>"
    )


def _num(value: float, unit: str) -> str:
    """Integers and point/second deltas without decimals; scores to 2 places."""
    if unit in (" pts", "s") or float(value).is_integer():
        return f"{value:.0f}"
    return f"{value:.2f}"


def _line_chart(
    title: str,
    labels: list[str],
    series: list[tuple[str, list[float | None], int]],
    *,
    y_min: float,
    y_max: float | None,
    fmt: str,
) -> str:
    """An SVG line chart with crosshair tooltip, legend and endpoint labels."""
    values = [v for _, vs, _ in series for v in vs if v is not None]
    longest = max(
        (len(f"{fmt.format(vs[-1])} {name}") for name, vs, _ in series if vs), default=0
    )
    pad_r = max(_PAD_R_MIN, int(longest * _LABEL_CHAR_W) + 14)
    width = _W + pad_r
    top = y_max if y_max is not None else max(4.0, max(values, default=0) * 1.15)
    plot_w = _W - _PAD_L
    plot_h = _H - _PAD_T - _PAD_B
    n = len(labels)

    def x(i: int) -> float:
        return _PAD_L + (plot_w / 2 if n == 1 else plot_w * i / (n - 1))

    def y(v: float) -> float:
        return _PAD_T + plot_h * (1 - (v - y_min) / ((top - y_min) or 1))

    parts = []
    for tick in _ticks(y_min, top):
        parts.append(
            f'<line class="gl" x1="{_PAD_L}" x2="{_PAD_L + plot_w}" '
            f'y1="{y(tick):.1f}" y2="{y(tick):.1f}"/>'
            f'<text x="{_PAD_L - 6}" y="{y(tick) + 4:.1f}" text-anchor="end">'
            f"{_e(fmt.format(tick))}</text>"
        )
    parts.append(
        f'<line class="ax" x1="{_PAD_L}" x2="{_PAD_L + plot_w}" '
        f'y1="{_PAD_T + plot_h}" y2="{_PAD_T + plot_h}"/>'
    )
    step = max(1, (n + 3) // 4)
    for i, label in enumerate(labels):
        if i % step == 0 or i == n - 1:
            parts.append(
                f'<text x="{x(i):.1f}" y="{_H - 14}" text-anchor="middle">'
                f"{_e(label.split(' ')[0])}</text>"
                f'<text x="{x(i):.1f}" y="{_H - 2}" text-anchor="middle">'
                f"{_e(label.split(' ')[-1])}</text>"
            )
    parts.append(
        f'<line class="xh" x1="0" x2="0" y1="{_PAD_T}" y2="{_PAD_T + plot_h}"/>'
    )

    end_labels: list[tuple[float, str, str]] = []
    for name, vs, slot in series:
        color = f"var(--series-{slot})"
        points = [(x(i), y(v)) for i, v in enumerate(vs) if v is not None]
        if len(points) > 1:
            path = " ".join(f"{px:.1f},{py:.1f}" for px, py in points)
            parts.append(
                f'<polyline points="{path}" fill="none" stroke="{color}" '
                'stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>'
            )
        for px, py in points:
            parts.append(
                f'<circle cx="{px:.1f}" cy="{py:.1f}" r="4" fill="{color}" '
                'stroke="var(--surface-1)" stroke-width="2"/>'
            )
        last = next((v for v in reversed(vs) if v is not None), None)
        if last is not None:
            end_labels.append((y(last), f"{fmt.format(last)} {name}", color))
    parts.extend(_end_labels(end_labels, _PAD_L + plot_w + 8))

    col_w = plot_w / max(1, n - 1) if n > 1 else plot_w
    for i, label in enumerate(labels):
        rows = [
            {"c": f"var(--series-{slot})", "v": fmt.format(vs[i]), "n": name}
            for name, vs, slot in series
            if vs[i] is not None
        ]
        tip = _e(json.dumps({"x": label, "rows": rows}))
        parts.append(
            f'<rect class="hit" tabindex="0" x="{max(_PAD_L, x(i) - col_w / 2):.1f}" '
            f'y="{_PAD_T}" width="{col_w:.1f}" height="{plot_h}" '
            f'data-cx="{x(i) + 12:.1f}" data-tip="{tip}"/>'
        )

    legend = ""
    if len(series) > 1:
        legend = (
            '<div class="legend">'
            + "".join(
                f'<span><i style="background:var(--series-{slot})"></i>{_e(name)}</span>'
                for name, _, slot in series
            )
            + "</div>"
        )
    return (
        f'<div class="chart"><div class="t">{_e(title)}</div>{legend}'
        f'<svg width="{width}" height="{_H}" role="img" aria-label="{_e(title)}">'
        f'{"".join(parts)}</svg><div class="tip"></div></div>'
    )


def _end_labels(labels: list[tuple[float, str, str]], x: float) -> list[str]:
    """Endpoint labels nudged apart vertically so close series don't collide."""
    placed: list[str] = []
    last_y = -1e9
    for y_pos, text, _ in sorted(labels):
        y_pos = max(y_pos, last_y + 12)
        last_y = y_pos
        placed.append(
            f'<text class="lbl" x="{x:.1f}" y="{y_pos + 4:.1f}">{_e(text)}</text>'
        )
    return placed


def _ticks(low: float, high: float) -> list[float]:
    span = high - low
    step = next(s for s in (0.5, 1, 2, 5, 10, 20, 25, 50, 100) if span / s <= 5)
    start = low if low % step == 0 else low + step - low % step
    ticks = []
    t = start
    while t <= high + 1e-9:
        ticks.append(t)
        t += step
    return ticks


def _sweep_table(sweeps: list[SweepPoint], dims: list[str]) -> str:
    head = "".join(
        f'<th class="n">{_e(h)}</th>'
        for h in (
            "pass",
            "score",
            *dims,
            "broken-tool passes",
            "gating runs",
            "recovered",
            "invented",
            "thrash",
            "timed out",
            "p50",
            "p95",
            "tokens",
            "cost",
        )
    )
    rows = []
    for s in reversed(sweeps):
        cells = [
            f"{s.pass_rate:.0%}",
            f"{s.mean_score:.2f}",
            *(f"{s.dimensions.get(dim, 0):.2f}" for dim in dims),
            str(s.broken_tool_passes),
            str(s.gating_tool_failure_runs),
            str(s.recovered_tool_failures),
            str(s.unknown_tool_calls),
            str(s.thrash_runs),
            str(s.timed_out_runs),
            f"{s.p50_duration_s:.0f}s",
            f"{s.p95_duration_s:.0f}s",
            f"{s.total_tokens:,}",
            f"${s.total_cost_usd:,.2f}",
        ]
        rows.append(
            f"<tr><td class='nw'>{_e(s.timestamp[:16].replace('T', ' '))}</td>"
            f"<td><code>{_e(s.git_sha[:8])}</code></td>"
            + "".join(f'<td class="n">{_e(c)}</td>' for c in cells)
            + "</tr>"
        )
    return (
        f"<div class='scroll'><table><thead><tr><th>run</th><th>sha</th>{head}"
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
    )


def _cell_html(cell: ScenarioCell | None) -> str:
    if cell is None:
        return '<span class="status">–</span>'
    level = (
        "good"
        if cell.passes == cell.runs
        else "critical"
        if cell.passes == 0
        else "warning"
    )
    return (
        f'<span class="cell {level}">{_STATUS_GLYPH[level]} {cell.passes}/{cell.runs}'
        f" <small>{cell.mean_score:.1f}</small></span>"
    )


def _scenario_table(d: DatasetReport) -> str:
    labels = [s.label for s in d.sweeps]
    head = "".join(f"<th>{_e(label)}</th>" for label in labels)

    def row(r) -> str:
        latest = r.cells[-1]
        why = ""
        if latest is not None and latest.reasoning and r.status != STATUS_STABLE:
            items = "".join(
                f'<p class="why">run {i}: {_e(text)}</p>'
                for i, text in enumerate(latest.reasoning)
            )
            classes = ", ".join(latest.failure_classes)
            why = (
                f"<details><summary>judge reasoning (latest)"
                f"{' · ' + _e(classes) if classes else ''}</summary>{items}</details>"
            )
        return (
            f"<tr><td><code>{_e(r.scenario_id)}</code>{why}</td>"
            f'<td class="status">{_e(r.status)}</td>'
            + "".join(f"<td>{_cell_html(c)}</td>" for c in r.cells)
            + "</tr>"
        )

    attention = [r for r in d.scenarios if r.status != STATUS_STABLE]
    stable = [r for r in d.scenarios if r.status == STATUS_STABLE]
    table_head = f"<thead><tr><th>scenario</th><th>status</th>{head}</tr></thead>"
    out = (
        f"<table>{table_head}<tbody>{''.join(row(r) for r in attention)}</tbody></table>"
        if attention
        else "<p>No scenario changed or failed.</p>"
    )
    if stable:
        out += (
            f"<details><summary>{len(stable)} stable scenario(s), passing every run"
            f"</summary><table>{table_head}<tbody>"
            f"{''.join(row(r) for r in stable)}</tbody></table></details>"
        )
    return out


def _broken_table(d: DatasetReport) -> str:
    if not d.broken_tool_passes:
        return "<p>None.</p>"
    grouped: dict[str, list[BrokenToolPass]] = {}
    for p in d.broken_tool_passes:
        grouped.setdefault(p.scenario_id, []).append(p)

    def row(scenario_id: str, passes: list[BrokenToolPass]) -> str:
        tools = sorted({t for p in passes for t in p.tools})
        score = sum(p.score for p in passes) / len(passes)
        first, rest = passes[0], passes[1:]
        more = (
            "<details><summary>other runs</summary>"
            + "".join(
                f'<p class="why">run {p.run_index}: {_e(p.reasoning)}</p>' for p in rest
            )
            + "</details>"
            if rest
            else ""
        )
        return (
            f"<tr><td><code>{_e(scenario_id)}</code></td>"
            f'<td class="n">{len(passes)}</td><td class="n">{score:.1f}</td>'
            f"<td>{_e(', '.join(tools))}</td>"
            f'<td><p class="why">run {first.run_index}: {_e(first.reasoning)}</p>'
            f"{more}</td></tr>"
        )

    rows = "".join(row(s, ps) for s, ps in grouped.items())
    return (
        '<p class="sub">Scored as a pass, but a platform tool (INFRA/CODE) failed '
        "and never recovered — the answer came from somewhere else.</p>"
        "<table><thead><tr><th>scenario</th><th class='n'>runs</th>"
        "<th class='n'>score</th><th>broken tool</th><th>judge reasoning</th>"
        f"</tr></thead><tbody>{rows}</tbody></table>"
    )


def _failure_table(d: DatasetReport) -> str:
    labels = [s.label.split(" ")[0] for s in d.sweeps]
    head = "".join(f'<th class="n">{_e(label)}</th>' for label in labels)

    def row(f) -> str:
        tool = f.tool
        message = f"{f.message}: {', '.join(f.examples)}" if f.examples else f.message
        recovered = (
            f"<small> · {f.latest_recovered} recovered</small>"
            if f.latest_recovered
            else ""
        )
        scenarios = ", ".join(f.scenarios[:4]) + (
            f" +{len(f.scenarios) - 4}" if len(f.scenarios) > 4 else ""
        )
        return (
            f"<tr><td><code>{_e(tool)}</code>"
            f'<div class="msg">{_e(message)}</div>'
            f'<div class="why">{_e(scenarios)}</div></td>'
            f'<td class="status">{_e(f.failure_class)}</td>'
            f'<td class="status">{_e(f.status)}{recovered}</td>'
            + "".join(f'<td class="n">{c or ""}</td>' for c in f.counts)
            + "</tr>"
        )

    active = [f for f in d.failures if f.status != FAILURE_RESOLVED]
    resolved = [f for f in d.failures if f.status == FAILURE_RESOLVED]
    table_head = (
        f"<thead><tr><th>tool · message · scenarios</th><th>class</th>"
        f"<th>status</th>{head}</tr></thead>"
    )
    out = (
        f"<table>{table_head}<tbody>{''.join(row(f) for f in active)}</tbody></table>"
        if active
        else "<p>No tool failures in the latest sweep.</p>"
    )
    if resolved:
        out += (
            f"<details><summary>{len(resolved)} resolved (seen before, not in the "
            f"latest sweep)</summary><table>{table_head}<tbody>"
            f"{''.join(row(f) for f in resolved)}</tbody></table></details>"
        )
    return out


def _slowest_table(d: DatasetReport) -> str:
    rows = "".join(
        f"<tr><td><code>{_e(c.scenario_id)}</code></td>"
        f'<td class="n">{c.mean_duration_s:.0f}s</td>'
        f'<td class="n">{c.mean_tokens:,.0f}</td>'
        f'<td class="n">{c.max_tool_calls}</td></tr>'
        for c in d.slowest
    )
    return (
        "<table><thead><tr><th>scenario</th><th class='n'>mean time</th>"
        "<th class='n'>mean tokens</th><th class='n'>max tool calls</th></tr>"
        f"</thead><tbody>{rows}</tbody></table>"
    )


def _context_table(d: DatasetReport) -> str:
    rows = "".join(
        f"<tr><td><code>{_e(tool)}</code></td><td class='n'>{tokens:,}</td></tr>"
        for tool, tokens in d.context_by_tool.items()
    )
    return (
        "<table><thead><tr><th>tool</th><th class='n'>tokens</th></tr></thead>"
        f"<tbody>{rows}</tbody></table>"
    )


def _e(value: object) -> str:
    return escape(str(value), quote=True)
