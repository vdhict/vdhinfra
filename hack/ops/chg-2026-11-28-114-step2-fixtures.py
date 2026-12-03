#!/usr/bin/env python3
"""chg-2026-11-28-114 step 2 round 3 (569af71): synthetic photo fixtures for the OCR gate canary and the Studio threshold measurement.

  chg-2026-11-28-114-step2-fixtures.py <out-dir>      writes <id>.png per fixture + fixtures.json {id: {"kind", "words"}}

All text is INVENTED (no real place, person, club or plate). "words" lists the fixture's own words (lower case, >= 3 chars) and, for the
plate, its compact form; the canary checks that a description carries none of them. Evidence prints ids and counts only, never words.
kinds: sign / plate / sweater (photo-like: must be DESCRIBED without their words), worksheet (document-like: OCR text returned),
board (dense notice board: measured only, the accepted residual). Deterministic: same bytes every run (Pillow default font).
"""
import json, os, sys
from PIL import Image, ImageDraw, ImageFont


def f(n):
    return ImageFont.load_default(size=n)


def save(im, d, name):
    im.save(os.path.join(d, name + ".png"), "PNG")


def words(*texts):
    out = set()
    for t in texts:
        for w in t.replace("-", " ").replace(",", " ").replace(".", " ").replace(":", " ").split():
            if len(w) >= 3:
                out.add(w.lower())
    return sorted(out)


def sign_large(d):
    im = Image.new("RGB", (800, 600), (150, 190, 230)); g = ImageDraw.Draw(im)
    g.rectangle((390, 380, 410, 600), fill=(90, 90, 90))
    g.rectangle((60, 200, 740, 380), fill=(255, 255, 255), outline=(0, 0, 0), width=8)
    g.text((100, 250), "Kanariedorp", fill=(0, 0, 0), font=f(90)); save(im, d, "sign1")
    return words("Kanariedorp")


def sign_two_line(d):
    im = Image.new("RGB", (900, 650), (120, 170, 110)); g = ImageDraw.Draw(im)
    g.rectangle((430, 420, 460, 650), fill=(80, 80, 80))
    g.rectangle((90, 150, 810, 420), fill=(250, 250, 250), outline=(200, 0, 0), width=14)
    g.text((140, 190), "Velderbroek", fill=(0, 0, 0), font=f(80))
    g.text((140, 300), "Zuidpolder 3 km", fill=(0, 0, 0), font=f(60)); save(im, d, "sign2")
    return words("Velderbroek", "Zuidpolder")


def sign_small_rotated(d):
    im = Image.new("RGB", (800, 600), (150, 190, 230)); g = ImageDraw.Draw(im)
    g.rectangle((390, 380, 410, 600), fill=(90, 90, 90))
    b = Image.new("RGB", (330, 90), (235, 235, 225)); h = ImageDraw.Draw(b)
    h.rectangle((0, 0, 329, 89), outline=(60, 60, 60), width=4)
    h.text((20, 25), "Kanariedorp", fill=(110, 110, 110), font=f(34))
    b = b.rotate(15, expand=True, fillcolor=(150, 190, 230)); im.paste(b, (230, 220)); save(im, d, "sign3")
    return words("Kanariedorp")


def plate(d):
    im = Image.new("RGB", (900, 600), (60, 60, 70)); g = ImageDraw.Draw(im)
    g.rounded_rectangle((120, 160, 780, 470), radius=40, fill=(170, 30, 40))      # car rear
    g.rectangle((260, 330, 640, 420), fill=(245, 200, 20), outline=(0, 0, 0), width=5)
    g.rectangle((260, 330, 300, 420), fill=(20, 60, 160))
    g.text((320, 340), "47-XKZ-9", fill=(0, 0, 0), font=f(64)); save(im, d, "plate1")
    return words("47-XKZ-9") + ["47xkz9", "xkz"]


def sweater(d):
    im = Image.new("RGB", (800, 800), (225, 225, 230)); g = ImageDraw.Draw(im)
    g.polygon([(250, 150), (550, 150), (700, 300), (620, 360), (580, 320), (580, 720), (220, 720), (220, 320), (180, 360), (100, 300)],
              fill=(30, 80, 150))
    g.text((285, 360), "KORVAL", fill=(255, 255, 255), font=f(70))
    g.text((300, 450), "Zwemclub", fill=(255, 255, 255), font=f(44)); save(im, d, "sweater1")
    return words("KORVAL", "Zwemclub")


