"""Read an IPC-D-356 netlist: pads, vias and the net of each, from any CAD tool that exports one.

The normative IPC-D-356A/B documents are sold by IPC and were not available when this was written.
# ASSUMPTION: the format below is taken from the exporters and the files they write, not from the standard:
#   KiCad pcbnew/exporters/export_d356.cpp (current source) and KiCad 10.0.4 output on 19 public demo boards;
#   the EAGLE user language program ipc-d-356.ulp (github.com/butterwick/EagleLibrary);
#   LibrePCB libs/librepcb/core/export/d356netlistgenerator.cpp (commit 1a5dd68, 2026-05-04);
#   the reader in gerbonara src/gerbonara/ipc356.py; R. Nedbal, "IPC-D-356 Simplified" (DownStream Technologies);
#   and the files of 3 public Altium, 2 Allegro, 1 DipTrace and 1 LibrePCB boards (docs/other-cad.md).
# They agree on: records starting with an operation code in columns 1-3 (317 through-hole pad or via, 327 surface
# pad, 367 non-plated hole), the net name in columns 4-17, the reference in 21-26, "-" and the pin in 27-31,
# and "999" ending the file. They do not agree on the columns after 32 (KiCad 10.0.4 and the current KiCad source
# place the solder-mask field one column apart; Altium writes the plated flag P / U on surface pads, with no drill
# size) or on the unit of the drill size (KiCad 0.0001 inch, the EAGLE program 0.001 inch). So the fields after
# column 32 are read by their letters (D, P / U, A, X, Y), and the drill size is not used.
#
# Units: "UNITS CUST 0" is 0.0001 inch (KiCad, EAGLE, Allegro, DipTrace files; Nedbal). "UNITS CUST 1" is
# millimetres with every length in micrometres (LibrePCB writes "Millimeters / degrees" and toMicrometers();
# gerbonara reads 0.001 mm; Allegro and Altium write it too).
# ASSUMPTION: "UNITS CUST" with no number (Altium) is 0.0001 inch, as gerbonara reads it. Checked on the two
# Altium boards that write it: their plated holes land on the drill hits at this scale (docs/other-cad.md).
#
# Records skipped, because they carry nothing this check uses: 379 (nets next to each other, gerbonara
# "adjacency") and 389 (the board outline), each with the lines that continue it.
# A line with 0 in column 1 continues the record before it (gerbonara joins it to that record; LibrePCB writes
# 027 after a 307 blind via, Allegro 017 after a 317 pad, Altium 099 after a 327 pad). Its content is not used,
# so it must repeat the net and the position of the record it continues, or the file is not checked.
#
# Anything else (other units, blind / buried via records 307, conductor records 378, unknown codes) stops the
# reader (exit 2) rather than being skipped.

Positions are returned in the IPC file's own frame (y up). ``align`` finds the offset to the drill files.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from shapely.geometry import Point
from shapely.strtree import STRtree

from .gerber import UnsupportedInput
from .kicad import Netlist, Pad, Via

UNITS_MM = {"CUST 0": 0.0001 * 25.4, "CUST": 0.0001 * 25.4, "CUST 1": 0.001}   # mm per unit, see above
NAME_FIELD = 14                  # columns 4-17
_FIELDS = re.compile(r"^\s*(D\s*\d+\s*)?([PU])?\s*A\s*(\d+)\s*X\s*([+-]?)\s*(\d+)\s*Y\s*([+-]?)\s*(\d+)")
_XY = re.compile(r"X\s*([+-]?)\s*(\d+)\s*Y\s*([+-]?)\s*(\d+)")
_SKIPPED = {379: "nets next to each other", 389: "the board outline"}


@dataclass
class D356Record:
    op: int
    net: str | None              # None for N/C
    ref: str
    pin: str
    plated: bool | None          # None: no hole
    access: int
    xy: tuple[float, float]      # mm, the file's frame
    line: int
    raw: str = ""                # the net field as written ("" or N/C: no net; an alias before it is replaced)


@dataclass
class D356:
    path: Path
    records: list[D356Record]
    aliases: dict[str, str] = field(default_factory=dict)
    full_names: set[str] = field(default_factory=set)   # net names that fill the 14-column field: maybe cut short
    skipped: dict[int, int] = field(default_factory=dict)   # record code -> how many were skipped (_SKIPPED)


def read_ipc356(path: str | Path) -> D356:
    path = Path(path)
    text = path.read_text(encoding="ascii", errors="replace")
    units = None
    aliases = {}
    records = []
    skipped: dict[int, int] = {}
    parent = None                # the record a 0xx line continues: a D356Record, a skipped code, or None
    ended = False
    for no, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip("\r\n")
        if not line.strip() or ended:
            continue
        if line.startswith("C"):
            continue
        if line.startswith("P"):
            body = line[1:].strip()
            m = re.match(r"UNITS\s+(.*\S)", body)
            if m:
                said = re.sub(r"\s+", " ", m.group(1).upper())
                if units is not None and said != units:
                    raise UnsupportedInput(f"{path.name} line {no}: units given twice ({units!r}, then {said!r})")
                units = said
            m = re.match(r"NNAME(\S+)\s+(.*\S)", body)
            if m:
                aliases[m.group(1)] = m.group(2)
            parent = None
            continue
        if line.startswith("999"):
            ended = True
            continue
        if not line[:3].isdigit():
            raise UnsupportedInput(f"{path.name} line {no}: unknown record {line[:12]!r}")
        op = int(line[:3])
        if line[0] == "0":
            if parent is None:
                raise UnsupportedInput(f"{path.name} line {no}: continuation record {line[:3]} with no record before it")
            if isinstance(parent, D356Record):
                _same_as_parent(path, no, line, parent, units)
            continue
        if op in _SKIPPED:
            skipped[op] = skipped.get(op, 0) + 1
            parent = op
            continue
        if op not in (317, 327, 367):
            raise UnsupportedInput(f"{path.name} line {no}: record type {line[:3]} is not supported "
                                   "(supported: 317, 327, 367; 379 and 389 are skipped)")
        if units not in UNITS_MM:
            raise UnsupportedInput(f"{path.name}: units {units or '(none given)'!r} are not supported (supported: "
                                   "CUST 0 and CUST, 0.0001 inch; CUST 1, 0.001 mm)")
        line = line.ljust(32)
        net = line[3:17].rstrip()
        ref = line[20:26].strip()
        pin = line[27:31].strip() if line[26] == "-" else ""
        m = _FIELDS.match(line[32:])
        if not m:
            raise UnsupportedInput(f"{path.name} line {no}: could not read the access and position fields")
        hole, plated, access, sx, x, sy, y = m.groups()
        xy = _mm(units, sx, x, sy, y)
        records.append(D356Record(op, None if net in ("N/C", "") else aliases.get(net, net), ref, pin,
                                  (plated != "U") if hole else None, int(access), xy, no,
                                  "" if net == "N/C" else net))
        parent = records[-1]
    if units not in UNITS_MM:
        raise UnsupportedInput(f"{path.name}: units {units or '(none given)'!r} are not supported (supported: "
                               "CUST 0 and CUST, 0.0001 inch; CUST 1, 0.001 mm)")
    if not records:
        raise UnsupportedInput(f"{path.name}: no test records (317 / 327)")
    full = {r.net for r in records if r.net and len(r.net) >= NAME_FIELD and r.net not in aliases.values()}
    return D356(path, records, aliases, full, skipped)


def _mm(units, sx, x, sy, y) -> tuple[float, float]:
    k = UNITS_MM[units]
    return (-1 if sx == "-" else 1) * int(x) * k, (-1 if sy == "-" else 1) * int(y) * k


def _same_as_parent(path: Path, no: int, line: str, parent: D356Record, units: str) -> None:
    """A continuation line is not read: it must not name another net or another place than its record."""
    net = line[3:17].rstrip()
    if net not in ("", "N/C", parent.raw):
        raise UnsupportedInput(f"{path.name} line {no}: continuation record {line[:3]} names net {net!r}, but the "
                               f"record it continues (line {parent.line}) is on {parent.raw or 'N/C'!r}")
    m = _XY.search(line[32:])
    if m:
        x, y = _mm(units, *m.groups())
        if abs(x - parent.xy[0]) > 1e-6 or abs(y - parent.xy[1]) > 1e-6:
            raise UnsupportedInput(f"{path.name} line {no}: continuation record {line[:3]} is at another position "
                                   f"than the record it continues (line {parent.line})")


# ----------------------------------------------------------------------------- alignment with the drill files
ALIGN_TOL_MM = 0.01      # a D-356 hole and a drill hit coincide (D-356 resolution 2.54 um, drill file 1-2.54 um)
# ASSUMPTION: an offset is accepted when at least 90 % of the plated holes of the D-356 land on a plated drill hit,
# and no other offset comes within 10 points of it. A few holes may be missing on purpose (that is what
# VIA-NO-HOLE reports); a regular grid of holes could otherwise fit at a shifted offset.
ALIGN_MIN = 0.9
ALIGN_MARGIN = 0.1


def align(d: D356, drill_xy: list[tuple[float, float]]) -> tuple[tuple[float, float], int, int]:
    """Offset (dx, dy) in mm that puts the D-356 plated holes onto the drill hits: gerber = d356 + offset.
    Returns (offset, holes matched, plated holes in the D-356)."""
    ours = [r.xy for r in d.records if r.plated]
    if not ours:
        raise UnsupportedInput(f"{d.path.name}: no plated holes to align with the drill files; "
                               "pass --ipc356-offset DX,DY (mm)")
    if not drill_xy:
        raise UnsupportedInput("no plated drill hits to align the IPC-D-356 with")
    tree = STRtree([Point(p) for p in drill_xy])

    def score(off, pts):
        n = 0
        for x, y in pts:
            q = Point(x + off[0], y + off[1])
            if any(Point(drill_xy[i]).distance(q) <= ALIGN_TOL_MM for i in tree.query(q.buffer(ALIGN_TOL_MM))):
                n += 1
        return n

    # Vote: each of K reference holes proposes the offsets to every drill hit; the true offset is proposed by
    # (nearly) all of them. Votes are binned on a 0.05 mm grid and read with their neighbours, since the true
    # offsets differ by the files' few-micron resolution.
    refs = list(dict.fromkeys(ours))
    refs = refs[:: max(1, len(refs) // 20)][:20]
    cell = 0.05
    bins: dict[tuple[int, int], set] = {}
    pairs: dict[tuple[int, int], list] = {}
    for k, (rx, ry) in enumerate(refs):
        for hx, hy in drill_xy:
            c = (round((hx - rx) / cell), round((hy - ry) / cell))
            bins.setdefault(c, set()).add(k)
            pairs.setdefault(c, []).append((hx - rx, hy - ry))

    def votes(c):
        return len(set().union(*(bins.get((c[0] + i, c[1] + j), set()) for i in (-1, 0, 1) for j in (-1, 0, 1))))
    top = sorted(bins, key=votes, reverse=True)[:5]
    ranked = []
    for c in top:
        near = sorted(pairs[c])
        ranked.append(near[len(near) // 2])   # a real offset from this cell
    full = sorted(((score(o, ours), o) for o in ranked), reverse=True)
    best_n, best = full[0]
    second = next((n for n, o in full[1:] if abs(o[0] - best[0]) > ALIGN_TOL_MM or abs(o[1] - best[1]) > ALIGN_TOL_MM), 0)
    if best_n < ALIGN_MIN * len(ours) or best_n - second < ALIGN_MARGIN * len(ours):
        raise UnsupportedInput(
            f"{d.path.name}: could not align with the drill files (best offset {best} mm matches {best_n} of "
            f"{len(ours)} plated holes, next best {second}); pass --ipc356-offset DX,DY (mm) if the origins are known")
    # refine: the mean offset of the matched holes, so the result does not depend on which pair was voted for
    dx, dy = [], []
    for x, y in ours:
        q = Point(x + best[0], y + best[1])
        for i in tree.query(q.buffer(ALIGN_TOL_MM)):
            if Point(drill_xy[i]).distance(q) <= ALIGN_TOL_MM:
                dx.append(drill_xy[i][0] - x)
                dy.append(drill_xy[i][1] - y)
                break
    return (sum(dx) / len(dx), sum(dy) / len(dy)), best_n, len(ours)


# ----------------------------------------------------------------------------- to netcheck's inputs
def to_netcheck(d: D356, offset: tuple[float, float], n_copper: int):
    """Pads (Gerber frame), vias and a netlist for ``run_netcheck``, notes about what was adapted, and the original
    name of every pad renamed REF#n."""
    from .kicad import copper_name
    pads, vias, pins, refs, notes = [], [], {}, set(), []
    seen: dict[tuple[str, str], set] = {}
    for r in d.records:
        # a non-plated hole is no pad: no copper is needed there, and none joins the layers through it. KiCad writes
        # one as 367 with U (pcbnew/exporters/export_d356.cpp), Altium as 317 with U ("U=unplated", column 38)
        if r.op == 367 or r.plated is False:
            continue
        xy = (r.xy[0] + offset[0], r.xy[1] + offset[1])
        if r.op == 317 and r.ref.upper() == "VIA" and not r.pin:
            vias.append(Via(xy, 0.0, None))
            continue
        if r.op == 327:
            if r.access == 1:
                layers = (copper_name(1, n_copper),)
            elif r.access >= n_copper:   # the bottom: KiCad writes the layer count, EAGLE 16
                layers = (copper_name(n_copper, n_copper),)
            else:
                raise UnsupportedInput(f"{d.path.name} line {r.line}: surface pad on inner layer access A{r.access:02d}")
            kind = "smd"
        else:
            layers, kind = ("*.Cu",), "thru_hole"
        seen.setdefault((r.ref, r.pin), set()).add(r.net)
        pads.append(Pad(r.ref, r.pin, kind, xy, layers, net=r.net))
        refs.add(r.ref)
    # references are cut to 6 columns and pins to 4: different parts can end up with one name
    clash = {k for k, nets in seen.items() if len(nets) > 1}
    origin = {}
    if clash:
        count: Counter = Counter()
        for p in pads:
            if (p.ref, p.pin) in clash:
                count[(p.ref, p.pin)] += 1
                was = p.name
                p.ref = f"{p.ref}#{count[(p.ref, p.pin)]}"
                origin[p.name] = was
                refs.add(p.ref)
        notes.append(f"{len(clash)} pad names occur with different nets (two parts whose references were cut to 6 "
                     "characters, or one part repeating a pad number): renamed REF#n")
    for p in pads:
        if p.net is not None:
            pins[(p.ref, p.pin)] = p.net
        p.net = None
    for op, k in sorted(d.skipped.items()):
        notes.append(f"{k} record{'s' if k > 1 else ''} {op} ({_SKIPPED[op]}) not read: not needed for this check")
    if d.full_names:
        notes.append(f"{len(d.full_names)} net names fill the 14-character field and may have been cut short: "
                     "two nets cut to the same name are read as one")
    return pads, vias, Netlist(pins, refs, None), notes, origin


