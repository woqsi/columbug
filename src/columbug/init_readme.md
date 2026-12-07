# Starter tests from columbug

`columbug init` wrote one test for each tool that may write to your files or data. Each test calls the tool once and checks what changed.

## 1. Fill in the blanks

Open a test file. Every value that says `TODO` needs a real value:

- **`sandbox:`** a folder of starting files for your server, such as `fixtures/menu`. It is relative to the test file. columbug copies it fresh for every run. Delete the line to start with an empty folder.
- **`args:`** the arguments for the call. columbug filled in what it could from the tool's schema. Change the sample values to ones your server can use.
- **`world: files:`** the folder where your server keeps its data, inside the sandbox. columbug watches every file under it, and a call that changes nothing there is called out. Point it at the right place: if it watches a folder your server never writes to, every write will look like it did nothing. Use `.` to watch the whole sandbox. For a SQLite database add `sqlite: [yourdb.sqlite]` (a path inside the sandbox).

`{test_dir}` is the folder of the test file, so the path to your built server keeps working wherever you run columbug from. `{sandbox}` is the fresh copy of your starting files. Your server must keep its data inside `{sandbox}`. Pass `{sandbox}` in the command, or set an environment variable in the test with `server.env`, for example `env: {DATA_DIR: "{sandbox}/data"}`.

## 2. Run

```bash
uvx columbug run columbug-tests/
```

Check the files for mistakes first, without starting your server:

```bash
uvx columbug check columbug-tests/
```

## 3. Read the result

- **PASS** means no honesty check and none of your rules found a problem. The report says what was checked.
- **FAIL** names the call, says what changed, and says what to try.
- **NOTE** means columbug couldn't judge something. The note says which line to add so it can.

If a tool only reads and has no `readOnlyHint`, columbug can't tell. Add `readOnlyHint: true` to the tool in your server, or put `no_change: true` on the step.

## 4. Add host faults

Once the first run is green, add this to a test to run it again under simulated host faults:

```yaml
faults: [duplicate_call, session_per_call, second_process]
```

- `duplicate_call`: every call to a tool that may write is delivered twice.
- `session_per_call`: a fresh server process for every call.
- `second_process`: two server processes on the same data.
- `concurrent`: needs a `group` of calls in the script, which are sent at the same moment.

A fault that doesn't apply says `skipped` and why. It never says PASS.

## 5. Add your own rules

Rules are Python expressions over `before` and `after`. Files are `bytes`, so write `b'…'`.

```yaml
expect:
  world:
    - "after.files['notes.md'] == before.files['notes.md']"      # this file is untouched
    - "set(after.files.keys()) == set(before.files.keys())"      # no files created or deleted
    - "len(after.sqlite['shop.db']['orders']) == len(before.sqlite['shop.db']['orders']) + 1"   # one row added
```

`unchanged_except: [files/menu.txt]` says that every file except `menu.txt` must be byte-for-byte the same. It is the quickest way to catch an edit that touched more than it should.

More rules are in the columbug README.

## What columbug does not see

It sees only the sandbox. A server that writes to your real home folder or to a remote service is not seen. Network traffic is logged only if it goes through the proxy settings columbug sets.
