"""极简 VTF（Valve Texture Format）解码器。

用途：很多本地角色/皮肤类 Mod 的 VPK 里没有 addonimage.jpg 这类封面，
但一定带 VGUI 立绘贴图（materials/vgui/*.vtf）。把这些 DXT1/DXT5 贴图
解码成 PNG，就能给这些 Mod 一张真正可用的预览图，而不是一块空白占位。

只求「能出一张像样的预览」，不追求完整实现：
- 支持 DXT1 / DXT5（VGUI 立绘最常用）；
- 顺带支持几种无压缩格式（BGRA8888 / RGBA8888 / BGRX8888 / BGR888 / RGB888 / ARGB8888 / ABGR8888 / RGB565）；
- 只解最大 mip（mip0），忽略 mipmap 链 / cubemap / 多帧；
- 任何异常/不支持的格式一律返回 None（调用方回退占位图，绝不让扫描崩）。

输出 PNG 字节（用 Pillow 保存）。
"""
from __future__ import annotations

import struct
import zlib
from typing import Optional


def _encode_png(width: int, height: int, rgba: bytes) -> bytes:
    """把 RGBA 像素编码成 PNG（纯标准库，不依赖 Pillow）。"""
    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack('>I', len(data)) + tag + data
                + struct.pack('>I', zlib.crc32(tag + data) & 0xFFFFFFFF))

    # 每行前加一个 filter 字节 0（None）
    stride = width * 4
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        raw.extend(rgba[y * stride:(y + 1) * stride])

    ihdr = struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0)
    return (b'\x89PNG\r\n\x1a\n'
            + chunk(b'IHDR', ihdr)
            + chunk(b'IDAT', zlib.compress(bytes(raw), 6))
            + chunk(b'IEND', b''))

# VTF ImageFormat 枚举中我们会处理的几种
_FMT_RGBA8888 = 0
_FMT_ABGR8888 = 1
_FMT_RGB888 = 2
_FMT_BGR888 = 3
_FMT_RGB565 = 4
_FMT_I8 = 5
_FMT_IA88 = 6
_FMT_ARGB8888 = 11
_FMT_BGRA8888 = 12
_FMT_DXT1 = 13
_FMT_DXT5 = 15
_FMT_BGRX8888 = 16

# 每种格式的 4x4 块字节数（用于算 low-res 图大小）；无压缩格式不在块表里
_BLOCK_BYTES = {_FMT_DXT1: 8, _FMT_DXT5: 16}


def _rgb565(c: int) -> tuple[int, int, int]:
    r = (c >> 11) & 0x1F
    g = (c >> 5) & 0x3F
    b = c & 0x1F
    return (r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)


