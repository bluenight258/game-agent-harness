"""多视角 360° 连续环拍 GIF 与 2×2 四视图巡检 PNG 引擎（orbit_capture.py）。

提供：
1. `compute_orbit_poses(bounds_cm, preset, frames, elevation_deg)`：
   生成 360° 等距环绕轨道（`turntable_360`）或四象限/顶视巡检机位（`quad_inspection`），
   同时产出 UE 5.8 相机 `(location, [pitch, yaw, 0])` 与 Sim 左手系正交投影 `(sim_yaw_deg, sim_pitch_deg)`；
2. `compose_quad_inspection_png(frame_items, ...)`：
   挑选 4 个代表视角拼接为带方位角徽章与分割线的 `2×2` 高清巡检 PNG（仅占 1 个对话附件名额）；
3. `encode_orbit_gif(frame_items, ...)`：
   使用 Pillow 自适应 `MEDIANCUT` 量化编码 `GIF89a` 环拍动图（带顶部方位角进度条 HUD 与自动体积控制），
   无 Pillow 时优雅返回 `(None, "PILLOW_NOT_INSTALLED")` 而不阻断 PNG 产出；
4. `build_orbit_visual_review_prompt(...)`：
   生成面向「2D 草图分镜 PNG + 2×2 立体四视图巡检 PNG」的 5 项全方位 VLM 交叉核验提示词；
5. `capture_orbit_turntable(runtime, payload, ...)`：
   工作台统一入口（`ue5_live` 单相机逐帧截屏 + 暗帧/超时单帧 `SceneCapture2D` 兜底 + `finally:` 恢复原相机与清理临时目录；`sim` 离线 3D 旋转投影）；
6. `capture_orbit_via_rc_bridge(bridge, bounds_cm, ...)`：
   供 `live_ue_benchmark.py` (`LT-08`) 复用的 Remote Control 环拍 helper。
"""

from __future__ import annotations

import base64
import io
import math
from pathlib import Path
import shutil
import time
from typing import Any, Callable, Mapping, Sequence
import uuid

from ue_harness.workbench.viewport_capture import (
    _extract_capture_meta,
    _wait_for_exported_image_as_png,
    _wait_for_stable_png,
    build_ue_restore_camera_script,
    build_ue_scenecapture_fallback_script,
    build_ue_viewport_capture_script,
    compute_png_luma_stats,
    render_sim_viewport_png,
)

VALID_ORBIT_PRESETS: tuple[str, ...] = ("turntable_360", "quad_inspection")

ORBIT_PRESET_LABELS: dict[str, str] = {
    "turntable_360": "360° 连续环拍",
    "quad_inspection": "四视角立体巡检",
}


