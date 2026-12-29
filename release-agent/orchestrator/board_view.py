# Copyright (c) Microsoft Corporation. All rights reserved.
"""Structured Mission Control board projection (`build_board_snapshot`).

Pure read-only projection over `Orchestrator` state, `pipeline_runs`, `versions`,
`ReadinessGate`, and `HandlerCatalog`. Respects `test_architecture.py` boundaries
(imports only `orchestrator.*`, never `orchestrator.commands` or `steps.*` submodules).
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from typing import Any

from orchestrator import diagnosis as DIAG
from orchestrator import drain as drain_mod
from orchestrator import environment as env_mod
from orchestrator import evidence_store
from orchestrator import knowledge as know_mod
from orchestrator import notifications as notif_mod
from orchestrator import remediation as remed_mod
from orchestrator import schedule
from orchestrator import status_email as status_email_mod
from orchestrator import workflow_composer
from orchestrator.handler_contracts import HookRole
from orchestrator.release_contract import HoldKind
from orchestrator.workflow import StepKind
from tools import pipelines as P
from tools import testplans as TP
from tools.coordinates import coords


ADO_ENG_BUILD_URL = "https://identitydivision.visualstudio.com/Engineering/_build/results?buildId="
ADO_ONE_BUILD_URL = "https://msazure.visualstudio.com/One/_build/results?buildId="


def _eng_url(run_id: Any) -> str | None:
    s = str(run_id or "").strip()
    return f"{ADO_ENG_BUILD_URL}{s}" if s and s.isdigit() else None


def _one_url(run_id: Any) -> str | None:
    s = str(run_id or "").strip()
    return f"{ADO_ONE_BUILD_URL}{s}" if s and s.isdigit() else None


def _latest_rc(pipeline_summary: dict[str, Any]) -> dict[str, Any]:
    rcs = pipeline_summary.get("rcs")
    if isinstance(rcs, list) and rcs:
        last = rcs[-1]
        if isinstance(last, dict):
            return last
    return {}


_PASS_RATE_CHIP_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}


def _pass_rate_chip(lane: dict[str, Any] | None, label_prefix: str) -> dict[str, Any]:
    if not isinstance(lane, dict) or not lane.get("run_id"):
        return {"label": f"{label_prefix}: Pending", "tone": "muted", "run_id": None, "url": None}
    rid = str(lane["run_id"])
    url = lane.get("url") or _eng_url(rid)
    complete = lane.get("complete")
    failed_cnt = int(lane.get("failed_stages_count") or len(lane.get("failed_stages") or ()))
    tests = lane.get("tests") if isinstance(lane.get("tests"), dict) else {}
    cache_key = (
        label_prefix,
        rid,
        url,
        complete,
        failed_cnt,
        len(lane.get("never_ran") or ()),
        tests.get("total"),
        tests.get("passed"),
        tests.get("failed"),
        tests.get("category_basis"),
        len(tests.get("suites") or ()) if isinstance(tests.get("suites"), list) else None,
        str(tests.get("categories")) if isinstance(tests.get("categories"), dict) else None,
    )
    cached_chip = _PASS_RATE_CHIP_CACHE.get(cache_key)
    if cached_chip is not None:
        return dict(cached_chip)

    if isinstance(tests.get("suites"), list) and tests.get("category_basis") != P.TEST_CATEGORY_BASIS:
        try:
            from tools.pipelines.test_evidence import report_snapshot
            tests = (report_snapshot(lane).get("tests") or {})
        except ValueError:
            pass
    ui_pct: float | None = None
    ui_failed: int | None = None
    if isinstance(tests, dict) and tests.get("categories"):
        try:
            ui = P.ui_stress_counts(tests)
            if ui.get("total", 0) > 0:
                ui_pct = round(100.0 * ui["passed"] / ui["total"], 1)
                ui_failed = ui["failed"]
        except ValueError:
            pass
    if ui_pct is None:
        passed = tests.get("passed")
        total = tests.get("total")
        if isinstance(passed, int) and isinstance(total, int) and total > 0:
            ui_pct = round(100.0 * passed / total, 1)
            ui_failed = total - passed
    threshold = float(coords.gate("rc_ui_pass_pct"))
    if complete is False:
        never_ran = lane.get("never_ran") or []
        if never_ran or failed_cnt > 0:
            out_chip = {"label": f"{label_prefix} #{rid} Aborted", "tone": "danger", "run_id": rid, "url": url}
        else:
            out_chip = {"label": f"{label_prefix} #{rid} Running", "tone": "active", "run_id": rid, "url": url}
    elif ui_pct is not None:
        if ui_pct < threshold:
            out_chip = {"label": f"{label_prefix} #{rid} (UI {ui_pct:g}%)", "tone": "danger", "run_id": rid, "url": url}
        elif (ui_failed or 0) > 0 or failed_cnt > 0:
            out_chip = {"label": f"{label_prefix} #{rid} (UI {ui_pct:g}%)", "tone": "warn", "run_id": rid, "url": url}
        else:
            out_chip = {"label": f"{label_prefix} #{rid} (UI {ui_pct:g}%) ✔", "tone": "ok", "run_id": rid, "url": url}
    elif failed_cnt > 0:
        out_chip = {"label": f"{label_prefix} #{rid} ({failed_cnt} fail)", "tone": "danger", "run_id": rid, "url": url}
    else:
        out_chip = {"label": f"{label_prefix} #{rid} ✔", "tone": "ok", "run_id": rid, "url": url}

    if len(_PASS_RATE_CHIP_CACHE) > 256:
        _PASS_RATE_CHIP_CACHE.clear()
    _PASS_RATE_CHIP_CACHE[cache_key] = dict(out_chip)
    return out_chip


def _card_envelope(
    card_id: str,
    kind: str,
    title: str,
    *,
    chip: dict[str, Any] | None = None,
    rc_iteration: Any = None,
    primary: str | None = None,
    url: str | None = None,
    lanes: list[dict[str, Any]] | None = None,
    items: list[dict[str, Any]] | None = None,
    rings: list[dict[str, Any]] | None = None,
    artifacts: list[dict[str, Any]] | None = None,
    sub: str = "",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    card: dict[str, Any] = {
        "id": card_id,
        "kind": kind,
        "title": title,
        "chip": chip,
        "rc_iteration": rc_iteration,
        "primary": primary,
        "url": url,
        "lanes": list(lanes or ()),
        "items": list(items or ()),
        "rings": list(rings or ()),
        "artifacts": list(artifacts or ()),
        "sub": sub,
    }
    if extra:
        card.update(extra)
    return card


def _build_top_cards(orch, pipeline_summary: dict[str, Any], selection) -> list[dict[str, Any]]:
    st = orch.state
    orch_run = pipeline_summary.get("orchestrator") if isinstance(pipeline_summary.get("orchestrator"), dict) else {}
    final_run = pipeline_summary.get("final") if isinstance(pipeline_summary.get("final"), dict) else {}
    final_auth = pipeline_summary.get("final_auth") if isinstance(pipeline_summary.get("final_auth"), dict) else {}
    rc = _latest_rc(pipeline_summary)
    raw_rc = _latest_rc(st.pipeline_runs if isinstance(st.pipeline_runs, dict) else {})
    ecs_lane = raw_rc.get("ecs") if isinstance(raw_rc.get("ecs"), dict) and raw_rc.get("ecs") else (
        rc.get("ecs") if isinstance(rc.get("ecs"), dict) else {}
    )
    local_lane = raw_rc.get("local") if isinstance(raw_rc.get("local"), dict) and raw_rc.get("local") else (
        rc.get("local") if isinstance(rc.get("local"), dict) else {}
    )
    auth_lane = rc.get("auth") if isinstance(rc.get("auth"), dict) else {}
    auth_build_obj = auth_lane.get("build") if isinstance(auth_lane.get("build"), dict) else auth_lane
    auth_test = auth_lane.get("test") if isinstance(auth_lane.get("test"), dict) else {}

    from orchestrator.pipeline_schema import resolve_release_versions

    resolved_vers = resolve_release_versions(st.versions, pipeline_summary)
    broker_ver = resolved_vers["broker"]
    msal_ver = resolved_vers["msal"]
    common_ver = resolved_vers["common"]
    auth_ver = resolved_vers["authenticator_version"]
    auth_branch = resolved_vers["authenticator_branch"]

    # 1. Release Orchestrator Pipeline
    orch_id = str(final_run.get("orchestrator_run_id") or orch_run.get("run_id") or "").strip() or None
    parked_val = orch_run.get("parked")
    finalize_phase = selection.find_phase("finalize")
    if final_run.get("orchestrator_run_id") and finalize_phase and finalize_phase.complete:
        orch_chip = {"text": "Finalized", "tone": "ok"}
    elif orch_id and parked_val:
        parked_txt = f"Parked ({parked_val})" if isinstance(parked_val, str) and parked_val.strip() else "Parked"
        orch_chip = {"text": parked_txt, "tone": "ok"}
    elif orch_id:
        orch_chip = {"text": "Active", "tone": "active"}
    else:
        orch_chip = {"text": "Pending", "tone": "muted"}

    card_orchestrator = _card_envelope(
        "orchestrator_pipeline",
        "metric",
        "Release Orchestrator",
        chip=orch_chip,
        rc_iteration=rc.get("rc"),
        primary=f"#{orch_id}" if orch_id else "Not yet triggered",
        url=_eng_url(orch_id),
        sub=auth_branch or f"CCD {st.ccd or 'TBD'}",
    )

    # 2. MRWP (Local & ECS) + Current Version (N)
    if (getattr(st, "release_kind", "monthly") or "monthly") == "hotfix" and "sdk" in (getattr(st, "targets", None) or ()):
        hf_ecs_rec = st.get_step("sdk_hotfix_rc", "mrwp_ecs")
        hf_loc_rec = st.get_step("sdk_hotfix_rc", "mrwp_local")
        hf_ecs_d = hf_ecs_rec.data if isinstance(hf_ecs_rec.data, dict) else {}
        hf_loc_d = hf_loc_rec.data if isinstance(hf_loc_rec.data, dict) else {}

        def _hf_mrwp_chip(rec, d: dict, label: str) -> dict[str, Any]:
            bid = d.get("build_id")
            url = d.get("url")
            ts = d.get("test_summary") if isinstance(d.get("test_summary"), dict) else {}
            pct = ts.get("pass_rate_pct")
            if rec.status == "blocked":
                return {"label": f"{label}: Failed" + (f" ({pct:.1f}%)" if isinstance(pct, (int, float)) else ""), "tone": "danger", "url": url}
            if rec.status == "in_flight":
                return {"label": f"{label}: Running" + (f" #{bid}" if bid else ""), "tone": "active", "url": url}
            if rec.status == "done":
                return {"label": f"{label}: Passed" + (f" ({pct:.1f}%)" if isinstance(pct, (int, float)) else ""), "tone": "ok", "url": url}
            return {"label": f"{label}: Pending", "tone": "muted", "url": url}

        ecs_chip = _hf_mrwp_chip(hf_ecs_rec, hf_ecs_d, "ECS")
        local_chip = _hf_mrwp_chip(hf_loc_rec, hf_loc_d, "Local")
        hf_rc_num = hf_ecs_d.get("rc") or hf_loc_d.get("rc")
        hf_ver_badge = broker_ver or msal_ver or common_ver
        card_mrwp = _card_envelope(
            "mrwp",
            "lanes",
            "MRWP (Local & ECS)",
            chip={"text": f"HF{hf_rc_num}" if hf_rc_num else (f"v: {hf_ver_badge}" if hf_ver_badge else "Pending"), "tone": "version"},
            rc_iteration=hf_rc_num,
            lanes=[local_chip, ecs_chip],
            sub=f"Engineering #{coords.pipeline_def('mrwp')}",
        )
    else:
        ecs_chip = _pass_rate_chip(ecs_lane, "ECS")
        local_chip = _pass_rate_chip(local_lane, "Local")
        rc_num = rc.get("rc")
        card_mrwp = _card_envelope(
            "mrwp",
            "lanes",
            "MRWP (Local & ECS)",
            chip={"text": f"RC{rc_num}", "tone": "active"} if rc_num is not None else {"text": "Pending", "tone": "muted"},
            rc_iteration=rc_num,
            lanes=[ecs_chip, local_chip],
        )

    # 3. Authenticator Build Pipeline for ECS
    auth_build_id = str(
        final_auth.get("authenticator_build_id")
        or auth_build_obj.get("run_id")
        or auth_test.get("apk_build_id")
        or ""
    ).strip() or None
    auth_step_rec = st.get_step("build_verify", "auth_ecs")
    if auth_step_rec.status == "blocked":
        ab_chip = {"text": "Blocked", "tone": "danger"}
    elif auth_step_rec.status == "in_flight":
        ab_chip = {"text": "Building", "tone": "active"}
    elif final_auth.get("authenticator_build_id"):
        ab_chip = {"text": "GA Build", "tone": "ok"}
    elif auth_build_id:
        ab_chip = {"text": "RC Ready", "tone": "ok"}
    else:
        ab_chip = {"text": "Pending", "tone": "muted"}

    card_auth_build = _card_envelope(
        "auth_build_ecs",
        "metric",
        "Auth Build (ECS)",
        chip=ab_chip,
        rc_iteration=rc.get("rc"),
        primary=f"#{auth_build_id}" if auth_build_id else "—",
        url=auth_lane.get("url") or _one_url(auth_build_id),
        sub=(f"{auth_ver} · {auth_branch}" if auth_ver and auth_branch else (auth_ver or auth_branch or "Awaiting RC Build")),
    )

    # 4. Authenticator UI Testing Pipeline
    ui_run_id = str(auth_test.get("run_id") or auth_test.get("build_id") or "").strip() or None
    ui_rec = st.get_step("build_verify", "auth_ecs_ui")
    suites = auth_test.get("suites") if isinstance(auth_test.get("suites"), dict) else {}
    suite_parts: list[str] = []
    suite_chips: list[dict[str, str]] = []
    any_suite_below_90 = False
    any_suite_warn = False
    auth_thr = float(coords.gate("auth_ui_pass_pct"))
    for s_name in P.AUTH_UI_SUITES:
        s_val = suites.get(s_name)
        short = "E2E" if "uiautomator" in s_name.lower() or "e2e" in s_name.lower() else "Monthly"
        if isinstance(s_val, dict):
            p = s_val.get("passed")
            t = s_val.get("total")
            if isinstance(p, int) and isinstance(t, int) and t > 0:
                pct = round(100.0 * p / t, 1)
                if pct < auth_thr:
                    any_suite_below_90 = True
                    tone = "danger"
                elif p < t:
                    any_suite_warn = True
                    tone = "warn"
                else:
                    tone = "ok"
                suite_parts.append(f"{short} {pct:g}%")
                suite_chips.append({"label": f"{short} {pct:g}%", "tone": tone})
            elif ui_run_id:
                any_suite_below_90 = True
                suite_parts.append(f"{short} no result")
                suite_chips.append({"label": f"{short}: no result", "tone": "danger"})
    if ui_rec.status == "blocked" or any_suite_below_90:
        ui_chip = {"text": "Attention", "tone": "danger"}
    elif ui_rec.status == "in_flight":
        ui_chip = {"text": "Running", "tone": "active"}
    elif ui_rec.status == "done" or ui_run_id:
        ui_chip = {"text": "Passed" if not any_suite_warn else "≥90% Pass", "tone": "ok" if not any_suite_warn else "warn"}
    else:
        ui_chip = {"text": "Pending", "tone": "muted"}

    card_auth_ui = _card_envelope(
        "auth_ui_testing",
        "lanes",
        "Auth UI Testing",
        chip=ui_chip,
        rc_iteration=rc.get("rc"),
        primary=f"#{ui_run_id}" if ui_run_id else "—",
        url=auth_test.get("url") or _one_url(ui_run_id),
        lanes=suite_chips,
        sub=" · ".join(suite_parts) if suite_parts else (ui_rec.note[:48] if ui_rec.note else "Depends on Auth ECS"),
    )

    # 5. Bug Bash (Broker Test Plan, Authenticator Suite & Bound Teams Meeting Chat)
    from urllib.parse import parse_qs, quote, unquote, urlparse

    broker_rec = st.get_step("bug_bash", "clone_plans_broker")
    broker_data = broker_rec.data if isinstance(broker_rec.data, dict) else {}
    broker_plan_id = broker_data.get("plan_id")
    broker_url = TP.plan_web_url(broker_plan_id) if broker_plan_id else None
    if not broker_url and broker_rec.links:
        broker_url = next((l.get("url") for l in broker_rec.links if isinstance(l, dict) and l.get("url")), None)
    if broker_plan_id:
        bb_broker_chip = {
            "label": "Broker Test Plan ↗",
            "tone": "danger" if broker_rec.status == "blocked" else "ok",
            "url": broker_url,
            "title": f"Broker Test Plan #{broker_plan_id}",
        }
    elif broker_rec.status == "blocked":
        bb_broker_chip = {"label": "Broker Test Plan: Blocked", "tone": "danger", "url": None}
    elif broker_rec.status in ("running", "in_flight"):
        bb_broker_chip = {"label": "Broker Test Plan: Cloning…", "tone": "active", "url": None}
    else:
        bb_broker_chip = {"label": "Broker Test Plan: Pending", "tone": "muted", "url": None}

    auth_rec = st.get_step("bug_bash", "clone_plans_auth")
    auth_data = auth_rec.data if isinstance(auth_rec.data, dict) else {}
    auth_plan_id = auth_data.get("plan_id") or TP.AUTH_PLAN
    auth_suite_id = auth_data.get("suite_id")
    auth_suite_url = TP.plan_web_url(auth_plan_id, auth_suite_id) if auth_suite_id else None
    if not auth_suite_url and auth_rec.links:
        auth_suite_url = next((l.get("url") for l in auth_rec.links if isinstance(l, dict) and l.get("url")), None)
    if auth_suite_id:
        bb_auth_chip = {
            "label": "Auth Test Plan ↗",
            "tone": "danger" if auth_rec.status == "blocked" else "ok",
            "url": auth_suite_url,
            "title": f"Authenticator Suite #{auth_suite_id}",
        }
    elif auth_rec.status == "blocked":
        bb_auth_chip = {"label": "Auth Test Plan: Blocked", "tone": "danger", "url": None}
    elif auth_rec.status in ("running", "in_flight"):
        bb_auth_chip = {"label": "Auth Test Plan: Creating…", "tone": "active", "url": None}
    else:
        bb_auth_chip = {"label": "Auth Test Plan: Pending", "tone": "muted", "url": None}

    rel_targets_set = set(getattr(st, "targets", None) or ("sdk", "authenticator"))
    has_sdk_t = "sdk" in rel_targets_set
    has_auth_t = "authenticator" in rel_targets_set

    bb_phase_def = orch.workflow.phase("bug_bash")
    bb_phase_ready = selection.find_phase("bug_bash")
    bb_statuses = [st.get_step("bug_bash", s.id).status for s in (bb_phase_def.steps if bb_phase_def else [])]
    upd_rec = st.get_step("bug_bash", "bugbash_updates")
    upd_data = upd_rec.data if isinstance(upd_rec.data, dict) else {}
    bb_done, bb_total = upd_data.get("done"), upd_data.get("total")
    ui_fill_rec = st.get_step("bug_bash", "ui_test_status")
    suites_ready = bool((broker_plan_id or not has_sdk_t) and (auth_suite_id or not has_auth_t))
    if bb_phase_ready and bb_phase_ready.complete:
        bb_chip = {"text": "Signed Off", "tone": "ok"}
    elif any(x == "blocked" for x in bb_statuses):
        bb_chip = {"text": "Blocked", "tone": "danger"}
    elif isinstance(bb_done, int) and isinstance(bb_total, int) and bb_total > 0:
        bb_chip = {"text": f"{bb_done}/{bb_total} Done", "tone": "ok" if bb_done >= bb_total else "active"}
    elif ui_fill_rec.status == "done":
        bb_chip = {"text": "Results Filled", "tone": "ok"}
    elif suites_ready and (broker_plan_id or auth_suite_id):
        bb_chip = {"text": "Suites Ready", "tone": "ok"}
    elif broker_plan_id or auth_suite_id or any(x in ("running", "in_flight") for x in bb_statuses):
        bb_chip = {"text": "In Progress", "tone": "active"}
    else:
        bb_chip = {"text": "Pending", "tone": "muted"}

    chat_rec = st.get_step("bug_bash", "activate_chat")
    chat_data = chat_rec.data if isinstance(chat_rec.data, dict) else {}
    bound_chat_id = str(chat_data.get("chat_id") or "").strip()
    meeting_meta = chat_data.get("meeting") if isinstance(chat_data.get("meeting"), dict) else {}
    invite_rec = st.get_step("bug_bash", "send_invite")
    if bound_chat_id and chat_rec.status == "done":
        explicit_link = str(meeting_meta.get("chat_link") or "").strip()
        if explicit_link.startswith("https://"):
            bb_chat_url = explicit_link
        else:
            tid = "72f988bf-86f1-41af-91ab-2d7cd011db47"
            join_u = str(meeting_meta.get("join_url") or (chat_data.get("invite") or {}).get("join_url") or "")
            if join_u:
                try:
                    ctx_raw = (parse_qs(urlparse(join_u).query).get("context") or [""])[0]
                    if ctx_raw:
                        import json as _json
                        tid = str(_json.loads(unquote(ctx_raw)).get("Tid") or tid)
                except Exception:  # noqa: BLE001
                    pass
            bb_chat_url = f"https://teams.microsoft.com/l/chat/{quote(bound_chat_id, safe='')}/0?tenantId={quote(tid, safe='')}"
        bb_chat_chip = {
            "label": "💬 Teams Chat ↗",
            "tone": "ok",
            "url": bb_chat_url,
        }
    elif chat_rec.status == "blocked":
        bb_chat_chip = {"label": "Chat: Blocked", "tone": "danger", "url": None}
    elif invite_rec.status == "done":
        bb_chat_chip = {"label": "Chat: Activate", "tone": "active", "url": None}
    else:
        bb_chat_chip = {"label": "Chat: Pending", "tone": "muted", "url": None}

    bb_lanes = []
    if has_sdk_t:
        bb_lanes.append(bb_broker_chip)
    if has_auth_t:
        bb_lanes.append(bb_auth_chip)
    bb_lanes.append(bb_chat_chip)

    card_bug_bash = _card_envelope(
        "bug_bash_suites",
        "lanes",
        "Bug Bash",
        chip=bb_chip,
        lanes=bb_lanes,
        sub="Awaiting Phase 3" if not (broker_plan_id or auth_suite_id or bound_chat_id) else "",
    )

    # Authenticator Branches card (for Authenticator hotfix & Authenticator-only regular runs)
    is_auth_regular = (getattr(st, "release_kind", "monthly") or "monthly") == "monthly" and not has_sdk_t
    hf_meta = st.hotfix if isinstance(st.hotfix, dict) else {}
    cut_rec = (
        st.get_step("build_verify", "cut_branches")
        if orch.workflow.step("build_verify", "cut_branches") is not None
        else st.get_step("hotfix_prep", "cut_branches")
    )
    cut_data = cut_rec.data if isinstance(cut_rec.data, dict) else {}
    hf_source = str(cut_data.get("source_branch") or hf_meta.get("source_branch") or ("working" if is_auth_regular else "")).strip()
    ri_rec = st.get_step("finalize", "cut_ri_branch")
    ri_data = ri_rec.data if isinstance(ri_rec.data, dict) else {}
    rel_br = str(cut_data.get("release_branch") or auth_branch or "").strip()
    wrk_br = str(cut_data.get("working_branch") or (f"working-{rel_br}" if rel_br.startswith("release/") else "")).strip()
    ri_br = str(ri_data.get("ri_branch") or (f"release-integration/{rel_br[len('release/'):]}" if rel_br.startswith("release/") else "")).strip()
    defer_rel = bool(cut_data.get("defer_release_branch") or is_auth_regular)
    rel_created = ri_rec.status == "done" if defer_rel else cut_rec.status == "done"
    if cut_rec.status == "blocked" or ri_rec.status == "blocked":
        hf_chip = {"text": "Blocked", "tone": "danger"}
    elif cut_rec.status == "done" and ri_rec.status == "done":
        hf_chip = {"text": "All Cut", "tone": "ok"}
    elif cut_rec.status == "done":
        hf_chip = {"text": "Working Cut" if defer_rel else "Cut", "tone": "ok"}
    elif cut_rec.status in ("running", "in_flight"):
        hf_chip = {"text": "Cutting…", "tone": "active"}
    else:
        hf_chip = {"text": "Pending", "tone": "muted"}
    ri_not_needed = ri_rec.status == "done" and ri_data.get("integration_needed") is False
    hf_lanes = [
        {
            "label": (
                f"{rel_br} ↗"
                if (rel_br and rel_created)
                else (f"{rel_br} (at freeze)" if (rel_br and defer_rel and cut_rec.status == "done") else (rel_br or "release/*: Pending"))
            ),
            "tone": "ok" if rel_created else ("danger" if (ri_rec.status == "blocked" if defer_rel else cut_rec.status == "blocked") else "muted"),
            "url": P.auth_branch_url(rel_br) if (rel_br and rel_created) else None,
            "title": f"Release branch: {rel_br}" if rel_br else "Authenticator release branch",
        },
        {
            "label": f"{wrk_br} ↗" if (wrk_br and cut_rec.status == "done") else (wrk_br or "working-release/*: Pending"),
            "tone": "ok" if cut_rec.status == "done" else ("danger" if cut_rec.status == "blocked" else "muted"),
            "url": P.auth_branch_url(wrk_br) if (wrk_br and cut_rec.status == "done") else None,
            "title": f"Working branch: {wrk_br}" if wrk_br else "Authenticator working-release branch",
        },
        {
            "label": "RI: Not needed ✔" if ri_not_needed else (f"{ri_br} ↗" if (ri_br and ri_rec.status == "done") else "RI: Pending"),
            "tone": "ok" if ri_rec.status == "done" else ("danger" if ri_rec.status == "blocked" else "muted"),
            "url": None if ri_not_needed else (P.auth_branch_url(ri_br) if (ri_br and ri_rec.status == "done") else None),
            "title": "No RC cherry-picks to integrate back to working" if ri_not_needed else (f"Release integration branch: {ri_br}" if ri_br else "Release integration branch"),
        },
    ]
    card_hotfix_branches = _card_envelope(
        "hotfix_branches",
        "lanes",
        "Auth Branches" if is_auth_regular else "Hotfix Branches",
        chip=hf_chip,
        lanes=hf_lanes,
        sub=f"Source: {hf_source}" if hf_source else "Awaiting branch cut",
    )

    # SDK Hotfix Pipeline card (Engineering #3033, when "sdk" target is selected on a hotfix)
    sdk_pipe_info = (st.pipeline_runs or {}).get("sdk_hotfix") if isinstance(st.pipeline_runs, dict) else {}
    sdk_pipe_info = sdk_pipe_info if isinstance(sdk_pipe_info, dict) else {}
    sdk_hf_meta = st.hotfix if isinstance(st.hotfix, dict) else {}
    sdk_run_id = str(sdk_pipe_info.get("run_id") or sdk_hf_meta.get("sdk_hotfix_run_id") or "").strip() or None
    sdk_pub_verify = st.get_step("sdk_hotfix_publish", "verify_publication")
    sdk_prep_trigger = st.get_step("sdk_hotfix_prep", "trigger_pipeline")
    sdk_phase_steps = [
        st.get_step(p_id, s_id).status
        for p_id in ("sdk_hotfix_prep", "sdk_hotfix_rc", "sdk_hotfix_publish")
        for s_id in ([s.id for s in (orch.workflow.phase(p_id).steps if orch.workflow.phase(p_id) else [])])
    ]
    if sdk_pub_verify.status == "done":
        sdk_hf_chip = {"text": "Published", "tone": "ok"}
    elif any(x == "blocked" for x in sdk_phase_steps):
        sdk_hf_chip = {"text": "Attention", "tone": "danger"}
    elif any(x == "waiting_human" for x in sdk_phase_steps):
        sdk_hf_chip = {"text": "Gate / Action", "tone": "warn"}
    elif any(x in ("in_flight", "running") for x in sdk_phase_steps) or sdk_run_id:
        sdk_hf_chip = {"text": "Active", "tone": "active"}
    else:
        sdk_hf_chip = {"text": "Pending", "tone": "muted"}

    sdk_comps_cfg = sdk_hf_meta.get("sdk_components") if isinstance(sdk_hf_meta.get("sdk_components"), dict) else {}
    sdk_expected = list(P.resolve_expected_sdk_components(sdk_comps_cfg))
    sdk_active_parts = []
    for comp_k, comp_label in (("common", "Common"), ("msal", "MSAL"), ("broker", "Broker")):
        v_now = st.versions.get(comp_k) if isinstance(st.versions, dict) else None
        if v_now:
            sdk_active_parts.append(f"{comp_label} {v_now}")
        elif comp_k in sdk_expected:
            sdk_active_parts.append(comp_label)
    sdk_hf_def = coords.pipeline("sdk_hotfix")
    sdk_hf_url = (
        P.sdk_hotfix_build_url(sdk_run_id)
        if sdk_run_id
        else f"{sdk_hf_def['org'].rstrip('/')}/{sdk_hf_def['project']}/_build?definitionId={sdk_hf_def['def']}"
    )
    card_sdk_hotfix_pipeline = _card_envelope(
        "sdk_hotfix_pipeline",
        "metric",
        "SDK Hotfix (#3033)",
        chip=sdk_hf_chip,
        primary=f"#{sdk_run_id}" if sdk_run_id else ("Ready to queue" if sdk_prep_trigger.status != "done" else "Queued"),
        url=sdk_hf_url,
        sub=" · ".join(sdk_active_parts) if sdk_active_parts else "Broker / MSAL / Common",
    )

    # 6. SDK & App Versions (Broker, MSAL, Common, Auth App)
    card_versions = _card_envelope(
        "sdk_versions",
        "versions",
        "SDK & App Versions",
        items=[
            {"name": "Broker", "version": broker_ver or "—"},
            {"name": "MSAL", "version": msal_ver or "—"},
            {"name": "Common", "version": common_ver or "—"},
            {"name": "Auth App", "version": auth_ver or "—"},
        ],
    )

    # 7. Play Store Rollout
    ring_defs = [
        ("Beta", [("rollout_start", "beta_play_store"), ("monitor", "bake_beta")]),
        ("5%", [("monitor", "prod_5_play_store"), ("monitor", "bake_prod_5")]),
        ("25%", [("monitor", "prod_25_play_store"), ("monitor", "bake_prod_25")]),
        ("50%", [("monitor", "prod_50_play_store"), ("monitor", "bake_prod_50")]),
        ("100%", [("monitor", "prod_100_play_store"), ("monitor", "bake_prod_100")]),
    ]
    rings = []
    active_ring_label = None
    completed_rings = 0
    for label, pairs in ring_defs:
        statuses = [st.get_step(p, s).status for p, s in pairs if orch.workflow.step(p, s) is not None]
        if statuses and all(x in ("done", "skipped") for x in statuses):
            r_state = "done"
            completed_rings += 1
        elif any(x == "blocked" for x in statuses):
            r_state = "blocked"
            active_ring_label = f"{label} Blocked"
        elif any(x in ("in_flight", "running") for x in statuses) or (
            statuses and statuses[0] in ("done", "skipped") and len(statuses) > 1 and statuses[1] == "pending"
        ):
            bake_rec = st.get_step(*pairs[1]) if len(pairs) > 1 else None
            b_verdict = str(((bake_rec.data or {}) if bake_rec and isinstance(bake_rec.data, dict) else {}).get("verdict") or "").lower()
            if b_verdict == "anomaly":
                r_state = "blocked"
                active_ring_label = f"{label} Anomaly"
            elif b_verdict == "degraded":
                r_state = "active"
                active_ring_label = f"{label} Degraded"
            else:
                r_state = "active"
                active_ring_label = f"Baking {label}"
        else:
            promote_p, promote_s = pairs[0]
            promote_step = selection.find_step(promote_p, promote_s)
            promote_ready = bool(promote_step and promote_step.prerequisites_met)
            if promote_ready and orch.gate.signed:
                r_state = "active"
                active_ring_label = active_ring_label or f"{label} Gate Ready"
            else:
                r_state = "pending"
        rings.append({"label": label, "state": r_state})

    if completed_rings == len(ring_defs):
        rollout_chip = {"text": "100% Complete", "tone": "ok"}
    elif active_ring_label and ("Blocked" in active_ring_label or "Anomaly" in active_ring_label):
        rollout_chip = {"text": active_ring_label, "tone": "danger"}
    elif active_ring_label and "Degraded" in active_ring_label:
        rollout_chip = {"text": active_ring_label, "tone": "warn"}
    elif active_ring_label:
        rollout_chip = {"text": active_ring_label, "tone": "active"}
    else:
        rollout_chip = {"text": "Pre-Rollout", "tone": "muted"}

    # Important Phase-5 artifacts surfaced directly on the Play Rollout card
    final_auth = (st.pipeline_runs or {}).get("final_auth") if isinstance(st.pipeline_runs, dict) else {}
    final_auth = final_auth if isinstance(final_auth, dict) else {}
    auth_ver = str(final_auth.get("authenticator_version") or "").strip() or None
    auth_bid = str(final_auth.get("authenticator_build_id") or "").strip() or None
    auth_build_url_str = P.auth_build_url(auth_bid) if auth_bid else None

    rel_run_id = str(final_auth.get("release_pipeline_run_id") or "").strip() or None
    rel_run_url = str(final_auth.get("release_pipeline_run_url") or "").strip() or (
        P.auth_build_url(rel_run_id) if rel_run_id else None
    )
    if not rel_run_url:
        for sid in ("signoff_start", "upload_alpha", "beta_play_store"):
            rec = st.get_step("rollout_start", sid)
            for lnk in rec.links or ():
                u = str(lnk.get("url") or "").strip()
                if "buildId=" in u:
                    rel_run_url = u
                    m_bid = re.search(r"buildId=(\d+)", u)
                    if m_bid and not rel_run_id:
                        rel_run_id = m_bid.group(1)
                    break
            if rel_run_url:
                break

    tag_rec = st.get_step("rollout_start", "tag_authenticator")
    tag_url = next((str(l.get("url") or "").strip() for l in (tag_rec.links or ()) if l.get("url")), None)
    wiki_rec = st.get_step("rollout_start", "wiki_payload")
    wiki_url = next((str(l.get("url") or "").strip() for l in (wiki_rec.links or ()) if l.get("url")), None)

    p5_artifacts: list[dict[str, Any]] = []
    if auth_bid and auth_build_url_str:
        p5_artifacts.append({
            "label": f"Build #{auth_bid}",
            "url": auth_build_url_str,
            "tone": "ok",
            "title": f"AndroidBuild-1ES (355246) #{auth_bid}" + (f" ({auth_ver})" if auth_ver else ""),
        })
    if rel_run_url:
        p5_artifacts.append({
            "label": f"Release #{rel_run_id}" if rel_run_id else "Release Run",
            "url": rel_run_url,
            "tone": "active",
            "title": "Pinned AndroidBuildRelease pipeline run",
        })
    if tag_url:
        p5_artifacts.append({
            "label": f"Tag {auth_ver}" if auth_ver else "Git Tag",
            "url": tag_url,
            "tone": "ok" if tag_rec.status == "done" else "muted",
            "title": "Authenticator release git tag in msazure/One",
        })
    if wiki_url:
        p5_artifacts.append({
            "label": "Payload Wiki",
            "url": wiki_url,
            "tone": "ok" if wiki_rec.status == "done" else "muted",
            "title": "IdentityWiki Release Payload page",
        })

    card_rollout = _card_envelope(
        "play_rollout",
        "rollout",
        "Play Store Rollout",
        chip=rollout_chip,
        primary=auth_ver,
        url=auth_build_url_str,
        rings=rings,
        artifacts=p5_artifacts,
        extra={"version": auth_ver, "version_url": auth_build_url_str},
    )

    # 8. Release PRs (Freeze + Integration PRs + OneAuth PR, with OPEN / MERGED status)
    card_release_prs = _build_release_prs_card(st)

    catalog = {
        "orchestrator_pipeline": card_orchestrator,
        "mrwp": card_mrwp,
        "auth_build_ecs": card_auth_build,
        "auth_ui_testing": card_auth_ui,
        "bug_bash_suites": card_bug_bash,
        "hotfix_branches": card_hotfix_branches,
        "sdk_hotfix_pipeline": card_sdk_hotfix_pipeline,
        "sdk_versions": card_versions,
        "release_prs": card_release_prs,
        "play_rollout": card_rollout,
    }
    ordered_ids = workflow_composer.top_card_ids_for(
        getattr(st, "release_kind", "monthly") or "monthly",
        getattr(st, "targets", None),
    )
    return [catalog[cid] for cid in ordered_ids if cid in catalog]


_PR_REPO_SHORT = {
    "common": "Common",
    "msal": "MSAL",
    "broker": "Broker",
    "authenticator": "Auth",
    "oneauth": "OneAuth",
}
_PR_REPO_RANK = {"common": 0, "msal": 1, "broker": 2, "authenticator": 3, "oneauth": 4}
_PR_KIND_RANK = {"freeze": 0, "integration": 1, "oneauth": 2}
_PR_KIND_SHORT = {"freeze": "F", "integration": "RI", "oneauth": ""}


def _build_release_prs_card(st) -> dict[str, Any]:
    """Project Phase-4 Release PRs and their OPEN / MERGED / CLOSED status from persisted state."""
    integ_rec = st.get_step("finalize", "integ_prs")
    merged_rec = st.get_step("finalize", "integ_prs_merged")
    oneauth_rec = st.get_step("finalize", "oneauth_common_pr")

    targets = getattr(st, "targets", None) or ("sdk", "authenticator")
    allowed_repos: set[str] = set()
    if "sdk" in targets:
        allowed_repos.update({"common", "msal", "broker", "oneauth"})
    if "authenticator" in targets:
        allowed_repos.add("authenticator")

    by_slot: dict[tuple[str, str], dict[str, Any]] = {}

    def _upsert(repo: str, kind: str, *, number: Any = None, url: str = "", state: str = "open", head: str = "", base: str = "") -> None:
        r_key = str(repo or "").strip().lower()
        k_key = str(kind or "").strip().lower()
        if not r_key or not k_key or r_key not in allowed_repos:
            return
        slot = (r_key, k_key)
        cur = by_slot.get(slot) or {
            "repo": r_key,
            "kind": k_key,
            "number": None,
            "url": "",
            "state": "open",
            "head": "",
            "base": "",
        }
        if number is not None and str(number).strip():
            cur["number"] = str(number).strip()
        if url:
            cur["url"] = str(url).strip()
        if state:
            cur["state"] = str(state).strip().lower()
        if head:
            cur["head"] = str(head).strip()
        if base:
            cur["base"] = str(base).strip()
        by_slot[slot] = cur

    # 1. Seed from `finalize.integ_prs` receipts (`last_write_progress.operations`)
    integ_data = integ_rec.data if isinstance(integ_rec.data, dict) else {}
    raw_ops = (integ_data.get("last_write_progress") or {}).get("operations")
    op_items = list(raw_ops.values()) if isinstance(raw_ops, dict) else (list(raw_ops) if isinstance(raw_ops, list) else [])
    for op in op_items:
        if not isinstance(op, dict):
            continue
        desc = op.get("descriptor") if isinstance(op.get("descriptor"), dict) else op
        if desc.get("kind") not in ("integration.create", "integration.reuse"):
            continue
        target = desc.get("target") if isinstance(desc.get("target"), dict) else {}
        receipt = op.get("receipt") if isinstance(op.get("receipt"), dict) else {}
        repo = str(target.get("key") or target.get("repo") or "").lower()
        head = str(target.get("head") or "")
        base = str(target.get("base") or "")
        pr_kind = "integration" if head.startswith("release-integration/") else "freeze"
        num = receipt.get("id")
        url = str(receipt.get("url") or op.get("candidate") or "")
        if not url.startswith("http"):
            url = ""
        if repo and (num or url):
            _upsert(repo, pr_kind, number=num, url=url, state="open", head=head, base=base)

    # 2. Overlay live states from `finalize.integ_prs_merged` (`prs`, `merged_prs`, and `links`)
    merged_data = merged_rec.data if isinstance(merged_rec.data, dict) else {}
    for entry in (merged_data.get("prs") or ()):
        if isinstance(entry, dict) and entry.get("repo") and entry.get("kind"):
            _upsert(
                entry["repo"], entry["kind"],
                number=entry.get("number"), url=str(entry.get("url") or ""),
                state=str(entry.get("state") or "open"),
                head=str(entry.get("head") or ""), base=str(entry.get("base") or ""),
            )
    for entry in (merged_data.get("merged_prs") or ()):
        if isinstance(entry, dict) and entry.get("repo") and entry.get("kind"):
            _upsert(
                entry["repo"], entry["kind"],
                number=entry.get("number"), url=str(entry.get("url") or ""),
                state="merged",
                head=str(entry.get("head") or ""), base=str(entry.get("base") or ""),
            )
    if merged_rec.status == "done":
        for slot, entry in by_slot.items():
            if slot[0] != "oneauth":
                entry["state"] = "merged"

    # 2b. Overlay SDK hotfix PRs (`sdk_hotfix_publish.release_prs` & `release_prs_merged`)
    sdk_prs_rec = st.get_step("sdk_hotfix_publish", "release_prs")
    sdk_merged_rec = st.get_step("sdk_hotfix_publish", "release_prs_merged")
    for src_rec in (sdk_prs_rec, sdk_merged_rec):
        src_d = src_rec.data if isinstance(src_rec.data, dict) else {}
        for entry in (src_d.get("prs") or ()):
            if isinstance(entry, dict) and entry.get("repo") and entry.get("kind"):
                _upsert(
                    entry["repo"], entry["kind"],
                    number=entry.get("number"), url=str(entry.get("url") or ""),
                    state=str(entry.get("state") or "open"),
                    head=str(entry.get("head") or ""), base=str(entry.get("base") or ""),
                )
    if sdk_merged_rec.status == "done":
        for slot, entry in by_slot.items():
            if slot[0] in ("common", "msal", "broker"):
                entry["state"] = "merged"

    # 3. Include OneAuth Common ingestion PR if opened/recorded
    oa_data = oneauth_rec.data if isinstance(oneauth_rec.data, dict) else {}
    oa_ops = (oa_data.get("last_write_progress") or {}).get("operations")
    oa_items = list(oa_ops.values()) if isinstance(oa_ops, dict) else (list(oa_ops) if isinstance(oa_ops, list) else [])
    for op in oa_items:
        if not isinstance(op, dict):
            continue
        desc = op.get("descriptor") if isinstance(op.get("descriptor"), dict) else op
        if desc.get("kind") not in ("oneauth.create", "oneauth.reuse"):
            continue
        target = desc.get("target") if isinstance(desc.get("target"), dict) else {}
        receipt = op.get("receipt") if isinstance(op.get("receipt"), dict) else {}
        num = receipt.get("id")
        url = str(receipt.get("url") or op.get("candidate") or "")
        if not url.startswith("http"):
            url = ""
        if num or url:
            _upsert(
                "oneauth", "oneauth", number=num, url=url, state="open",
                head=str(target.get("head") or "android/common-ingestion"),
                base=str(target.get("base") or "dev"),
            )

    ordered = sorted(
        by_slot.values(),
        key=lambda e: (_PR_REPO_RANK.get(e["repo"], 99), _PR_KIND_RANK.get(e["kind"], 99)),
    )

    items_out: list[dict[str, Any]] = []
    merged_cnt = 0
    open_cnt = 0
    closed_cnt = 0
    for e in ordered:
        st_low = e["state"]
        if st_low == "merged":
            status_text, tone = "MERGED", "ok"
            merged_cnt += 1
        elif st_low in ("closed", "abandoned"):
            status_text, tone = "CLOSED", "danger"
            closed_cnt += 1
        else:
            status_text, tone = "OPEN", "warn"
            open_cnt += 1
        repo_lbl = _PR_REPO_SHORT.get(e["repo"], e["repo"].title())
        kind_short = _PR_KIND_SHORT.get(e["kind"], "")
        short_name = f"{repo_lbl} {kind_short}".strip()
        num_tag = f" #{e['number']}" if e.get("number") else ""
        branch_tag = f" ({e['head']} → {e['base']})" if e.get("head") and e.get("base") else ""
        kind_full = "Common Ingestion" if e["kind"] == "oneauth" else e["kind"].title()
        items_out.append({
            "repo": e["repo"],
            "kind": e["kind"],
            "label": f"{short_name} · {status_text}",
            "state": status_text,
            "tone": tone,
            "number": e.get("number"),
            "url": e.get("url") or None,
            "title": f"{repo_lbl} {kind_full} PR{num_tag} — {status_text}{branch_tag}",
        })

    total = len(items_out)
    if total == 0:
        chip = {"text": "Pending", "tone": "muted"}
        sub = "Awaiting Phase 4"
    elif merged_cnt == total:
        chip = {"text": f"{merged_cnt}/{total} Merged", "tone": "ok"}
        sub = ""
    elif closed_cnt > 0:
        chip = {"text": f"{merged_cnt}/{total} Merged · {closed_cnt} Closed", "tone": "danger"}
        sub = ""
    else:
        chip = {"text": f"{merged_cnt}/{total} Merged · {open_cnt} Open", "tone": "warn"}
        sub = ""

    return _card_envelope(
        "release_prs",
        "prs",
        "Release PRs",
        chip=chip,
        items=items_out,
        sub=sub,
        extra={
            "total": total,
            "merged": merged_cnt,
            "open": open_cnt,
            "closed": closed_cnt,
        },
    )


def _recommended_skills(phase_id: str, step_id: str, top_cards: list[dict[str, Any]], rec) -> list[dict[str, str]]:
    """Contextual `.github/skills/` co-processors tailored to each step's domain & live artifacts."""
    cards_by_id = {c["id"]: c for c in (top_cards or ()) if isinstance(c, dict) and c.get("id")}
    rid_orch = (cards_by_id.get("orchestrator_pipeline") or {}).get("primary") or ""
    auth_build = (cards_by_id.get("auth_build_ecs") or {}).get("primary") or ""
    auth_ui = (cards_by_id.get("auth_ui_testing") or {}).get("primary") or ""
    vers = {i["name"]: i["version"] for i in ((cards_by_id.get("sdk_versions") or {}).get("items") or ())}
    ver_ctx = (
        f"Broker={vers.get('Broker')}, MSAL={vers.get('MSAL')}, "
        f"Common={vers.get('Common')}, Authenticator={vers.get('Auth App')}"
    )
    note_snippet = f" Current step note: {rec.note}" if rec.note else ""

    skills: list[dict[str, str]] = []
    if phase_id in ("build_verify", "ccd", "finalize") and step_id != "telemetry_verify":
        skills.append({
            "skill": "release-helper",
            "label": "🔍 Diagnose Pipeline & YAML (/release-helper)",
            "prompt": (
                f"Investigate release step `{phase_id}.{step_id}` ({ver_ctx}; "
                f"Orchestrator {rid_orch}, Auth Build {auth_build}, Auth UI {auth_ui}).{note_snippet}"
            ),
        })
        if rec.status == "blocked" or step_id in ("mrwp_ecs", "mrwp_local", "auth_ecs", "auth_ecs_ui", "rc_report_gate"):
            skills.append({
                "skill": "codebase-researcher",
                "label": "🧬 Trace Suspect Branch Commits (/codebase-researcher)",
                "prompt": (
                    f"Find suspect recent changes or test regressions related to `{phase_id}.{step_id}` "
                    f"({ver_ctx}).{note_snippet}"
                ),
            })
    if step_id == "telemetry_verify" or phase_id == "monitor":
        skills.append({
            "skill": "kusto-analyst",
            "label": "📈 Query ADX Telemetry (/kusto-analyst)",
            "prompt": f"Analyze Android telemetry in Kusto for release candidates ({ver_ctx}) on `{phase_id}.{step_id}`.{note_snippet}",
        })
    if phase_id == "bug_bash":
        skills.append({
            "skill": "test-planner",
            "label": "📋 Review Test Suites (/test-planner)",
            "prompt": f"Review ADO manual/automated test suites for Bug Bash step `{phase_id}.{step_id}` ({ver_ctx}).{note_snippet}",
        })
        skills.append({
            "skill": "pbi-creator",
            "label": "🐛 File Bug Bash ADO Work Items (/pbi-creator)",
            "prompt": f"Help draft and create ADO bug/work items found during Bug Bash ({ver_ctx}).{note_snippet}",
        })
    if step_id == "beta_play_store" or (phase_id == "monitor" and step_id.endswith("_play_store")):
        skills.insert(0, {
            "skill": "release-monitoring-report",
            "label": "📊 Generate Rollout Health Report (/release-monitoring-report)",
            "prompt": (
                f"Generate the version-over-version HTML release monitoring report before `{step_id}` "
                f"using {ver_ctx}."
            ),
        })
    if phase_id == "monitor":
        skills.append({
            "skill": "incident-investigator",
            "label": "🚨 Triage Team IcMs (/incident-investigator)",
            "prompt": f"Check and triage any active Android Auth IcM incidents affecting rollout `{step_id}` ({ver_ctx}).{note_snippet}",
        })
    return skills


