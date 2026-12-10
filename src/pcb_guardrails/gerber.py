"""Gerber (RS-274X / X2) and Excellon drill parsing into shapely geometry.

Supports the subset that KiCad and most modern CAD tools emit. Anything outside that subset raises
``UnsupportedInput`` instead of being silently skipped: a checker that ignores what it does not
understand will report a broken board as clean.

All returned coordinates are millimetres in the Gerber frame (y up).
"""
from __future__ import annotations

import fnmatch
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from shapely.affinity import rotate, scale, translate
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

ARC_STEP = math.pi / 32


class UnsupportedInput(ValueError):
    """The input uses a feature this tool does not implement. Never treat it as a pass."""


# ----------------------------------------------------------------------------- helpers
_SAFE_EXPR = re.compile(r"^[0-9.+\-*/() ]*$")


def _ev(expr: str, params: dict[int, float]) -> float:
    # fixed-point and parenthesised: repr() would write 1e-05 (KiCad emits 0.000010) and a negative value after an
    # operator must stay one operand
    e = re.sub(r"\$(\d+)", lambda m: f"({params.get(int(m.group(1)), 0.0):.12f})", re.sub(r"\s+", "", expr))
    e = e.replace("x", "*").replace("X", "*")
    if not _SAFE_EXPR.match(e):
        raise UnsupportedInput(f"aperture macro expression not understood: {expr!r}")
    return float(eval(e, {"__builtins__": {}}))  # noqa: S307 - restricted to arithmetic above


def _macro_shape(body: list[str], params: list[float]):
    P = {i + 1: v for i, v in enumerate(params)}
    add, clear = [], []
    for prim in body:
        prim = prim.strip()
        if not prim or prim.startswith("0"):
            continue
        if "=" in prim:
            k, v = prim.split("=", 1)
            P[int(k.strip()[1:])] = _ev(v, P)
            continue
        f = [_ev(x, P) for x in prim.split(",")]
        code = int(f[0])
        exposure = 1 if code in (6, 7) else f[1]   # moire and thermal have no exposure parameter: always on
        if code == 1:  # circle
            d, x, y = f[2], f[3], f[4]
            g = rotate(Point(x, y).buffer(d / 2, 32), f[5] if len(f) > 5 else 0, origin=(0, 0))
        elif code == 4:  # outline
            n = int(f[2])
            pts = [(f[3 + 2 * i], f[4 + 2 * i]) for i in range(n + 1)]
            g = rotate(Polygon(pts).buffer(0), f[3 + 2 * (n + 1)], origin=(0, 0))
        elif code == 5:  # polygon
            n, x, y, d, rot = int(f[2]), f[3], f[4], f[5], f[6]
            g = Polygon([(x + d / 2 * math.cos(2 * math.pi * k / n), y + d / 2 * math.sin(2 * math.pi * k / n)) for k in range(n)])
            g = rotate(g, rot, origin=(0, 0))
        elif code in (2, 20):  # vector line; 2 is "identical to primitive 20" (deprecated, spec 8.2.4)
            w, x1, y1, x2, y2, rot = f[2:8]
            g = rotate(LineString([(x1, y1), (x2, y2)]).buffer(w / 2, cap_style="flat"), rot, origin=(0, 0))
        elif code == 21:  # centre line (rectangle)
            w, h, x, y, rot = f[2:7]
            g = rotate(box(x - w / 2, y - h / 2, x + w / 2, y + h / 2), rot, origin=(0, 0))
        elif code == 22:  # lower left line: width, height, lower left x, y, rotation about the origin (spec 8.2.5)
            w, h, x, y, rot = f[2:7]
            g = rotate(box(x, y, x + w, y + h), rot, origin=(0, 0))
        elif code == 7:  # thermal: centre, outer and inner diameter, gap, rotation; gaps on the axes (spec 4.5.1.8)
            x, y, do, di, gap, rot = f[1:7]
            if not (do > di >= 0 and 0 <= gap < do / math.sqrt(2)):
                raise UnsupportedInput(f"thermal primitive with outer {do}, inner {di}, gap {gap} is not valid")
            ring = Point(x, y).buffer(do / 2, 32).difference(Point(x, y).buffer(di / 2, 32)) if di > 0 else \
                Point(x, y).buffer(do / 2, 32)
            cross = unary_union([box(x - do, y - gap / 2, x + do, y + gap / 2), box(x - gap / 2, y - do, x + gap / 2, y + do)])
            g = rotate(ring.difference(cross) if gap > 0 else ring, rot, origin=(0, 0))
        else:   # 6 (moire, deprecated) and anything else
            raise UnsupportedInput(f"aperture macro primitive {code} is not supported")
        (add if exposure >= 1 else clear).append(g)
    g = unary_union(add)
    return g.difference(unary_union(clear)) if clear else g


_HOLE_AT = {"C": 1, "R": 2, "O": 2, "P": 3}   # index of the optional round hole parameter
_MAX_PARAMS = {"C": 2, "R": 3, "O": 3, "P": 4}


def _aperture_shape(kind: str, p: list[float], macros: dict[str, list[str]]):
    """Standard apertures C, R, O, P with their optional round hole, and macro apertures. The hole is the last
    parameter, centred on the aperture; for P it comes after the rotation. The hole "must strictly fit within the
    standard aperture" and is not part of it: what lies under it stays (Gerber Layer Format Specification 2026.05,
    4.4.1-4.4.6, pp. 52-57). The deprecated rectangular hole (an extra parameter) stops the check."""
    if kind in _MAX_PARAMS:
        if len(p) > _MAX_PARAMS[kind] or len(p) < (1 if kind == "C" else 2):
            raise UnsupportedInput(f"standard aperture {kind} with {len(p)} parameters is not understood")
        hole = p[_HOLE_AT[kind]] if len(p) > _HOLE_AT[kind] else None
        g = _solid_aperture(kind, p)
        if hole is None:
            return g
        h = Point(0, 0).buffer(hole / 2, 32)
        if hole <= 0 or not g.contains_properly(h):
            raise UnsupportedInput(f"aperture {kind} {p}: the hole does not fit strictly inside the aperture")
        return g.difference(h)
    if kind in macros:
        return _macro_shape(macros[kind], p)
    raise UnsupportedInput(f"aperture type {kind!r} is not defined")


def _solid_aperture(kind: str, p: list[float]):
    if kind == "C":
        return Point(0, 0).buffer(p[0] / 2, 32)
    if kind == "R":
        return box(-p[0] / 2, -p[1] / 2, p[0] / 2, p[1] / 2)
    if kind == "O":
        w, h = p[0], p[1]
        if w >= h:
            return LineString([(-(w - h) / 2, 0), ((w - h) / 2, 0)]).buffer(h / 2, 32)
        return LineString([(0, -(h - w) / 2), (0, (h - w) / 2)]).buffer(w / 2, 32)
    d, n = p[0], int(p[1])   # P
    r0 = math.radians(p[2]) if len(p) > 2 else 0.0
    return Polygon([(d / 2 * math.cos(r0 + 2 * math.pi * k / n), d / 2 * math.sin(r0 + 2 * math.pi * k / n)) for k in range(n)])


def _arc_points(x, y, nx, ny, i, j, ccw, max_err=None):
    """Points along an arc. ``max_err`` (mm, file units): also use enough points that no chord is further than that
    from the true arc (the board outline needs this; copper does not)."""
    cx, cy = x + i, y + j
    r = math.hypot(x - cx, y - cy)
    a0, a1 = math.atan2(y - cy, x - cx), math.atan2(ny - cy, nx - cx)
    if ccw:
        if a1 <= a0:
            a1 += 2 * math.pi
    elif a1 >= a0:
        a1 -= 2 * math.pi
    if abs(nx - x) < 1e-9 and abs(ny - y) < 1e-9:  # full circle
        a1 = a0 + (2 * math.pi if ccw else -2 * math.pi)
    k = max(8, int(abs(a1 - a0) / ARC_STEP))
    if max_err and r > max_err:
        k = max(k, math.ceil(abs(a1 - a0) / (2 * math.acos(1 - max_err / r))))
    pts = [(cx + r * math.cos(a0 + (a1 - a0) * t / k), cy + r * math.sin(a0 + (a1 - a0) * t / k)) for t in range(k + 1)]
    pts[0], pts[-1] = (x, y), (nx, ny)   # exact end points, so an outline of lines and arcs closes
    return pts