# ----------------------------------------------------------------------------- does the file list every pad?
# A file that lists only some pads (Altium and other tools export "test point reports" in this format, and a file
# exported before the board last changed misses the new pads) cannot show an open or a short at the pads it leaves
# out, and would pass. So every pad and via flash of the copper layers, and every plated hole of the drill files,
# must have a record of the file on it. A plated hole inside a pad that has one counts too: LibrePCB gives a pad
# with several holes (and slots) one record.
# ASSUMPTION: a record is on a flash when it lies on the flash's shape or within 0.05 mm of it, the distance netcheck
# accepts between a pad's centre and its copper (netcheck._pad_cluster). KiCad places a custom pad's record at its
# anchor, which may sit just outside the pad's shape (0.02 mm on One-Air-Max). Pads drawn as regions or strokes,
# not flashed, are not counted.
LISTED_TOL_MM = 0.05
UNLISTED_ADVICE = "export the IPC-D-356 netlist with every pad and via"


def listed_points(d: D356, offset: tuple[float, float], n_copper: int) -> list[tuple[tuple[float, float], str]]:
    """Every record of the file (non-plated holes too), in the Gerber frame, with the copper it is on: "all" (a
    through-hole pad, via or hole), "top" or "bot" (a surface pad), "inner" (a surface pad on an inner layer)."""
    out = []
    for r in d.records:
        xy = (r.xy[0] + offset[0], r.xy[1] + offset[1])
        if r.op != 327:
            side = "all"
        else:
            side = "top" if r.access == 1 else "bot" if r.access >= n_copper else "inner"
        out.append((xy, side))
    return out


