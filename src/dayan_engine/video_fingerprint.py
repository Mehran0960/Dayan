"""Perceptual video fingerprints for cross-post duplicate prevention."""
from __future__ import annotations

import hashlib
import io
import math
import subprocess
from pathlib import Path
from statistics import median
from typing import Iterable

from PIL import Image, ImageOps

ALGORITHM = "phash32x32_8x8_v1"
SAMPLE_POSITIONS = (0.12, 0.30, 0.50, 0.70, 0.88)
MAX_FRAME_HAMMING_DISTANCE = 10
MIN_MATCHING_FRAMES = 4
MAX_MATCHING_FRAME_MEAN_DISTANCE = 8.5


def _dct_low_frequencies(values: list[float], count: int = 8) -> list[float]:
    size = len(values)
    result: list[float] = []
    for frequency in range(count):
        total = sum(
            value * math.cos(math.pi * (2 * position + 1) * frequency / (2 * size))
            for position, value in enumerate(values)
        )
        scale = math.sqrt(1.0 / size) if frequency == 0 else math.sqrt(2.0 / size)
        result.append(total * scale)
    return result


def perceptual_hash_image(image_bytes: bytes) -> str:
    """Return a 64-bit pHash for one encoded image frame."""
    with Image.open(io.BytesIO(image_bytes)) as source:
        image = ImageOps.fit(source.convert("L"), (32, 32))
        pixels = list(image.getdata())
    horizontal = [
        _dct_low_frequencies([float(value) for value in pixels[y * 32:(y + 1) * 32]])
        for y in range(32)
    ]
    coefficients: list[list[float]] = []
    for vertical_frequency in range(8):
        row = []
        for horizontal_frequency in range(8):
            column = [horizontal[y][horizontal_frequency] for y in range(32)]
            row.append(_dct_low_frequencies(column)[vertical_frequency])
        coefficients.append(row)
    ac_values = [
        coefficients[y][x]
        for y in range(8) for x in range(8)
        if x != 0 or y != 0
    ]
    threshold = median(ac_values)
    bits = 0
    for y in range(8):
        for x in range(8):
            bits = (bits << 1) | (1 if coefficients[y][x] >= threshold else 0)
    return f"{bits:016x}"


def compute_video_fingerprint(
    video_path: str | Path,
    duration_seconds: float,
    *,
    ffmpeg_binary: str = "ffmpeg",
) -> dict:
    """Hash a local video without storing its bytes or any source CDN URL."""
    path = Path(video_path)
    if not path.is_file() or path.stat().st_size <= 0:
        raise ValueError("Video file is missing or empty.")
    duration = float(duration_seconds)
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("Video duration must be positive and finite.")
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    frame_hashes = []
    for ratio in SAMPLE_POSITIONS:
        timestamp = min(max(duration - 0.05, 0.0), duration * ratio)
        command = [
            ffmpeg_binary, "-hide_banner", "-loglevel", "error",
            "-ss", f"{timestamp:.3f}", "-i", str(path),
            "-frames:v", "1",
            "-vf",
            "scale=32:32:force_original_aspect_ratio=decrease,"
            "pad=32:32:(ow-iw)/2:(oh-ih)/2,setsar=1,format=gray",
            "-f", "image2pipe", "-vcodec", "png", "pipe:1",
        ]
        try:
            result = subprocess.run(command, capture_output=True, check=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError("Video frame fingerprint extraction failed.") from exc
        if not result.stdout:
            raise RuntimeError("Video frame fingerprint extraction returned no image.")
        frame_hashes.append(perceptual_hash_image(result.stdout))
    return {"algorithm": ALGORITHM, "sha256": digest.hexdigest(), "frame_hashes": frame_hashes}


def _fingerprint_from_history_row(row: dict) -> dict | None:
    candidate = row.get("fingerprint") if isinstance(row, dict) else None
    if not isinstance(candidate, dict) and isinstance(row, dict):
        candidate = row
    if not isinstance(candidate, dict) or candidate.get("algorithm") != ALGORITHM:
        return None
    hashes = candidate.get("frame_hashes")
    if not isinstance(hashes, list) or len(hashes) != len(SAMPLE_POSITIONS):
        return None
    try:
        for value in hashes:
            if len(str(value)) != 16:
                return None
            int(str(value), 16)
    except (TypeError, ValueError):
        return None
    return candidate


def find_near_duplicate(
    fingerprint: dict,
    history: Iterable[dict],
    *,
    max_frame_distance: int = MAX_FRAME_HAMMING_DISTANCE,
    min_matching_frames: int = MIN_MATCHING_FRAMES,
    max_mean_distance: float = MAX_MATCHING_FRAME_MEAN_DISTANCE,
) -> dict | None:
    """Find a previously published clip with an exact or strong visual match."""
    if not isinstance(fingerprint, dict) or fingerprint.get("algorithm") != ALGORITHM:
        return None
    current_sha = str(fingerprint.get("sha256") or "")
    current_hashes = fingerprint.get("frame_hashes")
    if not isinstance(current_hashes, list) or len(current_hashes) != len(SAMPLE_POSITIONS):
        return None
    try:
        current_values = [int(str(value), 16) for value in current_hashes]
    except (TypeError, ValueError):
        return None
    for row in history:
        if not isinstance(row, dict):
            continue
        previous = _fingerprint_from_history_row(row)
        if previous is None:
            continue
        if current_sha and current_sha == str(previous.get("sha256") or ""):
            return {**row, "match_type": "exact_sha256", "frame_distances": [0] * len(SAMPLE_POSITIONS)}
        try:
            previous_values = [int(str(value), 16) for value in previous["frame_hashes"]]
        except (TypeError, ValueError):
            continue
        distances = [(left ^ right).bit_count() for left, right in zip(current_values, previous_values)]
        matching = [distance for distance in distances if distance <= max_frame_distance]
        if len(matching) >= min_matching_frames and sum(matching) / len(matching) <= max_mean_distance:
            return {**row, "match_type": "perceptual_frames", "frame_distances": distances}
    return None
