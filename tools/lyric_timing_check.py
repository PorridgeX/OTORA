"""Exercise the actual timing bridge with a synthetic, non-musical WAV in offline Edge."""
import sys
import wave
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from lyrics_check import BRIDGE, ROOT, click_tool, sync_playwright

sys.path.insert(0, str(ROOT))
from resonance.api import DesktopAPI
from resonance.library import Library
from resonance.player import Player

TEXT = """纸桥上的晨光
透过窗棂的风
树影在白墙上移动
穿过安静的长街
咖啡杯旁的地图
沿着河岸，慢慢走
纸桥上的晨光
远方开来一趟列车
风停在第七个路口
翻到新的一页"""

# The first and last rows carry native word timing. Each of the other
# rows spans two of the signal bursts, separated by a second of silence.
MIXED = """[00:01.350]纸桥<00:02.400>晨光<00:03.300>
[00:01.350]Morning light
[00:04.350]窗前
[00:10.350]河岸
[00:16.350]长街
[00:22.350]列车
[00:28.350]翻到<00:29.400>新页<00:30.300>"""


def setup(stack, home):
    audio = home / "纸桥.wav"
    t = np.arange(8000 * 36) / 8000
    y = np.sin(t * 2 * np.pi * 380) * ((t > 1.5) & (t < 31.5) & ((t - 1.5) % 3 < 2))
    with wave.open(str(audio), "wb") as stream:
        stream.setparams((1, 2, 8000, 0, "NONE", ""))
        stream.writeframes((y * 12000).astype("<i2").tobytes())
    audio.with_suffix(".txt").write_text(TEXT, encoding="utf-8")
    Library(str(home)).scan([audio])
    stack.enter_context(patch.object(Player, "_run", lambda player: None))
    engine = stack.enter_context(patch("resonance.player.Engine")).return_value
    engine.status.return_value = {"playing": False, "position": 0, "ended": False, "transitions": 0}
    app = DesktopAPI(home, media=False)
    stack.callback(app._player.close)
    return app


def check_panel(page, panel):
    dialog = page.locator(f"#modal.{panel}")
    dialog.wait_for()
    page.wait_for_function("!$('#modal').getAnimations().length")
    assert dialog.evaluate("""el => {
        const rect = el.getBoundingClientRect();
        return rect.left >= -1 && rect.top >= -1 && rect.right <= innerWidth + 1 && rect.bottom <= innerHeight + 1 &&
          [el, ...el.querySelectorAll('#fields, #cueRows, .cueTools, .cueEdit, .formEnd')].every(node =>
            node.scrollWidth <= node.clientWidth + 1);
    }"""), (panel, page.viewport_size)


def edit_cues(page):
    page.locator("#modal.cueSettings [data-act=editCues]").click()
    page.locator("#modal.lyricEditor #cueRows").wait_for()
    assert not page.locator("#modal :is([data-edit=shift], [data-edit=source], [data-act=pickCue])").count()


def back_to_settings(page):
    page.keyboard.press("Escape")
    page.locator("#modal.cueSettings #cueStatus").wait_for()


