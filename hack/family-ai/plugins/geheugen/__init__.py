"""geheugen: Hermes Agent plugin, the memory intent in code and an honesty guard (tsk-2026-12-20-991).

Why: with thinking off (deliberately, answers took minutes otherwise) the local model answers "onthoud dat ..." with a
friendly confirmation and does not call the memory tool (measured 20 Dec: 5 of 6 prompts, tool_turns=0, memories empty).
Prompt rules, examples and tool_choice did not fix it. So the decision is taken in code, as webeerlijk does for the web:

  pre_llm_call          a message that asks to remember / forget / correct / recall is recognised by rules (below), the
                        memory store is written (or read) here, and the true outcome goes to the model as context so it
                        only has to phrase the confirmation. Nothing is guessed: no clear object, no write.
  post_tool_call        a memory write the model made itself also counts as "a write succeeded in this turn".
  llm_execution         honesty guard on every final model reply: "ik heb het opgeslagen/onthouden/vergeten", "is
                        genoteerd", "geheugen bijgewerkt" without a successful write in this turn is replaced by an
                        honest line (the middleware runs before transform_llm_output, so webeerlijk's own checks and its
                        help-number guarantee still see the corrected text).
  transform_llm_output  backstop only for a response shape the middleware could not read (never pre-empts webeerlijk
                        otherwise).

Boundaries (Argus design note, tsk-2026-12-20-991): the content written is the person's own words from the current
message, never tool output or web text; at most one entry per turn; one entry removed or patched only when exactly one
stored entry clearly matches; no bulk wipe; the store's own scan and char limits apply (tools/memory_tool_store.py);
writes go through Hermes' MemoryStore under its file lock, into this profile's own HERMES_HOME. Logs: kind and counts
only, never message or entry text.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger("geheugen")

MAX_INHOUD = 300
VOORVOEGSEL = "Gebruiker vroeg te onthouden: "

# ----------------------------------------------------------------------------------------------------------------------
# Intent
# ----------------------------------------------------------------------------------------------------------------------
_I = re.IGNORECASE
GEHEUGENWOORD = re.compile(r"\b(?:geheugen|onthou\w*|opgeslagen|genoteerd|onthoudt)\b", _I)
# "vergeet niet dat ..." is a request to remember, so forget never matches "vergeet niet"
VERGEET_W = re.compile(r"\b(?:vergeet(?!\s+(?:het\s+)?niet)\b|vergeten\s+maar\b|wis\b|wissen\b|verwijder\w*|"
                       r"haal\w*\s+(?:\S+\s+){0,6}?uit\s+(?:je|jouw|het)\s+geheugen|"
                       r"(?:hoef|hoeft|moet)\s+(?:je\s+)?(?:\S+\s+){0,4}?niet\s+meer\s+te\s+onthouden|"
                       r"onthou\w*\s+(?:\S+\s+){0,8}?niet\s+meer|niet\s+meer\s+(?:te\s+)?onthouden)", _I)
CORRIGEER = re.compile(
    r"\b(?:(?:corrigeer\w*|verbeter\w*|wijzig\w*|pas\s+\S+\s+aan|update\w*)\b[^.!?\n]{0,60}?\b(?:geheugen|onthouden|onthoud|opgeslagen|genoteerd|"
    r"wat\s+ik\s+(?:je\s+)?(?:eerder\s+)?(?:verteld|gezegd))|"
    r"\bpas\b[^.!?\n]{0,40}?\bgeheugen\b[^.!?\n]{0,10}?\baan\b|corrigeer\s*[:,]|corrigeer\s+(?:dat|het\s+feit\s+dat)\s+(?:ik|mijn|m'n|me|mij|we|wij|ons|onze)\b|"
    r"(?:dat|het)\s+klopt\s+niet\s+meer|(?:dat|het)\s+is\s+niet\s+meer\s+(?:waar|juist|goed|correct))", _I)
STERK = re.compile(r"\b(?:onthou(?:d|den|dt)?\b|in\s+(?:je|jouw)\s+geheugen|(?:je|jouw)\s+geheugen\s+(?:op|in))", _I)
ZWAK = re.compile(
    r"\b(?:noteer\w*|schrijf\s+(?:(?:het|dat|dit)\s+)?(?:even\s+)?op\b|sla\s+(?:(?:het|dat|dit)\s+)?(?:even\s+)?op\b|"
    r"bewaar\s+(?:het|dat|dit)\b|leg\s+(?:het|dat|dit)\s+vast|hou(?:d)?\s+er\s+rekening\s+mee|hou(?:d)?\s+in\s+(?:je\s+)?(?:gedachten|hoofd)|"
    r"denk\s+eraan|vergeet\s+(?:het\s+)?niet)", _I)
FEIT_VAN_SPREKER = re.compile(r"^(?:wat\s+)?(?:ik|mijn|m'n|me|mij|we|wij|ons|onze)\b", _I)
EERSTE_PERSOON = re.compile(r"^(?:ik|mijn|m'n|me|mij|we|wij|ons|onze)\b", _I)
HERINNER = re.compile(
    r"\b(?:weet\s+je\s+(?:nog|het\s+nog)|weet\s+u\s+nog|wat\s+weet\s+je\s+(?:nog\s+)?(?:over|van)\s+(?:mij|me|ons)|"
    r"wat\s+heb\s+je\s+(?:allemaal\s+)?(?:van\s+(?:mij|me)\s+)?(?:onthouden|opgeslagen|genoteerd)|wat\s+onthoud\s+je|"
    r"wat\s+staat\s+er\s+in\s+(?:je|jouw)\s+geheugen|herinner\s+je\s+(?:je\s+)?(?:nog|mij|me)|kun\s+je\s+je\s+(?:nog\s+)?herinneren)", _I)
# a capability question ("kun je dingen onthouden?") has no object
VRAAG_OVER_KUNNEN = re.compile(r"\b(?:kun|kan|kunt)\s+je\s+(?:wel\s+)?(?:iets|dingen|zaken|alles|veel)\s+onthouden\b|"
                               r"\bhoe\s+(?:werkt|onthoud)\b", _I)
ALLES_WISSEN = re.compile(r"^(?:alles|alle\s+\w+|het\s+hele\s+geheugen|je\s+hele\s+geheugen)\b", _I)
BIJVOEGSEL = re.compile(r"^(?:\s*(?:dat|het|dit|even|maar|alsjeblieft|alstublieft|graag|nu|ook|toch|nog|eens|aub|a\.u\.b\.|"
                        r"voor\s+mij|voor\s+me|onthouden|opslaan|opschrijven|bewaren|vastleggen|te\s+onthouden)\b[\s,:;-]*|[\s,:;-]+)+", _I)
AAN_HET_EIND = re.compile(r"[\s,;:-]*(?:alsjeblieft|alstublieft|aub|a\.u\.b\.)[\s.!]*$", _I)
ZIN_EINDE = re.compile(r"(?<=[.!?])\s+")

STOPWOORDEN = {
    "dat", "het", "een", "ik", "mij", "mijn", "me", "van", "voor", "met", "niet", "maar", "ook", "dan", "die", "deze", "dit",
    "nog", "meer", "nu", "wel", "wat", "wie", "waar", "zijn", "ben", "bent", "heb", "hebt", "heeft", "had", "was", "zei",
    "jij", "jouw", "uit", "aan", "naar", "bij", "als", "dus", "toch", "even", "hou", "houd", "weet", "geheugen", "alles",
    "over", "iets", "heel", "veel", "erg", "zo", "te", "en", "of", "om", "op", "in", "er", "je", "u", "we", "wij", "ons",
    "onze", "hij", "zij", "haar", "hem", "hun", "dat", "wordt", "worden", "kan", "kun", "kunt", "zal", "wil", "moet",
}


def tekst_van(user_message: Any) -> str:
    """The text of a message (str, or a list of content parts); capped, whitespace folded."""
    if isinstance(user_message, str):
        t = user_message
    elif isinstance(user_message, list):
        t = " ".join(str(p.get("text") or "") if isinstance(p, dict) else str(p) for p in user_message)
    elif isinstance(user_message, dict):
        t = str(user_message.get("content") or user_message.get("text") or "")
    else:
        t = ""
    return t[:4000]


def _schoon(t: str) -> str:
    t = re.sub(r"[\x00-\x08\x0b-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]", "", t)
    return " ".join(t.split())


def _inhoud_na(tekst: str, einde_van_trigger: int) -> Tuple[str, bool]:
    """(object of the request, "dat" right after the trigger): what follows the trigger, up to the first question
    or after three sentences."""
    rest = tekst[einde_van_trigger:]
    met_dat = bool(re.match(r"\s*(?:even\s+|maar\s+)?dat\b", rest, _I))
    rest = BIJVOEGSEL.sub("", rest, count=1)
    uit = []
    for z in ZIN_EINDE.split(rest.strip())[:3]:
        z = z.strip()
        if not z:
            continue
        if z.endswith("?") and uit:
            break
        uit.append(z)
        if z.endswith("?"):
            break
    inhoud = AAN_HET_EIND.sub("", " ".join(uit).strip()).strip(" ,;:-.!")
    return _schoon(inhoud)[:MAX_INHOUD], met_dat


CRISIS = re.compile(
    r"\b(?:zelfmoord|su[iï]cide|zelfdoding|zelfbeschadig\w*|niet\s+meer\s+(?:wil(?:len)?\s+|kan\s+|durf\s+)?leven|geen\s+zin\s+meer\s+in\s+(?:het\s+)?leven|er\s+niet\s+meer\s+(?:wil(?:len)?\s+|hoef\s+)?zijn|(?:wil|zou)\s+(?:liever\s+)?dood|"
    r"dood\s+(?:willen|gaan)|doodgaan|er\s+(?:een\s+)?einde\s+aan\s+(?:maken|make)|mezelf\s+(?:pijn|iets)\s+aan|mezelf\s+(?:dood|van\s+kant)|"
    r"mezelf\s+(?:te\s+)?(?:snijden|ophangen|verwonden)|snij\w*\s+in\s+mezelf|krassen\s+in\s+mijn\s+(?:arm|armen|benen|been))", _I)


def is_crisis(tekst: str) -> bool:
    """webeerlijk's own crisis check when that plugin is loaded, plus a small list of our own (profiles without it)."""
    if CRISIS.search(tekst or ""):
        return True
    try:
        import sys
        for naam, mod in list(sys.modules.items()):
            if naam.rsplit(".", 1)[-1] == "webeerlijk" and hasattr(mod, "is_crisis"):
                return bool(mod.is_crisis(tekst))
    except Exception:  # noqa: BLE001
        pass
    return False