def _decode_dxt1(data: bytes, w: int, h: int) -> bytes:
    out = bytearray(w * h * 4)
    bw = (w + 3) // 4
    bh = (h + 3) // 4
    p = 0
    for by in range(bh):
        for bx in range(bw):
            if p + 8 > len(data):
                break
            c0 = data[p] | (data[p + 1] << 8)
            c1 = data[p + 2] | (data[p + 3] << 8)
            bits = data[p + 4] | (data[p + 5] << 8) | (data[p + 6] << 16) | (data[p + 7] << 24)
            p += 8
            r0, g0, b0 = _rgb565(c0)
            r1, g1, b1 = _rgb565(c1)
            if c0 > c1:
                pal = [
                    (r0, g0, b0, 255),
                    (r1, g1, b1, 255),
                    ((2 * r0 + r1) // 3, (2 * g0 + g1) // 3, (2 * b0 + b1) // 3, 255),
                    ((r0 + 2 * r1) // 3, (g0 + 2 * g1) // 3, (b0 + 2 * b1) // 3, 255),
                ]
            else:
                pal = [
                    (r0, g0, b0, 255),
                    (r1, g1, b1, 255),
                    ((r0 + r1) // 2, (g0 + g1) // 2, (b0 + b1) // 2, 255),
                    (0, 0, 0, 0),
                ]
            for yy in range(4):
                for xx in range(4):
                    px = bx * 4 + xx
                    py = by * 4 + yy
                    if px >= w or py >= h:
                        continue
                    idx = (bits >> (2 * (yy * 4 + xx))) & 3
                    o = (py * w + px) * 4
                    r, g, b, a = pal[idx]
                    out[o] = r
                    out[o + 1] = g
                    out[o + 2] = b
                    out[o + 3] = a
    return bytes(out)


def _decode_dxt5(data: bytes, w: int, h: int) -> bytes:
    out = bytearray(w * h * 4)
    bw = (w + 3) // 4
    bh = (h + 3) // 4
    p = 0
    for by in range(bh):
        for bx in range(bw):
            if p + 16 > len(data):
                break
            a0 = data[p]
            a1 = data[p + 1]
            if a0 > a1:
                alphas = [a0, a1] + [
                    ((7 - i) * a0 + i * a1) // 7 for i in range(1, 7)
                ]
            else:
                alphas = [a0, a1] + [
                    ((5 - i) * a0 + i * a1) // 5 for i in range(1, 5)
                ] + [0, 255]
            abit = int.from_bytes(data[p + 2:p + 8], 'little')
            c0 = data[p + 8] | (data[p + 9] << 8)
            c1 = data[p + 10] | (data[p + 11] << 8)
            cbits = data[p + 12] | (data[p + 13] << 8) | (data[p + 14] << 16) | (data[p + 15] << 24)
            p += 16
            r0, g0, b0 = _rgb565(c0)
            r1, g1, b1 = _rgb565(c1)
            pal = [
                (r0, g0, b0),
                (r1, g1, b1),
                ((2 * r0 + r1) // 3, (2 * g0 + g1) // 3, (2 * b0 + b1) // 3),
                ((r0 + 2 * r1) // 3, (g0 + 2 * g1) // 3, (b0 + 2 * b1) // 3),
            ]
            for yy in range(4):
                for xx in range(4):
                    px = bx * 4 + xx
                    py = by * 4 + yy
                    if px >= w or py >= h:
                        continue
                    ci = (cbits >> (2 * (yy * 4 + xx))) & 3
                    ai = (abit >> (3 * (yy * 4 + xx))) & 7
                    r, g, b = pal[ci]
                    o = (py * w + px) * 4
                    out[o] = r
                    out[o + 1] = g
                    out[o + 2] = b
                    out[o + 3] = alphas[ai] if ai < len(alphas) else 255
    return bytes(out)


def _decode_uncompressed(data: bytes, w: int, h: int, fmt: int) -> bytes:
    out = bytearray(w * h * 4)
    n = w * h
    if fmt == _FMT_BGRA8888 or fmt == _FMT_BGRX8888:
        for i in range(n):
            o = i * 4
            out[o] = data[o + 2]
            out[o + 1] = data[o + 1]
            out[o + 2] = data[o]
            out[o + 3] = 255 if fmt == _FMT_BGRX8888 else data[o + 3]
    elif fmt == _FMT_RGBA8888:
        out[:] = data[:n * 4]
    elif fmt == _FMT_ABGR8888:
        for i in range(n):
            o = i * 4
            out[o] = data[o + 3]
            out[o + 1] = data[o + 2]
            out[o + 2] = data[o + 1]
            out[o + 3] = data[o]
    elif fmt == _FMT_ARGB8888:
        for i in range(n):
            o = i * 4
            out[o] = data[o + 1]
            out[o + 1] = data[o + 2]
            out[o + 2] = data[o + 3]
            out[o + 3] = data[o]
    elif fmt == _FMT_BGR888 or fmt == _FMT_RGB888:
        for i in range(n):
            si = i * 3
            o = i * 4
            if fmt == _FMT_BGR888:
                out[o] = data[si + 2]
                out[o + 1] = data[si + 1]
                out[o + 2] = data[si]
            else:
                out[o] = data[si]
                out[o + 1] = data[si + 1]
                out[o + 2] = data[si + 2]
            out[o + 3] = 255
    elif fmt == _FMT_RGB565:
        for i in range(n):
            c = data[i * 2] | (data[i * 2 + 1] << 8)
            r, g, b = _rgb565(c)
            o = i * 4
            out[o] = r
            out[o + 1] = g
            out[o + 2] = b
            out[o + 3] = 255
    else:
        return b''
    return bytes(out)


def decode_vtf(data: bytes) -> Optional[bytes]:
    """把 VTF 字节解码成 PNG 字节。失败/不支持返回 None。"""
    if len(data) < 64 or data[:4] != b'VTF\x00':
        return None
    try:
        ver_major, ver_minor = struct.unpack('<II', data[4:12])
        header_size = struct.unpack('<H', data[12:14])[0]
        width, height = struct.unpack('<HH', data[16:20])
        image_format = struct.unpack('<I', data[52:56])[0]
        mip_count = data[56]
        low_res_format = struct.unpack('<I', data[57:61])[0]
        low_res_w = data[61]
        low_res_h = data[62]

        if width == 0 or height == 0 or width > 4096 or height > 4096:
            return None

        # 高分辨率图数据紧跟「header + 低分辨率缩略图」之后
        offset = header_size
        if low_res_format != 0xFFFFFFFF and low_res_w > 0 and low_res_h > 0:
            lb = _BLOCK_BYTES.get(low_res_format)
            if lb:
                lbw = (low_res_w + 3) // 4
                lbh = (low_res_h + 3) // 4
                offset += lbw * lbh * lb
            else:
                # 非 DXT 的 low-res 极少见，算不出就放弃
                return None

        bw = (width + 3) // 4
        bh = (height + 3) // 4
        if image_format == _FMT_DXT1:
            need = bw * bh * 8
            chunk = data[offset:offset + need]
            if len(chunk) < need:
                return None
            pixels = _decode_dxt1(chunk, width, height)
        elif image_format == _FMT_DXT5:
            need = bw * bh * 16
            chunk = data[offset:offset + need]
            if len(chunk) < need:
                return None
            pixels = _decode_dxt5(chunk, width, height)
        else:
            bpp = {_FMT_RGBA8888: 4, _FMT_ABGR8888: 4, _FMT_BGRA8888: 4, _FMT_BGRX8888: 4,
                   _FMT_ARGB8888: 4, _FMT_RGB888: 3, _FMT_BGR888: 3, _FMT_RGB565: 2}.get(image_format)
            if not bpp:
                return None
            need = width * height * bpp
            chunk = data[offset:offset + need]
            if len(chunk) < need:
                return None
            pixels = _decode_uncompressed(chunk, width, height, image_format)
            if not pixels:
                return None

        return _encode_png(width, height, pixels)
    except Exception:
        return None
