"""Compose the Phase-2 RC report model from captured evidence, without live discovery.

Notification preserves exact source/content lineage. Quality verdicts are
recommendations: the separate HUMAN rc_report_gate decides approve/deny after
notification and the independent telemetry prerequisite.
"""
from __future__ import annotations

from hashlib import sha256

from orchestrator.delivery import fingerprint
from steps.build_verify import auth_ecs as A, _rc_report_rendering as R
from steps.build_verify._common import build_url, latest_rc, valid_id, valid_counts
from steps.lib.context import release_ctx
from tools import pipelines as P
from tools.coordinates import coords
from tools.pipelines.test_evidence import require, validate_snapshot_tests, result_links

# The Phase-2 recommendation threshold; it never replaces the human approval gate.
RC_UI_PASS_THRESHOLD = coords.gate("rc_ui_pass_pct")

# The broker-libraries cherry-pick process — the exit for a REAL product bug behind the
# UI failures (patch → orchestrator triggers a fresh RC). Surfaced in the block detail.
CHERRY_PICK_TSG = ("https://eng.ms/docs/microsoft-security/identity/"
                   "entra-developer-application-platform/auth-client/"
                   "authn-sdk-msal-android/android-auth-libraries/releases/"
                   "internal-release-checklist/cherry-pick-process-for-broker-libraries")
AUTH_CHERRY_PICK_TSG = ("https://identitydivision.visualstudio.com/IdentityWiki/_git/"
                        "IdentityWiki.wiki?path=/IdentityWiki/Services/"
                        "Microsoft-Authenticator/Release/Android/"
                        "Cherry%252DPick-to-Android-Release-Instructions.md"
                        "&version=GBwikiMaster&line=1&_a=preview")

# Map canonical state.versions (lowercase) to the RC report's SDK display shape.
_VMAP = {"common": "Common", "msal": "Msal", "broker": "Broker"}


def report_source_matches(context) -> list[dict]:
    """Bind raw captured inputs, including metadata omitted by the renderer."""
    return [
        {"path": ["pipeline_runs"], "hash": fingerprint(context.evidence.pipeline_runs)},
        *[
            {"path": [name], "hash": fingerprint(getattr(context.release, name))}
            for name in ("release_id", "ccd", "target_month", "owner_email",
                         "owner_name", "timezone", "versions")
        ],
    ]


def report_lineage(context, html: str) -> dict:
    matches = report_source_matches(context)
    return {
        "source_matches": matches,
        "source_digest": fingerprint(matches),
        "content_sha256": sha256(html.encode("utf-8")).hexdigest(),
    }


def _caps_versions(context) -> dict:
    sv = getattr(context.release, "versions", None) or {}
    return {cap: sv[low] for low, cap in _VMAP.items() if sv.get(low)}


def ui_evidence_issues(model):
    issues = []
    for provider in ("ECS", "Local"):
        tests = ((model.get("mrwp") or {}).get(provider) or {}).get("tests") or {}
        if tests.get("count_basis") != P.MRWP_COUNT_BASIS:
            issues.append(f"MRWP {provider}: stale/unreconciled counts; refresh verification "
                          "for distinct-test pass-any evidence")
        try:
            ui = P.ui_stress_counts(tests)
        except ValueError as exc:
            issues.append(f"MRWP {provider}: invalid UI+Stress evidence ({exc})")
            continue
        if not valid_counts(ui) or ui["total"] != ui["passed"] + ui["failed"]:
            issues.append(f"MRWP {provider}: missing or invalid non-zero UI+Stress results")
    return issues


def report_readiness(model):
    """Failures are reportable; unresolved, in-flight or invalid evidence is not."""
    issues = []
    include_sdk = model.get("include_sdk", True)
    include_auth = model.get("include_auth", True)
    if not valid_id(model.get("rc")):
        issues.append("Current RC iteration has not been identified")
    if include_sdk:
        for name in ("checker", "orchestrator"):
            section = model.get(name) or {}
            if not valid_id(section.get("run_id")) or section.get("error"):
                issues.append(f"{name}: missing verified run id")
        for provider in ("ECS", "Local"):
            run = (model.get("mrwp") or {}).get(provider) or {}
            if (not valid_id(run.get("run_id")) or run.get("complete") is not True
                    or type(run.get("total")) is not int or run["total"] <= 0
                    or type(run.get("ran")) is not int or run["ran"] != run["total"]
                    or run.get("never_ran") or run.get("error")):
                issues.append(f"{provider if provider.startswith('MRWP') else 'MRWP ' + provider}: missing completed stage snapshot")
            if run.get("failed_suites_error"):
                issues.append(f"MRWP {provider}: failure details unavailable ({run['failed_suites_error']})")
        issues.extend(ui_evidence_issues(model))
    if include_auth:
        issues.extend(A.auth_evidence_issues(model))
    evidence = model.get("ui_evidence")
    issues.extend(evidence["issues"] if isinstance(evidence, dict) else
                  ["Source investigation evidence not prepared; refresh rc_report"])
    return {"ready": not issues, "issues": issues,
            "detail": "RC report evidence not ready: " + "; ".join(issues) if issues else
                      "Current RC evidence is ready."}


