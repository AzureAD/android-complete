"""Isolated Git tree planning and execution: never checks out, mutates, or blocks on a user's working tree."""
from __future__ import annotations

import base64
from contextlib import contextmanager
from functools import lru_cache
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tempfile
import time
import uuid
from urllib.parse import unquote, urlsplit


_REPO_ROOT = Path(__file__).resolve().parents[2]
_ADO_TOKEN_CACHE: dict[str, object] = {"token": None, "expires_at": 0.0}


def object_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value):
        raise ValueError("Missing or invalid Git object ID")
    return value


@lru_cache(maxsize=256)
def _check_branch_ref_format(value: str) -> bool:
    result = subprocess.run(["git", "check-ref-format", "refs/heads/" + value],
                            capture_output=True, env=_environment())
    return result.returncode == 0


def branch(value):
    if not isinstance(value, str) or not value or value.startswith("-"):
        raise ValueError("Invalid Git branch")
    if not _check_branch_ref_format(value):
        raise ValueError("Invalid Git branch: " + value)
    return value


def _environment(*, isolated=True):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    if isolated:
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    return env


def _ado_bearer_token() -> str | None:
    now = time.monotonic()
    cached = _ADO_TOKEN_CACHE.get("token")
    if isinstance(cached, str) and cached and now < float(_ADO_TOKEN_CACHE.get("expires_at") or 0.0):
        return cached
    from tools import oneauth as OA
    tok = OA._token()
    if tok:
        _ADO_TOKEN_CACHE["token"] = tok
        _ADO_TOKEN_CACHE["expires_at"] = now + 300.0
    return tok


@contextmanager
def transport_environment(remote: str | None, *, extra: dict[str, str] | None = None):
    """Yield an environment dict for Git HTTP operations using a short-lived `0600` include file
    so bearer tokens are never exposed in the child process environment block (`GIT_CONFIG_VALUE_0`)."""
    env = _environment(isolated=False)
    if extra:
        env.update(extra)
    tmp_cfg_path: str | None = None
    if isinstance(remote, str) and remote:
        try:
            ident = remote_identity(remote)
        except ValueError:
            ident = ("unknown",)
        if ident[0] == "ado":
            parts = urlsplit(remote)
            tok = _ado_bearer_token()
            if tok and parts.scheme == "https" and parts.hostname:
                fd, tmp_cfg_path = tempfile.mkstemp(prefix=".git-auth-", suffix=".cfg", text=True)
                try:
                    os.chmod(tmp_cfg_path, 0o600)
                except OSError:
                    pass
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(f'[http "{parts.scheme}://{parts.hostname}/"]\n')
                    fh.write(f"\textraheader = AUTHORIZATION: bearer {tok}\n")
                env["GIT_CONFIG_COUNT"] = "1"
                env["GIT_CONFIG_KEY_0"] = "include.path"
                env["GIT_CONFIG_VALUE_0"] = tmp_cfg_path.replace("\\", "/")
    try:
        yield env
    finally:
        if tmp_cfg_path:
            try:
                os.unlink(tmp_cfg_path)
            except OSError:
                pass


def _git(root, *args, env=None, data=None):
    result = subprocess.run(
        ["git", "-c", "safe.bareRepository=all", "-c", "core.commitGraph=false",
         "-c", "core.longpaths=true", "-c", "core.hooksPath=",
         "-c", "gc.auto=0", *args],
        cwd=str(root), env=env or _environment(), input=data, capture_output=True,
        timeout=240)
    if result.returncode:
        raise ValueError(f"Git {args[0]} failed: " +
                         result.stderr.decode("utf-8", "replace").strip())
    return result.stdout


def _cache_parent(root: Path) -> Path:
    resolved = root.resolve()
    try:
        in_workspace = resolved.is_relative_to(_REPO_ROOT)
    except ValueError:
        in_workspace = False
    parent = (_REPO_ROOT / ".release-runs" / "_git-cache") if in_workspace else resolved.parent
    parent.mkdir(parents=True, exist_ok=True)
    return parent


