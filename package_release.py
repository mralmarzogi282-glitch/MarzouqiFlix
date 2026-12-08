"""Create a minimal Windows release ZIP and SHA-256 sidecar."""
from __future__ import annotations

import argparse
import hashlib
import re
import struct
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIST = ROOT / "dist"
FILES = ("MarzouqiFlix.exe", "MarzouqiFlix_Updater.exe", "VERSION.txt")


def is_x64_pe(path: Path) -> bool:
    try:
        with path.open("rb") as executable:
            if executable.read(2) != b"MZ":
                return False
            executable.seek(0x3C)
            header_offset = struct.unpack("<I", executable.read(4))[0]
            executable.seek(header_offset)
            return executable.read(4) == b"PE\0\0" and struct.unpack("<H", executable.read(2))[0] == 0x8664
    except (OSError, struct.error):
        return False


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    version = args.version.strip().removeprefix("v")
    if not re.fullmatch(r"\d+\.\d+\.\d+(\.\d+)?", version):
        raise SystemExit("Version must use stable MAJOR.MINOR.PATCH[.REVISION] format.")
    for name in FILES[:2]:
        executable = DIST / name
        if not executable.is_file():
            raise SystemExit(f"Missing build output: {DIST / name}")
        if not is_x64_pe(executable):
            raise SystemExit(f"{name} is not a valid x64 Windows executable; refusing to publish an x64 ZIP.")
    (DIST / "VERSION.txt").write_text(version + "\n", encoding="utf-8")
    archive = DIST / f"MarzouqiFlix_GOLD_v{version}_Windows_x64.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as output:
        for name in FILES:
            output.write(DIST / name, arcname=name)
    hasher = hashlib.sha256()
    with archive.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    digest = hasher.hexdigest()
    (DIST / (archive.name + ".sha256")).write_text(f"{digest}  {archive.name}\n", encoding="ascii")
    print(f"Created {archive}")
    print(f"SHA-256: {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
