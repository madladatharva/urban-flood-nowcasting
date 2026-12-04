# Contributing and learning workflow

This repository grows one understandable milestone at a time. Start with [project status](docs/project-status.md) and the [roadmap](docs/roadmap.md). Coding assistants should also read [AGENTS.md](AGENTS.md).

## One work session

1. Pick one task and state the question it answers and what completion looks like.
2. Read the relevant concepts and sources. Write down assumptions and unfamiliar terms.
3. Make the smallest useful change and explain why it works.
4. Check the result. Record evidence, limitations, decisions, and learning notes as needed.
5. Review the diff, commit the milestone, and push when covered by the agreed workflow.
6. Update [project status](docs/project-status.md) with the next small task.

## Local prerequisites

For the current documentation phase, a text editor, Git, and GitHub access are sufficient. No Python environment, Node.js installation, API keys, database, or paid service is needed yet.

To get a new local copy, use GitHub's **Code** menu to clone the repository. If working from an existing copy, check its status before changing anything.

```sh
git status
git pull --ff-only
```

Pull with a clean working tree. If Git reports local changes or diverged history, inspect them before proceeding. Never discard work to make synchronization succeed.

## Commits

Use an imperative message describing one completed change, for example:

- `docs: record verified problem requirements`
- `docs: explain rainfall and runoff units`
- `feat: add a synthetic runoff experiment`
- `test: check runoff volume conservation`

Review and stage only the intended files:

```sh
git diff
git add path/to/changed-file
git diff --cached
git commit -m "docs: describe the completed change"
git push
```

`path/to/changed-file` and the message above are examples to replace with the actual task's files and description. Small solo documentation milestones can use `main`. Use a short-lived branch and a pull request for larger experiments or collaboration; the pull request template provides a review checklist.

## Checks and data

For documentation, verify local links, clear wording, consistent project status, and the absence of credentials. Add code checks only when code exists. Later modelling checks should cover units, conservation, simple reference cases, and stated limits rather than only whether a function runs.

Follow the [data policy](data/README.md). Do not commit raw downloads or credentials. Record sources and licenses before using data. Choose and document a software license before distributing code for reuse; no license has been selected yet.
