"""Draw the B9 load-test graph as a static SVG (stdlib only, no matplotlib needed).

    python3 scripts/plot_load.py evidence/final/b9_load.jsonl evidence/final/b9_load.svg

Left panel: throughput (requests/s) per concurrency level.
Right panel: median and p95 latency (ms) per level. Values come from the JSONL lines
printed by scripts/load_transfers.py; nothing is invented or smoothed.
"""
import json
import sys

rows = [json.loads(line) for line in open(sys.argv[1]) if line.strip()]
rows.sort(key=lambda r: r["concurrency"])
out = sys.argv[2] if len(sys.argv) > 2 else "b9_load.svg"

INK, MUTED, GRID, S1, S2 = "#191919", "#666666", "#e6e6e6", "#257de0", "#f47230"
W, H, PW, PH, TOP, LEFT = 880, 380, 330, 240, 70, 70


def nice_max(v):
    for step in (1, 2, 2.5, 5, 10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000, 5000):
        if v <= step * 5:
            return step * 5, step
    return v * 1.2, v / 5


def panel(x0, title, unit, series):
    parts = [f'<text x="{x0}" y="{TOP - 30}" font-size="15" font-weight="600" fill="{INK}">'
             f'{title}</text>']
    top = max(v for _, _, vals in series for v in vals) or 1
    ymax, step = nice_max(top)
    tick = 0
    while tick <= ymax + 1e-9:
        y = TOP + PH - tick / ymax * PH
        parts.append(f'<line x1="{x0}" x2="{x0 + PW}" y1="{y:.1f}" y2="{y:.1f}" '
                     f'stroke="{GRID}" stroke-width="1"/>')
        parts.append(f'<text x="{x0 - 8}" y="{y + 4:.1f}" font-size="11" fill="{MUTED}" '
                     f'text-anchor="end">{tick:g}</text>')
        tick += step
    parts.append(f'<text x="{x0 - 50}" y="{TOP + PH / 2}" font-size="11" fill="{MUTED}" '
                 f'transform="rotate(-90 {x0 - 50} {TOP + PH / 2})" text-anchor="middle">'
                 f'{unit}</text>')
    groups, n = len(rows), len(series)
    gw = PW / groups
    bw = min(34, (gw - 24) / n)
    for gi, r in enumerate(rows):
        cx = x0 + gw * gi + gw / 2
        parts.append(f'<text x="{cx:.1f}" y="{TOP + PH + 18}" font-size="12" fill="{INK}" '
                     f'text-anchor="middle">{r["concurrency"]} client'
                     f'{"s" if r["concurrency"] > 1 else ""}</text>')
        for si, (name, color, vals) in enumerate(series):
            v = vals[gi]
            h = max(1.0, v / ymax * PH)
            x = cx - (n * bw + (n - 1) * 2) / 2 + si * (bw + 2)
            y = TOP + PH - h
            r_ = min(4, bw / 2, h)
            parts.append(f'<path d="M{x:.1f},{TOP + PH} V{y + r_:.1f} Q{x:.1f},{y:.1f} '
                         f'{x + r_:.1f},{y:.1f} H{x + bw - r_:.1f} Q{x + bw:.1f},{y:.1f} '
                         f'{x + bw:.1f},{y + r_:.1f} V{TOP + PH} Z" fill="{color}">'
                         f'<title>{name}, {r["concurrency"]} clients: {v:g} {unit}</title></path>')
            parts.append(f'<text x="{x + bw / 2:.1f}" y="{y - 5:.1f}" font-size="11" '
                         f'fill="{INK}" text-anchor="middle">{v:g}</text>')
    parts.append(f'<line x1="{x0}" x2="{x0 + PW}" y1="{TOP + PH}" y2="{TOP + PH}" '
                 f'stroke="{MUTED}" stroke-width="1"/>')
    if n > 1:
        lx = x0 + PW - 150
        for si, (name, color, _) in enumerate(series):
            parts.append(f'<rect x="{lx + si * 80}" y="{TOP - 24}" width="10" height="10" '
                         f'rx="2" fill="{color}"/><text x="{lx + si * 80 + 15}" y="{TOP - 15}" '
                         f'font-size="12" fill="{INK}">{name}</text>')
    return "\n".join(parts)


reqs = sorted({r["requests"] for r in rows})
errors = sum(r["errors"] for r in rows)
svg = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" '
       f'viewBox="0 0 {W} {H}" font-family="Helvetica, Arial, sans-serif">',
       f'<rect width="{W}" height="{H}" fill="#ffffff"/>',
       panel(LEFT, "Throughput", "requests / s",
             [("req/s", S1, [r["requests_per_second"] for r in rows])]),
       panel(LEFT + PW + 110, "Latency", "ms",
             [("median", S1, [r["median_ms"] for r in rows]),
              ("p95", S2, [r["p95_ms"] for r in rows])]),
       f'<text x="{LEFT}" y="{H - 14}" font-size="11" fill="{MUTED}">'
       f'POST /transfers, {"/".join(map(str, reqs))} requests per level, 1.00 per transfer, '
       f'unique idempotency keys; errors across all levels: {errors}. '
       f'Source: {sys.argv[1]}</text>',
       "</svg>"]
open(out, "w").write("\n".join(svg))
print(f"wrote {out}")
