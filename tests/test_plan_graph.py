"""The plan graph: validation (cycles, unknown ids, missing checks),
dependency order, traversal and the two eject formats."""

import json
import unittest

from pocket_alembic.plangraph import (
    NO_CHECK,
    registered_domain,
    topo_order,
    validate_graph,
)

from tests.util import AgentCase

SRC = ["https://example.com/a", "https://example.org/b"]


def node(i, check="a reading anyone can repeat", **kw):
    return dict({"id": i, "label": f"Step {i}", "check": check}, **kw)


class Validate(unittest.TestCase):
    def test_a_cycle_is_broken_and_reported(self):
        g, repairs = validate_graph(
            {
                "nodes": [node("a"), node("b"), node("c")],
                "edges": [
                    {"source": "a", "target": "b"},
                    {"source": "b", "target": "c"},
                    {"source": "c", "target": "a"},  # closes the loop
                ],
            }
        )
        self.assertEqual(
            g["edges"],
            [{"source": "a", "target": "b"}, {"source": "b", "target": "c"}],
        )
        self.assertTrue(any("cycle" in r for r in repairs))
        self.assertEqual(topo_order(g), ["a", "b", "c"])

    def test_unknown_ids_self_loops_and_duplicates_are_dropped(self):
        g, repairs = validate_graph(
            {
                "nodes": [node("a"), node("b")],
                "edges": [
                    {"source": "a", "target": "ghost"},
                    {"source": "a", "target": "a"},
                    {"source": "a", "target": "b"},
                    {"source": "a", "target": "b"},
                ],
            }
        )
        self.assertEqual(g["edges"], [{"source": "a", "target": "b"}])
        self.assertEqual(len(repairs), 3)

    def test_missing_check_is_flagged_and_never_done(self):
        g, repairs = validate_graph(
            {"nodes": [node("a", check="", done=True)], "edges": []},
            trust_done=True,
        )
        n = g["nodes"][0]
        self.assertEqual(n["check"], NO_CHECK)
        self.assertTrue(n["check_missing"])
        self.assertFalse(n["done"])
        self.assertTrue(repairs)

    def test_model_done_is_ignored_unless_trusted(self):
        raw = {"nodes": [node("a", done=True)], "edges": []}
        self.assertFalse(validate_graph(raw)[0]["nodes"][0]["done"])
        self.assertTrue(
            validate_graph(raw, trust_done=True)[0]["nodes"][0]["done"]
        )

    def test_sources_must_be_captured_and_s_refs_map_to_urls(self):
        g, repairs = validate_graph(
            {
                "nodes": [
                    node(
                        "a",
                        sources=[
                            "S2",
                            "https://example.com/a/",
                            "https://elsewhere.example.net/x",
                        ],
                    )
                ]
            },
            SRC,
        )
        self.assertEqual(g["nodes"][0]["sources"], [SRC[1], SRC[0]])
        self.assertTrue(any("never captured" in r for r in repairs))

    def test_duplicate_ids_renamed_and_empty_graph_refused(self):
        g, _ = validate_graph({"nodes": [node("a"), node("a")]})
        self.assertEqual([n["id"] for n in g["nodes"]], ["a", "a-2"])
        with self.assertRaises(ValueError):
            validate_graph({"nodes": []})
        with self.assertRaises(ValueError):
            validate_graph({"nodes": [{"check": "x"}]})
        with self.assertRaises(ValueError):
            validate_graph(["not", "an", "object"])

    def test_registered_domain(self):
        self.assertEqual(
            registered_domain("https://en.wikipedia.org/wiki/X"),
            "wikipedia.org",
        )
        self.assertEqual(
            registered_domain("https://www.example.co.uk/a"), "example.co.uk"
        )


