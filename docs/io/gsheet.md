# Google Sheets I/O

Read data from and write data to Google Sheets using `read_gsheet`, `to_gsheet`, or `pydatalake query --format gsheet`.

## Token setup

Both functions require a Google OAuth token with the `spreadsheets` scope (plus a Drive scope if
you use `folder_id` or `share_with`).

### Obtaining a token

pydatalake consumes an existing OAuth token — it does not run a consent flow for you. To create
one:

1. In the [Google Cloud console](https://console.cloud.google.com/apis/credentials), enable the
   **Google Sheets API** (and **Google Drive API** if you need `folder_id` / `share_with`), then
   create an **OAuth 2.0 Client ID** of type *Desktop app* and download its client secret.
2. Run a one-time browser consent flow with
   [`google-auth-oauthlib`](https://google-auth-oauthlib.readthedocs.io/), requesting the
   `https://www.googleapis.com/auth/spreadsheets` scope (add
   `https://www.googleapis.com/auth/drive.file` for Drive placement and sharing).
3. Save the resulting credentials as JSON — see [Token JSON format](#token-json-format) below — at
   `~/.google-drive-mcp/oauth_token.json`, the default path pydatalake reads.

Any tool that produces a token in that shape works; pydatalake only cares about the file's
contents and location.

### Token resolution order

If you need to override the default location, pydatalake resolves the token in this order:

1. **Explicit argument** — pass `token=<path-or-dict>` directly to the function.
2. **Environment variable** — set `PDL_GOOGLE_OAUTH_TOKEN` to the path of a token JSON file.
3. **Default path** — `~/.google-drive-mcp/oauth_token.json`.

### Token JSON format

The token file must be a JSON object with these six fields:

```json
{
  "token": "ya29.a0AfH6...",
  "refresh_token": "1//0g...",
  "token_uri": "https://oauth2.googleapis.com/token",
  "client_id": "123456789-abc.apps.googleusercontent.com",
  "client_secret": "GOCSPX-...",
  "scopes": [
    "https://www.googleapis.com/auth/spreadsheets"
  ]
}
```

### Automatic token refresh

When a request returns a 401, pydatalake refreshes the access token automatically using the `refresh_token` field and writes the updated token back to disk (if the token was loaded from a file) before retrying.

## Reading

`read_gsheet` accepts either a spreadsheet id or a full Google Sheets URL.
For example, in `https://docs.google.com/spreadsheets/d/1ExampleSheetId0000000000000000000000000000/edit`,
the id is `1ExampleSheetId0000000000000000000000000000`.

```python
from pydatalake import read_gsheet

# Read the first tab (default) using spreadsheet id
df = read_gsheet("1ExampleSheetId0000000000000000000000000000")

# Read using the full Google Sheets URL
df = read_gsheet(
    "https://docs.google.com/spreadsheets/d/1ExampleSheetId0000000000000000000000000000/edit#gid=0"
)

# Read a tab by name
df = read_gsheet(
    "1ExampleSheetId0000000000000000000000000000",
    tab="Sales Data",
)

# Read a tab by gid (numeric sheet id from the URL #gid= parameter)
df = read_gsheet(
    "1ExampleSheetId0000000000000000000000000000",
    tab=987654321,
)

# Read without a header row — columns are named f0, f1, f2, ...
df = read_gsheet(
    "1ExampleSheetId0000000000000000000000000000",
    header=False,
)
```

All four examples accept an optional `token` argument:

```python
df = read_gsheet(
    "1ExampleSheetId0000000000000000000000000000", token="/path/to/token.json"
)
```

## Writing

`to_gsheet` always creates a **new** spreadsheet and returns its URL as a string.

```python
from pydatalake import to_gsheet

# Basic — create a new spreadsheet in My Drive
url = to_gsheet(df, title="Q1 Report")
print(url)
# https://docs.google.com/spreadsheets/d/...

# Place the spreadsheet in a specific Drive folder
url = to_gsheet(
    df,
    title="Q1 Report",
    folder_id="0B_abc123XYZ",  # Drive folder id
)

# Share the new spreadsheet with collaborators (grants editor access)
url = to_gsheet(
    df,
    title="Q1 Report",
    share_with=["alice@example.com", "bob@example.com"],
)
```

`folder_id` and `share_with` need a Drive scope (`drive.file` or the broader `drive`) in addition to `spreadsheets`. pydatalake does not check for the Drive scope client-side — if it is missing, the Google API returns a 403 which surfaces as a `GoogleAuthError`.

## CLI query output

Use `--format gsheet` to write query results directly to a newly-created Google Sheet. The command prints only the sheet URL to stdout, so it can be redirected or piped.

```shell
pydatalake query "SELECT * FROM schema.table" --format gsheet --limit 100
pydatalake table schema.table --format gsheet
```

`-o` / `--output` is not supported with `--format gsheet`.

## Troubleshooting

### Missing scope error

```
GoogleAuthError: Token is missing required scope(s): ['https://www.googleapis.com/auth/spreadsheets'].
Re-authenticate with the missing scopes granted.
```

Re-run your OAuth consent flow and ensure `spreadsheets` is granted. Include a Drive scope
(`drive.file` or the broader `drive`) as well if you use `folder_id` or `share_with`.

### Sheet not found

```
GoogleSheetError: Tab 'My Sheet' not found in spreadsheet <id>
```

The tab name is case-sensitive. Check the exact tab title in the spreadsheet and pass it as the `tab` argument. Alternatively, pass the numeric gid from the URL `#gid=` parameter.

### Large DataFrames

The Google Sheets API enforces a **10 million cell cap** per spreadsheet. For a frame with 100 columns, that is a maximum of 100,000 rows. Exceeding this limit raises an HTTP 400. Consider splitting the data across multiple sheets or using a different storage format for very large datasets.