def prepare_report_evidence(model):
    """Prepare source-only investigation facts; Phase 2 never selects target plan configs."""
    include_sdk = model.get("include_sdk", True)
    providers, failures, issues, recovered = [], [], [], []
    if include_sdk:
        for flight in ("ECS", "Local"):
            snapshot = (model.get("mrwp") or {}).get(flight)
            try:
                require(valid_id(model.get("rc")), "current RC not identified")
                bid, tests = validate_snapshot_tests(snapshot)
                providers.append({"flight": flight, "build_id": bid, "distinct_tests": len(tests),
                                  "source_executions": sum(len(t["attempts"]) for _, t in tests)})
                for suite, test in tests:
                    if test["verdict"] == "Failed":
                        cid = P._ui_case_id_from_result({"testCaseTitle": test["title"]})
                        failures.append({"product": "Broker", "provider": flight, "suite": suite,
                                         "category": P.classify_test_run(suite),
                                         "title": test["title"],
                                         "case_id": cid,
                                         "links": result_links(test["attempts"], "engineering")})
                for suite in snapshot["tests"]["suites"]:
                    for test in suite["test_results"]:
                        if test["recovered"]:
                            recovered.append({"provider": flight, "suite": suite["name"],
                                              "title": test["title"], "outcomes": test["outcome_counts"]})
            except (ValueError, TypeError, KeyError, AttributeError) as exc:
                issues.append(f"Broker {flight} evidence unavailable: {exc}; refresh Phase-2 verification")
        if len(providers) == 2 and providers[0]["build_id"] == providers[1]["build_id"]:
            issues.append("Broker evidence unavailable: ECS and Local reference the same build; refresh verification")
    auth_facts = None
    if model.get("auth"):
        build = model["auth"].get("build") or {}
        if build.get("result") not in ("failed", "canceled"):
            ok, source, detail = P.inspect_auth_ui_evidence({"rc": model.get("rc"), "auth": model["auth"]})
            if not ok:
                issues.append(f"Authenticator evidence unavailable: {detail}")
            else:
                auth_facts = source["provenance"]
                for failure in source["failures"]:
                    cid = failure.get("case_id") or P._ui_case_id_from_result({"testCaseTitle": failure["title"]})
                    failures.append({"product": "Authenticator", "provider": "ECS",
                                     "suite": failure["suite"], "title": failure["title"],
                                     "case_id": cid,
                                     "report_only": failure["suite"] == P.MONTHLY_REPORT_ONLY,
                                     "links": failure["links"]})
    model["ui_evidence"] = {
        "providers": providers, "auth": auth_facts, "failures": failures, "issues": issues,
        "policy": P.AUTH_MAPPING_NOTE if model.get("auth") else "",
        "recovered": sorted(recovered, key=lambda r: (r["provider"], r["suite"], r["title"])),
    }
    return model


def enrich_failure_owners(model, *, force: bool = False) -> dict:
    """Attach ADO Test Case owners (`System.AssignedTo`) to failing UI tests in `model['ui_evidence']`.

    Skipped automatically under pytest unless `force=True` so unit tests stay offline/fast.
    """
    import os
    if not force and os.environ.get("PYTEST_CURRENT_TEST"):
        return model
    failures = ((model.get("ui_evidence") or {}).get("failures")) or []
    case_ids = [
        f.get("case_id") or P._ui_case_id_from_result({"testCaseTitle": f.get("title")})
        for f in failures
        if isinstance(f, dict)
    ]
    owners = P.fetch_test_case_owners(case_ids)
    if not owners:
        return model
    for f in failures:
        if not isinstance(f, dict):
            continue
        cid = f.get("case_id") or P._ui_case_id_from_result({"testCaseTitle": f.get("title")})
        if cid and cid in owners:
            f["case_id"] = cid
            f["owner"] = owners[cid]
    return model


def rc_report_model(context, timeout=120):
    """The Phase-2 RC report model — assembled from the RECORD in state.pipeline_runs
    (the verification steps stored it), NOT a live re-discovery. Uses the LATEST RC
    iteration (rcs[-1]) and routes through `tools.pipelines.assemble_rc_model` — the SAME
    assembler the live path uses — so the state-based model can't drift from the live one.
    """
    pr = getattr(context.evidence, "pipeline_runs", None) or {}
    ch = pr.get("checker") or {}
    o = pr.get("orchestrator") or {}
    rc = latest_rc(context)

    checker = {"fired": bool(ch.get("run_id")), "run_id": ch.get("run_id"), "when": ch.get("when")}
    # healthy=True is true by construction here: rc_report only runs AFTER orchestrator_health
    # passed (a failed pre-gate stage blocks that step, so we never reach this with an
    # unhealthy orchestrator). The live path (release_report) derives it from stages.
    orchestrator = {"found": bool(o.get("run_id")), "healthy": True,
                    "run_id": o.get("run_id"), "versions": _caps_versions(context),
                    "parked": o.get("parked")}
    mrwp = {}
    for slot, prov in (("ecs", "ECS"), ("local", "Local")):
        s = rc.get(slot)
        if not s:
            continue
        mrwp[prov] = {
            "run_id": s.get("run_id"), "complete": s.get("complete"),
            "ran": s.get("ran"), "total": s.get("total"),
            "failed_stages": s.get("failed_stages") or [],
            "yellow_stages": s.get("yellow_stages") or [],
            "never_ran": s.get("never_ran") or [],
            "tests": s.get("tests"), "failed_suites": s.get("failed_suites"),
            "tests_error": s.get("tests_error"),
            "failed_suites_error": s.get("failed_suites_error"),
        }
    targets = getattr(context.release, "targets", None) or ("sdk", "authenticator")
    has_sdk = "sdk" in targets
    has_auth = "authenticator" in targets
    rel_kind = getattr(context.release, "release_kind", "monthly") or "monthly"
    return prepare_report_evidence(P.assemble_rc_model(
        context.release.release_id, checker, orchestrator, mrwp,
        rc=rc.get("rc"), auth=rc.get("auth") if has_auth else None,
        include_sdk=has_sdk, include_auth=has_auth, release_kind=rel_kind))


def rc_run_links(model) -> list:
    """Durable links to EVERY pipeline run the RC verification evaluated — the Code
    Complete Checker, the Release Orchestrator, and both MRWP (ECS + Local) runs — so the
    recorded step points at each artifact behind the verdict (surfaced in the step's
    Details). Only runs with a resolved id are included."""
    out = []
    ch = (model.get("checker") or {}).get("run_id")
    if ch:
        out.append({"name": "Code Complete Checker run", "url": build_url(ch)})
    orid = (model.get("orchestrator") or {}).get("run_id")
    if orid:
        out.append({"name": "Release Orchestrator run", "url": build_url(orid)})
    for prov in ("ECS", "Local"):
        rid = ((model.get("mrwp") or {}).get(prov) or {}).get("run_id")
        if rid:
            out.append({"name": f"MRWP {prov} run", "url": build_url(rid)})
    # Authenticator ECS build + its post-build UI-test run (msazure/One), when captured.
    a = model.get("auth") or {}
    if a:
        ab = (a.get("build") or {}).get("run_id")
        if ab:
            out.append({"name": "Authenticator ECS build", "url": A.auth_build_url(ab)})
        at = (a.get("test") or {}).get("run_id")
        if at:
            out.append({"name": "Authenticator ECS UI tests", "url": A.auth_build_url(at)})
    return out


