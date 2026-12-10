# Validation on public KiCad boards

Date: 2026-11-12. KiCad 10.0.4 (macOS). Boards: the 20 demo projects in KiCad's source tree
(`demos/`, gitlab.com/kicad/code/kicad, commit `595568f`, 2026-11-11). Nothing from them is stored in this
repository; the run used copies in a scratch folder.

## Re-check with 0.2.3 (2026-11-28)

0.2.3 changed how plated holes join layers (only the layer span the drill file names) and how standard apertures
with a hole are read. The same 20 boards (commit `595568f`, KiCad 10.0.4) were exported again from fresh copies,
and both 0.2.2 and 0.2.3 (each installed from PyPI) ran on the same files.

| Run | Result |
|---|---|
| `netcheck` (schematic), `netcheck --ipc356` (with and without `--pcb`), `fill`, `dfm --pcb`: 96 runs | exit code and JSON report identical between 0.2.2 and 0.2.3 in every run |
| export options on CM5_MINIMA_3 (6 layers) and video (4 layers): no X2 / no macros / 5 digits, inch + routed slots + separate PTH/NPTH, three integer zero formats, Gerber X2 drill, minimal header | identical: PASS, minimal header exit 2 (plating unknown) |
| exit codes against this record | unchanged: royalblue 54 OPEN and 183 undrillable vias, tiny_tapeout 1 OPEN 2 SHORT, openair GND OPEN and the F2 SHORT (IPC mode with `--pcb`: F2 and the Q1 / Q2 drain tabs), unrouted multichannel 61 OPEN, microwave exit 2 in IPC mode, constraints does not load, the rest PASS |

No board uses a blind or buried drill span: KiCad wrote one drill file spanning all layers for each. The 183 vias
of royalblue54L_feather are typed `blind` but span F.Cu to B.Cu, so KiCad writes them into that file too. No
board uses an aperture with a hole. The new code paths are covered by the synthetic tests
(`tests/test_drill_spans.py`, `tests/test_aperture_holes.py`) and by drill files KiCad 10.0.4 wrote for a
synthetic four-layer board with a blind and a buried via. `wrongnet`, `dnp` and `libcheck` were not re-run: their
code did not change.

## Method

1. Copy each demo project; export Gerbers (`--check-zones`), Excellon drill and the KiCad XML netlist with
   `kicad-cli`.
2. Run `netcheck`, `fill`, `dfm`, `wrongnet`, `dnp` (schematic vs board) and `libcheck` (schematic, KiCad's stock
   libraries plus the project tables).
3. For three boards (2, 2 and 6 copper layers), export again with every Gerber / drill option KiCad offers and run
   `netcheck` on each folder.
4. Every FAIL and every exit 2 was traced to its cause. Where KiCad can judge the same thing, its DRC with schematic
   parity (`kicad-cli pcb drc --schematic-parity --refill-zones`) was run on the copy and compared.
5. The schematic reader was compared with KiCad's own netlist (references and library ids of every part).

## Tool defects found and fixed

