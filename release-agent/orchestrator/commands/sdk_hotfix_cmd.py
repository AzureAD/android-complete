# Copyright (c) Microsoft Corporation. All rights reserved.
"""Checked auto-write CLI commands for SDK Hotfix:
- `trigger-sdk-hotfix`: queue Engineering #3033 (`Hot fix`)
- `create-sdk-hotfix-prs`: create Freeze + Integration PRs for patched SDK repos
- `update-auth-sdk-versions`: bump patched SDK versions in Authenticator `PhoneFactor/gradle.properties`
"""
from __future__ import annotations

import json
import re

from orchestrator import cli_common as C, environment as env_mod, write_review as W
from steps.finalize import integ_prs as I
from steps.hotfix_prep import update_sdk_versions as U
from steps.lib import sdk_hotfix_helpers as H
from steps.sdk_hotfix_prep import trigger_pipeline as TP
from steps.sdk_hotfix_publish import release_prs as RP
from tools import pipelines as P, prs as PR

_PR_NUM_RE = re.compile(r"/pull/(\d+)$")


# ── 1. trigger-sdk-hotfix ─────────────────────────────────────────────────────

def plan_trigger_sdk_hotfix(orch) -> W.WritePlan:
    ctx = orch.context("sdk_hotfix_prep", TP.ID, inputs=W.step_defaults(orch, "sdk_hotfix_prep", TP.ID))
    ok, plan, detail, _links = TP.inspect_plan(ctx)
    if not ok or not plan:
        raise ValueError(detail or "Could not plan SDK hotfix pipeline trigger")
    if plan["mode"] == "attach":
        return W.WritePlan(
            TP.WRITE_COMMAND,
            {"mode": "attach", "run_id": plan["run_id"], "pipeline_id": plan["pipeline_id"]},
            (W.WriteOperation("attach_sdk_hotfix_run", {"run_id": plan["run_id"]}, {}, {}),),
        )
    return W.WritePlan(
        TP.WRITE_COMMAND,
        {
            "mode": "queue",
            "pipeline_id": plan["pipeline_id"],
            "branch": plan["branch"],
            "template_parameters": plan["template_parameters"],
            "version_overrides": plan["version_overrides"],
        },
        (
            W.WriteOperation(
                "queue_sdk_hotfix_run",
                {
                    "org": P.ENGINEERING_ORG,
                    "project": P.ENGINEERING_PROJECT,
                    "definition_id": plan["pipeline_id"],
                    "branch": plan["branch"],
                },
                {
                    "templateParameters": plan["template_parameters"],
                    "versionOverrides": plan["version_overrides"],
                },
                {"expected_components": plan["expected_components"]},
            ),
        ),
    )


