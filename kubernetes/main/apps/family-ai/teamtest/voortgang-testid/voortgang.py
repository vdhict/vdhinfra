"""
title: Gezin voortgang
description: Neutrale voortgang per model
version: 1.2.0
"""

import asyncio

TEKST = {{TEKST}}

# Hermes sends a named event with each tool it runs; only these two web tools get a line, always the same fixed one.
# Every other tool, the family ones included, gets none: what he or she sees must not show which tool ran.
LIJNEN = {"web_search": "Zoekt op internet…", "web_extract": "Leest bronnen…"}

# tsk-2026-11-28-202 F10. Open WebUI runs no outlet when an answer fails: the line kept spinning and the reader got an
# English error. Both fixed sentences are for a child. WACHT is the number of seconds without any sign of life.
FOUT = "Het lukt nu even niet om antwoord te geven. Probeer het straks nog een keer."
FOUTVELD = {"error": {"content": FOUT}}
TRAAG = "Nog even geduld. Je kunt wachten, of stoppen en het opnieuw vragen."
WACHT = 90
TEKENS = {}
WACHTERS = set()


class Filter:
    async def _status(self, body, emitter, model, klaar):
        try:
            tekst = TEKST.get((model or {}).get("id"))
            if tekst is not None and emitter is not None:
                await emitter({"type": "status", "data": {
                    "description": tekst, "done": klaar, "hidden": klaar}})
        except Exception:
            pass
        return body

    async def _bewaak(self, taak, emitter, meta, tekst):
        """Wait for the task that answers this one question. Close the line however it ends; put FOUT over an error."""
        chat, antwoord = meta.get("chat_id"), meta.get("message_id")
        try:
            while not taak.done():
                eerder = TEKENS.get(antwoord)
                await asyncio.wait({taak}, timeout=WACHT)
                if not taak.done() and TEKENS.get(antwoord) == eerder:
                    await emitter({"type": "status", "data": {"description": TRAAG, "done": True, "hidden": False}})
                    break
            await asyncio.wait({taak})
            await emitter({"type": "status", "data": {"description": tekst, "done": True, "hidden": True}})
            from open_webui.models.chats import Chats
            stand = await Chats.get_message_by_id_and_message_id(chat, antwoord)
            if stand and stand.get("error"):
                await Chats.upsert_message_to_chat_by_id_and_message_id(chat, antwoord, FOUTVELD)
                await emitter({"type": "chat:message:error", "data": dict(FOUTVELD, done=True)})
        except Exception:
            pass
        finally:
            TEKENS.pop(antwoord, None)

    async def inlet(self, body, __event_emitter__=None, __model__=None, __metadata__=None):
        try:
            tekst = TEKST.get((__model__ or {}).get("id"))
            meta = __metadata__ or {}
            if tekst is not None and __event_emitter__ is not None and meta.get("chat_id") and meta.get("message_id"):
                wachter = asyncio.ensure_future(
                    self._bewaak(asyncio.current_task(), __event_emitter__, meta, tekst))
                WACHTERS.add(wachter)
                wachter.add_done_callback(WACHTERS.discard)
        except Exception:
            pass
        return await self._status(body, __event_emitter__, __model__, False)

    async def outlet(self, body, __event_emitter__=None, __model__=None):
        return await self._status(body, __event_emitter__, __model__, True)

    async def stream(self, event, __event_emitter__=None, __model__=None, __metadata__=None):
        """A Hermes progress frame (event: hermes.tool.progress; data: tool, label, toolCallId, status) has no "choices".
        Only the tool name and the status are read. The label carries the query and is never read, shown or kept.
        The frame itself is never passed on."""
        try:
            antwoord = (__metadata__ or {}).get("message_id")
            if antwoord:
                TEKENS[antwoord] = TEKENS.get(antwoord, 0) + 1
        except Exception:
            pass
        try:
            voortgang = isinstance(event, dict) and "choices" not in event and "tool" in event and "status" in event
        except Exception:
            return event
        if not voortgang:
            return event
        try:
            lijn = LIJNEN.get(event["tool"]) if isinstance(event["tool"], str) else None
            klaar = event["status"] != "running"
            if lijn is not None and __event_emitter__ is not None and (__model__ or {}).get("id") in TEKST:
                await __event_emitter__({"type": "status", "data": {
                    "description": lijn, "done": klaar, "hidden": klaar}})
        except Exception:
            pass
        return None
