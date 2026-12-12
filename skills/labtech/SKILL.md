---
name: labtech
description: Coordinate runnable experiment requests through the Labtech v2 Beads queue, record execution attempts, and manage reminders for the coordinating session.
---

# Labtech

## Submit a runnable request

Provide the runnable code and entry point, source revision and inputs, intended
outcome and how to measure it, and the expected resources and runtime. Include
the runner and where it writes logs, receipts and artifacts, if supplied.
Submit one persistent task to the city ledger. Admission to this queue
authorizes execution of the supplied experiment.

```sh
gc bd --city "$GC_CITY" create "Experiment title" \
  --labels labtech-v2-request --body-file request.md --storage-class versioned
```

## Coordinate the queue

Use your actual session ID for ownership. Choose requests, timing and concurrency
using the available resources and what you know about the experiments. A claim
belongs to one request, so different requests can run concurrently.

```sh
gc bd --city "$GC_CITY" ready --label labtech-v2-request
gc bd --city "$GC_CITY" show "$request"
gc bd --city "$GC_CITY" update "$request" --claim --actor "$GC_SESSION_ID"
```

Set `request` to the chosen bead ID. Start only after the atomic claim succeeds.
If someone else wins the claim, continue with other suitable work. Refresh the
request lease while you own a long-running attempt.

```sh
BEADS_ACTOR="$GC_SESSION_ID" gc bd --city "$GC_CITY" heartbeat "$request"
```

Create a persistent child bead **before each execution**, including retries.
Record your session, the actual command and working location, source revision
and run configuration, inputs, and where evidence will land. Put these in
`launch.md` for the example below. Use the supplied runner and durable receipts
when available.

```sh
gc bd --city "$GC_CITY" create "Attempt for $request" --parent "$request" \
  --no-inherit-labels --labels labtech-v2-attempt --storage-class versioned \
  --assignee "$GC_SESSION_ID" --actor "$GC_SESSION_ID" --body-file launch.md
```

Append start and end times, execution disposition and exit status, measured
outcome or why it is unknown, and evidence links. Close the attempt when its
disposition is recorded, whether it succeeded or failed.

```sh
gc bd --city "$GC_CITY" update "$attempt" --actor "$GC_SESSION_ID" \
  --append-notes "$outcome"
gc bd --city "$GC_CITY" close "$attempt" --actor "$GC_SESSION_ID" \
  --reason "$disposition"
```

Use judgment after a problem. For example, correct a path or create a missing
output directory and record the change in a new attempt. Changes to experiment
or measurement logic belong with the submitter. You can retry, release the
request with `gc bd unclaim`, retire and report it, or wait when useful while
serving other suitable requests. Leave enough evidence for the next coordinator
and summarize the final disposition on the request.

## Arm a reminder

Run the sibling helper from this skill's directory inside your coordinating
session. `arm` defaults to 24 hours. Pass the hours you expect to need and
re-arm to extend it across runs, results and useful waits. Disarm when you
finish working the queue.

```sh
python3 reminder.py arm 24
python3 reminder.py status
python3 reminder.py disarm
```

A reminder is a prompt to review the ledger and exercise your judgment. On
receipt, use `status` to confirm that reminders are still armed.
