(function () {
  const LOADING = 'loading';
  const READY = 'ready';
  const ERROR = 'error';

  const EMPTY_TEXT = 'no usage data in range';
  const inFlight = new Set();

  function start() { return { status: LOADING, detail: '' }; }

  function loaded() { return { status: READY, detail: '' }; }

  function failed(detail) {
    const text = detail === undefined || detail === null ? '' : String(detail).trim();
    return { status: ERROR, detail: text || 'request failed' };
  }

  // What the summary block renders, from the STATE first and the shape
  // second: loading → placeholder; ready + no shape → empty state; ready +
  // shape → stat block; error → status plus detail; error + shape → stat
  // block AND the error (a failed refetch leaves stale numbers on screen).
  // `hasData` is what the panels rendered: the shape says WHETHER there is
  // data, the state says WHICH other state applies when there is not.
  function summary(state, hasData) {
    if (state && state.status === ERROR) {
      const detail = state.detail;
      return hasData
        ? { kind: 'data', text: '', detail: detail, error: true }
        : { kind: 'error', text: 'error', detail: detail, error: true };
    }
    if (hasData) return { kind: 'data', text: '', detail: '', error: false };
    if (state && state.status === LOADING) {
      return { kind: 'loading', text: 'loading…', detail: '', error: false };
    }
    return { kind: 'empty', text: EMPTY_TEXT, detail: '', error: false };
  }

  // GET url → the parsed payload, or throw naming the status;
  // onParse receives the JSON.parse milliseconds. A 500 may be text/plain,
  // so `detail` is read defensively and the status stands alone without it.
  function getJson(url, init, fetchImpl, onParse) {
    const opts = Object.assign({ credentials: 'same-origin' }, init || {});
    return (fetchImpl || fetch)(url, opts).then(r => {
      if (r.ok) {
        return r.text().then(text => {
          const t0 = performance.now();
          const body = JSON.parse(text);
          if (onParse) onParse(performance.now() - t0);
          return body;
        });
      }
      return r.json().then(
        body => {
          const detail = body && typeof body.detail === 'string' ? body.detail : '';
          throw new Error('HTTP ' + r.status + (detail ? ': ' + detail : ''));
        },
        () => { throw new Error('HTTP ' + r.status); },
      );
    });
  }

  // getJson, tracked so panel requests wait for it.
  function load(url, init, fetchImpl, onParse) {
    const request = getJson(url, init, fetchImpl, onParse);
    inFlight.add(request);
    const drop = () => { inFlight.delete(request); };
    request.then(drop, drop);
    return request;
  }

  // Run request once no load is in flight; returns a cancel.
  // Waits a microtask: React runs a child's effects before its parent's, so
  // a panel effect precedes the dashboard effect of its commit.
  function whenSettled(request) {
    let cancelled = false;
    const wait = () => {
      if (cancelled) return;
      if (!inFlight.size) request();
      else Promise.allSettled(Array.from(inFlight)).then(wait);
    };
    Promise.resolve().then(wait);
    return () => { cancelled = true; };
  }

  // apply(answer) or fail(error) for a promise, unless the returned cleanup
  // ran first: a superseded selection changes nothing.
  function ifCurrent(promise, apply, fail) {
    let current = true;
    promise.then(body => { if (current) apply(body); })
      .catch(err => { if (current) fail(err); });
    return () => { current = false; };
  }

  // Draw url's answer through apply; returns the effect's cleanup. `shown`
  // is the panel's ref naming the url it draws: a failure clears another
  // url's drawing (apply({})) and keeps this url's.
  function loadPanel(shown, url, apply, get) {
    let stop = () => {};
    const cancel = whenSettled(() => {
      stop = ifCurrent((get || getJson)(url), body => {
        const was = shown.current;
        shown.current = url;
        try { apply(body); } catch (err) { shown.current = was; throw err; }
      }, err => {
        console.error('%s failed', url, err);
        if (shown.current !== url) { shown.current = null; apply({}); }
      });
    });
    return () => { cancel(); stop(); };
  }

  window.dashboardFetch = {
    LOADING: LOADING, READY: READY, ERROR: ERROR,
    EMPTY_TEXT: EMPTY_TEXT,
    start: start, loaded: loaded, failed: failed,
    summary: summary, load: load, getJson: getJson,
    whenSettled: whenSettled, ifCurrent: ifCurrent, loadPanel: loadPanel,
  };
})();
