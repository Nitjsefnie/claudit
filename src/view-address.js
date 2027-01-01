// The view as the address holds it: /?page=sessions&range=7d&project=widgets.
(function (global) {
  const PAGES = ['dashboard', 'sessions', 'cache', 'session'];
  const LAST_RANGE = 'claudit.range', BEFORE_SIGN_IN = 'claudit.signin.view';

  // Some browsers refuse storage.
  function stored(use) {
    try { return use(global); } catch { return null; }
  }

  function read(search = global.location.search) {
    const held = stored(w => {
      const view = w.sessionStorage.getItem(BEFORE_SIGN_IN);
      w.sessionStorage.removeItem(BEFORE_SIGN_IN);
      return view;
    });
    const query = new URLSearchParams(search || held || '');
    const known = (value, all, otherwise) => all.includes(value) ? value : otherwise;
    const range = query.get('range'), chosen = global.viewRange.ends(range), presets = Object.keys(global.viewRange.LABELS);
    return {
      page: known(query.get('page'), PAGES, 'dashboard'),
      range: chosen ? global.viewRange.between(...chosen) : known(range, presets, known(stored(w => w.localStorage.getItem(LAST_RANGE)), presets, '7d')),
      project: query.get('project') || '',
      session: query.get('session') || '',
    };
  }

  function search({ page, range, project, session }) {
    const query = new URLSearchParams();
    if (page !== 'dashboard') query.set('page', page);
    query.set('range', range);
    if (project) query.set('project', project);
    if (page === 'session' && session) query.set('session', session);
    return '?' + query;
  }

  // Each change is a step the Back button returns from.
  function useView() {
    const [view, setView] = React.useState(() => read());
    const latest = React.useRef(view);
    const show = next => { latest.current = next; setView(next); };
    React.useEffect(() => {
      const onPop = () => {
        const next = read();
        // Other pages' addresses leave out the open transcript.
        show(next.page === 'session' ? next : { ...next, session: latest.current.session });
      };
      global.addEventListener('popstate', onPop);
      return () => global.removeEventListener('popstate', onPop);
    }, []);
    const go = change => {
      const next = { ...latest.current, ...change };
      if (global.viewRange.LABELS[change.range]) stored(w => w.localStorage.setItem(LAST_RANGE, change.range));
      if (search(next) !== search(latest.current)) global.history.pushState(null, '', search(next));
      show(next);
    };
    return [view, go];
  }

  // Corrects an address that asked for what is not shown.
  function useShown(view) {
    const address = search(view);
    React.useEffect(() => {
      if (address !== global.location.search) global.history.replaceState(null, '', address);
    }, [address]);
  }

  global.viewAddress = { read, search, useView, useShown };
})(window);
