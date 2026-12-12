import assert from 'node:assert/strict';
import { execFile, execFileSync, spawnSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { promisify } from 'node:util';

const [mayor, crew] = process.argv.slice(2);
assert(mayor && crew && mayor !== crew, 'Pass the mayor and crew session IDs in a disposable city');
const city = process.cwd();
const binary = process.env.GC_BIN || 'gc';
const output = { encoding: 'utf8', timeout: 60000 };
const gc = (...args) => execFileSync(binary, ['--city', city, ...args], output);
const bd = (...args) => JSON.parse(gc('bd', '--city', city, ...args, '--json'));
const execAsync = promisify(execFile);

const skills = agent => JSON.parse(gc('skill', 'list', '--session', agent, '--json')).entries;
const mayorSkill = skills(mayor).find(entry => entry.name === 'labtech.labtech');
assert(mayorSkill);
assert.equal(skills(crew).find(entry => entry.name === 'labtech.labtech').path, mayorSkill.path);
const helper = join(mayorSkill.path, '..', 'reminder.mjs');
const version = gc('version').trim();

const artifacts = mkdtempSync(join(city, '.gc', 'labtech-smoke-'));
const experiment = join(artifacts, 'mock.mjs');
const result = join(artifacts, 'output', 'result.txt');
writeFileSync(experiment, "import { writeFileSync } from 'node:fs'; writeFileSync(process.argv[2], '42\\n');\n");
const command = [process.execPath, experiment, result].map(arg => JSON.stringify(arg)).join(' ');
const submission = join(artifacts, 'request.md');
writeFileSync(submission, `Run ${command} in ${artifacts}. Source is ${experiment}. Inputs are empty. Expect 42 in ${result}. One local Node process.`);
const request = bd('create', 'Labtech mock experiment', '--labels', 'labtech-v2-request',
  '--storage-class', 'versioned', '--body-file', submission).id;
assert(bd('ready', '--label', 'labtech-v2-request').some(item => item.id === request));

const actors = [mayor, crew];
const claims = await Promise.allSettled(actors.map(actor => execAsync(binary,
  ['bd', '--city', city, 'update', request, '--claim', '--actor', actor, '--json'], output)));
const winners = actors.filter((_, index) => claims[index].status === 'fulfilled');
assert.equal(winners.length, 1, JSON.stringify(claims));
const [owner] = winners;
assert.equal(bd('show', request)[0].assignee, owner);
execFileSync(binary, ['bd', '--city', city, 'heartbeat', request], {
  ...output, env: { ...process.env, BEADS_ACTOR: owner },
});

for (const attempt of ['first', 'retry']) {
  const log = join(artifacts, `${attempt}.log`);
  const launch = join(artifacts, `${attempt}-launch.md`);
  const change = attempt === 'retry' ? 'Create the missing output directory before retry.' : 'Use the supplied command.';
  writeFileSync(launch, `Owner ${owner}. Command ${command}. CWD ${artifacts}. Source ${experiment}. Default Node configuration with empty inputs. Log ${log}. Result ${result}. ${change}`);
  const bead = bd('create', `Mock attempt for ${request} (${attempt})`, '--parent', request,
    '--no-inherit-labels', '--labels', 'labtech-v2-attempt', '--storage-class', 'versioned',
    '--assignee', owner, '--actor', owner, '--body-file', launch).id;
  if (attempt === 'retry') mkdirSync(join(artifacts, 'output'));
  const start = new Date();
  const run = spawnSync(process.execPath, [experiment, result], { ...output, cwd: artifacts });
  const end = new Date();
  writeFileSync(log, run.stdout + run.stderr);
  assert.equal(run.status, attempt === 'first' ? 1 : 0, run.stderr);
  const measured = run.status === 0 ? readFileSync(result, 'utf8').trim() : null;
  assert.equal(measured, attempt === 'first' ? null : '42');
  const disposition = run.status === 0 ? 'succeeded' : 'failed';
  const outcome = measured === null ? 'unknown because output directory was missing' : measured;
  bd('update', bead, '--actor', owner, '--append-notes',
    `${start.toISOString()} to ${end.toISOString()}. ${disposition}, exit ${run.status}. Outcome ${outcome}. Evidence ${log} and output path ${result}.`);
  bd('close', bead, '--actor', owner, '--reason', disposition);
}

const attempts = bd('children', request);
assert.equal(attempts.length, 2);
assert(attempts.every(item => item.status === 'closed' && item.labels.includes('labtech-v2-attempt') && !item.labels.includes('labtech-v2-request')));
assert(attempts.some(item => item.notes.includes('failed, exit 1')));
assert(attempts.some(item => item.notes.includes('succeeded, exit 0. Outcome 42')));
bd('close', request, '--actor', owner, '--reason', 'Retry measured 42. See the two persistent attempts.');

function arm(action, ...args) {
  return execFileSync(process.execPath, [helper, action, ...args], {
    ...output, env: { ...process.env, GC_CITY_PATH: city, GC_SESSION_ID: crew },
  }).trim();
}

function reminders(id) {
  const { pending, in_flight } = JSON.parse(gc('nudge', 'status', id, '--json'));
  return [...pending, ...in_flight].filter(item => item.message.startsWith('Labtech v2 reminder: '));
}

const tick = () => gc('order', 'run', 'labtech-reminder');
assert(!tick().includes('Queued Labtech reminder'));
const suspended = JSON.parse(gc('session', 'suspend', crew, '--json'));
assert.equal(suspended.state, 'suspended');
const hold = bd('show', crew)[0].metadata.held_until;
assert(hold);
arm('arm', '1');
assert.equal(arm('status'), 'armed');
tick();
tick();
assert.equal(reminders(mayor).length, 0);
const queued = reminders(crew);
assert.equal(queued.length, 1);
assert.equal(bd('show', crew)[0].metadata.held_until, hold);

arm('disarm');
assert.equal(arm('status'), 'disarmed');
gc('nudge', 'drop', queued[0].id);
assert(!tick().includes('Queued Labtech reminder'));
assert.equal(reminders(crew).length, 0);
arm('arm', '1');
writeFileSync(join(city, '.gc', 'labtech', 'armed', `${crew}.expires`), '0');
assert.equal(arm('status'), 'disarmed');
assert(!tick().includes('Queued Labtech reminder'));
assert.equal(reminders(crew).length, 0);
arm('disarm');

console.log(JSON.stringify({ version, mayor, crew, request, owner, attempts: attempts.map(item => item.id),
  artifacts, reminder: queued[0].id, holdPreserved: true }, null, 2));