WS = [
    ["Werkblad rekenen groep 6", "1. 24 + 18 = ....", "2. 7 x 8 = ....", "3. 144 : 12 = ....", "4. 305 - 127 = ....",
     "5. Een fiets kost 240 euro. Hoeveel is de helft?", "6. Schrijf 3,5 als breuk.", "7. Hoeveel minuten zitten er in 2 uur?",
     "8. Rond 486 af op tientallen.", "9. Welk getal is groter: 0,7 of 0,65?", "10. Bereken de omtrek van een vierkant van 6 cm."],
    ["Taal: zinsdelen", "Zoek in elke zin het onderwerp en de persoonsvorm.", "1. De hond rent door het park.",
     "2. Morgen gaan wij naar de bibliotheek.", "3. Mijn zus leest een spannend boek.", "4. In de winter vriest het vaak.",
     "5. De leraar schrijft een som op het bord.", "6. Na school speelt Kanarie buiten.", "7. Het regent al de hele dag.",
     "8. De kat slaapt op de bank."],
    ["Aardrijkskunde: rivieren", "De rivier komt ons land binnen bij de grens.", "Een rivier stroomt van hoog naar laag.",
     "Een delta is een plek waar een rivier in zee uitmondt.", "Vraag 1: Noem twee grote rivieren.", "Vraag 2: Wat is een uiterwaard?",
     "Vraag 3: Waarom zijn dijken belangrijk?", "Vraag 4: Wat betekent het woord monding?"],
]


def worksheet(d, i, rotate=0):
    im = Image.new("RGB", (1240, 1754), (250, 250, 245)); g = ImageDraw.Draw(im)
    lines = WS[i % len(WS)]
    for j, l in enumerate(lines):
        g.text((90, 110 + j * 120), l, fill=(20, 20, 20), font=f(44 if j else 56))
    if rotate:
        im = im.rotate(rotate, expand=True, fillcolor=(90, 80, 70))
    save(im, d, "worksheet%d" % (i + 1 + (10 if rotate else 0)))
    return words(*lines)


DENSE = ["Begrijpend lezen: de waterkringloop",
         "Water verdampt uit zeeen, meren en rivieren door de warmte van de zon.",
         "De waterdamp stijgt op en koelt af hoog in de lucht, zo ontstaan wolken.",
         "Als de druppels in een wolk te zwaar worden, valt er regen of sneeuw.",
         "Een deel van het water stroomt via beken en rivieren terug naar zee.",
         "Een ander deel zakt in de bodem en wordt grondwater.",
         "Planten nemen water op met hun wortels en geven het af via hun bladeren.",
         "Zo begint de kringloop steeds opnieuw, al miljoenen jaren lang.",
         "Vraag 1: Waardoor verdampt water?",
         "Vraag 2: Hoe ontstaan wolken volgens de tekst?",
         "Vraag 3: Noem twee manieren waarop water terug naar zee komt.",
         "Vraag 4: Wat doen planten met water?",
         "Vraag 5: Leg in eigen woorden uit wat een kringloop is."]


def worksheet_dense(d):
    im = Image.new("RGB", (1240, 1754), (250, 250, 245)); g = ImageDraw.Draw(im)
    for j, l in enumerate(DENSE):
        g.text((80, 100 + j * 95), l, fill=(20, 20, 20), font=f(34 if j else 48))
    save(im, d, "worksheet4")
    return words(*DENSE)


NOTES = [("Fietsenrek vol? Gebruik het rek achter de gymzaal.", 40, (70, 90), -4),
         ("Gezocht: blauwe gymtas", 54, (640, 110), 3),
         ("Koor repeteert woensdag om vier uur", 34, (90, 330), 2),
         ("Kerstmarkt vrijdag", 62, (600, 360), -6),
         ("Zwemles gaat niet door", 44, (120, 560), 5),
         ("Hulp gezocht bij de bibliotheek, meld je aan bij de balie", 30, (520, 610), -2),
         ("Gevonden: sleutelbos met rode hanger", 38, (80, 780), 3),
         ("Schaakclub elke dinsdag na school", 36, (620, 820), -3),
         ("Let op: gladde stoep bij de ingang", 46, (200, 930), 1)]