def _classify_step_type(s_def, handler) -> dict[str, Any]:
    """Pure contract-driven step classification (3 kinship families: auto_*, human_*, approval_*)."""
    if s_def.is_gate:
        return {
            "step_family": "approval",
            "step_kind": "approval_gate",
            "step_type": "approval_gate",
            "step_type_label": "Approval Gate (Owner Decision)",
            "step_type_short": "Gate",
            "auto_drainable": False,
        }
    if s_def.is_human_action or s_def.kind == StepKind.ATTESTATION:
        return {
            "step_family": "human",
            "step_kind": "human_attest" if s_def.kind == StepKind.ATTESTATION else "human_action",
            "step_type": "human_action",
            "step_type_label": "Owner Action / Attestation",
            "step_type_short": "Manual",
            "auto_drainable": False,
        }
    if s_def.is_checked_write:
        return {
            "step_family": "approval",
            "step_kind": "approval_write",
            "step_type": "checked_write",
            "step_type_label": "Approval Write (Preview & Sign-Off)",
            "step_type_short": "Write",
            "auto_drainable": False,
        }
    if handler.notification:
        return {
            "step_family": "auto",
            "step_kind": "auto_notify",
            "step_type": "auto_notification",
            "step_type_label": "Auto Notification (Auto-Drain)",
            "step_type_short": "Notify",
            "auto_drainable": True,
        }
    return {
        "step_family": "auto",
        "step_kind": "auto_write" if s_def.write_command else "auto_step",
        "step_type": "automated",
        "step_type_label": "Automated Step (Auto-Drain)",
        "step_type_short": "Auto",
        "auto_drainable": True,
    }


