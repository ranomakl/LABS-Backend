# Routinen-Uebersicht (Stand 02.11.2026)

Alle Routinen aus config.yml, die im Frontend unter "Routines" erscheinen, und wofuer sie da sind.
Faustregel: **kolbe_...** sind Versuchsschritte, **test_.../stop_...** sind Geraetetests (einzelnes Geraet
pruefen, nicht fuer den Versuch). Ein Versuch = mehrere Schritte nacheinander, jeder Schritt eine Routine,
im Schrittmodus je ein Klick auf "Start Experiments" (docs/ablauf_versuch_im_labor.md, Abschnitt 6).
Wie die Konfigurationsdatei aufgebaut ist und wie man Routinen aendert: docs/yaml_erklaert.md.

## Elektrolyse - welche Routine fuer welchen Aufbau

| Routine | Aufbau | Geraete | Parameter |
|---|---|---|---|
| `kolbe_elektrolyse_gc` | **eine Zelle, eine Kammer** (wie bisher) | psu1, mfc1, dosing_pump, Liquiline (pH CH1, Leitfaehigkeit, Temperatur), microGC | versuch, gc_messungen, current, max_voltage, minutes, rate |
| `kolbe_elektrolyse_2k` | **eine Zelle, zwei Kammern** (neu 02.11.) | wie _gc, aber mfc1 am Katholytgas und mfc3 am Anolytgas (seit 19.11.), zweiter pH ph_z2 mit Temperatur temperature_z2, zweite Pumpe anolyte_pump | wie _gc, dazu rate_anolyte |
| `kolbe_elektrolyse_2k_lang` | wie `kolbe_elektrolyse_2k`, fuer **Langzeitlaeufe** (72 h, neu 01.12.2026) | wie _2k | wie _2k. Einziger Unterschied: verdichtete Aufzeichnung (Block `aufzeichnung:` in der Routine): ein Wert je 5 s (Mittelwert), GC-Werte nur in der Zeile der Messung, keine normierten GC-Werte, Einheiten im Spaltenkopf; `values.json` wird alle 5 min zwischengespeichert; waehrend des Laufs nur Warnungen/Fehler in den Logs (Lauf-Ordner, backend_stdout.log, logs/log.json), danach wieder alles. Alle anderen Routinen schreiben weiter jeden Messwert. |
| `kolbe_elektrolyse_3x` | **drei Zellen parallel** (26.10.) | psu1-3, mfc1-3, beide Pumpen, Liquiline (pH Z1/Z2/Z3), microGC im Kreis ueber ventil_z1-3 | versuch, gc_messungen, current_z1/z2/z3, max_voltage, minutes, rate, rate_anolyte |
| `kolbe_elektrolyse_ph` | eine Zelle ohne GC (aelter) | psu1, mfc1, dosing_pump, Liquiline | current, max_voltage, minutes, rate |
| `kolbe_elektrolyse` | eine Zelle ohne GC und ohne Liquiline (aelteste) | psu1, mfc1, dosing_pump | current, max_voltage, minutes, rate |

Gemeinsam: Netzteil `minutes` lang mit `current`, Spannungsgrenze `max_voltage`, danach Ausgang aus; Pumpe(n)
gleich lang; Zaehler der Bronkhorst auf 0 und live. Bei _gc/_2k/_3x misst der GC nach `gc_messungen`
(0 = Dauermessung, ganze Zahl N = N Messungen gleichmaessig verteilt [seit 17.12.2026], Liste `0;10;20` = feste Zeitpunkte) und nach dem Ende noch einmal
(Abschlussmessung, bei _3x je Zelle). Details: docs/microgc_messplan_im_experiment_13-10-2026.md,
docs/zweikammer_2k_02-11-2026.md, docs/gc_rundlauf_3_zellen_26-10-2026.md.

## Weitere Versuchsschritte (Pumpen, Spuelen, Gas zaehlen)

