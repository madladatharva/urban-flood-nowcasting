# Learning and project roadmap

M0 is complete. M1 has a [provisional checklist](research/problem-statement.md), with official confirmation pending. M2 has a checked [water balance example](water-balance.md). M3 is next.

| Milestone | Learn or build | Completion evidence |
| --- | --- | --- |
| M0: Organize | Git workflow, agent guidance, project notes | Documentation and housekeeping committed and reviewed |
| M1: Verify requirements | What SIH26085 asks teams to deliver | Sourced checklist, explicit unknowns, and comparison against the official statement when accessible |
| M2: Learn fundamentals | Rainfall units, runoff, terrain, drainage, and water balance | Explain a small numerical example with consistent units |
| M3: Check feasibility | Study area, data access, licenses, resolution, validation observations | Data catalog and a justified smallest demonstration scope |
| M4: Choose the first experiment | Runtime, minimal dependencies, reproducibility, and success criteria | Decision note and runnable setup instructions before adding the experiment |
| M5: Model a small surface | Synthetic terrain and a simplified water-balance experiment | Explained results, known limitations, and meaningful conservation checks |
| M6: Explore drainage | Network representation and exchange with surface water | Small reference cases and water-balance checks across components |
| M7: Evaluate real data and nowcasting | Preprocessing, rainfall inputs, time alignment, and uncertainty | Reproducible case study with comparison against suitable observations |
| M8: Expose results | Map display and an API; assess routing if required | Demonstration with clear data sources and capability limits |
| M9: Validate and present | Performance, limitations, documentation, and reproducibility | A repeatable demonstration and evidence-based evaluation |

## Rules for progression

- Define the smallest useful outcome before starting each milestone.
- Explain assumptions before using a formula or model.
- Use synthetic data first when it makes the concept easier to understand; identify it clearly.
- Let requirements and available evidence determine tools and model complexity.
- Add application folders, dependencies, automated checks, and services as they become necessary.
- Record what was learned and what remains uncertain before expanding scope.
