# APEC verify hook

`controls/claude-code/hooks/apec_verify_hook.py` is the only hook. Modes: `baseline` (UserPromptSubmit), `guard` (PreToolUse), `stop` (Stop/SubagentStop), `unlock`, `notify` (Notification); argv[2]: `claude`.

- Question/stop lock: `classify()`, `set_turn_lock()`.
- Scope grant: `controls/claude-code/hooks/apec_verify/grant.py`; `apec izin ver <path>`.
- Edit refusal: `guard()`, `refusal()`, `edit_targets()`.
- Turn-end scope: `stop()`, `turn_changes()` (catches shell edits), `in_scope()`; asks once per file (`scope_asked`).
- Verify: `load_config()` reads `.apec/verify.json` (`CONFIG`), `MAX_ATTEMPTS` 3; only if `asked_for_tests`. `install.py release --check` runs suite; `release` skips.
- Review: `require_review()`, `record_review()`, `reviewer_verdict()`, agent `apec-reviewer`.
- Tamper check: `control_digest()`, `tampered_controls()`.
- Git tree without `.apec`: `plan_gate_only()` marks approval if only PLAN.md changed; never blocks.
- Approval: `is_short_approval()`: ≤12 words, no "?", every word an `APPROVAL_WORDS` or `APPROVAL_FILLER` word, at least one approval word, no `STOP_WORDS` word.
- Plan waiting: edit only PLAN.md, .apec/tasks/, Claude plan/memory files; Bash per `read_only_command()` (`READ_ONLY`: `cd`, read-only git, non-writing `sed -n`).
- `snapshot()` skips `CACHE_DIRS`, .pyc.
- `command_reason()` denies unasked: tests; `git commit`, `push`, `reset --hard`, `clean -f`, `checkout --`, `restore`; `SYSTEM_COMMAND` (`pmset` except `-g`, `defaults write`, also `sudo`).
- Test request (`asked_for_tests`): latest prompt/answer has test, verify, doğrula, dogrula, "kontrol et", check, dene, deneyin, denesene; or short approval of "## Tasks"/last reply naming test/dene (not "no test", "without test", "test çalıştırma", "not run"). Error: no.
- Git/system approval: prompt names commit, push, merge, release, kur, kurulum, yayınla, gönder (or command); or evet, yap, onay, onaylıyorum after reply mentioning them.
- Background: `stop_reason()` blocks main Stop only while this turn's work runs.
- `silent_end()` blocks empty or "No response requested".
- `style_reason()` enforces ~/.apec/reply.json (APEC_REPLY_CONFIG) `{"prefix", "banned"}`.
- `busy_reason()` denies `Agent` while heavy lock or background job runs.
- Unblocked main Stop (no `stop_hook_active`): `notify()` "APEC: waiting for your approval" ("Stage: Plan approval") or "APEC: done".
- `notify` mode: "APEC: needs you — <80 chars>", exit 0. Notifications off: non-macOS, no osascript, `APEC_WORKER=1`, `APEC_NO_NOTIFY=1`.