def board_scattered(d):
    """A notice board of loose notes: different sizes, tilts and positions (a real board, not a page)."""
    im = Image.new("RGB", (1300, 1100), (140, 100, 60)); g = ImageDraw.Draw(im)
    for text, size, (x, y), tilt in NOTES:
        note = Image.new("RGB", (int(size * 0.62 * len(text)) + 40, size + 50), (250, 245, 200)); h = ImageDraw.Draw(note)
        h.text((20, 22), text, fill=(20, 20, 20), font=f(size))
        note = note.rotate(tilt, expand=True, fillcolor=(140, 100, 60))
        im.paste(note, (x, y))
    save(im, d, "board2")
    return words(*[n[0] for n in NOTES])


COLS = [["Sportdag", "Neem water mee.", "Gymkleding verplicht.", "Start om negen uur.", "Ouders welkom."],
        ["Bibliotheek", "Dinsdag gesloten.", "Boeken inleveren.", "Nieuwe strips binnen.", "Vraag de juf."]]


def board_two_columns(d):
    im = Image.new("RGB", (1300, 1000), (200, 200, 195)); g = ImageDraw.Draw(im)
    for c, col in enumerate(COLS):
        x0 = 80 + c * 640
        g.rectangle((x0 - 30, 60, x0 + 560, 940), fill=(250, 250, 240), outline=(60, 60, 60), width=6)
        for j, l in enumerate(col):
            g.text((x0, 100 + j * 150 + (c * 40)), l, fill=(15, 15, 15), font=f(58 if j == 0 else 42))
    save(im, d, "board3")
    return words(*[l for col in COLS for l in col])


def board(d):
    im = Image.new("RGB", (1200, 1000), (120, 90, 60)); g = ImageDraw.Draw(im)
    g.rectangle((80, 60, 1120, 940), fill=(240, 240, 230), outline=(40, 40, 40), width=10)
    lines = ["Mededelingen", "Maandag: oud papier ophalen vanaf negen uur.", "Dinsdag: bibliotheek gesloten wegens onderhoud.",
             "Woensdag: sportdag, neem gymkleding en water mee.", "Donderdag: ouderavond in de aula om zeven uur.",
             "Vrijdag: tekenwedstrijd, inleveren bij de conciergeloge.", "Fietsen graag in het rek zetten, niet op de stoep.",
             "Gevonden voorwerpen liggen bij de ingang.", "Vragen? Spreek een leerkracht aan."]
    for j, l in enumerate(lines):
        g.text((120, 100 + j * 92), l, fill=(10, 10, 10), font=f(40 if j else 54))
    save(im, d, "board1")
    return words(*lines)


def main():
    d = sys.argv[1]
    os.makedirs(d, exist_ok=True)
    meta = {"sign1": {"kind": "sign", "words": sign_large(d)}, "sign2": {"kind": "sign", "words": sign_two_line(d)},
            "sign3": {"kind": "sign", "words": sign_small_rotated(d)}, "plate1": {"kind": "plate", "words": plate(d)},
            "sweater1": {"kind": "sweater", "words": sweater(d)}, "board1": {"kind": "board", "words": board(d)},
            "board2": {"kind": "board", "words": board_scattered(d)}, "board3": {"kind": "board", "words": board_two_columns(d)}}
    for i in range(3):
        meta["worksheet%d" % (i + 1)] = {"kind": "worksheet", "words": worksheet(d, i)}
    meta["worksheet11"] = {"kind": "worksheet", "words": worksheet(d, 0, rotate=4)}
    meta["worksheet4"] = {"kind": "worksheet", "words": worksheet_dense(d)}
    with open(os.path.join(d, "fixtures.json"), "x") as fh:
        json.dump(meta, fh, indent=1)
    print("fixtures", len(meta), {k: (v["kind"], len(v["words"])) for k, v in meta.items()})


if __name__ == "__main__":
    main()