def ensure_repository(root, *, remote: str | None = None) -> Path:
    """Resolve an existing local checkout/bare repo, or bootstrap a managed bare cache when absent."""
    candidate = Path(root).resolve()
    if candidate.is_dir():
        try:
            lines = _git(candidate, "rev-parse", "--is-bare-repository", "--show-toplevel").decode().splitlines()
            if len(lines) >= 2 and lines[0].strip() == "false":
                if Path(lines[1].strip()).resolve() != candidate:
                    raise ValueError("Repository directory must be its own checkout root")
                return candidate
        except ValueError:
            is_bare = _git(candidate, "rev-parse", "--is-bare-repository").decode().strip() == "true"
            if not is_bare:
                raise
        return candidate
    if not remote:
        raise ValueError(f"Repository directory does not exist and no remote URI was provided: {candidate}")
    remote_identity(remote)
    parent = _cache_parent(candidate)
    digest = hashlib.sha256(f"{candidate}:{remote}".encode("utf-8")).hexdigest()[:12]
    safe_name = re.sub(r"[^a-z0-9._-]+", "-", candidate.name.lower()).strip("-") or "repo"
    managed = parent / f"managed-{safe_name}-{digest}.git"
    if not (managed / "HEAD").is_file():
        managed.mkdir(parents=True, exist_ok=True)
        _git(managed, "init", "--quiet", "--bare", "--template=")
        _git(managed, "remote", "add", "origin", remote)
    else:
        cur = _git(managed, "remote", "get-url", "origin", env=_environment(isolated=False)).decode().strip()
        if cur != remote:
            _git(managed, "remote", "set-url", "origin", remote)
    return managed


def clean_repository(root, *, scratch_dir=None):
    """Validate repository boundary without blocking on developer working-tree edits."""
    resolved = ensure_repository(root)
    if scratch_dir is not None:
        scratch_path = Path(scratch_dir).resolve()
        if not re.fullmatch(r"\.write-review-[0-9a-f]{32}", scratch_path.name):
            raise ValueError("Invalid isolated Git scratch directory")
    return resolved


def remote_identity(remote):
    """Normalize ADO's public collection aliases, never credentials or arbitrary userinfo."""
    if not isinstance(remote, str) or not remote or remote.startswith("-") or any(ord(c) < 32 for c in remote):
        raise ValueError("Invalid repository remote URI")
    parts = urlsplit(remote)
    if parts.scheme in ("http", "https"):
        if (parts.scheme != "https" or not parts.hostname or parts.password is not None
                or parts.query or parts.fragment):
            raise ValueError("Unsupported repository remote URI")
        host = parts.hostname.casefold()
        path = unquote(parts.path).strip("/")
        if any(ord(c) < 32 for c in path):
            raise ValueError("Invalid repository remote path")
        if host == "dev.azure.com":
            org, separator, path = path.partition("/")
            if not separator or not org:
                raise ValueError("Invalid Azure DevOps repository remote")
        elif host.endswith(".visualstudio.com"):
            org = host[:-len(".visualstudio.com")]
            if path.lower().startswith("defaultcollection/"):
                path = path[len("defaultcollection/"):]
        else:
            if parts.username is not None:
                raise ValueError("Repository credentials must not enter a review")
            return ("https", host, parts.port or 443, path)
        if not org or (parts.username is not None and unquote(parts.username).casefold() != org.casefold()):
            raise ValueError("Repository credentials must not enter a review")
        return ("ado", org.casefold(), parts.port or 443, path.casefold())
    return ("literal", remote)


def remote_url(root):
    env = _environment(isolated=False)
    lines = _git(root, "remote", "-v", env=env).decode().splitlines()
    fetch_urls: list[str] = []
    push_urls: list[str] = []
    for line in lines:
        if not line.startswith("origin\t"):
            continue
        rest = line[len("origin\t"):]
        if rest.endswith(" (fetch)"):
            fetch_urls.append(rest[:-len(" (fetch)")])
        elif rest.endswith(" (push)"):
            push_urls.append(rest[:-len(" (push)")])
    if len(fetch_urls) != 1 or not fetch_urls[0] or push_urls != fetch_urls:
        raise ValueError("Origin must have one matching fetch/push URL")
    url = fetch_urls[0]
    remote_identity(url)
    return url


def remote_tip(root, remote, name):
    ref = "refs/heads/" + branch(name)
    with transport_environment(remote) as t_env:
        out = _git(root, "ls-remote", "--exit-code", "--refs", remote, ref, env=t_env).decode().splitlines()
    if len(out) != 1 or out[0].split()[1] != ref:
        raise ValueError(f"Missing or ambiguous remote branch: {name}")
    return object_id(out[0].split()[0])


def _objects_ready(work: Path, oids: tuple[str, ...], env: dict[str, str], *, shallow_source: bool) -> bool:
    try:
        for oid in oids:
            _git(work, "cat-file", "-e", oid + "^{commit}", env=env)
        if len(oids) >= 2:
            _git(work, "rev-list", "--count", f"{oids[0]}..{oids[1]}", env=env)
            if shallow_source:
                _git(work, "merge-base", oids[0], oids[1], env=env)
        return True
    except ValueError:
        return False


