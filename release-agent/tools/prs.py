"""Cross-host pull-request + git helpers for the Phase-4 `integ_prs` step.

Two hosting worlds, one façade:
  * GitHub.com and GitHub Enterprise (msft.ghe.com) are driven by the `gh` CLI
    (interactive auth already established on this machine — NO saved tokens).
  * Azure DevOps (msazure/One — the authenticator repo) uses `az repos`.

The release repos (common, msal, broker, authenticator) are checked out on disk
under the android-complete root, so BRANCH-level reads/edits use plain git against
those clones, while PR-level operations (list / create / label) go through gh / az.

Everything is best-effort and returns typed tuples (never raises into the engine):
  * branch/PR reads return (ok, value, detail)
  * writes return (ok, detail)

READ helpers are always safe. WRITE helpers (create PR, push RI) are only ever
called by the `create-integration-prs` command when NOT in dry-run — this module
does not decide dry-run, the caller does.
"""
from __future__ import annotations

import json
import locale
import os
import shutil
import subprocess
import tempfile
import re
from pathlib import Path
from urllib.parse import quote

# android-complete root = <root>/release-agent/tools/prs.py -> parents[2]
REPO_ROOT = Path(__file__).resolve().parents[2]

_WIN_CLI_FALLBACKS = {
    "az": r"C:\Program Files\Microsoft SDKs\Azure\CLI2\wbin\az.cmd",
    "gh": r"C:\Program Files\GitHub CLI\gh.exe",
    "git": r"C:\Program Files\Git\cmd\git.exe",
}


def _decode_output(data: bytes | str | None) -> str:
    if not data:
        return ""
    if isinstance(data, str):
        return data
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        # Windows az.cmd ignores PYTHONUTF8/PYTHONIOENCODING and emits the active ANSI
        # code page (e.g. cp1252 where em-dash '—' is 0x97).
        return data.decode(locale.getpreferredencoding(False) or "cp1252", errors="replace")


def _run(args, cwd=None, timeout=120):
    """Run a command; return (returncode, stdout, stderr). Never raises."""
    try:
        cmd = list(args)
        if cmd and isinstance(cmd[0], str) and not Path(cmd[0]).is_absolute():
            resolved = shutil.which(cmd[0])
            if resolved and resolved.lower().endswith((".cmd", ".bat")):
                cmd[0] = resolved
            elif not resolved and os.name == "nt" and not os.environ.get("PYTEST_CURRENT_TEST"):
                fallback = _WIN_CLI_FALLBACKS.get(cmd[0].lower())
                if fallback and os.path.isfile(fallback):
                    cmd[0] = fallback
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, timeout=timeout)
        return p.returncode, _decode_output(p.stdout), _decode_output(p.stderr)
    except Exception as e:  # noqa: BLE001 — surface as a failed command, not a crash
        return 1, "", f"{type(e).__name__}: {e}"


def repo_dir(dir_name: str) -> Path:
    return REPO_ROOT / dir_name


# Read-only git queries run with the commit-graph disabled: some of the on-disk
# clones have a corrupt commit-graph cache, which breaks merge-tree/rev-list even
# though the underlying objects are fine. -c core.commitGraph=false sidesteps it
# without mutating the user's repo.
_GITC = ["git", "-c", "core.commitGraph=false"]


# --------------------------------------------------------------------------- git
def _resolve_repo_and_remote(dir_name: str):
    from tools import git_review as G
    candidate = repo_dir(dir_name)
    root = G.ensure_repository(candidate)
    remote = G.remote_url(root)
    return root, remote


def _resolve_branch_tip(root, remote: str, name: str) -> tuple[str, bool]:
    from tools import git_review as G
    try:
        return G.remote_tip(root, remote, name), True
    except ValueError:
        local_oid = G._git(root, "rev-parse", f"refs/remotes/origin/{G.branch(name)}").decode().strip()
        return G.object_id(local_oid), False


