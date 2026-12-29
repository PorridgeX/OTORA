"""Drive the immersive background with fixed clocks and synthetic meter readings."""

import sys
import unittest
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


@unittest.skipUnless(sync_playwright and sys.platform == "win32", "requires Playwright and Microsoft Edge")
class AmbientMotionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        browser = pw.chromium.launch(
            channel="msedge", headless=True, args=["--disable-background-networking", "--mute-audio"],
        )
        cls.addClassCleanup(browser.close)
        cls.page = browser.new_page(offline=True)
        cls.page.add_script_tag(path=Path(__file__).resolve().parents[1] / "ui" / "ambient.js")
        cls.page.evaluate("""() => {
          window.lamp = hz => {
            const canvas = document.createElement('canvas');
            canvas.style.cssText = 'width:64px;height:48px';
            canvas.getContext('2d');
            document.body.replaceChildren(canvas);
            const light = new AmbientLight(canvas);
            let time = 1;
            function tick(seconds, volume, strength = 1) {
              const meter = volume == null ? null : Array(64).fill(volume);
              let settled;
              for (let i = 0; i < Math.round(hz * seconds); i++) {
                time += 1 / hz;
                settled = light.render(time, meter, volume, null, false, strength, 1, hz < 20);
              }
              return {phase:light.phase, rest:light.rest, settled};
            }
            return {light, tick};
          };
        }""")

    def test_coast_freeze_and_wake_on_the_same_phase(self):
        for hz in (8, 12, 30, 60):
            with self.subTest(hz=hz):
                a, b, c, d, e, f, g = self.page.evaluate("""hz => {
                  const {tick} = lamp(hz);
                  return [tick(2, .7), tick(.5, null), tick(.5, null), tick(1, null),
                          tick(1, null), tick(.5, .7), tick(1, .7)];
                }""", hz)
                self.assertGreater(b["phase"] - a["phase"], c["phase"] - b["phase"])
                self.assertGreater(c["phase"], b["phase"])
                self.assertFalse(c["settled"])
                self.assertEqual(d, e)
                self.assertTrue(d["settled"])
                self.assertEqual(e["rest"], 1)
                self.assertTrue(0 < f["rest"] < 1)
                self.assertGreater(f["phase"], e["phase"])
                self.assertEqual(g["rest"], 0)

    def test_quiet_music_short_gaps_and_sustained_silence(self):
        result = self.page.evaluate("""() => {
          const {tick} = lamp(30);
          const quiet = tick(3, .001), gap = tick(.4, 0);
          const back = tick(.1, .5), gap2 = tick(.4, 0);
          const slowing = tick(.6, 0), silent = tick(2, 0);
          const noise = tick(.5, .0005), awake = tick(1.5, .05);
          return [quiet, gap, back, gap2, slowing, silent, noise, awake];
        }""")
        self.assertTrue(all(frame["rest"] == 0 for frame in result[:4]))
        self.assertTrue(0 < result[4]["rest"] < 1)
        self.assertEqual(result[5], result[6])
        self.assertTrue(result[5]["settled"])
        self.assertGreater(result[7]["phase"], result[6]["phase"])

    def test_static_pulse_and_reduced_budget(self):
        result = self.page.evaluate("""() => {
          const {light, tick} = lamp(30);
          const active = tick(1, .5, 0), paused = tick(2, null, 0), resumed = tick(2, .5, 0);
          light.canvas.style.cssText = 'width:3840px;height:2160px';
          const size = limited => {
            light.render(0, null, 0, null, false, 1, 1, limited);
            return light.canvas.width * light.canvas.height;
          };
          return {active, paused, resumed, full:size(false), reduced:size(true), restored:size(false)};
        }""")
        self.assertEqual(result["active"], {"phase": 0, "rest": 0, "settled": True})
        self.assertEqual(result["active"], result["resumed"])
        self.assertEqual(result["paused"], {"phase": 0, "rest": 1, "settled": True})
        self.assertAlmostEqual(result["reduced"] / result["full"], .5, delta=.01)
        self.assertEqual(result["full"], result["restored"])
