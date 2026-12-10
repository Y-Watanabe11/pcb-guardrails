"""Findings of every check in one form, for CI and for agents.

A finding is one problem (error), warning or note: the rule that found it, a one-line message and the file it is
about. Findings are written

 - as GitHub annotations and a job summary (``--format github``),
 - as SARIF 2.1.0 for GitHub code scanning (``--sarif FILE``): errors and warnings as results, notes as tool
   notifications (a note such as "the paste files were not compared" is not a defect to dismiss),
 - as the PROBLEMS and WARNINGS of the agent report of every command except netcheck, which has its own.

Names in messages come from the design files, so they are fenced as the agent report fences them (``«...»``, one
line): a net named "GND\\n::error::..." cannot pose as a workflow command or as part of a report.

Sources (read 2026-12-10):
 - docs.github.com, "SARIF support for code scanning": version 2.1.0, ``$schema``
   https://json.schemastore.org/sarif-2.1.0.json; each rule needs non-empty shortDescription, fullDescription and
   help texts; "At least one location is required for code scanning to display a result"; region.startLine is
   required (the page's table also marks endLine, so both are written); relative paths are read from the root of
   the repository. One upload per tool and category: a second one in the same workflow run fails.
 - docs.github.com, "Workflow commands for GitHub Actions": ``::error file={name},line={line},title={title}::{message}``
   (also ``::warning``, ``::notice``). The page states no limit on the number of annotations and no escaping; the
   escaping is that of actions/toolkit (packages/core/src/command.ts): % CR LF in the message, and : , as well in
   property values.
"""
from __future__ import annotations

import functools
import html
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from .agent_report import name, names

LEVELS = ("error", "warning", "note")
MAX_ANNOTATIONS = 50    # per run of a command; the log, --json and --sarif have every finding
MAX_SUMMARY_ROWS = 100
SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
HOME = "https://github.com/Y-Watanabe11/pcb-guardrails"


@dataclass(frozen=True)
class Rule:
    level: str                  # default level of its findings
    text: str                   # what the rule reports, one sentence
    causes: tuple[str, ...] = ()
    next: str = "ask the human before changing any file"


_REEXPORT = "re-export from the same board as the other files; do not edit the fab files; ask the human"

