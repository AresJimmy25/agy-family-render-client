#!/usr/bin/env python3
"""Offline unit tests for agy-family-render-client (zero network, zero GPU spend)."""

from __future__ import annotations

import gzip
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "skills" / "family-render-client" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import family_render_client as client  # noqa: E402
import job_schema  # noqa: E402


class TestClientHelpers(unittest.TestCase):
    def test_extract_drive_folder_id(self) -> None:
        url = "https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOpQrStUvWx?usp=sharing"
        self.assertEqual(client.extract_drive_folder_id(url), "1AbCdEfGhIjKlMnOpQrStUvWx")
        self.assertEqual(client.extract_drive_folder_id("1AbCdEfGhIjKlMnOpQrStUvWx"), "1AbCdEfGhIjKlMnOpQrStUvWx")
        with self.assertRaises(client.ClientError):
            client.extract_drive_folder_id("not a valid url")

    def test_detect_blend_header_version_plain_v4_v5_and_gzip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            b4 = d / "v4.blend"
            b4.write_bytes(b"BLENDER-v405REND...")
            self.assertEqual(client.detect_blend_header_version(b4), "4.5")

            b5 = d / "v5.blend"
            b5.write_bytes(b"BLENDER17-01v0503REND...")
            self.assertEqual(client.detect_blend_header_version(b5), "5.3")

            bgz = d / "compressed.blend"
            with gzip.open(bgz, "wb") as gf:
                gf.write(b"BLENDER-v402REND...")
            self.assertEqual(client.detect_blend_header_version(bgz), "4.2")

    def test_copy_source_filters_blend_backups(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "proj"
            src.mkdir()
            (src / "scene.blend").write_bytes(b"BLENDER-v503")
            (src / "scene.blend1").write_bytes(b"BACKUP")
            (src / ".DS_Store").write_bytes(b"MAC")
            (src / "tex.png").write_bytes(b"PNG")

            staged = root / "staged"
            client.copy_source_to_staging(src, staged)
            self.assertTrue((staged / "scene.blend").exists())
            self.assertTrue((staged / "tex.png").exists())
            self.assertFalse((staged / "scene.blend1").exists())
            self.assertFalse((staged / ".DS_Store").exists())


class TestClientWorkflows(unittest.TestCase):
    def _make_mock_hub(self, root: Path) -> Path:
        hub = root / "Family-Render-Hub"
        for sub in client.HUB_SUBFOLDERS.values():
            (hub / sub).mkdir(parents=True, exist_ok=True)
        return hub

    def test_local_sync_setup_submit_and_fetch_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            hub = self._make_mock_hub(root)
            cfg_path = root / "client_config.json"
            staging = root / "staging"

            # 1. Setup local_sync Hub
            rc_setup = client.main(
                ["--config", str(cfg_path), "setup-local", str(hub), "--member-name", "弟弟"]
            )
            self.assertEqual(rc_setup, 0)

            # 2. Create source .blend (mock no local blender so header parser handles version 4.5)
            src_blend = root / "客厅夜景.blend"
            src_blend.write_bytes(b"BLENDER-v405DATA")

            with mock.patch.object(client, "find_local_blender", return_value=None):
                rc_sub = client.main(
                    [
                        "--config",
                        str(cfg_path),
                        "--staging-root",
                        str(staging),
                        "submit",
                        str(src_blend),
                        "--job-name",
                        "客厅夜景_v1",
                        "--mode",
                        "animation",
                        "--frames",
                        "1-60",
                        "--resolution",
                        "1920x1080",
                    ]
                )
            self.assertEqual(rc_sub, 0)

            # Verify zip landed cleanly in 01_inbox with valid job.json & original untouched
            inbox_zips = list((hub / "01_inbox").glob("客厅夜景_v1_*.zip"))
            self.assertEqual(len(inbox_zips), 1)
            with zipfile.ZipFile(inbox_zips[0], "r") as zf:
                names = set(zf.namelist())
                self.assertIn("job.json", names)
                self.assertIn("客厅夜景.blend", names)
                job_data = json.loads(zf.read("job.json").decode("utf-8"))
                self.assertEqual(job_data["blender_version"], "4.5")
                self.assertEqual(job_data["submitted_by"], "弟弟")
                self.assertEqual(job_data["frames"], "1-60")
                self.assertEqual(job_data["resolution"], [1920, 1080])
                # Verify compatibility with strict host schema
                job_schema.normalize_job(job_data)

            # 3. Simulate host placing finished outputs in 02_output -> member fetches latest
            done_folder = hub / "02_output" / "客厅夜景_v1_final_20261220_1900"
            done_folder.mkdir()
            (done_folder / "客厅夜景_v1_preview.mp4").write_bytes(b"MP4")
            (done_folder / "客厅夜景_v1_frames.zip").write_bytes(b"ZIP")

            dest_dir = root / "downloads"
            rc_fetch = client.main(
                ["--config", str(cfg_path), "fetch", "latest", "--dest", str(dest_dir)]
            )
            self.assertEqual(rc_fetch, 0)
            self.assertTrue((dest_dir / done_folder.name / "客厅夜景_v1_preview.mp4").exists())
            self.assertTrue((dest_dir / done_folder.name / "客厅夜景_v1_frames.zip").exists())

    def test_submit_blocks_when_missing_camera_or_textures(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            hub = self._make_mock_hub(root)
            cfg_path = root / "client_config.json"
            client.main(["--config", str(cfg_path), "setup-local", str(hub)])
            src_blend = root / "broken.blend"
            src_blend.write_bytes(b"BLENDER-v503")

            bad_preflight = {
                "probed_with_blender": True,
                "blender_version_major_minor": "5.3",
                "has_camera": False,
                "missing_on_disk": [{"kind": "image", "name": "wood.png", "filepath": "//wood.png"}],
                "auto_packed_in_copy": False,
            }
            with mock.patch.object(client, "probe_and_pack_blend_copy", return_value=bad_preflight):
                rc = client.main(
                    [
                        "--config",
                        str(cfg_path),
                        "--staging-root",
                        str(root / "staging"),
                        "submit",
                        str(src_blend),
                    ]
                )
            self.assertEqual(rc, 2)
            # Confirm nothing was uploaded to 01_inbox
            self.assertEqual(list((hub / "01_inbox").glob("*.zip")), [])

    def test_gdrive_backend_setup_submit_and_fetch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_path = root / "client_config.json"
            src_blend = root / "hero.blend"
            src_blend.write_bytes(b"BLENDER-v503")
            calls = []

            def fake_gdrive(args, *, json_output=False, retries=3, retry_delay=4.0):
                calls.append(list(args))
                if args[:2] == ["readonly", "ls"] and args[2] == "ROOT_FOLDER_ID_12345":
                    return (
                        0,
                        json.dumps(
                            [
                                {"id": "INBOX_ID_1", "name": "01_inbox"},
                                {"id": "OUT_ID_2", "name": "02_output"},
                            ]
                        ),
                        "",
                    )
                if args[:2] == ["mutate", "upload"]:
                    return 0, json.dumps({"id": "UPLOADED_ZIP_99"}), ""
                if args[:2] == ["readonly", "ls"] and args[2] == "OUT_ID_2":
                    return (
                        0,
                        json.dumps(
                            [
                                {
                                    "id": "DONE_DIR_77",
                                    "name": "hero_final_20261220_1910",
                                    "mimeType": "application/vnd.google-apps.folder",
                                }
                            ]
                        ),
                        "",
                    )
                if args[:2] == ["readonly", "ls"] and args[2] == "DONE_DIR_77":
                    return 0, json.dumps([{"id": "PNG_1", "name": "frame_00001.png"}]), ""
                if args[:2] == ["readonly", "download"]:
                    out_p = Path(args[args.index("--out") + 1])
                    out_p.parent.mkdir(parents=True, exist_ok=True)
                    out_p.write_bytes(b"PNG_OK")
                    return 0, "", ""
                return 0, "[]", ""

            with mock.patch.object(client, "run_gdrive", side_effect=fake_gdrive), mock.patch.object(
                client, "find_local_blender", return_value=None
            ):
                rc1 = client.main(
                    [
                        "--config",
                        str(cfg_path),
                        "setup-drive",
                        "https://drive.google.com/drive/folders/ROOT_FOLDER_ID_12345?usp=sharing",
                        "--member-name",
                        "妹妹",
                    ]
                )
                self.assertEqual(rc1, 0)

                rc2 = client.main(
                    [
                        "--config",
                        str(cfg_path),
                        "--staging-root",
                        str(root / "staging"),
                        "submit",
                        str(src_blend),
                        "--mode",
                        "still",
                    ]
                )
                self.assertEqual(rc2, 0)
                self.assertTrue(any(c[:2] == ["mutate", "upload"] and "INBOX_ID_1" in c for c in calls))

                dest = root / "fetched"
                rc3 = client.main(["--config", str(cfg_path), "fetch", "latest", "--dest", str(dest)])
                self.assertEqual(rc3, 0)
                self.assertTrue((dest / "hero_final_20261220_1910" / "frame_00001.png").exists())


class TestGlobalInstaller(unittest.TestCase):
    def test_install_check_and_uninstall(self) -> None:
        if str(REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(REPO_ROOT))
        import install as client_installer

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / ".gemini" / "config" / "skills"
            self.assertEqual(client_installer.main(["--target-root", str(root), "--check"]), 1)
            self.assertEqual(client_installer.main(["--target-root", str(root)]), 0)
            self.assertEqual(client_installer.main(["--target-root", str(root), "--check"]), 0)
            self.assertTrue((root / "family-render-client" / "SKILL.md").is_file())
            self.assertEqual(client_installer.main(["--target-root", str(root), "--uninstall"]), 0)
            self.assertEqual(client_installer.main(["--target-root", str(root), "--check"]), 1)


if __name__ == "__main__":
    unittest.main()
