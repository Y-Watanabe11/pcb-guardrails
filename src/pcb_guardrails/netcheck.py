"""Rebuild copper connectivity from Gerber + drill only, and compare it with the schematic netlist.

    OPEN   one schematic net whose pads sit on two or more separate pieces of copper
    SHORT  one piece of copper carrying pads of two or more schematic nets
    NO-COPPER  a pad with no copper under it in the fab files (missing layer, shifted export, deleted pad)
    PAD-PARTIAL  an SMD pad only partly covered by copper: its flash is gone and a track end remains
    DRILL  a hole of the drill files that differs from the board: wrong size or slot, wrong plating, a pad or
           mounting hole without its hole, or a hole the board does not have
    MASK   a pad covered by solder mask in the mask files although the board gives it an opening (see maskpaste.py)
    PASTE  a pad without the paste the board gives it, or with paste the board does not give it (see maskpaste.py)
    SHIFT  a copper, mask or paste layer whose pad and via flashes all sit off the board's pads by one offset
           (see registration.py)

Plated holes join copper on the layers their drill file names (``TF.FileFunction,Plated,1,2,Blind``): every layer
for a through hole, only the stated pair for a blind or buried via. The CAD tool's own connectivity engine is never
consulted: the point is to check what the fab will build, not what the design database believes.
"""
from __future__ import annotations

import collections
from contextlib import contextmanager
from dataclasses import dataclass, field

import math

import numpy as np
import shapely
from shapely.affinity import rotate, scale, translate
from shapely.geometry import LineString, Point, box
from shapely.ops import unary_union
from shapely.strtree import STRtree

from .gerber import FabFiles, Hole, UnsupportedInput, drill_holes, hole_extent, parse_gerber
from .kicad import DesignHole, Netlist, Pad, copper_name
from .maskpaste import TechDesign, compare_tech
from .registration import find_shifts


VIA_HOLE_TOL_MM = 0.01   # a via and its drill hit: same position within the drill file's resolution (inch: 2.54 um)
MIN_HOLE_MM = 0.01   # plated holes below this (KiCad writes T1C0.000 for a 0.00001 mm via drill) join no layers
# An SMD pad's probe is its own shape (rectangle, rounded rectangle, oval, circle) shrunk to 80 % about its centre
# and turned to its angle on the board. Shapes not modelled here (custom, trapezoid, chamfered, or pads without a
# known shape, as from IPC-D-356) get a circle of radius min(width, height) / 4, which fits inside any of them.
# On the 20 public KiCad boards (15550 SMD pads, 2 to 12 copper layers, 140 of them at 45 degrees), copper
# covered every probe completely.
# A hole of the drill files matches a hole of the board when its centre is within VIA_HOLE_TOL_MM; its size (and a
# slot's length and direction) must then agree within DRILL_SIZE_TOL_MM. KiCad 10.0.4 writes tool sizes in mm with
# three decimals (rounding up to 0.5 um) or in inch with four (up to 1.3 um); the design value is what the fab drills,
# so anything larger than this rounding is a different hole.
DRILL_SIZE_TOL_MM = 0.005
PAD_PROBE_SCALE = 0.8
PAD_PROBE_FRACTION = 0.25
PAD_MIN_COVERED = 0.9


def _array(geoms: list) -> np.ndarray:
    a = np.empty(len(geoms), dtype=object)
    a[:] = geoms
    return a


@contextmanager
def _prepared(*arrays: np.ndarray):
    """Prepare the geometries for fast predicates while inside, then drop what was prepared here: a prepared ground
    pour holds an index of its edges, and keeping hundreds of those for the rest of a run (dfm keeps the copper) costs
    gigabytes on a large board."""
    new = [a[~shapely.is_prepared(a)] for a in arrays]
    for a in new:
        shapely.prepare(a)
    try:
        yield
    finally:
        for a in new:
            shapely.destroy_prepared(a)


