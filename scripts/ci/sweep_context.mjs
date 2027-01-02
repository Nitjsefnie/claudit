import { readFileSync } from 'node:fs';
import { showPickerStrip } from './picker_probe.mjs';

const fonts = readFileSync(new URL('../../public/vendor/fonts.css', import.meta.url), 'utf8');
export const fontFamilies = [...new Set([...fonts.matchAll(/font-family: '([^']+)'/g)].map(match => match[1]))];

export async function createSweepContext(browser, options = {}, {strip = true} = {}) {
  const context = await browser.newContext(options);
  if (strip) await context.addInitScript(showPickerStrip);
  return context;
}
