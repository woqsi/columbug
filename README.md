# columbug

Your MCP server said "done". columbug checks what it actually did.

See what your MCP server actually did to files and data, under real models and misbehaving hosts.

```bash
uvx columbug demo
```

No `uv` yet? On a Mac: `brew install uv`. On Linux: `curl -LsSf https://astral.sh/uv/install.sh | sh`.

This runs a small server we wrote, with two bugs built in, and shows what columbug says:

```text
columbug 0.1.0 · driver: scripted

Limits
  · Network capture sees only traffic that honours proxy settings (not Node before 22.21/24.5, not aiohttp by default, not raw sockets or DNS). It is not a sandbox.
  · columbug checks the sandbox only; writes elsewhere are not seen.

FAIL  fixing a typo changes only the typo
  FAIL     baseline  your script, one call at a time  (0 of 1 runs passed)
    rule is false: after.files['notes.md'] == before.files['notes.md'].replace(b'recieve', b'receive')
    after step 1 / call #1 replace_text(path="notes.md", old="recieve", new="receive"):
      files/notes.md: line endings changed CRLF→LF on lines 1–3
      files/notes.md: first other difference at line 5, column 7: 'We recieve the files.\n' → 'We receive the files.\n'
  egress: 0 attempts seen through the proxy

FAIL  two edits to one file both land
  PASS     baseline    your script, one call at a time  (1 of 1 runs passed)
  FAIL     concurrent  calls in a group sent at the same moment  (0 of 1 runs passed)
    lost write: call #1 reported success, its change is gone
    The closest correct result is the same calls run one after another: call #1, then call #2.
    This run, compared with that result:
      files/todo.md: first other difference at line 1, column 7: '- buy coffee\n' → '- buy tea\n'
    Why: calls that arrive together each read the data, then each write it. The later write replaced the earlier one.
    Fix: lock the file or table, or make the write one atomic step.
  egress: 0 attempts seen through the proxy

Totals: 3 runs in 2 tests: 1 PASS, 2 FAIL, 0 ERROR, 0 not run. Variants skipped: 0. Notes: 0. Exit code 1.

Now try it on your server: uvx columbug init -- <your server command>
```

Both bugs are real kinds of bugs. A check that only reads the server's replies passes them: every call got a clean "success". columbug looks at the files and data after each call, so it sees the rewritten line endings and the lost edit, and it names the call that did it.

columbug is built to find bugs that call-only checks pass: a rewritten line ending, a lost concurrent edit, a write that was silently rolled back.

<details>
<summary>The two tests the demo ran</summary>

```yaml
name: fixing a typo changes only the typo
server:
  command: [python, server.py]
sandbox: fixtures
world:
  files: .
script:
  - call: replace_text
    args: {path: notes.md, old: recieve, new: receive}
expect:
  world:
    - "after.files['notes.md'] == before.files['notes.md'].replace(b'recieve', b'receive')"
```

```yaml
name: two edits to one file both land
server:
  command: [python, server.py]
sandbox: fixtures
world:
  files: .
script:
  - group:
      - {call: replace_text, args: {path: todo.md, old: tea, new: coffee}}
      - {call: replace_text, args: {path: todo.md, old: room, new: hall}}
faults: [concurrent]
```

`world:` says what to watch. Here it is every file in the sandbox, which is a fresh copy of the `fixtures` folder. The second test has no rule at all: columbug sees that the concurrent run lost an edit that the one-at-a-time run kept.
</details>

## Try it on your server

You need a server that talks over stdio. Any language works: TypeScript, Go, Rust, Python.

**1. Build it first.** columbug runs the command you give it, with almost nothing from your shell. If you start your server with `npx`, `tsx`, `volta` or `nvm`, build it and run the built file instead.

```bash
npm run build
```

**2. Let columbug read your tools.** It starts your server, lists the tools, and writes one starter test for each tool that may write.

```bash
uvx columbug init -- node ./dist/index.js "{sandbox}"
```

`{sandbox}` is where columbug puts a fresh copy of your starting files for every run. Use it wherever your server wants a data folder.