def remote_branch_exists(dir_name: str, branch: str, timeout=60):
    """(ok, exists, detail) — is `branch` present on origin?"""
    from tools import git_review as G
    try:
        root, remote = _resolve_repo_and_remote(dir_name)
        with G.transport_environment(remote) as env:
            p = subprocess.run(
                ["git", "-c", "safe.bareRepository=all", "ls-remote", "--heads", remote, branch],
                cwd=str(root), env=env, capture_output=True, text=True,
                timeout=timeout, encoding="utf-8", errors="replace",
            )
        if p.returncode != 0:
            return (False, False, (p.stderr or "").strip() or "ls-remote failed")
        return (True, bool((p.stdout or "").strip()), "")
    except Exception as exc:  # noqa: BLE001
        return (False, False, str(exc))


def behind_count(dir_name: str, head: str, base: str, timeout=60):
    """(ok, n, detail) — number of commits on remote `base` NOT in remote `head`."""
    from tools import git_review as G
    try:
        root, remote = _resolve_repo_and_remote(dir_name)
        h_oid, h_rem = _resolve_branch_tip(root, remote, head)
        b_oid, b_rem = _resolve_branch_tip(root, remote, base)
        refs = tuple(r for r, is_rem in ((head, h_rem), (base, b_rem)) if is_rem)
        with G.scratch(root, remote=remote if refs else None, refs=refs, oids=(h_oid, b_oid)) as (work, env):
            out = G._git(work, "rev-list", "--count", f"{h_oid}..{b_oid}", env=env).decode().strip()
        return (True, int(out or "0"), "")
    except Exception as exc:  # noqa: BLE001
        return (False, None, str(exc))


def gradle_diff_files(dir_name: str, head: str, base: str, timeout=60):
    """(ok, files, detail) — build.gradle files that DIFFER between remote `base` and remote `head`."""
    from tools import git_review as G
    try:
        root, remote = _resolve_repo_and_remote(dir_name)
        h_oid, h_rem = _resolve_branch_tip(root, remote, head)
        b_oid, b_rem = _resolve_branch_tip(root, remote, base)
        refs = tuple(r for r, is_rem in ((head, h_rem), (base, b_rem)) if is_rem)
        with G.scratch(root, remote=remote if refs else None, refs=refs, oids=(h_oid, b_oid)) as (work, env):
            out = G._git(work, "diff", "--name-only", f"{b_oid}...{h_oid}", env=env).decode("utf-8", "replace")
        files = [ln.strip() for ln in out.splitlines()
                 if ln.strip().endswith("build.gradle") or ln.strip().endswith("build.gradle.kts")]
        return (True, files, "")
    except Exception as exc:  # noqa: BLE001
        return (False, None, str(exc))


def merge_conflict_preview(dir_name: str, head: str, base: str, timeout=90):
    """(ok, conflicts, detail) — list of unresolved human-review paths when merging remote `base`
    into remote `head`, accounting for automatic Gradle/submodule dynamic reverts and changelog merges."""
    from tools import git_review as G
    try:
        root, remote = _resolve_repo_and_remote(dir_name)
        h_oid, h_rem = _resolve_branch_tip(root, remote, head)
        b_oid, b_rem = _resolve_branch_tip(root, remote, base)
        try:
            G.plan_ri(
                root, h_oid, b_oid, base,
                remote=remote if (h_rem or b_rem) else None,
                head_ref=head if h_rem else None,
                base_ref=base if b_rem else None,
            )
            return (True, [], "")
        except ValueError as exc:
            msg = str(exc)
            prefix = "Merge conflicts require human resolution:"
            if prefix in msg:
                tail = msg.split(prefix, 1)[1].strip()
                paths = [p.strip() for p in tail.split(",") if p.strip()]
                return (True, paths, "")
            return (False, None, msg)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        return (False, None, str(exc))


