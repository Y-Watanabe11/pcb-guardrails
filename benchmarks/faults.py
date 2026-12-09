"""Fault-injection benchmark: how often do the checks catch a fault in the exported fab files?

Each mutant is a copy of a board's fab folder (Gerber + Excellon, as exported) with exactly one fault written into
the files: a copper layer file missing or empty, the pours of a layer gone, a layer or the drill shifted, one hole
missing, the drill read in the wrong unit, a drill tool of the wrong size, a hole's plating swapped, a slot turned,
a hole added, a short between two neighbouring pads, a pad flash missing; a solder mask or paste file missing,
shifted, or of the other side, a mask opening or paste aperture missing, paste added to a pad that has none, the
mask file used as the paste file; in the position file (KiCad CSV) a part missing, moved, rotated or on the other side,
or the whole file in inches; in the BOM (KiCad's default CSV, one reference per row) a fitted part missing or marked
DNP, a DNP part fitted, two values swapped, a footprint changed. Every mutant is a defect by construction: the fab or
the assembler would build something other than the design. ``netcheck`` (``fill`` for layers that are planes in the
clean board, ``assembly`` when the board has a position file or BOM) then runs on the mutant, and the result is
counted as

    FAIL          a check exited 1: the fault was found
    NOT CHECKED   no check failed, but one exited 2: the files were not accepted as checkable
    MISSED        every check exited 0: the fault passed

The clean board must pass the same checks first; boards that do not are skipped (their mutants could not be told
apart from the existing failures).

    python benchmarks/faults.py --boards boards.json --out results.json [--samples 5] [--seed 1] [--workers 4]

``boards.json``: ``[{"id": "...", "fab": "<folder>", "netlist": "<board.net.xml>", "pcb": "<board.kicad_pcb>",
"cpl": "<pos.csv>", "bom": "<bom.csv>"}]`` (``netlist`` / ``pcb`` may be left out: then only ``fill`` runs; ``cpl`` /
``bom`` may be left out). The Gerbers must use ``%FSLA..%`` integer
coordinates and the drill files decimal Excellon, as KiCad writes them by default.
"""
from __future__ import annotations

import argparse
import contextlib
import csv
import io
import json
import random
import re
import shutil
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from pcb_guardrails.assembly import load_board_parts, load_sch_parts
from pcb_guardrails.cli import main as cli_main
from pcb_guardrails.fill import run_fill
from pcb_guardrails.gerber import discover, parse_drill, parse_gerber
from pcb_guardrails.kicad import copper_name, load_net_ties, load_netlist, load_pcb
from pcb_guardrails.maskpaste import load_tech
from pcb_guardrails.parts import natural_key
from shapely.ops import unary_union

SHIFTS_MM = (0.05, 0.1, 0.2, 0.5)
# ASSUMPTION: a layer whose clean copper covers at least 30 % of the board is a plane, and the benchmark asks
# `fill` for at least half of its clean coverage. A real check takes the planes and their minimum from the stack-up.
PLANE_MIN_COVERAGE = 0.30
PLANE_MIN_FRACTION = 0.5
SHORT_WIDTH_MM = 0.1
SHORT_CANDIDATES = 50   # shorts are drawn between pads among the closest pairs of different nets
TOOL_DELTA_MM = 0.1     # a drill tool written this much larger than the board's hole
EXTRA_HOLE_CLEAR_MM = 1.0   # an added hole keeps this far from every hole of the board
PASTE_DOT = 0.8          # paste added to a pad: a dot this fraction of the pad's smaller side across
# A part turned 90 degrees no longer fits its pads when it has two or more; turned 180 degrees, a two-pad part fits
# again, so 180-degree turns are drawn from parts with three or more pads.
ROTATIONS = ((90, 2), (180, 3))
ASM = "asm/"             # edits of the position file and BOM carry this prefix
KICAD_POS_HEADER = ["Ref", "Val", "Package", "PosX", "PosY", "Rot", "Side"]


# ----------------------------------------------------------------------------- text-level edits
def _gerber_scale(text: str) -> float:
    """File units per mm for a Gerber file (``%FSLAX46Y46*%`` with ``%MOMM*%`` -> 1e6)."""
    m = re.search(r"%FSLAX(\d)(\d)Y\d\d\*%", text)
    if not m:
        raise ValueError("only %FSLA..% integer Gerber coordinates are supported")
    per_mm = 1 / 25.4 if "%MOIN*%" in text else 1.0
    return per_mm * 10 ** int(m.group(2))