RULES: dict[str, Rule] = {
    # netcheck
    "OPEN": Rule("error", "A net of the schematic is split into separate pieces of copper in the fab files.",
                 ("a trace or via missing from the export", "a copper pour not filled before plotting",
                  "a copper layer file missing from the folder", "the schematic and the board out of step"),
                 "check the net on the board for unrouted connections and unfilled zones; if the board is complete, "
                 "the files are stale: ask the human before re-exporting"),
    "SHORT": Rule("error", "Two or more nets share one piece of copper in the fab files.",
                  ("extra copper joining the nets", "a track end on a neighbouring pad of another net "
                   "(pcb-guardrails wrongnet finds it in the .kicad_pcb)",
                   "footprint copper joining two pads (a solder jumper) not declared as a net tie"),
                  "find where the copper of these nets meets, starting from the pads listed; ask the human"),
    "NO-COPPER": Rule("error", "A pad has no copper under it in the fab files.",
                      ("its copper layer file is missing", "the layer was plotted with another origin",
                       "the pad is missing from the export"), _REEXPORT),
    "PAD-PARTIAL": Rule("error", "An SMD pad is only partly covered by copper in the fab files.",
                        ("the pad's flash is missing and only a track end remains", "the layer is shifted"),
                        _REEXPORT),
    "BREAKOUT": Rule("error", "A plated hole is only partly covered by copper on a layer.",
                     ("the layer is shifted against the drill file", "a pad smaller than its hole"), _REEXPORT),
    "VIA-NO-HOLE": Rule("error", "A via of the board has no plated hole in the drill files.",
                        ("the drill file is older than the board",
                         "a drill file (blind or buried vias) is missing from the folder"), _REEXPORT),
    "TINY-HOLES": Rule("error", "Plated holes smaller than 0.01 mm in the drill files will not be drilled.",
                       ("vias with a near-zero drill size in the board",),
                       "ask the human what drill size these vias should have"),
    "DRILL": Rule("error", "The drill files and the board disagree on a hole: missing, extra, size or plating.",
                  ("the drill file is older than the board, or from another board", "the drill file was edited"),
                  _REEXPORT),
    "MASK": Rule("error", "A pad the board gives a solder mask opening is covered in the mask file, or a mask file "
                          "is missing.",
                 ("the mask file is older than the board", "the mask layer was plotted with another origin",
                  "the top and bottom files are swapped", "the layer was not plotted"), _REEXPORT),
    "PASTE": Rule("error", "The paste files differ from the board's pads: paste missing, partial or extra, or a "
                           "paste file missing.",
                  ("the paste file is older than the board", "paste and mask files mixed up",
                   "the layer was not plotted"), _REEXPORT),
    "SHIFT": Rule("error", "A whole copper, mask or paste layer is moved against the board's pads.",
                  ("the file was moved after plotting (edited, merged, panelised)",
                   "the layer was plotted with another origin than the others"),
                  "re-plot the layer with the same origin as the others; do not move the file yourself; ask the human"),
    "PAD-NO-PIN": Rule("warning", "A pad with no pin in its symbol shares copper with a net (normal for a thermal or "
                                  "drain tab)."),
    "NOT-IN-SCHEMATIC": Rule("warning", "Pads of parts that are not in the schematic were not checked."),
    "NET-TIE": Rule("note", "Nets joined on purpose by a net tie."),
    "IPC-SAME-PAD": Rule("warning", "Pads of one repeated pad number carry different nets in the IPC-D-356 but share "
                                    "copper."),
    "IPC-UNLISTED": Rule("warning", "The IPC-D-356 does not list every pad and via of the fab files: faults at the pads "
                                    "it leaves out are not seen. Export the netlist with every pad and via."),
    # dfm and fill
    "EDGE": Rule("error", "Copper lies outside the board outline or crosses its edge.",
                 ("copper placed outside the outline", "the outline file is from another board or version"),
                 "show the location to the human; do not edit the files"),
    "DFM-RULE": Rule("error", "A measurement is below the minimum in the fab rules file.",
                     ("the design uses a smaller feature than the fab allows",
                      "the rules file is for another layer count or service"),
                     "show the measurement and the rule to the human; the design or the fab service has to change"),
    "NOT-JUDGED": Rule("error", "A rule in the rules file could not be judged with the inputs given (exit 2).",
                       ("a file the rule needs is not in the folder", "the rule needs --pcb", "an unknown rule name"),
                       "give the missing input or remove the rule from the file, then run again"),
    "CASTELLATED": Rule("note", "Plated holes are cut by the board edge (castellated): castellation is a separate "
                                "fab option."),
    "FILL": Rule("error", "A copper layer covers less of the board than the --min asked for.",
                 ("copper pours not filled before plotting", "a pour removed or its net changed"),
                 "fill the zones in KiCad and re-export the files; ask the human"),
    "MEASURED-ONLY": Rule("note", "Measured only, not judged: no fab rules (dfm --rules) or minimums (fill --min) "
                                  "were given."),
    # wrongnet
    "WRONG-NET": Rule("error", "A track or via touches a pad of another net in the .kicad_pcb.",
                      ("a track end placed on the neighbouring pad", "a footprint mirrored or rotated after routing"),
                      "show the track and pad to the human; do not move copper without their approval"),
    # libcheck and dnp
    "LIBCHECK": Rule("error", "A symbol or footprint is missing from the libraries, its pin and pad numbers "
                              "disagree, or the parts list and the schematic disagree.",
                     ("a library not in the project's tables", "a name typed from memory",
                      "the parts list and the schematic out of step"),
                     "read the library files and the datasheet; ask the human before choosing another part"),
    "LIBCHECK-WARN": Rule("warning", "A library item is usable but needs a look (pads with no pin, units with "
                                     "different symbols)."),
    "DNP": Rule("error", "DNP differs between the parts list, the schematic and the board, or parts that must not be "
                         "fitted together are.",
                ("DNP changed in one place only", "the board not updated from the schematic"),
                "decide with the human which source is right, change it there and regenerate"),
    "DNP-WARN": Rule("warning", "A DNP finding that needs a look."),
    # assembly (codes from assembly.py)
    "CPL-UNITS": Rule("error", "A position CSV, which states no unit, is written in inches."),
    "CPL-OFFSET": Rule("error", "Every part in the position file is moved by one offset: an origin KiCad does not "
                                "write."),
    "CPL-MISSING": Rule("error", "A fitted part with a footprint on the board is not in the position file."),
    "CPL-EXTRA": Rule("error", "A row of the position file names no footprint of the board."),
    "CPL-DUP": Rule("error", "A part is in two rows of the position file."),
    "CPL-SIDE": Rule("error", "A part is on the other side than its footprint."),
    "CPL-POS": Rule("error", "A part is placed away from its footprint."),
    "CPL-ROT": Rule("error", "A part's angle differs from its footprint's (plus its rotation offset)."),
    "CPL-DNP": Rule("warning", "A DNP part is in the position file."),
    "BOM-MISSING": Rule("error", "A fitted part is not in the BOM, or is in a row marked DNP."),
    "BOM-DNP": Rule("error", "A DNP part is in a BOM row not marked DNP."),
    "BOM-EXTRA": Rule("error", "A BOM reference is not in the schematic, or the schematic keeps it out of the BOM."),
    "BOM-DUP": Rule("error", "A reference is listed twice in the BOM."),
    "BOM-QTY": Rule("error", "A BOM row's quantity differs from its number of references."),
    "BOM-VALUE": Rule("error", "A BOM value differs from the schematic's."),
    "BOM-FOOTPRINT": Rule("error", "A BOM footprint differs from the board's."),
    "NO-FOOTPRINT": Rule("warning", "A fitted BOM part has no footprint on the board."),
    # freeze
    "FREEZE-CHANGED": Rule("error", "A frozen file changed.",
                           ("a tool rewrote it", "it was edited after the freeze"),
                           "restore it from the backup, or ask the human to accept the change"),
    "FREEZE-EQUIVALENT": Rule("error", "A frozen file was rewritten without a real change (new UUIDs, dates or "
                                       "order).", ("a tool saved the file",),
                              "restore it from the backup, or ask the human to accept the rewrite "
                              "(--allow-equivalent)"),
    "FREEZE-MISSING": Rule("error", "A frozen file is missing."),
    "FREEZE-NEW": Rule("error", "A file not in the freeze record appeared in a recorded folder."),
    # every command
    "NOTE": Rule("note", "Something the command did not compare, or how it read the input."),
    "NOT-CHECKED": Rule("error", "The input could not be checked (exit 2). This is not a pass.",
                        ("a file missing or unreadable", "an unsupported file feature", "bad arguments"),
                        "report the reason to the human word for word; do not convert or edit files to get a result"),
}

