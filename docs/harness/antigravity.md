# pstack in Google Antigravity

pstack skills are authored using Cursor tool, model, and path names. In Google Antigravity (CLI, IDE, and App), read this file once per session and map every Cursor name in a skill using the tables below. `<pstack>` means the installed plugin root (`~/.gemini/config/plugins/pstack` globally, or `.agents/plugins/pstack` in a workspace). If a Cursor parameter has no Antigravity equivalent, omit it and note why. Never pass a field or model slug that an Antigravity tool schema rejects.

## Tools

| Cursor | Antigravity |
| --- | --- |
| `Task` | `invoke_subagent` (pass `TypeName`, `Role`, `Prompt`, optional `Model`, optional `Workspace`). For multi-stage pipelines or large scripted fan-outs, `run_workflow` may also be used. |
| `AskQuestion` | `ask_question`. For simple yes/no confirmations or non-interactive runs, ask in plain text. |
| Open a todolist, or copy steps into the todolist tool | `update_steps` (`steps: [{ title, status }]`, 3 to 12 concise steps). If a playbook has more than 12 steps, group minor items into 3-12 phases in `update_steps` and track granular sub-steps in your reply or scratch notes. |
| Run another pstack skill (`/name` or "the **name** skill") | Use `read_file` on `<pstack>/skills/<name>/SKILL.md` and follow its instructions directly. Note: `/swarm` in Antigravity's UI invokes Antigravity's built-in native swarm coordinator; inside a pstack workflow, read `<pstack>/skills/swarm/SKILL.md` directly instead of calling the `swarm` tool unless the user explicitly invoked native `/swarm`. |
| `Grep`, `Glob`, `Read` | `read_file` and `run_command` (using `rg` / `fd` / `find`), or delegate broad searches to the `research` subagent. |

## Subagent fields

