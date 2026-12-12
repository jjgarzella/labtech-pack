import { execFileSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, readdirSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { isAbsolute, join } from 'node:path';

const message = 'Labtech v2 reminder: If reminders are still armed in this session, review your recorded attempts and decide what needs attention.';
const sessionIDPattern = /^[a-z0-9][a-z0-9_.-]*$/i;
const city = process.env.GC_CITY_PATH || process.env.GC_CITY;

function gc(group, command, ...args) {
  try {
    const result = execFileSync(process.env.GC_BIN || 'gc', ['--city', city, group, command, ...args, '--json'], {
      encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'pipe'],
      timeout: group === 'session' && command === 'nudge' ? 40000 : 15000,
    });
    return JSON.parse(result);
  } catch (error) {
    throw new Error(`gc ${group} ${command}: ${error.message}`, { cause: error });
  }
}

function isArmed(file) {
  try {
    const expires = Number(readFileSync(file, 'utf8'));
    return Number.isSafeInteger(expires) && expires > Date.now();
  } catch (error) {
    if (error.code === 'ENOENT') return false;
    throw error;
  }
}

function eligibleState(session, id) {
  if (session?.id !== id || session.issue_type !== 'session' || session.status === 'closed') return;

  const meta = session.metadata ?? {};
  const now = Date.now();
  const protectedUntil = [meta.held_until, meta.quarantined_until]
    .some(value => value && !(Date.parse(value) <= now));
  const protectedReasons = ['user-hold', 'wait-hold', 'quarantine', 'context-churn', 'rate_limit'];
  if (protectedUntil || protectedReasons.includes(meta.sleep_intent) || meta.wait_hold ||
      meta.session_circuit_state === 'open' || protectedReasons.includes(meta.sleep_reason)) return;

  if (meta.state === 'active' || meta.state === 'awake') return 'awake';
  if (meta.state === 'asleep' && ['idle', 'idle-timeout', 'no-wake-reason'].includes(meta.sleep_reason)) {
    return 'asleep';
  }
}

function tick(directory) {
  if (!existsSync(directory)) return;

  for (const entry of readdirSync(directory, { withFileTypes: true })) {
    if (!entry.isFile() || !entry.name.endsWith('.expires')) continue;
    const id = entry.name.slice(0, -'.expires'.length);
    const file = join(directory, entry.name);
    if (!sessionIDPattern.test(id) || !isArmed(file)) continue;

    try {
      const queue = gc('nudge', 'status', id);
      if (queue.session_id !== id) throw new Error('GC resolved a different session');
      const pending = [...queue.pending, ...queue.in_flight].some(item => item.message === message);

      // In GC 1.5.1 both cold wait-idle delivery and explicit wake can clear
      // holds and cancel waits. Read the exact session just before either call.
      const [session] = gc('bd', 'show', id, '--city', city);
      const state = eligibleState(session, id);
      if (!state || !isArmed(file)) continue;

      if (pending) {
        // An older queue-only reminder may need a wake without another notice.
        if (state === 'asleep' && !session.metadata.wake_request) {
          const wake = gc('session', 'wake', id);
          if (wake.session_id !== id || wake.state !== 'wake_requested') throw new Error('GC did not confirm the wake request');
          console.log(`Requested wake for Labtech reminder already queued for ${id}`);
        }
        continue;
      }

      const receipt = gc('session', 'nudge', id, message, '--delivery=wait-idle');
      if (receipt.session_id !== id || !['delivered', 'queued'].includes(receipt.outcome)) {
        throw new Error('GC did not confirm the nudge');
      }
      console.log(`${receipt.queued ? 'Queued' : 'Delivered'} Labtech reminder for ${id}`);
    } catch (error) {
      console.error(`Labtech reminder for ${id}: ${error.message}`);
      process.exitCode = 1;
    }
  }
}

function main() {
  const [action, hours, ...extra] = process.argv.slice(2);
  if (extra.length || (hours !== undefined && action !== 'arm') || !['arm', 'disarm', 'status', 'tick'].includes(action)) {
    throw new Error('Usage: node reminder.mjs arm [hours] | disarm | status | tick');
  }
  if (!city || !isAbsolute(city) || !existsSync(join(city, 'city.toml'))) {
    throw new Error('Run inside a local Gas City session or exec order');
  }
  const directory = join(city, '.gc', 'labtech', 'armed');
  if (action === 'tick') return tick(directory);

  const id = process.env.GC_SESSION_ID;
  if (!id || !sessionIDPattern.test(id)) throw new Error('GC_SESSION_ID must identify the coordinating session');
  const file = join(directory, `${id}.expires`);

  if (action === 'status') {
    console.log(isArmed(file) ? 'armed' : 'disarmed');
  } else if (action === 'disarm') {
    rmSync(file, { force: true });
  } else {
    const duration = Math.floor(Number(hours ?? 24) * 3600000);
    const expires = new Date(Date.now() + duration);
    if (duration <= 0 || !Number.isFinite(expires.getTime())) {
      throw new Error('Arm duration must be a positive number of hours');
    }

    mkdirSync(directory, { recursive: true });
    const temporary = join(directory, `.${randomUUID()}.tmp`);
    try {
      writeFileSync(temporary, String(expires.getTime()), { flag: 'wx', mode: 0o600 });
      renameSync(temporary, file);
    } finally {
      rmSync(temporary, { force: true });
    }
    console.log(`Armed ${id} until ${expires.toISOString()}`);
  }
}

try {
  main();
} catch (error) {
  console.error(`Labtech: ${error.message}`);
  process.exitCode = 1;
}
