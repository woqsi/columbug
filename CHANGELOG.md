# Changelog

## 0.1.0 (unreleased)

First release.

- `columbug run`: start a stdio MCP server against a fresh sandbox, drive it with a script or a real model, and snapshot files, SQLite and custom hooks after every call.
- Four honesty checks that need no rules: said done but did nothing, said error but changed data, said read-only but wrote, said idempotent but changed on the second call.
- Simulated host faults: `duplicate_call`, `session_per_call`, `second_process`, `concurrent` (with lost-write detection against serial orders).
- Rules as Python expressions over `before` and `after`, `unchanged_except`, `ignore` and `mask`.
- Outbound network through a logging proxy, blocked by default.
- Text report with explainers that name the call, plus `--json`, `--junit` and `--timeline`.
- `columbug init` writes starter tests from the server's tool list. `columbug demo` shows a red result on a bundled server.
- GitHub Action (`action.yml`).
