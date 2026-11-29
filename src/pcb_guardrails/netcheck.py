"""Rebuild copper connectivity from Gerber + drill only, and compare it with the schematic netlist.

    OPEN   one schematic net whose pads sit on two or more separate pieces of copper
    SHORT  one piece of copper carrying pads of two or more schematic nets
    NO-COPPER  a pad with no copper under it in the fab files (missing layer, shifted export, deleted pad)
    PAD-PARTIAL  an SMD pad only partly covered by copper: its flash is gone and a track end remains

Plated holes join copper on the layers their drill file names (``TF.FileFunction,Plated,1,2,Blind``): every layer
for a through hole, only the stated pair for a blind or buried via. The CAD tool's own connectivity engine is never
consulted: the point is to check what the fab will build, not what the design database believes.
"""
from __future__ import annotations

import collections
from dataclasses import dataclass, field

from shapely.affinity import rotate, scale, translate
from shapely.geometry import LineString, Point, box
from shapely.ops import unary_union
from shapely.strtree import STRtree

from .gerber import FabFiles, Hole, UnsupportedInput, parse_drill, parse_gerber
from .kicad import Netlist, Pad, copper_name


VIA_HOLE_TOL_MM = 0.01   # a via and its drill hit: same position within the drill file's resolution (inch: 2.54 um)
MIN_HOLE_MM = 0.01   # plated holes below this (KiCad writes T1C0.000 for a 0.00001 mm via drill) join no layers
# An SMD pad's probe is its own shape (rectangle, rounded rectangle, oval, circle) shrunk to 80 % about its centre
# and turned to its angle on the board. Shapes not modelled here (custom, trapezoid, chamfered, or pads without a
# known shape, as from IPC-D-356) get a circle of radius min(width, height) / 4, which fits inside any of them.
# On the 20 public KiCad boards (15550 SMD pads, 2 to 12 copper layers, 140 of them at 45 degrees), copper
# covered every probe completely.
PAD_PROBE_SCALE = 0.8
PAD_PROBE_FRACTION = 0.25
PAD_MIN_COVERED = 0.9


class _UF:
    def __init__(self, n):
        self.p = list(range(n))

    def find(self, a):
        p = self.p
        while p[a] != a:
            p[a] = p[p[a]]
            a = p[a]
        return a

    def union(self, a, b):
        a, b = self.find(a), self.find(b)
        if a != b:
            self.p[a] = b


@dataclass
class Copper:
    """All copper objects of a board, clustered into electrically connected pieces."""
    layers: list[str]                       # KiCad names, top first
    items: list[tuple[str, object]]         # (layer, geometry)
    holes: list[Hole]
    uf: _UF
    trees: dict[str, tuple[STRtree, list[int], list]] = field(default_factory=dict)
    hole_layers: list[frozenset[str]] = field(default_factory=list)   # per hole: the copper layers it joins

    def joins(self, h_i: int, layer: str) -> bool:
        return layer in self.hole_layers[h_i]

    @property
    def hole_base(self) -> int:
        return len(self.items)

    def cluster(self, i: int) -> int:
        return self.uf.find(i)


def hole_span(h: Hole, n: int) -> tuple[int, int]:
    """The copper layers (1 = top .. n) a plated hole joins. A drill file that states no span is through only on a
    board of one or two layers; with more, a hole may be blind or buried, so it cannot be checked."""
    if h.span is None:
        if n <= 2:
            return 1, max(n, 1)
        raise UnsupportedInput(f"{h.source}: the drill file does not state the layer span of its holes "
                               f"(TF.FileFunction,Plated,<from>,<to>,...); on a board with {n} copper layers a hole may "
                               "be blind or buried")
    a, b = h.span
    if not 1 <= a < b:   # a hole that joins one layer, or layer 0
        raise UnsupportedInput(f"{h.source}: layer span {a},{b} not understood")
    if b > n:
        raise UnsupportedInput(f"{h.source}: the holes join copper layers {a},{b}, but only {n} copper layers were "
                               "found: a copper layer file may be missing")
    return a, b


