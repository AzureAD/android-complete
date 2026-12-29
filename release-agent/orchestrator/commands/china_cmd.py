# Copyright (c) Microsoft Corporation. All rights reserved.
"""CLI command `send-china-store-email`: stage signed APKs locally & send owner-approved CodeNGo email."""
from __future__ import annotations

import json
import sys
from typing import Any
from urllib.parse import urlsplit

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
        release_kind=getattr(state, "release_kind", "monthly"),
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


def _stage_for_state(state, orch) -> tuple[str, str, dict[str, Any]]:
    final_auth = (state.pipeline_runs or {}).get("final_auth") or {}
    build_id = str(final_auth.get("authenticator_build_id") or "").strip()
    app_ver = str(final_auth.get("authenticator_version") or "").strip()
    if not build_id or not app_ver:
        raise ValueError("Missing final Authenticator build/version in `pipeline_runs.final_auth`.")
    stable_date = (
        str(getattr(state, "ccd", None) or "").strip()
        or str(getattr(state, "created_at", None) or "")[:10].strip()
        or orch.now_local.date().isoformat()
    )
    staged = CD.stage_china_apks(
        build_id,
        app_ver,
        release_date=stable_date,
    )
    if not staged.get("ok"):
        raise ValueError(
            f"Could not stage signed APKs for build #{build_id}: {staged.get('detail')}"
        )
    return build_id, app_ver, staged


_ALLOWED_SHARE_HOST_SUFFIXES = (
    ".sharepoint.com",
    ".sharepoint-df.com",
    ".blob.core.windows.net",
)
_ALLOWED_SHARE_EXACT_HOSTS = frozenset({
    "1drv.ms",
    "onedrive.live.com",
    "onedrive.cloud.microsoft",
})


def validate_china_share_url(raw_url: str | None) -> str:
    """Validate that `--share-url` is a credential-free HTTPS Microsoft OneDrive/SharePoint/Blob URL."""
    url_txt = str(raw_url or "").strip()
    if not url_txt:
        raise ValueError(
            "Pass `--share-url <https://...>` (OneDrive/SharePoint/Azure Blob sharing link) to preview and send the CodeNGo email."
        )
    if any(ord(ch) <= 32 for ch in url_txt):
        raise ValueError("`--share-url` must not contain whitespace or control characters.")
    parts = urlsplit(url_txt)
    host = (parts.hostname or "").strip().lower()
    if parts.scheme.lower() != "https" or not host or parts.username or parts.password:
        raise ValueError("`--share-url` must be a valid credential-free `https://` URL.")
    if host not in _ALLOWED_SHARE_EXACT_HOSTS and not any(host.endswith(sfx) for sfx in _ALLOWED_SHARE_HOST_SUFFIXES):
        raise ValueError(
            f"`--share-url` host '{host}' is not an allowed Microsoft OneDrive, SharePoint, or Azure Blob host "
            "(expected 1drv.ms, onedrive.live.com, *.sharepoint.com, or *.blob.core.windows.net)."
        )
    return url_txt


def plan_china_store_email(orch, args, *, config_path: str | None = None) -> W.WritePlan:
    """Build the deterministic reviewed `WritePlan` for `send-china-store-email`."""
    share_url = validate_china_share_url(getattr(args, "share_url", None))
    _build_id, _app_ver, staged = _stage_for_state(orch.state, orch)
    eff_cfg = config_path or getattr(args, "config", None) or C.DEFAULT_CONFIG
    plan, _ = _build_plan(
        orch.state,
        share_url=share_url,
        staged=staged,
        config_path=eff_cfg,
    )
    return plan


def _email_from_plan(state, plan: W.WritePlan) -> dict[str, Any]:
    """Reconstruct the exact outbound email payload from the reviewed `WritePlan`."""
    op = plan.operations[0]
    params = dict(plan.parameters)
    target = dict(op.target)
    content = dict(op.content)
    month_year = schedule.target_month_label(state) or str(state.release_id)
    app_ver = str(params.get("app_version") or "").strip()
    share_url = str(params.get("share_url") or content.get("share_url") or "").strip()
    apks = [dict(a) for a in (content.get("apks") or ()) if isinstance(a, dict)]
    subject = str(content.get("subject") or "").strip()
    default_subj, html_body = china_step.compose_china_email(
        month_year=month_year,
        app_version=app_ver,
        share_url=share_url,
        apks=apks,
        owner_name=state.owner_name or state.owner_email,
        subject_prefix="",
        release_kind=getattr(state, "release_kind", "monthly"),
    )
    return {
        "to": list(target.get("to") or ()),
        "cc": list(target.get("cc") or ()),
        "subject": subject or default_subj,
        "html": html_body,
        "share_url": share_url,
        "app_version": app_ver,
        "build_id": str(params.get("build_id") or "").strip(),
        "drop_dir": str(params.get("drop_dir") or "").strip(),
        "apk_count": len(apks),
    }


