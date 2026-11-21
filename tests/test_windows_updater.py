from __future__ import annotations

import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import windows_updater as updater


class WindowsUpdaterTests(unittest.TestCase):
    def make_bundle(self, path: Path, *, extra: dict[str, bytes] | None = None, version: str = "1.0.0.2") -> None:
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(updater.MAIN_EXE, b"new-manager-binary")
            archive.writestr(updater.UPDATER_EXE, b"new-updater-binary")
            archive.writestr(updater.VERSION_FILE, version + "\n")
            for name, content in (extra or {}).items():
                archive.writestr(name, content)

    def test_semver_comparison(self) -> None:
        self.assertTrue(updater.is_newer_version("1.2.0", "1.1.9"))
        self.assertTrue(updater.is_newer_version("1.0.0.2", "1.0.0.1"))
        self.assertTrue(updater.is_newer_version("1.0.0.2", "1.0.0"))
        self.assertFalse(updater.is_newer_version("1.0.0", "1.0.0"))

    def test_exact_release_bundle_is_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            bundle = Path(directory) / "release.zip"
            self.make_bundle(bundle)
            names = {item.filename for item in updater._validate_bundle(bundle) if not item.is_dir()}
            self.assertEqual(names, updater.ALLOWED_BUNDLE_FILES)

    def test_legacy_release_without_supported_checksum_is_not_eligible(self) -> None:
        legacy = {"assets": [{"name": "MarzouqiFlix-v1.0.1.zip"}]}
        supported = {"assets": [
            {"name": updater.BUNDLE_NAME},
            {"name": updater.CHECKSUM_NAME},
        ]}
        self.assertFalse(updater.release_has_bundle(legacy))
        self.assertTrue(updater.release_has_bundle(supported))

    def test_bundle_with_user_data_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            bundle = Path(directory) / "release.zip"
            self.make_bundle(bundle, extra={"data/settings.json": b"must-not-overwrite"})
            with self.assertRaises(updater.UpdateError):
                updater._validate_bundle(bundle)

    def test_bundle_version_must_match_expected_release(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "install"
            root.mkdir()
            (root / updater.MAIN_EXE).write_bytes(b"old-manager")
            (root / updater.UPDATER_EXE).write_bytes(b"old-updater")
            (root / updater.VERSION_FILE).write_text("1.0.0\n", encoding="utf-8")
            bundle = Path(directory) / "release.zip"
            self.make_bundle(bundle, version="1.1.0")
            with self.assertRaises(updater.UpdateError):
                updater.apply_update(bundle, root, wait_pid=0, expected_version="1.2.0")
            self.assertEqual((root / updater.MAIN_EXE).read_bytes(), b"old-manager")
            self.assertEqual((root / updater.UPDATER_EXE).read_bytes(), b"old-updater")
            self.assertEqual((root / updater.VERSION_FILE).read_text(encoding="utf-8").strip(), "1.0.0")

    def test_update_replaces_binaries_but_preserves_user_state(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "install"
            root.mkdir()
            for name in (updater.MAIN_EXE, updater.UPDATER_EXE):
                (root / name).write_bytes(b"old-version")
            (root / updater.VERSION_FILE).write_text("1.0.0\n", encoding="utf-8")
            persistent = {
                ".env": b"API_KEY=do-not-touch",
                "config/user.json": b"{\"theme\": \"dark\"}",
                "data/settings.json": b"{\"personal\": true}",
                "data/library.db": b"database-bytes",
                "media/keep.mp4": b"media-bytes",
                "posters/keep.png": b"poster-bytes",
                "logs/app.log": b"log-bytes",
            }
            for relative, content in persistent.items():
                target = root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
            bundle = Path(directory) / "release.zip"
            self.make_bundle(bundle, version="1.0.0.2")
            with patch.object(updater.subprocess, "Popen"):
                updater.apply_update(bundle, root, wait_pid=0)
            self.assertEqual((root / updater.MAIN_EXE).read_bytes(), b"new-manager-binary")
            self.assertEqual((root / updater.UPDATER_EXE).read_bytes(), b"new-updater-binary")
            self.assertEqual((root / updater.VERSION_FILE).read_text(encoding="utf-8").strip(), "1.0.0.2")
            for relative, content in persistent.items():
                self.assertEqual((root / relative).read_bytes(), content)


if __name__ == "__main__":
    unittest.main()
