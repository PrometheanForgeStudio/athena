"""Runs every test_*.py against one installed Athena and fails if any failed.

uv run --with playwright==1.65.2 scripts/e2e/run_features.py --url http://localhost:80 --out e2e-out
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:80")
    ap.add_argument("--out", type=Path, default=Path("e2e-out"))
    args = ap.parse_args()
    failed = []
    for script in sorted(Path(__file__).parent.glob("test_*.py")):
        area = script.stem.removeprefix("test_")
        print(f"\n=== {area}", flush=True)
        cmd = [
            sys.executable,
            str(script),
            "--url",
            args.url,
            "--out",
            str(args.out / area),
        ]
        if subprocess.run(cmd, timeout=900).returncode:
            failed.append(area)
    print(
        f"\nfailed: {', '.join(failed)}" if failed else "\nevery feature script passed"
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