COMMAND_RULES = {
    "layers": (),
    "netcheck": ("OPEN", "SHORT", "NO-COPPER", "PAD-PARTIAL", "BREAKOUT", "VIA-NO-HOLE", "TINY-HOLES", "DRILL", "MASK",
                 "PASTE", "SHIFT", "PAD-NO-PIN", "NOT-IN-SCHEMATIC", "IPC-SAME-PAD", "IPC-UNLISTED"),
    "dfm": ("EDGE", "DFM-RULE", "NOT-JUDGED"),
    "fill": ("FILL",),
    "wrongnet": ("WRONG-NET",),
    "libcheck": ("LIBCHECK", "LIBCHECK-WARN"),
    "dnp": ("DNP", "DNP-WARN"),
    "assembly": ("CPL-UNITS", "CPL-OFFSET", "CPL-MISSING", "CPL-EXTRA", "CPL-DUP", "CPL-SIDE", "CPL-POS", "CPL-ROT",
                 "CPL-DNP", "BOM-MISSING", "BOM-DNP", "BOM-EXTRA", "BOM-DUP", "BOM-QTY", "BOM-VALUE", "BOM-FOOTPRINT",
                 "NO-FOOTPRINT"),
    "freeze check": ("FREEZE-CHANGED", "FREEZE-EQUIVALENT", "FREEZE-MISSING", "FREEZE-NEW"),
}