def verify(page, app):
    page.goto((ROOT / "ui/index.html").as_uri())
    page.expose_function("timingBridge", app.invoke)
    page.evaluate(BRIDGE, {"duration": 36, "initial": 5.3})
    page.evaluate("""() => {
      const api = window.pywebview.api, original = api.invoke;
      lyricTest.requests = [];
      const firstPass = new Promise(resolve => { lyricTest.release = resolve; });
      api.invoke = async (op, p) => {
        if (op === 'lyricTiming') {
          lyricTest.requests.push(structuredClone(p));
          if (p.action === 'auto') await firstPass;
        }
        if (['lyricTiming', 'lyrics', 'wave', 'note'].includes(op)) return window.timingBridge(op,p);
        if (op === 'config' && 'audioWordTiming' in p) return window.timingBridge(op, p);
        if (op === 'onlineLyrics') return {data:{status:'offline'}};
        if (op === 'control' && (p.action === 'play' || p.action === 'toggle')) {
          lyricTest.set(currentTime(), p.action === 'play' || !state.playing);
          return original('status');
        }
        return original(op,p);
      };
    }""")
    page.evaluate("boot()")
    page.wait_for_function("window.otoraReady && lyrics.timingKey")
    page.locator('#utility [data-act="lyrics"]').click()
    page.wait_for_function("view==='immersive' && !transition && lyrics.activity")
    # The entry remains clickable while the very first alignment is in flight.
    click_tool(page, "alignLyrics")
    page.locator("#modal.cueSettings #cueStatus").wait_for()
    assert page.locator("#cueStatus").inner_text()
    assert page.locator("[data-act=editCues]").is_disabled()
    assert not page.locator("#cueRows").count()
    page.evaluate("lyricTest.release()")
    page.wait_for_function("lyrics.autoAligned && !!$('#verses.timed') && !$('[data-act=editCues]').disabled")
    assert page.evaluate("!lyrics.analysisKey && lyrics.lines.length===10")
    assert page.evaluate("lyricTest.requests.map(r => r.action)") == ["auto"]
    assert page.locator("#modal.cueSettings").is_visible() and not page.locator("#cueRows").count()
    for width, height in ((1280, 800), (480, 420), (526, 968)):
        page.set_viewport_size({"width": width, "height": height})
        check_panel(page, "cueSettings")
        page.locator("#modal [data-act=cueSources]").click()
        check_panel(page, "cueSources")
        back_to_settings(page)
    edit_cues(page)
    fields = page.locator(".cueRow input")
    assert fields.count() == 10 and "自动对齐已生效" in page.locator("#cueStatus").inner_text()
    assert abs(float(fields.nth(1).input_value()[3:]) - 4.5) < .1
    assert page.locator(".cueRow.selected").get_attribute("data-row") == "1"
    assert page.evaluate("lyrics.synced")
    for width, height in ((1280, 800), (480, 420), (526, 968)):
        page.set_viewport_size({"width": width, "height": height})
        check_panel(page, "lyricEditor")
        assert page.evaluate("""() => {
            const body = $('#fields'), box = $('#cueRows');
            return body.scrollWidth===body.clientWidth && body.scrollHeight===body.clientHeight &&
              box.scrollWidth===box.clientWidth && box.clientHeight > 85;
        }"""), (width, height)
    page.set_viewport_size({"width": 1280, "height": 800})
    page.locator("#cueLink").check()
    page.locator("[data-edit=later]").click()
    assert fields.nth(0).input_value() == "00:01.460"
    assert fields.nth(1).input_value() == "00:04.560"
    assert fields.last.input_value() == "00:28.560"
    page.keyboard.press("Control+z")
    assert fields.last.input_value() == "00:28.460"
    page.keyboard.press("Control+y")
    assert fields.last.input_value() == "00:28.560"
    page.keyboard.press("Control+z")
    page.locator("#cueLink").uncheck()
    page.locator("[data-edit=listen]").nth(3).click()
    page.wait_for_function("state.playing")
    assert abs(page.evaluate("lyricTest.seeks[0]") - 10.5) < .1
    page.evaluate("lyricTest.set(10.75)")
    page.locator(".cueText").nth(3).click()
    page.keyboard.press("Enter")
    assert fields.nth(3).input_value() == "00:10.750"
    assert page.locator(".cueRow.selected").get_attribute("data-row") == "4"
    page.locator("[data-edit=earlier]").click()
    page.locator("[data-edit=undo]").click()
    fields.nth(4).fill("10.750")
    fields.nth(4).press("Enter")
    assert page.locator("[data-edit=save]").is_disabled()
    assert page.locator("[data-edit=words]").is_disabled()
    fields.nth(4).fill("00:13.460")
    fields.nth(4).press("Enter")
    page.locator("[data-edit=save]").click()
    page.wait_for_function("lyrics.timedLocally && !!$('#verses.timed') && $('#mask').hidden")
    assert page.evaluate("lyrics.lines[3].start===10.75 && lyrics.lines[4].start===13.46")
    assert page.locator("#verses > .at").get_attribute("data-act") == "line.3"
    click_tool(page, "lyricOptions")
    page.locator('#lyricTrack [data-act="alignLyrics"]').click()
    edit_cues(page)
    fields.nth(4).wait_for()
    assert fields.nth(4).input_value() == "00:13.460"
    page.locator("[data-edit=later]").click()
    back_to_settings(page)
    assert page.evaluate("lyrics.lines[4].start===13.46")
    edit_cues(page)
    page.once("dialog", lambda dialog: dialog.accept())
    # Closing a pending editor should not drop the eventual main-view refresh.
    page.evaluate("""() => {
      const api = window.pywebview.api, original = api.invoke;
      api.invoke = async (op, p) => {
        if (op === 'lyricTiming' && p.action === 'reset' && !window.finishReset)
          await new Promise(resolve => { window.finishReset = resolve; });
        return original(op, p);
      };
    }""")
    page.locator("[data-edit=reset]").click()
    back_to_settings(page)
    page.keyboard.press("Escape")
    page.locator("#modal.preferences #lyricTrack").wait_for()
    page.keyboard.press("Escape")
    assert page.evaluate("$('#mask').hidden && lyrics.timedLocally")
    page.evaluate("window.finishReset()")
    page.wait_for_function("!lyrics.synced && !!$('#verses.plain') && $('#mask').hidden")
    assert page.locator("#verses.plain p").all_text_contents() == TEXT.splitlines()
    # Failure or low confidence must still let the user mark starts by hand.
    with patch("resonance.lyric_alignment.align_audio", side_effect=ValueError("需要手动标记")):
        click_tool(page, "alignLyrics")
        edit_cues(page)
        page.wait_for_function("$('#cueStatus').innerText.includes('需要手动标记')")
    assert page.locator("[data-edit=save]").is_disabled()
    page.evaluate("lyricTest.set(2.33)")
    page.keyboard.press("Enter")
    assert fields.first.input_value() == "00:02.330"
    back_to_settings(page)
    assert not page.evaluate("lyrics.synced")
    # An external edit during a draft must invalidate the key and refresh the source.
    edit_cues(page)
    page.wait_for_function("!$('[data-edit=save]').disabled")
    audio = Path(app._player.cur["path"])
    sidecar = audio.with_suffix(".lrc")
    sidecar.write_text(MIXED, encoding="utf-8")
    with patch("resonance.api.logging.exception") as expected_error:
        page.locator("[data-edit=save]").click()
        page.wait_for_function("lyrics.sourceSynced && lyrics.timingKey && $('#mask').hidden && !lyrics.analysisKey")
        expected_error.assert_called_once_with("Command %s", "lyricTiming")
    print("Offline audio estimation, preview, editing, timing validation, saving and reset passed")
    verify_synced(page, sidecar, app)
    verify_sources(page, app, audio)
    verify_recognition_packs(page, app)
    verify_translation_packs(page)