# ---------------------------------------------------------------------------- gh
def gh_find_open_pr(gh_repo: str, head: str, base: str, timeout=60):
    """(ok, pr|None, detail) — an OPEN PR with this head->base, or None. `pr` is
    {number, url, title}. `gh_repo` is the value passed to gh --repo (either
    'owner/repo' for github.com or 'host/owner/repo' for GHE)."""
    rc, out, e = _run(
        ["gh", "pr", "list", "--repo", gh_repo, "--head", head, "--base", base,
         "--state", "open", "--json", "number,url,title,body,labels"], timeout=timeout)
    if rc != 0:
        return (False, None, e.strip() or "gh pr list failed")
    try:
        arr = json.loads(out or "[]")
    except json.JSONDecodeError:
        return (False, None, f"unparseable gh output: {out!r}")
    if not isinstance(arr, list) or len(arr) > 1:
        return (False, None, "Ambiguous open PR lookup")
    if arr:
        arr[0]["labels"] = sorted(x["name"] for x in arr[0].get("labels", []))
    return (True, (arr[0] if arr else None), "")


def gh_pr_merge_state(gh_repo: str, head: str, base: str, number=None, timeout=60):
    """(ok, info|None, detail) — merge state for a GitHub/GHE PR (`number` or `head->base`).
    `info` is {number, url, title, state} where `state` is 'merged' | 'open' | 'closed'."""
    def _normalize(item):
        raw_state = str(item.get("state") or "").upper()
        merged = bool(item.get("mergedAt")) or raw_state == "MERGED"
        state = "merged" if merged else ("open" if raw_state == "OPEN" else "closed")
        return {
            "number": item.get("number"),
            "url": item.get("url"),
            "title": item.get("title"),
            "state": state,
        }

    if number is not None and str(number).isdigit():
        rc, out, e = _run(
            ["gh", "pr", "view", str(number), "--repo", gh_repo,
             "--json", "number,url,title,state,mergedAt"], timeout=timeout)
        if rc == 0 and out.strip():
            try:
                d = json.loads(out)
                if isinstance(d, dict) and d.get("number"):
                    return (True, _normalize(d), "")
            except json.JSONDecodeError:
                return (False, None, f"unparseable gh pr view output: {out!r}")
        # Fall back to head->base lookup if number wasn't found directly.

    rc, out, e = _run(
        ["gh", "pr", "list", "--repo", gh_repo, "--head", head, "--base", base,
         "--state", "all", "--limit", "10", "--json", "number,url,title,state,mergedAt"],
        timeout=timeout)
    if rc != 0:
        return (False, None, e.strip() or "gh pr list failed")
    try:
        arr = json.loads(out or "[]")
    except json.JSONDecodeError:
        return (False, None, f"unparseable gh output: {out!r}")
    if not isinstance(arr, list):
        return (False, None, "unexpected gh pr list payload")
    if not arr:
        return (True, None, "no PR found")
    normalized = [_normalize(x) for x in arr if isinstance(x, dict)]
    if not normalized:
        return (True, None, "no PR found")
    rank = {"merged": 0, "open": 1, "closed": 2}
    normalized.sort(key=lambda x: (rank.get(x["state"], 9), -(int(x["number"] or 0))))
    return (True, normalized[0], "")


def gh_create_pr(gh_repo: str, head: str, base: str, title: str, body: str,
                 labels=None, draft=False, timeout=120):
    """(ok, url, detail) — create a PR. WRITE — only call when not dry-run."""
    args = ["gh", "pr", "create", "--repo", gh_repo, "--head", head, "--base", base,
            "--title", title, "--body", body]
    for lb in (labels or []):
        args += ["--label", lb]
    if draft:
        args.append("--draft")
    rc, out, e = _run(args, timeout=timeout)
    if rc != 0:
        return (False, "", e.strip() or "gh pr create failed")
    return (True, out.strip().splitlines()[-1] if out.strip() else "", "")


def gh_ensure_labels(gh_repo: str, number, labels, timeout=60):
    """(ok, detail) — add labels to an existing PR (idempotent). WRITE."""
    if not labels:
        return (True, "no labels")
    args = ["gh", "pr", "edit", str(number), "--repo", gh_repo]
    for lb in labels:
        args += ["--add-label", lb]
    rc, _o, e = _run(args, timeout=timeout)
    return (rc == 0, e.strip() or "labels added")


