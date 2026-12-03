# Roadmap

pydatalake is the data-access layer for analysts, data scientists, and the AI agents that
increasingly work on their behalf. Two ideas drive everything below:

1. **Safe access.** A query library is now driven by agents as often as by people. It should
   know the difference, refuse what an agent must never do, and leave an audit trail.
2. **Any compute from the notebook you already have.** Writing a cell locally and running it on
   remote compute should not depend on which vendor owns that compute.

This document is the plan for getting there. Items are grouped by phase, not dated — open-source
velocity depends on who shows up. Issues labelled `good-first-issue` map to the items marked
**[contributor-friendly]**.

---

## Phase 1 — Foundations

### Snowflake backend **[contributor-friendly]**

The single most-requested gap. A `SnowflakeBackend` implementing the existing `Backend` ABC:

- `snowflake-connector-python` with `fetch_arrow_all()` — Arrow-native into narwhals
- `"snowflake"` added to `SqlDialect`; Spark SQL transpiles via sqlglot (verified: `collect_list`
  → `ARRAY_AGG`, interval and date syntax handled)
- Auth via the connector's `externalbrowser` (SSO), key-pair, and OAuth modes, wired into the
  existing `pydatalake login` / `pydatalake auth` lifecycle
- `columns()` via `INFORMATION_SCHEMA`; `list_databases()` / `list_tables()` supported
- `partition_columns()` returns clustering-key columns, clearly documented as such (Snowflake
  has micro-partitions, not partitions)
- `DataWriter` support via `write_pandas()`
- Cross-cloud: no automatic fallback to Athena/Databricks, matching the BigQuery policy
- Ships as the `[snowflake]` optional extra

### Pluggable `Executor` for remote execution

`RemoteSession` and the `%%pdl_remote` magics currently run only on a Databricks cluster. The
Databricks coupling is confined to one layer, so the plan is to extract the contract it fulfils:

```python
class Executor(Protocol):
    def connect(self) -> None: ...
    def execute(self, code: str, timeout: int) -> str: ...   # stdout
    def put_file(self, data: bytes, remote_path: str) -> None: ...
    def get_file(self, remote_path: str) -> bytes: ...
    def close(self) -> None: ...
```

Everything above this contract — codecs, sentinel framing, `set`/`get`, the "large data stays
remote" semantics, display passthrough — is already executor-agnostic and does not change.

Executors register via entry points, following the pattern in `backends/_registry.py`, so
third-party packages can ship new executors without touching this repo.

Order of implementation:

| Executor | Transport | Unlocks |
|---|---|---|
| **Local subprocess** | `python -i` child process | Nothing user-facing — but it tests the whole protocol in CI without any cloud, and lets contributors develop executors offline. Built first for that reason. |
| **Databricks** | Command Execution API | The existing implementation, refactored onto the protocol. |
| **Jupyter kernel** | Jupyter messaging protocol + contents API | SageMaker, Vertex AI Workbench, JupyterHub, Kubeflow, EMR Notebooks, and any container exposing a kernel gateway — including Snowpark Container Services. One implementation, widest coverage. |
| **SSH** | Persistent remote `python -i` over SSH; scp for files | Any VM, GPU box, HPC login node, on-prem server. |

`%pdl_connect` grows a target type, with saved targets in `~/.pydatalake.toml`:

```ipython
%pdl_connect databricks cluster_name="My Cluster"
%pdl_connect jupyter https://hub.example/user/me/
%pdl_connect ssh gpu-box
%pdl_connect local
```

### Marshalling hardening

`RemoteSession.set()` / `get()` currently use Arrow for tabular data and fall back to pickle for
everything else. Before external users depend on this:

- **Pickle becomes opt-in** (`codec="pickle"`), documented as a trust decision. `get()` unpickling
  bytes from shared remote compute is a deserialization surface that must not be the default.
- JSON / msgpack for primitives and small structures; Arrow stays the default for tabular data.
- Arrow is version-stable across the wire. Pickle silently requires matching Python and library
  versions on both ends — tolerable with one blessed runtime, a constant failure source across
  heterogeneous compute.

### Pluggable `AuthProvider`

A hook for site-specific credential helpers (corporate SSO CLIs, brokers) so organisations can
adopt without forking. `credential_refresher` exists today as the seam; this formalises it with
reference implementations for AWS SSO and Databricks OAuth.

---

## Phase 2 — The safety layer, completed

The read-only enforcement and sensitive-UDF guard that ship today are the start of a policy
layer, not the whole of it.

| Item | Purpose |
|---|---|
| **Query audit log** | Every query recorded with caller identity (human / agent, which agent). Compliance teams require this before allowing agents near data. |
| **Column allow/deny lists** | Generalise the UDF guard: `agents never see ssn, dob`. |
| **Cost and volume guards** | "An agent may not scan more than N TB or return more than N rows without human confirmation." |
| **Remote-execution governance** | Apply the same caller-aware policy to `%%pdl_remote` — what an agent may execute, where, and what is logged. Lands once at the `RemoteSession` layer and covers every executor. |
| **Policy-as-config** | A `pydatalake-policy.toml` a platform team ships org-wide, so policy is reviewed and versioned rather than scattered through user configs. |

---

## Phase 3 — Ecosystem

| Item | Notes |
|---|---|
| **Ibis interoperability** | `fetcher.ibis()` returning a connected Ibis backend. pydatalake owns auth, safety, and operations; Ibis owns expressive dataframe queries. Complementary, not competing. |
| **Pluggable catalog interface** | An ABC for table discovery with a Unity Catalog reference implementation; Glue, DataHub, and OpenMetadata as community follow-ons. |
| **More query backends** **[contributor-friendly]** | Postgres, Trino, Redshift. The `Backend` ABC makes each a self-contained contribution. |
| **More executors** **[contributor-friendly]** | Apache Livy (near-isomorphic to the Databricks transport), Ray actors, Kubernetes `exec`. |
| **Iceberg via DuckDB** | Read Iceberg tables (including Snowflake-managed Iceberg in external volumes) directly from object storage without a warehouse. |
| **Session persistence** | Reattach to a running remote namespace after a local kernel restart. |
| **Framework adapters** | LangChain / LlamaIndex tool wrappers; OpenTelemetry tracing. |

---

## Non-goals

- **A dataframe API.** pydatalake takes SQL strings and returns narwhals frames. Expressive
  dataframe construction is Ibis's job; see the interoperability item above.
- **Replacing the vendor's official client.** The Databricks executor uses the Command Execution
  API because it is the only persistent-REPL surface offered. We de-risk vendor dependence by
  adding executors, not by reimplementing vendor SDKs.
- **Shipping deployment-specific defaults.** Workspace hosts, accounts, and roles come from user
  configuration or team presets. No real endpoint will ever be a default.

---

## Contributing to this roadmap

Open an issue to propose an item or to claim one. Items marked **[contributor-friendly]** have
an established pattern in the codebase to follow and are the best place to start. See
[CONTRIBUTING.md](CONTRIBUTING.md) for the development workflow.
