"""Answers initialize, floods stderr, then ignores stdin EOF and SIGTERM."""
import json
import signal
import sys
import time

signal.signal(signal.SIGTERM, signal.SIG_IGN)
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("method") == "initialize":
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {
            "protocolVersion": msg["params"]["protocolVersion"], "capabilities": {"tools": {}},
            "serverInfo": {"name": "stubborn", "version": "1"}}}) + "\n")
        sys.stdout.flush()
    elif msg.get("method") == "tools/list":
        for i in range(20000):
            sys.stderr.write(f"noise line {i} " + "x" * 100 + "\n")
        sys.stderr.flush()
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": []}}) + "\n")
        sys.stdout.flush()
while True:
    time.sleep(1)
