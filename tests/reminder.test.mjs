import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const reminder = fileURLToPath(new URL('../skills/labtech/reminder.py', import.meta.url));
const mayor = 'fixture-mayor';
const crew = 'fixture-crew';

function fixture(t) {
  const city = mkdtempSync(join(tmpdir(), 'labtech-reminder-'));
  t.after(() => rmSync(city, { recursive: true, force: true }));
  writeFileSync(join(city, 'city.toml'), '');
  const fakeGC = join(city, 'gc');
  const calls = join(city, 'calls');
  const queue = join(city, 'queue.json');
  const sessionState = join(city, 'session.json');
  writeFileSync(calls, '');
  writeFileSync(fakeGC, `#!/usr/bin/env node
const assert = require('node:assert/strict');
const fs = require('node:fs');
const args = process.argv.slice(2);
assert.deepEqual(args.slice(0, 2), ['--city', process.env.GC_CITY_PATH]);
assert.equal(args.at(-1), '--json');
const [group, command, session, message, delivery] = args.slice(2, -1);
const queue = process.env.LABTECH_TEST_QUEUE;
const entries = JSON.parse(fs.readFileSync(queue, 'utf8'));
fs.appendFileSync(process.env.LABTECH_TEST_CALLS, JSON.stringify(args.slice(2, -1)) + '\\n');
if (group === 'nudge' && command === 'status') {
  console.log(JSON.stringify({ session_id: session, ...entries }));
} else if (group === 'bd' && command === 'show') {
  assert.deepEqual([message, delivery], ['--city', process.env.GC_CITY_PATH]);
  const record = JSON.parse(fs.readFileSync(process.env.LABTECH_TEST_SESSION, 'utf8'));
  console.log(JSON.stringify([{ id: session, issue_type: 'session', ...record }]));
} else if (group === 'session' && command === 'wake') {
  console.log(JSON.stringify({ session_id: session, state: 'wake_requested' }));
} else {
  assert.deepEqual([group, command, delivery], ['session', 'nudge', '--delivery=wait-idle']);
  entries.pending.push({ message });
  fs.writeFileSync(queue, JSON.stringify(entries));
  console.log(JSON.stringify({ session_id: session, queued: true, outcome: 'queued' }));
}
`, { mode: 0o700 });

  function setQueue(pending = [], inFlight = []) {
    writeFileSync(queue, JSON.stringify({ pending, in_flight: inFlight }));
  }
  function setSession(metadata, status = 'open') {
    writeFileSync(sessionState, JSON.stringify({ metadata, status }));
  }
  setQueue();
  setSession({ state: 'awake' });

  function run(id, ...args) {
    const result = spawnSync('python3', [reminder, ...args], {
      encoding: 'utf8',
      env: { ...process.env, GC_BIN: fakeGC, GC_CITY_PATH: city, GC_SESSION_ID: id,
        LABTECH_TEST_CALLS: calls, LABTECH_TEST_QUEUE: queue, LABTECH_TEST_SESSION: sessionState },
    });
    assert.equal(result.status, 0, result.stderr);
    return result.stdout.trim();
  }

  return {
    run, setQueue, setSession,
    calls: () => readFileSync(calls, 'utf8').trim().split('\n').filter(Boolean).map(line => JSON.parse(line)),
    state: id => join(city, '.gc', 'labtech', 'armed', `${id}.expires`),
  };
}

test('idle is cheap, an armed session gets the reminder, and disarm stops it', t => {
  const { run, calls } = fixture(t);
  run('', 'tick');
  assert.deepEqual(calls(), []);

  run(crew, 'arm');
  assert.equal(run(crew, 'status'), 'armed');
  assert.equal(run(mayor, 'status'), 'disarmed');
  run(mayor, 'disarm');
  run('', 'tick');
  assert.deepEqual(calls().map(args => args.slice(0, 3)), [
    ['nudge', 'status', crew], ['bd', 'show', crew], ['session', 'nudge', crew],
  ]);

  run(crew, 'disarm');
  run('', 'tick');
  assert.equal(run(crew, 'status'), 'disarmed');
  assert.equal(calls().length, 3);
});

test('expired arm state skips GC and can be renewed', t => {
  const { run, calls, state } = fixture(t);
  run(mayor, 'arm', '2');
  writeFileSync(state(mayor), String(Date.now() - 1));
  assert.equal(run(mayor, 'status'), 'disarmed');
  run('', 'tick');
  assert.deepEqual(calls(), []);
  run(mayor, 'arm', '2');
  assert.equal(run(mayor, 'status'), 'armed');
});

test('pending and in-flight Labtech reminders suppress repeat nudges', t => {
  const { run, calls, setQueue } = fixture(t);
  setQueue([{ message: 'unrelated' }]);
  run(crew, 'arm');
  run('', 'tick');
  const sends = () => calls().filter(args => args[0] === 'session');
  assert.equal(sends().length, 1);

  run('', 'tick');
  assert.equal(sends().length, 1);
  setQueue([], [{ message: sends()[0][3] }]);
  run('', 'tick');
  assert.equal(sends().length, 1);

  setQueue();
  run('', 'tick');
  assert.equal(sends().length, 2);
});

test('naturally sleeping coordinators use wait-idle and an older pending notice still requests wake', t => {
  const { run, calls, setSession } = fixture(t);
  setSession({ state: 'asleep', sleep_reason: 'idle-timeout' });
  run(crew, 'arm');
  run('', 'tick');
  run('', 'tick');
  assert.deepEqual(calls().filter(args => args[0] === 'session').map(args => args[1]), ['nudge', 'wake']);

  setSession({ state: 'asleep', sleep_reason: 'idle-timeout', wake_request: 'explicit' });
  run('', 'tick');
  assert.equal(calls().filter(args => args[0] === 'session').length, 2);
});

test('hold, quarantine, wait and closed states never request wake', t => {
  const { run, calls, setSession } = fixture(t);
  const future = new Date(Date.now() + 3600000).toISOString();
  run(crew, 'arm');

  for (const meta of [
    { state: 'awake', held_until: future },
    { state: 'awake', held_until: future.slice(0, -1) + '123456Z' },
    { state: 'suspended', sleep_intent: 'user-hold' },
    { state: 'asleep', sleep_reason: 'idle-timeout', quarantined_until: future },
    { state: 'awake', sleep_intent: 'wait-hold' },
    { state: 'awake', wait_hold: 'true' },
    { state: 'awake', session_circuit_state: 'open' },
    { state: 'asleep', sleep_reason: 'runtime-missing' },
  ]) {
    setSession(meta);
    run('', 'tick');
  }
  setSession({ state: 'awake' }, 'closed');
  run('', 'tick');
  assert.deepEqual(calls().filter(args => args[0] === 'session'), []);
});
