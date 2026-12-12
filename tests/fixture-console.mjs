import { appendFileSync } from 'node:fs';
import { join } from 'node:path';
import { createInterface } from 'node:readline';

const evidence = join(process.env.GC_CITY, '.gc', 'labtech-console.jsonl');
const session = process.env.GC_SESSION_ID;
const record = data => appendFileSync(evidence, JSON.stringify({ session, ...data }) + '\n');
const display = text => process.stdout.write(`\x1b[2J\x1b[3J\x1b[H${text}`);

record({ action: 'started' });
display('❯ ');
let ready;
createInterface({ input: process.stdin }).on('line', line => {
  if (line.includes('Labtech v2 reminder: ')) record({ action: 'input', line });
  if (!ready) display('esc to interrupt\n');
  clearTimeout(ready);
  ready = setTimeout(() => {
    ready = undefined;
    display('❯ ');
  }, 850);
});