| Routine | Was | Parameter |
|---|---|---|
| `kolbe_pumpe_zeit` | Pumpe `minutes` lang mit `rate`, mfc1 live (Befuellen/Umwaelzen) | rate, minutes |
| `kolbe_n2_spuelung` | wie kolbe_pumpe_zeit, Zaehler vorher auf 0 (N2-Spuelung) | rate, minutes |
| `kolbe_gas_zaehlen` | nur mfc1: Zaehler auf 0, `minutes` lang zaehlen, keine Pumpe | minutes |
| `kolbe_gas_zaehlen_pumpe` | Gas zaehlen, waehrend die Pumpe umwaelzt | minutes, rate |
| `gas_spuelung` | **Messstand II** (config.messstand2.yml; 19.11. an Messstand I gebaut, 25.11.2026 umgezogen und dort entfernt): Gashandler (GPIO 27) auf Spuelweg B halten, Low-Flow-Pumpe (GPIO 17) an, mfc2 (Bronkhorst 2) Zaehler 0 + Setpoint `gasrate`, `minutes` lang messen; Routinenende: Relais aus, Bronkhorst bleibt offen (s. docs/gashandling_19-11-2026.txt Abschnitt 7-9) | gasrate, minutes |
| `gas_messweg` | **Messstand II**: Gashandler auf Messweg (A), mfc2 Zaehler 0 + ganz auf, Sollwert zur Kontrolle lesen; danach gc_messung (25.11.2026 am Geraet getestet) | - |
| `kolbe_gc_messung` | eine einzelne GC-Messung von Hand (Methode laden, Lauf mit Name/Tags, Daten holen) | method, name, tags |
| `gc_messung` | Messstand II (config.messstand2.yml, 25.11.2026): dieselbe einzelne GC-Messung wie kolbe_gc_messung, neuer Name ohne Kolbe-Bezug; microGC dort bis zur Netzeinrichtung `enabled: false` | method, name, tags |
| `posthandling` | **Messstand II** (07.12.2026, docs/fragen_posthandling_07-12-2026.txt): ganzer Ablauf nach der Elektrolyse in einer Routine. System rueckwaerts leer pumpen, Reaktor ueber die Low-Flow-Pumpe in den Phasentrenner leeren, Cyclohexan (Port 16) zugeben/umwaelzen/leeren, Wasser 1 ebenso, Wasser 2 ebenso aber in den Waste, zum Schluss Stickstoff 20 mL/min (mfc2 = seit 07.12. Bronkhorst "3", 20 mln/min). Fest: umwaelzen 2 min, rueckwaerts 1 min | rate, vol_cyclohexan, vol_wasser_1, vol_wasser_2, leeren_start, leeren_cyclohexan, leeren_wasser_1, leeren_wasser_2, n2_minuten |
| `post_umpumpen` | Messstand II, Baustein von posthandling: Anolyt-Pumpe `minutes` lang mit `rate`; negative Rate = Drehrichtung umgekehrt (leer pumpen) | rate, minutes |
| `post_ventil` | Messstand II, Baustein: Ventil Waste/Phasentrenner stellen, A = Waste (Relais aus), B = Phasentrenner (Relais an). Einzeln gestartet faellt das Relais am Routinenende sofort wieder ab | position |
| `post_reaktor_leeren` | Messstand II, Baustein: Low-Flow-Pumpe (Watson Marlow, GPIO 17) `minutes` lang an, dann aus. Flussrate geschaetzt 5 mL/min | minutes |
| `post_n2_spuelung` | Messstand II, Baustein: wie gas_spuelung, aber ohne Anolyt-Pumpe und ohne GC | gasrate, minutes |
| `..._3x` (kolbe_pumpe_zeit_3x, kolbe_n2_spuelung_3x, kolbe_gas_zaehlen_pumpe_3x) | dasselbe fuer drei Zellen: mfc1-3 und beide Pumpen | rate, rate_anolyte, minutes |

## Geraetetests (nicht fuer den Versuch)

| Routine | Geraet | Was |
|---|---|---|
| `test_psu_output` / `stop_psu_output` | psu1 | Ausgang an mit current/max_voltage, bis Stop-Routine / aus |
| `test_psu2_output`, `test_psu3_output` + stop | psu2, psu3 | dasselbe fuer Netzteil 2 und 3 (Zuordnung zu den Zellen pruefen) |
| `test_mfc_setpoint`, `test_mfc2_setpoint`, `test_mfc3_setpoint` | mfc1-3 | Sollwert `flow` setzen und messen |
| `test_mfc_counter`, `test_mfc2_counter`, `test_mfc3_counter` | mfc1-3 | Zaehler einmal lesen |
| `test_mfc1_zaehlen`, `test_mfc2_zaehlen`, `test_mfc3_zaehlen` | mfc1-3 | Zaehler auf 0, `minutes` lang zaehlen (Einheit pruefen) |
| `stop_mfc`, `stop_mfc2`, `stop_mfc3` | mfc1-3 | Fluss stoppen |
| `test_wt600_speed` / `stop_wt600` | dosing_pump | Drehzahl `rpm` setzen, Pumpe laeuft bis Stop |
| `test_anolyte_speed` / `stop_anolyte` / `test_anolyte_lauf` | anolyte_pump | dasselbe fuer die zweite Pumpe; _lauf = `minutes` lang mit `rate` |
| `test_live_polling` | mfc1, dosing_pump | Volumen `volume` mit `rate` dosieren, Live-Werte pruefen |
| `test_liquiline_ph` | Liquiline | pH CH1 einmal lesen |
| `test_liquiline_all_channels` | Liquiline | alle eingerichteten Kanaele lesen (pH CH1, Leitfaehigkeit, Temperatur, ph_z2, ph_z3, temperature_z2) |
| `test_liquiline_scan` | Liquiline | alle 16 Modbus-Bloecke lesen (welcher Analogeingang liefert was) |
| `test_microgc_status` | microGC | Status abfragen (ready / bakeout / method-running) |
| `test_microgc_bakeout` | microGC | BakeOut `minutes` starten (am Geraet nie getestet) |
| `test_microgc_run` | microGC | Methode laden, ein Lauf ohne Namen, Daten holen |
| `test_microgc_plan` | microGC | Messplan wie im Experiment, aber ohne andere Geraete |
| `test_ventil_z1..z3` | ventil_z1-3 | ein Ventil `minutes` lang auf `position` (A/B) halten |
| `test_gasweg_z1..z3` | mfcN + Ventile | Gasweg einer Zelle zum GC oeffnen, andere zu, Fluss zaehlen |
| `test_gc_ventile_3x` | mfc1-3, Ventile, microGC | GC-Rundlauf ueber drei Zellen ohne Netzteile |

