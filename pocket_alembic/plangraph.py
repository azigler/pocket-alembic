"""The plan as a graph: validate it, order it, walk it, eject it.

A plan graph is
  {"nodes": [{"id", "label", "done", "check", "sources": [url], "group",
              "answers": [qid]}],
   "edges": [{"source", "target"}]}
An edge source -> target means "target depends on source": do the source
first.

The model writes the graph, so nothing in it is trusted:
  * a node needs an id and a label; ids are made URL-safe and unique;
  * a node with no check is kept, flagged "check_missing", and its check
    says so: it can never show as done until it has one;
  * a node's sources must be URLs this Alembic captured ([S<n>] refs are
    mapped to them); any other link is dropped;
  * a node's answers must be question ids this Alembic has;
  * an edge to an unknown id, a self-loop or a duplicate is dropped;
  * an edge that would close a cycle is dropped (first come, first kept);
  * the model's "done" is ignored unless trust_done (the seed loader,
    whose plans are fixtures); the owner marks a node done on the page;
  * a graph with no valid node is refused (ValueError).
Every repair is reported in the returned list, so the log can say it.
"""

import re
import urllib.parse

MAX_NODES = 40
MAX_EDGES = 120
LABEL_MAX = 160
CHECK_MAX = 300
GROUP_MAX = 40
NO_CHECK = (
    "No check given yet. Define how we know this is done before marking it."
)

# Second-level public suffixes common enough to matter for "same site".
_TWO_LEVEL = {
    "co.uk",
    "org.uk",
    "ac.uk",
    "gov.uk",
    "com.au",
    "net.au",
    "org.au",
    "co.nz",
    "co.jp",
    "com.br",
    "co.in",
    "github.io",
    "fly.dev",
}


def node_id(raw, fallback):
    s = re.sub(r"[^a-z0-9]+", "-", str(raw or "").lower()).strip("-")[:40]
    return s.strip("-") or fallback


def url_key(url):
    """A URL normalized for "the same source": scheme and host lowercased,
    no fragment, no trailing slash, no leading www."""
    p = urllib.parse.urlparse((url or "").strip())
    host = re.sub(r"^www\.", "", p.netloc.lower())
    path = p.path.rstrip("/")
    q = ("?" + p.query) if p.query else ""
    return f"{host}{path}{q}"


def registered_domain(url):
    host = re.sub(
        r"^www\.", "", urllib.parse.urlparse(url or "").netloc.lower()
    )
    host = host.split(":")[0]
    parts = [x for x in host.split(".") if x]
    if len(parts) <= 2:
        return ".".join(parts)
    if ".".join(parts[-2:]) in _TWO_LEVEL:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _would_cycle(adj, source, target):
    """True when target already reaches source (so source -> target closes a loop)."""
    seen, stack = set(), [target]
    while stack:
        x = stack.pop()
        if x == source:
            return True
        if x in seen:
            continue
        seen.add(x)
        stack.extend(adj.get(x, ()))
    return False


