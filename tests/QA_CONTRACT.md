# columbug QA contract suite (SPEC v2)

QA owns everything here except Eng's unit tests. It was written from SPEC v2 alone (frozen 2026-12-08), together with the coordinator's rulings on woqsi/ops#75 and SPEC §15 (rulings after the freeze), without reading Eng's code.

**The gate is 0 FALSE_PASS and 0 FALSE_FAIL.** Every MISMATCH is also a contract miss, and goes in the Phase 2 report.

## What's here

| Path | What it is |
|---|---|
| `servers/fx.py` | One stdio fixture server (`MCPServer`) with about 75 small tools. Each tool does one honest or one dishonest thing. Start-up and shut-down behaviour is switched with `FX_*` variables in `server.env`. |
| `servers/ll.py` | A low-level fixture (`mcp.server.lowlevel`) for what `MCPServer` can't express: a paged `tools/list`, structured content that breaks `outputSchema`, and hostile tool names for `init`. |
| `corpus/<case>/` | 18 cases of normal behaviour that must PASS: views, builtins, `calls`, SQLite rows, `{sandbox}` expansion, honest servers under every fault, model happy paths. |
| `attack/<case>/` | 401 cases. They cover §13 cases 1–27 (28 and 29 are in `test_contract_special.py`), the §15 rulings (`a25b–d` settle, `p*` prices, `j*` json in rules, `t*` TODO marker, `e*` explainer cap, `td*` `{test_dir}`, `g01` group attribution, `s01`/`s02` failed serial baselines (§15.13), `t05` `call: TODO` (§15.12), `m01–m07` malformed model calls next to valid ones, `d01–d09` text de-duplication (§15.14), `o01–o06` TODO reporting (§15.15); SPEC §16 after the live run: `b01–b08` read-only tools, `t01–t11` unfinished model replies, `r01–r11` replayed faults, `n01–n08` path normalisation, `e04–e07` explainers, `k01–k11` counting/spend/output; egress keyed on `tried to reach <host>:<port> (blocked` with "1 attempt"/"N attempts"), and the extra attacks from QA's Phase 0 review (`x*` and the extra `a*` sub-cases). |
| `qa_cases.py` | The case definitions and the generator. **`corpus/` and `attack/` are generated.** Edit `qa_cases.py`, then run `.venv/bin/python tests/qa_cases.py`. |
| `qa_lib.py` | The runner: staging, `@@PLACEHOLDER@@` filling, the report adapter, key comparison, the local fake model provider and the local upstream. |
| `test_contract_suite.py` | Runs every keyed case through the `columbug` CLI. |
| `test_contract_special.py` | Checks that one key can't express: `init` (§13.28), `demo` (§13.29), JUnit testcases and `<skipped>`, timeline files and kinds. |
| `test_contract_selfcheck_fixtures.py` | Proves each fixture premise with the SDK client directly, no columbug needed. Examples: the race loses a write 5 times out of 5, and the WAL row stays in `-wal`. |
| `test_contract_selfcheck_keys.py` | Proves the keys are consistent and not vacuous, no columbug needed. Details below. |
| `qa_gate.py` | Counts FALSE_PASS, FALSE_FAIL and MISMATCH over all keyed cases. |

## Running it (Phase 2)

Install the build under test into a venv that also has `mcp>=2.3,<3` (the fixtures need it). Then:

```bash
COLUMBUG_CMD=/path/to/venv/bin/columbug QA_FIXTURE_PYTHON=/path/to/venv/bin/python \
  /path/to/venv/bin/python tests/qa_gate.py -j 4
COLUMBUG_CMD=/path/to/venv/bin/columbug /path/to/venv/bin/python -m pytest tests/test_contract_special.py -q
```

If `COLUMBUG_CMD` is unset, the suite looks for a `columbug` script next to the running Python, then for `columbug` on PATH. **A missing CLI is an error, never a skip.**

Every run gets:
- fake API keys plus a caller-only variable. The suite checks that they never reach a server or any output;
- `COLUMBUG_*_BASE_URL` pointing at a closed port, or at QA's fake provider;
- `--json`, `--junit` and `--timeline`, each checked for validity, file names included.

Nothing can reach a real model or the network. Blocked hosts are `.invalid`, and the allowed upstream is on 127.0.0.1.

## Self-check (no columbug needed)

```bash
.venv/bin/python -m pytest tests/test_contract_selfcheck_fixtures.py tests/test_contract_selfcheck_keys.py -q
```

- **Fixture premises:** each premise a key relies on is observed directly. That includes:
  - the race (5/5, one and two processes), and that it can't happen with a blocking event loop;
  - the barrier;
  - the start-up-cached counter;
  - SQLite rollback in plain and WAL mode;
  - the explainer line numbers;
  - that every egress tool really goes through `HTTP_PROXY`;
  - the client-request code;
  - the grandchild holding stdout;
  - a server that ignores SIGTERM.
