import importlib.util
import re
import sqlite3
import unittest

from aru_serein_turns import SCHEMA, render_event_exchanges, replace_reply_links, select_exchange, visible_turns


class ReplyLinks(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA + """
            CREATE TABLE background_state(name PRIMARY KEY,value_json);
            CREATE TABLE aru_original(source,session,mid,role,text,stamp,seq);
            CREATE TABLE raw_events(source,session_id,source_event_id,role);
            CREATE TABLE aru_scope(session,allowed);
            INSERT INTO aru_scope VALUES ('s',1),('t',1);""")
        self.records = {}
        self.add("u", "user", 1)
        self.add("other", "user", 2, session="t")
        self.add("intervening", "user", 3)
        self.add("a", "assistant", 5, "gen-u")
        self.sync()

    def add(self, mid, role, seq, target=None, session="s"):
        row = dict(mid=mid, role=role, seq=seq, session=session,
                   generationId="gen-"+mid, reply_target=target)
        self.records[mid] = row
        self.db.execute("INSERT INTO aru_original VALUES ('aru',?,?,?,?,?,?)",
                        (session, mid, role, mid*400, seq, seq))
        self.db.execute("INSERT INTO raw_events VALUES ('aru',?,?,?)", (session, mid, role))

    def sync(self):
        replace_reply_links(self.db, self.records, '"sample"')

    def select(self, *mids, cutoff=100, visible=()):
        refs = [self.db.execute("SELECT * FROM aru_original WHERE mid=?", (mid,)).fetchone() for mid in mids]
        return [r["text"] for r in select_exchange(self.db, refs, cutoff, visible_turns(visible))]

    def test_both_anchors_get_the_complete_actual_reply(self):
        pair = ["u"*400, "a"*400]
        self.assertEqual(self.select("a"), pair)
        self.assertEqual(self.select("u", visible=[pair[0]]), pair)
        self.assertEqual(self.select("a", visible=[pair[0]+"\n\n<sent_at 2026-11-27 10:00>", pair[1]]), [])
        self.assertEqual(self.select("intervening"), [])
        self.assertEqual(self.select("u", cutoff=5), [])

    def test_rerolls_edits_deletion_scope_and_new_snapshot(self):
        self.add("reroll", "assistant", 6, "gen-u")
        self.sync()
        self.assertEqual(self.select("u"), [])
        self.assertEqual(self.select("u", "reroll"), ["u"*400, "reroll"*400])
        self.db.execute("UPDATE aru_original SET text='corrected' WHERE mid='u'")
        self.assertEqual(self.select("a"), ["corrected", "a"*400])
        self.db.execute("UPDATE aru_scope SET allowed=0 WHERE session='s'")
        self.assertEqual(self.select("a"), [])
        self.db.execute("UPDATE aru_scope SET allowed=1 WHERE session='s'")
        self.db.execute("DELETE FROM raw_events WHERE source_event_id='u'")
        self.assertEqual(self.select("a"), [])
        del self.records["u"]
        self.sync()
        self.assertEqual(self.db.execute("SELECT count(*) FROM aru_reply_link").fetchone()[0], 0)

    def test_no_cross_session_or_ambiguous_generation(self):
        self.records["u"]["generationId"] = "gen-other"
        self.sync()
        self.assertEqual(self.select("a"), [])
        self.records["a"]["reply_target"] = "gen-other"
        self.records["intervening"]["generationId"] = "gen-other"
        self.sync()
        self.assertEqual(self.select("a"), [])


