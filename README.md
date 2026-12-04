# Urban Flood Nowcasting System

A step-by-step learning project associated with **SIH26085**, built from scratch with an emphasis on understanding each concept and engineering decision.

## Project goals

- Explore how rainfall, terrain, surface runoff, and drainage networks interact to cause urban flooding.
- Work toward short-term flood predictions, with an initial target of 0–3 hours.
- Investigate surface-water and drainage coupling, then a map-based dashboard and flood-aware routing.
- Learn the mathematics, data processing, modelling, and software development behind each component before expanding it.

## Research status

**Current phase: brainstorming and requirements research. No implementation code yet.**

The initial discussion proposed a physics-based approach, with machine learning considered later if useful. The scope and prediction window above are planning targets, not validated capabilities.

## Start here

- [Project status and next task](docs/project-status.md)
- [Learning roadmap](docs/roadmap.md)
- [Documentation index](docs/README.md)
- [Contribution and commit workflow](CONTRIBUTING.md)
- [Guidance for coding assistants](AGENTS.md)
- [Data policy](data/README.md)

For now, only a text editor, Git, and GitHub access are needed. Runtime setup and dependencies will be added with the first implementation milestone. The repository contains documentation and housekeeping files only.

## Next research steps

1. Verify the official SIH26085 statement and record authoritative sources and requirements.
2. Learn the hydrology and geospatial fundamentals needed for a small demonstrator.
3. Choose a study area and assess rainfall, elevation, drainage, and flood-observation data availability and licensing.
4. Define a small first experiment and validation criteria before choosing the implementation stack.

## Incremental commit workflow

1. Agree on one small learning goal or project milestone.
2. Explain the concepts and intended change, then make that change.
3. Review the result and run relevant checks; record assumptions, findings, and limitations.
4. Commit the completed milestone with a descriptive message, then push it to GitHub.

Example commit messages: `docs: record verified SIH requirements`, `docs: explain rainfall and runoff`, and, when implementation begins, `feat: add a small terrain experiment`.

Add folders, dependencies, and code only when a milestone needs them. Keep credentials and restricted or large raw datasets out of commits. The repository starts private; visibility can be reconsidered later.
