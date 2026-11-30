"""Parking rules drawn along the street: each sign is attached to the nearest block (Géobase
segment) on the side of the street where it stands, so the map can colour the curb it governs.

site/map/parkseg.json: {"s": [[mask, side, [text indices], [x0, y0, x1, y1, ...]], ...]}
x = lon*1e5 + 7,400,000 and y = lat*1e5 - 4,500,000, as in parking.json and walk.json.
side is +1 when the signs are to the left of the segment's direction, -1 to the right.
"""
from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path

from .walk import KX, KY, Network


def build(geobase: Path, site_map: Path, max_m: float = 22.0) -> dict:
    net = Network(geobase)
    park = json.loads((site_map / "parking.json").read_text())
    cell = 60.0
    grid: dict[tuple[int, int], list[tuple[int, int]]] = defaultdict(list)
    P = []
    for si, (_, _, pts, _, _) in enumerate(net.segs):
        xy = [(x * KX, y * KY) for x, y in pts]
        P.append(xy)
        for k in range(len(xy) - 1):
            (x1, y1), (x2, y2) = xy[k], xy[k + 1]
            for cx in range(int(min(x1, x2) // cell), int(max(x1, x2) // cell) + 1):
                for cy in range(int(min(y1, y2) // cell), int(max(y1, y2) // cell) + 1):
                    grid[(cx, cy)].append((si, k))
    agg: dict[tuple[int, int], list] = {}
    f = park["flat"]
    hit = 0
    for i in range(0, len(f), 4):
        lat, lon = (f[i] + 4_500_000) / 1e5, (f[i + 1] - 7_400_000) / 1e5
        px, py = lon * KX, lat * KY
        best = None
        cx, cy = int(px // cell), int(py // cell)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for si, k in grid.get((cx + dx, cy + dy), ()):
                    (x1, y1), (x2, y2) = P[si][k], P[si][k + 1]
                    vx, vy = x2 - x1, y2 - y1
                    L = vx * vx + vy * vy
                    t = max(0.0, min(1.0, ((px - x1) * vx + (py - y1) * vy) / L)) if L else 0.0
                    d = math.hypot(px - (x1 + t * vx), py - (y1 + t * vy))
                    if d <= max_m and (best is None or d < best[0]):
                        best = (d, si, 1 if vx * (py - y1) - vy * (px - x1) > 0 else -1)
        if not best:
            continue
        hit += 1
        _, si, side = best
        a = agg.setdefault((si, side), [0, []])
        a[0] |= f[i + 2]
        if f[i + 3] not in a[1] and len(a[1]) < 6:
            a[1].append(f[i + 3])
    out = []
    for (si, side), (mask, texts) in agg.items():
        if not mask:
            continue
        coords = []
        for x, y in net.segs[si][2]:
            coords += [round(x * 1e5) + 7_400_000, round(y * 1e5) - 4_500_000]
        out.append([mask, side, texts, coords])
    (site_map / "parkseg.json").write_text(json.dumps({"s": out}, separators=(",", ":")))
    return {"signs": len(f) // 4, "matched": hit, "curbs": len(out)}