def file_function(text: str) -> tuple[str, ...] | None:
    """X2 ``TF.FileFunction`` (in a %TF% command or KiCad's ``G04 #@! TF`` comment form)."""
    m = re.search(r"TF\.FileFunction,([^*%\n]+)", text)
    return tuple(s.strip() for s in m.group(1).split(",")) if m else None


# ----------------------------------------------------------------------------- Gerber
@dataclass
class GerberLayer:
    path: Path
    function: tuple[str, ...] | None
    objects: list = field(default_factory=list)          # shapely geometries, one per flash / stroke / region
    stroke_widths: dict[float, int] = field(default_factory=dict)  # circular-aperture D01 strokes: width -> count
    lines: list = field(default_factory=list)            # centre lines of the strokes and region boundaries
    flashes: list = field(default_factory=list)          # (x, y) of every dark flash, mm, in file order
    flash_shapes: list = field(default_factory=list)     # the aperture shape of each of those flashes, placed


_SELECT = re.compile(r"(G54)?D(\d+)")
_OPERATION = re.compile(r"^(?:G55)?(G0[123])?(?:X(-?\d+))?(?:Y(-?\d+))?(?:I(-?\d+))?(?:J(-?\d+))?(D0?[123])?$")


def _image_default(body: str) -> bool:
    """A deprecated image command (AS, IP, IR, MI, OF, SF) that confirms the default and so changes nothing. Spec
    8.1: "Theoretically safer is to skip them if they confirm the default and throw an error on any other use"."""
    m = re.fullmatch(r"MI(?:A([01]))?(?:B([01]))?", body)
    if m:
        return "1" not in m.groups()
    m = re.fullmatch(r"OF(?:A([+-]?(?:\d+\.?\d*|\.\d+)))?(?:B([+-]?(?:\d+\.?\d*|\.\d+)))?", body)
    if m:
        return all(float(v) == 0 for v in m.groups() if v is not None)
    m = re.fullmatch(r"SF(?:A(\d+\.?\d*|\.\d+))?(?:B(\d+\.?\d*|\.\d+))?", body)
    if m:
        return all(float(v) == 1 for v in m.groups() if v is not None)
    return body in ("IPPOS", "ASAXBY", "IR0")


