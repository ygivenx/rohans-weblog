"""Weekly coverage rules shared by search, selection and both writing paths."""

import re
from collections import defaultdict, deque
from datetime import date
from textwrap import shorten

GEM_LIMIT = 100
TOPICS = {
    "agents": "Agents & MCP",
    "models": "AI & ML",
    "evals": "Evaluation & retrieval",
    "devtools": "Developer tools",
    "infrastructure": "Infrastructure",
    "databases": "Databases",
    "languages": "Programming languages",
    "science": "Scientific computing",
    "hardware": "Hardware",
    "experimental": "Experimental",
}
ENGINEERING_TERMS = {
    "databases": "database databases dbms postgres postgresql sqlite sql storage query-engine columnar olap redis indexing search-engine key-value",
    "languages": "compiler compilers interpreter programming-language language-server transpiler typechecker parser llvm jit bytecode wasm runtime",
    "hardware": "hardware robotics robot microcontroller embedded firmware fpga verilog microcontrollers arduino sensor pcb riscv rtl",
    "science": "scientific simulation simulations physics astronomy numerical mathematics math scientific-computing solver linear-algebra visualization chemistry computational",
    "infrastructure": "infrastructure networking distributed container containers kubernetes observability monitoring tracing telemetry deployment proxy docker gateway orchestration network cloud serverless filesystem virtualization sandbox microvm linux kernel",
    "experimental": "experimental prototype experiment emulator emulation creative-coding procedural graphics renderer graphics-programming",
    "devtools": "development tooling developer-tools devtools debugging developer debugger git sdk testing tests linter library build-tool terminal editor cli profiler lsp formatter package-manager automation framework",
}
SLOTS = (
    "The Big Shift",
    "What Shipped",
    "Hidden Gems",
    "The Rabbit Hole",
    "From the Archive",
)
RADAR = "On My Radar"


def engineering_topic(repo):
    topics = {t.lower() for t in repo.topics}
    tokens = set(
        re.findall(
            r"[a-z0-9]+(?:-[a-z0-9]+)*",
            f"{repo.name} {repo.description} {' '.join(topics)}".lower(),
        )
    )
    tokens.update(part for token in list(tokens) for part in token.split("-"))
    scores = {}
    for topic, terms in ENGINEERING_TERMS.items():
        words = set(terms.split())
        scores[topic] = len(words & tokens) + 2 * len(words & topics)
    return max(scores, key=scores.get) if any(scores.values()) else ""


def in_week_discussions(repo):
    return [
        d
        for d in repo.hackerstack_discussions
        if isinstance(d, dict) and d.get("in_window") and d.get("url")
    ]


def release_notes(repo):
    """Keep the full excerpt bounded at collection, including later upgrade notes."""
    return repo.latest_release_body if repo.weekly_event == "Release" else ""


def order_for_enrichment(repos):
    """Reserve inspection capacity before the README and release fetch budget runs out."""
    pools = defaultdict(deque)
    # Most repositories tie before we fetch files. Keep GitHub's discovery
    # order within each pool so the budget isn't spent on alphabetical owners.
    for r in sorted(repos, key=lambda r: -r.deterministic_score):
        if r.exclusion_reason:
            continue
        if r.is_watchlist:
            bucket = "watch"
        elif not r.weekly_event:
            bucket = "established"
        else:
            bucket = "small" if r.stars < GEM_LIMIT else "other"
        pools[bucket].append(r)
    result = []
    while any(pools.values()):
        for name in ("small", "other", "established", "watch", "small", "other"):
            if pools[name]:
                result.append(pools[name].popleft())
    return result


