"""
pydatalake MCP Server
Wraps the pydatalake CLI so Claude (Cowork) can query your datalake directly.

Setup (handled automatically by `pdl install-mcp`):
    pip install mcp
    python pydatalake_mcp_server.py
"""

import asyncio

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import CallToolResult, TextContent, Tool

server = Server("pydatalake-mcp")

_BACKEND_ENUM = ["sqlwarehouse", "sparkremote", "athena", "duckdb", "bigquery"]
_BACKEND_SCHEMA = {
    "type": "string",
    "enum": _BACKEND_ENUM,
    "description": "Which backend to use. Omit to use the default.",
}
_TABLE_SCHEMA = {
    "type": "string",
    "description": "Table name in database.table or schema.table format.",
}
_INTENT_ENUM = ["CONSUMABLE", "INTERNAL", "TEMPORARY", "DEPRECATED", "all"]
_SORT_ENUM = ["popularity", "relevance", "score", "recent"]


async def run_pdl(args: list[str], timeout: int = 60) -> dict:
    """Run a pydatalake CLI command and return stdout/stderr/exit code."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "pydatalake",
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return {
            "stdout": stdout.decode().strip(),
            "stderr": stderr.decode().strip(),
            "exit_code": proc.returncode,
        }
    except TimeoutError:
        return {"stdout": "", "stderr": f"Command timed out after {timeout}s", "exit_code": -1}
    except FileNotFoundError:
        return {
            "stdout": "",
            "stderr": "pydatalake not found. Is it installed and on PATH?",
            "exit_code": -1,
        }


def _result(r: dict) -> CallToolResult:
    error = r["exit_code"] != 0
    text = (
        f"Error (exit {r['exit_code']}):\n{r['stderr'] or r['stdout']}"
        if error
        else (r["stdout"] or "(no output)")
    )
    return CallToolResult(content=[TextContent(type="text", text=text)], isError=error)


def _with_backend(args: list[str], arguments: dict) -> list[str]:
    if "backend" in arguments:
        return args + ["--backend", arguments["backend"]]
    return args


@server.list_tools()
async def list_tools() -> list[Tool]:
    return [
        Tool(
            name="pdl_ping",
            description="Check pydatalake connectivity to all configured backends (Athena, Databricks, etc).",
            inputSchema={"type": "object", "additionalProperties": False},
        ),
        Tool(
            name="pdl_query",
            description=(
                "Run a SQL query against the datalake. "
                "Supports Athena and Databricks SQL Warehouse backends. "
                "Returns results as CSV text."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "sql": {"type": "string", "description": "The SQL query to execute."},
                    "backend": _BACKEND_SCHEMA,
                    "limit": {
                        "type": "integer",
                        "description": "Max rows to return (default: 100).",
                        "default": 100,
                    },
                },
                "required": ["sql"],
            },
        ),
        Tool(
            name="pdl_describe",
            description="Describe the schema of a table (columns, types, comments).",
            inputSchema={
                "type": "object",
                "properties": {"table": _TABLE_SCHEMA, "backend": _BACKEND_SCHEMA},
                "required": ["table"],
            },
        ),
        Tool(
            name="pdl_columns",
            description="List column names and types for a table. Faster than pdl_describe for column discovery.",
            inputSchema={
                "type": "object",
                "properties": {"table": _TABLE_SCHEMA, "backend": _BACKEND_SCHEMA},
                "required": ["table"],
            },
        ),
        Tool(
            name="pdl_preview",
            description="Preview the first N rows of a table (SELECT * shorthand).",
            inputSchema={
                "type": "object",
                "properties": {
                    "table": _TABLE_SCHEMA,
                    "limit": {
                        "type": "integer",
                        "description": "Number of rows to return (default: 10).",
                        "default": 10,
                    },
                    "backend": _BACKEND_SCHEMA,
                },
                "required": ["table"],
            },
        ),
        Tool(
            name="pdl_partition_columns",
            description=(
                "List the partition column names for a table. Use to discover which "
                "columns to filter on for partition pruning before querying. "
                "Returns one column name per line."
            ),
            inputSchema={
                "type": "object",
                "properties": {"table": _TABLE_SCHEMA, "backend": _BACKEND_SCHEMA},
                "required": ["table"],
            },
        ),
    ]


@server.call_tool()
async def call_tool(name: str, arguments: dict) -> CallToolResult:
    if name == "pdl_ping":
        return _result(await run_pdl(["ping", "--format", "json", "--verbose"]))

    elif name == "pdl_query":
        sql = arguments["sql"]
        if "limit" in arguments and "limit" not in sql.lower():
            sql = f"SELECT * FROM ({sql}) __q LIMIT {arguments['limit']}"
        return _result(
            await run_pdl(_with_backend(["query", sql, "--format", "csv"], arguments), timeout=120)
        )

    elif name == "pdl_describe":
        return _result(await run_pdl(_with_backend(["describe", arguments["table"]], arguments)))

    elif name == "pdl_columns":
        return _result(await run_pdl(_with_backend(["columns", arguments["table"]], arguments)))

    elif name == "pdl_preview":
        limit = arguments.get("limit", 10)
        args = ["table", arguments["table"], "--limit", str(limit), "--format", "csv"]
        return _result(await run_pdl(_with_backend(args, arguments), timeout=60))

    elif name == "pdl_partition_columns":
        args = ["part-cols", arguments["table"], "--format", "csv"]
        return _result(await run_pdl(_with_backend(args, arguments)))

    else:
        return CallToolResult(
            content=[TextContent(type="text", text=f"Unknown tool: {name}")],
            isError=True,
        )


async def main() -> None:
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
