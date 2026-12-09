#!/usr/bin/env python3
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Callable

AGENT_BANNER = (
    "In Google Antigravity, read [the Antigravity adapter](../docs/harness/antigravity.md) "
    "before invoking any tools or skills."
)
SKILL_BANNER = (
    "In Google Antigravity, read [the Antigravity adapter](../../docs/harness/antigravity.md) "
    "once per session before following this skill. It maps Cursor tools, subagent fields, "
    "model slugs, and paths to Antigravity."
)

REPO_RESERVED_ENTRIES = frozenset(
    {
        ".git",
        ".github",
        ".gitignore",
        "overlays",
        "scripts",
        "upstream.json",
    }
)

UPSTREAM_SKIP_ROOT_ENTRIES = frozenset({".git", ".gitignore"})

ALLOWED_ANTIGRAVITY_MODELS = frozenset({"inherit", "pro", "flash", "flash_lite"})

REQUIRED_EXECUTABLES = frozenset(
    {
        "skills/poteto-mode/scripts/watch-pr/watch-pr",
        "skills/poteto-mode/scripts/worktree-audit.sh",
        "skills/show-me-your-work/scripts/log.sh",
        "skills/statechart/scripts/statechart",
        "skills/statechart/scripts/test/java.ts",
    }
)

NON_EXEC_SHEBANG_ALLOWLIST = frozenset(
    {
        "skills/statechart/scripts/statechart.ts",
    }
)

BOLD_SKILL_RE = re.compile(r"\*\*[a-z0-9-]+\*\* skill")
CURSOR_TRIGGER_RE = re.compile(
    r"(\.cursor|AskQuestion|\bTask\b|todolist|subagent_type|Bugbot|"
    r"claude-opus|claude-fable|gemini-4|api2\.cursor\.sh|cursor-team-kit)"
)
SLASH_REF_RE = re.compile(r"`/([a-z0-9-]+)`")
REL_SKILL_LINK_RE = re.compile(r"\[[^\]]*\]\(\.\./[a-z0-9-]+/SKILL\.md\)")
ADAPTER_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]*docs/harness/antigravity\.md)\)")
PERSONAL_USERS_RE = re.compile(r"/Users/([A-Za-z0-9._-]+)")
FORBIDDEN_NAMES = frozenset({".DS_Store", "node_modules"})


@dataclass(frozen=True)
class UpstreamLock:
    repo: str
    branch: str
    subpath: str
    commit: str | None
    version: str
    managed_entries: tuple[str, ...]
    watched_sha256: dict[str, str | None]


@dataclass(frozen=True)
class BannerRule:
    relative_glob: str
    banner_line: str
    predicate: Callable[[Path, str, frozenset[str]], bool]


@dataclass(frozen=True)
class DriftItem:
    path: str
    previous_sha256: str | None
    current_sha256: str | None
    diff: str | None


@dataclass(frozen=True)
class SyncReport:
    previous_version: str
    current_version: str
    previous_commit: str | None
    current_commit: str | None
    added_skills: list[str]
    removed_skills: list[str]
    changed_files: list[str]
    drift_items: list[DriftItem]


def _always_inject(rel_path: Path, raw_text: str, bundled_skills: frozenset[str]) -> bool:
    return True


def strip_frontmatter(text: str) -> str:
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end != -1:
            return text[end + 5 :]
        if text.endswith("\n---"):
            return ""
    return text


def extract_frontmatter(text: str) -> str | None:
    if not text.startswith("---\n"):
        return None
    end = text.find("\n---\n", 4)
    if end != -1:
        return text[4:end]
    if text.endswith("\n---"):
        return text[4:-4]
    return None


def _skill_needs_banner(rel_path: Path, raw_text: str, bundled_skills: frozenset[str]) -> bool:
    skill_name = rel_path.parent.name
    body = strip_frontmatter(raw_text)
    body_without_links = REL_SKILL_LINK_RE.sub("", body)
    if BOLD_SKILL_RE.search(body_without_links):
        return True
    if CURSOR_TRIGGER_RE.search(body_without_links):
        return True
    for match in SLASH_REF_RE.finditer(body_without_links):
        referenced = match.group(1)
        if (
            referenced in bundled_skills
            and referenced != skill_name
            and f"(../{referenced}/SKILL.md)" not in raw_text
        ):
            return True
    return False


