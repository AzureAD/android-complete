"""Package of co-located step handlers — the single home for a step.

Each step is ONE module under `steps/<phase>/<step>.py` that fully defines it:
its `ID`, `KIND`, how it `build`s its outcome (an agent action, an external NeedsSkill
payload, or a human prompt), plus its knobs / knowledge / config. There is NO
hand-maintained registry — steps are AUTO-DISCOVERED by scanning the package, so
adding a step can never "forget" to register it.

Contract a step module exposes (see `docs/creating-a-step.md` for full templates):
    ID: str                     # step id (matches config/phases.yaml or workflow_composer.py)
    KIND: str                   # 'auto_step' | 'auto_write' | 'auto_notify' | 'approval_write' | 'human_action' | 'approval_gate'
    NAME: str                   # human-friendly display name
    REQUIRED_TOOLS: tuple       # e.g. ('az',), ('gh',), ('workiq',), or ()
    def build(context: StepContext) -> Outcome # immutable inputs, typed evidence updates
    # auto_step also declares EFFECT_MODE ('read_only' | 'idempotent' | 'transactional')
    # ANY step returning StepData / PipelineEvidence / ReleaseVersions / BrokerResource /
    # UIFailureReminder in `updates=(...)` MUST declare `EVIDENCE = (...)` (enforced by
    # `tests/test_contract.py::test_every_step_declares_required_evidence_authority`).
    # Shared scopes (PipelineScope, VersionEvidence) may have at most ONE producer per workflow.
    # Effectful auto_step handlers declare WRITES, EFFECT_RECOVERY, prepare_effect, execute, (reconcile).
    # optional: RECHECK_WHEN_BLOCKED, REPEATABLE, KNOWLEDGE, CONFIG, PARAMETERS, remediation_hint()

`discover()` returns {"<phase>.<step>": module} for every step module found.
`get_step(phase, step)` returns the module or None; the handler catalog decides
whether a configured step may use a built-in prompt or an explicit dummy.
"""
from __future__ import annotations

import os
from importlib import import_module

_PKG_DIR = os.path.dirname(os.path.abspath(__file__))
_NON_PHASE = {"lib"}          # subpackages that are helpers, not phases
_CACHE = None


def discover(force: bool = False) -> dict:
    """Scan steps/<phase>/*.py and return {"<phase>.<ID>": module} for every module
    that declares an `ID`. Invalid handlers fail loudly; helper modules without
    an ID are ignored. Cached; pass force=True to rescan."""
    global _CACHE
    if _CACHE is not None and not force:
        return _CACHE
    out = {}
    for phase in sorted(os.listdir(_PKG_DIR)):
        sub = os.path.join(_PKG_DIR, phase)
        if (phase in _NON_PHASE or phase.startswith(("_", "."))
                or not os.path.isdir(sub)
                or not os.path.exists(os.path.join(sub, "__init__.py"))):
            continue
        for fn in sorted(os.listdir(sub)):
            if not fn.endswith(".py") or fn.startswith("_"):
                continue
            mod = import_module(f"{__name__}.{phase}.{fn[:-3]}")
            if not hasattr(mod, "ID"):
                continue
            sid = mod.ID
            if not isinstance(sid, str) or not sid.strip():
                raise RuntimeError(f"invalid step ID in module {mod.__name__}: {sid!r}")
            if not callable(getattr(mod, "build", None)):
                raise RuntimeError(
                    f"step module {mod.__name__} ({phase}.{sid}) must define build(context)")
            key = f"{phase}.{sid}"
            if key in out:
                raise RuntimeError(
                    f"duplicate step module for '{key}': {mod.__name__} collides "
                    f"with {out[key].__name__}")
            out[key] = mod
    _CACHE = out
    return out


def get_step(phase_id: str, step_id: str):
    """Return the co-located step module for <phase>.<step>, or None if that step
    has no module. The handler catalog validates whether omission is allowed."""
    return discover().get(f"{phase_id}.{step_id}")
