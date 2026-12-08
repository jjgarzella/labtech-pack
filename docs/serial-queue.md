# George's serial queue

`labtech-queue` is a short formula executed by the existing persistent George
session. It reconciles first, reviews explicitly submitted requests, starts at
most one approved request, checkpoints, and returns to conversation and other
assigned work. It never drains George or replaces his other coordination duties.
The `labtech-reconcile` order runs every **12 hours** as an independent bounded
exec observer, so a stale open formula task cannot suppress the next check. It
checkpoints the existing ledger, reports stale unclaimed reconciliation work,
blocked duties explicitly awaiting George review, and uncertain run receipts.
It may nudge George and configured reviewers with Gas City's bounded `immediate`
delivery mode, retaining the native outcome as delivered-but-unverified,
queued-without-delivery, or unknown. A nudge is not proof of execution. A queued
reminder is not duplicated automatically; the observer exposes it in the order
receipt and escalates it to the configured reviewer. The observer never launches,
approves, retries, resumes, or changes held scientific work. George's
`labtech-reconcile` formula remains available for explicit observation work.
Request and completion nudges provide prompt service between ticks.

The scheduled observer uses Gas City's `no_work_gate = true` exec-order contract
and its own filesystem lock. Each native immediate nudge is bounded to 60 seconds;
the order's overall exec limit is 1800 seconds. The configured maxima bound
external command time to 1518 seconds: one 15-second effective-config read;
291 store reads at three seconds each (order history, up to 24 rigs times four
coordinator metadata aliases plus exact assignee in separate active and closed
passes, two lab-book request passes, 24 linked-bead lookups, and 12 workflow
roots with two scoped pause queries each); up to nine immediate nudges at 60
seconds each; and up to 90 seconds for queue host/process probes. The remaining
282 seconds cover process and state handling. The order is pack-scoped; no
city-wide timeout or runtime setting is changed; a city-level
`orders.max_timeout` still caps pack order timeouts. The target does not need to
appear in the reviewer list. Responsibility discovery starts from the
configured coordinator metadata keys (`coordinator`, `gc.coordinator`,
`gasvillage.coordinator`, and `gasvillage.reviewer`), exact direct assignments,
and lab-book request beads, then follows explicit workflow, parent, dependency, delegation, source,
and review-dispatch links. Active owner/request anchors and their reachable roots
and reviews are read before linked closed source/review evidence. Closed owner
history with only an owning-root backlink is terminal and is not expanded, so it
cannot consume active graph or pause budgets. First-time pause discovery follows
`awaiting_review` beads through those linked workflow roots instead of depending
on reviewer metadata that may appear only after resume. An active request without
a structured workflow link is reported as a tracking error. It creates no
formula work roots; the scheduler's
closed order-tracking receipts remain subject to the city's existing tracking
sweep. The observer reads the effective importing-rig configuration and installed
`PACK_DIR`; it does not guess queue, pack, city, rig, or lab-book paths. Its
bounded state and notification receipts live at `queue/watchdog-state.json` and
do not replace the scientific ledger or original coordinator-review records.

The legacy `labtech-tick` formula/order is reference-only for this workflow. Do
not enable it: it selects historical goals and changes scientific parameters.
Neither this installation nor submission resumes held historical work or grants
FunSearch authorization. Old lab books, IDs, pidfiles and logs remain untouched.

## Initialize once per served rig

