# Project status

Last updated: 2026-12-04

## Current phase

Data feasibility for a small demonstration. Official confirmation of the archive-based requirements remains open.

## Completed

- Created the private GitHub repository and initial README.
- Added agent guidance and the contribution workflow.
- Organized research, dataset, decision, learning, and roadmap documents.
- Added file-format defaults, ignore rules, and GitHub task and review templates.
- Recorded five provisional requirements and the remaining source gaps in [the requirements checklist](research/problem-statement.md).
- Documented and checked the [first water balance exercise](water-balance.md) using an invented street and one drain.

## Next task

Identify candidate study areas and use the [data catalog](research/data-catalog.md) to check whether rainfall, terrain, drainage, and flood observations are accessible at a scale that supports the demonstration. Start with drainage and flood observations, since the demonstration needs a way to represent drainage and check its results. Record gaps before choosing a location.

When the official listing is available, compare it with the checklist and update the [source register](research/sources.md).

## Open decisions

| Question | Current state |
| --- | --- |
| Official problem wording and acceptance criteria | Provisional checklist based on community archives |
| Study city and demonstration area | Not selected |
| Rainfall, terrain, drainage, and validation data | Availability and licensing not checked |
| Model and programming stack | Not selected; physics-first is a proposal |
| Spatial resolution and forecast horizon | Street-level output and 0–3 hours in the archives. Exact grid size and update interval are open. |
| Software license and any public release | Not selected; repository remains private |

The [roadmap](roadmap.md) describes later milestones.