def cmd_trigger_sdk_hotfix(args):
    st, orch = C.load_orch(args.runs_root, args.release, args.config, C.parse_as_of(args))
    try:
        if args.dry_run and args.execute:
            raise ValueError("--dry-run cannot be combined with --execute.")
        if not args.execute:
            print(json.dumps(W.preview(orch, "sdk_hotfix_prep", TP.ID, plan_trigger_sdk_hotfix(orch)), indent=2))
            return 0
        authorization = W.authorize(
            args,
            orch,
            "sdk_hotfix_prep",
            TP.ID,
            lambda: plan_trigger_sdk_hotfix(orch),
            auto_approved_by="sdk-hotfix-automation",
        )
    except ValueError as exc:
        print(json.dumps({"error": str(exc), "permission_to_execute": False}))
        return 1

    args.execution_id = authorization.execution_id
    params = authorization.plan.parameters
    try:
        authorization.validate()
        if params.get("mode") == "attach":
            run_id = str(params["run_id"])
            run_url = P.sdk_hotfix_build_url(run_id)
            info = {"run_id": run_id, "url": run_url}
        else:
            if not env_mod.allow_prod_writes_in_test():
                prof_name = env_mod.active_profile_name()
                raise ValueError(
                    f"active_profile is '{prof_name}' — refusing to queue production pipeline "
                    f"{P.SDK_HOTFIX_DEF} (`Hot fix`). Switch to `prod` profile or set "
                    "`allow_prod_writes_in_test: true` in `environment.local.yaml`."
                )
            tp = dict(params["template_parameters"])
            ov = dict(params.get("version_overrides") or {})
            target_br = str(params.get("branch") or "refs/heads/main")
            import os as _os
            rec_cur = st.get_step("sdk_hotfix_prep", TP.ID)
            min_qt = rec_cur.invalidated_at or st.created_at
            prior_rid = str((st.hotfix or {}).get("sdk_hotfix_run_id") or "").strip()
            excluded_ids = {prior_rid} if (prior_rid and rec_cur.invalidated_at) else set()
            find_fn = getattr(P, "find_active_matching_sdk_hotfix_run", None)
            is_unmocked_pytest = (
                bool(_os.environ.get("PYTEST_CURRENT_TEST"))
                and getattr(find_fn, "__module__", "") == "tools.pipelines.sdk_hotfix"
            )
            adopted = None
            if callable(find_fn) and not is_unmocked_pytest and not ov:
                ok_ex, existing_info, _ = find_fn(
                    template_parameters=tp,
                    branch=target_br,
                    min_queue_time=min_qt,
                    exclude_run_ids=excluded_ids,
                )
                if ok_ex and isinstance(existing_info, dict) and existing_info.get("run_id"):
                    adopted = existing_info
            if adopted is not None:
                info = adopted
            else:
                ok, info, detail = P.queue_sdk_hotfix_run(
                    broker_version=tp["brokerVersion"],
                    common_version=tp["commonVersion"],
                    msal_version=tp["msalVersion"],
                    is_latest_release=str(tp["isLatestRelease"]).lower() == "true",
                    version_overrides=ov,
                    branch=target_br,
                )
                if not ok or not info:
                    raise ValueError(detail or f"failed to queue pipeline {P.SDK_HOTFIX_DEF}")
        authorization.validate()
    except Exception as exc:
        W.record_step_write(
            orch, args, "sdk_hotfix_prep", TP.ID, "attention",
            f"trigger_pipeline: could not queue SDK Hotfix pipeline — {exc}",
        )
        print(json.dumps({"error": str(exc)}))
        return 2

    run_id = str(info["run_id"])
    run_url = info.get("url") or P.sdk_hotfix_build_url(run_id)
    st.hotfix = dict(st.hotfix or {})
    st.hotfix["sdk_hotfix_run_id"] = run_id
    st.pipeline_runs = dict(st.pipeline_runs or {})
    st.pipeline_runs["sdk_hotfix"] = {"run_id": run_id, "url": run_url, "def_id": P.SDK_HOTFIX_DEF}
    rec = st.get_step("sdk_hotfix_prep", TP.ID)
    rec.data = dict(rec.data or {})
    rec.data.update({"run_id": run_id, "url": run_url, "mode": params.get("mode", "queue")})

    verb_lbl = "Adopted existing" if info.get("adopted_existing") else "Queued"
    summary = f"{verb_lbl} SDK Hotfix build #{run_id} (def {P.SDK_HOTFIX_DEF})."
    W.record_step_write(
        orch, args, "sdk_hotfix_prep", TP.ID, "pass", summary,
        link={"name": f"SDK Hotfix #{run_id}", "url": run_url},
    )
    print(json.dumps({"ok": True, "run_id": run_id, "url": run_url, "summary": summary}))
    return 0


# ── 2. create-sdk-hotfix-prs ──────────────────────────────────────────────────