def _resolve_author(root: Path, fallback_email: str | None = None) -> tuple[str, str]:
    cfg_env = _environment(isolated=False)
    name = ""
    email = ""
    try:
        out = _git(root, "config", "--get-regexp", r"^user\.(name|email)$", env=cfg_env).decode()
        for line in out.splitlines():
            k, _, v = line.partition(" ")
            if k == "user.name":
                name = v.strip()
            elif k == "user.email":
                email = v.strip()
    except ValueError:
        pass
    if not name:
        name = "Release Orchestrator"
    if not email:
        email = (fallback_email or "").strip() or "release-agent@microsoft.com"
    if any(ord(c) < 32 or c in "\r\n<>" for c in name + email):
        raise ValueError("Configure a valid local Git author before review")
    return name, email


@contextmanager
def scratch(root, *, remote: str | None = None, refs: tuple[str, ...] = (), oids: tuple[str, ...] = ()):
    """Isolated bare object database/index outside the working tree; auto-fetches missing remote deltas."""
    root = Path(root).resolve()
    parent = _cache_parent(root)
    path = parent / (".write-review-" + uuid.uuid4().hex)
    path.mkdir()
    try:
        meta = _git(
            root, "rev-parse", "--show-object-format", "--is-shallow-repository", "--git-path", "objects"
        ).decode().splitlines()
        fmt = meta[0].strip()
        shallow = meta[1].strip() == "true"
        objects = meta[2].strip()
        _git(path, "init", "--quiet", "--bare", "--template=", "--object-format=" + fmt)
        root_objects = str((root / objects).resolve())

        digest = hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:12]
        safe_name = re.sub(r"[^a-z0-9._-]+", "-", root.name.lower()).strip("-") or "repo"
        cache_dir = parent / f".obj-cache-{safe_name}-{digest}.git"
        cache_objects = str((cache_dir / "objects").resolve())

        alternates = [root_objects]
        if (cache_dir / "objects").is_dir():
            alternates.insert(0, cache_objects)

        env = _environment()
        env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = os.pathsep.join(dict.fromkeys(alternates))
        env["GIT_INDEX_FILE"] = str(path / "review-index")

        clean_oids = tuple(dict.fromkeys(object_id(o) for o in oids if o))
        if clean_oids and not _objects_ready(path, clean_oids, env, shallow_source=shallow):
            eff_remote = remote or remote_url(root)
            if not (cache_dir / "HEAD").is_file():
                cache_dir.mkdir(parents=True, exist_ok=True)
                _git(cache_dir, "init", "--quiet", "--bare", "--template=", "--object-format=" + fmt)
            clean_refs = [branch(r) for r in dict.fromkeys(r for r in refs if r)]
            refspecs = [f"+refs/heads/{r}:refs/remotes/cached/{r}" for r in clean_refs]
            if not refspecs:
                refspecs = list(clean_oids)
            fetch_args = ["fetch", "--quiet", "--no-tags", "--no-write-fetch-head"]
            if shallow:
                fetch_args.append("--deepen=500")
            with transport_environment(
                eff_remote,
                extra={"GIT_ALTERNATE_OBJECT_DIRECTORIES": root_objects},
            ) as fetch_env:
                _git(cache_dir, *fetch_args, eff_remote, *refspecs, env=fetch_env)
            if cache_objects not in alternates:
                alternates.insert(0, cache_objects)
                env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = os.pathsep.join(dict.fromkeys(alternates))
            if not _objects_ready(path, clean_oids, env, shallow_source=False):
                raise ValueError(
                    "Complete Git objects could not be resolved even after isolated remote fetch "
                    f"for {', '.join(o[:12] for o in clean_oids)}"
                )
        yield path, env
    finally:
        def remove_readonly(function, filename, error):
            if not isinstance(error[1], PermissionError):
                raise error[1]
            os.chmod(filename, stat.S_IWRITE | stat.S_IREAD)
            function(filename)
        shutil.rmtree(path, onerror=remove_readonly)


def _path(value):
    p = PurePosixPath(value)
    if (p.is_absolute() or any(x in ("", ".", "..") for x in value.split("/"))
            or "\\" in value or ":" in value
            or any(ord(c) < 32 for c in value) or ".git" in (x.lower() for x in p.parts)):
        raise ValueError("Unsupported Git path: " + repr(value))
    return value


def _tree(root, tree, env):
    out = {}
    for record in _git(root, "ls-tree", "-rz", tree, env=env).split(b"\0"):
        if not record:
            continue
        info, path = record.split(b"\t", 1)
        mode, kind, oid = info.decode().split()
        out[_path(path.decode("utf-8"))] = (mode, kind, object_id(oid))
    return out


