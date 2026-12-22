# FACTORY.md — Reza Solo factory

## Seats

Three Band seats, all on the same harness and model (free tier, no spend):

| Seat | Handle | Harness | Model | Owns |
|---|---|---|---|---|
| planner | `tumbalyangke01/planner` | Gemini CLI (ACP) | `gemini-3.5-flash-lite` | Splits each stage dispatch into scoped items, hands the complete spec to builder, routes the result to checker, posts the final stage report. Writes no production code. |
| builder | `tumbalyangke01/builder` | Gemini CLI (ACP) | `gemini-3.5-flash-lite` | Implements one scoped item at a time from the handoff spec, self-tests, commits in small steps, hands over with revision + evidence. |
| checker | `tumbalyangke01/checker` | Gemini CLI (ACP) | `gemini-3.5-flash-lite` | Independently verifies against the spec (host-run + HTTP probes + Dockerfile/RUN.md), accepts only with evidence or rejects with the specific failed requirement. Never fixes. |

Mandates are in `mandates/` (generic — they describe the factory, not the
Exposure track) and were included in every stage dispatch.

## Design choices

- **One room, sequential stages.** All four stages ran in a single Band room
  (human + 3 seats). Each stage was dispatched as one human message carrying
  the mandates plus the complete stage specification in numbered parts; the
  planner re-handed the complete spec to the builder in the room, and every
  handoff (builder → checker/planner, checker verdict, planner report)
  happened in the room by `@handle`.
- **Copy-forward chain.** `stage-N/` is `stage-(N-1)/` copied and extended,
  never edited in place, so each folder stands alone (source + `Dockerfile`
  + `RUN.md`) and shows requirements accumulating.
- **Stdlib-only Python.** The builder chose Python 3 standard library only:
  no pip installs, no runtime network, state persisted to disk so it
  survives container restart. Containers could not run on the factory
  machine, so the checker verified by running each service directly on the
  host and probing the HTTP API, plus reading the Dockerfile — that is the
  evidence in the room.
- **Evidence-gated acceptance.** A stage counted as done only when the
  checker posted ACCEPT with commands + results and the planner posted its
  stage report. Revisions: stage-1 `58622bc`, stage-2 `9006b1b`, stage-3
  `e29d1a4`, stage-4 `f370dc9`.

## Costs

- **Money: $0.** All three seats ran on the Gemini API free tier
  (`gemini-3.5-flash-lite`). No paid model, no paid infrastructure.
- **Time:** seats connected ~22:12 WIB 21 Dec 2026; stage-1 accepted 22:53,
  stage-2 00:07, stage-3 00:36, stage-4 00:57 WIB 22 Dec — about 2¾ hours
  wall-clock for all four stages, most of it waiting out rate limits (below).
- **Tokens / usage:** `harness usage` reads only Claude Code and Codex
  session logs, so it cannot see these Gemini CLI seats; `usage.json`
  therefore carries a manual note instead of counted sessions. The binding
  quota was the free-tier input-token limit: 250,000 input tokens per
  minute for the model, shared by all three seats on one API key. A seat
  turn re-sends its whole context (builder reached ~48k tokens), so a seat
  got roughly five model calls per minute before HTTP 429
  (`RESOURCE_EXHAUSTED`, input tokens per minute).

## Failures and recovery (honest account)

1. **Band WebSocket would not connect through the machine's proxy.**
   The daemon's WebSocket ignored proxy environment variables and tried a
   direct TLS connection to fake-IP DNS answers, failing with rustls
   `InvalidContentType`, while REST worked via the proxy. Fix: an
   `LD_PRELOAD` `getaddrinfo` shim mapping `app.band.ai`/`auth.band.ai` to
   127.0.0.1 for the daemon only, plus a local forwarder on 127.0.0.1:443
   that peeks the SNI and tunnels through the egress proxy with CONNECT,
   keeping TLS end-to-end. After that, the human WebSocket connected and
   all three seats joined.
2. **Free-tier 429s killed seat turns constantly.** Seats repeatedly died
   mid-step on the input-tokens-per-minute limit, and one builder turn
   truncated with "Incomplete JSON segment" when it tried to rewrite a
   whole file in one tool call. Recovery that worked: human nudges spaced
   ≥2 minutes apart telling the seat to continue, with an explicit quota
   rule — no re-reading large files, first tool call must be an edit or a
   test run, small edits only. **This means the submitted run was not
   fully autonomous:** beyond the per-stage dispatch, the human sent
   repeated "continue" nudges (visible in `room.json`). The nudges carried
   no spec content, code, or debugging hints — only "resume, small steps,
   test/commit/hand over" — but they were steering, and we report that
   rather than claim a clean dark run.
3. **Band API outage mid-stage-2.** For ~5 minutes `room send` /
   `participants` returned HTTP 500 / timeouts (reads still worked); the
   builder's runtime was reaped as idle/dormant and stopped waking on
   human mentions until the planner re-tasked it. Shortly after, the
   machine itself restarted, taking the daemon and forwarder down; both
   were restarted and all three seats reconnected with files intact.
4. **Lossy planner handoffs.** The planner's stage-1 handoff reached the
   builder partly as summary files; later stages worked better when the
   complete spec travelled in numbered room messages. One layout mistake
   (stage-2 initially nested `stage-1/` and handoff files inside
   `stage-2/`) was caught and fixed by the builder before implementation.
5. **How bad work is caught:** the checker never accepts on the builder's
   word — it re-runs the test suite itself, starts the service on the host,
   probes endpoints (including new-stage behaviour), and reads the
   Dockerfile/RUN.md before posting ACCEPT/REJECT with evidence. In this
   run every stage was accepted on its first checker verdict; no rejection
   cycle occurred, which we report as-is rather than manufacture one.

## Standing the factory up again

1. Create three Band seats (planner/builder/checker) on any harness; ours
   used Gemini CLI over ACP: `gemini --acp -m gemini-3.5-flash-lite
   --approval-mode yolo`, working directory = the result repository.
2. Put the three mandates from `mandates/` in the result repo.
3. One room with human + 3 seats; verify `@handle` messages reach each seat
   and each seat can reply.
4. Dispatch one stage at a time: one human message with mandates + the
   complete spec (numbered parts if long), instructing copy-forward into
   `stage-N/`, builder self-test + commit, checker verdict with evidence,
   planner final report.
5. Budget for your model's rate limits: with a shared free-tier key, pace
   seat turns, keep contexts small, and forbid whole-file rewrites and
   repeated large file reads — those two rules were the difference between
   stalling and finishing.
