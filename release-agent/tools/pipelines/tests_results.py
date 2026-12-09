"""Test-run classification, retry reconciliation, summaries, UI verdicts, failed tests."""
from __future__ import annotations

from tools import pipelines as _pp
import re as _re_mod


_UI_API_RE = _re_mod.compile(r"\(API\s*\d+\)", _re_mod.IGNORECASE)
PRIMARY_TEST_CATEGORIES = ("ui", "native_auth_e2e", "instrumented", "unit")
TEST_CATEGORIES = ("ui", "native_auth_e2e", "instrumented", "unit", "stress")
TEST_CATEGORY_BASIS = "suite_name_4cat_v2"
LEGACY_CATEGORY_BASES = (None, "suite_name_stress_v1")
_CATEGORY_LABEL = {
    "ui": "UI Automation",
    "native_auth_e2e": "Native Auth E2E",
    "instrumented": "Instrumented Tests",
    "unit": "Unit Tests",
    "stress": "Stress Tests",
}

_STRESS_SUITE_RE = _re_mod.compile(r"^\s*stress\s+tests(?:\s*-|\s*$)", _re_mod.IGNORECASE)
_NATIVE_AUTH_E2E_RE = _re_mod.compile(
    r"\bnative[\s_-]*auth(?:'s)?[\s_-]+e2e(?:\s+tests?)?\b",
    _re_mod.IGNORECASE,
)
_UNIT_SUITE_RE = _re_mod.compile(r"\bunit[\s_-]*tests?\b|unittest", _re_mod.IGNORECASE)
_INSTRUMENTED_SUITE_RE = _re_mod.compile(
    r"\binstrumented[\s_-]*tests?\b|instrumentedtest",
    _re_mod.IGNORECASE,
)

_VERSION_KEYS = ("Common", "Msal", "Broker")


def format_versions(versions, fallback: str = "") -> str:
    """'Common X, Msal Y, Broker Z' from a {Common,Msal,Broker} dict — fixed order,
    blanks omitted. Returns `fallback` when nothing is set. One place so every report /
    status render formats RC versions identically."""
    v = versions or {}
    return ", ".join(f"{k} {v[k]}" for k in _VERSION_KEYS if v.get(k)) or fallback


def format_release_versions(versions, fallback: str = "") -> str:
    """Format the canonical state.versions (LOWERCASE keys) as 'Common X, Msal Y, Broker Z'
    (SDK-only — authenticator omitted). Mirror of format_versions for the source-of-truth store."""
    v = versions or {}
    return ", ".join(f"{lbl} {v[k]}"
                     for k, lbl in (("common", "Common"), ("msal", "Msal"), ("broker", "Broker"))
                     if v.get(k)) or fallback


def _classify_test_run_v1(name):
    """Legacy v1 classifier retained solely to validate frozen `suite_name_stress_v1` snapshots."""
    low = (name or "").lower()
    if _re_mod.match(r"^stress tests(?:\s*-|\s*$)", low.strip()):
        return "stress"
    if "unittest" in low:
        return "unit"
    if "instrumentedtest" in low:
        return "instrumented"
    return "ui"


def classify_test_run(name):
    """Deterministically bucket an MRWP test run/suite name (never an individual test title):
      * 'Stress Tests - ...' / 'Stress Tests'              → stress (legacy standalone runs)
      * 'Native Auth's E2E Tests' / 'Native Auth E2E ...'  → native_auth_e2e
      * '*Unit Tests' / '*_UnitTests'                      → unit
      * '*Instrumented Tests' / '*_InstrumentedTests'      → instrumented
      * everything else (e.g. '*Ui Automation', Firebase)  → ui
    """
    text = (name or "").strip()
    if _STRESS_SUITE_RE.match(text):
        return "stress"
    if _NATIVE_AUTH_E2E_RE.search(text):
        return "native_auth_e2e"
    if _UNIT_SUITE_RE.search(text):
        return "unit"
    if _INSTRUMENTED_SUITE_RE.search(text):
        return "instrumented"
    return "ui"


