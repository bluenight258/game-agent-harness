"""视口截图调用、非写盘内存帧巡检与 PNG/GIF 魔数/分辨率/亮度阈值校验（viewport_capture.py）。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import io
import math
from pathlib import Path
import struct
from typing import TYPE_CHECKING, Any, Literal
import zlib

from godot_harness.studio.models import StudioValidationError

if TYPE_CHECKING:
    from godot_harness.adapters.base import GodotEngineAdapter

PNG_MAGIC: bytes = b"\x89PNG\r\n\x1a\n"
GIF89A_MAGIC: bytes = b"GIF89a"
MIN_VIEWPORT_WIDTH: int = 320
MIN_VIEWPORT_HEIGHT: int = 200
LUMA_MEAN_THRESHOLD: float = 2.0
LUMA_STD_THRESHOLD: float = 1.0
_MAX_CAPTURE_READ_BYTES: int = 16 * 1024 * 1024

VALID_CAPTURE_ANGLES: tuple[str, ...] = ("current", "iso_overview", "topdown_check", "entry_pov")


class ViewportCaptureError(StudioValidationError):
    """视口截图或图像帧 QA 校验失败异常。"""

    def __init__(
        self,
        message: str,
        *,
        code: str = "VIEWPORT_QA_FAILED",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, details=details)


def compute_camera_pose_3d(
    bounds_m: Mapping[str, Any] | None,
    angle: str = "iso_overview",
) -> dict[str, Any] | None:
    """根据 Godot 3D 右手系 Y-up 米制包围盒 `bounds_m` 计算标准观察机位。"""
    if angle == "current":
        return None
    bmin = [float(v) for v in (bounds_m or {}).get("min", [-9.0, 0.0, -7.0])]
    bmax = [float(v) for v in (bounds_m or {}).get("max", [9.0, 4.0, 7.0])]
    cx = (bmin[0] + bmax[0]) * 0.5
    cy = (bmin[1] + bmax[1]) * 0.5
    cz = (bmin[2] + bmax[2]) * 0.5
    sx = max(4.0, bmax[0] - bmin[0])
    sy = max(2.6, bmax[1] - bmin[1])
    sz = max(4.0, bmax[2] - bmin[2])
    span = math.hypot(sx, sz)

    if angle == "topdown_check":
        pos = [cx, bmax[1] + max(9.0, span * 0.92), cz + 0.05]
        rot = [-88.0, 0.0, 0.0]
    elif angle == "entry_pov":
        pos = [cx, bmin[1] + 1.75, bmax[2] + max(2.8, sz * 0.28)]
        dx, dy, dz = cx - pos[0], (bmin[1] + min(2.4, sy * 0.45)) - pos[1], cz - pos[2]
        horiz = max(1e-3, math.hypot(dx, dz))
        yaw = math.degrees(math.atan2(-dx, -dz))
        pitch = math.degrees(math.atan2(dy, horiz))
        rot = [pitch, yaw, 0.0]
    else:
        # iso_overview: 西南偏前高空 (+Z, -X, +Y) 俯瞰建筑中心
        dist = max(7.8, span * 0.78)
        pos = [cx - dist * 0.68, bmax[1] + max(4.6, sy * 0.95), cz + dist * 0.72]
        dx, dy, dz = cx - pos[0], cy - pos[1], cz - pos[2]
        horiz = max(1e-3, math.hypot(dx, dz))
        yaw = math.degrees(math.atan2(-dx, -dz))
        pitch = math.degrees(math.atan2(dy, horiz))
        rot = [pitch, yaw, 0.0]

    return {
        "position": [round(v, 3) for v in pos],
        "rotation_degrees": [round(v, 2) for v in rot],
        "look_at": [round(cx, 3), round(cy, 3), round(cz, 3)],
    }


def compute_camera_pose_2d(
    bounds_2d_px: Mapping[str, Any] | None = None,
    *,
    zoom: Sequence[float] = (1.0, 1.0),
) -> dict[str, Any]:
    """计算 Godot 2D Y-down 相机位姿。"""
    bmin = [float(v) for v in (bounds_2d_px or {}).get("min", [0.0, 0.0])]
    bmax = [float(v) for v in (bounds_2d_px or {}).get("max", [1280.0, 720.0])]
    return {
        "position": [round((bmin[0] + bmax[0]) * 0.5, 1), round((bmin[1] + bmax[1]) * 0.5, 1)],
        "zoom": [round(float(zoom[0]), 3), round(float(zoom[1]), 3)],
    }


def _decode_png_luma_pure_python(png_bytes: bytes) -> dict[str, float] | None:
    if len(png_bytes) < 33 or not png_bytes.startswith(PNG_MAGIC):
        return None
    pos = 8
    pw = ph = 0
    bit_depth = color_type = interlace = -1
    idat_parts: list[bytes] = []
    n_bytes = len(png_bytes)
    while pos + 12 <= n_bytes:
        clen = struct.unpack(">I", png_bytes[pos : pos + 4])[0]
        ctype = png_bytes[pos + 4 : pos + 8]
        cdata_start = pos + 8
        cdata_end = cdata_start + clen
        if cdata_end + 4 > n_bytes:
            break
        if ctype == b"IHDR" and clen >= 13:
            pw, ph, bit_depth, color_type, _cm, _fm, interlace = struct.unpack(
                ">IIBBBBB", png_bytes[cdata_start : cdata_start + 13]
            )
        elif ctype == b"IDAT":
            idat_parts.append(png_bytes[cdata_start:cdata_end])
        elif ctype == b"IEND":
            break
        pos = cdata_end + 4

    if pw <= 0 or ph <= 0:
        return None
    bpp_map = {0: 1, 2: 3, 4: 2, 6: 4}
    if bit_depth != 8 or interlace != 0 or color_type not in bpp_map or not idat_parts:
        return {"luma_mean": -1.0, "luma_std": -1.0, "width": int(pw), "height": int(ph)}

    bpp = bpp_map[color_type]
    stride = pw * bpp
    expected = (stride + 1) * ph
    if expected > 64 * 1024 * 1024:
        return {"luma_mean": -1.0, "luma_std": -1.0, "width": int(pw), "height": int(ph)}
    try:
        raw = zlib.decompress(b"".join(idat_parts))
    except zlib.error:
        return None
    if len(raw) < expected:
        return None

    row_step = max(1, ph // 180)
    col_step = max(1, pw // 180)
    prev = bytearray(stride)
    cur = bytearray(stride)
    count = 0
    total = 0.0
    total_sq = 0.0
    offset = 0
    for y in range(ph):
        ftype = raw[offset]
        offset += 1
        row_in = raw[offset : offset + stride]
        offset += stride
        if ftype == 0:
            cur[:] = row_in
        elif ftype == 1:
            for i in range(stride):
                left = cur[i - bpp] if i >= bpp else 0
                cur[i] = (row_in[i] + left) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                cur[i] = (row_in[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                left = cur[i - bpp] if i >= bpp else 0
                cur[i] = (row_in[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                a = cur[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                cur[i] = (row_in[i] + pr) & 0xFF
        else:
            return {"luma_mean": -1.0, "luma_std": -1.0, "width": int(pw), "height": int(ph)}

        if y % row_step == 0:
            for x in range(0, pw, col_step):
                idx = x * bpp
                lum = 0.299 * cur[idx] + 0.587 * cur[idx + 1] + 0.114 * cur[idx + 2] if bpp >= 3 else float(cur[idx])
                total += lum
                total_sq += lum * lum
                count += 1
        prev, cur = cur, prev

    if count <= 0:
        return {"luma_mean": 0.0, "luma_std": 0.0, "width": int(pw), "height": int(ph)}
    mean = total / count
    var = max(0.0, total_sq / count - mean * mean)
    return {
        "luma_mean": round(mean, 2),
        "luma_std": round(math.sqrt(var), 2),
        "width": int(pw),
        "height": int(ph),
    }


def compute_png_luma_stats(png_bytes: bytes) -> dict[str, float]:
    """计算 PNG 图像亮度均值 (0..255) 与标准差。"""
    if not isinstance(png_bytes, (bytes, bytearray)) or not bytes(png_bytes).startswith(PNG_MAGIC):
        return {"luma_mean": 0.0, "luma_std": 0.0, "width": 0, "height": 0}
    try:
        from PIL import Image, ImageStat  # type: ignore

        with Image.open(io.BytesIO(png_bytes)) as im:
            gray = im.convert("L")
            stat = ImageStat.Stat(gray)
            return {
                "luma_mean": round(float(stat.mean[0]), 2),
                "luma_std": round(float(stat.stddev[0]), 2),
                "width": int(im.width),
                "height": int(im.height),
            }
    except Exception:
        decoded = _decode_png_luma_pure_python(bytes(png_bytes))
        if decoded is not None:
            return decoded
        return {"luma_mean": 0.0, "luma_std": 0.0, "width": 0, "height": 0}


def validate_viewport_png(
    png_bytes: bytes,
    *,
    min_width: int = MIN_VIEWPORT_WIDTH,
    min_height: int = MIN_VIEWPORT_HEIGHT,
    min_luma_mean: float = LUMA_MEAN_THRESHOLD,
    min_luma_std: float = LUMA_STD_THRESHOLD,
    strict: bool = False,
) -> dict[str, Any]:
    """校验内存 PNG 帧：魔数头、最小分辨率、非全黑/非纯色均值与方差。"""
    if not isinstance(png_bytes, (bytes, bytearray)) or not bytes(png_bytes).startswith(PNG_MAGIC):
        res = {
            "valid": False,
            "code": "INVALID_PNG_MAGIC",
            "width": 0,
            "height": 0,
            "luma_mean": 0.0,
            "luma_std": 0.0,
            "error": "PNG 魔数头校验失败（期望 b'\\x89PNG\\r\\n\\x1a\\n'）。",
        }
        if strict:
            raise ViewportCaptureError(res["error"], code=res["code"], details=res)
        return res

    stats = compute_png_luma_stats(bytes(png_bytes))
    w = int(stats["width"])
    h = int(stats["height"])
    l_mean = float(stats["luma_mean"])
    l_std = float(stats["luma_std"])

    if w < min_width or h < min_height:
        res = {
            "valid": False,
            "code": "INVALID_VIEWPORT_RESOLUTION",
            "width": w,
            "height": h,
            "luma_mean": l_mean,
            "luma_std": l_std,
            "error": f"视口分辨率 {w}×{h} 低于最小阈值 {min_width}×{min_height}。",
        }
        if strict:
            raise ViewportCaptureError(res["error"], code=res["code"], details=res)
        return res

    if l_mean <= min_luma_mean or l_std <= min_luma_std:
        res = {
            "valid": False,
            "code": "BLACK_OR_FLAT_FRAME",
            "width": w,
            "height": h,
            "luma_mean": l_mean,
            "luma_std": l_std,
            "error": f"检测到全黑或纯色无效帧（luma_mean={l_mean}, luma_std={l_std}）。",
        }
        if strict:
            raise ViewportCaptureError(res["error"], code=res["code"], details=res)
        return res

    return {
        "valid": True,
        "code": "OK",
        "width": w,
        "height": h,
        "luma_mean": l_mean,
        "luma_std": l_std,
        "bytes": len(png_bytes),
        "error": None,
    }


def inspect_frame_luma(
    frame_input: bytes | bytearray | str | Path,
    *,
    min_width: int = MIN_VIEWPORT_WIDTH,
    min_height: int = MIN_VIEWPORT_HEIGHT,
    min_luma_mean: float = LUMA_MEAN_THRESHOLD,
    min_luma_std: float = LUMA_STD_THRESHOLD,
) -> dict[str, Any]:
    """统一巡检 PNG 或 GIF89a 帧（支持内存 bytes 或本地文件），校验魔数、分辨率与非全黑方差。"""
    if isinstance(frame_input, (str, Path)):
        p = Path(frame_input)
        if not p.is_file():
            return {"valid": False, "code": "FILE_NOT_FOUND", "error": f"文件不存在：{p}"}
        if p.stat().st_size > _MAX_CAPTURE_READ_BYTES:
            return {"valid": False, "code": "FILE_TOO_LARGE", "error": "图像体积超出上限 16 MiB。"}
        raw = p.read_bytes()
    else:
        raw = bytes(frame_input)

    if raw.startswith(PNG_MAGIC):
        out = validate_viewport_png(
            raw,
            min_width=min_width,
            min_height=min_height,
            min_luma_mean=min_luma_mean,
            min_luma_std=min_luma_std,
            strict=False,
        )
        out["format"] = "PNG"
        return out

    if raw.startswith(GIF89A_MAGIC):
        try:
            from PIL import Image, ImageStat  # type: ignore

            with Image.open(io.BytesIO(raw)) as im:
                n_frames = int(getattr(im, "n_frames", 1))
                w, h = im.size
                frame_stats: list[dict[str, float]] = []
                for idx in range(n_frames):
                    im.seek(idx)
                    gray = im.convert("L")
                    st = ImageStat.Stat(gray)
                    lm = round(float(st.mean[0]), 2)
                    ls = round(float(st.stddev[0]), 2)
                    frame_stats.append({"frame": idx, "luma_mean": lm, "luma_std": ls})
                    if lm <= min_luma_mean or ls <= min_luma_std:
                        return {
                            "valid": False,
                            "format": "GIF89a",
                            "code": "BLACK_OR_FLAT_FRAME",
                            "frames": n_frames,
                            "width": w,
                            "height": h,
                            "failed_frame": idx,
                            "luma_mean": lm,
                            "luma_std": ls,
                            "error": f"GIF 第 {idx} 帧全黑或纯色无效（luma_mean={lm}, luma_std={ls}）。",
                        }
                return {
                    "valid": n_frames >= 1,
                    "format": "GIF89a",
                    "code": "OK",
                    "frames": n_frames,
                    "width": w,
                    "height": h,
                    "bytes": len(raw),
                    "frame_stats": frame_stats,
                    "error": None,
                }
        except Exception as exc:
            return {"valid": False, "format": "GIF89a", "code": "INVALID_GIF", "error": str(exc)}

    return {
        "valid": False,
        "format": "UNKNOWN",
        "code": "INVALID_IMAGE_MAGIC",
        "error": "未知图像魔数头（仅支持 PNG 与 GIF89a）。",
    }


def capture_viewport_png(
    adapter: GodotEngineAdapter | Any,
    *,
    dimension: Literal["2d", "3d"] = "3d",
    camera_pose: Mapping[str, Any] | None = None,
    bounds_m: Mapping[str, Any] | None = None,
    angle: str = "iso_overview",
    width: int = 960,
    height: int = 540,
) -> dict[str, Any]:
    """调用适配器 `capture_viewport()` 获取内存态 PNG 并完成 QA 校验（零写盘）。"""
    w = max(MIN_VIEWPORT_WIDTH, min(2560, int(width)))
    h = max(MIN_VIEWPORT_HEIGHT, min(1440, int(height)))
    eff_pose = dict(camera_pose) if camera_pose is not None else (
        compute_camera_pose_3d(bounds_m, angle) if dimension == "3d" else compute_camera_pose_2d()
    )
    png_bytes = adapter.capture_viewport(
        dimension=dimension,
        camera_pose=eff_pose,
        width=w,
        height=h,
    )
    qa = validate_viewport_png(png_bytes, strict=True)
    return {
        "ok": True,
        "dimension": dimension,
        "angle": angle,
        "camera_pose": eff_pose,
        "png_bytes": png_bytes,
        "width": qa["width"],
        "height": qa["height"],
        "luma_mean": qa["luma_mean"],
        "luma_std": qa["luma_std"],
        "bytes": len(png_bytes),
        "resources_written": 0,
    }


# ---------------------------------------------------------------------------
# 离线软件 2D / 3D 实时预览渲染器（纯 Python + Pillow，零写盘）
# ---------------------------------------------------------------------------


def _encode_rgb_png_pure(width: int, height: int, rgb_bytes: bytes) -> bytes:
    stride = width * 3
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        start = y * stride
        raw.extend(rgb_bytes[start : start + stride])
    compressed = zlib.compress(bytes(raw), level=6)

    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return PNG_MAGIC + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", compressed) + _chunk(b"IEND", b"")


def _kind_rgb_preview(kind: str) -> tuple[int, int, int]:
    palette = {
        "wall": (148, 198, 232),
        "wall_boolean": (132, 186, 238),
        "wall_lintel": (118, 168, 214),
        "wall_sill": (122, 174, 218),
        "curved_wall": (68, 188, 212),
        "curved_wall_boolean": (68, 188, 212),
        "arch": (168, 139, 250),
        "floor": (34, 54, 84),
        "floor_boolean": (42, 66, 98),
        "roof": (52, 72, 108),
        "pillar": (132, 146, 248),
        "cover": (56, 189, 248),
        "door_frame": (245, 180, 62),
        "window_frame": (96, 196, 244),
        "stair": (52, 211, 153),
        "stair_railing": (245, 158, 11),
        "opening_railing": (251, 191, 36),
        "prop": (245, 158, 11),
        "custom": (245, 158, 11),
        "light": (253, 224, 71),
        "player_start": (16, 185, 129),
        "spawn": (16, 185, 129),
        "target": (244, 63, 94),
    }
    return palette.get(kind, (125, 175, 220))


def render_offline_3d_preview_png(
    nodes_3d: Sequence[Mapping[str, Any]],
    bounds_m: Mapping[str, Any] | None = None,
    *,
    camera_pose: Mapping[str, Any] | None = None,
    width: int = 640,
    height: int = 360,
    title: str = "GODOT 3D PREVIEW",
) -> bytes:
    """确定性离线 Godot 3D 右手系 Y-up 软件投影渲染器（支持 CSG/Node3D 白盒列表）。"""
    w = max(MIN_VIEWPORT_WIDTH, min(1920, int(width)))
    h = max(MIN_VIEWPORT_HEIGHT, min(1080, int(height)))

    bmin = [float(v) for v in (bounds_m or {}).get("min", [-9.0, 0.0, -7.0])]
    bmax = [float(v) for v in (bounds_m or {}).get("max", [9.0, 4.0, 7.0])]
    cx = (bmin[0] + bmax[0]) * 0.5
    cy = (bmin[1] + bmax[1]) * 0.5
    cz = (bmin[2] + bmax[2]) * 0.5
    span = max(6.0, math.hypot(bmax[0] - bmin[0], bmax[2] - bmin[2]) + (bmax[1] - bmin[1]) * 0.45)

    # 从 camera_pose 计算相机基向量（Godot Y-up: +X 右, +Y 上, -Z 前）
    cam_pos = (camera_pose or {}).get("position") or [cx - span * 0.65, cy + span * 0.55, cz + span * 0.65]
    look_at = (camera_pose or {}).get("look_at") or [cx, cy, cz]
    fx = float(look_at[0]) - float(cam_pos[0])
    fy = float(look_at[1]) - float(cam_pos[1])
    fz = float(look_at[2]) - float(cam_pos[2])
    fn = max(1e-6, math.sqrt(fx * fx + fy * fy + fz * fz))
    fwd = (fx / fn, fy / fn, fz / fn)
    # cam_dir 指向相机（深度越大越近）
    cam_dir = (-fwd[0], -fwd[1], -fwd[2])
    # right = fwd x (0, 1, 0)
    rx = fwd[1] * 0.0 - fwd[2] * 1.0
    ry = fwd[2] * 0.0 - fwd[0] * 0.0
    rz = fwd[0] * 1.0 - fwd[1] * 0.0
    rn = math.sqrt(rx * rx + ry * ry + rz * rz)
    if rn < 1e-4:
        right_vec = (1.0, 0.0, 0.0)
    else:
        right_vec = (rx / rn, ry / rn, rz / rn)
    # up = right x fwd
    up_vec = (
        right_vec[1] * fwd[2] - right_vec[2] * fwd[1],
        right_vec[2] * fwd[0] - right_vec[0] * fwd[2],
        right_vec[0] * fwd[1] - right_vec[1] * fwd[0],
    )
    scale_px = min(w * 0.78, h * 0.72) / span

    def _project(px: float, py: float, pz: float) -> tuple[float, float, float]:
        vx, vy, vz = px - cx, py - cy, pz - cz
        sx = w * 0.5 + (vx * right_vec[0] + vy * right_vec[1] + vz * right_vec[2]) * scale_px
        sy = h * 0.54 - (vx * up_vec[0] + vy * up_vec[1] + vz * up_vec[2]) * scale_px
        depth = vx * cam_dir[0] + vy * cam_dir[1] + vz * cam_dir[2]
        return (sx, sy, depth)

    def _box_faces(spec: Mapping[str, Any]) -> list[tuple[float, list[tuple[float, float]], tuple[int, int, int], tuple[int, int, int]]]:
        pos = spec.get("position") or [0.0, 0.0, 0.0]
        rot = spec.get("rotation_degrees") or [0.0, 0.0, 0.0]
        sz = spec.get("size") or spec.get("size_m") or [1.0, 1.0, 1.0]
        if "radius" in spec and "height" in spec and "size" not in spec:
            d = float(spec["radius"]) * 2.0
            sz = [d, float(spec["height"]), d]
        lx, ly, lz = float(pos[0]), float(pos[1]), float(pos[2])
        hx = max(0.12, abs(float(sz[0])) * 0.5)
        hy = max(0.06, abs(float(sz[1])) * 0.5)
        hz = max(0.12, abs(float(sz[2])) * 0.5)
        yr = math.radians(float(rot[1]))
        cyr, syr = math.cos(yr), math.sin(yr)
        corners = []
        for dx in (-hx, hx):
            for dy in (-hy, hy):
                for dz in (-hz, hz):
                    wx = lx + dx * cyr + dz * syr
                    wy = ly + dy
                    wz = lz - dx * syr + dz * cyr
                    corners.append(_project(wx, wy, wz))
        kind_str = str(spec.get("kind") or "prop")
        base = _kind_rgb_preview(kind_str)
        face_defs = (
            ((2, 3, 7, 6), (0.0, 1.0, 0.0), 1.06),   # +Y top
            ((0, 1, 5, 4), (0.0, -1.0, 0.0), 0.55),  # -Y bottom
            ((0, 2, 3, 1), (-1.0, 0.0, 0.0), 0.78),  # -X
            ((4, 6, 7, 5), (1.0, 0.0, 0.0), 0.88),   # +X
            ((0, 2, 6, 4), (0.0, 0.0, -1.0), 0.68),  # -Z
            ((1, 3, 7, 5), (0.0, 0.0, 1.0), 0.94),   # +Z
        )
        out = []
        outline = (min(255, int(base[0] * 1.24)), min(255, int(base[1] * 1.24)), min(255, int(base[2] * 1.24)))
        bias = -0.25 if "floor" in kind_str else 0.0
        for idxs, (lnx, lny, lnz), shade in face_defs:
            wnx = lnx * cyr + lnz * syr
            wny = lny
            wnz = -lnx * syr + lnz * cyr
            if wnx * cam_dir[0] + wny * cam_dir[1] + wnz * cam_dir[2] <= -1e-4:
                continue
            pts = [(corners[i][0], corners[i][1]) for i in idxs]
            avg_d = sum(corners[i][2] for i in idxs) / 4.0 + bias
            col = (
                max(0, min(255, int(base[0] * shade))),
                max(0, min(255, int(base[1] * shade))),
                max(0, min(255, int(base[2] * shade))),
            )
            out.append((avg_d, pts, col, outline))
        return out

    try:
        from PIL import Image, ImageDraw  # type: ignore

        img = Image.new("RGB", (w, h), (9, 15, 29))
        draw = ImageDraw.Draw(img)
        for yy in range(0, h, 4):
            t = yy / float(max(1, h - 1))
            draw.rectangle((0, yy, w, min(h, yy + 4)), fill=(int(12 - 5 * t), int(20 - 8 * t), int(38 - 14 * t)))

        # 地面米制网格
        gy = bmin[1]
        for gx in range(int(math.floor(bmin[0])) - 2, int(math.ceil(bmax[0])) + 3, 2):
            p0 = _project(float(gx), gy, bmin[2] - 2.0)
            p1 = _project(float(gx), gy, bmax[2] + 2.0)
            draw.line((p0[0], p0[1], p1[0], p1[1]), fill=(24, 42, 70), width=1)
        for gz in range(int(math.floor(bmin[2])) - 2, int(math.ceil(bmax[2])) + 3, 2):
            p0 = _project(bmin[0] - 2.0, gy, float(gz))
            p1 = _project(bmax[0] + 2.0, gy, float(gz))
            draw.line((p0[0], p0[1], p1[0], p1[1]), fill=(24, 42, 70), width=1)

        all_faces = []
        for nd in nodes_3d:
            all_faces.extend(_box_faces(nd))
        all_faces.sort(key=lambda item: item[0])
        for _d, pts, fill_c, line_c in all_faces:
            draw.polygon(pts, fill=fill_c, outline=line_c)

        draw.rectangle((0, 0, w, 30), fill=(7, 12, 24))
        draw.line((0, 30, w, 30), fill=(56, 189, 248), width=1)
        draw.text((12, 9), f"{title}  |  nodes={len(nodes_3d)}", fill=(125, 211, 252))
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        return buf.getvalue()
    except Exception:
        buf_rgb = bytearray(w * h * 3)
        for yy in range(h):
            r, g, b = 10, 18 + (yy * 12) // h, 34 + (yy * 18) // h
            row_start = yy * w * 3
            for xx in range(w):
                idx = row_start + xx * 3
                buf_rgb[idx : idx + 3] = bytes((r, g, b))
        for nd in nodes_3d:
            pos = nd.get("position") or [0.0, 0.0, 0.0]
            px, py, _d = _project(float(pos[0]), float(pos[1]), float(pos[2]))
            col = _kind_rgb_preview(str(nd.get("kind") or "prop"))
            for yy in range(max(0, int(py) - 8), min(h, int(py) + 9)):
                for xx in range(max(0, int(px) - 8), min(w, int(px) + 9)):
                    idx = (yy * w + xx) * 3
                    buf_rgb[idx : idx + 3] = bytes(col)
        return _encode_rgb_png_pure(w, h, bytes(buf_rgb))


def render_offline_2d_preview_png(
    nodes_2d: Sequence[Mapping[str, Any]],
    *,
    width: int = 960,
    height: int = 540,
    title: str = "GODOT 2D PREVIEW",
) -> bytes:
    """确定性离线 Godot 2D Y-down 像素画布渲染器。"""
    w = max(MIN_VIEWPORT_WIDTH, min(1920, int(width)))
    h = max(MIN_VIEWPORT_HEIGHT, min(1080, int(height)))
    try:
        from PIL import Image, ImageDraw  # type: ignore

        img = Image.new("RGB", (w, h), (11, 17, 30))
        draw = ImageDraw.Draw(img)
        for gx in range(0, w, 40):
            draw.line((gx, 0, gx, h), fill=(22, 34, 56), width=1)
        for gy in range(0, h, 40):
            draw.line((0, gy, w, gy), fill=(22, 34, 56), width=1)

        sx = w / 1600.0
        sy = h / 900.0
        for nd in nodes_2d:
            pos = nd.get("position_2d") or [0.0, 0.0]
            px, py = float(pos[0]) * sx, float(pos[1]) * sy
            kind = str(nd.get("kind") or "prop_2d")
            col_f = nd.get("color_rgba") or nd.get("color") or [0.22, 0.74, 0.97, 1.0]
            col = (
                max(0, min(255, int(float(col_f[0]) * 255))),
                max(0, min(255, int(float(col_f[1]) * 255))),
                max(0, min(255, int(float(col_f[2]) * 255))),
            )
            if nd.get("node_type") == "Line2D" and nd.get("points"):
                pts = [(float(p[0]) * sx, float(p[1]) * sy) for p in nd["points"]]
                draw.line(pts, fill=col, width=max(2, int(float(nd.get("width", 8)) * sx)))
            elif nd.get("node_type") == "TileMapLayer" and nd.get("cells"):
                ts = nd.get("tile_size") or [32, 32]
                tw, th = float(ts[0]) * sx, float(ts[1]) * sy
                for cx, cy in nd["cells"]:
                    rx, ry = px + cx * tw, py + cy * th
                    draw.rectangle((rx, ry, rx + tw, ry + th), fill=col, outline=(224, 242, 254))
            elif "size_px" in nd:
                sw, sh = float(nd["size_px"][0]) * sx * 0.5, float(nd["size_px"][1]) * sy * 0.5
                draw.rectangle((px - sw, py - sh, px + sw, py + sh), fill=col, outline=(226, 232, 240))
            else:
                r = max(6.0, float(nd.get("radius_px", 18.0)) * sx)
                draw.ellipse((px - r, py - r, px + r, py + r), fill=col, outline=(248, 250, 252))

        draw.rectangle((0, 0, w, 30), fill=(7, 12, 24))
        draw.text((12, 9), f"{title}  |  2D nodes={len(nodes_2d)}", fill=(125, 211, 252))
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        return buf.getvalue()
    except Exception:
        buf_rgb = bytearray(w * h * 3)
        for yy in range(h):
            row_start = yy * w * 3
            for xx in range(w):
                buf_rgb[row_start + xx * 3 : row_start + xx * 3 + 3] = bytes((12, 20 + (yy * 14) // h, 38))
        return _encode_rgb_png_pure(w, h, bytes(buf_rgb))