def validate_graph(raw, source_urls=(), qids=(), trust_done=False):
    """Return (graph, repairs). Raise ValueError when nothing usable is left."""
    repairs = []
    if not isinstance(raw, dict):
        raise ValueError("the plan graph is not an object")
    raw_nodes = raw.get("nodes")
    if not isinstance(raw_nodes, list) or not raw_nodes:
        raise ValueError("the plan graph has no nodes")
    by_ref = {}
    for n, u in enumerate(source_urls, start=1):
        by_ref[f"s{n}"] = u
        by_ref[url_key(u)] = u
    qset = set(qids)
    nodes, ids, rename = [], set(), {}
    for i, rn in enumerate(raw_nodes):
        if len(nodes) >= MAX_NODES:
            repairs.append(f"dropped nodes past {MAX_NODES}")
            break
        if not isinstance(rn, dict):
            repairs.append(f"dropped node {i + 1}: not an object")
            continue
        label = re.sub(r"\s+", " ", str(rn.get("label") or "")).strip()
        rid = str(rn.get("id") or "").strip()
        if not label and not rid:
            repairs.append(f"dropped node {i + 1}: no id and no label")
            continue
        nid = node_id(rid or label, f"n{i + 1}")
        base, k = nid, 2
        while nid in ids:
            nid = f"{base}-{k}"
            k += 1
        if nid != base:
            repairs.append(f"renamed a duplicate id {base} to {nid}")
        if rid and rid not in rename:
            rename[rid] = nid
        rename.setdefault(nid, nid)
        ids.add(nid)
        check = re.sub(r"\s+", " ", str(rn.get("check") or "")).strip()[
            :CHECK_MAX
        ]
        node = {
            "id": nid,
            "label": (label or rid)[:LABEL_MAX],
            "done": bool(rn.get("done")) if trust_done else False,
            "check": check or NO_CHECK,
            "sources": [],
            "group": re.sub(r"\s+", " ", str(rn.get("group") or "")).strip()[
                :GROUP_MAX
            ],
            "answers": [],
        }
        if not check:
            node["check_missing"] = True
            node["done"] = False
            repairs.append(
                f"node {nid} had no check: flagged, never done until it has one"
            )
        for s in rn.get("sources") or []:
            s = str(s).strip()
            ref = s.strip("[]").lower()
            u = by_ref.get(ref) or by_ref.get(url_key(s))
            if u and u not in node["sources"]:
                node["sources"].append(u)
            elif not u:
                repairs.append(
                    f"node {nid}: dropped a source this Alembic never captured"
                )
        for q in rn.get("answers") or []:
            q = str(q).strip()
            if q in qset and q not in node["answers"]:
                node["answers"].append(q)
        nodes.append(node)
    if not nodes:
        raise ValueError("the plan graph has no valid nodes")
    edges, adj, seen = [], {}, set()
    for e in raw.get("edges") or []:
        if len(edges) >= MAX_EDGES:
            repairs.append(f"dropped edges past {MAX_EDGES}")
            break
        if not isinstance(e, dict):
            continue
        s = rename.get(str(e.get("source", e.get("from", ""))).strip())
        t = rename.get(str(e.get("target", e.get("to", ""))).strip())
        if not s or not t:
            repairs.append("dropped an edge to an unknown node")
            continue
        if s == t or (s, t) in seen:
            repairs.append(f"dropped a self or duplicate edge {s} -> {t}")
            continue
        if _would_cycle(adj, s, t):
            repairs.append(f"dropped edge {s} -> {t}: it closed a cycle")
            continue
        seen.add((s, t))
        adj.setdefault(s, []).append(t)
        edges.append({"source": s, "target": t})
    return {"nodes": nodes, "edges": edges}, repairs


def topo_order(graph):
    """Node ids in dependency order; ties keep the graph's own order."""
    nodes = [n["id"] for n in graph.get("nodes", [])]
    pos = {nid: i for i, nid in enumerate(nodes)}
    indeg = dict.fromkeys(nodes, 0)
    kids = {nid: [] for nid in nodes}
    for e in graph.get("edges", []):
        if e["source"] in kids and e["target"] in indeg:
            kids[e["source"]].append(e["target"])
            indeg[e["target"]] += 1
    ready = sorted((n for n in nodes if indeg[n] == 0), key=pos.get)
    out = []
    while ready:
        x = ready.pop(0)
        out.append(x)
        for k in kids[x]:
            indeg[k] -= 1
            if indeg[k] == 0:
                ready.append(k)
                ready.sort(key=pos.get)
    # A cycle never passes validate_graph; belt and braces, keep the rest.
    out += [n for n in nodes if n not in out]
    return out


