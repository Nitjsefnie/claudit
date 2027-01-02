// Headless-Chromium layout guard for the dashboard panels.
//
// So this drives the REAL page: the same public/index.html, the same
// src/*.jsx, the same in-browser Babel, against a frozen fixture dataset
// (fixtures/layout/, captured from the backend over a generated mirror
// but for one hand-made web-metrics row — never a live meter, never the
// box's Postgres).
//
// ONE generic check over every panel, not a suite per panel. The document
// must be no wider than the viewport, whatever element widens it. Each
// panel marks its regions with `data-role` (title / legend / axis / plot);
// for every marked region this asserts:
//
//   1. containment — the region lies inside its own panel's box, so
//      nothing is clipped by the svg edge or spills into a neighbour;
//   2. pairwise non-intersection — no two marked regions of the same
//      panel overlap, so a legend never sits on the plot it explains.
//
// A role marked on an element that CONTAINS another marked element is
// skipped as a pair: an element's box includes its descendants, so a
// wrapper and its own child always "intersect".
import { createSweepContext } from './sweep_context.mjs';
import { readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { chromium } from 'playwright';
import { featureSurfaces } from './feature_surfaces.mjs';
import { settleDashboard, trackLayoutRequests } from './layout_waits.mjs';
import { API, FIXTURES, serve, WIDTHS } from './panel_server.mjs';

// The one route that draws charts. Every panel on it lives here; the
// Cache route renders tables and stat rows, not a plot, so there is
// nothing on it for a bounding-box assertion to read.
const ROUTES = [{ name: 'overview', nav: null }];

// Defects the guard FOUND on panels that predate it, each filed as its own
// issue rather than fixed here. They are named, not skipped: every one is
// printed on every run with its issue number, so the ledger is visible in
// the job log and cannot rot into a silent pass, and anything the guard
// finds that is NOT here fails the leg.
//
// This is the one place the assertion is narrowed, and it is a real
// tension: a strict guard would be red on these six forever and could never
// merge, and a guard that never merges protects nothing. The ledger is the
// narrowest shape that both merges and still reds on the next regression.
// Deleting a line here is how a filed issue stops being an exemption: the
// fix makes the violation stop happening, and the line becomes dead.
//
// `roles` is the sorted role set of the violation: one entry for OVERLAP
// (two regions), one for OVERFLOW (one region escaping its panel).
const FILED = [];

function filedFor(panel, roles) {
  const key = [...roles].sort().join('+');
  const hit = FILED.find(f => (f.panel === panel
    || (f.panel instanceof RegExp && f.panel.test(panel)))
    && f.roles.join('+') === key);
  return hit ? hit.issue : null;
}

// Runs inside the page. Reports, per panel, every marked region that
// escapes the panel box and every pair of marked regions that intersect.
const PROBE = () => {
  const EPS = 0.5;
  const round = n => Math.round(n * 10) / 10;
  const out = [];
  for (const panel of document.querySelectorAll('[data-panel]')) {
    const pb = panel.getBoundingClientRect();
    if (pb.width < 1 || pb.height < 1) continue;
    const roles = [...panel.querySelectorAll('[data-role]')].map(el => {
      const r = el.getBoundingClientRect();
      return {
        el,
        role: el.getAttribute('data-role'),
        label: (el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 40),
        x: r.x, y: r.y, w: r.width, h: r.height,
      };
    }).filter(r => r.w > 0 && r.h > 0);

    // INSIDE each legend entry. Region-vs-region alone would miss
    // this shape: the model name, the swatch rule and the count label are
    // three parts of ONE marked entry, so their boxes live inside one
    // marked element and the pairwise pass skips them as an
    // ancestor/descendant pair. Check the parts directly so a model name
    // cannot run through its swatch rule into the count beside it.
    const within = [];
    for (const role of roles) {
      if (role.role !== 'legend') continue;
      const parts = [...role.el.querySelectorAll('text, line, rect, path, polyline')]
        .map(el => {
          const r = el.getBoundingClientRect();
          return { el, r };
        }).filter(p => p.r.width > 0 && p.r.height > 0);
      for (let i = 0; i < parts.length; i++) {
        for (let j = i + 1; j < parts.length; j++) {
          const a = parts[i].r, b = parts[j].r;
          if (parts[i].el.contains(parts[j].el)) continue;
          const ox = Math.min(a.right, b.right) - Math.max(a.left, b.left);
          const oy = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
          if (ox > EPS && oy > EPS) {
            within.push({ part: `${parts[i].el.tagName} and `
              + `${parts[j].el.tagName} inside "${role.label}"`,
              ox: round(ox), oy: round(oy) });
          }
        }
      }
    }

    const outside = roles.filter(r =>
      r.x < pb.x - EPS || r.y < pb.y - EPS
      || r.x + r.w > pb.x + pb.width + EPS
      || r.y + r.h > pb.y + pb.height + EPS).map(r => ({
        role: r.role, label: r.label,
        over: {
          left: round(pb.x - r.x), top: round(pb.y - r.y),
          right: round(r.x + r.w - (pb.x + pb.width)),
          bottom: round(r.y + r.h - (pb.y + pb.height)),
        },
      }));

    const hits = [];
    for (let i = 0; i < roles.length; i++) {
      for (let j = i + 1; j < roles.length; j++) {
        const a = roles[i], b = roles[j];
        // An element's box contains its descendants', so a marked wrapper
        // and its own marked child always "intersect". Skip that pair; it
        // is an instrumentation shape problem, not a layout one.
        if (a.el.contains(b.el) || b.el.contains(a.el)) continue;
        // Two AXES are allowed to abut. The y-axis's bottom tick and the
        // x-axis's left tick meet at the plot's corner with their glyphs
        // 11px apart, but each label's LAYOUT box is a full line tall, so
        // the boxes touch and the ink does not. Every axis-vs-plot,
        // axis-vs-legend and axis-vs-title overlap is still asserted —
        // only the axis/axis corner case is dropped, because a box
        // comparison cannot tell it from a real collision.
        if (a.role === 'axis' && b.role === 'axis') continue;
        const ox = Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x);
        const oy = Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y);
        if (ox > EPS && oy > EPS) {
          hits.push({ a: a.role, al: a.label, b: b.role, bl: b.label,
            ox: round(ox), oy: round(oy) });
        }
      }
    }
    out.push({
      name: panel.getAttribute('data-panel'),
      roles: roles.length, outside, hits, within,
    });
  }
  return out;
};

