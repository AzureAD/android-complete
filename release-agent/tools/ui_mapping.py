"""Explicit tested combinations, not MSAL substring aliases. No provider I/O."""
import re

# The variant is the complete MSAL/Broker pair. BrokerHost intentionally rolls up
# into RC Broker, matching the master's LocalBrokerHostDebug configurations.
UI_CONFIG_FLIGHT_VARIANT = {
    292: ("ECS", "prod_msal_rc_broker"),
    294: ("ECS", "rc_msal_prod_broker"),
    293: ("ECS", "rc_msal_rc_broker"),
    328: ("Local", "prod_msal_rc_broker"),
    344: ("Local", "rc_msal_prod_broker"),
    330: ("Local", "rc_msal_rc_broker"),
}
CONFIG_NAMES = {
    292: "PROD MSAL - RC Broker (ECS)", 294: "RC MSAL - PROD Broker (ECS)",
    293: "RC MSAL - RC Broker", 328: "PROD MSAL - RC Broker (LocalFlights)",
    344: "RC MSAL - PROD Broker (LocalFlight)", 330: "RC MSAL - RC Broker (LocalFlights)",
}


def config_for(flight, variant):
    return next(cid for cid, pair in UI_CONFIG_FLIGHT_VARIANT.items() if pair == (flight, variant))


def _extract_pair(text: str):
    """Extract explicit `(client_channel, client_lib, broker_channel, is_brokerhost)` from a
    MRWP UI suite name, resilient to separator (`/`, `-`, `with`, `_`), casing (`Ui` vs `UI`),
    and parenthetical/retry suffixes (`(Firebase, API30+, Attempt 2)`, `(API 32)`).

    Requires BOTH an explicit client `(PROD|RC) (MSAL|ADAL)` and an explicit broker
    `(PROD|RC) (BrokerHost|Broker)` so unrelated or ambiguous suites are never guessed.
    """
    norm = re.sub(r"_+", " ", text)
    m = re.search(
        r"\b(prod|rc)[\s-]+(msal|adal)\b"
        r"(?:\s*(?:/|-|with|&|\+|,)\s*|\s+)"
        r"\b(prod|rc)[\s-]+(brokerhost|broker)\b",
        norm,
        flags=re.IGNORECASE,
    )
    if not m:
        return None
    return (
        m.group(1).lower(),
        m.group(2).lower(),
        m.group(3).lower(),
        m.group(4).lower() == "brokerhost",
    )


_PAIR_TO_VARIANT = {
    ("prod", "rc"): "prod_msal_rc_broker",
    ("rc", "prod"): "rc_msal_prod_broker",
    ("rc", "rc"): "rc_msal_rc_broker",
}


def route_suite(name):
    """Route an MRWP UI suite name to `(variant, routing_reason)` deterministically.

    Handles legacy hyphenated names (`PROD MSAL - RC Broker (API 32)`), current slash +
    `Ui Automation` names (`PROD MSAL / RC Broker Ui Automation`), ADAL/BrokerHost/LTW/Stress
    variants, and future separator/casing/suffix changes without guessing on ambiguous names.
    """
    raw = str(name or "").strip()
    if not raw:
        return (None, "unknown_suite_variant")
    # Strip trailing `# <build>` and parenthetical suffixes `(API 32)`, `(Firebase, API30+, Attempt 2)`.
    cleaned = raw.split(" # ")[0].strip()
    is_stress = bool(re.match(r"^\s*stress\s+tests\b", cleaned, flags=re.I)) or bool(
        re.search(r"\bstress\b", raw, flags=re.I) and "ui automation" in raw.lower()
    )
    is_ltw = bool(re.search(r"\bltw\b", raw, flags=re.I))

    pair = _extract_pair(cleaned)
    if not pair:
        return (None, "unknown_suite_variant")
    client_ch, client_lib, broker_ch, is_brokerhost = pair
    variant = _PAIR_TO_VARIANT.get((client_ch, broker_ch))
    if not variant:
        return (None, "unknown_suite_variant")

    if is_brokerhost:
        return (variant, "brokerhost_explicit_rollup")
    if is_stress:
        return (variant, "stress_exact_combination")
    if is_ltw:
        return (variant, "ltw_exact_combination")
    if client_lib == "adal":
        return (variant, "adal_exact_combination")
    return (variant, "exact_combination")
