# Herdr Activity panel implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a read-only Activity panel showing the current Hermes session's live subagents and background processes.

**Architecture:** The Herdr mod renews an expiring interest record only while Activity is visible. The existing Hermes CLI plugin reads canonical task APIs through its current gateway connection and publishes one correlated snapshot. The mod renders that snapshot inside the existing right panel stack.

**Tech Stack:** Python standard library and installed Hermes gateway classes, native Herdr GPUI JavaScript, unittest, Node's test runner.

**Spec:** ../specs/2026-11-15-herdr-activity-panel-design.md

## Global constraints

- Name the button, heading, mod, layout child, and transport namespace Activity/activity.
- Omit the current-conversation title row.
- Preserve the restored left sidebar and all unrelated features.
- Support local Hermes terminals only in this release.
- Use the selected CLI's existing connection and exact session/profile identity. Do not create or resume sessions.
- Keep the initial release read-only. Exclude process and subagent control calls.
- Renew interest every two seconds. Lease lifetime is six seconds. Reject expiry more than eight seconds ahead.
- Poll lists and selected details at most once every two seconds. RPC timeout is one second per call.
- Allow one activity sampling worker per CLI and one consumer transport cycle per view.
- Keep RPC work off the existing vitals heartbeat and UI callbacks.
- Mark data stale after ten seconds without producer confirmation. Initial response deadline is ten seconds.
- Limit each section to 100 rows, hierarchy indentation to eight levels, and goals/commands to 240 characters.
- Limit detail to 16 lines of 240 characters from at most the trailing 16 KiB of transcript input.
- Limit snapshots to 256 KiB and interest records to 4 KiB.
- Perform content-based snapshot deduplication. Permit checked_at-only liveness writes once every four seconds with unchanged revision.
- Expired leases permit no new RPCs or publication. A previously started RPC can finish.
- Keep requests and snapshots under HERDR_APP_HOME/data/hermes-activity. Default app home follows existing integration conventions.
- Keep repositories separate. Never edit shipped mods, layouts/.state, another profile, or Hermes core.
- Winston never restarts Hermes. Existing CLI instances require Chris's relaunch.
- Every task follows RED, minimal implementation, GREEN, and commit. No remote push or publication without approval.

## Review focus

1. A late response after /new, /resume, compression, or reconnection must never show another session's rows. Task 1 and Task 2 test this.
2. Hidden stack children remain alive. Activity must stop lease renewal and new RPCs after expiry. Task 2 and Task 3 test this.
3. An unchanged healthy snapshot needs liveness without content redraws. Task 2 and Task 3 test the separate revision and checked_at rules.
4. An unavailable section must preserve same-generation rows while another section completes successfully. Task 1 and Task 3 test this.
5. Malformed files, missing directories, reload races, and cyclic parent graphs must recover without changing unrelated state. Tasks 1, 3, and 4 test this.

---

## Repository and file map

Producer root P: /home/chris/Projects/herdr-osc7501.

Consumer root C: /home/chris/Projects/herdr-mods/.worktrees/recent-hermes-sessions.

Current clean rollback heads when this plan was written:

- P: 42e83d1, branch vitals-sidecar.
- C: 8bfb63e, branch feat/recent-hermes-sessions.

Recheck both heads and working trees before execution. Preserve unrelated changes. Follow using-git-worktrees if creating execution worktrees.

Producer changes:

- Modify P/__init__.py: activity protocol, bounded sampling, heartbeat scheduling, identity invalidation, exit cleanup.
- Create P/tests/test_activity.py: deterministic unit and integration-boundary tests.
- Create P/tests/activity_smoke.py: scratch-owned live acceptance runner and evidence output.
- Modify P/README.md and P/plugin.yaml: document bridge version and wire contract.

Consumer changes:

- Create C/mods/activity/model.js: pure schema validation, identity acceptance, tree shaping, section state.
- Create C/mods/activity/main.js: view lifecycle, lease/snapshot IO, native rendering.
- Create C/mods/activity/mod.json: {"place":"none","size":368}.
- Create C/mods/activity/activity.svg and C/mods/activity/RECIPE.md.
- Modify C/mods/tabs-live/main.js: explicit Activity button using mods/activity/activity.svg.
- Modify C/layouts/hermes.json: activity child under panel-body.
- Create C/tests/test_activity_model.mjs, C/tests/test_activity_ui.mjs, C/tests/test_activity_layout.mjs.
- Modify C/README.md: installation and Activity behavior.

## Task 1: Producer protocol and canonical read projection

**Files:** P/__init__.py and P/tests/test_activity.py.

**Interfaces:**