const SUMMARY_PROBE = () => [...document.querySelectorAll('.dash-summary .stat-value')]
  .map(el => {
    const cell = el.closest('.stat');
    const box = el.getBoundingClientRect(), cb = cell.getBoundingClientRect();
    return {
      label: cell.querySelector('.stat-label').textContent,
      value: el.textContent,
      scroll: el.scrollWidth, client: el.clientWidth,
      scrollHeight: el.scrollHeight, clientHeight: el.clientHeight,
      width: box.width, cellWidth: cb.width,
      outside: box.left < cb.left - 0.5 || box.right > cb.right + 0.5
        || box.top < cb.top - 0.5 || box.bottom > cb.bottom + 0.5,
    };
  });

async function sweepWidth(browser, base, width, counters) {
  const ctx = await createSweepContext(browser, {
    viewport: { width, height: 1000 },
  });
  await ctx.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/events') {
      // A live SSE stream never resolves; neither does this one, so
      // the page does not sit in a reconnect loop.
      await new Promise(() => {});
      return;
    }
    const name = API[path];
    if (!name) {
      await route.fulfill({ status: 200, body: '{}' });
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: await readFile(join(FIXTURES, name), 'utf8'),
    });
  });
  const page = await ctx.newPage();
  const bootstrapErrors = [];
  page.on('pageerror', err => bootstrapErrors.push(err.message));
  page.on('console', msg => { if (msg.type() === 'error') bootstrapErrors.push(msg.text()); });
  page.on('requestfailed', req => bootstrapErrors.push(`${req.url()}: ${req.failure()?.errorText}`));
  await trackLayoutRequests(page);
  for (const route of ROUTES) {
    await page.goto(base + '/', { waitUntil: 'load' });
    if (route.nav) {
      await page.getByRole('button', { name: route.nav, exact: true }).click();
    }
    // Counted, not thrown: the NO PANELS diagnosis below must still print.
    await settleDashboard(page, { call: route.name }).catch(error => {
      counters.failures += 1;
      console.log(`UNSETTLED  ${width}px ${route.name}  ${error.message}`);
    });
    const doc = await page.evaluate(() => {
      const { scrollWidth, clientWidth } = document.documentElement;
      return { scrollWidth, clientWidth };
    });
    if (doc.scrollWidth > doc.clientWidth) {
      counters.failures += 1;
      console.log(`OVERFLOW   ${width}px ${route.name}  document`
        + ` scroll ${doc.scrollWidth}/${doc.clientWidth}px`);
    }
    const stats = await page.evaluate(SUMMARY_PROBE);
    counters.stats += stats.length;
    if (!stats.length) {
      counters.failures += 1;
      console.log(`NO STATS  ${width}px ${route.name}  no summary values rendered`);
    }
    if (!stats.some(stat => stat.label === 'lines added / deleted' && stat.value.trim())) {
      counters.failures += 1;
      console.log(`NO CHURN  ${width}px ${route.name}  no non-empty churn value rendered`);
    }
    for (const stat of stats) {
      if (stat.scroll > stat.client + 0.5 || stat.scrollHeight > stat.clientHeight + 0.5
          || stat.width > stat.cellWidth + 0.5 || stat.outside) {
        counters.failures += 1;
        console.log(`OVERFLOW   ${width}px ${route.name}  summary "${stat.label}"`
          + ` value "${stat.value}" scroll ${stat.scroll}/${stat.client}px`
          + ` vertical ${stat.scrollHeight}/${stat.clientHeight}px`
          + ` box ${stat.width}/${stat.cellWidth}px outside=${stat.outside}`);
      }
    }
    const found = await page.evaluate(PROBE);
    if (!found.length) {
      // A route that renders no marked panel is a guard that checks
      // nothing, which is worse than no guard: it reads as a pass.
      counters.failures += 1;
      console.log('BOOTSTRAP', await page.evaluate(() => ({
        React: typeof React, Babel: typeof Babel, App: typeof window.App,
        Dashboard: typeof window.Dashboard, feature: typeof window.featureOn,
      })), bootstrapErrors);
      console.log(`NO PANELS  ${width}px ${route.name}  no [data-panel] `
        + 'rendered — the fixture payloads or the panel hooks changed');
    }
    for (const p of found) {
      counters.panels += 1;
      if (!p.roles) counters.unmarked += 1;
      for (const o of p.outside) {
        const issue = filedFor(p.name, [o.role]);
        if (issue) counters.known.push(issue);
        else counters.failures += 1;
        console.log(`${issue ? 'KNOWN' : 'OVERFLOW'}   ${width}px ${route.name}`
          + `  ${p.name}\n            ${o.role} "${o.label}" escapes `
          + `the panel by left ${o.over.left} top ${o.over.top} `
          + `right ${o.over.right} bottom ${o.over.bottom} px`
          + `${issue ? `  (filed as #${issue})` : ''}`);
      }
      for (const h of p.hits) {
        const issue = filedFor(p.name, [h.a, h.b]);
        if (issue) counters.known.push(issue);
        else counters.failures += 1;
        console.log(`${issue ? 'KNOWN' : 'OVERLAP'}    ${width}px ${route.name}`
          + `  ${p.name}\n            ${h.a} "${h.al}" x ${h.b} "${h.bl}"  `
          + `${h.ox}x${h.oy}px${issue ? `  (filed as #${issue})` : ''}`);
      }
      for (const w of p.within) {
        counters.failures += 1;
        console.log(`COLLIDED  ${width}px ${route.name}  ${p.name}\n`
          + `            ${w.part}  ${w.ox}x${w.oy}px`);
      }
      if (process.env.CLAUDIT_PANEL_LAYOUT_VERBOSE) {
        console.log(`  panel ${p.name} roles=${p.roles}`);
      }
    }
  }
  await ctx.close();
}

async function main() {
  const server = await serve();
  const base = `http://127.0.0.1:${server.address().port}`;
  const browser = await chromium.launch();
  const counters = { failures: 0, panels: 0, stats: 0, unmarked: 0, known: [] };
  try {
    await Promise.all(WIDTHS.map(w => sweepWidth(browser, base, w, counters)));
    await featureSurfaces(browser, base);
  } finally {
    await browser.close();
    server.close();
  }
  const { failures, panels, stats, unmarked, known } = counters;
  const filed = [...new Set(known)].sort((a, b) => a - b);
  console.log(`panel-layout: ${panels} panel instances over ${WIDTHS.length} `
    + `width(s), ${stats} summary values, ${unmarked} without a data-role region, `
    + `${known.length} violation(s) already filed`
    + `${filed.length ? ` (#${filed.join(', #')})` : ''}, `
    + `${failures} new violation(s)`);
  process.exit(failures ? 1 : 0);
}

main().catch(err => { console.error(err); process.exit(2); });
