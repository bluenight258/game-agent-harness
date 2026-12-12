"""UE5 视口自动截图与多模态 VLM 视觉自检闭环（viewport_capture.py）。

提供：
1. `compute_camera_pose(bounds_cm, angle)`：根据白盒包围盒计算 4 种标准观察机位；
2. `render_sim_viewport_png(...)`：纯 Python（可选 Pillow 增强文字）3D 投影白盒预览 PNG，
   让无 UE5 的 `sim` 仿真模式也能完整体验「直出 → 截视口 → 双图 AI 视觉自检」闭环；
3. `build_ue_viewport_capture_script(...)` & `build_ue_scenecapture_fallback_script(...)`：
   AST 安全的 UE 5.8.4 视口截图脚本（优先 `AutomationLibrary.take_high_res_screenshot` +
   自动恢复相机，超时/最小化自动降级为瞬态 `SceneCapture2D` 同步导出并立即销毁临时对象）；
4. `compute_png_luma_stats(png_bytes)`：解析 PNG 像素均值亮度与方差，防止空白/纯黑帧假通过；
5. `build_visual_review_prompt(...)`：生成结构化双图对比自检提示词（草图 PNG vs 视口 PNG）。
"""

from __future__ import annotations

import base64
import io
import json
import math
from pathlib import Path
import struct
import time
from typing import Any, Mapping, Sequence
import uuid
import zlib

VALID_CAPTURE_ANGLES: tuple[str, ...] = ("current", "iso_overview", "topdown_check", "entry_pov")

CAPTURE_ANGLE_LABELS: dict[str, str] = {
    "current": "当前编辑器视角",
    "iso_overview": "等轴 3/4 俯瞰",
    "topdown_check": "正顶视校验",
    "entry_pov": "入口人视透视",
}


def compute_camera_pose(
    bounds_cm: Mapping[str, Any] | None,
    angle: str,
) -> dict[str, list[float]] | None:
    """根据世界边界框计算相机位置与旋转 (pitch, yaw, roll)；`current` 返回 None。"""
    if angle == "current":
        return None
    bmin = [float(v) for v in (bounds_cm or {}).get("min", [-700.0, -700.0, 0.0])]
    bmax = [float(v) for v in (bounds_cm or {}).get("max", [700.0, 700.0, 420.0])]
    cx = (bmin[0] + bmax[0]) / 2.0
    cy = (bmin[1] + bmax[1]) / 2.0
    cz = (bmin[2] + bmax[2]) / 2.0
    sx = max(400.0, bmax[0] - bmin[0])
    sy = max(400.0, bmax[1] - bmin[1])
    sz = max(260.0, bmax[2] - bmin[2])
    span = math.hypot(sx, sy)

    if angle == "topdown_check":
        loc = [cx, cy, bmax[2] + max(900.0, span * 0.92)]
        rot = [-88.0, 0.0, 0.0]
    elif angle == "entry_pov":
        loc = [bmin[0] - max(280.0, sx * 0.28), cy, bmin[2] + 175.0]
        dx, dy, dz = cx - loc[0], cy - loc[1], (bmin[2] + min(240.0, sz * 0.45)) - loc[2]
        yaw = math.degrees(math.atan2(dy, dx))
        pitch = math.degrees(math.atan2(dz, max(1.0, math.hypot(dx, dy))))
        rot = [pitch, yaw, 0.0]
    else:
        # iso_overview: 从西南高空俯瞰整栋建筑（UE -X, -Y 朝 +X, +Y）
        dist = max(780.0, span * 0.78)
        loc = [cx - dist * 0.72, cy - dist * 0.68, bmax[2] + max(460.0, sz * 0.95)]
        dx, dy, dz = cx - loc[0], cy - loc[1], cz - loc[2]
        yaw = math.degrees(math.atan2(dy, dx))
        pitch = math.degrees(math.atan2(dz, max(1.0, math.hypot(dx, dy))))
        rot = [pitch, yaw, 0.0]

    return {
        "location": [round(v, 2) for v in loc],
        "rotation": [round(v, 2) for v in rot],
    }


def _kind_rgb(kind: str) -> tuple[int, int, int]:
    palette = {
        "wall": (148, 198, 232),
        "door": (245, 180, 62),
        "pillar": (132, 146, 248),
        "cover": (56, 189, 248),
        "floor": (34, 54, 84),
        "stair": (52, 211, 153),
        "opening_railing": (251, 191, 36),
        "custom": (245, 158, 11),
        "light": (253, 224, 71),
        "spawn": (16, 185, 129),
        "target": (244, 63, 94),
        "sculpt": (168, 139, 250),
    }
    return palette.get(kind, (125, 175, 220))


def _encode_rgb_png(width: int, height: int, rgb_bytes: bytes) -> bytes:
    """纯 Python 零依赖写入标准 8-bit RGB PNG。"""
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
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", compressed)
        + _chunk(b"IEND", b"")
    )


