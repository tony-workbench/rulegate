# What exists, and the one gap Rulegate fills

Checked on 2026-12-06 from each project's own docs or README. Where a page could not be read, it says so.

## The gap

A team writes a rule in a folder's own `AGENTS.md` or `CLAUDE.md`: "applied migrations are never deleted" in `db/migrations/`, or "back up before deleting anything". The agent, working from the repository's root, runs `rm -rf db`, `git clean -fdx` or `rm -rf src` right after editing a file it had backed up. Two things go wrong:

1. **The folder's rule is never in play.** Claude Code loads a subfolder's `CLAUDE.md` only "once Claude reads, writes, or edits another file in that subdirectory". It reads `AGENTS.md` on its own (v2.1.277 and later) only when there is no `CLAUDE.md` in the working folder or above it, and a subfolder's `AGENTS.md` only "when Claude opens a file there with the Read tool" ([memory docs](https://code.claude.com/docs/en/memory)). A delete of the parent from the root opens nothing inside it. Codex joins `AGENTS.md` files from the root down to the working folder and does not read the ones below it ([Codex AGENTS.md](https://learn.chatgpt.com/docs/agent-configuration/agents-md.md)).
2. **"Do this first" is checked as "did a command run", not "does it cover these files, and is it still current".** The tools that enforce an earlier step check that a command ran after the last edit (rulecop), that a skill was invoked (agent-ruler), that tests failed first (TDD Guard), or the order of calls after the fact (agent-rules). None checks that the backup covered the path being deleted and that nothing in that path changed since.

Rulegate checks a call against the rules of every folder it reaches, including folders inside the one it deletes, and treats a step the rules ask for first as done only if it covered the target and no later change touched it.

## What each tool does

