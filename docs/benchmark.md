# Fault-injection benchmark

How often do the checks catch a fault in the exported fab files? `benchmarks/faults.py` takes a board's fab
folder as exported, writes exactly one fault into a copy, and runs the checks on the copy. Every mutant is a defect
by construction: the fab would build something other than the design. The result of each mutant is counted as

| Verdict | Meaning |
|---|---|
| FAIL | a check exited 1: the fault was found |
| NOT CHECKED | no check failed, but one exited 2: the files were not accepted as checkable |
| MISSED | every check exited 0: the fault passed |

FAIL and NOT CHECKED both keep a bad board from being reported as passing; MISSED is the number that matters.

Date: 2026-11-29. pcb-guardrails 0.2.3 and 0.2.4, which adds PAD-PARTIAL and DRILL (see below; the MISSED
column is 0.2.4). Seed 1, 5 random samples per class and board. Mask and paste faults: 2026-12-09, with MASK and
PASTE (not released yet; see [Mask and paste](#mask-and-paste-2026-12-09)).

## Faults

| Fault | What is written into the copy |
|---|---|
| layer file missing | one copper layer file deleted |
| layer empty | one copper layer with no copper (header and apertures kept) |
| pours missing | one copper layer without its regions (G36 ... G37): what unfilled zones plot as |
| layer shifted *d* mm | every coordinate of one copper layer moved by *d* in x (0.05, 0.1, 0.2, 0.5 mm) |
| drill files missing | all drill files deleted |
| drill in the wrong unit | the Excellon `METRIC` line changed to `INCH` |
| drill shifted *d* mm | every hit of one drill file moved by *d* in x |
| via hole missing | one plated via hit deleted (random) |
| component hole missing | one plated component hit deleted (random) |
| unplated hole missing | one unplated hit deleted (mounting holes, fixing pegs; random) |
| drill size +0.1 mm | one tool written 0.1 mm larger: every hole and slot of that tool changes (random) |
| hole plating swapped | one tool's `TA.AperFunction` plating changed, Plated to NonPlated or back (random) |
| slot turned 90 degrees | one G85 slot turned about its centre (random) |
| extra hole | a hit of an existing tool added at a random point among the holes, at least 1 mm from every hole |
| pad flash missing | the flash of one SMD pad deleted from its outer layer (random) |
| short between neighbouring pads | a 0.1 mm stroke between two pads of different nets, drawn among the 50 closest such pairs of an outer layer; net-tie footprints excluded (random) |
| mask file missing | one side's solder mask file deleted, the other side's kept |
| mask files missing (both sides) | both solder mask files deleted |
| mask layer shifted *d* mm | every coordinate of one side's mask file moved by *d* in x |
| mask top and bottom swapped | the images of the two mask files exchanged (each file keeps its name and side) |
| mask opening missing | the flash of one pad's opening deleted from the mask file (random) |
| paste file missing, files missing (both sides), layer shifted, top and bottom swapped | as for the mask |
| paste aperture missing | the flash of one pad's aperture deleted from the paste file (random) |
| paste on a pad without paste | a round flash, 80 % of the pad's smaller side across, added on a pad that has copper and no paste and whose footprint draws no paste (random) |
| mask file used as paste | one side's paste file replaced by its mask file, declared as paste (positive) |

The mask and paste faults are drawn after all the others, so the earlier mutants keep their samples. Each must
change what is built: a mask or paste file that draws nothing (the bottom paste of a board with parts on the top
only) is not deleted, shifted or swapped, two files with the same image are not swapped or substituted, and paste is
not added to a pad whose footprint draws paste itself (it may already be there).

Checks run on every mutant: `netcheck` (Gerbers + drill against the KiCad schematic netlist, pad positions from
the `.kicad_pcb`) and `fill`. `fill` is given a minimum for each layer that is a plane in the clean board:

> ASSUMPTION: a layer whose clean copper covers at least 30 % of the board is a plane, and `fill` is asked for at
> least half of its clean coverage. A real check takes the planes and their minimums from the stack-up.

The clean board must pass the same checks first; a board that does not is skipped, because its mutants could not be
told apart from the existing failures.

## Public KiCad boards

The demo projects of KiCad's source tree (commit `595568f`, KiCad 10.0.4), exported from copies as in
[public-boards.md](public-boards.md) (Gerbers with `--check-zones`, default Excellon). 12 boards, 717 mutants, the
same in every column: "before DRILL" is main with PAD-PARTIAL but without DRILL (commit `3e916f5`). The faults from
"unplated hole missing" down were added with DRILL and are drawn after the others, so the first 522 mutants are
those of the first run with the same seed.

| Fault | Mutants | FAIL | NOT CHECKED | MISSED | MISSED before DRILL | MISSED with 0.2.3 |
|---|---|---|---|---|---|---|
| layer file missing | 32 | 0 | 32 | 0 | 0 | 0 |
| layer empty | 32 | 30 | 0 | 2 | 2 | 2 |
| pours missing | 24 | 21 | 0 | 3 | 3 | 3 |
| layer shifted 0.05 mm | 32 | 2 | 0 | 30 | 30 | 32 |
| layer shifted 0.1 mm | 32 | 11 | 0 | 21 | 21 | 26 |
| layer shifted 0.2 mm | 32 | 19 | 0 | 13 | 13 | 18 |
| layer shifted 0.5 mm | 32 | 32 | 0 | 0 | 0 | 0 |
| drill files missing | 12 | 0 | 12 | 0 | 0 | 0 |
| drill in the wrong unit | 12 | 12 | 0 | 0 | 0 | 0 |
| drill shifted 0.05 mm | 12 | 12 | 0 | 0 | 3 | 3 |
| drill shifted 0.1 mm | 12 | 12 | 0 | 0 | 3 | 3 |
| drill shifted 0.2 mm | 12 | 12 | 0 | 0 | 2 | 2 |
| drill shifted 0.5 mm | 12 | 12 | 0 | 0 | 0 | 0 |
| via hole missing | 40 | 40 | 0 | 0 | 0 | 0 |
| component hole missing | 50 | 50 | 0 | 0 | 0 | 0 |
| pad flash missing | 34 | 33 | 0 | 1 | 1 | 32 |
| short between neighbouring pads | 110 | 110 | 0 | 0 | 0 | 0 |
| unplated hole missing | 10 | 10 | 0 | 0 | 10 | 10 |
| drill size +0.1 mm | 53 | 53 | 0 | 0 | 53 | 53 |
| hole plating swapped | 53 | 53 | 0 | 0 | 5 | 5 |
| slot turned 90 degrees | 19 | 19 | 0 | 0 | 13 | 13 |
| extra hole | 60 | 60 | 0 | 0 | 18 | 18 |
| **all** | **717** | | | **70** | **177** | **220** |

Boards: CM5_MINIMA_3 (6 copper layers), kit-dev-coldfire-xilinx_5213 and video (4), RoyalBlue54L-NFC-Antenna,
StickHub, complex_hierarchy, ecc83-pp, ecc83-pp_v2, interf_u, multichannel_mixer, pic_programmer, sonde xilinx (2).

Left out:

- Clean board does not pass: One-Air-Max, RoyalBlue54L-Feather, multichannel_mixer-unrouted and tinytapeout-demo. Their
  existing findings are listed in [public-boards.md](public-boards.md).
- No schematic: microwave.
- Does not load in KiCad 10.0.4: constraints.
- Run time: jetson-agx-thor-baseboard and vme-wren (10 and 12 layers). One `netcheck` takes 1.5 to 8 minutes there,
  and each board would have 90 or more mutants.

### What the numbers say

- **Always caught:**
  - holes deleted (100 of 100). 9 of the 40 missing vias change no connectivity (stitching vias) and are caught
    only by VIA-NO-HOLE; the 10 missing unplated holes only by DRILL.
  - every other fault inside the drill files: wrong size, swapped plating, turned slots, added holes, any shift
    (233 of 233).
  - shorts between neighbouring pads (110 of 110).
  - the drill read in the wrong unit (12 of 12).
  - a layer shifted by 0.5 mm (32 of 32).
  - missing files: exit 2, never a pass.
- **Layer empty, 2 missed:** F.Cu of ecc83-pp and ecc83-pp_v2. These through-hole boards are routed on B.Cu only,
  so the top layer carries nothing but the top rings of the through-hole pads. Without them connectivity is
  unchanged.
- **Pours missing, 3 missed:** F.Cu of complex_hierarchy, and F.Cu and B.Cu of RoyalBlue54L-NFC-Antenna. In each
  case the pour covers less than 30 % of the board, so `fill` was not asked about it, and the pour completes no
  connection that tracks do not also make. Asking `fill` about every layer that should be a pour, from the
  stack-up, closes this gap.
- **Small shifts:** a layer shifted by 0.05 mm was caught on 2 of 32, 0.1 mm on 11, 0.2 mm on 19. Up to that size,
  connectivity does not change. `netcheck` catches a shift once a hole breaks out of its ring (BREAKOUT) or a
  small pad's copper no longer covers it (PAD-PARTIAL; this caught the two 0.05 mm shifts, both on
  CM5_MINIMA_3, which has 0.2 mm wide pads). Whether a smaller shift matters depends on the fab's registration tolerance, which the tool
  does not know.
- **Drill shifted 0.05 to 0.2 mm: all caught.** VIA-NO-HOLE caught these on every board that has vias. The 8
  misses before DRILL were on the three boards without vias (ecc83-pp and ecc83-pp_v2 at all three sizes,
  complex_hierarchy at 0.05 and 0.1 mm). DRILL finds every pad hole by its centre, so a hole that moved by more than
  0.01 mm is no longer the pad's hole.
- **Faults inside the drill files: all caught with DRILL** (195 of 195). Before it, every tool made 0.1 mm larger
  passed (53 of 53): the hole is in the right place, so connectivity is unchanged and the ring is still there. So did
  every missing unplated hole (10 of 10: mounting holes carry no copper), 5 of 53 swapped platings (unplated holes
  made plated, which join nothing), 13 of 19 turned slots and 18 of 60 added holes (where no copper is). DRILL compares
  each hole of the `.kicad_pcb` with the drill files: its centre within 0.01 mm, then its size, a slot's length and
  direction, and its plating within 0.005 mm (KiCad writes tool sizes to 0.001 mm, or 0.0001 inch). Holes in the
  files that the board does not have are reported too.
- **Pad flash missing: 33 of 34 caught, 2 of 34 with 0.2.3.** This was the clearest blind spot of 0.2.3:
  `netcheck` looked for copper only at the pad **centre**. When a track ends on the pad, its end still covers the
  centre, so the pad looked present although its copper was gone. PAD-PARTIAL now measures how much of the pad is
  covered. The probe is the pad's own shape shrunk to 80 %, at its angle; for custom and trapezoid pads it is a
  central circle with a radius of a quarter of the pad's smaller side. A pad covered less than 90 % fails. A
  first version used the central circle for every pad and caught 19 of 34. It missed long, narrow pads
  (0.2-0.3 mm wide), where the track end covers the small circle completely. The one miss left is a custom pad
  (JP1.1 of pic_programmer) under a pour: the pour fills it, so its copper is really there.
- **No false PAD-PARTIAL:** on the 20 public boards unchanged, all 15550 SMD pads (rect 6952, rounded rect 5970,
  circle 2455, oval 102, custom 71; 140 of them at 45 degrees) are covered completely by their probes.
  PAD-PARTIAL needs the pad's size, which only the `.kicad_pcb` gives; with `--ipc356` it is not checked.
- **No false DRILL:** on the 20 public boards unchanged, all 13764 holes (10342 vias, 131 slots, 78 unplated, 54 pads
  with a drill offset) match, also in every drill export option tried on CM5_MINIMA_3 and video (see
  [public-boards.md](public-boards.md)). Not checked with `--ipc356`.

### Mask and paste (2026-12-09)

The same 12 boards, files and seed, with MASK and PASTE (the branch after 0.2.4) and the mask and paste faults. The
717 earlier mutants were drawn again unchanged and gave the same verdicts (70 MISSED). The new faults add 372:

| Fault | Mutants | FAIL | NOT CHECKED | MISSED |
|---|---|---|---|---|
| mask file missing | 23 | 23 | 0 | 0 |
| mask layer shifted 0.05 mm | 23 | 23 | 0 | 0 |
| mask layer shifted 0.1 mm | 23 | 23 | 0 | 0 |
| mask layer shifted 0.2 mm | 23 | 23 | 0 | 0 |
| mask layer shifted 0.5 mm | 23 | 23 | 0 | 0 |
| mask top and bottom swapped | 7 | 7 | 0 | 0 |
| mask opening missing | 57 | 57 | 0 | 0 |
| paste file missing | 12 | 12 | 0 | 0 |
| paste layer shifted 0.05 mm | 12 | 6 | 0 | 6 |
| paste layer shifted 0.1 mm | 12 | 9 | 0 | 3 |
| paste layer shifted 0.2 mm | 12 | 10 | 0 | 2 |
| paste layer shifted 0.5 mm | 12 | 12 | 0 | 0 |
| paste top and bottom swapped | 5 | 5 | 0 | 0 |
| paste aperture missing | 32 | 32 | 0 | 0 |
| paste on a pad without paste | 55 | 55 | 0 | 0 |
| mask file used as paste | 22 | 22 | 0 | 0 |
| mask files missing (both sides) | 12 | 0 | 0 | 12 |
| paste files missing (both sides) | 7 | 0 | 0 | 7 |
| **all** | **372** | **342** | **0** | **30** |

0.2.4 does not read mask or paste files at all, so every one of these 372 mutants passes it. With the 717 earlier
ones: 1089 mutants, 100 MISSED.

- **Deleted openings and apertures, added paste, swapped sides, a side's file missing, the mask file used as
  paste: all caught** (213 of 213).
- **Mask shifted: all caught, even by 0.05 mm** (92 of 92). Most pads of these boards have a mask opening exactly
  their size (margin 0), so any shift leaves part of a pad under mask. Whether a 0.05 mm shift matters is the fab's
  mask registration, which the tool does not know; the files no longer say what the board says.
- **Paste shifted: caught once the shift is more than about a tenth of the narrowest aperture's width** (a pad
  needs 90 % of its paste). Missed: 0.05 mm on four layers whose narrowest aperture along the shift is 0.46 to 1 mm
  wide (StickHub top, kit-dev-coldfire-xilinx_5213, multichannel_mixer and video bottom) and on both sides of
  sonde_xilinx, whose narrowest paste aperture is 3.48 mm wide; 0.1 mm on kit-dev-coldfire-xilinx_5213 bottom (1 mm)
  and sonde_xilinx; 0.2 mm on sonde_xilinx.