def rule(rule_id: str) -> Rule:
    return RULES.get(rule_id) or Rule("error", f"{rule_id} (see the pcb-guardrails documentation).")


@dataclass
class Finding:
    rule: str
    level: str          # error | warning | note
    message: str        # one line; names from the design files fenced
    file: str | None = None
    line: int | None = None
    ref: str | None = None   # a part of the .kicad_pcb in ``file``: the location is its footprint's line


def _f(rule_id: str, message: str, file=None, line=None, ref=None, level=None) -> Finding:
    return Finding(rule_id, level or rule(rule_id).level, message, None if file is None else str(file), line, ref)


def _xy(p) -> str:
    return f"({p[0]:.3f}, {p[1]:.3f}) mm" if p else "(position unknown)"


def _plain(s) -> str:
    """A line written by the tool that may quote input (a warning, a reason): one line, no control characters."""
    return re.sub(r"[\x00-\x1f\x7f  ]+", " ", str(s)).strip()


def _ref(pad) -> str:
    return str(pad).rpartition(".")[0] or str(pad)


# ----------------------------------------------------------------------------- where in the files
_FOOTPRINT = re.compile(r"^\s*\((?:footprint|module)[\s)]")
_REFERENCE = re.compile(r'\((?:property\s+"Reference"|fp_text\s+reference)\s+(?:"((?:[^"\\]|\\.)*)"|([^\s()"]+))')


@functools.lru_cache(maxsize=8)
def footprint_lines(pcb: str) -> dict[str, int]:
    """Reference -> line (1-based) where its footprint starts in a .kicad_pcb (KiCad writes one item per line)."""
    out: dict[str, int] = {}
    start = None
    try:
        with open(pcb, encoding="utf-8", errors="replace") as fh:
            for i, text in enumerate(fh, 1):
                if _FOOTPRINT.match(text):
                    start = i
                m = _REFERENCE.search(text)
                if m and start is not None:
                    ref = (m.group(1) if m.group(1) is not None else m.group(2)).replace('\\"', '"')
                    out.setdefault(ref, start)
                    start = None
    except OSError:
        pass
    return out


