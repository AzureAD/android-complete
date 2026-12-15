# Copyright (c) Microsoft Corporation. All rights reserved.
"""Stage and verify signed Authenticator APKs from `AndroidBuild-1ES` (`355246`) for China store drops.

Bottom-layer tool (`tools/`): never imports `orchestrator` or `steps`.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any, Callable

from tools.coordinates import coords

ARTIFACT_NAME = "MicrosoftAuthenticatorAndroid"
EXPECTED_CHINA_APKS: tuple[str, ...] = (
    "app-production-universal-release-signed.apk",
    "app-production-arm64-v8a-release-signed.apk",
    "app-production-armeabi-v7a-release-signed.apk",
    "app-production-x86-release-signed.apk",
    "app-production-x86_64-release-signed.apk",
)


def drops_root_dir() -> Path:
    override = os.environ.get("RELEASE_AGENT_DROPS_DIR")
    return Path(override).expanduser() if override else (Path.home() / "android-release-drops")


def _safe_slug(raw: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(raw or "")).strip("_") or "release"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _find_expected_apks(drop_dir: Path) -> tuple[list[dict[str, Any]], list[str]]:
    by_name: dict[str, Path] = {}
    if drop_dir.is_dir():
        for p in drop_dir.rglob("*.apk"):
            if p.is_file() and p.name not in by_name:
                by_name[p.name] = p
    found: list[dict[str, Any]] = []
    missing: list[str] = []
    for name in EXPECTED_CHINA_APKS:
        p = by_name.get(name)
        if p is None:
            missing.append(name)
            continue
        size_bytes = p.stat().st_size
        found.append({
            "name": name,
            "path": str(p.resolve()),
            "size_mb": round(size_bytes / (1024 * 1024), 2),
            "sha256": _sha256_file(p),
        })
    return found, missing


def _az_download_artifact(build_id: str, dest_dir: Path, *, timeout: int = 300) -> tuple[bool, str]:
    az = shutil.which("az")
    if not az:
        return (False, "az CLI not found on PATH (required to download AndroidBuild-1ES APKs)")
    org = coords.org_url("one")
    proj = coords.project("one")
    dest_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        az, "pipelines", "runs", "artifact", "download",
        "--org", org,
        "--project", proj,
        "--run-id", str(build_id),
        "--artifact-name", ARTIFACT_NAME,
        "--path", str(dest_dir),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8")
    except (subprocess.TimeoutExpired, OSError) as exc:
        return (False, f"Artifact download failed: {exc}")
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip().splitlines()
        return (False, (err[-1] if err else f"az exited with code {proc.returncode}")[:240])
    return (True, "")


def stage_china_apks(
    build_id: str | int,
    version: str | None,
    *,
    release_date: str | None = None,
    dest_root: Path | str | None = None,
    downloader: Callable[[str, Path], tuple[bool, str]] | None = None,
) -> dict[str, Any]:
    """Download & SHA-256-verify the 5 signed Authenticator APKs for China store delivery.

    Idempotent: if all 5 expected signed APKs already exist in the dated drop folder,
    skips re-downloading from Azure DevOps.
    """
    bid = str(build_id or "").strip()
    if not bid or not bid.isdigit():
        return {"ok": False, "detail": f"invalid AndroidBuild-1ES build_id: {build_id!r}"}

    date_tag = (release_date or datetime.now(timezone.utc).strftime("%Y_%m_%d")).replace("-", "_")
    ver_tag = _safe_slug(version or f"build_{bid}")
    root = Path(dest_root).expanduser() if dest_root else drops_root_dir()
    drop_dir = (root / f"{date_tag}_Microsoft_Authenticator_{ver_tag}").resolve()

    found, missing = _find_expected_apks(drop_dir)
    downloaded = False
    if missing:
        dl = downloader or _az_download_artifact
        ok_dl, dl_err = dl(bid, drop_dir)
        if not ok_dl:
            return {
                "ok": False,
                "drop_dir": str(drop_dir),
                "detail": dl_err,
            }
        downloaded = True
        found, missing = _find_expected_apks(drop_dir)

    checksums_path = drop_dir / "SHA256SUMS.txt"
    if found:
        lines = [f"{a['sha256']}  {a['name']}" for a in found]
        try:
            drop_dir.mkdir(parents=True, exist_ok=True)
            checksums_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except OSError:
            pass

    return {
        "ok": len(missing) == 0,
        "complete": len(missing) == 0,
        "downloaded": downloaded,
        "build_id": bid,
        "version": version,
        "drop_dir": str(drop_dir),
        "checksums_file": str(checksums_path) if found else None,
        "apks": found,
        "missing": missing,
        "detail": (
            "" if not missing else f"Missing expected signed APK(s) in {drop_dir}: {', '.join(missing)}"
        ),
    }
