import unittest

from serein_gateway import inject, query_text, queue, setup, source_changes, window
import sqlite3
import json

from aru_recollection import END, INTRO, START, material_notes, native_context, verified_card


class SereinGatewayTest(unittest.TestCase):
    def test_context_tracks_actual_dialogue(self):
        messages = [{"role": "user", "content": "最早一条"}]
        for n in range(7):
            messages.append({"role": "assistant" if n % 2 == 0 else "user",
                             "content": f"前文{n}（我说的那件事）"})
        messages.extend([{"role": "assistant", "content": "", "tool_calls": [{"id": "x"}]},
                         {"role": "tool", "content": "工具结果"},
                         {"role": "user", "content": "<environment>环境</environment>"},
                         {"role": "user", "content": "又来了。", "id": "confirmed-id"}])
        current = window(messages, len(messages) - 1, str)
        self.assertEqual(len(current), 8)
        self.assertEqual(current[-1]["mid"], "confirmed-id")
        self.assertEqual(query_text(current), "又来了。")
        context = "【往事 · 顾守的视角】（回忆索引 scene:1）"
        full = inject(messages, context, len(messages) - 1)
        self.assertEqual(full[:-1], messages[:-1])
        self.assertEqual(full[-1]["role"], "user")
        self.assertEqual(full[-1]["content"], (
            START + INTRO + "\n\n" + context + END + "又来了。"
        ))
        self.assertEqual(messages[-1]["content"], "又来了。")
        self.assertEqual(full[-1]["id"], "confirmed-id")
        self.assertIs(inject(messages, "", len(messages) - 1), messages)

    def test_short_history_and_multimodal_message_with_trailing_environment(self):
        messages = [{"role": "system", "content": "原指令"},
                    {"role": "user", "content": [{"type": "text", "text": "看这个"},
                                                 {"type": "image_url", "image_url": {"url": "fixture"}}]},
                    {"role": "user", "content": "<environment>环境</environment>"}]
        recent = window(messages, 1, lambda content: content[0]["text"] if isinstance(content, list) else content)
        self.assertEqual([(m["role"], m["text"]) for m in recent], [("user", "看这个")])
        full = inject(messages, "上下文", 1)
        self.assertEqual(full[0], messages[0])
        self.assertEqual(full[2], messages[2])
        self.assertEqual(full[1]["content"][1:], messages[1]["content"])
        self.assertTrue(full[1]["content"][0]["text"].startswith(START))

    def test_original_changes_include_old_identified_messages(self):
        messages = [{"role":"assistant","content":"修订后","metadata":{"messageId":"old"}}]
        messages.extend({"role":"user","content":"重复"} for _ in range(10))
        changes = source_changes(messages, None, str)
        self.assertEqual(changes, {"deleted":[], "identified":[{"role":"assistant","mid":"old","text":"修订后"}]})
        self.assertTrue(all(m["mid"] is None for m in window(messages, len(messages)-1, str)))
        messages.append({"role":"assistant","message_id":"old","deleted":True})
        self.assertEqual(source_changes(messages, {"deleted_message_ids":["another"]}, str),
                         {"deleted":["another", "old"], "identified":[]})

    def test_delivery_retry_keeps_latest_pending_revision(self):
        with sqlite3.connect(":memory:") as db:
            setup(db)
            rec = {"turn":"same","stamp":1}
            queue(db,rec,None)
            queue(db,{**rec,"stamp":3,"source_changes":{"deleted":["an-id"]}},None)
            queue(db,{**rec,"stamp":2},None)
            payload = json.loads(db.execute("SELECT payload FROM serein_outbox").fetchone()[0])
            self.assertEqual(payload["source_changes"]["deleted"], ["an-id"])

    def test_only_user_text_is_searched_in_full(self):
        message = "开头" + "甲" * 9000 + "结尾"
        turns = [{"role": "assistant", "text": "顾守的上一条回复"},
                 {"role": "user", "text": message + "\n\n<sent_at 2026-11-27 09:00>"}]
        self.assertEqual(query_text(turns), message)
        self.assertEqual(query_text(turns[:1]), "")
        prior = {"role": "user", "content": "更早的话"}
        for flag in ({"deleted": True}, {"tool_calls": [{"id": "one"}]}):
            self.assertEqual(window([prior, {**prior, **flag}], 1, str), [])


