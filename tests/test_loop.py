"""Comments, the owner's notifications, the feedback loop (re-read,
reopen, flux, fold), lock, the index links and the private copy."""

import json

from pocket_alembic.loop import before_reopen, split_question_text

from tests.test_page import ServerCase
from tests.util import AgentCase


def reopen_q1(why="The new source says budgets must include tax.", src="src-3"):
    return {
        "replies": [],
        "changes": [
            {
                "op": "reopen",
                "qid": "q1-budget-cap",
                "from": src,
                "why": why,
                "question": "What is the most you want to spend, tax included?",
                "options": {"A": "Up to $12 with tax", "B": "Up to $50"},
                "pick": "A",
                "why_pick": "Tax pushes $10 to about $12.",
            }
        ],
    }


class Comments(AgentCase):
    def test_a_comment_gets_an_agent_reply_in_its_thread(self):
        aid, _, _ = self.create()
        cid = self.agent.add_comment(
            aid, "source:1", "Is this page current?", "Sam"
        )
        cs = self.agent.alembic_json(aid, "viewer")["comments"]
        self.assertEqual([c["id"] for c in cs], [cid, "c2"])
        reply = cs[1]
        self.assertEqual(reply["by"], "Alembic")
        self.assertTrue(reply["agent"])
        self.assertEqual(reply["reply_to"], cid)
        self.assertEqual(reply["on"], {"kind": "source", "ref": "1"})
        src = self.agent.alembic_json(aid, "viewer")["sources"][0]
        self.assertEqual([c["by"] for c in src["comments"]], ["Sam", "Alembic"])
        self.assertEqual(self.world.rereads_seen, 1)

    def test_comment_targets_are_checked_and_nobody_signs_as_the_agent(self):
        aid, _, _ = self.create()
        for bad in (
            "source:9",
            "question:nope",
            "node:ghost",
            "elsewhere:1",
            "",
        ):
            with self.assertRaises(ValueError):
                self.agent.add_comment(aid, bad, "hi", "Sam")
        cur = self.agent.alembic_json(aid, "owner")["interview"]["current"]
        self.agent.add_comment(
            aid, f"question:{cur['qid']}", "Why ask?", "alembic"
        )
        c = self.a(aid)["comments"][0]
        self.assertEqual(c["by"], "guest")
        q = self.agent.alembic_json(aid, "owner")["interview"]["current"]
        self.assertEqual([x["by"] for x in q["comments"]], ["guest", "Alembic"])

    def test_owner_notifications_count_and_clear(self):
        aid, _, _ = self.create()
        self.agent.add_comment(
            aid, "source:1", "One", "Sam", role="contributor"
        )
        self.agent.add_source(
            aid, "https://example.net/c", "Kim", role="contributor"
        )
        self.agent.add_detail(aid, "owner's own note", "owner", role="owner")
        n = self.agent.alembic_json(aid, "owner")["notifications"]
        # Sam's comment, the agent's reply, Kim's source. Not the owner's note.
        self.assertEqual(n["unread"], 3)
        self.assertEqual(
            n["summary"], "3 new: 1 comment, 1 source, 1 agent reply"
        )
        self.assertIsNone(
            self.agent.alembic_json(aid, "viewer")["notifications"]
        )
        self.agent.mark_read(aid)
        n = self.agent.alembic_json(aid, "owner")["notifications"]
        self.assertEqual((n["unread"], n["summary"]), (0, ""))
        self.assertEqual(len(n["items"]), 3)


