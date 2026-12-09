"""Assembly files against the schematic and the board (``assembly``): the BOM and the position (pick-and-place, CPL)
file an assembler places the parts from.

What is true comes from the design:

 - the KiCad XML netlist (``kicad-cli sch export netlist --format kicadxml``; for a variant, the netlist of that
   variant): which parts there are, which are fitted (no ``dnp``), which belong in the BOM (no ``exclude_from_bom``),
   their values and footprints;
 - the ``.kicad_pcb``: where each footprint is (position, angle, side), and which footprints KiCad leaves out of
   position files (``exclude_from_pos_files``).

Failures (exit 1):

    CPL-UNITS      a CSV (which states no unit) written in inches
    CPL-OFFSET     every part is moved by one offset: the file uses an origin KiCad does not write
    CPL-MISSING    a fitted BOM part with a footprint on the board is not in the position file
    CPL-EXTRA      a row names no footprint of the board
    CPL-DUP        a part of the schematic in two rows
    CPL-SIDE       top / bottom other than the footprint's
    CPL-POS        a part more than POS_TOL_MM from its footprint
    CPL-ROT        an angle other than the footprint's (plus the part's --rotation-offsets entry)
    BOM-MISSING    a fitted part not in the BOM, or in a row marked DNP
    BOM-DNP        a DNP part in a row not marked DNP
    BOM-EXTRA      a reference the schematic does not have, or keeps out of the BOM
    BOM-DUP        a reference listed twice
    BOM-QTY        a quantity other than the number of references in the row
    BOM-VALUE      a value other than the schematic's
    BOM-FOOTPRINT  a footprint other than the board's (library:name ids, compared by name: the library nickname
                   often differs between the schematic and a board that uses a project library)

Warnings: CPL-DNP (a DNP part in the position file), NO-FOOTPRINT (a fitted BOM part with no footprint on the board).

The file formats come from files written by kicad-cli 10.0.4 and from JLCPCB's help pages "Pick & Place File for PCB
Assembly" and "Bill of Materials(BOM) File for PCB Assembly" (both last updated 2026-09-09):

 - KiCad position file, CSV: ``Ref,Val,Package,PosX,PosY,Rot,Side`` and no unit stated (kicad-cli's default unit is
   inches); ASCII: ``## Unit = mm`` (or in) and the columns ``# Ref Val Package PosX PosY Rot Side``. PosX = x and
   PosY = -y of the footprint (the board's y points down), from the page origin or, with --use-drill-file-origin,
   from the board's drill / place origin (``aux_axis_origin``); --bottom-negate-x negates PosX of bottom parts. Rot is
   the footprint's angle as stored (-90 stays -90); Side is ``top`` or ``bottom``. Footprints marked "exclude from
   position files" are left out; DNP parts stay unless --exclude-dnp.
 - JLCPCB position file: Designator, Mid X / Mid Y ("Required units: Metric(mm)"), Layer ("Top / Bottom"), Rotation
   ("Positive values are counter clockwise").
 - KiCad BOM CSV: ``Refs,Value,Footprint,Qty,DNP`` by default; references separated by commas, ranges written as
   ``C501-C503``. The DNP column holds a word in the language KiCad runs in ("DNP", "未実装(DNP)"), or nothing.
   Grouped by fields that do not include DNP, a row that mixes fitted and DNP parts is marked DNP as a whole.
 - JLCPCB BOM: Comment (the value), Designator, Footprint (a package name such as 0402: not compared).

Positions are compared with the footprint's position (its anchor), which is what KiCad writes. A file that uses
another reference point (the centre of the pads) or fab-specific rotations shows as CPL-POS / CPL-ROT: give the fab's
rotations with --rotation-offsets, or compare those parts by hand.
"""
from __future__ import annotations

import csv
import io
import math
import re
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .gerber import UnsupportedInput
from .kicad import _S, _kids, _reference, read_sexpr
from .parts import natural_key

# ASSUMPTION: the three values below are this tool's choices, not from a document. KiCad writes positions to 1e-6 mm
# (CSV), 1e-4 mm or inch (ASCII) and angles to 1e-6 / 1e-4 degree, so its own files sit far inside them.
POS_TOL_MM = 0.01
ROT_TOL_DEG = 0.01
MATCH_SHARE = 0.5      # a frame (unit, origin, bottom X) is taken when it puts this share of the rows on their parts

