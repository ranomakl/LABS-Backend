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
   gas_spuelung-Lauf am 30.11. hatte 0 Fluss am Bronkhorst (Gas zu oder Weg versperrt) - offen.
4. Zelle, Elektroden, WT600-Schlauch angeschlossen, pH-Sonde im Reaktor.

## 5. Laeufe am Geraet

01.12.2026 13:33 Backend-Start mit psu1: alle zehn Geraete Ready (auch microGC). psu1 meldet 60 V / 5 A, Ausgang aus.
01.12.2026 13:35 test_psu_output (psu-1-38) 1 V / 0 A: w11=0, w10=100, w12=1 alle ok, Messung 0 V / 0 A, nach ~1 s
Finished und Ausgang aus. Kommunikation mit dem Kasten bestaetigt.
