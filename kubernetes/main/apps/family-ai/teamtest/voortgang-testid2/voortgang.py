"""
title: Gezin voortgang
description: Neutrale voortgang per model
version: 1.3.0
"""

import asyncio

TEKST = {"hermes-agent-profiel-test": "Zoekt in bronnen en denkt na…", "hermes-agent-profiel-test-kind": "Even nadenken…"}
OPNIEUW = (0.25, 2)

# Hermes sends a named event with each tool it runs; only these two web tools get a line, always the same fixed one.
# Every other tool, the family ones included, gets none: what he or she sees must not show which tool ran.
LIJNEN = {"web_search": "Zoekt op internet…", "web_extract": "Leest bronnen…"}

# tsk-2026-11-28-202 F10. Open WebUI runs no outlet when an answer fails: the line kept spinning and the reader got an
# English error. WACHT is the number of seconds without any sign of life.
FOUT = "Het lukt nu even niet om antwoord te geven. Probeer het straks nog een keer."
CONTROLEER = "Het antwoord is niet afgemaakt. Misschien is een deel al uitgevoerd: kijk dat eerst na voordat je het opnieuw vraagt."
FOUTVELD = {"error": {"content": FOUT}}
# tsk-2026-11-28-202: Hermes 0.22.5/0.23.6 can return these as answers before the plugin hook runs.
# Only distinctive starts from turn_truncation.py and turn_failure_copy.py, never a provider name.
HERMESCONTROLE = (
    "This turn did not complete. Some actions may already have run",
    "An automated delivery was interrupted",
)
HERMESFOUTEN = (
    "⚠️ **Response Stopped",
    "⚠️ **Thinking Budget Exhausted**",
    "⚠️ **No visible answer was produced.**",
    "💭 Reasoning exhausted the output token budget",
    "Your request was not processed. Send it again if you still want me to carry it out.",
    "This conversation holds a result from a connected app that may only go to a model that does not train on your data",
    "The model's reply was cut off before it finished (it hit its output length limit), so Hermes didn't run",
    "Hermes hit repeated errors and stopped this turn",
    "Hermes was shutting down and stopped this turn.",
    "This conversation (including attachments) has grown too large to send to ",
    "The model server rejected this request as too large, but this conversation is only about ",
    "The model's action arrived cut off partway through, so Hermes didn't run it.",
    "Hermes hit an internal error while handling the model's reply and stopped this turn.",
    "I ran out of steps for this turn (",
    "Wait for the reset and send /retry, or switch models with /model.",
    "The response was still streaming when agent.stream_max_lifetime (",
)
# These openings alone also occur in ordinary prose. Require the exact continuation after the name.
HERMESZINNEN = (
    ("Hermes couldn't verify ", "'s security certificate, so the connection was refused."),
    ("This conversation has grown too long for ", " to read, and Hermes couldn't shrink it enough automatically."),
    ("This conversation is too long for ", " and automatic shrinking is turned off in your settings (compression.enabled)."),
)
TRAAG = "Nog even geduld. Je kunt wachten, of stoppen en het opnieuw vragen."
WACHT = 90
TEKENS = {}
WACHTERS = set()


def _antwoordtekst(bericht):
    tekst = bericht.get("content")
    if tekst:
        return tekst
    # As in Open WebUI's get_output_text, skip reasoning and join parts within a message.
    # Only the first nonblank message can supply a prefix.
    for item in bericht.get("output") or []:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        delen = item.get("content") or []
        tekst = "".join(deel["text"] for deel in delen
                        if isinstance(deel, dict) and isinstance(deel.get("text"), str))
        if tekst.strip():
            return tekst
    return ""


def _hermesfout(tekst):
    if tekst.startswith(HERMESFOUTEN):
        return True
    for begin, vervolg in HERMESZINNEN:
        if tekst.startswith(begin):
            naam, gevonden, _ = tekst[len(begin):].partition(vervolg)
            return bool(gevonden and naam and begin not in naam and len(naam.splitlines()) == 1)
    return False


