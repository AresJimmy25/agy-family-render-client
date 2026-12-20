#!/usr/bin/env python3
"""Family Render Hub — Client / Family Member Submission CLI.

Designed for family members' local machines (macOS / Windows / Linux) and AI agents:
  1. One-time binding to the shared `Family-Render-Hub` folder via either:
     - Google Drive for Desktop synced folder (`setup-local` / `--auto-detect`) [Recommended]
     - Antigravity / `gdrive` CLI shared folder URL or ID (`setup-drive`)
  2. Non-destructive `.blend` pre-flight check & auto-pack (`prepare`):
     - Detects Blender version (local binary or `.blend` file header)
     - Runs headless Blender on a staging COPY to check active camera, frame range,
       samples, resolution, missing textures on disk, and auto-runs `Pack Resources`
       without ever modifying the member's original `.blend`.
  3. Generates protocol-v1 `job.json`, packs a clean `.zip`, uploads automatically to
     `Family-Render-Hub/01_inbox/`, and prints a copy-ready notification message for the host.
  4. Lists & downloads completed renders from `Family-Render-Hub/02_output/` (`outputs` / `fetch`).

Python 3.9+ stdlib-only.
"""

from __future__ import annotations

import argparse
import glob
import gzip
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from job_schema import (  # noqa: E402
    DEFAULT_BLENDER_VERSION,
    DEFAULT_RENDER_GPU,
    DEFAULT_SMOKE_GPU,
    JobValidationError,
    discover_blend_file,
    normalize_job,
    parse_frames_spec,
    sanitize_slug,
    validate_blender_version,
    validate_gpu,
)

DEFAULT_CLIENT_CONFIG = Path.home() / ".config" / "family-render-client" / "client_config.json"
DEFAULT_STAGING_ROOT = Path.home() / ".cache" / "family-render-client" / "staging"

HUB_SUBFOLDERS = {
    "guide": "00_使用指南与模板",
    "inbox": "01_inbox",
    "output": "02_output",
    "archive": "03_archive",
}

IGNORED_NAMES = {
    ".DS_Store",
    "Thumbs.db",
    "__MACOSX",
    ".keep",
    "请把待渲染的blend或zip文件上传到这里.txt",
    "渲染完成后的成品会自动出现在这里.txt",
    "已渲染完成的原始任务会自动归档到这里.txt",
}

_DRIVE_FOLDER_URL_RE = re.compile(r"/folders/([a-zA-Z0-9_-]{10,})")
_DRIVE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{10,}$")
_BLEND_CLASSIC_HDR_RE = re.compile(rb"^BLENDER[_-][vV](\d)(\d{2})")
_BLEND_V5_HDR_RE = re.compile(rb"^BLENDER\d{2}[-_]\d{2}[vV](\d{2})(\d{2})")
_BLENDER_VER_OUT_RE = re.compile(r"Blender\s+(\d+\.\d+)(?:\.(\d+))?")

_GDRIVE_QUOTA_PROJECT_ID: Optional[str] = None


class ClientError(RuntimeError):
    """Raised on operational errors in the family render client."""


def run_cmd(
    cmd: Sequence[str],
    *,
    capture: bool = True,
    check: bool = True,
) -> subprocess.CompletedProcess:
    """Wrapper around subprocess.run (mockable in unit tests)."""
    return subprocess.run(list(cmd), capture_output=capture, text=True, check=check)


def run_gdrive(
    args: Sequence[str],
    *,
    json_output: bool = False,
    retries: int = 3,
    retry_delay: float = 4.0,
) -> Tuple[int, str, str]:
    """Run bare `gdrive` CLI with transient rate-limit retries."""
    cmd = ["gdrive"] + list(args)
    if _GDRIVE_QUOTA_PROJECT_ID and "--quota_project_id" not in cmd:
        cmd.extend(["--quota_project_id", _GDRIVE_QUOTA_PROJECT_ID])
    if json_output and "--json" not in cmd:
        cmd.append("--json")

    last_rc, last_out, last_err = 1, "", ""
    for attempt in range(1, retries + 1):
        proc = run_cmd(cmd, capture=True, check=False)
        last_rc, last_out, last_err = proc.returncode, proc.stdout, proc.stderr
        if proc.returncode == 0:
            return proc.returncode, proc.stdout, proc.stderr
        combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
        if "RATE_LIMIT_EXCEEDED" in combined or "rateLimitExceeded" in combined:
            if attempt < retries:
                time.sleep(retry_delay * attempt)
                continue
        break
    return last_rc, last_out, last_err


def load_client_config(config_path: Path = DEFAULT_CLIENT_CONFIG) -> Dict[str, Any]:
    if not config_path.exists():
        return {}
    return json.loads(config_path.read_text(encoding="utf-8"))


def save_client_config(cfg: Dict[str, Any], config_path: Path = DEFAULT_CLIENT_CONFIG) -> None:
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def extract_drive_folder_id(url_or_id: str) -> str:
    """Extract Google Drive folder ID from a share URL or validate a raw folder ID."""
    text = (url_or_id or "").strip()
    m = _DRIVE_FOLDER_URL_RE.search(text)
    if m:
        return m.group(1)
    if _DRIVE_ID_RE.match(text):
        return text
    raise ClientError(
        "Could not extract a Google Drive folder ID from {!r}. "
        "Pass a link like https://drive.google.com/drive/folders/<ID> or the raw ID.".format(url_or_id)
    )


