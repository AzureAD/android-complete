#!/usr/bin/env python3
"""Environment preflight for the `vuln-triage-reporter` skill — RUN THIS FIRST.

Why this exists
---------------
Three real failures, each of which produced a *confidently wrong* verdict:

1. **Missing submodule.** The app/broker code lives in git-ignored submodules. When they are absent, a
   grep for a vulnerable sink returns nothing and the finding gets down-classified as "not present."

2. **Stale remote (the worst one).** The broker repo migrated hosts. The old mirror kept serving a
   *frozen snapshot*, so `git fetch` still exited 0 and still printed "Already up to date." Every
   `git log --all` / `git branch --contains` Gate-0 check silently covered only history up to the
   migration date. A fix that had already shipped was reported as "no fix exists." **A fetch that
   succeeds is not evidence that you are looking at the current repository.**

3. **Missing server-side source.** Two findings hinged on what the token service does with a request.
   Without the identity-service source checked out, that question is unanswerable and the finding stalls
   at "unverifiable boundary" — or worse, gets guessed.

All three are cheap to detect and expensive to miss, so they are a hard gate rather than advice.

Usage
-----
    python preflight.py                      # check everything, human-readable
    python preflight.py --json               # machine-readable
    python preflight.py --fix-remotes        # offer the exact commands to repair drift
    python preflight.py --root D:\\repos\\android-complete --ests C:\\src\\ESTS-Main

The checkout is found automatically (see resolve_root): any location works, and so does a session in a
git worktree, whose main checkout is used when the worktree itself lacks the modules.

Exit codes: 0 = all PASS · 1 = at least one FAIL (do not begin the investigation).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

# Modules that must be populated for a source-grep investigation to mean anything.
REQUIRED_SUBMODULES = [
    ("authenticator", "PhoneFactor/app/src/main"),
    ("broker", "AADAuthenticator/src/main"),
    ("broker", "broker4j/src/main"),
    ("common", "common/src/main"),
    ("common", "common4j/src/main"),
    ("msal", "msal/src/main"),
    ("adal", "adal/src/main"),
]

# Expected remote host fragments per module. A module whose remote does not contain the expected
# fragment is treated as DRIFTED — its history cannot be trusted for a Gate-0 "already fixed?" call.
#
# NOTE: the broker moved to GitHub Enterprise. The retired location still resolves and still serves a
# frozen snapshot, which is exactly why this check exists. See docs/broker-remote-migration.md.
EXPECTED_REMOTES = {
    "broker": ("msft.ghe.com", "security/ad-accounts-for-android"),
    "common": ("github.com", "microsoft-authentication-library-common-for-android"),
    "msal": ("github.com", "microsoft-authentication-library-for-android"),
    "adal": ("github.com", "azure-activedirectory-library-for-android"),
}

# Nested submodules: a parent repo can build against its OWN copy of a library rather than the
# top-level one. `broker/settings.gradle` maps :common/:common4j to broker/common. Analysing the
# top-level checkout while the build uses a different (stale) commit yields conclusions about code
# that never ships.
NESTED_SUBMODULES = [
    ("broker", "common"),
]

# How many days of drift before we consider a checkout stale enough to distort a Gate-0 answer.
STALE_DAYS = 3

# Commits behind the module's DEFAULT branch before a non-default branch is treated as abandoned.
# Small non-zero tolerance so a legitimate short-lived feature branch does not trip the gate.
MAX_BRANCH_DRIFT = 50

# ESTS is a hyper-active monorepo: it lands commits continuously, so "behind == 0" is never
# durably true and a strict check makes the gate unsatisfiable (observed: 323 -> 4 -> 1 across
# consecutive pulls in one session). What matters is that it is recent enough to answer questions.
ESTS_MAX_BEHIND = 250


def run(args, cwd=None):
    try:
        p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=180)
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except Exception as exc:  # pragma: no cover
        return 1, "", str(exc)


class Report:
    def __init__(self):
        self.items = []

    def add(self, status, name, detail="", fix=""):
        self.items.append(
            {"status": status, "name": name, "detail": detail, "fix": fix}
        )

    @property
    def failed(self):
        return [i for i in self.items if i["status"] == "FAIL"]

    def render(self):
        for i in self.items:
            icon = {"PASS": "[PASS]", "FAIL": "[FAIL]", "WARN": "[WARN]"}[i["status"]]
            print(f"  {icon} {i['name']}")
            if i["detail"]:
                for line in i["detail"].splitlines():
                    print(f"         {line}")
            if i["fix"] and i["status"] != "PASS":
                for line in i["fix"].splitlines():
                    print(f"         fix: {line}")


def module_source_present(root: Path, module: str, source: str) -> bool:
    checkout = root / module
    try:
        if not (checkout / source).is_dir() or checkout.resolve() != checkout:
            return False
        rc, top, _ = run(["git", "-C", str(checkout), "rev-parse", "--show-toplevel"])
        if rc != 0 or Path(top).resolve() != checkout:
            return False
        rc, files, _ = run(["git", "-C", str(checkout), "ls-files", "-z", "--", source])
        return rc == 0 and any(
            Path(name).suffix in (".java", ".kt")
            and (checkout / name).is_file()
            and (checkout / name).resolve() == checkout / name
            for name in files.split("\0")
        )
    except (OSError, RuntimeError):
        return False


def check_submodules(root: Path, rep: Report):
    for module, source in REQUIRED_SUBMODULES:
        if module_source_present(root, module, source):
            rep.add("PASS", f"module source present: {module}/{source}")
        else:
            rep.add(
                "FAIL",
                f"module checkout or tracked source missing: {module}/{source}",
                "Each module must be an independent Git checkout with its required source present.",
                "Point --root at a complete checkout or ask the owner to provision the missing modules.",
            )


DEFAULT_ROOT = Path(r"C:\src\android-complete")


def populated(root: Path) -> bool:
    return all(module_source_present(root, module, source) for module, source in REQUIRED_SUBMODULES)


def checkout_roots(start: Path):
    """The checkout containing `start`, then (for a git worktree) its main checkout."""
    rc, top, _ = run(["git", "-C", str(start), "rev-parse", "--show-toplevel"])
    if rc != 0 or not top:
        return []
    top_path = Path(top).resolve()
    for parent in top_path.parents:
        if ((parent / ".git").exists() and (parent / "settings.gradle").is_file()
                and (parent / ".github" / "skills" / "vuln-triage-reporter" / "SKILL.md").is_file()):
            top_path = parent
            break
    roots = [top_path]
    rc, common, _ = run(["git", "-C", str(top_path), "rev-parse", "--git-common-dir"])
    if rc == 0 and common:
        common_dir = Path(common) if Path(common).is_absolute() else top_path / common
        if common_dir.name == ".git":
            main = common_dir.resolve().parent
            if main not in roots:
                roots.append(main)
    return roots


def resolve_root(explicit=None, starts=None):
    """Pick the android-complete checkout to investigate and say how it was chosen.

    Order: --root, $VULN_TRIAGE_SOURCE_ROOT, the checkout containing the working directory or this
    skill (or, from a worktree, its main checkout) when its modules are populated, then the default.
    """
    if explicit:
        return Path(explicit).resolve(), "--root"
    env = os.environ.get("VULN_TRIAGE_SOURCE_ROOT")
    if env:
        return Path(env).resolve(), "$VULN_TRIAGE_SOURCE_ROOT"
    candidates = {}
    locations = starts if starts is not None else (Path.cwd(), Path(__file__).resolve().parent)
    for location_index, start in enumerate(locations):
        source = "skill's" if location_index else "current"
        for root_index, root in enumerate(checkout_roots(start)):
            reason = f"main checkout of the {source} worktree" if root_index else f"{source} checkout"
            candidates.setdefault(root, reason)
    for root, reason in candidates.items():
        if populated(root):
            return root, f"found automatically: {reason}"
    if populated(DEFAULT_ROOT):
        return DEFAULT_ROOT, "default location"
    if candidates:
        return next(reversed(candidates)), "found automatically: modules missing"
    return DEFAULT_ROOT, "default location"


def check_worktree(root: Path, rep: Report):
    rc, out, _ = run(["git", "-C", str(root), "rev-parse", "--git-dir"])
    if rc != 0:
        rep.add("FAIL", "android-complete is not a git repo", out)
        return
    if out.strip() == ".git":
        rep.add("PASS", "on the main checkout (not a worktree)")
    elif populated(root):
        rep.add("PASS", "on a git worktree with every module populated")
    else:
        mains = [r for r in checkout_roots(root)[1:] if populated(r)]
        rep.add(
            "FAIL",
            "on a git WORKTREE without the modules",
            f"git-dir = {out}\nWorktrees normally lack the git-ignored module checkouts.",
            f'rerun with --root "{mains[0]}" (its main checkout)' if mains
            else "rerun with --root <your main android-complete checkout>",
        )


def check_remotes(root: Path, rep: Report, fix_mode: bool):
    for module, (host, slug) in EXPECTED_REMOTES.items():
        mod = root / module
        if not (mod / ".git").exists():
            continue  # covered by the submodule check
        rc, url, _ = run(["git", "-C", str(mod), "remote", "get-url", "origin"])
        if rc != 0:
            rep.add("FAIL", f"{module}: no origin remote", url)
            continue
        if _remote_matches(url, host, slug):
            rep.add("PASS", f"{module} remote OK ({host})")
        else:
            rep.add(
                "FAIL",
                f"{module} remote DRIFTED -> {url}",
                "The retired remote may still fetch successfully while serving a FROZEN snapshot.\n"
                "Any 'already fixed?' answer from this checkout is unreliable.",
                f'git -C "{mod}" remote set-url origin https://{host}/{slug}.git',
            )


def _remote_matches(url: str, expected_host: str, expected_slug: str) -> bool:
    """Compare a git remote URL by parsed host and normalized owner/repo path."""
    host, slug = _parse_remote(url)
    return host == expected_host.lower() and slug == _normalize_repo_slug(expected_slug)


def _parse_remote(url: str) -> tuple[str, str]:
    url = (url or "").strip()
    if "://" in url:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        path = parsed.path
    else:
        # SCP-style remotes: git@host:owner/repo.git
        m = re.match(r"^(?:[^@]+@)?([^:]+):(.+)$", url)
        if not m:
            return "", ""
        host = m.group(1).lower()
        path = "/" + m.group(2)
    return host, _normalize_repo_slug(path)


def _normalize_repo_slug(path: str) -> str:
    slug = (path or "").strip().strip("/").lower()
    if slug.endswith(".git"):
        slug = slug[:-4]
    return slug


def check_freshness(root: Path, rep: Report, *, fetch=True):
    """Fetch and report how far behind each module is.

    A successful fetch is NOT proof of currency — see the module docstring. We therefore also report
    the age of the newest commit, which is what actually exposes a frozen mirror.
    """
    import datetime as _dt

    for module, _ in EXPECTED_REMOTES.items():
        mod = root / module
        if not (mod / ".git").exists():
            continue
        if fetch:
            run(["git", "-C", str(mod), "fetch", "origin", "--prune"])
        rc, branch, _ = run(["git", "-C", str(mod), "rev-parse", "--abbrev-ref", "HEAD"])
        if rc != 0:
            continue
        rc, behind, _ = run(
            ["git", "-C", str(mod), "rev-list", "--count", f"HEAD..origin/{branch}"]
        )
        behind_n = int(behind) if behind.isdigit() else -1
        rc, iso, _ = run(
            ["git", "-C", str(mod), "log", "-1", "--format=%cI", f"origin/{branch}"]
        )
        age_days = None
        if iso:
            try:
                when = _dt.datetime.fromisoformat(iso)
                age_days = (
                    _dt.datetime.now(_dt.timezone.utc) - when.astimezone(_dt.timezone.utc)
                ).days
            except ValueError:
                pass

        detail = f"branch={branch} behind={behind_n} newest_remote_commit_age={age_days}d"
        # A module parked on an abandoned branch is the most dangerous state of all: `git pull` says
        # "Already up to date" forever because the BRANCH is dead, not the remote. A real run had
        # `common` sitting on master @ a 4-year-old commit, 4200+ commits behind dev — greps against it
        # returned nothing, and "no results" reads as "the sink isn't there". This must FAIL, not WARN.
        default_branch = _default_branch(mod)
        if default_branch and branch != default_branch:
            rc_d, drift, _ = run(
                ["git", "-C", str(mod), "rev-list", "--count", f"HEAD..origin/{default_branch}"]
            )
            drift_n = int(drift) if drift.isdigit() else -1
            if drift_n > MAX_BRANCH_DRIFT:
                rep.add(
                    "FAIL",
                    f"{module} is on '{branch}', {drift_n} commit(s) behind origin/{default_branch}",
                    detail
                    + f"\nThis branch looks ABANDONED. A grep here returns nothing for code that exists on"
                    f"\n'{default_branch}', and an empty grep reads as 'the sink is not there'.",
                    f'git -C "{mod}" checkout {default_branch} && git -C "{mod}" pull --ff-only',
                )
                continue

        if behind_n > 0:
            rep.add(
                "FAIL",
                f"{module} is BEHIND origin/{branch} by {behind_n} commit(s)",
                detail,
                f'git -C "{mod}" pull --ff-only',
            )
        elif age_days is not None and age_days > STALE_DAYS * 10:
            # Up to date with a remote whose newest commit is ancient => probably a frozen mirror.
            rep.add(
                "WARN",
                f"{module}: up to date, but the remote itself looks FROZEN",
                detail
                + "\nAn abandoned mirror reports 'Already up to date' forever. Verify the remote URL.",
                "confirm the module has not migrated hosts",
            )
        else:
            rep.add("PASS", f"{module} current ({detail})")


def check_nested_submodules(root: Path, rep: Report):
    """Verify nested submodules match the gitlink their parent actually builds against.

    `broker/settings.gradle` wires `:common`/`:common4j` to `broker/common` — a SEPARATE checkout from
    the top-level `common`. In a real run that nested checkout was parked on an unrelated branch and
    lacked the security controls entirely, which sent an adversarial reviewer down a false path and
    capped confidence until it was manually resolved. The gitlink is the source of truth.
    """
    for parent, nested in NESTED_SUBMODULES:
        pdir = root / parent
        ndir = root / parent / nested
        if not (pdir / ".git").exists() or not ndir.exists():
            continue
        rc, out, _ = run(["git", "-C", str(pdir), "ls-tree", "HEAD", nested])
        if rc != 0 or not out:
            continue
        parts = out.split()
        pinned = parts[2] if len(parts) >= 3 else ""
        rc, head, _ = run(["git", "-C", str(ndir), "rev-parse", "HEAD"])
        if not pinned or not head:
            continue
        if head.strip() != pinned.strip():
            rep.add(
                "FAIL",
                f"{parent}/{nested} does not match the gitlink {parent} builds against",
                f"pinned={pinned[:9]} checked_out={head.strip()[:9]}\n"
                f"'{parent}/settings.gradle' builds against this nested checkout, so analysing it gives\n"
                f"conclusions about code that never ships.",
                f'git -C "{pdir}" submodule update --init --recursive {nested}',
            )
        else:
            rep.add("PASS", f"{parent}/{nested} matches its gitlink ({pinned[:9]})")


def _default_branch(mod: Path) -> str:
    """Resolve the module's default branch from origin/HEAD, falling back to dev/main/master."""
    rc, out, _ = run(["git", "-C", str(mod), "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"])
    if rc == 0 and out:
        return out.rsplit("/", 1)[-1]
    for cand in ("dev", "main", "master"):
        rc, _, _ = run(["git", "-C", str(mod), "rev-parse", "--verify", f"origin/{cand}"])
        if rc == 0:
            return cand
    return ""


