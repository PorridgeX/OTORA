"""Offline Edge smoke test for the online page, using a real disposable library."""

import argparse
import sys
import threading
from contextlib import ExitStack
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from mutagen.id3 import ID3
from mutagen.mp4 import MP4
from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from resonance import bili_source as src
from resonance.api import DesktopAPI
from resonance.player import Player
from tests.test_bili_online import _audio
from tests.test_player import Clock


def artwork():
    # Flat colour blocks exercise a landscape video cover and square deck crop.
    canvas = Image.new("RGB", (960, 540), "#1d2233")
    draw = ImageDraw.Draw(canvas)
    for i, color in enumerate(["#343c60", "#7b86ca", "#c8ccf7", "#ffa98a", "#f07968"]):
        x = 80 + 156 * i
        y = [265, 175, 70, 120, 240][i]
        draw.polygon([(x, 540), (x + 100, y), (x + 232, y - 58), (x + 126, 540)], fill=color)
    output = BytesIO()
    canvas.save(output, format="JPEG", quality=95)
    return output.getvalue()


def setup(stack, home, audio, resume):
    catalog = home / "清单.csv"
    catalog.write_text("曲名,投稿人,投稿链接\n远岸,拾音室,BV2222222222\n失效样本,拾音室,invalid\n", encoding="utf-8")
    folder = home / "音乐库"
    folder.mkdir()
    stack.enter_context(patch.object(Player, "_run", lambda p: None))
    stack.enter_context(patch("resonance.player.Engine", return_value=Clock()))
    stack.enter_context(patch("resonance.player.migrate_device", return_value=None))
    stack.enter_context(patch.object(src, "_open", side_effect=AssertionError("network disabled")))
    parts = (src.Part(1, "白昼", 16), src.Part(2, "薄暮", 16))
    def lookup(link):
        return src.Video(link.identifier, "日光与薄暮 · 双声道现场录音", "拾音室", "", parts)

    stack.enter_context(patch.object(src, "lookup", side_effect=lookup))
    stack.enter_context(patch.object(src, "cover_bytes", return_value=artwork()))
    audio_track = src.Stream(("mock",), 128000, 0)
    selection = src.Tracks(audio_track, None, None, 16.0, "")
    tracks = stack.enter_context(patch.object(src, "get_tracks", return_value=selection))

    def download(stream, path, referer, cancel, report):
        with path.open("wb") as output:
            prefix = 192 * 1024
            for block in (audio[:prefix], audio[prefix:]):
                src.check_cancel(cancel)
                output.write(block)
                output.flush()
                report(output.tell(), len(audio))
                if not resume.wait(15):
                    raise TimeoutError("preview not released")

    stack.enter_context(patch.object(src, "download", side_effect=download))
    app = DesktopAPI(home, media=False)
    stack.callback(app._bili.close)
    stack.callback(app._player.close)
    stack.callback(resume.set)
    app._player.update({"volume": 0, "onlineLyrics": False, "artistPhotos": False})
    app._bili.choose([folder])
    app._window = Mock()
    app._window.create_file_dialog.return_value = [str(catalog)]
    return app, folder, tracks


def check_layout(page):
    overflow = page.evaluate("""() => {
      const nodes = [document.documentElement, ...document.querySelectorAll(
        '#nav, #surface, #biliScroll, .biliBody, #biliSource, .biliDetails, .biliActions, .biliSave, .ocList'
      )];
      return nodes.filter(el => el.scrollWidth > el.clientWidth + 2)
        .map(el => [el.id || el.className, el.scrollWidth, el.clientWidth]);
    }""")
    assert not overflow, overflow


