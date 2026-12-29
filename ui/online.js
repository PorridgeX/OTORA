'use strict';

// The page can be unmounted while a download or an audition continues.
const OnlinePage = (() => {
  const call = async (action, params = {}) => {
    const r = await window.pywebview.api.invoke('bili', {action, ...params});
    if (r.error) throw Error(r.error);
    return r.data;
  };
  const button = (key, ico, name, cls = 'line') =>
    `<button type="button" data-bili="${key}" class="action ${cls}">${icon(ico, 17)}${name}</button>`;
  const recent = [];
  let link = '', video, pageNo, title = '', artist = '', format = 'm4a';
  let serial, busy = '', stopping = false, saveNext = false, batch = '', message = {}, targetSeq = 0;
  const here = () => surface.className === 'online';
  const options = () => ({token:video.token, page:pageNo, title:title.trim(), artist:artist.trim(), format});
  const playingThis = () => video?.preview && track?.id === video.preview && pageNo === video.playingPage;

  function sourceBox() {
    return `<form id="biliSource">
      <div class="biliLink">${icon('search', 20)}
        <input aria-label="B 站视频链接" id="biliLink" autocomplete="off" spellcheck="false" maxlength="16384"
          placeholder="粘贴 B 站链接、分享文案或 BV / av 号" value="${esc(link)}">
        <button type="button" class="ib" data-bili="clear" aria-label="清空链接" title="清空链接" ${link ? '' : 'hidden'}>${icon('x', 16)}</button>
      </div>
      <button type="submit" class="action solid cut">${icon('arrow-right', 18)}解析</button>
    </form>`;
  }

  function intro() {
    // Angular waveform, built only once per visit. No idle animation loop.
    const bars = Array.from({length:58}, (_, i) => {
      const y = 11 + 78 * Math.cos(i * .145) ** 2 * (.45 + .55 * Math.sin(i * .88) ** 2);
      return `<i style="height:${Math.round(y)}%"></i>`;
    }).join('');
    return `<div class="biliIntro">
      <div class="biliBars" aria-hidden="true">${bars}</div>
      <div class="biliKicker">${icon('radio', 19)} BILIBILI</div>
      <h2>从链接开始听歌<span>.</span></h2>
      <p>解析后可直接播放，或按歌手下载到本地音乐库。</p>${sourceBox()}
    </div>`;
  }

  function details() {
    const {parts, cover} = video;
    const part = parts[pageNo - 1];
    return `<section class="biliDetails">
      <div class="biliArtwork">
        ${cover ? `<img alt="视频封面" draggable="false" src="${esc(cover)}">` : icon('image-off', 36)}
        <time>${clock(part.seconds)}</time>
        ${cover ? `<button type="button" class="ib" data-bili="cover" title="单独下载封面 JPG" aria-label="单独下载封面 JPG">${icon('image', 17)}</button>` : ''}
      </div>
      <div class="biliEdit">
        <div class="biliBy"><span>BILIBILI <em>/</em> ${esc(video.bvid)} <em>/</em></span> UP 主 · ${esc(video.artist || '未知')}</div>
        <h2 title="${esc(video.title)}">${esc(video.title)}</h2>
        ${parts.length > 1 ? `<label class="field"><span>选择分 P</span><select id="biliPart">
          ${parts.map((p, i) => `<option value="${i + 1}" ${pageNo === i+1 ? 'selected' : ''}>P${i+1} · ${esc(p.name)}　${clock(p.seconds)}</option>`).join('')}
        </select></label>` : ''}
        <div class="biliFields">
          <label class="field"><span>曲名 · 保存文件名</span><input id="biliTitle" maxlength="256" value="${esc(title)}" placeholder="输入曲名"></label>
          <label class="field"><span>歌手 · 文件夹名</span><input id="biliArtist" maxlength="256" value="${esc(artist)}" placeholder="输入歌手"></label>
        </div>
        <div class="biliActions">
          ${button('listen','play','在线播放','ink cut')}
          ${button('audio','download','下载到本地','solid cut')}
        </div>
      </div>
    </section>`;
  }

  function destination() {
    return `<div class="biliSave">
      <div class="biliPath">
        <strong>${icon('folder', 17)}保存位置</strong>
        <span id="biliTarget"></span>
        ${button('folder','folder-open','更改','')}
      </div>
      <div class="biliFormat"><span>格式</span>${['m4a','mp3'].map(f =>
        `<button data-bili="${f}" aria-pressed="${format===f}" title="${f==='m4a'?'优先保留 AAC 原音轨':'转换为 MP3'}">${f.toUpperCase()}</button>`).join('')}</div>
    </div>
    <p class="biliNote">${video && !video.cover ? '未获取到封面，将仅保存音频。' : '下载时自动嵌入可用封面。'}同名文件会自动编号。仅用于你有权播放和保存的公开投稿。</p>`;
  }

  function history() {
    if (!recent.length) return '';
    return `<section class="biliHistory"><h3>最近解析</h3>${recent.map((r,i) =>
      `<button data-bili="recent" data-pos="${i}"><b>${pad(i+1)}</b><strong>${esc(r.title)}</strong><span>${esc(r.artist)}</span>${icon('arrow-right', 16)}</button>`
    ).join('')}</section>`;
  }

  function mount() {
    if (!here()) return;
    const scroll = $('#biliScroll')?.scrollTop || 0;
    const list = OnlineCatalog.html();
    surface.innerHTML = `<div class="content">
      ${heading('在线', 'ONLINE', button('import','file-plus-2','导入清单'))}
      <div id="biliScroll"><div class="biliBody">
        ${video || list ? sourceBox() : intro()}
        ${video ? details() : ''}
        <div id="biliStatus" role="status" aria-live="polite" hidden></div>
        ${destination()}
        <div id="biliCatalog">${list}</div>
        ${history()}
      </div></div>
    </div>`;
    $('#biliScroll').scrollTop = scroll;
    $('#biliSource').onsubmit = e => {
      e.preventDefault();
      if (!busy) run('lookup');
    };
    $('#biliLink').oninput = e => {
      link = e.target.value;
      $('[data-bili=clear]').hidden = !link;
    };
    if (video) {
      if ($('#biliPart')) $('#biliPart').onchange = e => {
        selectPart(+e.target.value);
        link = `https://www.bilibili.com/video/${video.bvid}/?p=${pageNo}`;
        message = {};
        mount();
      };
      $('#biliTitle').oninput = e => { title = e.target.value; updateTarget(); };
      $('#biliArtist').oninput = e => { artist = e.target.value; updateTarget(); };
    }
    $('.online .content').onclick = click;
    OnlineCatalog.bind($('#biliCatalog'), downloadList, mount);
    updateTarget();
    update();
  }

  async function updateTarget() {
    const seq = ++targetSeq;
    const name = video ? artist.trim() : '';
    try {
      const path = await call('target', {artist:name, title:title.trim(), format});
      if (seq !== targetSeq || !here()) return;
      const el = $('#biliTarget');
      el.textContent = el.title = path + (name ? '' : '  /  歌手  /  曲名.' + format);
    } catch (e) {
      if (seq === targetSeq && here()) $('#biliTarget').textContent = e.message;
    }
  }

  function update() {
    if (!here()) return;
    syncPlayback();
    for (const el of $$('.online :is(#biliSource,.biliEdit,.biliSave,.biliArtwork,.heading,.biliHistory) :is(button,input,select)')) {
      const key = el.dataset.bili;
      const allowSave = (key === 'audio' || el.id === 'biliTitle' || el.id === 'biliArtist') &&
        busy === 'listen' && !saveNext && !stopping;
      el.disabled = !!busy && !allowSave;
    }
    $('#biliCatalog').inert = !!busy;
    const el = $('#biliStatus');
    const text = message.error || message.phase || '';
    el.hidden = !text;
    if (!text) return;
    const pct = message.progress == null ? null : Math.round(message.progress * 100);
    const actions = busy ? button('cancel','x',stopping ? '正在取消' : '取消','') :
      message.file ? button('reveal','folder-open','查看文件','') : '';
    const state = busy ? 'active' : message.error ? 'failed' : 'done';
    // Don't replace the cancel button while the pointer is down.
    if (el.className !== state || !busy || el.dataset.stop !== String(stopping)) {
      el.className = state;
      el.dataset.stop = stopping;
      el.innerHTML = `${icon(busy?'audio-lines':message.error?'circle-alert':'circle-check')}
        <span></span>${actions}<i></i>`;
    }
    $('span',el).textContent = batch + text + (saveNext ? ' · 缓冲后自动下载' : '') +
      (busy && pct != null ? '  ' + pct + '%' : '') + (message.file ? ' · ' + message.file : '');
    $('i',el).style.transform = `scaleX(${(pct || 0) / 100})`;
  }

  function syncPlayback() {
    const btn = $('[data-bili=listen]');
    if (!btn) return;
    const pause = playingThis() && playRequested(state);
    const label = pause ? '暂停播放' : playingThis() ? '继续播放' : '在线播放';
    if (btn.textContent !== label) btn.innerHTML = icon(pause ? 'pause' : 'play', 17) + label;
  }

  function selectPart(n, entry) {
    pageNo = n;
    const part = video.parts[n - 1];
    title = (entry?.title || (video.parts.length > 1 && part.name) || video.title).slice(0,256);
    artist = (entry?.artist || video.artist || '未知歌手').slice(0,256);
  }

  function rememberVideo() {
    const url = `https://www.bilibili.com/video/${video.bvid}/?p=${pageNo}`;
    const i = recent.findIndex(r => r.link === url);
    if (i >= 0) recent.splice(i, 1);
    recent.unshift({link:url, title, artist});
    recent.length = Math.min(recent.length, 6);
  }

  async function job(action, params) {
    let r = await call(action, params);
    serial = r.serial;
    while (r.busy) {
      message = r;
      update();
      if (stopping) await call('cancel', {serial});
      await new Promise(resolve => setTimeout(resolve, 175));
      r = await call('status', {serial});
    }
    if (r.cancelled) stopping = true;
    if (r.error) throw Object.assign(Error(r.error), {limited:r.limited});
    return r;
  }

  function finish() {
    busy = batch = '';
    stopping = saveNext = false;
    serial = null;
    if (here()) update();
    else if (message.error || message.file) notify(message.error || message.phase);
  }

  async function run(action, entry) {
    if (busy) return;
    if (action === 'lookup' && !link.trim()) {
      $('#biliLink').focus();
      return;
    }
    if (action !== 'lookup') {
      if (!title.trim() || !artist.trim()) {
        $(!title.trim() ? '#biliTitle' : '#biliArtist').focus();
        return notify('请填写曲名和歌手');
      }
      rememberVideo();
    }
    busy = action;
    message = {phase:'正在准备'};
    update();
    try {
      message = await job(action, action === 'lookup' ? {link} : options());
      if (message.video) {
        video = message.video;
        link = `https://www.bilibili.com/video/${video.bvid}/?p=${video.page}`;
        selectPart(video.page, entry);
        rememberVideo();
        message = {};
        mount();
        if (here()) {
          $('#biliScroll').scrollTop = 0;
          if (canMove()) $('.biliDetails').animate(
            [{opacity:0, transform:'translateY(10px)'}, {opacity:1, transform:'none'}],
            {duration:270, easing:'cubic-bezier(.2,.8,.2,1)'},
          );
        }
      } else if (message.preview) {
        video.preview = message.preview;
        video.playingPage = pageNo;
        if (playingThis() && visual.buffered !== message.preview) loadTrackWave(message.preview);
        if (saveNext && !stopping) {
          saveNext = false;
          busy = 'audio';
          message = await job('audio', options());
        }
      }
      if (message.trackId) await refresh(view === 'library');
    } catch (e) {
      message = {error:e.message};
    } finally {
      finish();
    }
  }

  async function downloadList(rows) {
    if (busy || !rows.length) return;
    busy = 'batch';
    let saved = 0, failed = 0, blocked = '';
    video = null;
    link = '';
    mount();
    if (here()) $('#biliScroll').scrollTop = 0;
    try {
      for (const [i, row] of rows.entries()) {
        if (stopping) break;
        batch = `${i+1} / ${rows.length}　${row.title} · `;
        try {
          const r = await job('lookup', {link:row.link});
          if (stopping) break;
          const result = await job('audio', {token:r.video.token, page:r.video.page, title:row.title, artist:row.artist, format});
          if (result.file) {
            row.done = true;
            row.issue = '';
            saved++;
          }
        } catch (e) {
          row.issue = e.message;
          failed++;
          if (e.limited) { blocked = e.message; break; }
        }
      }
      if (saved) await refresh(view === 'library');
      const counts = `已下载 ${saved} 首${failed ? '，失败 ' + failed + ' 首' : ''}`;
      message = blocked ? {error:counts + ' · ' + blocked} : {phase:counts + (stopping ? ' · 已停止' : '')};
    } finally {
      finish();
      mount();
      if (!here()) notify(message.phase || message.error);
    }
  }

  async function click(e) {
    const btn = e.target.closest('[data-bili]');
    if (!btn) return;
    const action = btn.dataset.bili;
    try {
      if (action === 'cancel') {
        stopping = true;
        saveNext = false;
        update();
        if (serial) await call('cancel', {serial});
      } else if (action === 'audio' && busy === 'listen') {
        if (!title.trim() || !artist.trim()) return notify('请填写曲名和歌手');
        saveNext = true;
        update();
      } else if (busy) return;
      else if (action === 'folder') {
        await call('folder');
        updateTarget();
      } else if (action === 'import') {
        const rows = await call('catalog');
        if (rows.length) {
          if (!OnlineCatalog.importRows(rows)) return notify('这些曲目已在清单中');
          mount();
          if (here()) $('#biliCatalog').scrollIntoView({block:'nearest'});
        }
      } else if (action === 'recent') {
        const entry = recent[+btn.dataset.pos];
        link = $('#biliLink').value = entry.link;
        run('lookup', entry);
      } else if (action === 'm4a' || action === 'mp3') {
        format = action;
        $$('.biliFormat button').forEach(b => b.setAttribute('aria-pressed', b.dataset.bili === format));
        updateTarget();
      } else if (action === 'clear') {
        link = $('#biliLink').value = '';
        btn.hidden = true;
        $('#biliLink').focus();
      } else if (action === 'reveal') await call(action);
      else if (action === 'listen' && playingThis()) {
        await control('toggle');
      } else run(action);
    } catch (err) {
      notify(err.message);
    }
  }
  return {mount, syncPlayback};
})();
