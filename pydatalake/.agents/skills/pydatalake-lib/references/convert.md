# Convert a notebook

Collect the following from the user. Use the **AskQuestion** tool for the multiple-choice questions (marked with **[AskQuestion]**). Ask the free-text question in plain text.

1. **[AskQuestion] Direction** — options: Local → Databricks, Databricks → Local
2. **File path** — path to the source file
3. **[AskQuestion] Output** — options: Print to stdout, Write to a file

> For converting a notebook from the terminal (`pdl to-dbx`/`to-local`), use the **pydatalake-plugin** instead.

## Programmatic

Convert notebooks from a Python script or as part of an automated workflow:

```python
from pydatalake import local_to_dbx, dbx_to_local

# Local → Databricks
dbx_content = local_to_dbx("script.py")  # returns converted string
dbx_content = local_to_dbx("script.py", dest="notebook.py")  # also writes to file

# Databricks → Local
local_content = dbx_to_local("notebook.py")  # returns converted string
local_content = dbx_to_local("notebook.py", dest="script.py")  # also writes to file
```

Both functions accept a file path, return the converted content as a string, and optionally write to `dest` if provided.

### Format mapping

| Local | Databricks |
|---|---|
| `# %% Section name` | `# COMMAND ----------` + `# Section name` |
| Module docstring `"""..."""` | `# MAGIC %md` cell |
| *(nothing)* | `# Databricks notebook source` header |

Remind the user: before committing a local notebook, always regenerate the Databricks version with `local_to_dbx()` so both formats stay in sync.
