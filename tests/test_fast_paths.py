"""The faster ways netcheck finds touching copper, covered holes and pads, and the smallest gaps give the results of
the plain ways they replaced (kept here as the reference), on random copper with a pour, antipads, tracks and pads."""
import math
import random

import pytest
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union
from shapely.strtree import STRtree

from pcb_guardrails.gerber import Hole
from pcb_guardrails.netcheck import (MIN_HOLE_MM, Copper, _touching, _UF, _window, copper_gaps, covered_fraction,
                                     find_breakouts)

LAYERS = ["F.Cu", "In1.Cu", "B.Cu"]


def _layer(rng, holes):
    """A pour with antipads around some holes, and tracks and pads, some of them crossing the pour or each other."""
    cut = [Point(h.xy).buffer(h.diameter / 2 + rng.choice([0.0, 0.05, 0.2]), 16) for h in holes if rng.random() < 0.5]
    pour = box(0, 0, 20, 20).difference(unary_union(cut)) if cut else box(0, 0, 20, 20)
    geoms = list(getattr(pour, "geoms", [pour])) if rng.random() < 0.7 else []
    for _ in range(rng.randint(20, 60)):
        x, y = rng.uniform(-1, 21), rng.uniform(-1, 21)
        if rng.random() < 0.5:
            geoms.append(LineString([(x, y), (x + rng.uniform(-3, 3), y + rng.uniform(-3, 3))]).buffer(rng.uniform(0.05, 0.2), 16))
        else:
            r = rng.uniform(0.2, 0.8)
            geoms.append(Point(x, y).buffer(r, 16) if rng.random() < 0.5 else box(x - r, y - r / 2, x + r, y + r / 2))
    for h in holes[:10]:   # pads on some holes, some smaller than the hole or off its centre
        x, y = h.xy
        geoms.append(Point(x + rng.choice([0, 0, 0.2]), y).buffer(h.diameter / 2 + rng.choice([-0.05, 0.1, 0.3]), 16))
    return geoms


def _copper(seed):
    rng = random.Random(seed)
    holes = []
    for _ in range(40):
        x, y, d = rng.uniform(1, 19), rng.uniform(1, 19), rng.choice([0.0, 0.3, 0.6, 1.0])
        holes.append(Hole(Point(x, y).buffer(d / 2, 32) if d else Point(x, y).buffer(0), d, rng.random() < 0.8, (x, y)))
    items = [(l, g) for l in LAYERS for g in _layer(rng, holes)]
    cu = Copper(LAYERS, items, holes, _UF(len(items) + len(holes)))
    for h in holes:
        if not h.plated:
            cu.hole_layers.append(frozenset())
        else:   # through, or a blind via from the top
            cu.hole_layers.append(frozenset(LAYERS if rng.random() < 0.7 else LAYERS[:2]))
    for l in LAYERS:
        idx = [i for i, (li, _) in enumerate(items) if li == l]
        geoms = [items[i][1] for i in idx]
        cu.trees[l] = (STRtree(geoms), idx, geoms)
    return cu


SEEDS = range(8)


@pytest.mark.parametrize("seed", SEEDS)
def test_touching_pairs_are_those_of_the_intersects_query(seed):
    cu = _copper(seed)
    for tree, _idx, geoms in cu.trees.values():
        ref = {(k, j) for k, j in tree.query(geoms, predicate="intersects").T.tolist() if k < j}
        assert set(zip(*(a.tolist() for a in _touching(tree, geoms)))) == ref
        hole_geoms = [h.geom for h in cu.holes]
        ref = set(map(tuple, tree.query(hole_geoms, predicate="intersects").T.tolist()))
        assert set(zip(*(a.tolist() for a in _touching(tree, geoms, hole_geoms)))) == ref


