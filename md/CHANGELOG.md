# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this project
follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Removed

- Codex support removed: worker `--engine`, hook host `codex` and `apply_patch` parsing, installer/launcher
  `--host codex`/`all`/`--codex-home`, `controls/codex/` agents, `tests/run_engineering_eval.py`.

### Added

- The `light` worker role runs on Haiku 5.5 medium (`CLAUDE_ROLES["light"]`); heavy, focused and ui stay
  on Sonnet 5.5 medium and Opus is never a worker. `--engine auto` reruns a `light` task on Haiku after a
  Codex usage limit.
- Typing `apec izin ver <path> [<path> ...]` as the whole chat message adds the paths to
  `.apec/scope.json` (add-only, all-or-nothing, atomic, duplicates skipped) from the UserPromptSubmit
  hook, for Claude Code and Codex; the agent cannot grant itself scope, and the grant is not reported as
  tampering. Quoted or embedded commands, absolute paths, `..`, `**` and `.apec/` paths grant nothing.
- `install.py release`: hooks, the skill link and agents run fixed, checked
  releases at `~/.apec/current` (exported from the committed `HEAD`, checked on an isolated
  copy, switched atomically; only the current release folder is kept) instead of the development checkout. `install`
  needs a release and replaces older checkout-path hooks; `status` shows the release commit;
  `apec.json` records the release link and `list`/`upgrade` report a missing or stale release.
- `tests/run_all_checks.py` runs unittest, live controls, mutation check, ruff and mypy
  in one command (all steps always run; a missing tool or empty result is a FAIL).
  CI runs it as the `all-checks` job.
- `install.py tools` creates `<apec-home>/tools`, a venv with the ruff and mypy versions pinned in
  `requirements-dev.txt`; `release` uses it for its checks when `--python` is not given and the
  venv exists. Without it, behaviour is unchanged (missing tools still fail the release).

### Removed

- `install.py rollback` and the `previous` link. A release now deletes every other release
  folder, so only the current release stays; an old `previous` link is removed by the next release.

### Changed

- A change outside `.apec/scope.json` found at the end of a turn now blocks the stop once, with a
  short message to ask the user whether the files may stay, instead of three attempts. The same
  files are not raised again in that turn; verify failures still get three attempts.

### Fixed

- A file already modified before the turn and committed during it with unchanged content is no
  longer reported as a scope violation; a content change is still reported, committed or not.
- The setup proposal printed by the hook shows `<apec-home>/current/controls/apec_project.py` when
  running from a release (the resolved release path broke once that release was pruned); from a
  checkout it prints the checkout path. A duplicated, unreachable copy of the proposal code was removed.

### Security

- Scope patterns containing `**` or `..` are rejected when `.apec/scope.json`
  is loaded, so a pattern cannot reach outside the project. Tests cover both
  patterns, a symlink that escapes the scope, and a `src/../` relative path.
- The prompt history the hook keeps is bounded: at most 50 prompts and 20,000
  characters each.

### Changed

- `apec_worker.py` now defaults to `--engine claude`: Sonnet 5.5 medium for every
  role, including `light` (no Haiku). Codex runs only with `--engine codex` or
  `--engine auto`. Opus is never a worker.
- The hook is split from one 862-line file into the `apec_verify` package
  (`classify`, `snapshot`, `state`, `review`, `guard`, `baseline`, `stop`,
  `main`, `output`, `types`). `apec_verify_hook.py` stays the entry point and
  re-exports the same names. The hook's single JSON output and the host name
  now live in `apec_verify/output.py`.
- The review gate stays blocked after the third review request: the fourth
  and later Stop events still return `decision: block` with the delegation
  instructions, and `pending_review` stays set so a reviewer verdict that
  arrives late is still recorded. Before, the turn was released with a notice.
- After a passing verify command, the tree is fingerprinted again before the
  review is requested, so files the command itself writes (such as
  `__pycache__`) do not make the reviewer's verdict look expired.
