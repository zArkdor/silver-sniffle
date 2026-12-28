# -*- coding: utf-8 -*-
"""加密容器隐藏自测：6 种格式 + 错密码 + 与扩容共存 + 分片 + 二进制。

直接运行：python test_stego.py
"""
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from image_inflate import inflate_file
from stego import StegoError, extract_bytes, extract_text, hide_bytes, hide_text


def _make_image() -> Image.Image:
    img = Image.new("RGB", (320, 240))
    for y in range(240):
        for x in range(320):
            img.putpixel((x, y), ((x * 3) % 256, (y * 5) % 256, (x + y) % 256))
    return img


class TestStego(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="stego_test_"))
        cls.img = _make_image()
        cls.cases = [
            ("cover.jpg", "JPEG", {"format": "JPEG"}),
            ("cover.png", "PNG", {"format": "PNG"}),
            ("cover.gif", "GIF", {"format": "GIF"}),
            ("cover.bmp", "BMP", {"format": "BMP"}),
            ("cover.webp", "WEBP", {"format": "WEBP"}),
            ("cover.tiff", "TIFF", {"format": "TIFF"}),
        ]
        cls.sources = {}
        for name, fmt, kw in cls.cases:
            src = cls.tmp / name
            (cls.img.convert("P") if fmt == "GIF" else cls.img).save(src, **kw)
            cls.sources[fmt] = src

    def test_all_formats_text(self):
        secret = "这是一段中文秘密信息 · 加密容器隐藏测试 123"
        for fmt, src in self.sources.items():
            with self.subTest(fmt=fmt):
                dst = self.tmp / f"stego_{fmt}{src.suffix}"
                r = hide_text(src, dst, secret, "pass-123")
                self.assertTrue(r.pixel_identical and r.stream_identical)
                self.assertEqual(extract_text(dst, "pass-123"), secret)

    def test_wrong_password(self):
        src = self.sources["PNG"]
        dst = self.tmp / "wrong_pw.png"
        hide_text(src, dst, "hello", "right")
        with self.assertRaises(StegoError):
            extract_text(dst, "wrong")

    def test_no_hidden_data(self):
        with self.assertRaises(StegoError):
            extract_text(self.sources["JPEG"], "any")

    def test_large_payload_split(self):
        """大信息触发多分片，验证重组正确。"""
        raw = bytes(range(256)) * 300  # 76.8 KB 二进制
        for fmt in ("JPEG", "PNG", "GIF", "WEBP", "BMP", "TIFF"):
            with self.subTest(fmt=fmt):
                src = self.sources[fmt]
                dst = self.tmp / f"big_{fmt}{src.suffix}"
                r = hide_bytes(src, dst, raw, "pw")
                if fmt in ("JPEG", "GIF"):
                    self.assertGreater(r.blocks_added, 1)  # 这两种格式单块较小会分片
                self.assertEqual(extract_bytes(dst, "pw"), raw)

    def test_coexist_with_inflate(self):
        """先扩容再隐写，以及先隐写再扩容，提取都应成功。"""
        secret = "与扩容共存测试"
        src = self.sources["JPEG"]
        inflated = self.tmp / "coexist_inflated.jpg"
        inflate_file(src, inflated, "target", 0.5, "MB")
        both = self.tmp / "coexist_both.jpg"
        hide_text(inflated, both, secret, "pw")
        self.assertEqual(extract_text(both, "pw"), secret)

        # 隐写后再扩容
        stego = self.tmp / "coexist_stego.jpg"
        hide_text(src, stego, secret, "pw")
        stego_then_inflate = self.tmp / "coexist_stego_inflated.jpg"
        inflate_file(stego, stego_then_inflate, "target", 0.5, "MB")
        self.assertEqual(extract_text(stego_then_inflate, "pw"), secret)


if __name__ == "__main__":
    unittest.main(verbosity=2)
