# Messstand II - Elektrolyse, Einkammertest (01.12.2026)

Vorgabe (01.12.2026): An Messstand II soll auch die Elektrolyse laufen, als Einkammertest. Alle Geraete sind
da, die Logik kommt von Messstand I (kolbe_elektrolyse_ph / kolbe_elektrolyse_gc in config.yml). Pumpe ist
die WT600, Gas wird mitgezaehlt, der microGC misst durchgehend mit.

Noch NICHT am Geraet gelaufen. Backend muss nach dem Pull neu gestartet werden, damit psu1 und die neuen
Routinen im Frontend erscheinen (das Backend legt Geraete nur beim Start an).

## 1. Netzteil psu1

Joy-IT DPM86xx im grauen Kasten "DC SOURCE 48V", gleiches Modell wie die drei Kaesten an Messstand I.
Der CH340-USB-Wandler sitzt im Kasten und hat keine Seriennummer, darum by-path statt by-id. Der Pfad haengt
an der Hub-Buchse: **Kasten immer in dieselbe Buchse stecken (2.3.3), Buchse beschriften.**

    address: /dev/serial/by-path/platform-xhci-hcd.0-usb-0:2.3.3:1.0-port0   (ttyUSB1 am 01.12.)

Am 01.12.2026 am Pi 2 lesend bestaetigt (reines Lesewerkzeug, Ausgang bleibt aus):

    .venv/bin/python tools/lese_netzteil.py --port /dev/serial/by-path/platform-xhci-hcd.0-usb-0:2.3.3:1.0-port0

| Wert | gelesen |
|---|---|
| Adresse / Baud | 01 / 9600 |
| Geraetemaximum | 60 V / 5 A |
| Sollwerte im Geraet | 48 V / 0,55 A |
| Ausgang | aus |
| Modus / Temperatur | 1 / 20 |

Bei ausgeschaltetem Kasten taucht der Wandler am Pi auf, antwortet aber nicht (0/9 Antworten). Also erst
den Kasten einschalten, dann das Backend starten.

Grenzen in der Konfiguration wie an Messstand I: voltage_limit 48 V, current_limit 5 A. Der Strom pro
Versuch ist Experimentparameter.

## 2. Routinen (config.messstand2.yml)

| Routine | Zweck |
|---|---|
| test_psu_output | Konstantstrom `current` mit Spannungsgrenze `max_voltage` einschalten. Ohne `minutes` endet das Experiment nach ~1 s und schaltet den Ausgang selbst wieder ab, es ist ein Kommunikationstest (Antwort ok auf alle Befehle). Der Kasten hat kein Display. |
| stop_psu_output | Ausgang ausschalten. |
| elektrolyse | Einkammertest ohne GC. |
| elektrolyse_gc | Einkammertest mit microGC-Messplan. |

### elektrolyse

Parameter: `current` A, `max_voltage` V, `minutes` min, `rate` mL/min (WT600).

Was gleichzeitig passiert, alles `minutes` lang:

1. Liquiline pH alle 2 s (ph_value, ph_status; Messstand II hat nur den pH-Kanal).
2. Gashandler auf A (Messweg). mfc2 Zaehler auf 0 und **ganz auf**, dann Fluss und Zaehler lesen.
   Unterschied zu Messstand I: dort wurde der Sollwert nicht angefasst. Hier wird er ausdruecklich auf
   Vollausschlag gesetzt (wie gas_messweg), damit der Regler das Zellgas nicht staut. Observable `setpoint`
   zur Kontrolle.
3. anolyte_pump (WT600-2J) run_for_minutes mit `rate`. Routinenende stoppt sie.
4. psu1 output_constant_current, schaltet nach `minutes` ab.

Observablen: psu1 current / voltage / amount_of_charge, mfc2 flow / counter / setpoint, gashandler position,
anolyte_pump speed_rpm / flow_ml_min, liquiline ph_value / ph_status.

### elektrolyse_gc

Wie elektrolyse, zusaetzlich Parameter `versuch` (Name) und `gc_minutes`:

- `0` = durchgehend: immer wenn der GC bereit ist, naechster Lauf, bis `minutes` um sind (etwa alle 8 min).
- Zahl N = alle N Minuten.
- Liste mit Semikolon `0;10;20` = Versuchsplan.

Jeder Lauf heisst `<versuch>_<t> min`, Tags `Kolbe;MP`, Methode microGC_Standard_Method_calibrated_0726
(am 30.11.2026 vom GC geladen, existiert also). Am Ende eine Abschlussmessung (final_run). Das Experiment
endet erst, wenn der letzte GC-Lauf abgeholt ist; Netzteil, Pumpe und Zaehler enden nach `minutes`.
Observablen zusaetzlich: gc_schedule, gc_runs_done, gc_run_name und die Konzentrationen gc_H2 ... gc_n_Heptane.