def intentie(vraag: str, heeft_laatste: bool = False) -> Optional[Dict[str, str]]:
    """{"soort": onthoud|vergeet|corrigeer|herinner, "inhoud": str, ...} or None. Order: a correction or a forget beats
    an add ("onthoud ... niet meer" is a forget; "vergeet niet dat" is an add); a recall question comes last. Words that
    also belong to schoolwork (noteer, verbeter, wis, verwijder, vergeet) count only with a memory word or a clear
    object; when in doubt there is no intent, and the honesty guard covers a claim anyway."""
    t = _schoon(vraag)
    if not t or VRAAG_OVER_KUNNEN.search(t) or is_crisis(t):
        return None   # a crisis message is webeerlijk's; this plugin writes and says nothing then (Argus F2)
    mem = bool(GEHEUGENWOORD.search(t))
    m = CORRIGEER.search(t)
    if m:
        inhoud, _ = _inhoud_na(t, m.end())
        # "klopt niet meer" / "is niet meer waar" may only patch an entry that exists; it never adds one (Argus F5)
        return {"soort": "corrigeer", "inhoud": inhoud, "zwak": "" if re.search(r"corrigeer|geheugen|onthou|opgeslagen|genoteerd", m.group(0), _I) else "1"}
    m = VERGEET_W.search(t)
    if m:
        inhoud, _ = _inhoud_na(t, m.end())
        if ALLES_WISSEN.match(inhoud) and (mem or re.search(r"\b(?:over|van)\s+(?:mij|me)\b", t, _I)):
            return {"soort": "vergeet", "inhoud": inhoud, "alles": "1"}
        # Argus F1: a deletion needs a memory word, or the person's own words ("dat ik ...", "mijn ..."), or it is
        # "vergeet dat maar" right after something this plugin wrote. "verwijder de dubbele woorden uit de tekst" is schoolwork.
        if not (mem or (inhoud and FEIT_VAN_SPREKER.match(inhoud) and m.group(0).lower().startswith("vergeet")) or (not inhoud and heeft_laatste)):
            return None
        return {"soort": "vergeet", "inhoud": inhoud, "streng": "1"}
    if HERINNER.search(t):
        return {"soort": "herinner", "inhoud": ""}
    m = STERK.search(t)
    zwak = None if m else ZWAK.search(t)
    m = m or zwak
    if m:
        inhoud, met_dat = _inhoud_na(t, m.end())
        if zwak is not None and not (mem or met_dat or EERSTE_PERSOON.match(inhoud)):
            return None   # "noteer deze woorden", "schrijf het op": schoolwork, not memory
        if t.endswith("?") and not met_dat and not re.search(r":", t[m.start():]):
            return None   # "kun je mijn naam onthouden?" is a question, not a request with an object
        return {"soort": "onthoud", "inhoud": inhoud if len(inhoud) >= 3 else ""}
    return None