def check_ests(ests: Path | None, rep: Report):
    if ests is None or not ests.exists():
        rep.add(
            "FAIL",
            "identity-service (ESTS) source NOT available",
            "Findings that turn on what the token service validates (grant handling, caller/app-id\n"
            "checks, redirect handling) cannot be resolved without it. Without this the verdict stalls\n"
            "at 'unverifiable server-side boundary' — or gets guessed, which is worse.",
            "Clone the ESTS repo locally and re-run with --ests <path>\n"
            "(ask the on-call lead for the clone URL / access package if you do not have it).",
        )
        return
    rc, out, _ = run(["git", "-C", str(ests), "rev-parse", "--git-dir"])
    if rc != 0:
        rep.add("FAIL", f"ESTS path is not a git repo: {ests}")
        return
    run(["git", "-C", str(ests), "fetch", "origin", "--prune"])
    rc, branch, _ = run(["git", "-C", str(ests), "rev-parse", "--abbrev-ref", "HEAD"])
    rc, behind, _ = run(
        ["git", "-C", str(ests), "rev-list", "--count", f"HEAD..origin/{branch}"]
    )
    behind_n = int(behind) if behind.isdigit() else -1
    if behind_n > ESTS_MAX_BEHIND:
        rep.add(
            "FAIL",
            f"ESTS behind origin/{branch} by {behind_n}",
            f"More than {ESTS_MAX_BEHIND} commits behind — token-service answers may be out of date.",
            f'git -C "{ests}" pull --ff-only',
        )
    elif behind_n > 0:
        # Normal churn on a monorepo. Report it, but do not block the run.
        rep.add(
            "PASS",
            f"ESTS present and current enough ({ests}, branch={branch}, behind={behind_n})",
            f"Within the {ESTS_MAX_BEHIND}-commit tolerance for this monorepo's normal churn.",
        )
    else:
        rep.add("PASS", f"ESTS present and current ({ests}, branch={branch})")


