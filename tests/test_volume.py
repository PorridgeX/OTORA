"""Volume controls in offline WebView-equivalent pages, without system audio."""

import sys
import unittest
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

UI = Path(__file__).resolve().parents[1] / 'ui'


@unittest.skipUnless(sync_playwright and sys.platform == 'win32', 'requires Playwright and Microsoft Edge')
class VolumeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel='msedge', headless=True,
                                         args=['--allow-file-access-from-files', '--disable-background-networking'])
        cls.addClassCleanup(cls.browser.close)

    def open(self, *, mini=False, portrait=False, scale=1):
        width, height = (460, 120) if mini else (480, 880) if portrait else (1344, 810)
        p = self.browser.new_page(offline=True, viewport={'width': width, 'height': height},
                                  device_scale_factor=scale)
        self.addCleanup(p.close)
        errors = []
        p.on('pageerror', lambda e: errors.append(str(e)))
        self.addCleanup(self.assertEqual, errors, [])
        p.clock.install(time=0)
        p.goto((UI / ('mini.html' if mini else 'index.html')).as_uri())
        p.clock.pause_at(10)
        p.evaluate("""mini => {
          window.writes = [];
          window.pywebview = {api:{invoke: async (op,p) => {
            if (op === 'config') writes.push(p.volume);
            return {data:{}};
          }}};
          if (mini) {
            root.classList.add('expanded', 'ambient');
            volume.value = 50;
            volumeLevel();
            poll = () => {};
          } else {
            state = {playing:false, fullscreen:false};
            cfg = {volume:.5, repeat:'off', motion:true, spectrum:false, lyricSize:24,
                   accent:'#ffe234', theme:'dark'};
            buildChrome();
            syncTheme();
          }
        }""", mini)
        return p

    def test_scoped_wheel_and_keyboard_in_both_windows(self):
        for options in ({}, {'mini': True}, {'portrait': True}):
            with self.subTest(options=options):
                page = self.open(**options)
                volume = page.locator('#volume')
                page.locator('body').dispatch_event('wheel', {'deltaY': 100})
                volume.dispatch_event('wheel', {'deltaY': 100, 'ctrlKey': True})
                volume.dispatch_event('wheel', {'deltaX': -110, 'deltaY': -20})
                self.assertEqual(volume.input_value(), '50')
                volume.dispatch_event('wheel', {'deltaY': -100})
                self.assertEqual(volume.input_value(), '52')
                volume.dispatch_event('wheel', {'deltaY': 3, 'deltaMode': 1})
                for _ in range(5):
                    volume.dispatch_event('wheel', {'deltaY': -10})
                self.assertEqual(volume.input_value(), '51')
                volume.press('ArrowUp')
                self.assertEqual(volume.get_attribute('aria-valuetext'), '52%')
                page.clock.run_for(80)
                self.assertEqual(page.evaluate('writes.at(-1)'), .52)
                volume.press('End')
                volume.dispatch_event('wheel', {'deltaY': -100})
                self.assertEqual(volume.input_value(), '100')
                volume.press('Home')
                volume.dispatch_event('wheel', {'deltaY': 100})
                self.assertEqual(volume.input_value(), '0')

    def test_mute_wins_over_a_pending_wheel_update(self):
        page = self.open()
        page.locator('[data-act=mute]').dispatch_event('wheel', {'deltaY': -100})
        page.evaluate("document.querySelector('[data-act=mute]').click()")
        page.clock.run_for(80)
        self.assertEqual(page.evaluate('writes.at(-1)'), 0)
        page.evaluate("document.querySelector('[data-act=mute]').click()")
        self.assertEqual(page.evaluate('writes.at(-1)'), .52)

    def test_trail_hugs_the_rail_and_fades_before_canvas_edges(self):
        for options in ({}, {'portrait': True, 'scale': 1.5}, {'mini': True}):
            with self.subTest(options=options):
                page = self.open(**options)
                volume = page.locator('#volume')
                glow = page.locator('.volumeRail canvas')
                for key in ('End', 'Home'):
                    volume.press(key)
                    page.clock.run_for(32)
                    thickness, margin = glow.evaluate("""canvas => {
                      const {width:w, height:h} = canvas;
                      const pixels = canvas.getContext('2d').getImageData(0, 0, w, h).data;
                      let low = Infinity, high = -1, margin = Infinity;
                      for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
                        if (!pixels[4 * (y * w + x) + 3]) continue;
                        const cross = h > w ? x : y;
                        low = Math.min(low, cross);
                        high = Math.max(high, cross);
                        margin = Math.min(margin, x, y, w-1-x, h-1-y);
                      }
                      return [(high - low + 1) / devicePixelRatio, margin];
                    }""")
                    self.assertGreater(thickness, 4)
                    self.assertLessEqual(thickness, 8.5)
                    self.assertGreater(margin, 0)

    def test_visual_feedback_decays_and_respects_motion_preference(self):
        page = self.open()
        page.evaluate('setChrome(true)')
        page.clock.run_for(700)
        volume = page.locator('#volume')
        volume.press('PageDown')
        glow = page.locator('.volumeRail canvas')

        def brightness():
            return glow.evaluate("""c => c.getContext('2d').getImageData(0, 0, c.width, c.height)
                                 .data.reduce((sum,v,i) => i%4 === 3 ? sum + v : sum, 0)""")

        page.clock.run_for(32)
        initial = brightness()
        page.clock.run_for(280)
        fading = brightness()
        self.assertGreater(initial, fading)
        self.assertGreater(fading, 0)
        page.clock.run_for(170)
        self.assertTrue(glow.is_hidden())
        page.evaluate("() => { cfg.motion = false; syncTheme(); }")
        volume.dispatch_event('wheel', {'deltaY': -100})
        page.clock.run_for(32)
        self.assertTrue(glow.is_hidden())