def category_pass_rates(summary) -> dict[str, dict]:
    """Compute independent pass/fail percentages for each MRWP test category."""
    cats = (summary or {}).get("categories") if isinstance(summary, dict) else {}
    out: dict[str, dict] = {}
    for cat in TEST_CATEGORIES:
        raw = cats.get(cat) if isinstance(cats, dict) else None
        if not isinstance(raw, dict):
            continue
        total = int(raw.get("total") or 0)
        passed = int(raw.get("passed") or 0)
        failed = int(raw.get("failed") or 0)
        na = int(raw.get("na") or 0)
        if total <= 0 and na <= 0:
            continue
        pass_pct = round(passed * 100.0 / total, 2) if total > 0 else None
        fail_pct = round(failed * 100.0 / total, 1) if total > 0 else None
        out[cat] = {
            "category": cat,
            "label": _CATEGORY_LABEL.get(cat, cat),
            "total": total,
            "passed": passed,
            "failed": failed,
            "na": na,
            "pass_pct": pass_pct,
            "fail_pct": fail_pct,
        }
    return out


def ui_stress_counts(summary):
    """MRWP gate coverage: UI plus Stress, counted once."""
    if not isinstance(summary, dict):
        raise ValueError("Missing UI+Stress summary")
    cats = summary.get("categories")
    if not isinstance(cats, dict) or not isinstance(cats.get("ui"), dict):
        raise ValueError("Missing UI results")
    valid_bases = (TEST_CATEGORY_BASIS, *LEGACY_CATEGORY_BASES)
    if summary.get("category_basis") is not None or any(
            s.get("category") == "stress" for s in (summary.get("suites") or []) if isinstance(s, dict)):
        if summary.get("category_basis") not in valid_bases or "stress" not in cats:
            raise ValueError("Missing or invalid Stress Tests coverage")
    counts = {k: 0 for k in ("total", "passed", "failed", "na")}
    for cat in ("ui", "stress") if "stress" in cats else ("ui",):
        value = cats[cat]
        if (not isinstance(value, dict)
                or any(type(value.get(k)) is not int or value[k] < 0 for k in ("total", "passed", "failed"))
                or value["total"] != value["passed"] + value["failed"]
                or type(value.get("na", 0)) is not int or value.get("na", 0) < 0):
            raise ValueError(f"Invalid {cat} results")
        for key in counts:
            counts[key] += value.get(key, 0)
    return counts


# Outcomes that are neither a pass nor a real failure (skipped / not run / inconclusive).
_NA_OUTCOMES = {"NotExecuted", "NotApplicable", "None", "Inconclusive", "Warning", None}
MRWP_COUNT_BASIS = "distinct_tests_pass_any"
_RESULT_OUTCOMES = _NA_OUTCOMES | {
    "Passed", "Failed", "Error", "Timeout", "Aborted", "Blocked", "NotImpacted",
    "Paused", "InProgress", "Unspecified",
}


def reconcile_retries(results, *, include_tests=False):
    """Collapse ADO's per-attempt test results into ONE verdict per test (by title).

    Callers supply ONE normalized suite within ONE build/provider/RC. Order does not
    matter: Failed, Failed, Passed and Passed, Failed both yield one successful test.
    Exact titles (including parameterizations) are the identity, not case IDs. Rules:
      * PASSED    — at least one attempt Passed.
      * RECOVERED — Passed AND Failed on different attempts (a flaky pass — surfaced as a
                    warning, but counted as passed).
      * FAILED    — has a real (non-NA) attempt and NEVER passed.
    Not-executed / not-applicable attempts are ignored. Counts are DISTINCT tests. Returns
      {passed, failed, recovered:[titles], total, na}."""
    import collections
    by = collections.defaultdict(list)
    for r in results or []:
        title = r.get("testCaseTitle") or r.get("automatedTestName") or ""
        if not title.strip():
            continue
        by[title].append(r)
    passed = failed = na = 0
    recovered = []
    tests = []
    for title, attempts in sorted(by.items()):
        counts = collections.Counter(r.get("outcome") for r in attempts)
        outs = set(counts)
        eff = {o for o in outs if o not in _NA_OUTCOMES}
        if not eff:
            na += 1
            verdict = "NotApplicable"
        elif "Passed" in eff:
            passed += 1
            verdict = "Passed"
            if "Failed" in eff:
                recovered.append(title)
        else:
            failed += 1
            verdict = "Failed"
        if include_tests:
            ordered_attempts = sorted(attempts, key=lambda r: (
                r.get("run_id") or 0, r.get("id") or 0, r.get("outcome") or ""))
            tests.append({"title": title, "verdict": verdict,
                          "recovered": verdict == "Passed" and "Failed" in outs,
                          "outcome_counts": {"null" if k is None else k: v
                                             for k, v in sorted(counts.items(), key=lambda kv:
                                                                "null" if kv[0] is None else kv[0])},
                          "attempts": [{"run_id": r.get("run_id"), "result_id": r.get("id"),
                                        "outcome": r.get("outcome"),
                                        **{k: r[k] for k in ("errorMessage", "stackTrace",
                                                            "automatedTestName", "automatedTestStorage")
                                           if isinstance(r.get(k), str)}}
                                       for r in ordered_attempts]})
            tests[-1]["case_ids"] = sorted({_ui_case_id_from_result(r) for r in attempts
                                           if _ui_case_id_from_result(r)})
    summary = {"passed": passed, "failed": failed, "recovered": recovered,
               "total": passed + failed, "na": na}
    if include_tests:
        summary["test_results"] = tests
        summary["tests"] = [t["title"] for t in tests if t["verdict"] == "Failed"]
    return summary


