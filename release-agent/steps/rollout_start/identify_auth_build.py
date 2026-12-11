"""Identify the final Authenticator build from pipeline 475778 on the release branch."""
from __future__ import annotations

from dataclasses import dataclass

from orchestrator.authority import PipelineScope, PipelineSlot
from orchestrator.evidence import PipelineEvidence
from orchestrator.outcomes import Blocked, Done, InProgress
from orchestrator.step_context import StepContext, thaw
from orchestrator.step_context import MISSING
from tools.pipelines import auth_build_url

ID = "identify_auth_build"
KIND = "auto_step"
NAME = 'Identify final Authenticator build'
REQUIRED_TOOLS = ('az',)
EFFECT_MODE = "read_only"
RECHECK_WHEN_BLOCKED = True
EVIDENCE = (PipelineScope(PipelineSlot.FINAL_AUTH),)


@dataclass(frozen=True)
class BuildParameters:
    build_id: str | None = None


PARAMETERS = {"build": BuildParameters}

def _branch(context):
    return (getattr(context.release, "versions", None) or {}).get("authenticator")

def _build_info(context):
    param_bid = getattr(context.parameters, "build_id", None)
    injected = context.input("build", MISSING)
    if param_bid is None and injected is not MISSING:
        return injected, ""
    branch = _branch(context)
    if not branch and param_bid is None:
        return None, "no Authenticator release branch on state.versions"
    finder = context.services.pipelines.find_final_auth_build
    if param_bid is not None:
        ok, info, detail = finder(branch or "", build_id=param_bid)
    else:
        ok, info, detail = finder(branch)
    if not ok:
        return None, detail
    return info, detail

def build(context: StepContext):
    info, detail = _build_info(context)
    branch = _branch(context)
    if not info:
        return Blocked(
            "identify_auth_build: no final Authenticator build found for "
            f"{branch or 'the release branch'} in pipeline 475778 ({detail}). "
            "Investigate the release branch/build; the release digest will notify the owner "
            "by email and Release Console."
        )
    bid = info.get("build_id")
    links = [{"name": "Final Authenticator build", "url": auth_build_url(bid)}] if bid else []
    if str(info.get("status") or "").lower() != "completed":
        return InProgress(
            f"identify_auth_build: final Authenticator build {bid} is "
            f"{info.get('status') or 'not completed'}; the orchestrator will keep checking.",
            poll_in_min=30,
            links=links,
        )
    if str(info.get("result") or "").lower() not in ("succeeded", "partiallysucceeded"):
        return Blocked(
            f"identify_auth_build: final Authenticator build {bid} completed "
            f"with result={info.get('result') or 'unknown'}; investigate before rollout.",
            links=links,
        )
    if not bid or not info.get("version") or not info.get("commit"):
        return Blocked(
            "identify_auth_build: final Authenticator build evidence is incomplete.",
            links=links,
        )
    runs = thaw(context.evidence.pipeline_runs)
    final_auth = dict(runs.get("final_auth") or {})
    final_auth.update(
        authenticator_build_id=str(info["build_id"]),
        authenticator_version=str(info["version"]),
        authenticator_commit=str(info["commit"]),
        authenticator_build_number=str(info.get("build_number") or ""),
        authenticator_resolved_at=context.clock.iso(),
    )
    runs["final_auth"] = final_auth
    url = auth_build_url(info["build_id"])
    return Done(
        f"Identified final Authenticator build {info['build_id']} "
        f"({info['version']}) on {branch}.",
        links=[{"name": "Final Authenticator build", "url": url}],
        updates=(PipelineEvidence(runs),),
    )

def evict_evidence(state) -> None:
    pr = getattr(state, "pipeline_runs", None)
    if isinstance(pr, dict):
        pr.pop("final_auth", None)


KNOWLEDGE = {'summary': 'Capture the final Authenticator build/version from pipeline 475778 on the release '
            'branch.',
 'what': 'Finds the latest completed successful AndroidBuildBroker1ES run (pipeline 475778) on '
         '`state.versions.authenticator` (`release/YYYY/MM/DD`) and records its build id, '
         'numeric app version, build number and built commit into '
         '`state.pipeline_runs.final_auth`.\n',
 'who': 'Release Orchestrator runs it automatically at the start of Phase 5. If no build is found, the step '
        'blocks for release-owner investigation; the release digest contacts the owner by '
        'email and Release Console.\n',
 'where': ['pipeline: msazure/One AndroidBuildBroker1ES definition 475778',
           "branch: state.versions.authenticator ('release/YYYY/MM/DD')"],
 'how': "Runs automatically after Freeze PRs merge. It never uses the Release Orchestrator's "
        'old AuthenticatorBuild tags. It reads the latest run on the release branch, parses the '
        "numeric app version from the run's build number, and stores it for tag_authenticator, "
        'wiki_payload and pipeline-397224 rollout stages.\n'}
