(function () {
  // Before the app is on screen, an error takes the loading line's place.
  window.addEventListener('error', (event) => {
    const root = document.getElementById('root');
    if (!root.querySelector('.app-root')) root.textContent = `The page could not start: ${event.message}`;
  });

  // Compiled scripts outlive the visit, under addresses that change with the source, Babel and
  // this file. Cache Storage is missing where the page is served over plain http.
  const own = window.document?.currentScript, {babel, integrity} = own?.dataset || {};
  const store = window.caches ? window.caches.open('claudit-compiled').catch(() => null) : Promise.resolve(null);
  const keyOf = (entry) => {
    if (entry.src && !entry.src.includes('?v=')) return null;
    return `${entry.src || `/?inline=${encodeURIComponent(entry.innerHTML)}`}&by=${encodeURIComponent(`${babel} ${own?.src}`)}`;
  };
  const raise = (error) => setTimeout(() => { throw error; }, 0);

  let compiler = null;
  function needCompiler() {
    compiler ||= window.Babel ? Promise.resolve() : new Promise((resolve, reject) => {
      const script = document.createElement('script');
      Object.assign(script, {src: babel, integrity, crossOrigin: 'anonymous', onload: resolve,
        onerror: () => reject(new Error('Could not load ' + babel))});
      document.head.appendChild(script);
    }).then(() => window.Babel.disableScriptTags());
    return compiler;
  }
  if (window.Babel) window.Babel.disableScriptTags();
  // A first visit needs Babel in any case: start it before the page is read to its end.
  store.then(cache => cache && cache.keys()).then(keys => keys && keys.length || needCompiler()).catch(() => {});

  window.addEventListener('DOMContentLoaded', () => {
    const entries = Array.from(document.querySelectorAll('script[type="text/babel"]'));
    let next = 0;
    let scheduled = false;
    let inlineCount = 0;
    // A message task, unlike a nested setTimeout, is never clamped to 4 ms.
    const channel = new MessageChannel();

    function schedule() {
      if (scheduled) return;
      scheduled = true;
      channel.port2.postMessage(null);
    }

    function compile(entry) {
      const code = window.Babel.transform(entry.content, {
        presets: ['react'], plugins: [], filename: entry.url,
        sourceFileName: entry.url, sourceMaps: 'inline',
      }).code;
      // A source that could not be read is empty, and is asked for again next time.
      if (entry.key && entry.content) store.then(cache => cache && cache.put(entry.key, new Response(code))).catch(() => {});
      return code;
    }

    async function dropOld() {
      const cache = await store, wanted = new Set(entries.map(entry => entry.key && new URL(entry.key, location.href).href));
      for (const request of cache ? await cache.keys() : []) if (!wanted.has(request.url)) await cache.delete(request);
    }

    channel.port1.onmessage = () => {
      scheduled = false;
      while (next < entries.length && entries[next].error) next++;
      if (next === entries.length) { dropOld().catch(() => {}); return; }
      if (!entries[next].loaded) return;
      const entry = entries[next++];
      const script = document.createElement('script');
      // Strict as under Babel's default env preset; on line 1 so line numbers do not move.
      script.text = '"use strict";' + (entry.code ?? compile(entry));
      script.nonce = entry.nonce;
      document.head.appendChild(script);
      schedule();
    };

    async function load(entry) {
      const cache = await store, kept = cache && entry.key && await cache.match(entry.key);
      if (kept) { entry.code = await kept.text(); return; }
      needCompiler().catch(() => {});
      if (entry.src) {
        // As Babel's own XHR runner: status 0 is a success, a failed read an empty script.
        const response = await fetch(entry.url, {mode: 'same-origin'}).catch(() => null);
        if (response && response.status !== 0 && response.status !== 200) {
          entry.error = true;
          raise(new Error('Could not load ' + entry.url));
          return;
        }
        entry.content = response ? await response.text().catch(() => '') : '';
      } else entry.content = entry.innerHTML;
      await needCompiler();
    }

    for (const entry of entries) {
      if (!entry.src) inlineCount++;
      entry.url = entry.src || 'Inline Babel script' + (inlineCount > 1 ? ` (${inlineCount})` : '');
      entry.key = keyOf(entry);
      load(entry).then(() => { entry.loaded = !entry.error; schedule(); }, error => { if (next < entries.length) raise(error); next = entries.length; });
    }
  });
})();