class Loop(AgentCase):
    def test_a_new_source_reopens_a_question_with_history_and_flux(self):
        aid, _, _ = self.create()
        self.answer(aid, letter="B")  # q1 answered: Up to $10
        v_before = self.a(aid)["plan_version"]
        self.world.reread_replies.append(reopen_q1())
        self.agent.add_source(
            aid, "https://example.net/tax", "Kim", role="contributor"
        )
        j = self.agent.alembic_json(aid, "owner")
        self.assertEqual(j["stage"], "flux")
        cur = j["interview"]["current"]
        self.assertEqual(cur["qid"], "q1-budget-cap")
        self.assertEqual(cur["status"], "reopened")
        self.assertEqual(
            cur["text"], "What is the most you want to spend, tax included?"
        )
        h = cur["history"][-1]
        self.assertEqual(h["rev"], 1)
        self.assertEqual(h["answer_before"], "B: Up to $10")
        self.assertTrue(
            h["text_before"].startswith(
                "What is the most you want to spend on this?"
            )
        )
        self.assertEqual(
            h["why_changed"], "The new source says budgets must include tax."
        )
        self.assertEqual(h["by_source_url"], "https://example.net/tax")
        self.assertEqual(j["changes"][0]["qid"], "q1-budget-cap")
        # The loop folded at once: a new plan version and a checkpoint.
        self.assertEqual(j["plan"]["version"], v_before + 1)
        self.assertTrue(j["versions"][-1]["name"].endswith("-flux"))
        self.assertEqual(j["loop"]["unfolded"], 0)
        # q2 (open before) waits behind the reopened question.
        self.assertIn(
            "q2-audience", [q["qid"] for q in j["interview"]["queued"]]
        )
        # Answering the reopened question ends the flux.
        self.answer(aid, letter="A")
        j = self.agent.alembic_json(aid, "owner")
        self.assertEqual(j["stage"], "interview")
        self.assertEqual(j["interview"]["current"]["qid"], "q2-audience")

    def test_no_change_means_no_fold_until_the_owner_folds(self):
        aid, _, _ = self.create()
        v = self.a(aid)["plan_version"]
        self.agent.add_detail(
            aid, "The plot gets full sun.", "Kim", role="contributor"
        )
        j = self.agent.alembic_json(aid, "owner")
        self.assertEqual(j["plan"]["version"], v)
        self.assertEqual(j["loop"]["unfolded"], 1)
        self.agent.fold(aid)
        j = self.agent.alembic_json(aid, "owner")
        self.assertEqual(j["plan"]["version"], v + 1)
        self.assertEqual(j["loop"]["unfolded"], 0)
        self.assertIn("Note from Kim", j["plan"]["text"])
        with self.assertRaises(ValueError):
            self.agent.fold(aid)  # nothing new

    def test_one_reread_per_batch_and_a_daily_cap(self):
        aid, _, _ = self.create()
        a = self.a(aid)
        with self.agent.lock:  # two events land before the loop runs
            self.agent._event(a, "note", "note-x", "x", by="Kim")
            self.agent._event(a, "note", "note-y", "y", by="Kim")
        self.agent.run_pending(aid)
        self.assertEqual(self.world.rereads_seen, 1)
        self.agent.cfg.rereads_per_alembic_day = 1
        self.agent.add_detail(aid, "a third", "Kim")
        self.assertEqual(self.world.rereads_seen, 1)  # capped: no call

    def test_a_bad_reread_reply_changes_nothing_and_never_sticks(self):
        aid, _, _ = self.create()
        self.answer(aid, letter="B")
        self.world.reread_replies.append(
            {"changes": [{"op": "reopen", "qid": "q1-budget-cap"}]}  # no why
        )
        self.agent.add_comment(aid, "source:1", "hmm", "Sam")
        a = self.a(aid)
        self.assertEqual(a["stage"], "interview")
        self.assertFalse(a["stuck"])
        self.assertTrue(a["comments"][-1]["agent"])  # still answered

    def test_split_and_before_reopen(self):
        self.assertEqual(
            split_question_text("How? A: Gas. B: Battery. C: Lever."),
            ("How?", {"A": "Gas", "B": "Battery", "C": "Lever"}),
        )
        q = {
            "qid": "IQ-03",
            "text": "New?",
            "options": {"A": "x", "B": "y"},
            "pick": "A",
            "status": "reopened",
            "answer": None,
            "answer_letter": None,
            "history": [
                {
                    "text_before": "Power? A: Gas generator. B: Battery.",
                    "answer_before": "A: Gas generator",
                }
            ],
        }
        old = before_reopen(q)
        self.assertEqual(
            (old["text"], old["status"], old["answer"], old["answer_letter"]),
            ("Power?", "answered", "Gas generator", "A"),
        )
        self.assertEqual(old["history"], [])


