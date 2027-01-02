// A colour for every model, as shortModelName names it, tool and agent type.
(function () {
  'use strict';
  const LISTED = {
    'claude-fable-5-2':   'oklch(0.64 0.10 315)',
    'claude-fable-5-1':   'oklch(0.84 0.12 318)',
    'claude-fable-5':     'oklch(0.78 0.17 330)',
    'claude-opus-5-6':    'oklch(0.64 0.20 40)',
    'claude-opus-5-5':    'oklch(0.92 0.08 90)',
    'claude-opus-5':      'oklch(0.72 0.18 350)',
    'claude-opus-4-8':    'oklch(0.70 0.17 5)',
    'claude-opus-4-7':    'oklch(0.72 0.16 25)',
    'claude-opus-4-6':    'oklch(0.78 0.14 55)',
    'claude-opus-4-5':    'oklch(0.85 0.14 90)',
    'claude-sonnet-5-6':  'oklch(0.64 0.20 285)',
    'claude-sonnet-5-5':  'oklch(0.64 0.16 245)',
    'claude-sonnet-5':    'oklch(0.75 0.15 275)',
    'claude-sonnet-4-6':  'oklch(0.78 0.14 245)',
    'claude-sonnet-4-5':  'oklch(0.72 0.16 305)',
    'claude-haiku-5-5':   'oklch(0.64 0.18 140)',
    'claude-haiku-4-5':   'oklch(0.90 0.10 175)',
    '<synthetic>':        'oklch(0.65 0.02 260)',
  };
  // In CIELAB as deuteranopia shows it: closer lines look the same to those readers.
  const APART = 10;

  const times = (rows, v) => rows.map(r => r[0] * v[0] + r[1] * v[1] + r[2] * v[2]);

  function linearRgb([light, chroma, hue]) {
    const a = chroma * Math.cos(hue * Math.PI / 180), b = chroma * Math.sin(hue * Math.PI / 180);
    return times([[4.07674, -3.30771, 0.23097], [-1.26844, 2.60976, -0.34132], [-0.0042, -0.70342, 1.70761]],
      times([[1, 0.39634, 0.2158], [1, -0.10556, -0.06385], [1, -0.08948, -1.29149]], [light, a, b]).map(v => v ** 3));
  }

  // Machado 2009, severity 1.
  function seen(parts) {
    const rgb = linearRgb(parts).map(v => Math.min(1, Math.max(0, v)));
    const [x, y, z] = times([[0.4339, 0.3763, 0.1899], [0.2126, 0.7152, 0.0722], [0.0177, 0.1095, 0.8728]],
      times([[0.36732, 0.86065, -0.22797], [0.28009, 0.6725, 0.04741], [-0.01182, 0.04294, 0.96888]], rgb))
      .map(v => Math.cbrt(Math.max(0, v)));
    return [116 * y - 16, 500 * (x - y), 200 * (y - z)];
  }

  const choices = [];
  for (const light of [0.64, 0.7, 0.76, 0.82, 0.88]) {
    for (const chroma of [0.16, 0.12, 0.08]) {
      for (let hue = 0; hue < 360; hue += 10) {
        const parts = [light, chroma, hue];
        if (linearRgb(parts).every(v => v >= 0 && v <= 1)) {
          choices.push({ colour: `oklch(${light} ${chroma} ${hue})`, seen: seen(parts) });
        }
      }
    }
  }

  // FNV-1a: spreads adjacent ids ("opus-4-7" / "opus-4-8") far apart.
  function hash(key) {
    let h = 0x811c9dc5;
    for (let i = 0; i < key.length; i++) h = Math.imul(h ^ key.charCodeAt(i), 0x01000193) >>> 0;
    return h;
  }

  // A name that is not listed takes the first choice from its own on that stands apart from
  // every colour given so far, or the farthest once none does; each of `names` the farthest.
  function palette(listed, names = []) {
    const given = Object.values(listed).map(c => seen(c.match(/[\d.]+/g).map(Number)));
    const derived = new Map();
    function derive(key, apart = APART) {
      const start = hash(key) % choices.length;
      let best = null, far = -1;
      for (let i = 0; i < choices.length && far < apart; i++) {
        const choice = choices[(start + i) % choices.length];
        const near = Math.min(...given.map(g => Math.hypot(...g.map((v, k) => v - choice.seen[k]))));
        if (near > far) { best = choice; far = near; }
      }
      given.push(best.seen);
      derived.set(key, best.colour);
    }
    names.forEach(name => derive(name, Infinity));
    // Non-string keys, e.g. Symbol.iterator from spread/JSON, pass through.
    return new Proxy(listed, {
      get(table, key) {
        if (typeof key !== 'string' || Object.prototype.hasOwnProperty.call(table, key)) return table[key];
        if (!derived.has(key)) derive(key);
        return derived.get(key);
      },
    });
  }

  window.modelColors = palette(LISTED);
  // Common names first: they keep their colours.
  window.toolColors = palette({}, ['Bash', 'Read', 'Edit', 'Write', 'Agent', 'Grep', 'Glob', 'Skill', 'SendMessage',
    'Monitor', 'TaskStop', 'ToolSearch', 'WebSearch', 'WebFetch', 'exec_command', 'apply_patch']);
  window.agentColors = palette({}, ['main session', 'general-purpose', 'Explore', 'Plan']);
})();