def parse_gerber(path: str | Path, arc_max_err: float | None = None) -> GerberLayer:
    """``arc_max_err`` (mm): approximate arcs to within this distance (default: a fixed angular step)."""
    path = Path(path)
    txt = path.read_text(encoding="utf-8", errors="replace")
    tokens = re.findall(r"%[^%]*%|[^%*]+\*", txt, re.S)
    macros: dict[str, list[str]] = {}
    aps: dict[int, tuple[str, list[float]]] = {}
    dec, unit = None, None   # from %FS% and %MO%: never assumed
    digits, zeros = 0, "lead"   # integer + decimal digits; "lead" / "trail" omitted, or None: none stated
    full = 0                    # coordinates read with every digit written (zeros None)
    plot = False                # D01 was the last operation: coordinates without an operation are D01 (spec 8.3)
    single_quadrant = False     # G74
    ended = False
    cur = None
    x = y = 0.0
    interp = "G01"
    region, reg_pts, reg_polys = False, [], []
    objs, widths, cache = [], {}, {}   # objs: (dark: bool, geometry) in file order
    lines = []
    flashes = []
    flash_shapes = []
    dark = True

    def num(s):
        nonlocal full
        if dec is None:
            raise UnsupportedInput(f"{path.name}: coordinates before the format statement (%FS...%)")
        if zeros == "lead":
            return int(s) / 10 ** dec
        sign, d = (-1, s[1:]) if s.startswith("-") else (1, s)
        if zeros == "trail":   # "padded with zeros at the back until its length fits the coordinate format" (8.2.1.1)
            return sign * int(d.ljust(digits, "0")) / 10 ** dec
        if len(d) != digits:   # neither L nor T: readable only when every digit is written
            raise UnsupportedInput(f"{path.name}: the format statement omits neither leading nor trailing zeros (no L "
                                   f"or T), but coordinate {s} has {len(d)} digits instead of {digits}")
        full += 1
        return sign * int(d) / 10 ** dec

    def set_unit(u, said):
        nonlocal unit
        if unit is not None and unit != u:
            raise UnsupportedInput(f"{path.name}: the unit changes within the file ({said})")
        unit = u

    for tok in tokens:
        tok = tok.strip()
        if tok.startswith("%"):
            for body in (b for b in tok[1:-1].split("*") if b.strip()) if not tok.startswith("%AM") else [tok[1:-1]]:
                body = body.strip()
                if body.startswith("FS"):
                    # L leading / T trailing zeros omitted (T deprecated, 8.2.1.1); A absolute (I incremental is
                    # deprecated and not read, 8.2.1.2). Neither L nor T: read only coordinates with every digit.
                    m = re.fullmatch(r"FS([LT]?)(A)X(\d)(\d)Y(\d)(\d)", body)
                    if not m:
                        raise UnsupportedInput(f"{path.name}: format statement %{body}% is not supported (incremental "
                                               "notation and other options are not read)")
                    if m.group(3, 4) != m.group(5, 6):
                        raise UnsupportedInput(f"{path.name}: X and Y have different digit formats ({body})")
                    if dec is not None:
                        raise UnsupportedInput(f"{path.name}: a second format statement ({body}); FS must be used once")
                    dec, digits = int(m.group(4)), int(m.group(3)) + int(m.group(4))
                    zeros = {"L": "lead", "T": "trail", "": None}[m.group(1)]
                elif body.startswith("MO"):
                    if body not in ("MOIN", "MOMM"):
                        raise UnsupportedInput(f"{path.name}: unit statement %{body}% not understood")
                    set_unit(25.4 if body == "MOIN" else 1.0, f"%{body}%")
                elif body.startswith("AM"):
                    parts = body[2:].split("*")
                    macros[parts[0].strip()] = [p for p in parts[1:] if p.strip()]
                elif body.startswith("AD"):
                    m = re.fullmatch(r"ADD(\d+)([A-Za-z_$][A-Za-z0-9_.$]*),?(.*)", body.replace("\n", ""))
                    try:
                        d, kind, ps = int(m.group(1)), m.group(2), m.group(3)
                        aps[d] = (kind, [float(v) for v in ps.split("X")] if ps else [])
                    except (AttributeError, ValueError):
                        raise UnsupportedInput(f"{path.name}: aperture definition %{body}% not understood") from None
                elif body.startswith("LP"):
                    if body not in ("LPD", "LPC"):
                        raise UnsupportedInput(f"{path.name}: polarity %{body}% not understood")
                    dark = body == "LPD"
                elif body.startswith("SR"):
                    if body not in ("SR", "SRX1Y1I0J0", "SRX1Y1I0.0J0.0"):
                        raise UnsupportedInput(f"{path.name}: step-and-repeat (%SR%) is not supported")
                elif body.startswith(("LM", "LR", "LS")):
                    raise UnsupportedInput(f"{path.name}: %{body[:2]}% (mirror/rotate/scale) is not supported")
                elif body.startswith(("IN", "LN")):
                    pass   # image name, load name: "This is just a comment ... Ignore it" (spec 8.1)
                elif body.startswith(("AS", "IP", "IR", "MI", "OF", "SF")):
                    if not _image_default(body):   # %IPNEG%: "it is not clear how %IPNEG*% must be handled" (8.1)
                        raise UnsupportedInput(f"{path.name}: %{body}% changes the image (a deprecated command that "
                                               "is not read; only its default value is accepted)")
                elif not body.startswith(("TF", "TA", "TD", "TO")):
                    # an extended command not read here may change the image (polarity, offset, scale, mirror,
                    # rotation): skipping it could turn a broken board into a clean one
                    raise UnsupportedInput(f"{path.name}: extended command %{body[:2]}...% is not supported")
            continue
        c = tok[:-1].replace("\n", "").replace("\r", "")
        if not c or c.startswith("G04"):
            continue
        if c == "G36":
            region, reg_pts = True, []
            continue
        if c == "G37":
            if len(reg_pts) >= 3:
                reg_polys.append(reg_pts)
            objs.extend((dark, Polygon(p).buffer(0)) for p in reg_polys)
            lines.extend(LineString(list(p) + [p[0]]) for p in reg_polys)
            region, reg_polys, reg_pts = False, [], []
            continue
        if ended:   # "A single Gerber file contains more than one image, separated by M00, M01 or M02: invalid" (7.1)
            raise UnsupportedInput(f"{path.name}: content after the end of file (M02 / M00)")
        m = _SELECT.fullmatch(c)
        if m and int(m.group(2)) >= 10:
            cur, plot = int(m.group(2)), False
            continue
        if c in ("G01", "G02", "G03"):
            interp = c
            continue
        if c in ("G74", "G75"):   # single / multi quadrant arcs; only arcs drawn under G74 stop (spec 8.1.10)
            single_quadrant = c == "G74"
            continue
        if c in ("G70", "G71"):   # deprecated unit codes: inch, mm
            set_unit(25.4 if c == "G70" else 1.0, c)
            continue
        if c in ("M02", "M00"):   # M00 "has the same effect as M02" (8.1)
            ended = True
            continue
        if c in ("G90", "G54", "G55", "M01"):   # absolute; no effect (8.1)
            continue
        m = _OPERATION.match(c)
        if not m:
            if c.startswith(("TF", "TA", "TD", "TO")):
                continue
            raise UnsupportedInput(f"{path.name}: command {c!r} is not supported")
        g, xs, ys, is_, js, dcode = m.groups()
        if g:
            interp = g
        nx = num(xs) if xs is not None else x
        ny = num(ys) if ys is not None else y
        if dcode is None:
            if xs is None and ys is None and is_ is None and js is None:
                continue   # G01 / G02 / G03 alone
            if not plot:   # "a file containing coordinates without operation code after a D02, D03 or an aperture
                #           selection (Dnn with nn>=10) is invalid" (spec 8.3)
                raise UnsupportedInput(f"{path.name}: coordinates without an operation code ({c!r}) not after a D01")
            dcode = "D01"   # "A D01 code sets the deprecated operation mode to plot" (8.3)
        plot = dcode in ("D01", "D1")
        if unit is None:
            raise UnsupportedInput(f"{path.name}: drawing before the unit statement (%MOMM% or %MOIN%)")
        dcode = dcode.replace("D0", "D")
        if dcode == "D2":
            if region:
                if len(reg_pts) >= 3:
                    reg_polys.append(reg_pts)
                reg_pts = [(nx, ny)]
            x, y = nx, ny
            continue
        if dcode == "D1":
            if interp == "G01":
                seg = [(x, y), (nx, ny)]
            elif single_quadrant:
                raise UnsupportedInput(f"{path.name}: an arc in single-quadrant mode (G74) is not supported")
            else:
                seg = _arc_points(x, y, nx, ny, num(is_) if is_ else 0.0, num(js) if js else 0.0, interp == "G03",
                                  arc_max_err / unit if arc_max_err else None)
            if region:
                if not reg_pts:
                    reg_pts = [(x, y)]
                reg_pts.extend(seg[1:])
            else:
                if cur not in aps:
                    raise UnsupportedInput(f"{path.name}: draw with undefined aperture D{cur}")
                kind, p = aps[cur]
                if kind == "R" and len(p) == 2 and interp == "G01":
                    # deprecated: "The rectangle is not automatically rotated to align with the line being stroked"
                    # (spec 8.2.3): the stroke is the hull of the rectangle at both ends; its width across the line is
                    # the rectangle's extent along the normal
                    a = box(-p[0] / 2, -p[1] / 2, p[0] / 2, p[1] / 2)
                    objs.append((dark, unary_union([translate(a, *seg[0]), translate(a, *seg[1])]).convex_hull))
                    if seg[0] != seg[1]:
                        lines.append(LineString(seg))
                        ang = math.atan2(seg[1][1] - seg[0][1], seg[1][0] - seg[0][0])
                        w = round((p[0] * abs(math.sin(ang)) + p[1] * abs(math.cos(ang))) * unit, 4)
                        widths[w] = widths.get(w, 0) + 1
                    x, y = nx, ny
                    continue
                if kind != "C":
                    raise UnsupportedInput(f"{path.name}: drawing with a non-circular aperture (D{cur} {kind}) is not supported")
                if len(p) != 1:
                    raise UnsupportedInput(f"{path.name}: drawing with a circular aperture that has a hole (D{cur}) is not supported")
                w = p[0]
                widths[round(w * unit, 4)] = widths.get(round(w * unit, 4), 0) + 1
                line = LineString(seg) if len(seg) > 1 and (seg[0] != seg[-1] or len(seg) > 2) else None
                if line is not None:
                    lines.append(line)
                objs.append((dark, line.buffer(w / 2, 16) if line is not None else Point(seg[0]).buffer(w / 2, 16)))
            x, y = nx, ny
            continue
        if dcode == "D3":
            if cur not in aps:
                raise UnsupportedInput(f"{path.name}: flash with undefined aperture D{cur}")
            if cur not in cache:
                cache[cur] = _aperture_shape(*aps[cur], macros)
            shape = translate(cache[cur], nx, ny)
            objs.append((dark, shape))
            if dark:
                flashes.append((nx, ny))
                flash_shapes.append(shape)
            x, y = nx, ny
    if all(d for d, _ in objs):
        objs = [g for _, g in objs if not g.is_empty]
    else:  # clear polarity: apply dark and clear runs in file order, then split into connected polygons
        acc = None
        i = 0
        while i < len(objs):
            j = i
            while j < len(objs) and objs[j][0] == objs[i][0]:
                j += 1
            run = unary_union([g for _, g in objs[i:j]])
            if objs[i][0]:
                acc = run if acc is None else acc.union(run)
            elif acc is not None:
                acc = acc.difference(run)
            i = j
        objs = [] if acc is None or acc.is_empty else list(getattr(acc, "geoms", [acc]))
        objs = [g for g in objs if g.area > 0]
    if unit not in (None, 1.0):
        objs = [scale(o, unit, unit, origin=(0, 0)) for o in objs]
        lines = [scale(o, unit, unit, origin=(0, 0)) for o in lines]
        flashes = [(fx * unit, fy * unit) for fx, fy in flashes]
        flash_shapes = [scale(o, unit, unit, origin=(0, 0)) for o in flash_shapes]
    return GerberLayer(path, file_function(txt), objs, widths, lines, flashes, flash_shapes)


# ----------------------------------------------------------------------------- Excellon
@dataclass
class Hole:
    geom: object
    diameter: float
    plated: bool
    xy: tuple[float, float]
    span: tuple[int, int] | None = None   # copper layers joined (1 = top), from the file function; None: not stated
    source: str = ""                      # drill file name


def layer_span(ff: tuple[str, ...] | None) -> tuple[int, int] | None:
    """Copper layers a drill file's holes join, lowest first: ``Plated,1,2,Blind``, ``Plated,1,4,PTH,Drill``,
    KiCad's ``MixedPlating,1,4``. The numbers count from the top, as in ``Copper,L1``, and "the from/to order is not
    significant" (Gerber Layer Format Specification 2026.05, 5.6.3, p. 142). None when the file states no span."""
    if not ff or len(ff) < 3 or not (ff[1].isdigit() and ff[2].isdigit()):
        return None
    a, b = int(ff[1]), int(ff[2])
    return min(a, b), max(a, b)


