# Abbruch nur bei Ausfall von Pumpen und Stromquellen (11.12.2026)

Vorgabe: Ein Versuch bricht nur noch ab, wenn eine Pumpe oder eine Stromquelle (DC source) nicht mehr
antwortet. Ein microGC oder ein Bronkhorst ist dafuer nicht wichtig genug. Gilt fuer alle Versuche.

## Regel

Jedes Geraet ist kritisch oder nicht kritisch (`device.kritisch`).

| | Treiber | bei Ausfall (Zustand Error / Shutdown) |
|---|---|---|
| kritisch | Pumpen (`pump_base`: longer_wt600, longer_bt100_1f, ismatec/reglo, eldex), Stromquellen (`psu_base`: joyit_dpm86, tdk_lambda_zplus) | Versuch -> Failed, uebrige Geraete werden abgeschaltet (wie bisher) |
| nicht kritisch | alle anderen: bronkhorst_mfc, inficon_microgc_fusion, endress_hauser_liquiline, knauer_azura_vu_4_1, raspi_gpio_relay_valve ... | Versuch laeuft ohne das Geraet weiter und endet regulaer (Finished) |

Je Geraet in der Config ueberschreibbar: `kritisch: true` oder `kritisch: false` im Geraete-Eintrag.
Gesetzt ist das bei `lowflow_pumpe` (Messstand II): sie haengt an einem Relais, ist aber eine Pumpe ->
`kritisch: true`. Beim Backend-Start steht je Geraet eine Logzeile "kritisch" / "nicht kritisch".

## Was bei einem nicht kritischen Ausfall passiert

- Warnung im Log: "GERAET AUSGEFALLEN: ... der Versuch laeuft OHNE dieses Geraet weiter".
- Eintrag `ausfaelle` in lauf.json (Geraet, Zustand, Zeit).
- Solange es weg ist: seine Befehle entfallen bzw. werden uebersprungen, am Laufende wird es nicht
  abgewartet (der Abschaltbefehl geht trotzdem raus), seine Messwerte fehlen.
- Kommt es zurueck, wird es wieder benutzt - siehe naechster Abschnitt (15.12.2026).

## Wieder hochfahren und weiter benutzen (15.12.2026)

Vorgabe: Ein nicht kritisches Geraet, das ausgefallen ist, soll wieder hochfahren und im laufenden Versuch
wieder benutzt werden (z.B. der microGC, aber auch die anderen). Kritische Geraete bleiben, wie sie sind.

Hochfahren:
- Verbindung weg (Adapter gezogen, Geraet aus): Wiederverbindung alle 2 s, wie bisher.
- Verbindung steht, Geraet antwortet nicht (Timeouts, Fehlerantwort): bisher blieb es bis zum Backend-Neustart
  im Error-Zustand. Jetzt schickt es von selbst wieder seine initial_commands (`wiederbeleben`), zuerst nach
  15 s, dann in doppeltem Abstand bis hoechstens alle 5 min. Antwortet es, ist es wieder Ready.
  Das gilt auch ausserhalb eines Versuchs.

Wieder benutzen (nur in dem Versuch, in dem es ausgefallen war):
- Log: "GERAET WIEDER DA", in lauf.json bekommt der Eintrag unter `ausfaelle` die Zeit `wieder_da`.
- Die bisherigen Befehle des Geraets in diesem Versuch laufen noch einmal in derselben Reihenfolge - also
  Sollwert setzen, Messung starten, Messplan starten. Dabei gilt je Befehl (device.wiederaufnahme):
  - eine Dauer `minutes` wird um die schon vergangene Zeit gekuerzt; ist sie um, entfaellt der Befehl.
    Der Versuch wird durch den Ausfall nicht laenger.
  - Bronkhorst: `reset_counter` wird NICHT wiederholt - das bis dahin gezaehlte Gasvolumen bleibt.
  - microGC `run_schedule_named`: der Messplan wird fortgesetzt, nicht neu begonnen. Verpasste Zeitpunkte
    entfallen, die uebrigen behalten Zeitpunkt und Laufnamen, die Abschlussmessung bleibt.
