"""Exercise backup and relocation in an offline WebView stand-in without native file access."""

from lyrics_check import BRIDGE, ROOT, fixture, sync_playwright


BACKUP = r"""() => {
  const api = window.pywebview.api, invoke = api.invoke;
  const sample = {name:'测试 & <b>备份.otora', date:'2026-12-19T20:55:40+08:00', version:'0.6.1',
    groups:['library','settings','translations','music','cache','models'],
    sizes:{library:1024*1024,settings:900,translations:1024,music:1024**3,cache:0,models:1024**2},
    roots:['C:\\曲库','E:\\Other'], count:400,missing:3,rollback:true};
  const t = window.backupTest = {calls:[], paths:[], sample};
  api.invoke = async (op, p) => {
    if (op !== 'backup') return invoke(op,p);
    if (p.action === 'progress') return {data:{progress:.63,label:'正在写入备份'}};
    t.calls.push(structuredClone(p));
    if (t.fail) { t.fail = false; return {error:'校验失败，请重新选择备份。'}; }
    if (t.hold) await new Promise(resolve => t.finish = resolve);
    if (t.cancel) { t.cancel = false; return {data:null}; }
    switch (p.action) {
      case 'info': case 'inspect': return {data:structuredClone(sample)};
      case 'folder': return {data:t.paths.shift()};
      case 'cancel': sample.pending = false; return {data:true};
      case 'export': return {data:{path:'D:\\备份.otora',count:400,missing:3,restart:false}};
      case 'relocate': case 'rollback': case 'restore':
        sample.pending = true;
        return {data:{count:400,missing:3,restart:true}};
    }
    throw Error('Bad backup action ' + p.action);
  };
}"""


def verify(page):
    page.goto((ROOT / "ui/index.html").as_uri())
    page.evaluate(BRIDGE, {"lyrics": fixture(), "initial": 12, "duration": 288})
    page.evaluate(BACKUP)
    page.evaluate("boot()")
    page.wait_for_function("window.otoraReady && lyrics.synced")
    click = page.click
    evaluate = page.evaluate
    submit = page.locator("#backupSubmit")
    fields = page.locator("#fields")

    def open_dialog():
        evaluate("preferences()")
        click("#pref-general [data-act=backup]")

    def clear_pending():
        click("#backupBack")
        assert "撤销" in submit.inner_text() and not page.locator("#backupRestore").count()
        submit.click()
        submit.click()
        assert evaluate("backupTest.calls.at(-1).action === 'cancel' && !backupTest.sample.pending")
        click("#backupBack")

    open_dialog()
    assert "未加密" in fields.inner_text() and "API" in fields.inner_text()
    click("#backupCreate")
    assert evaluate("$$('.backupChoice input:checked').map(el => el.value)") == ["library", "settings", "translations"]
    click("#backupAll")
    assert evaluate("$('.backupChoice input[value=library]').disabled")
    click("#backupAll")
    assert submit.is_disabled()
    click("#fields input[value=music]")
    evaluate("backupTest.hold=true")
    submit.click()
    page.wait_for_function("!!backupTest.finish && $('progress').value === .63")
    page.keyboard.press("Escape")
    open_dialog()
    assert "正在" in fields.inner_text() or "请选择" in fields.inner_text()
    evaluate("backupTest.hold=false; backupTest.finish()")
    page.wait_for_function("$('#modalTitle').textContent === '备份已保存'")
    assert set(evaluate("backupTest.calls.at(-1).groups")) == {"library", "music"}
    assert evaluate("backupTest.calls.filter(p => p.action==='export').length") == 1
    click("#backupBack")

    evaluate("backupTest.cancel=true")
    click("#backupRestore")
    evaluate("backupTest.fail=true")
    click("#backupRestore")
    assert "校验失败" in page.locator("#backupError").inner_text()
    click("#backupRestore")
    assert fields.locator(".backupPath").first.inner_text() == "测试 & <b>备份.otora"
    page.set_viewport_size({"width": 385, "height": 780})
    assert evaluate("$('#fields').scrollWidth <= $('#fields').clientWidth")
    evaluate(r"backupTest.paths=['D:\\音乐','F:\\Other','G:\\音频']")
    click(".backupMapping .action")
    click(".backupMapping:last-of-type .action")
    submit.click()
    assert evaluate("backupTest.calls.at(-1).action === 'folder'")
    assert "覆盖" in fields.inner_text() and "系统托盘" in fields.inner_text()
    click("#backupBack")
    click("#fields input[value=music]")
    assert submit.is_disabled() and not page.locator(".backupMapping").count()
    click("#backupDestination")
    submit.click()
    submit.click()
    request = evaluate("backupTest.calls.at(-1)")
    assert request["confirmed"] and request["action"] == "restore"
    assert request["destination"] == r"G:\音频" and "mappings" not in request
    submit.click()
    evaluate("backupTest.sample.notice='文件被占用'")
    open_dialog()
    assert "文件被占用" in fields.inner_text() and not page.locator("#backupMove").count()
    submit.click()
    submit.click()
    click("#backupBack")
    page.set_viewport_size({"width": 1344, "height": 810})

    click("#backupMove")
    assert submit.is_disabled()
    evaluate(r"backupTest.paths=['D:\\音乐','F:\\Other']")
    click(".backupMapping .action")
    click(".backupMapping:last-of-type .action")
    submit.click()
    submit.click()
    assert evaluate("backupTest.calls.at(-1)") == {
        "action": "relocate", "confirmed": True, "mappings": [
            {"from": r"C:\曲库", "to": r"D:\音乐"}, {"from": r"E:\Other", "to": r"F:\Other"}]}
    clear_pending()
    click("#backupRollback")
    submit.click()
    assert evaluate("backupTest.calls.at(-1)") == {"action":"rollback", "confirmed":True}
    clear_pending()
    evaluate("backupTest.sample.groups=['translations']")
    click("#backupRestore")
    submit.click()
    submit.click()
    assert evaluate("backupTest.calls.at(-1)") == {"action":"restore","confirmed":True,"groups":["translations"]}
    print("Offline backup, partial restore, pending cancellation, relocation, rollback and progress passed")


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True,
                                     args=["--allow-file-access-from-files", "--mute-audio"])
        page = browser.new_page(offline=True, viewport={"width": 1344, "height": 810})
        page.set_default_timeout(4500)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            verify(page)
        finally:
            browser.close()
            assert not errors, errors