# Allegro writes its tools as comments, with plating and the number of holes:
#   ;T01 Holesize 1. = 12.000000 Tolerance = +3.000000/-12.000000 PLATED MILS Quantity = 178
#   ;   Holesize 1. = 0.250000 Tolerance = +0.080000/-0.080000 PLATED MM Quantity = 333
# (read so by gerbonara, src/gerbonara/excellon.py, parse_allegro_tooldef). Without the T, the file has no tool
# selects: its holes come in the order of these lines, with M00 between tools (Allegro's nc_param.txt says
# TOOL-SELECT NO; gerbonara reads such files so).
_ALLEGRO_TOOL = re.compile(r";\s*(?:T(\d+)\s+)?Holesize\s+(\d+)\.\s*=\s*([\d.]+)\s+Tolerance\s*=\s*\+[\d.]+/-[\d.]+\s+"
                           r"(PLATED|NON_PLATED|OPTIONAL)\s+(MILS|MM)\s+Quantity\s*=\s*(\d+)")
_NUM = r"([-+]?[\d.]+)"
_HIT = re.compile(rf"(G0[0-3])?(?:X{_NUM})?(?:Y{_NUM})?(?:A{_NUM})?(?:G85X{_NUM}Y{_NUM})?")
_REPEAT = re.compile(rf"R(\d+)(?:X{_NUM})?(?:Y{_NUM})?")


def is_excellon(text: str) -> bool:
    """An Excellon header starts with M48. Allegro also writes drill files without one, their tools given only in
    ``;Holesize`` comments."""
    return bool(text.lstrip().startswith("M48") or re.search(r"^M48\s*$", text, re.M) or _ALLEGRO_TOOL.search(text))


@dataclass(frozen=True)
class DrillFormat:
    """How to read integer Excellon coordinates, when the file does not say it: from Allegro's ``nc_param.txt`` or
    from --drill-format. Whatever the file itself states must agree with it."""
    digits: tuple[int, int]        # integer, decimal digits
    zeros: str | None = None       # "lead" / "trail" suppressed, "keep"; None: every digit written
    unit: float | None = None      # mm per unit
    source: str = ""


def drill_format_option(opt: str) -> tuple[str, DrillFormat]:
    """``FILE=I:D`` or ``FILE=I:D,LZ|TZ`` from --drill-format. LZ and TZ mean what they mean in an Excellon header
    (``INCH,LZ``): leading zeros kept (trailing suppressed), trailing zeros kept (leading suppressed)."""
    pat, eq, fmt = opt.rpartition("=")
    m = re.fullmatch(r"\s*(\d):(\d)\s*(?:,\s*(LZ|TZ)\s*)?", fmt)
    if not eq or not pat.strip() or not m:
        raise UnsupportedInput(f"--drill-format {opt!r}: expected FILE=I:D or FILE=I:D,LZ|TZ (integer and decimal "
                               "digits, as the CAD tool's drill export settings give them), e.g. board.drl=2:4")
    zeros = {"LZ": "trail", "TZ": "lead"}.get(m.group(3))
    return pat.strip(), DrillFormat((int(m.group(1)), int(m.group(2))), zeros, None, f"--drill-format {opt}")


def read_nc_param(path: Path) -> DrillFormat:
    """Allegro's ``nc_param.txt``, written with its drill files: the number format those files leave out. Read as
    gerbonara reads it (src/gerbonara/excellon.py, parse_allegro_ncparam): INTEGER-PLACES, DECIMAL-PLACES,
    OUTPUT-UNITS, SUPPRESS-LEAD-ZEROES, SUPPRESS-TRAIL-ZEROES. Anything that would move the holes (offsets,
    incremental coordinates) stops the check."""
    vals = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        k, _, v = line.strip().partition(" ")
        if k:
            vals[k.upper()] = v.strip().upper()
    name = path.name
    try:
        digits = (int(vals["INTEGER-PLACES"]), int(vals["DECIMAL-PLACES"]))
    except (KeyError, ValueError):
        raise UnsupportedInput(f"{name}: INTEGER-PLACES and DECIMAL-PLACES not found") from None
    # ASSUMPTION: ENGLISH and INCHES are both inches, as gerbonara reads them; only METRIC is checked on a real board.
    units = {"METRIC": 1.0, "ENGLISH": 25.4, "INCHES": 25.4}
    if vals.get("OUTPUT-UNITS") not in units:
        raise UnsupportedInput(f"{name}: OUTPUT-UNITS {vals.get('OUTPUT-UNITS')!r} not understood")
    if vals.get("COORDINATES", "ABSOLUTE") != "ABSOLUTE":
        raise UnsupportedInput(f"{name}: COORDINATES {vals['COORDINATES']} is not supported")
    for k in ("X-OFFSET", "Y-OFFSET"):
        try:
            off = float(vals.get(k, "0"))
        except ValueError:
            raise UnsupportedInput(f"{name}: {k} {vals[k]!r} not understood") from None
        if off:
            raise UnsupportedInput(f"{name}: {k} {vals[k]}: drill files moved by an offset are not supported")
    lead, trail = vals.get("SUPPRESS-LEAD-ZEROES") == "YES", vals.get("SUPPRESS-TRAIL-ZEROES") == "YES"
    if lead and trail:
        raise UnsupportedInput(f"{name}: both leading and trailing zeros are suppressed")
    zeros = "lead" if lead else "trail" if trail else "keep"
    return DrillFormat(digits, zeros, units[vals["OUTPUT-UNITS"]], name)


def _arc_by_radius(p, q, radius, ccw, what):
    """XNC (Ucamco, 2021-11) 3.13-3.14: ``G02`` / ``G03`` rout from the current point to X Y, ``A`` the radius,
    "spanning an angle <= 180". The centre sits left of the chord for counter-clockwise, right for clockwise."""
    dx, dy = q[0] - p[0], q[1] - p[1]
    c = math.hypot(dx, dy)
    if c < 1e-9:
        raise UnsupportedInput(f"{what}: an arc that ends where it starts")
    if c > 2 * radius + 1e-4:
        raise UnsupportedInput(f"{what}: the radius is shorter than half the distance between the arc's ends")
    h = math.sqrt(max(radius * radius - c * c / 4, 0.0)) * (1 if ccw else -1)
    cx, cy = (p[0] + q[0]) / 2 - h * dy / c, (p[1] + q[1]) / 2 + h * dx / c
    return _arc_points(p[0], p[1], q[0], q[1], cx - p[0], cy - p[1], ccw)


