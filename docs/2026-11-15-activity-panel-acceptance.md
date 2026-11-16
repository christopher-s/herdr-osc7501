# Activity panel acceptance and review record

## Installed implementation

Producer: `/home/chris/Projects/herdr-osc7501`, branch `vitals-sidecar`, implementation commit `517fdc8919daac472439b8069b24ec265d8a5958`, bridge version 1.5.0.
Consumer: `/home/chris/Projects/herdr-mods/.worktrees/recent-hermes-sessions`, branch `feat/recent-hermes-sessions`, integration commit `f9d287b`.

Installed producer source and manifest were read back and matched. Native installer metadata records the exact producer commit, pinned to the local `file:///home/chris/Projects/herdr-osc7501` source. Activity, tabs-live and layout bytes matched their repository copies after deployment. `herdr-app status` reported `errors: []`. No public push was made. No existing Hermes CLI was restarted.

Backup outside discovery: `/home/chris/.hermes/cache/scratch/activity-final-backup-20261115T180829`.

## Tests

After review fixes: 88 producer unittest cases, 77 consumer Node cases, 68 consumer Python cases passed. Producer Plugin Doctor and Herdr checks for Activity and tabs-live passed. Review regressions cover rapid session ABA, snapshot wire bounds and stable revisions, non-BMP strings, and cleanup preserving replacement generation. Follow-up independent review `deleg_3a1d06a9` verified all four fixes and reran all three suites successfully.

## Real execution

Earlier UI acceptance used owned terminal `t41`: real delegated child `sa-0-1eaa7961`, background process `proc_f2c0fa1ff9fd`, idle-parent background process and expanded output. Screenshots:

- `/home/chris/.hermes/cache/scratch/activity-live-data.png`
- `/home/chris/.hermes/cache/scratch/activity-idle-process.png`
- `/home/chris/.hermes/cache/scratch/activity-expanded-process.png`

The repeatable runner `tests/activity_smoke.py` then exercised the installed review fix through a new interactive CLI in owned terminal `t42`. It used a real model call and real terminal background process `proc_ca32c000fd0f`. The evidence JSON records exact session, profile, generation and snapshots:

`/home/chris/.hermes/cache/scratch/activity-final-live.json`

Passed: generation handshake, live process appearance, selected output `ACTIVITY_FINAL_READY`, completed process removal, stable content revision across liveness renewal, and removal of the owned scratch terminal.

Independent instrumentation in that scratch CLI counted `_activity_read_live` calls, rather than inferring inactivity from snapshot mtime. After lease expiry and bounded in-flight grace, both samples were `{subagent.list: 28, process.list: 28}` across the five-second measurement window. This proves the bridge stopped additional reads during that observation. It does not claim the gateway or unrelated clients ceased their own work.

The runner preserves output exactly: the process excerpt also contained an existing shell startup warning about `/home/chris/.deno/env`. That warning is outside this feature's scope.

## Review findings and fixes

The initial independent review found four important issues and no critical issues:

1. Rapid away-and-back session changes reused generation. Session/store assignment now advances a monotonic incarnation synchronously, invalidating an in-flight old identity.
2. Collapsed process output made supported rosters exceed 256 KiB. Only selected process output enters detail; whole-snapshot UTF-8 budget trimming sets explicit section truncation flags. Deduplication compares the final bounded snapshot, retaining stable revisions.
3. Python and JavaScript disagreed about non-BMP character counts. Consumer validation now counts code points and separately enforces the UTF-8 byte budget.
4. Old cleanup could delete replacement producer output. Publication and generation-checked deletion share a per-terminal advisory file lock.

## Follow-up review disposition

The reviewer independently verified all four fixes, including store ABA and identity
change during an RPC. Its combined-roster probe passed consumer validation and
preserved revision during a forced liveness renewal after wire-budget trimming.

The remaining reported header issue is declined against the approved specification.
Chris requested removal of the current-conversation title row. The approved design
explicitly retains a 42-pixel Activity header with terminal address (design lines
9, 25–38). Consumer main.js lines 143–148 implement that header and contain no
conversation-title text. Removing the header would contradict the approved design.
This is a review-context discrepancy; no UI change is required.

## Remaining acceptance gaps

Task 4 remains incomplete for the following live cases. Follow-up independent review is complete:

- Nested delegated child: hierarchy/cycle/depth fixtures pass; no real nested-child acceptance was executed. Hermes nested delegation is opt-in; do not change the user's global depth configuration to manufacture a result.
- Public lifecycle API child surviving an idle parent: canonical RPC integration is implemented, but no real public-lifecycle launch was exercised. A scratch-only plugin/tool running inside a valid parent turn is required; a fake child or mock response does not satisfy this case.
- Deliberately delayed old response during a real CLI session switch: covered by deterministic producer/consumer tests, not by a live session-switch test.

These gaps must stay explicit until exercised. The withdrawn left-sidebar experiment remains withdrawn. The Activity panel has no conversation-title heading and is read-only.