def gh_release_exists(gh_repo: str, tag: str, timeout=60):
    """(ok, published, info, detail) — is a GitHub release published at `tag` in `gh_repo`?

    READ-ONLY (`gh release view`). `gh_repo` is the value passed to gh --repo ('owner/repo' for
    github.com or 'host/owner/repo' for GitHub Enterprise). `published` is True only for a real,
    non-draft release; a missing tag → (True, False, ...) so the caller can poll; a genuine error
    (auth/network) → (False, ...). `info` is {tag, name, url, draft} when found."""
    rc, out, e = _run(
        ["gh", "release", "view", tag, "--repo", gh_repo,
         "--json", "tagName,name,isDraft,url"], timeout=timeout)
    if rc != 0:
        msg = (e or out or "").strip()
        if "release not found" in msg.lower():
            return (True, False, None, "release not found")
        return (False, False, None, msg or "gh release view failed")
    try:
        d = json.loads(out or "{}")
    except json.JSONDecodeError:
        return (False, False, None, f"unparseable gh output: {out!r}")
    if (not isinstance(d, dict) or d.get("tagName") != tag
            or type(d.get("isDraft")) is not bool
            or not isinstance(d.get("url"), str) or not d["url"].strip()):
        return (False, False, None, "Malformed or mismatched GitHub release evidence")
    info = {"tag": d.get("tagName"), "name": d.get("name"), "url": d.get("url"),
            "draft": d["isDraft"]}
    return (True, not info["draft"], info, "draft release" if info["draft"] else "")


_CHANGE_LEVEL_RE = re.compile(r"^\s*\[(PATCH|MINOR|MAJOR)\]\s*(.*?)\s*$", re.IGNORECASE)
_PR_SUFFIX_RE = re.compile(r"\s*\(#(\d+)\)\.?\s*$")


def _gh_repo_parts(gh_repo: str):
    """(hostname|None, 'owner/repo') from a gh_repo that is either 'owner/repo' (github.com)
    or 'host/owner/repo' (GitHub Enterprise, e.g. 'msft.ghe.com/security/ad-accounts-for-android')."""
    parts = [p for p in str(gh_repo or "").split("/") if p]
    if len(parts) >= 3 and "." in parts[0]:
        return (parts[0], "/".join(parts[1:3]))
    return (None, "/".join(parts[:2]))


def _current_version_block(text: str, version: str) -> str:
    """The lines under this release's 'Version <version>' header in changes.txt, up to the next
    'Version <…>' header or 'vNext'. '' when the section isn't found."""
    out, capture = [], False
    ver_re = re.compile(rf"^Version\s+{re.escape(str(version))}\b")
    next_re = re.compile(r"^Version\s+\S")
    for ln in (text or "").splitlines():
        s = ln.strip()
        if not capture and ver_re.match(s):
            capture = True
            continue
        if capture and (next_re.match(s) or s == "vNext"):
            break
        if capture:
            out.append(ln)
    return "\n".join(out)


CHANGELOG_PATHS = {
    "common": "changelog.txt",
    "msal": "changelog",
    "broker": "changes.txt",
}


