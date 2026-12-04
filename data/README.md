# Local data policy

This folder is reserved for future local datasets. No data are needed for the current organization and requirements phase.

All contents except this README are ignored by Git. When needed, use local subfolders such as `raw/`, `interim/`, and `processed/`; they are not created or tracked yet.

- Record candidate datasets in the [data catalog](../docs/research/data-catalog.md) before use.
- Check licenses and access conditions before downloading or redistributing data.
- Preserve raw files unchanged and document processing steps so derived results can be reproduced.
- Keep credentials in local environment configuration, never in data files or committed notes.
- Keep personal, restricted, and large raw datasets out of the repository.
- Small synthetic test fixtures may later live under `tests/fixtures/` with explicit provenance and purpose; introduce them with the relevant experiment.

Ignore rules only affect untracked files. They do not remove files already committed or erase them from Git history. Review staged changes before every commit.
