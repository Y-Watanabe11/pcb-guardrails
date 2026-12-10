# pcb-guardrails

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.24185580.svg)](https://doi.org/10.5281/zenodo.24185580)

Verification guardrails for AI-assisted PCB design — independent checks of what the fab actually receives
(Gerber + drill vs. schematic netlist), each born from a real failure.

An AI agent (or a tired human) can produce a board whose design database looks perfect while the files sent to
the fab are wrong: a pour that was never filled, a layer that was not exported, a PCB that drifted from the
schematic, a via whose drill went missing. CAD-internal checks (DRC, ERC) look at the database. This tool looks
at **the deliverable**, rebuilds it from scratch, and compares it with the schematic.

A via whose drill went missing from the export. The board file still has the via, so the CAD tool sees the net
as connected:

```
$ pcb-guardrails netcheck demo/novia/gerbers --netlist demo/novia/board.net.xml --pcb demo/novia/board.kicad_pcb
pads 5, schematic nets with pads 2, copper layers 2, drill files 1
OPEN 1 / SHORT 0 / NO-COPPER 0 / PAD-PARTIAL 0 / BREAKOUT 0 / VIA-NO-HOLE 1 / DRILL 0 / MASK 0 / PASTE 0 / SHIFT 0 / pads of parts not in the schematic 0 / copper islands without pads 0
  OPEN  B: R1.1 | R2.2
  VIA-NO-HOLE via (0.3 mm drill) at [15.0, -14.0] in the board data has no plated hole in the drill files
FAIL
```

Inner planes plotted before the zones were filled. The Gerbers are valid files; they just have no ground plane:

```
$ pcb-guardrails fill demo/plane --min In1.Cu=0.8 --min In2.Cu=0.8
board area 600.0 mm2
  F.Cu    copper 0.2%
  In1.Cu  copper 0.0%  FAIL (need >= 80%)
  In2.Cu  copper 0.0%  FAIL (need >= 80%)
  B.Cu    copper 0.2%
FAIL
```

Both are real outputs from synthetic boards (no real design involved). Reproduce them from a clone with
`python examples/demo.py demo`; the same export without the faults (`demo/good`) passes.

## What it checks

| Command | Catches | How |
|---|---|---|
| `netcheck` | **OPEN** (a net split into pieces), **SHORT** (two nets on one piece of copper), **NO-COPPER** (a pad with no copper in the files), **PAD-PARTIAL** (an SMD pad only partly covered by copper: its flash is missing and a track end remains), **BREAKOUT** (a plated hole only partly covered by copper on a layer: a shifted or mis-registered layer), **VIA-NO-HOLE** (a via of the board with no drill hit, e.g. a lost stitching via), **DRILL** (the drill files do not have exactly the board's holes: a hole of the wrong size, slot length or direction, or plating; a pad or mounting hole without its hole; a hole the board does not have), **MASK** (a pad the board gives a solder mask opening is covered by mask in the files; a side's mask file missing), **PASTE** (a pad's paste missing or only partly there; paste on a pad the board gives none; a side's paste file missing), **SHIFT** (a copper, mask or paste layer moved against the board's pads: its pad and via flashes off by one common offset, from 0.01 mm), no-connect pins touching a net | Parses the Gerber copper layers and Excellon drills into geometry, joins copper through plated holes, and compares the resulting pieces with the **schematic** netlist. The CAD tool's connectivity engine is never used. Pad *positions* come from the `.kicad_pcb`; its nets are ignored. The solder mask and paste files are compared with the openings KiCad plots for the board's pads, and every layer's pad and via flashes with the board's pad centres (see [Limitations](#limitations)). |
| `fill` | Pours / planes missing from the Gerbers (e.g. zones never filled before plotting — this exports cleanly, with no error) | Copper area per layer relative to the board area; fail below `--min LAYER=RATIO`. |
| `dfm` | Values below your fab's minimums; **copper outside the board** | Measures trace widths, gaps **between conductors** and **within one conductor**, copper-to-edge, drill sizes, hole-to-hole, hole-to-edge, via and PTH annular rings, silk line widths. Judges them only against a rules file **you** fill in (`--rules`). Copper entirely off the board, or crossing the board edge, fails with or without rules (see [Board edge](#board-edge)). |
| `freeze` | A frozen file rewritten or changed by a later tool run (a "save" that dropped nets, a regenerated board, a re-export into the upload folder) | `freeze record` stores a SHA-256 and a fingerprint of what each file means; `freeze check` reports SAME / **EQUIVALENT** (bytes differ, geometry or content identical: new UUIDs, dates, aperture numbers, item order) / **CHANGED** / MISSING / NEW. |
| `wrongnet` | A track or via touching a pad of **another net** in the `.kicad_pcb` (a track end on the neighbouring pad of a mirrored footprint) | Real pad shapes (rect, roundrect, oval, trapezoid, custom; absolute angles) against track and via copper, per copper layer; net-tie footprints respected. Database-side; `netcheck` sees the same short in the Gerbers. |
| `libcheck` | A symbol or footprint that does not exist on disk, a disabled library, a symbol pin with no footprint pad | Resolves `Library:Name` through the project and global `sym-lib-table` / `fp-lib-table` (nested tables, `${VARS}`), reads the `.kicad_sym` / `.kicad_mod`, compares pin and pad **numbers**. On a parts list before generation, or on a schematic. |
| `assembly` | A BOM or position (pick-and-place) file that does not match the design: a fitted part missing, a DNP part listed, a part moved, rotated or on the other side, a CSV written in inches, a value or footprint other than the schematic's / board's | Reads KiCad's position file (CSV or ASCII) and BOM, or CSVs with JLCPCB's column names, and compares them with the **schematic** netlist (fitted / DNP / excluded from the BOM, value) and the `.kicad_pcb` (position, angle, side, footprint, parts excluded from position files). The origin and bottom-side X are found from the rows; fab-specific rotations come from a file **you** give (`--rotation-offsets`). |
| `dnp` | A DNP decision that did not reach the schematic or board; alternatives fitted together | Compares the DNP flag per part across `parts.csv`, `.kicad_sch` and `.kicad_pcb`; `--exclusive A,B` groups. Unclear values in the parts list (`DNP?`, `see D1`) stop the check. |
| `layers` | Wrong or missing files in the upload folder; a copper layer the tools would not read | Shows how each file was identified (X2 `FileFunction`, Altium's stack position, Protel / KiCad / Horizon extensions, or `--layer`) and lists the files not read. A Gerber file that could be a copper layer and is not identified is exit 2. |

Every check is proven by tests that inject one fault each into a small synthetic board — a deleted trace, an
extra trace, a removed via drill, a missing layer file, a shifted layer, a schematic that changed after layout,
a no-connect pin tied to a net, a clear-polarity cut, an unsupported Gerber feature — and assert it is reported.

## Exit codes (stable, for agents and CI)

| Code | Meaning |
|---|---|
| 0 | all checks passed; for `fill` / `dfm` run without limits, *measured only*: the output says `MEASURED ONLY — not judged` and the JSON has `"judged": false` (`dfm` still fails on copper outside the board) |
| 1 | a check failed |
| 2 | **the input could not be checked** (unsupported Gerber feature, missing file, bad arguments). Never read this as "probably fine". |

Unknown Gerber constructs stop the check with exit 2 instead of being skipped: a checker that ignores what it
does not understand will report a broken board as clean.

## Install

From PyPI:

```bash
pip install pcb-guardrails
```

Or a tagged release from GitHub:

```bash
pip install "git+https://github.com/Y-Watanabe11/pcb-guardrails@v0.5.0"
```

From a clone, for development:

```bash
pip install -e ".[dev]"     # with pytest
```

Requires Python ≥ 3.10, `shapely` ≥ 2 and `sexpdata`.

## Quick start (KiCad)

```bash
kicad-cli sch export netlist --format kicadxml -o board.net.xml board.kicad_sch
pcb-guardrails layers   fab/gerbers
pcb-guardrails netcheck fab/gerbers --netlist board.net.xml --pcb board.kicad_pcb --json netcheck.json --net-csv nets.csv
pcb-guardrails fill     fab/gerbers --min In1.Cu=0.8          # a solid inner ground plane
pcb-guardrails dfm      fab/gerbers --pcb board.kicad_pcb --rules my_fab_rules.json
# assembled boards: the BOM and position file you will upload
kicad-cli pcb export pos --format csv --units mm -o fab/pos.csv board.kicad_pcb
kicad-cli sch export bom -o fab/bom.csv board.kicad_sch
pcb-guardrails assembly --netlist board.net.xml --pcb board.kicad_pcb --cpl fab/pos.csv --bom fab/bom.csv
```

### Other CAD tools: which file is which layer

Each file is identified only from what it states, in this order: `--layer` (below); the X2 file function (KiCad,
LibrePCB, DipTrace; Altium and others when X2 is switched on); Altium's `G04 Layer_Physical_Order=n` comment, the
copper layer's place in the stack, used only when every copper file has it; the Protel file extensions (`.GTL`,
`.GBL`, `.Gn`, `.GKO` / `.GM1`, ...) and Horizon EDA's `.g<n>l`. `pcb-guardrails layers <folder>` shows the result,
how each file was identified, and the files not read.

What a tool does not write in its files, you give with `--layer FILE=FUNCTION` (on `layers`, `netcheck`, `fill`,
`dfm`; repeatable; `*` and `?` allowed), as an X2 `.FileFunction` value. Take it from the CAD tool's own record of
the export (Altium's `.EXTREP` lists each extension's layer and its `.DRR` each drill file's layer pair), not from a
file name:

```bash
pcb-guardrails layers fab/ --layer "*.GM1=Profile,NP" --layer "*.TXT=MixedPlating,1,8"
pcb-guardrails netcheck fab/ --ipc356 fab/board.ipc --drill-format "Through.drl=2:4"
```

These stop the check (exit 2) and name the files, rather than guess:
- a Gerber file whose function is not known, unless the copper stack is known to be complete (the bottom layer's
  number is stated in a file and every layer above it is there). `--layer FILE=Other,<what it is>` sets it aside;
- an internal plane (`.GPn`) whose place in the stack is not stated;
- a negative copper image: a file stating `FilePolarity,Negative`, or an Altium plane (`.GPn`) that states no
  polarity (Altium draws its planes as negative images: the anti-pads and the pull-back from the edge). Reading
  negative copper is not implemented;
- two files that could each be the outline (Altium writes its keep-out layer as `.GKO`, the outline often as `.GM1`);
- a drill file that says nothing about plating (EAGLE, Horizon): `Plated,1,<n>,PTH` or `NonPlated,1,<n>,NPTH` only if
  every hole in it is that kind; and, on a board with more than two layers, one that names no layer span (Altium,
  EasyEDA, Allegro): `MixedPlating,1,<n>` adds the span and keeps the plating marked in the file;
- a drill file with integer coordinates and no number format (DipTrace; Allegro, which keeps the format in the
  `nc_param.txt` it writes next to the drill file, read when it is in the folder): give the integer and decimal
  digits of the CAD tool's drill export settings with `--drill-format FILE=I:D` (`,LZ` or `,TZ` if the file does not
  say which zeros it leaves out). A wrong format moves the holes off the pads: the IPC-D-356 cannot be aligned
  (exit 2) or the pads lose their holes (exit 1); it does not pass;
- Allegro's route file (`.rou`): its slots and cut-outs are not read, and its bit sizes are only in a separate tool
  file.

Fifteen public fab packages from nine CAD tools were run through this; see
[`docs/other-cad.md`](https://github.com/Y-Watanabe11/pcb-guardrails/blob/main/docs/other-cad.md) for what each
needed and what still stops.

### Other CAD tools: IPC-D-356

Any CAD tool that exports an IPC-D-356 netlist (the test netlist fabs use for electrical test) can be checked:

```bash
pcb-guardrails netcheck fab/gerbers --ipc356 board.ipc    # instead of --netlist and --pcb
```

- The nets are **the board's**, as exported with the layout, not the schematic's. A board that drifted away from
  its schematic is not caught in this mode; the KiCad mode compares with the schematic.
- The IPC file's origin often differs from the Gerbers' (KiCad writes it relative to the drill / place origin).
  The offset is found by putting the IPC file's plated holes onto the drill hits: at least 90 % must land, and no
  other offset may come within 10 points. Otherwise it is exit 2; give the offset with `--ipc356-offset DX,DY`
  (mm). The offset used is printed.
- **The file must list every pad and via.** Every flash of the copper layers and every plated hole of the drill
  files must have a record of the IPC file on it (or within 0.05 mm of it), or, for a hole, lie in a pad that has
  one (LibrePCB gives a pad with several holes one record); otherwise it is exit 2, naming where.
  A file that lists only some pads (a test point report, or one exported before the board last changed) cannot
  show an open or a short at the pads it leaves out. When faults are found anyway they stand (exit 1), and the gap
  is a warning (`IPC-UNLISTED`). Pads drawn as regions instead of flashed are not counted.
- Read: records 317 (through-hole pad, via), 327 (surface pad, top `A01` or bottom), 367 and 317 with `U`
  (non-plated hole, not a pad: KiCad writes 367, Altium 317 `U`), `N/C` pads (must sit alone on their copper); `UNITS CUST 0` and `UNITS CUST` (0.0001 inch),
  `UNITS CUST 1` (0.001 mm); long net names through `NNAME` aliases. Records 379 (nets next to each other) and 389
  (the board outline) are skipped with a note. A line with `0` in column 1 continues the record before it (Allegro
  `017`, Altium `099`); it is not read, so it must repeat that record's net and position. Anything else (other
  units, blind / buried via records 307, conductor records 378) is exit 2.
- The format comes from the exporters and their output (KiCad's `export_d356.cpp` and KiCad 10.0.4 files, the
  EAGLE `ipc-d-356.ulp`, LibrePCB's `d356netlistgenerator.cpp`, the reader in gerbonara, and files from Altium,
  Allegro, DipTrace and LibrePCB boards: [docs/other-cad.md](docs/other-cad.md)), not from the IPC standard, which
  is sold by IPC. The fields after column 32 are read by their letters because the exporters place them in
  different columns; the drill size is not used because they write it in different units.
- Net names are limited to 14 characters and references to 6. Nets whose names fill the field are reported as
  possibly cut short (two different nets cut to one name are read as one net); pads whose cut reference and pin
  repeat with different nets are kept apart as `REF#n`.
- Pass `--pcb` as well for a KiCad board to honour net ties; without it a net-tie footprint shows as SHORT.
- PAD-PARTIAL, DRILL, MASK, PASTE and SHIFT are not checked in this mode: pad and hole sizes are not read from the
  IPC file, and it has no unplated holes, no mask or paste openings and no pad centres apart from test points.
- The IPC file says nothing about symbol pins. A footprint pad with no symbol pin (a MOSFET's drain tab) carries an
  unconnected net of its own and shows as SHORT with the copper it joins; the KiCad mode reads the symbol's pins and
  makes it a warning. A pad number one part repeats with a different net on each copy (KiCad does this for an
  unconnected thermal pad and its vias), joined by the footprint's copper, is a warning, not a SHORT.

### Before and after generating a schematic / board

```bash
# parts.csv: ref,symbol,footprint,dnp   (see examples/parts.example.csv)
pcb-guardrails libcheck --parts parts.csv --kicad-share <KiCad's folder with symbols/ and footprints/> \
                        --global-tables <KiCad's user config folder>          # before generating
pcb-guardrails libcheck --parts parts.csv --sch board.kicad_sch --kicad-share ... --global-tables ...
pcb-guardrails dnp      --parts parts.csv --sch board.kicad_sch --pcb board.kicad_pcb --exclusive R1,R2
pcb-guardrails wrongnet board.kicad_pcb
```

KiCad sets its library variables (`KICAD10_SYMBOL_DIR` ...) at run time and does not store them, so `libcheck`
needs `--kicad-share` (it maps `KICADnn_SYMBOL_DIR` to `<dir>/symbols`, `..._FOOTPRINT_DIR` to `<dir>/footprints`)
or `--var NAME=PATH`. On macOS that folder is `/Applications/KiCad/KiCad.app/Contents/SharedSupport` and the user
config folder `~/Library/Preferences/kicad/<version>`. An unresolved variable, or a library that is not in the
project table when no global tables were given, is exit 2, never "missing".

### Design freeze

```bash
pcb-guardrails freeze record fab/gerbers board.kicad_pcb board.kicad_sch -o freeze.json   # at the freeze
pcb-guardrails freeze check freeze.json        # after every tool run; exit 1 on any rewrite or change
pcb-guardrails freeze check freeze.json --allow-equivalent   # accept rewrites that changed nothing real
```

Folders are recorded non-recursively (hidden files skipped) and new files in them are reported. Paths are stored
relative to the record, so commit it next to the files. What the fingerprint ignores:

| File | Fingerprint covers | Ignores |
|---|---|---|
| Gerber | the geometry after parsing (union of all objects, 0.1 µm grid) and the X2 file function | comments, attributes, dates, aperture numbers, object order, how the copper is split into objects |
| Excellon | every hole: plating, diameter, position, slot extent; the file function | comments, tool numbers, hole order |
| `.gbrjob` | the job JSON | `Header.CreationDate`, `Header.GenerationSoftware` |
| `.kicad_pcb` / `_sch` / `_sym` / `_mod` | the S-expression | UUID values, `uuid` / `tstamp` / `generator` entries, sibling order (kept for polygon points, stack-up, table cells), quoted vs unquoted words, `1` vs `1.0`, `(at x y 0)` vs `(at x y)` |
| anything else | bytes only | nothing |

A changed KiCad board also lists its item counts that changed (`net 110 -> 0`, `segment 412 -> 411`) and, for
boards, the number of net names used and the form of net references. A KiCad 10 format upgrade shows
`net_ref_form number -> name` with `net_names_used` unchanged; a real loss of nets changes `net_names_used`.
A format upgrade is reported as CHANGED, not EQUIVALENT: it is a different file the next tool will read.

Point the commands at **the exact folder you upload** (unzip the archive first), not at a fresh export.

### Fab rules

No fab rules are built in. Capabilities change and depend on layer count, copper weight and service tier, and
a wrong number baked into a checker is worse than none. Copy [`examples/rules.example.json`](https://github.com/Y-Watanabe11/pcb-guardrails/blob/main/examples/rules.example.json),
fill it from your fab's current capabilities page, and pass it with `--rules`.

Every non-null rule must be judged. A rule that cannot be (an unknown rule name, an edge rule without an outline
file, a drill rule without a drill file, a ring rule without `--pcb`, a silk rule without silkscreen files), or a file
whose rules are all null, is reported as NOT JUDGED and `dfm` exits 2 unless a violation already made it FAIL; set a
rule to null if it does not apply. Copper gaps are searched up to the largest spacing rule automatically, so a gap
just below your minimum cannot fall outside the search.

### Board edge

The board edge is the **centre line** of the outline strokes in the Profile / Edge_Cuts file ("the profile is the
center line of the stroked line": K. Tavernier, Ucamco, *The Gerber Guide, Chapter 3: The PCB Profile*, 2015).
Closed loops inside the outline are cut-outs. Outline arcs are followed to within 1 µm. End points closer than half
the stroke width are joined, since their drawn ends overlap (CAD tools round an arc's end and the next line's start
separately; 1 µm for an outline drawn without width). An outline that still does not close is exit 2.

`dfm` then sorts copper beyond the edge, needing no fab rule:

| Kind | Meaning | Result |
|---|---|---|
| off-board | a piece of copper with nothing on the board (a part placed beside the board, copper in a cut-out) | FAIL |
| over-edge | copper crossing the edge: the fab cuts through it | FAIL |
| castellated | copper beyond the edge around a plated hole the edge cuts | NOTE: castellation is a separate fab option, make sure it is ordered |

Copper reaching up to 5 µm past the edge counts as *at* the edge: pours drawn to the edge with zero clearance end
on the centre line. Whether copper may touch the edge at all is your fab's `min_copper_to_edge_mm`, which is measured
to the centre line, ignoring castellated pads (and `min_hole_to_edge_mm` ignores castellated holes).

## In CI (GitHub Actions)

This repository is also a GitHub Action (from 0.4.1). It installs pcb-guardrails from the action's own version and
runs one command; the step fails on exit 1 and on exit 2. The findings become annotations (the verdict with its
counts first, then up to 50 findings; the log has all of them) and a table in the job summary.

```yaml
name: fab files
on: [push, pull_request]
permissions:
  contents: read
jobs:
  check:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v5
      # the fab files and the netlist must exist here: committed, or exported in an earlier step with kicad-cli
      - uses: Y-Watanabe11/pcb-guardrails@v0.5.0
        with:
          args: netcheck fab/gerbers --netlist board.net.xml --pcb board.kicad_pcb
      - uses: Y-Watanabe11/pcb-guardrails@v0.5.0
        if: always()   # run this check even when the one before failed
        with:
          args: fill fab/gerbers --min In1.Cu=0.8
```

`args` is split like a shell command line, but no shell runs it: quotes group words and nothing is expanded. Write
paths with `/`.

**Code scanning.** `--sarif FILE` (every check command), or the action's `sarif` input, writes the findings as SARIF
2.1.0. Errors and warnings are results, located at the footprint's line in the `.kicad_pcb` when a finding is about a
part, otherwise at the Gerber, drill, BOM or position file it is about. Notes (such as "the paste files were not
compared") are tool notifications, not alerts. Exit 2 is an error result (NOT-CHECKED), so a run that checked
nothing does not look like a clean board.

```yaml
    permissions:
      contents: read
      security-events: write   # for upload-sarif; GitHub's example adds actions: read for private repositories
    steps:
      - uses: actions/checkout@v5
      - uses: Y-Watanabe11/pcb-guardrails@v0.5.0
        with:
          args: netcheck fab/gerbers --netlist board.net.xml --pcb board.kicad_pcb
          sarif: netcheck.sarif
      - uses: github/codeql-action/upload-sarif@v4
        if: always()
        with:
          sarif_file: netcheck.sarif
          category: netcheck
```

Give each upload its own `category`: GitHub fails a workflow run that uploads two SARIF files with the same tool
and category. For private and internal repositories, GitHub's documentation says code scanning is available when
GitHub Code Security features are enabled.

Outside the action, `--format github` prints the same annotations after the text output, and appends the job
summary when `GITHUB_STEP_SUMMARY` is set.

## For AI agents

Every check command takes `--format agent` (netcheck since 0.2; the others from 0.4.1). It prints a report written
for a language model: the verdict and exit code first, what was and was not checked, and for each problem the
evidence, likely causes and the next step, including what not to do. netcheck works out the causes per problem
(root causes such as undrilled vias before the OPENs they cause); the other commands give those of the rule. Names
of nets and parts come from the design files and are printed only inside `«...»`, on one line, so a net named like
an instruction cannot pass for part of the report. The JSON output (`--json`) carries the same facts for programs.

- [`AGENTS.md`](https://github.com/Y-Watanabe11/pcb-guardrails/blob/main/AGENTS.md) — rules for an agent that designs or edits PCBs (pin numbers, sources of truth, what
  never to run on production files, when to stop and ask).
- [`SKILL.md`](https://github.com/Y-Watanabe11/pcb-guardrails/blob/main/plugins/pcb-guardrails/skills/pcb-guardrails/SKILL.md) — a skill (Agent Skills format) that
  runs the checks before fab files are handed over and reports the result without "fixing" the Gerbers.
  - Claude Code, in any project, as a plugin (the plugin does not install the command; run
    `pip install pcb-guardrails` first):

    ```
    /plugin marketplace add Y-Watanabe11/pcb-guardrails
    /plugin install pcb-guardrails@pcb-guardrails
    ```

  - Codex reads skills from `.agents/skills/` in a project or `~/.agents/skills/`; copy the `pcb-guardrails`
    folder from [`.agents/skills/`](https://github.com/Y-Watanabe11/pcb-guardrails/tree/main/.agents/skills) there.
  - Inside a clone of this repository, Claude Code finds the same skill in `.claude/skills/`.
- [`docs/incidents.md`](https://github.com/Y-Watanabe11/pcb-guardrails/blob/main/docs/incidents.md) — the failures behind each check.

## Limitations

- `netcheck` against the schematic needs KiCad (XML netlist and `.kicad_pcb`); other CAD tools are checked against
  the board's nets through IPC-D-356. `fill`, `dfm` and `freeze` read Gerber / drill files from any tool.
- Does not check what a pin *means* (`libcheck` compares pin and pad numbers only), footprint geometry against a datasheet, impedance,
  current capacity, creepage/clearance for high voltage, or anything electrical beyond connectivity.
- Supported Gerber subset: RS-274X with X2 attributes, mm or inch, circular/rect/obround/polygon apertures with or
  without their round hole (a hole that does not fit strictly inside, or the deprecated rectangular hole, is exit 2),
  aperture macros (primitives 1, 4, 5, 7, 20, 21, and the deprecated 2 and 22), regions, multi-quadrant arcs, dark and
  clear polarity. Deprecated forms older CAD tools write are read as the Gerber specification (2026.05, chapter 8)
  describes them: `%FSLA%`, trailing zero omission (`%FST..%`), and a format with neither (`%FSAX25Y25%`, Altium) when
  every coordinate has all its digits; `G70` / `G71` units; coordinates without an operation code after a D01 (more
  D01s); `G54`, `G55`, `M01` (no effect); `%IN%`, `%LN%` (comments); draws with a rectangular aperture. The deprecated
  image commands `%AS%`, `%IP%`, `%IR%`, `%MI%`, `%OF%`, `%SF%` are skipped only when they confirm the default
  (`%IPPOS%`, `%OFA0B0%`, ...); anything else they say is exit 2, and so are `%IPNEG%`, arcs drawn in single-quadrant
  mode (`G74`), incremental coordinates, step-and-repeat, `%LM/LR/LS%`, the moiré primitive (6), any extended command
  not listed here, a file without `%FS%` or without a unit, and content after `M02`.
- Drill files: Excellon with decimal coordinates, or integer coordinates when the digit format is stated (KiCad's
  `; FORMAT={3:3/...}` comment, Altium's `;FILE_FORMAT=2:5` comment, a `METRIC,TZ,000.000` header, Allegro's
  `nc_param.txt`, or `--drill-format`; leading / trailing zero suppression or kept zeros; a format stated twice in
  two ways is exit 2); drill files written as Gerber X2 (`TF.FileFunction,Plated|NonPlated,...`). A coordinate left
  out keeps its last value (Altium writes only the one that changed). Routs (`G00`, `M15`, `G01` lines and `G02` /
  `G03` arcs with the radius `A`, as in Ucamco's XNC format, `M16`) are one hole each; `R` repeats a hole by a step.
  Allegro's drill files without `M48`, whose tools are only `;Holesize` comments in order with `M00` between them,
  are read with the number format from `nc_param.txt`; the plating comes from those lines, and each tool's
  `Quantity` must be the number of holes read. The unit comes from `INCH` / `METRIC`, `M72` / `M71` or
  `nc_param.txt` and is never assumed; `ICI,ON` (incremental) and `FMAT,1` are exit 2. Plating comes from X2
  `TA.AperFunction`, `;TYPE=PLATED` / `;TYPE=NON_PLATED` (Altium, EasyEDA) or Allegro's `;Holesize` lines per tool,
  or from the file function or `--layer`; a mixed file without either (KiCad's "minimal header") stops with exit 2,
  because plated and non-plated holes cannot be told apart. Plated holes below 0.01 mm
  join nothing and are reported (KiCad writes a 0.00001 mm via drill as `T1C0.000`).
- Blind and buried vias: a plated hole joins only the copper layers its drill file names in the file function
  (`Plated,1,2,Blind`; KiCad writes one drill file per layer pair). On a board with more than two copper layers, a
  drill file that names no layer span is exit 2, and so is a span reaching past the copper layers found (a copper
  file is probably missing).
- `netcheck`: footprints with `net_tie_pad_groups` (bridged solder jumpers, star-ground ties) join their nets on
  purpose and are listed as NET-TIE, not SHORT. Pins KiCad's netlist places on one shared `unconnected-(...)` net may
  share copper; a pin with no net must sit alone. A footprint pad the symbol has no pin for (read from the netlist's
  `<libparts>`, e.g. a MOSFET drain tab) is a warning naming the net its copper joins, not a FAIL. Copper a footprint draws between its own pads without declaring
  a net tie (a PCB trace fuse, for example) is a SHORT: the copper is really there.
- `netcheck` MASK / PASTE: the openings the board asks for are worked out as KiCad 10 plots them: the pad's shape
  grown or shrunk by the mask margin (pad, else footprint, else board), the paste aperture by margin + size x ratio
  along each axis; in KiCad 8 files a margin of 0 means "not set". A pad's opening must be at least 99 % open and
  its paste at least 90 % there; a pad without paste fails above 5 %. Checked only at the pad's centre: margins
  set by custom rules (`.kicad_dru`), trapezoid pads, pads with per-layer shapes (padstacks), custom pads whose
  shape cannot be read. Not checked for paste that should not be there: pads whose footprint draws paste itself
  (a windowpane under an exposed pad) and pads near paste drawn on the board. Not checked at all: openings or
  paste larger than designed, openings where the board has no pad, the mask web between openings, stencil
  aperture limits and via tenting (the fab's rules). With no mask (or paste) file in the folder the layer is *not
  compared* and the output says so; so is a side with two such files, a mask file stating positive polarity
  and a paste file stating negative. Only one side's file missing is a MASK (PASTE) failure.
- `netcheck` SHIFT: KiCad flashes every pad at the centre of its shape and every via at its position, on copper,
  mask and paste layers (on 20 public boards, all 127853 flashes within 0.001 mm). Each layer's flashes are paired
  with the board's pad centres (and vias, on copper and mask) within 1 mm, and the offset most of them share is
  taken; half or more sharing one longer than 0.01 mm fails. Only a whole layer is judged: a few flashes moved (a
  part moved after plotting) are not a SHIFT. A layer with fewer than two flashes, or whose flashes share no offset
  (a file of another board), is *not compared* with a NOTE; with `--disable-aperture-macros` KiCad plots rounded
  pads as regions, which leaves few flashes. A shift longer than 1 mm is measured only where a row of pads lines
  up with it, possibly short by whole pitches (still a SHIFT). The layers are expected at the board's page origin,
  as for the rest of `netcheck`.
- `assembly`: positions are the footprint's anchor and angles its stored angle, as KiCad writes them. A file that
  uses the centre of the pads, or the assembler's own rotations, shows as CPL-POS / CPL-ROT; give the assembler's
  rotations with `--rotation-offsets` (by reference or footprint name; from the assembler, never from memory). A
  position CSV states no unit: inches (`kicad-cli`'s default) are CPL-UNITS unless `--cpl-units in`. Origins other
  than the page and the drill / place origin are CPL-OFFSET unless `--cpl-offset`. A BOM row grouped with DNP parts
  is marked DNP as a whole by KiCad: group by DNP too. BOM footprints are compared by name when written as
  `library:name` (package names such as `0402` are not compared); values exactly (`--ignore-values` when the column
  holds descriptions). Spreadsheets (`.xlsx`) are exit 2: save them as CSV. Variants: give the netlist of the
  variant being built (not tried on a board with variants). Not checked: part numbers, quantities to order, the
  assembler's stock and package names.
- `libcheck`: KiCad-format libraries only (`.kicad_sym` files, `.pretty` folders); symbol libraries stored as a folder
  and other library types stop with exit 2. Units of one symbol share one footprint.
- `wrongnet`: trapezoid pads are taken as their bounding rectangle and chamfered corners as square (both may
  over-report, never miss). A drill offset moves the copper, not the hole (checked against KiCad's Gerber output).
  Zones are not checked (use `netcheck` on the Gerbers).
- `freeze`: EQUIVALENT ignores UUID values, so a changed symbol ↔ footprint link (`path`) alone is not reported.
  A Gerber change hidden under other copper (a trace end moved inside a pad) is EQUIVALENT, because the copper
  is identical. Files the fingerprint cannot parse fall back to bytes only and are never EQUIVALENT.

## Tested on public boards

The 20 demo projects shipped in KiCad's source tree (`demos/`, from a 4-layer microwave board to a 1500-part VME
board) were exported with KiCad 10.0.4 on copies and checked, then exported again in every Gerber / drill option
KiCad offers. See [`docs/public-boards.md`](https://github.com/Y-Watanabe11/pcb-guardrails/blob/main/docs/public-boards.md) for the method and every finding; in short, each
remaining FAIL is either confirmed by KiCad's own DRC / schematic parity or is a real difference in the fab files.
On the largest two (10 and 12 layers), one `netcheck` takes 22 and 33 s with 0.4.0 (330 and 534 s with 0.3.2).

## Fault-injection benchmark

`benchmarks/faults.py` writes one fault into a copy of a board's exported files and runs the checks on it. On 12
of KiCad's public demo boards (717 mutants), every deleted hole (100), every short between neighbouring pads (110),
every fault inside the drill files (wrong unit, wrong tool size, swapped plating, turned slot, added hole, any shift:
245) and every 0.5 mm layer shift (32) was caught; missing files are exit 2. The blind spots are measured too: layer
shifts up to 0.2 mm mostly passed because connectivity does not change (SHIFT now catches all). The benchmark found
two blind spots of 0.2.3
and closed them: an SMD pad whose flash is missing while a track still ends on it passed in 32 of 34 cases
(PAD-PARTIAL now catches 33), and a drill tool of the wrong size passed in 53 of 53 (DRILL now catches all). In all,
0.2.3 misses 220 of the 717 mutants and 0.2.4 misses 70. Faults in the solder mask and paste files add 372 mutants,
all passed by 0.2.4, which does not read those files. MASK and PASTE (0.3.0) catch every deleted opening or
aperture, added paste, swapped side, shifted mask, missing file of one side and mask file used as paste (305), and
37 of 48 paste shifts; the 11 smaller paste shifts pass, and so do the 19 mutants with both files of a kind deleted,
which are reported as not compared. Faults in the position file and BOM add 665 more (a row missing, a part moved
by 0.05 mm or more, turned, on the other side, a CSV in inches; a BOM row missing, a fitted part marked DNP,
swapped values, a changed footprint): `assembly` (0.3.1) catches all 665. SHIFT (0.3.2) catches every
copper, mask and paste layer shift of 0.05 mm or more (268), 75 of which nothing else saw: 25 of the 1754 mutants
pass, 19 of them the deleted pairs of mask or paste files. See
[`docs/benchmark.md`](https://github.com/Y-Watanabe11/pcb-guardrails/blob/main/docs/benchmark.md); a smaller run on
the synthetic test board is part of CI.

## Roadmap

- v0.2 (done, see [`CHANGELOG.md`](https://github.com/Y-Watanabe11/pcb-guardrails/blob/main/CHANGELOG.md)): design-freeze fingerprints, library preflight with pin/pad
  numbers, tracks on wrong-net pads, DNP consistency; BREAKOUT and VIA-NO-HOLE; reports for AI agents; IPC-D-356
  for other CAD tools; the board edge as the outline's centre line; nothing unjudged is ever a pass; validated on
  KiCad's public demo boards.
- v0.3 (done): every file of the fab and assembly package against the design: solder mask and paste files against
  the board's pads (MASK and PASTE, 0.3.0); the BOM and position file against the schematic and board, with
  per-part rotation offsets (`assembly`, 0.3.1); each layer's position against the board's pads (SHIFT, 0.3.2).
- v0.4 (done): speed on large boards (0.4.0: one `netcheck` of the 10- and 12-layer public boards takes 22 and 33 s
  instead of 330 and 534 s, with identical results; `dfm` still about a minute there); running in CI (0.4.1: a
  GitHub Action, findings as GitHub annotations and SARIF, `--format agent` for every command).
- v0.5 (in progress): Gerber, drill and IPC-D-356 files from other CAD tools (0.5.0: deprecated Gerber forms read
  per the specification, each file identified from what it states or `--layer`, tried on 15 packages from 9 tools,
  see [`docs/other-cad.md`](https://github.com/Y-Watanabe11/pcb-guardrails/blob/main/docs/other-cad.md); IPC-D-356
  as Altium, Allegro, DipTrace and LibrePCB write it, and a check that the file lists every pad and via; the drill
  files those packages write: Altium's left-out coordinates, LibrePCB's arc routs, Allegro's files without `M48`
  and its `nc_param.txt`, and `--drill-format` for files that state no number format). Not read yet, and so a stop
  (exit 2): negative copper planes (Altium's `.GPn`) and Allegro's route files (`.rou`).
- Later, not planned yet: 1:1 footprint print templates, headless LTspice batch runs.

Related: [FabGate](https://pypi.org/project/fabgate/) wraps KiCad's DRC and schematic parity in a scored gate and
checks that a fab package has its files; pcb-guardrails checks what is in those files. See
[`docs/comparison.md`](https://github.com/Y-Watanabe11/pcb-guardrails/blob/main/docs/comparison.md) for a fault-by-fault comparison.

## 日本語の概要

基板メーカーに渡すファイル（ガーバーとドリル）だけから銅のつながりを組み直し、回路図のネットリストと照合する
ツールです。CAD の中の検査（DRC・ERC）では見えない、書き出しの段階の間違い（塗っていないベタ、抜けた層、
回路図とずれた PCB、消えたビアの穴）を捕まえます。AI エージェントが基板を設計するときの安全柵として、
エージェント向けの規則（`AGENTS.md`）と、検査を実行するスキルも同梱しています。スキルは Claude Code のプラグイン
（`/plugin marketplace add Y-Watanabe11/pcb-guardrails`、続けて `/plugin install pcb-guardrails@pcb-guardrails`）
として入れられ、Codex でも使えます（`.agents/skills/`）。

- 終了コードは 0 = 合格、1 = 不合格、2 = 確認できなかった（合格ではない）。判定していないものを合格とは表示しません。
- 回路図との照合は KiCad（XML ネットリストと `.kicad_pcb`）。他の CAD は IPC-D-356 ネットリスト（基板側のネット）で照合できます。
  IPC-D-356 ファイルが全部のパッドとビアを載せていないとき（テストポイントだけのレポートなど）は、載っていない
  パッドの断線やショートが見えないので、合格にせず止まります（終了コード 2）。
- 他の CAD のガーバーは、ファイルに書かれた情報（X2 属性、Altium の層の順番）だけで層を判別します。判別できない
  ファイルが銅箔かもしれないときは推測せず止まり（終了コード 2）、`--layer ファイル=機能` での指定を求めます
  （0.4.1 までは Altium の電源プレーン `.GP1` などを読まず、4 層基板を 2 層として合格にしていました）。
  整数座標なのに桁数の書かれていないドリルファイル（DipTrace など）も推測せず止まり、CAD の出力設定の桁数を
  `--drill-format ファイル=整数桁:小数桁` で求めます。
- ソルダーマスクとペーストのファイルも `.kicad_pcb` のパッドと照合します（MASK: 開口が必要なパッドがマスクで
  覆われている、PASTE: ペーストが抜けている・ペーストのないはずのパッドにある、片面のファイルがない）。
- 銅・マスク・ペーストの各層の位置ずれも検出します（SHIFT: 層のパッドとビアのフラッシュが、基板のパッド中心から
  そろって同じ量ずれている。0.01 mm から）。導通もパッドの被覆も変わらない小さなずれは、ほかの検査では見えません。
- 部品実装のファイル（BOM と部品位置ファイル = CPL）も回路図と基板に照合します（`assembly`: 実装する部品の抜け、
  DNP 部品の記載、位置・角度・面の違い、単位のない CSV がインチ、回路図と違う定数やフットプリント）。
  基板メーカー固有の回転補正は、人が用意した表（`--rotation-offsets`）で与えます。
- ほかに、ベタの抜け（`fill`）、ファブの規則値との比較と基板外の銅（`dfm`）、凍結したファイルの書き換え（`freeze`）、
  別ネットのパッドに触れる配線（`wrongnet`）、ライブラリの実在とピン番号（`libcheck`）、DNP の食い違い（`dnp`）。
- `--format agent` は AI エージェントが読んで動けるように、判定・証拠・原因の候補・次の手順を順に出力します
  （netcheck のほか、0.4.1 からすべての検査コマンドで）。
- GitHub Actions で使えます（0.4.1 から、このリポジトリがそのまま Action）: 指摘を注釈とジョブの要約に出し、
  `--sarif` で SARIF に書き出してコードスキャンに載せられます。確認できなかった実行（終了コード 2）もエラーとして出ます。
- 大きな基板でも待たずに使えます: 10 層・12 層の公開基板で `netcheck` は 0.4.0 で 22 秒・33 秒（0.3.2 では 330 秒・
  534 秒。結果は同一）。
- 故障を注入するベンチマーク（`benchmarks/faults.py`）: KiCad の公開デモ基板 12 枚・717 件で、穴の欠落・隣接パッドの
  短絡・ドリルファイルの中の故障（単位違い、穴径違い、めっきの入れ替え、長穴の向き、余分な穴、ずれ）・0.5 mm の層の
  ずれはすべて検出。見逃す場合も数字で公開しています（`docs/benchmark.md`）。ベンチマークで見つかった死角
  （パッドの銅が消えても配線の端が残ると合格、ドリルの穴径が違っても合格）は PAD-PARTIAL と DRILL で塞ぎ、
  見逃しは 0.2.3 の 220 件から 70 件に。マスクとペーストのファイルの故障 372 件は、0.2.4 ではすべて見逃し
  （ファイルを読んでいない）でしたが、0.3.0 の MASK と PASTE で 342 件を検出します。BOM と部品位置ファイルの故障
  665 件（行の抜け、0.05 mm 以上の位置ずれ、回転、面の違い、インチの CSV、DNP の付け間違い、定数の入れ替え、
  フットプリントの変更）は 0.3.1 の `assembly` がすべて検出します。0.05〜0.2 mm の層のずれ（銅 64 件、ペースト 11 件）は
  導通も被覆も変わらず見逃していましたが、0.3.2 の SHIFT で 0.05 mm 以上のずれをすべて検出し、見逃しは 1754 件中 25 件に。
- インストール: `pip install pcb-guardrails`

## Citing

If pcb-guardrails helps your work, cite it with **Cite this repository** on the GitHub page (APA or BibTeX, from
`CITATION.cff`). Each release is archived on Zenodo with its own DOI;
[10.5281/zenodo.24185580](https://doi.org/10.5281/zenodo.24185580) always points to the latest release.

## License

MIT