SPREADSHEETS = (".xls", ".xlsx", ".xlsm", ".ods")
CPL_COLUMNS = {"ref": ("ref", "designator"), "x": ("posx", "mid x"), "y": ("posy", "mid y"),
               "rot": ("rot", "rotation"), "side": ("side", "layer")}
BOM_COLUMNS = {"refs": ("refs", "reference", "references", "designator"), "value": ("value", "val", "comment"),
               "footprint": ("footprint", "package"), "qty": ("qty", "quantity"), "dnp": ("dnp",)}
# ASSUMPTION: spellings beyond KiCad's and JLCPCB's (t / b, front / back, a DNP cell reading "no") are accepted
# because they cannot mean anything else.
SIDES = {"top": "top", "t": "top", "front": "top", "bottom": "bottom", "b": "bottom", "bot": "bottom", "back": "bottom"}
NOT_DNP = {"", "no", "n", "0", "false", "-"}
UNIT_MM = {"mm": 1.0, "in": 25.4, "mil": 0.0254}


# ----------------------------------------------------------------------------- the design
@dataclass
class BoardPart:
    ref: str
    fpid: str
    x: float          # board frame, mm, y down
    y: float
    rot: float
    side: str         # "top" / "bottom"
    attrs: tuple[str, ...]


@dataclass
class SchPart:
    ref: str
    value: str
    footprint: str
    dnp: bool
    in_bom: bool
    on_board: bool


def load_board_parts(path: str | Path) -> tuple[dict[str, BoardPart], tuple[float, float] | None, set[str]]:
    """Footprints of a .kicad_pcb by reference (the first of a reference used twice), the drill / place origin, and
    the references used more than once."""
    tree = read_sexpr(path)
    parts: dict[str, BoardPart] = {}
    twice = set()
    for fp in _kids(tree, "footprint") + _kids(tree, "module"):
        ref = _reference(fp)
        at = _kids(fp, "at")
        x, y = (float(_S(at[0][1])), float(_S(at[0][2]))) if at else (0.0, 0.0)
        rot = float(_S(at[0][3])) if at and len(at[0]) > 3 else 0.0
        layer = str(_S(_kids(fp, "layer")[0][1])) if _kids(fp, "layer") else "F.Cu"
        attrs = tuple(str(_S(a)) for a_ in _kids(fp, "attr") for a in a_[1:] if not isinstance(a, list))
        if ref in parts:
            twice.add(ref)
            continue
        parts[ref] = BoardPart(ref, str(fp[1]), x, y, rot, "bottom" if layer.startswith("B.") else "top", attrs)
    origin = None
    for setup in _kids(tree, "setup"):
        for o in _kids(setup, "aux_axis_origin"):
            origin = (float(_S(o[1])), float(_S(o[2])))
    return parts, origin, twice


def load_sch_parts(path: str | Path) -> dict[str, SchPart]:
    """Components of a KiCad XML netlist: value, footprint, and the dnp / exclude_from_bom / exclude_from_board flags
    (empty ``<property name="...">`` elements)."""
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as e:
        raise UnsupportedInput(f"{path}: not readable XML ({e})") from e
    comps = root.find("components")
    if comps is None:
        raise UnsupportedInput(f"{path}: no <components> element; is this a KiCad XML netlist?")
    out = {}
    for c in comps.findall("comp"):
        props = {p.get("name") for p in c.findall("property")}
        out[c.get("ref")] = SchPart(c.get("ref"), (c.findtext("value") or "").strip(),
                                    (c.findtext("footprint") or "").strip(), "dnp" in props,
                                    "exclude_from_bom" not in props, "exclude_from_board" not in props)
    return out


# ----------------------------------------------------------------------------- reading the files
_HEAD_UNIT = re.compile(r"\s*[(\[]\s*(mm|mil|in|inch)\s*[)\]]\s*$")


