"""Google Sheets I/O for pydatalake.

Public entry points: :func:`read_gsheet`, :func:`to_gsheet`.
"""

from pydatalake.gsheet._read import read_gsheet
from pydatalake.gsheet._write import to_gsheet

__all__ = ["read_gsheet", "to_gsheet"]
