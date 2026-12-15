# Laser Photo Studio — Red Hill cumulative engraving reference
Date: 2026-12-14. Documentation and proposed tests only; no production preset or code changes. Preserve baseline values. All feed rates are mm/min, spacing is mm, and power is commanded percentage, not measured optical power. Unknown fields are not recorded. IDs are editorial identifiers rather than raw job IDs.

## Source and confidence
This is a transcription and reconciliation of the December 14 cumulative review and historical user reports, not a new primary-log audit. Historical November 21 glass handoff, December 8 publication-preparation notes, December 9 cross-session handoff, and December 12 canvas conversation were described in the review; raw records, Google Drive, current repository code/PRs and previous weekly report were not independently audited for this PR. Source dates below are report dates or ranges. No claimed fix is confirmed in the active installed build. Exact material composition, machine/firmware/build, cooling, pass count, dimensions, and actual/estimated runtime are unknown for individual tests unless stated. Ultrabot U20 model and 0.15 mm advertised accuracy are previously reported, not independently verified here.

## Tin
| ID | Report date | Power | Feed | Pitch | Mode / result / status |
|---|---|---:|---:|---:|---|
| TIN-001 | Nov–Dec | 100 | 140 | 0.15 | Black-coated tin, L→R, rewind 6000; successful user-reported baseline; mode/runtime unknown |
| TIN-002 | Nov 23 | 100 | 50 | unknown | Copper-tone trial; may overlap TIN-003A |
| TIN-003A | Nov 23 | 100 | 50 | 0.15? | Floyd, first metallic mask, reported ~2h13m |
| TIN-003B | Nov 23 | 80 | 2000 | 0.15? | Floyd, second mask, ~9m, too gold |
| TIN-004A/B | Nov 23 | 100 / 80 | 100 / 2400 | 0.15 | Floyd, proposed retry of masks |
| TIN-005 | Dec 8–10 | unknown | 500 | 0.075 | Alternating rows; slight brass, grain streaks; experimental |
| TIN-006 | Dec 8–10 | unknown | 250 | unknown | Similar but grainy |
| TIN-007 | Dec 10 | unknown | 500 | 0.15 | Proposed |
| TIN-008/009 | Dec 10 | unknown | 250 | 0.075 / 0.15 | Proposed |
| TIN-010 | Dec 10 | TBD | TBD | 0.05 | Proposed |

Mask runtimes actual vs estimate unverified. Spacing for historical masks not independently verified. Pass/cooling counts, coating chemistry, dimensions of specific burns and software build unknown. Do not double-count TIN-002 and TIN-003A without evidence. User-reported outer lid 52.3875 mm (2 1/16 in); proposed artwork diameters 49.50, 49.75, 50.80 mm leave nominal radial clearances 1.444, 1.319, 0.794 mm respectively. Usable flat face and alignment unverified. Six-position alternating jig, future 42-tin jig, center-mark trace, individual image offset and no-burn boundary tracing are related requirements; do not treat jig geometry as measured.

## Slate
| ID | Date | Power | Feed | Pitch | Result / status |
|---|---|---:|---:|---:|---|
| SLATE-001 | before Dec 8 | 50 | 4500 | 0.15 | Reported perfect; preserve baseline; exact dither (Floyd reference), direction, rewind, preparation, runtime, cooling, passes unknown |
| S-01 | proposed | 50 | 4500 | 0.15 | Floyd control, verify |
| S-02 | proposed | 25* | 4500 | 0.075 | Floyd exposure calibration |
| S-03 | proposed | calibrated | 4500 | 0.075 | Stucki comparison |
| S-04 | proposed | calibrated | 4500 | 0.075 | Jarvis comparison |
| S-05 | proposed | 17* | 4500 | 0.05 | Floyd exposure calibration |
| S-06 | proposed | calibrated | 4500 | 0.05 | Stucki comparison |
| S-07 | proposed | calibrated | 4500 | 0.05 | Jarvis comparison |

*Approximate exposure-equivalent starting points, not verified suitable settings. Increase incrementally if needed on small swatches; preserve 50%/4500 baseline. Reported slate sizes conflict: 89 mm = 3.504 in; 94 mm = 3.701 in; 3.8 in = 96.52 mm; 4 in = 101.6 mm. Measure stock and artwork separately. Top border clipping is a separate reported issue.

