# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""A small notes server with two bugs, for `columbug demo`.

edit_file looks right: it returns a diff of the one line it changed. But it
1. rewrites every line ending to LF, and
2. reads, waits, then writes the whole file, so two edits at once lose one.
"""

import asyncio
import sys
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp_types import ToolAnnotations

ROOT = Path(sys.argv[1])
app = MCPServer("demo-notes")


@app.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False))
async def edit_file(path: str, old_text: str, new_text: str) -> str:
    """Replace old_text with new_text in a file. Returns a diff of the change."""
    p = ROOT / path
    text = p.read_bytes().decode("utf-8").replace("\r\n", "\n")
    if old_text not in text:
        raise ValueError(f"could not find {old_text!r} in {path}")
    await asyncio.sleep(0.2)  # the slow part: formatting, checks, ...
    p.write_text(text.replace(old_text, new_text, 1))
    return f"-{old_text}\n+{new_text}"


@app.tool(annotations=ToolAnnotations(readOnlyHint=True))
def read_file(path: str) -> str:
    """Read a file."""
    return (ROOT / path).read_text()


if __name__ == "__main__":
    app.run()
