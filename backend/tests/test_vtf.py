"""VTF 解码器（services/vtf.py）单测：用合成数据验证 PNG 输出与错误降级。"""
import struct


def _png_size(png: bytes):
    assert png[:8] == b'\x89PNG\r\n\x1a\n'
    # IHDR 紧跟签名：长度(4)+'IHDR'(4)+宽(4)+高(4)
    assert png[12:16] == b'IHDR'
    w, h = struct.unpack('>II', png[16:24])
    return w, h


def _make_vtf_header(width, height, image_format, low_res_format=0xFFFFFFFF, lr_w=0, lr_h=0, header_size=80):
    """拼一个最小 VTF 7.x 头（不做 resource 字典）。"""
    buf = bytearray(header_size)
    buf[0:4] = b'VTF\x00'
    struct.pack_into('<II', buf, 4, 7, 4)          # version
    struct.pack_into('<H', buf, 12, header_size)   # headerSize
    struct.pack_into('<HH', buf, 16, width, height)
    struct.pack_into('<I', buf, 20, 0)             # flags
    struct.pack_into('<H', buf, 24, 1)             # frames
    struct.pack_into('<I', buf, 52, image_format)  # imageFormat
    buf[56] = 1                                     # mipCount
    struct.pack_into('<I', buf, 57, low_res_format)
    buf[61] = lr_w
    buf[62] = lr_h
    return bytes(buf)


def test_decode_dxt1_solid_red():
    from services.vtf import decode_vtf
    # 4x4 全红：c0=0xF800(红), c1=0x07E0(绿)，c0>c1；索引位全 0 -> 取 c0
    block = struct.pack('<HHI', 0xF800, 0x07E0, 0)
    data = _make_vtf_header(4, 4, 13) + block
    png = decode_vtf(data)
    assert png is not None
    assert _png_size(png) == (4, 4)


def test_decode_bgra8888():
    from services.vtf import decode_vtf
    # BGRA: 一个像素蓝(B=255,G=0,R=0,A=255)
    px = bytes([255, 0, 0, 255])
    data = _make_vtf_header(1, 1, 12) + px
    png = decode_vtf(data)
    assert png is not None
    assert _png_size(png) == (1, 1)


def test_decode_with_lowres_skip():
    from services.vtf import decode_vtf
    # 带 low-res（16x16 DXT1 = 16 块 * 8 = 128 字节），base mip 紧随其后
    lr = b'\x00' * 128
    block = struct.pack('<HHI', 0xF800, 0x07E0, 0)
    data = _make_vtf_header(4, 4, 13, low_res_format=13, lr_w=16, lr_h=16) + lr + block
    png = decode_vtf(data)
    assert png is not None
    assert _png_size(png) == (4, 4)


def test_decode_invalid_returns_none():
    from services.vtf import decode_vtf
    assert decode_vtf(b'not a vtf at all') is None
    assert decode_vtf(b'') is None
    # 未知格式
    data = _make_vtf_header(4, 4, 999) + b'\x00' * 64
    assert decode_vtf(data) is None
