"""A small fixture server for columbug's own unit tests."""
import asyncio
import json
import os
import sys
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp_types import ToolAnnotations

D = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()
app = MCPServer("basic")


@app.tool(annotations=ToolAnnotations(readOnlyHint=True))
def read_file(name: str) -> str:
    p = D / name
    return p.read_text() if p.exists() else ""


@app.tool(annotations=ToolAnnotations(readOnlyHint=False))
def write_file(name: str, text: str) -> str:
    (D / name).write_text(text)
    return "written"


@app.tool()
async def slow(seconds: float) -> str:
    await asyncio.sleep(seconds)
    return "done"


@app.tool()
def env_keys() -> str:
    return json.dumps(sorted(os.environ))


@app.tool()
def crash(code: int) -> str:
    os._exit(code)


if __name__ == "__main__":
    if os.environ.get("BASIC_PRINT_JUNK"):
        print("hello, not json", flush=True)
    if os.environ.get("BASIC_EXIT_AT_START"):
        sys.exit(int(os.environ["BASIC_EXIT_AT_START"]))
    app.run()
