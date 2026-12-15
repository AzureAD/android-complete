# Copyright (c) Microsoft Corporation. All rights reserved.
"""CLI command `send-china-store-email`: stage signed APKs locally & send owner-approved CodeNGo email."""
from __future__ import annotations

import json
import sys
from typing import Any

from orchestrator import cli_common as C
from orchestrator import delivery as D
from orchestrator import schedule
from orchestrator import write_review as W
from steps.partner import china as china_step
from tools import china_drop as CD
from tools.coordinates import coords

PHASE = "partner"
STEP = "china"


def _build_plan(
    state,
    *,
    share_url: str,
    staged: dict[str, Any],
    config_path: str,
) -> tuple[W.WritePlan, dict[str, Any]]:
    final_auth = (state.pipeline_runs or {}).get("final_auth") or {}
    app_ver = str(final_auth.get("authenticator_version") or "").strip()
    build_id = str(final_auth.get("authenticator_build_id") or "").strip()
    month_year = schedule.target_month_label(state) or str(state.release_id)
    to_list, cc_list, prefix, prod_to, prod_cc = china_step.resolve_china_email_targets(
        owner_email=state.owner_email, config_path=config_path
    )
    apks = list(staged.get("apks") or ())
    subject, html_body = china_step.compose_china_email(
        month_year=month_year,
        app_version=app_ver,
        share_url=share_url,
        apks=apks,
        owner_name=state.owner_name or state.owner_email,
        subject_prefix=prefix,
    )
    plan = W.WritePlan(
        command="send-china-store-email",
        parameters={
            "build_id": build_id,
            "app_version": app_ver,
            "drop_dir": str(staged.get("drop_dir") or ""),
            "share_url": share_url,
        },
        operations=(
            W.WriteOperation(
                kind="email.send",
                target={
                    "to": to_list,
                    "cc": cc_list,
                    "intended_to": prod_to,
                    "intended_cc": prod_cc,
                },
                content={
                    "subject": subject,
                    "share_url": share_url,
                    "apk_count": len(apks),
                    "apks": [
                        {"name": a["name"], "size_mb": a["size_mb"], "sha256": a["sha256"]}
                        for a in apks
                    ],
                },
                preconditions={"build_id": build_id, "app_version": app_ver},
            ),
        ),
    )
    email_desc = {
        "to": to_list,
        "cc": cc_list,
        "subject": subject,
        "html": html_body,
    }
    return plan, email_desc


