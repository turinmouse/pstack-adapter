# pstack-adapter

This repository packages `pstack` from [cursor/plugins](https://github.com/cursor/plugins/tree/main/pstack) for Google Antigravity. The repository root is a ready-to-install Antigravity plugin, so you can clone it directly into your Antigravity plugins directory.

## Install

Clone into your global Antigravity plugins directory to load `pstack` in every session:

```sh
git clone https://github.com/turinmouse/pstack-adapter ~/.gemini/config/plugins/pstack
```

Update a global install with `git pull`:

```sh
git -C ~/.gemini/config/plugins/pstack pull
```

Clone into a single workspace to scope `pstack` to that project:

```sh
git clone https://github.com/turinmouse/pstack-adapter .agents/plugins/pstack
```

## Default rules and configuration

`pstack-adapter` ships with the default `pstack` role rules mapped through [the Antigravity adapter](docs/harness/antigravity.md) and no committed `rules/AGENTS.md` file. Run `/setup-pstack` in Antigravity to write local model and budget overrides to `~/.gemini/config/plugins/pstack/rules/AGENTS.md` or `.agents/rules/pstack-models.md`. Because `.gitignore` ignores `rules/`, local overrides do not block `git pull`.

Read [the pstack guide](docs/guide/README.md) for the workflows and principles, and read [the Antigravity adapter](docs/harness/antigravity.md) for the Cursor-to-Antigravity mapping.

## Repository layout

The root holds the plugin files alongside the overlay and sync tooling:

- `agents/`, `assets/`, `docs/`, `skills/`, and `plugin.json` are the installed Antigravity plugin files synced from `cursor/plugins/pstack` with Antigravity overlays and adapter banners applied.
- `overlays/` is the source of truth for repository-owned plugin files (`README.md`, `agents/poteto-agent.md`, and `docs/harness/antigravity.md`). Edit files in `overlays/` and run `scripts/sync-upstream.py sync` rather than editing the synced copies at the root.
- `scripts/sync-upstream.py` fetches `pstack` from `cursor/plugins` via sparse git checkout, promotes `.cursor-plugin/plugin.json` to `plugin.json`, copies `overlays/`, injects Antigravity adapter banners idempotently, detects drift in adapter-sensitive files, and validates the repository tree.
- `scripts/test_sync_upstream.py` runs offline `unittest` checks covering round-trip fidelity, idempotency, managed entry additions and removals, reserved path guards, drift detection, banner injection, and validation regressions.
- `upstream.json` tracks the upstream repository, branch, subpath, pinned commit, plugin version, managed root entries, and SHA-256 baselines for adapter-sensitive files.

## Automated upstream sync

Two GitHub Actions workflows track `cursor/plugins/pstack` and validate changes:

1. `.github/workflows/sync-upstream.yml` runs daily at 02:00 UTC and on manual dispatch. It queries GitHub for the latest commit touching `pstack` in `cursor/plugins`, runs `scripts/sync-upstream.py sync`, verifies the tree, runs unit tests, and opens or updates a pull request on `chore/sync-upstream`. When upstream changes `docs/harness/claude-code.md`, `agents/poteto-agent.md`, or `skills/setup-pstack/SKILL.md`, the workflow adds the `needs-adapter-review` label.
2. `.github/workflows/verify.yml` runs on every pull request and push to `main`. It runs `scripts/sync-upstream.py verify`, runs the unit test suite, and runs `scripts/sync-upstream.py sync --ref <commit> --check` when `upstream.json` pins a commit.

## Local commands

Verify the repository state:

```sh
python3 scripts/sync-upstream.py verify
```

Run the unit tests:

```sh
python3 -m unittest discover -s scripts -p 'test_*.py'
```

Sync from a local checkout of `cursor/plugins/pstack` without network access:

```sh
python3 scripts/sync-upstream.py sync --upstream-dir /path/to/cursor-plugins/pstack
```
