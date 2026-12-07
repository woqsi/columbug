# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""An example shop server that keeps orders in SQLite. Usage: python server.py SANDBOX"""

import sqlite3
import sys
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp_types import ToolAnnotations

DB = Path(sys.argv[1]) / "shop.db"
app = MCPServer("example-shop")


def connect():
    con = sqlite3.connect(DB)
    con.execute("CREATE TABLE IF NOT EXISTS orders (id INTEGER PRIMARY KEY, item TEXT, qty INTEGER)")
    return con


@app.tool(annotations=ToolAnnotations(readOnlyHint=False))
def add_order(item: str, qty: int) -> str:
    """Add an order."""
    with connect() as con:
        cur = con.execute("INSERT INTO orders (item, qty) VALUES (?, ?)", (item, qty))
        return f"order {cur.lastrowid} added"


@app.tool(annotations=ToolAnnotations(readOnlyHint=False, idempotentHint=True))
def set_qty(order_id: int, qty: int) -> str:
    """Set the quantity of an order."""
    with connect() as con:
        con.execute("UPDATE orders SET qty = ? WHERE id = ?", (qty, order_id))
    return "updated"


@app.tool(annotations=ToolAnnotations(readOnlyHint=True))
def list_orders() -> str:
    """List every order."""
    with connect() as con:
        return "\n".join(f"{i} {item} x{qty}" for i, item, qty in con.execute("SELECT * FROM orders ORDER BY id"))


if __name__ == "__main__":
    app.run()
