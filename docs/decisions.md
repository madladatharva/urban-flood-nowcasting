# Decision log

Use this file for choices that affect project scope, tools, models, or reproducibility. Record the reason, alternatives considered, consequences, and what might trigger reconsideration.

## D001: Begin with documentation and research

- Date: 2026-12-04
- Status: Accepted for the current phase
- Decision: Organize the repository and verify requirements before generating implementation code.
- Reason: The owner wants to understand the project from scratch, and key requirements and data constraints remain unverified.
- Alternative considered: Generate the whole application scaffold immediately.
- Consequence: No runtime, dependencies, services, or model are selected yet. Add them when the first experiment is defined.
- Revisit when: M1–M3 provide enough evidence to define a useful first experiment.

## D002: Keep the repository private initially

- Date: 2026-12-04
- Status: Accepted
- Decision: Keep the GitHub repository private during early learning and research.
- Reason: This was the agreed repository default.
- Consequence: Public release and software licensing remain separate future decisions.
- Revisit when: The owner requests publication.

## D003: Use small, explained milestones

- Date: 2026-12-04
- Status: Accepted
- Decision: Explain, change, check, document, and commit one coherent milestone at a time.
- Reason: A readable history and focused sessions support learning and easier review.
- Alternative considered: Large batches spanning multiple project layers.
- Consequence: Keep planning ahead of implementation; add folders and tooling as the active milestone needs them.
- Revisit when: Collaboration or project size calls for a more formal process.
