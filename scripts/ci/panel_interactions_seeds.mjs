// The seeded-violation proof: each category needs a violation planted
// into an otherwise clean run, and the sweep must FAIL on it. This runner drives
// panel_interactions.mjs once per seed with CLAUDIT_PANEL_INTERACTIONS_SEED set,
// asserts exit 1 per seed, and reads the sweep's output for the finding
// each seed exists to prove, so a seed that fails for the WRONG
// reason (the page broke, the ledger fired, the fixtures vanished) does
// not read as the proof passing.
//
// The seeds run concurrently, each at ONE viewport width (the
// seeds prove the classifiers, not the sweep's reach) and without a
// target cap, so each seeded run exercises the real default config. The
// sweep skips its height pass under a seed for the same reason.
//
import { spawn } from 'node:child_process';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const SWEEP = join(HERE, 'panel_interactions.mjs');

// Seed -> the kind, and where fixed the panel, its run's FAIL line must name.
const SEED_FINDINGS = {
  'no-targets': ['no-targets'],
  'other-region': ['other-region', '(sweep)'],
  'cold-region': ['other-region', '(cold load)'],
  'late-answer': ['no-targets', 'Page performance'],
};

const runSeed = ([seed, [kind, panel = '']]) => new Promise(resolve => {
  const child = spawn(process.execPath, [SWEEP], {
    env: { ...process.env, CLAUDIT_PANEL_INTERACTIONS_SEED: seed,
      // One width: the seeds prove the CLASSIFIER, not the sweep's
      // reach, so three of the four renders add cost and prove nothing.
      CLAUDIT_PANEL_LAYOUT_WIDTHS: '1440' },
  });
  let out = '';
  child.stdout.on('data', d => { out += d; });
  child.stderr.on('data', d => { out += d; });
  child.on('close', code => resolve({ seed, kind, panel, code, out }));
});

const results = await Promise.all(
  Object.entries(SEED_FINDINGS).map(runSeed));

let failed = 0;
for (const { seed, kind, panel, code, out } of results) {
  const finding = panel ? `${kind} on ${panel}` : kind;
  const lines = out.split('\n');
  const named = lines.some(
    line => line.startsWith(`FAIL ${kind} `) && line.includes(panel));
  const gone = lines.some(line => line.startsWith('SEED GONE '));
  if (code !== 1 || !named || gone) {
    failed += 1;
    console.error(`SEED ${seed}: expected exit 1 naming ${finding}, got `
      + `exit ${code}${code === null ? ' (killed by a signal)' : ''}`
      + (named ? '' : ' without naming it')
      + (gone ? ' from a seed that was not planted' : '')
      + `\n--- sweep output ---\n${out.slice(-4000)}`);
  } else {
    console.log(`SEED ${seed}: exit 1 naming ${finding} — proven red`);
  }
}
process.exit(failed ? 1 : 0);