def _build_sdk_pr_ops(context) -> tuple[dict[str, str], list[dict]]:
    versions = H.patched_sdk_versions(context)
    if not versions:
        raise ValueError("No patched SDK versions found in state.versions (`common`/`msal`/`broker`).")
    rid = context.release.release_id
    entries: list[dict] = []
    for repo_key in P.SDK_COMPONENT_ORDER:
        ver = versions.get(repo_key)
        if not ver:
            continue
        cfg = I.CONFIG[repo_key]
        gh_repo = cfg["gh_repo"]
        labels = list(cfg.get("labels") or [])
        # Freeze PR: working/release/{v} -> release/{v}
        entries.append({
            "repo": repo_key,
            "kind": "freeze",
            "gh_repo": gh_repo,
            "head": f"working/release/{ver}",
            "base": f"release/{ver}",
            "title": f"Hotfix {ver}: merge working/release/{ver} into release/{ver}",
            "body": (
                f"Automated SDK hotfix Freeze PR for `{rid}` (`{repo_key}` `{ver}`).\n\n"
                f"Merging `working/release/{ver}` into `release/{ver}` is required before "
                f"Stage 10 (`PublishGitHubReleaseNotes`) on Engineering pipeline #{P.SDK_HOTFIX_DEF}."
            ),
            "labels": labels,
        })
        # Integration PR: release-integration/{v} -> dev
        entries.append({
            "repo": repo_key,
            "kind": "integration",
            "gh_repo": gh_repo,
            "head": f"release-integration/{ver}",
            "base": "dev",
            "title": f"Hotfix {ver}: integrate release-integration/{ver} into dev",
            "body": (
                f"Automated SDK hotfix Integration PR for `{rid}` (`{repo_key}` `{ver}`).\n\n"
                f"Folds hotfix commits from `release-integration/{ver}` back into `dev`."
            ),
            "labels": labels,
        })
    return versions, entries


def plan_sdk_hotfix_prs(orch) -> W.WritePlan:
    ctx = orch.context("sdk_hotfix_publish", RP.ID, inputs=W.step_defaults(orch, "sdk_hotfix_publish", RP.ID))
    versions, entries = _build_sdk_pr_ops(ctx)
    ops = tuple(
        W.WriteOperation(
            f"create_{e['kind']}_pr",
            {"repo": e["repo"], "gh_repo": e["gh_repo"], "head": e["head"], "base": e["base"]},
            {"title": e["title"], "body": e["body"], "labels": e["labels"]},
            {},
        )
        for e in entries
    )
    return W.WritePlan(
        RP.WRITE_COMMAND,
        {"versions": versions, "repos": list(versions.keys()), "pr_count": len(entries)},
        ops,
    )


