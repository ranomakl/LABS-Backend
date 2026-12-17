# -*- test-case-name: backend.test.test_aufzeichnung -*-
"""Verdichtete Aufzeichnung der Messwerte eines Laufs (01.12.2026, fuer lange Laeufe wie 72 h).

Seit 17.12.2026 gibt es einen Standard fuer ALLE Routinen: Block `aufzeichnung:` ganz oben in der Config
(Vorgabe: 5 s bei allen Versuchen). Ein Block `aufzeichnung:` im Eintrag einer Routine unter experiments:
(z.B. kolbe_elektrolyse_2k_lang) ueberschreibt ihn Eintrag fuer Eintrag (ExperimentFactory). Ohne beide
Bloecke (oder mit takt_s: 0) steht JEDER Messwert in values.json. Mit takt_s > 0:

- Zahlenwerte: ein Wert je Takt und Observable - der Mittelwert der Messungen im Takt (mittelwert: true)
  oder der letzte Wert im Takt (mittelwert: false). Der allererste und der allerletzte Messwert stehen
  zusaetzlich unveraendert drin (Startwert, Endstand von Zaehler und Ladung).
- Texte und ja/nein (Einheiten, Status, Pumpe laeuft): nur bei AENDERUNG - eine Einheit steht einmal drin.
- `nur_bei_messung` (z.B. microgc.gc_*): jeder Wert einzeln mit seinem Zeitstempel, nie gemittelt; die
  Auswertung traegt ihn nur in der Zeile ein, in der er gemessen wurde.
- `ohne` (z.B. microgc.gc_*_norm): wird gar nicht aufgezeichnet.
- Geraetezustaende ("state") immer vollstaendig.

Dazu zwei Einstellungen fuer den Lauf selbst (unabhaengig von takt_s):
- `zwischenspeichern_min`: values.json alle N Minuten schreiben, nicht erst am Ende - ein Absturz kostet
  dann hoechstens N Minuten Messwerte.
- `log_level` (z.B. warn): waehrend des Laufs schreiben log.txt/log.json im Lauf-Ordner UND
  backend_stdout.log / logs/log.json nur noch ab dieser Stufe (sonst ~18 GB in 72 h, jede Zeile viermal).
  Zeilen des Experiments selbst und des Setups bleiben. Nach dem Lauf gilt wieder log_level der config.

Die Geraete werden unveraendert oft abgefragt (Monitoring, Ladungsintegral, Fehlererkennung); verdichtet
wird nur, was in values.json landet. Muster sind 'geraet.observable' mit * als Platzhalter."""
from fnmatch import fnmatchcase


def _ist_zahl(wert):
    return isinstance(wert, (int, float)) and not isinstance(wert, bool)


def einstellungen(block) -> dict:
    """Block `aufzeichnung:` einer Routine in eine vollstaendige Einstellung (auch fuer lauf.json)."""
    block = block if isinstance(block, dict) else {}
    try:
        takt = max(0.0, float(block.get("takt_s") or 0))
    except (TypeError, ValueError):
        takt = 0.0
    log_level = str(block.get("log_level") or "").strip().lower()
    try:
        speichern = max(0.0, float(block.get("zwischenspeichern_min") or 0))
    except (TypeError, ValueError):
        speichern = 0.0
    return {
        "takt_s": takt,
        # nur waehrend dieses Laufs: Logs erst ab dieser Stufe (z.B. warn), None = wie log_level der config
        "log_level": log_level if log_level in ("debug", "info", "warn", "error", "critical") else None,
        # values.json alle N Minuten zwischenspeichern (0 = nur am Ende wie bisher)
        "zwischenspeichern_min": speichern,
        "mittelwert": bool(block.get("mittelwert", True)),
        "ohne": [str(m) for m in (block.get("ohne") or [])],
        "nur_bei_messung": [str(m) for m in (block.get("nur_bei_messung") or [])],
    }


