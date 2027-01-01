// A chart's values without a mouse: a slider, unseen until it has the focus, that steps
// through the marks a pointer can rest on, shows each one's tooltip and reads it out.
function ChartKeys({ title }) {
  const ref = React.useRef(null), last = React.useRef(0), said = React.useRef('');
  const [on, setOn] = React.useState(false);

  // Marks with a value in data-hover-target (single outliers) come after the rest.
  const marks = () => [...ref.current.parentElement.querySelectorAll('[data-hover-target]')]
    .sort((a, b) => (a.dataset.hoverTarget ? 1 : 0) - (b.dataset.hoverTarget ? 1 : 0));
  const send = (mark, type, at) => mark.dispatchEvent(new MouseEvent(type, { bubbles: true, ...at }));

  function show(step) {
    const el = ref.current, host = el.parentElement, found = marks();
    if (!found.length) return;
    el.max = found.length - 1;
    last.current = Number(el.value);
    const mark = found[last.current], box = mark.getBoundingClientRect();
    const plot = host.querySelector('[data-role="plot"]')?.getBoundingClientRect();
    // A bar of height zero lies on the plot's edge, where no tooltip answers.
    const inside = (middle, from, to) => (plot ? Math.max(from + 1, Math.min(to - 1, middle)) : middle);
    const at = { clientX: inside(box.left + box.width / 2, plot?.left, plot?.right),
      clientY: inside(box.top + box.height / 2, plot?.top, plot?.bottom) };
    send(mark, 'mouseover', at);
    send(mark, 'mousemove', at);
    requestAnimationFrame(() => setTimeout(() => {
      if (!ref.current || last.current !== Number(el.value)) return;
      const parts = [...host.querySelectorAll('.chart-tooltip-title, .chart-tooltip-row')];
      const text = parts.map(p => [...p.children].map(c => c.textContent).join(' ') || p.textContent).join(', ');
      // Stacked marks can share one tooltip: one key press passes them all.
      if ((!text || text === said.current) && step && found[last.current + step]) {
        el.value = last.current + step;
        show(step);
      } else if (text) {
        said.current = text;
        el.setAttribute('aria-valuetext', text);
      }
    }));
  }

  return (
    <input ref={ref} type="range" min="0" max="0" defaultValue="0" aria-label={`${title}, values`}
      className={on ? undefined : 'sr-only'}
      style={on ? { position: 'absolute', top: -12, left: 0, width: '100%', height: 16, margin: 0, zIndex: 6, accentColor: 'var(--accent)' } : undefined}
      onFocus={() => { setOn(true); said.current = ''; show(1); }}
      onInput={() => show(Math.sign(Number(ref.current.value) - last.current))}
      onBlur={() => { setOn(false); marks().slice(0, 1).forEach(mark => send(mark, 'mouseout')); }} />
  );
}

window.ChartKeys = ChartKeys;
