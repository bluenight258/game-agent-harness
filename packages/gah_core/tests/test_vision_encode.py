"""测试 gah_core.vision.encode：看图附件降分辨率、双编码择小与输入校验。"""

from __future__ import annotations

import io
import random
import struct
import zlib

from PIL import Image
import pytest

from gah_core.vision.encode import encode_capture_for_llm


def _encode_pil_png(img: Image.Image, *, optimize: bool = False) -> bytes:
    """将 Pillow 图像编码为合法 PNG 字节流。"""
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=optimize)
    return buf.getvalue()


def _make_noisy_image(width: int, height: int, *, mode: str = "RGB", seed: int = 42) -> Image.Image:
    """生成确定性复杂噪声纹理图，确保 JPEG 路径体积显著小于 PNG。"""
    channels = len(mode)
    rng = random.Random(seed)
    raw = rng.randbytes(width * height * channels)
    return Image.frombytes(mode, (width, height), raw)


def _make_truncated_pseudo_png(width: int = 24, height: int = 18) -> bytes:
    """构造仅有 PNG 魔数与截断 IDAT 的伪 PNG 字节流。"""
    sig = b"\x89PNG\r\n\x1a\n"

    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress(b"\x00\x11\x22\x33\xff")
    return sig + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def test_large_image_downscaled_to_max_side() -> None:
    """1284x760 大图按默认 max_side=960 等比缩小为 960x568，宽高比误差小于 1 像素。"""
    src_landscape = _make_noisy_image(1284, 760, mode="RGB", seed=101)
    raw_landscape = _encode_pil_png(src_landscape)

    out_bytes, mime = encode_capture_for_llm(raw_landscape)
    assert mime in ("image/png", "image/jpeg")

    with Image.open(io.BytesIO(out_bytes)) as decoded:
        decoded.load()
        out_w, out_h = decoded.size
        assert max(out_w, out_h) == 960
        assert (out_w, out_h) == (960, 568)
        expected_short = 760 * 960 / 1284
        assert abs(out_h - expected_short) < 1.0
        assert (decoded.format == "JPEG" and mime == "image/jpeg") or (
            decoded.format == "PNG" and mime == "image/png"
        )

    # 竖屏 760x1284 同样严格把长边缩到 960、短边缩到 568
    src_portrait = _make_noisy_image(760, 1284, mode="RGB", seed=102)
    out_p_bytes, p_mime = encode_capture_for_llm(_encode_pil_png(src_portrait))
    assert p_mime in ("image/png", "image/jpeg")
    with Image.open(io.BytesIO(out_p_bytes)) as decoded_p:
        decoded_p.load()
        assert decoded_p.size == (568, 960)


def test_small_image_not_upscaled() -> None:
    """640x360 与 960x540 不超过 max_side 的图像保持原分辨率，绝不放大。"""
    for size in ((640, 360), (960, 540)):
        img = _make_noisy_image(size[0], size[1], mode="RGB", seed=201)
        out_bytes, mime = encode_capture_for_llm(_encode_pil_png(img))
        assert mime in ("image/png", "image/jpeg")
        with Image.open(io.BytesIO(out_bytes)) as decoded:
            decoded.load()
            assert decoded.size == size


def test_never_larger_than_input() -> None:
    """纯色大图、纯色极小图均不大于原 PNG 字节数；复杂噪声大图选中 JPEG 且大幅变小。"""
    # 1. 纯色 1280x720 PNG（即使输入已 optimize=True）
    solid_large = _encode_pil_png(Image.new("RGB", (1280, 720), (30, 60, 90)), optimize=True)
    out_sl, mime_sl = encode_capture_for_llm(solid_large)
    assert len(out_sl) <= len(solid_large)
    assert mime_sl == "image/png"
    with Image.open(io.BytesIO(out_sl)) as dec_sl:
        dec_sl.load()
        assert dec_sl.size == (960, 540)

    # 2. 纯色小图 320x240 PNG（未缩放时将原始 png_bytes 纳入候选，严格不大于输入）
    solid_small = _encode_pil_png(Image.new("RGB", (320, 240), (18, 42, 76)), optimize=True)
    out_ss, mime_ss = encode_capture_for_llm(solid_small)
    assert len(out_ss) <= len(solid_small)
    assert mime_ss == "image/png"
    with Image.open(io.BytesIO(out_ss)) as dec_ss:
        dec_ss.load()
        assert dec_ss.size == (320, 240)

    # 3. 复杂纹理/噪声 1280x720 PNG 必然命中 JPEG 路径并返回 "image/jpeg"
    noisy_large = _encode_pil_png(_make_noisy_image(1280, 720, mode="RGB", seed=303))
    out_nl, mime_nl = encode_capture_for_llm(noisy_large)
    assert mime_nl == "image/jpeg"
    assert len(out_nl) < len(noisy_large)
    with Image.open(io.BytesIO(out_nl)) as dec_nl:
        dec_nl.load()
        assert dec_nl.format == "JPEG"
        assert dec_nl.size == (960, 540)