def unlisted(cu, listed: list[tuple[tuple[float, float], str]]) -> dict:
    """The flashes of the copper layers and the plated holes that no record of the file is on (``cu``: the board's
    ``netcheck.Copper``)."""
    pts: dict[str, list] = {"all": [], "top": [], "bot": []}
    for xy, side in listed:
        if side in pts:
            pts[side].append(Point(xy))
    n = len(cu.layers)
    flashes, no_flash, total, pads = [], [], 0, []
    for i, layer in enumerate(cu.layers):
        sides = ["all"] + (["top"] if i == 0 else []) + (["bot"] if i == n - 1 else [])
        group = [q for s in sides for q in pts[s]]
        tree = STRtree(group) if group else None
        shapes = cu.flash_shapes.get(layer, [])
        if not shapes and any(pts[s] for s in sides[1:]):
            no_flash.append(layer)
        for xy, shape in zip(cu.flashes.get(layer, []), shapes):
            total += 1
            if tree is None or not len(tree.query(shape, predicate="dwithin", distance=LISTED_TOL_MM)):
                flashes.append({"layer": layer, "xy": [round(xy[0], 3), round(xy[1], 3)]})
            else:
                pads.append(shape)
    tree = STRtree(pts["all"]) if pts["all"] else None
    in_pad = STRtree(pads) if pads else None   # a pad with several holes has one record (LibrePCB)
    holes, n_holes = [], 0
    for h in cu.holes:
        if not h.plated:
            continue
        n_holes += 1
        g = Point(h.xy) if h.geom.is_empty else h.geom
        if ((tree is None or not len(tree.query(g, predicate="dwithin", distance=LISTED_TOL_MM)))
                and (in_pad is None or not len(in_pad.query(g, predicate="intersects")))):
            holes.append({"xy": [round(h.xy[0], 3), round(h.xy[1], 3)], "drill_mm": round(h.diameter, 3)})
    return {"flashes": total, "plated_holes": n_holes, "unlisted_flashes": flashes, "unlisted_holes": holes,
            "layers_without_flashes": no_flash}


