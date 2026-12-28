# -*- coding: utf-8 -*-
"""加密容器隐藏（新增模块，不改动原扩容引擎 image_inflate.py）。

把秘密信息用密码加密后，以独立标识 JSTG 写入图片容器的注释/私有数据块；
提取时按密码解密。与扩容功能使用的 JINF 块互不干扰，二者可共存于同一张图。

- 加密：PBKDF2-HMAC-SHA256(200000 轮, 16B 随机盐) 派生密钥 + Fernet(AES-128-CBC + HMAC-SHA256) 认证加密
- 只从 image_inflate 只读导入格式识别 / 像素校验工具，不修改原文件任何代码
"""
from __future__ import annotations

import base64
import hashlib
import math
import os
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from image_inflate import (
    ImageInflateError, InjectPlan, decode_pixels, detect_format, recover_original,
)

STEGO_MAGIC = b"JSTG"     # 隐写块标识，区别于扩容填充的 b"JINF"
VERSION = 1
PBKDF2_ITERS = 200_000
HEADER_SIZE = 16          # MAGIC(4) + seq(4) + total(4) + piece_len(4)

# 每种格式单个容器块可承载的最大 piece 字节数（None 表示单块不限，用于尾部追加格式）
MAX_PIECE = {
    "JPEG": 65533 - HEADER_SIZE,
    "PNG": (1 << 20) - 5 - HEADER_SIZE,
    "GIF": 60_000,
    "WEBP": (1 << 20) - HEADER_SIZE,
    "BMP": None,
    "TIFF": None,
}


class StegoError(Exception):
    """加密隐藏/提取过程中的可预期错误。"""


@dataclass
class StegoResult:
    src: Path
    dst: Path
    fmt: str
    original_size: int
    new_size: int
    secret_size: int
    blocks_added: int
    pixel_identical: bool
    stream_identical: bool
    detail: str = ""


# ------------------------------ 加解密 -----------------------------------
def _derive_key(password: str, salt: bytes) -> bytes:
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERS, dklen=32)
    return base64.urlsafe_b64encode(dk)


def _make_frame(secret: bytes, password: str) -> bytes:
    salt = os.urandom(16)
    token = Fernet(_derive_key(password, salt)).encrypt(secret)
    return STEGO_MAGIC + bytes([VERSION]) + salt + struct.pack(">I", len(token)) + token


def _parse_frame(frame: bytes, password: str) -> bytes:
    if len(frame) < 26 or frame[:4] != STEGO_MAGIC or frame[4] != VERSION:
        raise StegoError("未检测到有效的隐藏信息")
    salt = frame[5:21]
    tlen = struct.unpack(">I", frame[21:25])[0]
    token = frame[25:25 + tlen]
    if len(token) != tlen:
        raise StegoError("隐藏信息已损坏")
    try:
        return Fernet(_derive_key(password, salt)).decrypt(token)
    except InvalidToken:
        raise StegoError("密码错误，无法解密（或文件已被修改）") from None


def _piece_block(piece: bytes, seq: int, total: int) -> bytes:
    return STEGO_MAGIC + struct.pack(">III", seq, total, len(piece)) + piece


def _parse_block(blk: bytes):
    if len(blk) < HEADER_SIZE or blk[:4] != STEGO_MAGIC:
        return None
    seq, total, plen = struct.unpack(">III", blk[4:HEADER_SIZE])
    if len(blk) != HEADER_SIZE + plen or total < 1 or seq >= total:
        return None
    return seq, total, blk[HEADER_SIZE:]


def _frame_to_blocks(frame: bytes, max_piece: int | None):
    if max_piece is None:
        return [_piece_block(frame, 0, 1)]
    pieces = [frame[i:i + max_piece] for i in range(0, len(frame), max_piece)] or [b""]
    return [_piece_block(p, i, len(pieces)) for i, p in enumerate(pieces)]