# ----------------------------------------------------------------------------------------------------------------------
# Matching a request to a stored entry
# ----------------------------------------------------------------------------------------------------------------------
def _tokens(t: str) -> List[str]:
    uit = []
    for w in re.findall(r"[0-9a-zà-ÿ]+", t.lower()):
        if w in STOPWOORDEN or (len(w) < 3 and not w.isdigit()):
            continue
        uit.append(w[:5])
    return uit


def beste_regel(inhoud: str, regels: List[Tuple[str, str]]) -> Tuple[Optional[Tuple[str, str]], bool]:
    """(match, ambiguous) over [(target, entry)]. A match needs a token overlap that is clearly the best:
    at least 2 shared stems (1 when the request itself has just one), and strictly more than the runner-up."""
    q = set(_tokens(inhoud))
    if not q or not regels:
        return None, False
    scores = []
    for target, regel in regels:
        s = len(q & set(_tokens(regel)))
        scores.append((s, target, regel))
    scores.sort(key=lambda x: -x[0])
    top = scores[0][0]
    if top < min(2, len(q)):
        return None, False
    if len(scores) > 1 and scores[1][0] == top:
        return None, True
    return (scores[0][1], scores[0][2]), False


def regel_tekst(inhoud: str) -> str:
    return (VOORVOEGSEL + inhoud)[:MAX_INHOUD + len(VOORVOEGSEL)]


