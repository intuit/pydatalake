"""Summarize Cobertura coverage XML and apply a project-coverage gate.

Emits a coverage summary for GitHub
Actions: parses the ``coverage_*.xml`` files produced by each test matrix
leg, prints a per-file summary to the GitHub step summary, and checks overall
line coverage against a threshold.

Stdlib only, so it runs on the bare runner without installing the project.

Usage:
    python scripts/coverage_report.py coverage_py311.xml coverage_py312.xml ...
    python scripts/coverage_report.py --threshold 85 --glob "coverage_*.xml"

The gate is non-blocking by default (warning only), which
marked coverage shortfalls UNSTABLE but restored the build to SUCCESS. Pass
``--fail-under`` to make it a hard failure instead.
"""

from __future__ import annotations

import argparse
import glob
import os
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def _rate(xml_path: str) -> tuple[int, int]:
    """Return ``(lines_covered, lines_valid)`` from a Cobertura XML file."""
    root = ET.parse(xml_path).getroot()  # noqa: S314 - CI-generated coverage XML, not untrusted.
    valid = int(root.get("lines-valid", 0))
    covered = int(root.get("lines-covered", 0))
    return covered, valid


def _emit_summary(rows: list[tuple[str, float]], overall: float, threshold: float) -> None:
    """Write a markdown coverage table to the GitHub step summary (if set)."""
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return
    status = "✅" if overall >= threshold else "⚠️"
    lines = [
        "## Coverage report",
        "",
        "| Report | Line coverage |",
        "| --- | --- |",
    ]
    lines += [f"| {name} | {pct:.2f}% |" for name, pct in rows]
    lines.append(f"| **Overall** | **{overall:.2f}%** |")
    lines += ["", f"{status} Overall {overall:.2f}% vs threshold {threshold:.0f}%"]
    Path(summary_path).write_text("\n".join(lines) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("xml", nargs="*", help="Cobertura XML files to summarize.")
    parser.add_argument(
        "--glob", help="Glob for XML files instead of (or in addition to) positional args."
    )
    parser.add_argument(
        "--threshold", type=float, default=85.0, help="Project line-coverage target (percent)."
    )
    parser.add_argument(
        "--fail-under",
        action="store_true",
        help="Exit non-zero when overall coverage is below the threshold (default: warn only).",
    )
    args = parser.parse_args()

    files = list(args.xml)
    if args.glob:
        files += sorted(glob.glob(args.glob, recursive=True))
    files = sorted(set(files))
    if not files:
        print("No coverage XML files found.", file=sys.stderr)
        return 0  # nothing to report is not a failure (best-effort)

    rows: list[tuple[str, float]] = []
    total_covered = total_valid = 0
    for f in files:
        covered, valid = _rate(f)
        total_covered += covered
        total_valid += valid
        pct = 100.0 * covered / valid if valid else 0.0
        rows.append((Path(f).name, pct))
        print(f"{f}: {pct:.2f}% ({covered}/{valid} lines)")

    overall = 100.0 * total_covered / total_valid if total_valid else 0.0
    print(f"Overall: {overall:.2f}% ({total_covered}/{total_valid} lines)")
    _emit_summary(rows, overall, args.threshold)

    if overall < args.threshold:
        msg = f"Coverage {overall:.2f}% is below threshold {args.threshold:.0f}%"
        print(f"::{'error' if args.fail_under else 'warning'}::{msg}", file=sys.stderr)
        if args.fail_under:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
