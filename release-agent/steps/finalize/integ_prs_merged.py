"""Step: `integ_prs_merged` — verify the 8 Freeze & Release-Integration PRs are merged (Phase 4).

Why this step exists:
  `publish-github-release-notes.yml` in the Release Orchestrator runs:
      git diff --quiet origin/working/release/<v> origin/release/<v>
  and hard-fails if the Freeze PRs (`working/release/<v> -> release/<v>`) opened by `integ_prs`
  have not been merged yet. Splitting PR creation (`integ_prs`) from PR merge verification
  (`integ_prs_merged`) ensures `publish_notes_gate` is never surfaced until the PRs are merged,
  while `RECHECK_WHEN_BLOCKED = True` lets `release-drainer` automatically unblock and advance
  as soon as reviewers merge the PRs.

Read-only (`gh pr` / `az repos pr`) -> `agent` step.
"""
from __future__ import annotations

from collections.abc import Mapping

from orchestrator.authority import OwnStepData
from orchestrator.evidence import StepData
from orchestrator.outcomes import Blocked, Done
from orchestrator.step_context import StepContext, thaw
from steps.finalize import integ_prs as IP
from steps.lib import templating as T
from steps.lib.context import release_ctx, resolve_chat_target
from orchestrator.step_context import MISSING
from tools import prs as PR
from tools.coordinates import coords

ID = "integ_prs_merged"
KIND = "auto_step"
NAME = "Verify freeze & release-integration PRs merged"
REQUIRED_TOOLS = ("gh", "az")
EFFECT_MODE = "read_only"
RECHECK_WHEN_BLOCKED = True
EVIDENCE = (OwnStepData(),)

_CODE_REVIEWS_CHAT = coords.team("code_reviews")
CONFIG = {
    "live_chat_id": _CODE_REVIEWS_CHAT["chat"],
    "live_chat_name": _CODE_REVIEWS_CHAT["name"],
}

_REPO_LABELS = {
    "common": "Common",
    "msal": "MSAL",
    "broker": "Broker",
    "authenticator": "Authenticator",
    "oneauth": "OneAuth",
}

def _recorded_receipts(context: StepContext) -> dict[tuple[str, str, str], dict]:
    """Extract acknowledged PR receipts keyed by (repo_key, head, base) from `finalize.integ_prs`."""
    try:
        integ_step = context.evidence.step("finalize", "integ_prs")
        data = thaw(integ_step.data) if integ_step and integ_step.data else {}
    except Exception:  # noqa: BLE001
        data = {}
    ops = (data.get("last_write_progress") or {}).get("operations")
    items = list(ops.values()) if isinstance(ops, Mapping) else (list(ops) if isinstance(ops, list) else [])
    receipts: dict[tuple[str, str, str], dict] = {}
    for op in items:
        if not isinstance(op, Mapping):
            continue
        desc = op.get("descriptor") if isinstance(op.get("descriptor"), Mapping) else op
        if desc.get("kind") not in ("integration.create", "integration.reuse"):
            continue
        target = desc.get("target") or {}
        receipt = op.get("receipt") or {}
        repo_key = str(target.get("key") or target.get("repo") or "")
        head = str(target.get("head") or "")
        base = str(target.get("base") or "")
        if repo_key and head and base and isinstance(receipt, Mapping):
            receipts[(repo_key, head, base)] = {
                "number": receipt.get("id"),
                "url": receipt.get("url"),
            }
    return receipts

def _check_pr(context: StepContext, repo_key: str, pr_kind: str, cfg: dict, head: str, base: str, receipt: dict | None):
    """Return (ok, info|None, detail) where info is {number, url, state}."""
    inj = context.input("prs", MISSING)
    if isinstance(inj, Mapping):
        slot = f"{repo_key}:{pr_kind}"
        val = inj.get(slot, inj.get(repo_key, MISSING))
        if val is not MISSING:
            if isinstance(val, Mapping):
                state = str(val.get("state") or "open").lower()
                if state == "error":
                    return (False, None, str(val.get("detail") or "injected error"))
                if state == "missing":
                    return (True, None, "no PR found")
                num = val.get("number") or 100
                url = val.get("url") or f"https://example.invalid/{repo_key}/pull/{num}"
                return (True, {"number": num, "url": url, "state": state}, "")
            s = str(val).lower()
            if s == "error":
                return (False, None, "injected error")
            if s == "missing":
                return (True, None, "no PR found")
            num = (receipt or {}).get("number") or 100
            url = (receipt or {}).get("url") or f"https://example.invalid/{repo_key}/pull/{num}"
            return (True, {"number": num, "url": url, "state": s}, "")

    rec_num = (receipt or {}).get("number")
    if cfg["tool"] == "gh":
        fn = context.services.repositories.gh_pr_merge_state or PR.gh_pr_merge_state
        return fn(cfg["gh_repo"], head, base, number=rec_num)
    ado = cfg["ado"]
    fn = context.services.repositories.az_pr_merge_state or PR.az_pr_merge_state
    return fn(ado["org"], ado["project"], ado["repository"], head, base, number=rec_num)