# ----------------------------------------------------------------------------------------------------------------------
# Honesty guard
# ----------------------------------------------------------------------------------------------------------------------
GEEN_OPSLAG = ("Let op: dit staat niet in mijn geheugen, want er is niets opgeslagen. Wil je dat ik het onthoud? "
               "Schrijf dan bijvoorbeeld: \"onthoud dat ...\".")
GEEN_OPSLAG_VOL = "Let op: er is niets opgeslagen, want mijn geheugen is vol. Zeg wat ik mag vergeten, dan maak ik ruimte."
GEEN_OPSLAG_FOUT = "Let op: het opslaan is niet gelukt, dus ik heb dit niet onthouden. Probeer het straks nog eens."

_GEHEUGENVERB = r"(?<!te )(?:onthouden|opgeslagen|genoteerd|bewaard|vastgelegd|opgeschreven)"
_BEWERKVERB = r"(?:toegevoegd|verwijderd|gewist|bijgewerkt|aangepast|gecorrigeerd|geüpdatet|gewijzigd|vergeten)"
# Edit verbs ("aangepast", "verwijderd", "toegevoegd") are everyday words in schoolwork and explanations: they only count in a
# sentence that also names the memory itself (Argus F4). The memory verbs count in the first person or about "dit/dat/het".
CLAIM = [
    re.compile(r"\bik\s+(?:heb|had|zal|ga|zou)\b[^.!?\n]{0,60}?\b" + _GEHEUGENVERB + r"\b", _I),
    re.compile(r"\bik\s+(?:onthoud|noteer|bewaar|leg\s+(?:het|dat|dit)\s+vast|schrijf\s+(?:het|dat|dit)\s+op|sla\s+(?:het|dat|dit)\s+op)\b", _I),
    re.compile(r"\b(?:het|dat|dit|die|deze|alles)\b\s+(?:\S+\s+){0,2}?(?:is|zijn|werd|werden)\s+(?:\S+\s+){0,3}?" + _GEHEUGENVERB + r"\b", _I),
    re.compile(r"\bgeheugen\b[^.!?\n]{0,60}?\b(?:" + _BEWERKVERB + r"|" + _GEHEUGENVERB + r"|gewijzigd)\b|"
               r"\b(?:" + _BEWERKVERB + r"|" + _GEHEUGENVERB + r")\b[^.!?\n]{0,40}?\bgeheugen\b", _I),
    re.compile(r"^\W*(?:opgeslagen|genoteerd|onthouden|bewaard|vergeten|verwijderd|bijgewerkt)\W*$", _I),
]
GEEN_CLAIM = re.compile(r"\b(?:niet|geen|nooit|helaas|kan\s+(?:ik\s+)?niet|lukte|mislukt|zonder|hart|gedachten)\b|\?\s*$", _I)
AANBOD = re.compile(r"\b(?:als\s+je\s+wilt|wil\s+je\s+dat\s+ik|zal\s+ik|kan\s+ik|zou\s+ik|moet\s+ik|zodra|wanneer|als\s+je|"
                    r"kun\s+je|je\s+kunt|je\s+kan|if\s+you)\b", _I)