def check_app_freshness(root: Path, rep: Report, *, fetch=True):
    """The Authenticator app checkout is only verified as 'populated' elsewhere — but MSRC cases are
    filed against the APP, and its gradle.properties is what pins the shipping broker/common versions.
    A stale app checkout silently answers the release-exposure question wrong."""
    app = root / "authenticator" / "PhoneFactor"
    if not app.exists():
        return
    # The git repo root is the parent (`authenticator/`), not PhoneFactor itself — resolve it rather
    # than assuming, or this check silently no-ops.
    rc, top, _ = run(["git", "-C", str(app), "rev-parse", "--show-toplevel"])
    if rc != 0 or not top:
        return
    app = Path(top.strip())
    if fetch:
        run(["git", "-C", str(app), "fetch", "origin", "--prune"])
    rc, branch, _ = run(["git", "-C", str(app), "rev-parse", "--abbrev-ref", "HEAD"])
    if rc != 0 or not branch:
        return
    rc, behind, _ = run(
        ["git", "-C", str(app), "rev-list", "--count", f"HEAD..origin/{branch}"]
    )
    behind_n = int(behind) if behind.isdigit() else -1
    if behind_n > 0:
        rep.add(
            "FAIL",
            f"authenticator app is BEHIND origin/{branch} by {behind_n} commit(s)",
            f"branch={branch} behind={behind_n}\n"
            "The app pins the shipping broker/common versions - a stale checkout answers the\n"
            "'was a shipped release vulnerable?' question incorrectly.",
            f'git -C "{app}" pull --ff-only',
        )
    else:
        rep.add("PASS", f"authenticator app current (branch={branch})")


