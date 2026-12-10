# Fab files from CAD tools other than KiCad

Date: 2026-12-11. Code: the unreleased changes after 0.4.1 (see `CHANGELOG.md`). Nothing from these designs is
stored in this repository; the runs used copies in a scratch folder.

## What was run

Fifteen public fab packages from nine CAD tools: the Gerber, drill and (where the project publishes one) IPC-D-356
files exactly as the projects committed them.

| Set | CAD tool (as the files say) | Source (GitHub repository, folder) | Copper |
|---|---|---|---|
| allegro-netduino3 | Cadence Allegro 16.6 | WildernessLabs/Netduino_Hardware, `N3/Netduino3_16Dec16_0800_FAB` | 4 |
| allegro-opencellular | Cadence Allegro 16.6 | Telecominfraproject/OpenCellular, `electronics/breakout/gerbers` | 4 |
| altium-mojo | Altium Designer | blues/note-hardware, Mojo | 2 |
| altium-northstar | Altium Designer | leapmotion/ProjectNorthStar, `Electronics/Hardware/Display` | 4 |
| altium-openlifu | Altium Designer 24.3.1 | OpenwaterHealth/openlifu-electrical, `Transmit Module (710-00003)/Gerber` | 8 |
| diptrace-fence | DipTrace 3.0 | sammcj/fence_rcd_serial | 2 |
| eagle-legacy-esp8266 | EAGLE (CAM processor, legacy extensions) | OLIMEX/ESP8266, `ESP8266-EVB_Rev_A1-GERBER-files` | 2 |
| eagle9-maxm10s | EAGLE 9.6.2 | sparkfun/SparkFun_u-blox_MAX-M10S, `Hardware` | 2 |
| easyeda-pro-simplefoc | EasyEDA Pro 3.2 | simplefoc/Arduino-SimpleFOCShield, `Gerber` | 4 |
| easyeda-std-gamma | EasyEDA 6.5 | OpenGammaProject/Open-Gamma-Detector, `hardware/Gerber_PCB` | 4 |
| gerbonara-pads | PADS 9.2 | jaseg/gerbonara, `tests/resources/pads` | 4 |
| gerbonara-pcb-rnd | pcb-rnd 2.3.2 | jaseg/gerbonara, `tests/resources/pcb-rnd` | 2 |
| gerbonara-siemens | Siemens (Mentor) | jaseg/gerbonara, `tests/resources/siemens` | 12 |
| horizon-usbkvm | Horizon EDA | carrotIndustries/usbkvm, `hw/usbkvm-pro/output/gerber` | 4 |
| librepcb | LibrePCB 0.1.2 | LibrePCB/LibrePCB, unit-test data (Gerber export and `BoardD356NetlistExportTest`) | 2 |

Each set was run with `layers`, `fill` and, where an IPC-D-356 file exists, `netcheck --ipc356`: first as found, then
with the `--layer` values that the tool's own records support. Where a tool keeps no such record, the values were
taken from the file names the designers gave (Allegro film names, PADS, Siemens); that is good enough to exercise
the readers, not a way to check a real board.