def _file(root, entry, env):
    if entry is None:
        return None
    mode, kind, oid = entry
    if kind == "commit" and mode == "160000":
        return {"mode": mode, "kind": "commit", "object_id": oid, "base64": None, "text": None}
    if kind != "blob" or mode not in ("100644", "100755"):
        raise ValueError("Symlink/submodule/non-regular changed files require human review")
    data = _git(root, "cat-file", "blob", oid, env=env)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = None
    return {"mode": mode, "object_id": oid, "base64": base64.b64encode(data).decode(),
            "text": text}


def _files_batch(root, entries: list[tuple[str, str, str] | None], env) -> list[dict | None]:
    """Read many tree entries in ONE `git cat-file --batch` process (instead of N `git.exe` spawns)."""
    needed_oids: list[str] = []
    seen_oids: set[str] = set()
    for entry in entries:
        if entry is None:
            continue
        mode, kind, oid = entry
        if kind == "commit" and mode == "160000":
            continue
        if kind != "blob" or mode not in ("100644", "100755"):
            raise ValueError("Symlink/submodule/non-regular changed files require human review")
        if oid not in seen_oids:
            seen_oids.add(oid)
            needed_oids.append(oid)

    blobs: dict[str, bytes] = {}
    if needed_oids:
        stdin_data = ("\n".join(needed_oids) + "\n").encode("ascii")
        raw = _git(root, "cat-file", "--batch", env=env, data=stdin_data)
        pos = 0
        total = len(raw)
        for expected_oid in needed_oids:
            nl = raw.find(b"\n", pos)
            if nl == -1:
                raise ValueError(f"Truncated git cat-file --batch header for {expected_oid}")
            header = raw[pos:nl].decode("ascii")
            pos = nl + 1
            parts = header.split()
            if len(parts) != 3 or parts[1] != "blob":
                raise ValueError(f"Unexpected git cat-file --batch entry: {header}")
            size = int(parts[2])
            if pos + size > total:
                raise ValueError(f"Truncated git cat-file --batch body for {expected_oid}")
            blobs[parts[0]] = raw[pos:pos + size]
            pos += size
            if pos < total and raw[pos:pos + 1] == b"\n":
                pos += 1

    out: list[dict | None] = []
    for entry in entries:
        if entry is None:
            out.append(None)
            continue
        mode, kind, oid = entry
        if kind == "commit" and mode == "160000":
            out.append({"mode": mode, "kind": "commit", "object_id": oid, "base64": None, "text": None})
            continue
        data = blobs[oid]
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            text = None
        out.append({"mode": mode, "object_id": oid, "base64": base64.b64encode(data).decode(),
                    "text": text})
    return out


def _build_edits_batch(root, old_tree: dict, final_tree: dict, env) -> dict[str, dict]:
    changed = [p for p in sorted(set(old_tree) | set(final_tree)) if old_tree.get(p) != final_tree.get(p)]
    if not changed:
        return {}
    entries: list[tuple[str, str, str] | None] = []
    for p in changed:
        entries.append(old_tree.get(p))
        entries.append(final_tree.get(p))
    materialized = _files_batch(root, entries, env)
    return {
        p: {"before": materialized[i * 2], "after": materialized[i * 2 + 1]}
        for i, p in enumerate(changed)
    }


def _existing_oids_batch(root, oids: list[str], env) -> set[str]:
    if not oids:
        return set()
    unique = list(dict.fromkeys(oids))
    raw = _git(root, "cat-file", "--batch-check", env=env,
               data=("\n".join(unique) + "\n").encode("ascii"))
    present: set[str] = set()
    for line in raw.decode("ascii").splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[1] == "blob":
            present.add(parts[0])
    return present


def _remove_from_index(root, path, env, oid_length):
    _git(root, "update-index", "-z", "--index-info", env=env,
         data=("0 " + "0" * oid_length + "\t" + path + "\0").encode("utf-8"))


def _batch_remove_from_index(root, paths: list[str], env, oid_length: int):
    if not paths:
        return
    zeros = "0" * oid_length
    payload = "".join(f"0 {zeros}\t{p}\0" for p in paths).encode("utf-8")
    _git(root, "update-index", "-z", "--index-info", env=env, data=payload)


def _batch_add_to_index(root, items: list[tuple[str, str, str]], env):
    if not items:
        return
    payload = "".join(f"{mode} {oid}\t{path}\0" for mode, oid, path in items).encode("utf-8")
    _git(root, "update-index", "-z", "--index-info", env=env, data=payload)


_VNEXT_SPLIT_RE = re.compile(r"(?m)^vNext\n(-{3,})\n")
_VERSION_HDR_RE = re.compile(r"(?m)^Version\s+[^\n]+\n-{3,}\n")
_RELEASE_CHANGELOG_NAMES = frozenset({"changelog.txt", "changelog", "changes.txt"})


