"""Run every test file and report once.

    python run_tests.py

Each file is also runnable on its own, which is usually what you want while
working on one part.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TESTS = sorted((ROOT / "tests").glob("test_*.py"))


def main() -> int:
    if not TESTS:
        print("no test files found")
        return 1

    results = []
    for path in TESTS:
        print(f"\n{'=' * 66}\n{path.name}\n{'=' * 66}", flush=True)
        proc = subprocess.run([sys.executable, str(path)], cwd=ROOT)
        results.append((path.name, proc.returncode == 0))

    print(f"\n{'=' * 66}")
    for name, ok in results:
        print(f"  {'pass' if ok else 'FAIL'}  {name}")

    failed = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} files passed")
    if failed:
        print(f"failing: {', '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