def _positive_test_id(value):
    """Normalize Test API run/result IDs before attribution and duplicate detection."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    text = str(value)
    if not text.isascii() or not text.isdigit():
        return None
    number = int(text)
    return number if number > 0 else None


def _test_pages(url, timeout, page=1000, cap=None):
    """Read a Test API $top/$skip collection; never report a capped/partial read as complete."""
    out, seen = [], set()
    previous = None
    while True:
        top = page if cap is None else min(page, cap - len(out))
        if top <= 0:
            return (False, None, f"Test API result limit {cap} reached; evidence incomplete")
        ok, data, detail = _pp._ado_rest_get(f"{url}&$top={top}&$skip={len(out)}", timeout)
        if not ok:
            return (False, None, detail)
        if not isinstance(data, dict) or not isinstance(data.get("value"), list):
            return (False, None, "Invalid Test API collection; evidence incomplete")
        batch = data["value"]
        if batch and batch == previous:
            return (False, None, "Repeated Test API page; evidence incomplete")
        previous = batch
        for item in batch:
            if not isinstance(item, dict):
                return (False, None, "Invalid Test API row; evidence incomplete")
            ident = _positive_test_id(item.get("id"))
            if ident is None:
                return (False, None, "Invalid/missing Test API id; evidence incomplete")
            if ident in seen:
                return (False, None, "Repeated Test API page/id; evidence incomplete")
            seen.add(ident)
            out.append({**item, "id": ident})
        if len(batch) < top:
            return (True, out, "")


def _test_runs(org, project, build_id, timeout=90):
    return _test_pages(
        f"{org.rstrip('/')}/{project}/_apis/test/runs"
        f"?buildUri=vstfs:///Build/Build/{build_id}&api-version=7.1", timeout)


def _run_results(org, project, run_id, timeout=90, page=1000, cap=10000, outcomes=None):
    """Paged results. cap=None requests complete evidence without a size limit."""
    url = (f"{org.rstrip('/')}/{project}/_apis/test/Runs/{run_id}/results"
           f"?api-version=7.1")
    if outcomes:
        url += f"&outcomes={outcomes}"
    return _test_pages(url, timeout, page=page, cap=cap)


def get_test_summary(org, project, build_id, timeout=60):
    """One complete MRWP evidence read, with pass-any counts and full suite/audit details.

    Every run is read, including successful runs: a pass there may recover a failure in
    another run of the same suite. No ADO aggregate fallback. NA-only tests are excluded
    from the denominator. Calls are scoped to one build (never mix providers or RCs).
    """
    ok, runs, detail = _pp._test_runs(org, project, build_id, timeout)
    if not ok:
        return (False, None, detail)
    return summarize_test_runs(org, project, build_id, runs, timeout)


def summarize_test_runs(org, project, build_id, runs, timeout=90):
    """Complete detailed read of an already acquired run list; shared by both providers."""
    groups, out_runs = {}, []
    for r in sorted(runs, key=lambda r: r["id"]):
        rid, name = r.get("id"), r.get("name")
        if rid is None or not isinstance(name, str) or not name.strip():
            return (False, None, "Test run id/name unavailable; evidence incomplete")
        ok2, results, d2 = _pp._run_results(org, project, rid, timeout, cap=None)
        if not ok2:
            return (False, None, f"Test run {rid}: {d2}")
        expected = r.get("totalTests")
        if type(expected) is not int or expected < 0 or len(results) != expected:
            return (False, None, f"Test run {rid}: expected {expected} result entries, "
                    f"received {len(results)}; refresh incomplete/changing evidence")
        for res in results:
            title = res.get("testCaseTitle") or res.get("automatedTestName")
            if not isinstance(title, str) or not title.strip():
                return (False, None, f"Test run {rid}: result title unavailable")
            outcome = res.get("outcome")
            if ("outcome" not in res or
                    (outcome is not None and not isinstance(outcome, str)) or
                    outcome not in _RESULT_OUTCOMES):
                return (False, None, f"Test run {rid}: invalid/missing result outcome")
        base = _pp._suite_base_name(name)
        group = groups.setdefault(base, {"run_ids": [], "results": []})
        group["run_ids"].append(rid)
        group["results"].extend({**res, "run_id": rid} for res in results)
        out_runs.append({"id": rid, "name": name, "result_entries": len(results)})
    suites = []
    cats = {c: {"total": 0, "passed": 0, "failed": 0, "na": 0, "recovered": []}
            for c in TEST_CATEGORIES}
    for name, group in sorted(groups.items()):
        rec = _pp.reconcile_retries(group["results"], include_tests=True)
        cat = _pp.classify_test_run(name)
        suite = {**rec, "name": name, "category": cat, "run_ids": group["run_ids"],
                 "count_basis": MRWP_COUNT_BASIS, "result_entries": len(group["results"])}
        suites.append(suite)
        for key in ("total", "passed", "failed", "na"):
            cats[cat][key] += suite[key]
        cats[cat]["recovered"].extend({"suite": name, "title": title} for title in rec["recovered"])
    totals = {key: sum(c[key] for c in cats.values()) for key in ("total", "passed", "failed", "na")}
    return (True, {**totals, "count_basis": MRWP_COUNT_BASIS, "category_basis": TEST_CATEGORY_BASIS,
                   "build_id": build_id,
                   "result_entries": sum(s["result_entries"] for s in suites),
                   "runs": out_runs, "categories": cats, "suites": suites,
                   "failed_suites": sorted((s for s in suites if s["failed"]),
                                           key=lambda s: (-s["failed"], s["name"]))}, "")


def _ui_case_id_from_result(res):
    """Extract the ADO test-CASE work-item id embedded in a UI-automation result's name.
    The automated tests are named `test_<caseId>_...` (with storage `...TestCase<caseId>`),
    e.g. 'test_3522687_WpjWithHardwareKeyByDefault' -> 3522687. Returns int or None."""
    for f in (res.get("automatedTestName"), res.get("testCaseTitle")):
        if f:
            m = _re_mod.search(r"test_(\d+)", f, _re_mod.I)
            if m:
                return int(m.group(1))
    st = res.get("automatedTestStorage")
    if st:
        m = _re_mod.search(r"TestCase(\d+)", st)
        if m:
            return int(m.group(1))
    return None


def _msal_variant(run_name):
    """The MSAL variant of a UI run — 'prod' (a 'PROD MSAL …' run) or 'rc' (an 'RC MSAL …' run),
    which selects the PROD-MSAL vs RC-MSAL test configuration. None when the run carries neither
    marker (e.g. 'Lab Api Tests') and so can't be placed on a specific config."""
    low = (run_name or "").lower()
    if "prod msal" in low:
        return "prod"
    if "rc msal" in low:
        return "rc"
    return None