def _join(cu):
    for tree, idx, geoms in cu.trees.values():
        for k, j in zip(*(a.tolist() for a in _touching(tree, geoms))):
            cu.uf.union(idx[k], idx[j])
    for h_i, h in enumerate(cu.holes):
        if h.plated and h.diameter >= MIN_HOLE_MM:
            for l, (tree, idx, _) in cu.trees.items():
                if cu.joins(h_i, l):
                    for j in tree.query(h.geom, predicate="intersects"):
                        cu.uf.union(cu.hole_base + h_i, idx[j])


def _old_breakouts(cu, full=0.99):
    out = []
    for h_i, h in enumerate(cu.holes):
        if not h.plated or h.diameter < MIN_HOLE_MM or h.geom.is_empty:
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


@pytest.mark.parametrize("seed", SEEDS)
def test_breakouts_are_those_of_the_plain_way(seed):
    cu = _copper(seed)
    old = _old_breakouts(cu)
    assert find_breakouts(cu) == old
    assert old   # the random boards do have holes that break out


@pytest.mark.parametrize("seed", SEEDS)
def test_covered_fraction_is_that_of_the_plain_way(seed):
    rng = random.Random(seed)
    cu = _copper(seed)
    for tree, _idx, geoms in cu.trees.values():
        for _ in range(60):
            x, y, r = rng.uniform(-1, 21), rng.uniform(-1, 21), rng.uniform(0.05, 1.0)
            g = box(x - r, y - r / 3, x + r, y + r / 3)
            near = [geoms[j] for j in tree.query(g, predicate="intersects")]
            old = unary_union(near).intersection(g).area / g.area if near else 0.0
            assert covered_fraction(tree, geoms, g) == pytest.approx(old, abs=1e-9)


@pytest.mark.parametrize("seed", SEEDS)
@pytest.mark.parametrize("r", [0.25, 0.55, 2.05])
def test_gap_window_is_that_of_the_buffer(seed, r):
    cu = _copper(seed)
    for tree, _idx, geoms in cu.trees.values():
        for g in geoms:
            assert _window(tree, g, r) == tree.query(g.buffer(r)).tolist()


def test_gap_window_with_an_item_between_the_buffer_and_the_grown_box():
    # a corner whose round join has no point exactly at 0 degrees: the buffer stops short of x = 1 + r
    g = Polygon([(1, 0), (1 - math.cos(math.radians(50)), math.sin(math.radians(50))),
                 (1 - math.cos(math.radians(40)), -math.sin(math.radians(40)))])
    r = 0.25
    reach = g.buffer(r).bounds[2]
    assert 1 + r * 0.9988 < reach < 1 + r
    between = box((reach + 1 + r) / 2, -0.01, 2, 0.01)   # left edge between the buffer and the grown box
    geoms = [g, between]
    tree = STRtree(geoms)
    assert tree.query(g.buffer(r)).tolist() == [0]
    assert _window(tree, g, r) == [0]


def _old_gaps(cu, net_of, report):
    clearance = {}
    for l, (tree, idx, geoms) in cu.trees.items():
        best, below = None, 0
        seen = set()
        for k, gk in enumerate(geoms):
            rk = cu.cluster(idx[k])
            for j in tree.query(gk.buffer(report + 0.05)):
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
                if d < report - 1e-6 and key not in seen:
                    seen.add(key)
                    below += 1
        clearance[l] = {"min": best, "pairs_below_report_threshold": below, "report_threshold_mm": report}
    return clearance


@pytest.mark.parametrize("seed", SEEDS)
@pytest.mark.parametrize("report", [0.2, 0.5])
def test_copper_gaps_are_those_of_the_plain_way(seed, report):
    cu = _copper(seed)
    _join(cu)
    roots = [cu.cluster(i) for i in range(len(cu.items))]
    net_of = {r: f"N{n}" for n, r in enumerate(sorted(set(roots))[::2])}   # some pieces named, the others islands
    old = _old_gaps(cu, net_of, report)
    assert copper_gaps(cu, roots, net_of, report) == old
    assert any(v["pairs_below_report_threshold"] for v in old.values())