def _operation_lines(text: str):
    """Yield (index, line, is_operation) for each line; lines inside %...% blocks and G04 comments are not operations."""
    in_block = False
    for i, line in enumerate(text.splitlines(keepends=True)):
        s = line.strip()
        starts = s.startswith("%")
        if in_block or starts:
            in_block = not (s.endswith("%") and (len(s) > 1 or in_block))
            yield i, line, False
            continue
        yield i, line, not s.startswith("G04")


def shift_gerber(text: str, dx: float, dy: float) -> str:
    """Move every X / Y coordinate (not the I / J arc offsets, which are relative) by (dx, dy) mm."""
    k = _gerber_scale(text)
    ox, oy = round(dx * k), round(dy * k)

    def move(m):
        return f"{m.group(1)}{int(m.group(2)) + (ox if m.group(1) == 'X' else oy)}"

    return "".join(re.sub(r"([XY])([+-]?\d+)", move, line) if op else line for _, line, op in _operation_lines(text))


def drop_regions(text: str) -> str:
    """The layer without its regions (G36 ... G37): what a board with unfilled pours plots."""
    return re.sub(r"G36\*.*?G37\*\n?", "", text, flags=re.S)


def empty_gerber(text: str) -> str:
    """Header and aperture definitions only: a layer with no copper."""
    keep = [line for _, line, op in _operation_lines(text) if not op]
    return "".join(keep) + "M02*\n"


def add_stroke(text: str, a: tuple[float, float], b: tuple[float, float], width: float) -> str:
    """A dark stroke from a to b (mm, Gerber frame), appended before M02."""
    k = _gerber_scale(text)
    unit_w = width / 25.4 if "%MOIN*%" in text else width
    used = {int(d) for d in re.findall(r"%ADD(\d+)", text)}
    d = max(used | {9}) + 1
    cmd = (f"%LPD*%\n%ADD{d}C,{unit_w:.6f}*%\nD{d}*\n"
           f"X{round(a[0] * k)}Y{round(a[1] * k)}D02*\nG01*\nX{round(b[0] * k)}Y{round(b[1] * k)}D01*\n")
    i = text.rfind("M02*")
    if i < 0:
        raise ValueError("no M02 in the Gerber file")
    return text[:i] + cmd + text[i:]


def drop_flash_at(text: str, xy: tuple[float, float], tol_mm: float = 0.001) -> str | None:
    """The layer without the flash (D03) at xy, or None if there is no flash there written with both X and Y."""
    k = _gerber_scale(text)
    lines = text.splitlines(keepends=True)
    for i, line, op in _operation_lines(text):
        m = op and re.match(r"^(?:G0[123])?X([+-]?\d+)Y([+-]?\d+)D0?3\*", line.strip())
        if m and abs(int(m.group(1)) / k - xy[0]) <= tol_mm and abs(int(m.group(2)) / k - xy[1]) <= tol_mm:
            return "".join(lines[:i] + lines[i + 1:])
    return None


def has_image(text: str) -> bool:
    """A Gerber file draws something: a flash, a stroke or a region."""
    return any(op and re.search(r"D0?[13]\*", line) for _i, line, op in _operation_lines(text))


def other_side(text: str) -> str:
    """The same image declared for the other side (``Soldermask,Top`` <-> ``Soldermask,Bot``, likewise Paste)."""
    return re.sub(r"(TF\.FileFunction,(?:Soldermask|Paste)),(Top|Bot)",
                  lambda m: f"{m.group(1)},{'Bot' if m.group(2) == 'Top' else 'Top'}", text)


def mask_as_paste(text: str) -> str:
    """A solder mask file declared as the paste layer of the same side (openings read as paste)."""
    return re.sub(r"TF\.FilePolarity,Negative", "TF.FilePolarity,Positive", re.sub(r"TF\.FileFunction,Soldermask,", "TF.FileFunction,Paste,", text))


def same_image(a: str, b: str, tol_mm2: float = 1e-6) -> bool:
    """Two Gerber files draw the same dark image (attributes and polarity statements aside)."""
    with tempfile.TemporaryDirectory() as t:
        images = []
        for i, text in enumerate((a, b)):
            f = Path(t) / f"{i}.gbr"
            f.write_text(text, encoding="utf-8")
            images.append(unary_union(parse_gerber(f).objects))
    return images[0].symmetric_difference(images[1]).area <= tol_mm2


def add_flash(text: str, xy: tuple[float, float], d: float) -> str:
    """A dark round flash of diameter d (mm) at xy (Gerber frame), appended before M02."""
    k = _gerber_scale(text)
    unit_d = d / 25.4 if "%MOIN*%" in text else d
    used = {int(n) for n in re.findall(r"%ADD(\d+)", text)}
    n = max(used | {9}) + 1
    cmd = f"%LPD*%\n%ADD{n}C,{unit_d:.6f}*%\nD{n}*\nX{round(xy[0] * k)}Y{round(xy[1] * k)}D03*\n"
    i = text.rfind("M02*")
    if i < 0:
        raise ValueError("no M02 in the Gerber file")
    return text[:i] + cmd + text[i:]