def _norm(h: str) -> tuple[str, str | None]:
    """A header cell without case, quotes and extra spaces, and the unit it names ("Mid X(mm)")."""
    h = " ".join(h.replace("﻿", "").strip().strip('"').lower().split())
    m = _HEAD_UNIT.search(h)
    if not m:
        return h, None
    return h[:m.start()].strip(), "in" if m.group(1) == "inch" else m.group(1)


def _columns(header: list[str], wanted: dict[str, tuple[str, ...]]) -> tuple[dict[str, int], dict[str, str]]:
    norm = [_norm(h) for h in header]
    names = [n for n, _ in norm]
    cols, units = {}, {}
    for k, aliases in wanted.items():
        for a in aliases:
            if a in names:
                cols[k] = names.index(a)
                if norm[cols[k]][1]:
                    units[k] = norm[cols[k]][1]
                break
    return cols, units


def _text(path: Path) -> str:
    if path.suffix.lower() in SPREADSHEETS:
        raise UnsupportedInput(f"{path.name}: spreadsheet files are not read; save it as CSV")
    return path.read_text(encoding="utf-8-sig", errors="replace")


def _table(path: Path, wanted, need) -> tuple[dict[str, int], dict[str, str], list[tuple[int, list[str]]]]:
    """Columns, header units and the (line, cells) data rows of a CSV / TSV; the header is the first row that names
    every needed column."""
    text = _text(path)
    try:
        dialect = csv.Sniffer().sniff("\n".join(text.splitlines()[:20]), delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    rows = []
    reader = csv.reader(io.StringIO(text), dialect)
    for r in reader:
        if any(c.strip() for c in r):
            rows.append((reader.line_num, r))
    for i, (_, r) in enumerate(rows[:20]):
        cols, units = _columns(r, wanted)
        if all(k in cols for k in need):
            return cols, units, rows[i + 1:]
    first = rows[0][1] if rows else []
    raise UnsupportedInput(f"{path.name}: no header with the columns {', '.join('/'.join(wanted[k]) for k in need)} "
                           f"(first row: {', '.join(first[:8]) or 'empty'})")


_NUM = re.compile(r"^\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*(mm|mil|in)?\s*$", re.I)


def _length(cell: str, where: str) -> tuple[float, str | None]:
    m = _NUM.match(cell)
    if not m:
        raise UnsupportedInput(f"{where}: {cell!r} is not a coordinate")
    return float(m.group(1)), (m.group(2) or "").lower() or None


def _angle(cell: str, where: str) -> float:
    try:
        return float(cell.strip().rstrip("°"))
    except ValueError:
        raise UnsupportedInput(f"{where}: {cell!r} is not an angle") from None


def _side(cell: str, where: str) -> str:
    s = SIDES.get(cell.strip().lower())
    if s is None:
        raise UnsupportedInput(f"{where}: side {cell!r} is neither top nor bottom")
    return s


@dataclass
class CplRow:
    ref: str
    x: float          # as written
    y: float
    rot: float
    side: str
    unit: str | None  # stated in the cell, the header or the file; None: not stated
    line: int


def read_cpl(path: str | Path) -> tuple[list[CplRow], str]:
    """Rows of a position file and its kind ("KiCad ASCII" / "CSV")."""
    p = Path(path)
    text = _text(p)
    if text.lstrip().startswith("##"):
        unit, rows = None, []
        for n, line in enumerate(text.splitlines(), 1):
            m = re.match(r"##\s*Unit\s*=\s*(mm|in)", line, re.I)
            if m:
                unit = m.group(1).lower()
            t = line.split()
            if not t or t[0].startswith("#"):
                continue
            if line[0].isspace():            # empty Ref column (footprints without a reference); CSV: ""
                continue
            where = f"{p.name} line {n}"
            if len(t) < 5:
                raise UnsupportedInput(f"{where}: expected Ref ... PosX PosY Rot Side")
            rows.append(CplRow(t[0], _length(t[-4], where)[0], _length(t[-3], where)[0], _angle(t[-2], where),
                               _side(t[-1], where), unit, n))
        if unit is None:
            raise UnsupportedInput(f"{p.name}: KiCad position file without a '## Unit' line")
        return rows, "KiCad ASCII"
    cols, units, data = _table(p, CPL_COLUMNS, ("ref", "x", "y", "rot", "side"))
    rows = []
    for n, r in data:
        if len(r) <= max(cols.values()) or not r[cols["ref"]].strip():
            continue
        where = f"{p.name} line {n}"
        x, ux = _length(r[cols["x"]], where)
        y, uy = _length(r[cols["y"]], where)
        ux, uy = ux or units.get("x"), uy or units.get("y")
        if ux != uy:
            raise UnsupportedInput(f"{where}: X and Y in different units")
        rows.append(CplRow(r[cols["ref"]].strip(), x, y, _angle(r[cols["rot"]], where), _side(r[cols["side"]], where),
                           ux, n))
    return rows, "CSV"


_RANGE = re.compile(r"^([A-Za-z_]+)(\d+)-(?:\1)?(\d+)$")


def expand_refs(cell: str) -> list[str]:
    """``C1,C3-C5 R2`` -> C1, C3, C4, C5, R2 (commas, semicolons or spaces between references; KiCad's ranges)."""
    out = []
    for tok in re.split(r"[,;\s]+", cell.strip()):
        m = _RANGE.match(tok)
        if m and int(m.group(2)) <= int(m.group(3)) <= int(m.group(2)) + 10000:
            out += [f"{m.group(1)}{i}" for i in range(int(m.group(2)), int(m.group(3)) + 1)]
        elif tok:
            out.append(tok)
    return out


@dataclass
class BomRow:
    refs: list[str]
    value: str | None
    footprint: str | None
    qty: str | None
    dnp: bool
    line: int


def read_bom(path: str | Path) -> tuple[list[BomRow], set[str]]:
    """Rows of a BOM and the columns it has (refs, value, footprint, qty, dnp)."""
    p = Path(path)
    cols, _, data = _table(p, BOM_COLUMNS, ("refs",))

    def get(r, k):
        return r[cols[k]].strip() if k in cols and cols[k] < len(r) else None

    rows = []
    for n, r in data:
        refs = expand_refs(get(r, "refs") or "")
        if refs:
            rows.append(BomRow(refs, get(r, "value"), get(r, "footprint"), get(r, "qty"),
                               (get(r, "dnp") or "").lower() not in NOT_DNP, n))
    return rows, set(cols)


def read_rotation_offsets(path: str | Path) -> tuple[dict[str, float], dict[str, float]]:
    """``--rotation-offsets``: a CSV with an Offset column (degrees, added to the board's angle) and a Ref or a
    Footprint column (library:name, or the name alone). Returns (by reference, by footprint)."""
    p = Path(path)
    cols, _, data = _table(p, {"ref": ("ref", "designator", "reference"), "footprint": ("footprint",),
                               "offset": ("offset", "rotation offset")}, ("offset",))
    if "ref" not in cols and "footprint" not in cols:
        raise UnsupportedInput(f"{p.name}: needs a Ref or a Footprint column next to Offset")
    by_ref, by_fp = {}, {}
    for n, r in data:
        cell = lambda k: r[cols[k]].strip() if k in cols and cols[k] < len(r) else ""  # noqa: E731
        off = _angle(cell("offset"), f"{p.name} line {n}")
        if cell("ref"):
            by_ref.update((ref, off) for ref in expand_refs(cell("ref")))
        elif cell("footprint"):
            by_fp[cell("footprint")] = off
    return by_ref, by_fp


# ----------------------------------------------------------------------------- comparing
@dataclass
class AssemblyResult:
    problems: list[dict] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    counts: dict = field(default_factory=dict)
    cpl: dict | None = None
    bom: dict | None = None

    @property
    def ok(self) -> bool:
        return not self.problems

    def kinds(self) -> Counter:
        return Counter(p["problem"] for p in self.problems)

    def to_dict(self) -> dict:
        return {"ok": self.ok, **self.__dict__}


def _p(kind: str, ref: str | None, text: str, **kw) -> dict:
    return {"problem": kind, "ref": ref, "text": text, **kw}


@dataclass(frozen=True)
class Frame:
    """How a position file maps the board: its unit (when the file states none), origin, bottom X negated, and an
    extra shift (mm, in the file's axes)."""
    unit: str
    origin_name: str
    origin: tuple[float, float]
    negx: bool
    shift: tuple[float, float] = (0.0, 0.0)

    def expected(self, bp: BoardPart) -> tuple[float, float]:
        x = bp.x - self.origin[0]
        return (-x if self.negx and bp.side == "bottom" else x) + self.shift[0], -(bp.y - self.origin[1]) + self.shift[1]

    def file_mm(self, r: CplRow) -> tuple[float, float]:
        s = UNIT_MM[r.unit or self.unit]     # a unit the row states wins
        return r.x * s, r.y * s

    def distance(self, r: CplRow, bp: BoardPart) -> float:
        (fx, fy), (ex, ey) = self.file_mm(r), self.expected(bp)
        return math.hypot(fx - ex, fy - ey)

    def hits(self, rows, board) -> int:
        return sum(self.distance(r, board[r.ref]) <= POS_TOL_MM for r in rows)

    def describe(self) -> dict:
        return {"unit": self.unit, "origin": self.origin_name, "bottom_x_negated": self.negx,
                "shift_mm": list(self.shift)}


def find_frame(rows, board, origin, units=None, offset=None) -> tuple[Frame, int, bool]:
    """The frame that puts most rows on their footprints: (frame, rows it places, True when it needed a shift that
    neither KiCad nor ``offset`` gives). Raises UnsupportedInput when no frame places MATCH_SHARE of the rows."""
    stated = Counter(r.unit for r in rows if r.unit)
    unit_choices = [units] if units else ([stated.most_common(1)[0][0]] if stated else ["mm", "in"])
    origins = [("page origin", (0.0, 0.0))]
    if origin and origin != (0.0, 0.0) and offset is None:
        origins.append(("drill / place origin", origin))
    shift = tuple(offset) if offset is not None else (0.0, 0.0)
    frames = [Frame(u, n, o, neg, shift) for u in unit_choices for n, o in origins for neg in (False, True)]
    scored = [(f.hits(rows, board), -i, f) for i, f in enumerate(frames)]
    hits, _, best = max(scored, key=lambda t: t[:2])
    if hits >= MATCH_SHARE * len(rows):
        return best, hits, False
    # every part moved by one offset: the most common difference (to 0.01 mm), then refined to the rows in it
    found = []
    for u in unit_choices:
        for neg in (False, True):
            f0 = Frame(u, "page origin", (0.0, 0.0), neg)
            diffs = {}
            for r in rows:
                (fx, fy), (ex, ey) = f0.file_mm(r), f0.expected(board[r.ref])
                diffs.setdefault((round(fx - ex, 2), round(fy - ey, 2)), []).append((fx - ex, fy - ey))
            group = max(diffs.values(), key=len)
            d = (round(sum(a for a, _ in group) / len(group), 4), round(sum(b for _, b in group) / len(group), 4))
            f = Frame(u, f"page origin moved by ({d[0]:g}, {d[1]:g}) mm", (0.0, 0.0), neg, d)
            found.append((f.hits(rows, board), f))
    hits2, f = max(found, key=lambda t: t[0])
    if hits2 >= MATCH_SHARE * len(rows):
        return f, hits2, True
    raise UnsupportedInput(f"no origin and unit put the position file's parts on the board (best: {max(hits, hits2)} "
                           f"of {len(rows)} parts); is it for this board?")


def compare_cpl(rows: list[CplRow], board: dict[str, BoardPart], sch: dict[str, SchPart], to_place: set[str],
                origin, res: AssemblyResult, units=None, offset=None, rot_offsets=({}, {})) -> None:
    seen = Counter(r.ref for r in rows)
    for ref, n in sorted(seen.items(), key=lambda t: natural_key(t[0])):
        if n > 1 and ref in sch:
            res.problems.append(_p("CPL-DUP", ref, f"in {n} rows of the position file"))
    for r in rows:
        if r.ref not in board:
            res.problems.append(_p("CPL-EXTRA", r.ref, "no footprint of the board has this reference", line=r.line))
        elif r.ref in sch and sch[r.ref].dnp:
            res.warnings.append(_p("CPL-DNP", r.ref, "DNP part in the position file"))
    for ref in sorted(to_place - set(seen), key=natural_key):
        bp = board[ref]
        kind = "SMD" if "smd" in bp.attrs else "through-hole" if "through_hole" in bp.attrs else "no type"
        why = ("; the board marks it DNP and the schematic does not, so a file written with --exclude-dnp leaves it out"
               if "dnp" in bp.attrs else "; pass --smd-only if only SMD parts are placed" if kind != "SMD" else "")
        res.problems.append(_p("CPL-MISSING", ref, f"fitted and in the BOM, but not in the position file ({bp.side}, "
                               f"{kind}{why})"))
    placed = [r for r in rows if r.ref in board and seen[r.ref] == 1]
    if not placed:
        return
    frame, hits, shifted = find_frame(placed, board, origin, units, offset)
    res.cpl["frame"] = frame.describe()
    res.cpl["rows_on_their_parts"] = hits
    if shifted:
        d = frame.shift
        where = (f"not by the --cpl-offset given ({offset[0]:g}, {offset[1]:g})" if offset is not None else
                 "from where KiCad writes them (page origin or drill / place origin): the file uses another origin, "
                 "or the board moved after the export")
        res.problems.append(_p("CPL-OFFSET", None, f"{hits} of {len(placed)} parts are moved by ({d[0]:g}, {d[1]:g}) mm, "
                               f"{where}. If the assembler expects this origin, pass --cpl-offset={d[0]:g},{d[1]:g}",
                               offset=list(d)))
    if frame.unit == "in" and not any(r.unit for r in placed) and units != "in":
        res.problems.append(_p("CPL-UNITS", None, "the CSV states no unit and its numbers are inches (kicad-cli's "
                               "default): an assembler that reads mm (JLCPCB requires mm) places every part wrong. "
                               "Export with --units mm, or pass --cpl-units in if the assembler reads inches"))
    by_ref, by_fp = rot_offsets
    for r in placed:
        if r.ref not in to_place:
            continue
        bp = board[r.ref]
        d = frame.distance(r, bp)
        if d > POS_TOL_MM:
            (fx, fy), (ex, ey) = frame.file_mm(r), frame.expected(bp)
            res.problems.append(_p("CPL-POS", r.ref, f"at ({fx:.3f}, {fy:.3f}) mm in the file, the board has it at "
                                   f"({ex:.3f}, {ey:.3f}): {d:.3f} mm away", distance=round(d, 4)))
        if r.side != bp.side:
            res.problems.append(_p("CPL-SIDE", r.ref, f"{r.side} in the file, {bp.side} on the board"))
        off = by_ref.get(r.ref, by_fp.get(bp.fpid, by_fp.get(bp.fpid.split(":")[-1], 0.0)))
        diff = (r.rot - bp.rot - off) % 360
        diff = min(diff, 360 - diff)
        if diff > ROT_TOL_DEG:
            how = f" (board {bp.rot:g} + offset {off:g})" if off else ""
            res.problems.append(_p("CPL-ROT", r.ref, f"{r.rot:g} degrees in the file, {(bp.rot + off) % 360:g} "
                                   f"expected{how}: {diff:g} degrees apart", difference=round(diff, 4)))


def compare_bom(rows: list[BomRow], columns: set[str], sch: dict[str, SchPart], board: dict[str, BoardPart],
                res: AssemblyResult, values: bool = True) -> None:
    where: dict[str, list[BomRow]] = {}
    for r in rows:
        for ref in r.refs:
            where.setdefault(ref, []).append(r)
        if r.qty:
            try:
                q = float(r.qty)
            except ValueError:
                q = None
            if q != len(r.refs):
                res.problems.append(_p("BOM-QTY", ",".join(r.refs), f"quantity {r.qty} for {len(r.refs)} references",
                                       line=r.line))
    for ref in sorted(where, key=natural_key):
        rs = where[ref]
        if len(rs) > 1:
            res.problems.append(_p("BOM-DUP", ref, f"listed {len(rs)} times"))
        s = sch.get(ref)
        if s is None:
            res.problems.append(_p("BOM-EXTRA", ref, "not in the schematic"))
            continue
        if not s.in_bom:
            res.problems.append(_p("BOM-EXTRA", ref, "the schematic keeps it out of the BOM (exclude from BOM)"))
            continue
        r = rs[0]
        if s.dnp and not r.dnp:
            res.problems.append(_p("BOM-DNP", ref, "DNP in the schematic, but in the BOM"
                                   + (" in a row not marked DNP" if "dnp" in columns else " (no DNP column)")))
        if not s.dnp and r.dnp:
            res.problems.append(_p("BOM-MISSING", ref, "fitted in the schematic, but its BOM row is marked DNP"
                                   + (" (grouped with DNP parts? group the BOM by DNP too)" if len(r.refs) > 1 else "")))
        if values and r.value is not None and r.value != s.value:
            res.problems.append(_p("BOM-VALUE", ref, f"{r.value!r} in the BOM, {s.value!r} in the schematic"))
        if r.footprint and ":" in r.footprint:
            want, src = (board[ref].fpid, "board") if ref in board else (s.footprint, "schematic")
            if r.footprint.split(":", 1)[1] != want.split(":", 1)[-1]:
                res.problems.append(_p("BOM-FOOTPRINT", ref, f"{r.footprint} in the BOM, {want or '(none)'} on the {src}"))
    for ref in sorted(sch, key=natural_key):
        if sch[ref].in_bom and not sch[ref].dnp and ref not in where:
            res.problems.append(_p("BOM-MISSING", ref, "fitted in the schematic, not in the BOM"))
    if "value" not in columns:
        res.notes.append("the BOM has no value / comment column: values not compared")
    elif not values:
        res.notes.append("--ignore-values: BOM values not compared")
    if "footprint" in columns and not any(r.footprint and ":" in r.footprint for r in rows):
        res.notes.append("the BOM's footprints are not library:name ids (package names such as 0402): not compared")


ORDER = ["CPL-UNITS", "CPL-OFFSET", "CPL-MISSING", "CPL-EXTRA", "CPL-DUP", "CPL-SIDE", "CPL-POS", "CPL-ROT",
         "BOM-MISSING", "BOM-DNP", "BOM-EXTRA", "BOM-DUP", "BOM-QTY", "BOM-VALUE", "BOM-FOOTPRINT"]


def run_assembly(netlist, pcb, cpl=None, bom=None, smd_only: bool = False, units: str | None = None,
                 offset: tuple[float, float] | None = None, rotation_offsets=None, values: bool = True) -> AssemblyResult:
    if cpl is None and bom is None:
        raise ValueError("give a position file (--cpl), a BOM (--bom), or both")
    sch = load_sch_parts(netlist)
    board, origin, twice = load_board_parts(pcb)
    res = AssemblyResult()
    res.notes += [f"reference {ref} is used by more than one footprint; the first is compared"
                  for ref in sorted(twice & set(sch), key=natural_key)]
    fitted = {r for r, s in sch.items() if s.in_bom and not s.dnp}
    for ref in sorted(fitted - set(board), key=natural_key):
        if sch[ref].on_board:
            res.warnings.append(_p("NO-FOOTPRINT", ref, "fitted and in the BOM, but no footprint on the board"))
    to_place = {r for r in fitted & set(board) if "exclude_from_pos_files" not in board[r].attrs
                and (not smd_only or "smd" in board[r].attrs)}
    res.counts = {"schematic_parts": len(sch), "fitted_in_bom": len(fitted), "dnp": sum(s.dnp for s in sch.values()),
                  "footprints": len(board), "to_place": len(to_place)}
    if cpl is not None:
        rows, kind = read_cpl(cpl)
        res.cpl = {"file": Path(cpl).name, "kind": kind, "rows": len(rows)}
        if smd_only:
            res.notes.append("--smd-only: parts without the SMD attribute are not expected in the position file")
        offs = read_rotation_offsets(rotation_offsets) if rotation_offsets else ({}, {})
        compare_cpl(rows, board, sch, to_place, origin, res, units, offset, offs)
    if bom is not None:
        rows_b, columns = read_bom(bom)
        res.bom = {"file": Path(bom).name, "rows": len(rows_b), "references": sum(len(r.refs) for r in rows_b)}
        compare_bom(rows_b, columns, sch, board, res, values)
    res.problems.sort(key=lambda p: (ORDER.index(p["problem"]), natural_key(p["ref"] or "")))
    return res
