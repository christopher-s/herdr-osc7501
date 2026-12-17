# herdr-osc7501

Hermes plugin that reports status to [Herdr](https://herdr.dev) with
[OSC 7501](https://mitchellh.com/writing/program-status-osc7501), so a Hermes
session shows up in the agents list the way Claude Code does.

Herdr only lists a terminal whose program speaks that protocol. Hermes did
not. This plugin emits `idle`, `working`, `blocked`, and `done` from the
process that owns the terminal. Quitting clears the record. Hermes exits with
`os._exit`, which skips a normal exit handler, so the clear runs on the
shutdown path Hermes actually calls.

A remote agent is a Hermes process on that machine. Install the plugin there,
not only on the computer running the Herdr window.

## Install

On this computer:

```sh
hermes plugins install christopher-s/herdr-osc7501 --force --enable --yes-deps
```

On a machine from `hc machine ls`:

```sh
./install.sh arch
./install.sh --all
```

`install.sh` copies this folder to that machine's `~/.hermes/plugins` and
enables it. Restart Hermes after installing. A session that is already open
keeps the copy it started with.

## What it reports

| When | Status |
|---|---|
| Hermes is waiting at the prompt | idle |
| A turn is running | working |
| Approval, a question, or a sign-in | blocked |
| The turn finishes | done |
| Hermes quits, or the pane is closed | clear |

`done` stays until you look at the pane. Herdr turns it into idle.

## Conversation titles

This fork adds the selected Hermes conversation's native title to the terminal
using OSC 2. Herdr's existing Agents sidebar reads it automatically when the tab
is unnamed or named `Hermes`. A manually customized Herdr tab name takes
precedence. No layout changes or separate service are needed.

The foreground classic CLI observes the gateway's exact-session snapshots and
`session.info` / `session.updated` events. Titles follow generation, manual
renames, `/new`, `/resume` and `/branch`, including updates between turns. A
session without a title shows `Hermes`; quitting clears it. Unicode is supported,
terminal control sequences are removed, and titles are capped at 256 characters.
There are no additional model calls, transcript reads or database polling.

Status reporting remains OSC 7501, now with real messages: a blocked session
carries the approval command (or its human description when the command is
longer than 70 characters), the first clarify question, or the sign-in prompt;
a finished turn carries the first line of its reply as `msg`. Messages are
sanitized to one line and capped at 120 characters; failures carry the error's
first line. `hc get <terminal>` exposes `status.msg` for mods and scripts.

Title support targets the gateway-backed
classic CLI's `GatewayAgent` and `SessionState` contracts; other Hermes surfaces
retain their existing status reporting. Missing optional SDK methods are skipped.
The integration uses guarded private CLI seams, so rerun the tests after Hermes
upgrades. Fully close and relaunch existing Hermes CLI processes after installing;
an already running process retains the plugin it loaded.

This repository is a fork of
[edgarsgogolevs/herdr-osc7501](https://github.com/edgarsgogolevs/herdr-osc7501).
The native install command above tracks this fork without a commit pin. Use
`hermes plugins update herdr-osc7501` to fetch later changes. The legacy
`install.sh` copies files directly and does not register Git provenance.

## Verification

Use Python from the Hermes runtime so its SDK is importable:

```sh
python -m unittest discover -s tests -v
hermes plugins doctor . --ci
python tests/herdr_smoke.py
```

The unit suite uses real SDK state and agent objects with an in-memory transport;
no gateway or model request is made. The smoke test creates its own hc terminal,
checks Unicode, rename and clear titles through `hc get`, then removes that
terminal. It leaves user tabs and processes untouched.

## Activity panel bridge (1.5.0)

The local-only Activity panel uses `HERDR_APP_HOME/data/hermes-activity`
(default `~/.config/herdr-app/data/hermes-activity`). Mod-owned `<term>.interest.json`
leases expire after six seconds. The bridge publishes owner-only `<term>.json`
snapshots only while requested, from the selected CLI’s already-live gateway
connection. No gateway startup, reconnect, session resume, or control RPC occurs.

A generation handshake binds terminal, profile, session, and connection epoch.
`subagent.list` and `process.list` run at most every two seconds on a single
bounded worker; only one selected child can request `subagent.tail`. Sections
retain last-known same-generation rows on errors, explicitly labelled unavailable
or unsupported. Completed rows disappear after successful refresh.

Snapshots have v, term, request_id, profile_id, session_id, generation, revision,
checked_at, subagents/processes sections (status, rows, truncated), and optional
detail. Bounds: 100 rows per section; 240-character goals/commands; detail limited
to 16 lines from 16 KiB; 256 KiB total. Unchanged snapshots renew liveness every
four seconds without changing revision. Expired leases cause no further reads.
Session/store assignments synchronously advance a binding incarnation, including
rapid away-and-back transitions. Cleanup verifies the published generation under
a per-terminal advisory lock shared with atomic publication, preserving replacement
producers. Process output is copied only for the expanded row. Total wire-budget
trimming sets section truncation flags; character bounds count Unicode code points.

Both components run as the desktop user. Local snapshots contain private output
excerpts. No credentials, full environments, or raw RPC errors are stored. Existing
Hermes CLIs retain their loaded plugin; Chris must relaunch them to load 1.5.0.
The withdrawn 1.4.0 left-sidebar implementation stays withdrawn.

## Busy flip (1.6.0)

While the model waits at the prompt, background work can still be live: a
`delegate_task(background=true)` child, a `terminal(background=true)` process,
a `/bg` task. The turn is over, so the plugin emits `done` and Herdr ages it
to idle — the agents list then claims the session is idle while a subagent
grinds away.

The heartbeat thread already samples the CLI's status-bar snapshot every
500 ms; that snapshot carries `active_background_tasks`,
`active_background_processes` and `active_background_subagents`, fed by the
CLI's own caches (no new RPCs). When any counter is positive and the last
emitted state is `idle` or `done`, the plugin emits `working`; when the
counters drain to zero, it emits `idle`. No `msg` is attached — the agents
list needs only the state.

Precedence: the flip never overwrites `blocked`, `error`, a mid-turn
`working`, or the quit `clear`; a natural emit takes ownership back
immediately. A background delegation's result re-entering the conversation
looks like any other turn, so the natural `working` → `done` sequence still
closes the loop.

## License

MIT

## Record title mirror (1.7.0)

Every OSC 7501 report also carries the current conversation title in the
spec's `title` key (base64 UTF-8, trimmed to the spec's 192 decoded-byte
cap), mirroring the OSC 2 title so record-aware terminals read the label
from the status record alone. A report replaces its record, so `title`
repeats on every report like `app`, and the emit dedupe key includes the
title. A rename between turns re-emits the current state with the new
title. The OSC 2 channel is unchanged; term's default `Hermes` fallback
applies when no title exists yet.

## Vitals sidecar (1.3.0)

When Hermes runs inside an hc terminal (`$HC_TERMINAL_ID` set, address like
`t3` or `devbox/t7`), the plugin samples the CLI's own status-bar snapshot
(`_get_status_bar_snapshot()`) on status transitions and writes
`~/.config/herdr-app/data/hermes-vitals/<address>.json` — contract v1 (snapshot keys verbatim):
`v`, `term`, `ts`, `model`, `context_pct`, `context_detail`, `avg_velocity`,
`avg_latency`, `cache_hit_pct`, `session_total_tokens`, `compressions`,
`duration`, `active_background_tasks`, `active_background_processes`, `active_background_subagents`,
`prompt_elapsed`, `state`. Writes are atomic, throttled to 500 ms, deduped,
and fail-open; the file is removed on exit. Bare-terminal and tmux Hermes
never write vitals. Herdr mods read the directory; the file is the contract.