def repo_change_list(gh_repo: str, version: str, changelog_path: str = "changes.txt",
                     ref_candidates=None, timeout=60):
    """(ok, changes, detail) — release change list read from `changelog_path` on the library's
    release branch (`working/release/<version>` with `release/<version>` fallback).

    Works across `common` (`changelog.txt`), `msal` (`changelog`), and `broker` (`changes.txt`),
    each formatted with `Version <X.Y.Z>` + dashes + `- [PATCH|MINOR|MAJOR] text (#PR)` bullets.
    """
    if not (gh_repo and version and changelog_path):
        return (False, [], "missing gh_repo/version/changelog_path")
    host, ownerrepo = _gh_repo_parts(gh_repo)
    refs = ref_candidates or [f"working/release/{version}", f"release/{version}"]
    text, last_err = None, ""
    clean_path = str(changelog_path).lstrip("/")
    for ref in refs:
        args = ["gh", "api", f"repos/{ownerrepo}/contents/{clean_path}?ref={ref}", "--jq", ".content"]
        if host:
            args += ["--hostname", host]
        rc, out, e = _run(args, timeout=timeout)
        if rc == 0 and (out or "").strip():
            import base64
            try:
                text = base64.b64decode(out).decode("utf-8", "replace")
                break
            except (ValueError, TypeError):
                last_err = f"could not decode {clean_path} content"
                continue
        last_err = (e or f"{clean_path} not found").strip()
    if text is None:
        return (False, [], f"{clean_path} not found on any of {refs} ({last_err})")

    block = _current_version_block(text, version)
    if not block.strip():
        return (True, [], f"no 'Version {version}' section in {clean_path}")
    # Split into bullets on lines beginning with '- '. A bullet may wrap across lines, so join
    # each entry's continuation lines back into one logical entry (collapse whitespace).
    entries, cur = [], None
    for ln in block.splitlines():
        if re.match(r"^\s*-\s+", ln):
            if cur is not None:
                entries.append(cur)
            cur = re.sub(r"^\s*-\s+", "", ln)
        elif cur is not None and ln.strip() and not re.match(r"^-{3,}$", ln.strip()):
            cur += " " + ln.strip()
    if cur is not None:
        entries.append(cur)

    changes = []
    for raw in entries:
        text_e = " ".join(raw.split())                     # collapse wrapped whitespace
        if not text_e:
            continue
        m = _PR_SUFFIX_RE.search(text_e)
        pr = int(m.group(1)) if m else None
        text_e = _PR_SUFFIX_RE.sub("", text_e).strip()
        lm = _CHANGE_LEVEL_RE.match(text_e)
        level = lm.group(1).upper() if lm else None
        if lm:
            text_e = lm.group(2).strip()
        changes.append({"level": level, "text": text_e, "pr": pr})
    return (True, changes, "")


def broker_change_list(gh_repo: str, version: str, ref_candidates=None, timeout=60):
    """(ok, changes, detail) — Broker release change list (`changes.txt`)."""
    return repo_change_list(
        gh_repo, version, changelog_path=CHANGELOG_PATHS["broker"],
        ref_candidates=ref_candidates, timeout=timeout,
    )


# ------------------------------------------------------------------- Azure DevOps (az)
def az_find_open_pr(org, project, repo, head, base, timeout=60):
    """(ok, pr|None, detail) — an ACTIVE ADO PR head->base, or None. `pr` is
    {number, url, title}. Branch names may be bare (e.g. 'release-integration/x') —
    az accepts them and normalizes to refs/heads/."""
    rc, out, e = _run(
        ["az", "repos", "pr", "list", "--org", org, "--project", project,
         "--repository", repo, "--source-branch", head, "--target-branch", base,
         "--status", "active", "--output", "json"], timeout=timeout)
    if rc != 0:
        return (False, None, e.strip() or "az repos pr list failed")
    try:
        arr = json.loads(out or "[]")
    except json.JSONDecodeError:
        return (False, None, f"unparseable az output: {out!r}")
    if not arr:
        return (True, None, "")
    if not isinstance(arr, list) or len(arr) > 1:
        return (False, None, "Ambiguous active PR lookup")
    p = arr[0]
    num = p.get("pullRequestId")
    body = p.get("description") or ""
    # Azure DevOps PR list API truncates `description` at 400 chars; fetch full PR via `show`.
    if num and len(body) >= 399:
        rc2, out2, _e2 = _run(
            ["az", "repos", "pr", "show", "--org", org, "--id", str(num), "--output", "json"],
            timeout=timeout,
        )
        if rc2 == 0 and out2:
            try:
                full = json.loads(out2)
                if isinstance(full, dict) and isinstance(full.get("description"), str):
                    body = full["description"]
            except json.JSONDecodeError:
                pass
    url = (f"{org.rstrip('/')}/{project}/_git/{repo}/pullrequest/{num}" if num else None)
    return (True, {"number": num, "url": url, "title": p.get("title"),
                   "body": body}, "")


