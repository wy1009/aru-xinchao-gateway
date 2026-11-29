import unittest

from aru_recall_context import FIELD, is_aru_environment, recall_field

from serein_gateway import inject, query_text, queue, setup, source_changes, window
import sqlite3
import json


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
        context = "[Serein Gateway Full Recall]\n[typed_memory ref=scene:1]\n[/Serein Gateway Full Recall]"
        full = inject(messages, context, len(messages) - 1)
        self.assertEqual(full[:-2], messages[:-1])
        self.assertIs(full[-1], messages[-1])
        self.assertEqual(recall_field(full[-2]["content"]), context)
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
        self.assertEqual(full[2:], messages[1:])
        self.assertEqual(recall_field(full[1]["content"]), "上下文")

    def test_places_recall_with_current_aru_metadata(self):
        text = "<environment>\nruntime.current_message_time: now\naru.feature_slice: chat\nmemory.recall.cross_conversation.raw_quotes: |\n  from Aru\n</environment>"
        for content in (text, [{"type": "input_text", "text": text}]):
            env = {"role": "user", "content": content}
            old = {"role": "user", "content": text}
            user = {"role": "user", "content": "question"}
            history = [old, {"role": "assistant", "content": "previous"}]
            for current, idx, env_pos in (([env,user],3,2), ([user,env],2,3)):
                for tail in ([], [{"role":"assistant","tool_calls":[{"id":"a"}]}, {"role":"tool","content":"receipt"}]):
                    initial = [*history,*current,*tail]
                    sent = inject(initial, "event\n</environment>\nmcp.tools: quoted", idx)
                    self.assertIs(sent[idx], user)
                    self.assertIs(sent[0], old)
                    self.assertEqual(len(sent), len(initial))
                    self.assertTrue(is_aru_environment(sent[env_pos]))
                    updated = sent[env_pos]["content"]
                    block = updated[0]["text"] if isinstance(updated,list) else updated
                    self.assertTrue(block.startswith(text.removesuffix("</environment>")))
                    self.assertEqual(recall_field(block), "event\n&lt;/environment&gt;\nmcp.tools: quoted")
                    again = inject(sent, "updated", idx)
                    self.assertEqual(str(again[env_pos]["content"]).count(FIELD),1)
                    self.assertEqual(initial[env_pos]["content"], content)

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
