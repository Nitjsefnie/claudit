// Shared dashboard bin-width selection. The backend may aggregate more
// coarsely than the visible data span suggests, so frontend bins must never
// be finer than the server-provided bucket.

const HOUR_MS = 3600_000;
const DAY_MS = 24 * HOUR_MS;
const DASHBOARD_NICE_BINS_MS = [
  60_000,
  5 * 60_000,
  15 * 60_000,
  30 * 60_000,
  60 * 60_000,
  6 * 60 * 60_000,
  12 * 60 * 60_000,
  24 * 60 * 60_000,
];

function pickAdaptiveBinMs(spanMs) {
  const span = Math.max(1, Number(spanMs) || 1);
  let chosen = DASHBOARD_NICE_BINS_MS[0];
  for (const width of DASHBOARD_NICE_BINS_MS) {
    if (span / width < 100) break;
    chosen = width;
  }
  return chosen;
}

function dashboardBinMs(range, bucketS) {
  const adaptive = pickAdaptiveBinMs(range.end - range.start);
  const serverMs = Number(bucketS) * 1000;
  return Number.isFinite(serverMs) && serverMs > 0
    ? Math.max(adaptive, serverMs)
    : adaptive;
}

function cacheTtlBinMs(range, dashboardMs) {
  const adaptive = pickAdaptiveBinMs(range.end - range.start);
  const floorMs = Number(dashboardMs);
  return Number.isFinite(floorMs) && floorMs > 0
    ? Math.max(adaptive, floorMs)
    : adaptive;
}

function binMsLabel(ms) {
  if (ms < HOUR_MS) return (ms / 60_000) + 'm';
  if (ms < DAY_MS) return (ms / HOUR_MS) + 'h';
  return (ms / DAY_MS) + 'd';
}

// A bucket as a tooltip names it: by its start.
function bucketLabel(start, ms) {
  const iso = new Date(start).toISOString();
  return ms < DAY_MS ? `${iso.slice(0, 10)} ${iso.slice(11, 16)} UTC` : iso.slice(0, 10);
}

// ... and as a heading names its width.
function perBucketLabel(ms) {
  return ms === DAY_MS ? 'per day' : `per ${binMsLabel(ms)} bucket`;
}

// The bucket of an extendBucketSeries result that holds `ts`: its start, and its own
// point, which is undefined where the line only crosses a gap.
function bucketAt(points, ts, halfMs) {
  const own = points.slice(1, -1), origin = own[0].ts - halfMs, width = 2 * halfMs;
  return {
    start: origin + Math.floor((ts - origin) / width) * width,
    point: own.find(p => ts >= p.ts - halfMs && ts < p.ts + halfMs),
  };
}

Object.assign(window, {
  pickAdaptiveBinMs, dashboardBinMs, cacheTtlBinMs, binMsLabel, bucketLabel, perBucketLabel, bucketAt,
});
