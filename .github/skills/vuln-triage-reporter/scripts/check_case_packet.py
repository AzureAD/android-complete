#!/usr/bin/env python3
# Copyright (c) Microsoft Corporation. All rights reserved.
"""Readiness and closure checker for a one-go MSRC case packet.

A case packet is a private JSON file (never in the repo) that gathers everything a one-go run needs
before analysis starts, and later records the evidence for its terminal state. See
references/case-packet.md for the contract.

Modes:
    python check_case_packet.py <packet.json>            # readiness: may analysis start?
    python check_case_packet.py <packet.json> --closure  # is the terminal-state evidence complete?
    add --json for machine-readable output.

Exit codes: 0 = READY / COMPLETE, 2 = BLOCKED / INCOMPLETE (asks listed), 1 = unreadable input.
"""
import argparse
import json
import sys

sys.stdout.reconfigure(encoding="utf-8")

SCHEMA_VERSION = 1
TRACKS = {"authenticator", "broker"}
TERMINAL_STATES = {"fix", "no-fix", "duplicate", "blocked"}
CLAIM_OUTCOMES = {"fix", "no-fix", "duplicate", "out-of-scope"}
RUNGS = ("bundle", "shipped_client_code", "service_source", "documented_contract", "standards", "history",
         "telemetry", "own_check", "challenger")
RUNG_STATUSES = {"done", "not-applicable", "unavailable"}
VERDICTS = {"vulnerable", "not-vulnerable", "likely-not", "undetermined"}
CONFIDENCE = {"high", "medium", "low"}
NEXT_STEP_FIELDS = ("fact", "system", "owner", "question", "if_yes", "if_no")

# (dotted path, ask shown to the human when missing). Order = order of the asks.
READINESS_FIELDS = [
    ("case.icm_id", "IcM id of the case"),
    ("case.severity", "IcM severity"),
    ("case.filed_tier", "researcher-filed severity tier"),
    ("case.created", "IcM creation date"),
    ("case.owning_team", "owning IcM team"),
    ("submission.claims", "claim ledger: one entry per researcher sub-claim"),
    ("submission.affected_version", "affected app/library version claimed by the researcher"),
    ("product.track", "track: authenticator or broker (broker = Broker/Common/MSAL)"),
    ("product.components", "affected component list"),
    ("product.repos", "repo(s) and base branch to analyze"),
    ("code_state.preflight", "preflight.py result for this run"),
    ("code_state.repos", "analyzed repo state: name, head_sha, remote_ok, pins_consistent per repo"),
    ("history.searched", "confirmation that prior/duplicate cases were searched"),
    ("ownership.escalation_contact", "escalation contact for this track"),
]


def get(packet, path):
    node = packet
    for key in path.split("."):
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    return node


def missing(value):
    return value is None or value == "" or value == [] or value == {}


def dicts(value):
    """Entries of a list that are objects; malformed entries are reported by the caller."""
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def check_shape(packet, path, kind, asks):
    """Ask (instead of crashing) when a present field has the wrong JSON type."""
    value = get(packet, path)
    if value is not None and not isinstance(value, kind):
        asks.append(f"{path}: must be a JSON {'object' if kind is dict else 'array'}")
        return False
    return True


def claim_ids(packet, asks):
    claims = get(packet, "submission.claims")
    if not check_shape(packet, "submission.claims", list, asks):
        return []
    ids = []
    for i, claim in enumerate(claims or []):
        cid = claim.get("id") if isinstance(claim, dict) else None
        if missing(cid) or not isinstance(cid, str):
            asks.append(f"submission.claims[{i}]: every claim needs a string id")
        elif cid in ids:
            asks.append(f"submission.claims[{i}]: duplicate claim id '{cid}'")
        else:
            ids.append(cid)
    return ids


def check_readiness(packet):
    asks, warnings = [], []
    if packet.get("schema_version") != SCHEMA_VERSION:
        asks.append(f"schema_version must be {SCHEMA_VERSION}")
    for path, ask in READINESS_FIELDS:
        if missing(get(packet, path)):
            asks.append(f"{path}: {ask}")

    track = get(packet, "product.track")
    if track and (not isinstance(track, str) or track not in TRACKS):
        asks.append(f"product.track: '{track}' is not one of {sorted(TRACKS)}")

    claim_ids(packet, asks)

    if get(packet, "code_state.preflight") not in (None, "PASS"):
        asks.append("code_state.preflight: preflight must PASS before analysis (fix the FAILs, re-run)")
    if check_shape(packet, "code_state.repos", list, asks):
        for i, repo in enumerate(get(packet, "code_state.repos") or []):
            if not isinstance(repo, dict):
                asks.append(f"code_state.repos[{i}]: must be an object")
                continue
            name = repo.get("name") or i
            if missing(repo.get("head_sha")):
                asks.append(f"code_state.repos[{name}].head_sha: record the analyzed commit")
            if repo.get("remote_ok") is not True:
                asks.append(f"code_state.repos[{name}].remote_ok: remote is not the canonical repo, or unverified")
            if repo.get("pins_consistent") is not True:
                asks.append(f"code_state.repos[{name}].pins_consistent: nested submodule pin mismatch or unverified")

    if get(packet, "history.searched") is not True:
        asks.append("history.searched: search prior/duplicate cases before analysis")

    if missing(get(packet, "tracking.work_item")):
        warnings.append("no work item yet: a fix cannot close without one (request it with approval; "
                        "never auto-create)")
    if get(packet, "submission.poc_source_available") is False:
        warnings.append("no PoC source: reproduction must be reasoned from code, never by running a PoC binary")
    if get(packet, "shipping.in_current_release") is None:
        warnings.append("shipping state unknown: the closure package must state it as unverified")
    if not get(packet, "closure_rules.documented"):
        warnings.append("MSRC closure/form rules not documented: closure package needs human confirmation")
    return asks, warnings