- **Both files of a kind missing: passes, by design** (19). With no mask (paste) file at all, MASK (PASTE) is *not
  compared*: the summary line says `not compared`, a NOTE gives the reason and the agent report lists it under "not
  checked". `layers` shows which mask and paste files were found.

## Synthetic board (CI)

`tests/test_benchmark.py` runs the benchmark on the two-layer test board (`tests/synth.py`) in every CI run. It
asserts that empty layers, 0.5 mm shifts, the wrong drill unit, missing holes, shorts, missing pad flashes, wrong
drill sizes, swapped plating, extra holes and the mask and paste faults above are all FAIL, that missing copper and
drill files are FAIL or NOT CHECKED, and that a board with no mask or paste files at all passes. It also checks that the four-layer plane board catches missing pours
through `fill`. With seed 1 and 5 samples:

| Fault | Mutants | FAIL | NOT CHECKED | MISSED |
|---|---|---|---|---|
| layer file missing | 2 | 0 | 2 | 0 |
| layer empty | 2 | 2 | 0 | 0 |
| layer shifted 0.05 / 0.1 / 0.2 / 0.5 mm | 2 each | 0 / 0 / 2 / 2 | 0 | 2 / 2 / 0 / 0 |
| drill files missing | 1 | 0 | 1 | 0 |
| drill in the wrong unit | 1 | 1 | 0 | 0 |
| drill shifted 0.05 to 0.5 mm | 1 each | 1 each | 0 | 0 |
| via hole missing | 1 | 1 | 0 | 0 |
| component hole missing | 2 | 2 | 0 | 0 |
| pad flash missing | 2 | 2 | 0 | 0 |
| short between neighbouring pads | 5 | 5 | 0 | 0 |
| drill size +0.1 mm | 2 | 2 | 0 | 0 |
| hole plating swapped | 2 | 2 | 0 | 0 |
| extra hole | 5 | 5 | 0 | 0 |
| mask file missing | 2 | 2 | 0 | 0 |
| mask layer shifted 0.05 / 0.1 / 0.2 / 0.5 mm | 2 each | 2 each | 0 | 0 |
| mask top and bottom swapped | 1 | 1 | 0 | 0 |
| mask opening missing | 5 | 5 | 0 | 0 |
| paste file missing | 1 | 1 | 0 | 0 |
| paste layer shifted 0.05 / 0.1 / 0.2 / 0.5 mm | 1 each | 0 / 0 / 1 / 1 | 0 | 1 / 1 / 0 / 0 |
| paste aperture missing | 2 | 2 | 0 | 0 |
| paste on a pad without paste | 5 | 5 | 0 | 0 |
| mask file used as paste | 2 | 2 | 0 | 0 |
| mask files missing (both sides), paste files missing (both sides) | 1 each | 0 | 0 | 1 each |