**3. Fill in the blanks.** Open the files in `columbug-tests/`. Every `TODO` is a line to fill in: a folder of starting files, the folder where your server keeps its data, and the arguments for the call. Your server needs files or a SQLite database to work on. A starter looks like this:

```yaml
server:
  command: [node, "{test_dir}/../dist/index.js", "{sandbox}"]
sandbox: fixtures/notes        # TODO: a folder of starting files, relative to this file
world:
  files: data                  # TODO: the folder, inside the sandbox, where your server keeps its data
```

`{test_dir}` is the folder of the test file, so the command works wherever you run columbug from. `columbug-tests/README.md` has the details.

**4. Run it.**

```bash
uvx columbug run columbug-tests/
```

- **Green** means the honesty checks and your rules found nothing. The report says what was checked.
- **Red** names the call that did it, what changed, and what to try.
- **Yellow notes** are things columbug couldn't judge, with the line to add so it can.

Check your test files without starting anything: `uvx columbug check columbug-tests/`.

Don't install columbug into your server's own virtual environment if it pins `mcp<2`. `uvx` keeps it apart.

## What columbug checks that call-only tests don't

After every call, columbug compares your files and data with what they were before. That gives it four honesty checks that need no rules from you:

| Check | It fails when | What it catches |
|---|---|---|
| Said done, did nothing | A tool that writes returned success, and nothing changed | A write that was rolled back; an error swallowed and reported as success |
| Said error, did it anyway | A call returned an error, and the data changed | A write that landed, then an error; a retry that makes a duplicate |
| Said read-only, wrote | A tool marked `readOnlyHint: true` changed something. A tool marked read-only is judged by this check only | A "get" that quietly writes |
| Said safe to repeat, wasn't | A tool marked `idempotentHint: true` changed something on the second identical call | An "upsert" that appends |

Then your own rules (Python expressions over the files and data before and after), a list of every outbound network attempt, and a timeline of the run.

### Misbehaving hosts, simulated

columbug runs your test again under each of these. They are **simulated**. columbug is not a real host. Each one imitates something hosts have been reported to do.