def _ui_failing_suites_summary(model, limit=6) -> str:
    """A compact 'Top UI failures' list across both providers, or '' when none."""
    suites = []
    for prov in ("ECS", "Local"):
        for s in (((model.get("mrwp") or {}).get(prov) or {}).get("failed_suites") or []):
            if s.get("category", "ui") in ("ui", "stress") and s.get("failed"):
                suites.append((prov, s))
    suites.sort(key=lambda ps: (-ps[1]["failed"], ps[0], ps[1]["name"]))
    if not suites:
        return ""
    return "\nTop UI+Stress failures (summary; full details in report):\n" + "\n".join(
        f"  \u2022 [{prov}; {P._CATEGORY_LABEL[s.get('category', 'ui')]}] "
        f"{s['name']}: {s['failed']}/{s['total']} distinct tests failed"
        for prov, s in suites[:limit])


def mrwp_provider_gate(model, provider: str) -> dict:
    """Evaluate a single MRWP leg (`'ECS'` or `'Local'`) independently against `RC_UI_PASS_THRESHOLD` (>=90%)."""
    thr = RC_UI_PASS_THRESHOLD
    tests = ((model.get("mrwp") or {}).get(provider) or {}).get("tests") or {}
    if tests.get("count_basis") != P.MRWP_COUNT_BASIS:
        return {
            "provider": provider, "ui_total": 0, "ui_passed": 0, "ui_failed": 0,
            "pass_pct": None, "threshold": thr, "coverage": "UI+Stress",
            "verdict": "unavailable", "blocking": True,
            "detail": f"MRWP {provider}: stale/unreconciled or missing UI+Stress counts.",
        }
    try:
        ui = P.ui_stress_counts(tests)
    except ValueError as exc:
        return {
            "provider": provider, "ui_total": 0, "ui_passed": 0, "ui_failed": 0,
            "pass_pct": None, "threshold": thr, "coverage": "UI+Stress",
            "verdict": "unavailable", "blocking": True,
            "detail": f"MRWP {provider}: invalid UI+Stress evidence ({exc}).",
        }
    if not valid_counts(ui) or ui["total"] != ui["passed"] + ui["failed"]:
        return {
            "provider": provider, "ui_total": 0, "ui_passed": 0, "ui_failed": 0,
            "pass_pct": None, "threshold": thr, "coverage": "UI+Stress",
            "verdict": "unavailable", "blocking": True,
            "detail": f"MRWP {provider}: missing or invalid non-zero UI+Stress results.",
        }
    total, passed, failed = ui["total"], ui["passed"], ui["failed"]
    pct = round(passed * 100.0 / total, 1)
    base = {
        "provider": provider, "ui_total": total, "ui_passed": passed, "ui_failed": failed,
        "pass_pct": pct, "threshold": thr, "coverage": "UI+Stress",
    }
    if passed == total:
        return {**base, "verdict": "clean", "blocking": False,
                "detail": f"MRWP {provider} UI+Stress 100% ({passed}/{total})."}
    if passed * 100 >= thr * total:
        return {**base, "verdict": "warn", "blocking": False,
                "detail": f"MRWP {provider} UI+Stress {pct}% ({passed}/{total}, >= {thr:.0f}% gate)."}
    return {**base, "verdict": "attention", "blocking": True,
            "detail": f"MRWP {provider} UI+Stress {pct}% ({passed}/{total}, BELOW {thr:.0f}% gate)."}


