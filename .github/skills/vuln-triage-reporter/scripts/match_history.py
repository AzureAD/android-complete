#!/usr/bin/env python3
# Copyright (c) Microsoft Corporation. All rights reserved.
"""Assign a pattern category to a case packet and rank similar prior cases from a private index.

    python match_history.py <packet.json> --index <historical-cases.csv> [--write] [--top 5]

Categories and rules: references/vulnerability-patterns.md. Output candidates are leads only:
`proven_same_root_cause` stays false and `history.searched` is never set here.
"""
import argparse
import csv
import json
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

# Ordered: the first category with a matching rule wins.
RULES = [
    ("by-design", r"phishing|social engineering|by design"),
    ("availability", r"denial of service|\bdos\b|crash"),
    ("build-pipeline", r"\bci\b|pipeline|workflow injection|repo (secrets|hardcoded)|github action"),
    ("crypto", r"crypto|weak ?algorithm|integrity|\bxxe\b|xml|signature bypass|tls|certificate pinning|"
               r"proof-of-possession|pkeyauth"),
    ("device-registration", r"\bwpj\b|device[- ]?registration|device[- ]?key|workplace join|cert install|"
                            r"device api"),
    ("local-auth", r"app ?lock|biometric|accessibility|totp|overlay"),
    ("webview", r"webview|passkey|fido|cookie|javascript ?interface|origin"),
    ("secrets-storage-logging", r"storage|logging|log exposure|logexposure|secret|hardcoded|"
                                r"credential ?exposur|intent logging"),
    ("deep-link", r"deep ?link|app ?link|assetlinks|openid4?vp|enrollment link|verified id oauth"),
    ("intent-deserialization", r"deserializ|parcel|intent redirection|nested intent|result spoofing|"
                               r"\bintent\b"),
    ("url-allowlist", r"allowlist|redirect|\burl\b|\buri\b|authority|host_?name|ssrf|csrf|"
                      r"token endpoint|input ?validation|injection"),
    ("exported-component", r"exported|content provider|broadcast receiver"),
    ("ipc-data-disclosure", r"disclos|leak|pii|token (leak|handling|minting)|account (removal|disclosure)|"
                            r"ipc token|ipc info"),
    ("ipc-caller-identity", r"caller|binder|aidl|\bipc\b|impersonat|calling uid|spoof|authori[sz]ation|"
                            r"authentication|confused deputy|identity binding|package validation|"
                            r"silent (broker|token)"),
]
INDEX_TEXT = ("vuln_type", "title_category", "components", "title")
STOP = set("a an and the of to in on for via with by from is are be or not android app".split())


def categorize(text):
    low = (text or "").lower()
    for cid, pattern in RULES:
        if re.search(pattern, low):
            return cid
    return "uncategorized"


def words(text):
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) > 2 and w not in STOP}


def get(node, path, default=None):
    for key in path.split("."):
        if not isinstance(node, dict) or key not in node:
            return default
        node = node[key]
    return node


def packet_text(packet):
    parts = [get(packet, "summary.reported"), get(packet, "product.entry_point"), get(packet, "case.title")]
    parts += [c for c in get(packet, "product.components", []) or [] if isinstance(c, str)]
    return " ".join(p for p in parts if isinstance(p, str))


def packet_category(packet):
    """Categorize from what was reported; fall back to component names only when that is inconclusive."""
    reported = " ".join(p for p in (get(packet, "summary.reported"), get(packet, "product.entry_point"),
                                    get(packet, "case.title")) if isinstance(p, str))
    category = categorize(reported)
    if category == "uncategorized":
        category = categorize(" ".join(c for c in get(packet, "product.components", []) or []
                                       if isinstance(c, str)))
    return category


def packet_scope(packet):
    names = [r.get("name") for r in get(packet, "product.repos", []) or [] if isinstance(r, dict)]
    names += get(packet, "product.components", []) or []
    return {n.lower() for n in names if isinstance(n, str) and n}


def load_index(path):
    with open(path, encoding="utf-8", newline="") as fh:
        rows = [r for r in csv.DictReader(fh) if (r.get("icm_id") or "").strip()]
    for r in rows:
        r["_text"] = " ".join(r.get(k) or "" for k in INDEX_TEXT)
        r["_category"] = r.get("category") or categorize(r["_text"])
    return rows


def rank(packet, rows, top):
    own = str(get(packet, "case.icm_id", ""))
    text, scope = packet_text(packet), packet_scope(packet)
    category, own_words = packet_category(packet), words(text)
    scored = []
    for r in rows:
        if r["icm_id"] == own:
            continue
        reasons, score = [], 0.0
        if category != "uncategorized" and r["_category"] == category:
            score += 0.5
            reasons.append(f"category {category}")
        repo = (r.get("repo") or "").lower()
        comps = {c.strip().lower() for c in (r.get("components") or "").split(";") if c.strip()}
        if (repo and repo in scope) or (comps & scope):
            score += 0.2
            reasons.append("same repo or component")
        theirs = words(r["_text"])
        if own_words and theirs:
            overlap = len(own_words & theirs) / len(own_words | theirs)
            if overlap:
                score += 0.3 * overlap
                reasons.append(f"word overlap {overlap:.2f}")
        if score > 0:
            scored.append((round(score, 2), r, reasons))
    scored.sort(key=lambda s: (-s[0], s[1]["icm_id"]))
    return category, scored[:top]


def apply(packet, category, ranked, index_name):
    history = packet.setdefault("history", {})
    history["category"] = category
    history["index_ref"] = index_name
    existing = {str(c.get("icm_id")): c for c in history.get("candidates", []) if isinstance(c, dict)}
    for score, r, reasons in ranked:
        entry = existing.setdefault(r["icm_id"], {"icm_id": r["icm_id"], "proven_same_root_cause": False})
        entry.update(similarity=score, matched_on=", ".join(reasons), category=r["_category"],
                     prior_disposition=r.get("final_disposition") or None,
                     prior_fix_ref=r.get("linked_fix_pr_or_wi") or None)
        entry.setdefault("evidence_ref", f"history-index:{r['icm_id']}")
    history["candidates"] = sorted(existing.values(), key=lambda c: -(c.get("similarity") or 0))
    return packet


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("packet")
    ap.add_argument("--index", required=True, help="private historical-cases CSV")
    ap.add_argument("--top", type=int, default=5)
    ap.add_argument("--write", action="store_true", help="update the packet in place")
    args = ap.parse_args()
    packet = json.loads(Path(args.packet).read_text(encoding="utf-8"))
    category, ranked = rank(packet, load_index(args.index), args.top)
    apply(packet, category, ranked, Path(args.index).name)
    if args.write:
        Path(args.packet).write_text(json.dumps(packet, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"category": category, "candidates": packet["history"]["candidates"]}, indent=2))


if __name__ == "__main__":
    main()