def build(context: StepContext):
    repos = IP._selected_repos(context)
    versions = IP._versions(context)
    missing_ver = [k for k in repos if not versions.get(k)]
    if missing_ver:
        return Blocked(
            f"integ_prs_merged: missing release version(s) for {', '.join(missing_ver)} "
            "(expected in state.versions from Phase 2).")

    receipts = _recorded_receipts(context)
    all_prs: list[dict] = []
    merged_items: list[dict] = []
    unmerged_labels: list[str] = []
    unmerged_links: list[dict] = []
    all_links: list[dict] = []
    errors: list[str] = []

    for repo_key in repos:
        cfg = IP.CONFIG[repo_key]
        br = IP._branches(context, repo_key, cfg, versions[repo_key])
        pairs = (
            ("freeze", br["wr"], br["r"]),
            ("integration", br["ri"], br["target"]),
        )
        for pr_kind, head, base in pairs:
            receipt = receipts.get((repo_key, head, base))
            ok, info, detail = _check_pr(context, repo_key, pr_kind, cfg, head, base, receipt)
            label_prefix = f"{repo_key} {pr_kind}"
            if not ok:
                errors.append(f"{label_prefix} ({detail})")
                continue
            if not info:
                unmerged_labels.append(f"{label_prefix} ({head} -> {base}: no PR found)")
                continue
            state = str(info.get("state") or "open").lower()
            num = info.get("number")
            url = info.get("url") or (receipt or {}).get("url")
            pr_tag = f"#{num}" if num else f"{head}->{base}"
            entry = {
                "repo": repo_key,
                "kind": pr_kind,
                "number": num,
                "url": url,
                "state": state,
                "head": head,
                "base": base,
            }
            all_prs.append(entry)
            link_obj = {"name": f"{repo_key} {pr_kind} PR {pr_tag} ({state})", "url": url} if url else None
            if link_obj:
                all_links.append(link_obj)
            if state == "merged":
                merged_items.append(entry)
            else:
                unmerged_labels.append(f"{label_prefix} PR {pr_tag} ({state})")
                if link_obj:
                    unmerged_links.append(link_obj)

    total_expected = len(repos) * 2
    prior_data = thaw(context.evidence.step("finalize", ID).data) or {}
    next_data = {
        "checked_at": context.clock.iso(),
        "expected_count": total_expected,
        "merged_count": len(merged_items),
        "prs": all_prs,
        "merged_prs": merged_items,
        "unmerged": unmerged_labels,
    }
    if prior_data.get("pr_review_announced_at"):
        next_data["pr_review_announced_at"] = prior_data["pr_review_announced_at"]
    step_update = StepData(next_data)

    if errors:
        return Blocked(
            f"integ_prs_merged: could not verify PR merge status — {'; '.join(errors)}.",
            links=unmerged_links or all_links,
            updates=(step_update,),
        )

    if unmerged_labels:
        return Blocked(
            f"integ_prs_merged: {len(unmerged_labels)} of {total_expected} release PR(s) not yet "
            f"merged — {', '.join(unmerged_labels)}. Merge them before approving "
            "'Publish GitHub Release Notes' (release-drainer re-checks automatically).",
            links=unmerged_links or all_links,
            updates=(step_update,),
        )

    done_links = [
        {"name": f"{m['repo']} {m['kind']} PR #{m['number']}", "url": m["url"]}
        for m in merged_items if m.get("url")
    ]
    return Done(
        f"All {len(merged_items)}/{total_expected} freeze and release-integration PRs are merged "
        f"({', '.join(repos)}).",
        links=done_links,
        updates=(step_update,),
    )