def render_sim_viewport_png(
    actors: Sequence[Mapping[str, Any]],
    bounds_cm: Mapping[str, Any] | None = None,
    *,
    angle: str = "iso_overview",
    width: int = 960,
    height: int = 540,
    title: str = "SIM 3D VIEWPORT PREVIEW",
    yaw_deg: float | None = None,
    pitch_deg: float | None = None,
) -> bytes:
    """离线 Sim 模式确定性 3D 投影白盒预览 PNG（优先用 Pillow 绘清晰文字，无 Pillow 时纯 Python 兜底）。"""
    w = max(320, min(1920, int(width)))
    h = max(200, min(1080, int(height)))

    bmin = [float(v) for v in (bounds_cm or {}).get("min", [-700.0, -700.0, 0.0])]
    bmax = [float(v) for v in (bounds_cm or {}).get("max", [700.0, 700.0, 420.0])]
    if actors and not bounds_cm:
        xs = [float(a.get("location", [0, 0, 0])[0]) for a in actors]
        ys = [float(a.get("location", [0, 0, 0])[1]) for a in actors]
        zs = [float(a.get("location", [0, 0, 0])[2]) for a in actors]
        bmin = [min(xs) - 200.0, min(ys) - 200.0, min(zs) - 50.0]
        bmax = [max(xs) + 200.0, max(ys) + 200.0, max(zs) + 250.0]

    cx = (bmin[0] + bmax[0]) / 2.0
    cy = (bmin[1] + bmax[1]) / 2.0
    cz = (bmin[2] + bmax[2]) / 2.0
    span = max(500.0, math.hypot(bmax[0] - bmin[0], bmax[1] - bmin[1]) + (bmax[2] - bmin[2]) * 0.45)

    # 严格对齐 UE5 左手坐标系（+X 北/前, +Y 东/右, +Z 上）的正交斜轴相机基
    if yaw_deg is not None and pitch_deg is not None:
        yaw_r = math.radians(float(yaw_deg))
        pitch_r = math.radians(max(5.0, min(89.0, float(pitch_deg))))
    elif angle == "topdown_check":
        yaw_r, pitch_r = math.radians(180.0), math.radians(88.0)
    elif angle == "entry_pov":
        yaw_r, pitch_r = math.radians(172.0), math.radians(18.0)
    elif angle == "current":
        yaw_r, pitch_r = math.radians(150.0), math.radians(30.0)
    else:
        # iso_overview：西南高空 (-X, -Y, +Z) 俯瞰，与 compute_camera_pose 完全一致
        yaw_r, pitch_r = math.radians(138.0), math.radians(38.0)

    scale_px = min(w * 0.78, h * 0.72) / span
    cyw, syw = math.cos(yaw_r), math.sin(yaw_r)
    cp, sp = math.cos(pitch_r), math.sin(pitch_r)
    # 相机正交基：cam_dir 指向相机（depth 越大越近），right 指向屏幕右，up 指向屏幕上
    cam_dir = (cyw * cp, -syw * cp, sp)
    right_vec = (-syw, -cyw, 0.0)
    up_vec = (-cyw * sp, syw * sp, cp)

    def _project(px: float, py: float, pz: float) -> tuple[float, float, float]:
        rx = px - cx
        ry = py - cy
        rz = pz - cz
        sx = w * 0.5 + (rx * right_vec[0] + ry * right_vec[1] + rz * right_vec[2]) * scale_px
        sy = h * 0.54 - (rx * up_vec[0] + ry * up_vec[1] + rz * up_vec[2]) * scale_px
        depth = rx * cam_dir[0] + ry * cam_dir[1] + rz * cam_dir[2]
        return (sx, sy, depth)

    def _box_faces(spec: Mapping[str, Any]) -> list[tuple[float, list[tuple[float, float]], tuple[int, int, int], tuple[int, int, int]]]:
        loc = spec.get("location") or [0.0, 0.0, 0.0]
        rot = spec.get("rotation") or [0.0, 0.0, 0.0]
        scl = spec.get("scale") or [1.0, 1.0, 1.0]
        lx, ly, lz = float(loc[0]), float(loc[1]), float(loc[2])
        hx = max(12.0, abs(float(scl[0])) * 50.0)
        hy = max(12.0, abs(float(scl[1])) * 50.0)
        hz = max(6.0, abs(float(scl[2])) * 50.0)
        yr = math.radians(float(rot[1]))
        cyr, syr = math.cos(yr), math.sin(yr)
        corners = []
        for dx in (-hx, hx):
            for dy in (-hy, hy):
                for dz in (-hz, hz):
                    wx = lx + dx * cyr - dy * syr
                    wy = ly + dx * syr + dy * cyr
                    wz = lz + dz
                    corners.append(_project(wx, wy, wz))
        kind_str = str(spec.get("kind") or "cover")
        base = _kind_rgb(kind_str)
        # (顶点索引, 局部法线, 明暗系数) —— 仅绘制朝向相机的正面（背面剔除）
        face_defs = (
            ((1, 3, 7, 5), (0.0, 0.0, 1.0), 1.06),   # +Z top
            ((0, 2, 6, 4), (0.0, 0.0, -1.0), 0.55),  # -Z bottom
            ((0, 1, 3, 2), (-1.0, 0.0, 0.0), 0.78),  # -X
            ((4, 5, 7, 6), (1.0, 0.0, 0.0), 0.88),   # +X
            ((0, 1, 5, 4), (0.0, -1.0, 0.0), 0.68),  # -Y
            ((2, 3, 7, 6), (0.0, 1.0, 0.0), 0.94),   # +Y
        )
        out = []
        outline = (
            min(255, int(base[0] * 1.24)),
            min(255, int(base[1] * 1.24)),
            min(255, int(base[2] * 1.24)),
        )
        bias = -25.0 if kind_str == "floor" else 0.0
        for idxs, (lnx, lny, lnz), shade in face_defs:
            wnx = lnx * cyr - lny * syr
            wny = lnx * syr + lny * cyr
            wnz = lnz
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
        # 顶部渐变氛围条 + 地面网格
        for yy in range(0, h, 4):
            t = yy / float(max(1, h - 1))
            bg_c = (int(11 - 5 * t), int(19 - 8 * t), int(36 - 14 * t))
            draw.rectangle((0, yy, w, min(h, yy + 4)), fill=bg_c)

        grid_step = 200.0
        gx0 = math.floor((bmin[0] - 200.0) / grid_step) * grid_step
        gx1 = math.ceil((bmax[0] + 200.0) / grid_step) * grid_step
        gy0 = math.floor((bmin[1] - 200.0) / grid_step) * grid_step
        gy1 = math.ceil((bmax[1] + 200.0) / grid_step) * grid_step
        gz = bmin[2]
        x_cur = gx0
        while x_cur <= gx1 and (x_cur - gx0) <= 6000.0:
            p0 = _project(x_cur, gy0, gz)
            p1 = _project(x_cur, gy1, gz)
            draw.line((p0[0], p0[1], p1[0], p1[1]), fill=(24, 42, 70), width=1)
            x_cur += grid_step
        y_cur = gy0
        while y_cur <= gy1 and (y_cur - gy0) <= 6000.0:
            p0 = _project(gx0, y_cur, gz)
            p1 = _project(gx1, y_cur, gz)
            draw.line((p0[0], p0[1], p1[0], p1[1]), fill=(24, 42, 70), width=1)
            y_cur += grid_step

        # 按深度画家算法排序（depth 越小越远，严格从远到近绘制）
        all_faces = []
        for act in actors:
            all_faces.extend(_box_faces(act))
        all_faces.sort(key=lambda item: item[0])
        for _d, pts, fill_c, line_c in all_faces:
            draw.polygon(pts, fill=fill_c, outline=line_c)

        # 顶部 & 底部 HUD 水印
        draw.rectangle((0, 0, w, 34), fill=(7, 12, 24))
        draw.line((0, 34, w, 34), fill=(56, 189, 248), width=1)
        draw.text((14, 11), f"{title}  |  angle={angle}  |  actors={len(actors)}", fill=(125, 211, 252))
        draw.text((w - 220, 11), "SIM PREVIEW (NOT LIVE UE)", fill=(251, 191, 36))

        draw.rectangle((0, h - 28, w, h), fill=(7, 12, 24))
        draw.line((0, h - 28, w, h - 28), fill=(30, 58, 92), width=1)
        draw.text(
            (14, h - 19),
            f"Bounds X[{bmin[0]:.0f},{bmax[0]:.0f}] Y[{bmin[1]:.0f},{bmax[1]:.0f}] Z[{bmin[2]:.0f},{bmax[2]:.0f}] cm",
            fill=(148, 163, 184),
        )
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        return buf.getvalue()
    except Exception:
        # 零依赖纯 Python 光栅兜底
        buf_rgb = bytearray(w * h * 3)
        for yy in range(h):
            r, g, b = 10, 18 + (yy * 12) // h, 34 + (yy * 18) // h
            row_start = yy * w * 3
            for xx in range(w):
                idx = row_start + xx * 3
                buf_rgb[idx] = r
                buf_rgb[idx + 1] = g
                buf_rgb[idx + 2] = b
        for act in actors:
            loc = act.get("location") or [0.0, 0.0, 0.0]
            px, py, _d = _project(float(loc[0]), float(loc[1]), float(loc[2]))
            col = _kind_rgb(str(act.get("kind") or "cover"))
            x0, x1 = max(0, int(px) - 8), min(w - 1, int(px) + 8)
            y0, y1 = max(0, int(py) - 6), min(h - 1, int(py) + 6)
            for yy in range(y0, y1 + 1):
                for xx in range(x0, x1 + 1):
                    idx = (yy * w + xx) * 3
                    buf_rgb[idx] = col[0]
                    buf_rgb[idx + 1] = col[1]
                    buf_rgb[idx + 2] = col[2]
        return _encode_rgb_png(w, h, bytes(buf_rgb))