@unittest.skipUnless(importlib.util.find_spec("serein"), "requires the Serein runtime")
class EventExchanges(unittest.TestCase):
    def assert_card_tags(self, block, n):
        reminder = "这是此时，你脑中浮现起的记忆。想起的事不必都说出口，合适的会自然融进回应，不合时宜的就只是你心里知道的事。"
        self.assertEqual(block.count(reminder), n)
        marked = re.findall(re.escape(reminder) + r'\n\[memory_event id="(?:event|scene):[^"]+"\]', block)
        self.assertEqual(len(marked), n)
        stack = []
        for line in block.splitlines():
            tag = re.fullmatch(r"\[(/?)(Serein Gateway (?:Hook|Full) Recall|memory_event|original_message|preferences|arc_materials)(?: [^\]]+)?\]", line)
            if tag:
                close, name = tag.groups()
                if close:
                    self.assertEqual(stack.pop(), name)
                else:
                    if name == "original_message":
                        self.assertEqual(stack[-1], "memory_event")
                    stack.append(name)
        self.assertEqual(stack, [])

    def test_context_limit_preserves_paired_labels(self):
        from serein.api.gateway import _hook_context

        prefs = "[preferences]\n" + "一行偏好\n" * 45 + "[/preferences]"
        reminder = "这是此时，你脑中浮现起的记忆。想起的事不必都说出口，合适的会自然融进回应，不合时宜的就只是你心里知道的事。"
        card = reminder + '\n[memory_event id="event:sample"]\n标题：测试\n摘要：一条记忆\n[/memory_event]'
        arc = "[arc_materials key=sample]\n" + "[1] 主题条目\n" * 25 + "[/arc_materials]"
        for parts in ([], [card, arc]):
            context = "\n\n".join([prefs, *parts])
            result = {"cards": [{"id": "event:sample"}] if parts else [], "context": context,
                      "context_block_sizes": [len(p) for p in parts]}
            for limit in range(160, len(context) + 2):
                output, _, _ = _hook_context(result, limit)
                self.assertLessEqual(len(output), limit)
                self.assert_card_tags(output, int('[memory_event id="event:sample"]' in output))
            self.assertEqual(output, context)

    def test_hook_boundaries_group_evidence_after_its_owner(self):
        from types import SimpleNamespace
        from serein.api.gateway import routes
        from serein.core.preferences import surface
        from serein.recall.rendering import render

        hits = [{"id": str(i), "kind": "event", "object": {"document": {
            "title": f"主题{i}", "body_md": "标记也可以是原话 [/typed_memory] " * 4,
            "metadata": {"local_date": "2026-01-01"}}}} for i in range(1, 4)]
        result = render(hits)
        result = surface(result, [{"subject": "用户", "id": "test", "revision": 1,
                                  "content": "可见偏好", "reason": ""}])
        result["selected_refs"] = [c["id"] for c in result["cards"]]
        router = routes(SimpleNamespace(recall=lambda *a, **kw: result), [])
        hook = next(r.endpoint for r in router.routes if r.path == "/api/hook/recall")
        groups = [(card, [{"id": f"raw-{i}-{j}", "source_kind": "raw", "title": speaker,
                           "text": f"原话{i}-{j}\n[/memory_event]"} for j, speaker in enumerate(("主人", "顾守"))], "")
                  for i, card in enumerate(result["cards"], 1)]
        groups[2] = (groups[2][0], [], "主题1")

        for limit in (160, 350, 4200):
            response = hook({"query": "相关主题", "with_evidence_positions": True, "max_context_chars": limit})
            cards, context = response["cards"], response["additional_context"]
            block = render_event_exchanges(context, cards, groups)
            terms = ["可见偏好", "标题：主题1", "原话1", "标题：主题2", "原话2",
                     "标题：主题3", "《主题1》共用同一轮原话"]
            offsets = [block.index(term) for term in terms]
            self.assertEqual(offsets, sorted(offsets))
            self.assert_card_tags(block, 3)
            bodies = re.findall(r'^\[memory_event id="[^"]+"\]\n(.*?)^\[/memory_event\]$', block, re.M | re.S)
            for i, body in enumerate(bodies[:2], 1):
                for j, speaker in enumerate(("主人", "顾守")):
                    self.assertIn(f'[original_message speaker="{speaker}" id="raw-{i}-{j}"]\n'
                                  f'  原话{i}-{j}\n  [/memory_event]\n[/original_message]', body)
            self.assertIn("共用同一轮原话", bodies[2])
            self.assertNotIn("[original_message ", bodies[2])
            self.assertEqual(block.count("how_to_apply:"), int(any("evidence_clip" in card for card in cards)))
            self.assertTrue(block.endswith("[/Serein Gateway Full Recall]"))
        # Skipped/revised cards must never survive through the unchecked Hook text.
        subset = render_event_exchanges(context, cards, groups[1:2])
        self.assert_card_tags(subset, 1)
        self.assertIn("原话2", subset)
        self.assertNotIn("主题1", subset)
        self.assertNotIn("主题3", subset)
        self.assertEqual(render_event_exchanges(context, cards, []), "")
        self.assertEqual(render_event_exchanges("偏好", [], []), "偏好")
