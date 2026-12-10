"""发给多模态大模型的看图附件降分辨率与双编码择小工具。"""

from __future__ import annotations

import io
from typing import Final

from PIL import Image

_PNG_SIGNATURE: Final[bytes] = b"\x89PNG\r\n\x1a\n"
_LANCZOS = getattr(Image, "Resampling", Image).LANCZOS


def _flatten_to_rgb_on_black(img: Image.Image) -> Image.Image:
    """将含透明通道或调色板透明色的图像合成到纯黑底 (0, 0, 0) 并转为 RGB。"""
    has_transparency = img.mode in ("RGBA", "LA", "PA") or (
        img.mode == "P" and "transparency" in img.info
    )
    if has_transparency:
        rgba = img.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (0, 0, 0, 255))
        return Image.alpha_composite(background, rgba).convert("RGB")
    if img.mode != "RGB":
        return img.convert("RGB")
    return img


def encode_capture_for_llm(
    png_bytes: bytes,
    *,
    max_side: int = 960,
    jpeg_quality: int = 80,
) -> tuple[bytes, str]:
    """将合法 PNG 截图按长边上限等比缩小，并在 PNG/JPEG 双编码中择小返回。

    参数：
        png_bytes: 原始 PNG 字节流；仅在内存中转码，绝不改写磁盘原始文件。
        max_side: 允许的最大长边像素值，必须为正整数（默认 960）。
        jpeg_quality: JPEG 编码质量，范围 1 至 100（默认 80）。

    返回：
        ``(encoded_bytes, mime_type)`` 二元组，其中 ``mime_type`` 为
        ``"image/png"`` 或 ``"image/jpeg"``；两者字节数相同时优先返回 ``"image/png"``。

    异常：
        ValueError: 输入不是合法 PNG 字节流、图片数据损坏或截断，或参数非法。
    """
    if not isinstance(png_bytes, bytes):
        raise ValueError("png_bytes 必须为 bytes 类型。")
    if not png_bytes or not png_bytes.startswith(_PNG_SIGNATURE):
        raise ValueError("png_bytes 为空或缺少合法 PNG 文件头魔数。")
    if isinstance(max_side, bool) or not isinstance(max_side, int) or max_side <= 0:
        raise ValueError(f"max_side 必须为正整数，实际收到：{max_side!r}")
    if (
        isinstance(jpeg_quality, bool)
        or not isinstance(jpeg_quality, int)
        or not (1 <= jpeg_quality <= 100)
    ):
        raise ValueError(f"jpeg_quality 必须为 1 至 100 的整数，实际收到：{jpeg_quality!r}")

    try:
        with Image.open(io.BytesIO(png_bytes)) as opened:
            if opened.format != "PNG":
                raise ValueError(f"输入图像格式不是 PNG，实际格式：{opened.format!r}")
            opened.load()
            width, height = opened.size
            if width <= 0 or height <= 0:
                raise ValueError(f"图像尺寸非法：{width}x{height}")

            longest = max(width, height)
            was_resized = longest > max_side
            if was_resized:
                if width >= height:
                    new_w = max_side
                    new_h = max(1, round(height * max_side / width))
                else:
                    new_h = max_side
                    new_w = max(1, round(width * max_side / height))

                # 含透明索引的调色板图在缩放前先展开为 RGBA，防止缩放丢失透明通道
                resize_src = (
                    opened.convert("RGBA")
                    if opened.mode == "P" and "transparency" in opened.info
                    else opened
                )
                work_img = resize_src.resize((new_w, new_h), _LANCZOS)
            else:
                work_img = opened

            # 候选 1：PNG（optimize=True）；未缩放时将原始 png_bytes 一并纳入比较，防止重编码变大
            png_buf = io.BytesIO()
            if not was_resized and work_img.mode == "P" and "transparency" in work_img.info:
                work_img.save(
                    png_buf,
                    format="PNG",
                    optimize=True,
                    transparency=work_img.info["transparency"],
                )
            else:
                work_img.save(png_buf, format="PNG", optimize=True)
            png_candidate = png_buf.getvalue()
            if not was_resized and len(png_bytes) <= len(png_candidate):
                png_candidate = png_bytes

            # 候选 2：JPEG（含透明通道先合成纯黑底再转 RGB）
            rgb_img = _flatten_to_rgb_on_black(work_img)
            jpeg_buf = io.BytesIO()
            rgb_img.save(jpeg_buf, format="JPEG", quality=jpeg_quality, optimize=True)
            jpeg_candidate = jpeg_buf.getvalue()
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"无法解码合法 PNG 字节流：{exc}") from exc

    if len(jpeg_candidate) < len(png_candidate):
        return jpeg_candidate, "image/jpeg"
    return png_candidate, "image/png"