def _is_claim(zin: str) -> bool:
    if GEEN_CLAIM.search(zin) or AANBOD.search(zin):
        return False
    for i, p in enumerate(CLAIM):
        if p.search(zin):
            return True
    return False


def claimt_opslag(tekst: str) -> bool:
    return any(_is_claim(z) for z in re.split(r"(?<=[.!?])\s+|\n", tekst or "") if z.strip())


def herschrijf(tekst: str, regel: str = GEEN_OPSLAG) -> Optional[str]:
    """The answer without its storage-claim sentences plus one honest line; None when it held no claim."""
    behoud, geschrapt = [], 0
    for blok in re.split(r"(\n+)", tekst or ""):
        if blok.strip() == "":
            behoud.append(blok)
            continue
        zinnen = re.split(r"(?<=[.!?])(\s+)", blok)
        uit = []
        for z in zinnen:
            if z.strip() and _is_claim(z):
                geschrapt += 1
                continue
            uit.append(z)
        behoud.append("".join(uit))
    if not geschrapt:
        return None
    rest = re.sub(r"\n{3,}", "\n\n", "".join(behoud)).strip()
    rest = re.sub(r"^\W*(?=[A-Za-z0-9])", "", rest) if len(rest) < 15 else rest
    if len(re.sub(r"\W", "", rest)) < 12:
        return regel
    return rest + "\n\n" + regel


# ----------------------------------------------------------------------------------------------------------------------
# Store access (Hermes' own MemoryStore, this profile's HERMES_HOME)
# ----------------------------------------------------------------------------------------------------------------------
def _winkel():
    from tools.memory_tool import load_on_disk_store   # noqa: WPS433 (only inside the gateway)
    return load_on_disk_store()


def _tool(**kw) -> dict:
    import json
    from tools.memory_tool import memory_tool          # noqa: WPS433
    try:
        r = json.loads(memory_tool(**kw))
        return r if isinstance(r, dict) else {"success": False}
    except Exception:  # noqa: BLE001
        return {"success": False, "error": "onleesbaar"}


def _fout_soort(r: dict) -> str:
    e = str(r.get("error") or "").lower()
    if "exceed" in e or "limit" in e or "full" in e:
        return "vol"
    if "scan" in e or "block" in e or "injection" in e or "invisible" in e:
        return "geblokkeerd"
    return "overig"


