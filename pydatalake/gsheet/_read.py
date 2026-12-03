"""Google Sheets read helpers: tab resolution and data fetching."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

from pydatalake._lazy import lazy_import
from pydatalake.exceptions import GoogleSheetError
from pydatalake.gsheet._auth import SCOPE_SHEETS, Token, load_token, require_scopes
from pydatalake.gsheet._http import request

pd = lazy_import("pandas")

_SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"
_SHEET_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_SHEET_PATH_RE = re.compile(r"/spreadsheets/d/([A-Za-z0-9_-]+)")


def _normalize_sheet_id(sheet_id_or_url: str) -> str:
    """Return a spreadsheet id from either a raw id or a Google Sheets URL."""
    raw = sheet_id_or_url.strip()
    if not raw:
        raise GoogleSheetError("Spreadsheet id cannot be empty")

    if _SHEET_ID_RE.fullmatch(raw):
        return raw

    if raw.startswith("docs.google.com/"):
        raw = f"https://{raw}"

    parsed = urlparse(raw)
    if parsed.scheme in {"http", "https"}:
        if parsed.netloc not in {"docs.google.com", "www.docs.google.com"}:
            raise GoogleSheetError(
                f"Unsupported spreadsheet URL host {parsed.netloc!r}. "
                "Use a docs.google.com spreadsheet URL or pass the spreadsheet id."
            )
        match = _SHEET_PATH_RE.search(parsed.path)
        if match:
            return match.group(1)
        raise GoogleSheetError(
            "Malformed Google Sheets URL. Expected format like "
            "'https://docs.google.com/spreadsheets/d/<spreadsheet-id>/edit'."
        )

    match = _SHEET_PATH_RE.search(raw)
    if match:
        return match.group(1)

    raise GoogleSheetError(
        "Invalid spreadsheet identifier. Pass a spreadsheet id or a full " "Google Sheets URL."
    )


def _resolve_tab_title(sheet_id: str, tab: str | int | None, tok: Token) -> str:
    """Return the tab title for the requested tab.

    ``None`` → first tab's title; ``str`` → passed through after verifying it
    exists; ``int`` → looked up by ``sheetId`` (gid) via the metadata endpoint.
    """
    sid_q = quote(sheet_id, safe="")
    if isinstance(tab, str):
        payload = request(
            "GET",
            f"{_SHEETS_API}/{sid_q}",
            tok,
            query={"fields": "sheets.properties"},
        )
        for sheet in payload.get("sheets", []):
            if sheet.get("properties", {}).get("title") == tab:
                return tab
        raise GoogleSheetError(f"Tab {tab!r} not found in spreadsheet {sheet_id}")

    payload = request(
        "GET",
        f"{_SHEETS_API}/{sid_q}",
        tok,
        query={"fields": "sheets.properties"},
    )
    sheets = payload.get("sheets", [])
    if tab is None:
        if not sheets:
            raise GoogleSheetError(f"Spreadsheet {sheet_id} has no tabs")
        return sheets[0]["properties"]["title"]
    for sheet in sheets:
        props = sheet.get("properties", {})
        if int(props.get("sheetId", -1)) == tab:
            return props["title"]
    raise GoogleSheetError(f"Tab gid={tab} not found in spreadsheet {sheet_id}")


def _values_to_dataframe(values: list[list[Any]], header: bool) -> pd.DataFrame:
    """Convert a Sheets values API response into a pandas DataFrame.

    Short rows are padded with empty strings. Rows wider than the header
    raise ``GoogleSheetError`` (use ``header=False`` to load uneven sheets).
    Duplicate or empty header names also raise.
    """
    if not values:
        return pd.DataFrame()
    if header:
        raw_header = list(values[0])
        _validate_header(raw_header)
        columns = raw_header
        data = values[1:]
        _check_no_overflow(data, len(columns))
    else:
        columns = [f"f{i}" for i in range(max((len(r) for r in values), default=0))]
        data = values
    width = len(columns)
    padded = [list(row) + [""] * (width - len(row)) for row in data]
    try:
        return pd.DataFrame(padded, columns=columns)
    except (ValueError, TypeError) as e:
        raise GoogleSheetError(f"Failed to build DataFrame from sheet values: {e}") from e


def _validate_header(header_row: list[Any]) -> None:
    """Reject empty or duplicate column names in the header row."""
    names = [str(c) for c in header_row]
    blanks = [i for i, n in enumerate(names) if n == ""]
    if blanks:
        raise GoogleSheetError(
            f"Header row has empty column name(s) at position(s) {blanks}. "
            "Fix the sheet or pass header=False."
        )
    seen: set[str] = set()
    dupes: set[str] = set()
    for n in names:
        if n in seen:
            dupes.add(n)
        seen.add(n)
    if dupes:
        raise GoogleSheetError(
            f"Header row has duplicate column name(s): {sorted(dupes)}. "
            "Fix the sheet or pass header=False."
        )


def _check_no_overflow(data: list[list[Any]], width: int) -> None:
    """Reject data rows wider than the header."""
    for i, row in enumerate(data, start=2):
        if len(row) > width:
            raise GoogleSheetError(
                f"Row {i} has {len(row)} cells but header has {width}. "
                "Pass header=False to load the sheet without column names."
            )


def read_gsheet(
    sheet_id: str,
    *,
    tab: str | int | None = None,
    header: bool = True,
    token: str | Path | dict | None = None,
) -> pd.DataFrame:
    """Read a tab of a Google Sheet into a pandas DataFrame.

    Parameters
    ----------
    sheet_id : str
        Spreadsheet id or full Google Sheets URL.
    tab : str, int, or None, default None
        Tab name (str), gid (int), or ``None`` for the first tab.
    header : bool, default True
        If True, treat the first row as column names; otherwise generate
        ``f0``, ``f1``, ... names.
    token : str, Path, dict, or None
        Google OAuth token, see :func:`pydatalake.gsheet._auth.load_token`.

    Returns
    -------
    pandas.DataFrame
    """
    tok = load_token(token)
    require_scopes(tok, [SCOPE_SHEETS])
    normalized_sheet_id = _normalize_sheet_id(sheet_id)
    title = _resolve_tab_title(normalized_sheet_id, tab, tok)
    payload = request(
        "GET",
        f"{_SHEETS_API}/{quote(normalized_sheet_id, safe='')}/values/{quote(title, safe='')}",
        tok,
    )
    return _values_to_dataframe(payload.get("values", []), header)