def assign_slots(selected):
    if not selected:
        return
    ordered = sorted(selected, key=lambda r: (-r.score, r.canonical_key))
    for r in ordered:
        r.is_lead = False
        r.depth = "brief"
        r.slot = "From the Archive" if r.major_release_return else ""
    fresh = [r for r in ordered if not r.slot]
    if not fresh:
        return
    lead = fresh.pop(0)
    lead.slot = "The Big Shift"
    lead.is_lead = True
    lead.depth = "feature"
    gems = [r for r in fresh if r.stars < GEM_LIMIT and not r.is_watchlist][:3]
    for r in gems:
        r.slot = "Hidden Gems"
    remaining = [r for r in fresh if not r.slot]
    # A technical feature needs actual material to unpack.
    deep = [
        r
        for r in remaining
        if r.readme_dossier.get("architecture")
        or r.readme_excerpt
        or r.latest_release_body
    ]
    if deep:
        rabbit = max(
            deep,
            key=lambda r: (
                bool(r.readme_dossier.get("architecture")),
                r.substance_score,
                r.score,
            ),
        )
        rabbit.slot = "The Rabbit Hole"
        rabbit.depth = "feature"
    for r in remaining:
        if not r.slot:
            r.slot = "What Shipped" if r.weekly_event != "Discussion" else RADAR


def why_now(repo):
    if repo.weekly_event == "Release":
        return f"Released {repo.latest_release_tag} on {repo.weekly_date}"
    if repo.weekly_event == "Discussion":
        return f"Discussed on {in_week_discussions(repo)[0]['source']} on {repo.weekly_date}"
    if repo.weekly_event == "Launch":
        return f"Repository created on {repo.weekly_date}"
    return ""


def timeline(repo, clean):
    events = []
    for label, stamp, detail in [
        ("Repository created", repo.created_at, repo.full_name),
        ("Release", repo.latest_release_published_at, repo.latest_release_tag),
        *(
            (d["source"], d["date"], d.get("title") or repo.full_name)
            for d in in_week_discussions(repo)
        ),
    ]:
        try:
            day = date.fromisoformat(stamp[:10])
        except (ValueError, TypeError):
            continue
        if (
            detail
            and day.isoformat() <= repo.weekly_date
            and clean(detail, max_len=250)
        ):
            detail = clean(detail, max_len=250).replace("<", "‹").replace(">", "›")
            events.append(
                (day, {"label": f"{day.isoformat()} · {label}", "detail": detail})
            )
    if len(events) >= 2:
        return {
            "kind": "timeline",
            "title": "Project timeline",
            "rows": [v for _, v in sorted(events, key=lambda pair: pair[0])],
        }


def organize(payload, selected, clean):
    """Keep role, topic and dated evidence independent of model-authored prose."""
    if any(not r.slot for r in selected):
        assign_slots(selected)
    projects = {r.canonical_key: r for r in selected}
    groups = defaultdict(list)
    for section in payload["sections"]:
        for item in section["items"]:
            repo = projects[item["repo_key"]]
            item["kicker"] = TOPICS[repo.section]
            item["repo_meta"].update(
                topic=repo.section,
                weekly_event=repo.weekly_event,
                weekly_date=repo.weekly_date,
                why_now=clean(why_now(repo), max_len=180),
            )
            if repo.slot == "The Rabbit Hole":
                visual = timeline(repo, clean)
                if visual:
                    item["explainer"] = visual
            groups[repo.slot].append(item)
    sections = []
    for heading in (*SLOTS, RADAR):
        if groups[heading]:
            items = sorted(
                groups[heading], key=lambda i: -projects[i["repo_key"]].score
            )
            sections.append({"heading": heading, "items": items})
    payload["sections"] = sections
    blurbs = {c["title"].lower(): c["blurb"] for c in payload["top_stories"]}
    payload["top_stories"] = []
    for section in sections[:3]:
        story = section["items"][0]
        meta = story["repo_meta"]
        blurb = (
            blurbs.get(story["repo_key"])
            or story.get("dek")
            or meta.get("what_changed")
            or meta["why_now"]
        )
        payload["top_stories"].append(
            {
                "title": story["title"],
                "section": section["heading"],
                "blurb": shorten(blurb, width=160, placeholder="…"),
            }
        )
    return payload
