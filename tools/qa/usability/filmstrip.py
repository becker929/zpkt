"""6-frame action contact sheet and fast pixel-diff analyzer for /daw/chat usability QA.

Pure Python 3.9+ stdlib with optional `ffmpeg` acceleration (clean pure-Python fallback
when `ffmpeg` is absent).

Exports:
  - capture_filmstrip(...)
  - stitch_contact_sheet(frame_paths, out_png, timestamps_ms=None, ...)
  - compute_pixel_diffs(frame_paths, timestamps_ms=None, ...)
"""

from __future__ import annotations

import shutil
import struct
import subprocess
import tempfile
import time
import zlib
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

DEFAULT_OFFSETS_MS: tuple[int, ...] = (0, 60, 180, 380, 620, 880)
DEFAULT_TILE_SIZE: tuple[int, int] = (215, 466)
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


# ---- Pure-Python minimal PNG reader/writer (8-bit RGB/RGBA/Gray/GrayAlpha) ----------------------


def _paeth_predictor(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def decode_png_rgb(data: bytes) -> tuple[int, int, bytes] | None:
    """Decode an 8-bit non-interlaced PNG (color types 0, 2, 4, 6) into (width, height, rgb_bytes)."""
    if len(data) < 24 or data[:8] != PNG_SIGNATURE:
        return None
    pos = 8
    width = height = bit_depth = color_type = interlace = 0
    idat_chunks: list[bytes] = []
    got_ihdr = False

    while pos + 12 <= len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        ctype = data[pos + 4 : pos + 8]
        cdata_start = pos + 8
        cdata_end = cdata_start + length
        if cdata_end + 4 > len(data):
            break
        cdata = data[cdata_start:cdata_end]
        pos = cdata_end + 4

        if ctype == b"IHDR" and len(cdata) == 13:
            width, height, bit_depth, color_type, _comp, _filt, interlace = struct.unpack(">IIBBBBB", cdata)
            got_ihdr = True
        elif ctype == b"IDAT":
            idat_chunks.append(cdata)
        elif ctype == b"IEND":
            break

    if not got_ihdr or width <= 0 or height <= 0 or bit_depth != 8 or interlace != 0:
        return None
    channels_map = {0: 1, 2: 3, 4: 2, 6: 4}
    bpp = channels_map.get(color_type)
    if bpp is None or not idat_chunks:
        return None

    try:
        raw = zlib.decompress(b"".join(idat_chunks))
    except zlib.error:
        return None

    stride = width * bpp
    if len(raw) < height * (stride + 1):
        return None

    prev_row = bytearray(stride)
    rgb = bytearray(width * height * 3)
    in_off = 0
    out_off = 0

    for _y in range(height):
        ftype = raw[in_off]
        in_off += 1
        row = bytearray(raw[in_off : in_off + stride])
        in_off += stride

        if ftype == 1:  # Sub
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif ftype == 2:  # Up
            for i in range(stride):
                row[i] = (row[i] + prev_row[i]) & 0xFF
        elif ftype == 3:  # Average
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((left + prev_row[i]) >> 1)) & 0xFF
        elif ftype == 4:  # Paeth
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = prev_row[i]
                c = prev_row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + _paeth_predictor(a, b, c)) & 0xFF
        elif ftype != 0:
            return None

        prev_row = row
        if color_type == 2:  # RGB
            rgb[out_off : out_off + stride] = row
            out_off += stride
        elif color_type == 6:  # RGBA -> drop alpha
            for x in range(0, stride, 4):
                rgb[out_off] = row[x]
                rgb[out_off + 1] = row[x + 1]
                rgb[out_off + 2] = row[x + 2]
                out_off += 3
        elif color_type == 0:  # Gray
            for x in range(stride):
                v = row[x]
                rgb[out_off] = v
                rgb[out_off + 1] = v
                rgb[out_off + 2] = v
                out_off += 3
        elif color_type == 4:  # GrayAlpha
            for x in range(0, stride, 2):
                v = row[x]
                rgb[out_off] = v
                rgb[out_off + 1] = v
                rgb[out_off + 2] = v
                out_off += 3

    return (width, height, bytes(rgb))


