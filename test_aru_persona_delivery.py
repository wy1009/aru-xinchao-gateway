import asyncio
import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

import aru_persona_delivery as delivery
import gateway
import prompt_audit
import serein_gateway


class PersonaDelivery(unittest.IsolatedAsyncioTestCase):
    async def test_only_completed_reply_enters_queue_and_only_due_round_sends_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            with sqlite3.connect(directory / "records.db") as db:
                db.execute("CREATE TABLE audit(id TEXT PRIMARY KEY, at REAL, status TEXT, entries BLOB)")
            messages = [
                {"role": "user", "content": "previous question"},
                {"role": "assistant", "content": "previous answer"},
                {"role": "user", "content": [{"type":"text","text":"my question"}]},
                {"role": "tool", "content": "private tool data"},
            ]
            messages = serein_gateway.inject(messages, '[memory_event id="event:sample"]\nprivate recall', 2)
            wake = asyncio.Event()
            turn = "a" * 64
            for seq, reason, valid, has_tools in [
                (0, "tool_calls", True, True), (1, "stop", False, False),
                (2, "length", True, False), (3, "stop", True, False),
            ]:
                ref = prompt_audit.log_request(directory, messages, 2, None, time.time(), "ok")
                audit = gateway.ReplyAudit(directory, ref, turn, wake)
                reply = {"content": "my answer", "reasoning_content":"hidden reasoning"}
                if has_tools:
                    reply["tool_calls"] = [{"function":{"name":"lookup","arguments":"{}"}}]
                audit.accept({"choices":[{"finish_reason": reason,"message":reply}]},False)
                audit.invalid = not valid
                await audit.flush()
                self.assertEqual(wake.is_set(), seq == 3)
                self.assertEqual(delivery.pending(directory), (turn,ref) if seq == 3 else None)
            bodies = []
            statuses = iter(["counted", "due", "evaluated"])
            def host(request):
                bodies.append(json.loads(request.content))
                return httpx.Response(200,json={"status":next(statuses)})
            with patch.object(serein_gateway, "headers", return_value={}):
                async with httpx.AsyncClient(transport=httpx.MockTransport(host)) as client:
                    for _ in range(2):
                        await delivery.deliver(client,directory,turn,ref)
            self.assertEqual(bodies[:2], [{"turn":turn}] * 2)
            self.assertEqual(bodies[2], {"turn":turn,"query":"my question","answer":"my answer",
                "history":[{"user_text":"previous question","assistant_text":"previous answer"}],"ids":["event:sample"]})
            delivery.acknowledge(directory,turn)
            self.assertIsNone(delivery.pending(directory))