def _assemble(blocks: list[bytes]) -> bytes:
    parsed = [b for b in (_parse_block(x) for x in blocks) if b]
    if not parsed:
        raise StegoError("图片中没有隐藏信息")
    totals = {t for _, t, _ in parsed}
    if len(totals) != 1:
        raise StegoError("隐藏信息分片不一致，文件可能被修改")
    total = totals.pop()
    by_seq = {s: p for s, t, p in parsed if t == total}
    if len(by_seq) != total or set(by_seq) != set(range(total)):
        raise StegoError("隐藏信息分片不完整，文件可能被修改")
    return b"".join(by_seq[i] for i in range(total))


# ------------------------------ JPEG -------------------------------------
def _find_sos_offset(data: bytes) -> int:
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        raise ImageInflateError("不是有效的 JPEG 文件")
    pos, n = 2, len(data)
    while pos < n:
        if data[pos] != 0xFF:
            raise ImageInflateError("JPEG 段结构异常")
        start = pos
        while pos < n and data[pos] == 0xFF:
            pos += 1
        if pos >= n:
            raise ImageInflateError("JPEG 数据意外结束")
        marker = data[pos]
        pos += 1
        if marker == 0x00:
            raise ImageInflateError("JPEG 段结构异常")
        if marker == 0xD9:
            raise ImageInflateError("JPEG 中未找到 SOS 标记")
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            continue
        if pos + 2 > n:
            raise ImageInflateError("JPEG 段长度字段不完整")
        seg_len = int.from_bytes(data[pos:pos + 2], "big")
        if seg_len < 2 or pos + seg_len > n:
            raise ImageInflateError("JPEG 段长度非法")
        if marker == 0xDA:
            return start
        pos += seg_len
    raise ImageInflateError("JPEG 中未找到 SOS 标记")


def _jpeg_blocks_out(data: bytes, blocks: list[bytes]):
    segs = b"".join(b"\xff\xfe" + (len(b) + 2).to_bytes(2, "big") + b for b in blocks)
    sos = _find_sos_offset(data)
    return data[:sos] + segs + data[sos:], sos, len(segs), []


def _jpeg_blocks_in(data: bytes) -> list[bytes]:
    pos, n, out = 2, len(data), []
    while pos + 4 <= n:
        if data[pos] != 0xFF:
            break
        while pos < n and data[pos] == 0xFF:
            pos += 1
        if pos >= n:
            break
        marker = data[pos]
        pos += 1
        if marker == 0xDA or marker == 0xD9:
            break
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            continue
        if pos + 2 > n:
            break
        seg_len = int.from_bytes(data[pos:pos + 2], "big")
        if seg_len < 2 or pos + seg_len > n:
            break
        payload = data[pos + 2:pos + seg_len]
        if marker == 0xFE and payload.startswith(STEGO_MAGIC):
            out.append(payload)
        pos += seg_len
    return out


# ------------------------------ PNG --------------------------------------
def _find_iend_offset(data: bytes) -> int:
    pos, n = 8, len(data)
    while pos + 12 <= n:
        length = int.from_bytes(data[pos:pos + 4], "big")
        ctype = data[pos + 4:pos + 8]
        if ctype == b"IEND":
            return pos
        pos += 12 + length
    raise ImageInflateError("PNG 中未找到 IEND 块")


def _png_blocks_out(data: bytes, blocks: list[bytes]):
    parts = []
    for blk in blocks:
        chunk_data = b"JSTG\x00" + blk
        body = b"tEXt" + chunk_data
        crc = zlib.crc32(body) & 0xFFFFFFFF
        parts.append(len(chunk_data).to_bytes(4, "big") + body + crc.to_bytes(4, "big"))
    chunks = b"".join(parts)
    iend = _find_iend_offset(data)
    return data[:iend] + chunks + data[iend:], iend, len(chunks), []


