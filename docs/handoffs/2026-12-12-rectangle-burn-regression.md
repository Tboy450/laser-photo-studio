# Critical rectangle burn regression — 2026-12-12

Operator reports rectangle still printing; let current image finish because it was too late to stop. Final result pending. Prior glass artwork changes did not resolve recurring symptom; previous round tin jobs also showed rectangular exposure. Exact current settings and installed version unverified.

## Required investigation
- Capture source, processed raster, effective mask, settings, build, emitted G-code and final photo.
- Compare preview with commanded power across blank spans, scan rows, rewind, cooling and trace moves. Check alpha, inversion, dithering, resize/mask order, modal power, stale jobs and launcher/build mismatch.
- Distinguish outline, filled rectangle and fogging; investigate tin and glass separately before concluding shared cause.
- Preserve proven presets and artwork dimensions; do not close based on resolution or contrast changes alone.

## Acceptance criteria
- Regression tests for blank, sparse, transparent and circular-masked artwork: zero unintended exposure in non-burn regions and travel.
- Validate emitted power simulation against effective mask; block output on unsafe mismatch.
- Verify installed build and perform beam-disabled dry run before controlled material validation. Record evidence and results before closure.

Status: critical investigation handoff, not an implemented or verified fix.
