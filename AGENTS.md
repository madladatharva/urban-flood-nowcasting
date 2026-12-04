# Working on this project

## Purpose and current scope

This is a learning-first Urban Flood Nowcasting System project associated with SIH26085. Help the owner understand each meaningful step and build it incrementally. Read `README.md`, `docs/project-status.md`, and the relevant research or decision notes before starting work.

The current phase is project organization and requirements research. No implementation stack, city, dataset, model, or prediction accuracy has been selected or validated. The earlier brainstorming is a source of ideas, not verified requirements. Do not generate a full application or install a stack as part of a documentation task.

## Teaching and execution

- Explain the purpose of a meaningful change in plain language before making it. Introduce unfamiliar terms, symbols, and units when used.
- Work on the requested milestone. A roadmap item is not permission to implement every later milestone.
- Use a small worked example when it helps understanding. Label synthetic data and simplified models explicitly.
- Make routine, reversible choices within the authorized task without repeatedly asking for confirmation. Ask when missing information materially changes scope or a required user decision cannot be inferred.
- End with what changed, what was checked, what the learner should understand, and the next small step. Do not require quizzes or approval checkpoints unless requested.

## Research and scientific claims

- Verify SIH requirements against an official source when available. Record the URL, access date, exact relevant section, and verification status in the research notes.
- Separate confirmed requirements, proposed goals, assumptions, and open questions. Never present the prior chat's citations or claims as independently verified evidence.
- Prefer primary sources for methods and data. Record dataset provenance, license, resolution, time coverage, and limitations before use.
- For future models, state units, coordinate reference systems, time zones, boundary conditions, and simplifications. Preserve water balance when coupling components and validate it with relevant checks.
- Report measured results with their conditions and uncertainty; never invent accuracy or imply a demonstration is an operational warning service.

## Repository habits

- Keep documentation in `docs/` and dataset metadata in `docs/research/data-catalog.md`. Add application folders only when needed.
- Record consequential choices in `docs/decisions.md`, learning milestones in `docs/learning-log.md`, and current work and next steps in `docs/project-status.md`.
- Add dependencies only for the active milestone. Explain their purpose and record reproducible setup instructions when a runtime is introduced.
- Never commit credentials, local environment files, downloaded raw datasets, generated bulk outputs, or personal data. See `.gitignore` and `data/README.md`.
- Preserve unrelated user changes. Inspect the working tree and remote state before committing or pushing. Do not reset, force-push, rewrite history, or change repository visibility without explicit authorization.
- Use small, descriptive commits (`docs:`, `feat:`, `fix:`, `test:`, `chore:`). Commit and push when requested or covered by the session's agreed workflow; do not assume every future task authorizes publishing.
- Before committing, review the diff and run checks appropriate to the change. For documentation, check links, consistency, and accidental secrets; do not create artificial application tests. For future model changes, use meaningful unit, conservation, and reference-case checks.

## Definition of done

The requested change is understandable, scoped, reviewed, and checked; relevant status and decision notes are current; and any requested commit or push is verified. Report blockers honestly rather than marking unfinished work complete.
