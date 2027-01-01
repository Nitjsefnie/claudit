// Independent API fixtures for picker states that the dashboard fixture lacks.
import { createSweepContext, prefetchSweepAssets } from './cdn_route.mjs';
import { readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { API, FIXTURES } from './panel_server.mjs';
import { trackLayoutRequests, settleDashboard, layoutTiming, renderTurn, withDeadline } from './layout_waits.mjs';
import { evaluatePicker, readPickerList } from './picker_probe.mjs';

export async function readPickerWidths(page, probe, selector, widths, timeoutMs = 60_000) {
  const samples = await evaluatePicker(page, probe, {selector, widths}, timeoutMs);
  if (samples.length !== widths.length
    || samples.some((sample, i) => sample.width !== widths[i])) {
    throw new Error('width sweep sample sequence differs');
  }
  return samples;
}

export async function resetPickerForSweep(page, probe, selector, projectCount, timeoutMs = 30_000) {
  await withDeadline(() => page.setViewportSize({width: 1440, height: 900}),
    'picker sweep viewport', timeoutMs);
  await renderTurn(page, timeoutMs);
  const reset = await evaluatePicker(page, probe, {
    selector, maxPages: Math.max(1, projectCount), direction: 'backward',
  }, timeoutMs);
  if (!reset.completed || reset.states.at(-1)?.page !== 1) {
    throw new Error('picker did not reset before width sweep');
  }
}

async function sweepWidths(page, checks, target, projectCount) {
  const failures = [];
  const selector = '.project-picker[data-picker="projects"]';
  await resetPickerForSweep(page, checks.probe, selector, projectCount);
  for (const state of ['unselected', 'selected', 'off-page']) {
    await withDeadline(() => page.$eval(selector, (el) => { el.style.width = '320px'; }),
      `picker ${state} width setter`);
    await renderTurn(page);
    if (state === 'selected') await page.click(selector + ' > .pp-proj');
    if (state === 'off-page') await page.click(selector + ' [title="Next page"]');
    const widths = Array.from({length: 420}, (_, i) => i + 1);
    const samples = await readPickerWidths(page, checks.probe, selector, widths);
    for (const {width, observed} of samples) {
      const findings = checks.fit([observed]);
      if (!observed.ids.length) findings.push({upper: 'one-chip floor',
        lower: 'no nonzero chip box'});
      if (state !== 'unselected') findings.push(...checks.selection([observed], target));
      for (const f of findings) failures.push(
        `picker width sweep ${state} ${width}px: ${f.upper} -> ${f.lower}`);
    }
  }
  return failures;
}

async function openFixture(context, base, projects) {
  await withDeadline(() => context.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/events') return;
    const body = path === '/api/projects' ? JSON.stringify({projects})
      : API[path] ? await readFile(join(FIXTURES, API[path]), 'utf8') : '{}';
    await withDeadline(() => route.fulfill({status: 200, contentType: 'application/json', body}),
      'picker fixture response');
  }), 'picker fixture routes');
  const page = await withDeadline(() => context.newPage(), 'picker fixture page');
  await trackLayoutRequests(page);
  await page.goto(base + '/', {waitUntil: 'load'});
  await page.waitForSelector('[data-projects-ready="true"]');
  await settleDashboard(page, {call: `picker fixture of ${projects.length} projects`});
  return page;
}

// Where few projects fit, a list of all takes the strip's place: seen, as large as the strip, and working.
export async function pickerListFindings(page, projects) {
  const list = page.locator('.project-picker[data-picker="projects"] .pp-select');
  const read = () => list.evaluate(readPickerList);
  const findings = [], before = await read();
  if (!before.seen) findings.push('the list is not seen');
  if (before.spare[0] > 40 || before.spare[1] > 20 || Math.min(...before.spare) < 0) {
    findings.push(`the list is ${before.spare.join(' and ')} px smaller than the strip`);
  }
  const ids = ['', ...projects.map(p => p.project_id)];
  if (JSON.stringify([...before.values].sort()) !== JSON.stringify([...ids].sort())) findings.push('the list does not name every project once');
  const wanted = before.values.at(-1);
  await list.selectOption(wanted);
  await renderTurn(page);
  const after = await read();
  if (after.value !== wanted || !after.seen) findings.push('choosing the last project has no effect');
  return findings;
}

export async function runPickerCases(browser, base, rules, checks) {
  await prefetchSweepAssets();
  const template = JSON.parse(await readFile(join(FIXTURES, 'projects.json'), 'utf8'))
    .projects[4];
  const failures = [], passed = [];
  let executed = 0;
  for (const [count, width, strip = true] of [[0, 1440], [1, 80], [2, 1440],
    [16, 220], [101, 261], [101, 80], [16, 390, false]]) {
    const projects = Array.from({length: count}, (_, i) => ({
      ...template,
      project_id: `project-${i}-with-a-long-selected-identifier`,
      display_name: i < 4 ? `p${i}` : `project-${i}-with-a-wide-display-name`,
    }));
    const context = await withDeadline(() => createSweepContext(browser, {viewport: {width, height: 900}}, {strip}),
      'picker fixture context');
    try {
      const page = await openFixture(context, base, projects);
      if (!strip) {
        const findings = await layoutTiming('picker list',
          () => withDeadline(() => pickerListFindings(page, projects), 'picker list'));
        executed++;
        failures.push(...findings.map(f => `picker list: ${f}`));
        if (!findings.length) passed.push(`picker list: ${count} projects at ${width}px: passed`);
        continue;
      }
      for (const id of ['project-picker-pages-fit', 'project-picker-selected-fit']) {
        const rule = rules.find((r) => r.id === id);
        const findings = await layoutTiming(`fixture ${count}@${width} ${id}`,
          // This context is discarded; the width sweep owns its own reset.
          () => rule.run({page, width, restorePicker: false}));
        executed++;
        const label = `${id}: fixture ${count} projects at ${width}px`;
        for (const f of findings) failures.push(`${label}: ${f.upper} -> ${f.lower}`);
        if (!findings.length) passed.push(label + ': passed');
      }
      if (count === 101 && width === 80) {
        const sweep = await layoutTiming('width sweep',
          () => sweepWidths(page, checks, projects[0].project_id, projects.length));
        executed++;
        failures.push(...sweep);
        if (!sweep.length) passed.push('picker width sweep: 1..420px, unselected/selected/off-page: passed');
      }
    } finally {
      await withDeadline(() => context.close(), 'picker fixture close');
    }
  }
  return {failures, passed, executed};
}
