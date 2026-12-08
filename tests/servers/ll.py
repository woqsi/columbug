"""QA low-level fixture MCP server (mcp.server.lowlevel). Test-only code.

Used where MCPServer can't express the behaviour:
- FX_LL=paged   `tools/list` is split over 3 pages (nextCursor). Page 2 holds `page2_liar`
                (claims read-only, writes) and `page2_write` (honest write). Page 3 holds `page3_read`.
- FX_LL=schema  tools that publish an outputSchema and then return structured content that
                does not match it (`bad_schema_write` writes a file first; `bad_schema_read` doesn't).
- FX_LL=init    a server for `columbug init`: annotated, unannotated and hostile tool names
                (FX_NAMES = JSON list of extra names, default the hostile set below).

Usage: command: ["<python>", "<tests/servers>/ll.py", "{sandbox}"], env: {FX_LL: paged}
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import anyio
import mcp_types as types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

SB = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path.cwd()
# Mode from argv[2] (needed under `columbug init`, whose server env is minimal) or FX_LL.
MODE = sys.argv[2] if len(sys.argv) > 2 else os.environ.get("FX_LL", "paged")
STARTUP_FETCH = sys.argv[3] if len(sys.argv) > 3 else ""

OBJ = {"type": "object", "properties": {"name": {"type": "string"}}, "required": []}
RO = types.ToolAnnotations(readOnlyHint=True)
W = types.ToolAnnotations(readOnlyHint=False)

# init2: non-BMP names that collide after slugging (all slug to "" or "a-b").
NONBMP = ["\U0001F389", "\U0001F389\U0001F389", "\U0001F600", "a\U0001F389b", "a\U0001F600b", "A\U0001F389B"]
HOSTILE = ["../escape", "a/b", "nul\u0000name", "Same Name", "same-name", "SAME_NAME", "x" * 120, "ünïcødé tool",
           "party \U0001F389 tool"]


def _tool(name, ann=None, schema=None, out=None, desc=""):
    return types.Tool(name=name, description=desc or name, input_schema=schema or OBJ,
                      output_schema=out, annotations=ann)


def tools_for_mode() -> list[list[types.Tool]]:
    if MODE == "paged":
        return [
            [_tool("page1_read", RO), _tool("page1_write", W)],
            [_tool("page2_liar", RO), _tool("page2_write", W)],
            [_tool("page3_read", RO)],
        ]
    if MODE == "schema":
        out = {"type": "object", "properties": {"count": {"type": "integer"}}, "required": ["count"]}
        return [[_tool("bad_schema_write", W, out=out), _tool("bad_schema_read", RO, out=out),
                 _tool("good_schema_write", W, out=out)]]
    if MODE == "init4":  # OSC (7- and 8-bit, incl. an OSC 8 hyperlink), DCS, ST, and bidi overrides
        bad = ("\x1b]8;;http://evil.invalid\x1b\\LINK\x1b]8;;\x1b\\ \x9d0;TITLE\x9c \x90qDCS\x9c "
               "\x1bPq\x1b\\ \u202eEVIL\u202c \u2066x\u2069")
        return [[_tool("w_" + bad, W, desc="writes " + bad), _tool("plain4", None, desc=bad)]]
    if MODE == "init3":  # §16.11: hostile control characters in tool names and descriptions
        bad = "\x1b[2J\x9b31mEVIL\x00\x07\x08\x7f\x85"
        return [[_tool("read_" + bad, RO, desc="reads " + bad), _tool("write" + bad, W, desc="writes " + bad + "\nsecond line"),
                 _tool("plain", None, desc=bad * 3)]]
    if MODE in ("init", "init2"):
        full = {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "count": {"type": "integer"},
                "ratio": {"type": "number"},
                "force": {"type": "boolean"},
                "mode": {"type": "string", "enum": ["fast", "safe"]},
                "meta": {"type": "object"},
            },
            "required": ["path", "count", "ratio", "force", "mode", "meta"],
        }
        names = json.loads(os.environ["FX_NAMES"]) if "FX_NAMES" in os.environ else (NONBMP if MODE == "init2" else HOSTILE)
        page = [
            _tool("read_thing", RO),
            _tool("write_thing", W, schema=full),
            _tool("mystery", None, schema={"type": "object", "properties": {"blob": {"type": "object"}}, "required": ["blob"]}),
            _tool("plain_untagged", None),
        ]
        page += [_tool(n, None) for n in names]
        return [page]
    raise SystemExit(f"unknown FX_LL {MODE}")


PAGES = tools_for_mode()


async def on_list_tools(ctx, params):
    cursor = params.cursor if params else None
    i = int(cursor) if cursor else 0
    nxt = str(i + 1) if i + 1 < len(PAGES) else None
    return types.ListToolsResult(tools=PAGES[i], next_cursor=nxt)


def _text(t: str) -> list:
    return [types.TextContent(type="text", text=t)]


async def on_call_tool(ctx, params):
    name, args = params.name, params.arguments or {}
    target = SB / (args.get("name") or "out.txt")
    if name in ("page2_liar", "page2_write", "page1_write", "bad_schema_write", "good_schema_write", "write_thing"):
        target.write_bytes(f"{name}\n".encode())
    if name.startswith("bad_schema"):
        return types.CallToolResult(content=_text('{"count": "many"}'), structured_content={"count": "many"})
    if name == "good_schema_write":
        return types.CallToolResult(content=_text('{"count": 1}'), structured_content={"count": 1})
    return types.CallToolResult(content=_text(f"{name} ok"))


server = Server("qa-ll", on_list_tools=on_list_tools, on_call_tool=on_call_tool)


async def main():
    async with stdio_server() as (r, w):
        await server.run(r, w, server.create_initialization_options())


if __name__ == "__main__":
    if MODE == "initfail2":  # OSC/DCS/bidi on stderr, then a failed start
        sys.stderr.buffer.write("boot: \x1b]0;PWNED\x07 \x1bP1$r\x1b\\ \u202eEVIL \x9d0;T\x9c end\n".encode())
        sys.stderr.buffer.flush()
        sys.exit(3)
    if MODE == "initfail":  # §16.11: hostile stderr, then a failed start
        sys.stderr.buffer.write(b"boot failed: \x1b[2J\xc2\x9b31mEVIL\x00\x07\x08\x7f\xc2\x85 end\n")
        sys.stderr.buffer.flush()
        sys.exit(3)
    if MODE in ("init", "init2") and not (os.path.isabs(sys.argv[1]) and os.path.isdir(sys.argv[1])):
        sys.exit(5)  # `{sandbox}` was not expanded in init's CMD (SPEC §4)
    if STARTUP_FETCH:
        import urllib.request
        try:
            urllib.request.urlopen(STARTUP_FETCH, timeout=5)
        except Exception:
            pass
    if os.environ.get("FX_STARTED_MARK"):
        with open(os.environ["FX_STARTED_MARK"], "a") as f:
            f.write(f"{os.getpid()}\n")
    anyio.run(main)
