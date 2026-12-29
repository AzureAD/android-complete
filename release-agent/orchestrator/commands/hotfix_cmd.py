# Copyright (c) Microsoft Corporation. All rights reserved.
"""`trigger-auth-rc-build` — checked auto-write command to queue Authenticator RC build (def 475778)."""
from __future__ import annotations

import importlib
import json

from orchestrator import cli_common as C, environment as env_mod, write_review as W
from tools import pipelines as P

WRITE_COMMAND = "trigger-auth-rc-build"


def _resolve_target(orch):
    """Dynamically locate the step owning `trigger-auth-rc-build` in the active workflow."""
    for phase in orch.workflow.phases:
        for step in phase.steps:
            if getattr(step, "write_command", None) == WRITE_COMMAND:
                mod = importlib.import_module(f"steps.{phase.id}.{step.id}")
                return phase.id, mod
    raise ValueError(
        f"Release '{orch.state.release_id}' workflow does not include a `{WRITE_COMMAND}` step."
    )


def plan_trigger_rc_build(orch) -> W.WritePlan:
    phase_id, step_mod = _resolve_target(orch)
    ctx = orch.context(phase_id, step_mod.ID, inputs=W.step_defaults(orch, phase_id, step_mod.ID))
    ok, plan, detail, _links = step_mod.inspect_plan(ctx)
    if not ok or not plan:
        raise ValueError(detail or "Could not plan Authenticator RC build trigger")
    return W.WritePlan(
        step_mod.WRITE_COMMAND,
        {
            "release_branch": plan["release_branch"],
            "working_branch": plan["working_branch"],
            "release_commit": plan["release_commit"],
            "working_commit": plan["working_commit"],
            "pipeline_id": plan["pipeline_id"],
        },
        (
            W.WriteOperation(
                "queue_auth_rc_build",
                {
                    "org": P.AUTH_ORG,
                    "project": P.AUTH_PROJECT,
                    "definition_id": plan["pipeline_id"],
                    "branch": f"refs/heads/{plan['working_branch']}",
                },
                {"templateParameters": plan["template_parameters"]},
                {
                    "release_commit": plan["release_commit"],
                    "working_commit": plan["working_commit"],
                },
            ),
        ),
    )


def cmd_trigger_auth_rc_build(args):
    _, orch = C.load_orch(args.runs_root, args.release, args.config, C.parse_as_of(args))
    phase_id, step_mod = _resolve_target(orch)
    try:
        if args.dry_run and args.execute:
            raise ValueError("--dry-run cannot be combined with --execute.")
        if not args.execute:
            print(json.dumps(W.preview(orch, phase_id, step_mod.ID, plan_trigger_rc_build(orch)), indent=2))
            return 0
        authorization = W.authorize(
            args,
            orch,
            phase_id,
            step_mod.ID,
            lambda: plan_trigger_rc_build(orch),
            auto_approved_by="auth-hotfix-rc-automation",
        )
    except ValueError as exc:
        print(json.dumps({"error": str(exc), "permission_to_execute": False}))
        return 1

    args.execution_id = authorization.execution_id
    params = authorization.plan.parameters
    operation = authorization.plan.operations[0]
    template_params = dict((operation.content or {}).get("templateParameters") or {})
    release_branch = str(params["release_branch"])
    working_branch = str(params["working_branch"])
    working_commit = str(params["working_commit"])

    try:
        authorization.validate()
        if not env_mod.allow_prod_writes_in_test():
            prof_name = env_mod.active_profile_name()
            raise ValueError(
                f"active_profile is '{prof_name}' — refusing to queue production pipeline "
                f"{P.AUTH_BUILD_DEF} on `{working_branch}`. Switch to `prod` profile or set "
                "`allow_prod_writes_in_test: true` in `environment.local.yaml`."
            )
        import os as _os
        rec_cur = orch.state.get_step(phase_id, step_mod.ID)
        min_qt = rec_cur.invalidated_at or orch.state.created_at
        find_fn = getattr(P, "find_existing_auth_rc_build_for_commit", None)
        is_unmocked_pytest = (
            bool(_os.environ.get("PYTEST_CURRENT_TEST"))
            and getattr(find_fn, "__module__", "") == "tools.pipelines.auth_app"
        )
        adopted = None
        if callable(find_fn) and not is_unmocked_pytest:
            ok_ex, existing_info, _ = find_fn(
                release_branch, working_commit, min_queue_time=min_qt
            )
            if ok_ex and isinstance(existing_info, dict) and existing_info.get("run_id"):
                adopted = existing_info
        if adopted is not None:
            info = adopted
        else:
            ok, info, detail = P.queue_auth_rc_build(release_branch, template_parameters=template_params)
            if not ok or not info:
                raise ValueError(detail or f"failed to queue pipeline {P.AUTH_BUILD_DEF}")
        authorization.validate()
    except Exception as exc:
        W.record_step_write(
            orch,
            args,
            phase_id,
            step_mod.ID,
            "attention",
            f"trigger_rc_build: could not queue Authenticator RC build — {exc}",
        )
        print(json.dumps({"error": str(exc)}))
        return 2

    run_id = info["run_id"]
    run_url = info.get("url") or P.auth_build_url(run_id)
    verb_lbl = "Adopted existing" if info.get("adopted_existing") else "Queued"
    summary = (
        f"{verb_lbl} Authenticator RC build #{run_id} (def {P.AUTH_BUILD_DEF}) on "
        f"`{working_branch}` ({working_commit[:8]})."
    )
    W.record_step_write(
        orch,
        args,
        phase_id,
        step_mod.ID,
        "pass",
        summary,
        link={"name": f"Authenticator RC build #{run_id}", "url": run_url},
    )
    print(json.dumps({"ok": True, "run_id": run_id, "url": run_url, "summary": summary}))
    return 0


def register(sub):
    p = sub.add_parser(
        WRITE_COMMAND,
        help="Queue Authenticator RC build (msazure/One def 475778; preview by default; --execute to queue)",
    )
    p.add_argument("--release", required=True)
    p.add_argument("--as-of", default=None, help="Simulated clock (YYYY-MM-DD); default today")
    p.add_argument("--dry-run", action="store_true", help="Preview only (default behavior)")
    p.add_argument("--execute", action="store_true", help="Queue pipeline 475778. Default is dry-run.")
    W.add_auto_approve_argument(
        p,
        help_text="Authenticator hotfix RC automation: compute/checkpoint the current plan "
                  "without human approval, then execute through the normal fenced write path",
    )
    W.add_arguments(p)
    p.set_defaults(func=cmd_trigger_auth_rc_build)
