"""Keep ``run.bat``'s venv (``.runtime\\venv``) up to date.

``run.bat`` runs this with the venv's own Python after creating the venv with uv. It installs
``requirements.txt`` whenever it changed since the last install, and does nothing otherwise, so
later starts are immediate. After installing it asks Windows about
every compiled file: Smart App Control (or a company's Application Control policy) may refuse
files it does not know, so a package with a pure-Python version is switched to it, and what
stays blocked is listed at every start. Standard library only: it runs before anything is
installed.
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Files whose change means the packages must be installed again (relative to the repo root)
INPUTS = ("requirements.txt",)
# Written into the venv after a successful install
STAMP_NAME = ".run_bat_installed"
# The Visual C++ runtime DLL that LSL's lsl.dll (pylsl, mne_lsl) needs. uv's Python brings
# vcruntime140*.dll but not this one, and a fresh Windows may not have it: then every Python
# process without Qt (e.g. the Muse stream) fails to import pylsl. PyQt6 ships it.
MSVCP = "msvcp140.dll"
QT_BIN = ("Lib", "site-packages", "PyQt6", "Qt6", "bin")
# run.bat's own Python (uv's), the only one this changes
RUNTIME_DIR = ".runtime"
# "An Application Control policy has blocked this file" (ERROR_SYSTEM_INTEGRITY_POLICY_VIOLATION)
APPLICATION_CONTROL_BLOCKED = 4551
DONT_RESOLVE_DLL_REFERENCES = 0x1
# Without these, Windows shows a "Bad Image" message box for each file it refuses
SEM_FAILCRITICALERRORS = 0x0001
SEM_NOOPENFILEERRORBOX = 0x8000
# Part of the stamp, so a venv installed before the check gets it once
CHECK_VERSION = "application-control-1"
# Compiled files Windows refuses, written by the check (relative to site-packages)
BLOCKED_NAME = ".run_bat_blocked"
BLOCKED_SUFFIX = ".blocked"


def install_stamp(root: Path) -> str:
    """Return a hash of everything that decides which packages the venv needs."""
    digest = hashlib.sha256(CHECK_VERSION.encode())
    for name in INPUTS:
        path = root / name
        digest.update(name.encode())
        digest.update(path.read_bytes() if path.is_file() else b"<missing>")
    return digest.hexdigest()


def needs_install(venv: Path, stamp: str) -> bool:
    """Return whether the venv was not yet installed with these inputs."""
    try:
        return (venv / STAMP_NAME).read_text(encoding="utf-8").strip() != stamp
    except OSError:
        return True


def install_commands(uv: str, python: str) -> list[list[str]]:
    """Return the uv commands that install the app's packages into ``python``'s venv."""
    return [[uv, "pip", "install", "--python", python, "-r", "requirements.txt"]]


def provide_msvcp(root: Path, base: Path, venv: Path) -> bool:
    """Copy PyQt6's msvcp140.dll next to run.bat's python.exe (``base``) if it is not there.

    Windows looks for a DLL in the program's folder first, so every Python process of the
    app finds it. Only a Python inside ``root``'s ``.runtime`` is changed. Returns whether
    it copied.
    """
    target = base / MSVCP
    source = venv.joinpath(*QT_BIN, MSVCP)
    inside = (root / RUNTIME_DIR).resolve() in base.resolve().parents
    if not inside or target.exists() or not source.is_file():
        return False
    shutil.copy2(source, target)
    return True


def is_blocked(path: Path) -> bool:
    """Whether Windows' Application Control refuses this compiled file.

    The file is mapped like a DLL without running any of it (its own code and its
    dependencies are not loaded); Application Control decides at that point.
    """
    if sys.platform != "win32":
        return False
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LoadLibraryExW.restype = ctypes.c_void_p
    kernel32.LoadLibraryExW.argtypes = (ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_uint32)
    kernel32.FreeLibrary.argtypes = (ctypes.c_void_p,)
    handle = kernel32.LoadLibraryExW(str(path), None, DONT_RESOLVE_DLL_REFERENCES)
    if handle:
        kernel32.FreeLibrary(handle)
        return False
    return ctypes.get_last_error() == APPLICATION_CONTROL_BLOCKED


@contextlib.contextmanager
def no_error_dialogs():
    """Windows reports a refused file only as an error, not also in a message box (this thread)."""
    if sys.platform != "win32":
        yield
        return
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.SetThreadErrorMode.argtypes = (ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32))
    previous = ctypes.c_uint32()
    kernel32.SetThreadErrorMode(SEM_FAILCRITICALERRORS | SEM_NOOPENFILEERRORBOX, ctypes.byref(previous))
    try:
        yield
    finally:
        kernel32.SetThreadErrorMode(previous.value, None)


def blocked_files(site_packages: Path, check=is_blocked) -> list[Path]:
    """The compiled files (.pyd, .dll) under ``site_packages`` that Windows refuses."""
    files = sorted({*site_packages.rglob("*.pyd"), *site_packages.rglob("*.dll")})
    with no_error_dialogs():
        return [path for path in files if check(path)]


def _has_source(pyd: Path) -> bool:
    return pyd.with_name(pyd.name.split(".")[0] + ".py").is_file()


def use_pure_python(site_packages: Path, blocked: list[Path]) -> tuple[list[str], list[Path]]:
    """Switch packages with blocked modules to their pure-Python version where they have one.

    Cython packages such as zeroconf ship each module's ``.py`` next to its ``.pyd``.
    Their compiled modules use each other, so all of a package's ``.pyd`` are put aside
    (renamed ``*.blocked``) and Python imports the ``.py``. Returns the packages switched
    and the files that stay blocked.
    """
    by_package: dict[str, list[Path]] = {}
    for path in blocked:
        by_package.setdefault(path.relative_to(site_packages).parts[0], []).append(path)
    switched, left = [], []
    for package, files in by_package.items():
        folder = site_packages / package
        compiled = sorted(folder.rglob("*.pyd")) if folder.is_dir() else []
        if compiled and all(path.suffix == ".pyd" for path in files) and all(map(_has_source, compiled)):
            for pyd in compiled:
                pyd.replace(pyd.with_name(pyd.name + BLOCKED_SUFFIX))  # also after a reinstall
            switched.append(package)
        else:
            left.extend(files)
    return switched, left


def check_application_control(venv: Path, check=is_blocked) -> None:
    """Find compiled files Windows refuses; use pure Python where possible, note the rest."""
    site_packages = venv / "Lib" / "site-packages"
    print("Checking the compiled modules with Windows' Application Control ...", flush=True)
    switched, left = use_pure_python(site_packages, blocked_files(site_packages, check))
    for package in switched:
        print(f"Windows blocks compiled parts of {package}: using its pure-Python version.")
    names = [path.relative_to(site_packages).as_posix() for path in left]
    (venv / BLOCKED_NAME).write_text("".join(f"{name}\n" for name in names), encoding="utf-8")


def warn_blocked(venv: Path) -> None:
    """Every start: list the compiled files Windows refuses (from the last check)."""
    try:
        names = (venv / BLOCKED_NAME).read_text(encoding="utf-8").split()
    except OSError:
        return
    if names:
        print("WARNING: Windows' Application Control (e.g. Smart App Control) blocks these files,")
        print("so the parts of the app that need them will fail:")
        for name in names:
            print(f"  {name}")
        print("Turn Smart App Control off (Windows Security > App & browser control), or ask your")
        print("IT department to allow this folder.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uv", required=True, help="path of uv.exe")
    parser.add_argument("--root", type=Path, default=ROOT, help="repository root")
    parser.add_argument(
        "--python", default=sys.executable, help="the venv's python (default: this one)"
    )
    parser.add_argument(
        "--base", type=Path, default=Path(sys.base_prefix), help="the venv's base Python folder"
    )
    args = parser.parse_args(argv)

    venv = Path(args.python).resolve().parent.parent
    stamp = install_stamp(args.root)
    if needs_install(venv, stamp):
        print("Installing packages (first start, or requirements changed) ...", flush=True)
        for command in install_commands(args.uv, args.python):
            returncode = subprocess.run(command, cwd=args.root).returncode
            if returncode != 0:
                print(f"Package installation failed (exit code {returncode}).", flush=True)
                return returncode
        check_application_control(venv)
        (venv / STAMP_NAME).write_text(stamp, encoding="utf-8")
    else:
        print("Packages are up to date.")
    warn_blocked(venv)
    if provide_msvcp(args.root, args.base, venv):
        print(f"Added the Visual C++ runtime ({MSVCP}) next to Python.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