def _parse_logical_bullets(section_body: str) -> list[str]:
    bullets: list[str] = []
    cur: list[str] | None = None
    for raw_ln in section_body.splitlines():
        if re.match(r"^\s*-\s+", raw_ln):
            if cur is not None:
                bullets.append("\n".join(cur))
            cur = [raw_ln.rstrip()]
        elif cur is not None and raw_ln.strip():
            cur.append(raw_ln.rstrip())
    if cur is not None:
        bullets.append("\n".join(cur))
    return bullets


def _resolve_release_changelog(head_text: str | None, base_text: str | None) -> str | None:
    """Deterministically combine `dev`'s post-cut `vNext` bullets with `release-integration`'s new `Version <ver>` block."""
    if not isinstance(head_text, str) or not isinstance(base_text, str):
        return None
    use_crlf = "\r\n" in base_text
    h_norm = head_text.replace("\r\n", "\n")
    b_norm = base_text.replace("\r\n", "\n")

    hm = _VNEXT_SPLIT_RE.search(h_norm)
    bm = _VNEXT_SPLIT_RE.search(b_norm)
    if not hm or not bm:
        return None
    h_pre, b_pre = h_norm[:hm.start()], b_norm[:bm.start()]
    if h_pre.strip() != b_pre.strip():
        return None

    h_after_vnext = h_norm[hm.end():]
    b_after_vnext = b_norm[bm.end():]

    hv_matches = list(_VERSION_HDR_RE.finditer(h_after_vnext))
    bv_matches = list(_VERSION_HDR_RE.finditer(b_after_vnext))
    if len(hv_matches) < 2 or len(bv_matches) < 1:
        return None

    h_vnext_body = h_after_vnext[:hv_matches[0].start()]
    if h_vnext_body.strip():
        return None

    h_new_ver_block = h_after_vnext[hv_matches[0].start():hv_matches[1].start()].strip()
    h_older_tail = h_after_vnext[hv_matches[1].start():]

    b_vnext_body = b_after_vnext[:bv_matches[0].start()]
    b_older_tail = b_after_vnext[bv_matches[0].start():]

    if h_older_tail.strip() != b_older_tail.strip():
        return None

    release_bullets_norm = {
        " ".join(b.split()) for b in _parse_logical_bullets(h_new_ver_block)
    }
    kept_dev_bullets = [
        b for b in _parse_logical_bullets(b_vnext_body)
        if " ".join(b.split()) not in release_bullets_norm
    ]

    vnext_header = f"vNext\n{bm.group(1)}\n"
    vnext_section = (
        vnext_header + "\n".join(kept_dev_bullets) + "\n\n"
        if kept_dev_bullets
        else vnext_header + "\n"
    )
    merged = b_pre + vnext_section + h_new_ver_block + "\n\n" + b_older_tail.lstrip("\n")
    return merged.replace("\n", "\r\n") if use_crlf else merged


class MergeConflictError(ValueError):
    """Raised when `git merge-tree` hits non-auto-resolvable conflicts requiring human resolution."""

    def __init__(self, message: str, conflicts: tuple[str, ...] | list[str] = ()):
        super().__init__(message)
        self.conflicts = tuple(conflicts)


def _is_dynamic_upstream_path(path: str, *trees: dict) -> bool:
    if PurePosixPath(path).name in ("build.gradle", "build.gradle.kts"):
        return True
    return any(t.get(path) is not None and t[path][1] == "commit" for t in trees)