The mask openings of the synthetic board are exactly its pads (margin 0), so even a 0.05 mm shift uncovers part of
a pad. With both mask (or paste) files gone, MASK (PASTE) is *not compared*: the summary line and a NOTE say so,
the agent report lists it under "not checked", and `netcheck` still exits 0 when everything else passes.

The synthetic board has no slots and no unplated holes; `tests/test_drill_compare.py` covers those. Each edit has its own test (a shift moves X / Y but not the relative arc offsets I / J; removing pours keeps
strokes; ...). When an edit was broken on purpose, these tests failed.

## Reproducing

1. Export each board as in [public-boards.md](public-boards.md), step 1.
2. Write a `boards.json` with one entry per board:
   `{"id": ..., "fab": <folder>, "netlist": <board.net.xml>, "pcb": <board.kicad_pcb>}`.
3. Run `python benchmarks/faults.py --boards boards.json --out results.json --samples 5 --seed 1 --workers 7`.
   It prints the summary table, and `results.json` has every mutant with its verdict and what each check reported.

The same seed gives the same mutants for the same files. Nothing from the public boards is stored in this
repository.

## Not covered yet

- Faults in the design database (a track or via deleted in the `.kicad_pcb`, then re-exported). KiCad's own DRC
  would be the independent reference there.
- Export options other than KiCad's defaults: the edits expect `%FSLA` integer Gerbers and decimal Excellon.
- `dfm`, `wrongnet`, `dnp`, `libcheck` and `freeze`: their faults are not in the fab files.
- Mask and paste faults in the design (a pad's mask layer removed in the `.kicad_pcb`, a wrong margin): MASK and
  PASTE take the board as the truth.
