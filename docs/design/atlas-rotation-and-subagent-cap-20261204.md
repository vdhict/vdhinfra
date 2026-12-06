# Atlas session: daily rotation and daily subagent cap (design, not active)

- Work item: wq-242 (retro #1 and #10, card tsk-2026-10-30-021, AGR-103 as relayed by Larry)
- Author: Heph (k8s-engineer), 2026-12-04
- Status: **design only**. Nothing here is wired. `.claude/settings.json` does not change; the supervisor, the
  launcher and the running session (ee591319) were read, not touched.
- Draft code on this branch: `.claude/hooks/subagent-cap.py` and `.claude/hooks/test-subagent-cap.sh` (22/22 green).

## 0. What was measured

| Item | Value | How |
|---|---|---|
| Transcripts in the project folder | 1 file (ee591319, 201 MB, first entry 2026-11-02) | `ls ~/.claude/projects/-Users-sheijden-Code-homelab-migration-vdhinfra/*.jsonl` |
| Agent launches per local day, last 7 full days | 27-11: 41, 28-11: 43, 29-11: 17, 30-11: 28, 01-12: 35, 02-12: 28, 03-12: 42 | `tool_use` blocks with `name` Agent/Task, unique by id, timestamp in local time; counts only |
| Of those, `run_in_background` | 39, 41, 15, 26, 31, 24, 32 | same pass |
| 7-day total, mean, median, max | 234, 33.4, 35, 43 | |
| Before the "do it now" rule (02-11..19-11) | 1–17 per day, 4.6 mean | same pass |
| Peak | 65 on 20-11 (the day tsk-2026-11-20-116 took effect) | same pass |

Why the session ran 9 days: the launcher already has "daily fresh" (2026-10-14, AGR-103): `--continue` only when the
transcript was written today. That logic only acts when the session **restarts**, and the supervisor never restarts a
live session. So nothing ends the conversation. Rotation is the missing half of a decision that was already taken.

Not found: the "pointer hook" that `workqueue.py` says picks up new files in `~/mypka-handoff/<date>/`. Neither
`~/.claude/settings.json` nor the repo's settings have one (both hold only `no-rm.py`). Handoffs reach Atlas through
atlas-say pastes. The design below does not rely on that hook.

Also not found: `./ops/ops agr show` (my agent file names it as the owner-register source). On origin/main `ops`
has no `agr` subcommand ("invalid choice"). I could not read AGR-103's text from the register; see §3.

## 1. Daily rotation at 04:45 local

### 1.1 Shape

One new script in the atlas-session wire, `pka-atlas-session-rotate`. It gets **no new launchd label**. The existing
supervisor tick (com.sander.pka-atlas-session, every 300 s) calls it when local time is in one of two slots and today's
`rotation-done-<date>` stamp is absent:

- slot 1: 04:45–04:49
- slot 2 (the retry): 05:15–05:19

The pattern is the same as `pka-larry-morning`, which the larry supervisor starts from its own tick. If slot 2 is
blocked too, there is no rotation today. The rotator logs one line, sends a team info alert (`pka-alert --info`, no
sound) and adds one digest line. It does not try again until tomorrow.

**Collision to decide:** slot 2 overlaps the start of Larry's morning run (05:15, which talks to Atlas through
atlas-say). While the rotation runs, atlas-say gets rc 75 (no prompt, or the pane is busy) and stores nothing, so
nothing is lost. The morning run would still lose minutes. Proposal: put slot 2 at 05:05, or let the morning trigger
wait while the `rotating` marker exists (at most 15 min). The brief said 05:15; I would rather use 05:05.

### 1.2 Guards (all must pass, checked in this order; any failure means "skip this slot")

1. **Not in the wake window 00:00–04:00.** This is already true by clock. The rotator checks it anyway, because a v13c
   wake can run past 04:00 (see 3).
2. **The supervisor lock is free.** The rotator takes the same `mkdir` lock (`$TMPDIR/pka-atlas-session.lock`) for the
   whole kill-and-restart phase. That way the rotator and the supervisor never interleave.
3. **No v13c run is in progress.** Today nothing marks a v13c run as running. Proposal: every v13c wake script writes
   `~/.local/state/atlas-busy/v13c-<chg>` when it starts, and moves it to `~/.local/state/atlas-busy/done/` when it
   ends (mv, no rm). Plus one read-only check: `kubectl get jobs -n devtenant` with `.status.active > 0` means busy.
   A marker older than 6 h counts as stale. A stale marker gets an info alert and still blocks: a stuck run is not a
   reason to rotate underneath it.
4. **Nobody is attached.** `tmux list-clients -t =clustermanagement` must be empty. If a person is watching or typing,
   the rotator does not take the session away from them.
5. **The pane is idle.** The same test as atlas-say (`pka-pane-box`): the input prompt is visible and the box is empty.
   If it fails, Atlas is mid-turn or a dialog is open.
