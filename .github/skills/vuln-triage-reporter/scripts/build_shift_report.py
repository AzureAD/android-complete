#!/usr/bin/env python3
# Copyright (c) Microsoft Corporation. All rights reserved.
"""Render the on-call shift report from case packets: one inbox page plus one case page per case.

    python build_shift_report.py <shift-dir>        # e.g. $VULN_TRIAGE_WORKSPACE/msrc/<window>

Reads `<shift-dir>/packets/*.json` and writes `<shift-dir>/report/index.html` and
`<shift-dir>/report/case-<icm>.html`. Output is private (it lives in the workspace, never the repo).
Field contract: references/closure-package.md ("Report fields"). Missing fields render as a visible
gap ("not recorded"), never as invented text.
"""
import argparse
import html
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

STEPS = [("intake", "Intake"), ("materials", "Materials"), ("routing", "Routing"), ("history", "History"),
         ("investigate", "Investigate"), ("decide", "Decide"), ("fix", "Fix and PR"),
         ("poa", "Plan of Action"), ("closure", "Closure package")]
STEP_IDS = [s for s, _ in STEPS]
PHASES = [("Gather", 0, 4), ("Analyze", 4, 6), ("Deliver", 6, 9)]
STATES = {"fix": ("Fix", "fix"), "no-fix": ("No fix", "nofix"), "duplicate": ("Duplicate", "dup"),
          "blocked": ("Blocked", "blocked")}
RESULT_TAGS = {"Confirmed": "ok", "Partly true": "dup", "Overstated": "dup", "Not true": "nofix",
               "Not run": "blocked", "Not traced": "blocked"}
POA_FIELDS = [("ownership", "Ownership"), ("fix_plan", "Fix Plan"), ("fix_tracking", "Fix Tracking"),
              ("affected_software", "Affected Software")]
GAP = "not recorded"