def _png_blocks_in(data: bytes) -> list[bytes]:
    pos, n, out = 8, len(data), []
    while pos + 12 <= n:
        length = int.from_bytes(data[pos:pos + 4], "big")
        ctype = data[pos + 4:pos + 8]
        if ctype == b"IEND":
            break
        if pos + 12 + length > n:
            break
        chunk_data = data[pos + 8:pos + 8 + length]
        if ctype == b"tEXt" and chunk_data.startswith(b"JSTG\x00"):
            out.append(chunk_data[5:])
        pos += 12 + length
    return out


# ------------------------------ GIF --------------------------------------
def _find_gif_trailer(data: bytes) -> int:
    pos = len(data) - 1
    while pos >= 0 and data[pos] != 0x3B:
        pos -= 1
    if pos < 0:
        raise ImageInflateError("GIF 中未找到 Trailer(0x3B)")
    return pos


def _gif_comment_ext(blk: bytes) -> bytes:
    parts = [b"\x21\xfe"]
    for i in range(0, len(blk), 255):
        sub = blk[i:i + 255]
        parts.append(bytes([len(sub)]) + sub)
    parts.append(b"\x00")
    return b"".join(parts)


def _gif_blocks_out(data: bytes, blocks: list[bytes]):
    ext = b"".join(_gif_comment_ext(b) for b in blocks)
    pos = _find_gif_trailer(data)
    return data[:pos] + ext + data[pos:], pos, len(ext), []


def _gif_sub_blocks(data: bytes, pos: int):
    """读一段以 0x00 结束的子块序列，返回 (拼接数据, 结束后的偏移)。"""
    parts = []
    n = len(data)
    while pos < n:
        size = data[pos]
        pos += 1
        if size == 0:
            return b"".join(parts), pos
        parts.append(data[pos:pos + size])
        pos += size
    return b"".join(parts), pos


def _gif_blocks_in(data: bytes) -> list[bytes]:
    out = []
    pos, n = 6, len(data)
    # 跳过逻辑屏幕描述符 + 全局颜色表
    packed = data[10]
    pos = 13 + (3 * (2 << (packed & 7)) if packed & 0x80 else 0)
    while pos < n:
        lead = data[pos]
        if lead == 0x3B:
            break
        if lead == 0x21:  # 扩展块
            label = data[pos + 1]
            payload, pos = _gif_sub_blocks(data, pos + 2)
            if label == 0xFE and payload.startswith(STEGO_MAGIC):
                out.append(payload)
        elif lead == 0x2C:  # 图像描述符
            packed = data[pos + 9]
            p = pos + 10 + (3 * (2 << (packed & 7)) if packed & 0x80 else 0)
            if p >= n:
                break
            p += 1  # LZW 最小码长
            _, pos = _gif_sub_blocks(data, p)
        else:
            break
    return out


# ------------------------------ BMP / TIFF --------------------------------
def _tail_blocks_out(data: bytes, blocks: list[bytes], update_bf_size: bool):
    tail = b"".join(blocks)
    out = data + tail
    patches = []
    if update_bf_size and len(data) >= 6:
        old = data[2:6]
        out = out[:2] + len(out).to_bytes(4, "little") + out[6:]
        patches.append((2, old))
    return out, len(data), len(tail), patches


def _scan_tail_blocks(data: bytes) -> list[bytes]:
    """全文件扫描 STEGO_MAGIC 并校验块结构，兼容与 JINF 扩容块共存。"""
    out, pos = [], 0
    while True:
        idx = data.find(STEGO_MAGIC, pos)
        if idx < 0:
            break
        parsed = _parse_block(data[idx:])
        if parsed is not None:
            plen = len(parsed[2])
            out.append(data[idx:idx + HEADER_SIZE + plen])
            pos = idx + HEADER_SIZE + plen
        else:
            pos = idx + 4
    return out