def parse_drill(path: str | Path, function: tuple[str, ...] | None = None,
                fmt: DrillFormat | None = None) -> list[Hole]:
    """Excellon, or a drill file written as Gerber X2 (``TF.FileFunction,Plated|NonPlated,...``).

    Excellon coordinates may be decimal, or integers with an implied decimal point when the digit format is stated:
    KiCad's ``; FORMAT={3:3/ ... }`` comment, a ``METRIC,TZ,000.000`` header, Altium's ``;FILE_FORMAT=2:5``, or
    ``fmt`` (Allegro's nc_param.txt, or --drill-format). ``TZ`` (trailing zeros kept) means leading zeros are
    suppressed: the number is right-aligned. ``LZ`` (leading zeros kept) means trailing zeros are suppressed: the
    number is left-aligned. Integer coordinates without a stated digit format stop the check, and so does a format
    stated twice in two ways. A coordinate left out keeps its last value (Altium writes ``Y0041`` when only Y
    changes; KiCad's GerbView and gerbonara read it so). Routs: ``G00`` then ``M15``, ``G01`` lines and ``G02`` /
    ``G03`` arcs by radius (XNC 3.13-3.14), ``M16``: one hole each. ``R`` repeats the last hole with a step (KiCad's
    GerbView).

    Plating comes per tool from X2 ``TA.AperFunction`` comments, ``;TYPE=PLATED`` / ``;TYPE=NON_PLATED`` sections
    (Altium, EasyEDA) or Allegro's ``;Holesize`` lines, or for the whole file from its file function (``function``,
    given with --layer, or the file's own). A tool marked one way in a file said to be the other stops the check, and
    so does an Allegro ``Quantity`` that is not the number of holes read."""
    path = Path(path)
    text = path.read_text(encoding="utf-8", errors="replace")
    if not is_excellon(text):
        return _parse_gerber_drill(path, function)
    lines = text.splitlines()
    ff = function or file_function("\n".join(lines[:40]))
    file_plated = {"Plated": True, "NonPlated": False}.get(ff[0]) if ff else None
    unit: float | None = fmt.unit if fmt else None   # INCH / METRIC or M72 / M71: never assumed
    tools: dict[int, tuple[float, bool | None]] = {}
    allegro: dict[int, tuple[float, bool | None, int]] = {}   # ;Holesize lines: diameter mm, plated, quantity
    sequential = False                                         # Allegro, no tool selects: M00 between tools
    used: dict[int, int] = {}
    holes: list[Hole] = []
    cur, pending, routing, start = None, None, False, None
    pos: tuple[float, float] | None = None   # the current point: a coordinate left out keeps its value
    rout: list | None = None                 # the points of the rout being cut (M15 to M16): one hole
    typed: bool | None = None                # ;TYPE=PLATED / ;TYPE=NON_PLATED: the tools defined after it
    digits = fmt.digits if fmt else None     # (integer digits, decimal digits) for integer coordinates
    zeros = fmt.zeros if fmt else None       # "lead" suppressed (TZ), "trail" suppressed (LZ), "keep"
    said = {}                                # who stated each: the file's line, nc_param.txt or --drill-format
    if fmt:
        said.update({k: fmt.source for k, v in (("unit", unit), ("digits", digits), ("zeros", zeros)) if v is not None})
    defined = sequential_ready = hit = False  # a tool defined by T..C; the Holesize tools set up; a hole last

    def need_unit(what: str) -> float:
        if unit is None:
            raise UnsupportedInput(f"{path.name}: {what} before the unit is stated (INCH / METRIC, M72 / M71)")
        return unit

    def set_unit(u: float, s: str):
        nonlocal unit
        if unit is not None and unit != u:
            raise UnsupportedInput(f"{path.name}: the unit changes within the file ({s}"
                                   + (f"; {said['unit']} says otherwise)" if "unit" in said else ")"))
        unit = unit or u
        said.setdefault("unit", repr(s))

    def set_digits(f: tuple[int, int], s: str):
        nonlocal digits
        if digits is not None and digits != f:
            raise UnsupportedInput(f"{path.name}: {s!r} disagrees with the digit format stated before "
                                   f"({digits[0]}:{digits[1]}, {said.get('digits')})")
        digits = f
        said.setdefault("digits", repr(s))

    def set_zeros(z: str | None, s: str):
        """Leading against trailing suppression is a conflict. "Keep zeros" fits either ("TZ is acceptable when all
        zeros are kept", KiCad pcbnew/exporters/gendrill_excellon_writer.cpp), and then every digit must be there."""
        nonlocal zeros
        if z is None or z == zeros:
            return
        if zeros is not None and "keep" not in (zeros, z):
            raise UnsupportedInput(f"{path.name}: {s!r} disagrees with the zero suppression stated before "
                                   f"({said.get('zeros')})")
        zeros = "keep" if zeros else z
        said.setdefault("zeros", repr(s))

    def coord(v: str) -> float:
        need_unit(f"coordinate {v}")
        if "." in v:
            return float(v) * unit
        if digits is None:
            raise UnsupportedInput(f"{path.name}: integer Excellon coordinates but no digit format (e.g. FORMAT={{3:3/...}} "
                                   "or METRIC,TZ,000.000) is stated; if the CAD tool's drill export settings give it, "
                                   "state it with --drill-format FILE=I:D")
        sign, d = (-1, v[1:]) if v.startswith("-") else (1, v.lstrip("+"))
        n, m_ = digits
        if zeros == "trail":
            d = d.ljust(n + m_, "0")
        elif zeros in (None, "keep") and len(d) != n + m_:
            raise UnsupportedInput(f"{path.name}: integer coordinate {v} is not {n + m_} digits long, and no "
                                   "zero-suppression mode is stated" if zeros is None else
                                   f"{path.name}: integer coordinate {v} is not {n + m_} digits long ({said['zeros']})")
        return sign * int(d) / 10 ** m_ * unit

    def tool(t) -> tuple[float, bool]:
        if t not in tools:
            raise UnsupportedInput(f"{path.name}: tool T{t} is used but not defined")
        d, p = tools[t]
        if t in allegro:
            ad, ap, _ = allegro[t]
            if abs(ad - d) > 1e-4:
                raise UnsupportedInput(f"{path.name}: tool T{t} is {d:g} mm, but its Holesize line says {ad:g} mm")
            if p is not None and ap is not None and p != ap:
                raise UnsupportedInput(f"{path.name}: tool T{t} is marked both plated and non-plated")
            p = ap if p is None else p
        if p is not None and file_plated is not None and p != file_plated:
            raise UnsupportedInput(f"{path.name}: tool T{t} is marked {'plated' if p else 'non-plated'} in the file, but "
                                   f"the file function says {ff[0]}")
        if p is None:
            p = file_plated
        if p is None:
            raise UnsupportedInput(f"{path.name}: cannot tell whether tool T{t} is plated (no TA.AperFunction, ;TYPE=, "
                                   "Holesize PLATED / NON_PLATED or file function); state it with --layer "
                                   "FILE=Plated,1,<n>,PTH or NonPlated,1,<n>,NPTH if every hole in the file is one kind")
        return d, p

    span = layer_span(ff)

    def add(geom, xy):
        d, p = tool(cur)
        holes.append(Hole(geom, d, p, xy, span, path.name))
        used[cur] = used.get(cur, 0) + 1

    for raw in lines:
        s = raw.strip()
        m = re.match(r";\s*#@!\s*TA\.AperFunction,(Plated|NonPlated)", s)
        if m:
            pending = m.group(1) == "Plated"
            continue
        m = re.fullmatch(r";\s*TYPE=(PLATED|NON_PLATED)\s*", s)   # Altium, EasyEDA; read so by gerbonara (excellon.py)
        if m:
            typed = m.group(1) == "PLATED"
            continue
        m = _ALLEGRO_TOOL.match(s)
        if m:
            t = int(m.group(2))
            if m.group(1) and int(m.group(1)) != t:
                raise UnsupportedInput(f"{path.name}: {s!r} gives two tool numbers")
            if t in allegro:
                raise UnsupportedInput(f"{path.name}: Holesize {t} is given twice")
            sequential |= not m.group(1)
            allegro[t] = (float(m.group(3)) * (0.0254 if m.group(5) == "MILS" else 1.0),
                          {"PLATED": True, "NON_PLATED": False}.get(m.group(4)), int(m.group(6)))
            continue
        m = re.match(r";\s*FORMAT=\{(\d+):(\d+)/[^}]*\}", s)   # KiCad: ; FORMAT={3:3/ absolute / metric / suppress leading zeros}
        if m:
            set_digits((int(m.group(1)), int(m.group(2))), s)
            low = s.lower()
            set_zeros("lead" if "suppress leading" in low else "trail" if "suppress trailing" in low
                      else "keep" if "keep zeros" in low else None, s)
            continue
        # Altium: ;FILE_FORMAT=2:5 is integer:decimal digits, read so by KiCad's GerbView
        # (gerbview/excellon_read_drill_file.cpp, "Example String: ;FILE_FORMAT=4:4"); zeros from INCH,LZ / TZ
        m = re.fullmatch(r";\s*FILE_FORMAT\s*=\s*(\d):(\d)\s*", s)
        if m:
            set_digits((int(m.group(1)), int(m.group(2))), s)
            continue
        if not s or s.startswith(";"):
            continue
        m = re.match(r"^(INCH|METRIC)(?:,(LZ|TZ))?(?:,(0+)\.(0+))?$", s)
        if m:
            set_unit(25.4 if m.group(1) == "INCH" else 1.0, s)
            if m.group(2):
                set_zeros("trail" if m.group(2) == "LZ" else "lead", s)
            if m.group(3):
                set_digits((len(m.group(3)), len(m.group(4))), s)
            continue
        if s.startswith(("INCH", "METRIC")):
            raise UnsupportedInput(f"{path.name}: unit line {s!r} not understood")
        m = re.match(r"^T(\d+)(?:[FSB][\d.]+)*C([\d.]+)", s)
        if m:
            tools[int(m.group(1))] = (float(m.group(2)) * need_unit(f"tool T{m.group(1)}"),
                                      pending if pending is not None else typed)
            pending, defined = None, True
            continue
        if sequential and not sequential_ready:   # the tools are the Holesize lines, in their order
            if defined or any(re.match(r"^T\d", ln.strip()) for ln in lines):
                raise UnsupportedInput(f"{path.name}: Holesize lines without tool numbers, and T codes as well")
            tools = {t: (d, None) for t, (d, _, _) in allegro.items()}
            cur, sequential_ready = min(tools), True
        m = re.match(r"^T(\d+)$", s)
        if m:
            if routing:
                raise UnsupportedInput(f"{path.name}: tool change {s!r} while the tool is down (M15)")
            cur, hit = (int(m.group(1)) if int(m.group(1)) else None), False
            continue
        if s in ("M71", "M72"):   # metric / inch
            set_unit(1.0 if s == "M71" else 25.4, s)
            continue
        if s in ("M48", "%", "M30", "FMAT,2", "G90", "G05", "ICI,OFF"):
            continue
        if s == "M00" and sequential:
            later = [t for t in sorted(tools) if cur is not None and t > cur]
            cur, hit = (later[0] if later else None), False
            continue
        if s.startswith(("FMAT", "ICI")):   # FMAT,1 has other codes; ICI,ON makes coordinates incremental
            raise UnsupportedInput(f"{path.name}: {s!r} is not supported")
        if s == "M15":
            if start is None:
                raise UnsupportedInput(f"{path.name}: M15 (tool down) with no G00 rout start before it")
            routing, rout = True, [start]
            continue
        if s in ("M16", "M17"):
            if routing and len(rout) > 1:
                add(LineString(rout).buffer(tool(cur)[0] / 2, 32), rout[0])
            routing, start, rout = False, None, None
            continue
        m = _HIT.fullmatch(s)
        if m and (m.group(2) or m.group(3)):
            g, xs, ys, a_, x2s, y2s = m.groups()
            if cur is None:
                raise UnsupportedInput(f"{path.name}: {s!r} with no tool selected")
            if (xs is None or ys is None) and (pos is None or x2s is not None or g in ("G02", "G03")):
                raise UnsupportedInput(f"{path.name}: {s!r} leaves out a coordinate"
                                       + (" before any position is set" if pos is None else ""))
            if (a_ is not None) != (g in ("G02", "G03")):
                raise UnsupportedInput(f"{path.name}: drill command {s!r} is not supported")
            x1 = coord(xs) if xs is not None else pos[0]
            y1 = coord(ys) if ys is not None else pos[1]
            r, hit = tool(cur)[0] / 2, False
            if x2s is not None:   # G85 slot
                if g:
                    raise UnsupportedInput(f"{path.name}: drill command {s!r} is not supported")
                add(LineString([(x1, y1), (coord(x2s), coord(y2s))]).buffer(r, 32), (x1, y1))
                pos = None   # where a slot leaves the current point is not read
            elif g == "G00":
                if routing:
                    raise UnsupportedInput(f"{path.name}: {s!r} (a move) while the tool is down (M15)")
                start = pos = (x1, y1)
            elif g in ("G01", "G02", "G03") and routing:
                if g == "G01":
                    rout.append((x1, y1))
                else:
                    rout.extend(_arc_by_radius(start, (x1, y1), abs(coord(a_)), g == "G03", f"{path.name}: {s!r}")[1:])
                start = pos = (x1, y1)
            elif g in ("G02", "G03"):
                raise UnsupportedInput(f"{path.name}: {s!r}: an arc rout with the tool up (no M15 before it)")
            else:
                add(Point(x1, y1).buffer(r, 32), (x1, y1))
                pos, hit = (x1, y1), True
            continue
        m = _REPEAT.fullmatch(s)
        if m and (m.group(2) or m.group(3)):
            if cur is None or not hit:
                raise UnsupportedInput(f"{path.name}: {s!r} repeats a hole, but no hole comes before it")
            dx = coord(m.group(2)) if m.group(2) else 0.0
            dy = coord(m.group(3)) if m.group(3) else 0.0
            r = tool(cur)[0] / 2
            for _ in range(int(m.group(1))):
                pos = (pos[0] + dx, pos[1] + dy)
                add(Point(*pos).buffer(r, 32), pos)
            continue
        if re.match(r"^[XYGMR]", s):
            raise UnsupportedInput(f"{path.name}: drill command {s!r} is not supported")
    if routing:
        raise UnsupportedInput(f"{path.name}: the file ends while the tool is down (M15 with no M16)")
    for t, (_, _, q) in sorted(allegro.items()):
        if used.get(t, 0) != q:
            raise UnsupportedInput(f"{path.name}: Holesize {t} says Quantity = {q}, but {used.get(t, 0)} holes of "
                                   "that tool were read")
    return holes