def cmd_create_sdk_hotfix_prs(args):
    st, orch = C.load_orch(args.runs_root, args.release, args.config, C.parse_as_of(args))
    try:
        if args.dry_run and args.execute:
            raise ValueError("--dry-run cannot be combined with --execute.")
        if not args.execute:
            print(json.dumps(W.preview(orch, "sdk_hotfix_publish", RP.ID, plan_sdk_hotfix_prs(orch)), indent=2))
            return 0
        authorization = W.authorize(
            args,
            orch,
            "sdk_hotfix_publish",
            RP.ID,
            lambda: plan_sdk_hotfix_prs(orch),
            auto_approved_by="sdk-hotfix-pr-automation",
        )
    except ValueError as exc:
        print(json.dumps({"error": str(exc), "permission_to_execute": False}))
        return 1

    args.execution_id = authorization.execution_id
    created_prs: list[dict] = []
    links: list[dict] = []
    try:
        authorization.validate()
        if not env_mod.allow_prod_writes_in_test():
            prof_name = env_mod.active_profile_name()
            raise ValueError(
                f"active_profile is '{prof_name}' — refusing to open production SDK hotfix PRs. "
                "Switch to `prod` profile or set `allow_prod_writes_in_test: true` in `environment.local.yaml`."
            )
        for op in authorization.plan.operations:
            target = op.target
            content = op.content
            kind = "freeze" if op.kind == "create_freeze_pr" else "integration"
            gh_repo = target["gh_repo"]
            head = target["head"]
            base = target["base"]
            ok_f, existing, f_det = PR.gh_find_open_pr(gh_repo, head, base)
            if not ok_f:
                raise ValueError(f"{target['repo']} {kind} PR lookup failed: {f_det}")
            if existing and existing.get("url"):
                url = str(existing["url"])
                num = int(existing["number"])
            else:
                ok_c, url, c_det = PR.gh_create_pr(
                    gh_repo, head, base, content["title"], content["body"],
                    labels=content.get("labels") or [],
                )
                if not ok_c or not url:
                    raise ValueError(f"{target['repo']} {kind} PR creation failed ({head} -> {base}): {c_det}")
                m = _PR_NUM_RE.search(url.strip())
                num = int(m.group(1)) if m else None
            entry = {
                "repo": target["repo"],
                "kind": kind,
                "head": head,
                "base": base,
                "number": num,
                "url": url,
                "state": "OPEN",
            }
            created_prs.append(entry)
            links.append({"name": f"{target['repo']} {kind} #{num or '?'}", "url": url})
        authorization.validate()
    except Exception as exc:
        W.record_step_write(
            orch, args, "sdk_hotfix_publish", RP.ID, "attention",
            f"release_prs: failed creating SDK hotfix PRs — {exc}",
        )
        print(json.dumps({"error": str(exc)}))
        return 2

    rec = st.get_step("sdk_hotfix_publish", RP.ID)
    rec.data = dict(rec.data or {})
    rec.data["prs"] = created_prs
    rec.links = links
    summary = f"Opened/verified {len(created_prs)} SDK hotfix PR(s) (Freeze + Integration)."
    W.record_step_write(
        orch, args, "sdk_hotfix_publish", RP.ID, "pass", summary,
        link=links[0] if links else None,
    )
    print(json.dumps({"ok": True, "prs": created_prs, "summary": summary}))
    return 0


# ── 3. update-auth-sdk-versions ───────────────────────────────────────────────

def plan_update_auth_sdk_versions(orch) -> W.WritePlan:
    ctx = orch.context("hotfix_prep", U.ID, inputs=W.step_defaults(orch, "hotfix_prep", U.ID))
    ok, plan, detail, _links = U.inspect_plan(ctx)
    if not ok or not plan:
        raise ValueError(detail or "Could not plan Authenticator PhoneFactor/gradle.properties update")
    return W.WritePlan(
        U.WRITE_COMMAND,
        {
            "working_branch": plan["working_branch"],
            "working_commit": plan["working_commit"],
            "sdk_versions": plan["sdk_versions"],
            "changed": plan["changed"],
            "already_up_to_date": plan["already_up_to_date"],
        },
        (
            W.WriteOperation(
                "push_auth_gradle_properties",
                {"branch": plan["working_branch"], "path": "/PhoneFactor/gradle.properties"},
                {
                    "commit_message": plan["commit_message"],
                    "updated_content": plan["updated_content"],
                },
                {"old_object_id": plan["working_commit"]},
            ),
        ),
    )