def _available_step_actions(
    pid: str,
    sid: str,
    s_def,
    rec,
    type_meta: dict[str, Any],
    *,
    can_change_ccd: bool = True,
) -> set[str]:
    """Derive the exact Console action IDs legal for this step right now (shared with remediation.py)."""
    actions: set[str] = set()
    if any(isinstance(lnk, dict) and str(lnk.get("url") or "").strip() for lnk in (rec.links or ())):
        actions.add("open_link")
    if rec.status in ("done", "skipped"):
        return actions
    actions.update({"complete_manually", "skip_step"})
    if type_meta["step_type"] == "checked_write":
        actions.add("preview_write")
    if rec.status == "blocked":
        actions.add("diagnose_ai")
        if type_meta["auto_drainable"]:
            actions.add("retry_step")
        if pid == "build_verify" and sid == "auth_ecs_ui":
            actions.add("queue_auth_ui_tests")
    elif (
        rec.status == "in_flight"
        and pid == "monitor"
        and sid.startswith("bake_")
        and str((rec.data or {}).get("verdict") or "").lower() == "degraded"
    ):
        actions.add("retry_step")
        actions.add("diagnose_ai")
    if can_change_ccd and ((pid == "preflight" and sid == "lockdown") or sid == "cut_branches"):
        actions.add("set_ccd")
    if pid == "bug_bash" and sid == "activate_chat":
        actions.add("bind_chat")
    return actions


