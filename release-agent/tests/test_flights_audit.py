# Copyright (c) Microsoft Corporation. All rights reserved.
"""Unit tests for Broker & Common flight diff and ADO `local-flights` verification table."""
from __future__ import annotations

from datetime import datetime
import pytest

from orchestrator.state import ReleaseState
from steps.preflight import flight_reminder
from tests._context import context as make_context
from tools import flights_audit as FA

OLD_JAVA = """
public enum BrokerFlight implements IFlightConfig {
    MOCK_FLIGHT_FOR_UNIT_TEST_BOOLEAN("MockFlightForUnitTestBoolean", false),
    @FlightMeta(owner = "pedroro", type = FlagType.KILL_SWITCH)
    REJECT_AUTHENTICATOR_WPJ_REQUESTS("RejectAuthenticatorWpjRequests", false),
    @FlightMeta(owner = "shjameel", type = FlagType.RELEASE)
    EXISTING_UNCHANGED("ExistingUnchanged", true);
}
"""

NEW_JAVA = """
public enum BrokerFlight implements IFlightConfig {
    MOCK_FLIGHT_FOR_UNIT_TEST_BOOLEAN("MockFlightForUnitTestBoolean", false),
    @FlightMeta(owner = "pedroro", type = FlagType.KILL_SWITCH)
    REJECT_AUTHENTICATOR_WPJ_REQUESTS("RejectAuthenticatorWpjRequests", true),
    @FlightMeta(owner = "shjameel", type = FlagType.RELEASE)
    EXISTING_UNCHANGED("ExistingUnchanged", true),
    @FlightMeta(owner = "mchand", type = FlagType.RELEASE)
    ENABLE_NEW_FEATURE("EnableNewFeature", false),
    @FlightMeta(owner = "fadidurah", type = FlagType.KILL_SWITCH)
    ENABLE_NEW_KILLSWITCH("EnableNewKillswitch", true),
    @FlightMeta(owner = "melissaahn", type = FlagType.CONFIG)
    TIMEOUT_MS("TimeoutMs", 10000),
    @FlightMeta(owner = "rapong", type = FlagType.CONFIG)
    SAMPLE_JSON("SampleJson", new JSONObject("{\\"rate\\":0.5}"));
}
"""


def test_parse_relaxed_local_flights():
    raw = (
        '{EnableNewFeature:true,TimeoutMs:10000,FloatFlag:1.5,'
        'StringFlag:"hello",JsonFlag:{"rate":0.5},DisabledFlag:false}'
    )
    parsed = FA.parse_relaxed_local_flights(raw)
    assert parsed["EnableNewFeature"] is True
    assert parsed["TimeoutMs"] == 10000
    assert parsed["FloatFlag"] == 1.5
    assert parsed["StringFlag"] == "hello"
    assert parsed["JsonFlag"] == {"rate": 0.5}
    assert parsed["DisabledFlag"] is False


@pytest.mark.parametrize(
    "default_val,vtype,present,rel_val,expected_status,substr",
    [
        (False, "boolean", True, True, "ok", "OK"),
        (True, "boolean", True, True, "ok", "OK"),
        (False, "boolean", True, False, "action_required", "not tested"),
        (False, "boolean", False, None, "action_required", "Review Required"),
        (True, "boolean", False, None, "action_required", "enabled by default; must be tested"),
        (True, "boolean", True, False, "action_required", "enabled by default"),
        (10000, "int", True, 10000, "ok", "OK"),
        (10000, "int", True, 5000, "action_required", "differs from default"),
        ({"rate": 0.5}, "JSON", True, {"rate": 0.5}, "ok", "OK"),
        ({"rate": 0.5}, "JSON", False, None, "action_required", "Add to local-flights"),
    ],
)
def test_evaluate_flag_action_truth_table(default_val, vtype, present, rel_val, expected_status, substr):
    status, label = FA.evaluate_flag_action(default_val, vtype, present, rel_val)
    assert status == expected_status
    assert substr in label