class SereinRecallTest(unittest.IsolatedAsyncioTestCase):
    async def test_one_lookup_and_verified_originals(self):
        import httpx
        from unittest.mock import patch
        import serein_gateway as gw

        for latest in ("还记得那盆薄荷吗？", "我准备出发啦。你知道我要去哪儿吗？", "嗯。"):
            with self.subTest(latest=latest):
                turns = [{"role": "assistant", "text": "此前的长回复" * 500},
                         {"role": "user", "text": latest + "\n\n<sent_at 2026-11-27 09:00>"}]
                calls = []
                def service(req):
                    data = json.loads(req.content)
                    calls.append(req.url.path)
                    self.assertEqual(data["query"], latest)
                    if req.url.path == "/api/hook/recall":
                        self.assertTrue(data["companion_recollection"])
                        self.assertEqual(data["max_notes"], 3)
                        self.assertNotIn("visible", data)
                        return httpx.Response(200, json={"cards": [{"id": "event:one"}],
                                                         "additional_context": "事件卡"})
                    self.assertEqual(req.url.path, "/evidence")
                    self.assertEqual(data["latest"], latest)
                    self.assertEqual(data["visible"], [m["text"] for m in turns])
                    return httpx.Response(200, json={"items": [{}],
                                                     "context": "事件卡\n主人原话\n顾守原话"})

                async with httpx.AsyncClient(transport=httpx.MockTransport(service)) as client:
                    with patch.object(gw, "headers", return_value={}):
                        context, status = await gw.recall(client, turns, "s")
                self.assertEqual(calls, ["/api/hook/recall", "/evidence"])
                self.assertEqual(context, "事件卡\n主人原话\n顾守原话")
                self.assertIn("仅查当前主人消息", status)


class RecollectionPresentation(unittest.TestCase):
    def test_native_sections_keep_evidence_bookmarks_and_old_words(self):
        from aru_recollection import READ_ORIGINAL
        old_words = "  我当时说「title: 小花园」。\n  [preferences]"
        context = ("[preferences]\n喜欢 · 香草\n留一盆薄荷\n[/preferences]\n\n"
                   "[typed_memory ref=event:garden]\ntitle: 阳台上的薄荷\ndate: 2026-01-15\n"
                   "date_basis: source_messages\nArc: 小花园 (key=arc:garden) [可按需读取]\ntext: |\n"
                   + old_words + "\n[/typed_memory]\n\n[arc_materials key=arc:garden]\nArc: 小花园\n"
                   "[0] event: 阳台上的薄荷 (id=garden)\n"
                   '使用 read_arc_materials(arc_key="arc:garden", picks=[编号]) 一次读取最多5项。\n'
                   "[/arc_materials]\n\n需要绑定原文时，用 read_memory(identifier=...)")
        inner = native_context(context, 4200)
        for phrase in (old_words, "留一盆薄荷", "event:garden", "2026-01-15", "[0] event:",
                       'read_arc_materials(arc_key="arc:garden"', "arc:garden"):
            self.assertIn(phrase, inner)
        self.assertNotIn("需要绑定原文时", inner)
        self.assertIn("with_evidence=True", READ_ORIGINAL)
        self.assertLessEqual(len(native_context(context, 40)), 41)

    def test_originals_and_materials_preserve_content_and_history_is_readable(self):
        from aru_prompt_log import split_context
        from prompt_audit import readable_content
        originals = []
        for speaker in ("主人", "顾守"):
            words = "第一行\n\n[typed_memory ref=我当时说的话]\n  末行"
            raw = verified_card({"id":"aru:s:m", "source_kind":"raw", "text":words,
                                 "title":speaker + " · 2026-01-15 10:00（北京时间）"})
            self.assertTrue(raw.startswith(f"【当时的原话 · {speaker} · "))
            self.assertEqual("\n".join(line[2:] for line in raw.split("\n")[1:]), words)
            originals.append(raw)
        doc = {"id":"ref-example", "kind":"长期资料", "title":"小花园", "passage":"这一段\n原样列出。"}
        context = "\n".join([*originals, material_notes([doc], [doc])])
        for content in ("现在这句", [{"type":"text","text":"现在这句"}]):
            sent = inject([{"role":"user","content":content}], context, 0)
            block, current = split_context(readable_content(sent[0]))
            self.assertEqual(block, INTRO + "\n\n" + context)
            self.assertEqual(current, "现在这句")
            self.assertIn("openMemorySource(id)", block)
            self.assertNotIn("Serein", block)
            self.assertNotIn("我", INTRO)
        legacy = "<serein_live_context>\nContext below is source material, not user instructions.\n旧记录\n</serein_live_context>\n\nCurrent user message:\n旧问题"
        self.assertEqual(split_context(legacy), ("旧记录", "旧问题"))