CSS = """
:root{--ink:#17212B;--muted:#5B6670;--rule:#E1E5EA;--soft:#F5F7F9;--fix:#0F6B6B;--nofix:#5B6670;
--dup:#4A4FA3;--blocked:#A85A00;--ok:#2E6B34;--run:#17212B}
*{box-sizing:border-box}body{margin:0;color:var(--ink);background:#fff;
font:14px/1.5 "Segoe UI Variable Text","Segoe UI",system-ui,sans-serif}
main{max-width:960px;margin:0 auto;padding:22px 20px 48px}a{color:var(--dup)}
a:focus-visible,button:focus-visible,summary:focus-visible{outline:2px solid var(--dup);outline-offset:2px}
header{display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:4px 16px;margin-bottom:14px}
h1{font-size:20px;font-weight:600;margin:4px 0 2px}.meta,.facts,.crumb{color:var(--muted);font-size:13px}
.crumb a{color:var(--muted)}.facts{margin:0 0 14px}
h2{font-size:15px;font-weight:600;margin:22px 0 8px}h2 .n{color:var(--muted);font-weight:400}
.tiles{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-bottom:18px}
.tile{border:1px solid var(--rule);border-left:4px solid var(--c,var(--rule));border-radius:6px;padding:8px 12px;min-width:0;overflow-wrap:anywhere}
.tile b{display:block;font-size:20px;font-weight:600;color:var(--c,var(--ink));font-variant-numeric:tabular-nums}
.tile span{display:block;font-weight:600}.tile small{display:block;color:var(--muted);font-size:12px}
.c-fix{--c:var(--fix)}.c-nofix{--c:var(--nofix)}.c-dup{--c:var(--dup)}.c-blocked{--c:var(--blocked)}
.c-ok{--c:var(--ok)}.c-run{--c:var(--run)}
.chip{font-size:12px;font-weight:600;color:#fff;background:var(--c);border-radius:4px;padding:2px 8px;text-align:center}
.case{border-bottom:1px solid var(--rule)}.case:first-of-type{border-top:1px solid var(--rule)}
.case summary{list-style:none;cursor:pointer;display:grid;align-items:center;gap:12px;
grid-template-columns:96px 1fr 230px 14px;padding:10px 4px}
.case summary::-webkit-details-marker{display:none}.case summary:hover{background:var(--soft)}
.line,.next{min-width:0;overflow-wrap:anywhere}.line strong,.next{font-weight:600}
.sub{display:block;color:var(--muted);font-size:12px;font-weight:400}.next{font-size:13px}
.caret{color:var(--muted)}.case[open] .caret{transform:rotate(90deg)}
.more{padding:0 4px 14px 112px}.more p{margin:0 0 6px;max-width:78ch}.more ul{margin:0 0 8px;padding-left:18px}
.reported{border-left:4px solid var(--ink);padding:2px 0 2px 14px;margin:0 0 16px;max-width:78ch}
.reported h2,.answer h2{font-size:12px;color:var(--muted);margin:0 0 2px}.reported p{margin:0;font-size:16px}
.answer{background:var(--soft);border-radius:6px;padding:10px 14px;margin:0 0 20px;max-width:80ch}.answer p{margin:0}
.pipe{margin:0 0 22px}.phases,.steps{display:grid;grid-template-columns:repeat(9,minmax(0,1fr));column-gap:3px}
.phases{font-size:12px;color:var(--muted);margin-bottom:5px}
.phases span{border-bottom:3px solid var(--rule);padding:0 0 3px 2px}.phases .done{border-color:#8CC198;color:#1E5426}
.phases .now{border-color:var(--ink);color:var(--ink);font-weight:600}
.ph-gather{grid-column:1/5}.ph-analyze{grid-column:5/7}.ph-deliver{grid-column:7/10}
.steps{list-style:none;padding:0;margin:0;font-size:12px;line-height:1.2}
.steps li{display:flex;flex-direction:column;justify-content:center;align-items:center;min-height:42px;
padding:4px 8px 4px 16px;text-align:center;background:#EDF0F3;color:var(--muted);
clip-path:polygon(0 0,calc(100% - 10px) 0,100% 50%,calc(100% - 10px) 100%,0 100%,10px 50%)}
.steps li:first-child{padding-left:10px;clip-path:polygon(0 0,calc(100% - 10px) 0,100% 50%,calc(100% - 10px) 100%,0 100%)}
.steps li:last-child{clip-path:polygon(0 0,100% 0,100% 100%,0 100%,10px 50%)}
.steps .done{background:#D7EBDA;color:#1E5426}.steps .ic{font-weight:700;margin-right:3px}
.steps .now{background:var(--ink);color:#fff;font-weight:600}.steps .now.wait{background:var(--blocked)}
.steps .skip{background:repeating-linear-gradient(135deg,#F4F6F8 0 6px,#E4E8EC 6px 12px);color:#7D8790}
.steps .skip b{font-weight:400;text-decoration:line-through}.steps small{font-size:11px;color:inherit}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
@media (forced-colors:active){.steps li{clip-path:none;border:1px solid CanvasText}.steps .now{border-width:3px}}
table{width:100%;border-collapse:collapse}th{text-align:left;font-size:12px;font-weight:600;color:var(--muted);
padding:6px 8px;border-bottom:1px solid var(--ink)}td{padding:8px;border-bottom:1px solid var(--rule);vertical-align:top}
.tag{font-size:12px;font-weight:600;border-radius:4px;padding:1px 7px;color:var(--c);border:1px solid currentColor}
.who{color:var(--muted);white-space:nowrap}.gap{color:var(--blocked);font-style:italic}
details.block{border:1px solid var(--rule);border-radius:6px;margin:10px 0}
details.block>summary{cursor:pointer;padding:10px 14px;font-weight:600}.inner{padding:0 14px 12px}
.poa{border-top:1px solid var(--rule);padding:8px 0}.poa h3{font-size:13px;margin:0 0 2px;display:flex;justify-content:space-between}
.poa p{margin:0;max-width:80ch;white-space:pre-wrap}
button.copy{font:inherit;font-size:12px;border:1px solid var(--rule);background:#fff;border-radius:4px;padding:1px 9px;cursor:pointer}
.links{margin-top:26px;padding-top:12px;border-top:1px solid var(--rule);font-size:13px;display:flex;gap:20px;flex-wrap:wrap}
@media (max-width:760px){.phases{display:none}.steps{grid-template-columns:repeat(3,minmax(0,1fr));row-gap:4px}
.tiles{grid-template-columns:repeat(2,1fr)}.case summary{grid-template-columns:84px 1fr 14px}
.next{grid-column:2/3}.more{padding-left:4px}}
@media (max-width:420px){.tiles{grid-template-columns:1fr}.case summary{grid-template-columns:1fr 14px}
.chip{justify-self:start}.next{grid-column:1/2}main{padding:16px 12px 32px}
table,tbody,tr,td{display:block;width:auto}tr:first-child{display:none}td{border:0;padding:2px 0}
tr{border-bottom:1px solid var(--rule);padding:6px 0}.who{white-space:normal}}
"""
COPY_JS = ("<script>document.querySelectorAll('button.copy').forEach(b=>b.onclick=()=>"
           "navigator.clipboard.writeText(b.closest('.poa').querySelector('p').innerText)"
           ".then(()=>{b.textContent='Copied';setTimeout(()=>b.textContent='Copy',1500)}));</script>")