def _touching(tree: STRtree, tree_geoms: list, query_geoms: list | None = None) -> tuple[np.ndarray, np.ndarray]:
    """(query index, tree index) of every pair whose geometries intersect; without ``query_geoms``, every pair of
    the tree's own geometries, once each (k < j). Each test runs on the prepared geometry of the pair's larger
    shape: a small track tested against an unprepared ground pour walks every edge of the pour."""
    t_all = _array(tree_geoms)
    q_all = t_all if query_geoms is None else _array(query_geoms)
    qi, ti = tree.query(q_all)   # bounding boxes only
    if query_geoms is None:
        keep = qi < ti
        qi, ti = qi[keep], ti[keep]
    if not len(qi):
        return qi, ti
    q, t = q_all[qi], t_all[ti]
    big = shapely.get_num_coordinates(t) >= shapely.get_num_coordinates(q)
    hit = np.empty(len(qi), dtype=bool)
    with _prepared(t[big], q[~big]):
        hit[big] = shapely.intersects(t[big], q[big])
        hit[~big] = shapely.intersects(q[~big], t[~big])
    return qi[hit], ti[hit]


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
    flashes: dict[str, list] = field(default_factory=dict)            # per layer: (x, y) of its flashes
    flash_shapes: dict[str, list] = field(default_factory=dict)       # per layer: the shape of each of those flashes
    _plated: tuple | None = field(default=None, repr=False)

    def joins(self, h_i: int, layer: str) -> bool:
        return layer in self.hole_layers[h_i]

    def plated_tree(self) -> tuple[STRtree | None, list[int]]:
        """A search tree of the plated holes, and their indices in ``holes`` (built once)."""
        if self._plated is None:
            plated = [i for i, h in enumerate(self.holes) if h.plated]
            self._plated = (STRtree([self.holes[i].geom for i in plated]) if plated else None, plated)
        return self._plated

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
    flashes, shapes = {}, {}
    for num, _side, path in files.copper:
        name = copper_name(num, n)
        layer = parse_gerber(path)
        items.extend((name, g) for g in layer.objects)
        flashes[name] = layer.flashes
        shapes[name] = layer.flash_shapes
    holes = drill_holes(files)
    uf = _UF(len(items) + len(holes))
    by_layer = collections.defaultdict(list)
    for i, (l, _) in enumerate(items):
        by_layer[l].append(i)
    cu = Copper([copper_name(c[0], n) for c in files.copper], items, holes, uf, flashes=flashes, flash_shapes=shapes)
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
        for k, j in zip(*(a.tolist() for a in _touching(tree, geoms))):
            uf.union(idx[k], idx[j])
    # a zero-size "hole" is not drilled, so it is not plated and joins nothing
    drilled = [h_i for h_i, h in enumerate(holes) if h.plated and h.diameter >= MIN_HOLE_MM]
    for layer, (tree, idx, geoms) in cu.trees.items():
        reach = [h_i for h_i in drilled if cu.joins(h_i, layer)]   # a blind or buried via does not reach every layer
        if not reach:
            continue
        for k, j in zip(*(a.tolist() for a in _touching(tree, geoms, [holes[h_i].geom for h_i in reach]))):
            uf.union(cu.hole_base + reach[k], idx[j])
    return cu


def _pad_cluster(cu: Copper, pad: Pad) -> int | None:
    pt = Point(pad.xy)
    if pad.kind == "thru_hole":
        tree, plated = cu.plated_tree()
        # the nearest plated hole within 0.05 mm; of equal distances, the first in the drill files
        near = [(cu.holes[plated[j]].geom.distance(pt), plated[j])
                for j in tree.query(pt, predicate="dwithin", distance=0.05)] if plated else []
        best = min((n for n in near if n[0] < 0.05), default=None)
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


def _window(tree: STRtree, g, r: float) -> list[int]:
    """The tree items whose bounding boxes meet that of ``g.buffer(r)``, in the tree's order. The buffer's arcs are
    chords between points on the true circle, at most pi/32 apart (16 per quarter), so its bounding box lies between
    that of ``g`` grown by r * cos(pi/64) and by r. When both boxes meet the same items, those are the answer and
    the buffer (slow for a large pour) is never made."""
    if g.is_empty:
        return tree.query(g.buffer(r)).tolist()
    x0, y0, x1, y1 = g.bounds
    outer = tree.query(box(x0 - r, y0 - r, x1 + r, y1 + r))
    s = r * 0.997   # below r * cos(pi/64) = 0.9988 r
    if len(tree.query(box(x0 - s, y0 - s, x1 + s, y1 + s))) == len(outer):
        return outer.tolist()
    return tree.query(g.buffer(r)).tolist()