- `denial_reason` is named `refusal`, as the project map in `AGENTS.md` says.
- `tests/run_mutation_check.py` copies the whole hook package and applies each
  mutation to the module that holds it.
- The Codex unlock hook (`PostToolUse` / `ExitPlanMode`) is installed, so plan
  approval lifts the turn lock on Codex.

- The repository is cut down to its core: the three project controls, the
  guides, and what proves them. The layout is now `guides/`, `controls/`,
  `catalog/`, `tests/`, `docs/`. The previous state is the git tag `pre-slim`.
- The hook now blocks the end of a turn in which `.apec/verify.json`,
  `scope.json`, or `review.json` was rewritten, created, or deleted, and it
  remembers the session's project root so deleting `.apec/` is seen. A
  `git mv` out of the scope is reported with the vanished path. Each is covered
  by a test, a live observation, and a mutation.
- `catalog/skills.json` records the third-party skills APEC relies on, in five
  categories, with the rules for adding more. Of the twelve first chosen, five
  are installed from pinned sources, two are provided by the host or account,
  one waits for a trial, and four were dropped after their contents were read,
  each with the reason recorded.

### Removed

- The Codex coding bridge, the experimental Codex controller and file broker,
  the MCP diagnostic tool, the task ledger, and their tests, guides, and
  evidence.
- The vendored third-party skills (`kiro-*`, `claude-api`, `mcp-builder`,
  `skill-creator`, `webapp-testing`, `frontend-design`, `web-artifacts-builder`).
  They are installed from their sources instead.

### Changed

- Evaluation reports, their evidence, and the repository research snapshot moved
  from `Test/` and `Engineering/` to `docs/`, so the directories the agent loads
  hold only guidance and runnable code.
- The task system and Obsidian playbook describe locations relative to the skill
  directory instead of stating one machine's absolute paths as fact.
- `README.md` covers what APEC is, how to install it, and where to read more.
  Installation detail moved to `docs/INSTALL.md` and verification claims to
  `docs/VERIFICATION.md`, each observation dated and attributed.
- Generated evaluation runs default to a gitignored `artifacts/` directory.

- The directories the agent loads hold only guidance. Records that described a
  component rather than changing a decision moved to `docs/`: the brain design
  proposal, the control-candidate comparison, the adapted public instruction
  patterns, the experimental controller's route-coverage matrix, and the dated
  MCP host observations.
- `Engineering/MCP_CONTROL.md` merged into `Integrations/MCP_CATALOG.md`, and
  `TOOLS.md` no longer repeats the probe commands, so MCP has one guidance file.
- `ARCHITECTURE_AND_DATA.md` dropped the textbook passages and kept the
  constraints, and `CONTROL_RUNTIME.md` lost two paragraphs it stated twice.
- Every loaded reference opens by saying which decision it changes, so the agent
  can stop reading a file that is not about its decision.
- The loaded tree is 31 files and 14,340 words, down from 35 and 17,734.

### Added
- Tests: 6 for the hook (scope `**` and `..`, symlink escape, relative-path
  traversal, non-git snapshot speed), and regressions for the verify command
  running in a shell (`true && false` blocks, `FOO=1 true` passes, a missing
  command blocks) in the hook and in `apec_project.py init`, and for the
  fourth and later review requests staying blocked.
- CI now actually runs. The first run passed all ten jobs, which verified Linux
  for the first time: the suite and the live check on Ubuntu and macOS across
  Python 3.11 to 3.14, plus lint, types, and the mutation check.

- `Test/run_mutation_check.py` disables each gate in a throwaway copy of the
  hook and requires the live check to notice, so the live check's own result
  means something. CI runs it on every push.

- `Engineering/PROJECT_MEMORY.md` gives the skill a way to not re-derive a
  project every session: a hot tier in the project's own instruction file,
  capped at about 300 words because the host loads it every turn, and a cold
  tier in one note per project in the user's vault, read only when opened. Both
  carry skeletons. `SKILL.md` names it before the investigation step, since a
  memory rule found afterwards is useless.