def test_diff_repo_flights_includes_new_and_default_changed_with_latest_value():
    local_flights = {
        "EnableNewFeature": True,            # default=false, local=true -> OK
        "RejectAuthenticatorWpjRequests": False,  # changed false->true, local=false -> Action Required (enabled by default)
        "TimeoutMs": 10000,                  # int matches -> OK
        # EnableNewKillswitch & SampleJson missing -> Action Required
    }
    rows = FA.diff_repo_flights(OLD_JAVA, NEW_JAVA, local_flights, repo_label="Broker")
    by_name = {r["flag_name"]: r for r in rows}

    assert set(by_name) == {
        "RejectAuthenticatorWpjRequests",
        "EnableNewFeature",
        "EnableNewKillswitch",
        "TimeoutMs",
        "SampleJson",
    }
    # Existing unchanged & mock flights are excluded
    assert "ExistingUnchanged" not in by_name
    assert "MockFlightForUnitTestBoolean" not in by_name

    # Default-changed flag uses the cleanup rule: still present in local-flights -> Remove!
    r_chg = by_name["RejectAuthenticatorWpjRequests"]
    assert r_chg["change_kind"] == "default_changed"
    assert r_chg["default_value"] == "true"
    assert r_chg["flag_type"] == "boolean"
    assert r_chg["owner"] == "pedroro"
    assert r_chg["release_var_value"] == "false"
    assert r_chg["status"] == "action_required"
    assert "Remove from local-flights" in r_chg["action"]

    # Default-changed flag when absent from local-flights -> OK
    rows_clean = FA.diff_repo_flights(OLD_JAVA, NEW_JAVA, {}, repo_label="Broker")
    chg_clean = next(r for r in rows_clean if r["flag_name"] == "RejectAuthenticatorWpjRequests")
    assert chg_clean["status"] == "ok"
    assert "Not in local-flights" in chg_clean["action"]

    # New default-false flag with local-flights=true -> OK
    r_new_f = by_name["EnableNewFeature"]
    assert r_new_f["status"] == "ok" and r_new_f["flag_type"] == "boolean"

    # New default-true flag missing from local-flights -> Action Required
    r_new_t = by_name["EnableNewKillswitch"]
    assert r_new_t["release_var_value"] == "(not set)"
    assert r_new_t["status"] == "action_required"

    # Int & JSON value types detected accurately (NOT lifecycle FlagType)
    assert by_name["TimeoutMs"]["flag_type"] == "int" and by_name["TimeoutMs"]["status"] == "ok"
    assert by_name["SampleJson"]["flag_type"] == "JSON" and by_name["SampleJson"]["status"] == "action_required"


def test_flight_reminder_renders_html_table_with_all_columns():
    st = ReleaseState(
        release_id="2026-12", target_month="2027-01", ccd="2026-12-16",
        owner_name="Pedro Romero Vargas", owner_email="pedroro@microsoft.com",
    )
    audit = {
        "rows": [
            {
                "repo": "Common",
                "flag_name": "EnableSamsungBrowserSso",
                "flag_type": "boolean",
                "owner": "shjameel",
                "default_value": "false",
                "release_var_present": True,
                "release_var_value": "true",
                "status": "ok",
                "action": "✅ OK",
                "change_kind": "new",
            },
        ],
        "default_changed_rows": [
            {
                "repo": "Broker",
                "flag_name": "RejectAuthenticatorWpjRequests",
                "flag_type": "boolean",
                "owner": "pedroro",
                "default_value": "true",
                "release_var_present": False,
                "release_var_value": "(not set)",
                "status": "ok",
                "action": "✅ OK — Not in local-flights",
                "change_kind": "default_changed",
            },
        ],
        "comparisons": {
            "common": {"from": "v25.1.0", "to": "origin/dev"},
            "broker": {"from": "v16.8.0", "to": "origin/dev"},
        },
        "total": 2,
        "action_required_count": 0,
    }
    out = flight_reminder.build(
        make_context(st, now=datetime(2026, 12, 9, 9, 0), inputs={"flights_audit": audit})
    )
    assert out.kind == "needs_skill"
    html = out.payload["content"]
    for col in ("Flag Name", "Owner", "Default Value", "Release Variable", "Action"):
        assert col in html
    assert "Flag Type" not in html
    assert html.count("<table ") == 2
    assert "New Broker &amp; Common Flags" in html
    assert "Default-Changed Flags — Verify Removed from Release Variable" in html
    assert "[Common] EnableSamsungBrowserSso" in html
    assert "[Broker] RejectAuthenticatorWpjRequests" in html
    assert "✅ OK — Not in local-flights" in html