| Found on | Defect | Fix (with a test that fails on the old code) |
|---|---|---|
| multichannel, vme-wren | KiCad's `RoundRect` aperture macro gets parameters like `0.000010`; they were substituted as `1e-05`, which the expression check rejected: **exit 2 on any board with rounded-rectangle pads** | parameters substituted in fixed-point notation |
| vme-wren, jetson | schematic reader took every `instances` path of a symbol, including paths left over from removed sheets: wrong or duplicate references (350 parts on one board) | hierarchy walked from the root; a symbol takes the reference recorded for its own sheet path (KiCad 6 `symbol_instances` too). Now identical to KiCad's netlist on all 18 boards with schematics |
| complex_hierarchy, royalblue | `wrongnet` stopped on pads with a drill offset | offset applied to the copper, not the hole; checked against KiCad's Gerber copper for 54 offset pads at 0/90/180/270 degrees |
| jetson | `wrongnet` stopped on a custom pad with an arc primitive | `gr_arc` (start / mid / end) supported |
| royalblue | a footprint file with an extra bracket crashed `libcheck` | every S-expression read goes through one reader; unreadable files are exit 2 |
| openair, tiny_tapeout, royalblue | bridged solder jumpers (`net_tie_pad_groups`) reported as SHORT; `wrongnet` mis-read groups written `"1, 2"` | net ties honoured in `netcheck` (listed as NET-TIE) and parsed with spaces |
| vme-wren | two no-connect pins KiCad puts on **one** `unconnected-(...)` net (a regulator's PHASE pins) reported as SHORT | pins sharing one unconnected net may share copper; a pin with no net still must sit alone |
| openair | a footprint pad with no symbol pin (a MOSFET's drain tab) treated as a no-connect pin | pin lists read from the netlist's `<libparts>`; such a pad is a warning naming the net its copper joins (a pad alone is not reported) |
| tiny_tapeout | `dnp` ignored board-only footprints that the schematic also has | board-only footprints count when the design names them |
| fault matrix (complex_hierarchy, cm5_minima) | a whole layer shifted 0.5 mm passed: the shift keeps the layer's own connectivity and large through-hole pads still touch their holes | `netcheck` BREAKOUT: a plated hole only partly covered by copper on a layer (castellated holes on the outline excepted) |
| fault matrix (cm5_minima) | a missing drill hit of one of 279 GND stitching vias passed: connectivity unchanged | `netcheck` VIA-NO-HOLE: every via of the `.kicad_pcb` must have a plated hole in the drill files |

BREAKOUT and VIA-NO-HOLE report nothing on any of the 20 public boards or the two private boards.

## Board edge

`dfm` used to fail any layer with more than 0.01 mm² of copper outside the outline (whenever `--rules` was given).
That failed 7 of the 20 boards, and it measured from the wrong line: the outline polygon was the **inner side** of
the Edge.Cuts stroke, not its centre line. The copper "outside" was:

| Board | Copper beyond the inner side of the stroke | Stroke width | What it is |
|---|---|---|---|
| interf_u, sonde xilinx, stickhub, video, nfc_antenna | 0.025–0.09 mm, pours along the edge | 0.05–0.2 mm | pours ending on the centre line (within 0.5 µm): at the edge, not past it |
| royalblue54L_feather | 28 pads × 8 layers, 0.9 mm | 0.1 mm | castellated header: 1.0 mm plated holes centred on the edge, `(castellated_pads yes)` in the board setup |
| multichannel (unrouted) | up to 72 mm | 0.05 mm | parts not yet placed on the board |

Now the edge is the centre line (see the README, *Board edge*), and copper beyond it is sorted: off the board
entirely, crossing the edge, or around a plated hole the edge cuts (castellated, noted only). The first two fail
with or without rules; touching the edge is left to the fab's `min_copper_to_edge_mm`.

Result on the 20 boards: `dfm` fails only multichannel (unrouted), with copper entirely off the board on F.Cu and
B.Cu; royalblue gets the castellation note (28 holes); the pour boards measure 0.0005 mm copper-to-edge. Building the
outline from centre lines showed that CAD tools leave gaps where an arc meets a line (0.04 µm on cm5_minima, 3.5 µm
on nfc_antenna); end points closer than half the stroke width are now joined. `fill` and `netcheck` exit codes are
unchanged on all boards.

## Drill / Gerber formats (step 3)

| Export option | Before | After |
|---|---|---|
| no X2, no aperture macros, 5-digit precision | pass | pass |
| drill in inch, routed slots, separate PTH/NPTH files | pass | pass |
| integer Excellon: suppress leading / trailing zeros, keep zeros | exit 2 | pass (digit format from KiCad's `FORMAT={3:3/...}` comment or a `METRIC,TZ,000.000` header; holes identical to the decimal export within the format's 1 um resolution) |
| drill files written as Gerber X2 | exit 2 (no drill file found) | pass (`TF.FileFunction,Plated|NonPlated,...,Drill|Rout|Mixed`) |
| Excellon "minimal header" | exit 2 | exit 2, by design: a mixed file without plating attributes cannot say which holes are plated |

## Board findings (tool correct)

| Board | Finding | Confirmed by |
|---|---|---|
| royalblue54L_feather | `netcheck` OPEN on 30+ nets: all 183 vias are `blind` with `(drill 0.00001)`, which KiCad exports as `T1C0.000`. Nothing would be drilled, so the vias join no layers in the fab files. KiCad's DRC flags the drill size ("hole size out of range", blocking) but reports 0 unconnected items: it sees the vias as connections. | drill file content; KiCad DRC hole-size violation; `netcheck` now prints the count of plated holes below 0.01 mm |
| openair-max | GND OPEN at I2C3 pad 6: the schematic puts the pin on GND, the board leaves the pad unconnected | KiCad parity: `net_conflict` |
| openair-max | SHORT across F2: the "PCB fuse" footprint draws a copper line from pad to pad without declaring a net tie | footprint content (a trace fuse; intended, but undeclared) |
| openair-max | Battery1, Solarpower1: DNP in the schematic, fitted on the board | KiCad parity: `footprint_symbol_mismatch` (DNP) |
| tiny_tapeout | OPEN `Net-(C3-Pad1)` at J15; tracks of `out7` and `GND` on the placeholder pads J16 / J18 | KiCad DRC: 1 unconnected item, 3 `shorting_items` |
| vme-wren | Cage3, J1, J13: fitted in the schematic, DNP on the board | file content |
| several | `libcheck`: footprints renamed or removed in KiCad 10's libraries (DSUB, tantalum "HandSolder", a SOIC-8 variant); project libraries missing from the project tables | library folders on disk |
| sonde xilinx | `libcheck` warning: the units of U1 / U2 use four different symbol ids (a schematic converted from KiCad 5) | file content |
| multichannel (unrouted) | OPEN on the unrouted copy, PASS on the routed one | expected |

Not checked: `constraints` (written by a newer KiCad than 10.0.4; the board did not load) and `microwave` (no
schematic). The largest boards took 92 s (jetson, 10 layers, 4771 pads) and 106 s (vme-wren, 12 layers, 6875 pads)
for `netcheck`.

## DRILL: the drill files against the board's holes (2026-11-29)

`netcheck` DRILL compares every hole of the `.kicad_pcb` (vias and the drills of all footprint pads) with the drill
files. On the 20 boards as exported (default Excellon), 13764 holes (10342 vias, 3214 round plated pad holes, 130
plated and 1 unplated slot, 77 unplated round holes) were all found with their size, slot length and direction, and
plating: no DRILL on any board. On CM5_MINIMA_3 and video, every drill export option of step 3 (inch, leading or
trailing zeros suppressed, separate PTH / NPTH files, routed slots, Gerber X2 drill files) gives the same result; the
minimal header is exit 2 as before (no plating stated).

Found on the way: 54 pads (complex_hierarchy, RoyalBlue54L-Feather) have a drill offset, `(drill 0.75 (offset 0
0.4))`. A first version placed the hole at the pad position plus the offset and reported all 54 as missing; the drill
files have every one of these holes at the pad position. KiCad's offset moves the pad's copper, not the hole.

## MASK and PASTE: mask and paste files against the board's pads (2026-12-09)

`netcheck` MASK and PASTE compare the solder mask and paste files with the openings KiCad plots for each pad (the
pad's shape grown or shrunk by its margins, worked out from KiCad's source: `pcbnew/pad.cpp` and
`pcbnew/plot_board_layers.cpp` at commit `595568f`). The 19 boards that load were exported again with their mask
and paste layers (`--check-zones`, default options).

| | Compared | Reported |
|---|---|---|
| mask openings | 21982 (rect 7465, rounded rect 6264, circle 6428, oval 1754, custom 71) | 0 |
| paste apertures | 14601 (rect 6698, rounded rect 5960, circle 1723, oval 102, custom 118) | 0 |
| pad sides with copper and no paste, checked for paste | 7181 (692 more skipped: their footprint draws paste itself) | 0 |

Of 19069 pads, 979 have a mask margin above 0 and 258 a paste margin below 0 (13 of these apertures shrink to
nothing, and none is expected). The least open probe was 99.98 % open. No board uses a negative mask margin, a
trapezoid pad or a padstack; the custom rules files of jetson-agx-thor-baseboard and vme-wren set no mask or paste
margin. On CM5_MINIMA_3, video, StickHub and jetson-agx-thor-baseboard the same holds for the export options
`--no-x2`, `--disable-aperture-macros`, `--precision 5`, `--no-protel-ext` and `--no-x2 --no-protel-ext`: all four
mask and paste files are found and compared, nothing is reported.

The public boards lack the harder cases, so a synthetic board was written for them (in a scratch folder; the
equivalent test boards are in `tests/test_mask_paste.py`): negative mask and paste margins set on the pad, the
footprint and the board, paste ratios, rect / rounded rect / oval / circle / custom / trapezoid pads, a margin
larger than the pad, a pad with paste and no copper, pads on the back. It was saved as a KiCad 10 file (version
20250907) and as a KiCad 8 file (20240108, where a margin of 0 means "not set") and plotted with `kicad-cli` 10.0.4.
Every probe lies inside the opening KiCad plotted (at least 99.98 % covered), and where the opening is smaller than
the pad, within 0.005 to 0.007 mm of its edge (the probe is shrunk by 0.005 mm). The trapezoid is checked only at
its centre; the opening shrunk to nothing is absent from KiCad's file too.

Found on the way: on jetson-agx-thor-baseboard, the footprints of a connector (J18) and of five ICs (U5, U14, U21,
U30, U78) draw their paste as shapes of their own, and their pads have no paste layer. Checked for paste that should
not be there, 640 of these pads would be reported. Pads of a footprint that draws paste are therefore not checked for
extra paste.

## Assembly: BOM and position files (2026-12-09)

`assembly` compares a BOM and a position (pick-and-place) file with the schematic's netlist and the board. The 17
boards with a schematic (the scratch folder was rebuilt from the same archive, commit `595568f`) were exported with
`kicad-cli` 10.0.4 in eight position-file forms and four BOM forms, and every file was checked: 204 runs. In the
default files, 3713 position rows and 3592 BOM references were compared; every row lies on its footprint (to
0.01 mm and 0.01 degree) in the frame KiCad describes: PosX = x, PosY = -y, Rot the footprint's stored angle.

| Files | Result |
|---|---|
| position CSV in mm; ASCII in mm and in inches; with the drill / place origin; bottom X negated; SMD only (checked with `--smd-only`); DNP left out | pass on all 17, except vme-wren with DNP left out (below) |
| position CSV in inches, `kicad-cli`'s default unit (a CSV does not state its unit) | CPL-UNITS on all 17: intended |
| BOM: default (one row per reference); grouped by value, footprint and DNP; DNP left out | pass on all 17 |
| BOM grouped by value and footprint only | BOM-MISSING on One-Air-Max (27 parts) and tinytapeout-demo (20): fitted parts in rows KiCad marks DNP because another part of the row is DNP. Counted again from the netlist: 27 and 20 |

The frame (unit, origin, bottom X) is found by putting the rows on their footprints, so the origin needs no option:
the drill / place origin was found on all 9 boards that set one, and the negated bottom X on all 11 boards with
bottom parts.

Found on the way:

- vme-wren, DNP left out: Cage3, J1 and J13 are missing (CPL-MISSING). The board marks them DNP and the schematic
  does not; `dnp` reports the same three. A real difference in the demo, so the report now says when the board
  alone marks a missing part DNP.
- One-Air-Max: with DNP left out, Battery1 and Solarpower1 stay in the position file (CPL-DNP warnings): DNP in
  the schematic, fitted on the board (`dnp` agrees).
- One-Air-Max has 6 footprints with an empty reference. KiCad writes `""` in the CSV and blank columns in the
  ASCII form, where the package name was read as the reference (6 CPL-EXTRA). Fixed: a line with an empty
  reference column is skipped in both.
- On 9 boards (2060 parts) the schematic names footprints from KiCad's libraries (`Resistor_SMD:...`) and the board
  from a project library (`footprints:...`, `wren:...`) with the same footprint name. BOM footprints are therefore
  compared by name; the library nickname means nothing to an assembler.

Not covered by the public boards: no board defines KiCad 10 variants (the netlist of the variant being built must
be given), and JLCPCB-style files (Designator, Mid X, Mid Y, Layer, Rotation; Comment, Designator, Footprint) were
checked only on synthetic boards (`tests/test_assembly.py`), as no exporter for them was run.

## SHIFT: layer positions against the board's pads (2026-12-09)

`netcheck` SHIFT pairs the flashes of each copper, mask and paste layer with the board's pad centres (and vias, on
copper and mask) and takes the offset most flashes share. It rests on KiCad flashing every pad at the centre of its
shape and every via at its position. On the 20 boards as exported (default options):

| Layers | Flashes | Within 0.001 mm of a pad centre or via |
|---|---|---|
| copper | 91262 | all |
| solder mask | 21986 | all |
| paste | 14605 | all |

437 copper flashes are on the centre of a pad with a drill offset, not on the pad's position: SHIFT uses the centre.
On inner layers KiCad writes no pad names (`TO.P`), so flashes are paired by position only, on every layer.

| Run | Layers judged | SHIFT | Not compared |
|---|---|---|---|
| the 18 boards with a schematic, default export | 129 (72 copper, 35 mask, 22 paste) | 0 | 0 |
| CM5_MINIMA_3, video, StickHub, jetson-agx-thor-baseboard with `--no-x2`, `--disable-aperture-macros`, `--precision 5`, `--no-protel-ext`, `--no-x2 --no-protel-ext` (20 runs) | 186 | 0 | 4 |

The four layers not compared are StickHub's mask and paste with `--disable-aperture-macros`: KiCad then plots its
rounded-rectangle pads as regions, which leaves one flash in each mask file and none in the paste files (a NOTE
says so). On the other three boards that option leaves enough flashes. The other findings of `netcheck` are as
recorded above (One-Air-Max, RoyalBlue54L-Feather, multichannel_mixer-unrouted and tinytapeout-demo fail for their
known reasons). SHIFT took 1.1 s on jetson-agx-thor-baseboard and 1.3 s on vme-wren (about 44000 flashes each).

Tool defect found and fixed: the first version of the vote put the edge of a vote cell at offset 0. On
CM5_MINIMA_3's bottom paste, 200 apertures of two 0.4 mm pitch connectors sit exactly on their pads, but rounding
noise of about 1e-14 mm put their offset 0 on both sides of that edge, and the offset of one pitch, shared by 196 of
the 269 apertures (each also lies 0.4 mm from its neighbour's pad), won the vote: a false SHIFT of 0.4 mm. Cells
are now centred on multiples of 0.01 mm and each is counted with its eight neighbours, so the true offset gets every
vote a pitch offset gets and more. `tests/test_registration.py` reproduces the case.

## Remaining conservative simplifications

- `wrongnet` takes chamfered corners and trapezoids as full rectangles: it may over-report contact on those pads,
  never miss it (3 of 54 offset pads on royalblue differ from the Gerber by exactly their chamfered corners).

## IPC-D-356 (`netcheck --ipc356`)

Each board was also exported as IPC-D-356 with `kicad-cli pcb export ipcd356` (KiCad 10.0.4) and checked with
`--ipc356` in place of the KiCad netlist, on the same Gerbers and drill files.

| | |
|---|---|
| origin | KiCad writes the IPC file relative to the drill / place origin; the offset was found on all 18 boards with plated holes, with every plated hole of the IPC file on a drill hit (2 to 4896 holes), e.g. (83.500, -138.001) mm on complex_hierarchy |
| exit codes | identical to the KiCad mode on all 18 boards that have both (royalblue 54 OPEN and 183 undrillable vias, tiny_tapeout 1 OPEN 2 SHORT, unrouted multichannel 61 OPEN, the rest PASS) |
| openair-max | KiCad mode: GND OPEN (schematic and board disagree) and the F2 trace-fuse SHORT. IPC mode: no OPEN (the board's own nets are used, so the disagreement is invisible) and two SHORTs: F2, and the drain tabs of Q1 / Q2, whose pad 9 has no symbol pin and gets an unconnected net of its own in the IPC file |
| microwave | exit 2: no plated holes to align on (an all-SMD board); `--ipc356-offset` is needed |
| time | the same as the KiCad mode (jetson 308 s, vme-wren 489 s on a loaded machine) |

Defects found on the way and fixed, each with a test:

| Found on | Defect | Fix |
|---|---|---|
| ecc83-pp_v2, multichannel | alignment failed (25 of 34 holes): a slot's drill-file position is where the router starts, not its centre | holes aligned on their centres |
| jetson | SHORT between 7 copies of U30 pad 57: KiCad gives each copy of an unconnected, repeated pad number (a thermal pad and its vias) its own net, and the footprint's copper joins them | a SHORT made only of copies of one pad name is a warning |

The name limits of the format are visible on these boards: up to 1345 net names per board fill the 14-character
field (KiCad 10.0.4 keeps the last 14 characters), and references are cut to 6 (21 pad names on kit-dev-coldfire
repeat with different nets and are kept apart as `REF#n`). Two separately routed nets cut to one name would show
as an extra OPEN; none appeared, since every OPEN / SHORT count matches the KiCad mode except where explained. A short
between two such nets would be invisible in this mode.

## Speed (2026-12-10)

The next release makes `netcheck` and `dfm` faster on large boards without changing what they report. The 19 boards
that load were exported again (as in *Method*, KiCad 10.0.4, plus IPC-D-356), with the 20 export-option variants of
CM5_MINIMA_3, StickHub, video and jetson-agx-thor-baseboard (step 3). 0.3.2 and the new code ran `netcheck`,
`netcheck --ipc356`, `fill` and `dfm --pcb` on them: 95 runs each. Exit code, printed output and JSON report are
identical in every run.

Times with three runs at a time on an 8 GB Mac (Python 3.12.9, shapely 2.1.2, GEOS 3.13.1):

| Board | Command | 0.3.2 | Now |
|---|---|---|---|
| jetson-agx-thor-baseboard (10 layers, 85 MB `.kicad_pcb`) | `netcheck` | 330 s | 22 s |
| | `netcheck --ipc356` | 290 s | 16 s |
| | `dfm --pcb` | 135 s | 77 s |
| vme-wren (12 layers) | `netcheck` | 534 s | 33 s |
| | `netcheck --ipc356` | 498 s | 28 s |
| | `dfm --pcb` | 150 s | 55 s |
| the other 16 boards with a schematic | `netcheck` | 0.2 to 28 s | 0.1 to 4.4 s |

`fill` is unchanged (13 and 18 s on the two large boards). Run alone, `netcheck` on jetson took 287 s and 20 s. Peak
memory stays near 1 GB on the two large boards (`netcheck` on jetson 1027 MB and 842 MB, on vme-wren 634 MB and
732 MB).

Where 0.3.2 spent the time on jetson (profiled): about half in BREAKOUT, which merged every pour touching a hole
before measuring how much of the hole it covers; about a quarter parsing the `.kicad_pcb` three times with sexpdata.
The rest: each copper item tested against its neighbours one call at a time, a small track against a whole
unprepared pour; through-hole pads searching every hole for their own; the clearance report measuring the exact
distance of every nearby pair. What changed:

- the board is parsed once per command, by a reader that gives sexpdata's tree and leaves any other syntax (comments,
  brackets, quote marks, escapes in symbols, `nil` and `t`) to sexpdata. On 16271 KiCad files (the demo projects and
  KiCad 10.0.4's symbol, footprint and template libraries) it gives the same tree with the same node types as
  sexpdata, and is 2.6 times faster;
- touching copper is found with one query per layer, each pair tested on the prepared larger shape; a hole inside
  one piece of copper is counted as covered without merging anything, and partly covered holes and pads merge only
  the copper cut to the hole or pad;
- a through-hole pad finds its hole in a search tree;
- the clearance report measures the exact distance only for pairs that can still change its result, and finds the
  nearby pairs without buffering a whole pour when the box around it settles them.

`tests/test_fast_paths.py` compares each of these with the way it replaced, on random copper (pours with antipads,
tracks, pads, through and blind holes), and fails when a fault is put into the new code (a too strict distance
filter, a touching hole counted as covered, pairs tested one way only, the box check removed).

Tool defect found and fixed on the way: a first version kept the prepared shapes for the rest of the run. `dfm`,
which keeps the copper while it measures, grew past 1.1 GB on jetson and was killed (exit 137, no report); the
comparison with 0.3.2 showed the missing report. Prepared shapes are now dropped after each step.