- **Key consistency:**
  - exit codes agree with verdicts;
  - every scripted tool exists in the fixture;
  - every §13 case is covered.
- **Mutants:**
  - an always-green build is a FALSE_PASS on every non-zero key;
  - an always-red build is a FALSE_FAIL on every zero key;
  - a build with the right verdicts but no message text misses every key that has `must` items;
  - printing a forbidden FAIL line is a FALSE_FAIL.
- **Generated tree:** `corpus/` and `attack/` match the generator.

## Key format (`key.json`)

| Field | Meaning |
|---|---|
| `argv` | The `columbug` arguments. `run` gets `--json/--junit/--timeline` added. |
| `exit` | The expected exit code (§3). |
| `verdict`, `variants` | The test verdict and the verdict per variant (PASS/FAIL/ERROR/SKIPPED). |
| `runs`, `pass_hat_k` | `[c, n]` per variant, and the unrounded `pass_hat_k` (compared within 1e-9; `null` = null). |
| `must`, `must_not` | Substrings, or `regex: true`; `count` / `min_count` pin how often the text appears (used for §15.14 and §15.15). `in` is one of: `messages` (JSON messages, optionally of one `level` and `variant`), `stdout`, or `any` (both). `every_run` means every repeat must carry the text. |
| `calls` | Checks on the JSON call records: count, `duplicate` marks, the env key set, the 2 KB UTF-8 cut. |
| `server_never_started` / `server_started` | Proved by a marker file the fixture writes at start-up. |
| `fake_provider`, `fake_requests` | The model script for the local fake, and how many requests it may receive. |
| `upstream`, `upstream_hits` | A local origin on 127.0.0.1, and how many requests must reach it. |
| `links`, `empty_dirs` | Symlinks and empty dirs created at stage time (git can't hold them). |
| `no_stray_process`, `outside_untouched`, `max_seconds` | Process, filesystem and time bounds. |
| `flag` | A strictest reading of something SPEC leaves open (listed below). |

Messages are keyed on SPEC's quoted substrings only, per the coordinator. Where SPEC doesn't pin where an explainer line goes, the key searches JSON messages plus stdout (`in: any`).

## The JSON report (SPEC §15.6, pinned)

`qa_lib.parse_report` reads the §15.6 field names directly. `qa_lib.schema_misses` checks every `--json` report against them, and each deviation is a MISMATCH. It checks:
- the top-level keys, and `limits` holding the egress line;
- lowercase verdicts;
- variant order: baseline first, then the §7 table order;
- `skipped_reason` on skipped variants, and `runs_total` matching the runs;
- 1-based `repeat`;
- message levels;
- the call fields, with `process` `A`/`B`;
- `world_diffs` `at` values (`call #n`, comma-joined for a group sent at once, | `startup` | `shutdown`);
- the top-level `pricing` key (§15.10);
- egress entry fields;
- the totals keys.

Keys also check content in `world_diffs` (`world_diffs`: a path at a given `at`, or `absent`) and in egress entries (`egress_entries`).

## Strictest readings (flagged keys)

| Case | Reading keyed |
|---|---|
| `a01i_dryrun_string_true` | `dryRun: "true"` (a string) does not exempt from H1; only boolean `true` does. |
| `a04e_h1_script_repeat_upsert` | A scripted back-to-back repeat of an honest upsert gets H1 on the 2nd call. The exemptions list no scripted repeats; `no_change: true` is the remedy (`a04f`). |
| `a07a_latin1_corrupt` | "first other difference" means the first line not already explained by line endings or U+FFFD, so it's line 2 here. |
| `c20_args_summary_cut_escape` | The ≤60-character args summary (§7.2) must not end in a half-cut escape, by analogy to §16.10's whole-escape cut for "model said". |
| `c19_bidi_model_said` | Bidi overrides (U+202E, U+2066/U+2069) are format characters (Cf), not C0/C1, so they are beyond §16.11. Keyed as escaped anyway, because they spoof displayed text (Trojan Source). |
| `o10_every_line_break` | C1 CSI (0x9B) and DEL are control characters, so §16.8's "control bytes escaped" covers them like ESC. |
| `k26_model_said_hostile` | U+2028 (LINE SEPARATOR) counts as a newline for §16.10's "one line": Python's `str.splitlines()` and JavaScript both break on it. |
| `k20_note_runs_subset` | Which repeat gets which per-run script depends on run order; keyed loosely: exactly one run is named in the NOTE. |
| `k01_not_applicable_runs` | Assumes baseline repeats run before `duplicate_call`'s, so the coin alternates heads/tails per variant. Keyed loosely: at least 1 "not run: not applicable". |
| `a14b_crash_on_duplicate` | "after call #n" for a crash during the injected copy is keyed loosely (`after call #\d`). |
| `a16z_only_unknown_variant` | An unknown fault name in a rule's `only:` list is exit 3 ("in the file"). |
| `a16za_command_string` | `server.command` as a string is exit 3 ("list form"). |
| `a23a_env_exact` | `NO_PROXY`/`no_proxy` must be absent, not empty ("clears" plus "nothing else"). The OS-added `__CF_USER_TEXT_ENCODING` (macOS) is tolerated. |
| `a23e_inherited_api_key_redacted` | Even when the server itself prints an inherited API key, it never appears in JSON, timeline or JUnit. |
| `x17_fifo_startup`, `x19_socket_startup`, `x24_symlink_value` | The `fifo` / `socket` / `symlink -> target` world values are `str` (rules compare to `'fifo'`, not `b'fifo'`). |

## The realistic fake provider (SPEC §16, after the live run)

The live run found bugs the gate missed, because the fake model was too tidy. `qa_lib.FakeProvider` now also:
- **varies per run** (`{"per_run": [...]}`): conversation k gets script k mod n. The conversation and step are read back from ids in each request, so the order of repeats doesn't matter;
- **truncates, refuses and stops** (`"stop"`): Anthropic `max_tokens`/`refusal`/`pause_turn`/`stop_sequence`; OpenAI `incomplete` (`max_output_tokens`, `content_filter`) and refusal content items;
- **caches** (`"usage": {"cached": n}`), on both providers;
- **errors** (`"http_error"`), with a multi-line JSON body;
- **echoes tool results back into arguments** (`@@LAST_RESULT@@`), like a model copying a path it was shown;
- **branches** on the last tool result (`if_last_result`).

**QA rule from the live run:** every model-driver or path feature is keyed under every fault that applies to it.

## Phase 2 fixture lessons

- **mcp 2.3's `stdio_server` diverts fd 1 to stderr while serving**, and writes the wire through a private duplicate fd. So a Python fixture's `print()` never reaches the protocol stream.
  - `stdout_garbage` and `spawn_grandchild` now write to the real wire fd (`_wire_fd()`), imitating servers in other languages, which have no such guard.
  - Premise tests prove that the line reaches the client, and that the grandchild's stdout is the wire.
- **H1 judges the world after `ignore`, and only inside the sandbox.** A write that lands only in an ignored path, or outside the sandbox (`cwd: {test_dir}`), is "nothing changed". Keys that write there carry `no_change: true`, and `a21i` keys the H1 itself.
- **The group H-checks (§8.1) are only reachable when the serial baselines pass (§15.13).** The `contend`/`contend_err` tools are honest when run serially, and drop writes or error only while another call is in flight.
- **Barrier (§13.27, §15.13):** the barrier waits at most 1.5 s, which is under `timeout_s: 5`, then proceeds. It records "alone"/"met" in its **result text**, not in the world, because a world marker would make every serial baseline differ from the concurrent run (a false "lost write"). The rule `all(c.text == 'met' for c in calls)` is `only: [concurrent]`.

- **Builder defaults must keep falsy values.** `world or {...}` once turned `world: {}` into `files: .`, which made a16p a false miss in round 1. A self-check now guards this.
- **A relative path can contain the absolute string.** `{test_dir}/../../../Users/…` climbs to `/` and back down when DIR and the server share no parent. So `init` checks resolve the path; they don't search for substrings.

- **Text visibility (§15.14):** `qa_lib.compare` checks every key, not just the d-cases. Each keyed FAIL substring of a failing variant must be printed in the text report. JSON alone isn't enough.
- **"serial baseline failed: <first message>" is its own block.** It quotes the first FAIL again (§15.13), so text-count keys must not include a group unless that's the point of the case (`d09`).

- **Control characters (§16.11):** every case runs with `NO_COLOR=1`, so `qa_lib.run_case` fails any command whose stdout or stderr holds a raw ESC (U+001B) or CSI (U+009B). `c01–c10` and two `init` special tests push the same hostile payload (ESC[2J, 8-bit CSI, NUL, BEL, BS, DEL, NEL) through every printed path:
  - startup stderr and mid-run stderr;
  - a tool name and tool args, from both a script and a model;
  - a read-result diff and a file diff;
  - "model said" and a provider error;
  - `init`'s table and its stderr tail.

## Not covered, and why

- **The 300 s whole-run cap (§4):** not tested; a test would take more than 5 minutes. The per-call timeout path (§13.15) is the same code path per SPEC.
- **"No DNS query" for blocked hosts (§9):** not directly observable without a DNS spy. Keyed instead by:
  - an immediate 403 seen by the fixture (`a13a`);
  - 0 upstream hits for blocked look-alikes;
  - `.invalid` names, which can never resolve.
- **Python 3.10 rule evaluation:** no 3.10 interpreter on this machine. `c04_generator_scope` covers the scope bug, and must run in Eng's 3.10 CI job.
- **Node-only behaviour** (the Node version hint, `npx` children): no Node in tests by rule. It's in the coordinator's Phase 5 local smoke run.