_ATTEMPT_SUFFIX_RE = _re_mod.compile(
    r"\s*\((?:[^()]*,\s*)?attempt\s+\d+\)\s*$",
    _re_mod.IGNORECASE,
)


def canonical_auth_suite_name(name):
    """Map legacy or Attempt-suffixed Authenticator Firebase run names to `AUTH_UI_SUITES`."""
    raw = ((name or "").split(" # ")[0].strip())
    stripped = _ATTEMPT_SUFFIX_RE.sub("", raw).strip()
    low = stripped.lower()
    if low in (
        "firebase test lab - uiautomator e2e tests",
        "authenticator uiautomator e2e tests",
    ):
        return "Firebase Test Lab - UIAutomator E2E Tests"
    if low in (
        "firebase test lab - monthly ui tests",
        "authenticator monthly ui tests",
    ):
        return "Firebase Test Lab - Monthly UI Tests"
    return None


def _suite_base_name(name):
    """The test API returns the same suite as several runs, each named
    '<suite> # <buildlabel>' or '<suite> (Firebase, Attempt N)' — strip retry suffixes
    and canonicalize Authenticator Firebase suite names so same-suite retries merge."""
    canon = canonical_auth_suite_name(name)
    if canon:
        return canon
    raw = ((name or "").split(" # ")[0].strip())
    stripped = _ATTEMPT_SUFFIX_RE.sub("", raw).strip()
    return stripped or "(unnamed suite)"


