#!/usr/bin/env python3
"""Build an immutable, versioned HLS VOD package for one enabled library video."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import hls_service

RENDITION_HEIGHTS = (240, 360, 480, 720)
VIDEO_BITRATES = {240: 450_000, 360: 800_000, 480: 1_400_000, 720: 2_800_000}
AUDIO_BITRATE = 128_000


class TranscodeError(RuntimeError):
    """A recoverable setup, probe, or ffmpeg failure."""


def _tool_path(name: str) -> str:
    value = shutil.which(name)
    if not value:
        raise TranscodeError(f"Required executable not found on PATH: {name}")
    return value


def _check_libx264(ffmpeg: str) -> None:
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-encoders"],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        raise TranscodeError("Could not inspect ffmpeg encoders")
    if not re.search(r"(?m)^\s*V\S*\s+libx264(?:\s|$)", result.stdout):
        raise TranscodeError("This ffmpeg build does not provide the required libx264 encoder")


def _probe(ffprobe: str, source: str) -> tuple[int, bool]:
    result = subprocess.run(
        [ffprobe, "-v", "error", "-show_streams", "-of", "json", source],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        raise TranscodeError(f"ffprobe could not read the source: {result.stderr.strip()}")
    try:
        streams = json.loads(result.stdout).get("streams", [])
    except (json.JSONDecodeError, AttributeError) as exc:
        raise TranscodeError("ffprobe returned invalid stream metadata") from exc
    video = next((stream for stream in streams if stream.get("codec_type") == "video"), None)
    if not video:
        raise TranscodeError("The selected library item has no video stream")
    try:
        height = int(video["height"])
    except (KeyError, TypeError, ValueError) as exc:
        raise TranscodeError("Could not determine the source video height") from exc
    if height < 2:
        raise TranscodeError(f"Invalid source video height: {height}")
    # ffprobe may report portrait phone footage with a rotation side-data tag.
    rotation = 0
    for side_data in video.get("side_data_list", []):
        if side_data.get("rotation") is not None:
            try:
                rotation = int(round(float(side_data["rotation"]))) % 360
            except (TypeError, ValueError):
                pass
            break
    if rotation in (90, 270):
        height = int(video.get("width") or height)
    has_audio = any(stream.get("codec_type") == "audio" for stream in streams)
    return height, has_audio


def _renditions(source_height: int) -> list[tuple[str, int]]:
    selected = [(f"{height}p", height) for height in RENDITION_HEIGHTS if height <= source_height]
    if selected:
        return selected
    # Preserve small sources without upscaling; H.264 dimensions must be even.
    height = max(2, source_height - (source_height % 2))
    return [(f"{height}p", height)]


def _ffmpeg_command(
    ffmpeg: str,
    source: str,
    output_dir: Path,
    renditions: list[tuple[str, int]],
    has_audio: bool,
) -> list[str]:
    filters: list[str] = []
    if len(renditions) == 1:
        filters.append(f"[0:v:0]scale=-2:{renditions[0][1]}:flags=lanczos,setsar=1[v0]")
    else:
        labels = "".join(f"[vin{i}]" for i in range(len(renditions)))
        filters.append(f"[0:v:0]split={len(renditions)}{labels}")
        for index, (_name, height) in enumerate(renditions):
            filters.append(f"[vin{index}]scale=-2:{height}:flags=lanczos,setsar=1[v{index}]")

    args = [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-y",
        "-i",
        source,
        "-filter_complex",
        ";".join(filters),
    ]
    var_map: list[str] = []
    for index, (name, _height) in enumerate(renditions):
        args.extend(["-map", f"[v{index}]"])
        if has_audio:
            args.extend(["-map", "0:a:0"])
            var_map.append(f"v:{index},a:{index}")
        else:
            var_map.append(f"v:{index}")
        args.extend(
            [
                f"-c:v:{index}", "libx264",
                f"-preset:v:{index}", "medium",
                f"-pix_fmt:v:{index}", "yuv420p",
                f"-b:v:{index}", str(VIDEO_BITRATES.get(_height, 350_000)),
                f"-maxrate:v:{index}", str(VIDEO_BITRATES.get(_height, 350_000)),
                f"-bufsize:v:{index}", str(VIDEO_BITRATES.get(_height, 350_000) * 2),
                f"-sc_threshold:v:{index}", "0",
                f"-force_key_frames:v:{index}", "expr:gte(t,n_forced*6)",
            ]
        )
    if has_audio:
        for index in range(len(renditions)):
            args.extend(
                [
                    f"-c:a:{index}", "aac",
                    f"-b:a:{index}", str(AUDIO_BITRATE),
                    f"-ac:a:{index}", "2",
                    f"-ar:a:{index}", "48000",
                ]
            )
    args.extend(
        [
            "-f", "hls",
            "-hls_time", "6",
            "-hls_playlist_type", "vod",
            "-hls_flags", "independent_segments",
            "-hls_allow_cache", "1",
            "-hls_segment_filename", str(output_dir / "v%v" / "segment_%05d.ts"),
            "-master_pl_name", "master.m3u8",
            "-var_stream_map", " ".join(var_map),
            str(output_dir / "v%v" / "variant.m3u8"),
        ]
    )
    return args


def _publish(temp_dir: Path, final_dir: Path) -> None:
    """Atomically expose a complete directory; restore an older directory on error."""
    final_dir.parent.mkdir(parents=True, exist_ok=True)
    if final_dir.exists() and hls_service.is_hls_output_complete(final_dir):
        shutil.rmtree(temp_dir, ignore_errors=True)
        return

    backup = final_dir.with_name(f".{final_dir.name}.old-{uuid.uuid4().hex}")
    had_old = final_dir.exists()
    if had_old:
        os.replace(final_dir, backup)
    try:
        os.replace(temp_dir, final_dir)
    except Exception:
        if had_old and backup.exists() and not final_dir.exists():
            os.replace(backup, final_dir)
        raise
    if had_old:
        shutil.rmtree(backup, ignore_errors=True)


def transcode(content_id: int, db_path: str | None = None) -> dict[str, str | None]:
    ffmpeg = _tool_path("ffmpeg")
    ffprobe = _tool_path("ffprobe")
    _check_libx264(ffmpeg)

    source = hls_service.get_source_path(content_id, db_path)
    if source is None:
        raise TranscodeError(f"Content ID {content_id} is not an available file in an enabled library")
    original_key = hls_service.source_version_key(source)
    final_dir = hls_service.get_output_dir(content_id, source, db_path=db_path)
    if final_dir is None:
        raise TranscodeError("Could not resolve the HLS output directory")
    if hls_service.is_hls_output_complete(final_dir):
        return {"status": "ready", "manifest_url": hls_service.get_hls_status(content_id, db_path=db_path)["manifest_url"]}

    source_height, has_audio = _probe(ffprobe, source)
    renditions = _renditions(source_height)
    final_dir.parent.mkdir(parents=True, exist_ok=True)
    temp_dir = Path(tempfile.mkdtemp(prefix=f".{final_dir.name}.tmp-", dir=final_dir.parent))
    try:
        for index in range(len(renditions)):
            (temp_dir / f"v{index}").mkdir()
        command = _ffmpeg_command(ffmpeg, source, temp_dir, renditions, has_audio)
        completed = subprocess.run(command, check=False)
        if completed.returncode != 0:
            raise TranscodeError(f"ffmpeg exited with status {completed.returncode}")
        if hls_service.source_version_key(source) != original_key:
            raise TranscodeError("Source changed during transcoding; refusing to publish a stale package")
        if not hls_service.is_hls_output_complete(temp_dir):
            raise TranscodeError("ffmpeg finished, but the master/variant playlists or segments are incomplete")
        _publish(temp_dir, final_dir)
    finally:
        if temp_dir.exists():
            shutil.rmtree(temp_dir, ignore_errors=True)

    status = hls_service.get_hls_status(content_id, db_path=db_path)
    if status["status"] != "ready":
        raise TranscodeError("Published HLS output failed its final completeness check")
    return {"status": "ready", "manifest_url": status["manifest_url"]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--content-id", type=int, required=True, help="ID of one enabled library video")
    parser.add_argument("--db-path", help="Override MARZOUQIFLIX_DB_PATH (default: data/library.db)")
    args = parser.parse_args()
    if args.content_id <= 0:
        parser.error("--content-id must be a positive integer")
    try:
        result = transcode(args.content_id, args.db_path)
    except (TranscodeError, OSError, ValueError) as exc:
        print(f"HLS transcode failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