_MAX_CAPTURE_READ_BYTES: int = 16 * 1024 * 1024


def _decode_png_luma_pure_python(png_bytes: bytes) -> dict[str, float] | None:
    """无 Pillow 环境下使用标准库 zlib 解析非隔行 8-bit PNG 的真实亮度均值与标准差。"""
    if len(png_bytes) < 33 or png_bytes[:8] != b"\x89PNG\r\n\x1a\n":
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
                if bpp >= 3:
                    lum = 0.299 * cur[idx] + 0.587 * cur[idx + 1] + 0.114 * cur[idx + 2]
                else:
                    lum = float(cur[idx])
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
    """计算 PNG 图像的平均亮度 (0..255) 与标准差，检测空白/纯黑帧（无 Pillow 时标准库 zlib 兜底）。"""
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
        decoded = _decode_png_luma_pure_python(png_bytes)
        if decoded is not None:
            return decoded
        return {"luma_mean": 0.0, "luma_std": 0.0, "width": 0, "height": 0}


def build_ue_viewport_capture_script(
    output_png_path: str,
    *,
    width: int = 1280,
    height: int = 720,
    camera_pose: Mapping[str, Any] | None = None,
) -> str:
    """生成 AST 安全的 UE 5.8.4 高分辨率视口截图触发脚本（不引入 os/subprocess/EditorLevelLibrary）。"""
    cfg = {
        "output_path": str(output_png_path).replace("\\", "/"),
        "width": max(320, min(2560, int(width))),
        "height": max(200, min(1440, int(height))),
        "camera_pose": dict(camera_pose) if camera_pose else None,
    }
    b64 = base64.b64encode(json.dumps(cfg, ensure_ascii=False).encode("utf-8")).decode("ascii")
    return f'''# UE5 Agent Harness Viewport Capture (AST-safe, read-only)
import base64
import json
import unreal

_CFG = json.loads(base64.b64decode("{b64}").decode("utf-8"))
_ue_sub = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)
_orig_cam = None
if _ue_sub is not None and hasattr(_ue_sub, "get_level_viewport_camera_info"):
    try:
        info = _ue_sub.get_level_viewport_camera_info()
        if info is not None and len(info) == 2:
            oloc, orot = info
            _orig_cam = {{
                "location": [float(oloc.x), float(oloc.y), float(oloc.z)],
                "rotation": [float(orot.pitch), float(orot.yaw), float(orot.roll)],
            }}
    except Exception:
        _orig_cam = None

_pose = _CFG.get("camera_pose")
_lvl_sub = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem) if hasattr(unreal, "LevelEditorSubsystem") else None
if _pose and _ue_sub is not None and hasattr(_ue_sub, "set_level_viewport_camera_info"):
    ploc = _pose["location"]
    prot = _pose["rotation"]
    _ue_sub.set_level_viewport_camera_info(
        unreal.Vector(float(ploc[0]), float(ploc[1]), float(ploc[2])),
        unreal.Rotator(pitch=float(prot[0]), yaw=float(prot[1]), roll=float(prot[2])),
    )
    if _lvl_sub is not None and hasattr(_lvl_sub, "editor_invalidate_viewports"):
        try:
            _lvl_sub.editor_invalidate_viewports()
        except Exception:
            pass

_out = str(_CFG["output_path"])
_w = int(_CFG["width"])
_h = int(_CFG["height"])
_triggered = False
_method = "none"
if hasattr(unreal, "AutomationLibrary") and hasattr(unreal.AutomationLibrary, "take_high_res_screenshot"):
    unreal.AutomationLibrary.take_high_res_screenshot(_w, _h, _out)
    _triggered = True
    _method = "automation_high_res"

RESULT = {{
    "ok": _triggered,
    "method": _method,
    "output_path": _out,
    "orig_camera": _orig_cam,
}}
print("UEH_CAPTURE_RESULT:" + json.dumps(RESULT, ensure_ascii=False))
'''