def copper_gaps(cu: Copper, roots: list[int], net_of: dict[int, str], clearance_report: float) -> dict[str, dict]:
    """Per copper layer, the smallest gap between two different pieces of copper (pairs whose bounding boxes come
    within ``clearance_report`` + 0.05 mm of each other), and how many pairs of pieces are closer than
    ``clearance_report``. ``roots``: the piece of every copper item; ``net_of``: the nets of a piece. Informational."""
    clearance = {}
    for l, (tree, idx, geoms) in cu.trees.items():
        best, below = None, 0
        seen = set()
        arr = _array(geoms)
        n_coords = shapely.get_num_coordinates(arr)
        size = n_coords.tolist()
        with _prepared(arr[n_coords >= 64]):
            for k, gk in enumerate(geoms):
                rk = roots[idx[k]]
                for j in _window(tree, gk, clearance_report + 0.05):
                    if j <= k:
                        continue
                    rj = roots[idx[j]]
                    if rj == rk:
                        continue
                    key = (rk, rj) if rk < rj else (rj, rk)
                    if best is not None:
                        # the exact distance is needed only if this pair can be the new smallest gap or a new pair below
                        # the report threshold; a quick test on the prepared larger shape rules most pairs out (pieces
                        # of different clusters do not touch, so their distance is that of their outlines)
                        need = best["mm"] if key in seen else max(best["mm"], clearance_report - 1e-6)
                        a, b = (gk, geoms[j]) if size[k] >= size[j] else (geoms[j], gk)
                        if not shapely.dwithin(a, b, need + 1e-9):
                            continue
                    d = gk.distance(geoms[j])
                    if best is None or d < best["mm"]:
                        pz = gk.boundary.interpolate(gk.boundary.project(geoms[j].centroid))
                        best = {"mm": round(d, 4), "between": sorted([net_of.get(rk, "island"), net_of.get(rj, "island")]),
                                "at_kicad": [round(pz.x, 2), round(-pz.y, 2)]}
                    if d < clearance_report - 1e-6 and key not in seen:
                        seen.add(key)
                        below += 1
        clearance[l] = {"min": best, "pairs_below_report_threshold": below, "report_threshold_mm": clearance_report}
    return clearance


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
    drill_mismatch: list[dict]
    not_in_netlist: list[str]
    islands: list[dict]
    per_net: list[dict]
    clearance: dict[str, dict]
    drills_compared: bool = False   # DRILL ran: holes of the board were known (.kicad_pcb) and drill files were given
    mask: list[dict] = field(default_factory=list)
    paste: list[dict] = field(default_factory=list)
    tech_compared: list[str] = field(default_factory=list)   # mask / paste layers compared with the board's pads
    tech_notes: list[str] = field(default_factory=list)      # what of the mask / paste was not compared, and why
    shifts: list[dict] = field(default_factory=list)         # layers off the board's pads by one offset (SHIFT)
    shift_compared: list[str] = field(default_factory=list)  # layers whose position was judged
    shift_notes: list[str] = field(default_factory=list)     # layers whose position was not judged, and why
    unlisted: dict | None = None    # IPC-D-356 mode: flashes and plated holes no record of the file is on (ipc356)

    @property
    def ok(self) -> bool:
        return not (self.opens or self.shorts or self.no_copper or self.breakouts or self.vias_without_hole
                    or self.pad_partial or self.drill_mismatch or self.mask or self.paste or self.shifts)

    def compared(self, kind: str) -> bool:
        """MASK or PASTE ran for at least one layer (or found a layer file missing)."""
        return any(l.endswith(kind) for l in self.tech_compared) or bool(self.mask if kind == "Mask" else self.paste)

    def to_dict(self) -> dict:
        return {"ok": self.ok, **{k: v for k, v in self.__dict__.items() if not (k == "unlisted" and v is None)}}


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
    todo = [h_i for h_i, h in enumerate(cu.holes) if h.plated and h.diameter >= MIN_HOLE_MM and not h.geom.is_empty
            and (outline is None or outline.contains(h.geom))]
    near_of: dict[tuple[int, str], list[int]] = collections.defaultdict(list)
    for layer, (tree, _idx, geoms) in cu.trees.items():
        reach = [h_i for h_i in todo if cu.joins(h_i, layer)]
        if not reach:
            continue
        hole_geoms = _array([cu.holes[h_i].geom for h_i in reach])
        ks, js = _touching(tree, geoms, hole_geoms)
        # a hole inside one piece of copper is covered: no area to work out (most holes, on most layers)
        copper = _array(geoms)[js]
        with _prepared(copper):
            inside = shapely.contains(copper, hole_geoms[ks])
        whole = {reach[k] for k in ks[inside].tolist()}
        for k, j in zip(ks.tolist(), js.tolist()):
            if reach[k] not in whole:
                near_of[(reach[k], layer)].append(j)
    for h_i in todo:
        h = cu.holes[h_i]
        for layer, (_tree, _idx, geoms) in cu.trees.items():
            js = near_of.get((h_i, layer))
            if not js:
                continue
            # the copper over the hole: each piece cut to the hole first, so large pours are never merged whole
            covered = unary_union([geoms[j].intersection(h.geom) for j in sorted(js)]).area / h.geom.area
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
    return layer, covered_fraction(tree, geoms, probe)


