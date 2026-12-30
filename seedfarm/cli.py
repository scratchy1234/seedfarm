"""Seed Farm command-line entry point."""
import argparse
import json
import sys

from . import archive, board, cards, delivery, hydrate, insights, prior, rank, review
from .config import read_json
from .demo import demo
from .importers import capture, import_file
from .ledger import DECISIONS, Ledger
from .sieve import pending, score, sieve


def parser():
    root = argparse.ArgumentParser(prog="seedfarm", description="Local review workflow for saved research ideas.")
    root.add_argument("--state-dir", default=".seedfarm", help="Local state directory")
    commands = root.add_subparsers(dest="command", required=True)
    capture_cmd = commands.add_parser("capture")
    capture_cmd.add_argument("url")
    for field in ("title", "note", "excerpt", "tags", "author"):
        capture_cmd.add_argument("--" + field, default="")
    capture_cmd.add_argument("--source-lane", "--source", default="")
    import_cmd = commands.add_parser("import")
    import_cmd.add_argument("file")
    for name in ("hydrate", "show", "plan", "decide", "deliver", "review", "review-submit", "archive-suggest"):
        commands.add_parser(name).add_argument("seed")
    for name in ("init", "sieve", "tick", "list", "apply", "board", "serve", "stats", "bets", "audit",
                 "prior", "export-archive", "check-trial", "demo"):
        commands.add_parser(name)
    for name in ("sieve", "tick", "plan", "review"):
        commands.choices[name].add_argument("--llm", action="store_true")
    commands.choices["tick"].add_argument("--dry-run", action="store_true")
    commands.choices["plan"].add_argument("--card")
    decide = commands.choices["decide"]
    decide.add_argument("action", choices=sorted(DECISIONS))
    for option in ("revision", "note", "category", "covered-by", "digest"):
        decide.add_argument("--" + option)
    commands.choices["apply"].add_argument("file")
    commands.choices["deliver"].add_argument("--delivery", required=True)
    commands.choices["review"].add_argument("--kind", choices=("plan", "acceptance"), required=True)
    commands.choices["review-submit"].add_argument("file")
    commands.choices["board"].add_argument("--static", action="store_true")
    commands.choices["board"].add_argument("--out")
    commands.choices["serve"].add_argument("--port", type=int, default=8765)
    commands.choices["prior"].add_argument("action", choices=("status", "rollback", "resume"))
    commands.choices["prior"].add_argument("version", nargs="?")
    commands.choices["check-trial"].add_argument("file")
    commands.choices["demo"].add_argument("--out")
    commands.choices["demo"].add_argument("--pages")
    return root


def tick(ledger, *, use_llm=False, dry_run=False):
    if dry_run:
        rows = ledger.view()
        events = ledger.events()
        weights = prior.learn(events, rows, ledger.now(), ledger.config["prior"]["half_life_days"])
        cached = ledger.state / "prior" / "weights.json"
        if cached.is_file() and read_json(cached)["frozen"]:
            weights = read_json(cached)["weights"]
        if not ledger.config["prior"]["enabled"]:
            weights = {}
        ordered = rank.ranked(ledger, events, rows, {"weights": weights})
        return {"dry_run": True, "s1": [score(row, ledger.goals) for row in pending(ledger, rows)],
                "expire": [row["id"] for row in ordered if row["remaining_days"] <= 0],
                "promote_existing": [row["id"] for row in rank.auto_promote_candidates(ledger, ordered, rows)]}

    sieved = sieve(ledger, use_llm=use_llm)
    ordered = rank.ranked(ledger)
    expired, predictions = [], []
    for row in ordered:
        if row["remaining_days"] <= 0:
            ledger.emit(row["id"], "expire", data={"revision": row["revision"]})
            expired.append(row["id"])
        elif not row.get("prediction"):
            prediction = insights.predicted_action(row)
            ledger.emit(row["id"], "prediction", data={"action": prediction, "revision": row["revision"]})
            predictions.append(row["id"])
    promoted = []
    for row in rank.auto_promote_candidates(ledger):
        ledger.emit(row["id"], "research", data={"revision": row["revision"]})
        cards.plan(ledger, row["id"], use_llm=use_llm)
        promoted.append(row["id"])
    return {"sieve": sieved, "expired": expired, "predictions": predictions, "promoted": promoted,
            "prior": prior.status(ledger)["version"]}


def run(args):
    ledger = Ledger(args.state_dir)
    cmd = args.command
    if cmd == "demo":
        return demo(args.out or (None if args.pages else args.state_dir), args.pages)
    if cmd == "init":
        ledger.init()
        return {"initialized": str(ledger.state)}
    if cmd == "capture":
        fields = {key: getattr(args, key) for key in ("title", "note", "excerpt", "tags", "author", "source_lane")}
        return capture(ledger, args.url, **fields)
    if cmd == "import":
        return import_file(ledger, args.file)
    if cmd == "hydrate":
        return hydrate.hydrate(ledger, args.seed)
    if cmd == "sieve":
        return sieve(ledger, use_llm=args.llm)
    if cmd == "tick":
        return tick(ledger, use_llm=args.llm, dry_run=args.dry_run)
    if cmd == "list":
        return [{"seed": row["id"], "status": row["status"], "title": row.get("title", ""),
                 "revision": row["revision"]} for row in ledger.view().values()]
    if cmd == "show":
        return ledger.view()[args.seed]
    if cmd == "plan":
        if args.card and args.llm:
            raise ValueError("Choose a supplied card or a model draft")
        return cards.plan(ledger, args.seed, read_json(args.card) if args.card else None, use_llm=args.llm)
    if cmd == "decide":
        fields = {key: getattr(args, key) for key in ("revision", "note", "category", "covered_by", "digest")
                  if getattr(args, key) is not None}
        return ledger.apply([{"seed": args.seed, "action": args.action, **fields}], require_bindings=False)[0]
    if cmd == "apply":
        return ledger.apply(read_json(args.file))
    if cmd == "deliver":
        return delivery.deliver(ledger, args.seed, read_json(args.delivery))
    if cmd == "review":
        return review.freeze(ledger, args.seed, args.kind, use_llm=args.llm)
    if cmd == "review-submit":
        return review.submit(ledger, args.seed, read_json(args.file))
    if cmd == "archive-suggest":
        return archive.suggest(ledger, args.seed)
    if cmd == "board":
        return {"board": str(board.render(ledger, args.out, static=args.static))}
    if cmd == "serve":
        board.serve(ledger, args.port)
        return None
    if cmd == "stats":
        return {**insights.loop_status(ledger), "shadow": insights.summarize_envelope(ledger.events())}
    if cmd == "bets":
        return insights.cluster_bets(ledger.view(), ledger.goals["mechanism_hints"])
    if cmd == "audit":
        return insights.audit_closures(ledger)
    if cmd == "prior":
        if args.action == "rollback" and not args.version:
            raise ValueError("Rollback requires a version")
        if args.action != "status":
            decision = {"seed": "@settings", "action": args.action}
            if args.version:
                decision["version"] = args.version
            ledger.apply([decision], require_bindings=False)
        return prior.status(ledger)
    if cmd == "export-archive":
        return archive.export_archive(ledger)
    if cmd == "check-trial":
        return cards.check_trial(read_json(args.file))
    raise ValueError("Unknown command")


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        result = run(args)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"seedfarm: {exc}", file=sys.stderr)
        return 1
    if result is not None:
        print(json.dumps(result, ensure_ascii=True, sort_keys=True, indent=2))
    return 0
