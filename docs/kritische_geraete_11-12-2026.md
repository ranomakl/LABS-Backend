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
- Die restlichen Befehle des Geraets in diesem Lauf entfallen (seine Befehlsschlange ist geleert), spaetere
  Befehle an das Geraet werden uebersprungen. Das gilt bis zum Laufende, auch wenn es sich wiederverbindet.
  Eine spaetere Unterroutine kann ein wiederverbundenes Geraet wieder normal benutzen.
- Am Laufende wird das Geraet nicht mehr abgewartet; der Abschaltbefehl geht trotzdem raus.
- Messwerte des Geraets fehlen ab dem Ausfall in values.json und im Ergebnis-Excel.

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
An der Anlage noch NICHT gelaufen.