@dataclass
class DrillHit:
    line: int
    plated: bool
    via: bool


def drill_hits(text: str) -> list[DrillHit]:
    """Single hits (not slots) of a decimal Excellon file, with plating and via / component from KiCad's
    ``TA.AperFunction`` comments."""
    tools, pending, cur, hits = {}, None, None, []
    for i, line in enumerate(text.splitlines()):
        s = line.strip()
        m = re.match(r";\s*#@!\s*TA\.AperFunction,(Plated|NonPlated),[^,]*,(\w+)", s)
        if m:
            pending = (m.group(1) == "Plated", m.group(2) == "ViaDrill")
            continue
        m = re.match(r"^T(\d+)C", s)
        if m:
            tools[int(m.group(1))], pending = pending, None
            continue
        m = re.match(r"^T(\d+)$", s)
        if m:
            cur = int(m.group(1))
            continue
        if cur and re.match(r"^X[-+]?[\d.]+Y[-+]?[\d.]+$", s) and tools.get(cur):
            plated, via = tools[cur]
            hits.append(DrillHit(i, plated, via))
    return hits


def _excellon_unit(text: str) -> float:
    """mm per file unit of a decimal Excellon file."""
    return 25.4 if re.search(r"(?m)^INCH", text.split("%")[0]) else 1.0


def drill_tools(text: str) -> dict[int, dict]:
    """Tools of a decimal Excellon file that have hits or slots: {tool: {"d_mm", "plated", "line", "attr_line"}}, with
    plating from KiCad's ``TA.AperFunction`` comment before each tool (None without one)."""
    unit = _excellon_unit(text)
    tools, pending, cur, used = {}, None, None, set()
    for i, line in enumerate(text.splitlines()):
        s = line.strip()
        m = re.match(r";\s*#@!\s*TA\.AperFunction,(Plated|NonPlated),", s)
        if m:
            pending = (i, m.group(1) == "Plated")
            continue
        m = re.match(r"^T(\d+)C([\d.]+)", s)
        if m:
            tools[int(m.group(1))] = {"d_mm": float(m.group(2)) * unit, "line": i,
                                      "plated": pending[1] if pending else None, "attr_line": pending[0] if pending else None}
            pending = None
            continue
        m = re.match(r"^T(\d+)$", s)
        if m:
            cur = int(m.group(1))
            continue
        if cur in tools and re.match(r"^X[-+]?[\d.]+Y", s):
            used.add(cur)
    return {t: v for t, v in tools.items() if t in used}


def resize_tool(text: str, tool: int, delta_mm: float) -> str:
    """Tool ``tool`` drawn ``delta_mm`` larger: every hole and slot of that tool changes size."""
    unit = _excellon_unit(text)

    def grow(m):
        return f"{m.group(1)}{float(m.group(2)) + delta_mm / unit:.4f}"
    return re.sub(rf"(?m)^(T{tool}C)([\d.]+)", grow, text, count=1)


def flip_plating(text: str, tool: int) -> str | None:
    """Tool ``tool`` with its KiCad plating attribute swapped (Plated <-> NonPlated); None without an attribute."""
    t = drill_tools(text).get(tool)
    if not t or t["attr_line"] is None:
        return None
    lines = text.splitlines(keepends=True)
    a = lines[t["attr_line"]]
    lines[t["attr_line"]] = (a.replace("NonPlated,NPTH", "Plated,PTH") if "NonPlated" in a
                             else a.replace("Plated,PTH", "NonPlated,NPTH"))
    return "".join(lines)


def slots(text: str) -> list[int]:
    """Line numbers of G85 slots (``X..Y..G85X..Y..``)."""
    return [i for i, line in enumerate(text.splitlines()) if re.match(r"^X[-+]?[\d.]+Y[-+]?[\d.]+G85X", line.strip())]


def turn_slot(text: str, line: int) -> str:
    """The G85 slot on ``line`` turned 90 degrees about its centre."""
    lines = text.splitlines(keepends=True)
    x1, y1, x2, y2 = (float(v) for v in re.match(r"^X([-+]?[\d.]+)Y([-+]?[\d.]+)G85X([-+]?[\d.]+)Y([-+]?[\d.]+)",
                                                  lines[line].strip()).groups())
    cx, cy, hx, hy = (x1 + x2) / 2, (y1 + y2) / 2, (x2 - x1) / 2, (y2 - y1) / 2
    lines[line] = f"X{cx + hy:.4f}Y{cy - hx:.4f}G85X{cx - hy:.4f}Y{cy + hx:.4f}\n"
    return "".join(lines)