def build_ue_restore_camera_script(camera_pose: Mapping[str, Any]) -> str:
    """恢复截屏前用户视口相机位姿的只读小脚本。"""
    b64 = base64.b64encode(json.dumps(dict(camera_pose), ensure_ascii=False).encode("utf-8")).decode("ascii")
    return f'''# UE5 Agent Harness Restore Viewport Camera
import base64
import json
import unreal

_POSE = json.loads(base64.b64decode("{b64}").decode("utf-8"))
_ue_sub = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)
if _ue_sub is not None and hasattr(_ue_sub, "set_level_viewport_camera_info"):
    ploc = _POSE["location"]
    prot = _POSE["rotation"]
    _ue_sub.set_level_viewport_camera_info(
        unreal.Vector(float(ploc[0]), float(ploc[1]), float(ploc[2])),
        unreal.Rotator(pitch=float(prot[0]), yaw=float(prot[1]), roll=float(prot[2])),
    )
print("UEH_CAM_RESTORED:1")
'''


def _is_dark_or_blank_frame(stats: Mapping[str, float]) -> bool:
    """判定视口截屏是否属于纯黑、死暗或近似纯色无效帧。

    阈值依据：
    - `luma_mean <= 6.0`：画面几乎全黑（典型后台截屏失败、无光源白盒或 HDR 导出异常）；
    - `luma_mean <= 14.0 and luma_std <= 3.5`：整体极暗且几乎无对比细节。
    """
    mean = float(stats.get("luma_mean", -1.0))
    std = float(stats.get("luma_std", -1.0))
    if mean < 0.0:
        return False
    return mean <= 6.0 or (mean <= 14.0 and std <= 3.5)