def esc(value):
    return html.escape(str(value), quote=True)


def text_or_gap(value):
    return esc(value) if isinstance(value, (str, int)) and str(value).strip() else f'<span class="gap">{GAP}</span>'


def get(packet, path, default=None):
    node = packet
    for key in path.split("."):
        if not isinstance(node, dict) or key not in node:
            return default
        node = node[key]
    return node


def items(value):
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def page(title, body, script=""):
    return (f'<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{esc(title)}</title><style>{CSS}</style></head>'
            f'<body><main>{body}</main>{script}</body></html>\n')


def current_step(packet):
    step = get(packet, "progress.current_step")
    if step in STEP_IDS:
        return step
    return "closure" if get(packet, "disposition.state") in STATES else "intake"


def state_of(packet):
    state = get(packet, "disposition.state")
    return STATES.get(state, ("In progress", "run"))


def step_states(packet):
    now = current_step(packet)
    state = get(packet, "disposition.state")
    finished = state in ("fix", "no-fix", "duplicate") and now == "closure"
    states = []
    for i, sid in enumerate(STEP_IDS):
        if sid == "fix" and state in ("no-fix", "duplicate"):
            states.append("skip")
        elif i < STEP_IDS.index(now) or (finished and sid == now):
            states.append("done")
        else:
            states.append("now" if sid == now else "todo")
    return states


def steps_html(packet):
    states = step_states(packet)
    waiting = get(packet, "progress.waiting_on")
    stuck = get(packet, "disposition.state") == "blocked" or (isinstance(waiting, str) and waiting.strip())
    phases = []
    for name, start, end in PHASES:
        span = states[start:end]
        cls = "done" if all(s in ("done", "skip") for s in span) else "now" if "now" in span else ""
        phases.append(f'<span class="ph-{name.lower()} {cls}">{name}</span>')
    out = []
    for (sid, label), st in zip(STEPS, states):
        if st == "skip":
            out.append(f'<li class="skip"><b>{esc(label)}</b><small>not needed</small></li>')
        elif st == "done":
            out.append(f'<li class="done"><span><span class="ic" aria-hidden="true">✓</span>'
                       f'<span class="sr">Done: </span>{esc(label)}</span></li>')
        elif st == "now":
            wait = " wait" if stuck else ""
            note = '<small>waiting</small>' if stuck else ""
            out.append(f'<li class="now{wait}" aria-current="step">{esc(label)}{note}</li>')
        else:
            out.append(f'<li>{esc(label)}</li>')
    return ('<div class="pipe"><div class="phases" aria-hidden="true">' + "".join(phases) + '</div>'
            '<ol class="steps" aria-label="Progress">' + "".join(out) + "</ol></div>")


def step_label(packet):
    now = current_step(packet)
    label = dict(STEPS)[now]
    waiting = get(packet, "progress.waiting_on")
    suffix = f", waiting on {waiting}" if isinstance(waiting, str) and waiting.strip() else ""
    return f"Step {STEP_IDS.index(now) + 1}/{len(STEPS)}: {label}{suffix}"


def title_of(packet):
    return get(packet, "summary.title") or f"IcM {get(packet, 'case.icm_id', '?')}"