def autodetect_sync_hub(root_name: str = "Family-Render-Hub") -> Optional[Path]:
    """Scan common macOS / Windows Google Drive Desktop mount locations for Family-Render-Hub."""
    candidates: List[Path] = []
    home = Path.home()

    # macOS Google Drive for Desktop
    cloud_storage = home / "Library" / "CloudStorage"
    if cloud_storage.is_dir():
        for drive_root in sorted(cloud_storage.glob("GoogleDrive-*")):
            for sub in (
                drive_root / "My Drive" / root_name,
                drive_root / "我的云端硬盘" / root_name,
                drive_root / "Shared with me" / root_name,
                drive_root / "与我共享" / root_name,
                drive_root / root_name,
            ):
                candidates.append(sub)

    # Windows Google Drive for Desktop (common G:/H:/I: virtual drive letters)
    if platform.system().lower().startswith("win"):
        for letter in ("G", "H", "I", "D", "E"):
            for sub_name in ("My Drive", "我的云端硬盘", "Shared with me", "与我共享"):
                candidates.append(Path("{}:\\{}\\{}".format(letter, sub_name, root_name)))

    for cand in candidates:
        if cand.is_dir() and (cand / HUB_SUBFOLDERS["inbox"]).is_dir():
            return cand
    return None


def find_local_blender() -> Optional[str]:
    """Locate local Blender binary across macOS, Windows, and Linux."""
    in_path = shutil.which("blender")
    if in_path:
        return in_path

    system = platform.system().lower()
    if system == "darwin":
        mac_candidates = sorted(glob.glob("/Applications/Blender*.app/Contents/MacOS/Blender"), reverse=True)
        for c in mac_candidates:
            if Path(c).is_file():
                return c
    elif system.startswith("win"):
        win_candidates = sorted(
            glob.glob(r"C:\Program Files\Blender Foundation\Blender *\blender.exe"),
            reverse=True,
        )
        for c in win_candidates:
            if Path(c).is_file():
                return c
    return None


def detect_blend_header_version(blend_path: Path) -> Optional[str]:
    """Read Blender major.minor version directly from a .blend binary header (plain or gzip)."""
    try:
        with blend_path.open("rb") as f:
            magic = f.read(2)
            f.seek(0)
            if magic == b"\x1f\x8b":
                with gzip.open(blend_path, "rb") as gf:
                    header = gf.read(64)
            else:
                header = f.read(64)
    except OSError:
        return None

    m5 = _BLEND_V5_HDR_RE.match(header)
    if m5:
        return "{}.{}".format(int(m5.group(1)), int(m5.group(2)))
    m_old = _BLEND_CLASSIC_HDR_RE.match(header)
    if m_old:
        return "{}.{}".format(int(m_old.group(1)), int(m_old.group(2)))
    return None


def _build_bpy_preflight_pack_script() -> str:
    """Headless Blender script run ONLY on a temporary staging copy to audit & pack textures."""
    return r'''
import json
import os
import sys
import bpy

def main():
    argv = sys.argv
    idx = argv.index("--")
    out_report_path = argv[idx + 1]
    should_pack = (argv[idx + 2] == "1")

    scene = bpy.context.scene

    # Audit before packing
    unpacked_existing = []
    missing_on_disk = []
    external_caches = []
    external_libraries = []
    packed_before = 0

    for img in bpy.data.images:
        if img.source not in ("FILE", "SEQUENCE", "MOVIE"):
            continue
        if img.packed_file is not None:
            packed_before += 1
            continue
        abs_p = bpy.path.abspath(img.filepath)
        if abs_p and os.path.exists(abs_p):
            unpacked_existing.append({"name": img.name, "filepath": img.filepath})
        else:
            missing_on_disk.append({"kind": "image", "name": img.name, "filepath": img.filepath})

    for snd in bpy.data.sounds:
        if snd.packed_file is not None:
            continue
        abs_p = bpy.path.abspath(snd.filepath)
        if not abs_p or not os.path.exists(abs_p):
            missing_on_disk.append({"kind": "sound", "name": snd.name, "filepath": snd.filepath})

    for lib in bpy.data.libraries:
        abs_p = bpy.path.abspath(lib.filepath)
        external_libraries.append({
            "name": lib.name,
            "filepath": lib.filepath,
            "exists": bool(abs_p and os.path.exists(abs_p)),
        })

    for cf in bpy.data.cache_files:
        abs_p = bpy.path.abspath(cf.filepath)
        external_caches.append({
            "name": cf.name,
            "filepath": cf.filepath,
            "exists": bool(abs_p and os.path.exists(abs_p)),
        })

    packed_now = False
    pack_warning = None
    if should_pack and unpacked_existing:
        try:
            bpy.ops.file.pack_all()
            bpy.ops.wm.save_mainfile()
            packed_now = True
        except Exception as exc:
            pack_warning = str(exc)

    ver_tuple = bpy.app.version
    fps = float(scene.render.fps) / max(1.0, float(scene.render.fps_base))
    report = {
        "blender_version_full": "{}.{}.{}".format(ver_tuple[0], ver_tuple[1], ver_tuple[2]),
        "blender_version_major_minor": "{}.{}".format(ver_tuple[0], ver_tuple[1]),
        "scene_name": scene.name,
        "has_camera": scene.camera is not None,
        "camera_name": scene.camera.name if scene.camera else None,
        "engine": scene.render.engine,
        "frame_start": int(scene.frame_start),
        "frame_end": int(scene.frame_end),
        "frame_step": int(scene.frame_step),
        "frame_current": int(scene.frame_current),
        "frame_count": len(range(int(scene.frame_start), int(scene.frame_end) + 1, max(1, int(scene.frame_step)))),
        "fps": round(fps, 3),
        "resolution": [
            int(scene.render.resolution_x * scene.render.resolution_percentage / 100),
            int(scene.render.resolution_y * scene.render.resolution_percentage / 100),
        ],
        "samples": int(scene.cycles.samples) if hasattr(scene, "cycles") else None,
        "file_format": scene.render.image_settings.file_format,
        "packed_images_before": packed_before,
        "unpacked_local_images_found": len(unpacked_existing),
        "auto_packed_in_copy": packed_now,
        "pack_warning": pack_warning,
        "missing_on_disk": missing_on_disk,
        "external_libraries": external_libraries,
        "external_caches": external_caches,
    }
    with open(out_report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

if __name__ == "__main__":
    main()
'''


