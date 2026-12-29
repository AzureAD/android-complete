# Creating a Release Step (Building-Block Guide)

Steps are auto-discovered from `release-agent/steps/<phase>/<step>.py` (`steps/__init__.py`). There is no manual step registry — drop in a module, wire its ID into `config/phases.yaml` (Monthly) or `orchestrator/workflow_composer.py` (Hotfix), and verify with `pytest`.

---

## 1. Choose the Right `KIND`

| `KIND` | When to use | Executed by |
|---|---|---|
| `auto_step` | Read-only pollers / verifiers (`EFFECT_MODE = "read_only"`) or transactional local/API steps (`EFFECT_MODE = "transactional"`) | `Orchestrator.run_until_gate()` & Auto-Drain |
| `auto_write` | Automated checked external writes (queueing pipelines, opening PRs, creating wiki pages) | CLI command in `AUTO_WRITE_COMMANDS` via Auto-Drain |
| `approval_write` | Owner-gated external writes (Play Store track promotions, China email) | CLI command in `CHECKED_WRITE_COMMANDS` after explicit Preview + Approve |
| `auto_notify` | Automated Teams/Email notifications (`NeedsSkill(tool="workiq_send_*")`) | `delivery_runner.py` via Auto-Drain |
| `human_action` | Manual engineer task (e.g. commit hotfix changes); completed with **Mark Done** | Release Owner |
| `approval_gate` | Human go/no-go gate (or ADO environment approval gate with `APPROVAL_COMMAND = "approve-orchestrator-gate"`) | Release Owner |

---

## 2. Mandatory `EVIDENCE` Rule (Least-Privilege State Ownership)

If a step returns `updates=(...)` on `Done`, `InProgress`, or `Blocked`, it **must** declare the matching scope(s) in `EVIDENCE = (...)` — enforced at compile time by `HandlerCatalog` and statically by `tests/test_contract.py::test_every_step_declares_required_evidence_authority`:

| Update returned in `updates=(...)` | Required `EVIDENCE` declaration | Ownership rule |
|---|---|---|
| `StepData({...})` | `OwnStepData()` | Local to this step (any step may declare) |
| `PipelineEvidence(runs)` | `PipelineScope(PipelineSlot.<SLOT>)` | **Exactly ONE producer** per slot in a workflow; copy `runs = dict(thaw(context.evidence.pipeline_runs) or {})` first! |
| `ReleaseVersions({...})` | `VersionEvidence(keys=(...))` | **Exactly ONE producer** per version key (unless `fallback=True`) |
| `BrokerResource({...})` | `BrokerPlanEvidence()` | Single producer |
| `UIFailureReminder(...)` | `UIFailureContribution("<phase>.<step>")` | Targets a configured `human_action` step |

---

## 3. Copy-Paste Building-Block Templates

### A. Read-Only Poller (`auto_step`)
```python
# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `<phase>.<id>` — concise description."""
from __future__ import annotations

from orchestrator.authority import OwnStepData
from orchestrator.evidence import StepData
from orchestrator.outcomes import Blocked, Done, InProgress
from orchestrator.step_context import MISSING, StepContext

ID = "my_poller"
KIND = "auto_step"
NAME = "Monitor my external resource"
REQUIRED_TOOLS = ("az",)
EFFECT_MODE = "read_only"
RECHECK_WHEN_BLOCKED = True
EVIDENCE = (OwnStepData(),)


def build(context: StepContext):
    # Support offline test injection via context.input(...)
    inj = context.input("status", MISSING)
    status = str(inj) if inj is not MISSING else "completed"
    data = StepData({"status": status})

    if status == "failed":
        return Blocked("my_poller: failed", updates=(data,))
    if status != "completed":
        return InProgress("my_poller: still running…", updates=(data,))
    return Done("my_poller: succeeded.", updates=(data,))


KNOWLEDGE = {
    "summary": "One-line Task Guide summary.",
    "what": "What this step verifies.\n",
    "who": "Automated by Release Console (`auto_step`).\n",
}
```

### B. Automated Checked Write (`auto_write`)
1. Create `steps/<phase>/<id>.py` with `KIND = "auto_write"`, `WRITE_COMMAND = "my-write-cmd"`, and `build(context)` returning `NeedsSkill(tool=WRITE_COMMAND, payload={..., "followup_command": f"{WRITE_COMMAND} --release {rid} --execute --auto-approve --executor my-automation"}, ...)`.
2. Implement CLI command in `orchestrator/commands/<mod>.py` using `write_review.preview()` / `write_review.authorize()` / `write_review.record_step_write()`.
3. Register `<mod>` in `orchestrator/command_catalog.py` under `auto_writes=(WRITE_COMMAND,)` (and add to `UNSANDBOXED_PROD_AUTO_WRITES` in `orchestrator/environment.py` if it mutates production repos/pipelines).

### C. Human Action (`human_action`)
```python
from orchestrator.outcomes import NeedsHuman
from orchestrator.step_context import StepContext

ID = "my_manual_step"
KIND = "human_action"
NAME = "Perform manual action"
REQUIRED_TOOLS = ()


def build(context: StepContext):
    return NeedsHuman("Clear instruction of what to do before clicking Mark Done.")
```

### D. Human / ADO Approval Gate (`approval_gate`)
- **Human go/no-go gate:** `KIND = "approval_gate"`, `build(context)` returns `NeedsHuman(..., attest=False)`.
- **ADO environment approval gate:** also declare `WRITES = (WriteOperation.SUBMIT_PIPELINE_APPROVAL,)`, `APPROVAL_COMMAND = "approve-orchestrator-gate"`, `PARAMETERS = dict(GATE_PARAMETERS)`, plus `prepare_approval`, `submit_approval`, and `reconcile_approval` (reuse `steps/finalize/_orchestrator_gate.py` or `steps/lib/sdk_hotfix_helpers.py`).

---

## 4. Wiring & Verification Checklist

1. **Wire into workflow:** Add the step ID + `depends_on` in `config/phases.yaml` (Monthly) or `orchestrator/workflow_composer.py` (Hotfix).
2. **If adding a new `pipeline_runs` slot:** Register it once in `orchestrator/pipeline_schema.py` (`PipelineSlot` + `PIPELINE_LANE_SPECS`).
3. **Test through the real engine (not just `step.build()`):** Write an `Orchestrator(CONFIG, st, step_defaults=...).run_until_gate()` test so `HandlerCatalog` and `context_boundary.apply_evidence()` are exercised end-to-end.
4. **Run contract + targeted tests:**
   ```powershell
   pytest -q tests/test_contract.py tests/test_workflow_composer.py
   ```