def rc_ui_gate(model) -> dict:
    """Evaluate BOTH MRWP UI+Stress legs (`ECS` and `Local`) SEPARATELY against `RC_UI_PASS_THRESHOLD` (>=90%).

    Returns `{ui_total, ui_passed, ui_failed, pass_pct, threshold, legs, verdict, blocking, detail}` where:
      * `'clean'`       — both MRWP ECS and MRWP Local are 100% clean.
      * `'unavailable'` — missing/invalid UI+Stress evidence in either MRWP leg.
      * `'warn'`        — BOTH MRWP ECS >= 90% AND MRWP Local >= 90% (at least one < 100%).
      * `'attention'`   — EITHER MRWP ECS < 90% OR MRWP Local < 90%: HOLD/BLOCK.
    """
    if not model.get("include_sdk", True):
        return {
            "ui_total": 0, "ui_passed": 0, "ui_failed": 0,
            "pass_pct": None, "threshold": RC_UI_PASS_THRESHOLD,
            "coverage": "UI+Stress", "legs": {},
            "verdict": "skipped", "blocking": False,
            "detail": "MRWP UI verification skipped (Authenticator-only hotfix).",
        }
    ecs_leg = mrwp_provider_gate(model, "ECS")
    local_leg = mrwp_provider_gate(model, "Local")
    legs = {"ECS": ecs_leg, "Local": local_leg}
    ui_total = ecs_leg["ui_total"] + local_leg["ui_total"]
    ui_pass = ecs_leg["ui_passed"] + local_leg["ui_passed"]
    ui_fail = ecs_leg["ui_failed"] + local_leg["ui_failed"]
    thr = RC_UI_PASS_THRESHOLD
    missing = ui_evidence_issues(model)
    base = {
        "ui_total": ui_total, "ui_passed": ui_pass, "ui_failed": ui_fail,
        "threshold": thr, "coverage": "UI+Stress", "legs": legs,
    }
    if missing or ecs_leg["verdict"] == "unavailable" or local_leg["verdict"] == "unavailable":
        return {**base, "pass_pct": None, "verdict": "unavailable", "blocking": True,
                "detail": "; ".join(missing) + ". Capture both providers before evaluating."}
    pass_pct = round(ui_pass * 100.0 / ui_total, 1)
    per_leg_summary = (
        f"MRWP ECS {ecs_leg['pass_pct']}% ({ecs_leg['ui_passed']}/{ecs_leg['ui_total']}) · "
        f"MRWP Local {local_leg['pass_pct']}% ({local_leg['ui_passed']}/{local_leg['ui_total']})"
    )
    if ecs_leg["verdict"] == "clean" and local_leg["verdict"] == "clean":
        return {**base, "pass_pct": pass_pct, "verdict": "clean", "blocking": False,
                "detail": (f"UI+Stress pass rate 100% ({per_leg_summary}) — all UI+Stress "
                           f"distinct tests passed in both MRWP legs. Proceeding to bug bash.")}
    below_legs = [p for p, g in legs.items() if g["blocking"]]
    if not below_legs:
        return {**base, "pass_pct": pass_pct, "verdict": "warn", "blocking": False,
                "detail": (f"{per_leg_summary} \u2014 both MRWP legs clear the {thr:.0f}% gate "
                           f"({ui_fail} total failing distinct tests). Proceeding to bug bash; "
                           f"release owner: investigate failing UI+Stress tests in parallel "
                           f"(a later step confirms the retest, so bug bash is not blocked)."
                           + _ui_failing_suites_summary(model))}
    below_desc = ", ".join(f"MRWP {p} ({legs[p]['pass_pct']}%)" for p in below_legs)
    return {**base, "pass_pct": pass_pct, "verdict": "attention", "blocking": True,
            "detail": (
                f"{per_leg_summary} \u2014 {below_desc} BELOW the {thr:.0f}% threshold "
                f"(each leg is gated separately). "
                f"First decide whether this is automation flakiness or a real product bug, "
                f"then take ONE of three exits:\n"
                f"1) Re-trigger (flaky) \u2014 if these are flaky suites, re-run the failed RC "
                f"stage/test run (or `retrigger-rc` to advance ECS+Local together with RC parity), "
                f"then run `rerun --release <id> --phase build_verify --step orchestrator_health --reason \"...\"`.\n"
                f"2) Cherry-pick (real bug) \u2014 if a product bug is driving the failures, patch "
                f"it via the broker cherry-pick process ({CHERRY_PICK_TSG}); the orchestrator "
                f"then triggers a fresh RC. Run `rerun --release <id> --phase build_verify --step orchestrator_health --reason \"...\"`.\n"
                f"3) Owner decision \u2014 standard `approve` at `rc_report_gate` requires all 3 UI legs "
                f"(MRWP ECS, MRWP Local, Auth ECS UI) >= {thr:.0f}%. To accept confirmed lab/infra "
                f"flakiness after team review, pass `approve --release <id> --override-threshold "
                f"--comment \"<why>\"`, or `deny --release <id> --comment \"<why>\"` to hold. "
                f"Never skip the approval gate."
                + _ui_failing_suites_summary(model))}


def evaluate_rc_three_leg_state(pipeline_runs: dict, skipped_steps: set[str] | frozenset[str] = frozenset()) -> dict:
    """Evaluate all 3 Phase-2 UI test legs (`MRWP ECS`, `MRWP Local`, `Authenticator ECS UI`)
    separately from `pipeline_runs["rcs"][-1]`. Pure function (no mutable state reads)."""
    pr = pipeline_runs or {}
    rcs = pr.get("rcs") or []
    cur = rcs[-1] if rcs and isinstance(rcs[-1], dict) else {}
    thr = RC_UI_PASS_THRESHOLD
    auth_thr = A.AUTH_UI_PASS_THRESHOLD
    legs = {}
    unavailable = []
    below = []

    for slot, label, step_id in (
        ("ecs", "MRWP ECS", "mrwp_ecs"),
        ("local", "MRWP Local", "mrwp_local"),
    ):
        if step_id in skipped_steps:
            legs[slot] = {"label": label, "verdict": "skipped", "blocking": False, "pass_pct": None}
            continue
        lane = cur.get(slot) or {}
        tests = lane.get("tests") or {}
        if (isinstance(tests.get("suites"), list)
                and tests.get("category_basis") != P.TEST_CATEGORY_BASIS):
            try:
                from tools.pipelines.test_evidence import report_snapshot
                lane = report_snapshot(lane)
                tests = lane.get("tests") or {}
            except ValueError:
                pass
        ui = None
        if tests.get("count_basis") == P.MRWP_COUNT_BASIS:
            try:
                ui = P.ui_stress_counts(tests)
            except ValueError:
                ui = None
        if not valid_counts(ui) or ui["total"] != ui["passed"] + ui["failed"]:
            legs[slot] = {"label": label, "verdict": "unavailable", "blocking": True, "pass_pct": None}
            unavailable.append(f"{label} (missing UI+Stress counts)")
            continue
        pct = round(ui["passed"] * 100.0 / ui["total"], 1)
        ok_bar = ui["passed"] * 100 >= thr * ui["total"]
        verdict = "clean" if ui["passed"] == ui["total"] else ("warn" if ok_bar else "attention")
        legs[slot] = {
            "label": label, "verdict": verdict, "blocking": not ok_bar,
            "pass_pct": pct, "passed": ui["passed"], "failed": ui["failed"], "total": ui["total"],
        }
        if not ok_bar:
            below.append(f"{label} {pct}% ({ui['passed']}/{ui['total']}, gate >={thr:.0f}%)")

    if "auth_ecs" in skipped_steps or "auth_ecs_ui" in skipped_steps:
        legs["auth"] = {"label": "Authenticator ECS UI", "verdict": "skipped", "blocking": False}
    else:
        a = cur.get("auth") or {}
        build = a.get("build") or {}
        test = a.get("test") or {}
        b_res = build.get("result")
        if not valid_id(build.get("run_id")) or build.get("complete") is not True:
            legs["auth"] = {"label": "Authenticator ECS UI", "verdict": "unavailable", "blocking": True}
            unavailable.append("Authenticator ECS APK build (missing completed build)")
        elif b_res in ("failed", "canceled"):
            legs["auth"] = {"label": "Authenticator ECS UI", "verdict": "attention", "blocking": True}
            below.append(f"Authenticator ECS APK build #{build.get('run_id')} {b_res}")
        elif not valid_id(test.get("run_id")) or test.get("complete") is not True or not isinstance(test.get("suites"), dict):
            legs["auth"] = {"label": "Authenticator ECS UI", "verdict": "unavailable", "blocking": True}
            unavailable.append("Authenticator ECS UI tests (missing completed suite capture)")
        else:
            suites = test["suites"]
            ag = A.auth_gate(suites)
            legs["auth"] = {
                "label": "Authenticator ECS UI",
                "verdict": ag["verdict"],
                "blocking": ag["blocking"],
                "suites": suites,
            }
            if ag["blocking"]:
                sub_parts = []
                for sname in A.AUTH_UI_SUITES:
                    s = suites.get(sname) or {}
                    short = sname.replace("Firebase Test Lab - ", "")
                    pct = A.auth_pass_pct(s)
                    if not s.get("present") or pct is None:
                        sub_parts.append(f"{short}: no result")
                    elif pct < auth_thr:
                        sub_parts.append(
                            f"{short} {pct:.1f}% ({s.get('passed', 0)}/{(s.get('passed', 0) + s.get('failed', 0))}, gate >={auth_thr:.0f}%)"
                        )
                below.append("Authenticator ECS UI (" + "; ".join(sub_parts or ["below threshold"]) + ")")

    return {
        "legs": legs,
        "unavailable": unavailable,
        "below_threshold": below,
        "all_met": not unavailable and not below,
    }


