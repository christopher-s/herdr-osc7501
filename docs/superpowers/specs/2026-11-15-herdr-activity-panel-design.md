# Herdr Activity panel design

Status: approved conversation design, transcribed with Chris's naming and heading corrections. Implementation-plan approval remains pending.

## Intent and approved scope

Add a right-side Activity panel to the personal Hermes layout. Show live subagents and background processes owned by the selected Hermes session. Match the existing Files, Changes, and Links panel structure.

Chris approved the demand-driven plugin snapshot approach. Chris explicitly removed the current-conversation title row and renamed Tasks to Activity. These changes apply to the button, panel heading, mod name, layout ID, documentation, and new transport namespace.

Keep the existing left sidebar, terminal membership, session titles, vitals, recent sessions, pins, and pane headers unchanged. The withdrawn left-sidebar experiment remains withdrawn.

The initial release is read-only. Exclude stop, steer, input, restart, historical browsing, new gateways, new Hermes sessions, external processes, and changes to Hermes core.

## Approaches

1. Demand-driven snapshot through herdr-osc7501. Selected. The plugin uses the selected CLI's existing gateway connection. A small filesystem contract connects that process to the mod.
2. Independent gateway helper. Rejected for this release. Short-lived helpers add measured startup overhead. A persistent helper adds connection and process lifecycle ownership.
3. Full event-driven client. Deferred. Event recovery and reconciliation increase the implementation scope.

A previous read-only probe returned successful subagent.list and process.list replies for the displayed session. Independent helper read cycles took 2.194, 2.456, and 2.244 seconds. These measurements cover wall time only.

## Panel and interaction

```text
Activity                                      t7

SUBAGENTS                                     2
  Review implementation                  Running
    Check accessibility                  Running

BACKGROUND PROCESSES                          1
  npm run dev                            Running
```

The sketch contains example rows. No conversation-title row appears under Activity.

Use a 42-pixel header and the current panel width and resizing behavior. Show the tracked terminal address at the right of the header. Use theme colors, truncation, native animation, and one scrollable body.

Click a row to expand its details inline. Only one row is expanded at a time. Clicking the same row collapses it. Switching terminals clears the rows and expansion immediately.

Subagent details show its goal, reported state, model when present, latest tool, and a bounded transcript excerpt. Preserve parent_id relationships with indentation. Missing ancestors become roots. Cycles and excessive depth cannot cause recursion failure. Use stable sibling ordering by started_at and ID.

Process details show its command, running state, start time, and bounded output. Preserve exit fields in the wire schema, although exited rows leave the live list. Process rows stay in their own section because the current canonical reply lacks reliable child ownership fields.

A successful refresh removes completed rows. A failed refresh keeps the last successful rows for that exact session and shows a section-level error. Do not treat an error as an empty list.

Use these distinct messages:

- Click into a Hermes terminal to track it.
- No running subagents.
- No running background processes.
- Updating.
- Connection unavailable.
- Monitoring unsupported for this session.
- Activity requires the updated Hermes bridge. Relaunch this CLI to load it.

Use the last message only after the initial response deadline. Explain that missing bridge data also covers an unavailable bridge. Never claim to detect the exact installed plugin version from file absence.

## Target selection

Follow focused().terminal when it identifies a local Hermes terminal in Herdr's live agent data. The first release supports local terminals only. Remote and non-Hermes terminals show an explicit unsupported or selection message and receive no interest lease.

When focus moves into Activity, retain the previous terminal only while its tab remains active. When the active tab changes to a mod-only tab, clear the target. A different terminal replaces the target immediately.

The mod knows the terminal address. The producer supplies the exact profile, session ID, and generation. Never infer ownership from titles, directories, timestamps, or a previously registered session ID.

## Integration boundary

Producer repository: /home/chris/Projects/herdr-osc7501.

Consumer repository: /home/chris/Projects/herdr-mods/.worktrees/recent-hermes-sessions.

Producer additions stay in __init__.py to match the current plugin structure. Consumer files live in mods/activity/. Add an activity child to layouts/hermes.json and an explicit Activity button to mods/tabs-live/main.js.

Do not edit shipped mods directly. Keep the producer and consumer repositories separate. Keep all new runtime data under HERDR_APP_HOME/data/hermes-activity, with the current default app home as fallback. HERMES_HOME and profile identity come from the selected CLI and its connection. Do not inspect or change another profile's configuration.

The activity mod reads and writes its own transport files outside the mod folder. Its recipe must disclose this access. It makes no HTTP requests and starts no programs.

## Wire contract v1

