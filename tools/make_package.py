"""Make a zip of the app to copy to another Windows PC that has no git.

Run on the development PC (``make_package.bat``). The zip, ``dist\\signal_recorder_<date>.zip``,
holds one folder ``signal_recorder\\`` with:

- the project's files as git sees them (tracked and new, not ignored), with local changes;
- the local setup: your configurations (``config/presets.local.json``) and ``local/experiments``;
- ``package_version.txt``: the commit it was made from (the session files' app version).

Not included: ``.venv``, ``.runtime``, recordings, logs. On the other PC: unzip, double-click
``run.bat`` (see README "On another Windows PC").
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Gitignored local files that go with the package
LOCAL_FILES = ("config/presets.local.json",)
LOCAL_DIRS = ("local/experiments",)
TOP_FOLDER = "signal_recorder"
VERSION_FILE = "package_version.txt"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=True, creationflags=NO_WINDOW
    ).stdout


def _listed(output: str) -> list[str]:
    return [path for path in output.split("\0") if path]


def package_files(root: Path) -> list[str]:
    """The files of the package, as paths relative to ``root`` with ``/``."""
    files = set(_listed(_git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")))
    files.update(name for name in LOCAL_FILES if (root / name).is_file())
    for folder in LOCAL_DIRS:
        for dirpath, _dirs, names in os.walk(root / folder):
            for name in names:
                files.add((Path(dirpath) / name).relative_to(root).as_posix())
    # Not deleted ones
    return sorted(path for path in files if (root / path).is_file())


def version(root: Path) -> str:
    try:
        return _git(root, "describe", "--always", "--dirty", "--abbrev=12").strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def write_package(root: Path, zip_path: Path) -> int:
    """Write the zip; return the number of files in it."""
    files = package_files(root)
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in files:
            archive.write(root / path, f"{TOP_FOLDER}/{path}")
        archive.writestr(f"{TOP_FOLDER}/{VERSION_FILE}", version(root) + "\n")
    return len(files) + 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=ROOT, help="repository root")
    parser.add_argument("--out", type=Path, default=None, help="the zip (default: dist\\signal_recorder_<date>.zip)")
    parser.add_argument("--open", action="store_true", help="show the zip in Explorer when done")
    args = parser.parse_args(argv)

    zip_path = args.out or args.root / "dist" / f"signal_recorder_{datetime.now():%Y%m%d_%H%M}.zip"
    print("Packing ...", flush=True)
    count = write_package(args.root, zip_path)
    size_mb = zip_path.stat().st_size / 1e6
    print(f"Made {zip_path} ({count} files, {size_mb:.0f} MB).")
    print("Copy it to the other PC, unzip it anywhere and double-click signal_recorder\\run.bat "
          "(the recorder) or run_viewer.bat (the viewer).")
    if args.open:
        subprocess.Popen(["explorer", "/select,", str(zip_path)])
    return 0


if __name__ == "__main__":
    sys.exit(main())