- Consumes cli.session_id, cli._session_db.connection, the connection's current epoch, and the exact profile identity from that binding.
- Produces `_activity_identity(cli) -> tuple | None`, `_activity_parse_interest(text: str, term: str, now: float) -> dict | None`, and `_activity_collect(connection, identity: tuple, interest: dict, previous: dict | None, now: float) -> dict`.
- Identity tuple order: `(cli_object_identity, connection_object_identity, profile_id, session_id, connection_epoch)`.
- Produces `_activity_live_state(value) -> str | None` and `_activity_lines(text: str) -> tuple[list[str], bool]`.
- Produces `_activity_read_live(connection, identity: tuple, interest: dict, method: str, params: dict, timeout: float = 1.0) -> dict`. This adapter captures connection._live and connection.loop without dialing or mutation. It fails unavailable when compatibility fields or the live transport are absent.
- The adapter schedules a bounded coroutine on the captured running loop. Recheck client/epoch, CLI identity, lease, and monotonic deadline before sending. Invoke only the captured client.rpc with _timeout equal to the remaining deadline. Wrap send and response in that deadline. Bound the worker future wait to the same deadline and cancel on timeout. A delayed coroutine must send nothing after its deadline.
- Never invoke GatewayConnection.call, call_tagged, _send, start, shared, or gateway connectors from Activity. Disconnection fails this cycle without retry or replacement-client fallback. Later cycles can use a connection independently restored by normal CLI activity.
- New transport payloads follow the design's v1 fields exactly. Helpers accept injected fake clocks and connections through ordinary arguments or test patching.

- [ ] Step 1: Add failing tests in `tests/test_activity.py`.

Pin these assertions:

```python
def test_interest_bounds_and_terminal_identity(self):
    self.assertIsNone(parse_interest('{bad', 't7', 100))
    self.assertIsNone(parse_interest(self.interest(term='../t7'), 't7', 100))
    self.assertIsNone(parse_interest(self.interest(expires_at=100), 't7', 100))
    self.assertIsNone(parse_interest(self.interest(expires_at=109), 't7', 100))
    self.assertIsNone(parse_interest(' ' * 4097, 't7', 100))
    self.assertIsNotNone(parse_interest(self.interest(expires_at=106), 't7', 100))

def test_partial_failure_keeps_only_same_identity_rows(self):
    snapshot = self.collect(process_error='unsupported_projection')
    self.assertEqual(snapshot['subagents']['status'], 'ok')
    self.assertEqual(snapshot['processes']['status'], 'unsupported')
    self.assertEqual(self.collect(new_session=True)['processes']['rows'], [])

def test_collect_uses_read_methods_only(self):
    self.collect(selected={'kind':'subagent', 'id':'sa-child'})
    self.assertEqual(self.client.method_names,
                     ['subagent.list', 'process.list', 'subagent.tail'])
    self.assertTrue(all(0 < call['_timeout'] <= 1 for call in self.client.calls))
```

Add `test_read_live_never_dials_when_disconnected`, `test_disconnect_during_sampling_never_starts_gateway`, `test_read_live_missing_compatibility_fields`, `test_epoch_changes_before_send`, `test_delayed_loop_sends_nothing_after_deadline`, and `test_timeout_cancels_pending_read`. Configure connection.start, connection.call, connection.call_tagged, gateway discovery, connectors, and ensure_gateway_runtime to raise AssertionError if invoked. Assert a disconnected read returns unavailable, no replacement client receives the request, and the one-second monotonic wait budget receives no extra allowance.

Add named tests for explicit live-state filtering, unknown-state preservation, 100-row limits, 240-character sanitation, bounded detail, exact child selection, process output ownership, missing CLI store, same-session reconnection, and identity changing during a call. Assert discarded stale results perform no snapshot publication.

- [ ] Step 2: Run `python -m unittest discover -s tests -p test_activity.py -v` in P. Confirm expected missing-interface failures before implementation.
- [ ] Step 3: Implement the exact helper interfaces in P/__init__.py. Resolve current installed connection/profile fields from its local docs and existing CLI binding. Add a real SDK fixture assertion for those fields. Avoid call-time hermes_cli imports and cached dock discovery gates.
- [ ] Step 4: Run the targeted suite, then `python -m unittest discover -s tests -v`. Both must pass.
- [ ] Step 5: Run `hermes plugins doctor . --ci`. Commit only the Task 1 files with `feat: define bounded Activity snapshot projection`.

## Task 2: Demand scheduling, publication, and cleanup

**Files:** P/__init__.py, P/tests/test_activity.py, P/README.md, P/plugin.yaml.

**Interfaces:**

- Consumes Task 1 identity, interest validation, and projection helpers.
- Produces `_activity_tick(cli, now: float | None = None) -> None`, `_activity_worker(cli, interest: dict, identity: tuple) -> None`, `_activity_publish(snapshot: dict, interest: dict, identity: tuple) -> bool`, and `_activity_cleanup() -> None`.
- `_activity_tick` joins the existing `_vitals_heartbeat` scheduling path. It must return without waiting for an RPC.
- A single daemon worker performs one bounded cycle. No pending-cycle queue. Later heartbeat ticks schedule the next eligible cycle.
- New producer generation is an opaque token. A mismatched expected_generation yields an empty current-identity handshake before task sampling.

