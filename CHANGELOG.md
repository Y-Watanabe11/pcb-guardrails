# Changelog

Exit codes are part of the interface (0 pass, 1 fail, 2 not checked); every change to what they mean is listed
under **Changed**.

## [0.5.0] — 2026-12-11

### Changed

- Gerber and drill files from CAD tools other than KiCad: what the readers did not take into account now stops the
  check (exit 2) instead of being skipped. Before, an image command such as `%IPNEG%`, `%OF%` (offset), `%SF%`
  (scale) or `%MI%` (mirror) was ignored, a file without a unit was read as mm, `%FS%` missing meant 6 decimals,
  coordinates without an operation code after a D01 were read as moves (dropping the draws), and in drill files
  `M71` / `M72`, `ICI,ON` and `FMAT,1` were ignored. KiCad writes none of these, so KiCad boards are not affected.
- A copper layer is no longer dropped without a word. Before, an Altium internal plane (`.GP1`, `.GP2`) or a
  Horizon EDA inner layer (`.g2l`) was not recognised, and a 4-layer board was checked as 2 layers with exit 0: a
  short on a plane passed. Now, in a folder whose copper stack is not known to be complete, a Gerber file whose
  function is not known stops the check (exit 2) and is named; so does a plane whose place in the stack is not stated,
  and two files that could each be the outline (Altium's `.GKO` keep-out layer was taken as the outline when a `.GM1`
  was there too). KiCad files carry X2 attributes and are not affected.
- A drill file whose tools are marked one way (`TA.AperFunction`, `;TYPE=`) and whose file function says the other
  stops the check.
- A copper file that states `FilePolarity,Negative`, and an Altium internal plane (`.GPn`) that states no polarity,
  stop the check. Such a file draws what is removed (Altium's planes: the anti-pads and the pull-back from the edge);
  read as positive, the plane and anything shorted through it would be missing. Reading negative copper is not
  implemented.
- `netcheck --ipc356` stops (exit 2) when the IPC-D-356 file does not list every pad and via: a flash of the copper
  layers, or a plated hole of the drill files, with no record of the file on it (or within 0.05 mm). Before, a file
  that listed only some pads (a test point report, or one exported before the board last changed) passed without
  checking the pads it left out. When faults are found anyway they stand (exit 1), and the gap is reported as the
  warning `IPC-UNLISTED`. KiCad's files list every pad and via: on the 18 public demo boards with plated holes to align by, none was left out.
  A plated hole inside a pad that has a record counts as listed (LibrePCB gives a pad with several holes one record).
- `netcheck --ipc356`: a record 317 whose hole is marked `U` (unplated) is a non-plated hole, as 367 is, not a pad.
  Before, Altium's mounting holes (`317 ... D0945UA00`, no copper) were NO-COPPER and failed the board.
- A drill rout (`G00`, `M15`, ..., `M16`) is one hole; before, each segment was a hole of its own, so `dfm` could
  measure 0 mm between two segments of one slot. KiCad writes one segment per rout, so KiCad boards are not affected.
- A drill file that selects a tool it does not define, or a rout started with `M15` without a `G00` before it, or
  one still cutting when the file ends, stops the check; before, the first ended in an internal error and the others
  were read as drill hits or not at all. A format stated twice in two ways (leading against trailing zeros as well
  as the digits) stops it too.
- An Allegro route file (`.rou`) in the folder stops the check (exit 2): its slots are not read, and pads whose holes
  are routed there would show as NO-COPPER.
- KiCad boards: on the 95 public-board runs of the 0.4.0 comparison, exit code, printed output and JSON report are
  identical to 0.4.1, apart from what `netcheck --ipc356` now adds: one line saying how many flashes and plated holes
  have a record on them, and the report's `unlisted` entry. On all 18 boards with holes to align by, none is
  unlisted.
- The skill: a drill file with no number format is passed `--drill-format` from the CAD tool's export settings or
  the human, never from trying values, when the installed version has it; it still asks for 0.3.2 or later.

### Added

- `--layer FILE=FUNCTION` (`layers`, `netcheck`, `fill`, `dfm`; repeatable, `*` and `?` allowed): what a file is,
  for files that do not say it, as an X2 `.FileFunction` value (`Copper,L2,Inr`, `Profile,NP`, `Plated,1,4,PTH`,
  `Other,drawing`, ...). Values outside the specification's list, a name that matches no file, and a value that
  disagrees with the file's own attribute stop the check.
- Layers identified from what other CAD tools write in their files: Altium's `G04 Layer_Physical_Order=n` in each
  copper file (used only when every copper file has it), and Horizon EDA's `.g<n>l` inner layers. `layers` shows how
  each file was identified and lists the files not read, with the reason.
- Drill plating from `;TYPE=PLATED` / `;TYPE=NON_PLATED` sections (Altium, EasyEDA), or from `--layer`.
- IPC-D-356 as other CAD tools write it: `UNITS CUST 1` (0.001 mm; LibrePCB, Allegro, Altium) and `UNITS CUST`
  with no number (0.0001 inch; Altium); the plated flag P / U on surface pads (Altium); lines that continue a record
  (Allegro `017`, Altium `099`), which are not read and must repeat the record's net and position; records 379
  (nets next to each other) and 389 (the board outline), skipped with a note. Checked on 7 public boards from
  Altium, Allegro, DipTrace and LibrePCB: each file's plated holes land on the copper flashes at these units.
- Drill files as other CAD tools write them: a coordinate left out keeps its last value (Altium writes only the one
  that changed); arcs in routs, `G02` / `G03` with the radius `A` (Ucamco XNC 3.13-3.14; LibrePCB); `R` repeat codes;
  Allegro's `;Holesize` lines (plating per tool; each tool's `Quantity` must be the number of holes read) and its
  drill files without `M48` (tools in that order, `M00` between them), with the number format from the
  `nc_param.txt` Allegro writes next to them.
