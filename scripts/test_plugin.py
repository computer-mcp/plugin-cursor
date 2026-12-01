"""Build the Cursor archive and run the local plugin suite against it."""

import argparse
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output_directory", type=Path)
    args = parser.parse_args()
    output = args.output_directory.resolve()
    python = [sys.executable, "-B"]
    receipt = subprocess.check_output(
        [*python, str(ROOT / "scripts/build_package.py"), str(output)], cwd=ROOT)
    environment = dict(os.environ, CURSOR_TEST_ARCHIVE=str(output / "cursor.zip"))
    subprocess.run(
        [*python, "-m", "unittest", "discover", "-s", "tests", "-p", "test_*.py"],
        cwd=ROOT, env=environment, check=True)
    sys.stdout.buffer.write(receipt)


if __name__ == "__main__":
    main()