def verify_synced(page, sidecar, app):
    fields = page.locator(".cueRow input")
    original = page.evaluate("lyrics.lines")
    assert len(original[0]["words"]) == 2 and len(original[1]["estimatedWords"]) == 2
    assert original[0]["translations"] == ["Morning light"]
    page.evaluate("lyricTest.set(5.3)")
    click_tool(page, "lyricStyle.classic")
    click_tool(page, "lyricOptions")
    page.locator('#lyricTrack [data-act="alignLyrics"]').click()
    edit_cues(page)
    fields.first.wait_for()
    assert fields.first.input_value() == "00:01.350"
    assert fields.nth(1).input_value() == "00:04.350"
    assert page.locator(".cueText small").first.inner_text() == "Morning light"

    # Whole-song shifts apply directly. A round trip via the editor should
    # retain the shift without replacing the original timestamps.
    back_to_settings(page)
    page.locator("#modal [data-act=earlier]").click()
    page.wait_for_function("lyrics.offset === -.1")
    assert page.locator("#offset").inner_text() == "延后 0.1 秒"
    page.locator("#modal [data-act=later]").click()
    page.locator("#modal [data-act=later]").click()
    page.wait_for_function("lyrics.offset === .1")
    assert page.locator("#offset").inner_text() == "提前 0.1 秒"
    assert not page.locator("#cueRows, [data-edit=save]").count()
    page.locator("#modal.cueSettings .dialogHead [data-act=cancel]").click()
    page.evaluate("fetchLyrics()")
    page.wait_for_function("$('#mask').hidden && lyrics.offset === .1 && !lyrics.analysisKey")
    assert not page.evaluate("lyrics.timedLocally")
    assert page.evaluate("lyrics.lines[0].start") == 1.35
    click_tool(page, "alignLyrics")
    edit_cues(page)
    assert fields.first.input_value() == "00:01.250"
    assert fields.last.input_value() == "00:28.250"
    back_to_settings(page)
    page.locator("#modal [data-act=resetOffset]").click()
    page.wait_for_function("!lyrics.offset")
    edit_cues(page)
    assert fields.first.input_value() == "00:01.350"

    # Automated line matching on a synced file is opt-in. Preview must
    # not alter the playing score, and undo restores all original starts.
    page.locator("[data-edit=estimate]").click()
    page.wait_for_function("!$('[data-edit=undo]').disabled")
    assert page.evaluate("lyricTest.requests.at(-1).action") == "estimate"
    assert page.evaluate("lyrics.lines[0].start") == 1.35
    page.locator("[data-edit=undo]").click()
    assert fields.first.input_value() == "00:01.350"
    assert fields.last.input_value() == "00:28.350"
    for method, description in (("english", "英语"), ("mixed", "多语言")):
        preview = {"method": method, "starts": [line["start"] + .05 for line in original]}
        with patch.object(app._timing, "edit", return_value=preview):
            page.locator("[data-edit=estimate]").click()
            page.wait_for_function("!$('[data-edit=undo]').disabled")
            assert description in page.locator("#cueStatus").inner_text()
            page.locator("[data-edit=undo]").click()
            assert fields.first.input_value() == "00:01.350"
    back_to_settings(page)

    # Explicitly requesting words for this song must work even when the
    # global default is off. Restoring the source should undo that choice.
    page.locator('label:has(input[name="audioWordTiming"])').click()
    page.wait_for_function("!cfg.audioWordTiming && !lyrics.lines[1].estimatedWords")
    native = page.evaluate("lyrics.lines")
    edit_cues(page)

    # Preview must use the manually revised draft, not the playing score.
    fields.first.fill("1.45")
    fields.first.press("Enter")
    fields.nth(1).fill("4.45")
    fields.nth(1).press("Enter")
    page.locator("[data-edit=words]").click()
    page.wait_for_function("lyricTest.requests.at(-1).action === 'words' && !$('[data-edit=save]').disabled")
    assert page.evaluate("lyricTest.requests.at(-1).starts.slice(0,2)") == [1.45, 4.45]
    words = page.locator("#cueRows .sounding .cueText .cueWord")
    words.first.wait_for()
    assert words.all_text_contents() == ["窗", "前"]
    fill = words.evaluate_all("items => items.map(el => parseFloat(el.style.getPropertyValue('--fill')))")
    assert 30 < fill[0] < 50 and fill[1] == 0, fill
    page.evaluate("lyricTest.set(1.8)")
    page.wait_for_function("$('.cueRow.sounding')?.dataset.row === '0'")
    assert words.all_text_contents() == ["纸桥", "晨光"]
    assert page.evaluate("lyrics.lines") == native
    page.locator("[data-edit=save]").click()
    page.wait_for_function("$('#mask').hidden && lyrics.timedLocally && lyrics.forceWords && !lyrics.analysisKey")
    corrected = page.evaluate("lyrics.lines")
    assert corrected[0]["start"] == corrected[0]["words"][0]["start"] == 1.45
    assert corrected[0]["translations"] == original[0]["translations"]
    assert corrected[1]["start"] == 4.45 and len(corrected[1]["estimatedWords"]) == 2
    assert page.evaluate("!cfg.audioWordTiming && rowTimings[1].length === 2")
    assert page.locator("#verses .at .word").all_text_contents() == ["纸桥", "晨光"]
    click_tool(page, "alignLyrics")
    edit_cues(page)
    assert fields.first.input_value() == "00:01.450"
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator("[data-edit=reset]").click()
    page.wait_for_function("$('#mask').hidden && !lyrics.timedLocally && !lyrics.analysisKey")
    assert page.evaluate("!lyrics.forceWords && rowTimings[0].length === 2 && !rowTimings[1].length")
    click_tool(page, "alignLyrics")
    page.locator('label:has(input[name="audioWordTiming"])').click()
    page.wait_for_function("cfg.audioWordTiming && !!lyrics.lines[1].estimatedWords")
    page.keyboard.press("Escape")
    assert page.evaluate("lyrics.lines") == original
    assert sidecar.read_text(encoding="utf-8") == MIXED
    print("Synced editing, reversible offsets, automatic line and word previews, native timing and reset passed")