def plan_ri(
    root,
    head,
    base,
    target,
    *,
    remote: str | None = None,
    head_ref: str | None = None,
    base_ref: str | None = None,
    fallback_email: str | None = None,
):
    """Exact merged tree, Gradle/submodule dynamic reverts, changelog resolution, and canonical commit metadata."""
    root = clean_repository(root)
    object_id(head)
    object_id(base)
    refs = tuple(r for r in (head_ref, base_ref or target) if r)
    with scratch(root, remote=remote, refs=refs, oids=(head, base)) as (work, env):
        old = _tree(work, head, env)
        upstream = _tree(work, base, env)
        behind = int(_git(work, "rev-list", "--count", f"{head}..{base}", env=env))
        parents = [head]
        conflicts = []
        resolved_changelogs: dict[str, tuple[str, str]] = {}
        if behind:
            result = subprocess.run(
                ["git", "-c", "safe.bareRepository=all", "-c", "core.commitGraph=false",
                 "-c", "core.longpaths=true", "merge-tree", "--write-tree",
                 "--name-only", head, base],
                cwd=work, env=env, capture_output=True, timeout=240)
            lines = result.stdout.decode("utf-8").splitlines()
            if result.returncode not in (0, 1) or not lines:
                raise ValueError("Cannot compute complete merge tree; fetch objects or resolve manually: "
                                 + result.stderr.decode("utf-8", "replace").strip())
            tree = object_id(lines[0])
            if result.returncode:
                for line in lines[1:]:
                    if not line:
                        break
                    conflicts.append(_path(line))
                unresolved = []
                for p in conflicts:
                    if _is_dynamic_upstream_path(p, old, upstream):
                        continue
                    if p in _RELEASE_CHANGELOG_NAMES and old.get(p) and upstream.get(p):
                        h_file = _file(work, old.get(p), env)
                        b_file = _file(work, upstream.get(p), env)
                        merged_cl = _resolve_release_changelog(
                            h_file["text"] if h_file else None,
                            b_file["text"] if b_file else None,
                        )
                        if merged_cl is not None:
                            resolved_changelogs[p] = (upstream[p][0], merged_cl)
                            continue
                    unresolved.append(p)
                if not conflicts or unresolved:
                    conflict_list = unresolved or conflicts
                    raise MergeConflictError(
                        "Merge conflicts require human resolution: " + ", ".join(conflict_list),
                        conflicts=conflict_list,
                    )
            parents.append(base)
        else:
            tree = _git(work, "rev-parse", head + "^{tree}", env=env).decode().strip()
        merged = _tree(work, tree, env)
        reverts = sorted(p for p in set(merged) | set(upstream)
                         if _is_dynamic_upstream_path(p, old, merged, upstream)
                         and merged.get(p) != upstream.get(p))
        _git(work, "read-tree", tree, env=env)
        for path in reverts:
            entry = upstream.get(path)
            _file(work, merged.get(path), env)
            _file(work, entry, env)
            if entry is None:
                _remove_from_index(work, path, env, len(head))
            else:
                mode, _, oid = entry
                _git(work, "update-index", "--add", "--cacheinfo", mode, oid, path, env=env)
        for path, (mode, cl_text) in sorted(resolved_changelogs.items()):
            cl_oid = _git(work, "hash-object", "-w", "--stdin", env=env,
                          data=cl_text.encode("utf-8")).decode().strip()
            _git(work, "update-index", "--add", "--cacheinfo", mode, cl_oid, path, env=env)
        tree = object_id(_git(work, "write-tree", env=env).decode().strip())
        final = _tree(work, tree, env)
        edits = _build_edits_batch(work, old, final, env)
        content = {"tree": tree, "parents": parents, "behind": behind,
                   "merge": "merge-tree" if behind else "none",
                   "resolved_gradle_conflicts": conflicts, "gradle_reverted": reverts,
                   "edits": edits, "commit": None, "commit_id": head}
        if edits or behind:
            # Dates are derived from the reviewed parents, not the execution wall clock.
            timestamp = max(int(_git(work, "show", "-s", "--format=%ct", p, env=env))
                            for p in parents) + 1
            name, email = _resolve_author(root, fallback_email)
            message = f"Release Orchestrator: sync with {target}; revert build.gradle (keep {target} dynamic)"
            ident = f"{name} <{email}> {timestamp} +0000"
            raw = (f"tree {tree}\n" + "".join(f"parent {p}\n" for p in parents)
                   + f"author {ident}\ncommitter {ident}\n\n{message}\n")
            encoded = raw.encode("utf-8")
            fmt = "sha1" if len(head) == 40 else "sha256"
            oid = hashlib.new(fmt, b"commit " + str(len(encoded)).encode() + b"\0" + encoded).hexdigest()
            content.update(commit=raw, commit_id=oid)
        return content


