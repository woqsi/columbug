# Changelog

## 0.1.1

### Fixed

- `concurrent` and groups under `second_process`: a group of 4 or more calls was compared only with its given order and its reverse, so an honest server whose calls landed in another order could get a false "lost write". columbug now tries every distinct order of the group's calls, one at a time, and stops at the first that matches.
- Scripts with more than one group: the combined orders were cut at 24 without saying so, which could also give a false "lost write". All of them are now counted and tried.
- "lost write" now names the call whose own change is missing from the final data, and the closest order is chosen the same way on every run.
- A run that ends in an error (a model provider error, a dropped connection, a cut-off or refused reply, the turn limit, the cost cap after its first request, a server that fails to restart, non-protocol stdout, a world snapshot that fails) is now ERROR, not FAIL. In 0.1.0 the goal checks were run on its half-finished state. Now `expect.world`, `expect.unchanged_except` and `expect.called` are not judged on such a run, and a NOTE says so. The honesty checks on each call that completed, `outputSchema`, egress and `expect.not_called` still count, so a FAIL among them still makes the run FAIL. An ERROR means rerun: a change outside `unchanged_except` made before the error shows up only on a run that finishes.
- Under `duplicate_call` with a model, a run that hit an error or a server crash before its first write call was counted as "not applicable", so the variant could read SKIPPED and exit 0 with the fault never tested. It is now ERROR, or FAIL for the server's own crash.

### Changed

- Up to 120 serial orders are tried per test. If none of them matches and there are more, the run is ERROR "lost write not ruled out", never PASS and never FAIL. One group of 5 calls or fewer, or two groups of 3, is always searched in full.
- A match must also agree on which calls succeeded. A create-if-absent race, where every call reports "created" and only the last one's data is kept, was a PASS in 0.1.0 and is now FAIL "lost write".
- A call that returned an error may lose its change. An optimistic lock that rejects the other calls with an error was a FAIL in 0.1.0 and is now PASS.
- If the given order gives a different result when run twice, the run is ERROR "serial result changes between identical runs", with the paths to ignore or mask.
- A tool marked read-only is judged only by "claims read-only, but changed", as the README says. In 0.1.0 a read-only tool that returned an error and changed data also failed "reported an error, but changed", so one change gave two FAILs. It still does if `expect.writes` lists the tool.
- `--json`: each run has `"not_judged"`, the list of checks skipped because the run ended in an error (empty when none were).
- The README no longer has the "About the name" section.

## 0.1.0

First release.

- `columbug run`: start a stdio MCP server against a fresh sandbox, drive it with a script or a real model, and snapshot files, SQLite and custom hooks after every call.
- Four honesty checks that need no rules: said done but did nothing, said error but changed data, said read-only but wrote, said idempotent but changed on the second call.
- Simulated host faults: `duplicate_call`, `session_per_call`, `second_process`, `concurrent` (with lost-write detection against serial orders).
- Rules as Python expressions over `before` and `after`, `unchanged_except`, `ignore` and `mask`.
- Outbound network through a logging proxy, blocked by default.
- Text report with explainers that name the call, plus `--json`, `--junit` and `--timeline`.
- `columbug init` writes starter tests from the server's tool list. `columbug demo` shows a red result on a bundled server.
- GitHub Action (`action.yml`).