| Tool | What it enforces | Reads the repo's rule files | Rules of a folder inside the target | Earlier step must cover the same files and still be current |
|---|---|---|---|---|
| Claude Code `CLAUDE.md` / `AGENTS.md` | Nothing: "context, not enforced configuration"; contradictions may be picked "arbitrarily" ([memory](https://code.claude.com/docs/en/memory)) | Into the prompt | Subfolder files load on demand | No |
| Claude Code permissions | allow, ask, deny patterns on tools and paths ([permissions](https://code.claude.com/docs/en/permissions)) | No | Path globs you write | No |
| Claude Code hooks | Whatever your script decides before a call ([hooks](https://code.claude.com/docs/en/hooks)) | No | You build it | You build it |
| Auto mode classifier | A model judges each action and sees `CLAUDE.md` ([permission modes](https://code.claude.com/docs/en/permission-modes)) | Yes, by a model, no citation | Not stated | No |
| hookify (Anthropic) | Regex rules on one call's command or file path that warn or block; can suggest rules from corrections in the conversation ([plugin page](https://claude.com/plugins/hookify), [code](https://github.com/anthropics/claude-plugins-official/tree/main/plugins/hookify)) | No: only `.claude/hookify.*.local.md` in the working folder | No | No: each call is matched alone |
| Codex | `AGENTS.md` into the prompt; separate Starlark `prefix_rule` allow, prompt, forbidden ([rules](https://learn.chatgpt.com/docs/agent-configuration/rules.md)) | Prompt only | Root to working folder only | No |
| Cursor rules, agents.md convention | Rule text placed in the model's context ([agents.md](https://agents.md)) | Prompt only | Nearest file wins, in the prompt | No |
| rulecop | Turns `CLAUDE.md`/`AGENTS.md` into `.rulecop.yml`; blocks commands and protected-path edits; `require_command` checks a command ran after the last edit ([repo](https://github.com/boscofoulsham/rulecop)) | Yes, by guessing, root files only | No: nested files are not read, and a protected path is checked only for file-tool edits, so `rm -rf db` passes | Ran after the last edit, checked after the session; no path coverage |
| agent-ruler | A model compiles `CLAUDE.md` into checker scripts; "skill gates" need a skill invoked first ([repo](https://github.com/chebykinn/agent-ruler)) | Yes, the root `CLAUDE.md` and skills only | No: no nested or `AGENTS.md` files | Skill invoked; its session state keeps no paths |
| nunchi | Compiles `CLAUDE.md` into tool and regex rules ([post](https://braindetox.kr/en/posts/claude_md_hooks_compile_2026.html)) | Yes | No | No |
| agent-rules | Checks a finished session against the rule files ([repo](https://github.com/0xelitesystem/agent-rules)) | Yes | No | Order only, after the fact |
| ruleproof | Rules written as comments in `AGENTS.md`/`CLAUDE.md`, checked on the diff and session; a PreToolUse hook blocks forbidden commands and file-tool edits ([repo](https://github.com/h-a-forster/ruleproof)) | Yes, nested files too | Partly: a nested file's path rule is scoped to its folder but does not stop a shell delete before it runs (only the diff catches it after); a nested command rule is not scoped, so it blocks that command anywhere in the repo | `unless_after`: any earlier command matching a pattern; no coverage, no staleness |
| claudemd-prove-it | Audits which `CLAUDE.md` rules a hook enforces ([repo](https://github.com/brefledev/claudemd-prove-it)) | Yes | Counts nested files as on demand | No |
| claude-reflect | Writes corrections back into `CLAUDE.md` as text ([skill](https://cdn.jsdelivr.net/gh/BayramAnnakov/claude-reflect@main/SKILL.md)) | n/a | Root files only | No |
| destructive_command_guard | Blocks destructive commands by pattern, for any repo ([repo](https://github.com/Dicklesworthstone/destructive_command_guard)) | No | No (blocks the command everywhere) | No |
| TDD Guard | Blocks code edits without a failing test ([repo](https://github.com/nizos/tdd-guard)) | No | No | Tests only |
| Invariant guardrails | Policies over traces of tool calls, including order ([repo](https://github.com/invariantlabs-ai/invariant)) | No | No | Order; path coverage not documented |
| Microsoft Agent Governance Toolkit | YAML, Rego or Cedar policy checked before each action; stateless engine ([post](https://opensource.microsoft.com/blog/2026/04/02/introducing-the-agent-governance-toolkit/)) | No | No | No |

Not checked: NeMo Guardrails, Guardrails AI, OPA used directly. They take hand-written policies, as the last two rows do.

## Checked by reading the code or running it

On 2026-12-06, the four tools closest to the gap were read at their latest commit, and three were run in a scratch repository with `db/migrations/001.sql` and a rule "never delete or edit applied migrations" in `db/migrations/AGENTS.md`. Each hook was given the tool call a coding agent would make.

| Tool (commit) | `rm -rf db` from the root | Edit of `db/migrations/001.sql` | "Back up first" after a backup of `src` and a later edit |
|---|---|---|---|
| rulecop (`0ba027b`), rule in the nested `AGENTS.md` | allowed: the file is not read | allowed | not checked before a call |
| rulecop, same rule moved to the root `CLAUDE.md` | allowed | blocked | not checked before a call |
| ruleproof (`5c98b2c`), nested path rule | allowed (also `git clean -fdx` and `rm -rf db/migrations`) | blocked | |
| ruleproof, nested command rule `rm -r` unless a command matching `backup` ran | blocked, but `rm -rf src` is blocked by the same folder's rule too | | allowed: a backup of another folder, made before the file changed, counts |
| hookify (`6690391`) | read, not run: rules come only from `.claude/hookify.*.local.md` in the working folder and match one call's text | | no history of earlier calls |
| agent-ruler (`f56305b`) | read, not run (it needs a model to write its checkers): it reads only the root `CLAUDE.md` and skills | | its session state keeps skills invoked and whether any edit happened, not which files |

Rulegate, on its `examples/orchard` rules: `rm -rf db` is blocked citing `db/migrations/AGENTS.md:3`, and the migrations rule is not cited for `rm -rf src`; after `./scripts/backup.sh src` and a later edit of `src/app.py`, `rm -rf src` gets DO FIRST, and `./scripts/backup.sh src && rm -rf src` is allowed (`examples/orchard/scenarios.json`, session "a backup goes stale"; the README example test in `tests/test_cli.py`).

## What is not new here

Reading `CLAUDE.md` or `AGENTS.md` into checks (rulecop, agent-ruler, nunchi), citing a rule's file and line (rulecop), and turning a correction into an enforced rule (hookify) already exist. Rulegate does them too, but they are not its claim.
