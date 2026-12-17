# OSC 7501 standards audit of herdr-osc7501 v1.6.0

Date: 2026-12-17. Auditor: Winston. Scope: the OSC 7501 producer in
`__init__.py` at commit ec43ecc, audited against the Program Status
Protocol specification revision 0.4. The vitals, activity and title
sidecars sit outside this protocol and outside this audit.

## Sources

- Specification, revision 0.4 (2026-10-10):
  https://www.superlogical.com/rex/docs/build/program-status
- Announcement and rationale by the author:
  https://mitchellh.com/writing/program-status-osc7501
- Herdr TUI parser source: herdrdev/herdr `src/pane/osc.rs`
  (fetched 2026-12-17).
- Herdr desktop record support: herdrdev/herdr-app issues 627 and 628
  (fetched 2026-12-17, both open).
- Adopter registry: https://areweosc7501yet.com/ (fetched 2026-12-17).
- Local code: `__init__.py`, `tests/test_plugin.py`,
  `tests/test_busy_flip.py` at ec43ecc.

## Method

The audit read the specification first, then the local documentation and
tests, then the source. A Python harness loaded the plugin and fed
eighteen reports through a validator that reimplements the specification
grammar: pair alphabet, key length, state and kind vocabularies, base64
decoding, decoded control characters, decoded and encoded size limits,
and the whole report size limit. A second probe exercised the hook path
`_on_blocked` with a multi-line command. Both probes ran with the
Hermes runtime Python. No tests from the repository suite were run.

## Specification rules that bind a producer

1. A report is `ESC ] 7501 ; pairs ST`. Pairs are `key=value` joined by
   `:`. Values stay inside `[A-Za-z0-9_.,+/=-]`.
2. `state` is required and must be one of `idle`, `working`, `done`,
   `blocked`, `error`, `clear`. An unknown state makes the terminal
   discard the whole report.
3. `kind` is valid only with `blocked` and must be `permission`,
   `question` or `auth`.
4. `msg` and `title` are base64 of UTF-8. The decoded text must not
   contain control characters. A report whose decoded `msg` holds a
   control character is discarded whole. Nothing from it is applied.
5. A report replaces its record completely. A program that wants `app`
   on a record must include it in every report.
6. Whole report limit: 4096 bytes. Encoded `msg` limit: 2732 bytes.
   Decoded limit: 2048 bytes.
7. Feature detection is optional. A program that cannot read replies may
   send reports without querying.
8. A program that exits right after finishing SHOULD leave a `done` or
   `error` record behind.
9. Terminals MUST drop `working` and `blocked` records on process exit
   or a new shell prompt. `done` and `error` survive both.

## Verified conformance

| Rule | Status | Evidence |
| --- | --- | --- |
| Sequence shape and terminator | Pass | `sequence()` builds `\x1b]7501;` + pairs + `\x1b\\`. Harness matched the grammar on all cases. |
| State vocabulary | Pass | Only the six defined values appear. Unknown values never reach the wire. |
| `kind` gating and vocabulary | Pass | `sequence()` appends `kind` only when state is `blocked` and the value is one of the three. Verified for all states. |
| `msg` encoding and size | Pass | Base64 of UTF-8. The 120-character cap keeps every field far below the limits. Oversized input drops `msg` and keeps the report. |
| `app` on every report | Pass | `sequence()` always appends `app=hermes`. The value matches `[A-Za-z0-9_.+-]{1,32}`. |
| Record replacement semantics | Pass | The resume emit `working` carries no `msg`, so the previous message leaves the record. Test `test_block_clears_message_when_work_resumes` covers it. |
| Control character hygiene, modal and result paths | Pass | `_message_text` takes the first non-empty line and strips `Cc`, `Cf` and `Cs` categories. This also disarms direction overrides, which are `Cf`. |
| Whole report size | Pass | The largest emitted report stays under 100 bytes. |
| Feature detection | Pass | The plugin never queries. The specification permits this for programs that cannot read replies. Reading `/dev/tty` for a reply would steal user keystrokes, so skipping is correct. |
| Quit behaviour | Pass with a note | The fork clears its records on quit. The specification prefers a surviving `done` record, but `clear` is a legal program action. The choice is deliberate and documented in the README. |
| Producer dedupe | Pass | Repeated identical reports are not written. The specification asks terminals to rate-limit, and a quiet producer helps. |
| tmux passthrough | Pass | Reports are DCS-wrapped with doubled `ESC` bytes when `TMUX` is set. |

## Findings

### F1. Defect: the hook path can emit a control character in `msg`