def _build_drain_journal(
    orch,
    selection,
    *,
    runs_root: str | None,
    active_profile: str,
    phases_out: list[dict[str, Any]],
) -> dict[str, Any]:
    """Read-only projection of `drain-runs.jsonl` plus next-email/notification forecasts."""
    st = orch.state
    tracker = st.drain_tracker if isinstance(st.drain_tracker, dict) else {}
    partner_tracker = tracker.get("partner_status") if isinstance(tracker.get("partner_status"), dict) else {}

    # 1. Owner CTA forecast
    try:
        ncfg = notif_mod.load_config(orch.config_path)
        cta_channels = notif_mod.channels(ncfg)
    except Exception:  # noqa: BLE001
        cta_channels = {"email": True, "teams": False}

    owner_to = [st.owner_email] if st.owner_email else []
    risk_level = str(tracker.get("risk_level") or "normal")
    last_cta_at = tracker.get("last_sent_at") or tracker.get("last_cta_at")
    blocked_steps = [
        f"{p['id']}.{s['id']}"
        for p in phases_out
        for s in (p.get("steps") or [])
        if s.get("status") == "blocked"
    ]
    gate_steps = [
        f"{p['id']}.{s['id']}"
        for p in phases_out
        for s in (p.get("steps") or [])
        if s.get("status") == "gate"
    ]
    bake_alert_tracker = tracker.get("bake_owner_alert") if isinstance(tracker.get("bake_owner_alert"), dict) else {}
    active_bake_issues = [
        f"{p['id']}.{s['id']} ({(s.get('data') or {}).get('verdict')})"
        for p in phases_out
        if p["id"] == "monitor"
        for s in (p.get("steps") or [])
        if s.get("status") == "in_flight"
        and str((s.get("data") or {}).get("verdict") or "").lower() in ("anomaly", "degraded")
    ]
    next_owner_eta: str | None = None
    if st.halt or st.cancellation:
        owner_status = "paused"
        owner_when = "Paused while release is halted or cancelled."
    elif not orch.gate.signed or blocked_steps or gate_steps or active_bake_issues:
        owner_status = "active_hold"
        if not last_cta_at and not bake_alert_tracker.get("last_sent_at"):
            next_owner_eta = "Next 2-hour Auto-Drain slot (or immediately on Drain Ready Steps)"
        elif risk_level in ("stalled", "cutoff_at_risk"):
            from datetime import timedelta as _td
            last_dt = schedule.parse_iso_utc(last_cta_at)
            if last_dt is not None:
                local_next = (last_dt + _td(hours=4)).astimezone(orch.tz) if orch.tz else (last_dt + _td(hours=4))
                next_owner_eta = local_next.isoformat()
            else:
                next_owner_eta = "Every 4h (07:00–20:00 local)"
        elif risk_level == "attention":
            next_owner_eta = "Twice daily (07:00–11:00 & 15:00–19:00 local)"
        else:
            next_owner_eta = "Next morning digest (07:00–11:00 local)"
        if not orch.gate.signed:
            owner_when = "Entry Gate is open — owner alert sends on unresolved blockers/attestations."
        elif blocked_steps:
            owner_when = f"Blocked on {', '.join(blocked_steps[:3])} — notifies owner on next drain, then paced reminders."
        elif active_bake_issues:
            owner_when = f"Phase 6 bake alert on {', '.join(active_bake_issues[:2])} — owner emailed immediately on new anomalies or degraded VPN."
        else:
            owner_when = f"Awaiting owner action on {', '.join(gate_steps[:3])} — notifies owner when attention is needed."
    else:
        owner_status = "standby"
        owner_when = "No active holds — owner is only notified if a step blocks, flags a bake anomaly/VPN issue, or reaches an approval gate."

    # 2. Partner Progress Email (24h heartbeat) forecast
    try:
        prod_partner_to = notif_mod.partner_recipients(orch.config_path)
    except Exception:  # noqa: BLE001
        prod_partner_to = ["authsdkrelease@microsoft.com", "androididentity@microsoft.com"]
    try:
        partner_actual_to, _, _ = env_mod.resolve_email_targets(
            "partner_status",
            owner_email=st.owner_email,
            config_path=orch.config_path,
        )
    except Exception:  # noqa: BLE001
        partner_actual_to = [st.owner_email] if (active_profile == "test" and st.owner_email) else list(prod_partner_to)
    frontier_id = selection.frontier.id if selection.frontier else None
    frontier_due = bool(frontier_id and selection.phase(frontier_id).due)
    is_hotfix = getattr(st, "release_kind", "monthly") == "hotfix"
    in_auth_rollout_window = status_email_mod.uses_auth_rollout_template(st, frontier_id)
    in_rollout_phases = frontier_id in ("rollout_start", "monitor", "partner", "cleanup")

    if in_auth_rollout_window:
        from orchestrator import auth_rollout_email as ARE
        try:
            ar_to, ar_cc, _, ar_prod_to, ar_prod_cc = ARE.resolve_auth_rollout_targets(
                owner_email=st.owner_email, config_path=orch.config_path
            )
        except Exception:  # noqa: BLE001
            ar_prod_to = ["MAuthenticatorRel@microsoft.com"]
            ar_prod_cc = ["windevxeng@microsoft.com"]
            ar_to = [st.owner_email] if (active_profile == "test" and st.owner_email) else list(ar_prod_to)
            ar_cc = [] if active_profile == "test" else list(ar_prod_cc)
        partner_actual_to = list(ar_to) + ([f"CC: {', '.join(ar_cc)}"] if ar_cc else [])
        prod_partner_to = list(ar_prod_to) + ([f"CC: {', '.join(ar_prod_cc)}"] if ar_prod_cc else [])
        partner_tracker = dict(tracker.get("auth_rollout_status") or {})
        partner_final_done = st.is_done("partner", "final_notice")
        partner_template = "authenticator"
        partner_purpose = "Authenticator Rollout Status Email"
        rollout_phase = next((p for p in phases_out if p["id"] == "rollout_start"), None)
        rollout_num = rollout_phase["num"] if isinstance(rollout_phase, dict) else 3
        rollout_name = rollout_phase["name"] if isinstance(rollout_phase, dict) else "Authenticator Rollout Start"
        partner_active = (
            bool(orch.gate.signed)
            and not st.halt
            and not st.cancellation
            and not partner_final_done
            and in_rollout_phases
        )
        next_partner_eta: str | None = None
        if partner_final_done:
            partner_status_state = "completed"
            partner_status_label = "Completed"
            partner_when = "Completed — Authenticator rollout & partner stores complete."
        elif st.halt or st.cancellation:
            partner_status_state = "paused"
            partner_status_label = "Paused"
            partner_when = "Paused while release is halted or cancelled."
        elif partner_active:
            partner_status_state = "active"
            partner_status_label = "Active (Authenticator Rollout)"
            next_partner_eta = "On next ring promotion (Beta / 5% / 25% / 50% / 100%) or immediate HOLD"
            partner_when = (
                "Authenticator Rollout Status Email — sends automatically on every ring transition "
                "(100% Beta → 5% → 25% → 50% → 100% → Partner Stores) and immediately on any HOLD / clear."
            )
        elif is_hotfix and not in_rollout_phases:
            partner_status_state = "upcoming"
            partner_status_label = f"Not needed until P{rollout_num}"
            next_partner_eta = f"Starts at P{rollout_num} ({rollout_name}) — on 100% Beta promotion"
            partner_when = (
                f"Hotfix partner notifications are not sent until P{rollout_num} ({rollout_name}). "
                f"Starting at P{rollout_num}, uses the Authenticator Rollout Status template automatically "
                "on ring promotions (100% Beta → 5% → 25% → 50% → 100% → Partner Stores)."
            )
        else:
            partner_status_state = "upcoming"
            partner_status_label = f"Upcoming (Starts at P{rollout_num})"
            next_partner_eta = "When 100% Beta starts"
            partner_when = "Starts automatically once 100% Beta is promoted (Authenticator Rollout Status template)."
    elif is_hotfix:
        partner_template = "sdk"
        partner_purpose = "SDK Hotfix Partner Update (On-Demand)"
        partner_active = False
        next_partner_eta = None
        if st.halt or st.cancellation:
            partner_status_state = "paused"
            partner_status_label = "Paused"
            partner_when = "Paused while release is halted or cancelled."
        else:
            partner_status_state = "upcoming"
            partner_status_label = "Manual only (SDK Hotfix)"
            partner_when = (
                "SDK hotfixes do not send automated daily partner heartbeats. "
                "Use Send Partner Update above if you need to notify SDK partners on demand."
            )
    else:
        partner_template = "sdk"
        partner_purpose = "Partner Release Progress Update (24h Heartbeat)"
        partner_final_done = st.is_done("finalize", "final_status_email")
        partner_active = (
            bool(orch.gate.signed)
            and not st.halt
            and not st.cancellation
            and frontier_id in ("build_verify", "bug_bash", "finalize")
            and frontier_due
            and not partner_final_done
        )
        bv_phase = next((p for p in phases_out if p["id"] == "build_verify"), None)
        bv_opens = bv_phase.get("opens") if isinstance(bv_phase, dict) else None
        next_partner_eta = None
        if partner_final_done:
            partner_status_state = "completed"
            partner_status_label = "Completed"
            partner_when = "Completed — closing final status email was already sent."
        elif st.halt or st.cancellation:
            partner_status_state = "paused"
            partner_status_label = "Paused"
            partner_when = "Paused while release is halted or cancelled."
        elif partner_active:
            partner_status_state = "active"
            partner_status_label = "Active (Phases 2–4 Heartbeat)"
            from datetime import timedelta
            now_loc = orch.now_local
            today_loc = now_loc.date()
            last_sent_dt = schedule.parse_iso_utc(partner_tracker.get("last_sent_at"))
            last_sent_loc = last_sent_dt.astimezone(now_loc.tzinfo) if last_sent_dt else None
            sent_today = bool(last_sent_loc and last_sent_loc.date() == today_loc)
            today_eod = now_loc.replace(hour=17, minute=0, second=0, microsecond=0)
            too_close_to_eod = bool(
                last_sent_loc and (today_eod - last_sent_loc).total_seconds() < 12 * 3600
            )
            # Match status_email.py: EOD sends on business days at >=17:00 when no update was sent today (>=12h gap).
            target_day = today_loc
            if sent_today or too_close_to_eod or now_loc.hour >= 17 or today_loc.weekday() >= 5:
                target_day = today_loc + timedelta(days=1)
                while target_day.weekday() >= 5:
                    target_day += timedelta(days=1)
            next_partner_eta = f"{target_day.isoformat()} 17:00 local (or earlier on milestone change)"
            partner_when = (
                f"Active in Phase '{frontier_id}' — sends daily at >=17:00 local (or 24h recovery / "
                "milestone transition with 4h cooldown)."
            )
        else:
            partner_status_state = "upcoming"
            partner_status_label = "Upcoming (Starts at Phase 2)"
            next_partner_eta = f"{bv_opens} 17:00 local (when Phase 2 opens)" if bv_opens else "When Phase 2 (RC Builds & Quality Verification) opens"
            partner_when = "Starts automatically once the release enters Phase 2 (RC Builds & Quality Verification) through Phase 4 (Finalize & Publish SDKs)."

    # 3. Upcoming notification / outbound-communication steps in the workflow (declarative spec)
    raw_env = env_mod.load_raw_environment(orch.config_path)
    prod_emails_cfg = ((raw_env.get("profiles") or {}).get("prod") or {}).get("emails") or {}
    _, active_prof_cfg = env_mod.load_profile(orch.config_path)
    active_emails_cfg = active_prof_cfg.get("emails") or {}

    def _resolve_email_preview(key: str, cc_key: str | None = None, fallback: list[str] | None = None) -> tuple[list[str], list[str]]:
        p_to = list(prod_emails_cfg.get(key) or fallback or [])
        p_cc = list(prod_emails_cfg.get(cc_key) or []) if cc_key else []
        intended = p_to + ([f"CC: {', '.join(p_cc)}"] if p_cc else [])
        if active_profile != "prod":
            a_raw = active_emails_cfg.get(key) or ["@owner"]
            a_cc_raw = active_emails_cfg.get(cc_key) or [] if cc_key else []
            try:
                a_to = env_mod.normalize_email_list(a_raw, owner_email=st.owner_email) if st.owner_email else list(a_raw)
                a_cc = env_mod.normalize_email_list(a_cc_raw, owner_email=st.owner_email) if (st.owner_email and a_cc_raw) else list(a_cc_raw)
            except ValueError:
                a_to, a_cc = list(owner_to), []
            actual = a_to + ([f"CC: {', '.join(a_cc)}"] if a_cc else [])
        else:
            actual = list(intended)
        return actual, intended

    def _resolve_team_preview(team_key: str) -> tuple[list[str], list[str]]:
        prod_t = env_mod.prod_teams_entry(team_key, orch.config_path)
        t_name = str(prod_t.get("name") or team_key)
        intended = [f"Teams: {t_name}"]
        actual = [f"self-chat (test profile · intended: {t_name})"] if active_profile == "test" else intended
        return actual, intended

    # Declarative map keyed by `<phase>.<step>` — adding new communication steps takes 1 line.
    _COMM_STEP_SPECS: dict[str, tuple[str, str, str]] = {
        "preflight.notice": ("Email", "Partner SDK Release DL", "email:partner_status"),
        "preflight.flight_reminder": ("Teams", "Android Core Team", "teams:android_core"),
        "ccd.final_reminder": ("Email", "Partner SDK Release DL", "email:partner_status"),
        "ccd.pr_reminder": ("Teams", "Code Reviews Chat", "teams:code_reviews"),
        "build_verify.rc_report_notify": ("Email", "Release Owner", "owner"),
        "bug_bash.send_invite": ("Calendar", "Bug Bash Testers", "email:bug_bash_invite"),
        "bug_bash.bugbash_updates": ("Teams", "Bug Bash Meeting Chat", "meeting"),
        "bug_bash.notify_native_auth": ("Teams", "Native Auth Engineer", "native_auth"),
        "finalize.release_announcement": ("Teams", "General Channel", "teams:general_announce"),
        "finalize.final_status_email": ("Email", "Partner SDK Release DL", "email:partner_status"),
        "partner.china": ("Email", "China Store Partners (CodeNGo)", "email:china_partners:china_partners_cc"),
        "partner.teams_dev": ("Teams", "Teams Devices Channel", "teams:teams_devices"),
        "partner.final_notice": ("Email", "Authenticator Rollout DL", "email:auth_rollout:auth_rollout_cc"),
    }

    step_notifs: list[dict[str, Any]] = []
    for p in phases_out:
        for s in p.get("steps") or []:
            skey = s.get("key") or f"{p['id']}.{s['id']}"
            spec = _COMM_STEP_SPECS.get(skey)
            if not s.get("is_notification") and spec is None:
                continue
            if s.get("status") in ("done", "skipped"):
                continue
            sid = s["id"]
            if spec:
                channel, audience, route = spec
                if route.startswith("email:"):
                    parts = route.split(":")
                    actual_to, intended_to = _resolve_email_preview(
                        parts[1], parts[2] if len(parts) > 2 else None
                    )
                elif route.startswith("teams:"):
                    actual_to, intended_to = _resolve_team_preview(route.split(":", 1)[1])
                elif route == "owner":
                    actual_to, intended_to = list(owner_to), list(owner_to)
                elif route == "meeting":
                    intended_to = ["Bound Bug Bash meeting chat"]
                    actual_to = list(intended_to)
                else:
                    intended_to = ["Resolved Native Auth engineer"]
                    actual_to = ["self-chat (test profile)"] if active_profile == "test" else intended_to
            else:
                channel = "Teams"
                audience = "Team / Channel"
                intended_to = ["Configured Teams chat/channel"]
                actual_to = ["self-chat (test profile)"] if active_profile == "test" else intended_to
            step_notifs.append({
                "key": skey,
                "phase": p["id"],
                "phase_num": p["num"],
                "step": sid,
                "name": s["name"],
                "status": s["status"],
                "channel": channel,
                "audience": audience,
                "actual_to": actual_to,
                "intended_to": intended_to,
                "redirected": active_profile == "test" and actual_to != intended_to,
                "available_at": s.get("available_at") or p.get("opens"),
                "requires_approval": bool(s.get("requires_approval")),
            })

    step_name_by_key = {
        s["key"]: s["name"]
        for p in phases_out
        for s in (p.get("steps") or [])
        if s.get("key")
    }

    # 4. All drain-runs.jsonl records (newest first — never silently truncate Activity Log)
    raw_runs = drain_mod.read_drain_runs(runs_root, st.release_id) if runs_root else []
    runs_out: list[dict[str, Any]] = []
    last_cta_subject = None
    for row in reversed(raw_runs):
        notif_info = row.get("notification") if isinstance(row.get("notification"), dict) else {}
        bake_alert_info = row.get("bake_owner_alert") if isinstance(row.get("bake_owner_alert"), dict) else {}
        partner_info = row.get("partner_status") if isinstance(row.get("partner_status"), dict) else {}
        auth_roll_info = row.get("auth_rollout_status") if isinstance(row.get("auth_rollout_status"), dict) else {}
        if not last_cta_subject and (notif_info.get("subject") or bake_alert_info.get("subject")):
            last_cta_subject = notif_info.get("subject") or bake_alert_info.get("subject")
        entered = row.get("entered") if isinstance(row.get("entered"), dict) else {}
        exited = row.get("exited") if isinstance(row.get("exited"), dict) else {}
        waiting = row.get("waiting") if isinstance(row.get("waiting"), dict) else {}
        risk = row.get("risk") if isinstance(row.get("risk"), dict) else {}
        raw_exec = list(row.get("executed_steps") or [])
        exec_steps: list[dict[str, str]] = []
        for item in raw_exec:
            if isinstance(item, dict):
                skey = str(item.get("step") or "")
                exec_steps.append({
                    "step": skey,
                    "name": str(item.get("name") or step_name_by_key.get(skey) or skey.split(".")[-1] or skey),
                    "from_status": str(item.get("from_status") or ""),
                    "to_status": str(item.get("to_status") or ""),
                    "note": str(item.get("note") or ""),
                })
            elif item:
                skey = str(item)
                exec_steps.append({
                    "step": skey,
                    "name": str(step_name_by_key.get(skey) or skey.split(".")[-1] or skey),
                    "from_status": "",
                    "to_status": "done",
                    "note": "",
                })
        if not exec_steps:
            entered_map = {
                s.get("step"): s.get("status")
                for s in (entered.get("phase_steps") or [])
                if isinstance(s, dict) and s.get("step")
            }
            for s in (exited.get("phase_steps") or []):
                if not isinstance(s, dict) or not s.get("step"):
                    continue
                if s.get("status") == "done" and entered_map.get(s["step"]) != "done":
                    skey = str(s["step"])
                    exec_steps.append({
                        "step": skey,
                        "name": str(step_name_by_key.get(skey) or skey.split(".")[-1] or skey),
                        "from_status": str(entered_map.get(s["step"]) or ""),
                        "to_status": "done",
                        "note": "",
                    })
        runs_out.append({
            "run_id": row.get("run_id"),
            "trigger": row.get("trigger") or "manual",
            "expected_slot": row.get("expected_slot"),
            "started_at": row.get("started_at"),
            "finished_at": row.get("finished_at"),
            "duration_ms": row.get("duration_ms"),
            "status": row.get("status"),
            "phase_name": exited.get("phase_name") or entered.get("phase_name") or "",
            "entered_done": entered.get("phase_done"),
            "exited_done": exited.get("phase_done"),
            "phase_total": exited.get("phase_total") or entered.get("phase_total"),
            "executed_steps": exec_steps,
            "waiting_blocked": int(waiting.get("blocked_count") or 0),
            "waiting_human": int(waiting.get("human_input_count") or 0),
            "risk_level": risk.get("level") or "normal",
            "notification": {
                "sent": bool(notif_info.get("sent") or bake_alert_info.get("sent")),
                "due": bool(notif_info.get("due") or bake_alert_info.get("due")),
                "reason": (
                    bake_alert_info.get("reason")
                    if bake_alert_info.get("sent")
                    else (notif_info.get("reason") or bake_alert_info.get("reason") or "")
                ),
                "subject": notif_info.get("subject") or bake_alert_info.get("subject") or "",
                "channels": list(notif_info.get("channels") or (["email"] if bake_alert_info.get("sent") else [])),
            },
            "bake_owner_alert": {
                "sent": bool(bake_alert_info.get("sent")),
                "due": bool(bake_alert_info.get("due")),
                "kind": bake_alert_info.get("kind") or "",
                "reason": bake_alert_info.get("reason") or "",
                "subject": bake_alert_info.get("subject") or "",
            },
            "partner_status": {
                "sent": bool(partner_info.get("sent") or auth_roll_info.get("sent")),
                "due": bool(partner_info.get("due") or auth_roll_info.get("due")),
                "reason": (
                    auth_roll_info.get("reason")
                    if auth_roll_info.get("sent")
                    else (partner_info.get("reason") or auth_roll_info.get("reason") or "")
                ),
                "subject": partner_info.get("subject") or auth_roll_info.get("subject") or "",
            },
            "auth_rollout_status": {
                "sent": bool(auth_roll_info.get("sent")),
                "due": bool(auth_roll_info.get("due")),
                "reason": auth_roll_info.get("reason") or "",
                "subject": auth_roll_info.get("subject") or "",
            },
        })

    # 5. Unified sent deliveries ledger from release-state.json (`notification_deliveries`)
    from orchestrator import delivery as delivery_mod
    deliveries_out: list[dict[str, Any]] = []
    for nid, rec in (st.notification_deliveries or {}).items():
        if not isinstance(rec, dict):
            continue
        desc = rec.get("descriptor") if isinstance(rec.get("descriptor"), dict) else {}
        scope = desc.get("scope") if isinstance(desc.get("scope"), dict) else {}
        comp = rec.get("completion") if isinstance(rec.get("completion"), dict) else {}
        desc_comp = desc.get("completion") if isinstance(desc.get("completion"), dict) else {}
        attempts = rec.get("attempts") if isinstance(rec.get("attempts"), list) else []
        last_att = attempts[-1] if attempts and isinstance(attempts[-1], dict) else {}
        payload = desc.get("payload") if isinstance(desc.get("payload"), dict) else {}
        step_key = (
            f"{scope['phase']}.{scope['step']}"
            if scope.get("phase") and scope.get("step")
            else ""
        )
        audience = delivery_mod.classify_audience(nid, rec)
        channel = str(desc.get("channel") or ("email" if "email" in str(desc.get("tool") or "") else "teams")).title()
        subject = (
            payload.get("subject")
            or payload.get("title")
            or step_name_by_key.get(step_key)
            or desc.get("summary")
            or nid
        )
        raw_to = payload.get("to") or ([payload.get("chatId")] if payload.get("chatId") else [])
        to_list = [raw_to] if isinstance(raw_to, str) else list(raw_to or [])
        raw_cc = payload.get("cc") or []
        cc_list = [raw_cc] if isinstance(raw_cc, str) else list(raw_cc or [])
        if cc_list:
            to_list = [*to_list, f"CC: {', '.join(cc_list)}"]
        deliveries_out.append({
            "id": nid,
            "step_key": step_key,
            "audience": audience,
            "channel": channel,
            "status": rec.get("status") or "prepared",
            "tool": desc.get("tool") or "",
            "subject": subject,
            "note": desc_comp.get("note") or last_att.get("evidence") or "",
            "to": to_list,
            "at": (
                last_att.get("acknowledged_at")
                or comp.get("at")
                or last_att.get("started_at")
                or rec.get("prepared_at")
                or ""
            ),
        })
    deliveries_out.sort(key=lambda d: str(d.get("at") or ""), reverse=True)

    # Derive last-sent timestamps & subjects from the unified delivery ledger (single source of truth).
    latest_partner_delivery = next(
        (d for d in deliveries_out if d.get("audience") == "partner_email" and d.get("status") == "sent"),
        None,
    )
    latest_owner_delivery = next(
        (d for d in deliveries_out if d.get("audience") == "owner_alert" and d.get("status") == "sent"),
        None,
    )
    effective_partner_last_at = (
        (latest_partner_delivery or {}).get("at") or partner_tracker.get("last_sent_at")
    )
    effective_partner_last_subject = (latest_partner_delivery or {}).get("subject") or ""
    effective_partner_last_source = (
        step_name_by_key.get((latest_partner_delivery or {}).get("step_key") or "")
        or (
            "Authenticator Rollout"
            if latest_partner_delivery and str(latest_partner_delivery.get("id") or "").startswith("auth-rollout:")
            else (
                "24h Heartbeat"
                if latest_partner_delivery and str(latest_partner_delivery.get("id") or "").startswith("partner-status:")
                else ""
            )
        )
    )
    effective_owner_last_at = last_cta_at or (latest_owner_delivery or {}).get("at")
    effective_owner_last_subject = last_cta_subject or (latest_owner_delivery or {}).get("subject") or ""

    # 6. Completed steps ledger ("what already ran")
    completed_steps: list[dict[str, Any]] = []
    for p in phases_out:
        for s in (p.get("steps") or []):
            if s.get("status") in ("done", "skipped"):
                completed_steps.append({
                    "key": s["key"],
                    "phase_num": p["num"],
                    "name": s["name"],
                    "step_type_short": s.get("step_type_short") or s.get("kind") or "",
                    "status": s["status"],
                    "by": s.get("by") or "",
                    "completed_at": s.get("completed_at") or "",
                    "note": s.get("note") or "",
                })
    completed_steps.sort(key=lambda c: str(c.get("completed_at") or ""), reverse=True)

    # 7. Single "Next Notification" headline summary
    if owner_status == "active_hold":
        next_notif = {
            "kind": "owner_cta",
            "title": "Release Owner Alert (Hold / Action Needed)",
            "channel": "Email" + (" + Teams" if cta_channels.get("teams") else ""),
            "actual_to": owner_to,
            "intended_to": owner_to,
            "redirected": False,
            "when": owner_when,
        }
    elif partner_active:
        next_notif = {
            "kind": "partner_status",
            "title": partner_purpose,
            "channel": "Email",
            "actual_to": partner_actual_to,
            "intended_to": prod_partner_to,
            "redirected": active_profile == "test",
            "when": partner_when,
        }
    elif step_notifs:
        nxt = step_notifs[0]
        next_notif = {
            "kind": "workflow_step",
            "title": f"P{nxt['phase_num']} · {nxt['name']} ({nxt['key']})",
            "channel": nxt["channel"],
            "actual_to": nxt["actual_to"],
            "intended_to": nxt["intended_to"],
            "redirected": nxt["redirected"],
            "when": f"Opens {nxt['available_at']}" if nxt.get("available_at") else f"Status: {nxt['status']}",
        }
    else:
        next_notif = {
            "kind": "none",
            "title": "No pending notifications",
            "channel": "—",
            "actual_to": [],
            "intended_to": [],
            "redirected": False,
            "when": "All release notifications are complete.",
        }

    return {
        "profile": active_profile,
        "next_notification": {**next_notif, "next_at": next_owner_eta if next_notif.get("kind") == "owner_cta" else (next_partner_eta if next_notif.get("kind") == "partner_status" else (next_notif.get("when") or ""))},
        "owner_cta": {
            "purpose": "Release Owner Alert (Hold / Action Needed)",
            "status": owner_status,
            "channels": cta_channels,
            "to": owner_to,
            "risk_level": risk_level,
            "when": owner_when,
            "next_at": next_owner_eta,
            "last_sent_at": effective_owner_last_at,
            "last_subject": effective_owner_last_subject,
        },
        "partner_status": {
            "purpose": partner_purpose,
            "template": partner_template,
            "status": partner_status_state,
            "status_label": partner_status_label,
            "active": partner_active,
            "actual_to": partner_actual_to,
            "intended_to": prod_partner_to,
            "redirected": active_profile == "test",
            "when": partner_when,
            "next_at": next_partner_eta,
            "last_sent_at": effective_partner_last_at,
            "last_subject": effective_partner_last_subject,
            "last_source": effective_partner_last_source,
            "last_phase": partner_tracker.get("active_phase"),
            "pending_owner_note": str(partner_tracker.get("pending_owner_note") or ""),
        },
        "upcoming_step_notifications": step_notifs,
        "completed_steps": completed_steps,
        "recent_deliveries": deliveries_out[:15],
        "runs": runs_out,
    }