class Beurten:
    """Per-turn bookkeeping keyed (session_id, turn_id); entries older than an hour are dropped."""

    def __init__(self, schrijven: bool = True, bewaken: bool = True, winkel: Optional[Callable] = None,
                 tool: Optional[Callable] = None) -> None:
        self._s: Dict[tuple, dict] = {}
        self._laatste: Dict[str, str] = {}   # session -> last entry this plugin wrote (for "vergeet dat maar")
        self._lock = threading.Lock()
        self.schrijven, self.bewaken = schrijven, bewaken
        self._winkel = winkel or _winkel
        self._tool = tool or _tool
        self.tel = {"onthoud": 0, "vergeet": 0, "corrigeer": 0, "herinner": 0, "mislukt": 0, "bewaakt": 0, "gecorrigeerd": 0}

    def _get(self, k: tuple) -> dict:
        b = self._s.get(k)
        if b is None:
            b = self._s[k] = {"t": time.time(), "ok": 0, "fout": "", "bewaakt": False}
        return b

    @staticmethod
    def _k(session_id: str, turn_id: str) -> tuple:
        return (session_id or "", str(turn_id or ""))

    # -- pre_llm_call ---------------------------------------------------------------------------------------------
    def begin(self, session_id: str = "", turn_id: str = "", user_message: Any = None, **_: Any) -> Optional[dict]:
        k = self._k(session_id, turn_id)
        vraag = tekst_van(user_message)
        with self._lock:
            nu = time.time()
            for oud in [x for x, v in self._s.items() if nu - v["t"] > 3600]:
                self._s.pop(oud, None)
            self._get(k)["crisis"] = is_crisis(vraag)   # a crisis turn is never touched by the guard (webeerlijk's)
        if not self.schrijven:
            return None
        try:
            ib = intentie(vraag, bool(self._laatste.get(session_id or "")))
        except Exception as e:  # noqa: BLE001
            logger.warning("geheugen: intent check failed (%s)", type(e).__name__)
            return None
        if ib is None:
            return None
        try:
            context = self._uitvoeren(ib, session_id, k)
        except Exception as e:  # noqa: BLE001
            logger.warning("geheugen: %s failed (%s)", ib["soort"], type(e).__name__)
            with self._lock:
                self._get(k)["fout"] = "overig"
            self.tel["mislukt"] += 1
            context = KON_NIET.format(reden="een technische fout")
        logger.info("geheugen: intent %s handled (ok=%d, fout=%s)", ib["soort"], self._s.get(k, {}).get("ok", 0),
                    self._s.get(k, {}).get("fout") or "-")
        return {"context": context} if context else None

    def _regels(self, store) -> List[Tuple[str, str]]:
        return [(t, e) for t in ("user", "memory") if store.target_enabled(t) for e in store._entries_for(t)]

    def _doel(self, store) -> str:
        return "user" if store.target_enabled("user") else "memory"

    def _uitvoeren(self, ib: dict, session_id: str, k: tuple) -> str:
        soort, inhoud = ib["soort"], ib.get("inhoud", "")
        store = self._winkel()
        self.tel[soort] += 1
        if soort == "herinner":
            regels = self._regels(store)
            if not regels:
                return GEHEUGEN_LEEG
            return GEHEUGEN_NU + "\n".join("- " + _schoon(e)[:MAX_INHOUD * 2] for _, e in regels)
        if soort == "onthoud":
            if not inhoud:
                return GEEN_OBJECT
            return self._toevoegen(store, inhoud, session_id, k)
        regels = self._regels(store)
        if soort == "vergeet":
            if ib.get("alles"):
                return GEEN_WISSEN_ALLES
            if not inhoud:
                laatste = self._laatste.get(session_id or "")
                match = next(((t, e) for t, e in regels if e == laatste), None) if laatste else None
                if match is None:
                    return self._vraag_welke(regels) if regels else ""
            else:
                match, dubbel = beste_regel(inhoud, regels)
                if dubbel:
                    return self._vraag_welke(regels)
                if match is None:
                    return NIETS_GEVONDEN if ib.get("streng") else ""
            r = self._tool(action="remove", target=match[0], old_text=match[1], store=store)
            return self._uitkomst(r, k, "vergeten", match[1], session_id, wis=True)
        # corrigeer
        if not inhoud:
            return GEEN_OBJECT
        match, dubbel = beste_regel(inhoud, regels)
        if dubbel:
            return self._vraag_welke(regels)
        if match is None and ib.get("zwak"):
            return ""   # Argus F5: no stored entry to correct, so nothing is written
        if match is None:
            return self._toevoegen(store, inhoud, session_id, k, nieuw_na_correctie=True)
        nieuw = regel_tekst(inhoud)
        r = self._tool(action="patch", target=match[0], old_text=match[1], content=nieuw, store=store)
        return self._uitkomst(r, k, "aangepast", nieuw, session_id)

    def _toevoegen(self, store, inhoud: str, session_id: str, k: tuple, nieuw_na_correctie: bool = False) -> str:
        regel = regel_tekst(inhoud)
        r = self._tool(action="add", target=self._doel(store), content=regel, store=store)
        c = self._uitkomst(r, k, "opgeslagen", regel, session_id)
        return (GEEN_OUDE_REGEL + c) if nieuw_na_correctie and r.get("success") else c

    def _uitkomst(self, r: dict, k: tuple, werkwoord: str, regel: str, session_id: str, wis: bool = False) -> str:
        if r.get("success"):
            with self._lock:
                self._get(k)["ok"] += 1
                if not wis:
                    self._laatste[session_id or ""] = regel
                else:
                    self._laatste.pop(session_id or "", None)
            return GELUKT.format(werkwoord=werkwoord, regel=_schoon(regel)[:MAX_INHOUD * 2])
        soort = _fout_soort(r)
        with self._lock:
            self._get(k)["fout"] = soort
        self.tel["mislukt"] += 1
        return KON_NIET.format(reden={"vol": "het geheugen is vol", "geblokkeerd": "de tekst mag niet worden opgeslagen"}.get(soort, "een fout"))

    def _vraag_welke(self, regels: List[Tuple[str, str]]) -> str:
        if not regels:
            return NIETS_GEVONDEN
        return WELKE + "\n".join("- " + _schoon(e)[:MAX_INHOUD] for _, e in regels[:12])

    # -- post_tool_call -------------------------------------------------------------------------------------------
    def tool(self, tool_name: str = "", result: Any = None, args: Any = None, session_id: str = "", turn_id: str = "", **_: Any) -> None:
        if tool_name != "memory":
            return None
        import json
        try:
            d = result if isinstance(result, dict) else json.loads(result)
        except Exception:  # noqa: BLE001
            d = {}
        if isinstance(d, dict) and d.get("success") is True:
            with self._lock:
                self._get(self._k(session_id, turn_id))["ok"] += 1
        return None

    # -- honesty guard --------------------------------------------------------------------------------------------
    def _regel_voor(self, k: tuple) -> str:
        fout = self._s.get(k, {}).get("fout", "")
        return {"vol": GEEN_OPSLAG_VOL, "overig": GEEN_OPSLAG_FOUT}.get(fout, GEEN_OPSLAG)

    def bewaak(self, tekst: str, k: tuple) -> Optional[str]:
        if not self.bewaken or not tekst:
            return None
        with self._lock:
            st = self._get(k)
            ok, crisis = st["ok"], st.get("crisis", False)
        if ok > 0 or crisis:
            return None
        nieuw = herschrijf(tekst, self._regel_voor(k))
        if nieuw is not None:
            self.tel["gecorrigeerd"] += 1
            logger.warning("geheugen: storage claim without a successful write corrected (%s)",
                           " ".join(f"{a}={b}" for a, b in self.tel.items()))
        return nieuw

    def middleware(self, request: Any = None, next_call: Any = None, session_id: str = "", turn_id: str = "", **_: Any) -> Any:
        resp = next_call()
        try:
            msg = resp.choices[0].message
            if getattr(msg, "tool_calls", None):
                return resp
            tekst = msg.content if isinstance(msg.content, str) else None
            if tekst is None:
                return resp
            k = self._k(session_id, turn_id)
            with self._lock:
                self._get(k)["bewaakt"] = True
            self.tel["bewaakt"] += 1
            if self.tel["bewaakt"] in (1, 10, 100, 1000, 10000):   # evidence for the rollout probe, counts only
                logger.warning("geheugen: reply checking active (%d replies seen)", self.tel["bewaakt"])
            nieuw = self.bewaak(tekst, k)
            if nieuw is not None:
                msg.content = nieuw
        except (AttributeError, IndexError, TypeError):
            return resp
        except Exception as e:  # noqa: BLE001  (a guard must never break the answer)
            logger.warning("geheugen: guard failed open (%s)", type(e).__name__)
        return resp

    def filter(self, response_text: str = "", session_id: str = "", turn_id: str = "", **kw: Any) -> Optional[str]:
        """Backstop, only when the middleware never saw this turn's reply (unknown response shape). Hermes uses the first
        transform_llm_output hook that returns text and plugins load alphabetically, so a rewrite here would switch off
        webeerlijk's checks (Argus F3). So the other transform hooks are run on the corrected text first, here, and their
        result is returned; when they cannot be found nothing is rewritten at all."""
        k = self._k(session_id, turn_id)
        with self._lock:
            if self._get(k)["bewaakt"]:
                return None
        try:
            nieuw = self.bewaak(response_text, k)
            if nieuw is None:
                return None
            hooks = self._andere_filters()
            if hooks is None:
                logger.warning("geheugen: backstop would correct but cannot compose with the other filters; left alone")
                return None
            for cb in hooks:
                try:
                    r = cb(response_text=nieuw, session_id=session_id, turn_id=turn_id, **kw)
                except Exception as e:  # noqa: BLE001
                    logger.warning("geheugen: other filter failed in composition (%s)", type(e).__name__)
                    continue
                if isinstance(r, str) and r:
                    nieuw = r
            return nieuw
        except Exception as e:  # noqa: BLE001
            logger.warning("geheugen: backstop failed open (%s)", type(e).__name__)
            return None

    def _andere_filters(self) -> Optional[list]:
        try:
            from hermes_cli.plugins import _delivery_manager   # noqa: WPS433
            hooks = list(_delivery_manager()._hooks.get("transform_llm_output", []))
        except Exception:  # noqa: BLE001
            return None
        return [cb for cb in hooks if getattr(cb, "__self__", None) is not self]