def test_alpha_image_jpeg_path_works() -> None:
    """带透明通道的 RGBA 复杂图合到纯黑底后成功走 JPEG 路径，LA 与透明 P 模式也安全处理。"""
    rgba_noisy = _make_noisy_image(1280, 720, mode="RGBA", seed=404)
    rgba_png = _encode_pil_png(rgba_noisy)

    out_bytes, mime = encode_capture_for_llm(rgba_png)
    assert mime == "image/jpeg"
    assert len(out_bytes) < len(rgba_png)
    with Image.open(io.BytesIO(out_bytes)) as dec:
        dec.load()
        assert dec.format == "JPEG"
        assert dec.mode == "RGB"
        assert dec.size == (960, 540)

    # 验证完全透明区域（RGB 为亮红但 alpha=0）合成到纯黑底 (0, 0, 0)
    mixed = _make_noisy_image(256, 256, mode="RGBA", seed=405)
    transparent_patch = Image.new("RGBA", (128, 128), (255, 0, 0, 0))
    mixed.paste(transparent_patch, (0, 0))
    out_mixed, mixed_mime = encode_capture_for_llm(_encode_pil_png(mixed))
    assert mixed_mime == "image/jpeg"
    with Image.open(io.BytesIO(out_mixed)) as dec_mixed:
        dec_mixed.load()
        r, g, b = dec_mixed.getpixel((32, 32))
        assert max(r, g, b) < 16

    # LA 模式与带透明索引的 P 模式均正常编码不抛异常
    la_img = _make_noisy_image(320, 240, mode="LA", seed=406)
    out_la, mime_la = encode_capture_for_llm(_encode_pil_png(la_img))
    assert mime_la in ("image/png", "image/jpeg")
    assert len(out_la) <= len(_encode_pil_png(la_img))

    p_img = Image.new("P", (1024, 600), 0)
    p_img.putpalette([0, 0, 0, 220, 40, 40] + [0] * 762)
    p_buf = io.BytesIO()
    p_img.save(p_buf, format="PNG", transparency=0)
    out_p, mime_p = encode_capture_for_llm(p_buf.getvalue())
    assert mime_p in ("image/png", "image/jpeg")
    with Image.open(io.BytesIO(out_p)) as dec_p:
        dec_p.load()
        assert max(dec_p.size) == 960


def test_invalid_input_raises() -> None:
    """空字节、非 bytes、随机乱码、JPEG 字节、截断 PNG 以及非法参数均抛出 ValueError。"""
    valid_png = _encode_pil_png(Image.new("RGB", (64, 64), (10, 20, 30)))

    jpg_buf = io.BytesIO()
    Image.new("RGB", (64, 64), (10, 20, 30)).save(jpg_buf, format="JPEG", quality=80)
    jpeg_bytes = jpg_buf.getvalue()

    bad_payloads: list[object] = [
        b"",
        None,
        "not-bytes",
        bytearray(valid_png),
        b"random garbage bytes 1234567890",
        jpeg_bytes,
        _make_truncated_pseudo_png(24, 18),
    ]
    for bad in bad_payloads:
        with pytest.raises(ValueError):
            encode_capture_for_llm(bad)  # type: ignore[arg-type]

    for bad_side in (0, -1, -960, True, False, "960", 12.5):
        with pytest.raises(ValueError):
            encode_capture_for_llm(valid_png, max_side=bad_side)  # type: ignore[arg-type]

    for bad_quality in (0, -5, 101, True, False, "80", 80.5):
        with pytest.raises(ValueError):
            encode_capture_for_llm(valid_png, jpeg_quality=bad_quality)  # type: ignore[arg-type]