def probe_and_pack_blend_copy(
    staged_blend: Path,
    work_dir: Path,
    *,
    auto_pack: bool = True,
    blender_bin: Optional[str] = None,
) -> Dict[str, Any]:
    """Run non-destructive headless Blender inspection & auto-pack on a staged copy."""
    header_ver = detect_blend_header_version(staged_blend)
    b_bin = blender_bin or find_local_blender()
    if not b_bin:
        return {
            "probed_with_blender": False,
            "blender_version_major_minor": header_ver or DEFAULT_BLENDER_VERSION,
            "auto_packed_in_copy": False,
            "has_camera": None,
            "missing_on_disk": [],
            "external_caches": [],
            "external_libraries": [],
            "notice": (
                "Local Blender binary not found; inferred version {} from .blend header. "
                "Please ensure `File -> External Data -> Pack Resources` was saved in Blender."
            ).format(header_ver or DEFAULT_BLENDER_VERSION),
        }

    helper_script = work_dir / "_frh_client_preflight.py"
    report_path = work_dir / "_frh_client_preflight.json"
    helper_script.write_text(_build_bpy_preflight_pack_script(), encoding="utf-8")

    proc = run_cmd(
        [
            b_bin,
            "--background",
            str(staged_blend),
            "--factory-startup",
            "--python-exit-code",
            "1",
            "--python",
            str(helper_script),
            "--",
            str(report_path),
            "1" if auto_pack else "0",
        ],
        capture=True,
        check=False,
    )
    if proc.returncode != 0 or not report_path.exists():
        # Fall back gracefully without failing on unreadable Blender addon/version mismatch
        return {
            "probed_with_blender": False,
            "blender_version_major_minor": header_ver or DEFAULT_BLENDER_VERSION,
            "auto_packed_in_copy": False,
            "has_camera": None,
            "missing_on_disk": [],
            "external_caches": [],
            "external_libraries": [],
            "notice": "Local Blender preflight exited {}: {}".format(
                proc.returncode, (proc.stderr or proc.stdout).strip()[-400:]
            ),
        }

    data = json.loads(report_path.read_text(encoding="utf-8"))
    data["probed_with_blender"] = True
    if header_ver:
        data["blend_header_version"] = header_ver
    return data


def copy_source_to_staging(source: Path, staging_payload_dir: Path) -> None:
    """Copy member's .blend or project folder cleanly into staging (original untouched)."""
    if not source.exists():
        raise ClientError("Source path not found: {}".format(source))
    if staging_payload_dir.exists():
        shutil.rmtree(staging_payload_dir)
    staging_payload_dir.mkdir(parents=True, exist_ok=True)

    if source.is_file():
        shutil.copy2(source, staging_payload_dir / source.name)
    elif source.is_dir():
        def _ignore(_dir: str, names: List[str]) -> List[str]:
            ignored: List[str] = []
            for n in names:
                if n in (".DS_Store", "Thumbs.db", "__MACOSX", ".git") or re.match(r".*\.blend\d+$", n):
                    ignored.append(n)
            return ignored

        for item in source.iterdir():
            if item.name in (".DS_Store", "Thumbs.db", "__MACOSX", ".git") or re.match(r".*\.blend\d+$", item.name):
                continue
            dst = staging_payload_dir / item.name
            if item.is_dir():
                shutil.copytree(item, dst, ignore=_ignore)
            else:
                shutil.copy2(item, dst)
    else:
        raise ClientError("Unsupported source type: {}".format(source))


