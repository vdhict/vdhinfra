#!/usr/bin/env python3
"""B1 (chg-2026-11-28-114): candidate proper-name terms from LIVE family prompt/memory bytes on stdin.
Writes one term per line to argv[1] (mode 600). Prints counts only, never a term.
Rule: a capitalised word (>=3 letters) that is NOT the first word of a line, list item or sentence, and not in a
short stoplist of generic words (weekday/month/language/product words). Over-inclusion is preferred (recall);
the term list is used only to REFUSE test prompts."""
import os, re, sys

STOP = set("""
Ik Je Jij Jouw Hij Zij Wij We Ze Het De Een Dit Dat Deze Die Als Maar En Of Want Dus Ook Niet Geen Wel Nooit Altijd
Wat Wie Waar Wanneer Waarom Hoe Welke Bij Voor Na Met Van In Op Aan Om Uit Door Over Tot Tegen Zonder Onder Boven
Maandag Dinsdag Woensdag Donderdag Vrijdag Zaterdag Zondag Januari Februari Maart April Mei Juni Juli Augustus
September Oktober November December Nederlands Nederlandse Engels Engelse Duits Frans Nederland
The You Your This That If When Do Don Never Always Use Not Only
Hermes Studio Open WebUI Claude Markdown Python JSON SOUL MEMORY USER Bijlage
""".split())

WORD = re.compile(r"[A-ZÀ-Ý][A-Za-zÀ-ÿ'’-]{2,}")


def main() -> int:
    tekst = sys.stdin.buffer.read().decode("utf-8", "replace")
    terms, lines = set(), 0
    for line in tekst.splitlines():
        lines += 1
        body = re.sub(r"^\s*(?:[-*#>]+|\d+[.)])\s*", "", line)
        # sentence starts: start of body and after . ! ? : followed by space
        starts = {0} | {m.end() for m in re.finditer(r"[.!?:]\s+", body)}
        for m in WORD.finditer(body):
            w = m.group(0).strip("'’-")
            if m.start() in starts or w in STOP or len(w) < 3:
                continue
            if w.isupper() and len(w) <= 4:   # acronyms (API, PDF) say nothing about a person
                continue
            terms.add(w)
    fd = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(sorted(terms)) + "\n")
    os.chmod(sys.argv[1], 0o600)
    print(f"regels_gelezen={lines} kandidaat_termen={len(terms)} modus=600")
    return 0


if __name__ == "__main__":
    sys.exit(main())