def hole_extent(g) -> tuple[tuple[float, float], float, float, float]:
    """(centre, length, width, direction in degrees) of a drilled hole or slot drawn as a polygon (a circle, or a
    stroke with round ends). The farthest vertex from the centre is a slot's tip (or any point of a circle); a slot's
    straight sides give its width. A circle's width is taken from its bounding box, which its vertices at 0 and 90
    degrees reach exactly."""
    c = g.centroid
    pts = list(g.exterior.coords)
    far = max(pts, key=lambda q: (q[0] - c.x) ** 2 + (q[1] - c.y) ** 2)
    r_far = math.hypot(far[0] - c.x, far[1] - c.y)
    r_near = g.exterior.distance(c)
    n = max(len(pts) - 1, 3)
    if r_far - r_near <= r_far * (1 - math.cos(math.pi / n)) + 1e-6:   # a circle: a regular polygon's sides sit this far in
        x0, y0, x1, y1 = g.bounds
        d = min(x1 - x0, y1 - y0)
        return (c.x, c.y), d, d, 0.0
    return (c.x, c.y), 2 * r_far, 2 * r_near, math.degrees(math.atan2(far[1] - c.y, far[0] - c.x))


def _parse_gerber_drill(path: Path, function: tuple[str, ...] | None = None) -> list[Hole]:
    """A drill file written as Gerber X2: each flash is a hole, each stroke a routed slot."""
    layer = parse_gerber(path)
    ff = function or layer.function or ()
    if not ff or ff[0] not in ("Plated", "NonPlated"):
        raise UnsupportedInput(f"{path.name}: Gerber drill file without a Plated/NonPlated file function")
    plated = ff[0] == "Plated"
    span = layer_span(ff)
    holes = []
    for g in layer.objects:
        c, _length, width, _dir = hole_extent(g)
        holes.append(Hole(g, round(width, 4), plated, c, span, path.name))
    return holes


# ----------------------------------------------------------------------------- file discovery
@dataclass
class FabFiles:
    copper: list[tuple[int, str, Path]]   # (layer number 1..n, side 'Top'/'Inr'/'Bot', path), top first
    profile: Path | None
    legend: dict[str, Path]               # 'Top' / 'Bot'
    drills: list[Path]
    tech: dict[str, list[Path]] = field(default_factory=dict)   # 'F.Mask', 'B.Mask', 'F.Paste', 'B.Paste' -> files
    functions: dict[Path, tuple[str, ...]] = field(default_factory=dict)   # file functions given with --layer
    formats: dict[Path, DrillFormat] = field(default_factory=dict)        # --drill-format, Allegro nc_param.txt
    source: dict[Path, str] = field(default_factory=dict)       # how each file used was identified
    unread: list[tuple[Path, str]] = field(default_factory=list)   # files not used, and why
    unknown: list[Path] = field(default_factory=list)           # Gerber files whose function is not known
    problems: list[str] = field(default_factory=list)           # why the folder cannot be checked