| Cursor | Antigravity (`invoke_subagent`) |
| --- | --- |
| `subagent_type: generalPurpose` | `TypeName: "self"` |
| `poteto-agent`, `comment-sicko` | `TypeName: "poteto-agent"` / `TypeName: "comment-sicko"` (check your session's `<subagents>` list for exact namespaced `TypeName`, e.g. `pstack:poteto-agent` if prefixed; if absent, call `define_subagent` from `<pstack>/agents/<name>.md` or use `TypeName: "self"` and instruct it to read `<pstack>/agents/<name>.md` first). |
| `readonly: true` or `readonly/Ask` | `TypeName: "research"` (runs in a read-only sandbox with no write tools). |
| `readonly: false` | `TypeName: "self"` (or `poteto-agent`), which retains write tools and MCP access. |
| `environment: "cloud"` | `Workspace: "share"` (gives the subagent an isolated working copy sharing the repository's git storage, like a git worktree; use `Workspace: "branch"` when a separate clone is required). |
| `environment: "local"` | `Workspace: "inherit"` (or omit `Workspace`). |
| `cloud_base_branch: <b>` | Set `Workspace: "share"` (or `"branch"`) and instruct the subagent in `Prompt` to check out `<b>` before starting. |
| `run_in_background: true` | Omit. `invoke_subagent` runs asynchronously in the background by default and automatically resumes you when the subagent finishes or sends a message. Never poll in a loop. |
| `resume` | Call `send_message` with `Recipient: <conversationId>` (returned by `invoke_subagent`) to continue an existing subagent, or spawn a fresh subagent with the prior report and branch in `Prompt`. |
| `file_attachments` | List absolute file paths in `Prompt` so the subagent can read them with `read_file`. |

## Models

Antigravity's `invoke_subagent` `Model` field accepts **only** the enum tiers `"inherit"`, `"pro"`, `"flash"`, or `"flash_lite"`. Never pass Cursor vendor slugs (`claude-*`, `grok-*`, `gpt-*`, `gemini-4-*`) to `invoke_subagent`.

| Cursor | Antigravity |
| --- | --- |
| `claude-*` (`xhigh` / `high`), `gpt-*`, `grok-*`, `gemini-4-*` | `Model: "inherit"` by default (uses the user's selected frontier session model), or `Model: "pro"` when escalating from a lighter parent model. |
| Routine, mechanical, or bulk sweep tasks (`low` / `medium` effort) | `Model: "flash"` or `Model: "flash_lite"`. |
| `auto` or `inherit-parent` | `Model: "inherit"` (or omit `Model`). |
| Multi-model panels (`arena`, `interrogate`) | Dispatch Antigravity tier entries (`inherit`, `pro`, `flash`, `flash_lite`) via `invoke_subagent` (`Workspace: "share"` for code/repro isolation). Dispatch `codex:<model>[:<effort>]` entries concurrently via `run_command` calling `codex exec` (see `Codex CLI seats` below); `codex:*` counts as an OpenAI cross-vendor seat for `arena cross-judge pool`. When all seats use session model tiers, give each runner an explicit independent angle and note that in the synthesis report. |
| `codex:<model>[:<effort>]` (e.g. `codex:gpt-6.2-sol:medium`) | External Codex CLI executor via `run_command` (never pass to `invoke_subagent`). Parse into `-m <model>` and `-c model_reasoning_effort=<effort>`; if `:<effort>` is omitted, map `# budget` (`large` -> `xhigh`, `medium` -> `high`, `small` -> `medium`). |
| `pstack-models.mdc` (`~/.cursor/rules/pstack-models.mdc`) | Read `~/.gemini/config/plugins/pstack/rules/AGENTS.md` or `.agents/rules/pstack-models.md` if present; otherwise use the tier mappings above. |

### Codex CLI seats (`codex:<model>[:<effort>]`)

When a role entry is `codex:<model>[:<effort>]` (for example `codex:gpt-6.2-sol:medium`):

1. Write the seat's prompt/brief to a file `<brief_file>` (e.g. under the conversation scratch directory) and choose a separate `<out_file>` for the final message.
2. For `arena runners` and `interrogate reviewers`, create an isolated git worktree `<worktree_dir>` (copying uncommitted changes in scope for `interrogate`) and launch in the background (`WaitMsBeforeAsync: 500`, `NotificationTimeoutSeconds: 300`):
   `codex exec -m <model> -c model_reasoning_effort=<effort> -s workspace-write --ephemeral -C <worktree_dir> -o <out_file> - < <brief_file>`
3. For `arena cross-judge pool` (or other strictly read-only seats), launch:
   `codex exec -m <model> -c model_reasoning_effort=<effort> -s read-only --ephemeral -C <repo_dir> -o <out_file> - < <brief_file>`
4. Follow the terminal sandbox policy: try sandboxed first, and if blocked by network or `~/.codex` access, retry with `BypassSandbox: true` keeping `toolSummary` identical. Keep `codex exec` as the direct leading command without wrappers or `$()` so prefix approval applies.
5. Pass `--skip-git-repo-check` only when `<dir>` is not a Git repository. Clean up temporary worktrees after synthesis/verification, keeping only changes the user asked for. If the command fails or is rejected, record the seat as a dropout with the error.

## setup-pstack

Antigravity loads Markdown rules from `AGENTS.md` / `GEMINI.md` and plugin `rules/AGENTS.md` (it does not read `.mdc` files). When running `/setup-pstack`:

1. Offer Antigravity's model tiers (`inherit`, `pro`, `flash`, `flash_lite`) and optional external `codex:<model>[:<effort>]` seats (preserve any existing `codex:*` role choices unless the user asks to change them) across the three budgets (`large` -> `pro` / `inherit` / `xhigh`, `medium` -> `inherit` / `flash` / `high`, `small` -> `flash` / `flash_lite` / `medium`).
2. Confirm with `ask_question`.
3. Write the chosen role-to-tier table (plain Markdown, no `.mdc` frontmatter) to `~/.gemini/config/plugins/pstack/rules/AGENTS.md` (global) or `.agents/rules/pstack-models.md` (project-only).

## Paths

| Cursor | Antigravity |
| --- | --- |
| `.cursor/skills/`, `~/.cursor/skills/` | `.agents/skills/`, `~/.agents/skills/` (and `~/.gemini/config/plugins/pstack/skills/`). |
| `~/.cursor/plugins/`, `.cursor-plugin/plugin.json` | `~/.gemini/config/plugins/pstack/` (global) or `.agents/plugins/pstack/` (workspace), with `plugin.json` at the plugin root. |
| `.cursor/rules/*.mdc`, always-applied rule | `AGENTS.md` / `GEMINI.md`, `.agents/rules/*.md`, or `~/.gemini/config/plugins/pstack/rules/AGENTS.md`. |
| `agent-transcripts` in `~/.cursor/projects/<slug>/agent-transcripts/` | `<appDataDir>/brain/<conversation-id>/.system_generated/logs/transcript.jsonl` (compact) and `transcript_full.jsonl` (full), where `<appDataDir>` is `~/.gemini/antigravity-cli` (CLI), `~/.gemini/antigravity` (App), or `~/.gemini/antigravity-ide` (IDE). You can also use the `conversations` skill to query local conversation metadata. |

## Cursor-only features

Antigravity does not include Cursor Automations, Bugbot triggers, Cursor Cloud Agent dashboards, `cursor-team-kit` (`/deslop`, `control-ui`, `control-cli`), or a built-in PR tool. When a playbook step requires a Cursor-only service with no local substitute, output one line: `Skipped in Antigravity: <step>. <reason>.` and continue.

| Cursor | Antigravity |
| --- | --- |
| `/deslop` from `cursor-team-kit` | Run pstack's own `unslop` and `no-comments` skills instead. |
| `control-ui` / `control-cli` from `cursor-team-kit` | Use project verification scripts, CLI execution via `run_command`, or Antigravity browser tools (`/browser`) when available; otherwise skip with the one-line note. |
| Cursor Automations (`api2.cursor.sh/automations`, routines, webhook wakes) | Use `schedule` for in-session timers/cron when applicable; skip cloud routine/webhook steps with the one-line note. |
| Bugbot | Triage existing GitHub PR review threads via `gh`; skip steps that trigger or wait for Bugbot when absent. |
| Cloud Agent remote machines/dashboards | Map `environment: "cloud"` to `Workspace: "share"` locally; skip remote dashboard status checks. |
| Built-in PR tool | Use `gh` CLI (`gh pr create`, `gh pr view`, `gh pr merge`) via `run_command`. |