## Beim Routinen-Laden im Frontend

Administration -> Routines -> "Download Experiments from Station" holt die Liste vom Backend. Neue oder
geaenderte Routinen (neue Parameter/Observablen) erscheinen nur so; eine schon geladene Routine wird nicht
aktualisiert - deshalb bekommen geaenderte Routinen einen neuen Namen (z.B. _gc, _2k). Fehlt eine Routine,
war beim Backend-Start eines ihrer Geraete aus (Backend ueberspringt sie mit Warnung im Log).

## Messstand II (zweiter Pi, config.messstand2.yml)

Drehrichtung der Dosierpumpe pump1 bei allen Zugaben ueber das Ventil: `dosing: clockwise` in config.messstand2.yml.
Seit 19.11.2026 `false` = nach links; gilt fuer vorfuellen, ansatz, ph_regelung, zugabe, spuelen, dosiertest.

Diese Uebersicht beschreibt Messstand I (config.yml). Messstand II hat eine eigene Konfiguration und eigene
Routinen. Stand 06.11.2026: Geraetetests (`test_valve1_position`, `test_pump1_read`, `test_pump1_flow`,
`test_pump1_stop`, `test_liquiline_scan`) und der erste Baustein fuer das automatische Ansetzen der
Reaktionsloesung:

| Routine | Parameter | Was passiert |
|---|---|---|
| `zugabe` | port, volume (mL) | eine Zugabe aus einem Port des 16-Wege-Ventils, danach Spuelen mit Wasser |
| `spuelen` | volume (mL) | nur Wasser aus Port 1 |
| `dosiertest` | volume (mL), repeats, pause (s) | mehrmals dasselbe Wasservolumen, zum Auswiegen |
| `vorfuellen` | vol_wasser (mL), port_a..port_f (0 = ungenutzt, sechs Felder fuer Ports 2..7), vol_je_port (mL) | vor dem ersten Ansatz alle Schlaeuche fuellen: Wasser, dann je Port seine Chemikalie mit Spuelen; Auslauf ins Becherglas (10.11.2026) |
| `ph_regelung` | ziel_ph, toleranz, vol_gross, vol_klein (mL), wartezeit_ph_messung (s), startvolumen, zielvolumen (mL) | pH in vier Schritten nach fachlicher Vorgabe auf ziel_ph regeln, Flaschen fest aus config (dosing: ph_ports); im vierten Schritt halbiert jeder Seitenwechsel die Dose, und wirkt die erste Dose einer starken Flasche nicht (pH-Aenderung < 0,1), kommt einmalig die dreifache Dose (24.11.2026), dann mit Wasser auf das Zielvolumen auffuellen (11.11.2026) - in fuenf Portionen (seit 16.12.2026, vorher zehn) mit pH-Messung und Nachregeln dazwischen (25.11.2026) |
| `ansatz` | vol_leitsalz, vol_wasser, vol_carbonsaeure, vol_naoh (aequimolar, von Hand gerechnet) - Ports fest in der Config (Leitsalz 7, Carbonsaeure 6, NaOH 4) -, ziel_ph, toleranz, vol_gross, vol_klein (mL), wartezeit_ph_messung (s), zielvolumen (mL), pause_zugabe (s) | ganzer Ansatz in einem Lauf: feste Zugaben mit Spuelen, dann pH-Regelung wie ph_regelung, dann mit Wasser auf das Zielvolumen auffuellen (11.11.2026), seit 25.11.2026 in zehn Portionen mit pH-Kontrolle |
| `ansatz_neu` | wie `ansatz` | wie `ansatz`, aber Reihenfolge der festen Zugaben Carbonsaeure -> Leitsalz (Na2SO4) -> Wasser -> NaOH (23.11.2026); Reihenfolge im Feld `order` der Routine |

Beschreibung, Testreihenfolge fuers Labor, bekannte Grenzen und offene Fragen:
`docs/messstand2_zugabe_06-11-2026.md`.