def verify_sources(page, app, audio):
    # Simulate a track without a sidecar. All fixtures live in the temporary library.
    selected = audio.with_name("selected.lrc")
    audio.with_suffix(".lrc").rename(selected)
    audio.with_suffix(".txt").rename(audio.with_name("unrelated.txt"))
    page.evaluate("fetchLyrics()")
    page.wait_for_function("!lyrics.lines.length && lyrics.canSearch")
    click_tool(page, "alignLyrics")
    check_panel(page, "cueSettings")
    assert page.locator("#modal [data-act=editCues]").is_disabled()
    for name in ("hideLyricCredits", "autoAlignLyrics", "audioWordTiming", "onlineLyrics"):
        assert page.locator(f"#modal [name={name}]").is_enabled()
    page.locator("#modal [data-act=cueSources]").click()
    page.locator("#modal.cueSources [data-act=searchLyrics]").click()
    page.locator("#modal.cueSources #cuePicker #lyricMatches").wait_for()
    page.keyboard.press("Escape")
    assert page.locator("#modal.cueSources #fields").is_visible()
    with patch.object(app, "_dialog", return_value=[str(selected)]) as picker:
        page.locator("#modal.cueSources [data-act=loadLrc]").click()
        page.wait_for_function("lyrics.file && lyrics.sourceSynced && !lyrics.analysisKey")
        picker.assert_called_once_with(lyric=True)
    page.locator("#modal.cueSettings").wait_for()
    assert page.locator("#modal [data-act=editCues]").is_enabled()
    page.locator("#modal [data-act=cueSources]").click()
    assert page.locator("#modal [data-act=loadLrc]").is_visible()
    page.locator("#modal [data-act=resetLrc]").click()
    page.wait_for_function("!lyrics.file && !lyrics.lines.length")
    page.locator("#modal.cueSettings").wait_for()
    assert page.locator("#modal [data-act=editCues]").is_disabled()
    assert selected.read_text(encoding="utf-8") == MIXED
    print("Missing lyrics, offline search, file selection and unlinking from the same toolbar passed")


