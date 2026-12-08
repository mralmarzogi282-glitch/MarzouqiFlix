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

    def test_download_progress_callback_reports_bytes_and_completion(self) -> None:
        class FakeResponse:
            headers = {'Content-Length': '6'}
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def raise_for_status(self): return None
            def iter_content(self, chunk_size=1024):
                yield b'ab'
                yield b'cd'
                yield b'ef'

        calls = []
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / 'file.bin'
            with patch.object(updater.requests, 'get', return_value=FakeResponse()):
                updater._download('https://release-assets.githubusercontent.com/file', destination,
                                  max_bytes=100, progress_callback=lambda d, t, s, r: calls.append((d, t, s, r)))
            self.assertEqual(destination.read_bytes(), b'abcdef')
        self.assertTrue(calls)
        self.assertEqual(calls[0][0:2], (0, 6))
        self.assertEqual(calls[-1][0:2], (6, 6))

    def test_download_verified_bundle_accepts_progress_callback_argument(self) -> None:
        release = {'assets': [
            {'name': updater.BUNDLE_NAME, 'url': 'https://github.com/test.zip', 'size': 3},
            {'name': updater.CHECKSUM_NAME, 'url': 'https://github.com/test.zip.sha256', 'size': 64},
        ], 'version': '1.0.0'}
        calls = []
        def fake_download(url, destination, *, max_bytes, progress_callback=None):
            if destination.name == updater.BUNDLE_NAME:
                destination.write_bytes(b'abc')
                if progress_callback:
                    progress_callback(3, 3, 1.0, 0)
            else:
                destination.write_text('invalid', encoding='utf-8')
        with tempfile.TemporaryDirectory(), patch.object(updater, '_download', side_effect=fake_download):
            with self.assertRaises(updater.UpdateError):
                updater.download_verified_bundle(release, progress_callback=lambda d, t, s, r: calls.append((d, t)))
        self.assertTrue(calls)

    def test_download_verified_bundle_cleans_work_directory_on_failure(self) -> None:
        release = {'assets': [
            {'name': updater.BUNDLE_NAME, 'url': 'https://github.com/test.zip', 'size': 3},
            {'name': updater.CHECKSUM_NAME, 'url': 'https://github.com/test.zip.sha256', 'size': 64},
        ], 'version': '1.0.0'}
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory) / 'MarzouqiFlix-update-cleanup'
            work.mkdir()
            def fake_download(url, destination, *, max_bytes, progress_callback=None):
                destination.write_bytes(b'invalid')
            with patch.object(updater.tempfile, 'mkdtemp', return_value=str(work)), \
                 patch.object(updater, '_download', side_effect=fake_download):
                with self.assertRaises(updater.UpdateError):
                    updater.download_verified_bundle(release)
            self.assertFalse(work.exists())

    def test_launch_staged_updater_failure_cleans_only_owned_temp_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            work = root / "MarzouqiFlix-update-owner"
            stage = root / "MarzouqiFlix-installer-owner"
            work.mkdir()
            stage.mkdir()
            outside = root / "keep-this-file.txt"
            outside.write_text("outside", encoding="utf-8")
            bundle = work / updater.BUNDLE_NAME
            self.make_bundle(bundle)

            with patch.object(updater.tempfile, "mkdtemp", return_value=str(stage)), \
                 patch.object(updater.subprocess, "Popen", side_effect=OSError("launch failed")):
                with self.assertRaises(OSError):
                    updater.launch_staged_updater(bundle, root / "install", 1234, "1.0.0.2")

            self.assertFalse(stage.exists())
            self.assertFalse(work.exists())
            self.assertTrue(outside.is_file())

    def test_launch_staged_updater_success_cleans_installer_stage_only(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            work = root / "MarzouqiFlix-update-owner"
            stage = root / "MarzouqiFlix-installer-owner"
            work.mkdir()
            stage.mkdir()
            outside = root / "keep-this-file.txt"
            outside.write_text("outside", encoding="utf-8")
            bundle = work / updater.BUNDLE_NAME
            self.make_bundle(bundle)

            with patch.object(updater.tempfile, "mkdtemp", return_value=str(stage)), \
                 patch.object(updater.subprocess, "Popen", return_value=object()) as popen:
                process = updater.launch_staged_updater(bundle, root / "install", 1234, "1.0.0.2")

            self.assertIsNotNone(process)
            popen.assert_called_once()
            self.assertTrue(stage.is_dir())
            self.assertTrue(work.is_dir())
            self.assertTrue(bundle.is_file())
            self.assertTrue(outside.is_file())

    def test_inventory_exposes_only_existing_previous_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / (updater.MAIN_EXE + '.previous')).write_bytes(b'old')
            (root / 'fake.bin.previous').write_bytes(b'not-rollback')
            inventory = updater.inventory_valid_previous_files(root)
            self.assertEqual([item['name'] for item in inventory], [updater.MAIN_EXE + '.previous'])

    def test_completion_marker_is_written_only_after_apply_succeeds(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            root.mkdir(exist_ok=True)
            bundle = root / 'release.zip'
            with patch.object(updater, 'apply_update') as apply, \
                 patch.object(updater.sys, 'argv', ['updater', '--install', '--archive', str(bundle),
                                                   '--target-dir', str(root), '--wait-pid', '0',
                                                   '--expected-version', '1.2.0']):
                apply.return_value = None
                self.assertEqual(updater._main(), 0)
            marker = root / 'logs' / 'update-completion.json'
            self.assertTrue(marker.is_file())
            self.assertEqual(updater.json.loads(marker.read_text(encoding='utf-8'))['status'], 'success')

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
