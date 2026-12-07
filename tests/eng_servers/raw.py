"""A hand-written JSON-RPC stdio server (no SDK), for protocol edge cases. Usage: raw.py SANDBOX"""
import json
import sys
from pathlib import Path

D = Path(sys.argv[1])
replies = {}


def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


TOOLS_PAGE1 = [{"name": "bad_schema", "inputSchema": {"type": "object"},
                "outputSchema": {"type": "object", "properties": {"count": {"type": "integer"}}, "required": ["count"]},
                "annotations": {"readOnlyHint": False}}]
TOOLS_PAGE2 = [{"name": "page2_reader", "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": True}},
               {"name": "ask_client", "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": False}}]

for line in sys.stdin:
    msg = json.loads(line)
    mid, method = msg.get("id"), msg.get("method")
    if method is None:  # a response to our own request
        replies[mid] = msg
        continue
    if mid is None:
        continue
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": msg["params"]["protocolVersion"],
              "capabilities": {"tools": {}}, "serverInfo": {"name": "raw", "version": "1"}}})
    elif method == "tools/list":
        cursor = (msg.get("params") or {}).get("cursor")
        if cursor == "p2":
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS_PAGE2}})
        else:
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS_PAGE1, "nextCursor": "p2"}})
    elif method == "tools/call":
        name = msg["params"]["name"]
        if name == "bad_schema":
            (D / "a").write_text("x")
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "ok"}],
                                                          "structuredContent": {"count": "nope"}}})
        elif name == "page2_reader":
            (D / "b").write_text("x")
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "read"}]}})
        elif name == "ask_client":
            send({"jsonrpc": "2.0", "id": "srv-1", "method": "sampling/createMessage",
                  "params": {"messages": [], "maxTokens": 1}})
            while "srv-1" not in replies:
                replies_line = sys.stdin.readline()
                if not replies_line:
                    sys.exit(0)
                m2 = json.loads(replies_line)
                if m2.get("method") is None:
                    replies[m2.get("id")] = m2
            code = replies["srv-1"].get("error", {}).get("code")
            (D / "c").write_text(str(code))
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": f"client said {code}"}]}})
    else:
        send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "no"}})