_HIDDEN_UI_PARAM_NAMES = frozenset({"variant"})


def _step_parameter_fields(handler) -> list[dict[str, Any]]:
    fields_out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for role in (HookRole.BUILD, HookRole.PREPARE):
        schema = handler.parameters.get(role)
        for f in getattr(schema, "fields", ()) or ():
            name = getattr(f, "name", None)
            if not name or name in seen or name in _HIDDEN_UI_PARAM_NAMES:
                continue
            seen.add(name)
            fields_out.append({
                "name": name,
                "cli_name": getattr(f, "cli_name", name),
                "required": bool(getattr(f, "required", False)),
                "description": str(getattr(f, "description", "") or ""),
            })
    return fields_out


def build_board_snapshot(
    orch,
    *,
    runs_root: str | None = None,
    config_path: str | None = None,
) -> dict[str, Any]:
    """Build the complete UI-ready `ReleaseBoardSnapshot` for `release-agent/console`."""
    with env_mod.scoped_release_profile(getattr(orch.state, "profile", None)):
        return _build_board_snapshot_inner(orch, runs_root=runs_root, config_path=config_path)


def _build_board_snapshot_inner(
    orch,
    *,
    runs_root: str | None = None,
    config_path: str | None = None,
) -> dict[str, Any]:
    st = orch.state
    selection = orch.scheduling()
    chk = orch.gate.checklist()
    pipeline_summary = st.pipeline_runs if isinstance(st.pipeline_runs, dict) else {}
    top_cards = _build_top_cards(orch, pipeline_summary, selection)

    try:
        active_prof = env_mod.active_profile_name(orch.config_path)
    except Exception:  # noqa: BLE001
        active_prof = "test"
    try:
        allow_prod_writes_override = bool(
            active_prof != "prod" and env_mod.allow_prod_writes_in_test(orch.config_path, active_prof)
        )
    except Exception:  # noqa: BLE001
        allow_prod_writes_override = False

    # Octagonal Entry Gate
    raw_gate_items = chk.get("items") or []
    total_gate = len(raw_gate_items)
    done_gate = sum(1 for item in raw_gate_items if item.get("satisfied"))
    auto_gate_items = [it for it in raw_gate_items if it.get("verify") == "auto"]
    attest_gate_items = [it for it in raw_gate_items if it.get("verify") == "attest"]
    auto_done = sum(1 for it in auto_gate_items if it.get("satisfied"))
    attest_done = sum(1 for it in attest_gate_items if it.get("satisfied"))

    gate_items_out: list[dict[str, Any]] = []
    for it in raw_gate_items:
        iid = it["id"]
        rec = st.readiness_items.get(iid, {}) or {}
        item_know = know_mod.get_knowledge("readiness", iid)
        merged_links: list[dict[str, str]] = []
        seen_urls: set[str] = set()
        for src_links in (
            it.get("links") or (),
            [{"name": c.get("name") or c.get("url"), "url": c.get("url")} for c in (it.get("checks") or ()) if isinstance(c, dict) and c.get("url")],
            (item_know.get("links") or ()) if isinstance(item_know, dict) else (),
        ):
            for ln in src_links:
                if not isinstance(ln, dict):
                    continue
                url = str(ln.get("url") or "").strip()
                if url and url not in seen_urls:
                    seen_urls.add(url)
                    merged_links.append({"name": str(ln.get("name") or ln.get("label") or url), "url": url})
        gate_items_out.append({
            "id": iid,
            "name": it.get("label") or it.get("text") or iid,
            "text": it.get("text") or "",
            "detail": it.get("detail") or "",
            "verify": it.get("verify"),  # 'auto' | 'attest'
            "opt_out": bool(it.get("opt_out")),
            "satisfied": bool(it.get("satisfied")),
            "status": "done" if it.get("satisfied") else (
                "blocked" if it.get("status") in ("fail", "blocked", "declined", "unable", "needs_input") else (
                    "gate" if it.get("verify") == "attest" else "pending"
                )
            ),
            "raw_status": it.get("status"),
            "message": it.get("message") or "",
            "verified_at": rec.get("at"),
            "source": rec.get("source"),
            "override": rec.get("override") if isinstance(rec.get("override"), dict) else None,
            "required_tools": list(it.get("required_tools") or []),
            "window": it.get("window"),
            "checks": list(it.get("checks") or []),
            "links": merged_links,
            "depends_on": list(it.get("depends_on") or []),
            "knowledge": item_know,
        })

    entry_gate = {
        "signed": bool(chk.get("signed")),
        "signed_at": chk.get("signed_at"),
        "active": not bool(chk.get("signed")),
        "blocked": bool(chk.get("blocked")),
        "done": done_gate,
        "total": total_gate,
        "auto_done": auto_done,
        "auto_total": len(auto_gate_items),
        "attest_done": attest_done,
        "attest_total": len(attest_gate_items),
        "summary": f"{done_gate} / {total_gate} verified" if not chk.get("signed") else f"{total_gate} / {total_gate} signed off",
        "items": gate_items_out,
    }

    # Determine phase visual states: completed | current | next | upcoming
    included_phases = list(orch.config.get("phases", []))
    frontier_id = selection.frontier.id if (selection.frontier and entry_gate["signed"]) else None
    current_idx: int | None = None
    if frontier_id is not None:
        current_idx = next((i for i, p in enumerate(included_phases) if p["id"] == frontier_id), None)

    next_idx: int | None = None
    if not entry_gate["signed"]:
        next_idx = 0 if included_phases else None
    elif current_idx is not None and current_idx + 1 < len(included_phases):
        next_idx = current_idx + 1

    hold = selection.focus_hold

    phases_out: list[dict[str, Any]] = []
    total_steps = 0
    done_steps = 0

    for idx, raw_phase in enumerate(included_phases):
        pid = raw_phase["id"]
        p_ready = selection.phase(pid)
        raw_steps = raw_phase.get("steps") or []
        p_total = len(raw_steps)
        p_done = sum(1 for s in raw_steps if selection.step(pid, s["id"]).complete)
        total_steps += p_total
        done_steps += p_done

        if p_total > 0 and p_done == p_total:
            v_state = "completed"
        elif any(st.get_step(pid, s["id"]).status == "blocked" for s in raw_steps):
            v_state = "blocked"
        elif current_idx is not None and idx == current_idx:
            v_state = "current"
        elif next_idx is not None and idx == next_idx:
            v_state = "next"
        else:
            v_state = "upcoming"

        steps_list: list[dict[str, Any]] = []
        for s in raw_steps:
            sid = s["id"]
            s_def = orch.workflow.step(pid, sid)
            handler = orch.handlers.get(pid, sid)
            rec = st.get_step(pid, sid)
            s_ready = selection.step(pid, sid)

            type_meta = _classify_step_type(s_def, handler)
            if rec.status == "skipped" and s_ready.complete:
                ui_status = "skipped"
            elif s_ready.complete:
                ui_status = "done"
            elif rec.status == "blocked":
                ui_status = "blocked"
            elif rec.status in ("in_flight", "running"):
                ui_status = "in_flight"
            elif (
                entry_gate["signed"]
                and p_ready.due
                and s_ready.time_ready
                and s_ready.prerequisites_met
                and (
                    not type_meta["auto_drainable"]
                    or (hold and hold.phase_id == pid and hold.step_id == sid and hold.kind in (HoldKind.GATE.value, HoldKind.ACTION.value))
                )
            ):
                ui_status = "gate"
            elif entry_gate["signed"] and p_ready.due and s_ready.time_ready and s_ready.prerequisites_met:
                ui_status = "ready"
            elif not p_ready.due or not s_ready.time_ready:
                ui_status = "scheduled"
            else:
                ui_status = "pending"

            diag = None
            if rec.status == "blocked" and runs_root and config_path:
                try:
                    diag = DIAG.effective_diagnosis_for_step(
                        orch, runs_root, config_path, pid, sid, fetch_live_logs=False
                    )
                except Exception:  # noqa: BLE001
                    diag = rec.data.get("ai_diagnosis") if isinstance(rec.data, dict) else None

            remed = None
            now_utc = (
                orch.now_local.astimezone(timezone.utc)
                if getattr(orch.now_local, "tzinfo", None)
                else datetime.now(timezone.utc)
            )
            stall_info = (
                drain_mod.detect_in_flight_stall(s_def.key, rec, now_utc)
                if rec.status == "in_flight"
                else None
            )
            avail_actions = _available_step_actions(
                pid, sid, s_def, rec, type_meta, can_change_ccd=st.scope.can_change_ccd
            )
            if stall_info is not None:
                avail_actions.add("retry_step")
                avail_actions.add("diagnose_ai")
            if rec.status == "blocked":
                try:
                    remed = remed_mod.step_remediation(
                        st.release_id,
                        pid,
                        sid,
                        rec.note or "",
                        available_actions=avail_actions,
                        links=list(rec.links or []),
                    )
                except Exception:  # noqa: BLE001
                    remed = None

            step_know = know_mod.get_knowledge(pid, sid)
            gate_extra = None
            if s_def.is_gate and handler.gate_hold_view is not None and ui_status in ("gate", "blocked"):
                try:
                    gate_extra = handler.gate_hold_view(st)
                except Exception:  # noqa: BLE001
                    gate_extra = None

            step_links = list(rec.links or [])
            if pid == "sdk_hotfix_prep" and sid == "commit_changes":
                existing_urls = {str(l.get("url") or "") for l in step_links if isinstance(l, dict)}
                sdk_repo_web = {
                    "common": ("Common", "https://github.com/AzureAD/microsoft-authentication-library-common-for-android"),
                    "msal": ("MSAL", "https://github.com/AzureAD/microsoft-authentication-library-for-android"),
                    "broker": ("Broker", "https://msft.ghe.com/security/ad-accounts-for-android"),
                }
                for comp_key in ("common", "msal", "broker"):
                    ver = str((st.versions or {}).get(comp_key) or "").strip()
                    if not ver or ver.lower() == "skip":
                        continue
                    label, web = sdk_repo_web[comp_key]
                    br_url = f"{web}/tree/working/release/{ver}"
                    if br_url not in existing_urls:
                        step_links.append({"name": f"{label} working/release/{ver}", "url": br_url})
                        existing_urls.add(br_url)
                sdk_run_id = (
                    ((st.pipeline_runs or {}).get("sdk_hotfix") or {}).get("run_id")
                    or (st.hotfix or {}).get("sdk_hotfix_run_id")
                )
                if sdk_run_id:
                    run_url = P.sdk_hotfix_build_url(sdk_run_id)
                    if run_url not in existing_urls:
                        step_links.append({"name": f"SDK Hotfix #{sdk_run_id}", "url": run_url})
            elif pid == "hotfix_prep" and sid == "commit_changes":
                rel_br = str((st.versions or {}).get("authenticator") or "").strip()
                if rel_br:
                    wrk_br = rel_br if rel_br.startswith("working-") else f"working-{rel_br}"
                    wrk_url = P.auth_branch_url(wrk_br)
                    if not any(isinstance(l, dict) and l.get("url") == wrk_url for l in step_links):
                        step_links.append({"name": wrk_br, "url": wrk_url})

            steps_list.append({
                "key": s_def.key,
                "phase": pid,
                "id": sid,
                "name": s_def.name,
                "kind": s_def.kind.value,
                "step_family": type_meta["step_family"],
                "step_kind": type_meta["step_kind"],
                "step_type": type_meta["step_type"],
                "step_type_label": type_meta["step_type_label"],
                "step_type_short": type_meta["step_type_short"],
                "auto_drainable": type_meta["auto_drainable"],
                "status": ui_status,
                "raw_status": rec.status,
                "requires_approval": bool(s_def.requires_approval or s_def.is_gate),
                "is_gate": bool(s_def.is_gate),
                "is_human": bool(s_def.is_human_action or s_def.kind == StepKind.ATTESTATION),
                "is_notification": bool(handler.notification),
                "pollable": bool(s_def.pollable),
                "required_tools": list(s_def.required_tools or ()),
                "write_command": s_def.write_command,
                "approval_command": s_def.approval_command,
                "depends_on": list(s_def.depends_on),
                "prerequisites_met": bool(s_ready.prerequisites_met),
                "phase_due": bool(p_ready.due),
                "time_ready": bool(s_ready.time_ready),
                "available_at": s_ready.available_at or (p_ready.opens.isoformat() if (not p_ready.due and p_ready.opens) else None),
                "unavailable_reason": s_ready.unavailable_reason,
                "completed_at": rec.completed_at,
                "by": rec.by,
                "note": rec.note or "",
                "links": step_links,
                "data": dict(rec.data or {}),
                "execution": orch.step_execution(pid, sid) if not s_ready.complete else {},
                "gate_view": gate_extra,
                "diagnosis": diag,
                "remediation": remed,
                "stall_info": stall_info,
                "available_actions": sorted(avail_actions),
                "knowledge": step_know,
                "parameter_fields": _step_parameter_fields(handler),
                "recommended_skills": _recommended_skills(pid, sid, top_cards, rec),
            })

        opens = p_ready.opens
        phases_out.append({
            "num": raw_phase.get("checklist_phase", idx),
            "id": pid,
            "name": raw_phase["name"],
            "visual_state": v_state,  # 'completed' | 'blocked' | 'current' | 'next' | 'upcoming'
            "done": p_done,
            "total": p_total,
            "due": bool(p_ready.due),
            "anchor": raw_phase.get("anchor"),
            "opens": opens.isoformat() if opens else None,
            "steps": steps_list,
        })

    # Determine default selected focus key for inspector
    focus_key: str | None = None
    if not entry_gate["signed"]:
        first_unsat = next((it for it in entry_gate["items"] if not it["satisfied"]), None)
        focus_key = f"readiness.{first_unsat['id']}" if first_unsat else "readiness"
    elif hold and hold.phase_id and hold.step_id:
        focus_key = f"{hold.phase_id}.{hold.step_id}"
    elif frontier_id:
        cur_p = next((p for p in phases_out if p["id"] == frontier_id), None)
        if cur_p:
            first_open = next((s for s in cur_p["steps"] if s["status"] not in ("done", "skipped")), None)
            focus_key = first_open["key"] if first_open else (cur_p["steps"][0]["key"] if cur_p["steps"] else None)

    drain_journal = _build_drain_journal(
        orch,
        selection,
        runs_root=runs_root,
        active_profile=active_prof,
        phases_out=phases_out,
    )

    rc_reports = _collect_rc_reports(st)
    bake_reports = _collect_bake_reports(st)

    scope = st.scope
    rel_kind = scope.release_kind
    rel_targets = list(scope.targets)
    capabilities = {
        "has_rc_report": orch.workflow.step("build_verify", "rc_report_generate") is not None,
        "has_rollout_report": orch.workflow.phase("monitor") is not None,
        "can_change_ccd": scope.can_change_ccd,
        "uses_pipeline_3155": scope.uses_pipeline_3155,
    }

    halt_play_status = (
        deepcopy((st.halt or {}).get("play_status"))
        if isinstance(st.halt, dict) and isinstance((st.halt or {}).get("play_status"), dict)
        else None
    )
    halt_play_warning = None
    if st.halt and isinstance(halt_play_status, dict):
        tr_lbl = str(halt_play_status.get("track") or "Play Store").capitalize()
        lc_lbl = str(halt_play_status.get("lifecycle_state") or "ACTIVE")
        if halt_play_status.get("still_live"):
            halt_play_warning = (
                f"Local orchestrator is paused, but Google Play {tr_lbl} track is STILL LIVE ({lc_lbl}). "
                "Open Google Play Console and click 'Halt rollout' immediately!"
            )
        elif halt_play_status.get("unverified"):
            halt_play_warning = (
                f"Local orchestrator is paused, and Google Play {tr_lbl} status could not be verified "
                "(check VPN / Play Console directly to confirm the rollout is halted)."
            )

    return {
        "release_id": st.release_id,
        "release_kind": rel_kind,
        "targets": rel_targets,
        "hotfix": deepcopy(st.hotfix),
        "capabilities": capabilities,
        "target_month": st.target_month,
        "target_month_label": schedule.target_month_label(st),
        "ccd": st.ccd,
        "ccd_source": st.ccd_source,
        "ccd_conflict": st.ccd_conflict,
        "owner_email": st.owner_email,
        "owner_name": st.owner_name,
        "timezone": st.timezone or schedule.DEFAULT_TZ,
        "active_profile": active_prof,
        "allow_prod_writes_in_test": allow_prod_writes_override,
        "lifecycle_status": selection.status,
        "halted": bool(st.halt),
        "halt_reason": (st.halt or {}).get("reason"),
        "halt_play_status": halt_play_status,
        "halt_play_warning": halt_play_warning,
        "cancelled": bool(st.cancellation),
        "done": done_steps,
        "total": total_steps,
        "percent": round(100 * done_steps / total_steps) if total_steps else 0,
        "updated_at": st.updated_at,
        "focus_key": focus_key,
        "top_cards": top_cards,
        "entry_gate": entry_gate,
        "phases": phases_out,
        "rc_reports": rc_reports,
        "bake_reports": bake_reports,
        "drain_journal": drain_journal,
        "resources": dict(st.resources or {}),
    }