def auth_report_gate(model) -> dict:
    """The Authenticator-ECS decision input for the RC report CONSOLIDATION. Reads the
    captured auth section (model['auth']) and returns {present, verdict, blocking, detail}.
    verdict 'clean' -> non-blocking; failures and unavailable evidence both block."""
    if not model.get("include_auth", True):
        return {
            "present": False,
            "verdict": "skipped",
            "blocking": False,
            "detail": "Authenticator ECS verification skipped (SDK-only release).",
        }
    a = model.get("auth") or {}
    issues = A.auth_evidence_issues(model)
    if issues:
        return {"present": bool(a), "verdict": "unavailable", "blocking": True,
                "detail": "; ".join(issues)}
    build = a.get("build") or {}
    v = ("attention" if build.get("result") in ("failed", "canceled") else
         A.auth_gate((a.get("test") or {}).get("suites"))["verdict"])
    if v == "clean":
        detail = (f"Authenticator ECS gate: PASS — build {build.get('run_id')} + both "
                  f"Firebase suites >= {A.AUTH_UI_PASS_THRESHOLD:.0f}%.")
    else:
        detail = (f"Authenticator ECS gate: HOLD — build {build.get('run_id')}: a Firebase "
                  f"suite is < {A.AUTH_UI_PASS_THRESHOLD:.0f}% (or the build did not succeed). "
                  f"Investigate + re-run the post-build UI test, then re-evaluate.")
    return {"present": True, "verdict": v, "blocking": v == "attention", "detail": detail}


def _mrwp_next_steps(model, diag=None) -> dict:
    ecs_id = ((model.get("mrwp") or {}).get("ECS") or {}).get("run_id")
    local_id = ((model.get("mrwp") or {}).get("Local") or {}).get("run_id")
    gate = rc_ui_gate(model)
    legs = gate.get("legs") or {}
    blocked_runs = []
    if (legs.get("ECS") or {}).get("blocking") and ecs_id:
        blocked_runs.append(f"[MRWP ECS #{ecs_id}]({build_url(ecs_id)}) ({legs['ECS']['pass_pct']}% UI)")
    if (legs.get("Local") or {}).get("blocking") and local_id:
        blocked_runs.append(f"[MRWP Local #{local_id}]({build_url(local_id)}) ({legs['Local']['pass_pct']}% UI)")
    runs_txt = " and ".join(blocked_runs) or "the blocking MRWP run(s) above"
    nature = str((diag or {}).get("failure_nature") or "").strip().lower() if isinstance(diag, dict) else ""

    retry_item = (
        f"**{'Recommended now (retry — no code change)' if nature == 'transient_infra' else 'If flaky / lab infra (same RC)'}:** "
        "retry the failed UI stage in Azure DevOps, then click **Re-verify MRWP** on `rc_report_gate` in Release Console (keeps the same RC)."
    )
    patch_item = (
        f"**{'Recommended now (Broker / SDK code patch)' if nature == 'deterministic_blocker' else 'Only if retries still fail and owners confirm a Broker / SDK product bug'}:** "
        f"follow the [Broker Cherry-Pick Guide]({CHERRY_PICK_TSG}), trigger RC(N+1) on the Release Orchestrator for ECS/Local parity, "
        "then click **New RC — Reopen from `orchestrator_health`** on `rc_report_gate` in Release Console."
    )
    ordered = [patch_item, retry_item] if nature == "deterministic_blocker" else [retry_item, patch_item]
    return {
        "title": "MRWP UI action",
        "items": [
            f"**Inspect:** review failing UI tests, assigned owners, and Copilot AI triage for {runs_txt}.",
            *ordered,
            "**Gate decision:** once all 3 UI legs clear >=90%, approve `rc_report_gate` in Release Console (or use **Override Threshold** with written justification only for confirmed lab flake).",
        ],
    }


