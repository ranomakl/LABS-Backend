# -*- test-case-name: backend.test.test_auffangglaeser -*-
"""Zwei Auffangglaeser am 3-Wege-Ventil hinter der Low-Flow-Pumpe (Messstand II, Vorgabe 21.12.2026).

Zweck: mehrere Versuche hintereinander (Dauerbetrieb), ohne dass nach jedem Versuch jemand das Glas tauscht.
Das Post-Handling eines Versuchs entleert komplett in EIN Glas. Die Reihenfolge ist fest abwechselnd A, B, A, B:
nach jedem Versuch ist das andere Glas dran. Ein benutztes Glas gilt als "voll", bis der Bediener im Frontend
bestaetigt, dass er es getauscht hat ("frisch"). Ist das Glas, das dran ist, noch voll, wartet das Post-Handling
vor dem ersten Schritt auf diese Bestaetigung - es wird nie in ein volles Glas gepumpt.

Tauscht der Bediener waehrend eines Versuchs das ANDERE Glas, aendert das am laufenden Versuch nichts.

Der Stand steht in einer Datei (logs/auffangglaeser_<pin>.json) und uebersteht einen Neustart des Backends.
A = Relais aus (spannungslose Stellung des Ventils), B = Relais an."""
import json
import os
from pathlib import Path

GLAESER = ("A", "B")
FRISCH, VOLL = "frisch", "voll"


def anderes(glas: str) -> str:
    return "B" if glas == "A" else "A"


class Auffangglaeser:
    def __init__(self, datei):
        self.datei = Path(datei)
        self.zustand = {"A": FRISCH, "B": FRISCH}
        self.naechstes = "A"
        self._laden()

    def _laden(self):
        try:
            with self.datei.open(encoding="utf-8") as handle:
                daten = json.load(handle)
        except (OSError, ValueError):
            return          # keine oder unlesbare Datei: beide frisch, A ist dran
        for glas in GLAESER:
            if daten.get(glas) in (FRISCH, VOLL):
                self.zustand[glas] = daten[glas]
        if daten.get("naechstes") in GLAESER:
            self.naechstes = daten["naechstes"]

    def _speichern(self):
        self.datei.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.datei.with_suffix(self.datei.suffix + ".tmp")
        with tmp.open("w", encoding="utf-8") as handle:
            json.dump({**self.zustand, "naechstes": self.naechstes}, handle)
        os.replace(tmp, self.datei)

    def ist_frisch(self, glas: str) -> bool:
        return self.zustand[glas] == FRISCH

    def benutzen(self, glas: str):
        """Das Entleeren in `glas` beginnt: es gilt ab jetzt als voll, danach ist das andere dran."""
        self.zustand[glas] = VOLL
        self.naechstes = anderes(glas)
        self._speichern()

    def getauscht(self, glas: str):
        """Der Bediener hat `glas` gegen ein leeres getauscht."""
        self.zustand[glas] = FRISCH
        self._speichern()