def pack_submission_zip(payload_dir: Path, job: Dict[str, Any], out_zip: Path) -> Path:
    """Write validated job.json into payload_dir and create a clean upload zip."""
    (payload_dir / "job.json").write_text(
        json.dumps(job, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(payload_dir.rglob("*")):
            if not path.is_file():
                continue
            if path.name in IGNORED_NAMES or "__MACOSX" in path.parts or re.match(r".*\.blend\d+$", path.name):
                continue
            arc = path.relative_to(payload_dir).as_posix()
            zf.write(path, arcname=arc)
    return out_zip


def format_host_notification(
    *,
    job: Dict[str, Any],
    uploaded_filename: str,
    size_bytes: int,
    preflight: Optional[Dict[str, Any]] = None,
) -> str:
    """Generate a ready-to-paste WeChat/chat notification for the family member to send to the host."""
    size_mb = size_bytes / (1024 * 1024)
    lines = [
        "【云端渲染任务已上传】",
        "任务名称：《{}》".format(job["job_name"]),
        "网盘文件：01_inbox/{}（{:.1f} MB）".format(uploaded_filename, size_mb),
    ]
    if job.get("submitted_by"):
        lines.append("提交人：{}".format(job["submitted_by"]))
    if job["type"] == "blender":
        ver = job.get("blender_version", DEFAULT_BLENDER_VERSION)
        frames = job.get("frames")
        if not frames and preflight and preflight.get("frame_count"):
            if job.get("mode") == "still":
                frames_desc = "静帧（第 {} 帧）".format(preflight.get("frame_current", 1))
            else:
                frames_desc = "工程默认 {}-{} 帧（共 {} 帧）".format(
                    preflight.get("frame_start", 1),
                    preflight.get("frame_end", 1),
                    preflight.get("frame_count", 1),
                )
        elif frames:
            frames_desc = "{}（{}）".format(
                "静帧" if job.get("mode") == "still" else "帧范围", frames
            )
        else:
            frames_desc = "沿用工程默认设置"
        lines.append("Blender 版本：{}".format(ver))
        lines.append("渲染范围：{}".format(frames_desc))
        res = job.get("resolution") or (preflight.get("resolution") if preflight else None)
        if res:
            lines.append("分辨率：{}x{}".format(res[0], res[1]))
        if preflight:
            if preflight.get("probed_with_blender"):
                if preflight.get("missing_on_disk"):
                    lines.append("贴图体检：警告，有 {} 个缺失外部文件".format(len(preflight["missing_on_disk"])))
                elif preflight.get("auto_packed_in_copy"):
                    lines.append("贴图体检：已自动打包进副本，无缺失贴图")
                else:
                    lines.append("贴图体检：已确认全部贴图就绪，无缺失")
            else:
                lines.append("贴图提示：已按工程打包提交（本机未装 Blender 自动探测）")
    else:
        lines.append("任务类型：Python/AI 脚本（入口：{}）".format(job["entry"]))
    if job.get("notes"):
        lines.append("备注：{}".format(job["notes"]))
    lines.append("麻烦帮忙先用 L4 试跑 1 帧，没问题再切 A100 全速出片～")
    return "\n".join(lines)


def upload_to_hub_inbox(bundle_path: Path, cfg: Dict[str, Any]) -> Dict[str, str]:
    """Upload bundle zip to the configured shared Family-Render-Hub/01_inbox/."""
    backend = cfg.get("backend")
    if backend == "local_sync":
        sync_root = Path(cfg["sync_root"])
        inbox_dir = sync_root / HUB_SUBFOLDERS["inbox"]
        if not inbox_dir.is_dir():
            raise ClientError("Shared inbox folder not found: {}".format(inbox_dir))
        dest = inbox_dir / bundle_path.name
        if dest.exists():
            raise ClientError("Target file already exists in 01_inbox (refusing to overwrite): {}".format(dest.name))
        shutil.copy2(bundle_path, dest)
        return {"backend": "local_sync", "destination": str(dest), "filename": dest.name}

    if backend == "gdrive":
        inbox_id = (cfg.get("folders") or {}).get("inbox")
        if not inbox_id:
            raise ClientError("Drive inbox folder ID missing in client_config.json. Run `setup-drive` again.")
        rc, out, err = run_gdrive(
            ["mutate", "upload", str(bundle_path), "--parent", inbox_id],
            json_output=True,
        )
        if rc != 0:
            raise ClientError("gdrive upload failed:\n{}".format(err or out))
        info = json.loads(out)
        return {
            "backend": "gdrive",
            "destination": "https://drive.google.com/file/d/{}/view".format(info.get("id", "")),
            "file_id": info.get("id", ""),
            "filename": bundle_path.name,
        }

    raise ClientError(
        "Client Hub is not configured yet. Run `setup-local <Family-Render-Hub path>` "
        "or `setup-drive <shared folder URL>` first."
    )


def cmd_setup_local(args: argparse.Namespace) -> int:
    if args.auto_detect:
        detected = autodetect_sync_hub(args.root_name)
        if not detected:
            raise ClientError(
                "Could not auto-detect '{}' inside Google Drive Desktop mount folders. "
                "Pass the folder path explicitly: `setup-local <path>`.".format(args.root_name)
            )
        sync_root = detected
    elif args.sync_dir:
        sync_root = Path(args.sync_dir).expanduser().resolve()
    else:
        raise ClientError("Provide either <sync_dir> or `--auto-detect`.")

    inbox_dir = sync_root / HUB_SUBFOLDERS["inbox"]
    output_dir = sync_root / HUB_SUBFOLDERS["output"]
    if not inbox_dir.is_dir() or not output_dir.is_dir():
        raise ClientError(
            "Directory {} does not look like a Family-Render-Hub folder (expected {} and {}).".format(
                sync_root, HUB_SUBFOLDERS["inbox"], HUB_SUBFOLDERS["output"]
            )
        )

    existing = load_client_config(Path(args.config))
    cfg = {
        "backend": "local_sync",
        "sync_root": str(sync_root),
        "member_name": args.member_name or existing.get("member_name", ""),
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    save_client_config(cfg, Path(args.config))
    print("Client Hub bound (local_sync): {}".format(sync_root))
    return 0


def cmd_setup_drive(args: argparse.Namespace) -> int:
    root_id = extract_drive_folder_id(args.drive_folder)
    rc, out, err = run_gdrive(["readonly", "ls", root_id], json_output=True)
    if rc != 0:
        raise ClientError("Failed to inspect shared Drive folder {}:\n{}".format(root_id, err or out))
    items = json.loads(out)
    if isinstance(items, dict):
        items = items.get("files", [])
    by_name = {it.get("name"): it.get("id") for it in items}

    inbox_id = by_name.get(HUB_SUBFOLDERS["inbox"])
    output_id = by_name.get(HUB_SUBFOLDERS["output"])
    if not inbox_id or not output_id:
        raise ClientError(
            "Shared folder {} is missing expected subfolders '{}' / '{}'. Found: {}".format(
                root_id,
                HUB_SUBFOLDERS["inbox"],
                HUB_SUBFOLDERS["output"],
                ", ".join(sorted(k for k in by_name if k)),
            )
        )

    existing = load_client_config(Path(args.config))
    cfg = {
        "backend": "gdrive",
        "root_url": "https://drive.google.com/drive/folders/{}".format(root_id),
        "folders": {
            "root": root_id,
            "inbox": inbox_id,
            "output": output_id,
            "guide": by_name.get(HUB_SUBFOLDERS["guide"], ""),
        },
        "member_name": args.member_name or existing.get("member_name", ""),
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    save_client_config(cfg, Path(args.config))
    print("Client Hub bound (gdrive): {}".format(cfg["root_url"]))
    print("  01_inbox ID:  {}".format(inbox_id))
    print("  02_output ID: {}".format(output_id))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    cfg = load_client_config(Path(args.config))
    blender_bin = find_local_blender()
    print("=== Family Render Client Status ===")
    print("Config file:   {}".format(args.config))
    print("Local Blender: {}".format(blender_bin or "not found (will fall back to .blend header detection)"))
    if cfg:
        print(json.dumps(cfg, ensure_ascii=False, indent=2))
    else:
        print("Hub binding:   NOT CONFIGURED YET (run `setup-local --auto-detect` or `setup-drive <URL>`)")
    return 0


def _prepare_and_stage(
    *,
    source: Path,
    job_type: str,
    staging_root: Path,
    auto_pack: bool,
    blender_bin: Optional[str],
) -> Tuple[Path, Path, Optional[Dict[str, Any]], Optional[str]]:
    """Stage a copy of source and run Blender preflight/auto-pack if applicable."""
    slug = sanitize_slug(source.stem)
    work_dir = staging_root / "{}_{}".format(slug, time.strftime("%Y%m%d_%H%M%S"))
    payload_dir = work_dir / "payload"
    copy_source_to_staging(source, payload_dir)

    preflight: Optional[Dict[str, Any]] = None
    blend_rel: Optional[str] = None
    if job_type == "blender":
        blend_rel = discover_blend_file(payload_dir)
        if not blend_rel:
            raise ClientError("No .blend file found in {}".format(source))
        staged_blend = payload_dir / blend_rel
        preflight = probe_and_pack_blend_copy(
            staged_blend,
            work_dir,
            auto_pack=auto_pack,
            blender_bin=blender_bin,
        )
    return work_dir, payload_dir, preflight, blend_rel


def cmd_prepare(args: argparse.Namespace) -> int:
    source = Path(args.source).expanduser().resolve()
    work_dir, payload_dir, preflight, blend_rel = _prepare_and_stage(
        source=source,
        job_type=args.type,
        staging_root=Path(args.staging_root),
        auto_pack=not args.no_auto_pack,
        blender_bin=args.blender_bin,
    )
    summary = {
        "source": str(source),
        "staged_copy": str(payload_dir),
        "type": args.type,
        "blend_file": blend_rel,
        "preflight": preflight,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))

    # Surface critical warnings clearly on stderr
    if preflight:
        if preflight.get("has_camera") is False:
            print("[WARN] No active Camera found in scene! Cloud render will fail without a camera.", file=sys.stderr)
        if preflight.get("missing_on_disk"):
            print(
                "[WARN] {} external file(s) are missing on local disk and could not be packed!".format(
                    len(preflight["missing_on_disk"])
                ),
                file=sys.stderr,
            )
        if preflight.get("engine") and preflight.get("engine") != "CYCLES":
            print(
                "[NOTE] Scene engine is {}; cloud runner will switch to CYCLES GPU automatically.".format(
                    preflight["engine"]
                ),
                file=sys.stderr,
            )
    return 0


def cmd_submit(args: argparse.Namespace) -> int:
    cfg = load_client_config(Path(args.config))
    source = Path(args.source).expanduser().resolve()
    work_dir, payload_dir, preflight, blend_rel = _prepare_and_stage(
        source=source,
        job_type=args.type,
        staging_root=Path(args.staging_root),
        auto_pack=not args.no_auto_pack,
        blender_bin=args.blender_bin,
    )

    if preflight:
        if preflight.get("has_camera") is False and not args.allow_warnings:
            raise ClientError(
                "Scene has NO active camera! Add/set an active Camera in Blender first "
                "(or pass `--allow-warnings` to submit anyway)."
            )
        if preflight.get("missing_on_disk") and not args.allow_warnings:
            missing_names = ", ".join(m.get("name", "?") for m in preflight["missing_on_disk"][:10])
            raise ClientError(
                "Detected {} missing external asset(s) on local disk ({}). Fix/relink them in Blender first "
                "(or pass `--allow-warnings` to submit anyway).".format(
                    len(preflight["missing_on_disk"]), missing_names
                )
            )

    job_name = (args.job_name or source.stem).strip()
    submitted_by = (args.member_name or cfg.get("member_name") or "").strip()

    raw_job: Dict[str, Any] = {
        "type": args.type,
        "job_name": job_name,
        "submitted_by": submitted_by,
        "gpu": validate_gpu(args.gpu or DEFAULT_RENDER_GPU, "gpu"),
        "smoke_gpu": validate_gpu(args.smoke_gpu or DEFAULT_SMOKE_GPU, "smoke_gpu"),
        "notes": args.notes or "",
    }
    if args.type == "blender":
        detected_ver = (preflight or {}).get("blender_version_major_minor") or DEFAULT_BLENDER_VERSION
        res_list: Optional[List[int]] = None
        if args.resolution:
            m = re.match(r"^(\d+)[xX×,](\d+)$", args.resolution.strip())
            if not m:
                raise JobValidationError("Invalid --resolution {!r}; use WIDTHxHEIGHT (e.g. 1920x1080)".format(args.resolution))
            res_list = [int(m.group(1)), int(m.group(2))]

        raw_job.update(
            {
                "blend_file": blend_rel,
                "blender_version": validate_blender_version(args.blender_version or detected_ver),
                "mode": args.mode,
                "frames": args.frames,
                "smoke_frame": args.smoke_frame,
                "samples": args.samples,
                "resolution": res_list,
                "fps": args.fps,
                "format": args.format,
                "encode_mp4": not args.no_mp4,
            }
        )
    else:
        if not args.entry:
            raise ClientError("Python job requires `--entry <script.py>`.")
        raw_job.update(
            {
                "entry": args.entry,
                "args": args.script_arg or [],
                "requirements": args.requirement or [],
                "requirements_file": args.requirements_file,
            }
        )

    job = normalize_job(raw_job, default_name=job_name)
    stamp = time.strftime("%Y%m%d_%H%M")
    # Keep readable job name + safe timestamped filename
    safe_base = re.sub(r'[\\/:*?"<>|]+', "_", job["job_name"]).strip() or sanitize_slug(job["job_name"])
    zip_name = "{}_{}.zip".format(safe_base, stamp)
    zip_path = work_dir / zip_name
    pack_submission_zip(payload_dir, job, zip_path)
    zip_size = zip_path.stat().st_size

    if args.dry_run:
        print("=== Dry-Run Package Ready (Not Uploaded) ===")
        print("  Package: {}".format(zip_path))
        print("  Size:    {:.2f} MB".format(zip_size / (1024 * 1024)))
        print("\n=== Ready-to-Send Host Notice ===")
        print(
            format_host_notification(
                job=job,
                uploaded_filename=zip_name,
                size_bytes=zip_size,
                preflight=preflight,
            )
        )
        return 0

    up_res = upload_to_hub_inbox(zip_path, cfg)
    print("=== Submitted to Family-Render-Hub/01_inbox ===")
    print("  Backend:     {}".format(up_res["backend"]))
    print("  Destination: {}".format(up_res["destination"]))
    print("  Size:        {:.2f} MB".format(zip_size / (1024 * 1024)))
    print("\n=== Ready-to-Send Host Notice ===")
    print(
        format_host_notification(
            job=job,
            uploaded_filename=up_res["filename"],
            size_bytes=zip_size,
            preflight=preflight,
        )
    )
    return 0


def cmd_outputs(args: argparse.Namespace) -> int:
    cfg = load_client_config(Path(args.config))
    backend = cfg.get("backend")
    if backend == "local_sync":
        out_dir = Path(cfg["sync_root"]) / HUB_SUBFOLDERS["output"]
        if not out_dir.is_dir():
            raise ClientError("Shared output folder not found: {}".format(out_dir))
        entries = sorted(
            (p for p in out_dir.iterdir() if p.name not in IGNORED_NAMES and not p.name.startswith(".")),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if not entries:
            print("02_output is empty.")
            return 0
        for p in entries:
            kind = "folder" if p.is_dir() else "file"
            mtime = time.strftime("%Y-%m-%d %H:%M", time.localtime(p.stat().st_mtime))
            print("{:<8}  {:<16}  {}".format(kind, mtime, p.name))
        return 0

    if backend == "gdrive":
        out_id = (cfg.get("folders") or {}).get("output")
        if not out_id:
            raise ClientError("Drive output folder ID missing. Run `setup-drive` again.")
        rc, out, err = run_gdrive(["readonly", "ls", out_id], json_output=True)
        if rc != 0:
            raise ClientError("Failed to list 02_output: {}".format(err or out))
        items = json.loads(out)
        if isinstance(items, dict):
            items = items.get("files", [])
        items = [it for it in items if it.get("name") not in IGNORED_NAMES]
        if not items:
            print("02_output is empty.")
            return 0
        for it in items:
            print("{:<36}  {}".format(it.get("id", ""), it.get("name", "")))
        return 0

    raise ClientError("Client Hub not configured. Run `setup-local` or `setup-drive` first.")


def cmd_fetch(args: argparse.Namespace) -> int:
    cfg = load_client_config(Path(args.config))
    dest_root = Path(args.dest).expanduser().resolve()
    dest_root.mkdir(parents=True, exist_ok=True)
    backend = cfg.get("backend")

    if backend == "local_sync":
        out_dir = Path(cfg["sync_root"]) / HUB_SUBFOLDERS["output"]
        entries = sorted(
            (p for p in out_dir.iterdir() if p.name not in IGNORED_NAMES and not p.name.startswith(".")),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if not entries:
            raise ClientError("02_output is empty.")
        if args.target.lower() == "latest":
            picked = entries[0]
        else:
            matches = [p for p in entries if args.target.lower() in p.name.lower()]
            if not matches:
                raise ClientError("Output {!r} not found in 02_output.".format(args.target))
            picked = matches[0]
        target_dst = dest_root / picked.name
        if target_dst.exists():
            raise ClientError("Destination already exists (refusing to overwrite): {}".format(target_dst))
        if picked.is_dir():
            shutil.copytree(picked, target_dst)
        else:
            shutil.copy2(picked, target_dst)
        print("Fetched completed render -> {}".format(target_dst))
        return 0

    if backend == "gdrive":
        out_id = (cfg.get("folders") or {}).get("output")
        rc, out, err = run_gdrive(["readonly", "ls", out_id], json_output=True)
        if rc != 0:
            raise ClientError("Failed to list 02_output: {}".format(err or out))
        items = json.loads(out)
        if isinstance(items, dict):
            items = items.get("files", [])
        items = [it for it in items if it.get("name") not in IGNORED_NAMES]
        if not items:
            raise ClientError("02_output is empty.")
        if args.target.lower() == "latest":
            picked = items[0]
        else:
            matches = [
                it for it in items
                if it.get("id") == args.target or args.target.lower() in (it.get("name") or "").lower()
            ]
            if not matches:
                raise ClientError("Output {!r} not found in Drive 02_output.".format(args.target))
            picked = matches[0]

        item_id = picked["id"]
        item_name = Path(picked.get("name", item_id)).name
        mime = picked.get("mimeType", "")
        target_dst = dest_root / item_name
        if target_dst.exists():
            raise ClientError("Destination already exists (refusing to overwrite): {}".format(target_dst))

        if mime == "application/vnd.google-apps.folder":
            target_dst.mkdir(parents=True, exist_ok=True)
            rc_c, out_c, err_c = run_gdrive(["readonly", "ls", item_id], json_output=True)
            if rc_c != 0:
                raise ClientError("Failed to list output folder {}: {}".format(item_name, err_c or out_c))
            children = json.loads(out_c)
            if isinstance(children, dict):
                children = children.get("files", [])
            for ch in children:
                cname = Path(ch.get("name", ch["id"])).name
                rc_dl, _, err_dl = run_gdrive(["readonly", "download", ch["id"], "--out", str(target_dst / cname)])
                if rc_dl != 0:
                    raise ClientError("Failed to download {}: {}".format(cname, err_dl))
        else:
            rc_dl, _, err_dl = run_gdrive(["readonly", "download", item_id, "--out", str(target_dst)])
            if rc_dl != 0:
                raise ClientError("Failed to download {}: {}".format(item_name, err_dl))
        print("Fetched completed render -> {}".format(target_dst))
        return 0

    raise ClientError("Client Hub not configured. Run `setup-local` or `setup-drive` first.")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="family_render_client.py",
        description="Family Render Hub (Client) — Auto-pack, validate & submit renders to shared Google Drive",
    )
    p.add_argument("--config", default=str(DEFAULT_CLIENT_CONFIG), help="Path to client_config.json")
    p.add_argument("--staging-root", default=str(DEFAULT_STAGING_ROOT), help="Temporary staging root directory")
    p.add_argument("--quota-project-id", help="Optional GCP quota project ID passed to gdrive CLI")

    sub = p.add_subparsers(dest="command", required=True)

    s_status = sub.add_parser("status", help="Show client Hub binding and local Blender status")
    s_status.set_defaults(func=cmd_status)

    s_sl = sub.add_parser("setup-local", help="Bind shared Family-Render-Hub via Google Drive Desktop folder")
    s_sl.add_argument("sync_dir", nargs="?", help="Path to synced Family-Render-Hub folder")
    s_sl.add_argument("--auto-detect", action="store_true", help="Auto-scan Google Drive Desktop mount points")
    s_sl.add_argument("--root-name", default="Family-Render-Hub")
    s_sl.add_argument("--member-name", help="Default submitter name shown in job.json & notices")
    s_sl.set_defaults(func=cmd_setup_local)

    s_sd = sub.add_parser("setup-drive", help="Bind shared Family-Render-Hub via Google Drive URL/ID (gdrive CLI)")
    s_sd.add_argument("drive_folder", help="Shared Google Drive folder URL or ID")
    s_sd.add_argument("--member-name", help="Default submitter name shown in job.json & notices")
    s_sd.set_defaults(func=cmd_setup_drive)

    s_prep = sub.add_parser("prepare", help="Non-destructive preflight audit & auto-pack textures on a copy")
    s_prep.add_argument("source", help="Path to .blend file or project directory")
    s_prep.add_argument("--type", choices=("blender", "python"), default="blender")
    s_prep.add_argument("--no-auto-pack", action="store_true", help="Skip auto-packing textures into staging copy")
    s_prep.add_argument("--blender-bin", help="Explicit path to local Blender executable")
    s_prep.set_defaults(func=cmd_prepare)

    s_sub = sub.add_parser("submit", help="Pack job.json + assets, upload to 01_inbox, print host notice")
    s_sub.add_argument("source", help="Path to .blend file or project directory")
    s_sub.add_argument("--type", choices=("blender", "python"), default="blender")
    s_sub.add_argument("--job-name", help="Job display name (default: source filename)")
    s_sub.add_argument("--member-name", help="Override submitter name")
    s_sub.add_argument("--blender-version", help="Override Blender version (default: auto-detected)")
    s_sub.add_argument("--mode", choices=("auto", "still", "animation"), default="auto")
    s_sub.add_argument("--frames", help="Frame range (e.g. 1, 1-120, 1-120:2); omit to keep scene default")
    s_sub.add_argument("--smoke-frame", type=int, help="Explicit frame for host's L4 smoke test")
    s_sub.add_argument("--samples", type=int, help="Override Cycles samples")
    s_sub.add_argument("--resolution", help="Override resolution as WIDTHxHEIGHT (e.g. 1920x1080)")
    s_sub.add_argument("--fps", type=float, help="Override preview MP4 FPS")
    s_sub.add_argument("--format", default="SCENE", help="SCENE / PNG / OPEN_EXR / OPEN_EXR_MULTILAYER / JPEG")
    s_sub.add_argument("--no-mp4", action="store_true", help="Disable MP4 preview generation for animations")
    s_sub.add_argument("--gpu", default=DEFAULT_RENDER_GPU, help="Requested host render GPU (default: A100)")
    s_sub.add_argument("--smoke-gpu", default=DEFAULT_SMOKE_GPU, help="Requested host smoke GPU (default: L4)")
    s_sub.add_argument("--entry", help="Entry script relative path for python jobs")
    s_sub.add_argument("--script-arg", action="append", help="Repeatable arg passed to python entry script")
    s_sub.add_argument("--requirement", action="append", help="Repeatable pip requirement for python jobs")
    s_sub.add_argument("--requirements-file", help="Relative path to requirements.txt for python jobs")
    s_sub.add_argument("--notes", help="Optional notes for the host")
    s_sub.add_argument("--no-auto-pack", action="store_true")
    s_sub.add_argument("--blender-bin", help="Explicit path to local Blender executable")
    s_sub.add_argument("--allow-warnings", action="store_true", help="Submit even if missing camera/assets detected")
    s_sub.add_argument("--dry-run", action="store_true", help="Build package & notice locally without uploading")
    s_sub.set_defaults(func=cmd_submit)

    s_out = sub.add_parser("outputs", help="List completed renders in shared 02_output")
    s_out.set_defaults(func=cmd_outputs)

    s_fetch = sub.add_parser("fetch", help="Download a completed render from shared 02_output")
    s_fetch.add_argument("target", help="'latest' or folder name/ID substring from 02_output")
    s_fetch.add_argument("--dest", default=str(Path.home() / "Downloads" / "Family-Renders"))
    s_fetch.set_defaults(func=cmd_fetch)

    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    global _GDRIVE_QUOTA_PROJECT_ID
    parser = build_parser()
    args = parser.parse_args(argv)
    _GDRIVE_QUOTA_PROJECT_ID = getattr(args, "quota_project_id", None)
    try:
        return int(args.func(args))
    except (JobValidationError, ClientError) as exc:
        print("[ERROR] {}".format(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
