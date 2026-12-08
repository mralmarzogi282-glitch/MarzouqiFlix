"""Create a minimal Windows release ZIP and SHA-256 sidecar."""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import struct
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
APP_FILES = ("MarzouqiFlix.exe", "MarzouqiFlix_Updater.exe", "VERSION.txt")
LEGACY_BUNDLE_NAME = "MarzouqiFlix-Windows-x64.zip"
LICENSE_SOURCES = {
    "LICENSE-FFmpeg-LGPL.txt": ROOT / "tools/ffmpeg/LICENSE.txt",
    "LICENSE-OpenH264-BSD.txt": ROOT / "tools/ffmpeg/licenses/LICENSE-OpenH264-BSD.txt",
    "THIRD-PARTY-NOTICES.txt": ROOT / "tools/ffmpeg/THIRD-PARTY-NOTICES.txt",
}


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


def sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--dist-dir", type=Path, required=True)
    args = parser.parse_args()
    version = args.version.strip().removeprefix("v")
    if not re.fullmatch(r"\d+\.\d+\.\d+(\.\d+)?", version):
        raise SystemExit("Version must use stable MAJOR.MINOR.PATCH[.REVISION] format.")

    dist = args.dist_dir.resolve()
    if not dist.is_dir():
        raise SystemExit(f"Distribution directory does not exist: {dist}")
    for name in APP_FILES[:2]:
        executable = dist / name
        if not executable.is_file():
            raise SystemExit(f"Missing build output: {executable}")
        if not is_x64_pe(executable):
            raise SystemExit(f"{name} is not a valid x64 Windows executable; refusing to package it.")

    version_file = dist / "VERSION.txt"
    if version_file.exists():
        if version_file.read_text(encoding="utf-8-sig").strip().removeprefix("v") != version:
            raise SystemExit(f"Refusing to overwrite mismatched version file: {version_file}")
    else:
        version_file.write_text(version + "\n", encoding="utf-8")

    for output_name, source in LICENSE_SOURCES.items():
        if not source.is_file():
            raise SystemExit(f"Required third-party notice is missing: {source}")
        destination = dist / output_name
        if destination.exists():
            raise SystemExit(f"Refusing to overwrite existing package input: {destination}")
        destination.write_bytes(source.read_bytes())

    packages = [
        (dist / f"MarzouqiFlix_GOLD_v{version}.zip", APP_FILES + tuple(LICENSE_SOURCES)),
        (dist / LEGACY_BUNDLE_NAME, APP_FILES),
    ]
    for archive, _members in packages:
        sidecar = dist / (archive.name + ".sha256")
        if archive.exists() or sidecar.exists():
            raise SystemExit(f"Refusing to overwrite an existing release archive or checksum: {archive}")

    temporary: list[tuple[Path, Path, Path, str]] = []
    try:
        for archive, members in packages:
            fd, temp_name = tempfile.mkstemp(prefix=".marzouqiflix-package-", suffix=".zip", dir=dist)
            os.close(fd)
            temp_archive = Path(temp_name)
            temp_sidecar = temp_archive.with_suffix(temp_archive.suffix + ".sha256")
            with zipfile.ZipFile(temp_archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as output:
                for name in members:
                    output.write(dist / name, arcname=name)
            with zipfile.ZipFile(temp_archive, "r") as check:
                if check.testzip() is not None:
                    raise SystemExit(f"ZIP integrity check failed: {archive.name}")
                if set(check.namelist()) != set(members):
                    raise SystemExit(f"ZIP contents differ from the allowlist: {archive.name}")
            digest = sha256(temp_archive)
            temp_sidecar.write_text(f"{digest}  {archive.name}\n", encoding="ascii")
            temporary.append((temp_archive, temp_sidecar, archive, digest))

        for temp_archive, temp_sidecar, archive, _digest in temporary:
            os.replace(temp_archive, archive)
            os.replace(temp_sidecar, dist / (archive.name + ".sha256"))
    finally:
        for temp_archive, temp_sidecar, _archive, _digest in temporary:
            temp_archive.unlink(missing_ok=True)
            temp_sidecar.unlink(missing_ok=True)

    for archive, _members in packages:
        print(f"Created {archive}")
        print(f"Size: {archive.stat().st_size} bytes")
        print(f"SHA-256: {sha256(archive)}")
        print(f"Sidecar: {archive}.sha256")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
