# -*- coding: utf-8 -*-
"""图片无损扩容核心引擎。

在「不改动任何图像像素、不重新编码」的前提下，向图片文件容器内插入标准允许的
注释/私有数据块，从而增大文件占用的磁盘空间。解码结果与原始文件逐字节一致。

支持格式与填充手段：
  - JPEG：插入 COM(0xFFFE) 注释段（SOS 之前）
  - PNG ：插入 tEXt 文本块（IEND 之前，含正确 CRC32）
  - GIF ：插入 Comment Extension(0x21 0xFE)（Trailer 之前）
  - BMP ：尾部追加私有数据，并更新 bfSize 文件头字段
  - WEBP：插入自定义 RIFF chunk，并更新 RIFF 尺寸字段
  - TIFF：尾部追加私有数据（解码器按 IFD 偏移读取，忽略尾随字节）
"""
from __future__ import annotations

import math
import random
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

SUPPORTED_EXTS = {".jpg", ".jpeg", ".jepg", ".png", ".gif", ".bmp", ".webp", ".tif", ".tiff"}
UNIT_BYTES = {"B": 1, "KB": 1024, "MB": 1024 * 1024, "GB": 1024 ** 3}

SOI = b"\xff\xd8"
SOS_MARKER = 0xDA
PNG_SIG = b"\x89PNG\r\n\x1a\n"
SIGNATURE = b"JINF"  # 本工具写入的填充数据标识


class ImageInflateError(Exception):
    """扩容过程中的可预期错误。"""


@dataclass
class InflateResult:
    src: Path
    dst: Path
    fmt: str
    original_size: int
    new_size: int
    blocks_added: int
    pixel_identical: bool
    stream_identical: bool
    detail: str = ""


@dataclass
class InjectPlan:
    out: bytes
    insert_offset: int
    insert_len: int
    blocks_added: int
    header_patches: list[tuple[int, bytes]]  # (offset, original_bytes)，用于校验时还原


def detect_format(data: bytes) -> str:
    """按文件头魔数识别格式，返回规范名称；不支持则抛错。"""
    if data[:2] == SOI:
        return "JPEG"
    if data[:8] == PNG_SIG:
        return "PNG"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "GIF"
    if data[:2] == b"BM":
        return "BMP"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "WEBP"
    if data[:4] in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):
        return "TIFF"
    raise ImageInflateError("无法识别的图片格式（仅支持 JPG/PNG/GIF/BMP/WEBP/TIFF）")


def compute_target_size(original_size: int, mode: str, value: float, unit: str = "MB") -> int:
    """根据模式与单位计算目标文件字节数。

    mode: 'target'    扩大到指定大小（value + unit）
          'increase'  在原有基础上增加（value + unit）
          'scale'     扩大为原来的 value 倍
    """
    if value <= 0:
        raise ImageInflateError("扩容数值必须大于 0")
    if mode in ("target", "increase"):
        unit = unit.upper()
        if unit not in UNIT_BYTES:
            raise ImageInflateError(f"不支持的单位：{unit}")
    if mode == "target":
        target = round(value * UNIT_BYTES[unit])
    elif mode == "increase":
        target = original_size + round(value * UNIT_BYTES[unit])
    elif mode == "scale":
        target = round(original_size * value)
    else:
        raise ImageInflateError(f"未知的扩容模式：{mode}")
    if target <= original_size:
        raise ImageInflateError(
            f"目标体积（{target} 字节）不大于原文件（{original_size} 字节），"
            "本工具只做扩容，不能缩小"
        )
    return target


def _rand(seed: int, length: int) -> bytes:
    return SIGNATURE + random.Random(seed).randbytes(length - len(SIGNATURE)) \
        if length >= len(SIGNATURE) else random.Random(seed).randbytes(length)