def text_line(path, needle: str) -> int | None:
    """First line of a text file containing ``needle``."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for i, text in enumerate(fh, 1):
                if needle in text:
                    return i
    except OSError:
        pass
    return None


def locate(f: Finding) -> tuple[str | None, int]:
    if f.file is None:
        return None, 1
    line = f.line
    if line is None and f.ref and f.file.endswith(".kicad_pcb"):
        line = footprint_lines(f.file).get(f.ref)
    return f.file, line or 1


def rel_path(path: str) -> str:
    """The path relative to the working directory (the repository root in CI), with / separators; absolute when it
    lies outside."""
    p = Path(path)
    try:
        return p.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except (ValueError, OSError):
        return p.resolve().as_posix()


def _uri(path: str) -> str:
    rel = rel_path(path)
    return Path(rel).as_uri() if Path(rel).is_absolute() else quote(rel, safe="/")


# ----------------------------------------------------------------------------- findings of each command
def _layer_files(files) -> dict[str, str]:
    from .kicad import copper_name
    out = {copper_name(num, len(files.copper)): str(p) for num, _side, p in files.copper}
    for layer, paths in (getattr(files, "tech", None) or {}).items():
        if paths:
            out[layer] = str(paths[0])
    return out


def netcheck(r, files, a, source: list[str]) -> list[Finding]:
    from .ipc356 import UNLISTED_ADVICE
    ipc = bool(a.ipc356)
    board = a.ipc356 if ipc else a.pcb          # where the parts are
    at = (lambda pad: None) if ipc else _ref    # IPC-D-356 references are cut to 6 characters: no footprint line
    lf = _layer_files(files)
    drill = str(files.drills[0]) if files.drills else board
    out = []
    if r.tiny_holes:
        out.append(_f("TINY-HOLES", f"{len(r.tiny_holes)} plated holes are smaller than 0.01 mm and will not be "
                                    f"drilled (first at {_xy(r.tiny_holes[0]['xy_kicad'])})", drill))
    for v in r.vias_without_hole:
        size = "" if v["drill_mm"] is None else f" ({v['drill_mm']} mm drill)"
        out.append(_f("VIA-NO-HOLE", f"a via of the board{size} at {_xy(v['xy_kicad'])} has no plated hole in the drill "
                                     "files", drill))
    for s in r.shifts:
        dx, dy = s["offset_kicad"]
        out.append(_f("SHIFT", f"the {name(s['layer'])} layer is moved {s['mm']:.3f} mm off the board's pads (X "
                               f"{dx:+.3f} mm, Y {dy:+.3f} mm in KiCad's axes): {s['agree']} of its {s['flashes']} pad "
                               "and via flashes share this offset", lf.get(s["layer"], board)))
    words = {"missing": "has no hole in the drill files", "plating": "has a hole of the other plating",
             "size": "has a hole of another size", "extra": "is not a hole of the board"}
    for d in r.drill_mismatch:
        out.append(_f("DRILL", f"{name(d['what'])} at {_xy(d['xy_kicad'])} {words[d['problem']]}: board "
                               f"{name(d['design'])}, drill files {name(d['file'])}", drill))
    for kind, items in (("MASK", r.mask), ("PASTE", r.paste)):
        for e in items:
            if e["problem"] == "no file":
                out.append(_f(kind, f"no {name(e['layer'])} file: {e['pads']} pads of the board need it "
                                    f"({name(e['other'])} is in the folder)", board))
                continue
            what = {"covered": f"covered by solder mask in the file ({e.get('open', 0):.0%} open); the board gives "
                               "it an opening",
                    "missing": "no paste in the file; the board gives it paste",
                    "partial": f"paste on only {e.get('covered', 0):.0%} of its aperture",
                    "extra": f"paste on {e.get('covered', 0):.0%} of the pad; the board gives it none"}[e["problem"]]
            out.append(_f(kind, f"pad {name(e['pad'])} at {_xy(e['xy_kicad'])} on {name(e['layer'])}: {what}", board,
                          ref=at(e["pad"])))
    for b in r.breakouts:
        out.append(_f("BREAKOUT", f"plated hole {b['d_mm']} mm at {_xy(b['xy_kicad'])} only {b['covered']:.0%} "
                                  f"covered by copper on {name(b['layer'])}", lf.get(b["layer"], board)))
    for p in r.no_copper:
        out.append(_f("NO-COPPER", f"pad {name(p['pad'])} (net {name(p['net'])}) at {_xy(p.get('xy_kicad'))} has no "
                                   f"copper under it on {names(p.get('layers', []))}", board, ref=at(p["pad"])))
    for p in r.pad_partial:
        out.append(_f("PAD-PARTIAL", f"pad {name(p['pad'])} (net {name(p['net'])}) at {_xy(p.get('xy_kicad'))}: only "
                                     f"{p['covered']:.0%} covered by copper on {name(p['layer'])}", board,
                      ref=at(p["pad"])))
    for o in r.opens:
        cut = min(o["groups"], key=lambda g: len(set(g)))   # the piece cut off (fewest pads): where to look
        out.append(_f("OPEN", f"net {name(o['net'])} is split into {len(o['groups'])} pieces of copper: "
                              + " | ".join(names(g, 4) for g in o["groups"][:4]), board, ref=at(cut[0])))
    for s in r.shorts:
        out.append(_f("SHORT", f"nets {names(s['nets'], 6)} share one piece of copper; pads on it: {names(s['pads'])}",
                      board, ref=at(s["pads"][0]) if s["pads"] else None))
    for w in r.pads_without_pin:
        out.append(_f("PAD-NO-PIN", f"pad {name(w['pad'])} has no pin in its symbol but its copper joins "
                                    f"{names(w['joins'], 4)}", board, ref=at(w["pad"])))
    if r.not_in_netlist:
        out.append(_f("NOT-IN-SCHEMATIC", f"{len(r.not_in_netlist)} pads of parts not in the schematic were not "
                                          f"checked: {names(r.not_in_netlist)}", board, ref=at(r.not_in_netlist[0])))
    for t in r.ties:
        out.append(_f("NET-TIE", f"nets {names(t['nets'], 4)} are joined on purpose by the net tie "
                                 f"{names(t['net_ties'], 4)}", board, ref=None if ipc else str(t["net_ties"][0])))
    for line in source:
        if line.startswith("WARN "):
            out.append(_f("IPC-UNLISTED" if line.endswith(UNLISTED_ADVICE) else "IPC-SAME-PAD", _plain(line[5:]), board))
        else:
            out.append(_f("NOTE", _plain(line), board))
    out += [_f("NOTE", _plain(n), board) for n in r.tech_notes + r.shift_notes]
    return out


def dfm(m: dict, files, a, rules_given: bool) -> list[Finding]:
    lf = _layer_files(files)
    first = str(files.copper[0][2]) if files.copper else a.gerbers
    outline = str(files.profile) if files.profile else first
    design = a.pcb or first
    out = []
    for e in m.get("edge_problems", []):
        what = {"off-board": "copper entirely outside the board", "over-edge": "copper crosses the board edge"}[e["kind"]]
        out.append(_f("EDGE", f"{name(e['layer'])}: {what}, {e['area_mm2']} mm2 reaching {e['beyond_edge_mm']} mm "
                              f"past the edge at {_xy(e['at_kicad'])}", lf.get(e["layer"], outline)))
    for v in m.get("violations", []):
        out.append(_f("DFM-RULE", f"{name(v['check'])} {v['value_mm']} mm is below {name(v['rule'])} "
                                  f"{v['min_mm']} mm", design))
    for nj in m.get("not_judged", []):
        line = text_line(a.rules, f'"{nj["rule"]}"') if a.rules and nj["rule"] != "(all)" else None
        out.append(_f("NOT-JUDGED", f"rule {name(nj['rule'])} not judged: {_plain(nj['reason'])}", a.rules or design,
                      line=line))
    ncast = m.get("edge", {}).get("castellated_holes", 0)
    if ncast:
        out.append(_f("CASTELLATED", f"{ncast} plated holes are cut by the board edge (castellated): make sure "
                                     "castellation is ordered", outline))
    if not rules_given:
        out.append(_f("MEASURED-ONLY", "measured only, not judged: pass --rules <your fab's rules.json> to judge",
                      first))
    return out


def fill(r: dict, files, mins: dict) -> list[Finding]:
    lf = _layer_files(files)
    first = str(files.copper[0][2]) if files.copper else None
    out = [_f("FILL", f"{name(x['layer'])} copper covers {x['coverage']:.1%} of the board; --min asks for "
                      f"{x['min']:.0%}", lf.get(x["layer"], first)) for x in r.get("failures", [])]
    if not mins:
        out.append(_f("MEASURED-ONLY", "measured only, not judged: pass --min LAYER=RATIO (e.g. --min In1.Cu=0.8) to "
                                       "judge", first))
    return out


def wrongnet(r, pcb) -> list[Finding]:
    return [_f("WRONG-NET", f"{name(h['item'])} of net {name(h['item_net'])} touches pad {name(h['pad'])} (net "
                            f"{name(h['pad_net'])}) {'at its end' if h['where'] == 'end' else 'along its length'} at "
                            f"{_xy(h['at_kicad'])} on {names(h['layers'])}", pcb, ref=_ref(h["pad"]))
            for h in r.hits]


def _source(source: str, parts: str | None) -> tuple[str | None, int | None]:
    """libcheck's ``source`` of an item: ``parts.csv:12`` (the parts list, by name) or a schematic path."""
    base, _, num = str(source).rpartition(":")
    if parts and num.isdigit() and base == Path(parts).name:
        return parts, int(num)
    return (str(source) if source else None), None