- Danach zaehlt das Geraet wieder ganz normal mit: am Laufende wird es wieder abgewartet (z.B. die
  GC-Abschlussmessung). Faellt es noch einmal aus, beginnt das Spiel von vorn.
- Messwerte fehlen nur fuer die Dauer des Ausfalls.

Grenzen:
- Kommt das Geraet erst nach dem Versuchsende zurueck, passiert im Versuch nichts mehr.
- In einer Kette aus Unterroutinen wiederholt jede noch laufende (Unter-)Routine nur ihre eigenen Befehle;
  eine Unterroutine, die waehrend des Ausfalls schon zu Ende ging, wird nicht nachgeholt.
- Der Zaehler `gc_runs_done` beginnt nach der Fortsetzung des Messplans wieder bei 0 (nur die Anzeige).
- Ein GC-Lauf, der im Moment der Rueckkehr gerade lief, wird abgebrochen und zaehlt als fehlgeschlagen.

## Was weiterhin abbricht

- Ausfall einer Pumpe oder Stromquelle.
- pH-Regelung / Ansatz ohne pH-Wert: die Dosierpumpe selbst bricht ab, wenn die Liquiline keinen frischen
  pH-Wert liefert - und die Pumpe ist kritisch.
- Dosierventil (valve1) nimmt keine Befehle an: die Dosierpumpe bricht die Zugabe ab (schaltet nie blind).
- Stoppbedingungen der Routine (z.B. Maximalspannung).
- Ein Versuch, dessen SAEMTLICHE Geraete ausgefallen sind (z.B. eine reine GC-Messung ohne GC).

## Was man wissen muss

- Eine N2-Spuelung laeuft bei ausgefallenem Bronkhorst ueber die volle Zeit weiter, der Fluss ist dann aber
  weder gestellt noch gemessen.
- Stoppbedingungen auf Messwerte eines ausgefallenen Geraets bekommen keine neuen Werte mehr.
- Unveraendert: Ein Geraet, das schon beim Backend-START nicht verbindet, fehlt ganz; Routinen, die es
  benutzen, werden dann nicht angeboten. Die neue Regel greift nur bei Ausfall im laufenden Betrieb.

## Stand

Code: backend/devices/base.py (kritisch), backend/experiments/experiment.py (update, Laufende),
backend/conditions/conditions.py (ausgenommen), backend/setup/setup.py (Config-Schluessel).
Tests: backend/test/test_unkritische_geraete.py (13 Tests, simulierte Uhr).

Gegen die Dummys gelaufen (11.12.2026, config.dummy.yml, Routine kolbe_gas_zaehlen_pumpe, 1 min):
- krit-test-1: Bronkhorst-Dummy (mfc1) nach 20 s beendet -> Pumpe lief die volle Minute, Lauf Finished nach
  60,7 s, `ausfaelle: mfc1 / Error` in lauf.json. Danach Dummy wieder gestartet: mfc1 verbindet sich neu (Ready).
- krit-test-2: Pumpen-Dummy (dosing_pump) nach 20 s beendet -> Lauf sofort Failed, Setup Failed (wie bisher).

Wieder hochfahren (15.12.2026), gegen die Dummys:
- wd-test-1 (kolbe_gas_zaehlen_pumpe, 1,5 min): Bronkhorst-Dummy bei 20 s beendet, bei 35 s neu gestartet ->
  mfc1 bei 36 s wieder da, Messung laeuft weiter (Luecke 20-36 s), Zaehler nicht genullt, Lauf Finished nach 91 s.
- wd-test-2 (kolbe_elektrolyse_gc, 3 min, GC-Dauermessung): microGC-Dummy bei 30 s beendet, bei 55 s neu
  gestartet -> microgc bei 41 s Error, bei 71 s wieder da, Messplan fortgesetzt (Laufnamen 1.2 ... 2.9 min),
  Abschlussmessung 'Ende 3.1 min', Lauf Finished nach 198 s.
Tests: 25 in backend/test/test_unkritische_geraete.py.

An der Anlage noch NICHT gelaufen.
