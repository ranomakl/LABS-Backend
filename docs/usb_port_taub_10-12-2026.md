# Vorfall 10.12.2026: Posthandling abgebrochen, weil der USB-Port der WT600 taub war

Geschrieben 10.12.2026 von Claude (KI-Assistent) nach Auswertung des Laufs `full_test_1-post-45`
an Messstand II. Stand: Ursache gefunden, Software geaendert, 7 neue automatische Tests gruen,
gesamte Suite 274 Tests (3 bekannte, aeltere Fehlschlaege in `test_gashandling`, unabhaengig hiervon).
**Test am Geraet steht noch aus** (Abschnitt 7).

## 1. Kurzfassung

Die Routine `posthandling` ist in Schritt 13 von 17 abgebrochen: Die Pumpe WT600 (`anolyte_pump`)
hat auf den Startbefehl nicht geantwortet, nach vier Sendeversuchen ging das Geraet nach Error und
die Routine nach Failed. Die Pumpe war in Ordnung. Der USB-Seriell-Adapter der Pumpe (`ttyUSB3`)
hatte im Linux-Kernel seinen Lesepfad verloren: Zwei Stoerimpulse, jeweils genau beim Stopp der WT600,
haben beide Lese-Puffer des Treibers stillgelegt. Schreiben ging weiter, Antworten kamen nie mehr an.
Twisted meldete keinen Verbindungsverlust, weil die Geraetedatei ja noch da war; die
Wiederverbindungslogik vom 12.10.2026 griff deshalb nicht. Der Backend-Neustart um 15:09 hat den Port
neu geoeffnet, die Pumpe antwortete eine Sekunde spaeter.

Aenderung: Nach zwei Timeouts in Folge auf denselben Befehl schliesst das Geraet seinen seriellen Port
und oeffnet ihn sofort neu, bevor der dritte Versuch rausgeht. Kein Neustart, kein Error, kein
Abbruch, solange das Geraet selbst antwortet. Antwortet es weiterhin nicht, laeuft alles wie bisher
(Fail, Error, Experiment Failed, Abschaltpfad).

## 2. Der Lauf

Parameter: rate 100 mL/min, Cyclohexan 10 mL (Port 16), Wasser 2 x 20 mL, Leeren 21 / 2,1 / 4,2 / 4,2 min,
N2 10 min. Logordner `logs/2026/12/10/full_test_1-post-45/`.

| Nr | Schritt | Start | Ende | Ergebnis |
|---|---|---|---|---|
| 1 | post_umpumpen -100, 1 min | 12:40:33 | 12:41:34 | Finished |
| 2 | post_ventil B | 12:41:34 | 12:41:34 | Finished |
| 3 | post_reaktor_leeren 21 min | 12:41:34 | 13:02:35 | Finished |
| 4 | zugabe Port 16, 10 mL | 13:02:35 | 13:04:39 | Finished |
| 5 | post_umpumpen +100, 2 min | 13:04:39 | 13:06:40 | Finished |
| 6 | post_umpumpen -100, 1 min | 13:06:40 | **13:07:41** | Finished, Stoerimpuls Nr. 1 |
| 7 | post_reaktor_leeren 2,1 min | 13:07:41 | 13:09:48 | Finished |
| 8 | spuelen 20 mL | 13:09:48 | 13:13:17 | Finished |
| 9 | post_umpumpen +100, 2 min | 13:13:17 | 13:15:19 | Finished |
| 10 | post_umpumpen -100, 1 min | 13:15:19 | **13:16:20** | Finished, Stoerimpuls Nr. 2, Port ab jetzt taub |
| 11 | post_reaktor_leeren 4,2 min | 13:16:20 | 13:20:33 | Finished (Relais, nicht ueber den Port) |
| 12 | spuelen 20 mL | 13:20:33 | 13:24:02 | Finished (BT100, anderer Port) |
| 13 | post_umpumpen +100, 2 min | 13:24:02 | 13:24:12 | **Failed**: 4 Sendeversuche, keine Antwort |
| 14 | post_umpumpen -100, 1 min | | | nicht gelaufen |
| 15 | post_ventil A | | | nicht gelaufen (Abschaltpfad hat GPIO 22 auf A gesetzt) |
| 16 | post_reaktor_leeren 4,2 min | | | nicht gelaufen |
| 17 | post_n2_spuelung 20 mL/min, 10 min | | | nicht gelaufen |