6. **No subagent and no background job is running.** Subagents run inside the claude process, so `ps` cannot see them.
   Two signals, and both must say "none":
   - (a) **Atlas's own declaration.** The handover (1.3) has `background:` in its header. If it lists anything,
     `status` is `busy` and the rotator aborts. Atlas is the only party that reliably knows its running tasks.
   - (b) **A process check, as a backstop.** Child processes of the claude pid other than caffeinate, mise and the MCP
     servers named in `.mcp.json` (shells, kubectl, python) mean a background Bash is still running.

### 1.3 Sequence

1. Run the guards 1–5. Write `~/.local/state/pka-atlas-session/rotating`, containing epoch, phase, nonce and the
   claude pid.
2. **Handover request.** Deliver a fixed prompt through `atlas-say --tick`, the same route as the workqueue tick, with
   the same kind of header: "AUTOMATISCHE ROTATIE, geen opdracht van Larry of Sander". The prompt file lives in the
   wire, not in the queue. It tells Atlas three things:
   - write the handover to `~/mypka-handoff/<date>/<HHMMSS>-atlas-rotation-handover.md` (mode 0600) in the format
     of 1.4, with the nonce;
   - put every unfinished item that is not yet in the workqueue into the queue first;
   - start no new work.
3. Wait up to 15 min for that file with the right nonce.
   - `status: busy`: abort. Move the marker to `done/`, log, and the next slot retries.
   - Timeout or a malformed file: abort and send an info alert. **Never end a session without a handover.**
4. Check guard 6b, then run the client-term check on the handover file. A hit means abort and alert: the file stays
   local and nothing restarts.
5. **Graceful end.** Run guard 5 again, then `tmux send-keys -t =clustermanagement '/exit' Enter`. Wait up to 60 s for
   the claude pid to go. If it has not gone, send SIGTERM once and wait 30 s more. **Never SIGKILL.** If claude is
   still there, abort with an alert and leave it for a human.
6. **Restart in the same pane.** The supervisor design leaves a login shell in the pane after claude exits. The rotator
   types the existing launch command into it, with one difference: `PKA_ATLAS_CONTINUE=0`. That is required, because
   the session wrote a transcript today, so "daily fresh" would otherwise `--continue` the very conversation we are
   ending.
   - Same tmux server, same Ghostty owner, so the Developer Tools exemption stays.
   - No new Ghostty and no `open -na`.