def build_copper(files: FabFiles) -> Copper:
    n = len(files.copper)
    items: list[tuple[str, object]] = []
    for num, _side, path in files.copper:
        name = copper_name(num, n)
        items.extend((name, g) for g in parse_gerber(path).objects)
    holes = [h for p in files.drills for h in parse_drill(p)]
    uf = _UF(len(items) + len(holes))
    by_layer = collections.defaultdict(list)
    for i, (l, _) in enumerate(items):
        by_layer[l].append(i)
    cu = Copper([copper_name(c[0], n) for c in files.copper], items, holes, uf)
    for h in holes:
        if h.plated:
            a, b = hole_span(h, n)
            cu.hole_layers.append(frozenset(copper_name(k, n) for k in range(a, b + 1)))
        else:
            cu.hole_layers.append(frozenset())
    for l, idx in by_layer.items():
        geoms = [items[i][1] for i in idx]
        tree = STRtree(geoms)
        cu.trees[l] = (tree, idx, geoms)
        for k, gk in enumerate(geoms):
            for j in tree.query(gk, predicate="intersects"):
                if j != k:
                    uf.union(idx[k], idx[j])
    for h_i, h in enumerate(holes):
        if not h.plated or h.diameter < MIN_HOLE_MM:
            continue   # a zero-size "hole" is not drilled, so it is not plated and joins nothing
        for layer, (tree, idx, _) in cu.trees.items():
            if not cu.joins(h_i, layer):
                continue   # a blind or buried via does not reach this layer
            for j in tree.query(h.geom, predicate="intersects"):
                uf.union(cu.hole_base + h_i, idx[j])
    return cu


def _pad_cluster(cu: Copper, pad: Pad) -> int | None:
    pt = Point(pad.xy)
    if pad.kind == "thru_hole":
        best = None
        for h_i, h in enumerate(cu.holes):
            if h.plated:
                d = h.geom.distance(pt)
                if d < 0.05 and (best is None or d < best[0]):
                    best = (d, h_i)
        return cu.cluster(cu.hole_base + best[1]) if best else None
    layer = next((l for l in pad.layers if l in cu.trees), None)
    if layer is None:
        return None
    tree, idx, _ = cu.trees[layer]
    hits = [idx[j] for j in tree.query(pt, predicate="intersects")]
    if not hits:   # no copper at the centre: accept copper within 0.05 mm, but only if it is one piece
        hits = [idx[j] for j in tree.query(pt.buffer(0.05), predicate="intersects")]
        pieces = {cu.cluster(i) for i in hits}
        if len(pieces) > 1:
            raise UnsupportedInput(f"pad {pad.ref}.{pad.pin} on {layer}: no copper at its centre, and {len(pieces)} separate "
                                   "pieces of copper within 0.05 mm; cannot tell which one it is on")
    return cu.cluster(hits[0]) if hits else None


@dataclass
class NetcheckResult:
    pads: int
    nets: int
    opens: list[dict]
    shorts: list[dict]
    no_copper: list[dict]
    ties: list[dict]
    tiny_holes: list[dict]
    pads_without_pin: list[dict]    # pads with no symbol pin that share copper with a net (pads alone are not listed)
    breakouts: list[dict]
    vias_without_hole: list[dict]
    pad_partial: list[dict]
    not_in_netlist: list[str]
    islands: list[dict]
    per_net: list[dict]
    clearance: dict[str, dict]

    @property
    def ok(self) -> bool:
        return not (self.opens or self.shorts or self.no_copper or self.breakouts or self.vias_without_hole
                    or self.pad_partial)

    def to_dict(self) -> dict:
        return {"ok": self.ok, **{k: v for k, v in self.__dict__.items()}}


class _NetUF(dict):
    def find(self, a):
        while self.get(a, a) != a:
            a = self[a]
        return a

    def union(self, a, b):
        self[self.find(a)] = self.find(b)


