"""SHIFT: a copper, solder mask or paste layer drawn away from where the board puts its pads.

KiCad flashes every pad at the centre of its shape (the pad's position moved by its drill offset) and every via at
its position, on the copper, mask and paste layers alike. On the 20 public KiCad boards (KiCad 10.0.4, default
Gerber options) each of 91262 copper, 21986 mask and 14605 paste flashes is within 0.001 mm of a pad centre or a via
of the board. A layer whose flashes sit off the board's pads by one common offset was therefore moved after it was
plotted (edited, merged or panelised by another tool) or plotted with another origin, even when the offset is too
small to change connectivity or to uncover a pad.

Each flash is paired with every pad centre (and via, on copper and mask layers) of that layer within SEARCH_MM, and
the offset that most flashes share is taken: a vote, so a shift as large as the pitch of the pads is still measured
right, and a row of fine-pitch pads (each flash also one pitch from its neighbour's pad) does not outvote the true
offset. A layer is

 - shifted (SHIFT, a failure) when at least MIN_AGREE of its flashes share an offset longer than SHIFT_TOL_MM;
 - in place when that shared offset is within SHIFT_TOL_MM;
 - not compared (a NOTE) when it has fewer than MIN_FLASHES flashes, or no offset is shared by MIN_AGREE of them
   (a file that is not this board's layer; the other checks report what is wrong with it).

A shift longer than SEARCH_MM is not measured (a NOTE), or, where a row of pads lines up with it, measured short by
whole pitches (still a SHIFT); NO-COPPER, BREAKOUT, OPEN, MASK and PASTE fail such a layer anyway. Only the position of the
layer is judged here; PAD-PARTIAL, MASK and PASTE judge what is drawn.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import shapely
from shapely.strtree import STRtree

# ASSUMPTION: the four values below are this tool's choices. KiCad writes coordinates to 0.000001 mm; SHIFT_TOL_MM is
# the same as the tolerance for a hole's position (netcheck VIA_HOLE_TOL_MM).
SHIFT_TOL_MM = 0.01    # flashes this close to the shared offset agree with it; a shared offset longer than this fails
SEARCH_MM = 1.0        # a flash is paired with the board's pads and vias within this distance (larger shifts: see above)
MIN_FLASHES = 2        # a layer with fewer flashes is not compared
MIN_AGREE = 0.5        # share of a layer's flashes that must agree on one offset


@dataclass
class ShiftResult:
    shifts: list[dict] = field(default_factory=list)      # one per shifted layer
    compared: list[str] = field(default_factory=list)     # layers whose position was judged (shifted or not)
    notes: list[str] = field(default_factory=list)        # layers not compared, and why


def layer_offset(flashes, points) -> tuple[float, float, int] | None:
    """(dx, dy, flashes that agree) for the offset flash - point that most flashes share (Gerber frame, mm); None when
    no flash has a point within SEARCH_MM."""
    if not len(flashes) or not len(points):
        return None
    f = np.asarray(flashes, dtype=float)
    p = np.asarray(points, dtype=float)
    fi, pj = STRtree(shapely.points(p)).query(shapely.points(f), predicate="dwithin", distance=SEARCH_MM)
    if not len(fi):
        return None
    off = f[fi] - p[pj]
    # vote cells SHIFT_TOL_MM wide, centred on its multiples (an offset of 0 with rounding noise either side stays in
    # one cell); one vote per flash and cell
    cells = np.rint(off / SHIFT_TOL_MM).astype(np.int64)
    voted = np.unique(np.column_stack([cells, fi]), axis=0)
    # a shared offset may still fall on the edge of two cells: each cell is counted with its eight neighbours, one vote
    # per flash. Along a row of pads, the offsets by whole pitches get votes too, but never more than the true one.
    around = np.unique(np.concatenate([voted + (i, j, 0) for i in (-1, 0, 1) for j in (-1, 0, 1)]), axis=0)
    ids, counts = np.unique(around[:, :2], axis=0, return_counts=True)
    c = ids[np.lexsort((np.abs(ids).sum(axis=1), -counts))[0]]   # most votes; of equals, the shortest offset
    m = np.median(off[(np.abs(cells - c) <= 1).all(axis=1)], axis=0)
    near = np.hypot(*(off - m).T) <= SHIFT_TOL_MM
    if not near.any():
        return float(m[0]), float(m[1]), 0
    dx, dy = np.median(off[near], axis=0)
    return float(dx), float(dy), len(np.unique(fi[near]))


def board_points(layer: str, pads, vias) -> list[tuple[float, float]]:
    """Where the board flashes something on a layer (Gerber frame): the centre of every pad on it, and every via on
    copper and mask layers (an untented via has a mask opening). ``pads``: maskpaste TechPads."""
    inner = layer.startswith("In") and layer.endswith(".Cu")
    pts = [p.xy_gerber for p in pads if p.on(layer) or (inner and p.on("*.Cu"))]
    if not layer.endswith(".Paste"):
        pts += [v.xy for v in vias]
    return pts


def find_shifts(layers: dict[str, list], pads, vias) -> ShiftResult:
    """``layers``: layer name -> its flashes (Gerber frame, mm), for every layer file to judge."""
    out = ShiftResult()
    for layer, flashes in layers.items():
        n = len(flashes)
        points = board_points(layer, pads, vias)
        if not n and not board_points(layer, pads, []):
            # no pad on it and nothing flashed (bottom paste of a top-only board; mask over tented vias only)
            continue
        if n < MIN_FLASHES:
            out.notes.append(f"position of {layer} not compared (SHIFT): {n} pad or via flashes in its file, "
                             f"at least {MIN_FLASHES} needed")
            continue
        got = layer_offset(flashes, points)
        if got is None or got[2] < MIN_AGREE * n:
            best = 0 if got is None else got[2]
            out.notes.append(f"position of {layer} not compared (SHIFT): no common offset from the board's pads; at "
                             f"best {best} of its {n} flashes agree on one")
            continue
        dx, dy, agree = got
        out.compared.append(layer)
        if math.hypot(dx, dy) > SHIFT_TOL_MM:
            out.shifts.append({"layer": layer, "offset_kicad": [round(dx, 4), round(-dy, 4) + 0.0],
                               "mm": round(math.hypot(dx, dy), 4), "flashes": n, "agree": agree})
    return out