def _merge_tree(root, head, base, env, *, resolve_conflict=None):
    result = subprocess.run(
        ["git", "-c", "safe.bareRepository=all", "-c", "core.commitGraph=false",
         "-c", "core.longpaths=true", "-c", "core.hooksPath=",
         "merge-tree", "--write-tree", "--name-only", "-z", head, base],
        cwd=root, env=env, capture_output=True, timeout=240)
    records = result.stdout.decode("utf-8").split("\0")
    if result.returncode == 1:
        conflicts = []
        for path in records[1:]:
            if not path:
                break
            conflicts.append(_path(path))
        if resolve_conflict is None or not conflicts:
            raise MergeConflictError(
                "Merge conflicts require separate human resolution and a fresh review: "
                + (", ".join(conflicts) or "unresolved tree"),
                conflicts=conflicts,
            )
        mb_lines = _git(root, "merge-base", "--all", head, base, env=env).decode().splitlines()
        if len(mb_lines) != 1:
            raise MergeConflictError(
                "Merge conflicts require separate human resolution and a fresh review: "
                + ", ".join(conflicts),
                conflicts=conflicts,
            )
        mb_commit = object_id(mb_lines[0].strip())
        mb_tree = _tree(root, mb_commit, env)
        head_tree = _tree(root, head, env)
        base_tree = _tree(root, base, env)
        resolved_blobs: dict[str, tuple[str, str]] = {}
        unresolved: list[str] = []
        for path in conflicts:
            try:
                mb_file = _file(root, mb_tree.get(path), env)
                head_file = _file(root, head_tree.get(path), env)
                base_file = _file(root, base_tree.get(path), env)
            except ValueError:
                unresolved.append(path)
                continue
            mb_txt = mb_file["text"] if mb_file else None
            head_txt = head_file["text"] if head_file else None
            base_txt = base_file["text"] if base_file else None
            resolved_text = resolve_conflict(path, mb_txt, head_txt, base_txt)
            base_entry = base_tree.get(path)
            if isinstance(resolved_text, str) and base_entry is not None and base_entry[1] == "blob":
                resolved_blobs[path] = (base_entry[0], resolved_text)
            else:
                unresolved.append(path)
        if unresolved:
            raise MergeConflictError(
                "Merge conflicts require separate human resolution and a fresh review: "
                + ", ".join(unresolved),
                conflicts=unresolved,
            )
        base_merged = object_id(records[0])
        _git(root, "read-tree", base_merged, env=env)
        for path, (mode, text) in sorted(resolved_blobs.items()):
            blob_oid = _git(root, "hash-object", "-w", "--stdin", env=env,
                            data=text.encode("utf-8")).decode().strip()
            _git(root, "update-index", "--add", "--cacheinfo", mode, blob_oid, path, env=env)
        clean_tree = object_id(_git(root, "write-tree", env=env).decode().strip())
        return clean_tree, sorted(resolved_blobs)
    if result.returncode:
        raise ValueError("Incomplete/unsupported merge history; fetch or resolve separately and "
                         "review again: " + result.stderr.decode("utf-8", "replace").strip())
    return object_id(records[0]), []


def plan_merge_edits(
    root,
    head,
    base,
    paths,
    edit_files,
    message,
    *,
    remote: str | None = None,
    head_ref: str | None = None,
    base_ref: str | None = None,
    fallback_email: str | None = None,
    resolve_conflict=None,
):
    """Merge pinned commits, then edit text files, entirely in an isolated object database."""
    root = clean_repository(root)
    object_id(head)
    object_id(base)
    if not isinstance(message, str) or not message or "\0" in message:
        raise ValueError("Invalid reviewed commit message")
    paths = {key: _path(path) for key, path in paths.items()}
    if len(set(paths.values())) != len(paths):
        raise ValueError("Overlapping reviewed file paths")
    refs = tuple(r for r in (head_ref, base_ref) if r)
    with scratch(root, remote=remote, refs=refs, oids=(head, base)) as (work, env):
        for oid in (head, base):
            _git(work, "cat-file", "-e", oid + "^{commit}", env=env)
        counts = {
            "ahead": int(_git(work, "rev-list", "--count", f"{base}..{head}", env=env)),
            "behind": int(_git(work, "rev-list", "--count", f"{head}..{base}", env=env)),
        }
        old = _tree(work, head, env)
        parents = [head]
        resolved_conflicts: list[str] = []
        if counts["behind"]:
            merged_tree, resolved_conflicts = _merge_tree(
                work, head, base, env, resolve_conflict=resolve_conflict,
            )
            parents.append(base)
        else:
            merged_tree = object_id(_git(work, "rev-parse", head + "^{tree}", env=env).decode().strip())
        merged = _tree(work, merged_tree, env)

        def texts(tree):
            keys = list(paths.keys())
            entries = [tree.get(paths[k]) for k in keys]
            materialized = _files_batch(work, entries, env)
            files = {}
            for key, entry in zip(keys, materialized):
                if entry is None or entry["text"] is None:
                    raise ValueError("Missing regular UTF-8 reviewed file: " + paths[key])
                files[key] = entry["text"]
            return files

        before, merged_files = texts(old), texts(merged)
        changes = edit_files(dict(merged_files))
        if not isinstance(changes, dict) or set(changes) - set(paths.values()):
            raise ValueError("Editor returned unreviewed paths")
        _git(work, "read-tree", merged_tree, env=env)
        for path, text in sorted(changes.items()):
            if not isinstance(text, str):
                raise ValueError("Editor must return exact UTF-8 file content")
            mode, _, _ = merged[path]
            oid = _git(work, "hash-object", "-w", "--stdin", env=env,
                       data=text.encode("utf-8")).decode().strip()
            _git(work, "update-index", "--add", "--cacheinfo", mode, oid, path, env=env)
        tree = object_id(_git(work, "write-tree", env=env).decode().strip())
        final = _tree(work, tree, env)
        edits = _build_edits_batch(work, old, final, env)
        content = {"tree": tree, "merged_tree": merged_tree, "parents": parents,
                   **counts, "merge": "merge-tree" if counts["behind"] else "none",
                   "resolved_conflicts": resolved_conflicts,
                   "files_before": before, "merged_files": merged_files, "final_files": texts(final),
                   "version_edits": changes, "edits": edits, "comment": message,
                   "commit": None, "commit_id": head}
        if edits or counts["behind"]:
            timestamp = max(int(_git(work, "show", "-s", "--format=%ct", p, env=env))
                            for p in parents) + 1
            name, email = _resolve_author(root, fallback_email)
            ident = f"{name} <{email}> {timestamp} +0000"
            raw = (f"tree {tree}\n" + "".join(f"parent {p}\n" for p in parents)
                   + f"author {ident}\ncommitter {ident}\n\n{message}\n")
            oid = object_id(_git(work, "hash-object", "-t", "commit", "-w", "--stdin",
                                 env=env, data=raw.encode("utf-8")).decode().strip())
            content.update(commit=raw, commit_id=oid)
        return content