def cmd_send_china_store_email(args) -> int:
    def _emit(payload: dict[str, Any], code: int = 0) -> int:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return code

    share_url = str(getattr(args, "share_url", None) or "").strip() or None
    if share_url:
        try:
            share_url = validate_china_share_url(share_url)
        except ValueError as exc:
            return _emit({"error": str(exc)}, 1)

    with C.state_lock(args.runs_root, args.release):
        st, orch = C.load_orch(args.runs_root, args.release, args.config)

        # Stage-only preview when share_url hasn't been pasted yet and --execute is not requested.
        if not args.execute and not share_url:
            try:
                _build_id, _app_ver, staged = _stage_for_state(st, orch)
            except ValueError as exc:
                return _emit({"error": str(exc)}, 1)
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

        if not args.execute:
            try:
                _build_id, _app_ver, staged = _stage_for_state(st, orch)
                plan, email_desc = _build_plan(
                    st,
                    share_url=share_url,
                    staged=staged,
                    config_path=args.config,
                )
            except ValueError as exc:
                return _emit({"error": str(exc)}, 1)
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

        if getattr(args, "auto_approve", False):
            return _emit(
                {"error": "send-china-store-email: auto-approval is forbidden; owner confirmation required."},
                1,
            )

        owner = str(st.owner_email or "").strip().casefold()
        reviewer = str(getattr(args, "approved_by", None) or "").strip().casefold()
        if not owner or reviewer != owner:
            return _emit(
                {"error": f"send-china-store-email must be approved by the release owner ({st.owner_email})."},
                1,
            )

        try:
            auth = W.authorize(
                args,
                orch,
                PHASE,
                STEP,
                lambda: plan_china_store_email(orch, args, config_path=args.config),
            )
        except Exception as exc:  # noqa: BLE001
            return _emit({"error": str(exc), "permission_to_execute": False}, 1)

        approved_hash = str(args.review_hash or "")
        email_desc = _email_from_plan(st, auth.plan)
        logical_id = f"partner-china-email:{st.release_id}:{approved_hash.split(':')[-1][:12]}"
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
            executor=getattr(args, "executor", None) or str(args.approved_by or "release-owner"),
            as_of=orch.now_local,
        )
        res0 = results[0] if results else {}
        status_delivery = res0.get("status")
        st2, orch2 = C.load_orch(args.runs_root, args.release, args.config)
        if status_delivery not in ("done", "already_sent"):
            err_msg = (
                f"Failed to send CodeNGo email: {res0.get('error') or res0.get('reason') or status_delivery or 'unknown'}"
            )
            orch2.record_external_step(
                PHASE,
                STEP,
                "attention",
                err_msg,
                execution_id=auth.execution_id,
            )
            C.save_state(st2, args.runs_root, args.release)
            return _emit(
                {
                    "error": err_msg,
                    "delivery": res0,
                    "permission_to_execute": False,
                },
                2 if status_delivery == "uncertain" else 1,
            )

        eff_share_url = email_desc["share_url"]
        app_ver = email_desc["app_version"]
        build_id = email_desc["build_id"]
        note = (
            f"Staged {email_desc['apk_count']} signed APKs ({app_ver}) and emailed CodeNGo "
            f"({', '.join(email_desc['to'])}) with share link."
        )
        orch2.record_external_step(
            PHASE,
            STEP,
            "pass",
            note,
            execution_id=auth.execution_id,
            links=[
                {"name": "China Share Link", "url": eff_share_url},
                {"name": "China OneDrive", "url": coords.link("china_onedrive")},
            ],
            data={
                "drop_dir": email_desc["drop_dir"],
                "share_url": eff_share_url,
                "app_version": app_ver,
                "build_id": build_id,
                "to": email_desc["to"],
                "cc": email_desc["cc"],
                "subject": email_desc["subject"],
                "apk_count": email_desc["apk_count"],
            },
        )
        C.save_state(st2, args.runs_root, args.release)
        C.elog(args.runs_root, args.release).log(
            "china_store_email_sent",
            phase=PHASE,
            step=STEP,
            review_hash=approved_hash,
            share_url=eff_share_url,
            to=email_desc["to"],
            cc=email_desc["cc"],
        )

    return _emit(
        {
            "ok": True,
            "command": "send-china-store-email",
            "release": args.release,
            "phase": PHASE,
            "step": STEP,
            "review_hash": approved_hash,
            "drop_dir": email_desc["drop_dir"],
            "share_url": eff_share_url,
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