def add_hit(text: str, tool: int, xy: tuple[float, float]) -> str:
    """One more hit of ``tool`` at xy (mm, file frame), just before the end of the file (M30)."""
    unit = _excellon_unit(text)
    i = text.rfind("M30")
    if i < 0:
        raise ValueError("no M30 in the drill file")
    return text[:i] + f"T{tool}\nX{xy[0] / unit:.4f}Y{xy[1] / unit:.4f}\n" + text[i:]


def shift_excellon(text: str, dx: float, dy: float) -> str:
    def move(m):
        return f"X{float(m.group(1)) + dx:.4f}Y{float(m.group(2)) + dy:.4f}"
    if "INCH" in text.split("%")[0]:
        dx, dy = dx / 25.4, dy / 25.4
    return re.sub(r"(?m)^X([-+]?[\d.]+)Y([-+]?[\d.]+)", move, text)


def csv_rows(text: str) -> list[tuple[int, list[str]]]:
    """(line index, cells) of every line of a CSV whose cells hold no line breaks (KiCad's position file and BOM)."""
    return [(i, next(csv.reader([line]))) for i, line in enumerate(text.splitlines()) if line.strip()]


def put_row(text: str, i: int, cells: list[str] | None, quote_all: bool) -> str:
    """The text with line i replaced by the cells (KiCad's quoting: every cell for a BOM; Ref, Val and Package for a
    position file), or removed when cells is None."""
    lines = text.splitlines(keepends=True)
    if cells is None:
        return "".join(lines[:i] + lines[i + 1:])
    q = lambda c: '"' + c.replace('"', '""') + '"'  # noqa: E731
    row = ",".join(q(c) if quote_all or k < 3 else c for k, c in enumerate(cells))
    end = lines[i][len(lines[i].rstrip("\r\n")):]
    return "".join(lines[:i] + [row + end] + lines[i + 1:])


def pos_in_inches(text: str) -> str:
    """A KiCad position CSV in mm rewritten with its coordinates in inches (what kicad-cli writes by default)."""
    for i, cells in reversed(csv_rows(text)[1:]):
        cells = cells[:3] + [f"{float(cells[3]) / 25.4:.6f}", f"{float(cells[4]) / 25.4:.6f}"] + cells[5:]
        text = put_row(text, i, cells, False)
    return text


# ----------------------------------------------------------------------------- mutants
@dataclass
class Board:
    id: str
    fab: Path
    netlist: Path | None = None
    pcb: Path | None = None
    cpl: Path | None = None
    bom: Path | None = None
    plane_min: dict[str, float] = field(default_factory=dict)


@dataclass
class Mutant:
    board: str
    fault: str
    detail: str
    edits: list[tuple[str, str | None]]   # (file name, new text, or None to delete the file)


def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8", errors="replace")


def mutants(board: Board, samples: int, rng: random.Random) -> list[Mutant]:
    files = discover(board.fab)
    n = len(files.copper)
    out: list[Mutant] = []
    add = lambda fault, detail, edits: out.append(Mutant(board.id, fault, detail, edits))  # noqa: E731
    for num, _side, path in files.copper:
        layer, text = copper_name(num, n), _read(path)
        add("layer file missing", layer, [(path.name, None)])
        add("layer empty", layer, [(path.name, empty_gerber(text))])
        if "G36" in text:
            add("pours missing", layer, [(path.name, drop_regions(text))])
        for s in SHIFTS_MM:
            add(f"layer shifted {s} mm", layer, [(path.name, shift_gerber(text, s, 0.0))])
    drills = [(p, _read(p)) for p in files.drills]
    if drills:
        add("drill files missing", ", ".join(p.name for p, _ in drills), [(p.name, None) for p, _ in drills])
    for p, text in drills:
        if re.search(r"(?m)^METRIC", text):
            add("drill in the wrong unit", p.name, [(p.name, re.sub(r"(?m)^METRIC", "INCH", text))])
        for s in SHIFTS_MM:
            add(f"drill shifted {s} mm", p.name, [(p.name, shift_excellon(text, s, 0.0))])
    def drop_hits(kind, pick):
        pool = [(p, text, h) for p, text in drills for h in drill_hits(text) if pick(h)]
        for p, text, h in rng.sample(pool, min(samples, len(pool))):
            lines = text.splitlines(keepends=True)
            add(kind, f"{p.name} line {h.line + 1}: {lines[h.line].strip()}", [(p.name, "".join(lines[:h.line] + lines[h.line + 1:]))])

    drop_hits("via hole missing", lambda h: h.plated and h.via)
    drop_hits("component hole missing", lambda h: h.plated and not h.via)
    if board.pcb and board.netlist:
        out += _pad_mutants(board, files, samples, rng)
    # drawn last, so the samples above stay those of the first published run (same seed, same mutants)
    drop_hits("unplated hole missing", lambda h: not h.plated)
    tools = [(p, text, t, v) for p, text in drills for t, v in sorted(drill_tools(text).items())]
    for p, text, t, v in rng.sample(tools, min(samples, len(tools))):
        add(f"drill size +{TOOL_DELTA_MM} mm", f"{p.name} T{t} ({v['d_mm']:.3f} mm)", [(p.name, resize_tool(text, t, TOOL_DELTA_MM))])
    attributed = [x for x in tools if x[3]["attr_line"] is not None]
    for p, text, t, v in rng.sample(attributed, min(samples, len(attributed))):
        add("hole plating swapped", f"{p.name} T{t} ({'plated' if v['plated'] else 'not plated'})",
            [(p.name, flip_plating(text, t))])
    pool = [(p, text, i) for p, text in drills for i in slots(text)]
    for p, text, i in rng.sample(pool, min(samples, len(pool))):
        add("slot turned 90 degrees", f"{p.name} line {i + 1}", [(p.name, turn_slot(text, i))])
    _extra_holes(drills, samples, rng, add)
    if board.pcb and board.netlist:
        out += _tech_mutants(board, files, samples, rng)
    if board.pcb and board.netlist and (board.cpl or board.bom):
        out += _asm_mutants(board, samples, rng)
    return out


