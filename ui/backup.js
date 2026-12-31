'use strict';

const backupGroups = {
  library: ['曲库与听歌记录', '曲库目录、歌单、红心、统计、队列、已匹配的歌词和手动校正'],
  settings: ['偏好设置', '界面、播放、迷你条和在线音乐保存目录'],
  translations: ['歌词译文', '包括已付费生成的译文'],
  cache: ['分析与图片缓存', '自动对齐结果、封面和波形等可重新生成的数据'],
  models: ['离线模型', '歌词识别、翻译等已下载的模型'],
  music: ['本地音乐文件', '音频和随附歌词，选择此项会一并选中曲库'],
};

function backupSize(bytes) {
  if (!bytes) return '0 B';
  const rank = Math.min(4, Math.floor(Math.log2(bytes) / 10));
  return +(bytes / (1024 ** rank)).toFixed(1) + ' ' + ['B', 'KB', 'MB', 'GB', 'TB'][rank];
}

// A native operation can outlive its modal. Reopening it joins the same job.
let reopenBackup;
actions.backup = () => {
  if (reopenBackup) return reopenBackup();
  let form, fields, footer, alert, info, source, mode, selected, destination, result;
  let screen = menu, mappings = new Map();
  const visible = () => form?.isConnected && !$('#mask').hidden;
  const restart = '请从系统托盘完全退出 OTORA，再重新打开。';
  const privacy = '备份未加密，不含 API 密钥。请妥善保存，只恢复来自可信来源的 .otora 文件。';
  const pathText = path => `<strong class="backupPath">${esc(path)}</strong>`;
  const button = (id, title, type = 'line') =>
    `<button type="button" id="${id}" class="action ${type}">${esc(title)}</button>`;

  function open() {
    modal('数据备份与迁移', '', '', null, 'backupDialog');
    form = $('#form');
    fields = $('#fields');
    form.insertAdjacentHTML('beforeend',
      '<div id="backupError" role="alert" hidden></div><div class="formEnd"></div>');
    footer = $('.formEnd', form);
    alert = $('#backupError', form);
    screen();
  }
  function page(title, body, back, submit, next, backLabel = '返回') {
    $('#modalTitle').textContent = title;
    fields.innerHTML = body;
    fields.scrollTop = 0;
    alert.hidden = true;
    footer.hidden = !back && !next;
    footer.innerHTML = (back ? button('backupBack', backLabel) : '') +
      (next ? button('backupSubmit', submit, 'solid cut') : '');
    if (back) $('#backupBack', form).onclick = back;
    if (next) $('#backupSubmit', form).onclick = next;
  }
  function showPage(fn) {
    screen = fn;
    screen();
  }
  async function request(action, label, params = {}, accept = null) {
    if (reopenBackup) return;
    const previous = screen, scroll = fields?.scrollTop || 0;
    const job = reopenBackup = () => open();
    let timer;
    const poll = async () => {
      if (reopenBackup !== job) return;
      try {
        const status = await api('backup', {action:'progress'});
        if (reopenBackup !== job) return;
        if (visible() && status) {
          $('#backupMessage', form).textContent = status.label || label;
          if (Number.isFinite(status.progress)) $('progress', form).value = clamp(status.progress);
        }
        timer = setTimeout(poll, 450);
      } catch { /* The final operation delivers any actionable error. */ }
    };
    screen = () => page('数据备份与迁移',
      `<strong id="backupMessage" role="status">${esc(label)}</strong><progress max="1"></progress>
       <p>可以关闭此窗口，操作期间请勿退出播放器。</p>`);
    if (!visible()) open();
    else screen();
    const long = ['export', 'restore', 'relocate', 'rollback'].includes(action);
    if (long) timer = setTimeout(poll, 400);
    let value, error;
    try {
      value = await api('backup', {action, ...params});
    } catch (e) {
      error = e.message || '操作失败，请重试。';
    } finally {
      clearTimeout(timer);
      reopenBackup = null;
    }
    screen = previous;
    if (!error && value != null) accept?.(value);
    if (!visible()) {
      if (!error && value && long) notify(value.restart ? '操作已就绪。' + restart : '备份已保存', 5800);
      return;
    }
    screen();
    if (screen === previous) fields.scrollTop = scroll;
    if (error) {
      alert.textContent = error;
      alert.hidden = false;
    }
  }

  function refresh() {
    request('info', '正在统计本机数据…', {}, data => {
      info = data;
      screen = menu;
    });
  }
  function menu() {
    const settings = () => {
      preferences();
      $('#pref-general [data-act=backup]').focus();
    };
    if (!info) return page('数据备份与迁移', '', settings, '重新读取', refresh);
    if (info.pending) return page('等待重启',
      (info.notice ? `<div class="backupNotice" role="alert">${esc(info.notice)}</div>` : '') +
      `<p>有一项恢复或迁移将在下次启动时应用。${restart}</p><p>撤销后将继续使用当前数据。</p>`,
      settings, '撤销待应用的操作', () => review('cancel'), '返回常规设置');
    const row = (id, glyph, name, detail) =>
      `<button type="button" id="${id}" class="backupAction">${icon(glyph, 20)}
        <span><strong>${name}</strong><small>${detail}</small></span>${icon('chevron-right', 16)}</button>`;
    page('数据备份与迁移',
      row('backupCreate', 'save', '创建本地备份', '选择要保留的数据，保存到本机或移动硬盘') +
      row('backupRestore', 'import', '从备份恢复', '换电脑或重装系统后，按需恢复各项数据') +
      row('backupMove', 'folder-search', '重新定位音乐', '歌曲移到了其他目录或盘符？重新关联原有记录') +
      (info.rollback ? row('backupRollback', 'history', '还原上次操作', '恢复到上一次替换或迁移前的状态') : '') +
      `<p>${privacy}</p>`, settings, '', null, '返回常规设置');
    $('#backupCreate').onclick = () => showPage(edit('export', info));
    $('#backupRestore').onclick = () => request('inspect', '正在读取备份…', {}, data => {
      screen = edit('restore', data);
    });
    $('#backupMove').onclick = () => showPage(edit('relocate', info));
    if (info.rollback) $('#backupRollback').onclick = () => review('rollback');
  }
  function edit(action, data) {
    mode = action;
    source = data;
    mappings = new Map();
    destination = '';
    selected = new Set(['library','settings','translations'].filter(k => data.groups.includes(k)));
    return editor;
  }
  function editor() {
    const moving = mode === 'relocate', restoring = mode === 'restore';
    const title = moving ? '重新定位音乐' : restoring ? '从备份恢复' : '创建本地备份';
    const file = restoring ? `${pathText(source.name)}
      <p>${esc(source.date.slice(0, 16).replace('T', ' '))}　·　OTORA ${esc(source.version)}</p>` : '';
    const stats = source.groups.includes('library') ?
      `<p>曲库共 ${source.count} 首${source.missing ? `，其中 ${source.missing} 首缺少本地文件` : ''}</p>` : '';
    const choices = Object.entries(backupGroups).filter(([key]) => source.groups.includes(key));
    const list = choices.map(([key, [name, note]]) =>
      `<label class="backupChoice"><input type="checkbox" value="${key}">
        <span><strong>${name}</strong><small>${note}</small></span>
        <b>${backupSize(source.sizes[key])}</b></label>`).join('');
    page(title, file + stats + (moving ? '' :
      `<div class="backupTotal"><strong id="backupTotal"></strong>${button('backupAll', '全选')}</div>
       ${list}`) + '<section id="backupFolders"></section>' +
      (moving ? '' : `<p>${restoring ? '恢复会覆盖本机所选分组，下一步可核对内容。' : privacy}</p>`),
      () => showPage(menu), mode === 'export' ? '选择保存位置' : '下一步',
      () => mode === 'export' ? run() : review(mode));
    if (!moving) {
      $('#backupAll').onclick = () => {
        selected = new Set(selected.size === choices.length ? [] : choices.map(([key]) => key));
        sync(true);
      };
      for (const el of $$('.backupChoice input', fields)) {
        el.onchange = () => {
          if (el.checked) selected.add(el.value);
          else selected.delete(el.value);
          sync(el.value === 'music');
        };
      }
    }
    function sync(reveal = false) {
      if (!moving) {
        if (selected.has('music')) selected.add('library');
        for (const el of $$('.backupChoice input', fields)) {
          el.checked = selected.has(el.value);
          el.disabled = el.value === 'library' && selected.has('music');
        }
        $('#backupAll').textContent = selected.size === choices.length ? '取消全选' : '全选';
        const bytes = [...selected].reduce((sum, k) => sum + (source.sizes[k] || 0), 0);
        $('#backupTotal').textContent = '已选 ' + selected.size + ' 项　·　' + backupSize(bytes);
      }
      const unpack = restoring && selected.has('music');
      $('#backupSubmit').disabled = moving ? !mappings.size : !selected.size || (unpack && !destination);
      const box = $('#backupFolders');
      box.replaceChildren();
      if (unpack) {
        box.innerHTML = `<div class="subhead">音乐保存位置</div>
          <p>请选择 OTORA 数据目录之外的位置。将创建独立子目录，解压音频和歌词并自动关联曲库。</p>
          ${pathText(destination)}${button('backupDestination', destination ? '更换位置' : '选择文件夹')}`;
        $('#backupDestination').onclick = () => request('folder', '请选择音乐保存位置', {}, path => destination = path);
        if (reveal) box.scrollIntoView({block:'nearest'});
      } else if (mode === 'export' && selected.has('library') && !selected.has('music')) {
        box.innerHTML = '<p>当前只记录歌曲路径。若新设备上没有原文件，请勾选「本地音乐文件」。</p>';
      } else if (moving || (restoring && selected.has('library') && source.roots.length)) {
        box.innerHTML = (restoring && !source.groups.includes('music') ? '<p>此备份不含音频，请先将歌曲复制到本机。</p>' : '') +
          `<div class="subhead">${moving ? '选择移动后的目录' : '音乐路径变了？可重新指定目录'}</div>
          <p>${source.roots.length ? '选择与原目录层级相同的新目录。未指定的路径保持不变，原文件不会移动。' : '当前曲库没有可重新定位的目录。'}</p>` +
          source.roots.map(path => `<div class="backupMapping"><span>${pathText(path)}
            ${mappings.has(path) ? `<small>新位置　${esc(mappings.get(path))}</small>` : ''}</span>
            <button type="button" class="action line">${mappings.has(path) ? '更改' : '选择目录'}</button>
            ${mappings.has(path) ? `<button type="button" class="ib" aria-label="清除新目录">${icon('x',15)}</button>` : ''}</div>`).join('');
        $$('.backupMapping', box).forEach((row, i) => {
          const from = source.roots[i];
          $('button', row).onclick = () => request('folder', '请选择移动后的目录', {}, to => {
            if (from === to) mappings.delete(from);
            else mappings.set(from, to);
          });
          const clear = $('.ib', row);
          if (clear) clear.onclick = () => { mappings.delete(from); sync(); };
        });
      }
    }
    sync();
  }
  function payload() {
    if (mode === 'rollback' || mode === 'cancel') return {confirmed:true};
    if (mode === 'export') return {groups:[...selected]};
    const params = {confirmed:true};
    if (mode === 'restore') {
      params.groups = [...selected];
      if (selected.has('music')) return {...params, destination};
      if (!selected.has('library')) return params;
    }
    params.mappings = Array.from(mappings, ([from, to]) => ({from, to}));
    return params;
  }
  function review(action) {
    mode = action;
    showPage(confirmChanges);
  }
  function confirmChanges() {
    if (mode === 'cancel') return page('撤销待应用的操作',
      '<p>将取消下次启动时的变更，保留当前数据。已解压到音乐目录的文件会保留。</p>',
      () => showPage(menu), '确认撤销', run);
    const restore = mode === 'restore', rollback = mode === 'rollback';
    const params = payload();
    const title = rollback ? '还原上次操作' : restore ? '核对恢复内容' : '核对音乐目录';
    const details = rollback ? '<p>使用上次操作前的副本，覆盖当时被替换的项目。这些项目后来的变动会丢失。已解压的歌曲将保留。</p>'
      : restore ? `${pathText(source.name)}<p>下列分组将整体覆盖本机数据，其他分组保持不变。</p>
        <strong>${params.groups.filter(key => key !== 'music').map(key => backupGroups[key][0]).join('、')}</strong>`
      : '<p>只更新曲库中的路径，不会移动或删除原文件。</p>';
    const paths = params.destination ? `<p>音乐将在以下位置解压到新子目录，原文件不受影响。</p>${pathText(params.destination)}`
      : (params.mappings || []).map(({from,to}) => `<p>${esc(from)} → ${esc(to)}</p>`).join('');
    page(title, details + paths + `<div class="backupNotice">下次启动时生效。${restart}
      ${rollback ? '' : '应用前会在用户数据目录保留原数据副本。'}</div>`,
      () => showPage(rollback ? menu : editor),
      rollback ? '确认还原' : restore ? '确认覆盖并恢复' : '确认更新目录', run, rollback ? '返回' : '返回修改');
  }
  function run() {
    request(mode, mode === 'export' ? '请选择备份保存位置' : '正在准备数据…', payload(), data => {
      result = data;
      info.pending = !!data.restart;
      info.notice = null;
      screen = done;
    });
  }
  function done() {
    const title = mode === 'cancel' ? '已撤销' : result.restart ? '已准备就绪' : '备份已保存';
    const note = result.restart ? restart + '如需撤销，请在重启前返回「数据备份与迁移」。'
      : mode === 'cancel' ? '下次启动将继续使用当前数据。' : '请妥善保存备份文件。';
    page(title, (result.path ? pathText(result.path) : '') +
      (result.missing ? `<p>仍有 ${result.missing} 首歌曲找不到文件，请检查原音乐目录。</p>` : '') +
      `<p>${note}</p>`, () => showPage(menu), '完成', () => hide('#mask'));
  }
  refresh();
};
