"""Fail if a tracked file contains a high-confidence credential pattern.

Usage: python .github/scripts/scan_secrets.py

This complements GitHub secret scanning and push protection; it does not
replace them. Patterns are deliberately narrow (known token prefixes and key
headers) so the check has no false positives to triage.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

PATTERNS = {
    "PyPI API token": re.compile(rb"pypi-AgE[A-Za-z0-9_-]{20,}"),
    "GitHub token": re.compile(rb"gh[pousr]_[A-Za-z0-9]{30,}"),
    "GitHub fine-grained token": re.compile(rb"github_pat_[A-Za-z0-9_]{30,}"),
    "AWS access key id": re.compile(rb"AKIA[0-9A-Z]{16}"),
    "Private key": re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "Slack token": re.compile(rb"xox[abprs]-[A-Za-z0-9-]{10,}"),
}

# This file and check_dist.py define the patterns, so they are not scanned.
SELF = Path(__file__).resolve()
DIST_CHECK = SELF.parent / "check_dist.py"


def main() -> int:
    files = subprocess.run(["git", "ls-files", "-z"], check=True, capture_output=True).stdout.split(
        b"\0"
    )
    hits = 0
    for raw in files:
        if not raw:
            continue
        path = Path(raw.decode())
        if path.resolve() in (SELF, DIST_CHECK) or not path.is_file():
            continue
        data = path.read_bytes()
        for label, pattern in PATTERNS.items():
            for match in pattern.finditer(data):
                line = data.count(b"\n", 0, match.start()) + 1
                print(f"::error file={path},line={line}::{label} pattern")
                hits += 1
    print(f"scanned {len([f for f in files if f])} tracked files, {hits} hits")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