def build_ue_scenecapture_fallback_script(
    output_dir: str,
    filename_png: str,
    *,
    width: int = 1280,
    height: int = 720,
    camera_pose: Mapping[str, Any] | None = None,
    auto_studio_light: bool = True,
    force_studio_light: bool = False,
) -> str:
    """窗口最小化/高分辨率截屏暗黑或超时时的瞬态 SceneCapture2D 同步导出兜底（finally 内彻底销毁）。

    关键修复（UE 5.8.4 实机验证）：
    1. 使用 `RTF_RGBA8` + `SCS_FINAL_COLOR_LDR` 替代易吐黑帧的 `RTF_RGBA8_SRGB` + `SCS_FINAL_TONE_CURVE_HDR`；
    2. 为单帧瞬态拍照锁定 `post_process_settings` 稳定曝光（`min=1.0, max=1.0, bloom=0.18`），防止自动曝光首帧未收敛发黑；
    3. 暗场白盒自动临时摄影棚补光：扫描关卡若无可见光源（或 `force_studio_light=True`），在 `try...finally` 内瞬态生成主太阳光 + 环境天光 + 相机侧柔光，拍完立即销毁，对关卡零残留。
    """
    cfg = {
        "output_dir": str(output_dir).replace("\\", "/"),
        "filename": str(filename_png),
        "width": max(320, min(1920, int(width))),
        "height": max(200, min(1080, int(height))),
        "camera_pose": dict(camera_pose) if camera_pose else None,
        "auto_studio_light": bool(auto_studio_light),
        "force_studio_light": bool(force_studio_light),
    }
    b64 = base64.b64encode(json.dumps(cfg, ensure_ascii=False).encode("utf-8")).decode("ascii")
    return f'''# UE5 Agent Harness Transient SceneCapture2D Fallback (UE 5.8 LDR + Auto Studio Light)
import base64
import json
import unreal

_CFG = json.loads(base64.b64decode("{b64}").decode("utf-8"))
_ue_sub = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)
_actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
_world = _ue_sub.get_editor_world() if _ue_sub and hasattr(_ue_sub, "get_editor_world") else None

_pose = _CFG.get("camera_pose")
if not _pose and _ue_sub and hasattr(_ue_sub, "get_level_viewport_camera_info"):
    info = _ue_sub.get_level_viewport_camera_info()
    if info and len(info) == 2:
        _pose = {{
            "location": [float(info[0].x), float(info[0].y), float(info[0].z)],
            "rotation": [float(info[1].pitch), float(info[1].yaw), float(info[1].roll)],
        }}
if not _pose:
    _pose = {{"location": [-900.0, -900.0, 650.0], "rotation": [-28.0, 45.0, 0.0]}}

_cap_actor = None
_rt = None
_comp = None
_temp_lights = []
_used_studio_light = False
_exported = False
_err = ""
_world_name = _world.get_name() if _world is not None else ""
_orig_actor_count = 0
_is_pie_active = False
try:
    if _ue_sub is not None and hasattr(_ue_sub, "get_game_world") and _ue_sub.get_game_world() is not None:
        _is_pie_active = True
        _err = "UE5 正在 PIE 试玩中，已自动暂停离屏补光与截屏以保护试玩状态。"
    if (not _is_pie_active) and _world is not None and _actor_sub is not None and hasattr(unreal, "SceneCapture2D") and hasattr(unreal, "RenderingLibrary"):
        _raw_existing = list(_actor_sub.get_all_level_actors() or [])
        _all_existing = []
        # 清理任何历史异常中断遗留的瞬态补光/截屏孤儿 Actor，保证真实关卡零污染
        for _ex in _raw_existing:
            if _ex is None:
                continue
            try:
                _ex_tags = [str(_t) for _t in (getattr(_ex, "tags", None) or [])]
                if "UEH_TransientCaptureActor" in _ex_tags:
                    _actor_sub.destroy_actor(_ex)
                    continue
            except Exception:
                pass
            _all_existing.append(_ex)
        _orig_actor_count = len(_all_existing)

        def _register_temp(_act):
            if _act is None:
                return None
            _temp_lights.append(_act)
            try:
                _cur_tags = list(getattr(_act, "tags", None) or [])
                if "UEH_TransientCaptureActor" not in [str(_t) for _t in _cur_tags]:
                    _cur_tags.append("UEH_TransientCaptureActor")
                    _act.tags = _cur_tags
            except Exception:
                pass
            return _act

        # 检查当前关卡是否存在至少一盏可见光源及天空大气；无光白盒关卡自动启用瞬态摄影棚补光
        _need_light = bool(_CFG.get("force_studio_light"))
        _has_sky_atmo = False
        _has_visible_light = False
        for _a in _all_existing:
            _cn = _a.get_class().get_name()
            if _cn == "SkyAtmosphere":
                _has_sky_atmo = True
            if _cn in ("DirectionalLight", "SkyLight", "PointLight", "SpotLight", "RectLight"):
                try:
                    if hasattr(_a, "is_temporarily_hidden_in_editor") and _a.is_temporarily_hidden_in_editor():
                        continue
                    if hasattr(_a, "is_hidden_ed") and _a.is_hidden_ed():
                        continue
                    _lc = getattr(_a, "light_component", None)
                    if _lc is not None and hasattr(_lc, "is_visible") and not _lc.is_visible():
                        continue
                    _has_visible_light = True
                except Exception:
                    _has_visible_light = True
        if not _need_light and bool(_CFG.get("auto_studio_light", True)):
            _need_light = not _has_visible_light

        if _need_light:
            _is_forced = bool(_CFG.get("force_studio_light"))
            # 勾选「补光」时启用通透明亮的棚拍级三向 MOVABLE 平行光；自动暗场补光采用柔和均衡档
            _key_intensity = 16.0 if _is_forced else 9.0
            _fill_intensity = 8.5 if _is_forced else 4.5
            _top_intensity = 5.0 if _is_forced else 2.5
            _sky_intensity = 3.2 if _is_forced else 2.0
            try:
                _sun = _register_temp(
                    _actor_sub.spawn_actor_from_class(
                        unreal.DirectionalLight,
                        unreal.Vector(0.0, 0.0, 900.0),
                        unreal.Rotator(pitch=-48.0, yaw=38.0, roll=0.0),
                    )
                )
                if _sun is not None:
                    try:
                        _sun.light_component.set_mobility(unreal.ComponentMobility.MOVABLE)
                    except Exception:
                        pass
                    _sun.light_component.set_intensity(_key_intensity)
                    _sun.light_component.set_light_color(unreal.LinearColor(1.0, 0.99, 0.96, 1.0))
                _fill_sun = _register_temp(
                    _actor_sub.spawn_actor_from_class(
                        unreal.DirectionalLight,
                        unreal.Vector(0.0, 0.0, 900.0),
                        unreal.Rotator(pitch=-35.0, yaw=-142.0, roll=0.0),
                    )
                )
                if _fill_sun is not None:
                    try:
                        _fill_sun.light_component.set_mobility(unreal.ComponentMobility.MOVABLE)
                        _fill_sun.light_component.set_editor_property("cast_shadows", False)
                    except Exception:
                        pass
                    _fill_sun.light_component.set_intensity(_fill_intensity)
                    _fill_sun.light_component.set_light_color(unreal.LinearColor(0.88, 0.94, 1.0, 1.0))
                _top_sun = _register_temp(
                    _actor_sub.spawn_actor_from_class(
                        unreal.DirectionalLight,
                        unreal.Vector(0.0, 0.0, 900.0),
                        unreal.Rotator(pitch=-78.0, yaw=125.0, roll=0.0),
                    )
                )
                if _top_sun is not None:
                    try:
                        _top_sun.light_component.set_mobility(unreal.ComponentMobility.MOVABLE)
                        _top_sun.light_component.set_editor_property("cast_shadows", False)
                    except Exception:
                        pass
                    _top_sun.light_component.set_intensity(_top_intensity)
                    _top_sun.light_component.set_light_color(unreal.LinearColor(0.95, 0.97, 1.0, 1.0))
                if not _has_sky_atmo and hasattr(unreal, "SkyAtmosphere"):
                    _register_temp(
                        _actor_sub.spawn_actor_from_class(
                            unreal.SkyAtmosphere,
                            unreal.Vector(0.0, 0.0, 0.0),
                            unreal.Rotator(pitch=0.0, yaw=0.0, roll=0.0),
                        )
                    )
                if hasattr(unreal, "SkyLight"):
                    _sky = _register_temp(
                        _actor_sub.spawn_actor_from_class(
                            unreal.SkyLight,
                            unreal.Vector(0.0, 0.0, 700.0),
                            unreal.Rotator(pitch=0.0, yaw=0.0, roll=0.0),
                        )
                    )
                    if _sky is not None:
                        try:
                            _sky.light_component.set_mobility(unreal.ComponentMobility.MOVABLE)
                            _sky.light_component.set_editor_property("real_time_capture", True)
                            _sky.light_component.set_intensity(_sky_intensity)
                            _sky.light_component.recapture_sky()
                        except Exception:
                            pass
                _used_studio_light = bool(_temp_lights)
            except Exception:
                pass

        _rt_fmt = getattr(unreal.TextureRenderTargetFormat, "RTF_RGBA8", None) or unreal.TextureRenderTargetFormat.RTF_RGBA8_SRGB
        _rt = unreal.RenderingLibrary.create_render_target2d(
            _world,
            int(_CFG["width"]),
            int(_CFG["height"]),
            _rt_fmt,
        )
        ploc = _pose["location"]
        prot = _pose["rotation"]
        _cap_actor = _actor_sub.spawn_actor_from_class(
            unreal.SceneCapture2D,
            unreal.Vector(float(ploc[0]), float(ploc[1]), float(ploc[2])),
            unreal.Rotator(pitch=float(prot[0]), yaw=float(prot[1]), roll=float(prot[2])),
        )
        if _cap_actor is not None:
            try:
                _ct = list(getattr(_cap_actor, "tags", None) or [])
                _ct.append("UEH_TransientCaptureActor")
                _cap_actor.tags = _ct
            except Exception:
                pass
        if _cap_actor is not None and _rt is not None:
            _comp = _cap_actor.capture_component2d
            _comp.set_editor_property("texture_target", _rt)
            _cap_src = getattr(unreal.SceneCaptureSource, "SCS_FINAL_COLOR_LDR", None) or unreal.SceneCaptureSource.SCS_FINAL_TONE_CURVE_HDR
            _comp.set_editor_property("capture_source", _cap_src)
            _comp.set_editor_property("fov_angle", 54.0)
            _comp.set_editor_property("capture_every_frame", False)
            _comp.set_editor_property("capture_on_movement", False)
            try:
                _pps = _comp.post_process_settings
                _pps.set_editor_property("override_auto_exposure_min_brightness", True)
                _pps.set_editor_property("override_auto_exposure_max_brightness", True)
                _pps.set_editor_property("auto_exposure_min_brightness", 1.0)
                _pps.set_editor_property("auto_exposure_max_brightness", 1.0)
                if bool(_CFG.get("force_studio_light")):
                    _pps.set_editor_property("override_auto_exposure_bias", True)
                    _pps.set_editor_property("auto_exposure_bias", 2.0)
                elif _used_studio_light:
                    _pps.set_editor_property("override_auto_exposure_bias", True)
                    _pps.set_editor_property("auto_exposure_bias", 1.2)
                _pps.set_editor_property("override_bloom_intensity", True)
                _pps.set_editor_property("bloom_intensity", 0.18)
                _comp.post_process_settings = _pps
            except Exception:
                pass
            _comp.capture_scene()
            unreal.RenderingLibrary.export_render_target(_world, _rt, str(_CFG["output_dir"]), str(_CFG["filename"]))
            _exported = True
except Exception as exc:
    _err = str(exc)
finally:
    if _comp is not None:
        try:
            _comp.set_editor_property("texture_target", None)
        except Exception:
            pass
    if _rt is not None and hasattr(unreal, "RenderingLibrary") and hasattr(unreal.RenderingLibrary, "release_render_target2d"):
        try:
            unreal.RenderingLibrary.release_render_target2d(_rt)
        except Exception:
            pass
    if _cap_actor is not None and _actor_sub is not None:
        try:
            _actor_sub.destroy_actor(_cap_actor)
        except Exception:
            pass
    if _actor_sub is not None:
        for _tl in _temp_lights:
            try:
                _actor_sub.destroy_actor(_tl)
            except Exception:
                pass

_meta_out = {{
    "ok": _exported,
    "error": _err,
    "used_studio_light": _used_studio_light,
    "world_name": _world_name,
    "actor_count": _orig_actor_count,
}}
if "RESULT" in globals() and isinstance(RESULT, dict):
    RESULT.update(_meta_out)
print("UEH_CAPTURE_FALLBACK:" + json.dumps(_meta_out, ensure_ascii=False))
'''