def encode_png_rgb(width: int, height: int, rgb: bytes) -> bytes:
    """Encode raw 8-bit RGB bytes (width * height * 3) as a valid PNG image."""

    def _chunk(ctype: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(ctype + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)

    stride = width * 3
    rows = bytearray()
    for y in range(height):
        rows.append(0)  # Filter type 0 (None)
        start = y * stride
        rows.extend(rgb[start : start + stride])

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(rows), level=6)
    return PNG_SIGNATURE + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _resize_rgb_nearest(
    src_w: int,
    src_h: int,
    src_rgb: bytes,
    dst_w: int,
    dst_h: int,
) -> bytes:
    """Fast nearest-neighbor RGB resize in pure Python."""
    if src_w == dst_w and src_h == dst_h:
        return src_rgb
    out = bytearray(dst_w * dst_h * 3)
    x_map = [min(src_w - 1, (x * src_w) // dst_w) * 3 for x in range(dst_w)]
    out_off = 0
    for y in range(dst_h):
        sy = min(src_h - 1, (y * src_h) // dst_h)
        row_base = sy * src_w * 3
        for sx3 in x_map:
            idx = row_base + sx3
            out[out_off] = src_rgb[idx]
            out[out_off + 1] = src_rgb[idx + 1]
            out[out_off + 2] = src_rgb[idx + 2]
            out_off += 3
    return bytes(out)


def _decode_for_diff(
    path: Path,
    ffmpeg_bin: str | None,
    max_width: int = 144,
) -> tuple[int, int, bytes] | None:
    """Decode a PNG into a compact RGB24 buffer for fast pixel-diff comparisons."""
    raw_bytes = path.read_bytes()
    if len(raw_bytes) < 24 or raw_bytes[:8] != PNG_SIGNATURE:
        return None

    # Read IHDR dimensions quickly without full decompression
    ihdr_w, ihdr_h = struct.unpack(">II", raw_bytes[16:24])
    if ihdr_w <= 0 or ihdr_h <= 0:
        return None

    # For small images (e.g. unit tests), pure Python is faster than spawning ffmpeg
    if ihdr_w * ihdr_h <= 65_536 or not ffmpeg_bin:
        decoded = decode_png_rgb(raw_bytes)
        if decoded is None:
            return None
        w, h, rgb = decoded
        if w > max_width:
            scale_h = max(1, round(h * (max_width / float(w))))
            return (max_width, scale_h, _resize_rgb_nearest(w, h, rgb, max_width, scale_h))
        return (w, h, rgb)

    dst_w = min(ihdr_w, max_width)
    dst_h = max(1, round(ihdr_h * (dst_w / float(ihdr_w))))
    cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(path),
        "-vf",
        f"scale={dst_w}:{dst_h}",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=10, check=False)
        expected = dst_w * dst_h * 3
        if proc.returncode == 0 and len(proc.stdout) >= expected:
            return (dst_w, dst_h, proc.stdout[:expected])
    except Exception:
        pass

    decoded = decode_png_rgb(raw_bytes)
    if decoded is None:
        return None
    w, h, rgb = decoded
    if w > max_width:
        scale_h = max(1, round(h * (max_width / float(w))))
        return (max_width, scale_h, _resize_rgb_nearest(w, h, rgb, max_width, scale_h))
    return (w, h, rgb)


def _rgb_diff_pct(a: bytes, b: bytes, channel_sum_threshold: int = 15) -> float:
    """Return percentage [0.0, 100.0] of RGB pixels whose L1 color delta exceeds threshold."""
    if a == b:
        return 0.0
    n_bytes = min(len(a), len(b))
    total_pixels = n_bytes // 3
    if total_pixels <= 0:
        return 0.0
    changed = 0
    for i in range(0, total_pixels * 3, 3):
        dr = a[i] - b[i]
        dg = a[i + 1] - b[i + 1]
        db = a[i + 2] - b[i + 2]
        if (dr if dr >= 0 else -dr) + (dg if dg >= 0 else -dg) + (db if db >= 0 else -db) > channel_sum_threshold:
            changed += 1
    return round((changed * 100.0) / total_pixels, 4)


def compute_pixel_diffs(
    frame_paths: Sequence[Path],
    timestamps_ms: Sequence[int] | None = None,
    *,
    channel_sum_threshold: int = 15,
    use_ffmpeg: bool = True,
) -> list[dict[str, Any]]:
    """Compute per-frame `changed_pixels_pct` vs frame 0 and `delta_from_prev_pct` vs frame i-1."""
    paths = [Path(p) for p in frame_paths]
    if not paths:
        return []

    ffmpeg_bin = shutil.which("ffmpeg") if use_ffmpeg else None
    raw_files = [p.read_bytes() if p.is_file() else b"" for p in paths]
    decoded_cache: dict[int, tuple[int, int, bytes] | None] = {}

    def _get_decoded(idx: int) -> tuple[int, int, bytes] | None:
        if idx not in decoded_cache:
            decoded_cache[idx] = _decode_for_diff(paths[idx], ffmpeg_bin) if paths[idx].is_file() else None
        return decoded_cache[idx]

    results: list[dict[str, Any]] = []
    for idx, _p in enumerate(paths):
        ts = int(timestamps_ms[idx]) if timestamps_ms and idx < len(timestamps_ms) else idx * 100
        if idx == 0:
            results.append(
                {
                    "frame_index": 0,
                    "timestamp_ms": ts,
                    "changed_pixels_pct": 0.0,
                    "delta_from_prev_pct": 0.0,
                }
            )
            continue

        # Fast path: identical PNG bytes mean 0.0% pixel diff
        if raw_files[idx] == raw_files[0]:
            vs_zero = 0.0
        else:
            d0 = _get_decoded(0)
            di = _get_decoded(idx)
            if d0 is not None and di is not None and d0[0] == di[0] and d0[1] == di[1]:
                vs_zero = _rgb_diff_pct(d0[2], di[2], channel_sum_threshold=channel_sum_threshold)
            else:
                vs_zero = 0.0

        if raw_files[idx] == raw_files[idx - 1]:
            vs_prev = 0.0
        else:
            dp = _get_decoded(idx - 1)
            di = _get_decoded(idx)
            if dp is not None and di is not None and dp[0] == di[0] and dp[1] == di[1]:
                vs_prev = _rgb_diff_pct(dp[2], di[2], channel_sum_threshold=channel_sum_threshold)
            else:
                vs_prev = 0.0

        results.append(
            {
                "frame_index": idx,
                "timestamp_ms": ts,
                "changed_pixels_pct": vs_zero,
                "delta_from_prev_pct": vs_prev,
            }
        )

    return results


def _stitch_pure_python(
    frame_paths: Sequence[Path],
    out_png: Path,
    *,
    cols: int,
    rows: int,
    tile_size: tuple[int, int],
) -> dict[str, Any]:
    """Pure-Python fallback contact-sheet stitcher when ffmpeg is unavailable."""
    tw, th = tile_size
    decoded_frames: list[bytes] = []
    for p in frame_paths[: cols * rows]:
        dec = decode_png_rgb(p.read_bytes()) if p.is_file() else None
        if dec is None:
            return {"stitched": False, "method": "pure_python_decode_failed"}
        w, h, rgb = dec
        decoded_frames.append(_resize_rgb_nearest(w, h, rgb, tw, th))

    if not decoded_frames:
        return {"stitched": False, "method": "empty"}

    grid_w = cols * tw
    grid_h = rows * th
    canvas = bytearray(b"\x18\x18\x18" * (grid_w * grid_h))
    for idx, tile_rgb in enumerate(decoded_frames):
        r = idx // cols
        c = idx % cols
        x0 = c * tw
        y0 = r * th
        for y in range(th):
            dst_off = ((y0 + y) * grid_w + x0) * 3
            src_off = y * tw * 3
            canvas[dst_off : dst_off + tw * 3] = tile_rgb[src_off : src_off + tw * 3]

    out_png.parent.mkdir(parents=True, exist_ok=True)
    out_png.write_bytes(encode_png_rgb(grid_w, grid_h, bytes(canvas)))
    return {
        "stitched": True,
        "method": "pure_python",
        "width": grid_w,
        "height": grid_h,
        "frames": len(decoded_frames),
        "layout": f"{cols}x{rows}",
    }


def stitch_contact_sheet(
    frame_paths: Sequence[Path],
    out_png: Path,
    timestamps_ms: Sequence[int] | None = None,
    *,
    cols: int = 3,
    rows: int = 2,
    tile_size: tuple[int, int] = DEFAULT_TILE_SIZE,
    use_ffmpeg: bool = True,
) -> dict[str, Any]:
    """Tile up to 6 PNG frames into a single compact composite contact-sheet PNG."""
    paths = [Path(p) for p in frame_paths if Path(p).is_file()][: cols * rows]
    out_png = Path(out_png)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    if not paths:
        return {"stitched": False, "method": "no_frames", "frames": 0}

    tw, th = tile_size
    n = len(paths)
    ffmpeg_bin = shutil.which("ffmpeg") if use_ffmpeg else None

    if ffmpeg_bin:
        cmd: list[str] = [ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error"]
        for p in paths:
            cmd.extend(["-i", str(p)])
        # Build universal filtergraph (scale + pad + concat + tile) requiring no libfreetype
        scale_parts: list[str] = []
        concat_inputs: list[str] = []
        for idx in range(n):
            scale_parts.append(
                f"[{idx}:v]scale={tw}:{th}:force_original_aspect_ratio=decrease,"
                f"pad={tw}:{th}:(ow-iw)/2:(oh-ih)/2:color=#141414,setsar=1[v{idx}]"
            )
            concat_inputs.append(f"[v{idx}]")
        filter_complex = (
            ";".join(scale_parts)
            + f";{''.join(concat_inputs)}concat=n={n}:v=1:a=0,"
            + f"tile={cols}x{rows}:padding=2:margin=2:color=#222222[out]"
        )
        cmd.extend(["-filter_complex", filter_complex, "-map", "[out]", "-frames:v", "1", str(out_png)])
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=20, check=False)
            if proc.returncode == 0 and out_png.is_file() and out_png.stat().st_size > 24:
                raw = out_png.read_bytes()
                out_w, out_h = struct.unpack(">II", raw[16:24]) if raw[:8] == PNG_SIGNATURE else (0, 0)
                return {
                    "stitched": True,
                    "method": "ffmpeg",
                    "width": out_w,
                    "height": out_h,
                    "frames": n,
                    "layout": f"{cols}x{rows}",
                    "timestamps_ms": list(timestamps_ms[:n]) if timestamps_ms else [],
                }
        except Exception:
            pass

    # Fallback 1: pure-Python PNG grid stitching
    py_res = _stitch_pure_python(paths, out_png, cols=cols, rows=rows, tile_size=tile_size)
    if py_res.get("stitched"):
        py_res["timestamps_ms"] = list(timestamps_ms[:n]) if timestamps_ms else []
        return py_res

    # Fallback 2: copy last available frame so callers still have a valid file
    out_png.write_bytes(paths[-1].read_bytes())
    return {
        "stitched": False,
        "method": "copy_last_fallback",
        "frames": n,
        "timestamps_ms": list(timestamps_ms[:n]) if timestamps_ms else [],
    }


def capture_filmstrip(
    cdp: Any,
    out_dir: Path,
    *,
    frame0_png: bytes | None = None,
    offsets_ms: Sequence[int] = DEFAULT_OFFSETS_MS,
    out_png: Path | None = None,
    tile_size: tuple[int, int] = DEFAULT_TILE_SIZE,
    keep_frames: bool = False,
    action_fn: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    """Capture a timed sequence of PNG screenshots, compute pixel diffs, and stitch filmstrip.png."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    filmstrip_path = Path(out_png) if out_png is not None else (out_dir / "filmstrip.png")
    offsets = tuple(int(o) for o in offsets_ms) or DEFAULT_OFFSETS_MS

    frame_bytes_list: list[bytes] = []
    actual_ts: list[int] = []

    # Frame 0: baseline before action / fault injection
    f0 = frame0_png if frame0_png is not None else cdp.screenshot_png()
    frame_bytes_list.append(f0)
    actual_ts.append(0)

    # Execute fault injection / probe action immediately after Frame 0
    action_result: Any = None
    if action_fn is not None:
        action_result = action_fn()

    t_start = time.monotonic()
    for target_ms in offsets[1:]:
        remaining = (target_ms / 1000.0) - (time.monotonic() - t_start)
        if remaining > 0.0:
            time.sleep(remaining)
        frame_bytes_list.append(cdp.screenshot_png())
        actual_ts.append(round((time.monotonic() - t_start) * 1000.0))

    def _process_in_dir(frames_dir: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        frame_paths: list[Path] = []
        for idx, raw in enumerate(frame_bytes_list):
            fp = frames_dir / f"frame_{idx:02d}.png"
            fp.write_bytes(raw)
            frame_paths.append(fp)
        diffs = compute_pixel_diffs(frame_paths, actual_ts)
        stitch = stitch_contact_sheet(frame_paths, filmstrip_path, actual_ts, tile_size=tile_size)
        return diffs, stitch

    if keep_frames:
        fdir = out_dir / "_frames"
        fdir.mkdir(parents=True, exist_ok=True)
        pixel_diffs, stitch_info = _process_in_dir(fdir)
    else:
        with tempfile.TemporaryDirectory(prefix="zpkt_filmstrip_") as tmp:
            pixel_diffs, stitch_info = _process_in_dir(Path(tmp))

    max_diff = max((float(d.get("changed_pixels_pct", 0.0)) for d in pixel_diffs), default=0.0)
    return {
        "filmstrip_path": str(filmstrip_path),
        "frame_count": len(frame_bytes_list),
        "timestamps_ms": actual_ts,
        "pixel_diffs": pixel_diffs,
        "max_changed_pixels_pct": round(max_diff, 4),
        "last_frame_png": frame_bytes_list[-1],
        "stitch_info": stitch_info,
        "action_result": action_result,
    }