Folge fuer die Anlage: Das zweite Spuelwasser (20 mL) ist noch im Reaktor, die N2-Spuelung fehlt.
Der Abschaltpfad hat Ablaufventil (GPIO 22) auf A, Low-Flow-Pumpe (GPIO 17) aus, Gashandler
(GPIO 27) aus, BT100 Stopp und Bronkhorst Sollwert 0 gesetzt und bestaetigt. Nur die WT600 blieb im
Error-Zustand: Ihr Stoppbefehl wurde bis zum Neustart alle 5 s wiederholt und nie bestaetigt
(sie stand ohnehin, der Startbefehl war ja nie angekommen - das wissen wir aber erst im Nachhinein).

## 3. Ursache

### 3.1 Was im Backend-Log steht

Umpumpen-Schritt 13, Pumpe WT600 (`/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_BG01XVQG-if00-port0`):

    13:24:02 Wrote E9 01 06 57 4A 00 71 00 01 6A to device.   (Richtung/Drehzahl setzen)
    13:24:05 State of Command ... changed to: Retry  -> Wrote ...
    13:24:07 State of Command ... changed to: Retry  -> Wrote ...
    13:24:10 State of Command ... changed to: Retry  -> Wrote ...
    13:24:12 State of Command ... changed to: Fail
    13:24:12 State of Device changed to: Error
    13:24:12 [posthandling full_test_1-post-45] State of ... changed to: Failed

Letzte Antwort der WT600 davor: 13:16:20 (Bestaetigung des Stoppbefehls am Ende von Schritt 10).
Zwischen 13:16:20 und 13:24:02 wurde die Pumpe nicht angesprochen (kein Polling im Leerlauf).
Nach 13:24:02 kam bis zum Neustart um 15:09 keine einzige Zeile "Received" mehr von diesem Port,
obwohl das Backend im Error-Zustand alle 5 s den Stoppbefehl geschrieben hat.

### 3.2 Was im Kernel-Log steht

    $ journalctl -k --since "2026-12-10 08:00" | grep -iE "usb|tty"
    13:07:41 ftdi_sio ttyUSB3: usb_serial_generic_read_bulk_callback - urb stopped: -32
    13:16:20 ftdi_sio ttyUSB3: usb_serial_generic_read_bulk_callback - urb stopped: -32
    13:16:20 ch341-uart ttyUSB1: usb_serial_generic_read_bulk_callback - urb stopped: -32
    13:16:20 usb 3-1: USB disconnect, device number 3          (Logitech-Tastatur, anderer Controller)
    13:16:21 usb 3-1: new low-speed USB device number 4        (Tastatur wieder da)

`ttyUSB3` = FTDI-Adapter der WT600 (Hub-Port 1-2.4.1). `ttyUSB1` = CH340 des Netzteils psu1 (1-2.3.3).
Fehlercode -32 ist EPIPE, ein "Stall" des USB-Endpunkts.

### 3.3 Warum der Port danach taub ist

Der generische USB-Seriell-Treiber von Linux (`drivers/usb/serial/generic.c`,
`usb_serial_generic_read_bulk_callback`) haelt pro Port zwei Lese-Anfragen (URBs) beim Controller.
Kommt eine mit Status -EPIPE zurueck, schreibt der Treiber "urb stopped" ins Log und **haengt diese
Anfrage nicht wieder ein**. Nach dem ersten Stall (13:07:41) lief der Port mit einer Anfrage weiter,
deshalb klappten Schritte 9 und 10 noch. Nach dem zweiten Stall (13:16:20) war keine Lese-Anfrage
mehr aktiv: Alles, was die Pumpe sendete, blieb im FTDI-Chip liegen. Schreiben benutzt einen
anderen Endpunkt und ging weiter.

Erst `open()` auf die Geraetedatei haengt die Lese-Anfragen neu ein - und zwar nur, wenn der Port
vorher komplett geschlossen war (letzter Nutzer weg). Genau das passiert beim Backend-Neustart.
Nachweis: Neustart 15:09:47, erste Antwort der WT600 15:09:48, Zustand Ready.

### 3.4 Warum das Backend es nicht gemerkt hat

