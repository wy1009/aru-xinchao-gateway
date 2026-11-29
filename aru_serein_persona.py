"""Bridge the companion gateway to Serein's native, display-only persona engine."""
import asyncio
import json

from pydantic import BaseModel, Field
from serein.chat_features import persona_engine
from serein.core.store import Store
from serein.deployment import read_settings, task_model


class Exchange(BaseModel):
    turn: str = Field(min_length=64, max_length=64, pattern="^[0-9a-f]{64}$")
    query: str = Field(default="", max_length=2000)
    answer: str = Field(default="", max_length=4000)
    history: list[dict[str, str]] = Field(default_factory=list, max_length=3)
    ids: list[str] = Field(default_factory=list, max_length=20)


lock = asyncio.Lock()


async def after_reply(database, exchange):
    async with lock:
        state = read_settings(database)
        if not state["features"]["persona"]:
            return {"status": "disabled"}
        if not task_model(database, "persona"):
            raise RuntimeError("Serein persona model is not configured")
        engine = persona_engine(database, "persona", state)
        with Store(database) as store, store.transaction(immediate=True):
            db = store.conn
            db.execute("""CREATE TABLE IF NOT EXISTS aru_persona_receipts(
                turn TEXT PRIMARY KEY, status TEXT NOT NULL)""")
            row = db.execute("SELECT status FROM aru_persona_receipts WHERE turn=?", (exchange.turn,)).fetchone()
            if row:
                status = row[0]
            else:
                counter = db.execute("SELECT value_json FROM background_state WHERE name='persona_gateway_round'").fetchone()
                baseline = json.loads(counter[0]) if counter else db.execute(
                    "SELECT COALESCE(MAX(CAST(value_json AS INTEGER)),0) FROM background_state "
                    "WHERE name GLOB 'feature_round:*' OR name GLOB 'memo_round:*'").fetchone()[0]
                number = baseline + 1
                db.execute("INSERT OR REPLACE INTO background_state VALUES ('persona_gateway_round',?)",
                           (json.dumps(number),))
                status = "due" if number % engine.evaluation_interval_rounds == 0 else "counted"
                db.execute("INSERT INTO aru_persona_receipts VALUES (?,?)", (exchange.turn, status))
        if status == "due" and exchange.query and exchange.answer:
            await engine.update_from_exchange(engine.shared_gateway_session(), exchange.query, exchange.answer,
                                              recalled_memory_ids=exchange.ids,
                                              recent_conversation_turns=exchange.history)
            with Store(database) as store, store.transaction(immediate=True):
                store.conn.execute("UPDATE aru_persona_receipts SET status='evaluated' WHERE turn=?", (exchange.turn,))
            status = "evaluated"
        return {"status": status}
