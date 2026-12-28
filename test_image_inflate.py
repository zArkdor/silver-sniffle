# -*- coding: utf-8 -*-
"""核心引擎自测：6 种格式 × 多种模式/单位 × 精确字节对齐。

直接运行：python test_image_inflate.py
"""
import io
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from image_inflate import (
    ImageInflateError, compute_target_size, detect_format, inflate_file,
)


def _make_image() -> Image.Image:
    img = Image.new("RGB", (320, 240))
    for y in range(240):
        for x in range(320):
            img.putpixel((x, y), ((x * 3) % 256, (y * 5) % 256, (x + y) % 256))
    return img


class TestImageInflate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="inflate_test_"))
        cls.img = _make_image()
        cls.cases = [
            ("test.jpg", "JPEG", {"format": "JPEG"}),
            ("test.png", "PNG", {"format": "PNG"}),
            ("test.gif", "GIF", {"format": "GIF"}),
            ("test.bmp", "BMP", {"format": "BMP"}),
            ("test.webp", "WEBP", {"format": "WEBP"}),
            ("test.tiff", "TIFF", {"format": "TIFF"}),
        ]
        cls.params = [
            ("target", 1.0, "MB"),
            ("increase", 0.5, "MB"),
            ("scale", 3.0, "x"),
            ("target", 123457, "B"),   # 奇数精确字节，压测 WEBP 对齐
            ("target", 500001, "B"),   # 大于未压缩图，奇数精确字节
        ]

    def test_all_formats_and_modes(self):
        for name, expected_fmt, save_kw in self.cases:
            src = self.tmp / name
            to_save = self.img.convert("P") if expected_fmt == "GIF" else self.img
            to_save.save(src, **save_kw)
            self.assertEqual(detect_format(src.read_bytes()), expected_fmt)
            for mode, value, unit in self.params:
                with self.subTest(fmt=expected_fmt, mode=mode, value=value, unit=unit):
                    dst = self.tmp / f"out_{expected_fmt}_{mode}_{value}_{unit}{src.suffix}"
                    # 目标不大于原图时应正确拒绝缩小
                    if mode == "target" and unit == "B" and value <= src.stat().st_size:
                        with self.assertRaises(ImageInflateError):
                            compute_target_size(src.stat().st_size, mode, value, unit)
                        continue
                    r = inflate_file(src, dst, mode, value, unit)
                    target = compute_target_size(src.stat().st_size, mode, value, unit)
                    self.assertEqual(r.new_size, target)
                    self.assertEqual(dst.stat().st_size, target)
                    self.assertTrue(r.pixel_identical)
                    self.assertTrue(r.stream_identical)
                    with Image.open(dst) as chk:
                        chk.load()

    def test_jpeg_suffix_variants(self):
        """误拼后缀 / 无扩展名的真 JPEG 也能识别并扩容。"""
        for suffix in (".jpg", ".jpeg", ".jepg", ".JEPG", ".weird", ""):
            with self.subTest(suffix=suffix):
                src = self.tmp / ("variant" + suffix)
                self.img.save(src, format="JPEG")
                self.assertEqual(detect_format(src.read_bytes()), "JPEG")
                dst = self.tmp / ("variant_out" + suffix)
                r = inflate_file(src, dst, "target", 1.0, "MB")
                self.assertEqual(r.new_size, 1048576)
                self.assertTrue(r.pixel_identical and r.stream_identical)

    def test_progressive_cmyk_exif_jpeg(self):
        """渐进式 / CMYK / 带 EXIF 的 JPEG 均可无损扩容。"""
        variants = {}
        p = self.tmp / "prog.jpeg"
        buf = io.BytesIO()
        self.img.save(buf, "JPEG", progressive=True)
        p.write_bytes(buf.getvalue())
        variants["progressive"] = p
        p = self.tmp / "cmyk.jpg"
        self.img.convert("CMYK").save(p, "JPEG")
        variants["cmyk"] = p
        p = self.tmp / "exif.jpg"
        self.img.save(p, "JPEG", exif=b"Exif\x00\x00")
        variants["exif"] = p
        for tag, src in variants.items():
            with self.subTest(variant=tag):
                dst = self.tmp / f"out_{tag}.jpg"
                r = inflate_file(src, dst, "target", 1.0, "MB")
                self.assertEqual(r.new_size, 1048576)
                self.assertTrue(r.pixel_identical and r.stream_identical)


if __name__ == "__main__":
    unittest.main(verbosity=2)
