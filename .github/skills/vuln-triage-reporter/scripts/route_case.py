#!/usr/bin/env python3
# Copyright (c) Microsoft Corporation. All rights reserved.
"""Route a one-go case packet to its repos and record the analyzed code state.

Fills the readiness fields a human used to type by hand:

    product.components, product.repos   from where the identifiers named in the submission are defined
    product.routing                     evidence: each identifier, the repo/path that defines it, misses
    code_state.preflight, code_state.repos   preflight result plus head_sha / remote_ok /
                                             pins_consistent for every routed repo

Usage:
    python route_case.py <packet.json> --text <submission file or dir> [...]
        [--identifier com.example.Foo] [--track authenticator|broker] [--root C:\\src\\android-complete]
        [--skip-fetch | --preflight-json <preflight --json output>] [--refresh]

Identifiers come from the submission text (fully qualified Java/Kotlin names) and --identifier. Each is
resolved against tracked source in the top-level checkouts: an exact class match first, then the
longest known package prefix. Nested library copies (broker/common, msal/common) are not indexed;
their pins are checked in code_state instead. The track is never inferred: pass --track or set it
from the IcM. Existing product.components/repos are kept unless --refresh is given.

Exit codes: 0 = routed, 2 = nothing could be routed (asks listed), 1 = bad input.
"""
import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import preflight  # noqa: E402  (reuse remote parsing and expected remotes)

# Repo name -> checkout dir under the android-complete root and expected (host, slug) of origin.
REPOS = {
    "authenticator": ("authenticator", ("msazure.visualstudio.com",
                                        "DefaultCollection/One/_git/AD-MFA-phonefactor-phoneApp-android")),
    **{name: (name, remote) for name, remote in preflight.EXPECTED_REMOTES.items()},
}
# Equivalent canonical remotes (the Azure DevOps repo is served under both URL forms).
ALT_REMOTES = {"authenticator": [("dev.azure.com", "msazure/One/_git/AD-MFA-phonefactor-phoneApp-android")]}
# Nested checkouts each parent builds against (parent repo -> nested dirs). Indexing skips them.
NESTED = {"broker": ["common"], "msal": ["common"]}
# Versions the Authenticator app ships, from PhoneFactor/gradle.properties (Broker = ad-accounts).
AUTH_VERSION_KEYS = {"broker": "broker_adAccountsVersion", "common": "broker_commonVersion",
                     "msal": "broker_msalVersion"}
TRACKS = {"authenticator", "broker"}
SOURCE_SUFFIXES = (".java", ".kt", ".aidl")
SOURCE_ROOTS = ("java", "kotlin", "aidl")
BINARY_SUFFIXES = {"apk", "aab", "dex", "jar", "zip", "so", "aar"}
TEST_SETS = ("/src/test/", "/src/androidTest/", "/src/testFixtures/")
FQN = re.compile(r"\b((?:com|org|net|io)\.[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*(?:[.$][A-Z][A-Za-z0-9_]*)*)")
TEXT_SUFFIXES = {".txt", ".md", ".html", ".htm", ".json", ".xml", ".csv", ".log", ".eml"}
MAX_TEXT_BYTES = 2_000_000


def git(repo_dir, *args):
    p = subprocess.run(["git", "-C", str(repo_dir), *args], capture_output=True, text=True)
    return p.stdout.strip() if p.returncode == 0 else None


def in_git_checkout(path):
    return any((parent / ".git").exists() for parent in Path(path).resolve().parents)


def read_texts(paths):
    out = []
    for p in map(Path, paths):
        files = [f for f in p.rglob("*") if f.is_file()] if p.is_dir() else [p]
        for f in files:
            if f.suffix.lower() in TEXT_SUFFIXES and f.stat().st_size <= MAX_TEXT_BYTES:
                out.append(f.read_text(encoding="utf-8", errors="replace"))
    return "\n".join(out)


def extract_identifiers(text):
    found = []
    for m in FQN.finditer(text):
        ident = m.group(1).rstrip(".")
        following = re.match(r"\.([A-Za-z0-9]+)", text[m.end():])
        if following and following.group(1).lower() in BINARY_SUFFIXES:
            continue
        base, _, last = ident.rpartition(".")
        if last in ("java", "kt"):
            ident = base
        elif last in BINARY_SUFFIXES:
            continue
        if ident.count(".") >= 2 and ident not in found:
            found.append(ident)
    return found