def _auth_next_steps(model, diag=None) -> dict:
    auth = model.get("auth") or {}
    build = auth.get("build") or {}
    test = auth.get("test") or {}
    suites = test.get("suites") or {}
    failing = []
    missing = []
    for name in A.AUTH_UI_SUITES:
        suite = suites.get(name) or {}
        label = name.replace("Firebase Test Lab - ", "")
        pct = A.auth_pass_pct(suite) if isinstance(suite, dict) else None
        if not suite.get("present") or pct is None:
            missing.append(label)
        elif pct < A.AUTH_UI_PASS_THRESHOLD:
            failing.append(f"{label} ({pct:.1f}%)")
    test_id = test.get("run_id")
    build_id = build.get("run_id")
    test_ref = f"[Authenticator UI Tests #{test_id}]({A.auth_build_url(test_id)})" if valid_id(test_id) else "the Authenticator UI-test run"
    build_ref = f"[Authenticator APK Build #{build_id}]({A.auth_build_url(build_id)})" if valid_id(build_id) else "the Authenticator ECS build"

    ai_auth_sec = ((diag or {}).get("sections") or {}).get("authenticator") if isinstance(diag, dict) else None
    ai_cause = str((ai_auth_sec or {}).get("likely_cause") or "").strip()
    nature = str((diag or {}).get("failure_nature") or "").strip().lower() if isinstance(diag, dict) else ""
    prefer_retry = nature == "transient_infra" or bool(missing)

    if missing and failing:
        issue_desc = f"{', '.join(missing)} did not execute (no result) and {', '.join(failing)} is below 90%"
    elif missing:
        issue_desc = f"{', '.join(missing)} did not execute (no result)"
    elif failing:
        issue_desc = f"{', '.join(failing)} is below the 90% threshold"
    else:
        issue_desc = "the Authenticator ECS gate is blocked"
    cause_suffix = f" AI triage: {ai_cause}" if ai_cause else ""

    include_sdk = model.get("include_sdk", True)
    keep_retry_scope = "keeps MRWP and the APK build intact" if include_sdk else "keeps the APK build intact"
    keep_patch_scope = " (keeps MRWP intact)" if include_sdk else ""
    gate_scope_txt = "all 3 UI legs clear >=90%" if include_sdk else "both Authenticator UI suites clear >=90%"

    retry_item = (
        f"**{'Recommended now (retry — no code change)' if prefer_retry else 'If flaky / infra failure (same APK)'}:** "
        f"click **↻ Retry Failed Stage in ADO (`auth_ecs_ui`)** on `rc_report_gate` in Release Console (or retry the failed stage directly on {test_ref} for APK {build_ref} — {keep_retry_scope})."
    )
    patch_item = (
        f"**{'Recommended now (Authenticator code patch)' if nature == 'deterministic_blocker' and not missing else 'Only if retries still fail and owners confirm a real Authenticator product bug'}:** "
        f"follow the [Android Authenticator Cherry-Pick Guide]({AUTH_CHERRY_PICK_TSG}); "
        f"once the new APK build and UI tests finish, click **Code Patch — Re-open from Auth APK Build (`auth_ecs`)** on `rc_report_gate` in Release Console{keep_patch_scope}."
    )
    ordered = [patch_item, retry_item] if (nature == "deterministic_blocker" and not missing) else [retry_item, patch_item]

    return {
        "title": "Authenticator ECS action",
        "items": [
            f"**Blocker:** open {test_ref} — {issue_desc}.{cause_suffix}",
            *ordered,
            f"**Gate decision:** once {gate_scope_txt}, approve `rc_report_gate` in Release Console "
            "(or use **Override Threshold** with written justification only if the team aligns on confirmed lab flake).",
        ],
    }


def rc_next_action_detail(model, diag=None):
    readiness = report_readiness(model)
    if not readiness["ready"]:
        return {
            "headline": "WAIT — current RC evidence is incomplete.",
            "sections": [{"title": "Evidence action", "items": [
                readiness["detail"],
                "Refresh verification before deciding whether to proceed. No automatic advance.",
            ]}],
        }
    gate, auth = rc_ui_gate(model), auth_report_gate(model)
    include_sdk = model.get("include_sdk", True)
    include_auth = model.get("include_auth", True)
    legs = gate.get("legs") or {}
    holding = []
    passing_legs = []
    if include_sdk:
        for key, label in (("ECS", "MRWP ECS"), ("Local", "MRWP Local")):
            leg = legs.get(key) or {}
            if leg.get("blocking"):
                holding.append(label)
            elif leg.get("pass_pct") is not None:
                passing_legs.append(f"{label} ({leg['pass_pct']}% UI)")
        if not holding and gate["blocking"]:
            holding.append("MRWP UI")
    if include_auth:
        if auth["blocking"]:
            holding.append("Authenticator ECS UI")
        else:
            passing_legs.append("Authenticator ECS UI (>=90%)")

    if holding:
        actions = []
        if include_sdk and gate["blocking"]:
            actions.append(_mrwp_next_steps(model, diag=diag))
        if include_auth and auth["blocking"]:
            actions.append(_auth_next_steps(model, diag=diag))
        if passing_legs:
            intro = (
                f"Safe to proceed: {' and '.join(passing_legs)} exceed the 90% UI threshold "
                "(assigned test owners investigate remaining failures in parallel). "
                f"Blocker: {' and '.join(holding)} must be resolved before approving `rc_report_gate`."
            )
        else:
            intro = (
                "Recommend holding for investigation. Resolve the blocking leg(s) below before "
                "approving `rc_report_gate` in Release Console."
            )
        return {
            "headline": f"STOP / HOLD — {' and '.join(holding)} blocked the quality gate.",
            "intro": intro,
            "sections": actions,
        }
    if not include_sdk:
        is_hotfix = model.get("release_kind") == "hotfix"
        next_phase_lbl = "Freeze & Integration PRs" if is_hotfix else "Bug Bash"
        suite_kind_lbl = "Authenticator hotfix" if is_hotfix else "Authenticator"
        return {
            "headline": f"PROCEED — {suite_kind_lbl} UI suites clear the >=90% gate.",
            "sections": [{"title": "Release-owner follow-up", "items": [
                f"Both Authenticator Firebase UI suites clear >=90% — approve `rc_report_gate` in Release Console to proceed to {next_phase_lbl}.",
            ]}],
        }
    leg_scope = "both MRWP UI legs" if not include_auth else "all 3 UI legs"
    leg_scope_cap = "Both MRWP UI legs" if not include_auth else "All 3 UI legs"
    if gate["verdict"] == "warn":
        return {
            "headline": f"CONTINUE WITH WARNINGS — {leg_scope} exceed 90% (safe to proceed).",
            "sections": [{"title": "Release-owner follow-up", "items": [
                f"{leg_scope_cap} clear the >=90% threshold — safe to approve `rc_report_gate` in Release Console and proceed to Bug Bash.",
                "Assigned test owners will investigate remaining MRWP UI failures in parallel.",
            ]}],
        }
    return {
        "headline": "PROCEED — all quality gates are 100% clean.",
        "sections": [{"title": "Release-owner follow-up", "items": [
            f"{leg_scope_cap} are 100% clean — approve `rc_report_gate` in Release Console to proceed to Bug Bash.",
        ]}],
    }


