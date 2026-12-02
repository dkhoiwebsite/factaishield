import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import unquote

import main


class BrandIdentityTests(unittest.TestCase):
    def test_favicon_returns_the_three_ribbon_shield_in_brand_colors(self):
        response = main.get_favicon()
        svg = ET.fromstring(response.body)
        namespace = "{http://www.w3.org/2000/svg}"
        paths = svg.findall(f"{namespace}path")

        self.assertEqual(response.media_type, "image/svg+xml")
        self.assertEqual(
            [path.get("fill") for path in paths],
            ["#e8a55a", "#cc785c", "#a9583e"],
        )

    def test_homepage_contains_responsive_logo_and_single_vietnamese_subtitle(self):
        html_path = Path(__file__).resolve().parents[1] / "index.html"
        html = html_path.read_text(encoding="utf-8")
        subtitle = (
            "Kiểm chứng tin tức, hình ảnh và âm thanh bằng AI — đối chiếu nguồn tin, "
            "phát hiện Deepfake, bảo toàn dấu vết số."
        )

        self.assertIn('class="studio-hero-title" aria-label="FactAI Shield"', html)
        self.assertIn('class="hero-brand-mark"', html)
        self.assertEqual(html.count(subtitle), 1)
        self.assertEqual(html.count('class="brand-logo"'), 2)

        favicon_href = html.split('rel="icon" type="image/svg+xml" href="', 1)[1]
        favicon_data = favicon_href.split('"', 1)[0].removeprefix("data:image/svg+xml,")
        favicon_svg = ET.fromstring(unquote(favicon_data))
        namespace = "{http://www.w3.org/2000/svg}"
        self.assertEqual(len(favicon_svg.findall(f"{namespace}path")), 3)


if __name__ == "__main__":
    unittest.main()
