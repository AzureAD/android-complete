#!/usr/bin/env python3
# Copyright (c) Microsoft Corporation. All rights reserved.
"""Build a private case packet from a metadata-only IcM MCP response on stdin."""

import argparse
import json
import re
import sys
from datetime import date, datetime
from pathlib import Path

from check_case_packet import SCHEMA_VERSION, bundle_reference, check_readiness, numeric_id
from shift import WORKSPACE, shift_window, slug_for


def text(value):
    if isinstance(value, str):
        return value.strip() or None
    return None


def guid(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", value):
        return value.lower()
    return None


def opaque(value):
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9-]{1,40}", value):
        return value
    return None


def shift_date(incident, override):
    """Shift containing the IcM creation date, unless the caller picks one."""
    created = text(incident.get("createdDate")) if isinstance(incident, dict) else None
    if override is not None:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", override):
            raise ValueError("--date must be YYYY-MM-DD")
        return date.fromisoformat(override).isoformat()
    try:
        if created and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:T.+)?", created):
            return datetime.fromisoformat(created).date().isoformat()
    except ValueError:
        pass
    raise ValueError("IcM createdDate is missing or invalid; provide --date YYYY-MM-DD")


def read_msrc_fields(incident):
    fields = incident.get("customFields")
    if fields is None:
        return {}
    if not isinstance(fields, list) or any(not isinstance(field, dict) for field in fields):
        raise ValueError("IcM customFields must be an array of objects")
    matches = [field.get("StringValue") for field in fields if field.get("Name") == "MsrcCaseDetails"]
    if not matches:
        return {}
    if len(matches) != 1 or not isinstance(matches[0], str):
        raise ValueError("IcM must return one MsrcCaseDetails JSON string")
    try:
        details = json.loads(matches[0])
    except json.JSONDecodeError:
        raise ValueError("MsrcCaseDetails contains invalid JSON") from None
    if not isinstance(details, dict):
        raise ValueError("MsrcCaseDetails must contain a JSON object")
    return details


def build_packet(incident, icm_id, bundle_ref=None, discussion_entry_id=None):
    if not isinstance(incident, dict) or numeric_id(incident.get("id")) != icm_id:
        raise ValueError("IcM response does not match the requested incident ID")
    msrc = read_msrc_fields(incident)
    severity = incident.get("severity")
    team_id = numeric_id(incident.get("owningTeamId"))
    case = {
        "icm_id": icm_id,
        "msrc_case_id": numeric_id(msrc.get("CaseNumber")),
        "msrc_case_guid": guid(msrc.get("CaseId")),
        "msrc_submission_id": opaque(msrc.get("SubmissionNumber")),
        "severity": severity if type(severity) is int and severity >= 0 else None,
        "created": text(incident.get("createdDate")),
        "due": text(msrc.get("ResolveBy")),
        "owning_team": text(incident.get("owningTeamName")) or team_id,
        "assignee_id": numeric_id(incident.get("assignedTo")),
        "parent_msrc_case_id": numeric_id(msrc.get("ParentCaseNumber")),
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "intake": {"source": "icm-mcp"},
        "case": {key: value for key, value in case.items() if value is not None},
        "submission": {key: value for key, value in {
            "bundle_ref": bundle_ref,
            "discussion_entry_id": discussion_entry_id,
        }.items() if value is not None},
    }


def check_private_packet_path(path):
    if path.resolve() != path:
        raise ValueError("packet path must not redirect through links")
    if any((parent / ".git").exists() for parent in path.parents):
        raise ValueError("packet path must be outside Git checkouts")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("icm_id")
    parser.add_argument("--date", help="date in the shift window (YYYY-MM-DD; default: IcM creation date)")
    parser.add_argument("--discussion-entry-id", help="opaque ID of an already verified IcM entry")
    args = parser.parse_args()
    icm_id = numeric_id(args.icm_id)
    if icm_id is None:
        parser.error("icm_id must be a positive integer")
    if args.discussion_entry_id is not None and not re.fullmatch(
            r"[A-Za-z0-9-]{1,80}", args.discussion_entry_id):
        parser.error("--discussion-entry-id must be an opaque alphanumeric ID (hyphens allowed)")

    try:
        incident = json.load(sys.stdin.buffer)
        slug = slug_for(*shift_window(today=shift_date(incident, args.date)))
        workspace = Path(WORKSPACE).expanduser().resolve()
        shift_path = workspace / "msrc" / slug
        packet_path = shift_path / "packets" / f"{icm_id}.json"
        check_private_packet_path(packet_path)
        bundle_ref = bundle_reference(shift_path, icm_id)
        packet = build_packet(incident, icm_id, bundle_ref, args.discussion_entry_id)
        asks, warnings = check_readiness(packet, packet_path=packet_path)
        packet_path.parent.mkdir(parents=True, exist_ok=True)
        with packet_path.open("x", encoding="utf-8") as output:
            json.dump(packet, output, indent=2)
            output.write("\n")
    except FileExistsError:
        print("ERROR: packet already exists and was left unchanged; update it in place and rerun "
              "check_case_packet.py", file=sys.stderr)
        return 1
    except (json.JSONDecodeError, UnicodeDecodeError):
        print("ERROR: stdin must contain a UTF-encoded IcM JSON object", file=sys.stderr)
        return 1
    except (OSError, ValueError) as err:
        print(f"ERROR: cannot build case packet: {err}", file=sys.stderr)
        return 1

    print(json.dumps({
        "status": "BLOCKED" if asks else "READY",
        "packet": str(packet_path),
        "handoff_owner": "on-call engineer" if asks else None,
        "asks": asks,
        "warnings": warnings,
    }, indent=2))
    return 2 if asks else 0


if __name__ == "__main__":
    sys.exit(main())