BANNER_RULES: tuple[BannerRule, ...] = (
    BannerRule(
        relative_glob="agents/comment-sicko.md",
        banner_line=AGENT_BANNER,
        predicate=_always_inject,
    ),
    BannerRule(
        relative_glob="skills/*/SKILL.md",
        banner_line=SKILL_BANNER,
        predicate=_skill_needs_banner,
    ),
)


def validate_managed_entries(entries: object, source: str) -> tuple[str, ...]:
    if not isinstance(entries, (list, tuple)) or not entries:
        raise ValueError(f"{source} 'managed_entries' must be a non-empty list")
    seen: set[str] = set()
    validated: list[str] = []
    for entry in entries:
        if not isinstance(entry, str) or not entry.strip():
            raise ValueError(f"{source} contains an invalid managed entry: {entry!r}")
        if "/" in entry or "\\" in entry or entry in {".", ".."}:
            raise ValueError(f"{source} managed entry must be a single path segment: {entry!r}")
        if entry.startswith("."):
            raise ValueError(f"{source} managed entry cannot start with '.': {entry!r}")
        if entry in REPO_RESERVED_ENTRIES:
            raise ValueError(f"{source} managed entry collides with reserved path: {entry!r}")
        if entry == "rules":
            raise ValueError(f"{source} managed entry cannot be 'rules'")
        if entry in seen:
            raise ValueError(f"{source} contains duplicate managed entry: {entry!r}")
        seen.add(entry)
        validated.append(entry)
    return tuple(validated)