def libcheck(r, a) -> list[Finding]:
    out = []
    for rule_id, items in (("LIBCHECK", r.fails), ("LIBCHECK-WARN", r.warns)):
        for x in items:
            file, line = _source(x.get("source", ""), a.parts)
            out.append(_f(rule_id, f"{name(x['ref'])}: {name(x['problem'])}", file or a.sch or a.parts, line=line))
    return out


def dnp(r, a) -> list[Finding]:
    from .parts import load_parts
    lines = {}
    if a.parts:
        try:
            lines = {p.ref: p.line for p in load_parts(a.parts)}
        except (OSError, ValueError):
            pass
    file = a.parts or a.sch or a.pcb
    out = []
    for rule_id, items in (("DNP", r.fails), ("DNP-WARN", r.warns)):
        for s in items:
            first = re.split(r"[:/ ]", str(s), maxsplit=1)[0]
            out.append(_f(rule_id, name(s), file, line=lines.get(first) if a.parts else None,
                          ref=None if a.parts else first))
    return out


def assembly(r, a) -> list[Finding]:
    out = []
    for level, items in (("error", r.problems), ("warning", r.warnings)):
        for p in items:
            code = p["problem"]
            file = a.cpl if code.startswith("CPL-") and a.cpl else a.bom if code.startswith("BOM-") and a.bom else a.pcb
            out.append(_f(code, (f"{name(p['ref'])}: " if p.get("ref") else "") + name(p["text"]), file,
                          line=p.get("line"), ref=p.get("ref") if file == a.pcb else None, level=level))
    out += [_f("NOTE", _plain(n), a.pcb) for n in r.notes]
    return out