def find_breakouts(cu: Copper, outline=None, full: float = 0.99) -> list[dict]:
    """Plated holes that copper covers only partly on a layer: the hole breaks out of its pad (a shifted or
    mis-registered layer, a pad too small for its hole). Holes that cross the board outline (castellated edges)
    are skipped; a layer with no copper at the hole (an unused inner-layer pad) is fine."""
    out = []
    for h_i, h in enumerate(cu.holes):
        if not h.plated or h.diameter < MIN_HOLE_MM or h.geom.is_empty:
            continue
        if outline is not None and not outline.contains(h.geom):
            continue
        for layer, (tree, _idx, geoms) in cu.trees.items():
            if not cu.joins(h_i, layer):
                continue
            near = [geoms[j] for j in tree.query(h.geom, predicate="intersects")]
            if not near:
                continue
            covered = unary_union(near).intersection(h.geom).area / h.geom.area
            if 1e-3 < covered < full:
                out.append({"layer": layer, "xy_kicad": [round(h.xy[0], 3), round(-h.xy[1], 3)],
                            "d_mm": round(h.diameter, 3), "covered": round(covered, 3)})
    return out


def pad_probe(pad: Pad):
    """The area of an SMD pad that its copper must cover (Gerber frame), or None when the pad has no size."""
    if not pad.size or min(pad.size) <= 0:
        return None
    w, h = pad.size
    m = min(w, h)
    if pad.shape in ("rect", "roundrect", "oval", "circle") and not pad.chamfered:
        if pad.shape == "circle":
            g = Point(0, 0).buffer(w / 2, 32)
        elif pad.shape == "oval":
            g = (LineString([(-(w - h) / 2, 0), ((w - h) / 2, 0)]) if w >= h else
                 LineString([(0, -(h - w) / 2), (0, (h - w) / 2)])).buffer(m / 2, 32)
        else:
            r = m * (pad.rratio or 0.0) if pad.shape == "roundrect" else 0.0
            g = box(-w / 2 + r, -h / 2 + r, w / 2 - r, h / 2 - r).buffer(r, 16) if r > 0 else box(-w / 2, -h / 2, w / 2, h / 2)
        g = rotate(scale(g, PAD_PROBE_SCALE, PAD_PROBE_SCALE, origin=(0, 0)), pad.angle, origin=(0, 0))
        return translate(g, *pad.xy)
    return Point(pad.xy).buffer(m * PAD_PROBE_FRACTION, 32)


def pad_coverage(cu: Copper, pad: Pad) -> tuple[str, float] | None:
    """(layer, covered fraction) of an SMD pad's probe; None for other pads or pads without a copper layer."""
    if pad.kind not in ("smd", "connect"):
        return None
    probe = pad_probe(pad)
    layer = next((l for l in pad.layers if l in cu.trees), None)
    if probe is None or layer is None:
        return None
    tree, _idx, geoms = cu.trees[layer]
    near = [geoms[j] for j in tree.query(probe, predicate="intersects")]
    return layer, (unary_union(near).intersection(probe).area / probe.area if near else 0.0)