## Glass
| ID | Date | Power | Feed | Pitch | Preparation / result / status |
|---|---|---:|---:|---:|---|
| GLS-001 | Nov 20–21 | 90 | 3000 | unknown | Black washable tempera, flat/non-rotary job on glass with curved edges; L→R manually selected; requested 64×76.2 mm, reported forced 64×64 mm; permanent film-like result, polarity reversed and edges burned; partial, not proven etching |
| GLS-002 | Dec 8–11 | 90 | 3000 | 0.075 | Painted flat jar panel, requested 95.25×152.4 mm; visible image, rectangle burn/fogging/coating retention concerns; experimental |
| GLS-003 | Dec 8–11 | unknown | unknown | unknown | Fogging/boundary concern; may overlap GLS-002 |
| GLS-004 | planned | TBD | 3000 | 0.05 | Untested |

Historical Nov 21 handoff reportedly lists halftone preset (0.4 mm cell, 5 mm runup), but active dither and actual job settings unverified. Rewind, cooling, passes, dimensions of actual burn, runtime and software build unknown. Cobalt-blue bare jar frosted result is separate from tempera-coated glass; settings unknown. Verify whether coating bonded or glass etched. 

| Test | Mode | Pitch | Feed | Power |
|---|---|---:|---:|---|
| G-01 | Floyd | 0.15 | 3000 | Establish control |
| G-02 | Floyd | 0.075 | 3000 | Reduced exposure, calibrate |
| G-03 | Stucki | 0.075 | 3000 | Calibrated |
| G-04 | Jarvis | 0.075 | 3000 | Calibrated |
| G-05 | Floyd | 0.05 | 3000 | Reduced exposure, calibrate |
| G-06 | Stucki | 0.05 | 3000 | Calibrated |
| G-07 | Jarvis | 0.05 | 3000 | Calibrated |

Use small scrap samples, conservative exposure, enclosure/eye protection and ventilation. Stop on chipping or cracking. Do not carry 90% blindly into denser scans. Verify safe non-burning boundary preview before firing.

## Painted canvas
| ID | Date | Power | Feed | Pitch | Result / status |
|---|---|---:|---:|---:|---|
| CVS-001 | earlier | 15 | 3500 | 0.15 | Floyd, L→R, three cooling lines per earlier reference; exploratory |
| CVS-002 | earlier | 20 | 3500 | 0.15 | Same reported reference; exploratory |
| CVS-003 | Nov–Dec | unknown | 4500 | unknown | Reported too dark, incomplete settings |
| CVS-004/005 | Nov–Dec | unknown | 3800 / 3500 | unknown | Proposed adjustments |
| CVS-006 | Dec 12 | 27 | 6000 | unknown | Commanded settings; head appeared slower over active areas, final result unknown |

Multiple coating preparations: red-under-black selectively removed upper paint to reveal red; blue/green neon and cardboard versus stretched canvas are separate configurations. Exact coating thickness, passes, runtime, dimensions, rewind, build unknown. Verify settings per artwork and paint stack. M4 scales power with actual motion under compatible firmware; it does not itself explain slower motion. Check acceleration, short segments, feed limits, firmware and generated commands.

## Dither / resolution
| Mode | Characteristics | Status |
|---|---|---|
| Floyd–Steinberg | Compact error diffusion | Working reference, first calibration |
| Stucki | Broader error diffusion | Proposed comparison |
| Jarvis–Judice–Ninke | Broad error diffusion, smooth gradients | Priority comparison |
| Atkinson | Partial error diffusion, contrast | Unverified |
| Grayscale | Variable power | Calibration required |
| Threshold | Binary, no error diffusion | Edge-detail control |

| Pitch | Nominal DPI | Relative raster travel |
|---:|---:|---:|
| 0.15 | 169.3 | 1 |
| 0.125 | 203.2 | 1.2 |
| 0.10 | 254 | 1.5 |
| 0.075 | 338.7 | 2 |
| 0.05 | 508 | 3 |

