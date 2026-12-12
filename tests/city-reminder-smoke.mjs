import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { setTimeout } from 'node:timers/promises';

const [mayor, crew] = process.argv.slice(2);
assert(mayor && crew && mayor !== crew, 'Pass the mayor and sleeping crew IDs from the disposable city');
const city = process.cwd();
const consoleLog = join(city, '.gc', 'labtech-console.jsonl');
const message = 'Labtech v2 reminder: If reminders are still armed in this session, review your recorded attempts and decide what needs attention.';
const gc = (...args) => execFileSync(process.env.GC_BIN || 'gc', ['--city', city, ...args], {
  encoding: 'utf8', timeout: 75000,
});
const session = id => JSON.parse(gc('bd', '--city', city, 'show', id, '--json'))[0].metadata;
const skills = JSON.parse(gc('skill', 'list', '--session', mayor, '--json')).entries;
const helper = join(skills.find(entry => entry.name === 'labtech.labtech').path, '..', 'reminder.mjs');
const tick = () => gc('order', 'run', 'labtech-reminder').trim();

function records(id, action) {
  return readFileSync(consoleLog, 'utf8').trim().split('\n').filter(Boolean)
    .map(line => JSON.parse(line)).filter(row => row.session === id && row.action === action);
}

function arm(id, action, ...args) {
  execFileSync(process.execPath, [helper, action, ...args], {
    env: { ...process.env, GC_CITY_PATH: city, GC_SESSION_ID: id },
  });
}

async function waitFor(probe, description) {
  const deadline = Date.now() + 160000;
  do {
    const result = probe();
    if (result) return result;
    await setTimeout(1600);
  } while (Date.now() < deadline);
  throw new Error(`Timed out waiting for ${description}`);
}

function isIdleSleep(meta) {
  return meta.state === 'asleep' && ['idle', 'idle-timeout', 'no-wake-reason'].includes(meta.sleep_reason);
}

const live = await waitFor(() => {
  const meta = session(mayor);
  if (records(mayor, 'started').length && ['awake', 'active'].includes(meta.state)) return meta;
}, 'the live mayor console');
const beforeLive = records(mayor, 'input').length;
let warmReceipt;
try {
  arm(mayor, 'arm', '1');
  warmReceipt = tick();
  await waitFor(() => records(mayor, 'input').length > beforeLive, 'the live reminder in the mayor console');
  assert.equal(session(mayor).generation, live.generation);
} finally {
  arm(mayor, 'disarm');
}

const evidence = [];
try {
  for (const legacyPending of [false, true]) {
    const before = await waitFor(() => {
      const meta = session(crew);
      if (records(crew, 'started').length && isIdleSleep(meta)) return meta;
    }, 'ordinary managed sleep');
    const beforeInput = records(crew, 'input').length;
    if (legacyPending) {
      gc('session', 'nudge', crew, message, '--delivery=queue');
      assert(isIdleSleep(session(crew)));
    }
    arm(crew, 'arm', '1');
    const receipt = tick();
    if (legacyPending) assert.match(receipt, /Requested wake for Labtech reminder already queued/);
    const awake = await waitFor(() => {
      const meta = session(crew);
      if (Number(meta.generation) > Number(before.generation) && records(crew, 'input').length > beforeInput) return meta;
    }, 'the resumed crew console and its reminder');
    assert.equal(records(crew, 'input').length, beforeInput + 1);
    evidence.push({ legacyPending, receipt, reason: before.sleep_reason,
      beforeGeneration: before.generation, afterGeneration: awake.generation });
    arm(crew, 'disarm');
  }
} finally {
  arm(crew, 'disarm');
}

console.log(JSON.stringify({ mayor, crew, warmReceipt, cold: evidence, consoleLog }, null, 2));
