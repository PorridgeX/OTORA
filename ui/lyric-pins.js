'use strict';

// A synchronous lookup on song changes. Pin writes are optimistic and
// serialized per identity so rapid menu changes cannot overwrite newer ones.
const LyricPins = (() => {
  const pins = {track:new Map(), album:new Map(), artist:new Map()};
  const pending = new Map();
  const allowed = style => style === 'classic' || style === 'ambient' ||
    (style === 'liquid' && cfg.labLiquid) || (style === 'pulse' && cfg.labPulse);

  function identity(kind, item) {
    if (kind === 'track') {
      const id = item?.id ?? item;
      return Number.isSafeInteger(id) && id > 0 ? String(id) : '';
    }
    if (kind === 'album') return typeof item === 'string' ? item : item?.releaseKey || item?.albumKey || '';
    if (kind !== 'artist' || typeof item !== 'string') return '';
    // Match the library's SQLite NOCASE collation, including non-Latin credits.
    return item.replace(/[A-Z]/g, c => c.toLowerCase());
  }
  function load(data) {
    pending.clear();
    for (const [kind, map] of Object.entries(pins)) {
      map.clear();
      for (const [key, style] of Object.entries(data?.[kind] || {})) {
        // Keep dormant pins so enabling a lab mode can take effect without a reload.
        if (['classic','ambient','liquid','pulse'].includes(style)) {
          map.set(kind === 'artist' ? identity(kind, key) : key, style);
        }
      }
    }
  }
  function get(kind, item) {
    const key = identity(kind, item);
    const style = key && pins[kind].get(key);
    return allowed(style) ? style : '';
  }
  function pinned(track) {
    if (track && !track.online) {
      const fixed = get('track', track) || get('album', track);
      if (fixed) return fixed;
      // For multiple pinned collaborators honour the order on the track.
      for (const name of track.artistNames?.length ? track.artistNames : [track.artist]) {
        const style = get('artist', name);
        if (style) return style;
      }
    }
    return '';
  }
  function resolve(track, fallback) {
    return pinned(track) || (allowed(fallback) ? fallback : 'ambient');
  }
  function apply(kind, key, style) {
    if (style) pins[kind].set(key, style);
    else pins[kind].delete(key);
    document.dispatchEvent(new CustomEvent('lyricpinschange', {detail:{kind, key, style}}));
  }
  async function set(kind, item, style) {
    const key = identity(kind, item);
    if (!key || (style !== '' && !allowed(style))) return false;
    const token = kind + ':' + key;
    const current = pins[kind].get(key) || '';
    const job = pending.get(token) || {saved:current, tail:Promise.resolve(true)};
    if (style === current) return job.tail;
    pending.set(token, job);
    const task = job.tail = job.tail.then(async () => {
      try {
        await api('lyricPin', {kind, key, style});
        job.saved = style;
        return true;
      } catch {
        // api() reports the error. Only roll back the latest visible choice.
        return false;
      } finally {
        if (job.tail === task && pending.get(token) === job) {
          pending.delete(token);
          if (job.saved !== style) apply(kind, key, job.saved);
        }
      }
    });
    apply(kind, key, style);
    return task;
  }
  return {load, get, resolve, pinned, set, allowed};
})();