class Lock(ServerCase):
    def test_lock_makes_every_write_post_refuse(self):
        aid, ok, _ = self.create()
        self.answer(aid, letter="B")
        cookie = self.key_cookie(aid, ok)
        self.agent.set_locked(aid, True)
        node = self.a(aid)["plan_graph"]["nodes"][0]["id"]
        for action, form in [
            ("source", {"url": "https://example.net/z"}),
            ("detail", {"text": "late"}),
            ("comment", {"on": "source:1", "text": "late"}),
            ("fold", {}),
            ("node", {"node": node, "done": "1"}),
            ("answer", {"qid": "q2-audience", "letter": "A"}),
        ]:
            status, body, _ = self.post(f"/a/{aid}/{action}", form, cookie)
            self.assertEqual(status, 409, (action, body))
        self.assertEqual(self.a(aid)["stage"], "locked")


class Index(AgentCase):
    def test_links_from_shared_sources_and_never_a_private_one(self):
        x, _, _ = self.create(
            links=["https://example.com/shared", "https://one.example.org/a"],
            visibility="public",
        )
        y, _, _ = self.create(
            links=["https://example.com/shared/"], visibility="public"
        )
        z, _, _ = self.create(
            links=["https://two.example.org/b"], visibility="public"
        )
        p, _, _ = self.create(
            links=["https://example.com/shared"], visibility="private"
        )
        j = self.agent.index_json()
        self.assertNotIn(p, json.dumps(j))
        links = {(lk["source"], lk["target"]): lk for lk in j["links"]}
        self.assertEqual(links[(x, y)]["kind"], "source")
        self.assertEqual(
            links[(x, y)]["shared"], ["https://example.com/shared"]
        )
        self.assertEqual(links[(x, z)]["kind"], "domain")
        self.assertEqual(links[(x, z)]["shared"], ["example.org"])
        self.assertNotIn((y, z), links)
        node = next(n for n in j["nodes"] if n["id"] == x)
        self.assertEqual((node["sources"], node["answers"]), (2, 0))


class Eject(ServerCase):
    def test_eject_routes_are_downloads_and_visibility_checked(self):
        aid, ok, _ = self.create()
        self.answer(aid, letter="B")
        status, _, _ = self.get(f"/a/{aid}/plan.md")
        self.assertEqual(status, 404)  # private, no key
        cookie = self.key_cookie(aid, ok)
        status, body, h = self.get(f"/a/{aid}/plan.md", cookie)
        self.assertEqual(status, 200)
        self.assertIn("attachment", h["Content-Disposition"])
        self.assertIn("Check: ", body)
        status, body, _ = self.get(f"/a/{aid}/plan.json", cookie)
        self.assertEqual(json.loads(body)["order"][0], "step-1")


class CopyRoute(ServerCase):
    def test_who_may_copy(self):
        priv, pok, pck = self.create()
        pub, uok, _ = self.create(visibility="public")
        owner_priv = self.key_cookie(priv, pok)
        contrib = self.key_cookie(priv, pck)
        self.assertEqual(self.post(f"/a/{priv}/copy", {}, owner_priv)[0], 403)
        self.assertEqual(self.post(f"/a/{priv}/copy", {}, contrib)[0], 403)
        status, html, _ = self.follow(
            self.post(f"/a/{pub}/copy", {}, self.key_cookie(pub, uok))
        )
        self.assertEqual(status, 200)
        self.assertIn("shown once", html)
        admin = {"Cookie": f"alembic_admin={self.app.cookie_value()}"}
        self.assertEqual(self.post(f"/a/{priv}/copy", {}, admin)[0], 303)
        copies = [
            a for a in self.agent.alembics.values() if a.get("copied_from")
        ]
        self.assertEqual(len(copies), 2)
        self.assertTrue(all(a["visibility"] == "private" for a in copies))


class WorkingCue(AgentCase):
    # Lab 11-29: a slow first step showed no cue on the page.
    def test_loop_working_names_the_next_step_unless_stuck_or_paused(self):
        aid, _, _ = self.create()
        a = self.a(aid)
        a["pending"], a["stuck"], a["paused"] = [], "", None
        self.assertEqual(self.agent.alembic_json(aid, "owner")["loop"]["working"], "")
        a["pending"] = ["ask"]
        self.assertEqual(self.agent.alembic_json(aid, "viewer")["loop"]["working"], "ask")
        a["stuck"] = "ask"
        self.assertEqual(self.agent.alembic_json(aid, "owner")["loop"]["working"], "")
        a["stuck"], a["paused"] = "", "budget"
        self.assertEqual(self.agent.alembic_json(aid, "owner")["loop"]["working"], "")