| Set | `--layer` given, and where it came from |
|---|---|
| altium-openlifu | `*.GM1=Profile,NP` (`.EXTREP`: `.GM1` "M1 Board Outline", `.GKO` "Keep-Out Layer"); `*.TXT=MixedPlating,1,8` (`.DRR`: "Layer Pair : Top Layer to Bottom Layer") |
| altium-northstar | `*.TXT=MixedPlating,1,4` (`.DRR`: "Layer Pair : L1-TOP to L4-BOT") |
| easyeda-std-gamma, easyeda-pro-simplefoc | `*.GDL=Other,document`, `*.GDD=Other,drill drawing` (each file's `G04 Layer: DocumentLayer` / `DrillDrawingLayer`); `Drill_*.DRL=MixedPlating,1,4` (`;Layer: PTH_Through`) |
| gerbonara-pcb-rnd | `*.asb`, `*.ast`, `*.fab` as `Other` (each file's `G04 Title: ..., bot_assy` / `top_assy` / `fab`) |
| allegro-*, gerbonara-pads, gerbonara-siemens | every copper, outline, legend, mask and paste file, from its name |
| allegro-* | `*-1-4.drl=MixedPlating,1,4` (the drill file's own `;FILE  : ...-1-4.drl for  ... layers TOP and BOTTOM`) |
| diptrace-fence | `Through.drl=Plated,1,2,PTH` (the board's own IPC-D-356 marks all 9 holes `P`; the drill file has 9 hits) |

Two drill files state no number format, so `netcheck` was also given `--drill-format`:

| Set | `--drill-format` given, and where it came from |
|---|---|
| diptrace-fence | `Through.drl=2:4`: `Through_mach_2_3.drl`, the same export as decimal G-code, writes the first hole `X0.375 Y0.0875` where `Through.drl` has `X+003750Y+000875` |
| allegro-opencellular | `OC_*.drl=2:5`: stated nowhere (the folder has no `nc_param.txt`). The file says `INCH,TZ`, so only the decimal digits matter; of 3, 4, 5 and 6, only 5 puts the IPC-D-356's plated holes on drill hits (270 of 270; the others 1 of 270, exit 2). A measurement, not a record of the export |

## Results

| Set | Found without `--layer` | With `--layer` | `fill` | `netcheck --ipc356` |
|---|---|---|---|---|
| altium-mojo | 2 layers (Layer_Physical_Order) | — | 0 | **0** |
| altium-northstar | 4 layers (Layer_Physical_Order); exit 2: the two planes are negative images | same | 2 | 2: the planes |
| altium-openlifu | 8 layers (Layer_Physical_Order); exit 2: two possible outlines | 8 layers | 0 | **1**: the drill file is on another origin than the Gerbers (below) |
| diptrace-fence | 2 layers (X2) | — | 0 | **0** with `--drill-format` and the plating; 2 without |
| eagle9-maxm10s | 2 layers (extensions) | — | 0 | (no IPC file) the drill file says nothing about plating |
| easyeda-std-gamma, -pro | 4 layers (extensions); exit 2: `.GDL` / `.GDD` not known | 4 layers | 0 | (no IPC file) |
| horizon-usbkvm | 4 layers (extensions, `.g2l` / `.g3l`) | — | 0 | (no IPC file) one drill file, plated and not, unmarked |
| librepcb | 2 layers (X2) | — | 0 | **1**: OPEN 3, pads with no trace in LibrePCB's test data (below) |
| gerbonara-pcb-rnd | 2 layers; exit 2: `.asb` / `.ast` / `.fab` not known | 2 layers | 0 | (no IPC file) |
| allegro-netduino3 | exit 2: no file says what it is | 4 layers | 0 | 2: the route file `.rou` (7 oval slots) is not read |
| allegro-opencellular | exit 2: no file says what it is | 4 layers | 2: no outline file | **1** with `--drill-format`: SHORT 2, the shield of J113 (below); 2 without |
| gerbonara-pads | exit 2: no file says what it is | 4 layers | 2: no outline file in the set | (no IPC file, no drill file in the set) |
| gerbonara-siemens | exit 2: no file says what it is | 12 layers | 2: no outline file in the set | (no IPC file) |
| eagle-legacy-esp8266 | exit 2: no file says what it is | not tried | — | — |

Five of the seven designs with an IPC-D-356 file now get a full `netcheck`; the other two stop (exit 2) and say why.
What the three that do not pass show:

- **altium-openlifu (exit 1).** The drill file and the IPC-D-356 share one origin: all 572 plated records sit on a
  drill hit with no offset. The Gerbers are on another, (85.258, 68.652) mm away: every flash of the copper layers
  has a record once the IPC file is moved by that much. As published, the holes do not land on the copper, so the
  pads have no hole under them (NO-COPPER 1285) and the IPC file appears to list none of the flashes (a warning).
  The drill file is read correctly: its tool counts are those of the project's `.DRR` report (557, 7, 4, 4, 1, 1).
  Whether a fab would line the files up by hand is outside what the files say.
- **allegro-opencellular (exit 1).** J113's shield tabs: SH1 and SH2 are two `N/C` records on one oval pad (the same
  for SH3 and SH4). A pin with no net must sit alone on its copper, the rule KiCad mode applies to no-connect pins,
  so each pair is a SHORT. Two records of one connector's shield on one pad are not a fault; that is a human's call.
- **librepcb (exit 1).** D2.2, D2.6, D2.7, D1.8 and BOARD.P3 each sit alone on their copper, with no trace to the
  rest of their net, in LibrePCB's unit-test board. Reading the drill files can only join copper, not cut it.

## Drill files from other tools

| Set | What the drill file needed | Holes | Checked against |
|---|---|---|---|
| altium-mojo | coordinates left out (`Y0041`: only the one that changed) | 36 (32 plated) | 32 of 32 plated IPC records on a drill hit |
| altium-openlifu | coordinates left out (`X0195059`) | 574 (572 plated) | the `.DRR` count of each tool; 572 of 572 plated IPC records on a hit |
| librepcb | arcs in routs (`G03X-21.0Y18.438026A1.571104`, XNC 3.13-3.14), a rout as one hole | 45 (28 plated) | 24 of 24 plated IPC records on a hole; the rest are extra holes of multi-hole pads, inside those pads |
| diptrace-fence | `--drill-format`, plating with `--layer` | 9 | 9 of 9 plated IPC records on a hit |
| allegro-opencellular | `--drill-format`; plating from `;T01 Holesize ... PLATED` | 288 (272 plated) | the `Quantity` of each of the 14 tools; 270 of 270 plated IPC records on a hit |
| allegro-netduino3 | no `M48`: tools only as `;   Holesize` lines, in order, `M00` between them; `R` repeat codes; the format and unit from `nc_param.txt` | 460 (457 plated) | the `Quantity` of each of the 6 tools (333 includes 26 holes from `R` codes); 457 of 464 plated IPC records on a hit, the other 7 are the slots in the `.rou` |

A wrong `--drill-format` was tried as well: on diptrace-fence, 3:3, 1:5 and 4:2 put 1 of the 9 plated holes of the
IPC-D-356 on a drill hit (exit 2: cannot align); only 2:4 aligns, and passes.

The Allegro route file of netduino3 (`.rou`: `G00`, `M15`, `G01`, `M16` per oval slot, 7 slots by its
`ncroute.log`) is not read: its two bit sizes are only in `ncroutebits_auto.txt`, a file Allegro generated because the
tool file was missing, and nothing states whether the slots are plated. So an Allegro NC file that holds no tools
stops the check rather than leave its slots out; without them the DC jack's and the USB shell's pads would have no
hole, and show as NO-COPPER.

## IPC-D-356 from other tools

Before the drill files could be read, `netcheck` stopped before it reached the IPC-D-356, so each IPC file was checked another way
(a scratch script, not part of the package): read with the package's reader, placed by the same alignment `netcheck`
uses but onto the top copper's flashes instead of the drill hits, then every flash of every copper layer looked up.
A plated hole of the IPC file lands on a flash only if the units and the columns were read right.

| Set | Units | Records besides 317 / 327 / 367 | Plated records on a top flash (within 0.01 mm) | Flash positions, all layers | With no record on them |
|---|---|---|---|---|---|
| allegro-netduino3 | `CUST 1` | — | 464 of 464 | 1630 | 0 |
| allegro-opencellular | `CUST 0` | `017` (4) | 270 of 270 | 1070 | 0 |
| altium-mojo | `CUST` | `099` (1), `389` / `089` | 32 of 32 | 108 | 0 |
| altium-northstar | `CUST 1` | — | 476 of 476 | 2033 | 0 |
| altium-openlifu | `CUST` | `379` / `079` | 572 of 572 | 3129 | 0 |
| diptrace-fence | `CUST 0` | — | 9 of 9 | 49 | 0 |
| librepcb | `CUST 1` | — | 24 of 24 | 62 | 0 |

- The units: LibrePCB's exporter writes `CUST 1` as "Millimeters / degrees" with every length in micrometres
  (`d356netlistgenerator.cpp`, commit 1a5dd68); gerbonara reads `CUST` with no number as `CUST 0`. Both scales are
  confirmed by the column above.
- The Altium files are named "Testpoint Report", but these three list every flashed pad and via (Mojo marks its
  one test point with a `099 ... T02` line).
- Six flashes have their record off their centre but on their shape: two oblong Allegro pads on the bottom of
  plated slots (the record at the hole, 1.15 mm from the pad's centre), and on the Altium northstar board three
  pads and a copper patch with vias in them (the vias' records). So a flash counts as listed when a record lies on
  its shape, not only at its centre.
- KiCad, the same measurement on the 18 public demo boards that have plated holes to align by (drill hits available
  there; the 19th, microwave, has none): every plated hole and every flash has a record, except four custom pads on
  One-Air-Max whose record (KiCad's pad anchor) sits 0.02 mm outside the pad's shape. `netcheck` accepts copper
  within 0.05 mm of a pad's centre, and the coverage check uses the same distance.

## What 0.4.1 did with the same files

- **altium-northstar and horizon-usbkvm: checked as 2-layer boards, exit 0.** The inner layers (`.GP1` / `.GP2`,
  `.g2l` / `.g3l`) were not recognised and were dropped without a word, so a short or a missing pour on them
  passed. Now they are read (Horizon) or stop the check (the Altium planes, below).
- **altium-openlifu: the keep-out layer used as the board outline.** Both `.GKO` and `.GM1` matched the outline
  extensions and the first was taken. The project's own `.EXTREP` says `.GKO` is the "Keep-Out Layer". Now two
  candidates stop the check.
- Other tools' deprecated Gerber forms (EAGLE 9 `%IPPOS%` / `%IN%`, pcb-rnd `%LN%`, Altium 24 `%FSAX25Y25%`) stopped
  the check; they are now read as the Gerber specification describes them.

## Altium's internal planes are negative images

The ProjectNorthStar plane files draw only the anti-pads (clearance circles at the holes) and the pull-back along
the board edge: 6.8 % of the board. They are negative images: the copper is the board minus what is drawn. Nothing
in the files says so: no `%IPNEG%`, no `TF.FilePolarity`. The Gerber specification (2026.05, 5.6.4) defines a
negative copper layer as one where "a round flash ... generates a clearance". Read as positive, the plane would
be missing, with its connections and any short on it. A `.GPn` file that does not state its polarity, and any
copper file that states `FilePolarity,Negative`, now stops the check. Reading negative copper (the board outline
minus the image) is not implemented.

## Not read yet

- IPC-D-356 blind and buried vias (record 307, LibrePCB with its `027` continuation) and conductor records (378).
- Pads drawn as regions instead of flashed: the check that the IPC-D-356 lists every pad does not see them.
- Allegro route files (`.rou`), and Allegro's `ncdrill.log` in place of a missing `nc_param.txt`.
- Drill files with integer coordinates and no stated number format (DipTrace, pcb-rnd) are read only with
  `--drill-format`; EAGLE 9 and Horizon drill files do not mark plating (a single file holding both stays exit 2).
- Arcs in drill routs given by a centre (`I` / `J`) instead of a radius.
- Negative copper images.
