"""Forward completed Aru exchanges to the native Serein mood evaluator."""
import asyncio
import json
import logging
import re
import sqlite3
import time
from contextlib import closing

import httpx

import prompt_audit
from aru_recall_context import recalled_context
import serein_gateway as serein


def pending(directory):
    with closing(prompt_audit.connect(directory, "rw")) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS persona_outbox(
            turn TEXT PRIMARY KEY, audit_id TEXT NOT NULL)""")
        db.execute("""DELETE FROM persona_outbox WHERE NOT EXISTS (
            SELECT 1 FROM audit WHERE id=persona_outbox.audit_id AND at>?)""",
                   (time.time() - prompt_audit.WEEK,))
        return db.execute("SELECT turn,audit_id FROM persona_outbox ORDER BY rowid LIMIT 1").fetchone()


def acknowledge(directory, turn):
    with closing(prompt_audit.connect(directory, "rw")) as db, db:
        db.execute("DELETE FROM persona_outbox WHERE turn=?", (turn,))


def unpack_text(text):
    context, text = prompt_audit.split_context(text)
    if text.startswith("["):
        try:
            parts = json.loads(text)
        except ValueError:
            parts = None
        if isinstance(parts, list) and parts and all(isinstance(p, dict) and "type" in p for p in parts):
            text = "\n".join(p["text"] for p in parts if isinstance(p.get("text"), str))
    return context, text


def exchange(entries):
    history, previous, query, answer = [], "", "", ""
    context = recalled_context(entries, prompt_audit.split_context)
    ids = re.findall(r'^\[memory_event id="((?:event|scene):[^"\n]+)"\]$', context, re.M)
    for _, role, label, text in entries:
        kind = label.split(" · ", 1)[0]
        if role == "user" and kind in ("历史", "本轮"):
            _, original = unpack_text(text)
            original = serein.query_text([{"role": "user", "text": original}])
            if not serein.eligible(original):
                continue
            if kind == "历史":
                previous = original
            else:
                query = original
        elif role == "assistant" and kind == "历史" and previous and "\n工具调用\n" not in text:
            _, reply = unpack_text(text)
            if reply.strip():
                history.append({"user_text": previous[:600], "assistant_text": reply[:900]})
                previous = ""
        elif role == "assistant" and label in ("本轮模型回复 · stop", "本轮模型回复 · stop · 候选 1"):
            answer = text
    if not query or not answer.strip():
        raise ValueError("Missing completed dialogue in the reply audit")
    return dict(query=query[:2000], answer=answer[:4000], history=history[-3:], ids=ids[:20])


async def deliver(client, directory, turn, audit_id):
    async def post(body):
        reply = await client.post(serein.BRIDGE + "/persona/after-reply", headers=serein.headers(),
                                  json={"turn": turn, **body}, timeout=180)
        reply.raise_for_status()
        return reply.json()["status"]

    status = await post({})
    if status == "due":
        record = await asyncio.to_thread(prompt_audit.page_records, directory, audit_id)
        if record is None:  # Audit expired while the gateway was offline.
            return
        status = await post(exchange(record[2]))
    if status not in ("disabled", "counted", "evaluated"):
        raise ValueError("Unexpected persona receipt")


async def worker(client, directory, wake):
    delay = 2
    while True:
        wake.clear()
        try:
            row = await asyncio.to_thread(pending, directory)
            if row is None:
                await wake.wait()
                continue
            await deliver(client, directory, *row)
            await asyncio.to_thread(acknowledge, directory, row[0])
            delay = 2
        except (OSError, sqlite3.Error, httpx.HTTPError, KeyError, TypeError, ValueError) as error:
            logging.getLogger("uvicorn.error").warning("Serein mood delivery delayed (%s)", type(error).__name__)
            await asyncio.sleep(delay)
            delay = min(60, delay * 2)