- `--drill-format FILE=I:D[,LZ|TZ]` (`layers`, `netcheck`, `fill`, `dfm`): the number format of a drill file with
  integer coordinates that states none (DipTrace), from the CAD tool's drill export settings. It must agree with
  whatever the file states. A wrong one moves the holes off the pads, which stops or fails the check: on the DipTrace
  board 3:3, 1:5 and 4:2 align 1 of 9 plated holes with the IPC-D-356 (exit 2), 2:4 all 9.
- Deprecated Gerber forms older CAD tools write, read as the Gerber specification 2026.05 (chapter 8) describes
  them: image commands that confirm the default (`%IPPOS%`, `%OFA0B0%`, ...; EAGLE 9, Allegro), `%IN%` and `%LN%`
  (comments), `G70` / `G71`, `G54` / `G55` / `M01`, trailing zero omission, a format with neither leading nor
  trailing zero omission when every digit is written (Altium 24), modal D01, `G74` when no arc is drawn under it,
  draws with a rectangular aperture, and macro primitives 2, 7 (thermal) and 22. Excellon: Altium's
  `;FILE_FORMAT=a:b` digit format and `M71` / `M72` units.

## [0.4.1] — 2026-12-10

### Added

- A GitHub Action (`action.yml` at the repository root): installs pcb-guardrails from the action's own version and
  runs one command (`args`), with annotations, a job summary and, with `sarif`, a SARIF file; output `exit-code`.
  `args` is split like a shell command line without running a shell. The step fails on exit 1 and 2. CI runs the
  action on the demo boards: the good board passes, the board with a short fails the step with its SHORT in the
  SARIF.
- `--format github` on every check command: the text output, then GitHub Actions annotations (the verdict with its
  counts first, then up to 50 findings, errors first, each at its file and line), and a table appended to
  `$GITHUB_STEP_SUMMARY` when it is set. Messages and file names are escaped as GitHub's toolkit escapes them, and
  names from the design files are fenced, so a net name cannot start an annotation of its own.
- `--sarif FILE` on every check command: SARIF 2.1.0 for GitHub code scanning, with every rule of the command
  (description, likely causes, next step). Errors and warnings are results; a finding about a part is located at
  its footprint's line in the `.kicad_pcb` (or the row of `parts.csv`, the BOM or the position file), others at the
  fab file they are about. Notes are tool notifications, not alerts. Exit 2 is an error result (NOT-CHECKED) and
  `executionSuccessful: false`, so a run that checked nothing does not look like a clean board.
- `--format agent` on every check command (`layers`, `dfm`, `fill`, `wrongnet`, `libcheck`, `dnp`, `assembly`,
  `freeze check`), as netcheck has had since 0.2.0: verdict first, what was and was not checked, each problem with
  its rule's likely causes and next step. `dfm` and `fill` without limits say MEASURED ONLY, not a pass.

