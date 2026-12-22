# Reza Solo — Dark Factory (Exposure track)

Team: **Reza Solo** (solo team, M. Reza Fahlevi)
Track: **Exposure**
Event: Starfield Labs Dark Factory Hackathon (deadline 23 Dec 2026, 00:00 WIB)

A three-seat software factory in Band built the Exposure service through all
four stages on the night of 21–22 Dec 2026 WIB. Each stage folder is a
complete, standalone service (Python 3 standard library only, `Dockerfile` +
`RUN.md` + `server.py` + `test_server.py`), carried forward and extended from
the previous stage:

- `stage-1/` — core Exposure service (rev `58622bc`)
- `stage-2/` — ecosystems, version ordering, plan slots, yanked releases,
  freezes, dashboard (rev `9006b1b`)
- `stage-3/` — dependencies, top-level packages, plan updates, reading the
  past (`as_of`) (rev `e29d1a4`)
- `stage-4/` — revisions, late scans, accepted risk, amendments,
  withdrawals, reading what was known (rev `f370dc9`)

## How to read this repository

- `FACTORY.md` — the factory: seats, design choices, costs, failure handling
  (including an honest account of where the run needed human nudges).
- `mandates/` — one generic mandate per seat (`planner.md`, `builder.md`,
  `checker.md`), each naming the seat's harness and model.
- `room.json` — the Band room the factory worked in, downloaded unchanged
  from Band (added at submission packaging).
- `usage.json` — model usage report (see the note in `FACTORY.md`: the seats
  ran on Gemini CLI, which the harness usage tool does not read).
- `stage-1/` … `stage-4/` — the services, one folder per completed stage.
  Run any of them by following its own `RUN.md`.

All stage code was written by the Band seats (planner / builder / checker);
the human wrote only this README, `FACTORY.md`, and the packaging files.