def verify_recognition_packs(page, app):
    # The original bridge has no language options, as on an older backend.
    assert not page.locator(".cueRecognition").count()
    page.evaluate("""() => {
      const api = window.pywebview.api, original = api.invoke;
      api.invoke = (op, p) => ['japanesePack', 'mandarinPack', 'englishPack', 'mandarinGpuPack', 'japaneseGpuPack', 'englishGpuPack', 'config'].includes(op)
        ? window.timingBridge(op, p) : original(op, p);
    }""")
    ja, en = app._timing.japanese_pack, app._timing.english_pack
    with (
        patch.object(app._timing.pack, "status", return_value={"installed": True}),
        patch.object(app._timing.mandarin_gpu, "status", return_value={"installed": False}) as zh_gpu,
        patch.object(app._timing.japanese_gpu, "status", return_value={"installed": False}),
        patch.object(app._timing.japanese_gpu, "install", return_value={"installed": True}),
        patch.object(app._timing.english_gpu, "status", return_value={"installed": False}),
        patch.object(ja, "status", return_value={"installed": False}) as status,
        patch.object(ja, "install", side_effect=[{"error": "下载中断"}, {"busy": True, "progress": .42}]) as install,
        patch.object(en, "status", return_value={"installed": False}) as en_status,
        patch.object(en, "install", return_value={"busy": True, "progress": .15}) as en_install,
    ):
        page.evaluate("() => { cfg.mandarinTiming = true; actions.alignLyrics(); }")
        page.wait_for_function("$('#cueMandarin input')?.checked")
        assert not page.locator("#cueJapanese").count()
        status.assert_not_called()
        page.set_viewport_size({"width": 375, "height": 525})
        page.evaluate("() => { cfg.japaneseTiming = true; actions.alignLyrics(); }")
        download = page.locator("#cueJapanese button")
        check_panel(page, "cueSettings")
        assert not page.locator("#cueEnglish").count()
        en_status.assert_not_called()
        assert "130 MiB" in page.locator("#cueJapanese").inner_text()
        assert "不上传音频或歌词" in page.locator("#fields").inner_text()
        install.assert_not_called()
        download.click()
        page.get_by_role("button", name="重试下载日语歌声识别包").wait_for()
        assert "下载中断" in page.locator("#cueJapanese").inner_text()
        status.return_value = {"busy": True, "progress": .76}
        download.click()
        page.wait_for_function("$('#cueJapanese [aria-busy]')?.textContent.includes('76%')")
        assert download.is_disabled()
        assert page.locator("#cueMandarin input").is_checked()
        page.keyboard.press("Escape")
        page.wait_for_function("$('#mask').hidden")
        page.evaluate("() => { Object.assign(cfg, {englishTiming:true, mandarinGpu:false, japaneseGpu:false, englishGpu:false}); actions.alignLyrics(); }")
        page.wait_for_function("$('#cueJapanese [aria-busy]')?.textContent.includes('76%')")
        page.wait_for_function("$('#cueEnglish button')?.disabled === false")
        english = page.locator("#cueEnglish")
        text = english.inner_text()
        assert "139 MiB" in text and "分离人声" in text and "英文句子" in text and "基础对齐" in text
        en_install.assert_not_called()
        en_status.return_value = {"busy": True, "progress": .29}
        english.locator("button").click()
        page.wait_for_function("$('#cueEnglish [aria-busy]')?.textContent.includes('29%')")
        assert "76%" in download.inner_text()
        check_panel(page, "cueSettings")
        status.return_value = {"installed": True}
        page.wait_for_function("$('#cueJapanese input')?.checked")
        assert install.call_count == 2
        assert english.locator("button").is_disabled()
        en_status.return_value = {"installed": True}
        page.wait_for_function("$('#cueEnglish input')?.checked")
        en_install.assert_called_once_with()
        english.locator("label").click()
        page.wait_for_function("!cfg.englishTiming && cfg.japaneseTiming && cfg.mandarinTiming")
        assert page.evaluate("window.timingBridge('config', {}).then(r => r.data.englishTiming)") is False
        english.locator("label").click()
        page.wait_for_function("cfg.englishTiming")
        page.locator("#cueJapanese label").click()
        page.wait_for_function("!cfg.japaneseTiming && cfg.mandarinTiming && cfg.englishTiming")
        assert page.evaluate("window.timingBridge('config', {}).then(r => r.data.japaneseTiming)") is False
        assert "360 MiB" in page.locator("#cueEnglishGpu").inner_text()
        assert "复用普通话歌声识别包" in page.locator("#cueMandarinGpu").inner_text()
        assert "24 MiB" in page.locator("#cueMandarinGpu").inner_text()
        # Installing either larger pack makes the shared runtime available
        # immediately, even while the settings page stays open.
        zh_gpu.return_value = {"installed": True}
        page.locator("#cueJapaneseGpu button").click()
        page.wait_for_function("$('#cueMandarinGpu input') && $('#cueJapaneseGpu input')")
        page.locator("#cueMandarinGpu label").click()
        page.wait_for_function("cfg.mandarinGpu && cfg.mandarinTiming && !cfg.japaneseGpu && !cfg.englishGpu")
        assert page.evaluate("window.timingBridge('config', {}).then(r => r.data.mandarinGpu)") is True
        assert not page.locator("#cueJapaneseGpu input").is_checked()
        page.locator("#cueJapaneseGpu label").click()
        page.wait_for_function("cfg.japaneseGpu && !cfg.englishGpu && !cfg.japaneseTiming")
        assert page.evaluate("window.timingBridge('config', {}).then(r => r.data.japaneseGpu)") is True
        page.evaluate("""() => {
          lyrics.analysisKey = 'probe';
          showLyricProgress({id: track.id, key: 'probe', phase:'japanese:58'});
        }""")
        assert page.locator("#cueStatus").inner_text() == "正在识别日语歌声 58%…"
        page.evaluate("showLyricProgress({id: track.id, key: 'probe', phase: 'english:72'})")
        assert page.locator("#cueStatus").inner_text() == "正在识别英语歌声 72%…"
    print("Parallel recognition packs, independent switches, retry and mixed-language progress passed")


