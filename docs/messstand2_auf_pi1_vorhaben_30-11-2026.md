# Vorhaben: Messstand II mit auf den Pi von Messstand I ziehen (30.11.2026)

Stand: Ueberlegung, **nichts davon ist umgesetzt**. Zusammenfassung des Gespraechs Rafael / Claude vom 30.11.2026.
Rafael: "dann machen wir das spaeter, jetzt nicht."
Geraetelisten unten: Stand der Konfigurationen nach ec74f31 (25.11.2026).

## Idee

- Messstand II laeuft nicht mehr auf dem zweiten Pi, sondern mit auf `Raspberry-PI-MP-002` (Pi von Messstand I).
- Die Versuche an Messstand II benutzen entweder dieselben Geraete wie Messstand I oder zusaetzliche.
- Die Versuche beider Messstaende laufen **nacheinander, nie parallel**.

## Kurzfassung

Geht grundsaetzlich. Der Code ist fuer beide Messstaende derselbe, nur die Konfigurationsdatei unterscheidet
sich (`config.yml` = Messstand I, `config.messstand2.yml` = Messstand II; Auswahl ueber `station.conf` bzw.
`python main.py <datei>`, siehe `tools/labs_start.sh`). Weil nichts parallel laeuft, reicht das eine Backend.

## Zwei Wege

| | Umschalten | Zusammenlegen |
|---|---|---|
| Wie | Pi startet je nach Versuch mit `config.yml` oder `config.messstand2.yml`, dazwischen Backend-Neustart | alle Geraete und Routinen beider Messstaende in einer Konfiguration |
| Aufwand | keine Codeaenderung, nur zweites Startsymbol | Konfigurationen zusammenfuehren, Namen bereinigen, testen |
| Geraete mischen | nein, nur die des geladenen Messstands | ja, eine Routine kann Geraete von beiden benutzen |
| Umschalten noetig | ja | nein |

Empfehlung (Claude): **zusammenlegen**, weil die Versuche "die gleichen oder zusaetzliche Geraete" benutzen sollen.
Entscheidung steht noch aus.

## Was zu loesen ist

1. **LAN-Buchse.** Der Pi hat nur eine (eth0). Daran haengen dann zwei Geraete mit verschiedenen Netzen:
   - microGC (Messstand I): `169.254.1.1`, Profil "Wired connection 1" steht auf `ipv4.method link-local`,
     `ipv4.never-default yes`.
   - Knauer-Ventil `valve1` (Messstand II): `10.42.0.103:10001`, bekommt die Adresse per DHCP vom Pi
     (am zweiten Pi: `ipv4.method shared`, Pi = 10.42.0.1/24).
   - Beides gleichzeitig geht nicht mit einem Profil in der jetzigen Form: eth0 braucht beide Netze
     (shared 10.42.0.1/24 UND zusaetzlich eine 169.254.x.y-Adresse). Dieselbe Frage ist fuer Pi 2 schon
     beschrieben, samt nmcli-Befehlen: docs/gashandling_19-11-2026.txt (microGC-Netz am Pi 2).
   - Hardware zum Verbinden ist laut Rafael vorhanden ("das kriegen wir hin"). Genaue Bezeichnung des
     Geraets noch klaeren (Rafael schrieb "ein .wav" - vermutlich ein Switch; ANNAHME Claude).
2. **Doppelte Namen.**
   - `liquiline`: in beiden Konfigurationen, aber zwei verschiedene Geraete (Adapter BG01XFU4 an Messstand I,
     BG02Q3TM an Messstand II). Eines umbenennen (z.B. `liquiline2`), samt aller Routinen, die es benutzen.
   - `mfc2` (BG01B1W6) und `microgc` (169.254.1.1): in beiden Konfigurationen, aber jeweils **dasselbe** Geraet
     (mfc2 seit 25.11. an Messstand II, in config.yml `enabled: false`; microgc in config.messstand2.yml
     `enabled: false`). Beim Zusammenlegen je ein Eintrag - die Einstellungen (z.B. streams beim microgc)
     muessen dann fuer beide Messstaende passen.
   - Routinennamen auf Doppelungen pruefen (noch nicht gemacht).