_TECH = {"Soldermask": "Mask", "Paste": "Paste"}
_EXT_TECH = {".gts": "F.Mask", ".gbs": "B.Mask", ".gtp": "F.Paste", ".gbp": "B.Paste"}


_EXT_COPPER = {".gtl": (1, "Top"), ".gbl": (99, "Bot")}

# .FileFunction values (Gerber Layer Format Specification 2026.05, 5.6.3, pp. 142-144), for --layer. A misspelt value
# must not quietly make a copper file "something else".
_FUNCTIONS = [
    r"Copper,L[1-9]\d*,(Top|Inr|Bot)(,(Plane|Signal|Mixed|Hatched))?",
    r"Plated,\d+,\d+,(PTH|Blind|Buried)(,(Drill|Rout|Mixed))?",
    r"NonPlated,\d+,\d+,(NPTH|Blind|Buried)(,(Drill|Rout|Mixed))?",
    r"MixedPlating,\d+,\d+",   # KiCad's value for a drill file with both: plating per tool, from the file
    r"Profile,(P|NP)",
    r"(Soldermask|Legend|Carbonmask|Goldmask|Heatsinkmask|Peelablemask|Silvermask|Tinmask),(Top|Bot)(,\d+)?",
    r"Component,L[1-9]\d*,(Top|Bot)",
    r"(Paste|Glue|Depthrout|Pads|AssemblyDrawing),(Top|Bot)",
    r"Vcut(,(Top|Bot))?",
    r"Viafill|Drillmap|FabricationDrawing|Vcutmap|ArrayDrawing",
    r"(Other|OtherDrawing),[^,].*",
]
_DRILL_FUNCTIONS = ("Plated", "NonPlated", "MixedPlating")


def layer_option(opt: str) -> tuple[str, tuple[str, ...]]:
    """``FILE=FUNCTION`` from --layer: a file name (wildcards * ? allowed) and an X2 .FileFunction value."""
    pat, eq, fn = opt.rpartition("=")
    ff = tuple(s.strip() for s in fn.split(","))
    if not eq or not pat.strip():
        raise UnsupportedInput(f"--layer {opt!r}: expected FILE=FUNCTION, e.g. board.GP1=Copper,L2,Inr")
    if not any(re.fullmatch(r, ",".join(ff)) for r in _FUNCTIONS):
        raise UnsupportedInput(f"--layer {opt!r}: {fn.strip()!r} is not a .FileFunction value of the Gerber "
                               "specification (e.g. Copper,L2,Inr  Profile,NP  Plated,1,4,PTH  Other,drawing)")
    if ff[0] == "Copper" and (ff[2] == "Top") != (ff[1] == "L1"):
        raise UnsupportedInput(f"--layer {opt!r}: the top layer is L1, and L1 is the top layer")
    return pat.strip(), ff


def _function_key(ff: tuple[str, ...]) -> tuple:
    """What a file function says that the checks use: compare --layer with the file's own attribute."""
    if ff[0] == "Copper" and len(ff) > 2:
        return ff[:3]
    if ff[0] in _DRILL_FUNCTIONS:
        span = layer_span(ff)
        return (ff[0], span)
    return ff[:2]


def _looks_gerber(head: str) -> bool:
    return bool(re.search(r"%FS|%MO|%AD|^G04|^G0?[123]\*|^D\d+\*", head, re.M))


def drill_holes(files: FabFiles) -> list[Hole]:
    """Every hole of the drill files, each read with what --layer, --drill-format or nc_param.txt say of it."""
    return [h for p in files.drills for h in parse_drill(p, files.functions.get(p), files.formats.get(p))]


