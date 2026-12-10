---
name: pcb-guardrails
description: Check PCB fab files (Gerber + drill) against the schematic before they are uploaded or handed over. Use after the final Gerber export, before ordering, after any change to a schematic or board, or when asked whether a board is ready for fabrication.
---

# Checking fab files with pcb-guardrails

Run the checks on **the exact files that will be uploaded** (unzip the archive into a folder first). Do not
re-export to "make it pass" without saying so: the point is to check what the fab will receive.

## Steps

0. Check that the tool is installed: `pcb-guardrails --version` (0.3.2 or later). If the command is missing, ask
   the human to install it (`pip install pcb-guardrails`, Python 3.10 or later); do not install packages without
   their OK. Without the tool nothing was checked: say so, never report the board as passing.
1. Export the schematic netlist (KiCad):
   `kicad-cli sch export netlist --format kicadxml -o <tmp>/board.net.xml <board>.kicad_sch`
2. Classify the files: `pcb-guardrails layers <gerber-folder>` — confirm every copper layer, the outline and the
   drill file(s) are present, and for an assembled board the solder mask and paste files of each side.
   Files from other CAD tools may not say what they are (exit 2 naming them). Do not decide from a file name: ask
   the human, or read it from the CAD tool's own record of the export (Altium's `.EXTREP`, the export settings).
   Then, when `pcb-guardrails layers --help` lists `--layer`, pass each as `--layer FILE=FUNCTION` (an X2 file
   function such as `Copper,L2,Inr`, `Profile,NP`, `Plated,1,4,PTH`, `Other,drawing`) to every command below, and
   tell the human which files you named and where that came from. A drill file with integer coordinates and no
   number format stops the same way: take the integer and decimal digits from the CAD tool's drill export settings
   or ask the human, pass `--drill-format FILE=I:D` (when `--help` lists it), and say where it came from. Never try
   formats until one passes.
3. Connectivity: `pcb-guardrails netcheck <gerber-folder> --netlist <tmp>/board.net.xml --pcb <board>.kicad_pcb --format agent --json <tmp>/netcheck.json`
   — read the agent report, follow its "next" steps and RULES, and pass its problems to the human as listed.
   For a board from another CAD tool, use its IPC-D-356 netlist instead: `--ipc356 <board>.ipc` (no `--netlist` /
   `--pcb`). Tell the human that this compares with the board's nets, not the schematic's, and quote the offset
   and the notes the report prints. If it stops because the IPC-D-356 does not list every pad and via, ask the
   human to export the full IPC-D-356 netlist (every pad and via, not a test point report); never edit the file.
   From 0.4.1 every check command takes `--format agent` (`pcb-guardrails <command> --help` lists it): use it for
   the steps below when the installed version has it, and read those reports the same way.
4. Planes: `pcb-guardrails fill <gerber-folder> --min <plane layer>=<ratio>` for each layer that should be a
   pour (ask the human for the layers if the stack-up is not documented).
5. Manufacturing minimums: `pcb-guardrails dfm <gerber-folder> --pcb <board>.kicad_pcb --rules <rules.json>` —
   only with a rules file the human filled from the fab's current capabilities. Without one, report the
   measurements and say they were not judged. Copper outside the board (`EDGE` lines) fails with or without
   rules; pass a castellation `NOTE` to the human, since castellation must be ordered from the fab.
6. Design database (when the `.kicad_sch` / `.kicad_pcb` are available):
   `pcb-guardrails wrongnet <board>.kicad_pcb`, and when the project has a `parts.csv`:
   `pcb-guardrails dnp --parts parts.csv --sch <board>.kicad_sch --pcb <board>.kicad_pcb` and
   `pcb-guardrails libcheck --parts parts.csv --sch <board>.kicad_sch --kicad-share <dir> --global-tables <dir>`.
   Ask the human for `--exclusive` groups if alternatives are documented but not listed.
7. Design freeze (when the project has a freeze record): `pcb-guardrails freeze check <freeze.json>` after every
   tool run that could write files. Report EQUIVALENT files as rewritten (not as unchanged) and CHANGED files with
   their listed changes. Do not re-record (`freeze record --force`) to make it pass; that is the human's decision.
8. Assembly (when the board is to be assembled): check **the exact BOM and position (pick-and-place) files that
   will be uploaded**: `pcb-guardrails assembly --netlist <tmp>/board.net.xml --pcb <board>.kicad_pcb --cpl <pos file> --bom <bom csv> --json <tmp>/assembly.json`.
   If the command does not exist, the installed version is older than the assembly check: say the assembly files
   were not checked. Spreadsheets (`.xlsx`) are not read; ask for a CSV export of the same file.
   - CPL-ROT on many parts usually means the assembler's own rotations. Ask the human for the assembler's rotation
     table and pass it with `--rotation-offsets` (Ref or Footprint, and Offset); never write offsets from memory.
   - CPL-UNITS: the CSV is in inches and states no unit. Ask which unit the assembler reads before passing
     `--cpl-units in`; re-exporting in mm is the human's call.
   - CPL-OFFSET: every part is moved by one offset. Ask whether the assembler expects that origin, or whether the
     board moved after the export; pass `--cpl-offset` only on the human's word.
   - `--smd-only` only when the human says through-hole parts are not placed by the assembler.

Write outputs to a scratch/temporary folder, not into the project, unless asked.

## Reading the result

- Exit 0: PASS. Report the summary lines (pads, nets, OPEN/SHORT/NO-COPPER counts, smallest gaps).
- Exit 1: FAIL. Report every OPEN / SHORT / NO-COPPER / violation with its pads and coordinates. **Do not edit
  Gerbers or the board to fix it**; explain the likely cause and ask how to proceed.
- Exit 2: NOT CHECKED. Report the message verbatim. Never describe it as passing or "probably fine".
- `MASK not compared` or `PASTE not compared` in the summary, or a NOTE that a mask or paste layer was not
  compared (no such files in the folder, two files for one side, a polarity the tool does not read): say that this
  solder mask or paste was not checked.
- SHIFT FAIL: a whole layer file is moved against the board's pads (edited, merged or panelised after plotting, or
  plotted with another origin). Report the layer and the offset; do not move the file back yourself. `SHIFT not
  compared`, or a NOTE that a layer's position was not compared: say that this layer's position was not checked.
- `pads of parts not in the schematic` and `copper islands without pads` are warnings: list them and let the
  human decide. So are `assembly`'s CPL-DNP (a DNP part in the position file) and NO-FOOTPRINT warnings.
- `assembly` FAIL: report each problem with its reference. Do not edit the BOM or position file to make it pass;
  regenerate it from the design only if the human asks, and check the new file again.

## Never

- Never run a command that saves over a production `.kicad_pcb` (for example DRC with a save option) as part of
  checking; use a copy.
- Never change fab rules values from memory; they come from the fab's page via the human.