def check_investigation(packet, ids, state, asks):
    """Evidence ladder, per-claim verdicts and explainer pack (references/investigation-completeness.md)."""
    if not check_shape(packet, "investigation", dict, asks):
        return
    rungs = get(packet, "investigation.rungs")
    rungs = rungs if isinstance(rungs, dict) else {}
    for rung in RUNGS:
        entry = rungs.get(rung)
        status = entry.get("status") if isinstance(entry, dict) else None
        if status not in RUNG_STATUSES:
            asks.append(f"investigation.rungs.{rung}: work this rung and record a status in {sorted(RUNG_STATUSES)}")
        elif status == "done" and missing(entry.get("ref")):
            asks.append(f"investigation.rungs.{rung}: a done rung needs an evidence ref")
        elif status != "done" and missing(entry.get("reason")):
            asks.append(f"investigation.rungs.{rung}: say why it is {status} (what was tried, who controls access)")

    claims = get(packet, "investigation.claims")
    claims = claims if isinstance(claims, dict) else {}
    verdicts = []
    for cid in ids:
        c = claims.get(cid)
        if not isinstance(c, dict) or c.get("verdict") not in VERDICTS:
            asks.append(f"investigation.claims[{cid}].verdict: one of {sorted(VERDICTS)}")
            continue
        verdict, confidence = c["verdict"], c.get("confidence")
        verdicts.append(verdict)
        if confidence not in CONFIDENCE:
            asks.append(f"investigation.claims[{cid}].confidence: one of {sorted(CONFIDENCE)}")
        if missing(c.get("deciding_evidence")):
            asks.append(f"investigation.claims[{cid}].deciding_evidence: reference the evidence that decides it")
        if confidence != "high" and missing(c.get("would_change")):
            asks.append(f"investigation.claims[{cid}].would_change: the single fact that would change the verdict")
        if verdict == "undetermined" or (verdict == "likely-not" and confidence == "low"):
            step = c.get("next_step") if isinstance(c.get("next_step"), dict) else {}
            gaps = [f for f in NEXT_STEP_FIELDS if missing(step.get(f))]
            if gaps:
                asks.append(f"investigation.claims[{cid}].next_step: the claim is still open; give "
                            f"{', '.join(gaps)}")
    if verdicts and all(v == "undetermined" for v in verdicts) and state != "blocked":
        asks.append(f"disposition.state: every claim is undetermined, so '{state}' cannot close the case "
                    "(use blocked)")
    if state == "no-fix" and "vulnerable" in verdicts:
        asks.append("disposition.state: a claim is vulnerable; no-fix needs a separate, evidenced rationale "
                    "(already fixed, or accepted risk) recorded as the claim outcome")

    explainer = get(packet, "investigation.explainer")
    explainer = explainer if isinstance(explainer, dict) else {}
    summary = explainer.get("summary")
    if (not isinstance(summary, list) or not 1 <= len(summary) <= 5
            or any(missing(s) or not isinstance(s, str) for s in summary)):
        asks.append("investigation.explainer.summary: one to five plain lines a manager can forward")
    if not isinstance(explainer.get("terms"), list):
        asks.append("investigation.explainer.terms: plain definitions of the terms used (may be empty)")
    if missing(explainer.get("attack_walkthrough")):
        asks.append("investigation.explainer.attack_walkthrough: the attack step by step, or why no step works")