Use two files for each local terminal:

- <term>.interest.json: mod-owned request and expiring lease.
- <term>.json: producer-owned snapshot.

Validate local terminal names with ^t[0-9a-z]+$. Do not normalize malformed identifiers. Reject path separators, traversal, nonfinite numbers, and oversized files. Create the directory through the mod's supported filesystem API. Use readTextFile and compare-and-swap writeTextFile for request replacement. Retry a compare-and-swap conflict at most once after a fresh read.

Interest fields:

```json
{"v":1,"term":"t7","request_id":"opaque","expires_at":1790000006,"expected_generation":null,"selected":null}
```

selected is null or {"kind":"subagent"|"process","id":"exact ID"}. request_id stays stable during ordinary lease renewal. Generate a new opaque ID on open, terminal change, row selection change, producer generation change, or mod recreation.

Snapshot fields:

```json
{
  "v":1,
  "term":"t7",
  "request_id":"opaque",
  "profile_id":"exact profile identity",
  "session_id":"exact session identity",
  "generation":"opaque producer generation",
  "revision":1,
  "checked_at":1790000000,
  "subagents":{"status":"ok","rows":[],"truncated":false},
  "processes":{"status":"ok","rows":[],"truncated":false},
  "detail":null
}
```

Each section status is ok, unavailable, or unsupported. A section carries its last successful rows only within the same profile/session/generation. Section errors contain bounded reason codes rather than tracebacks or secrets.

Subagent rows expose id, parent_id, goal, state, model, started_at, tool_count, and last_tool. Process rows expose id, command, state, started_epoch, exit_code, exited_at, completion_reason, and output_lines. All optional fields use null when unavailable. Preserve identifiers exactly.

Detail is null or {kind,id,status,lines,truncated}. It belongs to the exact request_id and generation. A missing or retired child returns an unavailable detail without failing the roster.

The producer changes generation on CLI replacement, profile/session replacement, connection epoch change, or explicit cleanup. An opaque random token prevents reuse when a session changes away and back. Late results cannot replace a newer generation.

When expected_generation differs from the producer generation, publish an empty identity handshake for the current generation. The consumer clears old rows, generates a new request_id, and confirms the new generation. No old-generation result survives this handshake.

## Producer behavior

Use the already selected CLI's _session_db.connection and session_id. Capture connection epoch and profile identity from that same binding. Verify this identity before each RPC and before publication. Missing authoritative identity produces unavailable status.

Call documented subagent.list and process.list through a plugin-local, non-dialing adapter over the existing live socket. Fetch subagent.tail only for the selected live child. Process output already arrives in process.list. Never create or resume sessions, attach another viewer, consume process notifications, or call control methods.

Do not use GatewayConnection.call, call_tagged, _send, start, shared, or a gateway connector for Activity reads. The installed ordinary call path invokes start() and can reconnect or start a gateway. Its timeout also includes connection setup and extra response allowance.

The adapter captures connection._live and connection.loop without mutation. If the live client or running loop is absent, return unavailable immediately. Schedule a bounded coroutine on that existing loop. Before sending, recheck the captured client/epoch, current identity, unexpired lease, and monotonic deadline. Call only the captured client's rpc with _timeout set to the remaining deadline. Wrap the entire send-and-answer operation in that deadline. Bound the worker's future wait to the same one-second deadline and cancel the future on timeout. A queued coroutine that starts after its deadline must send nothing.

Disconnection or an epoch change returns unavailable. Activity never redials or retries against a replacement client during that cycle. Normal CLI activity retains its existing reconnect behavior. A later Activity cycle can use a live connection independently restored by the CLI. If these private compatibility fields are absent, fail open with unavailable status. Pin this adapter to installed SDK contract tests.

Discover children even when the parent is idle. Do not rely on dock dirty/delegation/watch gates. Do not import hermes_cli modules inside import-hook wrappers. Resolve existing modules or connection references directly.

The existing 500-ms vitals heartbeat performs a cheap interest check. It starts at most one activity sampling worker in the same CLI process. RPC work must never block the vitals heartbeat, title callbacks, or render callbacks. This worker adds no external daemon or persistent helper process.

Poll each list at most once every two seconds. Use a one-second timeout per RPC. Skip overlapping cycles. Recheck lease and identity before each additional RPC. An RPC already in flight can finish after lease expiry, but its results cannot publish after expiry or shutdown.

Attempt both sections independently. unsupported_projection maps to unsupported. Permission, connection, malformed reply, and not_found errors map to unavailable. Unknown states remain visible as Unknown rather than implying completion.

