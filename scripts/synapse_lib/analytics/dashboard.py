"""Local HTML dashboard: self-contained (inline CSS and SVG, no scripts, no CDN),
light/dark aware, accessible (each chart has an aria-label summary) and following
the design rules: takeaway titles, bars from zero, sorted bars, one accent color,
direct value labels. Every number shows the curated dataset version behind it.
"""

from __future__ import annotations

from datetime import datetime, timezone
from html import escape
from typing import Any

from scripts.synapse_lib.analytics.kpis import format_value


LABEL_CHARS = 30  # longest category name drawn beside a bar


def _bar_labels(names: list[str]) -> list[str]:
    """Names that fit beside the bars: 'group: action' keeps the group, the others are cut at the end."""
    if max(map(len, names)) > LABEL_CHARS:
        names = [name.split(": ", 1)[0] for name in names]
    return [name if len(name) <= LABEL_CHARS else name[: LABEL_CHARS - 3].rstrip() + "..." for name in names]


def _bar_chart(series: list[tuple[str, float]], unit: str, style: dict[str, str], horizontal: bool) -> str:
    if not series:
        return "<p class='empty'>Sem dados</p>"
    peak = max(value for _, value in series) or 1.0
    width, row_h = 520, 36
    if horizontal:
        labels = _bar_labels([label for label, _ in series])
        label_w = max(110, 20 + 8 * max(map(len, labels)))
        height = row_h * len(series) + 10
        parts = []
        for index, (label, value) in enumerate(series):
            y = 5 + index * row_h
            bar = (width - label_w - 120) * value / peak
            color = style["accent"] if index == 0 else style["neutral"]
            parts.append(
                f"<text x='{label_w - 8}' y='{y + 22}' text-anchor='end' class='axis'><title>{escape(label)}</title>{escape(labels[index])}</text>"
                f"<rect x='{label_w}' y='{y + 4}' width='{bar:.1f}' height='{row_h - 10}' fill='{color}' rx='2'/>"
                f"<text x='{label_w + bar + 6:.1f}' y='{y + 22}' class='value'>{escape(format_value(value, unit))}</text>"
            )
        return f"<svg viewBox='0 0 {width} {height}' width='100%'>{''.join(parts)}</svg>"
    height, base, col_w = 280, 236, max(12, (width - 40) // max(1, len(series)) - 10)
    parts = []
    for index, (label, value) in enumerate(series):
        x = 20 + index * (col_w + 10)
        h = (base - 30) * value / peak
        color = style["accent"] if index == 0 else style["neutral"]
        parts.append(
            f"<rect x='{x}' y='{base - h:.1f}' width='{col_w}' height='{h:.1f}' fill='{color}' rx='2'/>"
            f"<text x='{x + col_w / 2:.1f}' y='{base - h - 6:.1f}' text-anchor='middle' class='value'>{escape(format_value(value, unit))}</text>"
            f"<text x='{x + col_w / 2:.1f}' y='{base + 16}' text-anchor='middle' class='axis'>{escape(label)}</text>"
        )
    return f"<svg viewBox='0 0 {width} {height}' width='100%'>{''.join(parts)}</svg>"


def _period_labels(xs: list[float], names: list[str], y: float) -> str:
    """Period names without overlap: the last one always, the others as they fit."""
    kept, limit = [], float("inf")
    for x, name in zip(reversed(xs), reversed(names)):
        if x + 5 * len(name) <= limit:
            kept.append(f"<text x='{x:.1f}' y='{y}' text-anchor='middle' class='axis'>{escape(name)}</text>")
            limit = x - 5 * len(name) - 6
    return "".join(reversed(kept))


def _line_chart(series: list[tuple[str, float]], unit: str, style: dict[str, str], forecast: list[tuple[str, float, float, float]] | None = None) -> str:
    if not series:
        return "<p class='empty'>Sem dados</p>"
    ahead = forecast or []
    width, height, pad = 520, 260, 44
    low = min([v for _, v in series] + [f[2] for f in ahead])
    high = max([v for _, v in series] + [f[3] for f in ahead])
    span = (high - low) or 1.0
    names = [name for name, _ in series] + [f[0] for f in ahead]
    step = (width - 2 * pad) / max(1, len(names) - 1)
    xs = [pad + i * step for i in range(len(names))]

    def at(value: float) -> float:
        return height - pad - (value - low) / span * (height - 2 * pad)

    path = " ".join(f"{x:.1f},{at(v):.1f}" for x, (_, v) in zip(xs, series))
    last_x, last_y = xs[len(series) - 1], at(series[-1][1])
    ahead_svg = ""
    if ahead:
        future = xs[len(series):]
        upper = [(last_x, last_y), *((x, at(f[3])) for x, f in zip(future, ahead))]
        lower = [(x, at(f[2])) for x, f in zip(future, ahead)]
        band = " ".join(f"{x:.1f},{y:.1f}" for x, y in [*upper, *reversed(lower)])
        dashed = " ".join(f"{x:.1f},{y:.1f}" for x, y in [(last_x, last_y), *((x, at(f[1])) for x, f in zip(future, ahead))])
        ahead_svg = (f"<polygon points='{band}' fill='{style['accent']}' fill-opacity='0.18'/>"
                     f"<polyline points='{dashed}' fill='none' stroke='{style['accent']}' stroke-width='3' stroke-dasharray='6 5'/>")
        last_x, last_y, shown = future[-1], at(ahead[-1][1]), ahead[-1][1]
        value_y = at(max(f[3] for f in ahead)) - 8
    else:
        shown, value_y = series[-1][1], min(at(v) for _, v in series[-3:]) - 10  # above the end of the line, never across it
    return (
        f"<svg viewBox='0 0 {width} {height}' width='100%'>{ahead_svg}<polyline points='{path}' fill='none' stroke='{style['accent']}' stroke-width='3'/>"
        f"<circle cx='{last_x:.1f}' cy='{last_y:.1f}' r='4' fill='{style['accent']}'/>"
        f"<text x='{min(last_x + 30, width - 4):.1f}' y='{max(value_y, 16):.1f}' text-anchor='end' class='value'>{escape(format_value(shown, unit))}</text>"
        f"{_period_labels(xs, names, height - 12)}</svg>"
    )


def _warning(note: str | None) -> str:
    return f"<p class='warnings'>{escape(note)}</p>" if note else ""


def _check_chart(series: list[tuple[str, float]], unit: str, style: dict[str, str], announced: list[tuple[str, float, float, float]]) -> str:
    """One column per closed period: the announced range, a dash where the forecast was and a dot where sales ended."""
    planned = {f[0]: f for f in announced}
    points = [(name, value, planned[name]) for name, value in series if name in planned]
    if not points:
        return "<p class='empty'>Sem dados</p>"
    width, height, pad = 520, 260, 44
    low, high = min(min(v, f[2]) for _, v, f in points), max(max(v, f[3]) for _, v, f in points)
    span, step = (high - low) or 1.0, (width - 2 * pad) / len(points)
    xs = [pad + (i + 0.5) * step for i in range(len(points))]
    half = min(18.0, step / 3)

    def at(value: float) -> float:
        return height - pad - (value - low) / span * (height - 2 * pad)

    marks = "".join(
        f"<rect x='{x - half:.1f}' y='{at(f[3]):.1f}' width='{2 * half:.1f}' height='{max(at(f[2]) - at(f[3]), 1):.1f}' fill='{style['accent']}' fill-opacity='0.18' rx='2'/>"
        f"<line x1='{x - half:.1f}' x2='{x + half:.1f}' y1='{at(f[1]):.1f}' y2='{at(f[1]):.1f}' stroke='{style['accent']}' stroke-width='3' stroke-dasharray='6 5'/>"
        f"<circle cx='{x:.1f}' cy='{at(v):.1f}' r='5' fill='{style['accent'] if f[2] <= v <= f[3] else '#b45309'}'/>"
        for x, (_, v, f) in zip(xs, points))
    top = min(at(points[-1][1]), at(points[-1][2][3])) - 10
    return (f"<svg viewBox='0 0 {width} {height}' width='100%'>{marks}"
            f"<text x='{min(xs[-1] + 40, width - 4):.1f}' y='{max(top, 16):.1f}' text-anchor='end' class='value'>{escape(format_value(points[-1][1], unit))}</text>"
            f"{_period_labels(xs, [name for name, _, _ in points], height - 12)}</svg>")


def render_dashboard(spec: dict[str, Any], kpis: list[dict[str, Any]], charts: list[dict[str, Any]], style: dict[str, str], issues: list[dict[str, str]]) -> str:
    tiles = "".join(
        f"<div class='tile'><div class='label'>{escape(k['title'])}</div><div class='kpi'>{escape(format_value(k['value'], k['format']))}</div>"
        f"<div class='meta'>{'validado na fonte' if k['reconciled'] else 'NAO reconciliado'} - {escape(k['dataset'])}@{escape(k['version'])}</div>{_warning(k.get('note'))}</div>"
        for k in kpis
    )
    blocks = []
    for chart in charts:
        unit = chart["spec"].get("unit", "number")
        kind = chart["spec"]["type"]
        ahead = chart.get("forecast") or []
        check = bool(chart["spec"].get("check"))
        svg = _check_chart(chart["series"], unit, style, ahead) if check else _line_chart(chart["series"], unit, style, ahead) if kind == "line" else _bar_chart(chart["series"], unit, style, horizontal=kind == "bar")
        summary = "; ".join(f"{label}: {format_value(value, unit)}" for label, value in chart["series"][-12:])
        legend = ""
        if ahead:
            summary += "; previsto: " + "; ".join(f"{p}: {format_value(v, unit)} (de {format_value(lo, unit)} a {format_value(hi, unit)})" for p, v, lo, hi in ahead)
            legend = ("<p class='meta'>Ponto: vendido (laranja quando saiu da faixa). Traco: previsto. Area clara: faixa provavel.</p>" if check else
                      "<p class='meta'>Linha cheia: realizado. Tracejada: previsto. Area clara: faixa provavel, cerca de 8 em cada 10 casos.</p>")
        blocks.append(
            f"<section class='chart'><h2>{escape(chart['spec']['title'])}</h2>"
            f"<div role='img' aria-label='{escape(summary, quote=True)}'>{svg}</div>{legend}{_warning(chart.get('note'))}"
            f"<p class='meta'>Fonte: {escape(chart['dataset'])}@{escape(chart['version'])}</p></section>"
        )
    warnings = "".join(f"<li>{escape(item['chart'])}: {escape(item['code'])} - {escape(item['detail'])}</li>" for item in issues)
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return f"""<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(spec.get('title', 'Dashboard'))}</title>
<style>
:root {{ --bg: {style['background']}; --text: {style['text']}; --muted: {style['muted']}; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg: {style['dark_background']}; --text: {style['dark_text']}; --muted: #94a3b8; }} }}
body {{ margin: 0; padding: 24px 16px; background: var(--bg); color: var(--text); font-family: {style['font']}; }}
main {{ max-width: 1100px; margin: 0 auto; }}
h1 {{ font-size: 1.6rem; margin: 0 0 4px; }} h2 {{ font-size: 1.05rem; margin: 0 0 8px; }}
.subtitle, .meta, .axis {{ color: var(--muted); fill: var(--muted); font-size: 0.8rem; }}
.value {{ fill: var(--text); font-size: 0.8rem; font-weight: 600; }}
svg .axis, svg .value {{ font-size: 16px; }}
.tiles {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 12px; margin: 20px 0; }}
.tile, .chart {{ min-width: 0; overflow-wrap: anywhere; border: 1px solid color-mix(in srgb, var(--muted) 30%, transparent); border-radius: 8px; padding: 14px; }}
.kpi {{ font-size: 1.7rem; font-weight: 700; margin: 4px 0; }} .label {{ color: var(--muted); font-size: 0.85rem; }}
.charts {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 16px; }}
.warnings {{ color: #b45309; font-size: 0.85rem; }}
</style></head>
<body><main>
<h1>{escape(spec.get('title', 'Dashboard'))}</h1><p class="subtitle">{escape(spec.get('subtitle', ''))}</p>
<div class="tiles">{tiles}</div>
<div class="charts">{''.join(blocks)}</div>
{f'<ul class="warnings">{warnings}</ul>' if warnings else ''}
<p class="meta">Gerado em {generated} a partir de datasets/curated (somente leitura). Sem dados pessoais: colunas sensiveis chegam mascaradas.</p>
</main></body></html>
"""