def unlisted_message(u: dict) -> str | None:
    """Why the check cannot pass when the file does not list every pad, or None when it does."""
    f, h, nf = u["unlisted_flashes"], u["unlisted_holes"], u["layers_without_flashes"]
    if not (f or h or nf):
        return None
    parts = []
    if f:
        at = "; ".join(f"{e['layer']} ({e['xy'][0]:.3f}, {e['xy'][1]:.3f})" for e in f[:5])
        parts.append(f"{len(f)} of the {u['flashes']} pad and via flashes of the copper layers have no record of the "
                     f"IPC-D-356 on them (at, in the Gerber frame, mm: {at}{' ...' if len(f) > 5 else ''})")
    if h:
        at = "; ".join(f"({e['xy'][0]:.3f}, {e['xy'][1]:.3f})" for e in h[:5])
        parts.append(f"{len(h)} of the {u['plated_holes']} plated holes of the drill files have none (at {at}"
                     f"{' ...' if len(h) > 5 else ''})")
    if nf:
        parts.append(f"{', '.join(nf)} carries surface pads of the IPC-D-356 but no flashed pads, so it cannot be "
                     "told whether the file lists every pad there")
    return ("; ".join(parts) + ". A file that lists only some pads (a test point report, or one exported before the "
            "board last changed) cannot show opens and shorts at the pads it leaves out: " + UNLISTED_ADVICE)


def same_pad_shorts(shorts: list[dict], origin: dict[str, str]) -> tuple[list[dict], list[str]]:
    """Split off SHORTs whose pads are all one pad name repeated with different nets (KiCad gives each copy of a
    repeated, unconnected pad number its own net, e.g. a thermal pad and its vias, while the footprint's copper joins
    them). Returns the remaining shorts and a warning for each one split off."""
    keep, warn = [], []
    for s in shorts:
        names = {origin.get(p, p) for p in s["pads"]}
        if len(names) == 1 and all(p in origin for p in s["pads"]):
            warn.append(f"{len(s['pads'])} pads named {next(iter(names))} carry {len(s['nets'])} different nets in the "
                        "IPC-D-356 but share one piece of copper (one part repeating a pad number, e.g. a thermal pad "
                        "and its vias): not a design fault, but an electrical test using this file may flag it")
        else:
            keep.append(s)
    return keep, warn