Only explicitly live subagent states remain: pending, starting, running, and cancel_requested. Map documented equivalent wire spellings during implementation with fixtures from the installed API. Exclude waiting_to_resume and terminal states. An unrecognized state remains visible as Unknown. Process rows with status running remain. Exited rows leave after successful refresh.

Atomic snapshot replacement must validate current identity and interest again. Successful empty lists produce explicit empty sections. Do not delete empty snapshots because absence also means an unavailable bridge.

## Timing and bounds

These are builder-selected initial defaults:

- Renew the interest lease every two seconds while Activity is selected and visible.
- Set lease lifetime to six seconds. Reject leases more than eight seconds into the future.
- Poll lists and selected detail at most once every two seconds.
- Stop new activity RPCs when the lease expires.
- Treat a snapshot as stale after ten seconds without a producer confirmation.
- Wait ten seconds for an initial identity response before the bridge message.
- Allow one refresh worker and one consumer read/write cycle per copy.
- Limit each section to 100 visible rows. Report truncation in that section.
- Limit hierarchy indentation to eight levels. Keep excess descendants visible at the depth cap.
- Limit goals and commands to 240 sanitized characters.
- Limit details to 16 lines of 240 characters. Use at most the last 16 KiB of transcript input.
- Limit a complete snapshot to 256 KiB and an interest record to 4 KiB.

Write a snapshot when visible content, request correlation, identity, or section state changes. For liveness, also renew checked_at at most once every four seconds. Keep revision unchanged for liveness-only writes. This explicit transport exception prevents an unchanged healthy list from becoming indistinguishable from a dead producer.

Redraw only for visible changes, including a transition into or out of an error. Do not redraw for lease renewal or checked_at alone. Omit a continuously ticking update-age label. Local visibility checks and transport heartbeats remain active while the panel copy exists, as required by Herdr's lifecycle.

On hide, stop lease renewal. Best-effort expire an owned lease using compare-and-swap. On close or reload, expire only a lease whose request_id still belongs to that copy. On CLI cleanup, invalidate generation before unlinking the owned snapshot. Never remove the whole data directory or another producer's files.

## Failure recovery and privacy

Use the existing timer to read the exact target snapshot while visible. No folder watcher is required for this two-second design. Recreate a missing directory on the next visible interest write. Invalid snapshots retain same-generation rows and show unavailable status. No persistent transcript cache is necessary.

Strip ANSI and terminal controls. Render text through native text elements. Do not persist tickets, authentication material, complete process environments, or raw RPC errors. Private output stays in local transport files. Set producer output permissions to owner-only. Document that both the mod and plugin run as the current desktop user.

A stale response cannot establish a current session. After the generation handshake, accept only exact term, request_id, profile_id, session_id, and generation matches. Reject lower revisions and future timestamps outside the clock tolerance.

## Acceptance and deployment

Tests must cover identity changes, expired leases, no hidden-panel reads, idle-parent children, nested children, unknown states, completion removal, partial failures, missing directories, malformed input, bounded output, and reload cleanup.

Run all producer and consumer suites, Plugin Doctor, and herdr-app check before deployment. Use scratch-owned terminals for live tests. Capture every scratch ID from its creation response. Never send to or close a terminal selected through focus discovery.

Run a real background-process case, a delegated-child case, and an idle-parent public-lifecycle case. Record actual evidence for each. A test fixture cannot substitute for a live acceptance claim.

Deploy through the native plugin installer and scripts/deploy.sh. Before deployment, preserve the installed layout and merge unrelated installed changes into the repository layout. Never edit layouts/.state. Verify installed source, layout entries, plugin metadata, and app errors after deployment.

Winston never restarts Hermes. Chris relaunches existing CLI instances when ready. Test the updated plugin in a newly created scratch session.

## Evidence

- Official ancillary reads: https://hermes-agent.nousresearch.com/docs/developer-guide/gateway-internals#canonical-ancillary-reads
- Official gateway integration: https://hermes-agent.nousresearch.com/docs/developer-guide/programmatic-integration
- Installed Herdr contracts: ~/.config/herdr-app/AGENTS.md and herdr.d.ts.
- Local producer: __init__.py, _vitals_heartbeat and CLI identity/title bindings.
- Local consumer: layouts/hermes.json, mods/links/RECIPE.md, and mods/tabs-live/main.js.
- Failure lessons: docs/2026-11-15-subagent-integration-withdrawn.md.

Implementation details left to the builder: native element styling within existing panel conventions, opaque token generation through supported APIs, and test fixture helpers. Changes to approved scope require Chris's direction.
