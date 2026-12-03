# Troubleshooting

Use the **AskQuestion** tool to ask which error the user is seeing:

- **Options:** `AccessDeniedException`, `AuthenticationError`, `Invalid or expired OAuth state`, `bind address already in use`, `localhost didn't send any data`, `OAuth login times out`, `Browser does not open during login`, `Login hangs after authentication`, `SSL certificate error`, `SQL syntax error`, `TYPE_MISMATCH`, `Athena data source / FGAC migration issue`, `Cluster not running`, `ModuleNotFoundError`, `display() not found`, `.toPandas() fails`, Other (paste traceback)

Then match against these known issues:

| Symptom | Likely cause | Fix |
|---------|-------------|-----|
| `AccessDeniedException` / "access denied" | Table not accessible via SQL Warehouse | Athena fallback is on by default (`fallback_backend="athena"`). If disabled, re-enable it or use `backend="sparkremote"`. |
| `AuthenticationError` / "credentials expired" | Auth token expired | See [Databricks credential expiration](#databricks-credential-expiration). |
| "cannot configure default credentials" (Databricks) | OAuth token expired or not configured | See [Databricks credential expiration](#databricks-credential-expiration). If never logged in, ask the user to run `pydatalake login --connection databricks`. |
| "Invalid or expired OAuth state" | State token expired / stale browser tab | See [OAuth state errors](#invalid-or-expired-oauth-state). |
| "profile ... points at a different workspace" / `--profile "X" has host "..." which conflicts with --host` | The `~/.databrickscfg` profile pins the old URL after a workspace rename | See [Stale Databricks profile](#stale-databricks-profile). |
| "bind address already in use" / "localhost didn't send any data" | Stale/crashed OAuth callback server on port 8020 | See [OAuth port and callback errors](#oauth-port-and-callback-errors). |
| OAuth login times out / browser doesn't open | Non-interactive shell, or authorization not completed in time | For re-auth, run `pydatalake auth --connection databricks` (opens the browser itself). For first-time setup, ask the user to run `pydatalake login` in a TTY terminal. |
| SQL syntax errors after transpilation | Wrong `sql_dialect` | `"spark"` for Spark SQL, `"trino"` for Trino, `None` for standard SQL. |
| "Cluster is not running" / cluster timeout | Databricks cluster stopped | Start it in the UI, or use `backend="sqlwarehouse"` (no running cluster needed). |
| `CANNOT_LOAD_FUNCTION_CLASS` for a Hive UDF | The UDF's JAR is not on the backend's classpath (SQL warehouses and Athena do not carry it) | Ask a data owner which backend the UDF is registered on. If it is a registered sensitive UDF, see the row below. |
| `SensitiveDataAccessError` naming a UDF | The query calls a UDF registered in `PYDATALAKE_SENSITIVE_UDFS`, returning cleartext PII that agents cannot read | Expected behaviour, not a bug. Wrapping the call (e.g. `sha2(...)`) is still refused. Use a pre-hashed column if one exists, or ask a data owner for a view. Do not work around it. |
| `ModuleNotFoundError: awswrangler` | Missing local extras | `pip install 'pydatalake[local]'` |
| `ModuleNotFoundError: pyspark` | Using pyspark locally | pyspark exists only on Databricks. Locally use sqlwarehouse or `backend="sparkremote"`. |
| `display()` not found | Wrong display fn | `from pydatalake import show`. |
| `.toPandas()` fails | Wrong conversion | `from pydatalake import to_pandas; pdf = to_pandas(df)`. |
| Login hangs after "Databricks authentication successful" / `SSLCertVerificationError` | Corporate SSL proxy CA not in Python's bundle | See [SSL certificate errors](#ssl-certificate-errors). |
| `TYPE_MISMATCH: Cannot apply operator: <type> = <type>` | Athena (Trino) type mismatch | See [Athena TYPE_MISMATCH](#athena-type_mismatch). |
| Athena fetch fails / table not found / unexpected permissions after the data source change to `AwsDataCatalog` | FGAC migration moved Athena to the `AwsDataCatalog` data source | See [Athena data source change (FGAC migration)](#athena-data-source-change-fgac-migration). |

If nothing matches, ask for the full traceback and investigate.

---

## SSL certificate errors

**Symptoms:** Login hangs after "Databricks authentication successful", or
`SSLCertVerificationError: self-signed certificate in certificate chain`.

**Root cause:** Corporate SSL proxies (Zscaler, Netskope) intercept HTTPS with a CA cert in the
macOS keychain. `curl` and the Go Databricks CLI use the keychain; Python uses `certifi`, which
lacks the corporate CA. The Databricks SDK retries the failed handshake for ~5 minutes.

**Fix:**

```shell
pipx inject pydatalake pip-system-certs
```

If `pipx inject` reports "No matching distribution found", pin the index explicitly:

```shell
pipx inject pydatalake pip-system-certs --index-url https://pypi.org/simple/
```

Then re-run `pydatalake login`.

---

## Athena TYPE_MISMATCH

Athena (Trino) won't implicitly coerce between `bigint`, `integer`, `varchar`, etc. (Spark does, so
the same query works on Databricks). Error: `TYPE_MISMATCH: line 1:<pos>: Cannot apply operator:
<typeA> = <typeB>`.

Diagnose via the position offset in the flattened query (see the `Executing query:` log line) and
the two types in the error. Common fixes:

| Mismatch | Fix |
|----------|-----|
| `bigint = varchar` in a **JOIN ON** | `CAST()` the mismatched side: `ON t1.auth_id = CAST(t2.id AS BIGINT)` |
| `integer = varchar` in **WHERE** | Remove quotes from numeric literal: `experiment_id = 148465` |
| `varchar = bigint` in **WHERE/IN** | Add quotes: `status = '1'` |

Fix **all** mismatches in one pass — Athena reports only the first.

---

## OAuth port and callback errors

Databricks-OAuth only (port 8020 callback server). "bind address already in use" = a stale server
holds the port; "localhost didn't send any data" = the callback server crashed/timed out.

```shell
lsof -ti :8020 | xargs kill -9 2>/dev/null   # macOS/Linux; Windows: kill via Task Manager
rm -f ~/.databricks/token-cache.json
```
Then re-run `pydatalake login --connection databricks` in a **new terminal**.

---

## Invalid or expired OAuth state

Databricks-OAuth only. Causes: took too long to authorize, stale browser tab, concurrent logins,
or a network switch mid-flow. Fix: close all Databricks login tabs, run
`pydatalake login --connection databricks` once in a single terminal, and authorize immediately
(60-second timeout). If it persists, reset state per
[OAuth port and callback errors](#oauth-port-and-callback-errors).

---

## Stale Databricks profile

The Databricks CLI refuses `auth login` when the `--profile` it is given already records a
*different* host than `--host`. This is what a workspace **URL rename** produces: the profile in
`~/.databrickscfg` still pins the old URL.

`login` / `auth` detect this and print both hosts plus the remedy. Fix by re-running the same
command with `--reset-profile`:

```shell
pydatalake login -c databricks --env e2e --reset-profile
pydatalake auth --connection databricks --reset-profile
```

That repoints only the profile's `host`, preserving `account_id` / `workspace_id` / `auth_type`,
and writes a backup to `~/.databrickscfg.bak`. A `PERMISSION_DENIED ... not authorized to use this
SQL Endpoint` right after a rename usually has the same root cause — re-auth first before treating
it as a missing entitlement.

---

## Databricks credential expiration

Tokens (typically ~1 hour) expire → `AuthenticationError: Databricks credentials have expired` or
`default auth: cannot configure default credentials`.

Run `pydatalake auth --connection databricks` yourself (in-context, no TTY; opens the browser, waits
up to 90s). Tell the user: *"A browser window should have opened for Databricks authentication —
please complete the login there."* Then retry the original operation.

- **Browser didn't open** → URL copied to clipboard; user pastes it.
- **In-context flow fails** (port 8020 blocked, crash) → user runs `pydatalake auth --connection
  databricks` in their own terminal. If first-time / config missing → `pydatalake login`.

---

## Athena data source change (FGAC migration)

Athena now runs against the **`AwsDataCatalog`** data source as part of the FGAC migration. Symptoms
that show up right after this change: queries that used to work fail to fetch data, tables report as
not found, or access looks different than before.

First confirm the basics — the table exists in `AwsDataCatalog`, and the user's FGAC entitlements
cover it. If data fetching via Athena still fails after that, this is a migration issue rather than a
pydatalake bug: **direct the user to the `#fgac-migration-questions` Slack channel** for help.