def check_workspace(rep: Report):
    ws = os.environ.get("VULN_TRIAGE_WORKSPACE") or str(Path.home() / "vuln-triage-workspace")
    try:
        Path(ws).mkdir(parents=True, exist_ok=True)
        rep.add("PASS", f"private workspace writable: {ws}")
    except Exception as exc:
        rep.add("FAIL", f"workspace not writable: {ws}", str(exc))


def describe_main_checkout(root, rep, *, stream):
    title = f"Module source is being read from the main checkout: {root}"
    print(title, file=stream, flush=True)
    evidence = []
    for module in dict.fromkeys(module for module, _ in REQUIRED_SUBMODULES):
        checkout = root / module
        branch_rc, branch, _ = run(["git", "-C", str(checkout), "rev-parse", "--abbrev-ref", "HEAD"])
        head_rc, head, _ = run(["git", "-C", str(checkout), "rev-parse", "HEAD"])
        if branch_rc or head_rc:
            rep.add("FAIL", f"could not identify module checkout: {checkout}")
            continue
        detail = f"{checkout} | branch={branch if branch != 'HEAD' else '(detached)'} | commit={head}"
        print(f"  {detail}", file=stream, flush=True)
        evidence.append(detail)
    rep.add("WARN", title, "\n".join(evidence) + "\nFreshness uses cached refs; preflight does not fetch here.")


