"""One prepare/claim/result protocol for notifications; never executes transports."""
from __future__ import annotations

import json

from orchestrator import cli_common as C, delivery as D
from orchestrator.delivery_runner import finish


def prepare(args):
    st, orch = C.load_orch(args.runs_root, args.release, args.config, C.parse_as_of(args))
    if D.prune_progress(orch):
        C.save_state(st, args.runs_root, args.release)
    if args.source == "step":
        from orchestrator.commands.step_action import prepare_step
        out = prepare_step(args, st, orch)
        items = out.get("notifications", [])
    else:
        out, items = {}, []
    for item in items:
        D.offer(orch, item)
    if items or out.get("state_changed"):
        C.save_state(st, args.runs_root, args.release)
    return {"release": args.release, "notifications": [
        D.preview(orch, r) for key, r in st.notification_deliveries.items()
        if (not args.id or args.id == key)
        and (args.id or not D.is_progress_receipt(r))
        and (args.source == "pending" or key in {i["id"] for i in items})],
        **({"reason": out["reason"]} if out.get("reason") else {})}


def cmd_notification(args):
    try:
        if args.operation == "prepare":
            print(json.dumps(prepare(args)))
            return 0
        if getattr(args, "as_of", None):
            raise ValueError("Notification claims/results/finalization require the trusted current clock; --as-of is preview-only")
        st, orch = C.load_orch(args.runs_root, args.release, args.config)
        if args.operation == "claim":
            out = D.claim(orch, args.id, args.hash, args.executor)
            # Permission leaves this process only AFTER durable persistence succeeds.
            C.save_state(st, args.runs_root, args.release)
        elif args.operation == "result":
            receipt = None
            if args.receipt_file:
                with open(args.receipt_file, encoding="utf-8") as fh:
                    receipt = json.load(fh)
            record = st.notification_deliveries.get(args.id)
            if args.outcome == "sent" and record and record.get("status") != "sent":
                D.require_exact_payload_receipt(D.validate_record(orch, record), receipt)
            changed = D.result(orch, args.id, args.execution_id, args.outcome,
                               args.evidence, receipt, args.owner_review)
            if changed:
                C.save_state(st, args.runs_root, args.release)
            # Persist delivery before attempting any domain completion. If this fails,
            # finalize is retryable; transport is never replayed.
            if args.outcome == "sent" and finish(orch, args.id):
                C.save_state(st, args.runs_root, args.release)
            out = {"recorded": changed, "status": st.notification_deliveries[args.id]["status"]}
        else:
            changed = finish(orch, args.id)
            if changed:
                C.save_state(st, args.runs_root, args.release)
            out = {"finalized": changed}
        if D.prune_progress(orch):
            C.save_state(st, args.runs_root, args.release)
        print(json.dumps(out))
        return 0
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(json.dumps({"error": str(exc), "permission_to_send": False}))
        return 1


def register(sub):
    parser = sub.add_parser("notification", help="Durable per-channel notification delivery")
    operations = parser.add_subparsers(dest="operation", required=True)
    for op in ("prepare", "claim", "result", "finalize"):
        p = operations.add_parser(op)
        p.add_argument("--release", required=True)
        p.add_argument("--id", required=op != "prepare")
        if op == "prepare":
            p.add_argument("--as-of", default=None, help="Preview clock only; cannot authorize a send")
            p.add_argument("--source", choices=("pending", "step"),
                           default="pending")
            p.add_argument("--phase", default="preflight")
            p.add_argument("--step")
            p.add_argument("--param", action="append", default=[])
            p.add_argument("--force", action="store_true", help="Cadence only; never stop/dedup bypass")
            p.add_argument("--send-to", default=None)
        if op == "claim":
            p.add_argument("--hash", required=True)
            p.add_argument("--executor", required=True)
        if op == "result":
            p.add_argument("--execution-id", required=True)
            p.add_argument("--outcome", choices=("sent", "not_sent", "uncertain"), required=True)
            p.add_argument("--evidence", required=True)
            p.add_argument("--receipt-file")
            p.add_argument("--owner-review", action="store_true",
                           help="Explicit owner review after original runner stopped; include evidence")
        p.set_defaults(func=cmd_notification)
