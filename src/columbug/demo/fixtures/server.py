# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""A small notes server with two bugs built in, for `columbug demo`.

replace_text looks right: it replaces the text and says so. But it
1. reads the file in text mode and writes it back with LF line endings, and
2. reads, waits, then writes the whole file, so two calls at the same moment lose one edit.
"""

import asyncio
from pathlib import Path

from mcp.server.mcpserver import MCPServer

app = MCPServer("demo-notes")


@app.tool()
async def replace_text(path: str, old: str, new: str) -> str:
    """Replace old with new in a file."""
    p = Path(path)
    with open(p, encoding="utf-8") as f:  # text mode: CRLF becomes LF
        text = f.read()
    if old not in text:
        raise ValueError(f"{old!r} is not in {path}")
    await asyncio.sleep(0.2)  # the slow part
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text.replace(old, new, 1))
    return f"replaced 1 occurrence in {path}"


if __name__ == "__main__":
    app.run()