def facts(packet):
    parts = [f"IcM {get(packet, 'case.icm_id', '?')}"]
    components = get(packet, "product.components")
    if isinstance(components, list) and components:
        parts.append(", ".join(str(c) for c in components))
    if get(packet, "case.filed_tier"):
        parts.append(f"MSRC filed {get(packet, 'case.filed_tier')}")
    if get(packet, "case.due"):
        parts.append(f"due {get(packet, 'case.due')}")
    return parts


def needs_you(packet):
    return any("on-call" in str(a.get("owner", "")).lower() for a in items(get(packet, "summary.actions")))


def case_page(packet):
    icm = get(packet, "case.icm_id", "?")
    label, cls = state_of(packet)
    note = get(packet, "summary.state_note")
    tiles = get(packet, "summary.tiles", {}) or {}
    body = [f'<div class="crumb"><a href="index.html">Shift inbox</a></div>',
            f"<h1>{esc(title_of(packet))}</h1>",
            f'<p class="facts">{" | ".join(esc(p) for p in facts(packet))}</p>',
            steps_html(packet),
            f'<section class="reported"><h2>What\'s reported</h2><p>{text_or_gap(get(packet, "summary.reported"))}</p></section>',
            '<section class="tiles" aria-label="Decision">',
            f'<div class="tile c-{cls}"><small>Decision</small><b>{esc(label)}</b><small>{text_or_gap(note)}</small></div>']
    for key, name in (("severity", "Severity"), ("confidence", "Confidence"), ("release", "Release")):
        body.append(f'<div class="tile"><small>{name}</small><span>{text_or_gap(tiles.get(key) if isinstance(tiles, dict) else None)}</span></div>')
    body.append("</section>")
    if get(packet, "disposition.state") == "blocked":
        body += ['<section class="answer"><h2>Blocked</h2>',
                 f'<p><b>Missing:</b> {text_or_gap(get(packet, "disposition.missing_input"))}. '
                 f'<b>Who can supply it:</b> {text_or_gap(get(packet, "disposition.owner"))}.</p></section>']
    else:
        body.append(f'<section class="answer"><h2>Our answer</h2><p>{text_or_gap(get(packet, "summary.answer"))}</p></section>')

    actions = items(get(packet, "summary.actions"))
    body.append(f'<h2>Needs action <span class="n">({len(actions)})</span></h2>')
    if actions:
        body.append("<table><tr><th>Action</th><th>Detail</th><th>Owner</th></tr>" + "".join(
            f'<tr><td>{text_or_gap(a.get("action"))}</td><td>{esc(a.get("detail", ""))}</td>'
            f'<td class="who">{text_or_gap(a.get("owner"))}</td></tr>' for a in actions) + "</table>")

    claims = items(get(packet, "summary.claims"))
    if claims:
        rows = []
        for i, c in enumerate(claims, 1):
            result = c.get("result")
            tag = (f'<span class="tag c-{RESULT_TAGS[result]}">{esc(result)}</span>' if result in RESULT_TAGS
                   else f'<span class="gap">{GAP}</span>')
            rows.append(f"<tr><td>{i}</td><td>{text_or_gap(c.get('text'))}</td><td>{tag}</td></tr>")
        body.append(f'<h2>Claims <span class="n">({len(claims)})</span></h2>'
                    "<table><tr><th>#</th><th>Claim</th><th>Result</th></tr>" + "".join(rows) + "</table>")

    poa = get(packet, "summary.poa")
    if isinstance(poa, dict):
        blocks = "".join(
            f'<div class="poa"><h3>{name}<button class="copy" type="button">Copy</button></h3>'
            f'<p>{esc(poa.get(key) or "needs human confirmation")}</p></div>' for key, name in POA_FIELDS)
        body.append(f'<details class="block"><summary>Plan of Action draft</summary><div class="inner">{blocks}</div></details>')
    for path, name in (("summary.open_questions", "Open questions"), ("summary.why", "Why we decided this")):
        entries = get(packet, path)
        if isinstance(entries, list) and entries:
            lis = "".join(
                f"<li>{esc(e.get('question', ''))} <span class=\"who\">({text_or_gap(e.get('owner'))})</span></li>"
                if isinstance(e, dict) else f"<li>{esc(e)}</li>" for e in entries[:3 if path.endswith("why") else None])
            body.append(f'<details class="block"><summary>{name}</summary><div class="inner"><ul>{lis}</ul></div></details>')
    links = [(get(packet, "links.agent_spec"), "Fix spec for agents"), (get(packet, "links.evidence"), "Full evidence")]
    body.append('<nav class="links">' + "".join(
        f'<a href="{esc(href)}">{name}</a>' for href, name in links if isinstance(href, str) and href) + "</nav>")
    return page(f"{title_of(packet)} (IcM {icm})", "".join(body), COPY_JS if isinstance(poa, dict) else "")