### Changed

- Exit codes and the text output are unchanged: on the 95 public-board runs of the 0.4.0 comparison (`netcheck`,
  `netcheck --ipc356`, `fill`, `dfm`), exit code, printed output and JSON report are identical to 0.4.0.
- The skill uses `--format agent` on every check command when the installed version has it (0.4.1 or later); it
  still asks for 0.3.2 or later.

## [0.4.0] — 2026-12-10

### Changed

- Faster on large boards, with the same results. `netcheck` on the two largest public boards: 330 s to 22 s
  (jetson-agx-thor-baseboard, 10 layers) and 534 s to 33 s (vme-wren, 12 layers); with `--ipc356` 290 s to 16 s
  and 498 s to 28 s; `dfm --pcb` 135 s to 77 s and 150 s to 55 s (three runs at a time on an 8 GB Mac). Exit code,
  printed output and JSON report are identical to 0.3.2 in all 95 runs (`netcheck`, `netcheck --ipc356`, `fill`,
  `dfm` on the 19 public boards that load and 20 export-option variants). The `.kicad_pcb` is parsed once per
  command instead of three times, by a reader that gives sexpdata's tree (the same on 16271 KiCad files) and leaves
  other syntax to sexpdata; BREAKOUT, PAD-PARTIAL, the copper connectivity and the clearance report no longer merge
  or measure whole pours where they do not need to. See `docs/public-boards.md` (*Speed*).

## [0.3.2] — 2026-12-09

### Added

- `netcheck` SHIFT: a copper, solder mask or paste layer moved against the board's pads. KiCad flashes every pad at
  the centre of its shape and every via at its position; on the 20 public boards all 91262 copper, 21986 mask and
  14605 paste flashes are within 0.001 mm of a pad centre or via. Each layer's flashes are paired with the board's
  pad centres (and vias, on copper and mask) within 1 mm, and the offset most flashes share is taken by a vote, so a
  row of fine-pitch pads does not outvote it; when half or more share one longer than 0.01 mm the layer fails. A
  layer with fewer than two flashes, or whose flashes share no offset, is not compared (NOTE). No SHIFT on the 18
  public boards with a schematic (129 layers: 72 copper, 35 mask, 22 paste), nor in five Gerber export options on four
  of them (186 layers). On the fault benchmark (12 public boards, 1754 mutants) every copper, mask and paste layer
  shift of 0.05 mm or more is caught (268); 75 of them, which change neither connectivity nor pad coverage, passed
  before, so MISSED drops from 100 to 25. No other verdict or finding changed.

### Changed

- `netcheck` can exit 1 on SHIFT. The summary line has a SHIFT count (or `not compared`); the JSON has `shifts`,
  `shift_compared` and `shift_notes`; the agent report lists SHIFT before the problems it causes. With `--ipc356`,
  SHIFT is not checked, and the output says so.
- `numpy` is a declared dependency (shapely already installed it).
- The skill asks for `pcb-guardrails` 0.3.2 or later (its SHIFT reading).

## [0.3.1] — 2026-12-09

### Added

