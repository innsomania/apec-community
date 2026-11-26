# Installation

APEC is a set of instruction files plus a small Python toolchain. Projects and
hosts never run this development checkout. `install.py release` exports the
committed `HEAD` into `~/.apec/releases/<commit>`, runs every check on a copy,
and only then points `~/.apec/current` at it. `install.py install` links the host's
user directory and its hooks through `~/.apec/current` and adds a marked routing
block to the host's global instructions. Branch switches and half-finished edits
in the checkout change nothing that a host runs; a new release is live from the
next hook call, with no reinstall.

Requires Python 3. Run the commands from the repository root.

## Releases

```sh
python3 install.py release          # check and publish the committed HEAD
python3 install.py install
python3 install.py status   # shows release=<commit>
```

`release` refuses unless `HEAD` is the tip of the local `main` branch (pass
`--allow-branch` to release another branch). It exports with `git archive`, so
uncommitted and untracked files are never in a release (the command says how many
it left out). It runs `tests/run_all_checks.py` from an isolated copy with the
Python you run it with, or with `--python PATH`, which must also provide ruff and
mypy. Without `--python`, if `<apec-home>/tools` exists (a venv made by
`python3 install.py tools`, which installs the exact ruff and mypy pinned in
`requirements-dev.txt`), `release` runs the checks with that venv's python and puts
its `bin` first on `PATH`; without that venv nothing changes, and missing ruff or
mypy still fails the release. If any check fails the new release is deleted, `current` stays where it was,
and the output tail says why. If they pass, `current` is switched atomically (a
temporary symlink renamed over it). Then every other release folder is deleted, so only the current release stays (an old
`previous` link from an earlier version is removed too); there is no rollback command.
`install` refuses until a first release exists.

`--apec-home` (or `APEC_HOME`) selects another folder than `~/.apec`; tests and
trials use a temporary one. Hooks installed by an older version of APEC (a path
inside the checkout) are replaced by `install`, not duplicated; your own hooks
stay. A hook invocation loads all its code from one release when it starts, so a
switch affects only later invocations.
## Claude Code (desktop and CLI)

```sh
python3 install.py install --host claude
python3 install.py status
```

This links `skills/apec` and the seven APEC subagents
(`agents/<name>.md`, sourced from `md/agents/`) into
`CLAUDE_CONFIG_DIR` or `~/.claude`, and adds a marked routing block to the
global `CLAUDE.md`. The desktop Code tab and the `claude` CLI share this
directory. Use `--claude-home` to
select another directory.

Run this from your own terminal: a sandboxed Claude Code shell cannot write
`~/.claude/agents` or `settings.json`.

The agents and their models, set in each frontmatter:

| Agent | Model | Job |
| --- | --- | --- |
| `apec-brain` | Opus 5.5, medium (high for a new project, an architecture decision, an unknown bug, or large multi-worker work) | Manager: talks with you, sizes the work, sends it to the others. Never edits code. |
| `apec-plan` | Sonnet 5.5, medium | Writes `PLAN.md` and one task file per worker task. |
| `apec-zone` | Haiku 5.5, medium | Checks the stage order. |
| `apec-traffic-lights` | Haiku 5.5, medium | Gate before each step: GREEN, YELLOW, or RED. |
| `apec-test` | Sonnet 5.5, medium | Writes and runs tests; changes only test files. |
| `apec-coding` | Sonnet 5.5, medium | Implements one bounded task. |
| `apec-reviewer` | Sonnet 5.5, medium | Compares the change with your request. |

Subagents cannot start other subagents, so start the main session with the
manager:

```sh
claude --agent apec-brain
```

Or set `"agent": "apec-brain"` in `settings.json` to make it the default.

`controls/apec_worker.py` runs one approved task. By default (`--engine claude`)
every role runs on Claude Code at medium effort: heavy, focused and ui on
Sonnet 5.5, light on Haiku 5.5. Opus is never a worker.

## OpenCode and other hosts

See [host support](hosts.md) for capabilities and limitations.

```sh
python3 install.py install --host opencode
python3 install.py status --host opencode
python3 install.py uninstall --host opencode
```

OpenCode uses `XDG_CONFIG_HOME/opencode` or `~/.config/opencode`; override it
with `--opencode-home`. The installer links the shared skill and preserves
existing `AGENTS.md` text. It does not install Claude hooks.

For a host without an adapter:

```sh
python3 install.py install --host portable --portable-home /chosen/ae-directory
python3 install.py status --host portable --portable-home /chosen/ae-directory
python3 install.py uninstall --host portable --portable-home /chosen/ae-directory
```