def covered_fraction(tree: STRtree, geoms: list, g) -> float:
    """The fraction of ``g``'s area that the geometries of ``tree`` cover. Each piece is cut to ``g`` before they
    are merged, so a large pour is never merged whole; ``g`` inside one piece is covered entirely."""
    near = tree.query(g, predicate="intersects")
    if not len(near):
        return 0.0
    if len(tree.query(g, predicate="within")):
        return 1.0
    return unary_union([geoms[j].intersection(g) for j in sorted(near.tolist())]).area / g.area


def hole_shape(h: Hole) -> tuple[tuple[float, float], float, float, float]:
    """(centre, length, width, direction in degrees) of a hole of the drill files; a round hole has length == width.
    The width is the tool's diameter."""
    if h.geom.is_empty or h.geom.geom_type != "Polygon":   # a zero-size tool
        return h.xy, h.diameter, h.diameter, 0.0
    c, length, _width, direction = hole_extent(h.geom)
    return c, max(length, h.diameter), h.diameter, direction


def _describe(length: float, width: float, plated: bool) -> str:
    size = f"{width:.3f} mm" if abs(length - width) <= DRILL_SIZE_TOL_MM else f"{length:.3f} x {width:.3f} mm slot"
    return f"{size}, {'plated' if plated else 'not plated'}"


def compare_drills(holes: list[Hole], design: list[DesignHole]) -> list[dict]:
    """Every hole of the board against the drill files, and back. A hole is found by its centre (VIA_HOLE_TOL_MM); it
    must then have the board's size, slot length and direction (DRILL_SIZE_TOL_MM), and plating. Vias without any hole
    are left to VIA-NO-HOLE."""
    shapes = [hole_shape(h) for h in holes]
    tree = STRtree([Point(s[0]) for s in shapes]) if holes else None
    used = set()
    out = []

    def entry(problem, what, xy, design_s, file_s):
        return {"problem": problem, "what": what, "xy_kicad": [round(xy[0], 3), round(-xy[1], 3)],
                "design": design_s, "file": file_s}

    for d in design:
        w, hgt = d.size
        d_len, d_wid = max(w, hgt), min(w, hgt)
        d_dir = d.angle + (0.0 if w >= hgt else 90.0)
        want = _describe(d_len, d_wid, d.plated)
        pt = Point(d.xy)
        near = [] if tree is None else [int(i) for i in tree.query(pt.buffer(VIA_HOLE_TOL_MM))
                                        if Point(shapes[int(i)][0]).distance(pt) <= VIA_HOLE_TOL_MM]
        used.update(near)
        if not near:
            if d.what != "via":
                out.append(entry("missing", d.what, d.xy, want, "no hole"))
            continue

        def off(i):   # how far the hole of the file is from the board's: size, length, and the ends of a slot
            _c, ln, wd, dr = shapes[i]
            turn = abs(math.sin(math.radians(dr - d_dir))) * (d_len - d_wid) / 2 if d_len - d_wid > DRILL_SIZE_TOL_MM else 0.0
            return max(abs(wd - d_wid), abs(ln - d_len), turn)

        same = [i for i in near if holes[i].plated == d.plated]
        if not same:
            i = near[0]
            out.append(entry("plating", d.what, d.xy, want, _describe(shapes[i][1], shapes[i][2], holes[i].plated)))
            continue
        i = min(same, key=off)
        if off(i) > DRILL_SIZE_TOL_MM:
            _c, ln, wd, dr = shapes[i]
            got = _describe(ln, wd, holes[i].plated)
            if got == want:   # same size, turned
                got += f", turned to {dr % 180:.0f} degrees instead of {d_dir % 180:.0f}"
            out.append(entry("size", d.what, d.xy, want, got))
    for i, h in enumerate(holes):
        if i not in used:
            out.append(entry("extra", f"hole in {h.source}", shapes[i][0], "no hole",
                             _describe(shapes[i][1], shapes[i][2], h.plated)))
    order = {"missing": 0, "plating": 1, "size": 2, "extra": 3}
    return sorted(out, key=lambda e: (order[e["problem"]], e["what"], e["xy_kicad"]))


