"""Walking distances on the city's street network (Géobase), and better address positions.

- The network: every Géobase street segment except autoroutes and their ramps (class 8) and the Trans-Canada.
  Segments meet where their end points coincide.
- Address positions: Géobase gives the civic number range on each side of every segment, so an address is placed
  by interpolating along its segment. Addresses that can't be matched keep the position from permits or lead tests.
- Walking distance: one multi-source Dijkstra per kind of place (all metro stations at once, all supermarkets at
  once, ...), then each address takes the best of its segment's two ends plus the walk along the segment.
  Places themselves are attached to the nearest street corner, plus the straight line to it.
Sidewalk-only paths, parks and building passages aren't in Géobase, so real walks can be a little shorter.
"""

from __future__ import annotations

import heapq
import json
import math
from collections import defaultdict
from pathlib import Path

import numpy as np

from .market import street_key

KX = math.cos(math.radians(45.53)) * 111_320
KY = 111_320


def _bkey(name) -> str:
    """'Rosemont–La Petite-Patrie' and 'Rosemont-La Petite-Patrie' -> 'rosemontlapetitepatrie'."""
    import unicodedata
    t = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    return "".join(ch for ch in t if ch.isalnum())


def seg_len(pts) -> list[float]:
    out = [0.0]
    for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
        out.append(out[-1] + math.hypot((x2 - x1) * KX, (y2 - y1) * KY))
    return out