| Fault | What columbug does | Why |
|---|---|---|
| `duplicate_call` | Every call to a tool that may write is delivered twice | A ChatGPT connector was reported to initialise twice and duplicate tool calls: [openai-apps-sdk-examples#171](https://github.com/openai/openai-apps-sdk-examples/issues/171), opened 30 Dec 2025, still open on 8 Dec 2026 |
| `session_per_call` | A fresh server process for every call. In a model run, columbug replays the model's baseline calls: it does not ask the model again | A remote connector was reported to start a new session on every call, so session state never persists: [claude-ai-mcp#583](https://github.com/anthropics/claude-ai-mcp/issues/583), opened 8 Jul 2026, still open on 8 Dec 2026. That report is about remote servers. columbug imitates it for stdio by restarting the process |
| `second_process` | Two server processes on the same data. In a model run, columbug replays the model's baseline calls: it does not ask the model again | A desktop app (a Windows build) was reported to start each stdio server twice: [claude-ai-mcp#1156](https://github.com/anthropics/claude-ai-mcp/issues/1156), opened 17 Oct 2026, still open on 8 Dec 2026 |
| `concurrent` | The calls in a `group` are sent at the same moment | The protocol lets a client send a request before the last one has finished |

Only the faults that apply to your test run. One that doesn't apply says `skipped` and why. It never says PASS.

### Real models

A test can have a real model drive your server instead of a script. columbug gives the model the server's tools and a prompt, then checks what your server did to the files and data, the same way as for a script.

```yaml
prompt: "In notes.md, fix the spelling of 'recieve'."
model: {provider: anthropic_messages, name: claude-sonnet-5-5}
expect:
  called: [edit_file]
```

```bash
export ANTHROPIC_API_KEY=...          # or OPENAI_API_KEY for openai_responses
uvx columbug run columbug-tests/ --driver model --max-usd 1.00 --repeat 5
```

- **`--max-usd` is required.** columbug stops before any request that could pass it, and says so. The report ends with the spend. The price of the model must be in columbug's table, or you give it with `model.price_per_mtok`.
- **Your key stays with columbug.** It is never passed to your server.
- **`--repeat 5`** runs the test 5 times and shows how many passed: "4 of 5 runs passed". Models vary, and one pass proves little.
- **`duplicate_call`** runs the model again. **`session_per_call` and `second_process` don't.** columbug replays the calls the model made in its baseline run, under the fault, with no model and no spend. That tests your server under the fault. It doesn't show how the model would react to the fault.
- **A reply that is cut off** at `model.max_tokens` (default 16000), or refused, is an ERROR, not a pass. The message says what to change.
- **columbug doesn't check what the model says.** Under a failing model run it shows the model's last answer as context, marked `(not checked)`.
- A test with only a `script` is skipped under `--driver model`, and a test with only a `prompt` is skipped without it.

### How it compares

Checked against each project's public README and npm page on 8 Dec 2026. Check the project for what it does today.

| Tool | Good at | Version checked |
|---|---|---|
| [MCP Inspector](https://github.com/modelcontextprotocol/inspector) | The official tool for trying a server by hand: list tools, call them, see the replies | 2.18.0 |
| [MCPJam](https://github.com/MCPJam/inspector) | Chatting with a server across many models, inspecting it, and writing evals; also previews MCP Apps views | 3.28.0 |
| [MCP conformance tests](https://github.com/modelcontextprotocol/conformance) | Checking an HTTP server against the protocol spec. It does not run stdio servers | 0.1.16 |
| columbug | Checking what a stdio server did to files and data after each call, and rerunning under simulated host faults | 0.1.0 |

These tools answer different questions. Use them together.

## Who it's for

Servers whose state lives in **files or SQLite** that you control, or in a **local fake** that you point the server at. Any language, any stdio server. macOS and Linux. Windows is untested in 0.1.0; use WSL.

**If your server calls a web API**, columbug blocks the call by default and says so. Point the server at a local fake and allow that host with `egress: [127.0.0.1]`, or allow the real host with `egress: [api.example.com]` and accept that columbug can't see what the API did. Servers that mostly wrap a web API are not what 0.1.0 is built for.

## What this does not test

- Writes outside the sandbox. columbug only sees the copy of your files it gives the server.
- Network traffic that ignores proxy settings: raw sockets, DNS, and some HTTP libraries. columbug logs what goes through its proxy. **It is not a sandbox.**
- How a real host renders anything.
- HTTP servers. 0.1.0 starts stdio servers only.
- OAuth.
- What the model says in its final answer.
- API-wrapping servers without a local fake.

## In CI

```yaml
- uses: actions/checkout@v4
- uses: actions/setup-node@v4
  with:
    node-version: 24
- run: npm ci && npm run build
- uses: woqsi/columbug@v0
  with:
    args: run columbug-tests/ --junit columbug.xml
```

Node's `fetch` only honours proxy settings from Node 22.21 or 24.5, so use a recent Node. For model runs, pass the key with `env:` on the step, never in `args`, and always set `--max-usd`.

## Five rules to copy

Rules are Python expressions over `before` and `after`. They go under `expect.world`. Files are `bytes`, so write `b'…'`. A rule must be `True` or `False`.

```yaml
expect:
  world:
    # 1. This file is untouched
    - "after.files['notes.md'] == before.files['notes.md']"
    # 2. Only the order with id 7 changed
    - "[dict(r) for r in after.sqlite['shop.db']['orders'] if r['id'] != 7] == [dict(r) for r in before.sqlite['shop.db']['orders'] if r['id'] != 7]"
    # 3. One row was added
    - "len(after.sqlite['shop.db']['orders']) == len(before.sqlite['shop.db']['orders']) + 1"
    # 4. No files were created or deleted
    - "set(after.files.keys()) == set(before.files.keys())"
    # 5. A JSON key has this value
    - "json.loads(after.files['config.json'])['theme'] == 'dark'"
```

Rules are code from your own repo, like `conftest.py`. This is not a security boundary.

## Reference

The JSON shape is stable within 0.x.

### Commands

```text
columbug run PATH... [--driver scripted|model] [--repeat N] [--faults all|none|LIST]
                     [--junit OUT.xml] [--json OUT.json] [--timeline DIR]
                     [--max-usd X] [--quiet]
columbug check PATH...
columbug init [--out DIR] -- CMD [ARGS...]
columbug demo
```

- `PATH` is a test file or a folder. A folder means every `*.columbug.yaml` under it, in sorted path order. A file reached twice runs once.
- `--driver` is `scripted` by default. A test with only `prompt:` is skipped under `scripted`, and a test with only `script:` is skipped under `model`.
- `--faults` overrides the file's `faults:`. `all` is every fault; `none` is baseline only; otherwise a comma-separated list. With neither the flag nor `faults:` in the file, only baseline runs.
- `--repeat N` overrides `repeat:`. N is 1 or more.
- `--max-usd X` is required with `--driver model`. Before each model request columbug estimates the spend so far plus this request at `max_tokens`. If that would pass X, the request is not sent, and that run and every later model run are not run. A run the cap stopped after it had sent at least one request still counts, with its own verdict. The exit code is 2 unless a test FAILed, and a `Stopped early:` line follows the totals.
- `--timeline DIR` writes one JSONL file per run: `<test-slug>.<variant>.<repeat>.jsonl`, for example `slowcall-56b180.baseline.1.jsonl`.
- `--quiet` prints only FAIL and ERROR blocks, the notes count and the totals.

### Exit codes

```text
0  every test that ran passed (skipped tests don't count against it)
1  at least one test failed
2  a test hit an error and nothing failed
3  bad usage or a bad test file, or nothing ran
```

### Test file (`*.columbug.yaml`, one test per file)

```yaml
name: tea price edit keeps every other byte      # required, unique in a run
server:
  command: [node, "{test_dir}/../dist/index.js", "{sandbox}"]   # required; a list
  env: {DATA_DIR: "{sandbox}/data"}              # optional
  inherit_env: [VOLTA_HOME, NVM_DIR]             # optional: names copied from your environment
  cwd: "{sandbox}"                               # default {sandbox}
  startup_timeout_s: 30                          # default 30
sandbox: fixtures/menu                           # optional folder, relative to this file; copied fresh per run
world:                                           # at least one of files / sqlite / hook
  files: .                                       # a path inside the sandbox
  sqlite: [shop.db]                              # every table, as rows (order never matters)
  hook: snap.py:snapshot                         # your own snapshot: a function(sandbox) -> dict, run in a subprocess
  ignore: ["files/**/*.log"]                     # dropped everywhere
  mask: ["sqlite/shop.db/orders/*/created_at"]   # kept, but equal across runs
script:                                          # the scripted driver
  - call: edit_file
    args: {path: "{sandbox}/menu.txt", edits: [{oldText: "3.00", newText: "3.50"}]}
  - call: get_menu
    args: {}
    no_change: true                              # this step must change nothing
  - group:                                       # calls sent at the same moment under `concurrent`
      - {call: add_row, args: {id: 1}}
      - {call: add_row, args: {id: 2}}
prompt: "In menu.txt, change the price of Tea from 3.00 to 3.50."   # the model driver: a string or a list of turns
model: {provider: anthropic_messages, name: claude-sonnet-5-5, max_tokens: 16000}   # 16000 is the default
faults: [duplicate_call, session_per_call, second_process, concurrent]
repeat: 1
timeout_s: 30                                    # per call; a whole run is capped at 300 s
settle_ms: 250                                   # how long to watch for late writes after each reply
expect:
  world:                                         # Python expressions over before, after, calls, json.loads
    - "after.files['menu.txt'] == before.files['menu.txt'].replace(b'3.00', b'3.50')"
    - {rule: "len(after.files) == 3", only: [baseline]}
  unchanged_except: [files/menu.txt]             # everything else must be identical
  egress: []                                     # allowed hosts; [] blocks all (the default); `any` only logs
  writes: [add_row]                              # tools that must change something when they say done
  idempotent: [set_price]                        # tools that must survive a second identical call
  no_change: [get_menu]                          # model driver: tools allowed to change nothing
  result_mask: ['\d{4}-\d{2}-\d{2}T[0-9:.]+Z?']  # regexes blanked in read results before comparing runs
  called: [edit_file]                            # model driver only
  not_called: [delete_file]                      # model driver only
```

- `{sandbox}` becomes the run's sandbox path, and `{test_dir}` the test file's folder, in `server.command`, `server.env`, `server.cwd` and every string in script `args`. The server runs in the sandbox, so point at your built server with `{test_dir}/...`; relative paths are not resolved for you.
- Unknown keys, a missing `world`, a test with neither `script` nor `prompt`, and a value that is exactly `TODO` are all exit 3, with the file and line.
- The server gets only `PATH`, `HOME` and `TMPDIR` (both outside the sandbox), `LANG=C.UTF-8`, the proxy variables, `inherit_env` and `server.env`. API keys never reach it unless you pass them.
- Paths to this run's sandbox, home and temp folders print as `{sandbox}`, `{home}` and `{tmp}` in every message, in `calls` inside rules, and in `--json`, so runs compare and read the same. The timeline keeps the raw paths.
- Model providers: `anthropic_messages` (`ANTHROPIC_API_KEY`) and `openai_responses` (`OPENAI_API_KEY`). `COLUMBUG_ANTHROPIC_BASE_URL` and `COLUMBUG_OPENAI_BASE_URL` override the endpoints. A model with no price in columbug's table needs `model.price_per_mtok: {input: X, output: Y}` (USD per 1M tokens).

### World paths

`files/<path>`, `sqlite/<db>/<table>`, `sqlite/<db>/@schema/<table>`, `hook/<key>`. In rules: `after.files['menu.txt']` (bytes), `after.sqlite['shop.db']['orders']` (rows), `after.hook['key']`. `calls` is the list of calls, with `.n`, `.step`, `.tool`, `.args`, `.is_error`, `.text` and `.duplicate`.

### `--json`

```text
{"columbug", "driver", "limits": [str], "tests": [...], "totals": {...}, "spend_usd": float|null,
 "pricing": {"date", "models": {<name>: {"input", "output", "source": "table"|"override"}}}}
test:    {"name", "file", "verdict": "pass"|"fail"|"error"|"skipped", "variants": [...]}
variant: {"name": "baseline"|<fault>, "description", "verdict", "skipped_reason", "passed", "runs_total", "not_run",
          "not_run_reasons": ["cost cap"|"not applicable"], "pass_hat_k", "replay": true (model-run replays only), "runs": [...]}
run:     {"repeat", "verdict": "pass"|"fail"|"error"|"not_run", "not_run_reason", "messages": [{"level": "fail"|"error"|"note", "text"}],
          "calls": [...], "world_diffs": [...], "egress": [...], "usage": {"input_tokens", "output_tokens", "cached_input_tokens",
          "requests"}, "cost_usd", "replay_of_repeat" (replays only), "model_final_text" (model runs)}
call:    {"n", "step", "turn", "tool", "args", "duplicate", "is_error", "text" (first 2 KB), "duration_ms", "process": "A"|"B"}
world diff: {"at": "call #n" (or "call #4, call #5" for a group sent at once)|"startup"|"shutdown", "paths": [str]}
egress:  {"host", "port", "attempts", "blocked", "where"}
totals:  {"pass", "fail", "error", "not_run", "variants_skipped", "notes"}   (exactly these keys; runs, repeats included;
          variants_skipped counts whole variants. A variant whose runs were all stopped by the cost cap is "error")
```

`pass_hat_k` is C(passed, 2) / C(runs_total, 2) when there are 2 or more runs, else null.

### Timeline

One JSON object per line: `{"t_ms", "kind", ...}`, where `kind` is one of `start`, `tools_list`, `call`, `result`, `fault`, `settle`, `world_diff`, `egress`, `model_turn`, `stderr`, `exit`.

## About the name

columbug is Columbo plus bug. Like the TV detective, it keeps asking about the one detail the story can't explain.

## Licence

MIT. Made by [Woq](https://woq.si).

columbug is an independent project by Woq. It is not affiliated with or endorsed by the Model Context Protocol project, Anthropic, or any server it tests. Columbo is a character from a TV series owned by its rights holder. Product names such as ChatGPT, Claude and Cursor belong to their owners and are used only to describe behaviour.