def run_netcheck(files: FabFiles, pads: list[Pad], netlist: Netlist,
                 clearance_report: float = 0.2, net_ties: list[tuple[str, frozenset[str]]] = (),
                 vias: list | None = None) -> NetcheckResult:
    """``vias``: the board's vias (positions from the .kicad_pcb); each must have a plated hole in the drill files.
    A missing stitching via changes no connectivity, so OPEN cannot catch it.

    ``net_ties``: (reference, pad numbers) groups of net-tie footprints (bridged solder jumpers, star-ground ties).
    Copper joining the schematic nets of one group is intended and reported as a tie, not a SHORT."""
    cu = build_copper(files)
    outline = None
    if files.profile:
        from .dfm import board_outline
        try:
            outline = board_outline(files.profile)
        except UnsupportedInput:
            outline = None   # no closed outline: castellated holes cannot be told apart, so none are skipped
    no_pin = []
    sym = netlist.symbol_pins or {}
    for p in pads:
        p.net = netlist.pins.get((p.ref, p.pin))
        if p.net is None and p.ref in netlist.refs:
            if p.ref in sym and p.pin not in sym[p.ref]:
                no_pin.append(p.name)   # a footprint pad the symbol has no pin for (a thermal tab): no net to protect
            else:
                p.net = f"unconnected-({p.name})"  # a no-connect pin of a schematic part: must sit alone on its copper
    clus = collections.defaultdict(list)
    no_copper, pad_c = [], {}
    for p in pads:
        c = _pad_cluster(cu, p)
        if c is None:
            no_copper.append({"pad": p.name, "net": p.net, "layers": list(p.layers), "xy_kicad": [round(p.xy[0], 3), round(-p.xy[1], 3)]})
            continue
        pad_c[id(p)] = c
        clus[c].append(p)
    pad_partial = []
    for p in pads:
        cov = pad_coverage(cu, p) if id(p) in pad_c else None
        if cov and cov[1] < PAD_MIN_COVERED:
            pad_partial.append({"pad": p.name, "net": p.net, "layer": cov[0], "covered": round(cov[1], 3),
                                "xy_kicad": [round(p.xy[0], 3), round(-p.xy[1], 3)]})

    def real(net):
        return net and not net.startswith("unconnected-")

    net_clusters = collections.defaultdict(set)
    for p in pads:
        if id(p) in pad_c and real(p.net):
            net_clusters[p.net].add(pad_c[id(p)])
    opens = []
    for net, cs in sorted(net_clusters.items()):
        if len(cs) > 1:
            groups = [sorted(q.name for q in clus[c] if q.net == net) for c in cs]
            opens.append({"net": net, "groups": sorted(groups)})
    tie = _NetUF()
    tied_by = collections.defaultdict(set)
    for ref, group in net_ties:
        tnets = sorted({netlist.pins[(ref, n)] for n in group if (ref, n) in netlist.pins})
        for a in tnets[1:]:
            tie.union(a, tnets[0])
        if len(tnets) > 1:
            tied_by[frozenset(tnets)].add(ref)
    shorts, ties, pinless_joined = [], [], []
    no_pin_set = set(no_pin)
    for c, pl in clus.items():
        bare = [q.name for q in pl if q.name in no_pin_set]
        joined = sorted({q.net for q in pl if q.net is not None})
        if bare and joined:   # a pad the symbol has no pin for, on copper of a net: may be a drain tab, may be a mistake
            pinless_joined += [{"pad": b, "joins": joined} for b in bare]
        nets = set()
        for q in pl:
            if q.net is None:
                continue  # parts absent from the schematic (logos, PCB-only mounting pads): reported separately
            # a pin with no net must sit alone; pins KiCad put on one shared "unconnected-..." net (one no-connect
            # node, e.g. two pins of a switch node) may share copper
            nets.add(f"unconnected:{q.name}" if q.net == f"unconnected-({q.name})" else q.net)
        if len(nets) > 1:
            entry = {"nets": sorted(nets), "pads": sorted(q.name for q in pl),
                     "pad_nets": {q.name: q.net for q in sorted(pl, key=lambda q: q.name) if q.net is not None}}
            if all(real(n) for n in nets) and len({tie.find(n) for n in nets}) == 1:
                entry["net_ties"] = sorted({r for k, rs in tied_by.items() if k <= nets for r in rs})
                ties.append(entry)
            else:
                shorts.append(entry)
    not_in_netlist = sorted({p.name for p in pads if p.net is None} - set(no_pin))

    # copper islands without any pad (often harmless; reported, not failed)
    pad_clusters = set(clus)
    area = collections.defaultdict(float)
    lay = collections.defaultdict(set)
    for i, (l, g) in enumerate(cu.items):
        c = cu.cluster(i)
        if c not in pad_clusters:
            area[c] += g.area
            lay[c].add(l)
    islands = []
    for c, a in sorted(area.items(), key=lambda kv: -kv[1])[:20]:
        b = unary_union([g for i, (_, g) in enumerate(cu.items) if cu.cluster(i) == c]).bounds
        islands.append({"area_mm2": round(a, 3), "layers": sorted(lay[c]),
                        "bbox_kicad": [round(b[0], 2), round(-b[3], 2), round(b[2], 2), round(-b[1], 2)]})

    # per-net table
    layer_of = collections.defaultdict(set)
    for i, (l, _) in enumerate(cu.items):
        layer_of[cu.cluster(i)].add(l)
    per_net = []
    for net in sorted({p.net for p in pads if real(p.net)}):
        pl = [p for p in pads if p.net == net]
        cs = {pad_c.get(id(p)) for p in pl}
        others = {q.net for c in cs for q in clus.get(c, []) if q.net != net and q.net is not None
                  and not (real(q.net) and tie.find(q.net) == tie.find(net))}
        status = ("NO-COPPER" if None in cs else "OPEN" if len(cs) > 1 else "SHORT" if others else "OK")
        per_net.append({"net": net, "pads": len(pl), "copper_pieces": len(cs - {None}),
                        "layers": sorted(set().union(*[layer_of.get(c, set()) for c in cs if c is not None])),
                        "status": status, "pad_list": sorted(p.name for p in pl)})

    # smallest gap between different copper pieces, per layer (informational)
    net_of = {c: "/".join(sorted({q.net or "?" for q in pl})) for c, pl in clus.items()}
    clearance = {}
    for l, (tree, idx, geoms) in cu.trees.items():
        best, below = None, 0
        seen = set()
        for k, gk in enumerate(geoms):
            rk = cu.cluster(idx[k])
            for j in tree.query(gk.buffer(clearance_report + 0.05)):
                if j <= k:
                    continue
                rj = cu.cluster(idx[j])
                if rj == rk:
                    continue
                d = gk.distance(geoms[j])
                if best is None or d < best["mm"]:
                    pz = gk.boundary.interpolate(gk.boundary.project(geoms[j].centroid))
                    best = {"mm": round(d, 4), "between": sorted([net_of.get(rk, "island"), net_of.get(rj, "island")]),
                            "at_kicad": [round(pz.x, 2), round(-pz.y, 2)]}
                key = (rk, rj) if rk < rj else (rj, rk)
                if d < clearance_report - 1e-6 and key not in seen:
                    seen.add(key)
                    below += 1
        clearance[l] = {"min": best, "pairs_below_report_threshold": below, "report_threshold_mm": clearance_report}

    tiny = [{"xy_kicad": [round(h.xy[0], 3), round(-h.xy[1], 3)], "d_mm": h.diameter} for h in cu.holes
            if h.plated and h.diameter < MIN_HOLE_MM]
    breakouts = find_breakouts(cu, outline)
    plated = [h for h in cu.holes if h.plated]
    hole_tree = STRtree([Point(h.xy) for h in plated]) if plated else None
    vias_without_hole = []
    for v in vias or []:
        pt = Point(v.xy)
        near = [] if hole_tree is None else list(hole_tree.query(pt.buffer(VIA_HOLE_TOL_MM)))
        if not any(Point(plated[int(i)].xy).distance(pt) <= VIA_HOLE_TOL_MM for i in near):
            vias_without_hole.append({"xy_kicad": [round(v.xy[0], 3), round(-v.xy[1], 3)], "drill_mm": v.drill})
    return NetcheckResult(len(pads), len(net_clusters), opens, shorts, no_copper, ties, tiny,
                          sorted(pinless_joined, key=lambda d: d["pad"]), breakouts, vias_without_hole,
                          sorted(pad_partial, key=lambda d: d["pad"]), not_in_netlist, islands, per_net, clearance)