def _asm_mutants(board: Board, samples: int, rng: random.Random) -> list[Mutant]:
    """Faults in the position file and the BOM. Drawn after every other class (same seed, same earlier mutants).
    Only fitted parts (in the BOM, not DNP) with one row each are changed, except where a DNP part is the fault."""
    out: list[Mutant] = []
    add = lambda fault, detail, edits: out.append(Mutant(board.id, fault, detail, edits))  # noqa: E731
    sch = load_sch_parts(board.netlist)
    parts, _, _ = load_board_parts(board.pcb)
    pins: dict[str, set[str]] = {}
    for p in load_pcb(board.pcb)[0]:
        pins.setdefault(p.ref, set()).add(p.pin)
    fitted = {r for r, s in sch.items() if s.in_bom and not s.dnp}
    sample = lambda pool: rng.sample(pool, min(samples, len(pool)))  # noqa: E731
    if board.cpl:
        text, name = _read(board.cpl), ASM + board.cpl.name
        rows = csv_rows(text)
        if not rows or rows[0][1] != KICAD_POS_HEADER:
            raise ValueError(f"{board.cpl}: not a KiCad position CSV ({', '.join(KICAD_POS_HEADER)})")
        n = Counter(c[0] for _, c in rows[1:])
        at = {c[0]: (i, c) for i, c in rows[1:] if n[c[0]] == 1}
        pool = sorted((r for r in at if r in fitted and r in parts), key=natural_key)
        for r in sample(pool):
            add("CPL row missing", r, [(name, put_row(text, at[r][0], None, False))])
        for s in SHIFTS_MM:
            for r in sample(pool):
                i, c = at[r]
                add(f"CPL part moved {s} mm", r,
                    [(name, put_row(text, i, c[:3] + [f"{float(c[3]) + s:.6f}"] + c[4:], False))])
        for deg, npins in ROTATIONS:
            for r in sample([r for r in pool if len(pins.get(r, ())) >= npins]):
                i, c = at[r]
                add(f"CPL part rotated {deg} degrees", r,
                    [(name, put_row(text, i, c[:5] + [f"{float(c[5]) + deg:.6f}"] + c[6:], False))])
        for r in sample(pool):
            i, c = at[r]
            add("CPL part on the other side", r,
                [(name, put_row(text, i, c[:6] + ["bottom" if c[6] == "top" else "top"], False))])
        if pool:
            add("CPL written in inches (no unit stated)", board.cpl.name, [(name, pos_in_inches(text))])
    if board.bom:
        text, name = _read(board.bom), ASM + board.bom.name
        rows = csv_rows(text)
        head = rows[0][1] if rows else []
        if not {"Refs", "Value", "Footprint", "DNP"} <= set(head):
            raise ValueError(f"{board.bom}: not a KiCad BOM CSV with Refs, Value, Footprint and DNP")
        ir, iv, ifp, idnp = (head.index(k) for k in ("Refs", "Value", "Footprint", "DNP"))
        one = {c[ir]: (i, c) for i, c in rows[1:] if re.fullmatch(r"[^,;\s-]+", c[ir])}
        pool = sorted((r for r in one if r in fitted), key=natural_key)
        for r in sample(pool):
            add("BOM row missing", r, [(name, put_row(text, one[r][0], None, True))])
        for r in sample(pool):
            i, c = one[r]
            add("BOM fitted part marked DNP", r, [(name, put_row(text, i, c[:idnp] + ["DNP"] + c[idnp + 1:], True))])
        dnp = sorted((r for r in one if r in sch and sch[r].dnp and one[r][1][idnp]), key=natural_key)
        for r in sample(dnp):
            i, c = one[r]
            add("BOM DNP part fitted", r, [(name, put_row(text, i, c[:idnp] + [""] + c[idnp + 1:], True))])
        for r in sample(pool):
            i, c = one[r]
            others = [x for x in pool if one[x][1][iv].strip().lower() != c[iv].strip().lower()]
            if others:
                x = rng.choice(others)
                j, d = one[x]
                new = put_row(text, i, c[:iv] + [d[iv]] + c[iv + 1:], True)
                add("BOM values swapped", f"{r} ({c[iv]}) <-> {x} ({d[iv]})",
                    [(name, put_row(new, j, d[:iv] + [c[iv]] + d[iv + 1:], True))])
        fps = sorted({c[ifp] for _, c in rows[1:] if ":" in c[ifp]})
        for r in sample(pool):
            i, c = one[r]
            others = [f for f in fps if f.split(":", 1)[1] != c[ifp].split(":", 1)[-1]]
            if others:
                f = rng.choice(others)
                add("BOM footprint changed", f"{r}: {c[ifp]} -> {f}",
                    [(name, put_row(text, i, c[:ifp] + [f] + c[ifp + 1:], True))])
    return out


