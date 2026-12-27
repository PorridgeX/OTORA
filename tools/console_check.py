"""Exercise the shared output console in an offline WebView stand-in, without audio."""

import tempfile

from lyrics_check import BRIDGE, ROOT, fixture, sync_playwright


OUTPUTS = """() => {
  const api = window.pywebview.api, invoke = api.invoke;
  window.testDevices = [
    {id:42, name:'扬声器 (USB Audio)', sampleRate:48000, default:true},
    {id:43, name:'耳机 (Bluetooth Audio)', sampleRate:44100, default:false},
  ];
  const settings = window.outputSettings = {volume:.37, device:-1,
    replaygain:true, preamp:-3, eq:[2,1,0,0,0,0,0,0,0,0], presets:{}, onlineLyrics:false};
  window.outputError = '';
  window.outputPlaying = true;
  window.sourceHz = 96000;
  window.transportCalls = [];
  window.edits = [];
  api.invoke = async (op, params) => {
    if (op === 'control' || op === 'start') transportCalls.push(params);
    if (op === 'devices') return {data:{devices:structuredClone(testDevices)}};
    if (op === 'config') {
      edits.push(structuredClone(params));
      Object.assign(settings, structuredClone(params));
      return {data:structuredClone(settings)};
    }
    const {data} = await invoke(op, params);
    if (op === 'init') Object.assign(data.settings, structuredClone(settings));
    if (op === 'init' || op === 'status') {
      const s = op === 'init' ? data.state : data;
      const dev = testDevices.find(d => d.id === settings.device) || testDevices[0];
      const playing = !!(outputPlaying && !outputError && dev);
      s.track.sampleRate = sourceHz;
      Object.assign(s, {playing, error:outputError, volume:settings.volume,
        outputChannels:playing ? 2 : 0, sourceRate:sourceHz, sampleRate:playing ? dev.sampleRate : 0,
        device:playing ? dev.name : '', outputFormat:playing ? 'float32' : '',
        effectiveGain:settings.preamp});
    }
    return {data:structuredClone(data)};
  };
}"""


def verify(page):
    page.goto((ROOT / "ui/index.html").as_uri())
    page.evaluate(BRIDGE, dict(lyrics=fixture(), initial=33, duration=288))
    page.evaluate(OUTPUTS)
    page.evaluate("boot()")
    page.wait_for_function("window.otoraReady && lyrics.synced")
    page.locator("#focus [data-act=audioInfo]").click()
    route = page.locator("#audioRoute")
    text = route.inner_text()
    assert all(s in text for s in ("96 kHz", "重采样", "48 kHz", "系统混音", "PCM Float32")), text
    route.locator("[data-act=eq]").click()
    modal = page.locator("#modal")
    device = modal.locator("[name=device]")
    preset = modal.locator("[name=preset]")
    device.wait_for()
    assert modal.locator("select").count() == 2
    assert modal.locator("input[type=range]").count() == 11
    assert modal.locator("input[type=checkbox]").count() == 1
    assert modal.locator("[data-band]").count() == 10
    assert modal.locator("[data-act]").count() == 3
    assert device.input_value() == "-1"
    assert "48 kHz" in modal.locator("#mixRate").inner_text()
    assert not page.evaluate("edits.length")
    device.select_option("43")
    page.wait_for_function("cfg.device === 43 && $('#mixRate').innerText.includes('44.1 kHz')")
    assert page.evaluate("outputSettings.volume === .37 && outputSettings.preamp === -3")
    preset.select_option("低频增强")
    page.wait_for_function("outputSettings.eq[0] === 4")
    assert modal.locator("#headroom").is_visible()
    first = modal.locator("[data-band='0']")
    first.press("ArrowUp")
    page.wait_for_function("outputSettings.eq[0] === 4.5")
    assert preset.input_value() == "自定义"
    modal.locator("[name=preamp]").press("Home")
    page.wait_for_function("outputSettings.preamp === -24")
    assert modal.locator("#headroom").is_hidden()
    modal.locator(".switch").click()
    page.wait_for_function("!outputSettings.replaygain")
    modal.locator("[data-act=saveEq]").click()
    page.locator("#form [name=name]").fill("夜间")
    page.locator("#form [type=submit]").click()
    device.wait_for()
    assert preset.input_value() == "夜间"
    modal.locator("[data-act=flat]").click()
    page.wait_for_function("outputSettings.preamp === 0 && outputSettings.eq.every(v => v === 0)")
    assert preset.input_value() == "平直"
    assert page.evaluate("outputSettings.presets['夜间'][0] === 4.5")
    page.evaluate("() => { window.outputError = '模拟设备不可用'; return command('status'); }")
    assert modal.locator("#deviceError").inner_text() == "模拟设备不可用"
    page.evaluate("() => { window.outputError = ''; window.outputPlaying = false; return command('status'); }")
    assert modal.locator("#deviceError").is_hidden()
    device.select_option("-1")
    page.wait_for_function("cfg.device === -1 && $('#mixRate').innerText.includes('48 kHz')")
    page.set_viewport_size(dict(width=480, height=420))
    page.evaluate("() => {cfg.theme='light'; cfg.motion=false; syncTheme();}")
    preset.select_option("人声清晰")
    assert page.evaluate("""() => {
      const fields = $('#fields');
      return fields.scrollWidth <= fields.clientWidth && $$('.band').every(b =>
        b.scrollWidth <= b.clientWidth && b.getBoundingClientRect().right <= fields.getBoundingClientRect().right);
    }""")
    modal.locator("[data-act=cancel]").click()
    page.evaluate("window.testDevices = []")
    page.locator("#tools [data-act=eq]").click()
    assert modal.locator("#mixRate").inner_text() == "设备不可用"
    assert page.evaluate("!transportCalls.length && outputSettings.volume === .37")
    assert page.evaluate("""edits.every(change => Object.keys(change).every(key =>
      ['device','eq','preamp','replaygain','presets'].includes(key)))""")
    print("Shared output, device changes, EQ, presets, gain, standby, errors and compact layout passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="otora-console-") as profile, sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            profile, channel="msedge", headless=True, offline=True,
            viewport={"width": 1344, "height": 810},
            args=["--allow-file-access-from-files", "--disable-background-networking", "--mute-audio"],
        )
        errors = []
        try:
            tab = context.new_page()
            tab.set_default_timeout(5000)
            tab.on("pageerror", lambda error: errors.append(str(error)))
            verify(tab)
            assert not errors, errors
        finally:
            context.close()