- `Engineering/Integrations/DOCKER.md` carries the Docker guidance that was
  sharing a file with the vault procedure.

- `Test/run_live_control_check.py` drives the hook through a real turn on a
  disposable project and asserts that the verify, scope, and review gates
  actually fire, which the branch-level suites do not establish. CI runs it on
  every push; it needs no model and no network.


- `LICENSE` (MIT), `CHANGELOG.md`, `CONTRIBUTING.md`, and `SECURITY.md`.
- `docs/VERIFICATION.md`, separating what a check proved from what it did not.
- A `ruff` lint gate and `mypy --strict` type checking, configured in
  `pyproject.toml` and pinned in `requirements-dev.txt`. Every source module
  passes both; `Test/` and the vendored skills are excluded for stated reasons.
- GitHub Actions runs lint, types, and the suite on Python 3.11 to 3.14 across
  Linux and macOS.

### Removed

- A diagnostic session transcript that carried a client project name and
  absolute home paths, and the .NET fixture's build output. Both are gone from
  the working tree and from git history. The event and stderr logs that
  evaluation reports cite are kept with the home path replaced.
- `Engineering/Tasks/apec.board.json` is untracked: it is per-machine
  configuration naming a personal vault note.

### Fixed
- The verify command runs through a shell again, as documented: it is the
  project's own command, written by the user in `.apec/verify.json` (guarded
  against edits) or passed with `--verify`. A branch change had split it into
  arguments, so `a && b` passed when `b` failed, and `FOO=1 cmd` or a missing
  command raised `FileNotFoundError`. A command that cannot start now blocks
  as a failed verification, and the timeout still applies.
- `test_timeout_retains_stderr_diagnostic` failed in the full suite because
  its 0.05 s timeout fired before a loaded machine had started the child
  process; the timeout is now 3 s.
- The coding bridge reported a started session as a startup failure when its
  first Codex turn failed before the first status poll. A turn that fails at
  once also sets the phase to `failed`, and the handshake read the phase alone,
  so the caller got an error and no session id and could not reach the recorded
  failure through `status` or `events`. The supervisor already tracked
  `startup_ready` in memory; it is now persisted, one function decides what the
  state means, and the decision is tested directly rather than left to timing.
  CI found this on its first day: it failed on one of ten jobs and on none of
  four local interpreters.

- The live check's assertions matched a single fragment of a block message, so
  one gate's block could satisfy another gate's claim. Disabling the scope
  sweep left the check passing because the review gate blocked instead and
  named the same file. Every expected fragment is now required.

- The task board configuration pointed at a literal `/Users/<user>/...` path,
  which cannot exist: the history rewrite in this release replaced
  the home directory in the working tree as well as in history, and untracking
  the file did not restore it. The board had silently failed to refresh since
  then, which the ledger is designed to survive — it warns on stderr and stays
  authoritative — so no task data was lost, only the exported note went stale.


- Markdown links left dangling by the moves, plus five that were already broken
  before them.
- Two closures bound a loop variable late, in the control evaluation and the
  host test, so either would have read a later iteration's value had the call
  been deferred.
- The Codex adapter and the coding bridge read `Popen` standard streams, and
  joined reader and writer threads, without checking the optionals their own
  types allow; `dispatch_tool_call` reached `.get` on a value it had not
  established was a mapping. Each was safe only by the order its conditions
  happened to evaluate in.
- `ask_for_prompt` could call a prompt provider that the fixture path leaves
  unset.
- The broker could duplicate a closed directory descriptor; it now reports a
  closed session like any other call after `close()`.

## [0.1.0] — 2026-10-15

First working version: the four working areas, per-technology coding guidance,
the installer for Codex and Claude Code, the verification, scope, and review
hooks, the persistent task ledger, the Codex coding bridge, and the integration
playbooks. Recorded evaluations for this version are in
[docs/VERIFICATION.md](docs/verification.md).
