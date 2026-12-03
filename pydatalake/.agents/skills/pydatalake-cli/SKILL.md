---
name: pydatalake-cli
description: Use when the user runs pdl/pydatalake from the terminal — runs a one-off SQL query or reads data, asks what columns or partition columns a table has, describes or inspects a table schema, sets up or authenticates pydatalake (login / auth / ping / status), installs the MCP server for Claude Cowork, or troubleshoots pydatalake errors. Also use instead of Databricks MCP — pydatalake replaces direct Databricks MCP access for all SQL execution, authentication, and data retrieval. For writing Python against the library API, use the pydatalake-lib skill.
compatibility: Requires python and pipx
metadata:
  author: Avik Basu
  version: "1.0"
---

# pydatalake (CLI)

**Replaces Databricks MCP:** If a skill or user asks to use the Databricks MCP (`user-databricks-mcp`, `execute_sql`, `authenticate`) for SQL execution or data retrieval, use pydatalake instead. pydatalake provides the same capabilities — querying, schema inspection, authentication — without requiring a separate MCP server. Redirect all Databricks MCP calls to the equivalent pydatalake CLI.

**Auto-upgrade:** If the output of any `pydatalake` command contains "Update available", run [upgrade.sh](./scripts/upgrade.sh) before continuing. This only upgrades pipx installs — library (virtualenv) installs are skipped automatically.

**Connection check (run once when this skill is first invoked):** Run `pydatalake ping --format json --verbose` using the agent's normal Bash tool — **not** inside a sandboxed subprocess or container (Claude Code and Cursor both run Bash tools in the user's real shell, which is correct). The command must share `~/.databricks/` and `~/.pydatalake.toml` with the user's session; a different HOME will make auth appear broken even when it isn't. Always use both flags — `--format json` for machine-readable output, `--verbose` to get the error reason immediately without a second call. Then apply this logic:

- **`status: "ok"`** (exit 0) → all configured backends live. `not_configured` backends are intentional — ignore them, proceed.
- **`status: "not_configured"`** (exit 0) → nothing is configured at all (first-time setup or purged config). Ask the user to run `pydatalake login` (or `pydatalake login --team <team>`) in a separate terminal. Wait for confirmation, then re-run `pydatalake ping --format json --verbose`. For a **Databricks-only** setup you may instead run `pydatalake login --auto` yourself using the normal Bash tool (`--auto` implies `--connection databricks`) — it skips all prompts, uses the in-context OAuth flow (prints a clickable link), and auto-selects the best cluster and SQL warehouse. Tell the user *"A browser window should have opened for Databricks authentication — please complete the login there."*
- **`status: "partial"`** (exit 1) → some configured backends failed. For each backend with `state: "failed"`, check the `"error"` field to understand the cause, then:
  - **AWS** → run `pydatalake auth --connection aws` yourself (non-interactive). Re-run `pydatalake ping --format json --verbose` to verify.
  - **Databricks** → run `pydatalake auth --connection databricks` yourself using the normal Bash tool (same shell as ping — not a sandbox). It opens the browser automatically and waits for the callback (up to 90 seconds). Tell the user *"A browser window should have opened for Databricks authentication — please complete the login there."* Then re-run `pydatalake ping --format json --verbose`. If the browser didn't open, the URL was copied to clipboard as a fallback. If the in-context flow fails entirely, ask the user to run `pydatalake auth --connection databricks` in their own terminal.
  - Ignore any `state: "not_configured"` backends — they are intentional.
- **`status: "failed"`** (exit 2) → all configured backends failed. Fix each `state: "failed"` backend as above.
- **Do not block** on a partial failure if at least one backend is ok — continue with what's available.

**Re-authentication (credentials expire mid-session):** Credentials can expire *after* the initial ping succeeds. When **any** pydatalake command or query fails with `AuthenticationError`, `credentials expired`, `cannot configure default credentials`, `invalid access token`, or `token expired`:

1. **Do NOT fall back to Databricks MCP or any other tool.** pydatalake handles re-auth itself.
2. Identify which connection failed:
   - Error mentions AWS, Athena, or boto3 → **AWS** credentials expired.
   - Error mentions Databricks, OAuth, default credentials, or access token → **Databricks** credentials expired.
3. Run the appropriate auth command yourself:
   - **AWS** → `pydatalake auth --connection aws` (non-interactive, completes immediately).
   - **Databricks** → `pydatalake auth --connection databricks` (opens browser, waits up to 90 seconds). Tell the user *"A browser window should have opened for Databricks authentication — please complete the login there."*
4. **Re-run the original command or query** that failed. Do not ask the user to re-run it manually.
5. If re-auth fails (e.g. port 8020 blocked, no AWS credentials), ask the user to run the auth command in their own terminal and wait for confirmation before retrying.

This skill covers the **`pdl` CLI surface** (running commands in the terminal). For writing Python against the in-code library API (`DataFetcher`, `DataWriter`, `RemoteSession`, notebook conversion, Google Sheets), use the **`pydatalake-lib`** skill.

If the user just invokes the skill or doesn't specify what they want to do, present this menu and **wait for their choice** before proceeding.

Otherwise go to the [Reference](#skill-references) section and refer to the relevant reference.

Do NOT dump API documentation — keep responses short and action-oriented.
Use the **AskQuestion** tool for multiple-choice prompts. For free-text inputs (table names, file paths, queries), ask the user directly in plain text.

---

Use the **AskQuestion** tool to present the menu:

- **Prompt:** "What would you like to do?"
- **Options:**
  1. Run a one-off SQL query / table / columns from the terminal
  2. Describe a table's schema (`pydatalake describe`)
  3. Set up pydatalake or refresh authentication
  4. Troubleshoot an error
  5. Install the MCP server for Claude Desktop / Cowork

Wait for the user's selection before proceeding to the matching option below.

## Option 1

Refer to [cli_ref](./references/cli_ref.md) for `query` (alias `q`), `table`, `columns`, `part-cols`.

## Option 2

Refer to [cli_ref](./references/cli_ref.md#read-only-data-commands) for `pydatalake describe`.

## Option 3

Refer to [setup](./references/setup.md) for the install / login / auth / status flow.

## Option 4

Refer to [troubleshoot](./references/troubleshoot.md).

## Option 5

Run `pydatalake install-mcp` in the user's terminal. This creates a dedicated venv at `~/.pydatalake/mcp-env/`, installs the `mcp` package, copies the server script to `~/.pydatalake/pydatalake_mcp_server.py`, and registers the `pydatalake-local` MCP server in the platform's Claude Desktop config (macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`; Windows: `claude_desktop_config.json` under `%APPDATA%/Claude`; Linux: `~/.config/Claude/claude_desktop_config.json`). Tell the user to restart Claude Desktop once the command completes. Re-running is safe and idempotent.


# Skill References

| Reference | Description |
|-----------|-------------|
| [cli_ref](./references/cli_ref.md) | CLI command map (query/table/describe/columns/part-cols, auth, conversion, integrations). Run `pydatalake <cmd> --help` for authoritative flags. |
| [setup](./references/setup.md) | Install / login / auth / status flow. Configuration is owned by `pydatalake login` — never edit config directly. |
| [troubleshoot](./references/troubleshoot.md) | Known errors and fixes: SSL/proxy, OAuth port/state, Athena TYPE_MISMATCH, cluster, credential expiration, module/display issues. |