def verify(browser, audio, width, height, shots):
    with ExitStack() as stack:
        home = Path(stack.enter_context(TemporaryDirectory())).resolve()
        resume = threading.Event()
        app, folder, tracks = setup(stack, home, audio, resume)
        page = browser.new_page(offline=True, viewport={"width": width, "height": height}, device_scale_factor=1.5)
        stack.callback(page.close)
        page.set_default_timeout(8000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def invoke(op, params=None):
            result = app.invoke(op, params)
            if "error" in result:
                errors.append((op, result["error"]))
            if op == "bili" and params.get("action") == "target" and "data" in result:
                # Keep temporary user-profile paths out of screenshots.
                result["data"] = result["data"].replace(str(home), "E:")
            return result

        page.expose_function("invoke", invoke)
        page.add_init_script("window.pywebview={api:{invoke:(...a)=>window.invoke(...a)}}")
        page.goto((ROOT / "ui/index.html").as_uri())
        wait = page.wait_for_function
        wait("window.otoraReady===true")

        def nav(name):
            page.locator(f"#nav [data-act={name}]").click()
            wait(f"view==='{name}' && !transition && !flight")

        def action(name):
            page.locator(f"[data-bili={name}]").click()

        def shot(name):
            check_layout(page)
            if not shots:
                return
            page.mouse.move(4, 4)
            page.evaluate("document.activeElement.blur()")
            page.locator("#biliScroll").evaluate("el => el.scrollTop=0")
            page.evaluate("document.fonts.ready.then(() => true)")
            assert str(home) not in page.locator("body").inner_text()
            dest = ROOT / "build" / f"online-{name}.png"
            dest.parent.mkdir(exist_ok=True)
            page.screenshot(path=dest, animations="disabled")

        nav("online")
        wait("document.querySelector('#biliTarget')?.textContent")
        check_layout(page)
        if width > height:
            shot("empty")
        page.locator("#biliLink").fill("https://www.bilibili.com/video/BV1111111111")
        page.locator("#biliSource [type=submit]").click()
        page.locator("#biliPart").select_option("2")
        assert page.locator("#biliTitle").input_value() == "薄暮"
        page.locator("#biliTitle").fill("暮色回声")
        page.locator("#biliArtist").fill("流光计划")
        assert page.locator("#biliLink").input_value().endswith("?p=2")
        wait("document.querySelector('#biliTarget').textContent.endsWith('流光计划\\\\暮色回声.m4a')")
        wait("document.querySelector('#biliScroll').scrollTop===0")
        wait("!document.querySelector('.biliDetails').getAnimations().length")
        assert page.locator(".biliActions").evaluate(
            "el => el.getBoundingClientRect().bottom <= document.querySelector('#deck').getBoundingClientRect().top"
        )
        wait("document.querySelector('.biliArtwork img').naturalWidth>0")
        shot("detail" if width > height else "narrow")
        action("listen")
        wait("track?.online && state.playing && track.title==='暮色回声'")
        assert tracks.call_args.args[1] == 2
        action("audio")
        wait("document.querySelector('#biliStatus').textContent.includes('缓冲后自动下载')")
        nav("library")
        resume.set()
        wait("summary.stats.tracks===1 && list?.total===1")
        nav("online")
        assert page.locator("#biliPart").input_value() == "2"
        assert page.locator("#biliArtist").input_value() == "流光计划"
        check_layout(page)
        action("mp3")
        action("audio")
        wait("summary.stats.tracks===2 && document.querySelector('#biliStatus.done')")
        action("cover")
        wait("document.querySelector('#biliStatus.done')?.textContent.includes('.jpg')")
        saved = folder / "流光计划"
        cover = (saved / "暮色回声.jpg").read_bytes()
        assert MP4(saved / "暮色回声.m4a")["covr"][0] == cover
        assert ID3(saved / "暮色回声.mp3").getall("APIC")[0].data == cover
        assert tracks.call_count == 1
        action("import")
        page.locator(".ocList").wait_for()
        assert page.locator(".ocTrack [data-row]:checked").count() == 1
        assert page.locator(".ocTrack [data-row]:disabled").count() == 1
        check_layout(page)
        page.locator(".ocSave").click()
        page.locator(".ocSaved").wait_for()
        wait("summary.stats.tracks===3")
        assert (folder / "拾音室" / "远岸.mp3").is_file()
        check_layout(page)
        assert not errors, errors
        print(f"{width}x{height} online playback, M4A, MP3, artwork, catalog and layout passed", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shots", action="store_true", help="save sample screens under build/")
    options = parser.parse_args()
    audio = _audio()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="msedge", headless=True,
            args=["--allow-file-access-from-files", "--enable-unsafe-swiftshader",
                  "--mute-audio", "--disable-background-networking"],
        )
        try:
            for width, height in [(1440, 900), (480, 915)]:
                verify(browser, audio, width, height, options.shots)
        finally:
            browser.close()


if __name__ == "__main__":
    main()