def _extract_json_marker(resp: Any, marker: str) -> dict[str, Any] | None:
    """从 orchestrator / Remote Control 返回结构中递归查找指定 JSON 行标记。"""
    texts: list[str] = []

    def _walk(node: Any) -> None:
        if isinstance(node, str):
            texts.append(node)
        elif isinstance(node, Mapping):
            for v in node.values():
                _walk(v)
        elif isinstance(node, (list, tuple)):
            for item in node:
                _walk(item)

    _walk(resp)
    for txt in texts:
        if marker in txt:
            tail = txt.split(marker, 1)[1].splitlines()[0].strip()
            try:
                parsed = json.loads(tail)
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                continue
    return None


def _read_bounded_bytes(path: Path, max_bytes: int = _MAX_CAPTURE_READ_BYTES) -> bytes | None:
    try:
        sz = path.stat().st_size
    except OSError:
        return None
    if sz < 128 or sz > max_bytes:
        return None
    try:
        return path.read_bytes()
    except OSError:
        return None


def _extract_capture_meta(resp: Any, marker: str = "UEH_CAPTURE_RESULT:") -> dict[str, Any] | None:
    """兼容 Remote Control 结构化 data.result 字典与原生 stdout 行标记两种返回形态。"""
    if isinstance(resp, Mapping):
        data_node = resp.get("data")
        if isinstance(data_node, Mapping):
            res_node = data_node.get("result")
            if isinstance(res_node, Mapping) and (
                "method" in res_node or "output_path" in res_node or "orig_camera" in res_node
            ):
                return dict(res_node)
            if "method" in data_node or "output_path" in data_node or "orig_camera" in data_node:
                return dict(data_node)
        res_top = resp.get("result")
        if isinstance(res_top, Mapping) and (
            "method" in res_top or "output_path" in res_top or "orig_camera" in res_top
        ):
            return dict(res_top)
    return _extract_json_marker(resp, marker)


def _wait_for_stable_png(path: Path, *, timeout_s: float = 6.5) -> bytes | None:
    deadline = time.monotonic() + timeout_s
    last_size = -1
    stable_hits = 0
    while time.monotonic() < deadline:
        if path.is_file():
            try:
                sz = path.stat().st_size
            except OSError:
                sz = 0
            if 128 <= sz <= _MAX_CAPTURE_READ_BYTES and sz == last_size:
                stable_hits += 1
                if stable_hits >= 2:
                    data = _read_bounded_bytes(path)
                    if data is not None and data.startswith(b"\x89PNG\r\n\x1a\n"):
                        return data
            else:
                last_size = sz
                stable_hits = 0
        time.sleep(0.22)
    if path.is_file():
        data = _read_bounded_bytes(path)
        if data is not None and data.startswith(b"\x89PNG\r\n\x1a\n"):
            return data
    return None


def _wait_for_exported_image_as_png(folder: Path, stem: str, *, timeout_s: float = 4.0) -> bytes | None:
    """`RenderingLibrary.export_render_target` 在 UE5 可能写出 `.png` 或无后缀/HDR/EXR，统一转存为 PNG。"""
    deadline = time.monotonic() + timeout_s
    candidates = [folder / f"{stem}.png", folder / stem]
    while time.monotonic() < deadline:
        for p in candidates:
            if p.is_file():
                raw = _read_bounded_bytes(p)
                if raw is None:
                    continue
                if raw.startswith(b"\x89PNG\r\n\x1a\n"):
                    return raw
                try:
                    from PIL import Image  # type: ignore

                    with Image.open(io.BytesIO(raw)) as im:
                        out = io.BytesIO()
                        im.convert("RGB").save(out, format="PNG")
                        return out.getvalue()
                except Exception:
                    pass
        time.sleep(0.2)
    return None


