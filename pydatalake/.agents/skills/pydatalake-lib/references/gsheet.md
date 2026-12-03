# Google Sheets I/O

Read from and write to Google Sheets via `pdl.read_gsheet` and `pdl.to_gsheet`. Treated as an I/O format, not a queryable backend — no append, no update-in-place.

> To write query results straight to a new Google Sheet from the terminal (`pdl query --format gsheet`), use the **pydatalake-plugin** (`/query`) instead.

## Reading

```python
import pydatalake as pdl

# First tab (spreadsheet id)
df = pdl.read_gsheet("<spreadsheet-id>")

# First tab (full Google Sheets URL also works)
df = pdl.read_gsheet(
    "https://docs.google.com/spreadsheets/d/<spreadsheet-id>/edit#gid=0"
)

# Tab by name
df = pdl.read_gsheet("<spreadsheet-id>", tab="Sales Data")

# Tab by gid (numeric, from the URL #gid= parameter)
df = pdl.read_gsheet("<spreadsheet-id>", tab=987654321)

# No header row — columns named f0, f1, f2, ...
df = pdl.read_gsheet("<spreadsheet-id>", header=False)
```

`read_gsheet` raises `GoogleSheetError` on malformed sheets:

- Row wider than the header → suggests `header=False`.
- Duplicate or empty header column names → must be fixed in the sheet or use `header=False`.

## Writing

`to_gsheet` always creates a **new** spreadsheet and returns its URL.

```python
# Basic — new sheet in My Drive
url = pdl.to_gsheet(df, title="Q1 Report")

# Place in a Drive folder
url = pdl.to_gsheet(df, title="Q1 Report", folder_id="0B_abc123XYZ")

# Share with collaborators (editor access)
url = pdl.to_gsheet(df, title="Q1 Report", share_with=["alice@example.com"])
```

`to_gsheet` accepts pandas / pyarrow / narwhals frames. Cell coercions: `None` / `NaN` → `""`, `date` / `datetime` → ISO-8601 strings, other scalars pass through.

## Authentication

The easiest setup is one browser login via a Google OAuth helper CLI:

```shell
# Use any Google OAuth helper that writes a token file (see below)
# any Google OAuth flow that writes ~/.google-drive-mcp/oauth_token.json
```

Any OAuth flow works as long as it writes the token file in the shape shown below.

The token must land at `~/.google-drive-mcp/oauth_token.json`, which pydatalake picks up automatically. For headless environments use a device-code flow.

Token resolution order (first match wins):

1. **Explicit argument** — `token=<path-or-dict>` on the function call.
2. **Environment variable** — `PDL_GOOGLE_OAUTH_TOKEN` set to a token file path.
3. **Default path** — `~/.google-drive-mcp/oauth_token.json`.

### Scopes

| Operation | Required scopes |
|---|---|
| `read_gsheet` | `spreadsheets` |
| `to_gsheet(df, title)` | `spreadsheets` |
| `to_gsheet(..., folder_id=...)` | `spreadsheets` + a Drive scope (`drive.file` or `drive`) |
| `to_gsheet(..., share_with=[...])` | `spreadsheets` + a Drive scope (`drive.file` or `drive`) |

pydatalake only enforces `spreadsheets` client-side. Drive scope requirements are enforced server-side; if missing, the Google API returns 403, surfaced as `GoogleAuthError`. Request both `spreadsheets` and `drive` scopes to cover all the calls above.

### Refresh

When Google returns 401, pydatalake automatically uses the `refresh_token` to mint a new access token, writes it back to the source file (or mutates the source dict), and retries the request once.

## Error types

- `GoogleAuthError` — token missing, refresh failed, scope insufficient (401 / 403).
- `GoogleSheetError` — sheet/tab not found, malformed data, transient 5xx after retry.

## Size limits

The Google Sheets API enforces a 10 million cell cap per spreadsheet. For wide DataFrames this caps the row count proportionally. Exceeding the limit raises HTTP 400, surfaced as `GoogleSheetError`.

## See also

- [User docs page](../../../../docs/io/gsheet.md) — the same content with more onboarding context.