- `assembly`: the BOM and the position (pick-and-place) file against the schematic's netlist and the `.kicad_pcb`.
  Position file: a fitted BOM part missing (CPL-MISSING), a reference the board does not have (CPL-EXTRA) or listed
  twice (CPL-DUP), a part more than 0.01 mm from its footprint (CPL-POS), at another angle (CPL-ROT, modulo 360,
  plus the part's `--rotation-offsets` entry) or on the other side (CPL-SIDE); a CSV with no stated unit written in
  inches (CPL-UNITS); every part moved by one offset (CPL-OFFSET). BOM: a fitted part missing or in a row marked
  DNP (BOM-MISSING), a DNP part in a row not marked DNP (BOM-DNP), a reference the schematic does not have or keeps
  out of the BOM (BOM-EXTRA), listed twice (BOM-DUP), a quantity other than the row's references (BOM-QTY), a value
  other than the schematic's (BOM-VALUE), a footprint other than the board's (BOM-FOOTPRINT, by name). Reads
  KiCad's position file (CSV, ASCII; mm or inches) and BOM (ranges such as `C501-C503`), and CSVs with JLCPCB's
  column names (Designator, Mid X, Mid Y, Layer, Rotation; Comment, Designator, Footprint). The frame is found from
  the rows: unit, page or drill / place origin, bottom X negated. Unreadable files, spreadsheets, and a file whose
  rows match the board in no frame are exit 2.
- Formats from `kicad-cli` 10.0.4's output and JLCPCB's help pages for BOM and pick-and-place files (last updated
  2026-09-09). On the 17 public boards with a schematic, KiCad's own files pass in every form tried (204 runs),
  except where they really differ from the design: an inch CSV (CPL-UNITS), a BOM grouped without DNP that marks
  fitted parts DNP (One-Air-Max 27, tinytapeout-demo 20), and three parts vme-wren's board marks DNP and its
  schematic does not. See `docs/public-boards.md`.
- The `netcheck` agent report lists the BOM and position file among what it did not check, with the command.
- Benchmark: position file and BOM faults (a row missing, a part moved 0.05 to 0.5 mm, turned 90 or 180 degrees or
  on the other side, the CSV written in inches; a BOM row missing, a fitted part marked DNP, a DNP part fitted,
  two values swapped, a footprint changed), drawn after the earlier faults from KiCad's default files. On the 12
  public boards they add 665 mutants; `assembly` catches all 665, each with the finding written for it. The 1089
  earlier mutants are drawn unchanged (100 MISSED, as before).

### Changed

- The skill asks for `pcb-guardrails` 0.3.1 or later (its assembly step).

## [0.3.0] — 2026-12-09

### Added

- `netcheck` MASK: every pad the `.kicad_pcb` gives a solder mask opening must be open (at least 99 %) in that
  side's mask file, over the opening KiCad plots for it: the pad's shape grown or shrunk by its mask margin (pad,
  else footprint, else board; in KiCad 8 files a margin of 0 means "not set"). Where the opening is larger than the
  pad, the pad itself must be open. A side's mask file missing while the other side's is there is a failure.
- `netcheck` PASTE: every pad with paste must have it over at least 90 % of its aperture (margin + size x ratio
  along each axis); a pad with copper and no paste must not have paste on more than 5 % of it; a side's paste file
  missing while the other side's is there is a failure. Pads whose footprint draws paste itself (windowpane paste)
  and pads near paste drawn on the board are not checked for extra paste.
- Openings worked out from KiCad's source (`pad.cpp`, `plot_board_layers.cpp`, commit `595568f`) and checked against
  `kicad-cli` 10.0.4's plots of a synthetic board with the cases the public boards lack, in KiCad 10 and KiCad 8
  format: within 0.005 to 0.007 mm. Margins set by custom rules (`.kicad_dru`), trapezoid pads, padstacks and custom
  pads whose shape cannot be read are checked at the pad's centre only.
- No MASK or PASTE on the 19 public KiCad boards that load (21982 mask openings, 14601 paste apertures, 7181 pad
  sides checked for extra paste), also with the export options `--no-x2`, `--disable-aperture-macros`,
  `--precision 5` and `--no-protel-ext` on four of them.
- `layers` lists the mask and paste files found.
- Benchmark: mask and paste faults (a side's file missing, both missing, shifted, top and bottom swapped, an opening
  or aperture missing, paste added to a pad without paste, the mask file used as paste), drawn after the earlier
  faults. On the 12 public boards they add 372 mutants, all passed by 0.2.4; MASK and PASTE catch 342. Missed: 11
  paste layers shifted by less than about a tenth of their narrowest aperture, and the 19 mutants with both files of
  a kind deleted (not compared, with a NOTE). The 717 earlier mutants are drawn unchanged (70 MISSED, as before).

### Changed

- `netcheck` can exit 1 on MASK and PASTE. The summary line has MASK and PASTE counts, or `not compared` when no
  layer of that kind was compared; each layer not compared (no such files in the folder, two files for one side, a
  file stating the other polarity) is a NOTE.
  JSON: `mask`, `paste`, `tech_compared`, `tech_notes`.
- `netcheck --format agent`: MASK and PASTE problems with their likely causes; a mask or paste layer not compared
  is listed under "not checked".
- With `--ipc356`, MASK and PASTE are not checked (they need the `.kicad_pcb` pads); the output says so.
- The skill asks for `pcb-guardrails` 0.3.0 or later (MASK and PASTE).

## [0.2.4] — 2026-12-04

### Added

- Fault-injection benchmark (`benchmarks/faults.py`): one fault per copy of a board's exported files (layer file
  missing or empty, pours missing, layer or drill shifted, holes missing, drill in the wrong unit, a short between
  neighbouring pads, a pad flash missing), counted as FAIL / NOT CHECKED / MISSED. Results on 12 of KiCad's demo
  boards in `docs/benchmark.md`; the synthetic run is a test.