def _compass_label(az_deg: float) -> str:
    """将 UE XY 平面方位角（0°=+X 北, 90°=+Y 东, 180°=-X 南, 270°=-Y 西）转为简洁罗盘方位。"""
    a = az_deg % 360.0
    sectors = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
    idx = int(((a + 22.5) % 360.0) // 45.0)
    return sectors[idx]


def compute_orbit_poses(
    bounds_cm: Mapping[str, Any] | None,
    *,
    preset: str = "turntable_360",
    frames: int = 8,
    elevation_deg: float = 32.0,
) -> list[dict[str, Any]]:
    """根据白盒包围盒生成严格对齐 UE5 左手坐标系的环拍机位列表。"""
    bmin = [float(v) for v in (bounds_cm or {}).get("min", [-700.0, -700.0, 0.0])]
    bmax = [float(v) for v in (bounds_cm or {}).get("max", [700.0, 700.0, 420.0])]
    cx = (bmin[0] + bmax[0]) / 2.0
    cy = (bmin[1] + bmax[1]) / 2.0
    cz = (bmin[2] + bmax[2]) / 2.0
    sx = max(400.0, bmax[0] - bmin[0])
    sy = max(400.0, bmax[1] - bmin[1])
    sz = max(260.0, bmax[2] - bmin[2])
    span = math.hypot(sx, sy)
    elev = max(15.0, min(65.0, float(elevation_deg)))
    elev_r = math.radians(elev)
    radius_3d = max(920.0, span * 0.92 + sz * 0.35)
    horiz_r = radius_3d * math.cos(elev_r)
    cam_dz = max(sz * 0.65, radius_3d * math.sin(elev_r))

    def _pose_from_az(idx: int, total: int, az_deg: float, custom_tag: str = "") -> dict[str, Any]:
        az_norm = az_deg % 360.0
        ar = math.radians(az_norm)
        lx = cx + horiz_r * math.cos(ar)
        ly = cy + horiz_r * math.sin(ar)
        lz = cz + cam_dz
        dx, dy, dz = cx - lx, cy - ly, cz - lz
        yaw = math.degrees(math.atan2(dy, dx))
        pitch = math.degrees(math.atan2(dz, max(1.0, math.hypot(dx, dy))))
        tag = custom_tag or f"{_compass_label(az_norm)} {int(round(az_norm)):03d}°"
        return {
            "index": idx,
            "total": total,
            "azimuth_deg": round(az_norm, 1),
            "elevation_deg": round(elev, 1),
            "tag": tag,
            "location": [round(lx, 2), round(ly, 2), round(lz, 2)],
            "rotation": [round(pitch, 2), round(yaw, 2), 0.0],
            # render_sim_viewport_png: cam_dir = (cos(sim_yaw)*cp, -sin(sim_yaw)*cp, sp)
            # 相机位于 (cos(az), sin(az)) 方向，因此 sim_yaw_deg = -az_norm
            "sim_yaw_deg": round((-az_norm) % 360.0, 2),
            "sim_pitch_deg": round(elev, 2),
        }

    if preset == "quad_inspection":
        poses = [
            _pose_from_az(0, 4, 222.0, "SW 222° (3/4)"),
            _pose_from_az(1, 4, 138.0, "SE 138° (3/4)"),
            _pose_from_az(2, 4, 42.0, "NE 042° (Rear)"),
            {
                "index": 3,
                "total": 4,
                "azimuth_deg": 180.0,
                "elevation_deg": 88.0,
                "tag": "TOP 88° (Plan)",
                "location": [round(cx, 2), round(cy, 2), round(bmax[2] + max(920.0, span * 0.96), 2)],
                "rotation": [-88.0, 0.0, 0.0],
                "sim_yaw_deg": 180.0,
                "sim_pitch_deg": 88.0,
            },
        ]
        return poses

    n = max(4, min(16, int(frames)))
    # 从西南高空 222° 起步（与 iso_overview 方向一致），等距环绕 360°
    start_az = 222.0
    return [
        _pose_from_az(i, n, start_az - i * (360.0 / float(n)))
        for i in range(n)
    ]


def _pick_quad_indices(count: int) -> list[int]:
    if count <= 0:
        return []
    if count <= 4:
        return [i % count for i in range(4)]
    return [int(round(i * count / 4.0)) % count for i in range(4)]


def compose_quad_inspection_png(
    frame_items: Sequence[Mapping[str, Any]],
    *,
    title: str = "UE5 Agent Harness · 360° Quad Inspection",
    cell_w: int = 640,
    cell_h: int = 360,
    mode_badge: str = "SIM 3D",
) -> tuple[bytes, int, int]:
    """选取 4 个代表方位帧拼合为带方位标签的 2×2 同比例巡检 PNG。"""
    if not frame_items:
        raise ValueError("frame_items 不能为空")
    cw = max(240, min(960, int(cell_w)))
    ch = max(150, min(540, int(cell_h)))
    header_h = 36
    gap = 4
    total_w = cw * 2 + gap
    total_h = header_h + ch * 2 + gap
    idxs = _pick_quad_indices(len(frame_items))

    try:
        from PIL import Image, ImageDraw  # type: ignore

        canvas = Image.new("RGB", (total_w, total_h), (7, 12, 23))
        draw = ImageDraw.Draw(canvas)
        draw.rectangle((0, 0, total_w, header_h), fill=(10, 17, 32))
        draw.line((0, header_h - 1, total_w, header_h - 1), fill=(56, 189, 248), width=2)
        draw.text((14, 11), f"{title}  |  4/4 Quadrants ({len(frame_items)} frames captured)", fill=(224, 242, 254))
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
            # 左上角方位角标签胶囊
            tag = str(item.get("tag") or f"View {slot + 1}")
            luma = item.get("luma") or {}
            lm = luma.get("luma_mean")
            label_txt = f"#{fi + 1} {tag}" + (f"  L={lm:.1f}" if isinstance(lm, (int, float)) and lm >= 0 else "")
            pill_w = min(cw - 16, max(120, len(label_txt) * 7 + 16))
            draw.rectangle((px + 8, py + 8, px + 8 + pill_w, py + 28), fill=(8, 15, 29), outline=(56, 189, 248))
            draw.text((px + 15, py + 13), label_txt, fill=(186, 230, 253))

        # 十字分割线
        draw.rectangle((cw, header_h, cw + gap - 1, total_h), fill=(26, 44, 72))
        draw.rectangle((0, header_h + ch, total_w, header_h + ch + gap - 1), fill=(26, 44, 72))

        buf = io.BytesIO()
        canvas.save(buf, format="PNG", optimize=True)
        return buf.getvalue(), total_w, total_h
    except Exception:
        # 无 Pillow 时安全兜底返回首帧 PNG
        first_png = bytes(frame_items[0]["png_bytes"])
        st = compute_png_luma_stats(first_png)
        return first_png, int(st.get("width") or cw), int(st.get("height") or ch)


def encode_orbit_gif(
    frame_items: Sequence[Mapping[str, Any]],
    *,
    frame_duration_ms: int = 280,
    max_bytes: int = 2_500_000,
    title: str = "UE5 Agent Harness 360 Orbit",
    mode_badge: str = "SIM 3D",
) -> tuple[bytes | None, str]:
    """将环拍 PNG 帧序列编码为带顶部方位角进度条 HUD 的自适应调色板 GIF89a。"""
    if not frame_items:
        return None, "NO_FRAMES"
    dur = max(100, min(1500, int(frame_duration_ms)))
    try:
        from PIL import Image, ImageDraw  # type: ignore
    except Exception:
        return None, "PILLOW_NOT_INSTALLED"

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
            frame = Image.new("RGB", (fw, fh + bar_h), (8, 13, 24))
            frame.paste(im, (0, bar_h))
            draw = ImageDraw.Draw(frame)
            draw.rectangle((0, 0, fw, bar_h), fill=(9, 15, 29))
            tag = str(item.get("tag") or f"Frame {idx + 1}")
            draw.text((10, 9), f"{title}  |  {tag}  [{idx + 1}/{total_n}]", fill=(224, 242, 254))
            draw.text((max(12, fw - 122), 9), mode_badge[:16], fill=accent)
            # 底部 3px 环绕进度条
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
            nw = max(240, int(round(rgb_frames[0].width * scale)))
            nh = max(160, int(round(rgb_frames[0].height * scale)))
            cur_frames = [fr.resize((nw, nh), Image.Resampling.LANCZOS) for fr in rgb_frames]
        for colors in (160, 128, 96, 64):
            cand = _try_save(cur_frames, colors)
            best_bytes = cand
            if len(cand) <= max_bytes:
                return cand, ""

    if best_bytes is not None and len(best_bytes) <= 8 * 1024 * 1024:
        return best_bytes, ""
    return None, "GIF_EXCEEDS_MAX_BYTES"


def build_orbit_visual_review_prompt(
    *,
    preset: str = "turntable_360",
    frames: int = 8,
    backend_mode: str = "sim",
    output_lang: str = "zh_ue",
    sketch_summary: Mapping[str, Any] | None = None,
    recipe_id: str = "sketch_blockout",
) -> str:
    """生成「2D 草图分镜 PNG + 2×2 四视图 360° 巡检 PNG」双图视觉自检提示词。"""
    mode_desc = "UE 5.8.4 实机视口 360° 环拍" if backend_mode == "ue5_live" else "Sim 离线 3D 预览 360° 环拍"
    preset_lbl = ORBIT_PRESET_LABELS.get(preset, preset)
    lines = [
        "# 多模态 360° 四视图视觉巡检与迭代优化任务（草图 vs 2×2 四视图双图对比）",
        "",
        f"- **来源配方**：`{recipe_id}`",
        f"- **巡检模式**：{mode_desc}（`{preset_lbl}`，共采样 `{frames}` 帧并拼合为 `2×2` 代表象限图）",
        "- **附件 1**：2D 创作工坊草图 / 多楼层同比例分镜宫格 PNG（设计意图基准）",
        "- **附件 2**：`2×2` 四视图立体巡检 PNG（从 4 个方位交叉呈现正面、侧面、背面与/或顶视结果）",
        "",
        "## 请严格按以下 5 项 360° 交叉核验清单逐项打分并给出修复建议",
        "1. **四面外墙闭合与背面盲区**：交叉对比正面与背面象限，检查是否存在单视角不可见的缺墙、错缝、穿模或漏光；",
        "2. **门洞 / 楼板开洞 / 布尔挖孔贯通性**：核查门洞、断头台或 GeometryScript 布尔楼板开洞（`opening`）以及拱门/舷窗是否完全穿透且无封死、破面或反转法线；",
        "3. **楼梯动线与上下层对齐**：检查直跑/螺旋楼梯（`stair`）踏步连续性、扶手遮挡与 `open_side` 出口方向是否顺畅；",
        "4. **悬空、错位与自定义元素替换清单**：检查柱子、掩体、灯光与每个 `UEH_Custom_*` 占位块在多视角下是否贴地（`UE_Z` 准确），并给出资产细化方案；",
        "5. **光照层次与阴影死角**：评估四个象限的主辅光对比与暗部可读性；若需修改，请严格遵循 `list_toolsets -> describe_toolsets -> describe_tools -> call_tool` 渐进发现并在单事务内批量执行 + 写后回读。",
    ]
    if isinstance(sketch_summary, Mapping):
        counts = sketch_summary.get("counts")
        if isinstance(counts, Mapping):
            lines.append(
                f"- **草图统计参考**：墙 {counts.get('walls', 0)} / 门 {counts.get('doors', 0)} / 柱 {counts.get('pillars', 0)} / 楼梯 {counts.get('stairs', 0)} / 开洞 {counts.get('openings', 0)} / 自定义 {counts.get('customs', 0)}"
            )
    if output_lang in ("en", "bilingual"):
        lines.extend(
            [
                "",
                "## 360° Quad Inspection Checklist (English Reference)",
                "Cross-check Attachment 1 (2D sketch / contact sheet) against Attachment 2 (2×2 multi-angle quad sheet). Inspect rear-side wall closure, boolean/cutout clearances, inverted normals, stair alignments, floating actors, and replacement plans for `UEH_Custom_*` placeholders.",
            ]
        )
    return "\n".join(lines)


def _capture_live_orbit_frames(
    exec_python_fn: Callable[[str], Any],
    poses: Sequence[Mapping[str, Any]],
    *,
    width: int,
    height: int,
    tmp_dir: Path,
    restore_camera: bool = True,
    per_frame_timeout_s: float = 5.5,
) -> tuple[list[dict[str, Any]], list[str]]:
    """通过注入的 `exec_python_fn(code)` 逐帧截取 UE 5.8 视口，并在 finally 严格恢复原相机。"""
    tmp_dir.mkdir(parents=True, exist_ok=True)
    orig_cam: dict[str, Any] | None = None
    captured: list[dict[str, Any]] = []
    notes: list[str] = []
    consecutive_exec_failures = 0
    try:
        for pose in poses:
            idx = int(pose["index"])
            stem = f"orb_{idx:02d}_{uuid.uuid4().hex[:6]}"
            out_png = tmp_dir / f"{stem}.png"
            cam_pose = {"location": pose["location"], "rotation": pose["rotation"]}
            script = build_ue_viewport_capture_script(
                str(out_png), width=width, height=height, camera_pose=cam_pose
            )
            try:
                resp = exec_python_fn(script)
            except Exception as exc:
                consecutive_exec_failures += 1
                notes.append(f"第 {idx + 1} 帧 ({pose['tag']}) 执行异常：{exc}")
                if consecutive_exec_failures >= 2:
                    notes.append("连续 2 帧底层执行失败，已提前中止剩余环拍以避免重复报错。")
                    break
                continue

            exec_failed = isinstance(resp, Mapping) and (
                resp.get("success") is False or resp.get("ok") is False
            )
            if exec_failed:
                consecutive_exec_failures += 1
                err_txt = str(resp.get("error") or "执行失败")
                notes.append(f"第 {idx + 1} 帧 ({pose['tag']}) 工具调用失败（跳过兜底）：{err_txt}")
                if consecutive_exec_failures >= 2:
                    notes.append("连续 2 帧工具调用失败，已提前中止剩余环拍以避免触发熔断。")
                    break
                continue

            consecutive_exec_failures = 0
            meta = _extract_capture_meta(resp, "UEH_CAPTURE_RESULT:")
            if orig_cam is None and meta and isinstance(meta.get("orig_camera"), dict):
                orig_cam = meta["orig_camera"]

            png_bytes: bytes | None = None
            method = "none"
            if meta and meta.get("ok"):
                png_bytes = _wait_for_stable_png(out_png, timeout_s=per_frame_timeout_s)
                if png_bytes is not None:
                    method = "ue5_high_res_screenshot"

            need_fb = png_bytes is None
            if png_bytes is not None:
                st_hi = compute_png_luma_stats(png_bytes)
                if 0.0 <= st_hi["luma_mean"] <= 6.0 or (0.0 <= st_hi["luma_mean"] <= 14.0 and st_hi["luma_std"] <= 3.5):
                    need_fb = True

            if need_fb:
                fb_stem = f"{stem}_sc"
                fb_script = build_ue_scenecapture_fallback_script(
                    str(tmp_dir),
                    f"{fb_stem}.png",
                    width=min(width, 1280),
                    height=min(height, 720),
                    camera_pose=cam_pose,
                    auto_studio_light=True,
                )
                exec_python_fn(fb_script)
                fb_bytes = _wait_for_exported_image_as_png(tmp_dir, fb_stem, timeout_s=4.0)
                if fb_bytes is not None:
                    if png_bytes is None:
                        png_bytes = fb_bytes
                        method = "ue5_scenecapture2d_fallback"
                    else:
                        if compute_png_luma_stats(fb_bytes)["luma_mean"] > compute_png_luma_stats(png_bytes)["luma_mean"] + 0.5:
                            png_bytes = fb_bytes
                            method = "ue5_scenecapture2d_fallback"

            if png_bytes is not None:
                luma = compute_png_luma_stats(png_bytes)
                captured.append(
                    {
                        "index": idx,
                        "azimuth_deg": pose["azimuth_deg"],
                        "elevation_deg": pose["elevation_deg"],
                        "tag": pose["tag"],
                        "capture_method": method,
                        "bytes": len(png_bytes),
                        "luma": luma,
                        "png_bytes": png_bytes,
                    }
                )
            else:
                notes.append(f"第 {idx + 1} 帧 ({pose['tag']}) 截屏超时已跳过。")
    finally:
        if restore_camera and orig_cam is not None:
            try:
                exec_python_fn(build_ue_restore_camera_script(orig_cam))
            except Exception as exc:
                notes.append(f"恢复视口相机失败：{exc}")
        shutil.rmtree(tmp_dir, ignore_errors=True)

    return captured, notes


def capture_orbit_via_rc_bridge(
    bridge: Any,
    bounds_cm: Mapping[str, Any] | None,
    *,
    preset: str = "turntable_360",
    frames: int = 8,
    width: int = 640,
    height: int = 360,
    elevation_deg: float = 32.0,
    frame_duration_ms: int = 260,
    tmp_parent: Path,
    max_gif_bytes: int = 1_900_000,
) -> dict[str, Any]:
    """供 `live_ue_benchmark.py` (`LT-08`) 直接复用的实机 Remote Control 环拍函数。"""
    from ue_harness.adapters.rc_python_translator import PYTHON_LIB_OBJECT_PATH

    def _exec(code: str) -> Any:
        return bridge._rc_put(
            "/remote/object/call",
            {
                "objectPath": PYTHON_LIB_OBJECT_PATH,
                "functionName": "ExecutePythonCommandEx",
                "parameters": {
                    "PythonCommand": code,
                    "ExecutionMode": "ExecuteFile",
                    "FileExecutionScope": "Private",
                },
                "generateTransaction": False,
            },
            timeout_s=25.0,
        )

    poses = compute_orbit_poses(bounds_cm, preset=preset, frames=frames, elevation_deg=elevation_deg)
    run_dir = tmp_parent / f"_tmp_orbit_{uuid.uuid4().hex[:8]}"
    captured, notes = _capture_live_orbit_frames(
        _exec, poses, width=width, height=height, tmp_dir=run_dir, restore_camera=True
    )
    if not captured:
        return {"ok": False, "frames": [], "notes": notes, "quad_png": None, "gif_bytes": None}

    quad_png, qw, qh = compose_quad_inspection_png(
        captured,
        title="UE 5.8.4 Live · 360° Quad Inspection",
        cell_w=min(640, width),
        cell_h=min(360, height),
        mode_badge="LIVE UE 5.8.4",
    )
    gif_bytes, gif_skip = encode_orbit_gif(
        captured,
        frame_duration_ms=frame_duration_ms,
        max_bytes=max_gif_bytes,
        title="UE 5.8.4 Live 360° Turntable",
        mode_badge="LIVE UE 5.8.4",
    )
    return {
        "ok": len(captured) == len(poses),
        "requested_frames": len(poses),
        "captured_frames": len(captured),
        "frame_stats": [
            {
                "index": f["index"],
                "tag": f["tag"],
                "method": f["capture_method"],
                "bytes": f["bytes"],
                **f["luma"],
            }
            for f in captured
        ],
        "quad_png": quad_png,
        "quad_size": [qw, qh],
        "quad_luma": compute_png_luma_stats(quad_png),
        "gif_bytes": gif_bytes,
        "gif_skipped_reason": gif_skip,
        "notes": notes,
    }


def _parse_int_field(raw: Any, default: int, field: str, lo: int, hi: int) -> int:
    if raw is None or raw == "":
        return default
    from ue_harness.workbench.studio import StudioValidationError

    if isinstance(raw, bool):
        raise StudioValidationError(f"{field} 必须为整数。", code="INVALID_PARAMS")
    if isinstance(raw, float):
        if not math.isfinite(raw) or not raw.is_integer():
            raise StudioValidationError(f"{field} 必须为有限整数：{raw!r}", code="INVALID_PARAMS")
        return max(lo, min(hi, int(raw)))
    try:
        val = int(raw)
    except (TypeError, ValueError, OverflowError) as exc:
        raise StudioValidationError(f"{field} 必须为有效整数：{raw!r}", code="INVALID_PARAMS") from exc
    return max(lo, min(hi, val))


def _validate_bounds_cm(raw: Any) -> dict[str, list[float]] | None:
    """校验可选 `bounds_cm` 必须含长度为 3 的有限非布尔 `min`/`max` 列表且 `min[i] <= max[i]`。"""
    if raw is None:
        return None
    from ue_harness.workbench.studio import StudioValidationError

    if not isinstance(raw, Mapping):
        raise StudioValidationError("bounds_cm 必须为包含 min/max 的字典对象。", code="INVALID_PARAMS")
    out: dict[str, list[float]] = {}
    for key in ("min", "max"):
        vec = raw.get(key)
        if not isinstance(vec, (list, tuple)) or len(vec) != 3:
            raise StudioValidationError(f"bounds_cm.{key} 必须为长度为 3 的数值数组。", code="INVALID_PARAMS")
        nums: list[float] = []
        for elem in vec:
            if isinstance(elem, bool) or not isinstance(elem, (int, float)):
                raise StudioValidationError(f"bounds_cm.{key} 元素必须为有效数值。", code="INVALID_PARAMS")
            fv = float(elem)
            if not math.isfinite(fv):
                raise StudioValidationError(f"bounds_cm.{key} 元素必须为有限数值。", code="INVALID_PARAMS")
            nums.append(fv)
        out[key] = nums
    for axis in range(3):
        if out["min"][axis] > out["max"][axis]:
            raise StudioValidationError("bounds_cm.min 不能大于 bounds_cm.max。", code="INVALID_PARAMS")
    return out


def _parse_float_field(raw: Any, default: float, field: str, lo: float, hi: float) -> float:
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        from ue_harness.workbench.studio import StudioValidationError

        raise StudioValidationError(f"{field} 必须为数值。", code="INVALID_PARAMS")
    try:
        val = float(raw)
    except (TypeError, ValueError) as exc:
        from ue_harness.workbench.studio import StudioValidationError

        raise StudioValidationError(f"{field} 必须为有效数值：{raw!r}", code="INVALID_PARAMS") from exc
    if not math.isfinite(val):
        from ue_harness.workbench.studio import StudioValidationError

        raise StudioValidationError(f"{field} 必须为有限数值。", code="INVALID_PARAMS")
    return max(lo, min(hi, val))


def capture_orbit_turntable(
    runtime: Any,
    payload: Mapping[str, Any] | None = None,
    *,
    compiled_actors: Sequence[Mapping[str, Any]] | None = None,
    bounds_cm: Mapping[str, Any] | None = None,
    sketch_summary: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """工作台统一 360° 环拍入口：同时持久化 2×2 四视图巡检 PNG 与 360° 动画 GIF。"""
    data = dict(payload or {})
    preset = str(data.get("preset") or "turntable_360").strip().lower()
    if preset not in VALID_ORBIT_PRESETS:
        preset = "turntable_360"
    default_frames = 4 if preset == "quad_inspection" else 8
    raw_frames = _parse_int_field(data.get("frames"), default_frames, "frames", 4, 16)
    frames = 4 if preset == "quad_inspection" else raw_frames
    width = _parse_int_field(data.get("width"), 640, "width", 320, 1280)
    height = _parse_int_field(data.get("height"), 360, "height", 200, 720)
    elevation_deg = _parse_float_field(data.get("elevation_deg"), 32.0, "elevation_deg", 15.0, 65.0)
    frame_duration_ms = _parse_int_field(data.get("frame_duration_ms"), 280, "frame_duration_ms", 120, 1200)
    per_frame_timeout_s = _parse_float_field(data.get("timeout_s"), 5.5, "timeout_s", 1.0, 25.0)
    export_gif = bool(data.get("export_gif", True))
    export_quad = bool(data.get("export_quad_sheet", True))
    restore_camera = bool(data.get("restore_camera", True))
    recipe_id = str(data.get("recipe_id") or "sketch_blockout")
    output_lang = str(data.get("output_lang") or "zh_ue")
    eff_bounds = (
        _validate_bounds_cm(bounds_cm)
        if bounds_cm is not None
        else _validate_bounds_cm(data.get("bounds_cm"))
    )

    backend_mode = str(getattr(runtime, "backend_mode", "sim") or "sim")
    poses = compute_orbit_poses(
        eff_bounds, preset=preset, frames=frames, elevation_deg=elevation_deg
    )
    t0 = time.perf_counter()
    captured: list[dict[str, Any]] = []
    notes: list[str] = []

    if backend_mode == "ue5_live":
        run_dir = Path(runtime.studio_store.sketches_dir) / f"_tmp_orbit_{uuid.uuid4().hex[:8]}"

        def _exec_rt(code: str) -> Any:
            internal_fn = getattr(runtime, "execute_internal_viewport_python", None)
            if callable(internal_fn):
                return internal_fn(code, timeout_s=max(10.0, per_frame_timeout_s + 12.0))
            return runtime.call_meta_tool(
                "call_tool",
                {"name": "execute_python", "arguments": {"code": code}},
                source="workbench_studio",
            )

        try:
            captured, notes = _capture_live_orbit_frames(
                _exec_rt,
                poses,
                width=width,
                height=height,
                tmp_dir=run_dir,
                restore_camera=restore_camera,
                per_frame_timeout_s=per_frame_timeout_s,
            )
        except Exception as exc:
            notes.append(f"实机环拍异常：{exc}")
    else:
        actors_list = list(compiled_actors or [])
        for pose in poses:
            raw_png = render_sim_viewport_png(
                actors_list,
                eff_bounds,
                angle="iso_overview",
                width=width,
                height=height,
                title=f"SIM 3D ORBIT ({pose['tag']})",
                yaw_deg=pose["sim_yaw_deg"],
                pitch_deg=pose["sim_pitch_deg"],
            )
            captured.append(
                {
                    "index": pose["index"],
                    "azimuth_deg": pose["azimuth_deg"],
                    "elevation_deg": pose["elevation_deg"],
                    "tag": pose["tag"],
                    "capture_method": "sim_3d_projection",
                    "bytes": len(raw_png),
                    "luma": compute_png_luma_stats(raw_png),
                    "png_bytes": raw_png,
                }
            )

    if not captured:
        return {
            "ok": False,
            "code": "ORBIT_CAPTURE_FAILED",
            "error": "未能截取到任何有效环拍帧，请确认 UE 5.8 视口已就绪。",
            "backend_mode": backend_mode,
            "preset": preset,
            "requested_frames": len(poses),
            "captured_frames": 0,
            "notes": notes,
        }

    mode_badge = "LIVE UE 5.8.4" if backend_mode == "ue5_live" else "SIM 3D PREVIEW"
    quad_entry: dict[str, Any] | None = None
    if export_quad:
        quad_png, _qw, _qh = compose_quad_inspection_png(
            captured,
            title=f"UE5 Agent Harness · {ORBIT_PRESET_LABELS.get(preset, preset)}",
            cell_w=min(640, width),
            cell_h=min(360, height),
            mode_badge=mode_badge,
        )
        quad_luma = compute_png_luma_stats(quad_png)
        quad_b64 = base64.b64encode(quad_png).decode("ascii")
        quad_lbl = f"{'UE5实机' if backend_mode == 'ue5_live' else 'Sim预览'} · 2×2 四视图巡检 ({len(captured)}帧)"
        quad_entry = runtime.studio_store.save_sketch_png(
            {
                "image_base64": quad_b64,
                "mode": "topdown_xy",
                "source": "orbit_quad",
                "label": quad_lbl,
            }
        )
        quad_entry["backend_mode"] = backend_mode
        quad_entry["preset"] = preset
        quad_entry["frames"] = len(captured)
        quad_entry["luma_mean"] = quad_luma["luma_mean"]
        quad_entry["luma_std"] = quad_luma["luma_std"]

    gif_entry: dict[str, Any] | None = None
    gif_skipped_reason = ""
    if export_gif:
        gif_bytes, gif_skipped_reason = encode_orbit_gif(
            captured,
            frame_duration_ms=frame_duration_ms,
            max_bytes=2_500_000,
            title="UE5 Agent Harness 360 Orbit",
            mode_badge=mode_badge,
        )
        if gif_bytes is not None:
            gif_lbl = f"{'UE5实机' if backend_mode == 'ue5_live' else 'Sim预览'} · 360° 环拍 ({len(captured)}帧)"
            gif_entry = runtime.studio_store.save_orbit_gif(
                gif_bytes,
                frames=len(captured),
                label=gif_lbl,
                backend_mode=backend_mode,
                preset=preset,
            )

    duration_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    luma_vals = [float(f["luma"]["luma_mean"]) for f in captured if float(f["luma"].get("luma_mean", -1)) >= 0]
    avg_luma = round(sum(luma_vals) / len(luma_vals), 2) if luma_vals else -1.0
    review_prompt = build_orbit_visual_review_prompt(
        preset=preset,
        frames=len(captured),
        backend_mode=backend_mode,
        output_lang=output_lang,
        sketch_summary=sketch_summary,
        recipe_id=recipe_id,
    )

    frame_meta = [
        {
            "index": f["index"],
            "azimuth_deg": f["azimuth_deg"],
            "elevation_deg": f["elevation_deg"],
            "tag": f["tag"],
            "capture_method": f["capture_method"],
            "bytes": f["bytes"],
            "luma_mean": f["luma"]["luma_mean"],
            "luma_std": f["luma"]["luma_std"],
        }
        for f in captured
    ]

    if hasattr(runtime, "events") and hasattr(runtime.events, "emit"):
        runtime.events.emit(
            "studio_orbit_capture",
            "workbench_studio",
            {
                "summary": f"360° 环拍完成 [{backend_mode}]：{len(captured)}/{len(poses)} 帧 ({duration_ms} ms)",
                "backend_mode": backend_mode,
                "preset": preset,
                "captured_frames": len(captured),
                "has_gif": gif_entry is not None,
                "has_quad": quad_entry is not None,
                "avg_luma": avg_luma,
            },
        )

    return {
        "ok": True,
        "backend_mode": backend_mode,
        "preset": preset,
        "preset_label": ORBIT_PRESET_LABELS.get(preset, preset),
        "requested_frames": len(poses),
        "captured_frames": len(captured),
        "duration_ms": duration_ms,
        "avg_luma": avg_luma,
        "quad_sketch": quad_entry,
        "gif": gif_entry,
        "gif_skipped_reason": gif_skipped_reason,
        "frames": frame_meta,
        "review_prompt": review_prompt,
        "notes": notes,
    }
