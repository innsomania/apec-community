# APEC

Engineering workflow plus runtime controls for Claude Code. Read this first; read the others only when their "when" applies. All other Markdown lives under `md/`.

## Where things are
- `SKILL.md`: entry point (task contract, stages, work loop); stays at root for the skill loader. Guides: `md/guides/`.
- `controls/claude-code/hooks/`: the only hook (see `md/hooks.md`).
- `controls/apec_worker.py`: runs one approved task, writes result JSON (Sonnet 5.5 medium heavy/focused/ui, Haiku 5.5 medium light, never Opus).
- `controls/apec_lock.py`: one heavy job at a time. `controls/apec_project.py`: per-project `.apec/` setup.
- `md/agents/*.md`: the seven agent instructions (apec-brain, plan, zone, traffic-lights, test, coding, reviewer); read before changing that agent.
- `install.py`: links skill, writes hooks. `run_apec.py`: starts a host session. `tests/`: suites and runners.

## Read when
- `SKILL.md`: any software engineering task.
- `README.md`: what APEC is, install, use.
- `md/hooks.md`: before changing the hook.
- `md/guides/engineering/index.md`: planning, design, analysis; routes to `md/guides/engineering/`.
- `md/guides/coding/workflow.md`: before implementing code; then one stack guide in `md/guides/coding/` (cpp, dart, dotnet, react, react-native, swift).
- `md/guides/design/index.md`: UI work that adds or changes screens or components.
- `md/guides/test.md`: choosing or running tests.
- `md/guides/security.md`: change touches a security boundary.
- `md/catalog.md`: before changing `catalog/skills.json`.
- `md/native.md`: before touching `native/`.
- `md/CONTRIBUTING.md`: before changing layout, checks, instruction-file rules.
- `md/SECURITY.md`: reporting or handling a vulnerability.
- `md/CHANGELOG.md`: changes between releases.
- `md/docs/install.md`, `md/docs/hosts.md`, `md/docs/verification.md`: installation and release; host support; what is verified.
- `md/docs/evaluations/*.md`: evaluation work only (scenarios.md lists cases). `md/docs/evidence/`: raw output, do not edit.

## Checks
`python3 tests/run_all_checks.py` runs unittest, live control, mutation, ruff, mypy; exit 0 only if all pass. CI job "all-checks" runs it.
