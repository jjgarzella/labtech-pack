# Labtech v2

Labtech gives a mayor and city crew a shared experiment coordination skill.
Requests and execution attempts live in the city's Beads ledger. A single
cooldown order reminds sessions that explicitly opt in. Coordinators choose
what to run and use the submitter's runner.

## Install in a Beads-enabled Gas City

On a Gas City node with Node.js, run from the city root and substitute the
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
A session's arm expires after the chosen duration. GC delivers queued reminders
at a safe boundary while the target is running. In GC 1.5.1, `wait-idle` can
wake cold sessions and clear operator holds or cancel waits. Labtech uses
`queue` delivery to preserve those lifecycle decisions. A cold session can
receive its queued reminder when it next runs. An already queued notice can
arrive after disarm or expiry, so check the arm state when it arrives.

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
fixture crew session, and checks that queued delivery preserves that hold.
Use an isolated GC supervisor and Beads store for the fixture. The smoke can
run with `GC_SESSION=fake` so no model session is needed.