def main():
    ap = argparse.ArgumentParser(description="Preflight gate for vuln-triage-reporter.")
    ap.add_argument(
        "--root",
        help="android-complete checkout (default: $VULN_TRIAGE_SOURCE_ROOT, else found from the working "
        "directory or a worktree's main checkout, else C:\\src\\android-complete)",
    )
    ap.add_argument(
        "--ests",
        default=os.environ.get("ESTS_ROOT", r"C:\src\ESTS-Main"),
        help="Path to the identity-service (ESTS) checkout.",
    )
    ap.add_argument("--skip-fetch", action="store_true", help="Skip network freshness checks.")
    ap.add_argument("--fix-remotes", action="store_true", help="Print repair commands for drift.")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    root, how = resolve_root(args.root)
    ests = Path(args.ests) if args.ests else None
    rep = Report()

    if not root.exists():
        print(f"FAIL: android-complete not found at {root} ({how}).\n"
              "Pass --root <your android-complete checkout> or set VULN_TRIAGE_SOURCE_ROOT.")
        return 1
    rep.add("PASS", f"source root: {root} ({how})")
    main_fallback = how.startswith("found automatically: main checkout")
    if main_fallback:
        describe_main_checkout(root, rep, stream=sys.stderr if args.json else sys.stdout)

    check_worktree(root, rep)
    check_submodules(root, rep)
    if not rep.failed:
        check_remotes(root, rep, args.fix_remotes)
        check_nested_submodules(root, rep)
        if not rep.failed and not args.skip_fetch:
            check_freshness(root, rep, fetch=not main_fallback)
            check_app_freshness(root, rep, fetch=not main_fallback)
    check_ests(ests, rep)
    check_workspace(rep)

    if args.json:
        print(json.dumps(rep.items, indent=2))
    else:
        print("\nPreflight - vuln-triage-reporter\n" + "=" * 60)
        rep.render()
        print("=" * 60)
        if rep.failed:
            print(
                f"\nFAIL: {len(rep.failed)} blocking item(s).\n"
                "DO NOT begin the investigation. A partial or stale environment produces\n"
                "confidently wrong verdicts - that is the failure this gate exists to prevent.\n"
                "Report the failures to the user with the fix commands above."
            )
        else:
            print("\nPASS: environment is complete and current. Safe to begin.")

    return 1 if rep.failed else 0


if __name__ == "__main__":
    sys.exit(main())