Configure that host to load the generated `AGENTS.md`, or explicitly ask it to
read the linked `skills/apec/SKILL.md`. The host needs file access
to this checkout. Portable installation does not configure the host itself.

## Project controls

The Claude installation merges the [APEC hooks](../../controls/claude-code/hooks/apec_verify_hook.py)
into `settings.json`. They do nothing until a project opts in with files that
only you edit:

| File | Effect |
| --- | --- |
| `.apec/verify.json` — `{"command": "npm test", "timeout": 600}` | A turn (or `apec-coding` run) that changed files cannot end until the command passes. After 3 failed attempts Claude stops and reports that the work is not done. |
| `.apec/scope.json` — `{"allow": ["src/", "tests/*.py"]}` | Edits outside the approved files are refused immediately. Any change outside them found through git at the end of a turn — including shell edits, commits, and renames out of the scope — blocks the stop once, with a short message telling Claude to ask you whether the files may stay (not again for the same files in that turn). A file that was already modified before the turn and is only committed during it, unchanged, is not counted. Files your `.gitignore` excludes are not seen. To allow one more file, type `apec izin ver <path> [<path> ...]` as the whole chat message (case does not matter): the hook itself adds the paths to `allow` and Claude continues. A command inside a longer message, pasted text, tool output or a subagent prompt does nothing. Absolute paths, `..`, `**` and anything in `.apec/` are refused and nothing is written. It only adds; remove entries by editing the file yourself. |
| `.apec/review.json` — `{}` | A turn that changed files cannot end until the independent `apec-reviewer` subagent has compared the exact requested tree and complete user message history, recorded by the hook rather than relayed by the main agent, and reported `APEC-REVIEW: PASS`. A changed tree or new user instruction requires a fresh review. Non-Git projects use a bounded project file snapshot. |

Create them with the project CLI rather than by hand. For a new folder, APEC
creates the Git repository and baseline commit. In an existing repository it
leaves commits and the index untouched, so stage and commit the new controls
yourself when ready:

```sh
python3 controls/apec_project.py init --root <project> \
  --allow 'src/' --verify 'npm test' --ignore 'node_modules/'
```

Only the project's own rules live in `.apec`; the hooks, reviewer and guides stay
in the APEC release. `.apec/apec.json` points at the release link
(`~/.apec/current`), never at a checkout, and records the rule format. `list` and
`upgrade` report a missing release (nothing at that path: run `install.py release`)
or a stale one (a manifest that points somewhere else: run `upgrade`).
In a git project without `.apec`, the hook asks the agent once to offer setup with
a proposal read from the build files (`suggest`); nothing is created until you agree. Run from a
release, the command it prints uses the stable `<apec-home>/current/controls/apec_project.py`
(not the commit folder, which is deleted when pruned); from a checkout it prints the checkout path.

```sh
python3 controls/apec_project.py suggest --root <project>   # proposal only, writes nothing
python3 controls/apec_project.py list ~/Desktop             # projects that use APEC, and their format
python3 controls/apec_project.py upgrade --root <project>   # bring .apec to the current format; rules untouched
```

Ignore dependency and build output (`node_modules/`, `.next/`, `dist/`,
`*.tsbuildinfo`) and any read-only reference folder that is its own git
repository. The controls must live in the folder the session is opened in: the
hooks look there and in its parents, never in subfolders. A turn in which any of the
three files was rewritten, created, or deleted from a shell cannot end. Do not
discard or restore files automatically; preserve existing user changes and make
control changes yourself between turns.

## Host sandbox

APEC runs with the host session's permissions and grants none of its own. A
Claude Code Bash sandbox (`sandbox.enabled` with `allowUnsandboxedCommands: false`)
limits shell writes to the project and `$TMPDIR`, and reaches only listed package
registries without a prompt.

Check the host's own permission indicator for the active mode. APEC cannot
change or rename it, and a permission label is not proof that the skill loaded.

## Activation

Start a new Claude Code session after installing. The routing block
requests APEC for software tasks; it does not guarantee that the host follows
it. Name the skill explicitly when you need certainty:

```text
$apec Fix the authorization bug in this .NET endpoint
and run only the relevant regression tests.
```

## Removal

```sh
python3 install.py uninstall
```

Removal deletes only the links APEC made and the unmodified
APEC routing block; other text in the host's instructions is preserved.

Installation and removal write complete contents to a temporary file in the
same directory, synchronize it, and publish it with an atomic replacement.
A write or publication failure leaves the existing rules in place, and existing
file permissions are retained. Run one installer process at a time and do not
edit the global instruction files concurrently.
