"""Isolated Edge checks for the real progress bar and a delayed mock bridge.

Run with a development Python that has Playwright installed. No audio device,
local library, native player process or saved browser profile is used.
"""

import sys
import unittest
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


PAGE = (Path(__file__).resolve().parents[1] / "ui" / "index.html").as_uri()
SETUP = """async duration => {
  // The scripts have loaded without a native bridge, so boot() has not run.
  window.seeks = [];
  window.pywebview = {api:{invoke:(op, p) => new Promise(resolve => {
    if (op === 'control' && p.action === 'seek') {
      seeks.push({time:p.value,
        ok: () => resolve({data:{...state, position:p.value, playing:false, loading:true}}),
        fail: () => resolve({error:'Cancelled test seek'})});
    } else if (op === 'status') {
      const old = {...state};
      window.stalePoll = () => resolve({data:old});
    } else resolve({data:[]});
  })}};
  cfg = {volume:.5, repeat:'off', motion:false, spectrum:false,
         lyricSize:24, accent:'#ffe234', theme:'dark'};
  track = {id:1, duration};
  state = {track, duration, position:21, playing:false, index:0, count:1,
           scan:{serial:0, busy:false}};
  summary = {stats:{tracks:1}, scenes:[]};
  samples = new Array(640).fill(.65);
  buildChrome();
  syncTheme();
  applyStatus(state);
  await document.fonts.ready;
  requestAnimationFrame(frame);
  await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
}"""