def az_pr_merge_state(org, project, repo, head, base, number=None, timeout=60):
    """(ok, info|None, detail) — merge state for an ADO PR (`number` or `head->base`).
    `info` is {number, url, title, state} where `state` is 'merged' | 'open' | 'closed'."""
    def _normalize(p):
        num = p.get("pullRequestId")
        raw = str(p.get("status") or "").lower()
        state = "merged" if raw == "completed" else ("open" if raw == "active" else "closed")
        url = (f"{org.rstrip('/')}/{project}/_git/{repo}/pullrequest/{num}" if num else None)
        return {
            "number": num,
            "url": url,
            "title": p.get("title"),
            "state": state,
        }

    if number is not None and str(number).isdigit():
        rc, out, e = _run(
            ["az", "repos", "pr", "show", "--org", org, "--id", str(number), "--output", "json"],
            timeout=timeout)
        if rc == 0 and out.strip():
            try:
                d = json.loads(out)
                if isinstance(d, dict) and d.get("pullRequestId"):
                    return (True, _normalize(d), "")
            except json.JSONDecodeError:
                return (False, None, f"unparseable az repos pr show output: {out!r}")

    rc, out, e = _run(
        ["az", "repos", "pr", "list", "--org", org, "--project", project,
         "--repository", repo, "--source-branch", head, "--target-branch", base,
         "--status", "all", "--top", "10", "--output", "json"], timeout=timeout)
    if rc != 0:
        return (False, None, e.strip() or "az repos pr list failed")
    try:
        arr = json.loads(out or "[]")
    except json.JSONDecodeError:
        return (False, None, f"unparseable az output: {out!r}")
    if not isinstance(arr, list):
        return (False, None, "unexpected az repos pr list payload")
    if not arr:
        return (True, None, "no PR found")
    normalized = [_normalize(x) for x in arr if isinstance(x, dict)]
    if not normalized:
        return (True, None, "no PR found")
    rank = {"merged": 0, "open": 1, "closed": 2}
    normalized.sort(key=lambda x: (rank.get(x["state"], 9), -(int(x["number"] or 0))))
    return (True, normalized[0], "")


def provider_repository_urls(repository, timeout=60):
    """Resolve the reviewed hosting repository itself, not merely matching commit IDs."""
    if repository["tool"] == "gh":
        host, slug = _gh_repo_parts(repository["gh_repo"])
        args = ["gh", "api", f"repos/{slug}"]
        if host:
            args += ["--hostname", host]
        names = ("clone_url", "ssh_url")
    else:
        target = repository["ado"]
        args = ["az", "repos", "show", "--org", target["org"], "--project", target["project"],
                "--repository", target["repository"], "--output", "json"]
        names = ("remoteUrl", "sshUrl")
    rc, out, error = _run(args, timeout=timeout)
    if rc:
        raise ValueError(error.strip() or "Hosting repository identity lookup failed")
    try:
        value = json.loads(out)
    except (ValueError, TypeError) as exc:
        raise ValueError("Hosting repository identity was unreadable") from exc
    if not isinstance(value, dict):
        raise ValueError("Hosting repository identity was not an object")
    urls = [value[key] for key in names if isinstance(value.get(key), str) and value[key].strip()]
    if not urls:
        raise ValueError("Hosting repository did not provide a clone URI")
    return urls


def provider_branch_object_id(repository, name, timeout=60):
    """Read a tip from the exact reviewed hosting target, not local tracking refs."""
    from tools.git_review import object_id, branch
    branch(name)
    if repository["tool"] == "gh":
        host, slug = _gh_repo_parts(repository["gh_repo"])
        args = ["gh", "api", f"repos/{slug}/git/ref/heads/{quote(name, safe='')}",
                "--jq", ".object.sha"]
        if host:
            args += ["--hostname", host]
        rc, out, err = _run(args, timeout=timeout)
        if rc:
            raise ValueError(err.strip() or "Provider branch lookup failed")
        return object_id(out.strip())
    a = repository["ado"]
    rc, out, err = _run(
        ["az", "repos", "ref", "list", "--org", a["org"], "--project", a["project"],
         "--repository", a["repository"], "--filter", "heads/" + name, "--output", "json"],
        timeout=timeout)
    if rc:
        raise ValueError(err.strip() or "Provider branch lookup failed")
    found = [r["objectId"] for r in json.loads(out)
             if r.get("name") == "refs/heads/" + name]
    if len(found) != 1:
        raise ValueError("Missing or ambiguous provider branch: " + name)
    return object_id(found[0])