Fixed on branch `fix/busy-ownership-and-hook-msg` (2026-12-17): the
short-command path now runs through `_message_text`. A separate audit on
the same day found a second defect, in the busy-flip ownership handoff;
the fix branch carries both.

`_on_blocked` passes a short approval command to `_emit` as raw text.
The command bypasses `_message_text`. A multi-line command, for example
`echo hi` then `echo bye` on a second line, reaches the wire with a
newline inside the decoded `msg`.

The specification discards such a report whole. A strict terminal such
as Rex would drop the `blocked` state entirely, and the user would never
learn that the session waits on approval. The Herdr TUI parser ignores
`msg` content, so the defect is invisible there today. The desktop
parser is not verified, and any future strict consumer would hit it.

Probe result, executed 2026-12-17:

```
HOOK PATH command w/ newline -> 'echo hi\necho bye'
MODAL PATH same command -> 'echo hi'
```

The modal wrapper path and the result path sanitize correctly. Only the
hook path leaks. The hooks fire in the CLI process for one-shot and
no-gateway runs, so the blast radius is those runs.

Fix, one line in `_on_blocked`:

```python
if isinstance(command, str) and command and len(command) <= _LONG_COMMAND:
    text = _message_text(command)
```

The `description` fallback already handles the case where sanitization
returns `None`. A regression test should assert that a multi-line
command emits only its first line.

### F2. Enhancement: report background work as child records

The busy flip in 1.6.0 flips the root record to `working` while
background subagents, processes or tasks run. The specification offers a
native answer: hierarchical records. The root may stay `idle` while each
child reports `state=working:id=<segment>:title=<base64>`.

Evidence that the lane now works:

- herdr-core keeps records. Issue 627 quotes `hc get <terminal>` showing
  a `records` map with `app`, `state` and `title` while the root status
  is `done` or `idle`.
- herdr-app passes `records` to mods through `terminals()`.
- Claude Code 2.1.318 reports each running subagent as a record beside
  its root status. Issue 627 was filed against exactly that behaviour.
- herdr-app pull request 628 makes the stock Agents panel count working
  and blocked records. It is open and unmerged today.

The withdrawn 1.4.0 experiment anticipated this in its Task 4 follow-on:
a parser extension in herdr-core could collapse the roster sidecar into
the native channel. That extension has arrived. Records replace the
sidecar contract with one sequence per child, and no consumer mod is
needed once pull request 628 lands.

Record rules to respect: id segments match `[A-Za-z0-9_.+-]{1,32}`, at
most 128 bytes and eight levels. Subagent ids such as `sa-3-9f2c` fit.
A finished child clears with `state=clear:id=<segment>`. The existing
root `clear` on quit already removes every record on the terminal.

Recommendation: hold this as an experiment until herdr-app 628 merges.
Follow the established rollout order: emit only with no visible change,
then render. The busy flip stays as the fallback for surfaces that
ignore records. Both lanes can coexist if the flip is suppressed while
records are live, because both claim the same truth.

The withdrawn subagent integration forbids redeploying its sidecar
architecture without new design approval. This lane is a different
architecture, but it changes what the sidebar can show, so it needs the
same design approval before any build.

### F3. Enhancement, low priority: mirror the conversation title into the root record

Built on branch `feat/record-title` (2026-12-17) as version 1.7.0: every
report carries `title` (base64 UTF-8, 192 decoded-byte cap), the dedupe
key includes it, and a rename between turns re-emits the record.

The fork publishes the conversation title through OSC 2. The
specification also defines `title` on records and says the root record
label is normally the window title. Adding `title=` to every report
costs roughly 40 to 60 encoded bytes and would let record-aware
consumers show the conversation title without reading OSC 2. Herdr
desktop records carry `title` for child records per issue 627. Whether
the root record title is exposed is unknown. Treat as an optional
experiment after F2.

### F4. Considered and declined: the `progress` key

The specification allows `progress` from 0 to 100 with `working` or
`blocked`. The vitals snapshot carries `context_pct` and goal turn
budgets, but neither is an honest completion percentage. Emitting a
speculative number would mislead every consumer. Declined.

## Verdict

The fork is a disciplined implementation of the specification. Twelve
checked rules pass. One producer path can emit a control character and
must be fixed. Two enhancement lanes exist, and both need a decision
from Chris before any code changes.

No repository tests were run, per the standing rule. The plugin install
at `~/.hermes/plugins/herdr-osc7501` still matches commit ec43ecc. This
document is the only change in the working tree.