def freeze(r, a) -> list[Finding]:
    base = Path(a.record).parent
    out = []
    for e in r.entries:
        if e["status"] == "SAME":
            continue
        rule_id = f"FREEZE-{e['status']}"
        level = "note" if e["status"] == "EQUIVALENT" and a.allow_equivalent else None
        text = f"{name(e['path'])} {e['status']}" + (f" ({_plain(e['note'])})" if e["note"] else "")
        if e["changes"]:
            text += ": " + "; ".join(_plain(c) for c in e["changes"][:3])
        out.append(_f(rule_id, text, base / e["path"], level=level))
    return out


def cannot(reason: str, file) -> Finding:
    return _f("NOT-CHECKED", f"not checked: {name(reason)}", file)


# ----------------------------------------------------------------------------- output
def verdict(code: int, findings: list[Finding]) -> str:
    if code == 0 and any(f.rule == "MEASURED-ONLY" for f in findings):
        return "MEASURED ONLY, not judged"
    return {0: "PASS", 1: "FAIL", 2: "NOT CHECKED"}[code]


def _counts(findings: list[Finding], level: str) -> str:
    c: dict[str, int] = {}
    for f in findings:
        if f.level == level:
            c[f.rule] = c.get(f.rule, 0) + 1
    return ", ".join(f"{k} {v}" for k, v in c.items())


def _escape_data(s: str) -> str:
    return s.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _escape_property(s: str) -> str:
    return _escape_data(s).replace(":", "%3A").replace(",", "%2C")


def _command(level: str, message: str, title: str, file: str | None = None, line: int | None = None) -> str:
    props = []
    if file:
        props += [f"file={_escape_property(rel_path(file))}", f"line={line or 1}"]
    props.append(f"title={_escape_property(title)}")
    kind = {"error": "error", "warning": "warning", "note": "notice"}[level]
    return f"::{kind} {','.join(props)}::{_escape_data(message)}"


def _ordered(findings: list[Finding]) -> list[Finding]:
    return sorted(findings, key=lambda f: LEVELS.index(f.level))