# ----------------------------- JPEG --------------------------------------
def _find_sos_offset(data: bytes) -> int:
    if len(data) < 4 or data[:2] != SOI:
        raise ImageInflateError("不是有效的 JPEG 文件（缺少 SOI 标记）")
    pos, n = 2, len(data)
    while pos < n:
        if data[pos] != 0xFF:
            raise ImageInflateError(f"JPEG 段结构异常：偏移 {pos} 处应为 0xFF")
        start = pos
        while pos < n and data[pos] == 0xFF:
            pos += 1
        if pos >= n:
            raise ImageInflateError("JPEG 数据意外结束")
        marker = data[pos]
        pos += 1
        if marker == 0x00:
            raise ImageInflateError("JPEG 段结构异常：出现非法 FF 00")
        if marker == 0xD9:
            raise ImageInflateError("JPEG 中未找到 SOS 标记")
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            continue
        if pos + 2 > n:
            raise ImageInflateError("JPEG 段长度字段不完整")
        seg_len = int.from_bytes(data[pos:pos + 2], "big")
        if seg_len < 2 or pos + seg_len > n:
            raise ImageInflateError(f"JPEG 段长度非法（marker=0x{marker:02X}）")
        if marker == SOS_MARKER:
            return start
        pos += seg_len
    raise ImageInflateError("JPEG 中未找到 SOS 标记")


def _build_com_segments(total: int, seed: int) -> bytes:
    max_payload = 65533
    seg_overhead = 4
    max_seg = max_payload + seg_overhead
    n_seg = math.ceil(total / max_seg)
    payload_total = total - seg_overhead * n_seg
    if payload_total < 0 or payload_total > n_seg * max_payload:
        raise ImageInflateError("JPEG 填充段分配失败")
    rng = random.Random(seed)
    parts, remaining = [], payload_total
    for i in range(n_seg):
        plen = min(remaining, max_payload) if i < n_seg - 1 else remaining
        payload = SIGNATURE + rng.randbytes(plen - 4) if plen >= 4 else rng.randbytes(plen)
        parts.append(b"\xff\xfe" + (plen + 2).to_bytes(2, "big") + payload)
        remaining -= plen
    return b"".join(parts)


def _inject_jpeg(data: bytes, delta: int, seed: int) -> InjectPlan:
    if delta < 4:
        raise ImageInflateError("JPEG 至少需要增加 4 字节")
    sos = _find_sos_offset(data)
    segs = _build_com_segments(delta, seed)
    return InjectPlan(
        out=data[:sos] + segs + data[sos:],
        insert_offset=sos,
        insert_len=len(segs),
        blocks_added=math.ceil(delta / 65537),
        header_patches=[],
    )


# ------------------------------ PNG --------------------------------------
def _build_png_text_chunks(total: int, seed: int) -> bytes:
    """tEXt 块：4 长度 + 'tEXt' + 'JINF\\0' + payload + 4 CRC。"""
    max_payload = 1 << 20  # 每块最多 1MB 数据，兼顾兼容性
    overhead = 4 + 4 + 5 + 4  # 17
    n = math.ceil(total / (overhead + max_payload))
    payload_total = total - overhead * n
    if payload_total < 0 or payload_total > n * max_payload:
        raise ImageInflateError("PNG 填充块分配失败")
    rng = random.Random(seed)
    parts, remaining = [], payload_total
    for i in range(n):
        plen = min(remaining, max_payload) if i < n - 1 else remaining
        chunk_data = b"JINF\x00" + rng.randbytes(plen)
        body = b"tEXt" + chunk_data
        crc = zlib.crc32(body) & 0xFFFFFFFF
        parts.append(len(chunk_data).to_bytes(4, "big") + body + crc.to_bytes(4, "big"))
        remaining -= plen
    return b"".join(parts)


