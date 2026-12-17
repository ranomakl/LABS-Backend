# Gesamtversuch in einer Routine - Messstand II (15.12.2026)

Vorgabe (15.12.2026): der ganze Versuch soll in EINER Routine laufen, an Messstand II mit der vollen
Kette. Gebaut ist die Ein-Kammer-Routine `gesamtversuch_1k`; Zwei-Kammer entfaellt an Messstand II (Abschnitt 5).

Vorueberlegungen: docs/gesamtroutine_ueberlegungen_10-12-2026.md.

## 1. Ablauf von gesamtversuch_1k

Fuenf Schritte nacheinander, jeder beginnt erst, wenn der vorige fertig ist:

| Nr. | Schritt | Unterroutine | was passiert |
|---|---|---|---|
| 1 | Ansatz | `ansatz_neu` | Carbonsaeure -> Leitsalz -> Wasser -> NaOH, Mindestfuellstand 60 %, pH-Regelung, Auffuellen |
| 2 | Gas-Spuelung | `gv_gas_spuelung` | Gashandler auf Spuelweg, Bronkhorst auf `spuel_gasrate`, WT600 waelzt um, `spuel_minuten` lang |
| 3 | Wege auf Messung | `gas_messweg` | Gashandler auf Messweg, Zaehler auf 0, Bronkhorst ganz auf |
| 4 | Elektrolyse | `gv_elektrolyse_gc` | Netzteil Konstantstrom, WT600, Gaszaehler, pH, microGC-Messplan mit Abschlussmessung |
| 5 | Post-Handling | `posthandling` | leer pumpen, Cyclohexan, zweimal Wasser, Stickstoff (docs/fragen_posthandling_07-12-2026.txt) |

Die Einzelroutinen (ansatz_neu, gas_spuelung, gas_messweg, elektrolyse_gc, posthandling) bleiben unveraendert -
zum Testen einzelner Schritte und zum Weitermachen nach einem Abbruch.

## 2. Parameter (Stand 16.12.: 27; seit 17.12.2026 nur noch 19, das Post-Handling rechnet alles aus `zielvolumen` - docs/posthandling_17-12-2026.md)

| Schritt | Parameter |
|---|---|
| allgemein | `versuch` (Versuchsnummer, Praefix der GC-Laeufe) |
| Ansatz | `vol_carbonsaeure`, `vol_leitsalz`, `vol_wasser`, `vol_naoh`, `ziel_ph`, `toleranz`, `vol_gross`, `vol_klein`, `wartezeit_ph_messung`, `zielvolumen`, `pause_zugabe` |
| Pumpe | `rate` - EINE Flussrate der WT600 fuer Spuelung, Elektrolyse und Post-Handling |
| Gas-Spuelung | `spuel_gasrate`, `spuel_minuten` |
| Elektrolyse | `current`, `max_voltage`, `minutes`, `gc_messungen` (0 = durchgehend, N = N Messungen gleichmaessig verteilt, "0;10;20" = Plan; bis 17.12.2026 `gc_minutes`) |
| Post-Handling | `vol_cyclohexan`, `vol_wasser_1`, `vol_wasser_2`, `leeren_start`, `leeren_cyclohexan`, `leeren_wasser_1`, `leeren_wasser_2`, `n2_minuten` |

Excel-Upload (Frontend, versuchsplan_vorlagen/kolbe_flow_v1.yml, Block `gesamtversuch_1k`): ein Plan belegt 11
der 27 Felder vor - versuch, vol_wasser, vol_carbonsaeure, vol_naoh, ziel_ph, zielvolumen, rate, spuel_minuten,
current, minutes, gc_messungen. Der Rest steht nicht im Plan und wird als "von Hand eintragen" gemeldet.
Ergebnis-Download (16.12.2026, Frontend, Block `ausgabe/gesamtversuch_1k`): Der Lauf beginnt mit dem Ansatz,
das Zeitraster des Protokollblatts zaehlt aber ab Elektrolysebeginn. Nullpunkt ist deshalb "Netzteil an"
(erster Messwert psu1.current > 0,01 A), das Ende "Netzteil aus". Eingetragen werden:
- Exp_protocol, je Zeitpunkt ab Netzteil an: Gasvolumen seit Netzteil an (mfc2.counter, ohne die Spuelung),
  pH (liquiline.ph_value), Zellspannung (psu1.voltage). Zeitpunkte nach Netzteil aus bleiben leer.
- Zeile "After Electrolysis": pH und Spannung am Elektrolyseende (nicht am Ende des Post-Handlings).
- Zeile "Before": pH direkt vor der Elektrolyse.
- Exp_preparation: dosiertes NaOH und End-pH aus dem Ansatz (Stand vor der Elektrolyse - das Post-Handling
  dosiert spaeter Cyclohexan ueber dieselbe Pumpe und beginnt den Zaehler neu).
- Setup_parameter: Datum des Laufs.
Leitfaehigkeit und Temperatur bleiben leer (misst die Liquiline an Messstand II nicht), ebenso kumuliertes H2
(braucht GC-Daten) und das Blatt Exp_postprocessing. War das Netzteil im Lauf nie an (Abbruch im Ansatz),
bleiben Raster und Vorher-Werte leer und das Protokoll sagt es.

## 3. Warum zwei eigene Bausteine (gv_...)

Unterroutinen stellen die Geraete am Ende NICHT in den sicheren Zustand; das macht erst das Ende des ganzen
Versuchs. Als Einzelroutine verlassen sich gas_spuelung und elektrolyse_gc darauf. In der Kette deshalb:

- WT600: `run_and_stop` statt `run_for_minutes`. Der Stopp ist ein normaler Befehl und bestaetigt, bevor der
  naechste Schritt die Pumpe wieder anfasst (sonst zwei Frames gleichzeitig, s. posthandling, Dummy-Lauf
  posttest-2 vom 07.12.).
- Gashandler: nach dem Spuelen ausdruecklich zurueck auf A.
- Netzteil: `output_constant_current` mit `minutes` schaltet den Ausgang nach der Zeit selbst ab. Ohne diese
  Angabe bliebe das Netzteil waehrend des Post-Handlings an (per Test abgesichert).
- Bronkhorst: `measure_for_minutes` beendet seinen Zaehlschritt selbst.

Sonst sind die Bausteine gleich den Einzelroutinen (Test: backend/test/test_gesamtversuch.py).

## 4. Abbruch und Ausfall

- Faellt eine Pumpe oder das Netzteil aus, bricht der GANZE Versuch ab; alle Geraete der Kette werden
  abgeschaltet (Netzteil aus, Pumpen stopp, Relais in Ruhelage). Weitermachen: mit den Einzelroutinen ab dem
  Schritt, der noch fehlt.
- Bricht die pH-Regelung ab (kein pH-Wert, Zielvolumen voll, mehr als 40 Dosen), bricht ebenfalls alles ab -
  die Elektrolyse startet dann nicht.
- Faellt ein anderes Geraet aus (microGC, Bronkhorst, Liquiline), laeuft der Versuch weiter; kommt es zurueck,
  wird es wieder benutzt (docs/kritische_geraete_11-12-2026.md).
- "Stop Experiments" bricht den ganzen Versuch ab.
- Der Versuch dauert viele Stunden und zeichnet alles in EINE values.json auf.

## 5. Zwei-Kammer

Entfaellt (Angabe 16.12.2026): Messstand II hat normalerweise nur eine Kammer, eine Zwei-Kammer-Gesamtroutine
wird dort nicht gebraucht. Zwei-Kammer bleibt an Messstand I (kolbe_elektrolyse_2k); dort gibt es kein
Dosier-Setup und kein Post-Handling, also auch keine Gesamtkette.

## 6. Stand

Tests: backend/test/test_gesamtversuch.py (6 Tests: Kette, Parameter, kettentaugliche Bausteine, Netzteil
schaltet selbst ab). Frontend: tests/test_versuchsplan.py (Vorbelegung aus dem Plan),
tests/test_versuchsplan_befuellen.py (Download mit Nullpunkt Netzteil an).

Dummy-Lauf gv-test-2 (16.12.2026, config.messstand2.dummy.yml, kurze Zeiten: Spuelung 0,5 min, Elektrolyse
2 min, GC durchgehend; Cyclohexan-Port 16 fuer den Lauf auf 6 gelegt und vol_leitsalz 0, weil das Dummy-Ventil
nur 6 Positionen hat): alle 5 Schritte und alle 17 Teilschritte des Post-Handlings nacheinander, Finished nach
18,9 min, kein Fehler, kein Geraeteausfall.
- Ansatz 3,7 min, Gas-Spuelung 0,5 min, Elektrolyse 2,3 min (2 min Strom + GC-Abschlussmessung), Post-Handling 12,4 min.
- Netzteil: Ausgang an beim Start der Elektrolyse, AUS nach genau 2 min - vor dem Post-Handling.
- microGC: 11 Laeufe GV2_0 ... GV2_1.9 min und die Abschlussmessung GV2_Ende 2.1 min; erst danach ging es weiter.
- WT600: laeuft und stoppt zwischen allen Schritten sauber (Spuelung, Elektrolyse, 7x Umpumpen).
Ein erster Versuch (gv-test-1, 15.12.) zaehlt nicht: der Laptop ging nach einer Minute in den Ruhezustand.

An der Anlage noch NICHT gelaufen. Vorher einzeln pruefen: posthandling (am 10.12. an der Anlage wegen eines
tauben USB-Ports abgebrochen, docs/usb_port_taub_10-12-2026.md) und elektrolyse_gc.

## 7. Gesamtversuch ohne microGC (17.12.2026)

Grund: Es gibt nur EINEN microGC fuer zwei Messstaende, die teils parallel laufen.

Routine `gesamtversuch_1k_ohne_gc`: dieselbe Kette wie gesamtversuch_1k, aber Schritt 4 ist der Baustein
`gv_elektrolyse` (= gv_elektrolyse_gc ohne microGC). Die Routine benutzt den microGC gar nicht - sie laeuft auch,
wenn er am anderen Messstand misst, aus ist oder beim Backend-Start gefehlt hat.

- Parameter: 25 statt 27, es entfallen `versuch` und `gc_messungen`. Alles andere ist gleich.
- Excel-Upload: belegt 9 Felder vor (wie oben, ohne versuch und gc_messungen).
- Ergebnis-Download: derselbe Block wie gesamtversuch_1k (Nullpunkt Netzteil an).
- Ende der Elektrolyse: ohne GC-Abschlussmessung, das Post-Handling beginnt direkt nach `minutes`.

Tests: backend/test/test_gesamtversuch.py (GesamtversuchOhneGcTests, 4 Tests), Frontend tests/test_versuchsplan.py.
Gegen die Dummys und an der Anlage noch NICHT gelaufen.