def cmd_update_auth_sdk_versions(args):
    st, orch = C.load_orch(args.runs_root, args.release, args.config, C.parse_as_of(args))
    try:
        if args.dry_run and args.execute:
            raise ValueError("--dry-run cannot be combined with --execute.")
        if not args.execute:
            print(json.dumps(W.preview(orch, "hotfix_prep", U.ID, plan_update_auth_sdk_versions(orch)), indent=2))
            return 0
        authorization = W.authorize(
            args,
            orch,
            "hotfix_prep",
            U.ID,
            lambda: plan_update_auth_sdk_versions(orch),
            auto_approved_by="auth-hotfix-sdk-bump",
        )
    except ValueError as exc:
        print(json.dumps({"error": str(exc), "permission_to_execute": False}))
        return 1

    args.execution_id = authorization.execution_id
    params = authorization.plan.parameters
    op = authorization.plan.operations[0]
    branch = str(params["working_branch"])
    try:
        authorization.validate()
        if params.get("already_up_to_date"):
            info = {"commit_id": params["working_commit"], "url": P.auth_branch_url(branch)}
        else:
            if not env_mod.allow_prod_writes_in_test():
                prof_name = env_mod.active_profile_name()
                raise ValueError(
                    f"active_profile is '{prof_name}' — refusing to push SDK version bump to `{branch}`. "
                    "Switch to `prod` profile or set `allow_prod_writes_in_test: true` in `environment.local.yaml`."
                )
            ok_p, info, p_det = P.push_auth_gradle_properties(
                branch,
                str(params["working_commit"]),
                str(op.content["updated_content"]),
                str(op.content["commit_message"]),
            )
            if not ok_p or not info:
                raise ValueError(p_det or f"failed pushing PhoneFactor/gradle.properties to `{branch}`")
        authorization.validate()
    except Exception as exc:
        W.record_step_write(
            orch, args, "hotfix_prep", U.ID, "attention",
            f"update_sdk_versions: failed updating PhoneFactor/gradle.properties — {exc}",
        )
        print(json.dumps({"error": str(exc)}))
        return 2

    commit_id = str(info.get("commit_id") or "")
    url = info.get("url") or P.auth_branch_url(branch, commit=commit_id or None)
    rec = st.get_step("hotfix_prep", U.ID)
    rec.data = dict(rec.data or {})
    rec.data.update({
        "working_branch": branch,
        "commit_id": commit_id,
        "sdk_versions": params["sdk_versions"],
        "changed": params["changed"],
    })
    summary = (
        f"Updated `PhoneFactor/gradle.properties` on `{branch}` "
        + (f"({commit_id[:8]})" if commit_id else "")
        + f" with hotfix SDK versions ({', '.join(f'{k}={v}' for k, v in params['sdk_versions'].items())})."
    )
    W.record_step_write(
        orch, args, "hotfix_prep", U.ID, "pass", summary,
        link={"name": f"{branch} ({commit_id[:8]})" if commit_id else branch, "url": url},
    )
    print(json.dumps({"ok": True, "commit_id": commit_id, "url": url, "summary": summary}))
    return 0


# ── Registration ──────────────────────────────────────────────────────────────

def register(sub):
    p1 = sub.add_parser(
        TP.WRITE_COMMAND,
        help="Queue SDK Hotfix pipeline (IdentityDivision/Engineering def 3033; preview by default; --execute to queue)",
    )
    p1.add_argument("--release", required=True)
    p1.add_argument("--as-of", default=None)
    p1.add_argument("--dry-run", action="store_true")
    p1.add_argument("--execute", action="store_true")
    W.add_auto_approve_argument(p1, help_text="SDK hotfix automation: compute/checkpoint plan and execute fenced write")
    W.add_arguments(p1)
    p1.set_defaults(func=cmd_trigger_sdk_hotfix)

    p2 = sub.add_parser(
        RP.WRITE_COMMAND,
        help="Open SDK hotfix Freeze + Integration PRs for patched SDK repos (preview by default; --execute to open)",
    )
    p2.add_argument("--release", required=True)
    p2.add_argument("--as-of", default=None)
    p2.add_argument("--dry-run", action="store_true")
    p2.add_argument("--execute", action="store_true")
    W.add_auto_approve_argument(p2, help_text="SDK hotfix PR automation: compute/checkpoint plan and open PRs")
    W.add_arguments(p2)
    p2.set_defaults(func=cmd_create_sdk_hotfix_prs)

    p3 = sub.add_parser(
        U.WRITE_COMMAND,
        help="Update Authenticator PhoneFactor/gradle.properties on working-release/* with hotfix SDK versions",
    )
    p3.add_argument("--release", required=True)
    p3.add_argument("--as-of", default=None)
    p3.add_argument("--dry-run", action="store_true")
    p3.add_argument("--execute", action="store_true")
    W.add_auto_approve_argument(p3, help_text="Combined hotfix SDK bump automation: push atomic gradle.properties update")
    W.add_arguments(p3)
    p3.set_defaults(func=cmd_update_auth_sdk_versions)