def _inject_png(data: bytes, delta: int, seed: int) -> InjectPlan:
    if delta < 17:
        raise ImageInflateError("PNG 至少需要增加 17 字节")
    pos, n = 8, len(data)
    iend = None
    while pos + 12 <= n:
        length = int.from_bytes(data[pos:pos + 4], "big")
        ctype = data[pos + 4:pos + 8]
        if ctype == b"IEND":
            iend = pos
            break
        pos += 12 + length
    if iend is None:
        raise ImageInflateError("PNG 中未找到 IEND 块")
    chunks = _build_png_text_chunks(delta, seed)
    return InjectPlan(
        out=data[:iend] + chunks + data[iend:],
        insert_offset=iend,
        insert_len=len(chunks),
        blocks_added=math.ceil(delta / ((1 << 20) + 17)),
        header_patches=[],
    )


# ------------------------------ GIF --------------------------------------
def _build_gif_comment(total: int, seed: int) -> bytes:
    """Comment Extension：0x21 0xFE + 子块*(1 长度 + 数据) + 0x00。"""
    n = math.ceil((total - 3) / 256)
    while n > 0 and (total - 3 - n) < n:  # 每子块至少 1 字节
        n -= 1
    if n < 1 or (total - 3 - n) > 255 * n:
        raise ImageInflateError("GIF 注释扩展分配失败（增量需至少 5 字节）")
    payload_total = total - 3 - n
    rng = random.Random(seed)
    parts, remaining = [b"\x21\xfe"], payload_total
    for i in range(n):
        plen = min(remaining, 255) if i < n - 1 else remaining
        parts.append(bytes([plen]) + rng.randbytes(plen))
        remaining -= plen
    parts.append(b"\x00")
    return b"".join(parts)


def _inject_gif(data: bytes, delta: int, seed: int) -> InjectPlan:
    if delta < 5:
        raise ImageInflateError("GIF 至少需要增加 5 字节")
    # Trailer 0x3B 位于文件末尾；从末尾向前定位最后一个 Trailer
    pos = len(data) - 1
    while pos >= 0 and data[pos] != 0x3B:
        pos -= 1
    if pos < 0:
        raise ImageInflateError("GIF 中未找到 Trailer(0x3B)")
    ext = _build_gif_comment(delta, seed)
    return InjectPlan(
        out=data[:pos] + ext + data[pos:],
        insert_offset=pos,
        insert_len=len(ext),
        blocks_added=1,
        header_patches=[],
    )


# ------------------------------ BMP --------------------------------------
def _inject_bmp(data: bytes, delta: int, seed: int) -> InjectPlan:
    if len(data) < 14:
        raise ImageInflateError("BMP 文件头不完整")
    if delta < 4:
        raise ImageInflateError("BMP 至少需要增加 4 字节")
    padding = _rand(seed, delta)
    out = data + padding
    old_size = data[2:6]
    out = out[:2] + len(out).to_bytes(4, "little") + out[6:]
    return InjectPlan(
        out=out,
        insert_offset=len(data),
        insert_len=len(padding),
        blocks_added=1,
        header_patches=[(2, old_size)],
    )


# ----------------------------- WEBP --------------------------------------
def _build_webp_chunks(total: int, seed: int) -> bytes:
    """自定义 RIFF chunk（FourCC='JINF'）。chunk 总长恒为偶数，payload 取偶数免对齐。"""
    max_payload = 1 << 20  # 偶数
    overhead = 8  # 'JINF' + 4 字节长度
    n = math.ceil(total / (overhead + max_payload))
    payload_total = total - overhead * n
    if payload_total < 0 or payload_total > n * max_payload:
        raise ImageInflateError("WEBP 填充块分配失败")
    rng = random.Random(seed)
    parts, remaining = [], payload_total
    for i in range(n):
        plen = min(remaining, max_payload) if i < n - 1 else remaining
        parts.append(b"JINF" + plen.to_bytes(4, "little") + rng.randbytes(plen))
        remaining -= plen
    result = b"".join(parts)
    if len(result) != total:
        raise ImageInflateError("WEBP 填充块长度校验失败")
    return result