- [ ] Step 1: Add failing tests for these named behaviors: `test_no_lease_no_rpc`, `test_expired_lease_no_rpc`, `test_idle_parent_polled`, `test_one_worker_only`, `test_blocked_activity_rpc_does_not_block_vitals`, `test_two_second_rpc_spacing`, `test_expiry_between_rpc_calls`, `test_generation_handshake_before_rows`, `test_request_changes_discard_inflight_result`, `test_expiry_before_replace_discards_result`, and `test_exit_prevents_writer_resurrection`.

Use fake clocks and thread barriers. Avoid timing-dependent sleep assertions. A blocked fake RPC must permit the next vitals sample before releasing its barrier.

Add dedup assertions:

```python
def test_unchanged_content_renews_liveness_without_revision(self):
    first = self.publish_at(100)
    self.assertIsNone(self.publish_at(102))
    heartbeat = self.publish_at(104)
    self.assertEqual(first['revision'], heartbeat['revision'])
    self.assertEqual(heartbeat['checked_at'], 104)
    self.assertGreater(self.publish_at(106, changed=True)['revision'], first['revision'])
```

Assert missing directories recover, write errors fail open, cleanup removes only owned snapshots, files use owner-only permissions, and complete snapshots remain within 256 KiB. Assert a failed section cannot silently present a previously empty list as successful.

- [ ] Step 2: Run the targeted suite and record expected RED failures.
- [ ] Step 3: Implement scheduling and atomic publication. Recheck identity, request ID, lease expiry, and shutdown immediately before replacement. Integrate cleanup into the explicit CLI exit path and normal atexit path. Do not hold the title lock during RPCs.
- [ ] Step 4: Document the wire contract and advance plugin.yaml/README consistently from 1.3.0 to 1.5.0. Keep the withdrawn 1.4.0 experiment historical and its namespace unused.
- [ ] Step 5: Run all P unit tests and Plugin Doctor. Commit as `feat: publish Activity only while requested`.

## Task 3: Activity model and native panel

