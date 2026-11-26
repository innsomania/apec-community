# Host support

APEC has one shared workflow (`SKILL.md` and task-specific guides). The host
provides the model, tools, permissions, and optional runtime enforcement.
APEC adapts to the project; specialist guides are not a restriction on which
projects can use it.

| Host | Installation | APEC runtime controls |
| --- | --- | --- |
| Claude Code | `--host claude` | Existing hook and agent adapter; requires project configuration |
| OpenCode | `--host opencode` | Guidance only; no APEC hook adapter |
| Other tools, including Monocode | `--host portable --portable-home <directory>` | Guidance only; manually connect the host to the entry point |

OpenCode locations follow its official [skills](https://docs.opencode.ai/docs/skills/)
and [rules](https://docs.opencode.ai/docs/rules/) documentation. No Monocode-specific
configuration or runtime compatibility is claimed. Portable files require a host
that can read Markdown instructions and the referenced files.

Scope is enforced in two layers. A pre-edit guard refuses a write outside
`.apec/scope.json` before it happens, but it only sees the host's edit tools:
`Write`/`Edit`/`NotebookEdit` in Claude Code. A shell command can
still write anywhere. The Stop
and SubagentStop check compares the whole tree with the turn's start, so any
out-of-scope change, however it was made, keeps the turn or worker from
finishing until it can be corrected safely or the user approves it. Preserve
pre-existing user edits; do not restore files from Git automatically.

## Execution contract

1. Read the user's task and relevant project rules; establish a bounded outcome.
2. Inspect only the evidence needed to choose the smallest correct change.
3. Use available tools and reuse context; delegate only when justified and allowed.
4. Implement within authorization, preserving existing user changes.
5. Run the narrowest meaningful verification; report infrastructure blockers.
6. Report results honestly and stop. A user stop takes precedence immediately.

Host limitations must be explicit. Without hooks, scope and verification are
behavioral guidance, not enforced barriers. Do not emulate a missing permission
or silently substitute unsupported tool APIs. Model selection and token budgets
belong to the host unless it exposes an authorized control.

## Evidence

Hosts run the release at `~/.apec/current`, not the development checkout; see
[installation](install.md#releases).

Installer tests prove file routing, preservation, and removal in temporary
folders. They do not prove a model obeys the workflow. A live host evaluation
should use one small disposable task with a known outcome, verify its diff and
test result, and record host/model, tool calls, and token usage when available.
Do not claim measured savings or universal correctness from installation tests.

## Starting an APEC task

From this checkout:

```sh
python3 run_apec.py --host claude --task "Fix the specified bug and run its focused test"
```

Pass native host options after `--`. Use `--dry-run`
to inspect the exact argument list without starting a model. The launcher passes
the task as a literal argument and reads the shared entry point by absolute path.

The same launcher supports Claude Code, OpenCode and portable mode.
No global configuration is written.
Run from the target project directory, using the absolute launcher path:

```sh
python3 /path/to/apec/run_apec.py --host claude --task "Fix the specified bug"
python3 /path/to/apec/run_apec.py --host opencode --task "Fix the specified bug"
python3 /path/to/apec/run_apec.py --host portable --task "Fix the specified bug"
```

Claude Code and OpenCode retain their native skill loading and permission
settings. Portable mode prints an
explicit APEC task prompt for another host, including Monocode; it does not claim
that a particular unimplemented host adapter exists. Pass that prompt to a host
with access to this checkout. No model choice is imposed by the launcher.

For one small live check, `tests/run_behavior_eval.py --host <host> --output <dir>`
uses the same C++ fixture and independent oracle on each supported CLI. It uses
existing authentication. Claude allows only the fixture's read/edit and compile
commands; OpenCode uses its native auto-approval mode in the disposable fixture.
Neither evaluation changes global configuration. Missing prerequisites stop the
run. Host token accounting is not interchangeable; absent metrics remain unknown.
