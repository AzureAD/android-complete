"""Architectural boundary fitness tests for release-agent.

Enforces layer direction and prevents new cross-layer leakage or circular
dependencies from being introduced. Any remaining legacy exceptions are listed
explicitly in allowlists that should only shrink over time.
"""
from __future__ import annotations

import ast
import collections
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
LAYERS = ("orchestrator", "steps", "tools", "phases")


def _layer_of(rel_posix: str) -> str:
    parts = rel_posix.split("/")
    if parts[0] == "orchestrator" and len(parts) > 1 and parts[1] == "commands":
        return "orchestrator.commands"
    return parts[0]


def _target_layer(module_name: str) -> str | None:
    if not module_name:
        return None
    if module_name.startswith("orchestrator.commands"):
        return "orchestrator.commands"
    top = module_name.split(".", 1)[0]
    return top if top in LAYERS else None


def _collect_internal_edges() -> tuple[
    list[tuple[str, str, str, str, int]],
    dict[str, set[str]],
]:
    """Return (edges, module_graph).

    Each edge is (src_rel_posix, src_layer, dst_module, dst_layer, lineno).
    """
    edges: list[tuple[str, str, str, str, int]] = []
    graph: dict[str, set[str]] = collections.defaultdict(set)

    for layer in LAYERS:
        base = ROOT / layer
        if not base.exists():
            continue
        for path in sorted(base.rglob("*.py")):
            rel = path.relative_to(ROOT).as_posix()
            src_layer = _layer_of(rel)
            src_mod = rel[:-3].replace("/", ".")
            if src_mod.endswith(".__init__"):
                src_mod = src_mod[:-9]
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        dst_layer = _target_layer(alias.name)
                        if dst_layer:
                            edges.append((rel, src_layer, alias.name, dst_layer, node.lineno))
                            graph[src_mod].add(alias.name)
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    if node.level > 0:
                        pkg_parts = src_mod.split(".")
                        if not rel.endswith("__init__.py"):
                            pkg_parts = pkg_parts[:-1]
                        up = node.level - 1
                        if up > 0:
                            pkg_parts = pkg_parts[:-up]
                        mod = ".".join(pkg_parts + ([mod] if mod else []))
                    dst_layer = _target_layer(mod)
                    if dst_layer:
                        edges.append((rel, src_layer, mod, dst_layer, node.lineno))
                        graph[src_mod].add(mod)
    return edges, graph


def _tarjan_sccs(graph: dict[str, set[str]]) -> list[list[str]]:
    index = 0
    stack: list[str] = []
    on_stack: set[str] = set()
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    sccs: list[list[str]] = []
    nodes = set(graph.keys()) | {v for vs in graph.values() for v in vs}

    def strongconnect(v: str) -> None:
        nonlocal index
        indices[v] = lowlink[v] = index
        index += 1
        stack.append(v)
        on_stack.add(v)
        for w in graph.get(v, ()):
            if w not in indices:
                strongconnect(w)
                lowlink[v] = min(lowlink[v], lowlink[w])
            elif w in on_stack:
                lowlink[v] = min(lowlink[v], indices[w])
        if lowlink[v] == indices[v]:
            scc: list[str] = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                scc.append(w)
                if w == v:
                    break
            if len(scc) > 1:
                sccs.append(sorted(scc))

    for node in sorted(nodes):
        if node not in indices:
            strongconnect(node)
    return sccs


# Explicit ratchet allowlists — shrink these as leaks are eliminated; never grow them.
ALLOWED_ORCHESTRATOR_TO_COMMANDS: set[tuple[str, str]] = set()

# Plugin discovery/loading from the `steps` package root is legitimate; importing
# concrete step submodules inside core `orchestrator/` is a layer leak.
ALLOWED_ORCHESTRATOR_TO_STEPS_SUBMODULES: set[tuple[str, str]] = set()

ALLOWED_TOOLS_TO_STEPS: set[tuple[str, str]] = set()

ALLOWED_TOOLS_TO_ORCHESTRATOR: set[tuple[str, str]] = set()


def test_orchestrator_does_not_import_commands():
    edges, _ = _collect_internal_edges()
    actual = {
        (src, dst)
        for src, sl, dst, dl, _ in edges
        if sl == "orchestrator" and dl == "orchestrator.commands"
    }
    unexpected = actual - ALLOWED_ORCHESTRATOR_TO_COMMANDS
    assert not unexpected, f"Forbidden orchestrator -> orchestrator.commands imports: {sorted(unexpected)}"
    stale = ALLOWED_ORCHESTRATOR_TO_COMMANDS - actual
    assert not stale, f"Remove resolved entries from ALLOWED_ORCHESTRATOR_TO_COMMANDS: {sorted(stale)}"


def test_orchestrator_does_not_import_concrete_step_submodules():
    edges, _ = _collect_internal_edges()
    actual = {
        (src, dst)
        for src, sl, dst, dl, _ in edges
        if sl == "orchestrator" and dl == "steps" and dst != "steps"
    }
    unexpected = actual - ALLOWED_ORCHESTRATOR_TO_STEPS_SUBMODULES
    assert not unexpected, f"Forbidden orchestrator -> steps.* imports: {sorted(unexpected)}"
    stale = ALLOWED_ORCHESTRATOR_TO_STEPS_SUBMODULES - actual
    assert not stale, f"Remove resolved entries from ALLOWED_ORCHESTRATOR_TO_STEPS_SUBMODULES: {sorted(stale)}"


def test_tools_do_not_import_steps():
    edges, _ = _collect_internal_edges()
    actual = {
        (src, dst)
        for src, sl, dst, dl, _ in edges
        if sl == "tools" and dl == "steps"
    }
    unexpected = actual - ALLOWED_TOOLS_TO_STEPS
    assert not unexpected, f"Forbidden tools -> steps imports: {sorted(unexpected)}"
    stale = ALLOWED_TOOLS_TO_STEPS - actual
    assert not stale, f"Remove resolved entries from ALLOWED_TOOLS_TO_STEPS: {sorted(stale)}"


def test_tools_do_not_import_orchestrator():
    edges, _ = _collect_internal_edges()
    actual = {
        (src, dst)
        for src, sl, dst, dl, _ in edges
        if sl == "tools" and dl == "orchestrator"
    }
    unexpected = actual - ALLOWED_TOOLS_TO_ORCHESTRATOR
    assert not unexpected, f"Forbidden tools -> orchestrator imports: {sorted(unexpected)}"
    stale = ALLOWED_TOOLS_TO_ORCHESTRATOR - actual
    assert not stale, f"Remove resolved entries from ALLOWED_TOOLS_TO_ORCHESTRATOR: {sorted(stale)}"


def test_no_cross_layer_circular_dependencies():
    _, graph = _collect_internal_edges()
    cross_layer_cycles = []
    for scc in _tarjan_sccs(graph):
        layers_in_scc = {mod.split(".", 1)[0] for mod in scc}
        if len(layers_in_scc) > 1:
            cross_layer_cycles.append(scc)
    assert not cross_layer_cycles, f"Cross-layer circular dependencies detected: {cross_layer_cycles}"
