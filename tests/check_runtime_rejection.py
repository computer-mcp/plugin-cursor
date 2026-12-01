"""Run under an unsupported interpreter to verify early, side-effect-free refusal."""
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile


def check():
    if sys.version_info >= (3, 13):
        raise AssertionError('This check must run on Python older than 3.13')
    root = Path(__file__).resolve().parent.parent
    with tempfile.TemporaryDirectory() as directory:
        subprocess.run(
            [sys.executable, '-B', str(root / 'scripts/build_package.py'), directory],
            stdout=subprocess.DEVNULL, check=True, timeout=5)
        with zipfile.ZipFile(Path(directory) / 'cursor.zip') as archive:
            entrypoint = archive.extract('bin/cursor-mcp-adapter', directory)
        marker = Path(directory) / 'vendor-started'
        vendor = Path(directory) / 'vendor'
        vendor.write_text('#!/bin/sh\n: > "' + str(marker) + '"\n')
        vendor.chmod(0o755)
        result = subprocess.run([sys.executable, entrypoint, '--executable', str(vendor)],
                                input=b'', capture_output=True, timeout=5, cwd=directory)
        assert result.returncode != 0
        assert b'Python 3.13+' in result.stderr, result.stderr
        assert not result.stdout
        assert not marker.exists()
    print('Unsupported Python refused before native execution')


if __name__ == '__main__':
    check()