_ADO_RESOURCE_ID = "499b84ac-1321-427f-aa17-267ca6975798"


def az_create_pr(org, project, repo, head, base, title, body, work_items=None, timeout=120):
    """(ok, url, detail) — create an ADO PR via REST JSON body (avoids Windows cmd.exe
    newline truncation on multiline --description). WRITE — only call when not dry-run."""
    src_ref = head if str(head).startswith("refs/") else f"refs/heads/{head}"
    tgt_ref = base if str(base).startswith("refs/") else f"refs/heads/{base}"
    payload = {
        "sourceRefName": src_ref,
        "targetRefName": tgt_ref,
        "title": title,
        "description": body or "",
    }
    if work_items:
        wi_list = work_items if isinstance(work_items, (list, tuple)) else [work_items]
        payload["workItemRefs"] = [{"id": str(w)} for w in wi_list if str(w).strip()]
    uri = (
        f"{org.rstrip('/')}/{quote(str(project), safe='')}/_apis/git/repositories/"
        f"{quote(str(repo), safe='')}/pullrequests?api-version=7.1"
    )
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", encoding="utf-8", delete=False
        ) as tf:
            json.dump(payload, tf, ensure_ascii=False)
            tmp_path = tf.name
        args = [
            "az", "rest", "--method", "post",
            "--resource", _ADO_RESOURCE_ID,
            "--uri", uri,
            "--headers", "Content-Type=application/json; charset=utf-8",
            "--body", f"@{tmp_path}",
            "--output", "json",
        ]
        rc, out, e = _run(args, timeout=timeout)
    finally:
        if tmp_path:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
    if rc != 0:
        return (False, "", e.strip() or "az rest PR create failed")
    try:
        d = json.loads(out or "{}")
        num = d.get("pullRequestId")
        return (True, f"{org.rstrip('/')}/{project}/_git/{repo}/pullrequest/{num}", "")
    except json.JSONDecodeError:
        return (True, "", "created (unparseable response)")


# ---------------------------------------------------------------- PBI (Azure Boards)
def read_pr_result(target, identity, timeout=60):
    """Read a specific open/merged PR, including its original repository/branch identity."""
    if not str(identity).isascii() or not str(identity).isdigit() or int(identity) <= 0:
        return False, None, "Invalid PR ID"
    if target["tool"] == "gh":
        host, slug = _gh_repo_parts(target["gh_repo"])
        args = ["gh", "api", f"repos/{slug}/pulls/{identity}"]
        if host:
            args += ["--hostname", host]
    else:
        a = target["ado"]
        args = ["az", "repos", "pr", "show", "--org", a["org"],
                "--id", str(identity), "--output", "json"]
    rc, out, error = _run(args, timeout=timeout)
    if rc:
        return False, None, error.strip() or "PR result read failed"
    try:
        value = json.loads(out)
        if target["tool"] == "gh":
            valid = (str(value["number"]) == str(identity)
                     and value["head"]["ref"] == target["head"] and value["base"]["ref"] == target["base"]
                     and value["head"]["repo"]["full_name"].casefold() == slug.casefold()
                     and value["base"]["repo"]["full_name"].casefold() == slug.casefold()
                     and (value["state"] == "open" or value["state"] == "closed" and value["merged"] is True))
            result = {"number": value["number"], "url": value["html_url"], "title": value["title"],
                      "body": "" if value["body"] is None else value["body"],
                      "labels": [label["name"] for label in value["labels"]]}
        else:
            repository = value["repository"]
            project = repository["project"]
            valid = (str(value["pullRequestId"]) == str(identity)
                     and a["repository"].casefold() in (repository["id"].casefold(), repository["name"].casefold())
                     and a["project"].casefold() in (project["id"].casefold(), project["name"].casefold())
                     and value["sourceRefName"] == "refs/heads/" + target["head"]
                     and value["targetRefName"] == "refs/heads/" + target["base"]
                     and not value.get("forkSource") and value["status"] in ("active", "completed"))
            result = {"number": value["pullRequestId"], "title": value["title"],
                      "body": "" if value.get("description") is None else value["description"],
                      "url": f"{a['org'].rstrip('/')}/{a['project']}/_git/{a['repository']}/pullrequest/{identity}"}
        if (not valid or not all(isinstance(result[k], str) for k in ("url", "title", "body"))
                or "labels" in result and any(not isinstance(label, str) for label in result["labels"])):
            raise ValueError("PR identity/state/content does not match the original target")
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return False, None, f"Incomplete or mismatched PR result: {exc}"
    if target["tool"] == "ado":
        ok, work_items, detail = read_pr_work_items(a["org"], a["project"], identity, timeout)
        if not ok:
            return False, None, detail
        result["work_items"] = work_items
    return True, result, ""


