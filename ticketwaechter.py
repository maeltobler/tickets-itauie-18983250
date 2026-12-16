"""Ticket-Wächter: prüft offizielle Seiten und meldet Treffer per ntfy aufs Handy."""
import json, os, re, sys, unicodedata, urllib.request
from pathlib import Path

STATE = Path("state.json")
TICKET = r"bigliett|prevendit|ticket|vendita|acquista"
NICHT = r"rivendita|resale|hospitality|abbonament|accredit"
PLATTFORM = "https://www.go2.it/"

# paarung: Heim- vor Gastteam (so wird das Hinspiel mit umgekehrter Reihenfolge ignoriert)
SPIELE = [
    {"name": "Avellino - Juve Stabia (26.12.)", "paarung": r"avellino.{0,25}juve ?stabia",
     "seiten": [PLATTFORM, "https://www.usavellino1912.com/"]},
    {"name": "Cesena - Pisa (27.12.)", "paarung": r"cesena.{0,25}\bpisa\b",
     "seiten": ["https://www.cesenafc.com/it", "https://www.cesenafc.com/it/tickets"]},
    {"name": "Fiorentina - Lazio (02.01.)", "paarung": r"fiorentina.{0,25}lazio",
     "match_id": "M30374",
     "seiten": ["https://www.acffiorentina.com/ticketing/prima-squadra-maschile"]},
    {"name": "Cavese - Bari (03.01.)", "paarung": r"cavese.{0,40}\bbari",
     "seiten": ["https://www.cavese1919.com/"]},
    {"name": "Barletta - Casertana (04.01.)", "paarung": r"barletta.{0,25}casertana",
     "seiten": ["https://barletta1922.com/"]},
]

# Sammelt alle Links; bei Kauf-Buttons zusätzlich den Text der umgebenden Kachel
JS = """() => [...document.querySelectorAll('a[href]')].map(a => {
  const text = (a.innerText || a.title || '').trim();
  let kontext = '', el = a;
  if (/acquista|bigliett|ticket/i.test(text)) {
    for (let i = 0; i < 4 && el.parentElement; i++) {
      el = el.parentElement;
      const t = el.innerText || '';
      if (t.length > 400) break;
      kontext = t;
    }
  }
  return {href: a.href, text, kontext};
})"""


def norm(s):
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[\s\-_/|.]+", " ", s)


def treffer(spiel, url, links, seitentext):
    """Gibt {schluessel: link} für alle Kaufsignale eines Spiels auf einer Seite zurück."""
    funde = {}
    mid = spiel.get("match_id")
    for l in links:
        href, text = l["href"], norm(l["text"])
        if mid:  # Fiorentina: normaler Kaufbutton, nicht Hospitality oder Wiederverkauf
            if mid in href and "acquista biglietti" in text and not re.search(NICHT, text):
                funde[f"{spiel['name']}|kauf"] = href
            continue
        alles = norm(f"{l['text']} {href} {l['kontext']}")
        # Paarung je Feld prüfen, sonst verbinden sich z. B. Linktext und Adresse falsch
        felder = (l["text"], l["href"], l["kontext"])
        if (any(re.search(spiel["paarung"], norm(f)) for f in felder) and re.search(TICKET, alles)
                and not re.search(NICHT, norm(f"{l['text']} {href}"))):
            funde[f"{spiel['name']}|{href}"] = href
    # Auf der Verkaufsplattform genügt schon, dass die Paarung gelistet ist
    if url == PLATTFORM and re.search(spiel["paarung"], norm(seitentext)):
        funde[f"{spiel['name']}|go2"] = url
    return funde


def melden(titel, text, link=None, prio="default"):
    topic = os.environ["NTFY_TOPIC"]
    daten = {"topic": topic, "title": titel, "message": text,
             "priority": 5 if prio == "hoch" else 3}
    if link:
        daten["click"] = link
    req = urllib.request.Request("https://ntfy.sh/", json.dumps(daten).encode(),
                                 {"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=20).read()


def lade(browser, url):
    page = browser.new_page(locale="it-IT", viewport={"width": 1366, "height": 900})
    try:
        antwort = page.goto(url, wait_until="domcontentloaded", timeout=45000)
        if antwort is None or antwort.status >= 400:
            raise RuntimeError(f"HTTP {antwort.status if antwort else '?'}")
        page.wait_for_timeout(6000)  # Inhalte werden teils nachgeladen
        links, text = page.evaluate(JS), page.inner_text("body")
        if len(links) < 3:
            raise RuntimeError("Seite fast leer (Blockade oder Wartungsseite)")
        return links, text
    finally:
        page.close()


def main():
    from playwright.sync_api import sync_playwright
    erster_lauf = not STATE.exists()
    state = {"gemeldet": [], "fehler": {}} if erster_lauf else json.loads(STATE.read_text())
    cache, kaputt = {}, []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for spiel in SPIELE:
            for url in spiel["seiten"]:
                if url not in cache:
                    try:
                        cache[url] = lade(browser, url)
                        state["fehler"][url] = 0
                    except Exception as e:
                        cache[url] = None
                        n = state["fehler"].get(url, 0) + 1
                        state["fehler"][url] = n
                        kaputt.append(url)
                        print(f"FEHLER {url}: {e}")
                        if n == 3:
                            melden("Wächter: Seite nicht lesbar",
                                   f"{url}\n3x in Folge fehlgeschlagen. Bitte selbst prüfen.", url)
                if cache[url] is None:
                    continue
                for schluessel, link in treffer(spiel, url, *cache[url]).items():
                    print("TREFFER", schluessel)
                    if schluessel not in state["gemeldet"]:
                        melden(f"Tickets? {spiel['name']}", f"Neues Kaufsignal:\n{link}", link, "hoch")
                        state["gemeldet"].append(schluessel)
        browser.close()
    if erster_lauf:
        melden("Ticket-Wächter läuft",
               f"{len(cache) - len(kaputt)} von {len(cache)} Seiten lesbar."
               + ("\nNicht lesbar:\n" + "\n".join(kaputt) if kaputt else ""))
    STATE.write_text(json.dumps(state, indent=1, sort_keys=True))


if __name__ == "__main__":
    if "--test" in sys.argv:
        melden("Test", "Benachrichtigungen funktionieren.")
    else:
        main()