def _collect_rc_reports(st: ReleaseState) -> list[dict[str, Any]]:
    """Collect saved RC verification HTML reports (newest RC first) from step data + reports dir."""
    import os
    import re
    from pathlib import Path
    from urllib.parse import quote

    by_rc: dict[Any, dict[str, Any]] = {}
    # Canonical owner of RC report metadata is `build_verify.rc_report_generate`.
    rec = st.get_step("build_verify", "rc_report_generate")
    data = rec.data if isinstance(rec.data, dict) else {}
    for item in (data.get("rc_reports") or []):
        if isinstance(item, dict) and item.get("url"):
            rc_k = item.get("rc")
            if rc_k not in by_rc:
                by_rc[rc_k] = dict(item)
    if data.get("report_url") and data.get("rc") not in by_rc:
        rc_k = data.get("rc")
        by_rc[rc_k] = {
            "rc": rc_k,
            "label": f"RC{rc_k} Verification Report" if rc_k is not None else "RC Verification Report",
            "subject": data.get("subject") or "",
            "path": data.get("report_path") or "",
            "url": data["report_url"],
            "generated_at": data.get("generated_at") or rec.completed_at or "",
        }

    # Also discover any persisted report files on disk (e.g. RC1 + RC2 history)
    safe_rid = re.sub(r"[^A-Za-z0-9._-]+", "_", str(st.release_id or "")).strip("_")
    override = os.environ.get("RELEASE_AGENT_REPORTS_DIR")
    reports_root = Path(override).expanduser() if override else (Path.home() / "android-release-reports")
    if safe_rid and reports_root.exists():
        pat = re.compile(rf"^{re.escape(safe_rid)}-rc(\d+)-verification-report\.html$", re.IGNORECASE)
        for f in reports_root.glob(f"{safe_rid}-rc*-verification-report.html"):
            m = pat.match(f.name)
            rc_val = int(m.group(1)) if m else None
            if rc_val in by_rc:
                continue
            abs_str = str(f.resolve())
            try:
                mtime = datetime.fromtimestamp(f.stat().st_mtime, tz=timezone.utc).isoformat()
            except OSError:
                mtime = ""
            by_rc[rc_val] = {
                "rc": rc_val,
                "label": f"RC{rc_val} Verification Report" if rc_val is not None else "RC Verification Report",
                "subject": "",
                "path": abs_str,
                "url": f"/api/releases/report?path={quote(abs_str, safe='')}",
                "generated_at": mtime,
            }

    out = list(by_rc.values())
    out.sort(key=lambda r: (r.get("rc") if isinstance(r.get("rc"), int) else -1, str(r.get("generated_at") or "")), reverse=True)
    return out


