// The late-answer seed: a defect in a panel whose data comes late is still found.
import { setTimeout } from 'node:timers/promises';

const LATE_MS = 4_000;
const JOURNEY_MARK = ' data-hover-target="" data-journey=';

export async function plantLateAnswer(ctx) {
  const seed = { planted: false, delayed: false };
  await ctx.route('**/src/perf-panel.jsx*', async route => {
    const response = await route.fetch();
    const source = await response.text();
    seed.planted = source.includes(JOURNEY_MARK);
    await route.fulfill({ response, body: source.replace(JOURNEY_MARK, ' data-journey=') });
  });
  await ctx.route('**/api/web-metrics*', async route => {
    await setTimeout(LATE_MS);
    seed.delayed = true;
    await route.fallback();
  });
  return seed;
}
