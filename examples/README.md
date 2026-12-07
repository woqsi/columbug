# Examples

`sqlite-shop/` is a small server that keeps orders in SQLite, with a test that checks rows and runs three simulated host faults. The server sits in `fixtures/`, so it is copied into the sandbox and starts from there.

```bash
cd examples/sqlite-shop
uvx columbug run orders.columbug.yaml
```

The server needs the `mcp` package. `python` in the test's command must be one that has it, for example a venv where you ran `pip install mcp`.
