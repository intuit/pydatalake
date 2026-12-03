# Stakeholder Guide

*Write one notebook, run it anywhere.*

## Executive Summary

**pydatalake** is a Python library that gives data scientists a single API to query data — whether they're working locally in an IDE or inside a Databricks notebook. It auto-detects the environment, translates SQL dialects on the fly, and returns DataFrames that work consistently across environments (via [narwhals](https://narwhals-dev.github.io/narwhals/), a lightweight compatibility layer over pandas and Spark). The result: one codebase, zero environment-specific rewrites.

**Who it's for:** Data scientists, analysts, and ML engineers who query data lake tables and want to develop locally without losing Databricks compatibility.

**Key value propositions:**

- **Portability** — The same notebook runs locally (via AWS Athena) and in Databricks (via Spark SQL) with no code changes
- **Unified API** — One `DataFetcher` replaces direct awswrangler calls, raw Spark SQL, and manual environment branching
- **Built-in AI agent skills** — Ships with skills for Claude Code and Cursor, replacing external Databricks MCP servers
- **Fast local iteration** — Three-layer query caching cuts repeated query times from seconds to milliseconds

!!! tip "Want to get started right away?"
    Jump to the **[Runbook](runbook.md)** — install, authenticate, and run your first query in under 5 minutes.

## In this guide

**For leadership** — this page covers the value proposition, migration story, and how pydatalake works at a high level. No further reading required.

**For practitioners:**

- [Runbook](runbook.md) — Start here. Step-by-step procedures for common tasks.
- [The Library](library.md) — Python API for querying and writing data programmatically
- [The CLI](cli.md) — Command-line tools for querying, running scripts, and notebook conversion
- [AI Agent Skills](ai-agent-skills.md) — Built-in skills for Claude Code and Cursor that replace Databricks MCPs
- [Examples](examples.md) — Notebooks and scripts you can run immediately
- [Installation & Configuration](configuration.md) — Install methods, extras, and config file reference

---

## Why pydatalake?

### The problem

| Before | Pain point |
|--------|-----------|
| **Databricks-only workflows** | Code only runs inside Databricks notebooks. No local development, no IDE debugging, slow iteration loops, and expensive cluster compute for exploratory queries. |
| **Environment-specific code** | Teams maintain separate code paths for local (awswrangler/Athena) and Databricks (Spark SQL) — with different APIs, SQL dialects, and DataFrame types. |
| **Databricks MCP servers** | AI coding agents (Claude Code, Cursor) need external MCP server infrastructure to query data from Databricks — extra setup, maintenance, and a dependency on running clusters. |
| **No query caching** | Every exploratory query hits the backend from scratch, even if you ran the same query 30 seconds ago. |

### The solution

| After | Benefit |
|-------|---------|
| **Write once, run anywhere** | `DataFetcher` auto-detects your environment. The same Python file works in your local IDE and in Databricks — no `if/else` branching. |
| **Automatic SQL transpilation** | Write Spark SQL or Trino SQL. pydatalake converts it to the right dialect for the target engine via sqlglot. |
| **Built-in AI skills** | Agent skills ship inside the library. `pydatalake install-skills` sets up Claude Code and Cursor — no MCP servers, no cluster dependency for agent-driven data access. |
| **Three-layer caching** | Disk cache (parquet), client-side cache, and Athena server-side result reuse. Repeated queries return instantly during local development. |
| **Fallback backends** | If Athena returns an access error, pydatalake auto-retries on a Databricks SQL warehouse — no manual intervention. |

---

## How It Works

![pydatalake architecture](../assets/diagrams/architecture.svg)

- **Backend selection** — `DataFetcher()` defaults to a Databricks SQL warehouse locally and Spark SQL in Databricks. Also supports Athena, remote Spark clusters, and DuckDB (reads S3 directly).
- **SQL transpilation** — Spark SQL by default (`sql_dialect="spark"`). pydatalake automatically converts it to the right dialect for the target engine.
- **Fallback** — If the primary backend returns an access error, pydatalake auto-retries on the fallback backend (Athena by default).
- **Caching** — Three layers of caching (disk, client-side, server-side) are enabled by default for fast local iteration.

For backend options, caching details, and transpilation examples, see [The Library](library.md).
