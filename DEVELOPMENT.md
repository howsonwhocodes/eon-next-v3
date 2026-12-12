# Development Guide

This document is for maintainers and contributors working on the integration.

## Local Setup

Recommended Python version: `3.13`.

```bash
python3.13 -m venv .venv
source .venv/bin/activate
pip install -U pip setuptools wheel
pip install homeassistant basedpyright
```

Install commit tooling:

```bash
npm install
```

## AI Contributor Guidance

This repository keeps agent guidance in:

- `AGENTS.md` (canonical entry point)
- `docs/ai/context.md`
- `docs/ai/conventions.md`
- `docs/ai/workflows.md`
- `docs/ai/checklist.md`

## Project Checks

Run a basic syntax and typing pass before opening a PR:

```bash
python -m compileall custom_components/eon_next
basedpyright -p pyrightconfig.json
python3 .github/scripts/check_release_metadata.py
```

## Home Assistant Development Validation

- Install in a Home Assistant test instance via `custom_components`.
- Confirm config flow works for:
  - First-time login.
  - Re-auth (rejected API key, and entries created with email/password).
  - Reconfigure (replacing the API key).
- Confirm entity updates for:
  - Meter readings.
  - Daily consumption fallback path.
  - EV smart charging entities (if available on account).

## Commit Conventions

This repository enforces Conventional Commits for semantic versioning.

- Local commits are linted by a Husky `commit-msg` hook using `commitlint`.
- Pull request titles are linted in CI and must also follow Conventional Commit format.
  - This is required because squash merges use the PR title as the final commit subject.
- Commitlint uses `@commitlint/config-conventional` with default ignore behavior and a 100-character header limit.

Examples:

- `feat(sensor): add smart charge status entity`
- `fix(api): handle missing consumption payload`
- `chore(release): 1.2.0`

Allowed types:

- `build`, `chore`, `ci`, `docs`, `feat`, `fix`, `perf`, `refactor`, `revert`, `style`, `test`

## Release Process (HACS-Compatible)

Releases are managed by `release-please` and derived from Conventional Commits.

1. Merge Conventional Commit PRs into `main`.
2. CI updates a draft release PR with:
   - `CHANGELOG.md` updates.
   - `custom_components/eon_next/manifest.json` version bump.
3. Review that draft PR, mark it ready, approve, and merge it when you want to release.
4. The merge triggers tag creation (`vX.Y.Z`) and GitHub Release publication.

### Releasing by hand

Use this where `release-please` is not running, such as on a fork.

1. Set the new version in `custom_components/eon_next/manifest.json`, `custom_components/eon_next/const.py`, `.release-please-manifest.json`, and a new top `## [X.Y.Z]` heading in `CHANGELOG.md`.
2. Merge to `main`.
3. Publish a GitHub release with the tag `vX.Y.Z`.
4. Check that `release-zip.yml` attached `eon_next.zip` to the release. HACS downloads fail with a 404 without it.

GitHub Actions must be enabled on a fork (**Actions** tab) before any workflow runs.

Workflow/config files:

- `.github/workflows/release-please.yml`
- `.github/workflows/release-zip.yml`
- `release-please-config.json`
- `.release-please-manifest.json`

HACS discovers new versions from GitHub tags/releases, so release publication is still required.
