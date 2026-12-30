# Architecture

## State and transitions

```mermaid
stateDiagram-v2
    [*] --> queued: intake
    [*] --> dropped: filter
    [*] --> done: covered
    queued --> planning: research
    queued --> dropped: discard or expire
    queued --> done: archive or existing
    planning --> plan_review: ready
    planning --> dropped: cancel
    plan_review --> planning: revise
    plan_review --> building: approve
    plan_review --> dropped: reject or cancel
    plan_review --> done: archive or existing
    building --> building: deliver
    building --> planning: return
    building --> done: accept
    building --> dropped: cancel
    dropped --> queued: requeue
    done --> queued: requeue
```

`.seedfarm/inbox.jsonl` stores original captures. `seeds.jsonl` is the append-only authority for decisions and transitions. Publication of a batch uses a filesystem lock and atomic replacement of the previous bytes plus the new events. A partial final row is ignored and removed at the next append. Replay ignores duplicate event IDs. Cooldowns use local calendar days. Undo records a new event referring to the latest eligible human action within the configured window.

## Data contracts

An event contains `v` (1), `id` (SHA-1 of seed, verb, and operation key joined by pipes), `ts` (UTC with `+00:00`), `seed`, `ev`, `by` (human, system, or llm), and `data`. Seed IDs encode the first 12 hex digits of the canonical cluster key's SHA-256. Digests over data use UTF-8 JSON with sorted object keys and compact separators.

Decision batches are arrays of objects with `seed`, `action`, and `revision`. Approval and acceptance also require `digest`. Optional action parameters include `note`, `category`, and `covered_by`. Preference decisions use the `@settings` seed and the ledger head as their revision. Rollback adds `version`.

- **Plan review** uses `seedfarm-plan-gate.v1`, a frozen bundle hash, verdict `pass` or `fix`, and one to five structured findings. Changing the card changes the bundle.
- **Delivery** uses `seedfarm-delivery.v1`, a destination, summary, hashed workspace artifacts, explicit `not_run`, and up to three manual checks. `zero_new` requires a real coverage file. An optional commit is checked for the matching Seed-ID trailer.
- **Acceptance** uses `seedfarm-acceptance-audit.v1`, a frozen bundle hash, and per-requirement status, scope confirmation, evidence, and exact quoted spans covering the original non-punctuation text. File evidence must still match its recorded SHA-256. Summary-only evidence downgrades to `unverified`. Unconfirmed scope downgrades `met` to `partial`.

The preference cache tracks versions and a changelog. Learning uses human outcomes, a 21-day half-life, shrinkage, and at least two distinct seeds per feature. Rollback freezes a retained prior version until an explicit resume.

## Network and browser boundaries

The rule workflow, board render, and synthetic demo run offline. Explicit source hydration reads bounded HTML or plain text. Explicit model calls treat excerpts and feedback as untrusted input and validate structured responses. File readback is bounded to workspace-relative paths that resolve to files within the workspace.

The HTTP board binds to loopback and requires a random per-session credential. Requests must have an allowed Host header. Decision posts require JSON, are capped at 256 KiB, and check revisions and digests before recording the batch. Static and served pages embed escaped JSON and render source text as text. Static boards have no session credential. Export a static board only if its captured content and review history are suitable for the intended audience.