def traverse(graph, sources, questions, raw_link):
    """Per node: parents, children, its sources (with raw capture links)
    and the answers that shaped it. sources = the Alembic's source entries,
    questions = its question entries, raw_link(file) -> URL or None."""
    by_url = {url_key(s["url"]): s for s in sources}
    by_qid = {q["qid"]: q for q in questions}
    out = {
        n["id"]: {"parents": [], "children": []} for n in graph.get("nodes", [])
    }
    for e in graph.get("edges", []):
        if e["source"] in out and e["target"] in out:
            out[e["source"]]["children"].append(e["target"])
            out[e["target"]]["parents"].append(e["source"])
    for n in graph.get("nodes", []):
        srcs = []
        for u in n.get("sources", []):
            s = by_url.get(url_key(u))
            srcs.append(
                {
                    "url": u,
                    "n": s["n"] if s else None,
                    "title": (s or {}).get("title", ""),
                    "raw": {
                        "html": raw_link((s or {}).get("html")),
                        "md": raw_link((s or {}).get("md")),
                    },
                }
            )
        answers = []
        for qid in n.get("answers", []):
            q = by_qid.get(qid)
            if q:
                answers.append(
                    {
                        "qid": qid,
                        "text": q["text"],
                        "answer": q.get("answer"),
                        "status": q.get("status"),
                    }
                )
        out[n["id"]].update({"sources": srcs, "answers": answers})
    return out


def eject_md(a, graph, plan_text, base=""):
    """The plan as Markdown: steps in dependency order, each with its check
    and its source links. a = the Alembic's state."""
    order = topo_order(graph)
    by_id = {n["id"]: n for n in graph.get("nodes", [])}
    parents = {nid: [] for nid in by_id}
    for e in graph.get("edges", []):
        if e["target"] in parents:
            parents[e["target"]].append(e["source"])
    num = {nid: i for i, nid in enumerate(order, start=1)}
    lines = [
        f"# {a['title']}",
        "",
        f"Alembic {a['id']}, plan v{a['plan_version']}, stage {a['stage']}.",
        "",
        "## Goal",
        "",
        a["goal"]["text"].strip(),
        "",
        "## Steps, in dependency order",
        "",
    ]
    if not order:
        lines += ["(No map yet: the plan text below is all there is.)", ""]
    for nid in order:
        n = by_id[nid]
        box = "x" if n.get("done") else " "
        group = f" ({n['group']})" if n.get("group") else ""
        lines.append(f"{num[nid]}. [{box}] **{n['label']}**{group} `{nid}`")
        lines.append(f"   - Check: {n['check']}")
        if parents[nid]:
            deps = ", ".join(f"{num[p]} `{p}`" for p in parents[nid])
            lines.append(f"   - After: {deps}")
        for u in n.get("sources", []):
            lines.append(f"   - Source: {u}")
        if n.get("answers"):
            lines.append(f"   - Shaped by: {', '.join(n['answers'])}")
    answered = [q for q in a["questions"] if q.get("status") == "answered"]
    if answered:
        lines += ["", "## Answers that shaped it", ""]
        for q in answered:
            lines.append(f"- {q['qid']}: {q['text']} -> {q.get('answer')}")
    open_q = [
        q for q in a["questions"] if q.get("status") in ("open", "reopened")
    ]
    if open_q:
        lines += ["", "## Still open", ""]
        for q in open_q:
            lines.append(f"- {q['qid']} ({q['status']}): {q['text']}")
    lines += ["", "## Sources", ""]
    for s in a["sources"]:
        raw = (
            f" (raw capture: {base}/a/{a['id']}/sources/{s['html']})"
            if s.get("html")
            else ""
        )
        lines.append(f"- [S{s['n']}] {s['url']}{raw}")
    if plan_text.strip():
        lines += ["", "## The plan text", "", plan_text.strip()]
    return "\n".join(lines) + "\n"


def eject_json(a, graph, base=""):
    order = topo_order(graph)
    return {
        "id": a["id"],
        "title": a["title"],
        "goal": a["goal"]["text"],
        "stage": a["stage"],
        "plan_version": a["plan_version"],
        "order": order,
        "nodes": graph.get("nodes", []),
        "edges": graph.get("edges", []),
        "sources": [
            {
                "n": s["n"],
                "url": s["url"],
                "raw_html": f"{base}/a/{a['id']}/sources/{s['html']}"
                if s.get("html")
                else None,
            }
            for s in a["sources"]
        ],
    }
