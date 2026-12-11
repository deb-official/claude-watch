#!/usr/bin/env python3
"""Writes a Markdown summary of a pytest run for the CI job page: the counts, every test that did not pass, the slowest
tests and the coverage.

Usage: python scripts/ci/junit_summary.py <junit.xml> <coverage.xml>          (standard library only)
"""

import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def name(case: ET.Element) -> str:
    return f"{case.get('classname', '')}::{case.get('name', '')}".replace("|", "\\|")


def first_line(node: ET.Element, limit: int = 300) -> str:
    return ((node.get("message") or node.text or "").strip().split("\n")[0][:limit]).replace("|", "\\|")


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    junit, coverage = map(Path, sys.argv[1:])
    if not junit.is_file():
        print("### Tests\n\nNo report: the tests did not run to the end.")
        return
    cases = list(ET.parse(junit).getroot().iter("testcase"))
    outcome = {
        tag: [(c, c.find(tag)) for c in cases if c.find(tag) is not None] for tag in ("failure", "error", "skipped")
    }
    passed = sum(all(c.find(tag) is None for tag in outcome) for c in cases)
    seconds = [float(c.get("time") or 0) for c in cases]
    print("### Tests\n\n| passed | failed | errors | skipped | time |\n|---:|---:|---:|---:|---:|")
    counts = " | ".join(str(len(found)) for found in outcome.values())
    print(f"| {passed} | {counts} | {sum(seconds):.0f} s |\n")
    for tag, found in outcome.items():
        for c, node in found:
            print(f"- {tag}: `{name(c)}`: {first_line(node)}")
    print("\n<details><summary>Slowest tests</summary>\n\n| test | seconds |\n|---|---:|")
    for s, c in sorted(zip(seconds, cases, strict=True), key=lambda x: -x[0])[:10]:
        print(f"| `{name(c)}` | {s:.1f} |")
    print("\n</details>\n")
    if coverage.is_file():
        root = ET.parse(coverage).getroot()
        lines, branches = (100 * float(root.get(x)) for x in ("line-rate", "branch-rate"))
        print(f"Coverage: {lines:.1f}% of lines, {branches:.1f}% of branches.")


if __name__ == "__main__":
    main()