def discover(gerber_dir: str | Path, layers: list[str] | None = None, strict: bool = True,
             drill_formats: list[str] | None = None) -> FabFiles:
    """Classify the files of a fab folder, from what each file states, in this order:

    1. ``layers``: ``FILE=FUNCTION`` given by the user (``--layer``), checked against the file's own attribute;
    2. the X2 file function (``%TF.FileFunction``, or the ``G04 #@! TF.FileFunction`` comment form);
    3. Altium's ``G04 Layer_Physical_Order=n`` comment in its copper files (.GTL, .GBL, .Gn, .GPn): the copper
       layer's place in the stack, top = 1. Used only when every copper file has it;
    4. Protel / KiCad file extensions (.GTL, .GBL, .Gn = inner layer n + 1, .GKO / .GM1, ...), and Horizon EDA's
       .GnL = inner copper layer n (horizon src/board/gerber_output_settings.cpp: ".g" + (-l + 1) + "l").

    A Gerber file none of these identifies might be a copper layer: it makes the folder uncheckable, unless the copper
    stack is known to be complete (the bottom layer's number is stated in a file and every layer above it is there).
    Internal planes (.GPn) without a stated position, and two possible outlines, are uncheckable too. With
    ``strict`` these problems raise; otherwise they are listed in ``problems`` (for the ``layers`` listing).

    The number format of a drill file that does not state it comes from ``drill_formats`` (--drill-format
    ``FILE=I:D``), or for Allegro drill files from the ``nc_param.txt`` Allegro writes next to them."""
    d = Path(gerber_dir)
    if not d.is_dir():
        raise UnsupportedInput(f"{d} is not a directory")
    files = sorted(p for p in d.iterdir() if p.is_file())
    out = FabFiles([], None, {}, [])
    problems = out.problems
    assigned: dict[Path, tuple[str, ...]] = {}
    for opt in layers or []:
        pat, ff = layer_option(opt)
        hits = [p for p in files if fnmatch.fnmatchcase(p.name.lower(), pat.lower())]
        if not hits:
            problems.append(f"--layer {opt!r} matches no file in {d}")
        for p in hits:
            if p in assigned and assigned[p] != ff:
                problems.append(f"{p.name}: --layer gives it two functions ({','.join(assigned[p])} and {','.join(ff)})")
            assigned[p] = ff
    given: dict[Path, DrillFormat] = {}
    for opt in drill_formats or []:
        pat, fmt = drill_format_option(opt)
        hits = [p for p in files if fnmatch.fnmatchcase(p.name.lower(), pat.lower())]
        if not hits:
            problems.append(f"--drill-format {opt!r} matches no file in {d}")
        for p in hits:
            if p in given and given[p] != fmt:
                problems.append(f"{p.name}: --drill-format gives it two formats")
            given[p] = fmt
    nc_param = next((p for p in files if p.name.lower() == "nc_param.txt"), None)
    allegro_drills: list[Path] = []
    profiles, ext_profiles, ext_copper = [], [], []
    bottom_stated = False
    polarity: dict[Path, str | None] = {}
    for p in files:
        if p == nc_param:
            continue
        head = p.read_text(encoding="utf-8", errors="replace")[:6000]
        pol = re.search(r"TF\.FilePolarity,(Positive|Negative)", head)
        polarity[p] = pol.group(1) if pol else None
        excellon = is_excellon(head)
        own = file_function(head)
        ff = assigned.get(p) or own
        how = "--layer" if p in assigned else "X2 file function"
        if p in assigned and own and _function_key(own) != _function_key(assigned[p]):
            problems.append(f"{p.name}: the file says {','.join(own)}, --layer says {','.join(assigned[p])}")
        if ff and ff[0] in ("Other", "OtherDrawing"):
            out.unread.append((p, f"{','.join(ff)} ({how})"))
            continue
        if excellon:
            if p in assigned and ff[0] not in _DRILL_FUNCTIONS:
                problems.append(f"{p.name} is an Excellon drill file; --layer gives it {','.join(ff)}")
            out.drills.append(p)
            out.source[p] = how if ff else "Excellon"
            if p in assigned:
                out.functions[p] = assigned[p]
            if _ALLEGRO_TOOL.search(head):
                allegro_drills.append(p)
            continue
        ext = p.suffix.lower()
        if ff:
            out.source[p] = how
            if ff[0] == "Copper" and not re.fullmatch(_FUNCTIONS[0], ",".join(ff)):
                problems.append(f"{p.name}: file function {','.join(ff)} not understood (expected Copper,L<n>,Top|Inr|Bot)")
                del out.source[p]
            elif ff[0] == "Copper":
                out.copper.append((int(ff[1][1:]), ff[2], p))
                bottom_stated |= ff[2] == "Bot"
            elif ff[0] == "Profile":
                profiles.append(p)
            elif ff[0] == "Legend":
                out.legend[ff[1]] = p
            elif ff[0] in _TECH and len(ff) > 1 and ff[1] in ("Top", "Bot"):
                out.tech.setdefault(f"{'F' if ff[1] == 'Top' else 'B'}.{_TECH[ff[0]]}", []).append(p)
            elif ff[0] in ("Plated", "NonPlated", "MixedPlating"):   # drill / rout data written as Gerber X2
                out.drills.append(p)
                if p in assigned:
                    out.functions[p] = assigned[p]
            else:
                del out.source[p]
                out.unread.append((p, f"{','.join(ff)} ({how})"))
            continue
        if re.fullmatch(r"\.(gtl|gbl|g\d+|gp\d+|g\d+l)", ext):
            lpo = re.search(r"^G04 Layer_Physical_Order=(\d+)\*", head, re.M)
            ext_copper.append((p, ext, int(lpo.group(1)) if lpo else None))
        elif ext in (".gm1", ".gko"):
            ext_profiles.append(p)
        elif ext in (".gto", ".gbo"):
            out.legend["Top" if ext == ".gto" else "Bot"] = p
            out.source[p] = "file extension"
        elif ext in _EXT_TECH:
            out.tech.setdefault(_EXT_TECH[ext], []).append(p)
            out.source[p] = "file extension"
        elif _looks_gerber(head):
            out.unknown.append(p)
        elif re.search(r"^;\s*LEADER\s*:", head, re.M) and re.search(r"^;\s*FILE\s*:.*\bfor\b", head, re.M):
            # Allegro's NC header (;LEADER: ;FILE  : <name> for ...) on a file with no tools to read: its route file
            # (.rou), whose slots and cut-outs would be missing; its bit sizes are only in a separate tool file
            problems.append(f"{p.name}: Allegro NC route data (slots, cut-outs) is not read; the holes in it would be "
                            "missing from the check")
        else:
            out.unread.append((p, "not recognised as Gerber, nor as Excellon (no M48 header)"))
    for p in given:
        if p not in out.drills or not is_excellon(p.read_text(encoding="utf-8", errors="replace")[:6000]):
            problems.append(f"--drill-format is for Excellon drill files; {p.name} is not one")
    if nc_param and allegro_drills:
        try:
            ncp = read_nc_param(nc_param)
        except UnsupportedInput as e:
            problems.append(f"{e} (Allegro's number format for " + ", ".join(p.name for p in allegro_drills) + ")")
            ncp = None
        for p in allegro_drills if ncp else []:
            if p in given and given[p].digits != ncp.digits:
                problems.append(f"{p.name}: --drill-format says {given[p].digits[0]}:{given[p].digits[1]}, "
                                f"{nc_param.name} says {ncp.digits[0]}:{ncp.digits[1]}")
            elif p not in given:
                out.formats[p] = ncp
        if ncp:
            out.source[nc_param] = "Allegro NC parameters (number format of the drill files)"
    elif nc_param:
        out.unread.append((nc_param, "Allegro NC parameters, but no Allegro drill file (;Holesize lines) here"))
    for p, fmt in given.items():
        if p in out.drills:
            out.formats[p] = fmt
    for p, fmt in out.formats.items():
        out.source[p] = f"{out.source.get(p, 'Excellon')}; number format from {fmt.source}"
    # copper identified by Altium's stack position or by file extension
    stated = [c for c in ext_copper if c[2] is not None]
    if stated and len(stated) < len(ext_copper):
        problems.append("Layer_Physical_Order (Altium) is in " + ", ".join(c[0].name for c in stated) + " but not in "
                        + ", ".join(c[0].name for c in ext_copper if c[2] is None) + ": the stack order is not known")
    elif stated:
        n = max(c[2] for c in stated)
        if n > 1 and not any(ext == ".gbl" for _, ext, _ in stated):
            problems.append(f"Layer_Physical_Order goes to {n}, but there is no bottom layer file (.GBL)")
        for p, ext, k in stated:
            side = "Top" if ext == ".gtl" else "Bot" if ext == ".gbl" else "Inr"
            if (side == "Top") != (k == 1) or (side == "Bot" and k != n):
                problems.append(f"{p.name}: Layer_Physical_Order={k} does not fit its extension {ext}")
            out.copper.append((k, side, p))
            out.source[p] = "Altium Layer_Physical_Order"
            bottom_stated |= side == "Bot"
    else:
        for p, ext, _ in ext_copper:
            if ext.startswith(".gp"):
                problems.append(f"{p.name}: an internal plane (.GPn) whose place in the stack is not stated in the file; "
                                f"give it with --layer \"{p.name}=Copper,L<n>,Inr\"")
                continue
            m = re.fullmatch(r"\.g(\d+)(l?)", ext)
            out.copper.append(_EXT_COPPER[ext] + (p,) if ext in _EXT_COPPER else
                              (int(m.group(1)) + (0 if m.group(2) else 1), "Inr", p))
            out.source[p] = "file extension"
    # outline
    if profiles:
        out.unread.extend((p, "an outline by file extension, but another file has the Profile function") for p in ext_profiles)
    elif len(ext_profiles) > 1:
        problems.append("two possible board outlines by file extension (" + ", ".join(p.name for p in ext_profiles)
                        + "); give the right one with --layer FILE=Profile,NP")
    else:
        profiles = ext_profiles
        out.source.update((p, "file extension") for p in ext_profiles)
    if len(profiles) > 1:
        problems.append("more than one board outline: " + ", ".join(p.name for p in profiles))
    out.profile = profiles[0] if profiles else None
    # copper stack
    copper = sorted(out.copper)
    if copper and copper[-1][0] == 99:  # extension fallback: renumber bottom
        copper[-1] = (len(copper), "Bot", copper[-1][2])
    out.copper = copper
    # "In a copper layer in negative polarity [a round flash] generates a clearance" (spec 5.6.4): the copper is the
    # board minus the image, which is not read. Altium writes its internal planes (.GPn) as negative images without
    # saying so (the ProjectNorthStar planes draw only the anti-pads and the pull-back from the edge); read as the
    # specification reads a file that states nothing, the plane would be missing.
    for _, _, p in copper:
        if polarity[p] == "Negative":
            problems.append(f"{p.name}: a negative copper image (FilePolarity,Negative) is not read")
        elif polarity[p] is None and re.fullmatch(r"\.gp\d+", p.suffix.lower()):
            problems.append(f"{p.name}: Altium writes internal planes (.GPn) as negative images, and this file does not "
                            "state its polarity (TF.FilePolarity); a negative copper image is not read")
    nums = [c[0] for c in copper]
    if nums != list(range(1, len(nums) + 1)):
        problems.append(f"copper layers are not contiguous: {nums} in {d}")
    complete = bottom_stated and copper and copper[-1][1] == "Bot" and nums == list(range(1, len(nums) + 1))
    if out.unknown and complete:
        out.unread.extend((p, f"function not known; not copper, as L1-L{len(nums)} are all there") for p in out.unknown)
        out.unknown = []
    elif out.unknown:
        problems.append("Gerber files whose function is not known, and that could be copper layers: "
                        + ", ".join(p.name for p in out.unknown)
                        + ". Give each with --layer FILE=FUNCTION (e.g. Copper,L2,Inr or Other,drawing)")
    if strict and problems:
        raise UnsupportedInput("; ".join(problems))
    return out