**Files:** C/mods/activity/* and C/tests/test_activity_model.mjs, C/tests/test_activity_ui.mjs.

**Interfaces:**

- Consumes v1 interest/snapshot schema from Tasks 1 and 2.
- model.js exports `parseSnapshot(text, target, now)`, `shapeSubagents(rows)`, `acceptSnapshot(previous, incoming, target)`, and `visiblePanel(root)`.
- `target` fields are term, request_id, generation, profile_id, session_id. Unknown identity fields start null until the current-request handshake.
- `shapeSubagents` returns a flat display list with stable id, level, and source row. Cap level at eight and emit every accepted row once.
- main.js default-exports `Activity extends View` with `init(props,cx)`, `sync(cx)`, `cycle(cx)`, `select(kind,id,cx)`, `close(cx)`, and `render(cx)`.
- `sync` resolves layout visibility and live focus without disk IO. `cycle` renews interest and reads the exact snapshot when visible. One transport cycle can run at a time.

- [ ] Step 1: Add failing model tests. Include term/request mismatch, profile/session mismatch, old generation, lower revision, future timestamps, invalid JSON, 256-KiB bound, valid zero timestamps where permitted, duplicate IDs, orphan children, cycles, more than eight levels, 100-row bound, and deterministic sibling order.
- [ ] Step 2: Run `node --test tests/test_activity_model.mjs` in C. Confirm missing-export RED failures.
- [ ] Step 3: Implement model.js. Match schema fields and same-generation failure retention from the spec. Handshake transitions clear all previous rows and selected detail.
- [ ] Step 4: Add failing UI tests using the existing VM sandbox style in tests/test_vitals_refresh.mjs.

Pin these assertions with fake native elements and transport:

```js
test('Activity heading has no conversation title row', () => {
  const f = fixture({conversationTitle:'PRIVATE TITLE'});
  const text = f.renderText();
  assert.match(text, /Activity/);
  assert.doesNotMatch(text, /PRIVATE TITLE/);
});
test('hidden panel performs no snapshot reads or lease renewals', async () => {
  const f = fixture({visible:false});
  await f.view.cycle(f.cx);
  assert.equal(f.reads.length, 0);
  assert.equal(f.writes.length, 0);
});
test('renewal and liveness-only response cause no redraw', async () => {
  const f = fixture({visible:true});
  await f.completeHandshake();
  const count = f.notifications;
  await f.renewWithSameRevision();
  assert.equal(f.notifications, count);
});
```

Also test exact compare-and-swap replacement, one conflict retry, directory recreation, concurrent read rejection, snapshot expiry at ten seconds, stale errors clearing on recovery, old async focus results, mod reload request replacement, close owning only its lease, non-Hermes selection, remote selection, and mod-only tab changes. Verify one expanded row and exact selected ID correlation.

- [ ] Step 5: Run the UI suite and confirm RED failures. Implement main.js, icon, mod.json, and recipe. Use native supported FS APIs and timer callbacks. Avoid watchers and persistent transcript storage. Render the header, two sections, row expansion, empty states, per-section errors, and truncation notice.
- [ ] Step 6: Run `node --test tests/test_activity_model.mjs tests/test_activity_ui.mjs`, then `node --test tests/*.mjs`. Run `herdr-app check mods/activity`. All must pass.
- [ ] Step 7: Commit as `feat: add read-only Activity panel`.

## Task 4: Layout integration and cross-boundary acceptance

**Files:** C/layouts/hermes.json, C/mods/tabs-live/main.js, C/tests/test_activity_layout.mjs, C/README.md, P/tests/activity_smoke.py, both repository documentation.

**Interfaces:**

- Add `{id:'activity',type:'block',content:{mod:'activity'}}` to panel-body.children.
- tabs-live adds `panelButton('activity','Activity','mods/activity/activity.svg')` when activity is enabled. Existing stack discovery and per-space state remain unchanged.
- `activity_smoke.py` accepts `--app-home PATH --evidence PATH` and records exact created terminal/session IDs, identity generations, observations, and cleanup results. It never targets terminals found through focus discovery.

- [ ] Step 1: Add failing layout tests. Assert one activity child, explicit Activity toggle, existing Files/Changes/Links toggles, unchanged left-sidebar structure, unchanged pane headers/vitals, no conversation title in Activity, and persistent per-space panel selection behavior.
- [ ] Step 2: Run `node --test tests/test_activity_layout.mjs` and record RED. Add only the approved layout/button changes and README/recipe access disclosures.
- [ ] Step 3: Run all consumer Node and Python suites. Run all producer tests and Plugin Doctor. Run `herdr-app check mods/activity` and `herdr-app check mods/tabs-live`.
- [ ] Step 4: Build the smoke runner against current `hc --skill` and exact CLI help. Create only labelled scratch terminals. Reuse live public APIs through a controlled scratch CLI. Verify actual running/exited process states, real delegated child, nested child, and a public-lifecycle child while the parent is idle. Record API/transport evidence and real screenshots. Mark any unexercised case incomplete.
- [ ] Step 5: Verify the interest lease expires after panel closure and RPC counters stop after any in-flight call. Measure counts independently of snapshot mtime. Verify stable snapshots cause no content revisions or UI redraws. Prove session switch rejects a deliberately delayed old response. Run fixtures for malformed files and missing-directory recovery.
- [ ] Step 6: Prepare installation with current installer help. Back up installed plugin outside discovery paths and installed Hermes layout. Reconcile unrelated installed layout changes before `scripts/deploy.sh`, which copies whole layout documents. Keep layouts/.state untouched. Use native plugin install and the existing deploy script. Public push requires Chris's approval.
- [ ] Step 7: Read back installed plugin source/manifest/install metadata, deployed Activity and tabs-live source, and exact activity layout entry. Verify `herdr-app status` reports no new errors. Explain existing-session relaunch requirements without restarting Hermes.
- [ ] Step 8: Commit tested integration/docs as `feat: integrate Activity into Hermes right panel`. Record actual test totals, installed revisions, and live acceptance results. Request a fresh whole-branch review across both repositories. Fix important findings with RED/GREEN regression coverage.

## Self-review checklist

- [x] Match every design requirement to the owning task above.
- [x] Verify all cross-task names and wire fields match exactly.
- [x] Ensure every step has a checkable result and every new interface has an owner.
- [x] Confirm each Review focus failure has a named regression test.
- [x] Verify limits, Activity naming, and title removal throughout both documents.
- [x] Keep production implementation pending until Chris reviews this plan and chooses the execution method.

Design review outcome: one important lifecycle issue verified and resolved in the design and plan. The standard GatewayConnection call path can start or reconnect the gateway and adds timeout allowance. Task 1 now requires a non-dialing live-client adapter and explicit disconnected, epoch-change, queued-deadline, and cancellation regressions. Production verification remains part of execution.

## Execution handoff

Recommended method: Native execution with one fresh whole-branch reviewer. The producer and consumer share a tightly coupled wire contract. A single implementer can preserve that contract while the independent final reviewer checks session isolation and lease behavior.

Alternative: Subagent-driven execution with a new implementer and reviewer per task.

This plan creates no runtime feature by itself. Current installed behavior remains unchanged until implementation and verified deployment.
