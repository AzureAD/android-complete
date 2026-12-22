"""Direct Python notification delivery CLI command (`deliver-step`)."""
from __future__ import annotations

import json

from orchestrator import cli_common as C
from orchestrator.delivery_runner import (
    deliver_descriptor_items,
    deliver_one_step,
    drain_auto_notifications,
)


def cmd_deliver_step(args) -> int:
    if getattr(args, "as_of", None):
        msg = "deliver-step requires the trusted current clock; --as-of is preview-only"
        if getattr(args, "json", False):
            print(json.dumps({"status": "failed", "error": msg}))
        else:
            print(msg)
        return 1
    try:
        res = deliver_one_step(
            args.runs_root,
            args.release,
            args.config,
            args.phase,
            args.step,
            approved=bool(getattr(args, "approved", False)),
            review_hash=getattr(args, "review_hash", None),
            param=getattr(args, "param", None),
            executor=getattr(args, "executor", None) or "engine-agency-mcp",
        )
    except (ValueError, KeyError, TypeError, OSError, RuntimeError) as exc:
        if getattr(args, "json", False):
            print(json.dumps({"status": "failed", "error": str(exc)}))
        else:
            print(f"deliver-step failed: {exc}")
        return 1

    ok = res.get("status") in ("done", "already_done", "already_sent")
    if getattr(args, "json", False):
        _, orch = C.load_orch(args.runs_root, args.release, args.config)
        print(json.dumps({**res, **C.guided_followup(orch)}))
    else:
        if ok:
            print(f"  [OK] {args.phase}.{args.step}: {res.get('summary') or res.get('status')}")
        else:
            print(f"  [{res.get('status', 'failed').upper()}] {args.phase}.{args.step}: "
                  f"{res.get('error') or res.get('summary')}")
    return 0 if ok else 1


def register(sub) -> None:
    p = sub.add_parser(
        "deliver-step",
        help="Send and record a notification step directly in Python via Agency MCP",
    )
    p.add_argument("--release", required=True)
    p.add_argument("--phase", required=True)
    p.add_argument("--step", required=True)
    p.add_argument("--approved", action="store_true",
                   help="Confirm owner approval when delivering a requires_approval=true step")
    p.add_argument("--review-hash", default=None,
                   help="Exact sha256:<hex> digest from notification preview (required when --approved)")
    p.add_argument("--param", action="append", default=None, metavar="KEY=VALUE")
    p.add_argument("--executor", default="engine-agency-mcp")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_deliver_step)
