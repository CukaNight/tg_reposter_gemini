from __future__ import annotations

import io
import unittest

from app.media import dhash_bytes, hamming_hex

try:
    from PIL import Image

    HAVE_PIL = True
except ImportError:  # pragma: no cover
    HAVE_PIL = False


def make_image(pattern: str, size: tuple[int, int] = (160, 120), quality: int = 90) -> bytes:
    image = Image.new("L", size)
    pixels = image.load()
    width, height = size
    for y in range(height):
        for x in range(width):
            if pattern == "gradient":
                value = int(30 + 170 * (0.55 * x / width + 0.45 * y / height))
            elif pattern == "checker":
                value = 240 if ((x // 12) + (y // 12)) % 2 else 15
            else:
                value = 255 if (x - width // 2) ** 2 + (y - height // 2) ** 2 < (width // 4) ** 2 else 20
            pixels[x, y] = value
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=quality)
    return buffer.getvalue()


@unittest.skipUnless(HAVE_PIL, "РЅСѓР¶РµРЅ Pillow")
class DHashTests(unittest.TestCase):
    def test_same_image_recompressed_is_close(self) -> None:
        original = make_image("gradient", quality=95)
        recompressed = make_image("gradient", size=(140, 105), quality=55)
        first = dhash_bytes(original)
        second = dhash_bytes(recompressed)
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertLessEqual(hamming_hex(first, second), 8)

    def test_different_images_are_far(self) -> None:
        first = dhash_bytes(make_image("gradient"))
        second = dhash_bytes(make_image("checker"))
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertGreater(hamming_hex(first, second), 12)

    def test_broken_bytes(self) -> None:
        self.assertIsNone(dhash_bytes(b"not an image"))

    def test_hamming_known_values(self) -> None:
        self.assertEqual(hamming_hex("0000000000000000", "0000000000000000"), 0)
        self.assertEqual(hamming_hex("0000000000000000", "000000000000000f"), 4)
        self.assertEqual(hamming_hex("", "0000000000000000"), 64)


if __name__ == "__main__":
    unittest.main()