DPI=25.4/pitch; along-scan pixel pitch may differ. For proposed 3.8×3.8 in artwork, nominal square pixels at 0.05 mm ≈1930×1930, source 2048×2048 useful; not guaranteed optical resolution. Verify actual spot dimensions, steps/mm, G-code coordinate pitch for each raster mode, resampling order, mode availability, acceleration and rounding. 0.15 mm advertised accuracy does not prove a minimum motion increment. Dither changes dot distribution, not optics. Compare edge sharpness, resolvable detail, gradients, dot merging, banding, contrast, surface condition, heat, actual runtime and estimated runtime. Use identical image, prep, focus, dimensions and comparable exposure. First Floyd at 0.075, calibrate power, then Stucki and Jarvis at same settings; progress to 0.05 if worthwhile. Intermediate 0.125 and 0.10 remain proposed. Approximate relative exposure = (power/50)*(4500/feed)*(0.15/pitch) relative to slate baseline assuming linear output, equal burn coverage and achieved feed; not a thermal or firmware model. 

## Sizing and parameter interactions
- Stock size is distinct from artwork size; fit preserves ratio, fill may crop, stretch changes ratio. Margins and origin control placement; circle artwork needs circular masking and no-burn clipping. Image trace should verify the intended perimeter; total parameter trace may be a bounding box, not a burn boundary. Explicitly distinguish no-burn zones.
- Source DPI is distinct from raster sampling; raster rows roughly height/pitch for horizontal scan. Halving pitch doubles rows/travel at equal size, not necessarily actual time or physical detail.
- Cooling sweeps are not burn passes; alternating vs unidirectional affects travel and heat. Rewind/travel, runup and acceleration affect actual feed.
- Rotary full wrap is circumference (2.125 in diameter ≈169.57 mm circumference), not a flat panel width; verify origin and axis behavior.
- Polarity affects intended burn coverage and interacts with dither, coating and material.
- Record source pixel dimensions, physical artwork, stock dimensions, aspect lock, borders and actual raster extents separately.

## Software issue register (reported, active build unknown)
| Issue | Observed | Expected / verification | Severity |
|---|---|---|---|
| Circular tin boundary | Full rectangle burned | Circle clipping; inspect emitted laser-on segments outside mask | Critical |
| Glass boundary | Full rectangle burned, fogging | No laser-on outside intended image/mask; reproduce flat panel | Critical |
| Material switching | Glass defaults revert to plank | Selected material persists after Use settings | High |
| Speed/dynamic exposure | 27%/6000 appeared slower | Show commanded vs achievable feed and M4 exposure behavior per image; inspect G-code/firmware | High |
| M3/M4 | Active mode unclear | Explicit selection and explanation; verify cut/raster mode | High |
| Image sizing | Resizes/shrinks, forced square | Distinguish stock/template/artwork/fit/fill/stretch | High |
| Glass polarity | Reversed result | Preview matches actual burn | High |
| Traces | Rectangle rather than intended perimeter | Trace correct boundary, no-burn zone, safe dry run | High |
| Homing | Parameter checks fail to return | Document and verify expected return behavior | High |
| Main jog | 0.05 missing; jig has it | Consistent jog increments | Medium |
| Show options | Ineffective/redundant | Functional controls or remove with tests | Medium |
| Conditional controls | Circle/plank options unrelated | Material-specific visibility | Medium |

Historical builds dev7/dev9 and dev10-447d43c reported; actual launched build unknown. PR #18 mentioned in notes for black tin preset; status not independently verified. Do not equate merged changes with physical success. Each issue needs reproduction, active build, source evidence, expected/observed behavior, existing PR cross-reference, fix status and verification. No software fixes implemented by this document.

## Changes and next actions
Preserved tin/slate baselines; expanded tin metallic trials, glass 0.075 and canvas 27/6000; retained Floyd-first calibration and Stucki/Jarvis tests; flagged dynamic feed/power and build discrepancy. Prior weekly report not independently retrieved, so this is not a verified delta. GitHub Master: reconcile existing PRs/issues (avoid duplicates), verify boundary/sizing/mode/raster increment and runtime behavior, prioritize critical burn-outside-mask defects, retain proposed experiments separately. Records & Logs: archive this dated reference in the existing Laser Photo Studio weekly preset reference collection, preserve prior snapshots and source provenance, maintain separate experiments and software issue log; record archive path and receipt. No code, production settings or original records changed.
