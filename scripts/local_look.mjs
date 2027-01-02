// local_look.mjs <page> <directory> [port]: signs in to scripts/local_app.py's instance, opens the page
// (`/`, `/cache`, `/?range=7d`), and writes desk.png and phone.png. Exits with 1 on an error of the page.
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { setTimeout } from 'node:timers/promises';
import { chromium } from 'playwright';
import { settleDashboard, trackLayoutRequests } from './ci/layout_waits.mjs';

const [path, out, port = '8741'] = process.argv.slice(2);
if (!path || !out) {
  console.error('usage: node scripts/local_look.mjs <page> <directory> [port]');
  process.exit(2);
}
const base = `http://127.0.0.1:${port}`;
mkdirSync(out, { recursive: true });
// Until the sessions are read the page has nothing to show.
while ((await (await fetch(`${base}/health`)).json()).ingest_running !== false) await setTimeout(500);
const browser = await chromium.launch();
try {
  for (const [name, width, height] of [['desk', 1440, 1000], ['phone', 390, 844]]) {
    const phone = name === 'phone';
    const page = await browser.newPage({ viewport: { width, height }, isMobile: phone, hasTouch: phone });
    const report = text => { console.log(`${name}: ${text}`); process.exitCode = 1; };
    page.on('pageerror', error => report(error.message));
    page.on('response', response => { if (response.status() >= 400) report(`${response.status()} ${response.url()}`); });
    await page.goto(`${base}/login`);
    await page.fill('input[name=user_id]', '1');
    await page.fill('input[name=password]', 'sample-pass');
    await Promise.all([page.waitForURL(`${base}/`), page.press('input[name=password]', 'Enter')]);
    await trackLayoutRequests(page);
    await page.goto(base + path);
    await page.waitForFunction(() => !document.querySelector('#root > .loading'));
    await settleDashboard(page, { timeoutMs: 60_000, panels: false });
    await page.waitForFunction(() => !/loading .*…/.test(document.body.innerText)); // the price tables are no /api request
    await page.screenshot({ path: join(out, `${name}.png`), fullPage: true });
    console.log(join(out, `${name}.png`));
    await page.context().close();
  }
} finally {
  await browser.close();
}