def _oneauth_pr_entry(context: StepContext) -> dict | None:
    """Return the opened OneAuth Common ingestion PR from `finalize.oneauth_common_pr` receipts if present."""
    oa_step = context.evidence.step("finalize", "oneauth_common_pr")
    if not oa_step or not oa_step.data:
        return None
    ops = (thaw(oa_step.data).get("last_write_progress") or {}).get("operations")
    items = list(ops.values()) if isinstance(ops, Mapping) else (list(ops) if isinstance(ops, list) else [])
    for op in items:
        if not isinstance(op, Mapping):
            continue
        desc = op.get("descriptor") if isinstance(op.get("descriptor"), Mapping) else op
        if desc.get("kind") not in ("oneauth.create", "oneauth.reuse"):
            continue
        target = desc.get("target") or {}
        receipt = op.get("receipt") or {}
        url = str(receipt.get("url") or op.get("candidate") or "").strip()
        num = receipt.get("id")
        if url.startswith("http") or num:
            return {
                "repo": "oneauth",
                "kind": "Common Ingestion",
                "number": num,
                "url": url,
                "head": str(target.get("head") or "android/common-ingestion"),
                "base": str(target.get("base") or "dev"),
                "state": "open",
            }
    return None


def _render_pr_review_html(context: StepContext, prs: list[dict]) -> str:
    """Render Teams-friendly HTML listing all opened release PRs for the Code Reviews chat."""
    ctx = release_ctx(context) if context.release.ccd else {
        "month": context.release.target_month or context.release.release_id,
        "owner": context.release.owner_name or context.release.owner_email or "the release owner",
    }
    versions = dict(getattr(context.release, "versions", None) or {})
    ver_bits = [
        f"{label} <code>{T.esc(str(versions[k]))}</code>"
        for k, label in (("common", "Common"), ("msal", "MSAL"), ("broker", "Broker"))
        if versions.get(k)
    ]
    ver_line = f"<p>Release versions: {' · '.join(ver_bits)}</p>" if ver_bits else ""

    rows: list[str] = []
    for pr in prs:
        repo_lbl = _REPO_LABELS.get(str(pr.get("repo") or "").lower(), str(pr.get("repo") or "").title())
        raw_kind = str(pr.get("kind") or "")
        kind_lbl = "Freeze" if raw_kind == "freeze" else ("Integration" if raw_kind == "integration" else raw_kind)
        num = pr.get("number")
        pr_label = f"#{num}" if num else "PR"
        url = str(pr.get("url") or "").strip()
        link_html = (
            f'<a href="{T.esc(url)}">{T.esc(repo_lbl)} {T.esc(kind_lbl)} {T.esc(pr_label)}</a>'
            if url.startswith("http")
            else f"<b>{T.esc(repo_lbl)} {T.esc(kind_lbl)} {T.esc(pr_label)}</b>"
        )
        head, base = str(pr.get("head") or ""), str(pr.get("base") or "")
        branch_txt = f" (<code>{T.esc(head)}</code> → <code>{T.esc(base)}</code>)" if head and base else ""
        rows.append(f"  <li>{link_html}{branch_txt}</li>")

    title_month = T.esc(str(ctx.get("month") or context.release.release_id))
    rel_id = T.esc(str(context.release.release_id))
    owner = T.esc(str(ctx.get("owner") or "the release owner"))
    return (
        f"<p><b>Android {title_month} Release ({rel_id}) — Release PRs Ready for Review</b></p>\n"
        f"{ver_line}\n"
        "<p>Hi team, all release PRs have been created and are ready for review and merge:</p>\n"
        "<ul>\n"
        + "\n".join(rows)
        + "\n</ul>\n"
        f"<p>Thanks,<br>{owner}</p>"
    )