# ------------------------------ 分派 --------------------------------------
def _embed(data: bytes, fmt: str, blocks: list[bytes]):
    if fmt == "JPEG":
        return _jpeg_blocks_out(data, blocks)
    if fmt == "PNG":
        return _png_blocks_out(data, blocks)
    if fmt == "GIF":
        return _gif_blocks_out(data, blocks)
    if fmt == "WEBP":
        # WEBP 用 FourCC='JSTG' 的 RIFF chunk，并更新 RIFF 尺寸
        parts = []
        for blk in blocks:
            size = len(blk)
            chunk = b"JSTG" + size.to_bytes(4, "little") + blk
            if size % 2:
                chunk += b"\x00"
            parts.append(chunk)
        added = b"".join(parts)
        out = data + added
        old_riff = data[4:8]
        out = out[:4] + (len(out) - 8).to_bytes(4, "little") + out[8:]
        return out, len(data), len(added), [(4, old_riff)]
    if fmt == "BMP":
        return _tail_blocks_out(data, blocks, update_bf_size=True)
    if fmt == "TIFF":
        return _tail_blocks_out(data, blocks, update_bf_size=False)
    raise ImageInflateError(f"不支持的格式：{fmt}")


def _read_blocks(data: bytes, fmt: str) -> list[bytes]:
    if fmt == "JPEG":
        return _jpeg_blocks_in(data)
    if fmt == "PNG":
        return _png_blocks_in(data)
    if fmt == "GIF":
        return _gif_blocks_in(data)
    if fmt == "WEBP":
        out, pos, n = [], 12, len(data)
        while pos + 8 <= n:
            fourcc = data[pos:pos + 4]
            size = struct.unpack("<I", data[pos + 4:pos + 8])[0]
            if pos + 8 + size > n:
                break
            if fourcc == b"JSTG":
                out.append(data[pos + 8:pos + 8 + size])
            pos += 8 + size + (size % 2)
        return out
    if fmt in ("BMP", "TIFF"):
        return _scan_tail_blocks(data)
    raise ImageInflateError(f"不支持的格式：{fmt}")


# ------------------------------ 对外接口 ----------------------------------
def hide_bytes(
    src: Path,
    dst: Path,
    secret: bytes,
    password: str,
    *,
    verify: bool = True,
) -> StegoResult:
    """把 secret 加密后无损隐藏进 src，写入 dst。"""
    src, dst = Path(src), Path(dst)
    if not password:
        raise StegoError("密码不能为空")
    data = src.read_bytes()
    fmt = detect_format(data)
    frame = _make_frame(secret, password)
    blocks = _frame_to_blocks(frame, MAX_PIECE[fmt])
    out, offset, added_len, patches = _embed(data, fmt, blocks)
    plan = InjectPlan(out=out, insert_offset=offset, insert_len=added_len,
                      blocks_added=len(blocks), header_patches=patches)

    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".tmp")
    try:
        tmp.write_bytes(out)
        written = tmp.read_bytes()
        stream_ok = recover_original(written, plan) == data
        pixel_ok = True
        if verify:
            s1, m1, p1 = decode_pixels(src)
            s2, m2, p2 = decode_pixels(tmp)
            pixel_ok = (s1 == s2 and m1 == m2 and p1 == p2)
            if not pixel_ok or not stream_ok:
                raise StegoError("无损校验失败，已中止写入")
        tmp.replace(dst)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise

    return StegoResult(
        src=src, dst=dst, fmt=fmt, original_size=len(data), new_size=len(out),
        secret_size=len(secret), blocks_added=len(blocks),
        pixel_identical=pixel_ok, stream_identical=stream_ok,
        detail="像素逐字节一致 · 密码加密 · 原始编码数据未改动",
    )


def extract_bytes(src: Path, password: str) -> bytes:
    """从 src 中按密码提取隐藏信息。"""
    src = Path(src)
    if not password:
        raise StegoError("密码不能为空")
    data = src.read_bytes()
    fmt = detect_format(data)
    frame = _assemble(_read_blocks(data, fmt))
    return _parse_frame(frame, password)


def hide_text(src: Path, dst: Path, text: str, password: str, **kw) -> StegoResult:
    return hide_bytes(src, dst, text.encode("utf-8"), password, **kw)


def extract_text(src: Path, password: str) -> str:
    return extract_bytes(src, password).decode("utf-8")