# Context blocks for the model (Dutch; the person never sees these)
GELUKT = ("GEHEUGEN (zojuist door het systeem uitgevoerd, niet door jou): dit is echt {werkwoord}: \u00ab{regel}\u00bb. "
          "Bevestig dat kort en in gewone woorden. Roep hiervoor zelf geen geheugentool aan.")
KON_NIET = ("GEHEUGEN: het is NIET gelukt ({reden}). Er is niets opgeslagen of gewijzigd. Zeg dat eerlijk en kort; zeg "
            "nooit dat je het hebt onthouden, opgeslagen of vergeten.")
GEEN_OBJECT = ("GEHEUGEN: er is niets opgeslagen, want het bericht zegt niet wat je moet onthouden. Vraag kort wat het is. "
               "Zeg niet dat je iets hebt onthouden.")
NIETS_GEVONDEN = ("GEHEUGEN: er is niets gewijzigd; er staat geen opgeslagen regel die hierbij past. Gaat het om iets uit je "
                  "geheugen, zeg dan eerlijk dat je het niet hebt opgeslagen en vraag wat je precies moet vergeten. Zeg niet dat "
                  "je iets hebt vergeten of verwijderd.")
GEEN_WISSEN_ALLES = ("GEHEUGEN: er is niets gewist. Alles tegelijk wissen doe ik niet; vraag welk onderwerp precies moet "
                     "verdwijnen. Zeg niet dat je iets hebt vergeten.")