def pending_notifications(context: StepContext) -> list[dict]:
    """Return the one-time Code Reviews Teams notification spec once release PRs are created.

    Routes to the 'Code reviews' Teams chat in `prod` and to the release owner (`self`) in `test`.
    Idempotent via `pr_review_announced_at` + the `notification_deliveries` ledger.
    """
    integ = context.evidence.step("finalize", "integ_prs")
    if integ.status != "done":
        return []
    rec = context.evidence.step("finalize", ID)
    data = thaw(rec.data) if rec and rec.data else {}
    if data.get("pr_review_announced_at"):
        return []

    prs = [dict(p) for p in (data.get("prs") or ()) if isinstance(p, Mapping)]
    if not prs:
        return []
    if not any(str(p.get("state") or "").lower() != "merged" for p in prs):
        return []

    oa_pr = _oneauth_pr_entry(context)
    if oa_pr:
        prs.append(oa_pr)

    logical_id = f"pr-review:{context.release.release_id}"
    full_id = f"{logical_id}:teams"
    existing_rec = (context.evidence.notification_deliveries or {}).get(full_id)
    if isinstance(existing_rec, Mapping) and existing_rec.get("status") in ("sent", "uncertain"):
        return []

    chat_id, target_note, banner = resolve_chat_target(
        context,
        CONFIG["live_chat_id"],
        CONFIG["live_chat_name"],
        team_key="code_reviews",
    )
    html = _render_pr_review_html(context, prs)
    return [{
        "id": logical_id,
        "tool": "workiq_send_chat_message",
        "payload": {"chatId": chat_id, "content": banner + html, "contentType": "html"},
        "until_flag": "pr_review_announced_at",
        "stamp": ["pr_review_announced_at"],
        "summary": f"Post release PR review links ({len(prs)} PRs) to {target_note}",
    }]


def remediation_hint(release_id: str, reason: str, *, connector_error: bool = False):
    import re as _re
    from orchestrator.remediation import RemediationSpec

    if connector_error:
        return None
    low = (reason or "").lower()
    if "not yet merged" in low:
        m = _re.search(r"(\d+\s+of\s+\d+\s+release PR\(s\)\s+not yet merged)\s*—\s*([^.]+)", reason or "")
        headline = (
            f"**{m.group(1)}**: {m.group(2).strip()}."
            if m else "One or more Freeze or Release-Integration PRs are still open and must merge before publishing GitHub release notes."
        )
        return RemediationSpec(
            category="prs_unmerged",
            system="Freeze & Release-Integration Pull Requests",
            headline=headline,
            steps=(
                "Open each unmerged PR from **Release PRs** (top card) or **Latest Activity** below, resolve any conflicts, get approvals, and merge.",
                "Auto-Drain checks merge status automatically and will advance once all PRs are merged (or click **▶ Drain Ready Steps** to re-check right away).",
            ),
            recommended_actions=(),
            waiting=True,
        )
    return RemediationSpec(
        category="domain_blocker",
        system="Pull Request Merge Verification",
        headline="Could not verify merge state for all Freeze and Release-Integration PRs.",
        steps=(
            "Check the repository error in **Latest Activity** below and confirm `gh` / `az` access.",
            "Click **Retry Step** to re-check PR merge status.",
        ),
        recommended_actions=("open_link", "retry_step", "diagnose_ai"),
    )

KNOWLEDGE = {
    "summary": "Post release PR links to the 'Code reviews' Teams chat and verify all 8 PRs are merged.",
    "what": (
        "Once `integ_prs` finishes creating the release PRs, Auto-Drain posts a one-time Teams message "
        "listing all PR links to the 'Code reviews' chat (redirected to the Release Owner in Test Profile), "
        "then polls `gh pr` and `az repos pr` until both the Freeze PR (`working/release/<v> -> release/<v>`) "
        "and the Release-Integration PR (`release-integration/<v> -> dev|working`) are merged across all "
        "four release repositories (`common`, `msal`, `broker`, `authenticator`).\n"
    ),
    "who": (
        "Automated by Release Console (Auto-Drain) — posts PR review links once to the 'Code reviews' "
        "Teams chat (or your Notes to Self chat in Test Profile) and keeps polling merge status while "
        "reviewers approve and merge.\n"
    ),
    "how": (
        "Open each remaining Freeze or Release-Integration PR from **7. Release PRs** (top card) or "
        "**Latest Activity** above, resolve any conflicts, get approvals, and merge them. Auto-Drain "
        "re-checks automatically and unlocks automated GitHub release-notes publishing once all 8 PRs "
        "are merged (or click **▶ Drain Ready Steps** to re-check immediately).\n"
    ),
}