def check_closure(packet):
    asks, warnings = [], []
    if not check_shape(packet, "disposition", dict, asks):
        return asks, warnings
    disp = packet.get("disposition") or {}
    state = disp.get("state")
    if state not in TERMINAL_STATES:
        return [f"disposition.state must be one of {sorted(TERMINAL_STATES)}"], warnings

    if missing(get(packet, "summary.reported")):
        asks.append("summary.reported: one or two plain sentences on what is reported (no repro steps)")

    if state == "blocked":
        for field, ask in (("missing_input", "the exact input that is missing"),
                           ("owner", "who can supply it"),
                           ("partial_evidence_ref", "where the partial evidence is stored")):
            if missing(disp.get(field)):
                asks.append(f"disposition.{field}: {ask}")
        if get(packet, "investigation") is not None:
            check_investigation(packet, claim_ids(packet, asks), state, asks)
        warnings.append("blocked is not a resolution: the case stays open and is not counted as closed")
        return asks, warnings

    if missing(get(packet, "summary.answer")):
        asks.append("summary.answer: 2-3 sentences with the decision and the reason that drives it")
    if check_shape(packet, "summary.actions", list, asks):
        for i, action in enumerate(get(packet, "summary.actions") or []):
            if not isinstance(action, dict) or missing(action.get("action")) or missing(action.get("owner")):
                asks.append(f"summary.actions[{i}]: every action needs an action and an owner")

    ids = claim_ids(packet, asks)
    if not ids:
        asks.append("submission.claims: a closure needs at least one claim with an outcome")
    outcomes = disp.get("claims") if check_shape(packet, "disposition.claims", dict, asks) else None
    outcomes = outcomes or {}
    claim_outcomes = []
    for cid in ids:
        outcome = outcomes.get(cid)
        if outcome not in CLAIM_OUTCOMES:
            asks.append(f"disposition.claims[{cid}]: record an outcome in {sorted(CLAIM_OUTCOMES)}")
        claim_outcomes.append(outcome)
    if missing(disp.get("evidence_refs")):
        asks.append("disposition.evidence_refs: link the evidence behind the decision")
    if get(packet, "investigation") is None:
        asks.append("investigation: record the evidence ladder, per-claim verdicts and explainer pack "
                    "(references/investigation-completeness.md)")
    else:
        check_investigation(packet, ids, state, asks)
    if state != "fix" and "fix" in claim_outcomes:
        asks.append(f"disposition.state: a claim needs a fix, so '{state}' cannot close the case "
                    "(use fix, or blocked)")

    if state == "fix":
        if missing(get(packet, "tracking.work_item")):
            asks.append("tracking.work_item: a fix needs a work item to link its PR(s) to")
        prs = disp.get("prs") if check_shape(packet, "disposition.prs", list, asks) else None
        if not prs:
            asks.append("disposition.prs: a fix needs at least one PR")
        for i, pr in enumerate(prs or []):
            if not isinstance(pr, dict):
                asks.append(f"disposition.prs[{i}]: must be an object with url and gate results")
                continue
            label = pr.get("url") or i
            if missing(pr.get("url")):
                asks.append(f"disposition.prs[{i}]: PR url missing")
            for gate in ("tests_passed", "flight_on_off_verified", "safety_sweep_passed"):
                if pr.get(gate) is not True:
                    asks.append(f"disposition.prs[{label}].{gate}: must be true before the package is complete")
        if "fix" not in claim_outcomes:
            asks.append("disposition.claims: a fix disposition needs at least one claim with outcome 'fix'")
    elif state == "no-fix":
        if missing(disp.get("rationale_ref")):
            asks.append("disposition.rationale_ref: link the evidence-backed no-fix rationale")
        if not {"no-fix", "out-of-scope"} & set(claim_outcomes):
            asks.append("disposition.claims: a no-fix disposition needs at least one claim with outcome "
                        "'no-fix' or 'out-of-scope'")
    elif state == "duplicate" and "duplicate" not in claim_outcomes:
        asks.append("disposition.claims: a duplicate disposition needs at least one claim with outcome 'duplicate'")

    # Any duplicate claim, whatever the case state, must prove the same root cause.
    if state == "duplicate" or "duplicate" in claim_outcomes:
        canonical = disp.get("canonical_icm")
        if missing(canonical):
            asks.append("disposition.canonical_icm: the case this duplicates")
        candidates = (dicts(get(packet, "history.candidates"))
                      if check_shape(packet, "history.candidates", list, asks) else [])
        match = next((c for c in candidates if str(c.get("icm_id")) == str(canonical)), None)
        if canonical and (match is None or match.get("proven_same_root_cause") is not True):
            asks.append("disposition.canonical_icm: similarity is not proof; prove the same root cause "
                        "on current code and set history.candidates[].proven_same_root_cause")
        if missing(disp.get("verified_at_sha")):
            asks.append("disposition.verified_at_sha: commit on which the duplicate proof was checked")

    if get(packet, "shipping.in_current_release") is None:
        warnings.append("shipping state unverified: say so in the closure package")
    return asks, warnings


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("packet")
    ap.add_argument("--closure", action="store_true", help="check terminal-state evidence")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    try:
        with open(args.packet, encoding="utf-8") as f:
            packet = json.load(f)
    except (OSError, json.JSONDecodeError) as err:
        print(f"ERROR: cannot read packet: {err}", file=sys.stderr)
        return 1
    if not isinstance(packet, dict):
        print("ERROR: packet must be a JSON object", file=sys.stderr)
        return 1

    asks, warnings = (check_closure if args.closure else check_readiness)(packet)
    if args.closure:
        status = "COMPLETE" if not asks else "INCOMPLETE"
    else:
        status = "READY" if not asks else "BLOCKED"

    if args.json:
        print(json.dumps({"status": status, "asks": asks, "warnings": warnings}, indent=2))
    else:
        print(status)
        for a in asks:
            print(f"  ASK  {a}")
        for w in warnings:
            print(f"  WARN {w}")
    return 0 if not asks else 2


if __name__ == "__main__":
    sys.exit(main())