FIXED_PLAN = {
    "text": "Goal: a garden.\n\nSteps:\n1. Test soil.\n2. Plant.",
    "nodes": [
        # Listed out of order on purpose: the eject follows the edges.
        {
            "id": "plant",
            "label": "Plant the beds",
            "check": "Photo of 3 planted beds",
            "sources": ["S2"],
            "answers": ["q1-budget-cap"],
            "group": "Grow",
        },
        {
            "id": "soil",
            "label": "Test the soil",
            "check": "Lab sheet shows pH 6 to 7",
            "sources": ["S1"],
            "group": "Know",
        },
        {
            "id": "beds",
            "label": "Build beds",
            "check": "Receipt for lumber",
            "sources": [],
            "group": "Build",
        },
    ],
    "edges": [
        {"source": "soil", "target": "beds"},
        {"source": "beds", "target": "plant"},
        {"source": "plant", "target": "soil"},  # a cycle the model slipped in
        {"source": "soil", "target": "nowhere"},
    ],
}


class AgentPlan(AgentCase):
    def planned(self):
        aid, _, _ = self.create()
        self.world.plan_replies.append(json.dumps(FIXED_PLAN))
        self.answer(aid, letter="B")
        return aid

    def test_traversal_json_parents_children_sources_answers(self):
        aid = self.planned()
        p = self.agent.alembic_json(aid, "viewer")["plan"]
        self.assertEqual(p["order"], ["soil", "beds", "plant"])
        t = p["traverse"]
        self.assertEqual(t["beds"]["parents"], ["soil"])
        self.assertEqual(t["beds"]["children"], ["plant"])
        self.assertEqual(t["soil"]["parents"], [])  # the cycle edge is gone
        src = t["plant"]["sources"][0]
        self.assertEqual(src["url"], "https://example.org/b")
        self.assertEqual(
            src["raw"]["html"], f"/a/{aid}/sources/2-example-org-b.html"
        )
        self.assertEqual(t["plant"]["answers"][0]["qid"], "q1-budget-cap")
        self.assertEqual(t["plant"]["answers"][0]["answer"], "Up to $10")
        self.assertTrue(any("cycle" in r for r in p["repairs"]))
        self.assertTrue(any("unknown" in r for r in p["repairs"]))

    def test_eject_md_follows_dependencies_and_lists_every_check(self):
        aid = self.planned()
        md = self.agent.eject(aid, "md")
        pos = [md.index(f"`{nid}`") for nid in ("soil", "beds", "plant")]
        self.assertEqual(pos, sorted(pos))
        for check in (
            "Lab sheet shows pH 6 to 7",
            "Receipt for lumber",
            "Photo of 3 planted beds",
        ):
            self.assertIn(f"Check: {check}", md)
        self.assertIn("Source: https://example.com/a", md)
        self.assertIn("After: 1 `soil`", md)
        j = self.agent.eject(aid, "json")
        self.assertEqual(j["order"], ["soil", "beds", "plant"])
        self.assertEqual(
            {n["id"] for n in j["nodes"]}, {"soil", "beds", "plant"}
        )

    def test_owner_marks_a_node_done_and_it_survives_the_next_plan(self):
        aid = self.planned()
        self.agent.mark_node(aid, "soil", True)
        node = lambda: next(  # noqa: E731
            n for n in self.a(aid)["plan_graph"]["nodes"] if n["id"] == "soil"
        )
        self.assertTrue(node()["done"])
        self.assertEqual(node()["check"], "Lab sheet shows pH 6 to 7")
        self.world.plan_replies.append(json.dumps(FIXED_PLAN))
        self.answer(aid, letter="A")
        self.assertTrue(node()["done"])
        with self.assertRaises(ValueError):
            self.agent.mark_node(aid, "ghost", True)

    def test_unusable_plan_json_retries_then_keeps_text_only(self):
        aid, _, _ = self.create(links=[])
        self.world.plan_replies += ["no json here"] * 3
        self.answer(aid, letter="B")
        a = self.a(aid)
        self.assertEqual(a["plan_graph"], {"nodes": [], "edges": []})
        self.assertIn("no usable map", " ".join(a["plan_repairs"]))
        self.assertEqual(
            self.agent.plan_text(aid, a["plan_version"]).strip(), "no json here"
        )