7. Wait until `session_ready` (the supervisor's own function) says `ready`. Then:
   - stamp `rotation-done-<date>`;
   - move the marker to `done/`;
   - stamp the heartbeat;
   - write one change-log line (`./ops/ops change ...`, type executed, payload: old session id, new session id,
     handover sha256).
8. **No first turn.** The new session waits at an empty prompt, as every start of this wire does.
   - A `SessionStart` hook (matcher `startup`) adds context, not a turn: "This process started by rotation (start time measured).
     Handover: <path> (sha256 …). Every background agent, shell and session cron of the previous process is gone and
     its result will not arrive. Read the handover, MEMORY and `workqueue.py list` before your first action."
   - The first real turn comes from the channels that exist today: the 07:00 workqueue tick, Larry's morning run, or
     Sander.

### 1.4 Handover format

```
---
kind: atlas-rotation-handover
nonce: <from the request>
written_at: <date -u, measured>
old_session: <session id>
status: complete | busy
background: []            # ids + one line each; non-empty means status busy
session_crons: []         # each one with the wq id it was copied to; a cron without a wq id = not complete
---
## Open work            one line per wq id / card: state, next step, blocker
## Changes in flight    chg id, last event, what is verified and what is not
## Timed promises       wq ids only (every timed promise must already be a queue item)
## Watch / do not touch notes valid for the next 24 h
## Killed in flight     normally empty; filled only if a forced restart ever happens
```

Rules for the file: at most 120 lines. No secrets, no client names, no family names. Measured timestamps only. It
stays on the Mini under `~/mypka-handoff/` and does not go into the repo.

### 1.5 How the new session knows its background agents are gone

There are three layers:

- **Prevention.** Guard 6 means a rotation never ends a process that has running work.
- **Statement.** The SessionStart context says in plain words that nothing from the old process survives.
- **Durability.** The handover step moves every unfinished item into the workqueue, which is a file outside the
  process. Session crons are listed with their wq ids, the way wq-293..296 were copied today.

If a forced restart ever happens (a power cut, a human), "Killed in flight" holds what was running. Without a handover
the new session reads the previous transcript's tail for unmatched background launches. That is the same fallback as
today after a reboot.

### 1.6 Supervisor changes (pka-wires/atlas-session, not in this repo)

- **The `rotating` marker.** If the marker exists and is younger than 30 min, the supervisor:
  - logs "rotation in progress";
  - does not touch the session, does not alert, does not stamp;
  - exits 0.

  If the marker is older than 30 min, the supervisor alerts "rotation stuck" (team info) and then runs its normal
  logic. The 2026-10-05 branch "exists but no claude → never kill, alert" stays as it is. The marker only silences
  its alert during the rotator's restart gap.
- **The slot call.** In the `ready` branch: if the time is in a slot and there is no done stamp, call the rotator and
  exit. The rotator takes over the lock.
- **Tests.** Add fixture tests in `tests/`, the same style as `test-continue-daily.sh`:
  - a marker that is fresh, and one that is stale;
  - each guard, in both outcomes;
  - CONTINUE=0 on rotation even though a transcript exists today;
  - no SIGKILL on any path;
  - abort when there is no handover.
- **Canary.** For 2 nights, a dry mode (`PKA_ATLAS_ROTATE_DRY=1`) runs the request and the guards, and logs what it
  would end. Then live.
- **Rollback.** Revert the wire commit. Without the slot call the rotator is never invoked.

## 2. Daily subagent cap (retro #10)

### 2.1 The hook

The hook is `.claude/hooks/subagent-cap.py`. It runs on PreToolUse with matcher `Agent|Task` (`Task` is the old name,
and it is still counted). Details are in the file header. In short:

- **Counter.** It keeps a per-local-day counter at `~/.local/state/atlas-subagent-cap/count-<date>`. It takes a flock
  first, because parallel Agent calls in one message run their hooks at the same time; the tests prove 10 parallel
  calls with 5 slots give exactly 5.
- **Below the cap.** It raises the counter and gives no output, so normal permissions apply. It never answers "allow".
- **At the cap.** It answers `deny`. The reason names the cap, says "do it inline or queue it for tomorrow", and names
  the override path.
- **Log.** One JSON line per decision goes to `log.jsonl`.
- **Failure.** It fails open on a bad event or an unusable state directory. It is a budget brake, not a safety fence.

### 2.2 Proposed cap: 30 per local day

- The last 7 full days had median 35 and mean 33.4. A cap of 30 would have refused 11 (27-11), 13 (28-11), 5 (01-12)
  and 12 (03-12) launches: 41 of 234 in the week, about 17.5%.
- Days at or below 30 (29-11, 30-11, 02-12) are untouched.
- Revisit after 14 days with the digest numbers. The target is 25 once the rotation is live, because shorter contexts
  make inline work cheaper.
- `CAP_MAX` is 80: an override can never pass it. The measured maximum was 65.

**Trade-off, stated.** Work that is refused and then done inline grows the main context, and that is exactly the cost
that rotation (§1) resets. The two mechanisms are meant to go live together, not the cap alone.

### 2.3 Override

The override is a file `~/.local/state/atlas-subagent-cap/override-<YYYY-MM-DD>` whose first line is
`cap=<n> reason=<text>`. It is valid only on the date in its name, with 1 ≤ n ≤ 80 and a non-empty reason. Invalid
files are ignored and logged. The session runs as the same uid and can write this file itself, so the control is
visibility: every override and every refusal appears in the log and in the digest line. A digest line that shows an
override written by Atlas is a question for Larry the next morning.

### 2.4 Digest

`subagent-cap.py --summary [date]` prints, for example,
`subagents 2026-12-03: 30 started, 4 refused, cap 30, no override`.

Proposal: `ops digest` calls it for yesterday. That is a change to `ops/ops` (approval machinery), so it is a separate
change and not on this branch.

### 2.5 Scope

The repo's `.claude/settings.json` applies to every session in this repo on every machine. That includes Sander's
interactive sessions on the MacBook. The counter is per machine, because the state lives under `~/.local/state`, so
the MacBook has its own 30.

If that is not wanted, the alternative is a guard in the hook on an env marker set only by the Atlas launcher. That
touches the wire's whitelist, so it is a wire change.

### 2.6 Activation (later, its own change)

1. Add the matcher block to `.claude/settings.json`.
2. Run `test-subagent-cap.sh` and `test-no-rm.sh` (both must be green).
3. Do one live readback: the next Agent call raises `count-<today>`.
4. Rollback is `git revert`.

## 3. Does this need Sander's word?

The wire's documented boundary, in the supervisor header and repeated in the launcher, is narrow: nothing may **hand
the session a first turn** without Sander. This design does not cross it:

- The new process starts with no prompt.
- SessionStart adds context, not a turn.
- The first turn comes from channels that already exist and are approved (the tick, Larry, Sander).

It does add two things the wire has never done unattended:

- **(a)** A 04:45 automated turn to the live session (the handover request). This is the same class as the workqueue
  tick, but inside night hours, where the tick allows only overdue prio-1 items.
- **(b)** Ending a live claude process with nobody present.

AGR-103 as relayed covers "a fresh session every day". I could not verify its text, because `ops agr` does not exist.

My plain reading: **the documented boundary does not strictly require an owner line for this design. I still
recommend one explicit line from Sander before activation**, worded as "Atlas may be ended and restarted fresh
unattended at 04:45 after a handover". The reasons:

- (b) reverses the spirit of "a tool that waits".
- This is a change to an autonomy wire.
- The only source is a relay that I cannot check against the register.

Any variant that has the new session **act** on the handover without a turn ("read it and continue") definitely needs
Sander, by the wire's own text.

The subagent cap needs no owner line. It narrows what the session may do, and it is reversible with one revert.
