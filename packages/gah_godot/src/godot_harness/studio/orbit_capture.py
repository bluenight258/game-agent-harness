"""360° 环拍 GIF89a、2×2 四视图巡检 PNG 与米制 Y-up 相机轨迹引擎（orbit_capture.py）。

严格遵守 `SPEC.md` §3.5 契约：
- 统一使用米制 `bounds_m`（Godot 右手系 Y-up：`+X` 右、`+Y` 上、`-Z` 前）：
  - `x = cx + horiz_r * cos(az)`、`z = cz + horiz_r * sin(az)`、`y = cy + cam_dy`，朝向 `(cx, cy, cz)`。
- 2×2 四视图巡检 PNG：`b"\\x89PNG\\r\\n\\x1a\\n"`、`cell_w*2 + 4` × `36 + cell_h*2 + 4`（默认 `1284×760`），4 象限含方位徽章。
- 360° 环拍 GIF：`b"GIF89a"`、`frames >= 4`（默认 8 帧）、`< 8 MiB`、Pillow `Image.open` 全帧可解析且逐帧非全黑。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import io
import math
import time
from typing import TYPE_CHECKING, Any

from godot_harness.studio.geometry_3d import CM_TO_M
from godot_harness.studio.models import STUDIO_LIMITS, StudioValidationError
from godot_harness.studio.viewport_capture import (
    GIF89A_MAGIC,
    LUMA_MEAN_THRESHOLD,
    LUMA_STD_THRESHOLD,
    PNG_MAGIC,
    ViewportCaptureError,
    compute_png_luma_stats,
    inspect_frame_luma,
    validate_viewport_png,
)

if TYPE_CHECKING:
    from godot_harness.adapters.base import GodotEngineAdapter

VALID_ORBIT_PRESETS: tuple[str, ...] = ("turntable_360", "quad_inspection")

ORBIT_PRESET_LABELS: dict[str, str] = {
    "turntable_360": "360° 连续环拍",
    "quad_inspection": "四视角立体巡检",
}


def _compass_label(az_deg: float) -> str:
    a = az_deg % 360.0
    sectors = ("E", "SE", "S", "SW", "W", "NW", "N", "NE")
    idx = int(((a + 22.5) % 360.0) // 45.0)
    return sectors[idx]


def validate_bounds_m(raw: Any) -> dict[str, list[float]] | None:
    """校验可选米制 `bounds_m` 字典：`min`/`max` 为 3 元有限非布尔数组且 `min[i] <= max[i]`。"""
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise StudioValidationError("bounds_m 必须为包含 min/max 的字典对象。", code="INVALID_PARAMS")
    out: dict[str, list[float]] = {}
    for key in ("min", "max"):
        vec = raw.get(key)
        if not isinstance(vec, (list, tuple)) or len(vec) != 3:
            raise StudioValidationError(f"bounds_m.{key} 必须为长度为 3 的数值数组。", code="INVALID_PARAMS")
        nums: list[float] = []
        for elem in vec:
            if isinstance(elem, bool) or not isinstance(elem, (int, float)):
                raise StudioValidationError(f"bounds_m.{key} 元素必须为有效数值。", code="INVALID_PARAMS")
            fv = float(elem)
            if not math.isfinite(fv):
                raise StudioValidationError(f"bounds_m.{key} 元素必须为有限数值。", code="INVALID_PARAMS")
            nums.append(fv)
        out[key] = nums
    for axis in range(3):
        if out["min"][axis] > out["max"][axis]:
            raise StudioValidationError("bounds_m.min 不能大于 bounds_m.max。", code="INVALID_PARAMS")
    return out


def bounds_cm_to_bounds_m(bounds_cm: Mapping[str, Any]) -> dict[str, list[float]]:
    """将 Studio 厘米包围盒 `bounds_cm` 转换为 Godot Y-up 米制包围盒 `bounds_m`。"""
    bmin = bounds_cm["min"]
    bmax = bounds_cm["max"]
    # bounds_cm 为 [x_cm, y_cm, z_elev_cm] -> Godot Y-up [x_m, y_m, z_m]
    return {
        "min": [
            round(float(bmin[0]) * CM_TO_M, 4),
            round(float(bmin[2]) * CM_TO_M, 4),
            round(float(bmin[1]) * CM_TO_M, 4),
        ],
        "max": [
            round(float(bmax[0]) * CM_TO_M, 4),
            round(float(bmax[2]) * CM_TO_M, 4),
            round(float(bmax[1]) * CM_TO_M, 4),
        ],
    }


def compute_orbit_poses_m(
    bounds_m: Mapping[str, Any] | None,
    *,
    preset: str = "turntable_360",
    frames: int = 8,
    elevation_deg: float = 32.0,
) -> list[dict[str, Any]]:
    """根据米制 `bounds_m` 计算 Godot 右手系 Y-up 360° 环拍机位列表。"""
    eff_bounds = validate_bounds_m(bounds_m) or {
        "min": [-9.0, 0.0, -7.0],
        "max": [9.0, 4.0, 7.0],
    }
    bmin = eff_bounds["min"]
    bmax = eff_bounds["max"]
    cx = (bmin[0] + bmax[0]) * 0.5
    cy = (bmin[1] + bmax[1]) * 0.5
    cz = (bmin[2] + bmax[2]) * 0.5
    sx = max(4.0, bmax[0] - bmin[0])
    sy = max(2.6, bmax[1] - bmin[1])
    sz = max(4.0, bmax[2] - bmin[2])
    span = math.hypot(sx, sz)

    elev = max(15.0, min(65.0, float(elevation_deg)))
    elev_r = math.radians(elev)
    radius_3d = max(9.2, span * 0.92 + sy * 0.35)
    horiz_r = radius_3d * math.cos(elev_r)
    cam_dy = max(sy * 0.65, radius_3d * math.sin(elev_r))

    def _pose_from_az(idx: int, total: int, az_deg: float, custom_tag: str = "") -> dict[str, Any]:
        az_norm = az_deg % 360.0
        ar = math.radians(az_norm)
        px = cx + horiz_r * math.cos(ar)
        pz = cz + horiz_r * math.sin(ar)
        py = cy + cam_dy
        dx, dy, dz = cx - px, cy - py, cz - pz
        horiz = max(1e-3, math.hypot(dx, dz))
        yaw_deg = math.degrees(math.atan2(-dx, -dz))
        pitch_deg = math.degrees(math.atan2(dy, horiz))
        tag = custom_tag or f"{_compass_label(az_norm)} {int(round(az_norm)):03d}°"
        return {
            "index": idx,
            "total": total,
            "azimuth_deg": round(az_norm, 1),
            "elevation_deg": round(elev, 1),
            "tag": tag,
            "position": [round(px, 3), round(py, 3), round(pz, 3)],
            "look_at": [round(cx, 3), round(cy, 3), round(cz, 3)],
            "rotation_degrees": [round(pitch_deg, 2), round(yaw_deg, 2), 0.0],
        }

    if preset == "quad_inspection":
        return [
            _pose_from_az(0, 4, 135.0, "SW 135° (3/4)"),
            _pose_from_az(1, 4, 45.0, "SE 045° (3/4)"),
            _pose_from_az(2, 4, 315.0, "NE 315° (Rear)"),
            {
                "index": 3,
                "total": 4,
                "azimuth_deg": 270.0,
                "elevation_deg": 88.0,
                "tag": "TOP 88° (Plan)",
                "position": [round(cx, 3), round(bmax[1] + max(9.2, span * 0.96), 3), round(cz + 0.05, 3)],
                "look_at": [round(cx, 3), round(cy, 3), round(cz, 3)],
                "rotation_degrees": [-88.0, 0.0, 0.0],
            },
        ]

    n = max(4, min(16, int(frames)))
    start_az = 135.0
    return [_pose_from_az(i, n, start_az + i * (360.0 / float(n))) for i in range(n)]


def _pick_quad_indices(count: int) -> list[int]:
    if count <= 0:
        return []
    if count <= 4:
        return [i % count for i in range(4)]
    return [int(round(i * count / 4.0)) % count for i in range(4)]


def compose_quad_inspection_png(
    frame_items: Sequence[Mapping[str, Any]],
    *,
    title: str = "Godot Agent Harness · 360° Quad Inspection",
    cell_w: int = 640,
    cell_h: int = 360,
    mode_badge: str = "SIM 3D",
) -> tuple[bytes, int, int]:
    """选取 4 个代表方位帧拼合为带方位角徽章的 2×2 同比例巡检 PNG（默认 `1284×760`）。"""
    if not frame_items:
        raise ValueError("frame_items 不能为空")
    cw = max(240, min(960, int(cell_w)))
    ch = max(150, min(540, int(cell_h)))
    header_h = 36
    gap = 4
    total_w = cw * 2 + gap
    total_h = header_h + ch * 2 + gap
    idxs = _pick_quad_indices(len(frame_items))

    from PIL import Image, ImageDraw  # type: ignore

    canvas = Image.new("RGB", (total_w, total_h), (7, 12, 23))
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((0, 0, total_w, header_h), fill=(10, 17, 32))
    draw.line((0, header_h - 1, total_w, header_h - 1), fill=(56, 189, 248), width=2)
    draw.text((14, 11), f"{title}  |  4/4 Quadrants ({len(frame_items)} frames)", fill=(224, 242, 254))
    badge_col = (52, 211, 153) if "LIVE" in mode_badge.upper() else (251, 191, 36)
    draw.text((total_w - 156, 11), mode_badge[:20], fill=badge_col)

    positions = [
        (0, header_h),
        (cw + gap, header_h),
        (0, header_h + ch + gap),
        (cw + gap, header_h + ch + gap),
    ]
    for slot, fi in enumerate(idxs):
        item = frame_items[fi]
        raw = item["png_bytes"]
        px, py = positions[slot]
        with Image.open(io.BytesIO(raw)) as im:
            rgb = im.convert("RGB")
            if rgb.size != (cw, ch):
                rgb = rgb.resize((cw, ch), Image.Resampling.LANCZOS)
            canvas.paste(rgb, (px, py))
        tag = str(item.get("tag") or f"View {slot + 1}")
        luma = item.get("luma") or {}
        lm = luma.get("luma_mean")
        label_txt = f"#{fi + 1} {tag}" + (f"  L={lm:.1f}" if isinstance(lm, (int, float)) and lm >= 0 else "")
        pill_w = min(cw - 16, max(120, len(label_txt) * 7 + 16))
        draw.rectangle((px + 8, py + 8, px + 8 + pill_w, py + 28), fill=(8, 15, 29), outline=(56, 189, 248))
        draw.text((px + 15, py + 13), label_txt, fill=(186, 230, 253))

    draw.rectangle((cw, header_h, cw + gap - 1, total_h), fill=(26, 44, 72))
    draw.rectangle((0, header_h + ch, total_w, header_h + ch + gap - 1), fill=(26, 44, 72))

    buf = io.BytesIO()
    canvas.save(buf, format="PNG", optimize=True)
    out_bytes = buf.getvalue()
    assert out_bytes.startswith(PNG_MAGIC)
    return out_bytes, total_w, total_h


def encode_orbit_gif(
    frame_items: Sequence[Mapping[str, Any]],
    *,
    frame_duration_ms: int = 280,
    max_bytes: int = STUDIO_LIMITS["max_orbit_gif_bytes"],
    title: str = "Godot Agent Harness 360 Orbit",
    mode_badge: str = "SIM 3D",
) -> tuple[bytes | None, str]:
    """将 >= 4 帧环拍 PNG 编码为带 HUD 进度条的 `GIF89a` 动图，并执行 Pillow 全帧校验。"""
    if len(frame_items) < 4:
        return None, "FEWER_THAN_4_FRAMES"
    dur = max(100, min(1500, int(frame_duration_ms)))
    hard_limit = min(STUDIO_LIMITS["max_orbit_gif_bytes"], int(max_bytes))

    from PIL import Image, ImageDraw  # type: ignore

    bar_h = 30
    total_n = len(frame_items)
    rgb_frames: list[Any] = []
    base_size: tuple[int, int] | None = None
    accent = (52, 211, 153) if "LIVE" in mode_badge.upper() else (56, 189, 248)

    for idx, item in enumerate(frame_items):
        with Image.open(io.BytesIO(item["png_bytes"])) as raw_im:
            im = raw_im.convert("RGB")
            if base_size is None:
                base_size = im.size
            elif im.size != base_size:
                im = im.resize(base_size, Image.Resampling.LANCZOS)
            fw, fh = im.size
            # 保持总尺寸与 640x360 一致（在帧内绘制顶部 HUD 条，避免超出目标高度）
            frame = im.copy()
            draw = ImageDraw.Draw(frame)
            draw.rectangle((0, 0, fw, bar_h), fill=(9, 15, 29))
            tag = str(item.get("tag") or f"Frame {idx + 1}")
            draw.text((10, 9), f"{title}  |  {tag}  [{idx + 1}/{total_n}]", fill=(224, 242, 254))
            draw.text((max(12, fw - 122), 9), mode_badge[:16], fill=accent)
            prog_w = int(round(fw * float(idx + 1) / float(max(1, total_n))))
            draw.rectangle((0, bar_h - 3, fw, bar_h - 1), fill=(25, 42, 68))
            draw.rectangle((0, bar_h - 3, prog_w, bar_h - 1), fill=accent)
            rgb_frames.append(frame)

    def _try_save(frames_src: list[Any], colors: int) -> bytes:
        q_frames = [
            fr.quantize(colors=colors, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.FLOYDSTEINBERG)
            for fr in frames_src
        ]
        buf = io.BytesIO()
        q_frames[0].save(
            buf,
            format="GIF",
            save_all=True,
            append_images=q_frames[1:],
            duration=dur,
            loop=0,
            optimize=True,
        )
        return buf.getvalue()

    best_bytes: bytes | None = None
    for scale in (1.0, 0.8, 0.65):
        if scale == 1.0:
            cur_frames = rgb_frames
        else:
            nw = max(320, int(round(rgb_frames[0].width * scale)))
            nh = max(200, int(round(rgb_frames[0].height * scale)))
            cur_frames = [fr.resize((nw, nh), Image.Resampling.LANCZOS) for fr in rgb_frames]
        for colors in (160, 128, 96, 64):
            cand = _try_save(cur_frames, colors)
            best_bytes = cand
            if len(cand) <= hard_limit:
                break
        if best_bytes is not None and len(best_bytes) <= hard_limit:
            break

    if best_bytes is None or not best_bytes.startswith(GIF89A_MAGIC):
        return None, "GIF_ENCODE_FAILED"
    if len(best_bytes) >= STUDIO_LIMITS["max_orbit_gif_bytes"]:
        return None, "GIF_EXCEEDS_MAX_BYTES"

    qa = inspect_frame_luma(best_bytes)
    if not qa.get("valid") or int(qa.get("frames", 0)) != total_n:
        return None, str(qa.get("code") or "GIF_QA_FAILED")
    return best_bytes, ""


def capture_orbit_turntable(
    adapter: GodotEngineAdapter | Any,
    *,
    bounds_m: Mapping[str, Any] | None = None,
    bounds_cm: Mapping[str, Any] | None = None,
    preset: str = "turntable_360",
    frames: int = 8,
    width: int = 640,
    height: int = 360,
    elevation_deg: float = 32.0,
    frame_duration_ms: int = 280,
    mode_badge: str = "SIM 3D",
    store: Any | None = None,
) -> dict[str, Any]:
    """执行 360° 环拍，生成并校验全部帧 PNG、2×2 四视图巡检 PNG 与 GIF89a 动图。"""
    t0 = time.perf_counter()
    eff_preset = str(preset or "turntable_360").strip().lower()
    if eff_preset not in VALID_ORBIT_PRESETS:
        eff_preset = "turntable_360"
    eff_frames = 4 if eff_preset == "quad_inspection" else max(4, min(16, int(frames)))
    w = max(320, min(1280, int(width)))
    h = max(200, min(720, int(height)))

    if bounds_m is not None:
        eff_bounds_m = validate_bounds_m(bounds_m)
    elif bounds_cm is not None:
        eff_bounds_m = bounds_cm_to_bounds_m(bounds_cm)
    else:
        eff_bounds_m = None

    poses = compute_orbit_poses_m(
        eff_bounds_m,
        preset=eff_preset,
        frames=eff_frames,
        elevation_deg=elevation_deg,
    )

    captured: list[dict[str, Any]] = []
    for pose in poses:
        png_bytes = adapter.capture_viewport(
            dimension="3d",
            camera_pose=pose,
            width=w,
            height=h,
        )
        qa = validate_viewport_png(png_bytes, strict=True)
        captured.append(
            {
                "index": pose["index"],
                "azimuth_deg": pose["azimuth_deg"],
                "elevation_deg": pose["elevation_deg"],
                "tag": pose["tag"],
                "position": pose["position"],
                "rotation_degrees": pose["rotation_degrees"],
                "bytes": len(png_bytes),
                "luma": {"luma_mean": qa["luma_mean"], "luma_std": qa["luma_std"]},
                "png_bytes": png_bytes,
            }
        )

    quad_png, qw, qh = compose_quad_inspection_png(
        captured,
        title=f"Godot Agent Harness · {ORBIT_PRESET_LABELS.get(eff_preset, eff_preset)}",
        cell_w=w,
        cell_h=h,
        mode_badge=mode_badge,
    )
    quad_qa = validate_viewport_png(quad_png, strict=True)

    gif_bytes, gif_skip = encode_orbit_gif(
        captured,
        frame_duration_ms=frame_duration_ms,
        max_bytes=2_500_000,
        title="Godot Agent Harness 360 Orbit",
        mode_badge=mode_badge,
    )
    if gif_bytes is None:
        raise ViewportCaptureError(
            f"360° 环拍 GIF 生成失败：{gif_skip}",
            code=gif_skip or "ORBIT_GIF_FAILED",
        )
    gif_qa = inspect_frame_luma(gif_bytes)

    stored_quad = None
    stored_gif = None
    if store is not None:
        stored_quad = store.save_media_artifact(quad_png, ext="png", prefix="quad", label="2×2 四视图巡检")
        stored_gif = store.save_media_artifact(gif_bytes, ext="gif", prefix="orbit", label="360° 环拍动图")

    duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "ok": True,
        "preset": eff_preset,
        "requested_frames": len(poses),
        "captured_frames": len(captured),
        "duration_ms": duration_ms,
        "bounds_m": eff_bounds_m,
        "quad_png": quad_png,
        "quad_size": [qw, qh],
        "quad_qa": quad_qa,
        "gif_bytes": gif_bytes,
        "gif_qa": gif_qa,
        "stored_quad": stored_quad,
        "stored_gif": stored_gif,
        "frames": [
            {
                "index": f["index"],
                "tag": f["tag"],
                "azimuth_deg": f["azimuth_deg"],
                "position": f["position"],
                "luma_mean": f["luma"]["luma_mean"],
                "luma_std": f["luma"]["luma_std"],
            }
            for f in captured
        ],
        "resources_written": 0,
    }