def push_reviewed(root, remote, name, expected_tip, content, validate):
    """Rehydrate reviewed bytes only, then CAS-push a descendant of the reviewed head."""
    root = clean_repository(root)
    if remote_url(root) != remote or remote_tip(root, remote, name) != expected_tip:
        raise ValueError("Origin/head changed since review")
    if content["parents"][0] != expected_tip or not content["commit"]:
        raise ValueError("Invalid reviewed commit ancestry")
    parent_oids = tuple(content["parents"])
    with scratch(root, remote=remote, refs=(name,), oids=parent_oids) as (work, env):
        _git(work, "read-tree", expected_tip, env=env)
        edit_paths = [_path(p) for p in content["edits"]]
        # Remove replaced paths first in a single batched update-index call.
        _batch_remove_from_index(work, edit_paths, env, len(expected_tip))

        fmt = "sha1" if len(expected_tip) == 40 else "sha256"
        candidate_blob_oids = [
            object_id(edit["after"]["object_id"])
            for edit in content["edits"].values()
            if edit.get("after") is not None
            and not (edit["after"].get("kind") == "commit" and edit["after"].get("mode") == "160000")
        ]
        present_blobs = _existing_oids_batch(work, candidate_blob_oids, env)

        additions: list[tuple[str, str, str]] = []
        for path, edit in content["edits"].items():
            _path(path)
            after = edit["after"]
            if after is not None:
                if after.get("kind") == "commit" and after.get("mode") == "160000":
                    oid = object_id(after["object_id"])
                else:
                    raw_bytes = base64.b64decode(after["base64"], validate=True)
                    expected_oid = object_id(after["object_id"])
                    if expected_oid in present_blobs:
                        computed = hashlib.new(
                            fmt, f"blob {len(raw_bytes)}\0".encode("ascii") + raw_bytes
                        ).hexdigest()
                        if computed != expected_oid:
                            raise ValueError("Reviewed blob mismatch")
                        oid = expected_oid
                    else:
                        oid = _git(work, "hash-object", "-w", "--stdin", env=env,
                                   data=raw_bytes).decode().strip()
                        if oid != expected_oid:
                            raise ValueError("Reviewed blob mismatch")
                additions.append((after["mode"], oid, path))
        _batch_add_to_index(work, additions, env)
        tree = _git(work, "write-tree", env=env).decode().strip()
        if tree != content["tree"]:
            raise ValueError("Reviewed tree mismatch")
        oid = _git(work, "hash-object", "-t", "commit", "-w", "--stdin", env=env,
                   data=content["commit"].encode("utf-8")).decode().strip()
        if oid != content["commit_id"]:
            raise ValueError("Reviewed commit mismatch")
        clean_repository(root, scratch_dir=work)
        if remote_tip(root, remote, name) != expected_tip:
            raise ValueError("Head drift immediately before push")
        ref = "refs/heads/" + branch(name)
        # The lease is a compare-and-swap, not permission to rewrite history:
        # the new commit's first parent is exactly expected_tip.
        with transport_environment(
            remote,
            extra={key: env[key] for key in ("GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_INDEX_FILE")},
        ) as transport:
            validate()
            _git(work, "push", "--porcelain", f"--force-with-lease={ref}:{expected_tip}",
                 remote, f"{oid}:{ref}", env=transport)
    if remote_tip(root, remote, name) != oid:
        raise ValueError("Push result uncertain; owner must inspect the remote")
    return oid