def fetch_test_case_owners(case_ids, *, org=None, project=None, timeout=30) -> dict[int, dict]:
    """Batch-fetch ADO Test Case `System.AssignedTo` owners for a collection of case IDs.

    Best-effort read-only lookup: returns `{case_id: {name, email, url}}` and silently omits
    missing or inaccessible IDs so offline/unit-test runs never fail.
    """
    from tools.coordinates import coords

    ids = sorted({cid for cid in (_positive_test_id(c) for c in (case_ids or [])) if cid})
    if not ids:
        return {}
    base_org = (org or coords.org_url("engineering")).rstrip("/")
    proj = project or coords.project("engineering")
    owners: dict[int, dict] = {}
    for start in range(0, len(ids), 200):
        batch = ids[start:start + 200]
        id_csv = ",".join(str(i) for i in batch)
        url = (
            f"{base_org}/{proj}/_apis/wit/workitems?ids={id_csv}"
            "&fields=System.Id,System.AssignedTo&errorPolicy=Omit&api-version=7.1"
        )
        try:
            ok, data, _ = _pp._ado_rest_get(url, timeout)
        except Exception:
            continue
        if not ok or not isinstance(data, dict):
            continue
        for item in data.get("value") or []:
            if not isinstance(item, dict):
                continue
            cid = _positive_test_id(item.get("id"))
            if not cid:
                continue
            fields = item.get("fields") if isinstance(item.get("fields"), dict) else {}
            assigned = fields.get("System.AssignedTo")
            name, email = "", ""
            if isinstance(assigned, dict):
                name = str(assigned.get("displayName") or "").strip()
                email = str(assigned.get("uniqueName") or "").strip()
            elif isinstance(assigned, str):
                name = assigned.strip()
            if name or email:
                owners[cid] = {
                    "case_id": cid,
                    "name": name or email,
                    "email": email,
                    "url": f"{base_org}/{proj}/_workitems/edit/{cid}",
                }
    return owners


def get_failed_tests(org, project, build_id, timeout=90):
    """Standalone failure query using the same complete pass-any evidence as the summary.
    Report collectors reuse summary['failed_suites'] instead of fetching a second time."""
    ok, summary, detail = _pp.get_test_summary(org, project, build_id, timeout)
    return (ok, summary["failed_suites"] if ok else None, detail)

__all__ = ['PRIMARY_TEST_CATEGORIES', 'TEST_CATEGORIES', 'TEST_CATEGORY_BASIS', 'LEGACY_CATEGORY_BASES', 'MRWP_COUNT_BASIS', '_CATEGORY_LABEL', '_NA_OUTCOMES', '_UI_API_RE', '_VERSION_KEYS', '_classify_test_run_v1', '_msal_variant', '_run_results', '_test_runs', '_suite_base_name', '_ui_case_id_from_result', 'canonical_auth_suite_name', 'category_pass_rates', 'classify_test_run', 'fetch_test_case_owners', 'ui_stress_counts', 'format_release_versions', 'format_versions', 'get_failed_tests', 'get_test_summary', 'summarize_test_runs', 'reconcile_retries']