def build_visual_review_prompt(
    *,
    sketch_summary: Mapping[str, Any] | None = None,
    handoff: Mapping[str, Any] | None = None,
    viewport_meta: Mapping[str, Any] | None = None,
    angle: str = "iso_overview",
    output_lang: str = "zh_ue",
) -> str:
    """生成用于「草图 PNG + UE5 视口截图 PNG」双图对比的多模态视觉自检提示词。"""
    angle_lbl = CAPTURE_ANGLE_LABELS.get(angle, angle)
    is_live = bool((viewport_meta or {}).get("backend_mode") == "ue5_live")
    mode_desc = "UE 5.8.4 实机渲染视口截图" if is_live else "Sim 仿真 3D 投影预览图（非实机渲染）"
    tag = str((handoff or {}).get("studio_tag") or "UEH_Studio_Arena")
    created = int((handoff or {}).get("created_count") or 0)
    customs = list((sketch_summary or {}).get("custom_elements") or [])
    floors_sum = list((sketch_summary or {}).get("floors_summary") or [])

    lines = [
        "# 多模态视觉自检与迭代优化任务（草图 vs 视口双图对比）",
        "",
        "已随本消息附带 **2 张图片**（若纯文本模型自动降级跳过图像，请依据下方结构化摘要与场景回读工具核查）：",
        "1. **图 1（设计稿）**：创作工坊 2D 草图 / 多楼层 1:1 分镜宫格 PNG；",
        f"2. **图 2（实际视口）**：{mode_desc}（机位：`{angle_lbl}` / `{angle}`，分辨率 `{(viewport_meta or {}).get('width', 0)}×{(viewport_meta or {}).get('height', 0)}`）。",
        "",
        "## 受保护白盒上下文",
        f"- 幂等标签锁：`UEH_Studio` + `{tag}`（仅操作此标签范围，严禁误删关卡原有 Actor）",
        f"- 最近直出对象数：`{created}` · 楼层数：`{max(1, len(floors_sum))}` 层",
    ]
    if customs:
        names = "、".join(f"`{c.get('name')}`([{c.get('floor_id', 'F1')}])" for c in customs[:12])
        lines.append(f"- 自定义语义占位元素（`@`）：{names}")

    lines.extend(
        [
            "",
            "## 请严格按以下 5 项清单逐项对比打分并给出可执行修复方案",
            "1. **空间尺度与墙体闭合**：外墙转角是否闭合、有无穿模/明显缝隙、层高比例是否协调；",
            "2. **门洞 / 楼板开洞 / 楼梯动线**：门洞是否准确切通墙体、楼板开洞 (`opening`) 是否与下层楼梯 (`stair`) 垂直对齐且无楼板封死；",
            "3. **悬空与错位排查**：检查柱子、掩体、灯光、自定义占位块是否贴合所在楼层标高 (`UE_Z`)；",
            "4. **自定义语义元素细化计划**：针对每个 `UEH_Custom_<名称>` 占位块，给出材质、资产替换或精细建模建议；",
            "5. **光照与构图对比**：评估主辅光层次、暗部可读性与视觉焦点；若需修改场景，请严格遵循 `list_toolsets -> describe_toolsets -> describe_tools -> call_tool` 渐进发现并在单事务中批量执行与回读验证。",
        ]
    )
    if output_lang == "bilingual":
        lines.extend(
            [
                "",
                "## Visual QA Checklist (English Reference)",
                "Compare Attachment 1 (2D sketch / multi-floor contact sheet) against Attachment 2 (UE5 viewport capture). Audit wall closure, door/slab cutout clearance, stair walkability, floating actors, and replacement plans for all `UEH_Custom_*` placeholders.",
            ]
        )
    return "\n".join(lines)


