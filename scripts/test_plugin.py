"""Build and test the Cursor archive, including the provisioned Host smoke on macOS."""

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent


def host_smoke_command(python, archive):
    directory = os.environ.get("COMPUTER_MCP_TEST_HOST")
    if not directory:
        raise ValueError("Set COMPUTER_MCP_TEST_HOST to the provisioned macOS Host fixture.")
    verifier = Path(directory).resolve() / "verify-package.py"
    if not verifier.is_file():
        raise ValueError(f"Cannot find the provisioned Host verifier at {verifier}.")

    revision = (ROOT / ".github/computer-mcp-host.sha").read_text().strip()
    if not re.fullmatch(r"[0-9a-f]{40}", revision) or revision == "0" * 40:
        raise ValueError("The Host pin must be a full lowercase commit SHA.")

    fixtures = ROOT / "tests/Fixtures"
    return [
        *python, str(verifier), "--host-revision", revision, "--archive", str(archive),
        "--case", str(fixtures / "package-smoke.json"),
        "--bind", "cursor-agent", str(fixtures / "vendor.py"),
        "--bind", "python-runtime", str(Path(sys.executable).resolve()),
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output_directory", type=Path)
    parser.add_argument("--plugin-only", action="store_true",
                        help="run only the portable package and plugin tests")
    args = parser.parse_args()
    output = args.output_directory.resolve()
    archive = output / "cursor.zip"
    python = [sys.executable, "-B"]
    smoke = None
    if sys.platform == "darwin" and not args.plugin_only:
        try:
            smoke = host_smoke_command(python, archive)
        except (OSError, ValueError) as error:
            parser.error(str(error))

    receipt = subprocess.check_output(
        [*python, str(ROOT / "scripts/build_package.py"), str(output)], cwd=ROOT)
    environment = dict(os.environ, CURSOR_TEST_ARCHIVE=str(archive))
    subprocess.run(
        [*python, "-m", "unittest", "discover", "-s", "tests", "-p", "test_*.py"],
        cwd=ROOT, env=environment, check=True)
    if smoke is not None:
        subprocess.run(smoke, cwd=ROOT, stdout=sys.stderr, check=True)
    sys.stdout.buffer.write(receipt)


if __name__ == "__main__":
    main()
