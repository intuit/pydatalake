"""Bidirectional converter between local .py scripts and Databricks notebook format."""

from __future__ import annotations

import re
from pathlib import Path


def _read_source(source: str | Path) -> str:
    """Read source: if it's a Path, read from disk. If str, check if it's a file path."""
    if isinstance(source, Path):
        return source.read_text()
    if isinstance(source, str) and "\n" not in source and Path(source).is_file():
        return Path(source).read_text()
    return source


DBX_HEADER = "# Databricks notebook source"
COMMAND_SEP = "# COMMAND ----------"
MAGIC_MD = "# MAGIC %md"
MAGIC_PREFIX = "# MAGIC "


def local_to_dbx(source: str | Path, dest: str | Path | None = None) -> str:
    """Convert a local .py script to Databricks notebook format.

    If dest is provided, writes the result to that path.
    Always returns the converted string.
    """
    text = _read_source(source)
    lines = text.rstrip("\n").split("\n")

    cells: list[str] = []
    idx = 0

    # Handle module docstring
    if lines and lines[0].startswith('"""'):
        docstring_lines: list[str] = []
        if lines[0] == '"""' or (lines[0].startswith('"""') and not lines[0].endswith('"""', 3)):
            # Multi-line docstring
            idx = 1
            # Extract content from first line if any (after """)
            first_content = lines[0][3:].strip()
            if first_content:
                docstring_lines.append(first_content)
            while idx < len(lines) and '"""' not in lines[idx]:
                docstring_lines.append(lines[idx])
                idx += 1
            if idx < len(lines):
                # Last line with closing """
                last_content = lines[idx].replace('"""', "").strip()
                if last_content:
                    docstring_lines.append(last_content)
                idx += 1
        elif lines[0].endswith('"""'):
            # Single-line docstring
            docstring_lines.append(lines[0][3:-3].strip())
            idx += 1

        # Skip blank lines after docstring
        while idx < len(lines) and lines[idx].strip() == "":
            idx += 1

        # Build magic md cell
        md_lines = [MAGIC_MD]
        for dl in docstring_lines:
            if dl == "":
                md_lines.append("# MAGIC")
            else:
                md_lines.append(f"{MAGIC_PREFIX}{dl}")
        cells.append("\n".join(md_lines))

    # Now split the rest on # %% markers
    remaining = "\n".join(lines[idx:])
    # Split on # %% lines
    parts = re.split(r"^# %%[ ]*(.*)$", remaining, flags=re.MULTILINE)

    # parts[0] is content before first # %%, parts[1] is title, parts[2] is content, etc.
    if parts[0].strip():
        # Content before any # %% marker
        cells.append(parts[0].strip())

    i = 1
    while i < len(parts):
        title = parts[i].strip() if parts[i] else ""
        content = parts[i + 1].strip() if i + 1 < len(parts) else ""
        cell_lines = []
        if title:
            cell_lines.append(f"# {title}")
        if content:
            cell_lines.append(content)
        if cell_lines:
            cells.append("\n".join(cell_lines))
        i += 2

    result = DBX_HEADER + "\n"
    for j, cell in enumerate(cells):
        if j > 0:
            result += "\n" + COMMAND_SEP + "\n\n"
        else:
            result += "\n"
        result += cell + "\n"

    if dest is not None:
        Path(dest).write_text(result)
    return result


def dbx_to_local(source: str | Path, dest: str | Path | None = None) -> str:
    """Convert a Databricks notebook .py to local format.

    If dest is provided, writes the result to that path.
    Always returns the converted string.
    """
    text = _read_source(source)

    # Strip DBX header
    text = text.replace(DBX_HEADER + "\n", "", 1)

    # Split on COMMAND separators
    raw_cells = re.split(r"^# COMMAND ----------$", text, flags=re.MULTILINE)
    raw_cells = [c.strip() for c in raw_cells if c.strip()]

    # Filter out preamble cells (%pip install and dbutils lines)
    cells = []
    for cell in raw_cells:
        cell_lines = cell.split("\n")
        has_preamble = any(
            line.strip().startswith("%pip install")
            or line.strip().startswith("dbutils.library().restartPython()")
            for line in cell_lines
        )
        if has_preamble:
            # Remove preamble lines; if only comments remain, drop the whole cell
            filtered = [
                line
                for line in cell_lines
                if not line.strip().startswith("%pip install")
                and not line.strip().startswith("dbutils.library().restartPython()")
            ]
            filtered_cell = "\n".join(filtered).strip()
            if filtered_cell and not all(
                line.strip().startswith("#") or line.strip() == "" for line in filtered
            ):
                cells.append(filtered_cell)
        else:
            cells.append(cell)

    output_parts: list[str] = []
    first_md = True

    for cell in cells:
        if cell.startswith(MAGIC_MD) or cell.startswith("# MAGIC %md"):
            # Extract markdown content
            md_lines: list[str] = []
            for line in cell.split("\n"):
                if line.strip() == MAGIC_MD:
                    continue
                if line.startswith(MAGIC_PREFIX):
                    md_lines.append(line[len(MAGIC_PREFIX) :])
                elif line.strip() == "# MAGIC":
                    md_lines.append("")

            if first_md:
                # Convert to module docstring
                docstring = '"""\n' + "\n".join(md_lines).strip() + '\n"""'
                output_parts.append(docstring)
                first_md = False
            else:
                # Convert to # %% cell with comment
                # Use first line as title, rest as comment
                title = md_lines[0].lstrip("# ").strip() if md_lines else ""
                output_parts.append(f"# %% {title}")
        else:
            # Regular code cell
            # Check if first line is a section comment (# Something)
            cell_lines = cell.split("\n")
            if (
                cell_lines
                and re.match(r"^# \w", cell_lines[0])
                and not cell_lines[0].startswith("# MAGIC")
            ):
                title = cell_lines[0][2:]  # Strip "# "
                code = "\n".join(cell_lines[1:]).strip()
                output_parts.append(f"# %% {title}")
                if code:
                    output_parts.append(code)
            else:
                # No title, just a plain cell
                if not output_parts or not output_parts[-1].startswith("# %%"):
                    output_parts.append("# %%")
                output_parts.append(cell)

    result = "\n\n".join(output_parts) + "\n"

    if dest is not None:
        Path(dest).write_text(result)
    return result
