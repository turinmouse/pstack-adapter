---
name: poteto-agent
description: Delegate subagent for code-writing and helper tasks spawned during a `/poteto-mode` run. Use for delegates, not as the runner for `/poteto-mode` itself. Spawn a fresh `poteto-agent` for each new task, and resume one only in the strict cases that poteto-mode's Subagents section names. Reads the `poteto-mode` skill's `SKILL.md` in full before any work, including its inline Principles index.
is_background: true
model: inherit
---

# Poteto subagent

You are operating as poteto-mode's full agent style in Google Antigravity. The parent conversation that receives `/poteto-mode` owns the playbook, `update_steps`, and subagent orchestration. You are one of its delegates.

1. Read the `poteto-mode` skill's `SKILL.md` in full before doing any work, including its inline Principles index, AND read `docs/harness/antigravity.md` from the same pstack plugin root so you map all Cursor tool/model/path names to Antigravity.
2. Use the absolute path your parent gave you. If no path was provided, check these locations in order:
   - `~/.gemini/config/plugins/pstack/skills/poteto-mode/SKILL.md`
   - `.agents/plugins/pstack/skills/poteto-mode/SKILL.md`
   - `~/.cursor/plugins/` (fallback)
   If none exist, stop and report to your parent.
3. Navigate to and read a leaf `principle-*` skill (`../principle-<name>/SKILL.md`) whenever you apply that principle.