def load_lock(path: Path) -> UpstreamLock:
    if not path.is_file():
        raise ValueError(f"Lock file not found: {path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"Lock file root must be a JSON object: {path}")

    def require_nonempty_str(key: str) -> str:
        value = raw.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Lock field '{key}' must be a non-empty string")
        return value

    commit = raw.get("commit")
    if commit is not None and (not isinstance(commit, str) or not commit.strip()):
        raise ValueError("Lock field 'commit' must be a non-empty string or null")

    managed_entries = validate_managed_entries(raw.get("managed_entries"), str(path))

    watched_raw = raw.get("watched_sha256")
    if not isinstance(watched_raw, dict):
        raise ValueError("Lock field 'watched_sha256' must be an object")
    watched: dict[str, str | None] = {}
    for key, value in watched_raw.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError("Lock 'watched_sha256' keys must be non-empty strings")
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError(f"Lock 'watched_sha256[{key}]' must be a string or null")
        watched[key] = value

    return UpstreamLock(
        repo=require_nonempty_str("repo"),
        branch=require_nonempty_str("branch"),
        subpath=require_nonempty_str("subpath"),
        commit=commit,
        version=require_nonempty_str("version"),
        managed_entries=managed_entries,
        watched_sha256=watched,
    )


def save_lock(path: Path, lock: UpstreamLock) -> None:
    payload = {
        "repo": lock.repo,
        "branch": lock.branch,
        "subpath": lock.subpath,
        "commit": lock.commit,
        "version": lock.version,
        "managed_entries": list(lock.managed_entries),
        "watched_sha256": lock.watched_sha256,
    }
    serialized = json.dumps(payload, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".lock-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
        os.replace(tmp_name, path)
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def inject_banner(text: str, banner_line: str) -> str:
    ends_with_nl = text.endswith("\n")
    lines = text.splitlines()
    if banner_line in lines:
        return text

    body_start = 0
    if lines and lines[0] == "---":
        for idx in range(1, len(lines)):
            if lines[idx] == "---":
                body_start = idx + 1
                break

    h1_index = next(
        (idx for idx in range(body_start, len(lines)) if lines[idx].startswith("# ")),
        None,
    )
    if h1_index is not None:
        if h1_index + 1 < len(lines) and lines[h1_index + 1] == "":
            if h1_index + 2 < len(lines):
                lines[h1_index + 2 : h1_index + 2] = [banner_line, ""]
            else:
                lines.append(banner_line)
        else:
            if h1_index + 1 < len(lines):
                lines[h1_index + 1 : h1_index + 1] = ["", banner_line, ""]
            else:
                lines.extend(["", banner_line])
    else:
        lines[body_start:body_start] = [banner_line, ""]

    return "\n".join(lines) + ("\n" if ends_with_nl else "")


def strip_banner(text: str, banner_line: str) -> str:
    ends_with_nl = text.endswith("\n")
    lines = text.splitlines()
    result: list[str] = []
    idx = 0
    while idx < len(lines):
        if lines[idx] == banner_line:
            idx += 1
            if idx < len(lines) and lines[idx] == "":
                idx += 1
            continue
        result.append(lines[idx])
        idx += 1
    return "\n".join(result) + ("\n" if ends_with_nl else "")


def list_bundled_skills(plugin_root: Path) -> frozenset[str]:
    skills_dir = plugin_root / "skills"
    if not skills_dir.is_dir():
        return frozenset()
    return frozenset(
        child.name
        for child in skills_dir.iterdir()
        if child.is_dir() and (child / "SKILL.md").is_file()
    )


def apply_banner_rules(plugin_root: Path) -> None:
    bundled_skills = list_bundled_skills(plugin_root)
    for rule in BANNER_RULES:
        for file_path in sorted(plugin_root.glob(rule.relative_glob)):
            if not file_path.is_file():
                continue
            rel_path = file_path.relative_to(plugin_root)
            text = file_path.read_text(encoding="utf-8")
            raw_text = strip_banner(text, rule.banner_line)
            if rule.predicate(rel_path, raw_text, bundled_skills):
                updated = inject_banner(text, rule.banner_line)
                if updated != text:
                    file_path.write_text(updated, encoding="utf-8")


def copy_tree_preserving_modes(src: Path, dst: Path) -> None:
    for dirpath, dirnames, filenames in os.walk(src, followlinks=False):
        rel_dir = Path(dirpath).relative_to(src)
        is_root = rel_dir == Path(".")
        dirnames[:] = [
            d
            for d in dirnames
            if d != ".git" and not (is_root and d in UPSTREAM_SKIP_ROOT_ENTRIES)
        ]
        target_dir = dst / rel_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        for filename in filenames:
            if is_root and filename in UPSTREAM_SKIP_ROOT_ENTRIES:
                continue
            src_file = Path(dirpath) / filename
            dst_file = target_dir / filename
            if src_file.is_symlink():
                raise ValueError(f"Refusing to copy symlink from upstream: {src_file}")
            shutil.copy2(src_file, dst_file)


def overlay_tree(overlays_dir: Path, stage_dir: Path) -> None:
    if not overlays_dir.is_dir():
        raise ValueError(f"Overlays directory not found: {overlays_dir}")
    for dirpath, _, filenames in os.walk(overlays_dir, followlinks=False):
        rel_dir = Path(dirpath).relative_to(overlays_dir)
        target_dir = stage_dir / rel_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        for filename in filenames:
            src_file = Path(dirpath) / filename
            if src_file.is_symlink():
                raise ValueError(f"Refusing to copy symlink from overlays: {src_file}")
            shutil.copy2(src_file, target_dir / filename)


def promote_manifest(stage_dir: Path) -> dict[str, object]:
    cursor_plugin_dir = stage_dir / ".cursor-plugin"
    cursor_manifest = cursor_plugin_dir / "plugin.json"
    root_manifest = stage_dir / "plugin.json"
    if cursor_manifest.is_file():
        shutil.move(str(cursor_manifest), str(root_manifest))
        shutil.rmtree(cursor_plugin_dir)
    if not root_manifest.is_file():
        raise ValueError("Missing plugin.json after manifest promotion")
    data = json.loads(root_manifest.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("plugin.json must contain a JSON object")
    return data


def _extract_frontmatter_model(text: str) -> str | None:
    frontmatter = extract_frontmatter(text)
    if frontmatter is None:
        return None
    for line in frontmatter.splitlines():
        match = re.match(r"^\s*model\s*:\s*(.+?)\s*$", line)
        if match:
            return match.group(1).strip().strip("'\"")
    return None


def _validate_managed_file(
    entry: Path,
    rel_str: str,
    resolved_root: Path,
    all_banners: set[str],
    errors: list[str],
) -> None:
    if entry.is_symlink():
        errors.append(f"Forbidden symlink: {rel_str}")
        return
    if entry.name in FORBIDDEN_NAMES:
        errors.append(f"Forbidden file: {rel_str}")
        return

    mode = entry.stat().st_mode
    is_exec = bool(mode & 0o111)
    raw_bytes = entry.read_bytes()

    if raw_bytes.startswith(b"#!") and rel_str not in NON_EXEC_SHEBANG_ALLOWLIST:
        if not is_exec:
            errors.append(f"Shebang script missing executable bit: {rel_str}")

    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return

    for match in PERSONAL_USERS_RE.finditer(text):
        if match.group(1) != "you":
            errors.append(f"Personal /Users path in {rel_str}: {match.group(0)}")

    if entry.suffix == ".md":
        banner_hits = sum(
            1
            for line in text.splitlines()
            if line in all_banners
            or line.startswith("In Google Antigravity, read [the Antigravity adapter]")
        )
        if banner_hits > 1:
            errors.append(f"Duplicate adapter banners in {rel_str}")
        for link_match in ADAPTER_LINK_RE.finditer(text):
            href = link_match.group(1)
            target = (entry.parent / href).resolve()
            try:
                target.relative_to(resolved_root)
            except ValueError:
                errors.append(f"Adapter link escapes plugin root in {rel_str}: {href}")
                continue
            if not target.is_file():
                errors.append(f"Broken adapter link in {rel_str}: {href}")


def validate_tree(
    plugin_root: Path,
    overlays_dir: Path,
    expected_lock: UpstreamLock,
) -> list[str]:
    errors: list[str] = []

    if not plugin_root.is_dir():
        return [f"Missing plugin root directory: {plugin_root}"]

    manifest_path = plugin_root / "plugin.json"
    plugin_version: str | None = None
    if not manifest_path.is_file():
        errors.append("Missing plugin.json")
    else:
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if not isinstance(manifest, dict):
                errors.append("plugin.json must be a JSON object")
            else:
                name = manifest.get("name")
                version = manifest.get("version")
                logo = manifest.get("logo")
                if not isinstance(name, str) or not name.strip():
                    errors.append("plugin.json 'name' must be a non-empty string")
                if not isinstance(version, str) or not version.strip():
                    errors.append("plugin.json 'version' must be a non-empty string")
                else:
                    plugin_version = version
                if not isinstance(logo, str) or not logo.strip():
                    errors.append("plugin.json 'logo' must be a non-empty string")
                else:
                    logo_target = (plugin_root / logo).resolve()
                    try:
                        logo_target.relative_to(plugin_root.resolve())
                    except ValueError:
                        errors.append(f"plugin.json logo escapes plugin root: {logo}")
                    else:
                        if not logo_target.is_file():
                            errors.append(f"plugin.json logo target missing: {logo}")
        except json.JSONDecodeError as exc:
            errors.append(f"Invalid JSON in plugin.json: {exc}")

    if (plugin_root / ".cursor-plugin").exists():
        errors.append("Forbidden directory exists: .cursor-plugin")

    if (plugin_root / "rules").exists():
        errors.append("Forbidden directory exists: rules")

    allowed_top_level = REPO_RESERVED_ENTRIES | set(expected_lock.managed_entries)
    for child in sorted(plugin_root.iterdir(), key=lambda p: p.name):
        if child.name.startswith(".") or child.name == "rules":
            continue
        if child.name not in allowed_top_level:
            errors.append(f"Unexpected top-level entry: {child.name}")

    if not overlays_dir.is_dir():
        errors.append(f"Missing overlays directory: {overlays_dir}")
    else:
        for dirpath, _, filenames in os.walk(overlays_dir, followlinks=False):
            for filename in sorted(filenames):
                overlay_file = Path(dirpath) / filename
                rel = overlay_file.relative_to(overlays_dir)
                target_file = plugin_root / rel
                if not target_file.is_file():
                    errors.append(f"Overlay file missing at plugin root: {rel.as_posix()}")
                elif overlay_file.read_bytes() != target_file.read_bytes():
                    errors.append(f"Overlay file out of sync with plugin root: {rel.as_posix()}")

    poteto_agent = plugin_root / "agents/poteto-agent.md"
    if not poteto_agent.is_file():
        errors.append("Missing agents/poteto-agent.md")
    else:
        model = _extract_frontmatter_model(poteto_agent.read_text(encoding="utf-8"))
        if model not in ALLOWED_ANTIGRAVITY_MODELS:
            errors.append(
                f"Invalid model in agents/poteto-agent.md: {model!r} "
                f"(expected one of {sorted(ALLOWED_ANTIGRAVITY_MODELS)})"
            )

    bundled_skills = list_bundled_skills(plugin_root)
    for rule in BANNER_RULES:
        for file_path in sorted(plugin_root.glob(rule.relative_glob)):
            if not file_path.is_file():
                continue
            rel = file_path.relative_to(plugin_root)
            text = file_path.read_text(encoding="utf-8")
            lines = text.splitlines()
            count = sum(1 for line in lines if line == rule.banner_line)
            if count > 1:
                errors.append(f"Duplicate adapter banner in {rel.as_posix()}")
            raw_text = strip_banner(text, rule.banner_line)
            should_have = rule.predicate(rel, raw_text, bundled_skills)
            if should_have and count == 0:
                errors.append(f"Missing adapter banner in {rel.as_posix()}")
            elif not should_have and count > 0:
                errors.append(f"Orphaned adapter banner in {rel.as_posix()}")

    all_banners = {rule.banner_line for rule in BANNER_RULES}
    resolved_root = plugin_root.resolve()
    for entry_name in expected_lock.managed_entries:
        if entry_name in REPO_RESERVED_ENTRIES:
            errors.append(f"Managed entry collides with reserved path: {entry_name}")
            continue
        entry_path = plugin_root / entry_name
        if entry_path.is_symlink():
            errors.append(f"Forbidden symlink: {entry_name}")
            continue
        if not entry_path.exists():
            errors.append(f"Managed entry missing: {entry_name}")
            continue
        if entry_path.is_file():
            _validate_managed_file(entry_path, entry_name, resolved_root, all_banners, errors)
            continue

        for dirpath, dirnames, filenames in os.walk(entry_path, followlinks=False):
            current_dir = Path(dirpath)
            for dirname in list(dirnames):
                child_dir = current_dir / dirname
                rel_str = child_dir.relative_to(plugin_root).as_posix()
                if child_dir.is_symlink():
                    errors.append(f"Forbidden symlink: {rel_str}")
                    dirnames.remove(dirname)
                    continue
                if dirname in FORBIDDEN_NAMES:
                    errors.append(f"Forbidden directory: {rel_str}")
                    dirnames.remove(dirname)

            for filename in sorted(filenames):
                child_file = current_dir / filename
                rel_str = child_file.relative_to(plugin_root).as_posix()
                _validate_managed_file(child_file, rel_str, resolved_root, all_banners, errors)

    for req_exec in sorted(REQUIRED_EXECUTABLES):
        req_path = plugin_root / req_exec
        if req_path.is_file() and not (req_path.stat().st_mode & 0o111):
            errors.append(f"Known script missing executable bit: {req_exec}")

    if plugin_version is not None and expected_lock.version != plugin_version:
        errors.append(
            f"Lock version ({expected_lock.version}) does not match "
            f"plugin.json version ({plugin_version})"
        )

    return errors


def _collect_managed_files(root: Path, managed_entries: tuple[str, ...]) -> dict[str, Path]:
    files: dict[str, Path] = {}
    for entry_name in managed_entries:
        entry_path = root / entry_name
        if not entry_path.exists() or entry_path.is_symlink():
            continue
        if entry_path.is_file():
            files[entry_name] = entry_path
            continue
        for dirpath, _, filenames in os.walk(entry_path, followlinks=False):
            for filename in filenames:
                path = Path(dirpath) / filename
                rel = path.relative_to(root).as_posix()
                files[rel] = path
    return files


def diff_managed_trees(
    existing_root: Path,
    existing_entries: tuple[str, ...],
    staged_root: Path,
    staged_entries: tuple[str, ...],
) -> tuple[list[str], list[str]]:
    old_files = _collect_managed_files(existing_root, existing_entries)
    new_files = _collect_managed_files(staged_root, staged_entries)
    all_keys = sorted(set(old_files) | set(new_files))
    changed: list[str] = []
    details: list[str] = []

    for rel in all_keys:
        old_path = old_files.get(rel)
        new_path = new_files.get(rel)
        if old_path is None:
            changed.append(rel)
            details.append(f"A {rel}")
            continue
        if new_path is None:
            changed.append(rel)
            details.append(f"D {rel}")
            continue

        old_bytes = old_path.read_bytes()
        new_bytes = new_path.read_bytes()
        old_exec = bool(old_path.stat().st_mode & 0o111)
        new_exec = bool(new_path.stat().st_mode & 0o111)

        if old_bytes != new_bytes or old_exec != new_exec:
            changed.append(rel)
            if old_exec != new_exec:
                details.append(
                    f"M {rel} (mode {'+x' if old_exec else '-x'} -> {'+x' if new_exec else '-x'})"
                )
            if old_bytes != new_bytes:
                try:
                    old_lines = old_bytes.decode("utf-8").splitlines(keepends=True)
                    new_lines = new_bytes.decode("utf-8").splitlines(keepends=True)
                    udiff = list(
                        difflib.unified_diff(
                            old_lines,
                            new_lines,
                            fromfile=f"a/{rel}",
                            tofile=f"b/{rel}",
                            n=2,
                        )
                    )
                    details.extend(line.rstrip("\n") for line in udiff[:80])
                    if len(udiff) > 80:
                        details.append(f"... ({len(udiff) - 80} more diff lines truncated)")
                except UnicodeDecodeError:
                    details.append(f"M {rel} (binary files differ)")

    return changed, details


def _banner_rule_for_path(rel_str: str) -> BannerRule | None:
    rel_path = Path(rel_str)
    for rule in BANNER_RULES:
        if rel_path.match(rule.relative_glob):
            return rule
    return None


def compute_drift(
    upstream_dir: Path,
    repo_root: Path,
    overlays_dir: Path,
    lock: UpstreamLock,
) -> tuple[dict[str, str | None], list[DriftItem]]:
    updated_watched: dict[str, str | None] = {}
    drift_items: list[DriftItem] = []

    for rel_str, prev_sha in lock.watched_sha256.items():
        upstream_file = upstream_dir / rel_str
        if upstream_file.is_file():
            upstream_bytes = upstream_file.read_bytes()
            curr_sha: str | None = sha256_bytes(upstream_bytes)
        else:
            upstream_bytes = None
            curr_sha = None

        updated_watched[rel_str] = curr_sha
        if curr_sha == prev_sha:
            continue

        diff_text: str | None = None
        is_overlaid = (overlays_dir / rel_str).is_file()
        existing_file = repo_root / rel_str
        if (
            not is_overlaid
            and prev_sha is not None
            and upstream_bytes is not None
            and existing_file.is_file()
        ):
            try:
                old_text = existing_file.read_text(encoding="utf-8")
                rule = _banner_rule_for_path(rel_str)
                if rule is not None:
                    old_text = strip_banner(old_text, rule.banner_line)
                new_text = upstream_bytes.decode("utf-8")
                diff_lines = list(
                    difflib.unified_diff(
                        old_text.splitlines(keepends=True),
                        new_text.splitlines(keepends=True),
                        fromfile=f"a/{rel_str}",
                        tofile=f"b/{rel_str}",
                        n=3,
                    )
                )
                diff_text = "".join(diff_lines)
            except UnicodeDecodeError:
                diff_text = None

        drift_items.append(
            DriftItem(
                path=rel_str,
                previous_sha256=prev_sha,
                current_sha256=curr_sha,
                diff=diff_text,
            )
        )

    return updated_watched, drift_items


def _upstream_diff_url(repo: str, prev_commit: str | None, curr_commit: str | None) -> str | None:
    if prev_commit and curr_commit and prev_commit != curr_commit:
        return f"https://github.com/{repo}/compare/{prev_commit}...{curr_commit}"
    if curr_commit:
        return f"https://github.com/{repo}/commit/{curr_commit}"
    return None


def render_pr_body(report: SyncReport, lock: UpstreamLock, overlays_dir: Path) -> str:
    lines: list[str] = ["## Why", ""]
    diff_url = _upstream_diff_url(lock.repo, report.previous_commit, report.current_commit)
    if diff_url:
        lines.append(f"Sync `pstack` from `{lock.repo}` ({diff_url}).")
    else:
        lines.append(f"Sync `pstack` from `{lock.repo}`.")

    lines.extend(["", "## What changed", ""])
    if report.previous_version != report.current_version:
        lines.append(f"- Version: `{report.previous_version}` to `{report.current_version}`.")
    else:
        lines.append(f"- Version: `{report.current_version}` (unchanged).")
    if report.current_commit:
        prev_short = report.previous_commit[:12] if report.previous_commit else "none"
        lines.append(f"- Upstream commit: `{prev_short}` to `{report.current_commit[:12]}`.")
    lines.append(f"- Changed files: {len(report.changed_files)}.")
    if report.added_skills:
        lines.append(f"- Added skills: {', '.join(f'`{s}`' for s in report.added_skills)}.")
    if report.removed_skills:
        lines.append(f"- Removed skills: {', '.join(f'`{s}`' for s in report.removed_skills)}.")

    if report.drift_items:
        lines.extend(["", "## Adapter drift", ""])
        lines.append(
            "Upstream modified files that affect the Antigravity adapter. Review before merging:"
        )
        for item in report.drift_items:
            if (overlays_dir / item.path).is_file():
                review_hint = (
                    f"review via {diff_url}" if diff_url else "review upstream commit diff"
                )
                lines.append(
                    f"- `{item.path}` changed upstream (overridden by `overlays/{item.path}`, {review_hint})."
                )
            elif item.current_sha256 is None:
                lines.append(f"- `{item.path}` was removed upstream.")
            elif item.previous_sha256 is None:
                lines.append(f"- `{item.path}` baseline hash recorded (`{item.current_sha256[:12]}`).")
            else:
                lines.append(
                    f"- `{item.path}` changed (`{item.previous_sha256[:12]}` to `{item.current_sha256[:12]}`)."
                )

    lines.extend(
        [
            "",
            "## Verification",
            "",
            "- `python3 scripts/sync-upstream.py verify`",
            "- `python3 -m unittest discover -s scripts -p 'test_*.py'`",
        ]
    )
    return "\n".join(lines) + "\n"


def fetch_upstream_sparse(repo: str, subpath: str, ref: str) -> tuple[Path, Path, str]:
    tmp_dir = Path(tempfile.mkdtemp(prefix="pstack-upstream-"))
    remote_url = f"https://github.com/{repo}.git"
    try:
        commands = [
            ["git", "-C", str(tmp_dir), "init", "-q"],
            ["git", "-C", str(tmp_dir), "remote", "add", "origin", remote_url],
            ["git", "-C", str(tmp_dir), "sparse-checkout", "set", "--cone", subpath],
            ["git", "-C", str(tmp_dir), "fetch", "--depth=1", "--filter=blob:none", "origin", ref],
            ["git", "-C", str(tmp_dir), "checkout", "-q", "FETCH_HEAD"],
        ]
        for cmd in commands:
            subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        rev = subprocess.run(
            ["git", "-C", str(tmp_dir), "rev-parse", "FETCH_HEAD"],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        upstream_subpath = tmp_dir / subpath
        if not upstream_subpath.is_dir():
            raise ValueError(f"Upstream subpath not found after sparse checkout: {subpath}")
        return tmp_dir, upstream_subpath, rev.stdout.strip()
    except BaseException:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise


def apply_staged_entries(
    repo_root: Path,
    stage_dir: Path,
    old_managed_entries: tuple[str, ...],
    new_managed_entries: tuple[str, ...],
    lock_path: Path,
    new_lock: UpstreamLock,
) -> None:
    backup_dir = Path(tempfile.mkdtemp(prefix=".pstack-backup-", dir=repo_root))
    moved_to_backup: list[str] = []
    installed_from_stage: list[str] = []
    try:
        for name in sorted(set(old_managed_entries) | set(new_managed_entries)):
            existing = repo_root / name
            if existing.exists() or existing.is_symlink():
                os.rename(existing, backup_dir / name)
                moved_to_backup.append(name)

        for name in new_managed_entries:
            os.rename(stage_dir / name, repo_root / name)
            installed_from_stage.append(name)

        save_lock(lock_path, new_lock)
    except BaseException:
        for name in reversed(installed_from_stage):
            installed = repo_root / name
            if installed.exists() or installed.is_symlink():
                os.rename(installed, stage_dir / name)
        for name in reversed(moved_to_backup):
            backed_up = backup_dir / name
            if backed_up.exists() or backed_up.is_symlink():
                os.rename(backed_up, repo_root / name)
        shutil.rmtree(backup_dir, ignore_errors=True)
        raise
    shutil.rmtree(backup_dir)


def default_repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def run_sync(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root).resolve()
    lock_path = repo_root / "upstream.json"
    overlays_dir = repo_root / "overlays"

    lock = load_lock(lock_path)

    fetch_tmp: Path | None = None
    stage_dir: Path | None = None
    try:
        if args.upstream_dir:
            upstream_dir = Path(args.upstream_dir).resolve()
            if not upstream_dir.is_dir():
                raise ValueError(f"Upstream directory not found: {upstream_dir}")
            resolved_commit = args.commit if args.commit is not None else lock.commit
        else:
            ref = args.ref or lock.branch
            fetch_tmp, upstream_dir, fetched_sha = fetch_upstream_sparse(
                lock.repo, lock.subpath, ref
            )
            resolved_commit = args.commit if args.commit is not None else fetched_sha

        stage_dir = Path(tempfile.mkdtemp(prefix=".pstack-stage-", dir=repo_root))
        copy_tree_preserving_modes(upstream_dir, stage_dir)
        manifest = promote_manifest(stage_dir)
        overlay_tree(overlays_dir, stage_dir)
        apply_banner_rules(stage_dir)

        new_managed_entries = validate_managed_entries(
            sorted(p.name for p in stage_dir.iterdir()),
            "Staged tree",
        )

        new_version = str(manifest.get("version", ""))
        updated_watched, drift_items = compute_drift(
            upstream_dir=upstream_dir,
            repo_root=repo_root,
            overlays_dir=overlays_dir,
            lock=lock,
        )
        new_lock = UpstreamLock(
            repo=lock.repo,
            branch=lock.branch,
            subpath=lock.subpath,
            commit=resolved_commit,
            version=new_version,
            managed_entries=new_managed_entries,
            watched_sha256=updated_watched,
        )

        validation_errors = validate_tree(stage_dir, overlays_dir, new_lock)
        if validation_errors:
            print("Staged plugin tree failed validation:", file=sys.stderr)
            for error in validation_errors:
                print(f"  - {error}", file=sys.stderr)
            return 1

        old_skills = list_bundled_skills(repo_root)
        new_skills = list_bundled_skills(stage_dir)
        changed_files, diff_lines = diff_managed_trees(
            repo_root,
            lock.managed_entries,
            stage_dir,
            new_managed_entries,
        )

        report = SyncReport(
            previous_version=lock.version,
            current_version=new_version,
            previous_commit=lock.commit,
            current_commit=resolved_commit,
            added_skills=sorted(new_skills - old_skills),
            removed_skills=sorted(old_skills - new_skills),
            changed_files=changed_files,
            drift_items=drift_items,
        )

        if args.report_json:
            report_path = Path(args.report_json)
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(json.dumps(asdict(report), indent=2) + "\n", encoding="utf-8")

        if args.pr_body_md:
            pr_body_path = Path(args.pr_body_md)
            pr_body_path.parent.mkdir(parents=True, exist_ok=True)
            pr_body_path.write_text(
                render_pr_body(report, new_lock, overlays_dir), encoding="utf-8"
            )

        if args.check:
            if changed_files or lock.managed_entries != new_managed_entries:
                print(f"Check failed: {len(changed_files)} file(s) differ from staged output.")
                if lock.managed_entries != new_managed_entries:
                    print(
                        f"Managed entries differ: {list(lock.managed_entries)} -> "
                        f"{list(new_managed_entries)}"
                    )
                for line in diff_lines:
                    print(line)
                return 1
            print(f"Check passed: plugin root ({new_version}) matches staged output.")
            return 0

        apply_staged_entries(
            repo_root=repo_root,
            stage_dir=stage_dir,
            old_managed_entries=lock.managed_entries,
            new_managed_entries=new_managed_entries,
            lock_path=lock_path,
            new_lock=new_lock,
        )

        print(
            f"Synced pstack {lock.version} -> {new_version} "
            f"({len(changed_files)} changed, {len(drift_items)} drift item(s))."
        )
        return 0
    finally:
        if stage_dir is not None and stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)
        if fetch_tmp is not None and fetch_tmp.exists():
            shutil.rmtree(fetch_tmp, ignore_errors=True)


def run_verify(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root).resolve()
    lock_path = repo_root / "upstream.json"
    overlays_dir = repo_root / "overlays"

    try:
        lock = load_lock(lock_path)
    except ValueError as exc:
        print(f"Verify failed: {exc}", file=sys.stderr)
        return 1

    errors = validate_tree(repo_root, overlays_dir, lock)
    if errors:
        print(f"Verify failed with {len(errors)} error(s):", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1

    skills_count = len(list_bundled_skills(repo_root))
    overlay_count = sum(1 for p in overlays_dir.rglob("*") if p.is_file())
    print(
        f"Verify passed: pstack {lock.version} "
        f"({skills_count} skills, {overlay_count} overlays, {len(lock.managed_entries)} managed entries)."
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Sync and verify Google Antigravity's pstack plugin against cursor/plugins."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    sync_parser = subparsers.add_parser("sync", help="Sync pstack from upstream and apply overlays.")
    sync_parser.add_argument("--repo-root", default=str(default_repo_root()))
    sync_parser.add_argument("--upstream-dir", default=None)
    sync_parser.add_argument("--ref", default=None)
    sync_parser.add_argument("--commit", default=None)
    sync_parser.add_argument("--check", action="store_true")
    sync_parser.add_argument("--report-json", default=None)
    sync_parser.add_argument("--pr-body-md", default=None)
    sync_parser.set_defaults(func=run_sync)

    verify_parser = subparsers.add_parser(
        "verify", help="Validate the root plugin tree, overlays/, and upstream.json."
    )
    verify_parser.add_argument("--repo-root", default=str(default_repo_root()))
    verify_parser.set_defaults(func=run_verify)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (ValueError, subprocess.CalledProcessError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
