# Notebook Conversion

Convert between local `.py` scripts (with `# %%` cell markers) and Databricks notebook format.

## Local → Databricks

```shell
pydatalake to-dbx script.py              # convert local → Databricks (stdout)
pydatalake to-dbx script.py -o out.py    # convert local → Databricks (file)
```

## Databricks → Local

```shell
pydatalake to-local notebook.py          # convert Databricks → local (stdout)
pydatalake to-local notebook.py -o out.py
```

## Programmatic usage

You can also use the conversion functions directly in Python:

```python
from pydatalake import local_to_dbx, dbx_to_local

# Convert local script content to Databricks format
dbx_content = local_to_dbx(local_content)

# Convert Databricks notebook content to local format
local_content = dbx_to_local(dbx_content)
```
