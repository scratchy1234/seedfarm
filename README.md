# Seed Farm

Turn saved links into a ranked research queue, reviewable experiment plans, and evidence-backed decisions. Seed Farm runs locally with Python 3.10+ and uses the standard library at runtime.

## Try it

From the repository root:

```sh
python -m seedfarm demo --out seedfarm-demo
```

Open `seedfarm-demo/board.html` for a complete synthetic walkthrough. The [Pages landing page](docs/index.html) links to the [interactive demo board](docs/board.html). The demo directory must be new or empty.

## Use your own queue

```sh
python -m seedfarm init
python -m seedfarm import examples/bookmarks.example.html
python -m seedfarm capture https://example.org/fixtures --title "Benchmark testing workflow"
python -m seedfarm sieve
python -m seedfarm list
python -m seedfarm board --static
python -m seedfarm serve --port 8765
```

`init` writes editable defaults to `.seedfarm/config.json` and `.seedfarm/goals.json`. Use `--state-dir DIR` before a subcommand to keep queues separate. Artifact and coverage paths are relative to the current working directory. Import accepts Netscape bookmark HTML, JSONL, CSV, and plain URL lists.

- **S0 · Capture** deduplicates equivalent links and source clusters in the inbox.
- **S1 · Sieve** scores against your rules, filters noise, and marks bare links for readback. Use `hydrate SEED` to explicitly fetch a queued source.
- **S2 · Rank** uses score, channel yield, recent discards, and bounded preference adjustments. `tick` can expire stale items and record shadow predictions. Auto-promotion is disabled by default.
- **S3 · Review** binds approval to a specific plan and acceptance to a specific delivery. Run any trial yourself and record what happened.

## Review a plan and delivery

```sh
python -m seedfarm plan SEED
python -m seedfarm review SEED --kind plan
python -m seedfarm review-submit SEED plan-receipt.json
python -m seedfarm decide SEED approve
python -m seedfarm deliver SEED --delivery delivery.json
python -m seedfarm review SEED --kind acceptance
python -m seedfarm review-submit SEED acceptance-receipt.json
python -m seedfarm decide SEED accept --note "Verified the recorded outcome."
```

Replace `SEED` with the ID from `list`. Review commands emit frozen bundles and reviewer instructions. The [receipt examples](examples/) show field structure. Replace example bundle fingerprints and artifact hashes with the current values. Set `plan_gate_required` and `acceptance_review_required` to make those reviews mandatory. `plan --card FILE` accepts a human-authored card. `check-trial FILE` validates its scope object.

The local board stages choices in a draft tray. In serve mode, submit the batch from the board. On a static board, copy JSON to a file and pass it to `apply`. A batch commits only if every decision still matches its revision and any required fingerprint. The Pages fixture contains synthetic revisions you can reproduce with the local demo.

Use `stats`, `bets`, and `audit` to review feedback, related experiments, and premature closures. Use `prior status`, `prior rollback VERSION`, and `prior resume` to inspect or adjust preference learning. Use `export-archive` to write Markdown by category.

## Optional network access

The rule workflow and demo work offline. `hydrate SEED` explicitly reads a public HTTP(S) source, with bounded output and no redirect following. `sieve --llm`, `tick --llm`, `plan --llm`, `review --llm`, and `archive-suggest SEED` can send source material to a chosen OpenAI-compatible endpoint. Configure `SEEDFARM_LLM_BASE_URL`, `SEEDFARM_LLM_MODEL`, and `SEEDFARM_LLM_API_KEY` or `OPENAI_API_KEY`. Loopback endpoints support keyless use. Model output remains a draft or suggestion.

## Development

```sh
python -B -X utf8 -m unittest discover -s tests -v
python -B -X utf8 -m seedfarm demo --pages docs/board.html
git diff --exit-code -- docs/board.html
```

See [Architecture](docs/ARCHITECTURE.md) for the event, decision, and receipt contracts and the [promotion protocol](PROMOTION_PROTOCOL.md) for staged automation. MIT licensed.