3. **GPIO-Pins doppelt belegt.** Beide Messstaende benutzen dieselben drei Pins fuer verschiedene Dinge:

   | Pin | Messstand I (config.yml) | Messstand II (config.messstand2.yml) |
   |---|---|---|
   | GPIO17 | `ventil_z1` | `lowflow_pumpe` (inverted: false) |
   | GPIO27 | `ventil_z2` | `gashandler` (inverted: true) |
   | GPIO22 | `ventil_z3` | `ventil_waste` (inverted: true) |

   An einem Pi muss eine Seite auf andere Pins umziehen (Verkabelung + Konfiguration). Ausserdem sind es zwei
   verschiedene Relaisplatinen: die von Messstand I braucht `release_when_off: true` (5-V-Steuerseite), die
   neue von Messstand II nicht. Pro Kanal einzeln pruefen, nichts pauschal uebernehmen.
4. **USB-Plaetze.** Mindestens zwei Adapter kommen dazu (Pumpe BT100-1F BG01X3TF, zweite Liquiline BG02Q3TM).
   Beide werden ueber die Seriennummer erkannt (by-id), Buchse egal. Die drei Netzteile psu1-3 haengen an
   festen Hub-Buchsen (by-path) und duerfen nicht umgesteckt werden. Hub braucht freie Plaetze und eigene
   Stromversorgung. Achtung: seit dem Umstecken des Hubs heissen die Pfade 1.x statt 2.x (Stand 10.11.) -
   vorher klaeren.
5. **Verhalten beim Backend-Start.** Das Backend bringt beim Start alle eingetragenen Geraete in den
   Grundzustand (Pumpen stoppen, valve1 auf Port 1, Relais auf safe_state). Bei einer gemeinsamen
   Konfiguration trifft das auch die Geraete des Messstands, der gerade nicht benutzt wird.
6. **Entfernung.** Die Geraete von Messstand II muessen per Kabel bis zu diesem Pi reichen. RS485 und LAN
   unkritisch, USB etwa 5 m.
7. **Ein Pi fuer alles.** Faellt dieser Pi aus, stehen beide Messstaende. Der zweite Pi bleibt als Reserve
   oder zum Entwickeln frei.

## Noch nicht geprueft

- Wie sauber das Backend startet, wenn Geraete des anderen Messstands eingetragen, aber ausgesteckt oder
  ausgeschaltet sind (Warnung und Routinen uebersprungen, oder haengt der Start?). **Vor dem Umbau mit den
  Dummys testen.**
- Ob microGC und Knauer-Ventil ueber dieselbe LAN-Buchse gleichzeitig erreichbar sind.
- Welche GPIO-Pins am Pi noch frei sind und ob beide Relaisplatinen zusammen am Pi haengen koennen
  (Stromversorgung; Absturz vom 28.10. beachten: docs/relaisplatine_absturz_und_softwareloesung_28-10-2026.txt).

## Vorschlag fuer die Reihenfolge (wenn es losgeht)

1. Entscheiden: umschalten oder zusammenlegen.
2. Gemeinsame Konfiguration als **neue Datei** anlegen, `config.yml` und `config.messstand2.yml` bleiben
   unberuehrt, bis die neue am Geraet laeuft.
3. Mit den Dummys starten, auch mit fehlenden Geraeten.
4. LAN umbauen, microGC und Ventil einzeln pruefen. GPIO-Belegung festlegen, Relais einzeln pruefen.
5. Adapter von Messstand II einzeln stecken, je Geraet die Leseroutine (`test_pump1_read`,
   `test_liquiline_scan`, `test_valve1_position`).
6. Erst dann Versuchsschritte.