def rc_next_action(model, diag=None):
    detail = rc_next_action_detail(model, diag=diag)
    parts = [detail["headline"]]
    if detail.get("intro"):
        parts.append(detail["intro"])
    for section in detail.get("sections", []):
        parts.append(section["title"] + ": " + " ".join(
            f"{index}) {item}" for index, item in enumerate(section.get("items", []), 1)))
    return " ".join(parts)


def _fresh_rc_diagnosis(context) -> dict | None:
    """Return `rc_report_gate.data['ai_diagnosis']` only if it was recorded after the latest
    invalidation of `rc_report_gate` (prevents stale diagnoses from prior builds leaking into
    newly generated RC reports)."""
    gate_step = context.evidence.step("build_verify", "rc_report_gate")
    if not gate_step:
        return None
    stored = (gate_step.data or {}).get("ai_diagnosis")
    if not isinstance(stored, dict) or not stored.get("headline"):
        return None
    inv_at = getattr(gate_step, "invalidated_at", None)
    diag_at = stored.get("diagnosed_at")
    if inv_at and diag_at and str(diag_at) < str(inv_at):
        return None
    return stored


def rc_email(context):
    """Compose the RC verification email (subject, html, plain) for this release from
    verified snapshots. Returns (subject, html, plain, model); refuses incomplete evidence."""
    model = rc_report_model(context)
    readiness = report_readiness(model)
    if not readiness["ready"]:
        raise ValueError(readiness["detail"])
    enrich_failure_owners(model)
    ctx = release_ctx(context)
    gate, auth = rc_ui_gate(model), auth_report_gate(model)
    stored_diag = _fresh_rc_diagnosis(context)
    next_action = rc_next_action(model, diag=stored_diag)
    return (R.rc_email_subject(model, gate, auth),
            R.rc_email_html(model, ctx, gate, auth, next_action),
            R.rc_email_plain(model, ctx, gate, auth, next_action), model)


def _auth_summary_line(model: dict, auth: dict) -> str:
    summary = R.auth_leg_summary(model, auth)
    label = "pass" if auth.get("verdict") == "clean" else "hold"
    worst = summary["worst"]
    detail = f"{worst[1]:.1f}% lowest-suite pass" if worst and worst[1] is not None else summary["headline"]
    return f"{label} ({detail})"


def _reports_root_dir():
    import os
    from pathlib import Path
    override = os.environ.get("RELEASE_AGENT_REPORTS_DIR")
    return Path(override).expanduser() if override else (Path.home() / "android-release-reports")


def rc_report_url_for_path(abs_path: str) -> str:
    from urllib.parse import quote
    return f"/api/releases/report?path={quote(str(abs_path), safe='')}"


def write_rc_report_file(release_id: str, rc_num, html_doc: str) -> tuple[str, str]:
    """Persist a self-contained HTML RC verification report to ~/android-release-reports/."""
    import re
    safe_rid = re.sub(r"[^A-Za-z0-9._-]+", "_", str(release_id or "release")).strip("_") or "release"
    rc_tag = f"rc{rc_num}" if rc_num is not None else "rc"
    root = _reports_root_dir()
    root.mkdir(parents=True, exist_ok=True)
    out_path = (root / f"{safe_rid}-{rc_tag}-verification-report.html").resolve()
    out_path.write_text(html_doc, encoding="utf-8")
    abs_str = str(out_path)
    return abs_str, rc_report_url_for_path(abs_str)


def list_saved_rc_reports(release_id: str) -> list[dict]:
    """Discover saved RC verification report HTML files for `release_id` (newest RC first)."""
    import re
    from datetime import datetime, timezone
    safe_rid = re.sub(r"[^A-Za-z0-9._-]+", "_", str(release_id or "")).strip("_")
    if not safe_rid:
        return []
    root = _reports_root_dir()
    if not root.exists():
        return []
    pat = re.compile(rf"^{re.escape(safe_rid)}-rc(\d+)-verification-report\.html$", re.IGNORECASE)
    found: list[dict] = []
    for f in root.glob(f"{safe_rid}-rc*-verification-report.html"):
        m = pat.match(f.name)
        rc_val = int(m.group(1)) if m else None
        try:
            mtime = datetime.fromtimestamp(f.stat().st_mtime, tz=timezone.utc).isoformat()
        except OSError:
            mtime = None
        abs_str = str(f.resolve())
        found.append({
            "rc": rc_val,
            "label": f"RC{rc_val} Verification Report" if rc_val is not None else "RC Verification Report",
            "path": abs_str,
            "url": rc_report_url_for_path(abs_str),
            "generated_at": mtime,
        })
    found.sort(key=lambda item: (item["rc"] if item["rc"] is not None else -1, item.get("generated_at") or ""), reverse=True)
    return found