class _Takt:
    """Laufender Takt einer Zahlen-Observable."""
    __slots__ = ("start", "nummer", "n", "summe_t", "summe_w", "erster", "gleich", "letzter", "geschrieben_t")

    def __init__(self, start):
        self.start = start          # Zeitstempel des ersten Messwerts = Beginn von Takt 0
        self.nummer = 0
        self.n = 0
        self.summe_t = 0.0
        self.summe_w = 0.0
        self.erster = None
        self.gleich = True          # alle Werte im Takt gleich -> Wert unveraendert uebernehmen (int bleibt int)
        self.letzter = None         # (t, wert) des juengsten Messwerts
        self.geschrieben_t = start  # Zeitstempel des zuletzt geschriebenen Punkts


class Aufzeichnung:
    def __init__(self, ziel: dict, config=None):
        """ziel: {geraetename: {observable: [(t, wert), ...]}} - Experiment.observed_updates.
        config: der Block `aufzeichnung:` der Routine (dict) oder None."""
        self.ziel = ziel
        self.einstellung = einstellungen(config)
        self.takt_s = self.einstellung["takt_s"]
        self.aktiv = self.takt_s > 0
        self._mittelwert = self.einstellung["mittelwert"]
        self._art = {}       # (geraet, observable) -> "roh" | "ohne" | "takt"
        self._takte = {}     # (geraet, observable) -> _Takt

    def _art_von(self, geraet, observable):
        schluessel = (geraet, observable)
        art = self._art.get(schluessel)
        if art is None:
            name = f"{geraet}.{observable}"
            if observable == "state":
                art = "roh"
            elif any(fnmatchcase(name, muster) for muster in self.einstellung["ohne"]):
                art = "ohne"
            elif any(fnmatchcase(name, muster) for muster in self.einstellung["nur_bei_messung"]):
                art = "roh"
            else:
                art = "takt"
            self._art[schluessel] = art
        return art

    def eintragen(self, geraet, observable, wert, zeit):
        if not self.aktiv:
            self.ziel[geraet][observable].append((zeit, wert))
            return
        art = self._art_von(geraet, observable)
        if art == "ohne":
            return
        reihe = self.ziel[geraet][observable]
        if art == "roh":
            reihe.append((zeit, wert))
            return
        schluessel = (geraet, observable)
        if not _ist_zahl(wert):
            # Text / ja-nein: offenen Zahlen-Takt abschliessen, dann nur bei Aenderung eintragen
            takt = self._takte.pop(schluessel, None)
            if takt is not None:
                self._schliesse(reihe, takt, endgueltig=True)
            if not reihe or reihe[-1][1] != wert:
                reihe.append((zeit, wert))
            return
        takt = self._takte.get(schluessel)
        if takt is None:
            reihe.append((zeit, wert))           # erster Messwert unveraendert
            self._takte[schluessel] = _Takt(zeit)
            return
        nummer = int((zeit - takt.start) // self.takt_s)
        if nummer != takt.nummer:
            self._schliesse(reihe, takt)
            takt.nummer = nummer
        if takt.n == 0:
            takt.erster = wert
            takt.gleich = True
        elif wert != takt.erster:
            takt.gleich = False
        takt.n += 1
        takt.summe_t += zeit
        takt.summe_w += wert
        takt.letzter = (zeit, wert)

    def _schliesse(self, reihe, takt, endgueltig=False):
        if takt.n:
            if self._mittelwert:
                zeit = takt.summe_t / takt.n
                wert = takt.erster if takt.gleich else takt.summe_w / takt.n
            else:
                zeit, wert = takt.letzter
            reihe.append((zeit, wert))
            takt.geschrieben_t = zeit
            takt.n = 0
            takt.summe_t = takt.summe_w = 0.0
        if endgueltig and takt.letzter is not None and takt.letzter[0] > takt.geschrieben_t:
            reihe.append(takt.letzter)           # letzter Messwert unveraendert (Endstand)
            takt.geschrieben_t = takt.letzter[0]

    def abschliessen(self):
        """Offene Takte in die Reihen schreiben (vor dem Speichern von values.json). Mehrfach aufrufbar."""
        for (geraet, observable), takt in self._takte.items():
            self._schliesse(self.ziel[geraet][observable], takt, endgueltig=True)