Twisted bekommt von einem tauben Port nichts mit: Die Datei ist offen, `select()` meldet nichts,
`connectionLost` kommt nicht. Die Wiederverbindungslogik vom 12.10.2026
(`docs/fehlerpfad_nachbesserung_12-10-2026.md`, Luecke 2) haengt an `connectionLost` und hat deshalb
nicht angeschlagen. Aus Sicht des Backends war es ein Geraet, das nicht antwortet - und das ist bis
heute korrekt als "Geraet defekt" behandelt worden.

### 3.5 Woher die Stoerimpulse kommen (Verdacht)

Beide Stalls auf `ttyUSB3` lagen sekundengenau auf dem Stoppbefehl der WT600 (Ende der
Rueckwaertsschritte 6 und 10). Beim zweiten traf es gleichzeitig den Netzteil-Adapter an einem
anderen Hub-Port und die Tastatur an einem anderen USB-Controller des Pi. Das spricht fuer einen
elektrischen Stoerimpuls beim Abschalten des Pumpenmotors (Spannungseinbruch oder EMV), nicht fuer
einen Fehler eines einzelnen Kabels. Bei rund 25 Pumpenstopps am 10.12. gab es zwei Treffer. Das ist
ein Verdacht, kein Beweis - Abschnitt 6 sagt, wie man ihn prueft.

## 4. Die Aenderung

### 4.1 Verhalten

Ein Befehl an ein serielles Geraet wird bis zu 4-mal gesendet (Timeout 2,5 s, `retries` 3). Neu:
Wenn derselbe Befehl **zweimal in Folge per Timeout** gescheitert ist (`REOPEN_PORT_AFTER_TIMEOUTS = 2`),
schliesst das Geraet seinen seriellen Port und oeffnet ihn sofort wieder; der dritte und vierte
Versuch gehen ueber den frischen Port. Dabei bleibt alles andere unveraendert:

- **keine `initial_commands`** (die wuerden mitten im Lauf die Pumpe stoppen oder das Netzteil abschalten),
- **kein Zustandswechsel** des Geraets, der laufende Befehl und das Experiment laufen weiter,
- **kein Reconnect-Zyklus**: Das Schliessen des alten Ports ist geplant und wird nicht als
  Verbindungsverlust gewertet.

Antwortet das Geraet auch ueber den neuen Port nicht (Pumpe stromlos, Kabel ab): Fail nach dem
vierten Versuch, Geraet Error, Experiment Failed, Abschaltpfad - exakt wie bisher. Antwortet das
Geraet mit einer Fehlermeldung statt gar nicht, wird der Port nicht neu geoeffnet (der Port ist dann
ja in Ordnung). TCP-Geraete (Knauer-Ventil, microGC, Dummys) sind nicht betroffen.

Ist die Geraetedatei beim Neuoeffnen weg (Adapter wirklich abgezogen), wird das als echter
Verbindungsverlust behandelt: Error und Wiederverbindung alle 2 s wie bisher.

### 4.2 Code

- `backend/devices/base.py`
  - `AbstractBaseDevice.REOPEN_PORT_AFTER_TIMEOUTS = 2`, Zaehler `port_reopen_count`.
  - `AbstractBaseDevice.recover_serial_port(command)`: schliesst den alten `SerialPort` synchron
    (`transport.connectionLost`, das schliesst die Datei sofort), oeffnet mit `_open_serial_port()`
    einen neuen und setzt `device.protocol` um. Logzeilen (Stufe warn):
    `2 timeouts in a row for Command ...: closing and reopening serial port ...` und
    `serial port ... reopened (no. 1), resending Command ...`.
  - `_open_serial_port()` aus `_serial()` herausgezogen (eine Stelle, die `SerialPort(...)` baut; die
    Tests ersetzen sie).
  - `BaseDeviceProtocol.connectionLost`: Ein als `replaced` markiertes Protokoll meldet keinen
    Verbindungsverlust.
- `backend/commands/commandstate.py`, `Retry.enter`: ruft vor dem erneuten Senden
  `device.recover_serial_port(command)`, wenn `fail_count == REOPEN_PORT_AFTER_TIMEOUTS` und der
  Grund ein `CommandTimeoutError` ist. Ausserdem: Hat das Geraet keine Verbindung mehr
  (`protocol is None`), scheitert der Befehl bzw. seine Serie sauber, statt mit einem AttributeError
  auf `None.write_command` fuer immer in Retry zu haengen (Luecke, die beim Schreiben der Tests
  auffiel; betrifft auch den alten Verbindungsverlust-Pfad, wenn ein Befehl gerade unterwegs war).