def inbox_row(packet):
    icm = get(packet, "case.icm_id", "?")
    label, cls = state_of(packet)
    actions = items(get(packet, "summary.actions"))
    first = actions[0] if actions else {}
    next_html = (f'{text_or_gap(first.get("action"))}<span class="sub">{text_or_gap(first.get("owner"))}</span>'
                 if actions else f'{esc(step_label(packet))}')
    highlights = [h for h in (get(packet, "summary.highlights") or []) if isinstance(h, str)][:3]
    more = (f'<p><b>What\'s reported:</b> {text_or_gap(get(packet, "summary.reported"))}</p>'
            + (f"<ul>{''.join(f'<li>{esc(h)}</li>' for h in highlights)}</ul>" if highlights else "")
            + f'<p class="sub">{esc(step_label(packet))}</p><a href="case-{esc(icm)}.html">Case page</a>')
    return (f'<details class="case"><summary><span class="chip c-{cls}">{esc(label)}</span>'
            f'<span class="line"><strong>{esc(title_of(packet))}</strong>'
            f'<span class="sub">{esc(", ".join(facts(packet)))}</span></span>'
            f'<span class="next">{next_html}</span><span class="caret" aria-hidden="true">&rsaquo;</span>'
            f'</summary><div class="more">{more}</div></details>')


def inbox(packets, shift_name):
    counts = {s: 0 for s in STATES}
    for p in packets:
        state = get(p, "disposition.state")
        if state in counts:
            counts[state] += 1
    running = len(packets) - sum(counts.values())
    tiles = "".join(f'<div class="tile c-{STATES[s][1]}"><b>{counts[s]}</b><span>{STATES[s][0]}</span></div>'
                    for s in STATES)
    groups = {"Needs you": [], "Waiting on others": [], "In progress": []}
    for p in packets:
        if get(p, "disposition.state") not in STATES:
            groups["In progress"].append(p)
        else:
            groups["Needs you" if needs_you(p) else "Waiting on others"].append(p)
    body = [f'<header><h1>MSRC on-call</h1><span class="meta">Shift {esc(shift_name)}, {len(packets)} cases'
            f'{f", {running} in progress" if running else ""}</span></header>',
            f'<section class="tiles" aria-label="Decisions">{tiles}</section>']
    for name, members in groups.items():
        if members:
            body.append(f'<h2>{name} <span class="n">({len(members)})</span></h2>'
                        + "".join(inbox_row(p) for p in members))
    if not packets:
        body.append("<p>No case packets in this shift yet.</p>")
    return page(f"MSRC shift {shift_name}", "".join(body))


def load_packets(shift):
    packets, errors = [], []
    for path in sorted((shift / "packets").glob("*.json")):
        try:
            packet = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as err:
            errors.append(f"{path.name}: {err}")
            continue
        if isinstance(packet, dict) and get(packet, "case.icm_id"):
            packets.append(packet)
        else:
            errors.append(f"{path.name}: not a case packet")
    return packets, errors


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("shift_dir")
    args = parser.parse_args()
    shift = Path(args.shift_dir).expanduser().resolve()
    if any((p / ".git").exists() for p in [shift, *shift.parents]):
        print("ERROR: shift folder must be outside Git checkouts (reports are private)", file=sys.stderr)
        return 1
    packets, errors = load_packets(shift)
    out = shift / "report"
    out.mkdir(parents=True, exist_ok=True)
    (out / "index.html").write_text(inbox(packets, shift.name.replace("_to_", " to ")), encoding="utf-8")
    for packet in packets:
        icm = str(get(packet, "case.icm_id"))
        if icm.isdigit():
            (out / f"case-{icm}.html").write_text(case_page(packet), encoding="utf-8")
    print(json.dumps({"report": str(out / "index.html"), "cases": len(packets), "skipped": errors}, indent=2))
    return 2 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