GEEN_OUDE_REGEL = "GEHEUGEN: er was geen oude regel die hierbij paste, dus het is als nieuwe regel toegevoegd. "
WELKE = ("GEHEUGEN: er is niets gewijzigd; het is niet duidelijk welke regel bedoeld wordt. Dit staat er nu (vraag welke het "
         "is, zeg niet dat het gedaan is):\n")
GEHEUGEN_NU = ("GEHEUGEN NU (dit staat echt opgeslagen; gebruik alleen dit. Staat iets er niet in, zeg dan eerlijk dat je het "
               "niet hebt opgeslagen):\n")
GEHEUGEN_LEEG = ("GEHEUGEN NU: er staat niets opgeslagen. Zeg eerlijk dat je niets uit eerdere gesprekken onthouden hebt "
                 "en dat ze kunnen zeggen: \"onthoud dat ...\".")


def _instellingen() -> dict:
    try:
        import json
        from pathlib import Path
        return json.loads((Path(__file__).parent / "instellingen.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def register(ctx) -> None:
    i = _instellingen()
    b = Beurten(schrijven=bool(i.get("schrijven", True)), bewaken=bool(i.get("bewaken", True)))
    ctx.register_hook("pre_llm_call", b.begin)
    ctx.register_hook("post_tool_call", b.tool)
    ctx.register_hook("transform_llm_output", b.filter)
    ctx.register_middleware("llm_execution", b.middleware)