def compose_full_rc_report(context) -> dict:
    """Compose the full RC verification report (email fragment + standalone HTML document + metadata)."""
    from html import escape
    from types import SimpleNamespace

    subject, html, _, model = rc_email(context)
    lineage = report_lineage(context, html)
    auth = auth_report_gate(model)
    ecs, local = (R.mrwp_leg_summary(model, provider) for provider in ("ECS", "Local"))
    links = rc_run_links(model)

    tv_step = context.evidence.step("build_verify", "telemetry_verify")
    tv_data = (tv_step.data or {}) if tv_step else {}
    if tv_data.get("version") and tv_data.get("rows") is not None:
        tv_line = f"Telemetry (Kusto): {tv_data['rows']} row(s) for APK {tv_data['version']}"
    elif tv_step and tv_step.note:
        tv_line = f"Telemetry (Kusto): {tv_step.note}"
    else:
        tv_line = ""

    from orchestrator import diagnosis as DIAG

    diag_html = ""
    stored_diag = _fresh_rc_diagnosis(context)
    failures = ((model.get("ui_evidence") or {}).get("failures")) or []
    auth_leg = R.auth_leg_summary(model, auth)

    auth_suites = ((model.get("auth") or {}).get("test") or {}).get("suites") or {}
    auth_passed = sum(((auth_suites.get(n) or {}).get("passed") or 0) for n in A.AUTH_UI_SUITES)
    auth_failed = sum(((auth_suites.get(n) or {}).get("failed") or 0) for n in A.AUTH_UI_SUITES)
    auth_total = auth_passed + auth_failed

    def _leg_status(leg_sum: dict, is_auth: bool = False) -> str:
        if is_auth:
            if leg_sum.get("verdict") != "clean":
                return "attention"
            return "warn" if auth_failed > 0 else "clean"
        if not leg_sum.get("available"):
            return "attention"
        if leg_sum.get("failed") == 0:
            return "clean"
        return "warn" if (leg_sum.get("pass_pct") or 0) >= RC_UI_PASS_THRESHOLD else "attention"

    mrwp_ecs_id = ((model.get("mrwp") or {}).get("ECS") or {}).get("run_id")
    mrwp_local_id = ((model.get("mrwp") or {}).get("Local") or {}).get("run_id")
    auth_build_id = ((model.get("auth") or {}).get("build") or {}).get("run_id")
    auth_test_id = ((model.get("auth") or {}).get("test") or {}).get("run_id")
    auth_worst = auth_leg.get("worst")
    auth_triage_summary = (
        f"{auth_worst[1]:.1f}% pass (UI) ({auth_failed} failed / {auth_total} distinct UI tests)"
        if auth_worst and auth_worst[1] is not None and auth_total > 0
        else f"Authenticator ECS: {_auth_summary_line(model, auth)}"
    )

    include_sdk = model.get("include_sdk", True)
    leg_summaries = {}
    if include_sdk:
        leg_summaries["local"] = {
            "status": _leg_status(local),
            "summary": f"{local['headline']} ({local['detail']})",
            "links": (
                [{"name": f"MRWP Local #{mrwp_local_id}", "url": build_url(mrwp_local_id)}]
                if mrwp_local_id else []
            ),
        }
        leg_summaries["ecs"] = {
            "status": _leg_status(ecs),
            "summary": f"{ecs['headline']} ({ecs['detail']})",
            "links": (
                [{"name": f"MRWP ECS #{mrwp_ecs_id}", "url": build_url(mrwp_ecs_id)}]
                if mrwp_ecs_id else []
            ),
        }
    leg_summaries["authenticator"] = {
        "status": _leg_status(auth_leg, is_auth=True),
        "summary": auth_triage_summary,
        "links": [
            *(
                [{"name": f"Auth Build #{auth_build_id}", "url": A.auth_build_url(auth_build_id)}]
                if auth_build_id else []
            ),
            *(
                [{"name": f"Auth UI Tests #{auth_test_id}", "url": A.auth_build_url(auth_test_id)}]
                if auth_test_id else []
            ),
        ],
    }
    triage_docs = (
        list(DIAG.RC_TRIAGE_DOC_LINKS)
        if include_sdk
        else [
            d for d in DIAG.RC_TRIAGE_DOC_LINKS
            if "broker" not in str(d.get("name") or "").lower()
        ]
    )
    if failures or (isinstance(stored_diag, dict) and stored_diag.get("headline")) or auth.get("blocking"):
        diag_html = DIAG.format_rc_triage_html(
            stored_diag if isinstance(stored_diag, dict) else None,
            pipeline_links=links,
            doc_links=triage_docs,
            leg_summaries=leg_summaries,
        )

    if include_sdk:
        summary_banner = (
            f"<p style=\"font-family:Segoe UI,Arial,sans-serif;font-size:13px;color:#344054;\">"
            f"<b>Summary:</b> MRWP ECS: {escape(ecs['headline'])}; "
            f"MRWP Local: {escape(local['headline'])}; "
            f"Authenticator ECS: {escape(_auth_summary_line(model, auth))}.</p>"
        )
    else:
        summary_banner = (
            f"<p style=\"font-family:Segoe UI,Arial,sans-serif;font-size:13px;color:#344054;\">"
            f"<b>Summary:</b> Authenticator Hotfix ECS: {escape(_auth_summary_line(model, auth))}.</p>"
        )
    tv_html = (
        f"<p style=\"font-family:Segoe UI,Arial,sans-serif;font-size:13px;color:#344054;\">"
        f"<b>{escape(tv_line)}</b></p>"
        if tv_line else ""
    )
    email_html = summary_banner + html + tv_html + diag_html
    standalone_html = (
        "<!doctype html>\n<html lang=\"en\">\n<head>\n"
        "<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">\n"
        "<base target=\"_blank\">\n"
        f"<title>{escape(subject)}</title>\n"
        "<style>"
        "body{margin:0;padding:24px;background:#f8fafc;color:#101828;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif;}"
        ".rc-report-shell{max-width:1040px;margin:0 auto;background:#ffffff;border:1px solid #e4e7ec;border-radius:12px;padding:24px 28px;box-shadow:0 4px 16px rgba(16,24,40,.06);}"
        "@media print{body{background:#fff;padding:0}.rc-report-shell{border:none;box-shadow:none;padding:0}}"
        "</style>\n</head>\n<body>\n"
        f"<div class=\"rc-report-shell\">{email_html}</div>\n"
        "</body>\n</html>\n"
    )
    return {
        "subject": subject,
        "email_html": email_html,
        "standalone_html": standalone_html,
        "model": model,
        "rc": model.get("rc"),
        "lineage": lineage,
        "matches": list(lineage["source_matches"]),
        "links": links,
    }