- `netcheck` PAD-PARTIAL: an SMD pad less than 90 % covered by copper over its own shape shrunk to 80 % (rect,
  rounded rect, oval, circle, at the pad's angle; other shapes: a central circle of a quarter of the smaller side).
  A pad whose flash is missing while a track still ends on its centre passed (only the centre point was checked,
  so it was not NO-COPPER); the benchmark had missed 32 of 34 such mutants. No PAD-PARTIAL on any of the 15550 SMD
  pads of the 20 public KiCad boards. Pads read from the board now carry their shape and angle. Not checked with
  `--ipc356` (no pad sizes are read from the IPC file).
- `netcheck` DRILL: the drill files must have exactly the holes of the `.kicad_pcb` (vias, and the drills of all
  footprint pads, numbered or not, plated or not). A hole is found by its centre (within 0.01 mm); its size, a slot's
  length and direction, and its plating must then match within 0.005 mm (KiCad writes tool sizes rounded to 1 um in
  mm, 2.54 um in inch). Reported: a hole of another size or plating, a pad or mounting hole with no hole, and a hole the
  board does not have. A wrong tool size, an unplated hole made plated and a missing mounting hole passed before. No
  DRILL on the 13764 holes of the 20 public KiCad boards (10342 vias, 131 slots, 78 unplated holes, 54 pads with a
  drill offset). Not checked with `--ipc356`.
- Benchmark: drill faults inside the files (a tool 0.1 mm too large, a tool's plating swapped, a slot turned 90
  degrees, an unplated hole missing, a hole added), drawn after the earlier faults so those keep their samples. On
  the 12 public boards (717 mutants) 0.2.3 misses 220, 0.2.4 70; every fault inside the
  drill files is caught (245 of 245).

### Changed

- `netcheck` can exit 1 on PAD-PARTIAL and DRILL; the summary line and JSON have PAD-PARTIAL and DRILL counts /
  `pad_partial`, `drill_mismatch` lists and `drills_compared`.
- A drill file written as Gerber X2: the diameter of a slot at an angle is its width (was: the smaller side of its
  bounding box, too large).
- The skill asks for `pcb-guardrails` 0.2.4 or later (PAD-PARTIAL and DRILL close false passes of 0.2.3).

## [0.2.3] — 2026-11-28

### Added

- Claude Code plugin: `/plugin marketplace add Y-Watanabe11/pcb-guardrails`, then
  `/plugin install pcb-guardrails@pcb-guardrails`. It contains the skill; the command itself still comes from
  `pip install pcb-guardrails`.
- The skill is also in `.agents/skills/` for Codex. A test fails if the copies of the skill differ, or if the
  plugin version differs from the package version.

### Changed

- `netcheck`, `dfm`: a plated hole joins only the copper layers its drill file names (`TF.FileFunction,Plated,1,2,Blind`).
  Blind and buried vias were joined to every layer, so a net that a blind via does not complete passed. On a board
  with more than two copper layers, a drill file that states no layer span is exit 2 (was: through). A span past the
  copper layers found is exit 2: a board whose bottom copper file is missing is now exit 2, not OPEN.
- `netcheck`: a pad with no copper at its centre and two separate pieces of copper within 0.05 mm is exit 2 (one of
  them was picked).
- The skill first checks that `pcb-guardrails` is installed (0.2.3 or later) and asks the human to install it if
  not; without the tool, it reports that nothing was checked.

### Fixed

- The round hole of standard apertures (`%ADD10C,1X0.5*%`; for polygons after the rotation) was read as copper. A
  hole that does not fit strictly inside its aperture, the deprecated rectangular hole, and a draw with a holed
  aperture are exit 2.

## [0.2.2] — 2026-11-26

No code changes.

- Published on PyPI: `pip install pcb-guardrails`. Releases are uploaded by a GitHub Actions workflow with PyPI
  Trusted Publishing (no API token stored anywhere); a manual run uploads to TestPyPI instead.
- README links point to absolute GitHub URLs, so they also work on the PyPI page.
- Package metadata: project URLs (repository, issues, changelog, DOI) and classifiers.
- README: the example output at the top is real output on synthetic boards (it was illustrative), reproducible
  with `python examples/demo.py demo`; a test fails if the README and the tool's output differ.

## [0.2.1] — 2026-11-13

No code changes.

- Releases are archived on Zenodo, which gives each release a DOI; the author and ORCID iD come from
  `CITATION.cff`.
- README: how to cite.

## [0.2.0] — 2026-11-12

### Added

- `freeze record` / `freeze check`: SHA-256 and a semantic fingerprint of each frozen file; reports SAME,
  EQUIVALENT (rewritten, same content), CHANGED, MISSING, NEW.
- `wrongnet`: tracks and vias touching a pad of another net in the `.kicad_pcb`, with real pad shapes.
- `libcheck`: symbols and footprints must exist in the libraries on disk; symbol pins without a footprint pad.
- `dnp`: DNP decisions compared across `parts.csv`, schematic and board; `--exclusive` groups.
- `netcheck`: BREAKOUT (a plated hole only partly covered by copper on a layer), VIA-NO-HOLE (a via of the board
  with no drill hit), net ties, pins sharing one unconnected net, pads without a symbol pin (warning).
- `netcheck --format agent`: a report written for an AI agent, with verdict, evidence, likely causes, next step
  and rules; names from the design files are fenced.
- `netcheck --ipc356`: boards from any CAD tool, checked against their IPC-D-356 netlist (the board's nets). The
  origin is found from the drill files or given with `--ipc356-offset`.
- `dfm`: copper outside the board (off the board, or crossing the edge) is judged without a rules file;
  castellated holes are recognised and noted.
- Drill files: integer Excellon (digit format from the header), drill files written as Gerber X2.
- Validation on KiCad's 20 public demo boards (`docs/public-boards.md`) and a comparison with FabGate
  (`docs/comparison.md`).

### Changed

- `fill` without `--min` and `dfm` without `--rules` print `MEASURED ONLY — not judged`, not `PASS`; the JSON has
  `"judged": false`. Exit code 0.
- `fill --min` naming a layer that is not in the files: exit 2 (was ignored).
- `dfm`: a requested rule that cannot be judged (unknown name, missing file or `--pcb`), or a rules file with only
  null rules: exit 2 unless a rule already failed (was a pass). No copper layers: exit 2.
- `dfm` can exit 1 without `--rules` (copper outside the board). The old check (any layer with more than 0.01 mm²
  outside the outline, only with `--rules`) is gone.
- The board outline is the **centre line** of the profile strokes (was the inner side of the stroke). Board areas
  in `fill` and copper-to-edge / hole-to-edge in `dfm` grow by about half the stroke width; cut-outs are any closed
  loop inside the outline (was: larger than 1 mm²).
- `dfm`: the copper gap search reaches past the largest spacing rule.
- `netcheck`: `--netlist` and `--pcb` are needed unless `--ipc356` is given.

### Fixed

- Aperture macro parameters written in exponent form (`1e-05`) were rejected: exit 2 on boards with rounded
  rectangle pads.
- `netcheck`: bridged solder jumpers and other net-tie footprints were reported as SHORT; no-connect pins that
  KiCad places on one shared unconnected net were reported as SHORT.
- Windows: Gerber, drill and rules files were read in the locale's encoding, and a report written to a pipe in a
  code page such as cp932 crashed on « ». Files are read as UTF-8, and output is written as UTF-8 when the
  output's encoding is not. CI runs on Linux, macOS and Windows.

### Packaging

- License metadata as an SPDX expression (`MIT`); the source distribution includes the tests, docs, examples,
  `AGENTS.md` and this changelog.
- Author metadata (`Yuki Watanabe`) in `pyproject.toml` and `LICENSE`; `CITATION.cff` for GitHub's "Cite this
  repository".

## [0.1.0] — 2026-11-11

- `netcheck` (Gerber + drill connectivity against the KiCad schematic netlist), `fill`, `dfm`, `layers`.
- Rules for AI agents (`AGENTS.md`) and a Claude Code skill.
