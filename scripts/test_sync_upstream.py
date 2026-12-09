from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
SYNC_SCRIPT = REPO_ROOT / "scripts" / "sync-upstream.py"

AGENT_BANNER = (
    "In Google Antigravity, read [the Antigravity adapter](../docs/harness/antigravity.md) "
    "before invoking any tools or skills."
)
SKILL_BANNER = (
    "In Google Antigravity, read [the Antigravity adapter](../../docs/harness/antigravity.md) "
    "once per session before following this skill. It maps Cursor tools, subagent fields, "
    "model slugs, and paths to Antigravity."
)

CURSOR_POTETO_AGENT = """---
name: poteto-agent
description: Upstream Cursor poteto subagent.
is_background: true
model: claude-opus-5-5-xhigh-fast
---

# Poteto subagent

Follow ~/.cursor/plugins/pstack/skills/poteto-mode/SKILL.md.
"""

UPSTREAM_README = """# pstack

Upstream Cursor plugin README.
"""

RESERVED_COPY_ENTRIES = (".github", ".gitignore", "overlays", "scripts")


def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SYNC_SCRIPT), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )


def strip_exact_banner(text: str, banner: str) -> str:
    return text.replace(banner + "\n\n", "", 1).replace(banner + "\n", "", 1)


def copy_entry(src: Path, dst: Path) -> None:
    if src.is_dir():
        shutil.copytree(src, dst, symlinks=False, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    else:
        shutil.copy2(src, dst)


def load_managed_entries(root: Path) -> tuple[str, ...]:
    data = json.loads((root / "upstream.json").read_text(encoding="utf-8"))
    return tuple(data["managed_entries"])


def snapshot_entries(root: Path, entries: tuple[str, ...]) -> dict[str, tuple[bytes, bool]]:
    result: dict[str, tuple[bytes, bool]] = {}
    for entry_name in entries:
        entry_path = root / entry_name
        if not entry_path.exists():
            continue
        if entry_path.is_file():
            result[entry_name] = (
                entry_path.read_bytes(),
                bool(entry_path.stat().st_mode & 0o111),
            )
            continue
        for dirpath, dirnames, filenames in os.walk(entry_path, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
            for filename in sorted(filenames):
                if filename.endswith(".pyc"):
                    continue
                path = Path(dirpath) / filename
                rel = path.relative_to(root).as_posix()
                result[rel] = (path.read_bytes(), bool(path.stat().st_mode & 0o111))
    return result


def build_synthetic_upstream(source_root: Path, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for entry_name in load_managed_entries(source_root):
        copy_entry(source_root / entry_name, dst / entry_name)

    cursor_plugin_dir = dst / ".cursor-plugin"
    cursor_plugin_dir.mkdir(parents=True, exist_ok=True)
    shutil.move(str(dst / "plugin.json"), str(cursor_plugin_dir / "plugin.json"))

    (dst / "docs" / "harness" / "antigravity.md").unlink()
    (dst / "agents" / "poteto-agent.md").write_text(CURSOR_POTETO_AGENT, encoding="utf-8")
    (dst / "README.md").write_text(UPSTREAM_README, encoding="utf-8")
    (dst / ".gitignore").write_text("node_modules/\n.DS_Store\n*.log\n", encoding="utf-8")

    comment_sicko = dst / "agents" / "comment-sicko.md"
    comment_sicko.write_text(
        strip_exact_banner(comment_sicko.read_text(encoding="utf-8"), AGENT_BANNER),
        encoding="utf-8",
    )

    for skill_md in sorted(dst.glob("skills/*/SKILL.md")):
        raw = strip_exact_banner(skill_md.read_text(encoding="utf-8"), SKILL_BANNER)
        skill_md.write_text(raw, encoding="utf-8")


def build_temp_repo(dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for entry_name in load_managed_entries(REPO_ROOT):
        copy_entry(REPO_ROOT / entry_name, dst / entry_name)
    for entry_name in RESERVED_COPY_ENTRIES:
        src = REPO_ROOT / entry_name
        if src.exists():
            copy_entry(src, dst / entry_name)
    shutil.copy2(REPO_ROOT / "upstream.json", dst / "upstream.json")


class SyncUpstreamTests(unittest.TestCase):
    def test_round_trip_fidelity_and_reserved_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            upstream = tmp_path / "upstream"
            repo = tmp_path / "repo"
            build_synthetic_upstream(REPO_ROOT, upstream)
            build_temp_repo(repo)

            managed = load_managed_entries(REPO_ROOT)
            reserved_before = snapshot_entries(repo, RESERVED_COPY_ENTRIES)

            check_res = run_cli(
                "sync",
                "--repo-root",
                str(repo),
                "--upstream-dir",
                str(upstream),
                "--check",
            )
            self.assertEqual(
                check_res.returncode,
                0,
                msg=f"stdout:\n{check_res.stdout}\nstderr:\n{check_res.stderr}",
            )

            sync_res = run_cli(
                "sync",
                "--repo-root",
                str(repo),
                "--upstream-dir",
                str(upstream),
            )
            self.assertEqual(
                sync_res.returncode,
                0,
                msg=f"stdout:\n{sync_res.stdout}\nstderr:\n{sync_res.stderr}",
            )
            self.assertEqual(
                snapshot_entries(repo, managed),
                snapshot_entries(REPO_ROOT, managed),
            )
            self.assertEqual(
                snapshot_entries(repo, RESERVED_COPY_ENTRIES),
                reserved_before,
            )

    def test_sync_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            upstream = tmp_path / "upstream"
            repo = tmp_path / "repo"
            report2 = tmp_path / "report2.json"
            build_synthetic_upstream(REPO_ROOT, upstream)
            build_temp_repo(repo)

            commit_sha = "1111111111111111111111111111111111111111"
            first = run_cli(
                "sync",
                "--repo-root",
                str(repo),
                "--upstream-dir",
                str(upstream),
                "--commit",
                commit_sha,
            )
            self.assertEqual(first.returncode, 0, msg=first.stderr)
            managed_after_first = load_managed_entries(repo)
            snap_after_first = snapshot_entries(repo, managed_after_first)
            lock_after_first = (repo / "upstream.json").read_text(encoding="utf-8")

            second = run_cli(
                "sync",
                "--repo-root",
                str(repo),
                "--upstream-dir",
                str(upstream),
                "--commit",
                commit_sha,
                "--report-json",
                str(report2),
            )
            self.assertEqual(second.returncode, 0, msg=second.stderr)
            self.assertEqual(snapshot_entries(repo, load_managed_entries(repo)), snap_after_first)
            self.assertEqual(
                (repo / "upstream.json").read_text(encoding="utf-8"),
                lock_after_first,
            )
            report_data = json.loads(report2.read_text(encoding="utf-8"))
            self.assertEqual(report_data["changed_files"], [])
            self.assertEqual(report_data["drift_items"], [])

    def test_managed_entry_addition_and_removal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            upstream = tmp_path / "upstream"
            repo = tmp_path / "repo"
            build_synthetic_upstream(REPO_ROOT, upstream)
            build_temp_repo(repo)

            reserved_before = snapshot_entries(repo, RESERVED_COPY_ENTRIES)
            hooks_payload = '{"hooks": []}\n'
            (upstream / "hooks.json").write_text(hooks_payload, encoding="utf-8")

            add_res = run_cli(
                "sync",
                "--repo-root",
                str(repo),
                "--upstream-dir",
                str(upstream),
            )
            self.assertEqual(add_res.returncode, 0, msg=add_res.stderr)
            self.assertTrue((repo / "hooks.json").is_file())
            self.assertEqual((repo / "hooks.json").read_text(encoding="utf-8"), hooks_payload)
            self.assertIn("hooks.json", load_managed_entries(repo))
            self.assertEqual(snapshot_entries(repo, RESERVED_COPY_ENTRIES), reserved_before)

            verify_added = run_cli("verify", "--repo-root", str(repo))
            self.assertEqual(verify_added.returncode, 0, msg=verify_added.stderr)

            (upstream / "hooks.json").unlink()
            remove_res = run_cli(
                "sync",
                "--repo-root",
                str(repo),
                "--upstream-dir",
                str(upstream),
            )
            self.assertEqual(remove_res.returncode, 0, msg=remove_res.stderr)
            self.assertFalse((repo / "hooks.json").exists())
            self.assertNotIn("hooks.json", load_managed_entries(repo))
            self.assertEqual(snapshot_entries(repo, RESERVED_COPY_ENTRIES), reserved_before)

            verify_removed = run_cli("verify", "--repo-root", str(repo))
            self.assertEqual(verify_removed.returncode, 0, msg=verify_removed.stderr)

    def test_reserved_entry_collision_guard(self) -> None:
        for colliding_rel in ("scripts/evil.py", "overlays/x.md"):
            with self.subTest(colliding_rel=colliding_rel):
                with tempfile.TemporaryDirectory() as tmp:
                    tmp_path = Path(tmp)
                    upstream = tmp_path / "upstream"
                    repo = tmp_path / "repo"
                    build_synthetic_upstream(REPO_ROOT, upstream)
                    build_temp_repo(repo)

                    all_entries = load_managed_entries(repo) + RESERVED_COPY_ENTRIES + ("upstream.json",)
                    before = snapshot_entries(repo, all_entries)

                    bad_file = upstream / colliding_rel
                    bad_file.parent.mkdir(parents=True, exist_ok=True)
                    bad_file.write_text("collision\n", encoding="utf-8")

                    res = run_cli(
                        "sync",
                        "--repo-root",
                        str(repo),
                        "--upstream-dir",
                        str(upstream),
                    )
                    self.assertEqual(res.returncode, 1)
                    self.assertIn("collides with reserved path", res.stderr)
                    self.assertEqual(snapshot_entries(repo, all_entries), before)

    def test_drift_detection_and_pr_body(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            upstream = tmp_path / "upstream"
            repo = tmp_path / "repo"
            report_path = tmp_path / "report.json"
            pr_body_path = tmp_path / "pr-body.md"
            build_synthetic_upstream(REPO_ROOT, upstream)
            build_temp_repo(repo)

            base_commit = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
            next_commit = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
            baseline = run_cli(
                "sync",
                "--repo-root",
                str(repo),
                "--upstream-dir",
                str(upstream),
                "--commit",
                base_commit,
            )
            self.assertEqual(baseline.returncode, 0, msg=baseline.stderr)

            claude_doc = upstream / "docs" / "harness" / "claude-code.md"
            claude_doc.write_text(
                claude_doc.read_text(encoding="utf-8") + "\nNew upstream harness row.\n",
                encoding="utf-8",
            )
            poteto_agent = upstream / "agents" / "poteto-agent.md"
            poteto_agent.write_text(
                poteto_agent.read_text(encoding="utf-8") + "\nNew upstream delegate rule.\n",
                encoding="utf-8",
            )
            setup_skill = upstream / "skills" / "setup-pstack" / "SKILL.md"
            setup_skill.write_text(
                setup_skill.read_text(encoding="utf-8") + "\nNew budget tier guidance.\n",
                encoding="utf-8",
            )

            res = run_cli(
                "sync",
                "--repo-root",
                str(repo),
                "--upstream-dir",
                str(upstream),
                "--commit",
                next_commit,
                "--report-json",
                str(report_path),
                "--pr-body-md",
                str(pr_body_path),
            )
            self.assertEqual(res.returncode, 0, msg=res.stderr)

            report = json.loads(report_path.read_text(encoding="utf-8"))
            drift_by_path = {item["path"]: item for item in report["drift_items"]}
            self.assertEqual(
                set(drift_by_path.keys()),
                {
                    "docs/harness/claude-code.md",
                    "agents/poteto-agent.md",
                    "skills/setup-pstack/SKILL.md",
                },
            )
            self.assertIn("New upstream harness row.", drift_by_path["docs/harness/claude-code.md"]["diff"])
            self.assertIn("New budget tier guidance.", drift_by_path["skills/setup-pstack/SKILL.md"]["diff"])
            self.assertNotIn(SKILL_BANNER, drift_by_path["skills/setup-pstack/SKILL.md"]["diff"])
            self.assertIsNone(drift_by_path["agents/poteto-agent.md"]["diff"])

            pr_body = pr_body_path.read_text(encoding="utf-8")
            self.assertIn("## Adapter drift", pr_body)
            self.assertIn("docs/harness/claude-code.md", pr_body)
            self.assertIn("overlays/agents/poteto-agent.md", pr_body)
            self.assertIn("skills/setup-pstack/SKILL.md", pr_body)
            self.assertIn("python3 scripts/sync-upstream.py verify", pr_body)
            self.assertNotIn("`pstack/", pr_body)
            self.assertNotIn("overlays/pstack/", pr_body)
            self.assertIn(f"compare/{base_commit}...{next_commit}", pr_body)

    def test_banner_auto_injection_and_plain_skill_exclusion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            upstream = tmp_path / "upstream"
            repo = tmp_path / "repo"
            report_path = tmp_path / "report.json"
            build_synthetic_upstream(REPO_ROOT, upstream)
            build_temp_repo(repo)

            ask_dir = upstream / "skills" / "ask-trigger"
            ask_dir.mkdir(parents=True)
            (ask_dir / "SKILL.md").write_text(
                "---\nname: ask-trigger\ndescription: Triggers banner via AskQuestion.\n---\n\n"
                "# Ask trigger\n\nUse AskQuestion to confirm choices.\n",
                encoding="utf-8",
            )

            bold_dir = upstream / "skills" / "bold-skill-trigger"
            bold_dir.mkdir(parents=True)
            (bold_dir / "SKILL.md").write_text(
                "---\nname: bold-skill-trigger\ndescription: Triggers banner via bold skill ref.\n---\n\n"
                "# Bold skill trigger\n\nApply the **unslop** skill before finishing.\n",
                encoding="utf-8",
            )

            plain_dir = upstream / "skills" / "plain-skill"
            plain_dir.mkdir(parents=True)
            (plain_dir / "SKILL.md").write_text(
                "---\nname: plain-skill\ndescription: Plain skill with no Cursor triggers.\n---\n\n"
                "# Plain skill\n\nWrite short, direct sentences.\n",
                encoding="utf-8",
            )

            sync_res = run_cli(
                "sync",
                "--repo-root",
                str(repo),
                "--upstream-dir",
                str(upstream),
                "--report-json",
                str(report_path),
            )
            self.assertEqual(sync_res.returncode, 0, msg=sync_res.stderr)

            for name in ("ask-trigger", "bold-skill-trigger"):
                lines = (repo / "skills" / name / "SKILL.md").read_text(encoding="utf-8").splitlines()
                h1 = next(i for i, line in enumerate(lines) if line.startswith("# "))
                self.assertEqual(lines[h1 + 2], SKILL_BANNER)

            plain_text = (repo / "skills" / "plain-skill" / "SKILL.md").read_text(encoding="utf-8")
            self.assertNotIn(SKILL_BANNER, plain_text)

            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(
                report["added_skills"],
                ["ask-trigger", "bold-skill-trigger", "plain-skill"],
            )

            verify_res = run_cli("verify", "--repo-root", str(repo))
            self.assertEqual(verify_res.returncode, 0, msg=verify_res.stderr)

    def test_verify_catches_committed_rules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            build_temp_repo(repo)
            rules_dir = repo / "rules"
            rules_dir.mkdir(parents=True)
            (rules_dir / "AGENTS.md").write_text("# personal override\n", encoding="utf-8")

            res = run_cli("verify", "--repo-root", str(repo))
            self.assertEqual(res.returncode, 1)
            self.assertIn("Forbidden directory exists: rules", res.stderr)

    def test_verify_catches_overlay_drift(self) -> None:
        for rel_path in ("README.md", "docs/harness/antigravity.md"):
            with self.subTest(rel_path=rel_path):
                with tempfile.TemporaryDirectory() as tmp:
                    repo = Path(tmp) / "repo"
                    build_temp_repo(repo)
                    target = repo / rel_path
                    target.write_text(target.read_text(encoding="utf-8") + "\nDrift.\n", encoding="utf-8")

                    res = run_cli("verify", "--repo-root", str(repo))
                    self.assertEqual(res.returncode, 1)
                    self.assertIn(f"Overlay file out of sync with plugin root: {rel_path}", res.stderr)

    def test_verify_catches_cursor_model_slug_in_poteto_agent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            build_temp_repo(repo)
            for target in (
                repo / "agents" / "poteto-agent.md",
                repo / "overlays" / "agents" / "poteto-agent.md",
            ):
                updated = target.read_text(encoding="utf-8").replace(
                    "model: inherit",
                    "model: claude-opus-5-5-xhigh-fast",
                )
                target.write_text(updated, encoding="utf-8")

            res = run_cli("verify", "--repo-root", str(repo))
            self.assertEqual(res.returncode, 1)
            self.assertIn("Invalid model in agents/poteto-agent.md", res.stderr)

    def test_verify_catches_broken_adapter_link(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            build_temp_repo(repo)
            skill = repo / "skills" / "setup-pstack" / "SKILL.md"
            skill.write_text(
                skill.read_text(encoding="utf-8").replace(
                    "../../docs/harness/antigravity.md",
                    "../docs/harness/antigravity.md",
                ),
                encoding="utf-8",
            )

            res = run_cli("verify", "--repo-root", str(repo))
            self.assertEqual(res.returncode, 1)
            self.assertIn("Broken adapter link", res.stderr)

    def test_verify_catches_missing_executable_bit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            build_temp_repo(repo)
            script = repo / "skills" / "show-me-your-work" / "scripts" / "log.sh"
            script.chmod(script.stat().st_mode & ~(stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH))

            res = run_cli("verify", "--repo-root", str(repo))
            self.assertEqual(res.returncode, 1)
            self.assertIn("missing executable bit", res.stderr)

    def test_verify_catches_personal_users_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            build_temp_repo(repo)
            doc = repo / "docs" / "guide" / "README.md"
            doc.write_text(
                doc.read_text(encoding="utf-8") + "\nSee /Users/alice/local/notes.md\n",
                encoding="utf-8",
            )

            res = run_cli("verify", "--repo-root", str(repo))
            self.assertEqual(res.returncode, 1)
            self.assertIn("/Users/alice", res.stderr)

    def test_verify_catches_unexpected_top_level_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            build_temp_repo(repo)
            stray = repo / "pstack"
            stray.mkdir()
            (stray / "README.md").write_text("stray\n", encoding="utf-8")

            res = run_cli("verify", "--repo-root", str(repo))
            self.assertEqual(res.returncode, 1)
            self.assertIn("Unexpected top-level entry: pstack", res.stderr)


if __name__ == "__main__":
    unittest.main()
