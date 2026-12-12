# Labtech v2

Labtech gives a mayor and city crew a shared experiment coordination skill.
Requests and execution attempts live in the city's Beads ledger. A single
cooldown order reminds sessions that explicitly opt in. Coordinators choose
what to run and use the submitter's runner.

## Install in a Beads-enabled Gas City

On a Gas City node with Python 3.9 or later, run from the city root and substitute the
reviewed v2 commit or release for `<v2-version>`.

```sh
gc import add --name labtech https://github.com/jjgarzella/labtech-pack.git \
  --version "<v2-version>"
gc reload
gc skill list
gc order show labtech-reminder
```

Use `sha:<commit>` for a commit pin. Run `gc start` in a fresh city when ready
to start it. The city-level import exposes `labtech.labtech` to the mayor and
crew. Follow the [skill](skills/labtech/SKILL.md) to admit requests, claim them
and record attempts.

## Reminders

The order runs every three hours by default and checks local arm state first.
GC delivers a reminder at a safe idle boundary and requests a wake for a
coordinator that went to sleep normally. If an earlier reminder is still queued,
an eligible sleeping session gets a wake request for the existing notice.

The helper checks the exact session for a hold, quarantine, or wait marker
before calling GC. On GC 1.5.1 this check and the wake are separate operations,
so a hold set in that interval can race with the wake. Disarm prevents future
sends. On receipt, check the arm state in case GC queued the notice earlier.

GC 1.5.1 can record an explicit wake and keep the coordinator asleep while
its `sleep_after_idle` policy suppresses starts. In that case the reminder
stays queued for the session's next run.

Set a different cadence with a city override.

```toml
[[orders.overrides]]
name = "labtech-reminder"
interval = "4h"
```

## Adopt from v1

At cutover, replace the v1 rig import with the v2 city import and use the
existing coordinator's city crew session. Direct fresh submissions to the
city Beads ledger with `labtech-v2-request`. Preserve the old lab book, Beads
records, filesystem ledger, and held experiments in place. Existing records
are historical evidence. Admission to v2 comes from a fresh submission.

The prior agent, formulas, observer, and serial-queue documentation are in
[the v1 archive](reference/v1/README.md). [HISTORY.md](HISTORY.md) records
earlier deployments.

## Checks

The test fixtures also use Node.js.

```sh
gc lint .
node --test tests/reminder.test.mjs
```

To exercise the native ledger and nudge queue, use a disposable running city
with this pack imported and a mayor. Add a crew template with
`scope = "city"` in `agents/coordinator/agent.toml`, then run:

```sh
gc reload
gc session new coordinator --alias labtech-smoke --no-attach
gc session list --json
node /path/to/labtech-pack/tests/city-smoke.mjs MAYOR_SESSION_ID CREW_SESSION_ID
```

Run the smoke script from the disposable city root with the IDs from the
listing. It creates a mock request and two linked attempts, suspends the
fixture crew session, and checks that the reminder preserves its hold.
Use an isolated GC supervisor and Beads store for the fixture. The smoke can
run with `GC_SESSION=fake` so no model session is needed.

For the live and sleeping cases, use a disposable city with the tmux runtime
and a unique socket in `[session]`. Set the mayor and coordinator templates'
`start_command` to `node /path/to/labtech-pack/tests/fixture-console.mjs`.
Set `prompt_mode = "none"` and `process_names = ["node"]` on both templates.
This console records the actual input GC delivers. Set the coordinator's
`sleep_after_idle` to `"15s"` and `wake_mode` to `"resume"`. Use an always-on
mayor and an unattached crew session as above.

```sh
node /path/to/labtech-pack/tests/city-reminder-smoke.mjs MAYOR_SESSION_ID CREW_SESSION_ID
node /path/to/labtech-pack/tests/city-reminder-smoke.mjs MAYOR_SESSION_ID SECOND_CREW_SESSION_ID --pending
```

The script checks input to the live mayor and the native wake request after
idle sleep. Use a fresh, unattached crew session for each invocation. The
pending case seeds a queue-only reminder and verifies that the wake reuses it.