@unittest.skipUnless(sync_playwright and sys.platform == "win32", "requires Playwright and Microsoft Edge")
class ScrubbingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # launch() uses an automatically removed temporary browser profile.
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(
            channel="msedge", headless=True,
            args=["--allow-file-access-from-files", "--disable-background-networking"],
        )
        cls.addClassCleanup(cls.browser.close)

    def open(self, duration=210, scale=1, width=1344, *, manual_clock=False):
        p = self.browser.new_page(viewport={"width": width, "height": 810}, device_scale_factor=scale)
        self.addCleanup(p.close)
        p.set_default_timeout(3000)
        issues = []
        p.on("pageerror", lambda err: issues.append(str(err)))
        self.addCleanup(self.assertEqual, issues, [])
        if manual_clock:
            p.clock.install(time=0)
        p.goto(PAGE)
        p.evaluate(SETUP, duration)
        if manual_clock:
            p.clock.pause_at(10)
        self.p = p
        self.duration = duration
        self.rect = p.locator("#wave").bounding_box()
        self.y = round(self.rect["y"] + self.rect["height"] / 2)
        return p

    def move(self, ratio):
        x = round(self.rect["x"] + ratio * self.rect["width"])
        self.p.mouse.move(x, self.y)
        return x

    def settle(self):
        self.p.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")

    def test_geometry_playhead_and_time_are_locked_to_pointer(self):
        for scale, width, length in [(1, 1344, 210), (1.25, 942, 210), (1.5, 1344, 3870)]:
            with self.subTest(scale=scale):
                p = self.open(length, scale, width)
                self.move(.1)
                p.mouse.down()
                for ratio in [.025, .19, .31, .67, .95, .21, 1.05, -.05]:
                    x = self.move(ratio)
                    self.settle()
                    self.assertEqual(self.rect, p.locator("#wave").bounding_box())
                    fraction = min(1, max(0, (x - self.rect["x"]) / self.rect["width"]))
                    target = fraction * length
                    self.assertAlmostEqual(target, p.evaluate("currentTime()"), places=4)
                    self.assertEqual(p.evaluate("clock(currentTime())"), p.locator("#elapsed").text_content())
                    self.assertEqual(p.locator("#elapsed").text_content(), p.locator("#wave output").text_content())
                    if 0 < ratio < 1:
                        # Read the actual white playhead from the canvas, not its input value.
                        drawn = p.evaluate("""() => {
                          const data = wc.getContext('2d').getImageData(0, 2, wc.width, 1).data;
                          const idx = [];
                          // Count the solid white stem at each display scale.
                          for(let x=0; x<wc.width; x++) {
                            const i = 4*x;
                            if(data[i]===255 && data[i+1]===255 && data[i+2]===255 && data[i+3]===255) idx.push(x);
                          }
                          // Measure pixels against the canvas, which now extends
                          // past the unchanged pointer target for edge glow.
                          const b = wc.getBoundingClientRect();
                          return b.left + (idx[0]+idx[idx.length-1]+1) / 2 * b.width / wc.width;
                        }""")
                        self.assertLessEqual(abs(drawn - x), .6)
                        # Above the waveform, the flat playhead has no halo.
                        self.assertTrue(p.evaluate("""() => {
                          const data = wc.getContext('2d').getImageData(0, 6, wc.width, 1).data;
                          return data.every((v, i) => i % 4 !== 3 || v === 0 || v === 255);
                        }"""))
                self.assertEqual(0, p.evaluate("seeks.length"))
                p.mouse.up()
                self.assertEqual(0, p.evaluate("seeks[0].time"))
                p.evaluate("seeks[0].ok()")
                p.wait_for_function("!pendingCommand")

    def test_immersive_drag_light_fades_while_paused(self):
        def light(x, direction):
            # Integrate alpha 20–50 CSS pixels behind the pointer. Sampling the
            # same patch after settling excludes the normal playhead halo.
            return self.p.evaluate("""([x, direction]) => {
              const left = Math.round(x - wc.getBoundingClientRect().left);
              const data = wc.getContext('2d').getImageData(
                left + (direction > 0 ? -50 : 20), 0, 30, wc.height).data;
              let total = 0;
              for (let i = 3; i < data.length; i += 4) total += data[i];
              return total;
            }""", [x, direction])

        for style in ("wave", "line"):
            with self.subTest(style=style):
                p = self.open(manual_clock=True)
                p.evaluate("""style => {
                  setChrome(true);
                  cfg.progressStyle = style;
                  syncProgressStyle();
                  cfg.motion = true;
                }""", style)
                self.rect = p.locator("#wave").bounding_box()
                x = self.move(.5)
                p.mouse.down()
                p.mouse.up()
                p.clock.run_for(16)
                click = light(x, 1)
                p.clock.run_for(640)
                self.assertEqual(click, light(x, 1))
                for direction, motion in [(1, True), (-1, True), (1, False)]:
                    p.evaluate("enabled => cfg.motion = enabled", motion)
                    p.mouse.down()
                    for _ in range(4):
                        x += 28 * direction
                        p.mouse.move(x, self.y)
                        p.clock.run_for(16)
                    moving = light(x, direction)
                    if direction < 0:
                        p.mouse.up()  # Glow survives release while the seek reply is pending.
                    p.clock.run_for(64)
                    lingering = light(x, direction)
                    p.clock.run_for(256)
                    halfway = light(x, direction)
                    p.clock.run_for(320)
                    settled = light(x, direction)
                    if motion:
                        self.assertGreater(moving, lingering)
                        self.assertGreater(lingering, halfway)
                        self.assertGreater(halfway, settled)
                        p.clock.run_for(480)
                        self.assertEqual(settled, light(x, direction))
                    else:
                        self.assertEqual(moving, settled)
                    if direction > 0:
                        p.mouse.up()

    def test_delayed_reply_hover_and_consecutive_drags(self):
        p = self.open()
        p.evaluate("void poll()")
        self.move(.45)
        p.mouse.down()
        self.move(.81)
        target = p.evaluate("currentTime()")
        p.mouse.up()
        self.move(.15)
        self.assertEqual([target], p.evaluate("seeks.map(s=>s.time)"))
        self.assertEqual(target, p.evaluate("currentTime()"))
        p.evaluate("stalePoll()")
        p.wait_for_function("!busy")
        self.assertEqual(target, p.evaluate("currentTime()"))
        p.mouse.down()
        self.move(.26)
        second = p.evaluate("currentTime()")
        p.evaluate("seeks[0].ok()")
        p.wait_for_function("!pendingCommand")
        self.assertEqual(second, p.evaluate("currentTime()"))
        p.mouse.up()
        p.evaluate("seeks[1].ok()")
        p.wait_for_function("!pendingCommand")
        self.assertEqual(second, p.evaluate("currentTime()"))
        p.evaluate("applyStatus({...state, loading:false, playing:true, position:state.position+.2})")
        self.assertGreater(p.evaluate("currentTime()"), second)

    def test_cancel_lost_capture_escape_and_error(self):
        p = self.open()
        for cancel in ["pointercancel", "lostpointercapture", "Escape", "blur", "track"]:
            with self.subTest(cancel=cancel):
                self.move(.75)
                p.mouse.down()
                self.move(.9)
                if cancel == "Escape":
                    p.keyboard.press(cancel)
                elif cancel == "blur":
                    p.evaluate("dispatchEvent(new Event('blur'))")
                elif cancel == "track":
                    p.evaluate("applyStatus({...state,index:state.index+1})")
                elif cancel == "lostpointercapture":
                    p.evaluate("wave.releasePointerCapture(scrub.id)")
                    self.move(.88)
                else:
                    p.evaluate("wave.dispatchEvent(new PointerEvent('pointercancel',{pointerId:scrub.id}))")
                p.mouse.up()
                self.assertEqual(0, p.evaluate("seeks.length"))
                self.assertEqual(21, p.evaluate("currentTime()"))
        self.move(.5)
        p.mouse.down()
        p.mouse.up()
        p.evaluate("seeks[0].fail()")
        p.wait_for_function("!pendingCommand")
        self.assertEqual(21, p.evaluate("currentTime()"))

    def test_poll_latency_cannot_reverse_clock_but_a_loop_can(self):
        p = self.open()
        before, after, reset = p.evaluate("""() => {
          applyStatus({...state, playing:true, position:10.98});
          stamp = performance.now()-50;
          const before = currentTime();
          applyStatus({...state, position:10.99});
          const after = currentTime();
          applyStatus({...state, position:3});
          return [before,after,currentTime()];
        }""")
        self.assertGreaterEqual(after, before)
        self.assertAlmostEqual(3, reset, delta=.03)