Keine Aenderung an Treibern, Konfiguration oder Routinen.

## 5. Tests

`backend/test/test_serieller_port_taub.py`, Aufruf
`.venv/bin/python -m twisted.trial backend.test.test_serieller_port_taub` (7 Tests, unter 1 s):

1. Tauber Port, neuer Port antwortet: genau ein Neuoeffnen nach dem 2. Timeout, alter Port
   geschlossen bevor der neue oeffnet, 3. Versuch ueber den neuen Port, Befehl Success, Geraet Ready,
   nie Error, kein Reconnect, keine `initial_commands`.
2. Neuer Port auch taub: ein Neuoeffnen, 4 Sendeversuche wie bisher, Fail, Error.
3. Geraet antwortet mit Fehler: kein Neuoeffnen.
4. TCP-Geraet: kein Neuoeffnen, Verhalten unveraendert.
5. Abschaltpfad (`device.stop()`, CommandSeries): Stoppbefehl kommt ueber den neuen Port an, Geraet
   Stopped, nie Error.
6. Neuoeffnen scheitert (Geraetedatei weg): Error, Reconnect geplant, Befehl Fail, kein weiterer
   Sendeversuch ohne Verbindung.
7. Echter Twisted-SerialPort an einem Pseudo-Terminal: alte Datei geschlossen, neue offen, Schreiben
   geht ueber die neue, kein Error, kein Reconnect.

Gesamte Suite: 274 Tests, 270 gruen, 1 uebersprungen, 3 Fehlschlaege in `test_gashandling`
(bestehen seit den Commits vom 30.11.2026, unabhaengig von dieser Aenderung; ohne diese Aenderung
identisch).

## 6. Hardware: Verdacht pruefen

Nach dem Einspielen weiter normal arbeiten und nach jedem Versuchstag zwei Dinge nachsehen:

    journalctl -k --since today | grep "urb stopped"
    grep -h "reopening serial port" logs/backend_stdout.log

Erscheinen weiter Zeilen "urb stopped: -32", jeweils zum Stopp der WT600, dann ist der Stoerimpuls
real. Reihenfolge der Massnahmen, jeweils eine aendern und wieder beobachten:

1. Ferritkern auf das USB-Kabel des FTDI-Adapters der WT600, nahe am Adapter.
2. WT600 an eine andere Steckdose/Phase als Pi und Hub.
3. Adapter der WT600 an einen anderen Hub-Port oder direkt an den Pi; dabei `by-id`-Adresse in
   `config.messstand2.yml` beibehalten (Seriennummer BG01XVQG), nur beim Netzteil (CH340 ohne
   Seriennummer, `by-path`) muss die Adresse angepasst werden.

Die Software-Aenderung macht den Ausfall unschaedlich, beseitigt aber die Ursache nicht. Ein
Stoerimpuls, der zwei Hubs und die Tastatur gleichzeitig trifft, kann auch den Bronkhorst oder das
Netzteil mitten in einer Messung treffen.

## 7. Offen / naechste Schritte

1. **Am Geraet pruefen**: Backend neu starten (neuer Code), einen `post_umpumpen`-Lauf fahren.
   Erwartung: keine neue Logzeile, alles wie vorher. Der Fall selbst laesst sich nur abwarten;
   Erkennungsmerkmal im Log dann `closing and reopening serial port`.
2. **Reaktor**: Das zweite Spuelwasser ist noch drin, N2-Spuelung fehlt. Entweder die letzten vier
   Schritte von Hand (post_umpumpen -100 1 min, post_ventil A, post_reaktor_leeren 4,2 min,
   post_n2_spuelung 10 min) oder posthandling komplett neu.
3. **Ausserhalb eines Experiments** merkt niemand einen tauben Port, bis der naechste Befehl kommt
   (kein Polling im Leerlauf). Ein periodischer Lesebefehl im Leerlauf wuerde das frueher zeigen,
   kostet aber Busverkehr - nur bei Bedarf.
4. Punkt 7 aus `docs/fehlerpfad_nachbesserung_12-10-2026.md` Abschnitt 9 (Geraet antwortet bei
   `initial_commands` nicht) bleibt offen.