def _voeg_foutzin_toe(body):
    berichten = body.get("messages")
    if not isinstance(berichten, list):
        return
    for bericht in reversed(berichten):
        if not isinstance(bericht, dict) or bericht.get("role") != "assistant":
            continue
        antwoord = _antwoordtekst(bericht)
        if not isinstance(antwoord, str):
            break
        tekst = antwoord.lstrip()
        if tekst.startswith(HERMESCONTROLE):
            zin = CONTROLEER
        elif _hermesfout(tekst):
            uitleg = tekst.lower()
            controle = ("actions may already have run", "verify their effects", "check what was", "check what has")
            zin = CONTROLEER if any(deel in uitleg for deel in controle) else FOUT
        else:
            break
        bericht["content"] = zin + "\n\n" + antwoord
        output = bericht.get("output")
        if isinstance(output, list) and output:
            output.insert(0, {
                "type": "message", "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "text": zin}],
            })
        break


class Filter:
    def __init__(self):
        self._pending = {}

    def _stop(self, key):
        task = self._pending.pop(key, None)
        if task is not None:
            task.cancel()

    def _schedule(self, key, emitter, event):
        # On a new chat the first status can arrive before the browser knows the chat_id.
        answer = asyncio.current_task()

        async def repeat():
            try:
                for pause in OPNIEUW:
                    await asyncio.sleep(pause)
                    if answer.done():
                        return
                    await emitter(event)
            except Exception:
                pass

        def cleanup(task):
            if self._pending.get(key) is task:
                del self._pending[key]

        self._stop(key)
        task = asyncio.create_task(repeat())
        self._pending[key] = task
        task.add_done_callback(cleanup)

    async def _status(self, body, emitter, model, klaar, metadata):
        try:
            key = (metadata or {}).get("message_id")
            if klaar and key:
                self._stop(key)
            tekst = TEKST.get((model or {}).get("id"))
            if tekst is not None and emitter is not None:
                event = {"type": "status", "data": {
                    "description": tekst, "done": klaar, "hidden": klaar}}
                await emitter(event)
                if not klaar and key:
                    self._schedule(key, emitter, event)
        except Exception:
            pass
        return body

    async def _bewaak(self, taak, emitter, meta, tekst):
        """Wait for the task that answers this one question. Close the line however it ends; put FOUT over an error."""
        chat, antwoord = meta.get("chat_id"), meta.get("message_id")
        try:
            loop = asyncio.get_running_loop()
            laatste = loop.time()
            while not taak.done():
                eerder = TEKENS.get(antwoord)
                await asyncio.wait({taak}, timeout=WACHT / 10)
                if TEKENS.get(antwoord) != eerder:
                    laatste = loop.time()
                elif not taak.done() and loop.time() - laatste >= WACHT:
                    self._stop(antwoord)
                    await emitter({"type": "status", "data": {"description": TRAAG, "done": True, "hidden": False}})
                    break
            await asyncio.wait({taak})
            self._stop(antwoord)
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
        await self._status(body, __event_emitter__, __model__, False, __metadata__)
        try:
            tekst = TEKST.get((__model__ or {}).get("id"))
            meta = __metadata__ or {}
            if tekst is not None and __event_emitter__ is not None and meta.get("chat_id") and meta.get("message_id"):
                TEKENS[meta["message_id"]] = 0
                wachter = asyncio.ensure_future(
                    self._bewaak(asyncio.current_task(), __event_emitter__, meta, tekst))
                WACHTERS.add(wachter)
                wachter.add_done_callback(WACHTERS.discard)
        except Exception:
            pass
        return body

    async def outlet(self, body, __event_emitter__=None, __model__=None, __metadata__=None):
        try:
            if (__model__ or {}).get("id") in TEKST:
                _voeg_foutzin_toe(body)
        except Exception:
            pass
        return await self._status(body, __event_emitter__, __model__, True, __metadata__)

    async def stream(self, event, __event_emitter__=None, __model__=None, __metadata__=None):
        """A Hermes progress frame (event: hermes.tool.progress; data: tool, label, toolCallId, status) has no "choices".
        Only the tool name and the status are read. The label carries the query and is never read, shown or kept.
        The frame itself is never passed on."""
        try:
            antwoord = (__metadata__ or {}).get("message_id")
            if antwoord in TEKENS:
                TEKENS[antwoord] += 1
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
                self._stop((__metadata__ or {}).get("message_id"))
                await __event_emitter__({"type": "status", "data": {
                    "description": lijn, "done": klaar, "hidden": klaar}})
        except Exception:
            pass
        return None