def _tech_mutants(board: Board, files, samples: int, rng: random.Random) -> list[Mutant]:
    """Faults in the solder mask and paste files. Drawn after every other class (same seed, same earlier mutants).
    Every mutant must change what is built: a file that draws nothing is not shifted, deleted or swapped, two files
    with the same image are not swapped, and paste is not added to a pad whose footprint draws paste itself."""
    out: list[Mutant] = []
    add = lambda fault, detail, edits: out.append(Mutant(board.id, fault, detail, edits))  # noqa: E731
    tech = {layer: (ps[0], _read(ps[0])) for layer, ps in sorted(files.tech.items()) if len(ps) == 1}
    drawn = {layer: v for layer, v in tech.items() if has_image(v[1])}
    for kind in ("Mask", "Paste"):
        word = kind.lower()
        for layer in (f"F.{kind}", f"B.{kind}"):
            if layer not in drawn:
                continue
            path, text = drawn[layer]
            add(f"{word} file missing", layer, [(path.name, None)])
            for s in SHIFTS_MM:
                add(f"{word} layer shifted {s} mm", layer, [(path.name, shift_gerber(text, s, 0.0))])
        both = [tech[f"{s}.{kind}"] for s in "FB" if f"{s}.{kind}" in tech]
        if len(both) == 2 and any(has_image(x[1]) for x in both):
            add(f"{word} files missing (both sides)", ", ".join(x[0].name for x in both), [(x[0].name, None) for x in both])
        if f"F.{kind}" in drawn and f"B.{kind}" in drawn and not same_image(drawn[f"F.{kind}"][1], drawn[f"B.{kind}"][1]):
            (pf, tf), (pb, tb) = drawn[f"F.{kind}"], drawn[f"B.{kind}"]
            add(f"{word} top and bottom swapped", f"{pf.name} <-> {pb.name}",
                [(pf.name, other_side(tb)), (pb.name, other_side(tf))])
    design = load_tech(board.pcb).pads
    for kind, fault in (("Mask", "mask opening missing"), ("Paste", "paste aperture missing")):
        pool = [(p, f"{s}.{kind}") for p in design for s in "FB" if p.on(f"{s}.{kind}") and f"{s}.{kind}" in drawn]
        rng.shuffle(pool)
        made = 0
        for p, layer in pool:
            if made >= samples:
                break
            path, text = drawn[layer]
            new = drop_flash_at(text, p.xy_gerber)
            if new is not None:
                add(fault, f"{p.what} on {layer}", [(path.name, new)])
                made += 1
    pool = [(p, s) for p in design for s in "FB" if p.on(f"{s}.Cu") and not p.on(f"{s}.Paste")
            and f"{s}.Paste" not in p.fp_paste and f"{s}.Paste" in tech and p.size and min(p.size) > 0]
    for p, s in rng.sample(pool, min(samples, len(pool))):
        path, text = tech[f"{s}.Paste"]
        add("paste on a pad without paste", f"{p.what} on {s}.Paste",
            [(path.name, add_flash(text, p.xy_gerber, PASTE_DOT * min(p.size)))])
    for s in "FB":
        if f"{s}.Mask" in drawn and f"{s}.Paste" in tech and not same_image(drawn[f"{s}.Mask"][1], tech[f"{s}.Paste"][1]):
            path, text = tech[f"{s}.Paste"]
            add("mask file used as paste", f"{drawn[f'{s}.Mask'][0].name} as {path.name}",
                [(path.name, mask_as_paste(drawn[f"{s}.Mask"][1]))])
    return out


