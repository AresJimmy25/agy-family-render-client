#!/usr/bin/env python3
"""Job schema, validation, and frame-range parsing for Family Render Hub.

Python 3.9+ stdlib-only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

VALID_JOB_TYPES = ("blender", "python")
VALID_GPUS = ("T4", "L4", "G4", "A100", "H100")
VALID_MODES = ("auto", "still", "animation")
VALID_FORMATS = ("SCENE", "PNG", "OPEN_EXR", "OPEN_EXR_MULTILAYER", "JPEG")

DEFAULT_BLENDER_VERSION = "5.3"
DEFAULT_SMOKE_GPU = "L4"
DEFAULT_RENDER_GPU = "A100"

_VERSION_RE = re.compile(r"^(auto|\d+\.\d+(?:\.\d+)?)$")
_SLUG_RE = re.compile(r"[^a-zA-Z0-9_-]+")


class JobValidationError(ValueError):
    """Raised when a job.json specification is invalid or unsafe."""


def sanitize_slug(name: str, max_len: int = 36) -> str:
    """Create a filesystem- and Colab-session-safe ASCII slug without collisions for non-ASCII names."""
    raw = (name or "").strip()
    cleaned = _SLUG_RE.sub("-", raw).strip("-_").lower()
    has_non_ascii = any(ord(ch) > 127 for ch in raw)
    if has_non_ascii or not cleaned:
        digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]
        prefix = cleaned[: max(1, max_len - 9)].rstrip("-_") if cleaned else "job"
        return "{}-{}".format(prefix or "job", digest)
    return cleaned[:max_len].rstrip("-_") or "job"


def validate_safe_relpath(rel_path: str, field_name: str) -> str:
    """Reject absolute paths, drive letters, and parent-directory traversal."""
    if not isinstance(rel_path, str) or not rel_path.strip():
        raise JobValidationError("{} must be a non-empty relative path".format(field_name))
    raw = rel_path.strip().replace("\\", "/")
    if raw.startswith("/") or re.match(r"^[a-zA-Z]:", raw):
        raise JobValidationError("{} must be a relative path, got: {}".format(field_name, rel_path))
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise JobValidationError("{} contains unsafe path segment: {}".format(field_name, rel_path))
    return "/".join(parts)


def validate_gpu(gpu: Optional[str], field_name: str = "gpu") -> str:
    """Strictly validate Colab GPU enum so CLI never silently falls back to A100."""
    if not isinstance(gpu, str) or not gpu.strip():
        raise JobValidationError("{} must be one of {}".format(field_name, ", ".join(VALID_GPUS)))
    norm = gpu.strip().upper()
    if norm not in VALID_GPUS:
        raise JobValidationError(
            "Invalid {}={!r}. Allowed exact values: {}".format(field_name, gpu, ", ".join(VALID_GPUS))
        )
    return norm


def validate_blender_version(ver: Optional[str]) -> str:
    """Validate Blender version spec ('auto', '4.2', '4.5', '5.3', '5.3.0')."""
    if ver is None or str(ver).strip() == "":
        return DEFAULT_BLENDER_VERSION
    s = str(ver).strip().lower()
    if s == "auto":
        return DEFAULT_BLENDER_VERSION
    if not _VERSION_RE.match(s):
        raise JobValidationError(
            "Invalid blender_version={!r}. Expected 'auto', 'X.Y', or 'X.Y.Z' (e.g. '4.2', '4.5', '5.3').".format(ver)
        )
    return s


def parse_frames_spec(spec: Any) -> Optional[List[int]]:
    """Parse frame specification into a sorted-preserved deduplicated list of frame numbers.

    Returns None when spec is None, "", or "scene" (meaning: inherit from .blend scene).
    Supported formats:
      - int: 1 -> [1]
      - "1" -> [1]
      - "1-5" -> [1, 2, 3, 4, 5]
      - "1-10:2" -> [1, 3, 5, 7, 9]
      - "1,25,60" -> [1, 25, 60]
      - "1-3,10-12:2" -> [1, 2, 3, 10, 12]
    """
    if spec is None:
        return None
    if isinstance(spec, int) and not isinstance(spec, bool):
        return [spec]
    if not isinstance(spec, str):
        raise JobValidationError("frames must be a string, int, or null, got: {!r}".format(spec))
    text = spec.strip()
    if not text or text.lower() == "scene":
        return None

    frames: List[int] = []
    seen = set()
    for token in text.split(","):
        part = token.strip()
        if not part:
            raise JobValidationError("Empty segment in frames spec: {!r}".format(spec))
        step = 1
        if ":" in part:
            range_part, step_part = part.split(":", 1)
            try:
                step = int(step_part.strip())
            except ValueError as exc:
                raise JobValidationError("Invalid frame step in {!r}".format(part)) from exc
            if step <= 0:
                raise JobValidationError("Frame step must be positive in {!r}".format(part))
        else:
            range_part = part

        if "-" in range_part:
            # Handle negative start frame safely by splitting on the range hyphen.
            m = re.match(r"^(-?\d+)\s*-\s*(-?\d+)$", range_part.strip())
            if not m:
                raise JobValidationError("Invalid frame range token: {!r}".format(part))
            start_f = int(m.group(1))
            end_f = int(m.group(2))
            if end_f < start_f:
                raise JobValidationError("Frame range end < start in {!r}".format(part))
            if (end_f - start_f) // step + 1 > 50000:
                raise JobValidationError("Frame range exceeds safety cap (50000 frames): {!r}".format(part))
            seq = range(start_f, end_f + 1, step)
        else:
            try:
                val = int(range_part.strip())
            except ValueError as exc:
                raise JobValidationError("Invalid frame number: {!r}".format(part)) from exc
            seq = [val]

        for f in seq:
            if f not in seen:
                seen.add(f)
                frames.append(f)

    if not frames:
        raise JobValidationError("No frames resolved from spec: {!r}".format(spec))
    return frames


def normalize_job(raw: Dict[str, Any], default_name: str = "render_job") -> Dict[str, Any]:
    """Validate and normalize a raw job.json dictionary into canonical form."""
    if not isinstance(raw, dict):
        raise JobValidationError("job.json root must be a JSON object")

    job_type = str(raw.get("type", "blender")).strip().lower()
    if job_type not in VALID_JOB_TYPES:
        raise JobValidationError(
            "Invalid type={!r}. Allowed: {}".format(job_type, ", ".join(VALID_JOB_TYPES))
        )

    job_name = str(raw.get("job_name") or default_name).strip()
    if not job_name:
        job_name = default_name

    submitted_by = str(raw.get("submitted_by") or "").strip()
    notes = str(raw.get("notes") or "").strip()

    gpu = validate_gpu(raw.get("gpu") or DEFAULT_RENDER_GPU, "gpu")
    smoke_gpu = validate_gpu(raw.get("smoke_gpu") or DEFAULT_SMOKE_GPU, "smoke_gpu")
    high_mem = bool(raw.get("high_mem", False))

    result: Dict[str, Any] = {
        "type": job_type,
        "job_name": job_name,
        "submitted_by": submitted_by,
        "gpu": gpu,
        "smoke_gpu": smoke_gpu,
        "high_mem": high_mem,
        "notes": notes,
    }

    if job_type == "blender":
        blend_file = raw.get("blend_file")
        if blend_file is not None and str(blend_file).strip() != "":
            blend_file = validate_safe_relpath(str(blend_file), "blend_file")
            if not blend_file.lower().endswith(".blend"):
                raise JobValidationError("blend_file must end with .blend, got: {}".format(blend_file))
        else:
            blend_file = None

        mode = str(raw.get("mode", "auto")).strip().lower()
        if mode not in VALID_MODES:
            raise JobValidationError("Invalid mode={!r}. Allowed: {}".format(mode, ", ".join(VALID_MODES)))

        frames_raw = raw.get("frames")
        parsed_frames = parse_frames_spec(frames_raw)
        if mode == "still" and parsed_frames is not None and len(parsed_frames) > 1:
            raise JobValidationError(
                "mode='still' cannot specify multiple frames ({})".format(frames_raw)
            )

        smoke_frame = raw.get("smoke_frame")
        if smoke_frame is not None:
            if isinstance(smoke_frame, bool) or not isinstance(smoke_frame, int):
                raise JobValidationError("smoke_frame must be an integer or null")

        samples = raw.get("samples")
        if samples is not None:
            if isinstance(samples, bool) or not isinstance(samples, int) or samples <= 0:
                raise JobValidationError("samples must be a positive integer or null")

        resolution = raw.get("resolution")
        if resolution is not None:
            if (
                not isinstance(resolution, list)
                or len(resolution) != 2
                or any(isinstance(x, bool) or not isinstance(x, int) or x <= 0 for x in resolution)
            ):
                raise JobValidationError("resolution must be [width, height] positive integers or null")
            resolution = [int(resolution[0]), int(resolution[1])]

        fps = raw.get("fps")
        if fps is not None:
            if isinstance(fps, bool) or not isinstance(fps, (int, float)) or fps <= 0:
                raise JobValidationError("fps must be a positive number or null")

        fmt = str(raw.get("format", "SCENE")).strip().upper()
        if fmt in ("EXR",):
            fmt = "OPEN_EXR"
        elif fmt in ("EXR_MULTI", "EXR_MULTILAYER"):
            fmt = "OPEN_EXR_MULTILAYER"
        elif fmt in ("JPG",):
            fmt = "JPEG"
        if fmt not in VALID_FORMATS:
            raise JobValidationError(
                "Invalid format={!r}. Allowed: {}".format(raw.get("format"), ", ".join(VALID_FORMATS))
            )

        blender_version = validate_blender_version(raw.get("blender_version"))
        encode_mp4 = bool(raw.get("encode_mp4", True))
        force_cycles = bool(raw.get("force_cycles", True))

        result.update(
            {
                "blend_file": blend_file,
                "blender_version": blender_version,
                "mode": mode,
                "frames": frames_raw if parsed_frames is not None else None,
                "smoke_frame": smoke_frame,
                "samples": samples,
                "resolution": resolution,
                "fps": fps,
                "format": fmt,
                "encode_mp4": encode_mp4,
                "force_cycles": force_cycles,
            }
        )
    else:
        entry = validate_safe_relpath(str(raw.get("entry") or ""), "entry")
        args = raw.get("args", [])
        if not isinstance(args, list) or any(not isinstance(a, str) for a in args):
            raise JobValidationError("python job 'args' must be a list of strings")
        requirements = raw.get("requirements", [])
        if isinstance(requirements, str):
            requirements = [requirements]
        if not isinstance(requirements, list) or any(not isinstance(r, str) for r in requirements):
            raise JobValidationError("python job 'requirements' must be a list of strings")
        requirements_file = raw.get("requirements_file")
        if requirements_file is not None and str(requirements_file).strip() != "":
            requirements_file = validate_safe_relpath(str(requirements_file), "requirements_file")
        else:
            requirements_file = None

        result.update(
            {
                "entry": entry,
                "args": args,
                "requirements": [r.strip() for r in requirements if r.strip()],
                "requirements_file": requirements_file,
            }
        )

    return result


def discover_blend_file(directory: Path) -> Optional[str]:
    """Find a unique .blend file inside directory (preferring top-level)."""
    top_blends = sorted(p for p in directory.iterdir() if p.is_file() and p.suffix.lower() == ".blend")
    if len(top_blends) == 1:
        return top_blends[0].name
    if len(top_blends) > 1:
        names = ", ".join(p.name for p in top_blends)
        raise JobValidationError(
            "Multiple .blend files found at root ({}); please specify 'blend_file' in job.json.".format(names)
        )

    nested = sorted(
        p.relative_to(directory).as_posix()
        for p in directory.rglob("*.blend")
        if p.is_file() and "__MACOSX" not in p.parts
    )
    if len(nested) == 1:
        return nested[0]
    if len(nested) > 1:
        raise JobValidationError(
            "Multiple .blend files found ({}); please specify 'blend_file' in job.json.".format(
                ", ".join(nested[:5])
            )
        )
    return None


def load_or_infer_job(staging_dir: Path, default_name: str = "render_job") -> Tuple[Dict[str, Any], bool]:
    """Load job.json from staging_dir or auto-infer a safe default for a bare .blend.

    Returns (normalized_job, inferred_from_blend).
    """
    job_path = staging_dir / "job.json"
    if not job_path.exists():
        # Also tolerate a single nested folder inside an uploaded zip
        subdirs = [
            p
            for p in staging_dir.iterdir()
            if p.is_dir() and p.name != "__MACOSX" and not p.name.startswith(".")
        ]
        if len(subdirs) == 1 and (subdirs[0] / "job.json").exists():
            job_path = subdirs[0] / "job.json"

    if job_path.exists():
        try:
            raw = json.loads(job_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise JobValidationError("Invalid JSON in {}: {}".format(job_path.name, exc)) from exc
        job = normalize_job(raw, default_name=default_name)
        if job["type"] == "blender" and not job.get("blend_file"):
            found = discover_blend_file(job_path.parent)
            if not found:
                raise JobValidationError("No .blend file found in job package")
            # Prefix relative path if job.json was inside a single nested folder
            rel_base = job_path.parent.relative_to(staging_dir)
            job["blend_file"] = (rel_base / found).as_posix() if str(rel_base) != "." else found
        elif job["type"] == "blender" and job.get("blend_file"):
            rel_base = job_path.parent.relative_to(staging_dir)
            if str(rel_base) != "." and not (staging_dir / job["blend_file"]).exists():
                candidate = rel_base / job["blend_file"]
                if (staging_dir / candidate).exists():
                    job["blend_file"] = candidate.as_posix()
        elif job["type"] == "python":
            rel_base = job_path.parent.relative_to(staging_dir)
            if str(rel_base) != "." and not (staging_dir / job["entry"]).exists():
                candidate = rel_base / job["entry"]
                if (staging_dir / candidate).exists():
                    job["entry"] = candidate.as_posix()
        return job, False

    found_blend = discover_blend_file(staging_dir)
    if not found_blend:
        raise JobValidationError(
            "Neither job.json nor a .blend file was found in {}".format(staging_dir)
        )
    inferred_name = Path(found_blend).stem or default_name
    job = normalize_job(
        {
            "type": "blender",
            "job_name": inferred_name,
            "blend_file": found_blend,
            "blender_version": DEFAULT_BLENDER_VERSION,
            "mode": "auto",
            "gpu": DEFAULT_RENDER_GPU,
            "smoke_gpu": DEFAULT_SMOKE_GPU,
        },
        default_name=inferred_name,
    )
    return job, True


def estimate_render_summary(
    sec_per_frame: float,
    total_frames: int,
    smoke_gpu: str,
    target_gpu: str,
) -> Dict[str, Any]:
    """Produce a rough duration estimate from single-frame smoke timing."""
    # Rough relative speed multipliers for Cycles GPU (conservative).
    rel_speed = {
        "T4": 1.0,
        "L4": 2.2,
        "G4": 2.5,
        "A100": 4.2,
        "H100": 6.0,
    }
    src_factor = rel_speed.get(smoke_gpu, 1.0)
    dst_factor = rel_speed.get(target_gpu, 1.0)
    est_per_frame = max(0.5, sec_per_frame * (src_factor / dst_factor))
    est_total_sec = est_per_frame * max(1, total_frames)
    return {
        "smoke_gpu": smoke_gpu,
        "target_gpu": target_gpu,
        "measured_smoke_sec_per_frame": round(sec_per_frame, 2),
        "estimated_target_sec_per_frame": round(est_per_frame, 2),
        "total_frames": int(total_frames),
        "estimated_total_minutes": round(est_total_sec / 60.0, 2),
    }


def main_validate_cli(path_str: str) -> int:
    """Quick standalone validation helper."""
    p = Path(path_str)
    if p.is_file() and p.name.endswith(".json"):
        raw = json.loads(p.read_text(encoding="utf-8"))
        norm = normalize_job(raw, default_name=p.stem)
        print(json.dumps(norm, ensure_ascii=False, indent=2))
        return 0
    if p.is_dir():
        norm, inferred = load_or_infer_job(p, default_name=p.name)
        print(json.dumps({"inferred": inferred, "job": norm}, ensure_ascii=False, indent=2))
        return 0
    raise JobValidationError("Path not found: {}".format(path_str))


if __name__ == "__main__":
    import sys

    if len(sys.argv) != 2:
        print("Usage: python3 job_schema.py <job.json | job_dir>", file=sys.stderr)
        raise SystemExit(2)
    raise SystemExit(main_validate_cli(sys.argv[1]))