class Network:
    def __init__(self, geobase: Path):
        feats = json.load(open(geobase, encoding="utf-8"))["features"]
        self.node_id: dict[tuple, int] = {}
        self.node_xy: list[tuple[float, float]] = []
        self.adj: list[list[tuple[int, float]]] = []
        self.segs = []  # (a, b, pts, cum, length)
        self.by_street = defaultdict(list)  # street key -> [(seg index, side ranges)]
        for f in feats:
            p, g = f["properties"], f["geometry"]
            if p.get("CLASSE") == 8 or (p.get("TYP_VOIE") or "") == "autoroute" or "Transcanadienne" in (p.get("NOM_VOIE") or ""):
                continue
            lines = g["coordinates"] if g["type"] == "MultiLineString" else [g["coordinates"]]
            for pts in lines:
                if len(pts) < 2:
                    continue
                pts = [(x, y) for x, y, *_ in pts]
                a, b = self._node(pts[0]), self._node(pts[-1])
                cum = seg_len(pts)
                L = cum[-1]
                i = len(self.segs)
                self.segs.append((a, b, pts, cum, L))
                if a != b:
                    self.adj[a].append((b, L))
                    self.adj[b].append((a, L))
                key = street_key(p.get("NOM_VOIE") or "", p.get("DIR_VOIE") or "")
                if key:
                    self.by_street[key].append((i, p.get("DEB_GCH"), p.get("FIN_GCH"), p.get("DEB_DRT"), p.get("FIN_DRT"),
                                                {_bkey(p.get("ARR_GCH")), _bkey(p.get("ARR_DRT"))}))
        xy = np.array(self.node_xy)
        self.nx, self.ny = xy[:, 0] * KX, xy[:, 1] * KY

    def _node(self, pt) -> int:
        k = (round(pt[0], 6), round(pt[1], 6))
        i = self.node_id.get(k)
        if i is None:
            i = self.node_id[k] = len(self.node_xy)
            self.node_xy.append(k)
            self.adj.append([])
        return i

    def locate(self, civic: int, skey: str, borough: str | None = None):
        """(segment index, distance from its start in metres, lon, lat) for an address, or None.
        Same-named streets exist in several boroughs: segments in the address's borough come first."""
        best = None
        want = _bkey(borough)
        cands = sorted(self.by_street.get(skey, ()), key=lambda c: 0 if want and want in c[5] else 1)
        for i, dg, fg, dd, fd, _arr in cands:
            for deb, fin in ((dg, fg), (dd, fd)):
                if not deb or not fin or deb <= 0:
                    continue
                lo, hi = min(deb, fin), max(deb, fin)
                if lo <= civic <= hi and (deb % 2 == civic % 2 or deb == fin):
                    t = 0.5 if fin == deb else (civic - deb) / (fin - deb)
                    best = (i, t, hi - lo)
                    break
            if best:
                break
        if not best:
            return None
        i, t, _ = best
        a, b, pts, cum, L = self.segs[i]
        s = t * L
        j = max(1, min(len(cum) - 1, next((k for k in range(1, len(cum)) if cum[k] >= s), len(cum) - 1)))
        u = 0 if cum[j] == cum[j - 1] else (s - cum[j - 1]) / (cum[j] - cum[j - 1])
        lon = pts[j - 1][0] + (pts[j][0] - pts[j - 1][0]) * u
        lat = pts[j - 1][1] + (pts[j][1] - pts[j - 1][1]) * u
        return i, s, lon, lat

    def nearest_nodes(self, lats, lons):
        """Nearest street corner for each point (numpy, in chunks) and the straight distance to it."""
        px, py = np.asarray(lons) * KX, np.asarray(lats) * KY
        idx = np.empty(len(px), dtype=np.int64); dist = np.empty(len(px))
        # coarse grid to keep it fast: candidate nodes within ~1 km boxes
        cell = 600.0
        gx, gy = (self.nx // cell).astype(np.int64), (self.ny // cell).astype(np.int64)
        buckets = defaultdict(list)
        for n, (a, b) in enumerate(zip(gx, gy)):
            buckets[(a, b)].append(n)
        buckets = {k: np.array(v) for k, v in buckets.items()}
        for i, (x, y) in enumerate(zip(px, py)):
            cx, cy = int(x // cell), int(y // cell)
            cand = [buckets[(cx + dx, cy + dy)] for dx in (-1, 0, 1) for dy in (-1, 0, 1) if (cx + dx, cy + dy) in buckets]
            if not cand:
                idx[i] = int(np.argmin((self.nx - x) ** 2 + (self.ny - y) ** 2)); dist[i] = math.hypot(self.nx[idx[i]] - x, self.ny[idx[i]] - y)
                continue
            c = np.concatenate(cand)
            d2 = (self.nx[c] - x) ** 2 + (self.ny[c] - y) ** 2
            k = int(np.argmin(d2)); idx[i] = c[k]; dist[i] = math.sqrt(d2[k])
        return idx, dist

    def dijkstra(self, sources: dict[int, tuple[float, int]], limit: float = 6000.0):
        """Multi-source: sources = {node: (start distance, place index)}. Returns dist and nearest place per node."""
        n = len(self.node_xy)
        dist = np.full(n, np.inf); owner = np.full(n, -1, dtype=np.int64)
        h = []
        for node, (d0, pi) in sources.items():
            if d0 < dist[node]:
                dist[node] = d0; owner[node] = pi
                heapq.heappush(h, (d0, node))
        while h:
            d, u = heapq.heappop(h)
            if d > dist[u] or d > limit:
                continue
            o = owner[u]
            for v, w in self.adj[u]:
                nd = d + w
                if nd < dist[v]:
                    dist[v] = nd; owner[v] = o
                    heapq.heappush(h, (nd, v))
        return dist, owner


def walking(net: Network, places: dict[str, list], addresses: list[tuple]):
    """For each address (civic, street key, fallback lat, fallback lon, borough): position and walking distance to each kind of place.

    Returns {(civic, skey): (lat, lon, matched_on_street, {kind: (name, metres)})}.
    """
    located = []
    for c, sk, lat, lon, borough in addresses:
        loc = net.locate(c, sk, borough)
        located.append(loc)
    # addresses not on a known segment: attach to the nearest corner
    miss = [i for i, l in enumerate(located) if l is None and addresses[i][2] is not None]
    mnodes, mdist = net.nearest_nodes([addresses[i][2] for i in miss], [addresses[i][3] for i in miss]) if miss else ([], [])
    attach = {i: (int(n), float(d)) for i, n, d in zip(miss, mnodes, mdist)}
    out = {}
    results = {}
    for kind, pts in places.items():
        nodes, d0 = net.nearest_nodes([p[1] for p in pts], [p[2] for p in pts])
        src = {}
        for pi, (nd, dd) in enumerate(zip(nodes, d0)):
            nd = int(nd)
            if nd not in src or dd < src[nd][0]:
                src[nd] = (float(dd), pi)
        results[kind] = net.dijkstra(src)
    for i, (c, sk, lat, lon, _b) in enumerate(addresses):
        loc = located[i]
        near = {}
        for kind, (dist, owner) in results.items():
            if loc:
                si, s, _, _ = loc
                a, b, _, _, L = net.segs[si]
                da, db = dist[a] + s, dist[b] + (L - s)
                best, o = (da, owner[a]) if da <= db else (db, owner[b])
            elif i in attach:
                nd, dd = attach[i]
                best, o = dist[nd] + dd, owner[nd]
            else:
                continue
            if np.isfinite(best) and o >= 0:
                near[kind] = (places[kind][o][0], int(round(best / 10) * 10))
        if loc:
            out[(c, sk)] = (round(loc[3], 6), round(loc[2], 6), True, near)
        elif lat is not None:
            out[(c, sk)] = (lat, lon, False, near)
    return out