def fqn_from_path(rel):
    """com/x/Foo.java under .../java/ or .../kotlin/ -> com.x.Foo (None when no source root)."""
    parts = rel.split("/")
    roots = [i for i, part in enumerate(parts[:-1]) if part in SOURCE_ROOTS]
    if not roots:
        return None
    tail = parts[roots[-1] + 1:]
    tail[-1] = tail[-1].rsplit(".", 1)[0]
    return ".".join(tail)


def build_index(root):
    """classes: fqn -> [(repo, path)]; packages: package -> {repo}."""
    classes, packages = {}, {}
    for name, (rel_dir, _) in REPOS.items():
        repo_dir = root / rel_dir
        listing = git(repo_dir, "ls-files", "--", *[f"*{s}" for s in SOURCE_SUFFIXES]) if repo_dir.exists() else None
        for rel in (listing or "").splitlines():
            if any(t in f"/{rel}" for t in TEST_SETS):
                continue
            fqn = fqn_from_path(rel)
            if not fqn or "." not in fqn:
                continue
            classes.setdefault(fqn, []).append((name, f"{rel_dir}/{rel}"))
            pkg = fqn.rsplit(".", 1)[0]
            while pkg:
                packages.setdefault(pkg, set()).add(name)
                pkg = pkg.rsplit(".", 1)[0] if "." in pkg else ""
    return classes, packages


def resolve(ident, classes, packages):
    candidate = ident.replace("$", ".")
    while candidate.count(".") >= 1:
        if candidate in classes:
            hits = classes[candidate]
            return {"id": ident, "match": "class", "repos": sorted({r for r, _ in hits}),
                    "paths": sorted(p for _, p in hits)[:3]}
        candidate = candidate.rsplit(".", 1)[0]
    pkg = ident.replace("$", ".")
    while pkg.count(".") >= 2:
        if pkg in packages:
            owners = sorted(packages[pkg])
            if len(owners) == 1:
                return {"id": ident, "match": "package", "package": pkg, "repos": owners}
            return {"id": ident, "match": "ambiguous", "package": pkg, "candidates": owners, "repos": []}
        pkg = pkg.rsplit(".", 1)[0]
    return {"id": ident, "match": "none", "repos": []}


def read_properties(text):
    values = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            values[key.strip()] = value.strip()
    return values


def shipped_versions(root, track, release_ref=None):
    """Library versions an Authenticator build ships, from `release_ref` (tag/branch) or the working tree.

    An explicit release ref applies on either track: Broker-track (MSAL/Common) cases still reach
    Authenticator users through these pins. Without one, only the Authenticator track reads them.
    """
    if track != "authenticator" and not release_ref:
        return {}
    auth = root / "authenticator"
    if release_ref:
        text = git(auth, "show", f"{release_ref}:PhoneFactor/gradle.properties") or ""
    else:
        props = auth / "PhoneFactor" / "gradle.properties"
        text = props.read_text(encoding="utf-8", errors="replace") if props.exists() else ""
    values = read_properties(text)
    return {repo: values[key] for repo, key in AUTH_VERSION_KEYS.items() if key in values}


def shipped_pin(root, repo, version):
    """Resolve a library version to its release tag and commit in our checkout (`v<version>`)."""
    tag = f"v{version}"
    sha = git(root / REPOS[repo][0], "rev-list", "-n", "1", tag)
    return {"version": version, "tag": tag if sha else None, "sha": sha}


def repo_state(root, name):
    rel_dir, (host, slug) = REPOS[name]
    repo_dir = root / rel_dir
    state = {"name": name, "head_sha": git(repo_dir, "rev-parse", "HEAD"),
             "branch": git(repo_dir, "rev-parse", "--abbrev-ref", "HEAD")}
    url = git(repo_dir, "remote", "get-url", "origin")
    state["remote_ok"] = bool(url) and any(preflight._remote_matches(url, h, s)
                                           for h, s in [(host, slug), *ALT_REMOTES.get(name, [])])
    pins_ok = True
    for nested in NESTED.get(name, []):
        if not (repo_dir / nested).exists():
            continue
        tree = (git(repo_dir, "ls-tree", "HEAD", nested) or "").split()
        pinned = tree[2] if len(tree) >= 3 else None
        head = git(repo_dir / nested, "rev-parse", "HEAD")
        if not pinned or head != pinned:
            pins_ok = False
            state.setdefault("pin_mismatches", []).append(nested)
    state["pins_consistent"] = pins_ok
    return state