def _extra_holes(drills, samples: int, rng: random.Random, add) -> None:
    """Holes the board does not have: a hit of an existing tool at a random point inside the area of the holes, at
    least EXTRA_HOLE_CLEAR_MM from every hole."""
    for p, text in drills:
        tools = drill_tools(text)
        if not tools:
            continue
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / p.name
            f.write_text(text, encoding="utf-8")
            pts = [h.xy for h in parse_drill(f)]
        x0, x1 = min(x for x, _ in pts), max(x for x, _ in pts)
        y0, y1 = min(y for _, y in pts), max(y for _, y in pts)
        made, tries = 0, 0
        while made < samples and tries < 1000:
            tries += 1
            xy = (rng.uniform(x0, x1), rng.uniform(y0, y1))
            if all((xy[0] - a) ** 2 + (xy[1] - b) ** 2 >= EXTRA_HOLE_CLEAR_MM ** 2 for a, b in pts):
                t_ = rng.choice(sorted(tools))
                add("extra hole", f"{p.name} T{t_} ({tools[t_]['d_mm']:.3f} mm) at ({xy[0]:.2f}, {xy[1]:.2f})",
                    [(p.name, add_hit(text, t_, (xy[0], xy[1])))])
                made += 1


def _pad_mutants(board: Board, files, samples: int, rng: random.Random) -> list[Mutant]:
    pads, _vias = load_pcb(board.pcb)
    net = load_netlist(board.netlist).pins
    n = len(files.copper)
    outer = {copper_name(num, n): path for num, _s, path in files.copper if num in (1, n)}
    tied = {ref for ref, _ in load_net_ties(board.pcb)}
    out = []
    smd = [p for p in pads if p.kind == "smd" and (p.ref, p.pin) in net and p.layers and p.layers[0] in outer]
    texts = {layer: _read(path) for layer, path in outer.items()}
    rng.shuffle(smd)
    found = 0
    for p in smd:
        if found >= samples:
            break
        new = drop_flash_at(texts[p.layers[0]], p.xy)
        if new is not None:
            out.append(Mutant(board.id, "pad flash missing", f"{p.name} on {p.layers[0]}", [(outer[p.layers[0]].name, new)]))
            found += 1
    for layer, path in outer.items():
        on = [p for p in pads if (p.kind == "thru_hole" or (p.layers and p.layers[0] == layer))
              and (p.ref, p.pin) in net and p.ref not in tied]
        pairs = []
        for i, a in enumerate(on):
            for b in on[i + 1:]:
                if net[(a.ref, a.pin)] != net[(b.ref, b.pin)]:
                    d = (a.xy[0] - b.xy[0]) ** 2 + (a.xy[1] - b.xy[1]) ** 2
                    pairs.append((d, a, b))
        pairs.sort(key=lambda t: t[0])
        cand = pairs[:SHORT_CANDIDATES]
        for d, a, b in rng.sample(cand, min(samples, len(cand))):
            out.append(Mutant(board.id, "short between neighbouring pads",
                              f"{a.name} - {b.name} on {layer} ({d ** 0.5:.2f} mm)",
                              [(path.name, add_stroke(texts[layer], a.xy, b.xy, SHORT_WIDTH_MM))]))
    return out


# ----------------------------------------------------------------------------- running the checks
def _cli(args: list[str]) -> tuple[int, dict | None]:
    with tempfile.TemporaryDirectory() as t:
        js = Path(t) / "r.json"
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = cli_main([*args, "--json", str(js)])
        return code, (json.loads(js.read_text(encoding="utf-8")) if js.exists() else None)


PROBLEM_KEYS = ("opens", "shorts", "no_copper", "pad_partial", "breakouts", "vias_without_hole", "drill_mismatch",
                "tiny_holes", "mask", "paste", "shifts")