Use Python 3.9+ on macOS or Linux. Catalog resolution separately needs Python
3.11+ (`tomllib`). Intake needs Git 2.29 or later on the queue process's PATH
to initialize the repository cache with `git init --object-format`.
[Git init documentation](https://git-scm.com/docs/git-init/2.29.0)

Run with absolute paths. The local filesystem must implement POSIX flock and
atomic replace/fsync. A queue is **one host only**; do not put it on NFS,
copy it to a second machine and run there, or bypass it with another dispatcher.
Remote execution needs a separately reviewed host-side ownership/receipt protocol.

```sh
python3 "$LABTECH_PACK/bin/serial_queue.py" --home "$LABTECH_HOME" init \
  --city "$GC_CITY" --rig math-experiments \
  --target math-experiments/labtech.george --lab-book mx-p03 \
  --source-repository 'math-experiments=ssh://git@git.example.com/lab/math-experiments.git' \
  --external-runtime '/absolute/operator-managed/julia=julia' \
  --reviewer gasvillage.mayor --reviewer math-experiments/labtech.george
```

`queue/config.json` pins the machine identity, served rig, explicit gc executable,
George address, lab book and permitted reviewing actors. Initialize is explicit;
reconciliation will not invent or replace a configuration. Existing config refuses
reinitialization. Do not edit config/ledger to clear an occupied slot.

The queue operator registers each source rig's authoritative Git repository with
`--source-repository RIG=URL`. Repeat this option for additional source rigs.
Existing queues can add the equivalent `"source_repositories": {"RIG": "URL"}`
mapping to `queue/config.json` while preserving their current state. Use HTTPS,
an `ssh://` URL, or the absolute path of an operator-controlled local repository.
Use a canonical HTTPS URL that works without redirects, interactive
authentication, or a configured Git credential helper. For private repositories
that require those HTTPS credentials, use SSH with operator-managed authentication
such as an SSH agent. Landing checks use isolated Git configuration and permit
only the configured transport. The queue keeps reusable Git objects under
`queue/source-cache/` and refreshes the relevant upstream refs for each check.

Register each approved executable installed outside the checkout with
`--external-runtime PATH=KIND`. Use an exact absolute executable path maintained
by the operator. Supported kinds are `python` and `julia`. Existing queues can
add the equivalent `"external_runtimes": {"/absolute/runtime": "julia"}` mapping
to `queue/config.json`.

## Submit, review, execute

Create an ordinary persistent request task in the served rig, parented to the
existing lab book and labeled `labtech-request`. Use the task ID as request ID.
Its text names the scope and actual authorization; it is not a new grant itself.
When its implementation or workflow bead is known, register that durable link
before handoff or queue submission. The helper validates the request's parent
and label, verifies the target bead, writes `labtech.workflow_ref` once, and
accepts an identical repeat without changing it:

```sh
python3 "$LABTECH_PACK/bin/serial_queue.py" --home "$LABTECH_HOME" record-workflow \
  --request REQUEST_ID --workflow-rig RIG_NAME --workflow-id WORKFLOW_BEAD_ID
```

The reference uses the form `rig:<rig>/<bead-id>`. A different existing link is
an error and must be reconciled by the request owner; the helper never overwrites
it. Unsubmitted and preparing requests remain visible to George, so record the
workflow reference as soon as the workflow bead exists.

The requesting crew member owns all required code changes and their review.
Finish, review, and land that code before submission. Pin the full landed commit
in `source.revision`. Submission and approval check whether the commit is
reachable from the configured repository's default branch or a published tag.
If the scope names multiple rigs, set `source.rig` to the source repository's
rig and include a scope bead from that rig. When the scope names a single rig,
intake uses that rig by default. Submission refreshes the request hold check
before sealing. Approval checks the authorization bead before contacting the
repository and refreshes both hold checks before publishing approval.

An invalid or unlanded revision returns `code not landed; return to requester`.
The same result applies to open direct blocking dependencies of a scope bead
that are bugs, features, or `mol-polecat-implement` workflows. Intake ignores
closed and tombstoned dependencies and nonblocking links such as tracking and
parent links. Other open blocking dependencies and unreadable dependency data
are reported for scope review. Existing dependency and hold checks still apply
before launch.

Missing repository configuration and failed Git verification produce
`trusted repository verification unavailable`. George reports the failing
operation to the queue operator. Restore access or retry a transient failure
before approving the request.

George tells the requester which revision or prerequisite needs attention and
continues serving runnable requests. A rejected first submission leaves the
spec unsealed, so the requester can correct it and submit under the same request
ID. A rejected approval leaves the sealed request pending review. Once the
prerequisite is resolved, retry approval if the spec is still valid. If the
pinned revision or any other spec field must change, submit a new request.

Other agents submit with `submit --request ID --spec /absolute/spec.json`.
Submission seals input/executable hashes, stores the immutable spec and stable
request/run IDs, links the bead to the ledger, and nudges George. Resubmitting the
same ID/spec is idempotent. A different spec requires a **new request**.

On upgrade, pending requests go through intake at approval, including when an
idempotent resubmission has returned their existing record. Requests already
approved use the recorded authorization and existing preflight checks at launch.
Operators can inspect the approval timestamp to identify requests approved
before the intake check was introduced.

A spec is JSON with these required fields (replace every example value):

```json
{
  "purpose": "Exact authorized experiment and measurement plan",
  "worktree_owner": "agent owning this clean, isolated source checkout",
  "argv": ["/absolute/runtime", "--startup-file=no", "--project=/absolute/owned/worktree", "/absolute/owned/worktree/experiment.jl"],
  "cwd": "/absolute/owned/worktree",
  "source": {"rig": "source-rig", "path": "/absolute/owned/worktree", "revision": "full landed Git commit at HEAD"},
  "runtime": {
    "argv": ["/absolute/runtime", "--version"],
    "expected": "exact approved runtime version",
    "external_executables": ["/absolute/runtime"]
  },
  "parameters": {"seed": 42, "sample_count": 1},
  "inputs": ["/absolute/owned/worktree/experiment.jl", "/absolute/owned/worktree/Project.toml", "/absolute/owned/worktree/Manifest.toml"],
  "scope_beads": [{"rig": "source-rig", "id": "original-task-id"}],
  "env": {"JULIA_NUM_THREADS": "1"}
}
```

Use exact argv. List scripts, input data, project and Manifest files, recipes,
preferences, and files loaded indirectly in `inputs`. Submission and approval
compare the sealed source file hashes against regular files in the pinned commit.
Place authorized external data outside the checkout and name its exact paths
in both `inputs` and `external_inputs`. The queue seals those hashes and
rechecks them before execution.

Name operator-approved runtimes in `runtime.external_executables`. Their
hashes are also sealed and rechecked. Intake checks the command and probe
separately. Each may run an executable from the pinned tree or use a registered
runtime with one of the following command forms.

- Python accepts a sealed script operand from the pinned tree, optionally
  preceded by `-B`, `-I`, or `-u`.
- Julia accepts `--startup-file=no --project=DIR SCRIPT` with a sealed project
  file and script from the pinned tree. Use the actual project directory.
- A version probe may use the runtime with a single `--version` argument.

Relative script and project paths are resolved from `cwd`. Each landed
runner defines the meaning of its own arguments, including which arguments
accept external data. George reviews those arguments and any indirectly loaded
code against the authorization. Land an adapter or harness if an experiment
needs a different runtime invocation.

Source HEAD must match the approved revision and the checkout must be clean,
including untracked files. All input and executable hashes are rechecked before
execution. Use a separate owned worktree when developing source. An already
sealed request that needs new external file declarations or a different pin needs
a new request ID. Runtime probes must be harmless and bounded. For
Julia runs, capture VERSION, active project and loaded dependency sources/image
in the experiment's log; a version string alone cannot prove source/image identity.

`env` records scientific/runtime knobs; credentials are loaded by the rig's
credential seam and never put in spec/argv. The inherited environment's key names
are recorded, not secret values. Pin relevant environment values in `env` or
record a non-secret file/hash evidence reference. Snapshot only non-secret inputs;
never add a credential file to `inputs`. Arbitrary external mutable state is not
made reproducible by a git revision: include the actual data/seed/DB snapshot
references in the authorized request and results.

The executable must remain **foreground** until its experiment finishes. The
supervisor supplies `LABTECH_REQUEST_ID`, `LABTECH_RUN_ID`, `LABTECH_ATTEMPT_ID`
and an absolute `LABTECH_RESULTS_DIR`. Write raw results there, including an
`outcome.json` containing the measured outcome and its evidence/units. For a DB
experiment include a saved before/after snapshot and the goal's baseline/filter/
uniqueness-key computation; never confuse zero rows, an error, and no measurement.
Do not escape the supervisor's group with setsid, daemonize, submit a remote job,
or use asynchronous Kaimon evaluation as the queued command. Those need a reviewed
foreground adapter that waits for the real job and durable results.

George reviews the original authorization, current dependencies and pause records,
exact inputs/source/runtime and measurement plan. Approval is recorded with the
spec digest in the request bead and on disk:

```sh
python3 "$LABTECH_PACK/bin/serial_queue.py" --home "$LABTECH_HOME" approve \
  --request REQUEST --authorization-id AUTHORIZATION --authorization-rig SOURCE_RIG
python3 "$LABTECH_PACK/bin/serial_queue.py" --home "$LABTECH_HOME" run-next
```

Only the configured George identity (`GC_AGENT`) may `run-next`; configured
reviewers may approve/retry/dispose interruptions. Identity checks complement the
normal local trusted workspace and bead permissions; this is not a security
sandbox for malicious shell code. All submitters/reviewers must preserve the
original authorization and holds; a claimed approval is not proof of scope.
The runner rechecks bead approval, original authorization and all scope beads for
blocked/deferred states, unresolved blocking dependencies and explicit hold flags
before reservation and immediately before the experiment starts. Authorization
remains a coordinator judgment; bead text cannot be automatically interpreted.

Serve the formula via the supported routing/claim path, or have George execute its
compiled instructions in response to the nudge. Do not spawn a second George.

## Ledger and serial ownership

`queue/requests/<request>/` holds immutable `spec.json`, initial IDs and submitter,
approval, mutable request lifecycle checkpoint, and notification receipt.
`queue/attempts/<run>.aN/` retains **every attempt** including failures and retries:

- `record.json`: request/run/attempt IDs, previous attempt, owner, source/runtime/
  parameters/spec and approval, host/boot identity and artifact/log locations.
  It is fsynced **before supervisor launch**; the bead launch-owner/path link is
  written before launch too.
- `launch.json`, `identity.json`, `child.json`: launcher/supervisor/child process
  evidence, machine+boot+PID+process-start/command identity. Host migration is never
  interpreted as a local process exit.
- `provenance.json`, `source.patch`, `inputs/`: actual command argv/display/cwd,
  runtime probe/output, source revision/status and input hashes/copies, explicit
  environment knobs. These precede experiment launch. `start.json` records start.
- `stdout.log`, `stderr.log`, `supervisor.log`, `results/`: retained raw evidence.
- `exit.json`: durable end time, exact subprocess return code (negative means
  signal), errors, measured outcome or explicit missing evidence, artifact hashes.
  It precedes the completion nudge. `notification.json` retains delivery failures.

`active.json` reserves the serial slot durably. `serial.lock` is an OS lock held by
the launcher and inherited by supervisor/foreground child. Never unlink either
lock file. A detached Python supervisor uses `start_new_session=True` (no external
`setsid` dependency on Mac) and strips GC session identity markers so agent teardown
does not own the scientific process. It waits for the foreground child and ordinary
same-group descendants before receipt/release. This serializes queued experiments
across George restarts, distinct from `max_active_sessions=1`.

`reconcile` checks receipts/identity and writes `checkpoint.json`. It releases a
finished reservation only with a matching receipt **and** an available process
lock. It never launches or retries. Missing receipt or mismatched identity retains
the reservation as uncertain/interrupted. Quiet logs stay running; an absent PID
alone never establishes success. If gc/beads or source/provenance writes fail before
launch, fail closed; evidence may require review before further work. Do not
restart shared services to repair queue state.

After normal completion, George reviews the measured outcome, updates the request
bead with status/evidence and appends a concise lab-book digest. `completed` in the
queue means process exited zero, not scientific success or request closure. Missing
measurements remain visible for follow-up. The lab book and conversation are not
the run ledger.

## Failure, interruption and retries

Nonzero exits and preflight failures become failed attempts. No automatic retries.
To retry a failed request, record changed conditions and authorization on the
original request/authorization bead, then call `retry` with the same authorization
flags as `approve`. Each new attempt keeps the run ID and links the previous attempt;
completed work cannot be retried through this command. Changed scientific inputs
need a new request/spec. A scope change is never an implicit retry.

For an interrupted supervisor without a receipt, first establish the fate of the
owned process and descendants; never signal or reap an unrelated/reused PID. Record
the reason, process/host/boot evidence and coordinator disposition on the original
bead. `resolve-interrupted --attempt ID --authorization-id ID --authorization-rig
RIG --evidence-file /absolute/review.txt` requires a configured reviewer, an
available serial lock and no remaining known supervisor/process group. It writes
a retained interruption review and an **unknown exit status**, not fabricated
success, then reconciles. A fresh explicit retry still needs a separate command.
Never resolve an explicit work pause by waking a new incarnation or editing queue
state: use the city's original-bead coordinator review/resume workflow first.

Legacy rig dispatch/ping adapters must use this ledger or fail closed. Historical
v1 pidfiles have no machine/start/receipt identity; retain them as evidence. Never
silently adopt/delete them or use their PIDs to determine current-host liveness.

## Validation

`python3 -m unittest discover -s tests -v` uses disposable git repos and fake beads,
with real detached harmless children. It covers serialization across new Queue
instances, failed/retried attempts and links, receipt/outcome evidence, pending
review and explicit holds, input/source changes, cross-host refusal and a killed
supervisor with a surviving foreground child. Live acceptance is one bounded
harmless request through George; no scientific experiment is implied.