Ist der microGC beim Backend-Start nicht erreichbar, fehlt elektrolyse_gc im Backend (Log: "fehlt: Geraet
microgc"), das Frontend zeigt sie trotzdem. Dann elektrolyse ohne GC nehmen oder Backend neu starten, wenn
der GC wieder da ist. Am 01.12.2026 vormittags antwortete der GC nicht auf Ping (10.42.0.217), siehe
docs/gashandling_19-11-2026.txt Abschnitt 12 (Geraet verlor am 30.11. seine Session und bootete neu).

## 3. Dummy-Konfiguration

config.messstand2.dummy.yml: psu1 als tdk_lambda_zplus-Dummy auf Port 12346 (es gibt keinen Joy-IT-Dummy,
der TDK-Dummy kann output_constant_current / stop_current). anolyte_pump-Dummy (Port 12358) nachgetragen,
der fehlte dort bisher. Hinweis: gas_spuelung in der Dummy-Konfiguration nutzt noch die lowflow_pumpe, nicht
die WT600 wie die echte Konfiguration seit 30.11.2026.

## 4. Vor dem ersten Lauf pruefen

1. Kasten eingeschaltet, Backend danach gestartet, psu1 im Log ohne Fehler.
2. test_psu_output mit 1 V / 0 A (Zelle darf angeschlossen bleiben): im Log muessen w11, w10 und w12=1 mit ok
   beantwortet werden; der Ausgang geht am Routinenende von selbst aus. stop_psu_output nur zur Sicherheit.
3. Gasweg: Gashandler A, Bronkhorst ganz auf (gas_messweg zeigt setpoint = Vollausschlag). Erster
   gas_spuelung-Lauf am 30.11. hatte 0 Fluss am Bronkhorst (Gas zu oder Weg versperrt) - erledigt 01.12.:
   Spuelweg 50 mL/min N2, Messweg ohne Reaktion ~0, in der Elektrolyse ~27 mL/min Produktgas (Abschnitt 5).
4. Zelle, Elektroden, WT600-Schlauch angeschlossen, pH-Sonde im Reaktor.

## 5. Laeufe am Geraet

01.12.2026 13:33 Backend-Start mit psu1: alle zehn Geraete Ready (auch microGC). psu1 meldet 60 V / 5 A, Ausgang aus.
01.12.2026 13:35 test_psu_output (psu-1-38) 1 V / 0 A: w11=0, w10=100, w12=1 alle ok, Messung 0 V / 0 A, nach ~1 s
Finished und Ausgang aus. Kommunikation mit dem Kasten bestaetigt.

01.12.2026 14:11-14:33 ansatz_neu (TEST_ansatzn-1-39), Ziel pH 7 +- 0,3, Zielvolumen 100 mL: Finished. Erster Lauf
mit dem portionierten Auffuellen (Commit 4dfa87e): sechs Dosen starke Saeure 500 uL brachten pH 11,4 auf 6,90, dann
zehn Wasserportionen je 4,19 mL; nach Portion 2 fiel der pH auf 6,67, eine Dose starke Base 100 uL hob ihn auf 7,19,
Portionen 3-10 blieben bei 7,14 -> 6,91. Endwert pH 6,90, 44,747 mL Reagenz + 55,253 mL Wasser.

01.12.2026 14:33:18-14:43:19 gas_spuelung (TEST_spülen-2-40), gasrate 50, minutes 10, rate 100: Finished. Gashandler B,
WT600 113 rpm = 100,4 mL/min, Bronkhorst 50,0 mL/min (erster Wert 65,5 beim Anfahren), Zaehler 501,3 mL N2.
Am Ende Gashandler A, Bronkhorst ganz auf. elektrolyse_gc war seit 14:10 eingereiht und startete 30 s spaeter.

01.12.2026 14:43:49-15:19:39 elektrolyse_gc (TEST_elektrolyse-3-41): Finished. Erste Elektrolyse an Messstand II.
Parameter: versuch ersterversuchmII, gc_minutes 0 (Dauermessung), current 1,65 A, max_voltage 48 V, minutes 24,365,
rate 100 mL/min. Ausgang aus um 15:08:12 (TimeCondition 1461,9 s), danach lief nur noch die GC-Abschlussmessung.
- psu1: Konstantstrom 1,65 A ueber die ganze Zeit (erster Messwert 1,386 A beim Anfahren). Spannung 6,71 V beim
  Einschalten, Maximum 8,19 V um 14:48, dann langsam fallend auf 7,35 V am Ende, Mittel 7,50 V. Die Begrenzung 48 V
  wurde nie erreicht. Ladung amount_of_charge 2412 C (= 1,65 A x 1462 s).
- mfc2 (Messweg, ganz auf, zaehlt Produktgas): Fluss von 0,6 auf ~28 mL/min innerhalb von 3 min, dann 27,5-28,3
  mL/min bis zum Abschalten, Mittel 27,4 mL/min; Zaehler 667,8 mL in 24,4 min. Rechnerisch liefern 1,65 A
  11,5 mL/min H2 (0 Grad C) plus bis zu 23 mL/min CO2 aus der Kolbe-Reaktion, wovon sich bei pH 9 ein Teil als
  Carbonat loest (GC: H2 zu CO2 etwa 2,5 : 1). Der Bronkhorst ist auf N2 kalibriert, der Wert ist ein Richtwert,
  liegt aber in der erwarteten Groessenordnung. Die Abschaetzung "0,6 mL/min bei 1 A" in
  fragen_bronkhorst_elektrolyse_01-12-2026.txt war um den Faktor 20 zu klein (dort korrigiert).
- liquiline: pH 6,73 beim Start, 9,7 nach 3 min, Maximum 9,93 um 14:50, dann langsam auf 9,42 beim Abschalten
  (15:08) und 9,35 um 15:14. Ab 15:16:32 Status Bad / 0,0 bis zum Laufende (Sonde vermutlich aus dem Reaktor
  genommen, Elektrolyse war da schon 8 min zu Ende).
- anolyte_pump (WT600): 113 rpm = 100,4 mL/min durchgehend bis 15:08:12.
- microgc: Messplan ersterversuchmII, 5 Laeufe, 0 fehlgeschlagen, je ~7,1 min, Abschlussmessung nach dem Abschalten.
  Anteile wie vom GC geliefert (gc_*, nicht _norm):

  | Lauf        | Start    | H2   | O2   | N2   | CO2  | 1-Penten | n-Pentan | 2-Methyl-2-Buten |
  |-------------|----------|------|------|------|------|----------|----------|------------------|
  | 0 min       | 14:43:52 | 0    | 0,38 | 97,5 | 0,02 | 0        | 0        | 0                |
  | 7,1 min     | 14:50:58 | 28,8 | 1,39 | 49,7 | 19,8 | 2,18     | 1,33     | 0,61             |
  | 14,3 min    | 14:58:08 | 46,8 | 0,87 | 26,9 | 24,1 | 3,84     | 2,26     | 1,14             |
  | 21,5 min    | 15:05:18 | 58,5 | 0,63 | 15,0 | 23,4 | 4,91     | 2,79     | 1,55             |
  | Ende 28,6   | 15:12:28 | 0,06 | 20,3 | 74,9 | 0,61 | 1,43     | 0,68     | 0,61             |

  Dazu cis-/trans-2-Penten bis 0,8 / 0,4, CO bis 0,11, C2-C4 unter 0,03. CH4, Acetylen, Propan, iso-Butan, iso-Pentan,
  n-Heptan immer 0.
  Lauf 0 min ist noch reiner Stickstoff: die GC-Leitung war vom Spuelen mit N2 gefuellt, wie in der Fragen-txt
  vorhergesagt. Bis Lauf 21,5 min verdraengt das Produktgas den Stickstoff (97,5 -> 15 %).
  Die Abschlussmessung (Start 4 min nach dem Abschalten) ist Luft: O2 20,3 / N2 74,9. Ohne Gasproduktion zieht
  der GC Umgebungsluft - entweder ist der Gasweg zum GC nicht dicht, oder der Reaktor war da schon offen.

## 6. Beobachtungen und offene Punkte nach dem ersten Lauf

1. Abschlussmessung misst Luft (siehe oben). Wenn sie das Zellgas nach dem Abschalten zeigen soll, muss der Gasweg
   dicht bleiben und der Reaktor geschlossen, bis der Lauf Finished ist (hier 11 min nach dem Abschalten).
2. In values.json beider Laeufe traegt gashandler.position den Zeitstempel des Backend-Starts (13:33:18), nicht den
   der Umschaltung. Die TEST_elektrolyse-3-41_rohwerte.csv beginnt deshalb mit t_s = 0 um 13:33:18 statt beim
   Laufstart 14:43:49. Ursache nicht untersucht (Treiber raspi_gpio_relay_valve oder CSV-Export).
3. pH-Messung lief bis zum Laufende weiter (start_measuring ohne Ende), auch nach dem Abschalten der Quelle. Fuer
   die Auswertung ist das praktisch, die Sonde muss dann aber bis Finished im Reaktor bleiben.
4. Noch offen aus Abschnitt 4: ventil_waste (GPIO22) stromlose Stellung; test_gashandling.py veraltete Tests.
