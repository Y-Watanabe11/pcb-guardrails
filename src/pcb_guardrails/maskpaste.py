"""Solder mask and paste files against the board's pads (MASK and PASTE in ``netcheck``).

    MASK   a pad the board gives a solder mask opening is covered by mask in the files, wholly or in part; or the
           mask file of a side is missing while the other side's is there
    PASTE  a pad the board gives paste has none, or only part of its aperture, in the paste file; a pad the board
           gives no paste has paste in the file; or the paste file of a side is missing while the other side's is there

What the board asks for is worked out the way KiCad plots it (KiCad source, commit 595568f, the one KiCad 10.0.4's
demos come from: ``pcbnew/pad.cpp`` GetSolderMaskExpansion / GetSolderPasteMargin and ``pcbnew/plot_board_layers.cpp``
PlotLayer):

 - a pad gets a mask opening on a side when its layers include that side's mask layer, and paste when they include
   that side's paste layer (``*.Mask`` and ``*.Paste`` mean both sides);
 - the mask opening is the pad's shape grown by the mask margin: the pad's own value, else its footprint's, else the
   board's (``pad_to_mask_clearance`` in the setup; 0 when absent). A negative margin shrinks the opening;
 - the paste aperture is the pad's shape grown, along each of the pad's axes, by margin + size x ratio (pad, footprint,
   board ``pad_to_paste_clearance`` / ``pad_to_paste_clearance_ratio``; 0 when absent);
 - a pad without any copper layer gets no margin. An opening that shrinks to nothing is not plotted (KiCad clamps the
   margin at half the size, which leaves nothing: no opening is expected either way);
 - files from KiCad 8 and older (file version 20240201 or lower): a pad or footprint margin of 0 means "not set";
 - a custom rules file (``<board>.kicad_dru``) can set the margins (solder_mask_expansion, solder_paste_abs_margin,
   solder_paste_rel_margin). This tool does not evaluate rules: when the file mentions them, only the centre of each
   pad is checked.

A pad is compared through a probe: the part of the expected opening that must be open (mask) or carry paste. When
the opening is at least as large as the pad, the probe is the pad itself: mask over the board around a pad is not a
fault, mask over the pad is. Shapes are inner approximations (polygon corners on the true outline, chamfers for
rounded corners), shrunk by PROBE_TOL_MM. Trapezoid pads and pads with per-layer shapes (padstacks) are probed only
at their centre.

The mask file's image is taken as the openings: "Usually the image represents the solder mask openings; it then has
negative polarity" (Gerber Layer Format Specification 2026.05, 5.6.3, p. 143). A mask file that states
``FilePolarity,Positive``, or a paste file that states ``Negative``, is not compared.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from shapely.affinity import rotate, scale, translate
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union
from shapely.strtree import STRtree

from .gerber import FabFiles, UnsupportedInput, parse_gerber
from .kicad import _S, _kids, _reference, read_sexpr

SIDES = ("F", "B")
SIDE_WORD = {"F": "top", "B": "bottom"}
# ASSUMPTION: the five values below are this tool's choices, not from a document. They were set against KiCad 10.0.4's
# plots (probes within 0.005 to 0.007 mm of the plotted openings) and the 19 public boards (least open probe 99.98 %).
PROBE_TOL_MM = 0.005        # a probe is the expected opening shrunk by this much (chords of arcs, rounded coordinates)
CENTRE_PROBE_MM = 0.01      # radius of the probe of a pad checked only at its centre
MASK_MIN_OPEN = 0.99        # this much of a pad's probe must be open in the mask file
PASTE_MIN_COVERED = 0.9     # this much of a pad's paste probe must carry paste
PASTE_MAX_EXTRA = 0.05      # paste on more than this much of a pad the board gives no paste is reported
OLD_MARGIN_VERSION = 20240201   # KiCad files of this version or older: a margin of 0 means "not set"
RULE_TOKENS = {"mask": "solder_mask_expansion", "paste": ("solder_paste_abs_margin", "solder_paste_rel_margin")}


def _num(v) -> float:
    return float(_S(v))


def _xy(node) -> tuple[float, float]:
    return _num(node[1]), _num(node[2])


def _rot(x: float, y: float, deg: float) -> tuple[float, float]:
    """KiCad rotation (counter-clockwise on screen, y down)."""
    t = math.radians(deg)
    return x * math.cos(t) + y * math.sin(t), -x * math.sin(t) + y * math.cos(t)


@dataclass
class TechPad:
    """One pad of the board as the mask and paste layers see it."""
    what: str                              # "R1.1", "H1 (pad without number)"
    ref: str
    layers: frozenset[str]                 # mask, paste and outer copper layers it is on: F.Mask, B.Paste, F.Cu, ...
    copper: bool                           # on any copper layer (otherwise no margins apply)
    where: tuple[float, float, float]      # centre of its shape (KiCad frame, offset applied) and angle in degrees
    shape: str
    size: tuple[float, float]
    rratio: float = 0.0
    chamfer: tuple[float, frozenset[str]] | None = None   # (ratio, corners) of a chamfered rectangle
    custom: object = None                  # custom pad: anchor and primitives, pad frame (y down); None if not read
    centre_only: bool = False              # shape not modelled: probe the centre only
    mask_margin: float | None = 0.0        # None: set by custom rules, unknown
    paste_margin: tuple[float, float] | None = (0.0, 0.0)
    fp_paste: frozenset[str] = frozenset()   # paste layers the footprint draws on itself (graphics, paste-only pads)

    def on(self, layer: str) -> bool:
        return layer in self.layers

    @property
    def xy_gerber(self) -> tuple[float, float]:
        return self.where[0], -self.where[1]


@dataclass
class TechDesign:
    pads: list[TechPad]
    paste_items: dict[str, list[tuple[float, float, float, float]]]   # board graphics / zones on a paste layer: bboxes
    notes: list[str] = field(default_factory=list)


def _expand(names: list[str]) -> frozenset[str]:
    out = set()
    for n in names:
        if n in ("*.Cu", "F&B.Cu"):
            out |= {"F.Cu", "B.Cu", "*.Cu"}
        elif n == "*.Mask":
            out |= {"F.Mask", "B.Mask"}
        elif n == "*.Paste":
            out |= {"F.Paste", "B.Paste"}
        else:
            out.add(n)
    return frozenset(out)


def _margin(node, key: str, old: bool) -> float | None:
    k = _kids(node, key)
    if not k:
        return None
    v = _num(k[0][1])
    return None if old and v == 0 else v


def _rules_set(pcb: Path) -> set[str]:
    """Which margins a custom rules file next to the board sets: {"mask", "paste"}."""
    dru = pcb.with_suffix(".kicad_dru")
    if not dru.is_file():
        return set()
    text = re.sub(r"#[^\n]*", "", dru.read_text(encoding="utf-8", errors="replace"))
    out = set()
    if RULE_TOKENS["mask"] in text:
        out.add("mask")
    if any(t in text for t in RULE_TOKENS["paste"]):
        out.add("paste")
    return out


def _points(node, out: list) -> None:
    """Every (xy / start / end / center / mid / at) point inside a graphic item, with circle radii as extra extent."""
    if not isinstance(node, list) or not node:
        return
    head = _S(node[0])
    if head in ("xy", "start", "end", "center", "mid") and len(node) >= 3:
        try:
            out.append(_xy(node))
        except (TypeError, ValueError):
            pass
        return
    for c in node[1:]:
        _points(c, out)


def _bbox(node, grow: float) -> tuple[float, float, float, float] | None:
    pts: list = []
    _points(node, pts)
    if not pts:
        return None
    if _S(node[0]) == "gr_circle" and _kids(node, "center") and _kids(node, "end"):
        grow += math.dist(_xy(_kids(node, "center")[0]), _xy(_kids(node, "end")[0]))   # centre and one point
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return min(xs) - grow, min(ys) - grow, max(xs) + grow, max(ys) + grow


_FP_GRAPHICS = ("fp_line", "fp_rect", "fp_circle", "fp_arc", "fp_poly", "fp_curve")


def _on_layer(node, layer: str) -> bool:
    for k in ("layer", "layers"):
        for n in _kids(node, k):
            if layer in [str(_S(v)) for v in n[1:]]:
                return True
    return False


def load_tech(path: str | Path) -> TechDesign:
    from .wrongnet import _primitive
    path = Path(path)
    tree = read_sexpr(path)
    ver = [int(_S(v[1])) for v in _kids(tree, "version")]
    old = bool(ver) and ver[0] <= OLD_MARGIN_VERSION
    setup = (_kids(tree, "setup") or [[None]])[0]
    b_mask = (_margin(setup, "pad_to_mask_clearance", False) if setup[0] else None) or 0.0
    b_paste = (_margin(setup, "pad_to_paste_clearance", False) if setup[0] else None) or 0.0
    b_ratio = (_margin(setup, "pad_to_paste_clearance_ratio", False) if setup[0] else None) or 0.0
    rules = _rules_set(path)
    notes = []
    if rules:
        notes.append(f"{path.with_suffix('.kicad_dru').name} sets {' and '.join(sorted(rules))} margins: those pads are "
                     "checked at their centre only")
    pads: list[TechPad] = []
    for fp in _kids(tree, "footprint") + _kids(tree, "module"):
        ref = _reference(fp)
        at = _kids(fp, "at")[0]
        fx, fy = _num(at[1]), _num(at[2])
        fa = _num(at[3]) if len(at) > 3 else 0.0
        f_mask = _margin(fp, "solder_mask_margin", old)
        f_paste = _margin(fp, "solder_paste_margin", old)
        f_ratio = _margin(fp, "solder_paste_margin_ratio", old)
        if f_ratio is None:
            f_ratio = _margin(fp, "solder_paste_ratio", old)
        drawn = set()   # the layers of the footprint's graphics
        for g in fp[1:]:
            if isinstance(g, list) and g and _S(g[0]) in _FP_GRAPHICS:
                for k in ("layer", "layers"):
                    for n in _kids(g, k):
                        drawn.update(str(_S(v)) for v in n[1:])
        fp_paste = {s for s in ("F.Paste", "B.Paste") if s in drawn}
        fp_pads = []
        for p in _kids(fp, "pad"):
            num, kind = str(p[1]), str(_S(p[2]))
            what = f"{ref}.{num}" if num else f"{ref} (pad without number)"
            names = [str(_S(v)) for v in _kids(p, "layers")[0][1:]] if _kids(p, "layers") else []
            layers = _expand(names)
            copper = any(n.endswith(".Cu") for n in layers)
            if not copper:
                fp_paste |= {s for s in ("F.Paste", "B.Paste") if s in layers}
            shape = str(_S(p[3])) if len(p) > 3 and not isinstance(p[3], list) else "?"
            size = tuple(_num(v) for v in _kids(p, "size")[0][1:3]) if _kids(p, "size") else (0.0, 0.0)
            pa = _kids(p, "at")[0]
            ox, oy = _rot(_num(pa[1]), _num(pa[2]), fa)
            ang = _num(pa[3]) if len(pa) > 3 else 0.0
            off = [(_num(o[1]), _num(o[2])) for dr in _kids(p, "drill") for o in _kids(dr, "offset")]
            dx, dy = _rot(*off[0], ang) if off else (0.0, 0.0)
            cx, cy = fx + ox + dx, fy + oy + dy
            rr = _kids(p, "roundrect_rratio")
            cr, cc = _kids(p, "chamfer_ratio"), _kids(p, "chamfer")
            chamfer = (_num(cr[0][1]), frozenset(str(_S(v)) for v in cc[0][1:])) if cr and cc and cc[0][1:] else None
            stack = _kids(p, "padstack")
            mode = [str(_S(m[1])) for s in stack for m in _kids(s, "mode")]
            centre_only = shape in ("trapezoid", "?") or (bool(stack) and mode != ["normal"])
            custom = None
            if shape == "custom" and not centre_only:
                anchor = "circle"
                for o in _kids(p, "options"):
                    for a in _kids(o, "anchor"):
                        anchor = str(_S(a[1]))
                w, h = size
                parts = [box(-w / 2, -h / 2, w / 2, h / 2) if anchor == "rect" else Point(0, 0).buffer(w / 2, 32)]
                try:
                    for prims in _kids(p, "primitives"):
                        parts += [_primitive(g, what) for g in prims[1:]]
                    custom = unary_union([g for g in parts if not g.is_empty])
                except (UnsupportedInput, IndexError, ValueError, TypeError):
                    centre_only = True
            p_mask = _margin(p, "solder_mask_margin", old)
            p_paste = _margin(p, "solder_paste_margin", old)
            p_ratio = _margin(p, "solder_paste_margin_ratio", old)
            if not copper:
                mask_m, paste_m = 0.0, (0.0, 0.0)
            else:
                mask_m = next((v for v in (p_mask, f_mask) if v is not None), b_mask)
                pm = next((v for v in (p_paste, f_paste) if v is not None), b_paste)
                pr = next((v for v in (p_ratio, f_ratio) if v is not None), b_ratio)
                paste_m = (pm + size[0] * pr, pm + size[1] * pr)
                if "mask" in rules:
                    mask_m = None
                if "paste" in rules:
                    paste_m = None
            fp_pads.append(TechPad(what, ref, layers, copper, (cx, cy, ang), shape, size,
                                   float(_S(rr[0][1])) if rr else 0.0, chamfer, custom, centre_only, mask_m, paste_m))
        for tp in fp_pads:
            tp.fp_paste = frozenset(fp_paste)
        pads += fp_pads
    paste_items: dict[str, list] = {"F.Paste": [], "B.Paste": []}
    for k in ("gr_line", "gr_rect", "gr_circle", "gr_arc", "gr_poly", "gr_curve", "zone", "gr_text", "gr_text_box"):
        for g in _kids(tree, k):
            for s in paste_items:
                if _on_layer(g, s):
                    bb = _bbox(g, 0.1)
                    if bb:
                        paste_items[s].append(bb)
    return TechDesign(pads, paste_items, notes)


# ----------------------------------------------------------------------------- expected openings
def _cut_corners(w: float, h: float, legs: dict[str, float]):
    """A w x h rectangle with each corner cut by a 45-degree chamfer of the given leg (pad frame, y down)."""
    pts = []
    for name, (sx, sy) in (("top_left", (-1, -1)), ("top_right", (1, -1)), ("bottom_right", (1, 1)),
                           ("bottom_left", (-1, 1))):
        k = min(legs.get(name, 0.0), w / 2, h / 2)
        x, y = sx * w / 2, sy * h / 2
        if k <= 0:
            pts.append((x, y))
            continue
        a, b = (x, y - sy * k), (x - sx * k, y)
        pts += [a, b] if sx * sy > 0 else [b, a]   # in order around the outline
    return Polygon(pts).buffer(0)


def _local(pad: TechPad, mx: float, my: float):
    """The pad's opening grown by (mx, my) along its own axes, as an inner approximation in the pad's frame (y down).
    None: KiCad plots nothing (the opening shrank to zero). Raises LookupError for shapes probed at the centre."""
    w, h = pad.size
    if pad.centre_only:
        raise LookupError
    if pad.shape == "custom":
        if pad.custom is None:
            raise LookupError
        if mx >= 0:
            return pad.custom
        g = pad.custom.buffer(mx, 16)
        return None if g.is_empty else g
    grow = mx < 0 or my < 0
    W, H = (w + 2 * mx, h + 2 * my) if grow else (w, h)
    if pad.shape == "circle":
        W = H = w + 2 * mx if grow else w
    if W <= 0 or H <= 0:
        return None
    m = min(W, H)
    if pad.shape == "circle":
        return Point(0, 0).buffer(W / 2, 32)
    if pad.shape == "oval":
        return (LineString([(-(W - H) / 2, 0), ((W - H) / 2, 0)]) if W >= H else
                LineString([(0, -(H - W) / 2), (0, (H - W) / 2)])).buffer(m / 2, 32)
    if pad.shape in ("rect", "roundrect"):
        r0 = pad.rratio * min(w, h) if pad.shape == "roundrect" else 0.0
        if not grow:
            r = r0
        elif mx == my and pad.shape == "roundrect":
            r = max(0.0, r0 + mx)
        else:
            r = pad.rratio * m if pad.shape == "roundrect" else 0.0
        if pad.chamfer:
            c = pad.chamfer[0] * m
            legs = {k: (c if k in pad.chamfer[1] else r) for k in ("top_left", "top_right", "bottom_left", "bottom_right")}
            return _cut_corners(W, H, legs)
        if r > 0:
            return box(-W / 2 + r, -H / 2 + r, W / 2 - r, H / 2 - r).buffer(r, 16)
        return box(-W / 2, -H / 2, W / 2, H / 2)
    raise LookupError


def probe(pad: TechPad, mx: float | None, my: float | None):
    """The area that must be open (mask) or carry paste, in the Gerber frame; None when KiCad plots no opening."""
    cx, cy, ang = pad.where
    centre = Point(cx, -cy).buffer(CENTRE_PROBE_MM, 16)
    if mx is None or my is None:
        return centre
    try:
        g = _local(pad, mx, my)
    except LookupError:
        return centre
    if g is None:
        return None
    g = translate(rotate(g, -ang, origin=(0, 0)), cx, cy)
    g = scale(g, 1, -1, origin=(0, 0)).buffer(-PROBE_TOL_MM, 8)
    return g if not g.is_empty and g.area > 0 else centre


def pad_probe(pad: TechPad):
    """The pad itself (no margin), for paste that should not be there."""
    return probe(pad, 0.0, 0.0)


# ----------------------------------------------------------------------------- the files
def _polarity(path: Path) -> str | None:
    m = re.search(r"TF\.FilePolarity,(Positive|Negative)", path.read_text(encoding="utf-8", errors="replace")[:6000])
    return m.group(1) if m else None


class _Layer:
    def __init__(self, path: Path):
        g = parse_gerber(path)
        self.objects, self.flashes = g.objects, g.flashes
        self.tree = STRtree(self.objects) if self.objects else None

    def covered(self, g) -> float:
        if self.tree is None or g.area <= 0:
            return 0.0
        near = [self.objects[int(i)] for i in self.tree.query(g)]
        return unary_union(near).intersection(g).area / g.area if near else 0.0


@dataclass
class TechResult:
    mask: list[dict]
    paste: list[dict]
    compared: list[str]        # layers compared, e.g. ["F.Mask", "B.Mask", "F.Paste"]
    notes: list[str]
    flashes: dict[str, list] = field(default_factory=dict)   # compared layer -> its flashes (for SHIFT)


def _entry(problem: str, pad: TechPad | None, layer: str, **kw) -> dict:
    e = {"problem": problem, "pad": pad.what if pad else None, "layer": layer}
    if pad is not None:
        x, y = pad.xy_gerber
        e["xy_kicad"] = [round(x, 3), round(-y, 3)]
    e.update(kw)
    return e


def compare_tech(files: FabFiles, design: TechDesign) -> TechResult:
    notes = list(design.notes)
    compared, out, flashes = [], {"Mask": [], "Paste": []}, {}
    for kind, want_polarity in (("Mask", "Negative"), ("Paste", "Positive")):
        present = {}
        for s in SIDES:
            layer = f"{s}.{kind}"
            paths = files.tech.get(layer, [])
            if len(paths) > 1:
                notes.append(f"{layer} not compared: {len(paths)} files ({', '.join(p.name for p in paths)})")
                present[s] = None
                continue
            if paths:
                pol = _polarity(paths[0])
                if pol is not None and pol != want_polarity:
                    notes.append(f"{layer} not compared: {paths[0].name} states FilePolarity {pol}")
                    present[s] = None
                    continue
                present[s] = paths[0]
        if not present:
            word = "solder mask" if kind == "Mask" else "paste"
            notes.append(f"{word} not compared: no {word} files in the folder")
            continue
        for s in SIDES:
            layer = f"{s}.{kind}"
            wanting = [p for p in design.pads if p.on(layer)]
            if s not in present:
                if wanting:
                    out[kind].append(_entry("no file", None, layer, pads=len(wanting),
                                            other=f"{'B' if s == 'F' else 'F'}.{kind}"))
                continue
            if present[s] is None:
                continue
            compared.append(layer)
            lay = _Layer(present[s])
            flashes[layer] = lay.flashes
            if kind == "Mask":
                out[kind] += _compare_mask(design, lay, layer)
            else:
                out[kind] += _compare_paste(design, lay, s)
    order = {"no file": 0, "covered": 1, "missing": 1, "partial": 2, "extra": 3}
    for k in out:
        out[k].sort(key=lambda e: (order[e["problem"]], e["layer"], e["pad"] or "", e.get("xy_kicad") or []))
    return TechResult(out["Mask"], out["Paste"], compared, notes, flashes)


def _compare_mask(design: TechDesign, lay: _Layer, layer: str) -> list[dict]:
    out = []
    for pad in design.pads:
        if not pad.on(layer):
            continue
        m = pad.mask_margin
        g = probe(pad, m, m)
        if g is None:
            continue
        opened = lay.covered(g)
        if opened < MASK_MIN_OPEN:
            out.append(_entry("covered", pad, layer, open=round(opened, 3)))
    return out


def _compare_paste(design: TechDesign, lay: _Layer, side: str) -> list[dict]:
    layer, cu = f"{side}.Paste", f"{side}.Cu"
    out, apertures = [], []
    for pad in design.pads:
        if not pad.on(layer):
            continue
        mx, my = pad.paste_margin if pad.paste_margin is not None else (None, None)
        g = probe(pad, mx, my)
        if g is None:
            continue
        apertures.append(g)
        got = lay.covered(g)
        if got < PASTE_MIN_COVERED:
            out.append(_entry("missing" if got < 0.01 else "partial", pad, layer, covered=round(got, 3)))
    designed = STRtree(apertures) if apertures else None
    others = [box(*bb) for bb in design.paste_items.get(layer, [])]
    for pad in design.pads:
        if pad.on(layer) or not pad.on(cu) or layer in pad.fp_paste:
            continue
        g = pad_probe(pad)
        if g is None:
            continue
        x, y = pad.where[0], pad.where[1]
        if any(o.contains(Point(x, y)) or o.intersects(Point(x, y).buffer(max(pad.size or (0,)) / 2 + 0.01))
               for o in others):
            continue   # board graphics or zones on the paste layer near this pad: not judged
        if designed is not None:
            near = [apertures[int(i)] for i in designed.query(g)]
            if near:
                g = g.difference(unary_union(near).buffer(PROBE_TOL_MM))
        if g.is_empty or g.area <= 0:
            continue
        extra = lay.covered(g)
        if extra > PASTE_MAX_EXTRA:
            out.append(_entry("extra", pad, layer, covered=round(extra, 3)))
    return out