def run_netcheck(files: FabFiles, pads: list[Pad], netlist: Netlist,
                 clearance_report: float = 0.2, net_ties: list[tuple[str, frozenset[str]]] = (),
                 vias: list | None = None, holes: list[DesignHole] | None = None,
                 tech: TechDesign | None = None, listed: list | None = None) -> NetcheckResult:
    """``vias``: the board's vias (positions from the .kicad_pcb); each must have a plated hole in the drill files.
    A missing stitching via changes no connectivity, so OPEN cannot catch it.

    ``holes``: every hole of the board (from the .kicad_pcb); the drill files must have exactly these (DRILL).
    None skips the comparison (IPC-D-356 gives no hole sizes for every hole, and no unplated holes).

    ``tech``: the board's pads with their mask and paste openings (``maskpaste.load_tech``); the mask and paste files
    must match them (MASK / PASTE), and every copper, mask and paste layer must sit where the board puts its pads
    (SHIFT). None skips both.

    ``net_ties``: (reference, pad numbers) groups of net-tie footprints (bridged solder jumpers, star-ground ties).
    Copper joining the schematic nets of one group is intended and reported as a tie, not a SHORT.

    ``listed``: in IPC-D-356 mode, where every record of the file is (``ipc356.listed_points``); the flashes and
    plated holes with no record on them are returned in ``unlisted``."""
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
    roots = [cu.cluster(i) for i in range(len(cu.items))]
    area = collections.defaultdict(float)
    lay = collections.defaultdict(set)
    members = collections.defaultdict(list)
    for i, (l, g) in enumerate(cu.items):
        c = roots[i]
        if c not in pad_clusters:
            area[c] += g.area
            lay[c].add(l)
            members[c].append(g)
    islands = []
    for c, a in sorted(area.items(), key=lambda kv: -kv[1])[:20]:
        b = unary_union(members[c]).bounds
        islands.append({"area_mm2": round(a, 3), "layers": sorted(lay[c]),
                        "bbox_kicad": [round(b[0], 2), round(-b[3], 2), round(b[2], 2), round(-b[1], 2)]})

    # per-net table
    layer_of = collections.defaultdict(set)
    for i, (l, _) in enumerate(cu.items):
        layer_of[roots[i]].add(l)
    pads_of = collections.defaultdict(list)
    for p in pads:
        pads_of[p.net].append(p)
    per_net = []
    for net in sorted({p.net for p in pads if real(p.net)}):
        pl = pads_of[net]
        cs = {pad_c.get(id(p)) for p in pl}
        others = {q.net for c in cs for q in clus.get(c, []) if q.net != net and q.net is not None
                  and not (real(q.net) and tie.find(q.net) == tie.find(net))}
        status = ("NO-COPPER" if None in cs else "OPEN" if len(cs) > 1 else "SHORT" if others else "OK")
        per_net.append({"net": net, "pads": len(pl), "copper_pieces": len(cs - {None}),
                        "layers": sorted(set().union(*[layer_of.get(c, set()) for c in cs if c is not None])),
                        "status": status, "pad_list": sorted(p.name for p in pl)})

    # smallest gap between different copper pieces, per layer (informational)
    net_of = {c: "/".join(sorted({q.net or "?" for q in pl})) for c, pl in clus.items()}
    clearance = copper_gaps(cu, roots, net_of, clearance_report)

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
    drill_mismatch = compare_drills(cu.holes, holes) if holes is not None and files.drills else []
    tr = compare_tech(files, tech) if tech is not None else None
    sr = find_shifts({**cu.flashes, **tr.flashes}, tech.pads, vias or []) if tech is not None else None
    if listed is not None:
        from .ipc356 import unlisted
        unlisted_ = unlisted(cu, listed)
    else:
        unlisted_ = None
    return NetcheckResult(len(pads), len(net_clusters), opens, shorts, no_copper, ties, tiny,
                          sorted(pinless_joined, key=lambda d: d["pad"]), breakouts, vias_without_hole,
                          sorted(pad_partial, key=lambda d: d["pad"]), drill_mismatch, not_in_netlist, islands, per_net, clearance,
                          drills_compared=holes is not None and bool(files.drills),
                          mask=tr.mask if tr else [], paste=tr.paste if tr else [],
                          tech_compared=tr.compared if tr else [], tech_notes=tr.notes if tr else [],
                          shifts=sr.shifts if sr else [], shift_compared=sr.compared if sr else [],
                          shift_notes=sr.notes if sr else [], unlisted=unlisted_)
