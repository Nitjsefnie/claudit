// The ranges of the page: presets, the two named by the calendar, and `<from>..<to>` between two instants.
(function (global) {
  const DAY = 86_400_000;
  const LABELS = { '1d': '24h', '7d': '7d', '30d': '30d', '90d': '90d', '365d': '1y', all: 'all', today: 'today', week: 'this week' };

  const between = (from, to) => `${new Date(from).toISOString()}..${to ? new Date(to).toISOString() : ''}`;

  // [from, to] of a range between two instants, `to` null while it runs on; null for every other.
  function ends(range) {
    const [from, to, more] = String(range).split('..').map(text => text ? Date.parse(text) : null);
    return to === undefined || more !== undefined || from === null || isNaN(from) || isNaN(to) || (to !== null && to <= from) ? null : [from, to];
  }

  // What the server is asked: it does not know the page's calendar.
  function asked(range) {
    if (range !== 'today' && range !== 'week') return range;
    const now = global.wall(Date.now()), today = now - now % DAY;
    return between(global.fromWall(range === 'today' ? today : today - (new Date(today).getUTCDay() + 6) % 7 * DAY));
  }

  function label(range) {
    if (LABELS[range]) return LABELS[range];
    const [from, to] = ends(range);
    return to ? global.fmtDateRange(from, to, { full: true }) : `since ${global.fmtDate(from, { full: true })}`;
  }

  // A chart's own span, cut at the two instants asked for.
  function clip({ start, end }, range) {
    const [from, to] = ends(range) || [];
    return { start: Math.max(start, from ?? start), end: Math.min(end, to ?? end) };
  }

  // Dragging with the mouse over a plot that names its times asks for the buckets passed over.
  function onDrag(root, choose) {
    let held = null;
    const put = e => {
      const { box, mark, x } = held, at = Math.min(box.right, Math.max(box.left, e.clientX));
      mark.style.cssText = `position:fixed;z-index:6;pointer-events:none;background:var(--accent);opacity:.25;top:${box.top}px;height:${box.height}px;left:${Math.min(x, at)}px;width:${Math.abs(at - x)}px`;
      return [Math.min(x, at), Math.max(x, at)];
    };
    const drop = () => { if (held) held.mark.remove(); held = null; };
    const down = e => {
      const plot = e.button === 0 && e.target.closest('svg')?.querySelector('[data-times]');
      const box = plot && plot.getBoundingClientRect();
      if (!box || e.clientX < box.left || e.clientX > box.right || e.clientY < box.top || e.clientY > box.bottom) return;
      e.preventDefault();
      held = { box, x: e.clientX, times: plot.getAttribute('data-times').split(' ').map(Number), mark: document.createElement('div') };
      document.body.append(held.mark);
    };
    const move = e => { if (held) put(e); };
    const up = e => {
      if (!held) return;
      const { box, times: [start, end, bin] } = held, [left, right] = put(e);
      drop();
      if (right - left < 5) return;
      const time = x => start + (x - box.left) / box.width * (end - start), last = global.bucketStart(time(right) - 1, bin);
      const to = global.bucketEnd(last, bin);
      choose(between(global.bucketStart(time(left), bin), to < Date.now() ? to : null));
    };
    const calls = [[root, 'mousedown', down], [global, 'mousemove', move], [global, 'mouseup', up], [global, 'blur', drop]];
    calls.forEach(([on, name, call]) => on.addEventListener(name, call));
    return () => { drop(); calls.forEach(([on, name, call]) => on.removeEventListener(name, call)); };
  }

  // The ref of the element whose charts can be dragged over.
  function useDrag(choose) {
    const root = React.useRef(null);
    React.useEffect(() => onDrag(root.current, choose), []);
    return root;
  }

  global.viewRange = { LABELS, between, ends, asked, label, clip, onDrag, useDrag };
})(window);
