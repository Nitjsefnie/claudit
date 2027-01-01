// 3 significant digits; half-up away from zero; unit after rounding; precision degrades above 2^53.
// Pinned by tests/test_human_format_js.py.
(function () {
  const UNITS = ['', 'K', 'M', 'B', 'T'];

  function fmt(v, isCurrency) {
    if (!Number.isFinite(v)) return String(v);
    const prefix = (isCurrency ? '$' : '') + (v < 0 ? '-' : '');
    const abs = Math.abs(v);
    if (abs === 0) return isCurrency ? '$0.00' : '0';
    if (abs < 1000 && !isCurrency && Number.isInteger(v)) return String(v);

    const [mantissa, power = '0'] = String(abs).split('e');
    const raw = mantissa.replace('.', '');
    const leading = raw.search(/[1-9]/);
    const decimal = mantissa.includes('.') ? mantissa.indexOf('.') : mantissa.length;
    let exponent = Number(power) + decimal - leading - 1;
    const significant = raw.slice(leading);
    let digits = significant.slice(0, 3).padEnd(3, '0');
    if (significant[3] >= '5') {
      let i = 2;
      while (i >= 0 && digits[i] === '9') i -= 1;
      if (i < 0) {
        digits = '100';
        exponent += 1;
      } else {
        digits = digits.slice(0, i) + String.fromCharCode(digits.charCodeAt(i) + 1)
          + '0'.repeat(2 - i);
      }
    }
    const unit = Math.min(4, Math.max(0, Math.floor(exponent / 3)));
    const point = exponent - unit * 3 + 1;
    let out;
    if (point >= digits.length) out = digits + '0'.repeat(point - digits.length);
    else if (point <= 0) out = '0.' + '0'.repeat(-point) + digits;
    else out = digits.slice(0, point) + '.' + digits.slice(point);
    return prefix + out + UNITS[unit];
  }

  function currency(v) { return fmt(v, true); }

  const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

  const DAY = 86_400_000;
  const zoned = new Intl.DateTimeFormat('en-US', { timeZone: window.TIME_ZONE || 'UTC', hourCycle: 'h23', year: 'numeric',
    month: 'numeric', day: 'numeric', hour: 'numeric', minute: 'numeric', second: 'numeric' });

  // The instant whose UTC fields read what the page's zone shows at `ts`.
  function wall(ts) {
    const t = new Date(ts).getTime();
    if (isNaN(t)) return t;
    const p = Object.fromEntries(zoned.formatToParts(t).map(part => [part.type, Number(part.value)]));
    return Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second) + (t % 1000 + 1000) % 1000;
  }

  // wall() backwards. A clock change shows a time twice or never: the later reading, as the backend's buckets take it.
  function fromWall(w) {
    const read = [w - DAY, w + DAY].map(t => w - wall(t) + t), exact = read.filter(t => wall(t) === w);
    return Math.max(...(exact.length ? exact : read));
  }

  const yearOf = ts => new Date(wall(ts)).getUTCFullYear();

  // A date of the page's zone, with `time` the time alone on today's; `year` says whether a day carries its year, by default when that is not the current one.
  function fmtDate(ts, { month, day, full, time, clock: bare, year = yearOf(ts) !== yearOf(Date.now()) } = {}) {
    const d = new Date(wall(ts)), two = n => String(n).padStart(2, '0');
    const name = MONTHS[d.getUTCMonth()], suffix = year ? `, ${d.getUTCFullYear()}` : '';
    if (month) return `${name} ${d.getUTCFullYear()}`;
    if (day) return `${name} ${d.getUTCDate()}${suffix}`;
    const clock = `${two(d.getUTCHours())}:${two(d.getUTCMinutes())}`;
    if (bare) return clock;
    if (time && Math.floor(d / DAY) === Math.floor(wall(Date.now()) / DAY)) return clock;
    if (full || time) return `${name} ${two(d.getUTCDate())}${suffix} ${clock}`;
    return new Date(ts).toISOString();
  }

  // Both ends carry their year when the years differ, otherwise the last one alone, by fmtDate's rule.
  function fmtDateRange(start, end, opts) {
    const split = yearOf(start) !== yearOf(end);
    return `${fmtDate(start, { ...opts, year: split })} – ${fmtDate(end, split ? { ...opts, year: true } : opts)}`;
  }

  function fmtAgo(ms) {
    const minutes = Math.max(0, Math.round(ms / 60_000));
    return minutes < 1 ? 'just now' : minutes < 60 ? `${minutes} min ago`
      : minutes < 48 * 60 ? `${Math.round(minutes / 60)} h ago` : `${Math.round(minutes / 1440)} d ago`;
  }

  Object.assign(window, { humanFormat: { fmt, currency }, wall, fromWall, fmtDate, fmtDateRange, fmtAgo });
})();
