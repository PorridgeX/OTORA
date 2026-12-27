"""Offline cover sampling from synthetic canvases, with no native player."""

import sys
import unittest
from colorsys import rgb_to_hsv
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


@unittest.skipUnless(sync_playwright and sys.platform == "win32", "requires Playwright and Microsoft Edge")
class CoverPaletteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        browser = pw.chromium.launch(
            channel="msedge", headless=True, args=["--disable-background-networking", "--mute-audio"],
        )
        cls.addClassCleanup(browser.close)
        cls.page = browser.new_page(offline=True)
        cls.page.add_script_tag(path=Path(__file__).resolve().parents[1] / "ui" / "palette.js")
        cls.page.evaluate("""() => {
            const c = document.createElement('canvas');
            c.width = c.height = 480;
            const ctx = c.getContext('2d');
            function draw(paint) {
                ctx.clearRect(0, 0, c.width, c.height);
                paint((color, x = 0, y = 0, w = 480, h = 480) => {
                    ctx.fillStyle = color;
                    ctx.fillRect(x, y, w, h);
                }, ctx);
                return c;
            }
            window.sample = paint => OtoraPalette.extract(draw(paint));
            window.analyzeCover = paint => {
                const {colors, color, brightness} = OtoraPalette.analyze(draw(paint));
                return {colors, color, brightness};
            };
        }""")

    def assert_accent(self, color, hue_min, hue_max):
        self.assertIsNotNone(color)
        hue, saturation, value = rgb_to_hsv(*(v / 255 for v in bytes.fromhex(color[1:])))
        self.assertTrue(hue_min <= hue * 360 <= hue_max, color)
        self.assertGreater(saturation, .15, color)
        self.assertGreater(value, .75, color)

    def test_muted_moonlit_blue(self):
        color = self.page.evaluate("""() => sample((fill, ctx) => {
            const sky = ctx.createLinearGradient(0, 0, 0, 480);
            sky.addColorStop(0, '#151d28');
            sky.addColorStop(.45, '#354454');
            sky.addColorStop(1, '#17212b');
            fill(sky);
            ctx.fillStyle = '#d9e7ed';
            ctx.beginPath();
            ctx.arc(230, 110, 68, 0, Math.PI * 2);
            ctx.fill();
            fill('#ffffff', 30, 175, 420, 13);
            fill('#030405', 180, 155, 115, 235);
        })""")
        self.assert_accent(color, 190, 230)

    def test_small_violet_detail_on_warm_gray(self):
        color = self.page.evaluate("""() => sample(fill => {
            fill('#c1b9b4');
            fill('#f8f4ef', 146, 68, 185, 356);
            fill('#27232a', 78, 214, 98, 266);
            fill('#27232a', 307, 259, 92, 221);
            // A narrow tie and two seams cover about 1% of the artwork.
            fill('#6358b3', 236, 184, 9, 134);
            fill('#514b8b', 115, 261, 9, 52);
            fill('#7974bf', 346, 310, 8, 45);
            fill('#f6ee63', 463, 200, 14, 5);
        })""")
        self.assert_accent(color, 225, 280)

    def test_muted_subject_outweighs_a_bright_border(self):
        for base, trim, main_hue, accent_hue in [
            ("#536578", "#fa7346", (195, 230), (5, 35)),
            ("#987b6c", "#00a4ff", (10, 45), (190, 225)),
        ]:
            with self.subTest(base=base):
                sample = self.page.evaluate("""([base, trim]) => analyzeCover(fill => {
                    fill('#dddcdc');
                    fill(base, 120, 62, 255, 170);
                    fill('#242424', 178, 192, 155, 205);
                    fill('#fafafa', 62, 95, 242, 11);
                    fill(trim, 420, 0, 14, 480);
                })""", [base, trim])
                self.assertEqual(sample["colors"][0], sample["color"])
                self.assert_accent(sample["color"], *main_hue)
                self.assert_accent(sample["colors"][1], *accent_hue)

    def test_palette_is_ranked_stable_and_bounded(self):
        samples = self.page.evaluate("""() => {
            const draw = fill => ['red','yellow','lime','cyan','blue','magenta'].forEach(
                (color, i) => fill(color, i * 80, 0, 80, 480));
            return [analyzeCover(draw), analyzeCover(draw)];
        }""")
        self.assertEqual(*samples)
        colors = samples[0]["colors"]
        self.assertEqual(colors[0], samples[0]["color"])
        self.assertEqual(len(colors), 5)
        self.assertEqual(len(set(colors)), 5)
        for color in colors:
            self.assertRegex(color, r"^#[0-9a-f]{6}$")

    def test_no_extra_choices_for_nearby_hues_or_neutral_crops(self):
        single, similar, neutral, empty = self.page.evaluate("""() => [
            analyzeCover(fill => fill('#354454')),
            analyzeCover(fill => ['#385770','#385771','#385774','#375177','#4a5473'].forEach(
                (color, i) => fill(color, i * 96, 0, 96, 480))),
            analyzeCover(fill => fill('white')),
            analyzeCover(() => {}),
        ]""")
        for sample in (single, similar):
            self.assertEqual(sample["colors"], [sample["color"]])
            self.assert_accent(sample["color"], 185, 235)
        for sample in (neutral, empty):
            self.assertEqual(sample["colors"], [])
            self.assertIsNone(sample["color"])
        self.assertAlmostEqual(neutral["brightness"], 1)
        self.assertAlmostEqual(empty["brightness"], .4)

    def test_neutral_and_noisy_covers_keep_manual_fallback(self):
        colors = self.page.evaluate("""() => [
            sample(() => {}),
            ...['black', 'white', 'gray'].map(color => sample(fill => fill(color))),
            sample(fill => {
                fill('#818082');
                for (let x = 0; x < 480; x += 20) {
                    fill('#7d817f', x, 0, 10, 480);
                }
                fill('#ff0000', 230, 120, 10, 10);
            }),
        ]""")
        self.assertEqual(colors, [None] * len(colors))
