"""Write a DataFrame to a new Google Sheet."""

from __future__ import annotations

import math
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import narwhals.stable.v1 as nw

from pydatalake.gsheet._auth import SCOPE_SHEETS, load_token, require_scopes
from pydatalake.gsheet._http import request

_SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"
_DRIVE_API = "https://www.googleapis.com/drive/v3/files"
_MISSING_TYPE_NAMES = {"NAType", "NaTType"}


def _frame_to_values(df: Any) -> list[list[Any]]:
    """Convert any supported frame into a list-of-lists payload for Sheets.

    Header row is the column names; subsequent rows are the data. ``NaN`` /
    ``None`` become empty strings; ``date`` / ``datetime`` are ISO-8601;
    other scalars are passed through as-is.

    Parameters
    ----------
    df : any frame supported by narwhals
        Input DataFrame (pandas, Polars, etc.).

    Returns
    -------
    list[list[Any]]
        List where the first element is the header row and the remaining
        elements are the data rows.
    """
    pdf = nw.from_native(df, eager_only=True).to_pandas()
    rows: list[list[Any]] = [list(pdf.columns)]
    for record in pdf.itertuples(index=False, name=None):
        rows.append([_to_cell(v) for v in record])
    return rows


def _to_cell(v: Any) -> Any:
    """Coerce a raw cell value to a Sheets-compatible scalar.

    Missing values become empty strings; temporal types become ISO-8601
    strings; all other scalars are passed through unchanged.
    """
    if _is_missing(v):
        return ""
    if hasattr(v, "item") and not isinstance(v, (str, bytes)):
        try:
            v = v.item()
        except (AttributeError, TypeError, ValueError):
            pass
        if _is_missing(v):
            return ""
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return v


def _is_missing(v: Any) -> bool:
    """Return whether a value is a pandas/numpy-style missing scalar."""
    if v is None:
        return True
    if isinstance(v, float) and math.isnan(v):
        return True
    return type(v).__name__ in _MISSING_TYPE_NAMES


def to_gsheet(
    df: Any,
    title: str,
    *,
    tab: str = "Sheet1",
    folder_id: str | None = None,
    share_with: list[str] | None = None,
    token: str | Path | dict | None = None,
) -> str:
    """Write a DataFrame to a newly-created Google Sheet.

    Parameters
    ----------
    df : pandas.DataFrame, pyarrow.Table, or narwhals frame
        Data to write. Converted to pandas internally.
    title : str
        Title of the new spreadsheet.
    tab : str, default "Sheet1"
        Name of the single tab to create.
    folder_id : str, optional
        Drive folder id to move the spreadsheet into. Requires a Drive
        scope (e.g. ``drive`` or ``drive.file``); the API will reject
        the request if the token lacks one.
    share_with : list of str, optional
        Email addresses to grant edit access. Requires a Drive scope
        (e.g. ``drive`` or ``drive.file``).
    token : str, Path, dict, or None
        Google OAuth token, see :func:`pydatalake.gsheet._auth.load_token`.

    Returns
    -------
    str
        URL of the new spreadsheet.
    """
    tok = load_token(token)
    require_scopes(tok, [SCOPE_SHEETS])

    values = _frame_to_values(df)

    created = request(
        "POST",
        _SHEETS_API,
        tok,
        json_body={
            "properties": {"title": title},
            "sheets": [{"properties": {"title": tab}}],
        },
    )
    sid = created["spreadsheetId"]

    sid_q = quote(sid, safe="")
    a1_range = quote(f"{_a1_quote_tab(tab)}!A1", safe="")
    request(
        "PUT",
        f"{_SHEETS_API}/{sid_q}/values/{a1_range}",
        tok,
        query={"valueInputOption": "RAW"},
        json_body={"values": values},
    )

    if folder_id is not None:
        request(
            "PATCH",
            f"{_DRIVE_API}/{sid_q}",
            tok,
            query={"addParents": folder_id, "removeParents": "root"},
            json_body={},
        )

    if share_with:
        for email in share_with:
            request(
                "POST",
                f"{_DRIVE_API}/{sid_q}/permissions",
                tok,
                json_body={"role": "writer", "type": "user", "emailAddress": email},
            )

    return f"https://docs.google.com/spreadsheets/d/{sid}"


def _a1_quote_tab(tab: str) -> str:
    """Wrap a tab name in single quotes for A1 syntax if it has special chars.

    Embedded single quotes are escaped by doubling, per the A1 spec.
    Pure ``[A-Za-z0-9_]`` names are returned unchanged.
    """
    if tab.replace("_", "").isalnum():
        return tab
    return "'" + tab.replace("'", "''") + "'"