def verify_translation_packs(page):
    assert not page.locator("#cueTranslations").count()
    page.evaluate("""() => {
      const api = window.pywebview.api, original = api.invoke;
      lyricTest.translated = [];
      window.refreshLocalTranslations = () => lyricTest.translated.push([cfg.japaneseTranslation, cfg.englishTranslation]);
      api.invoke = (op,p) => {
        if (op === 'config') return {data:p};
        if (['japaneseTranslationPack', 'englishTranslationPack'].includes(op))
          return {data:{installed:p.action === 'install'}};
        return original(op,p);
      };
      cfg.japaneseTranslation = cfg.englishTranslation = true;
      actions.alignLyrics();
    }""")
    check_panel(page, "cueSettings")
    panel = page.locator("#cueTranslations")
    assert "优先保留已有译文" in panel.inner_text()
    for lang, size in (("Japanese", "80"), ("English", "79")):
        row = panel.locator(f"#cue{lang}Translation")
        assert size + " MiB" in row.inner_text()
        row.locator("button").click()
        row.locator("label").wait_for()
        assert row.locator("input").is_checked()
    panel.locator("#cueJapaneseTranslation label").click()
    page.wait_for_function("lyricTest.translated.length === 3")
    assert page.evaluate("lyricTest.translated") == [[True, True], [True, True], [False, True]]
    print("Optional Japanese and English translation pack controls passed")


if __name__ == "__main__":
    with ExitStack() as stack:
        home = Path(stack.enter_context(TemporaryDirectory()))
        app = setup(stack, home)
        pw = stack.enter_context(sync_playwright())
        browser = pw.chromium.launch(channel="msedge", headless=True,
                                    args=["--allow-file-access-from-files", "--mute-audio"])
        stack.callback(browser.close)
        page = browser.new_page(offline=True, viewport={"width": 1280, "height": 800})
        page.set_default_timeout(6000)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        verify(page, app)
        assert not errors, errors