def check(board: Board, fab: Path, asm: Path | None = None) -> dict:
    """The checks on a fab folder, and on the position file and BOM (in ``asm``, else where the board has them)."""
    res = {}
    if board.netlist and board.pcb:
        code, r = _cli(["netcheck", str(fab), "--netlist", str(board.netlist), "--pcb", str(board.pcb)])
        res["netcheck"] = {"exit": code, "found": [k for k in PROBLEM_KEYS if r and r.get(k)]}
    if board.netlist and board.pcb and (board.cpl or board.bom):
        args = ["assembly", "--netlist", str(board.netlist), "--pcb", str(board.pcb)]
        for flag, f in (("--cpl", board.cpl), ("--bom", board.bom)):
            if f:
                args += [flag, str(asm / f.name if asm else f)]
        code, r = _cli(args)
        res["assembly"] = {"exit": code, "found": sorted({x["problem"] for x in (r or {}).get("problems", [])})}
    if board.plane_min:
        args = ["fill", str(fab)] + [x for k, v in board.plane_min.items() for x in ("--min", f"{k}={v}")]
        code, r = _cli(args)
        res["fill"] = {"exit": code, "found": [f["layer"] for f in (r or {}).get("failures", [])]}
    return res


def verdict(res: dict) -> str:
    codes = [c["exit"] for c in res.values()]
    return "FAIL" if 1 in codes else "NOT CHECKED" if 2 in codes else "MISSED"


def plane_minimums(fab: Path) -> dict[str, float]:
    layers = run_fill(discover(fab))["layers"]
    return {k: round(v["coverage"] * PLANE_MIN_FRACTION, 3) for k, v in layers.items() if v["coverage"] >= PLANE_MIN_COVERAGE}


def run_mutant(board: Board, m: Mutant) -> dict:
    with tempfile.TemporaryDirectory() as t:
        fab, asm = Path(t) / "fab", Path(t) / "asm"
        shutil.copytree(board.fab, fab)
        asm.mkdir()
        for f in (board.cpl, board.bom):
            if f:
                shutil.copy(f, asm / f.name)
        for name, text in m.edits:
            f = asm / name[len(ASM):] if name.startswith(ASM) else fab / name
            if text is None:
                f.unlink()
            else:
                f.write_text(text, encoding="utf-8")
        res = check(board, fab, asm)
    return {"board": m.board, "fault": m.fault, "detail": m.detail, "verdict": verdict(res), "checks": res}


def run_board(board: Board, samples: int, seed: int, workers: int = 1) -> dict:
    try:
        board.plane_min = plane_minimums(board.fab)
    except Exception as e:   # no outline, unreadable files: the clean board cannot be checked
        return {"board": board.id, "skipped": f"fill on the clean board: {e}", "mutants": []}
    base = check(board, board.fab)
    if any(c["exit"] != 0 for c in base.values()):
        return {"board": board.id, "skipped": f"the clean board does not pass: {base}", "mutants": []}
    ms = mutants(board, samples, random.Random(f"{seed}:{board.id}"))
    if workers > 1:
        with ProcessPoolExecutor(workers) as ex:
            rows = list(ex.map(run_mutant, [board] * len(ms), ms))
    else:
        rows = [run_mutant(board, m) for m in ms]
    return {"board": board.id, "plane_min": board.plane_min, "baseline": base, "mutants": rows}


def summary(results: list[dict]) -> list[dict]:
    by: dict[str, dict] = {}
    for b in results:
        for r in b["mutants"]:
            s = by.setdefault(r["fault"], {"fault": r["fault"], "mutants": 0, "FAIL": 0, "NOT CHECKED": 0, "MISSED": 0})
            s["mutants"] += 1
            s[r["verdict"]] += 1
    return list(by.values())


def markdown(results: list[dict]) -> str:
    rows = ["| Fault | Mutants | FAIL | NOT CHECKED | MISSED |", "|---|---|---|---|---|"]
    for s in summary(results):
        rows.append(f"| {s['fault']} | {s['mutants']} | {s['FAIL']} | {s['NOT CHECKED']} | {s['MISSED']} |")
    return "\n".join(rows) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--boards", required=True, help="JSON list of {id, fab, netlist, pcb, cpl, bom}")
    ap.add_argument("--out", required=True)
    ap.add_argument("--samples", type=int, default=5, help="random holes, pads and shorts per class and board")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--workers", type=int, default=1)
    a = ap.parse_args(argv)
    specs = json.loads(Path(a.boards).read_text(encoding="utf-8"))
    results = []
    for s in specs:
        opt = lambda k: Path(s[k]) if s.get(k) else None  # noqa: E731
        board = Board(s["id"], Path(s["fab"]), opt("netlist"), opt("pcb"), opt("cpl"), opt("bom"))
        r = run_board(board, a.samples, a.seed, a.workers)
        results.append(r)
        status = r.get("skipped") or f"{len(r['mutants'])} mutants"
        print(f"{board.id}: {status}", file=sys.stderr, flush=True)
    Path(a.out).write_text(json.dumps({"samples": a.samples, "seed": a.seed, "boards": results}, indent=1), encoding="utf-8")
    print(markdown(results), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