def _inject_webp(data: bytes, delta: int, seed: int) -> InjectPlan:
    if delta < 8:
        raise ImageInflateError("WEBP 至少需要增加 8 字节")
    # RIFF chunk 总长恒为偶数；若目标增量为奇数，最后补 1 字节尾随对齐字节
    pad_tail = delta % 2
    chunk_delta = delta - pad_tail
    chunks = _build_webp_chunks(chunk_delta, seed) + (b"\x00" if pad_tail else b"")
    out = data + chunks
    old_riff_size = data[4:8]
    out = out[:4] + (len(out) - 8 - pad_tail).to_bytes(4, "little") + out[8:]
    return InjectPlan(
        out=out,
        insert_offset=len(data),
        insert_len=len(chunks),
        blocks_added=math.ceil(chunk_delta / ((1 << 20) + 8)),
        header_patches=[(4, old_riff_size)],
    )


# ------------------------------ TIFF -------------------------------------
def _inject_tiff(data: bytes, delta: int, seed: int) -> InjectPlan:
    if delta < 4:
        raise ImageInflateError("TIFF 至少需要增加 4 字节")
    padding = _rand(seed, delta)
    return InjectPlan(
        out=data + padding,
        insert_offset=len(data),
        insert_len=len(padding),
        blocks_added=1,
        header_patches=[],
    )


INJECTORS = {
    "JPEG": _inject_jpeg,
    "PNG": _inject_png,
    "GIF": _inject_gif,
    "BMP": _inject_bmp,
    "WEBP": _inject_webp,
    "TIFF": _inject_tiff,
}


def recover_original(out: bytes, plan: InjectPlan) -> bytes:
    """从扩容结果中移除填充块并还原头部字段，用于验证原数据零改动。"""
    buf = bytearray(out[:plan.insert_offset] + out[plan.insert_offset + plan.insert_len:])
    for off, orig in plan.header_patches:
        buf[off:off + len(orig)] = orig
    return bytes(buf)


def decode_pixels(path: Path) -> tuple[tuple[int, int], str, bytes]:
    with Image.open(path) as img:
        img.load()
        return img.size, img.mode, img.tobytes()


def inflate_file(
    src: Path,
    dst: Path,
    mode: str,
    value: float,
    unit: str = "MB",
    *,
    verify: bool = True,
    seed: int = 20261228,
) -> InflateResult:
    """对单张图片无损扩容，写入 dst 并返回校验结果。"""
    src, dst = Path(src), Path(dst)
    data = src.read_bytes()
    fmt = detect_format(data)
    original_size = len(data)
    target_size = compute_target_size(original_size, mode, value, unit)
    delta = target_size - original_size
    plan = INJECTORS[fmt](data, delta, seed)
    if len(plan.out) != target_size:
        raise ImageInflateError(
            f"输出体积与目标不符（期望 {target_size}，实际 {len(plan.out)}）"
        )

    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".tmp")
    try:
        tmp.write_bytes(plan.out)
        written = tmp.read_bytes()
        stream_identical = recover_original(written, plan) == data
        pixel_identical = True
        if verify:
            s1, m1, p1 = decode_pixels(src)
            s2, m2, p2 = decode_pixels(tmp)
            pixel_identical = (s1 == s2 and m1 == m2 and p1 == p2)
            if not pixel_identical:
                raise ImageInflateError("像素一致性校验失败，已中止写入")
            if not stream_identical:
                raise ImageInflateError("原始数据流一致性校验失败，已中止写入")
        tmp.replace(dst)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise

    return InflateResult(
        src=src,
        dst=dst,
        fmt=fmt,
        original_size=original_size,
        new_size=len(plan.out),
        blocks_added=plan.blocks_added,
        pixel_identical=pixel_identical,
        stream_identical=stream_identical,
        detail="像素逐字节一致 · 原始编码数据未改动",
    )