def github(command: str, code: int, findings: list[Finding]) -> str:
    """Workflow commands: the verdict first (it carries the counts, so it says enough when GitHub shows only some
    annotations), then each finding, errors first."""
    word = verdict(code, findings)
    errors, warnings = _counts(findings, "error"), _counts(findings, "warning")
    summary = "; ".join(x for x in (errors, warnings and f"warnings: {warnings}") if x) or "no problems found"
    lines = [_command("note" if code == 0 else "error", summary, f"pcb-guardrails {command}: {word} (exit {code})")]
    shown = _ordered(findings)
    for f in shown[:MAX_ANNOTATIONS]:
        file, line = locate(f)
        lines.append(_command(f.level, f.message, f"pcb-guardrails {command}: {f.rule}", file, line))
    if len(shown) > MAX_ANNOTATIONS:
        lines.append(_command("warning", f"{len(shown) - MAX_ANNOTATIONS} more findings are not annotated: see the "
                                         "log, --json or --sarif", f"pcb-guardrails {command}"))
    return "\n".join(lines) + "\n"


def _md(s: str) -> str:
    return html.escape(s, quote=False).replace("|", "\\|")


def step_summary(command: str, code: int, findings: list[Finding]) -> str:
    """Markdown for $GITHUB_STEP_SUMMARY."""
    out = [f"### pcb-guardrails {command}: {verdict(code, findings)} (exit {code})", ""]
    if not findings:
        return "\n".join(out + ["No findings.", ""]) + "\n"
    out += ["| Level | Rule | Where | Finding |", "|---|---|---|---|"]
    shown = _ordered(findings)
    for f in shown[:MAX_SUMMARY_ROWS]:
        file, line = locate(f)
        where = f"{rel_path(file)}:{line}" if file else ""
        out.append(f"| {f.level} | {f.rule} | {_md(where)} | {_md(f.message)} |")
    if len(shown) > MAX_SUMMARY_ROWS:
        out += ["", f"{len(shown) - MAX_SUMMARY_ROWS} more findings: see the log, --json or --sarif."]
    return "\n".join(out) + "\n\n"


def _help(r: Rule) -> str:
    text = r.text
    if r.causes:
        text += " Likely causes: " + "; ".join(r.causes) + "."
    return text + f" Next: {r.next}."


def sarif(command: str, code: int, findings: list[Finding], version: str) -> dict:
    """SARIF 2.1.0 for GitHub code scanning: one run, every rule of the command, errors and warnings as results,
    notes as tool notifications. Exit 2 is a NOT-CHECKED error result as well, so it shows as an alert."""
    results = [f for f in _ordered(findings) if f.level != "note"]
    ids = list(dict.fromkeys(list(COMMAND_RULES.get(command, ())) + [f.rule for f in results]))
    rules = [{"id": i, "shortDescription": {"text": rule(i).text}, "fullDescription": {"text": rule(i).text},
              "help": {"text": _help(rule(i))}, "defaultConfiguration": {"level": rule(i).level},
              "properties": {"tags": ["pcb", command.split()[0]]}} for i in ids]
    index = {i: n for n, i in enumerate(ids)}
    out = []
    for f in results:
        file, line = locate(f)
        loc = {"physicalLocation": {"artifactLocation": {"uri": _uri(file or ".")},
                                    "region": {"startLine": line, "endLine": line}}}
        out.append({"ruleId": f.rule, "ruleIndex": index[f.rule], "level": f.level, "message": {"text": f.message},
                    "locations": [loc]})
    notes = [{"level": "note", "message": {"text": f.message}} for f in findings if f.level == "note"]
    run = {"tool": {"driver": {"name": "pcb-guardrails", "version": version, "semanticVersion": version,
                               "informationUri": HOME, "rules": rules}},
           "automationDetails": {"id": f"pcb-guardrails/{command.replace(' ', '-')}/"},
           "invocations": [{"executionSuccessful": code != 2, "exitCode": code,
                            "toolExecutionNotifications": notes}],
           "results": out}
    return {"$schema": SCHEMA, "version": "2.1.0", "runs": [run]}