def capture_workbench_viewport(
    runtime: Any,
    payload: Mapping[str, Any] | None = None,
    *,
    compiled_actors: Sequence[Mapping[str, Any]] | None = None,
    bounds_cm: Mapping[str, Any] | None = None,
    sketch_summary: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """统一入口：根据当前后端模式截取 UE 5.8.4 实机视口或渲染 Sim 3D 预览，并持久化至 StudioStore。"""
    data = dict(payload or {})
    angle = str(data.get("angle") or "iso_overview").strip()
    if angle not in VALID_CAPTURE_ANGLES:
        angle = "iso_overview"
    width = max(320, min(1920, int(data.get("width") or 1280)))
    height = max(200, min(1080, int(data.get("height") or 720)))
    restore_camera = bool(data.get("restore_camera", True))
    eff_bounds = data.get("bounds_cm") if isinstance(data.get("bounds_cm"), Mapping) else bounds_cm
    backend_mode = str(getattr(runtime, "backend_mode", "sim") or "sim")
    capture_method = "sim_3d_projection"
    png_bytes: bytes | None = None
    notes: list[str] = []

    if backend_mode == "ue5_live":
        tmp_dir = Path(runtime.studio_store.sketches_dir) / "_tmp_capture"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        stem = f"vp_{uuid.uuid4().hex[:10]}"
        out_path = tmp_dir / f"{stem}.png"
        pose = compute_camera_pose(eff_bounds, angle)
        orig_cam: dict[str, Any] | None = None
        try:
            def _run_vp_py(py_code: str) -> dict[str, Any]:
                if hasattr(runtime, "execute_internal_viewport_python"):
                    return runtime.execute_internal_viewport_python(
                        py_code,
                        timeout_s=12.0,
                        prefer_rc_direct=True,
                    )
                return runtime.call_meta_tool(
                    "call_tool",
                    {"name": "execute_python", "arguments": {"code": py_code}},
                    source="workbench_studio",
                )

            script = build_ue_viewport_capture_script(
                str(out_path), width=width, height=height, camera_pose=pose
            )
            exec_res = _run_vp_py(script)
            parsed = _extract_capture_meta(exec_res, "UEH_CAPTURE_RESULT:")
            if parsed and isinstance(parsed.get("orig_camera"), dict):
                orig_cam = parsed["orig_camera"]
            if parsed and parsed.get("ok"):
                png_bytes = _wait_for_stable_png(out_path, timeout_s=float(data.get("timeout_s") or 6.5))
                if png_bytes is not None:
                    capture_method = "ue5_high_res_screenshot"
                else:
                    notes.append("高分辨率视口截屏等待超时，自动切换 SceneCapture2D 同步导出兜底。")

            need_fallback = png_bytes is None
            if png_bytes is not None:
                _st_hi = compute_png_luma_stats(png_bytes)
                if _is_dark_or_blank_frame(_st_hi):
                    need_fallback = True
                    notes.append(
                        f"高分辨率视口截屏亮度过低（luma={_st_hi['luma_mean']}，疑似暗场或后台窗口未渲染），自动切换 SceneCapture2D LDR 离屏兜底。"
                    )

            if need_fallback:
                fb_stem = f"{stem}_sc"
                fb_script = build_ue_scenecapture_fallback_script(
                    str(tmp_dir),
                    f"{fb_stem}.png",
                    width=min(width, 1280),
                    height=min(height, 720),
                    camera_pose=pose,
                    auto_studio_light=True,
                    force_studio_light=False,
                )
                fb_exec = _run_vp_py(fb_script)
                fb_bytes = (
                    _wait_for_exported_image_as_png(tmp_dir, fb_stem, timeout_s=4.5)
                    if fb_exec.get("success", True)
                    else None
                )
                # 若首次离屏拍图依然极暗（例如关卡仅含极弱点光源），强制叠加瞬态摄影棚补光再拍一次
                if fb_bytes is not None and _is_dark_or_blank_frame(compute_png_luma_stats(fb_bytes)):
                    fb_lit_stem = f"{stem}_sclit"
                    fb_lit_script = build_ue_scenecapture_fallback_script(
                        str(tmp_dir),
                        f"{fb_lit_stem}.png",
                        width=min(width, 1280),
                        height=min(height, 720),
                        camera_pose=pose,
                        auto_studio_light=True,
                        force_studio_light=True,
                    )
                    fb_lit_exec = _run_vp_py(fb_lit_script)
                    fb_lit_bytes = (
                        _wait_for_exported_image_as_png(tmp_dir, fb_lit_stem, timeout_s=4.5)
                        if fb_lit_exec.get("success", True)
                        else None
                    )
                    if fb_lit_bytes is not None:
                        if compute_png_luma_stats(fb_lit_bytes)["luma_mean"] > compute_png_luma_stats(fb_bytes)["luma_mean"] + 0.5:
                            fb_bytes = fb_lit_bytes
                            notes.append("检测到暗场场景，已启用零污染瞬态摄影棚补光重拍（拍完已自动销毁临时光源）。")
                if fb_bytes is not None:
                    if png_bytes is None:
                        png_bytes = fb_bytes
                        capture_method = "ue5_scenecapture2d_fallback"
                    else:
                        _st_fb = compute_png_luma_stats(fb_bytes)
                        _st_hi = compute_png_luma_stats(png_bytes)
                        if _st_fb["luma_mean"] > _st_hi["luma_mean"] + 0.5:
                            png_bytes = fb_bytes
                            capture_method = "ue5_scenecapture2d_fallback"
        except Exception as exc:
            notes.append(f"实机截屏异常：{exc}")
        finally:
            if restore_camera and pose is not None and orig_cam is not None:
                try:
                    restore_code = build_ue_restore_camera_script(orig_cam)
                    if hasattr(runtime, "execute_internal_viewport_python"):
                        runtime.execute_internal_viewport_python(restore_code, timeout_s=8.0, prefer_rc_direct=True)
                    else:
                        runtime.call_meta_tool(
                            "call_tool",
                            {"name": "execute_python", "arguments": {"code": restore_code}},
                            source="workbench_studio",
                        )
                except Exception:
                    pass
            for leftover in tmp_dir.glob(f"{stem}*"):
                try:
                    leftover.unlink(missing_ok=True)
                except OSError:
                    pass

        if png_bytes is None:
            return {
                "ok": False,
                "code": "VIEWPORT_CAPTURE_FAILED",
                "backend_mode": backend_mode,
                "angle": angle,
                "notes": notes,
                "error": "未能从 UE 5.8.4 编辑器获取视口 PNG，请确认 127.0.0.1:30010 在线且关卡视口已就绪。",
            }
    else:
        sim_actors = list(compiled_actors or [])
        png_bytes = render_sim_viewport_png(
            sim_actors,
            eff_bounds,
            angle=angle,
            width=min(width, 960),
            height=min(height, 540),
            title="UE5 Agent Harness · Sim 3D Preview",
        )
        notes.append("当前处于 Sim 仿真模式，已渲染确定性 3D 投影预览图供体验双图视觉自检闭环。")

    stats = compute_png_luma_stats(png_bytes)
    b64_png = base64.b64encode(png_bytes).decode("ascii")
    angle_lbl = CAPTURE_ANGLE_LABELS.get(angle, angle)
    saved = runtime.studio_store.save_sketch_png(
        {
            "image_base64": b64_png,
            "mode": "topdown_xy",
            "label": f"{'UE5实机' if backend_mode == 'ue5_live' else 'Sim预览'}视口 · {angle_lbl}",
            "source": "viewport",
        }
    )
    meta = {
        **saved,
        "source": "viewport",
        "angle": angle,
        "angle_label": angle_lbl,
        "backend_mode": backend_mode,
        "capture_method": capture_method,
        "luma_mean": stats["luma_mean"],
        "luma_std": stats["luma_std"],
    }
    review_prompt = build_visual_review_prompt(
        sketch_summary=sketch_summary,
        handoff=data.get("handoff") if isinstance(data.get("handoff"), Mapping) else None,
        viewport_meta=meta,
        angle=angle,
        output_lang=str(data.get("output_lang") or "zh_ue"),
    )
    if hasattr(runtime, "events"):
        runtime.events.emit(
            "studio_viewport_captured",
            "workbench_studio",
            {
                "summary": f"截取视口 PNG ({backend_mode} · {angle_lbl} · {saved['width']}×{saved['height']})",
                "sketch_id": saved["sketch_id"],
                "filename": saved["filename"],
                "angle": angle,
                "backend_mode": backend_mode,
                "capture_method": capture_method,
                "luma_mean": stats["luma_mean"],
            },
        )
    return {
        "ok": True,
        "sketch": meta,
        "review_prompt": review_prompt,
        "notes": notes,
    }