def cmd_send_china_store_email(args) -> int:
    def _emit(payload: dict[str, Any], code: int = 0) -> int:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return code

    share_url = str(getattr(args, "share_url", None) or "").strip() or None
    if share_url and not share_url.lower().startswith("https://"):
        return _emit({"error": "`--share-url` must start with `https://`."}, 1)

    with C.state_lock(args.runs_root, args.release):
        st, orch = C.load_orch(args.runs_root, args.release, args.config)
        final_auth = (st.pipeline_runs or {}).get("final_auth") or {}
        build_id = str(final_auth.get("authenticator_build_id") or "").strip()
        app_ver = str(final_auth.get("authenticator_version") or "").strip()
        if not build_id or not app_ver:
            return _emit(
                {"error": "Missing final Authenticator build/version in `pipeline_runs.final_auth`."},
                1,
            )

        staged = CD.stage_china_apks(
            build_id,
            app_ver,
            release_date=orch.now_local.date().isoformat(),
        )
        if not staged.get("ok"):
            return _emit(
                {
                    "error": f"Could not stage signed APKs for build #{build_id}: {staged.get('detail')}",
                    "staged_drop": staged,
                },
                1,
            )

        # Stage-only preview when share_url hasn't been pasted yet.
        if not share_url:
            if args.execute:
                return _emit(
                    {
                        "error": (
                            f"Signed APKs are staged at `{staged['drop_dir']}`. Upload that folder to "
                            "OneDrive (authapp@outlook.com -> APK Drops) and pass `--share-url <https://...>` "
                            "to preview and send the CodeNGo email."
                        ),
                        "staged_drop": staged,
                    },
                    1,
                )
            return _emit(
                {
                    "command": "send-china-store-email",
                    "release": args.release,
                    "phase": PHASE,
                    "step": STEP,
                    "permission_to_execute": False,
                    "stage_only": True,
                    "staged_drop": staged,
                    "onedrive_url": coords.link("china_onedrive"),
                    "summary": (
                        f"Staged & verified all {len(staged['apks'])} signed APKs at `{staged['drop_dir']}` "
                        f"({'downloaded fresh' if staged.get('downloaded') else 'already on disk'}). "
                        "Upload this folder to OneDrive (authapp@outlook.com -> APK Drops), create an "
                        "'Anyone can view' link, paste it into `share_url`, and click Preview again to review & send."
                    ),
                },
                0,
            )

        plan, email_desc = _build_plan(
            st,
            share_url=share_url,
            staged=staged,
            config_path=args.config,
        )

        if not args.execute:
            prev = W.preview(orch, PHASE, STEP, plan)
            return _emit(
                {
                    **prev,
                    "command": "send-china-store-email",
                    "release": args.release,
                    "phase": PHASE,
                    "step": STEP,
                    "staged_drop": staged,
                    "summary": (
                        f"Ready to email {', '.join(email_desc['to'])}"
                        + (f" (CC {', '.join(email_desc['cc'])})" if email_desc["cc"] else "")
                        + f" with {len(staged['apks'])} verified APKs and link {share_url}."
                    ),
                },
                0,
            )

        if args.auto_approve:
            return _emit(
                {"error": "send-china-store-email: auto-approval is forbidden; owner confirmation required."},
                1,
            )

        try:
            auth = W.authorize(args, orch, PHASE, STEP, lambda: plan)
        except Exception as exc:  # noqa: BLE001
            return _emit({"error": str(exc)}, 1)
        review_hash = auth.review_hash

        logical_id = f"partner-china-email:{st.release_id}:{review_hash.split(':')[-1][:12]}"
        scope = {
            "kind": "phase",
            "phase": PHASE,
            "date": orch.now_local.date().isoformat(),
            "release_matches": {"ccd": st.ccd},
        }
        mail_payload: dict[str, Any] = {
            "to": email_desc["to"],
            "subject": email_desc["subject"],
            "body": email_desc["html"],
            "isHtml": True,
        }
        if email_desc["cc"]:
            mail_payload["cc"] = email_desc["cc"]
        desc = D.descriptor(st, logical_id, scope, "workiq_send_email", mail_payload)
        C.save_state(st, args.runs_root, args.release)

    from orchestrator.delivery_runner import deliver_descriptor_items

    results = deliver_descriptor_items(
        args.runs_root,
        args.release,
        args.config,
        [desc],
        executor=args.executor or "release-owner",
        as_of=orch.now_local,
    )
    res0 = results[0] if results else {}
    if res0.get("status") != "done":
        return _emit(
            {
                "error": f"Failed to send CodeNGo email: {res0.get('error') or res0.get('status', 'unknown')}",
                "delivery": res0,
            },
            1,
        )

    with C.state_lock(args.runs_root, args.release):
        st2, orch2 = C.load_orch(args.runs_root, args.release, args.config)
        note = (
            f"Staged {len(staged['apks'])} signed APKs ({app_ver}) and emailed CodeNGo "
            f"({', '.join(email_desc['to'])}) with share link."
        )
        act = orch2.record_external_step(
            PHASE,
            STEP,
            "done",
            note,
            execution_id=auth.execution_id,
            links=[
                {"name": "China Share Link", "url": share_url},
                {"name": "China OneDrive", "url": coords.link("china_onedrive")},
            ],
            data={
                "drop_dir": staged["drop_dir"],
                "share_url": share_url,
                "app_version": app_ver,
                "build_id": build_id,
                "to": email_desc["to"],
                "cc": email_desc["cc"],
                "subject": email_desc["subject"],
                "apk_count": len(staged["apks"]),
                "last_write_review": {
                    "execution_id": auth.execution_id,
                    "hash": review_hash,
                    "approved_by": auth.approved_by,
                },
            },
        )
        C.save_state(st2, args.runs_root, args.release)
        C.elog(args.runs_root, args.release).log("china_store_email_sent", **act)

    return _emit(
        {
            "ok": True,
            "command": "send-china-store-email",
            "release": args.release,
            "phase": PHASE,
            "step": STEP,
            "review_hash": review_hash,
            "drop_dir": staged["drop_dir"],
            "share_url": share_url,
            "to": email_desc["to"],
            "cc": email_desc["cc"],
            "subject": email_desc["subject"],
            "note": note,
        },
        0,
    )


def register(subparsers) -> None:
    p = subparsers.add_parser(
        "send-china-store-email",
        help="Stage signed APKs locally & send owner-approved China store drop email to CodeNGo",
    )
    p.add_argument("--release", required=True)
    p.add_argument("--share-url", help="HTTPS OneDrive 'Anyone can view' sharing link")
    p.add_argument("--execute", action="store_true")
    p.add_argument("--auto-approve", action="store_true", help="Forbidden; owner approval required")
    W.add_arguments(p)
    p.add_argument("--json", action="store_true", help="JSON output (always JSON)")
    p.set_defaults(func=cmd_send_china_store_email)
