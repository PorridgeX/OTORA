'use strict';

const OnlineCatalog = (() => {
  const size = 12;
  let rows = [], page = 0, busy = false;
  const picked = new Set();
  const available = row => row.link && !row.error && !row.done;
  const selected = () => rows.filter(row => available(row) && picked.has(row));
  const pages = () => Math.ceil(rows.length / size);

  function importRows(items) {
    const key = row => JSON.stringify([row.title, row.artist, row.link]);
    const seen = new Set(rows.map(key));
    const start = rows.length;
    for (const row of items) {
      const id = key(row);
      if (seen.has(id)) continue;
      seen.add(id);
      rows.push(row);
      if (available(row)) picked.add(row);
    }
    if (rows.length > start) page = Math.floor(start / size);
    return rows.length - start;
  }

  function entry(row, index) {
    const issue = row.error || row.issue || '';
    const state = row.done
      ? `<span class="ocSaved">${icon('check', 15)}已保存</span>`
      : row.error
        ? '链接无效'
        : row.issue
          ? `<button type="button" class="action line" data-retry="${index}" aria-label="重试下载 ${esc(row.title)}">${icon('refresh-cw', 14)}重试</button>`
          : '待下载';
    const source = row.link.replace(/^https:\/\/(?:www\.)?(?:bilibili\.com\/video\/|b23\.tv\/|bilibili\.tv\/)/, '')
      .replace(/\/?\?p=\d+$/, '');
    const part = Number(row.link.match(/\?p=(\d+)$/)?.[1]);
    return `<div class="ocLine">
      <label class="ocTrack">
        <input type="checkbox" data-row="${index}" aria-label="选择 ${esc(row.title)} · ${esc(row.artist)}"
          ${available(row) ? (picked.has(row) ? 'checked' : '') : 'disabled'}>
        <strong title="${esc(row.title)}">${esc(row.title)}</strong>
        <span title="${esc(row.artist)}">${part > 1 ? `<b class="ocPart">P${part} · </b>` : ''}${esc(row.artist)}</span>
        <small title="${esc(row.link)}">${part > 1 ? `P${part} · ` : ''}${esc(source || '—')}</small>
        ${issue ? `<small class="ocIssue">${icon('circle-alert', 14)}${esc(issue)}</small>` : ''}
      </label>
      <div class="ocState">${state}</div>
    </div>`;
  }

  function html() {
    if (!rows.length) return '';
    const start = page * size;
    const saved = rows.filter(row => row.done).length;
    const invalid = rows.filter(row => row.error).length;
    const failed = rows.filter(row => row.issue && !row.done).length;
    const totals = [`${rows.length} 首`, saved && `已保存 ${saved}`, failed && `待重试 ${failed}`, invalid && `无效 ${invalid}`];
    return `<section class="ocList" aria-label="拾音清单">
      <div class="ocTools">
        <div class="ocIntro"><h2>拾音清单</h2><span>${totals.filter(Boolean).join(' · ')}</span></div>
        <button type="button" class="action ocClear" title="清空清单，保留已下载的文件">${icon('trash-2', 16)}清空</button>
        <button type="button" class="action primary cut ocSave">${icon('download', 16)}下载选中<span></span></button>
      </div>
      <div class="ocLine ocHead">
        <label class="ocTrack" title="选择所有页中尚未下载的有效曲目">
          <input type="checkbox" class="ocAll" aria-label="全选所有页可下载的曲目">
          <strong>曲名</strong><span>投稿人</span><small>视频</small>
        </label>
        <div class="ocState">状态</div>
      </div>
      ${rows.slice(start, start + size).map((row, i) => entry(row, start + i)).join('')}
      ${pages() > 1 ? `<div class="ocPages">
        <span>${start + 1} – ${Math.min(rows.length, start + size)} / ${rows.length} 首</span>
        <button type="button" class="ib" aria-label="上一页" data-page="-1" ${page ? '' : 'disabled'}>${icon('chevron-left', 17)}</button>
        <input type="number" min="1" max="${pages()}" value="${page + 1}" aria-label="跳转页码"> / ${pages()}
        <button type="button" class="ib" aria-label="下一页" data-page="1" ${page + 1 >= pages() ? 'disabled' : ''}>${icon('chevron-right', 17)}</button>
      </div>` : ''}
    </section>`;
  }

  function bind(root, run, onClear) {
    const list = $('.ocList', root);
    if (!list) return;
    const all = $('.ocAll', list), save = $('.ocSave', list);
    const count = rows.filter(available).length;
    function sync() {
      const n = selected().length;
      all.checked = !!count && n === count;
      all.indeterminate = !!n && n < count;
      all.disabled = !count;
      // The host can remount the list before run() returns. It owns inert.
      save.disabled = !n;
      $('span', save).textContent = n;
    }
    function refresh() {
      root.innerHTML = html();
      bind(root, run, onClear);
    }
    function jump(target) {
      const next = clamp(Math.trunc(target), 0, pages() - 1);
      if (next === page) return;
      page = next;
      refresh();
      $('.ocTools', root).scrollIntoView({block: 'nearest'});
    }
    async function start(items) {
      if (busy || !items.length) return;
      busy = true;
      save.disabled = true;
      try {
        await run(items);
      } catch (e) {
        notify(e.message || '下载失败，请稍后重试。');
      } finally {
        busy = false;
        for (const row of items) if (row.done) picked.delete(row);
        if (root.isConnected) refresh();
      }
    }
    all.onchange = () => {
      for (const row of rows) {
        if (available(row) && all.checked) picked.add(row);
        else picked.delete(row);
      }
      for (const box of $$('[data-row]:enabled', list)) box.checked = all.checked;
      sync();
    };
    for (const box of $$('[data-row]', list)) box.onchange = () => {
      const row = rows[box.dataset.row];
      if (box.checked) picked.add(row);
      else picked.delete(row);
      sync();
    };
    $('.ocClear', list).onclick = () => {
      rows = [];
      page = 0;
      picked.clear();
      if (onClear) onClear();
      else refresh();
    };
    save.onclick = () => start(selected());
    for (const button of $$('[data-retry]', list)) button.onclick = () => start([rows[button.dataset.retry]]);
    for (const button of $$('[data-page]', list)) button.onclick = () => jump(page + Number(button.dataset.page));
    const input = $('.ocPages input', list);
    if (input) {
      input.onchange = () => {
        if (input.value && input.validity.valid) jump(input.valueAsNumber - 1);
        else input.value = page + 1;
      };
      input.onkeydown = e => {
        if (e.key === 'Enter') input.blur();
      };
    }
    sync();
  }
  return {importRows, html, bind};
})();