def read_pbi(org, project, identity, timeout=60):
    """Exact-ID readback; never search by title to guess a lost create result."""
    if not str(identity).isdigit() or int(identity) <= 0:
        return False, None, "Invalid PBI ID"
    rc, out, error = _run(
        ["az", "boards", "work-item", "show", "--org", org, "--id", str(identity),
         "--output", "json"], timeout=timeout)
    if rc:
        return False, None, error.strip() or "PBI read failed"
    try:
        value = json.loads(out)
        fields = value["fields"]
        result = {"id": value["id"], "title": fields["System.Title"],
                  "type": fields["System.WorkItemType"], "project": fields["System.TeamProject"]}
        if str(result["id"]) != str(identity) or result["project"] != project:
            raise ValueError("PBI identity/project mismatch")
        return True, result, ""
    except (ValueError, KeyError, TypeError) as exc:
        return False, None, f"Incomplete PBI readback: {exc}"


def read_pr_work_items(org, project, identity, timeout=60):
    """Exact linked-ID readback for the create-with-work-items operation."""
    if not str(identity).isdigit() or int(identity) <= 0:
        return False, None, "Invalid PR ID"
    rc, out, error = _run(
        ["az", "repos", "pr", "work-item", "list", "--org", org, "--id", str(identity),
         "--output", "json"], timeout=timeout)
    if rc:
        return False, None, error.strip() or "PR work-item read failed"
    try:
        values = json.loads(out)
        if not isinstance(values, list):
            raise ValueError("Expected linked work-item list")
        ids = [str(value["id"]) for value in values]
        if any(not value.isdigit() or int(value) <= 0 for value in ids):
            raise ValueError("Invalid linked work-item ID")
        return True, sorted(set(ids)), ""
    except (ValueError, KeyError, TypeError) as exc:
        return False, None, f"Incomplete PR work-item readback: {exc}"


def create_pbi(org, project, title, area=None, iteration=None, timeout=90):
    """(ok, id, url, detail) — create one Product Backlog Item to link every PR to. WRITE."""
    args = ["az", "boards", "work-item", "create", "--org", org, "--project", project,
            "--type", "Product Backlog Item", "--title", title, "--output", "json"]
    if area:
        args += ["--area", area]
    if iteration:
        args += ["--iteration", iteration]
    rc, out, e = _run(args, timeout=timeout)
    if rc != 0:
        return (False, None, None, e.strip() or "az boards work-item create failed")
    try:
        d = json.loads(out or "{}")
        wid = d.get("id")
        url = ((d.get("_links") or {}).get("html") or {}).get("href")
        return (True, wid, url, "")
    except json.JSONDecodeError:
        return (False, None, None, f"unparseable az output: {out!r}")