_BAKE_RING_SPECS: tuple[tuple[str, str], ...] = (
    ("bake_prod_100", "100% Production"),
    ("bake_prod_50", "50% Production"),
    ("bake_prod_25", "25% Production"),
    ("bake_prod_5", "5% Production"),
    ("bake_beta", "100% Beta"),
)


def _collect_bake_reports(st: ReleaseState) -> list[dict[str, Any]]:
    """Collect live Phase-6 Rollout / Bake Health Reports (active/most-advanced ring first)."""
    import os
    import re
    from pathlib import Path
    from urllib.parse import quote

    safe_rid = re.sub(r"[^A-Za-z0-9._-]+", "_", str(st.release_id or "")).strip("_")
    override = os.environ.get("RELEASE_AGENT_REPORTS_DIR")
    reports_root = Path(override).expanduser() if override else (Path.home() / "android-release-reports")

    out: list[dict[str, Any]] = []
    for sid, ring_label in _BAKE_RING_SPECS:
        rec = st.get_step("monitor", sid)
        data = rec.data if isinstance(rec.data, dict) else {}
        if not (data.get("adoption") or data.get("play_console") or data.get("checked_at")):
            attempt = (st.task_attempts or {}).get(f"monitor.{sid}") if isinstance(st.task_attempts, dict) else None
            history = attempt.get("history") if isinstance(attempt, dict) else None
            if isinstance(history, list):
                for entry in reversed(history):
                    step_snap = entry.get("step") if isinstance(entry, dict) else None
                    hist_data = step_snap.get("data") if isinstance(step_snap, dict) else None
                    if isinstance(hist_data, dict) and (
                        hist_data.get("adoption") or hist_data.get("play_console") or hist_data.get("checked_at")
                    ):
                        data = hist_data
                        break
        report_url = str(data.get("report_url") or "").strip()
        report_path = str(data.get("report_path") or "").strip()
        if not report_url and safe_rid and reports_root.exists():
            candidate = (reports_root / f"{safe_rid}-rollout-{sid}.html").resolve()
            if candidate.is_file():
                report_path = str(candidate)
                report_url = f"/api/releases/report?path={quote(report_path, safe='')}"
        if not report_url and not data.get("checked_at"):
            continue
        adoption = data.get("adoption") if isinstance(data.get("adoption"), dict) else {}
        play = data.get("play_console") if isinstance(data.get("play_console"), dict) else {}
        icms = data.get("icms") if isinstance(data.get("icms"), dict) else {}
        out.append({
            "step_id": sid,
            "ring_label": ring_label,
            "label": f"{ring_label} Bake Report",
            "status": rec.status,
            "verdict": str(data.get("verdict") or "healthy"),
            "app_version": data.get("app_version"),
            "baseline_version": data.get("baseline_version"),
            "elapsed_business_days": data.get("elapsed_business_days"),
            "required_business_days": data.get("required_business_days"),
            "adoption_pct": adoption.get("adoption_pct") if adoption.get("status") == "ok" else None,
            "min_adoption_pct": data.get("min_adoption_pct"),
            "play_anr_pct": play.get("user_perceived_anr_rate_pct") if play.get("status") == "ok" else None,
            "play_crash_pct": play.get("user_perceived_crash_rate_pct") if play.get("status") == "ok" else None,
            "blocking_icms": len(icms.get("blocking") or ()) if icms.get("status") == "ok" else None,
            "anomaly_count": len(data.get("anomalies") or ()),
            "degraded_count": len(data.get("degraded") or ()),
            "watch_count": len(data.get("warnings") or ()),
            "drain_count": int(data.get("drain_count") or 0),
            "checked_at": data.get("checked_at") or rec.completed_at or "",
            "path": report_path,
            "snapshot_path": str(data.get("snapshot_path") or "").strip(),
            "url": report_url,
            "ai_triage": data.get("ai_triage") if isinstance(data.get("ai_triage"), dict) else None,
        })
    return out