def run_preflight(root, skip_fetch):
    cmd = [sys.executable, str(Path(__file__).with_name("preflight.py")), "--root", str(root), "--json"]
    if skip_fetch:
        cmd.append("--skip-fetch")
    p = subprocess.run(cmd, capture_output=True, text=True)
    try:
        return json.loads(p.stdout)
    except json.JSONDecodeError:
        return None


def write_atomic(path, packet):
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(packet, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("packet")
    ap.add_argument("--text", action="append", default=[], help="submission text file or materials dir")
    ap.add_argument("--identifier", action="append", default=[])
    ap.add_argument("--track", choices=sorted(TRACKS))
    ap.add_argument("--root", default=os.environ.get("VULN_TRIAGE_SOURCE_ROOT", r"C:\src\android-complete"),
                    help="source checkout root (default: $VULN_TRIAGE_SOURCE_ROOT, else C:\\src\\android-complete)")
    ap.add_argument("--release-ref", help="Authenticator release tag/branch to read shipped library versions from")
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--skip-fetch", action="store_true", help="pass --skip-fetch to preflight")
    group.add_argument("--preflight-json", help="use a saved `preflight.py --json` result")
    ap.add_argument("--refresh", action="store_true", help="replace existing product.components/repos")
    args = ap.parse_args()

    packet_path, root = Path(args.packet).resolve(), Path(args.root)
    if in_git_checkout(packet_path):
        print("refusing: packets are private and must not live in a Git checkout", file=sys.stderr)
        return 1
    try:
        packet = json.loads(packet_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"cannot read packet: {exc}", file=sys.stderr)
        return 1

    product = packet.setdefault("product", {})
    if args.track:
        product["track"] = args.track
    track = product.get("track")

    idents = extract_identifiers(read_texts(args.text))
    idents += [i for i in args.identifier if i not in idents]
    classes, packages = build_index(root)
    results = [resolve(i, classes, packages) for i in idents]
    repos = sorted({r for res in results for r in res["repos"]})
    product["routing"] = {
        "routed_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "identifiers": results,
        "unresolved": [r["id"] for r in results if r["match"] in ("none", "ambiguous")],
    }

    asks = []
    if track not in TRACKS:
        asks.append("product.track: pass --track (authenticator or broker) from the IcM's product")
    if not repos:
        asks.append("product.repos: no identifier in the submission resolves to our code; add one with "
                    "--identifier or route by hand")
    else:
        if args.refresh or not product.get("components"):
            product["components"] = repos
        if args.refresh or not product.get("repos"):
            product["repos"] = [{"name": r, "branch": git(root / REPOS[r][0], "rev-parse", "--abbrev-ref", "HEAD")}
                                for r in repos]

    versions = shipped_versions(root, track, args.release_ref)
    if versions:
        shipped = {repo: shipped_pin(root, repo, v) for repo, v in versions.items()}
        product["shipped"] = {"release_ref": args.release_ref or "working tree", "libraries": shipped}
        for entry in product.get("repos") or []:
            pin = shipped.get(entry.get("name"))
            if pin:
                entry.update(shipped_version=pin["version"], shipped_tag=pin["tag"], shipped_sha=pin["sha"])
        missing = [f"{repo} {pin['version']}" for repo, pin in shipped.items() if not pin["sha"]]
        if missing and args.release_ref:
            asks.append("product.shipped: no release tag in our checkout for " + ", ".join(missing)
                        + "; fetch tags or review the shipped code by hand")
    elif args.release_ref:
        asks.append(f"product.shipped: cannot read shipped library versions at {args.release_ref}")

    routed = [r.get("name") for r in product.get("repos") or [] if r.get("name") in REPOS]
    if routed:
        if args.preflight_json:
            items = json.loads(Path(args.preflight_json).read_text(encoding="utf-8"))
        else:
            items = run_preflight(root, args.skip_fetch)
        code_state = packet.setdefault("code_state", {})
        failures = [i.get("name") for i in items or [] if i.get("status") == "FAIL"]
        code_state["preflight"] = "PASS" if items is not None and not failures else "FAIL"
        code_state["preflight_failures"] = failures if items is not None else ["preflight did not run"]
        code_state["repos"] = [repo_state(root, r) for r in routed]

    write_atomic(packet_path, packet)
    print(json.dumps({"status": "BLOCKED" if asks else "ROUTED", "repos": routed,
                      "unresolved": product["routing"]["unresolved"],
                      "preflight": packet.get("code_state", {}).get("preflight"), "asks": asks}, indent=2))
    return 2 if asks else 0


if __name__ == "__main__":
    sys.exit(main())
