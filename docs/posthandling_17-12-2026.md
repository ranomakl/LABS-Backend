# Post-Handling: neue Fassung des Labors (17.12.2026)

Ersetzt den Ablauf vom 07.12.2026 (docs/fragen_posthandling_07-12-2026.txt). Betrifft an Messstand II die Routinen
`posthandling`, `gesamtversuch_1k` und `gesamtversuch_1k_ohne_gc`.

## Vorgabe (woertlich)

 1. Flussrichtung der Anolyte-Pump wird umgedreht und unter maximalem Fluss das System leer gepumpt fuer 1 min
 2. Low-Flow-Pump geht an fuer (Gesamtvolumen/5 mL/min * 1.5) & pumpt den Reaktor leer
 3. (Gesamtvolumen * 10 %) mL Cyclohexan werden in das Reservoir dosiert
 4. Anolytepump cirkuliert Cyclohexan at max. Flow fuer 2 min; dann Flow umdrehen und System leer pumpen fuer 1 min
 5. Low-Flow-Pump pumpt den Reaktor leer fuer ((Gesamtvolumen x 10 %) /5 mL/min x 1.5)
 6. ((Gesamtvolumen x 20 %) Wasser werden in das Reservoir dosiert; Anolytpump zirkuliert fuer 2 min; dann Flow
    umdrehen und System leer pumpen fuer 1 min
 7. Low-Flow-Pump pumpt den Reaktor leer fuer ((Gesamtvolumen x 20 %) /5 mL/min x 1.5)
 8. (Gesamtvolumen * 10 %) mL Cyclohexan werden in das Reservoir dosiert
 9. Anolytepump cirkuliert Cyclohexan at max. Flow fuer 2 min; dann Flow umdrehen und System leer pumpen fuer 1 min
10. Low-Flow-Pump pumpt den Reaktor leer fuer ((Gesamtvolumen x 10 %) /5 mL/min x 1.5)
11. (Gesamtvolumen x 120 %) Wasser werden in das Reservoir dosiert; Anolytpump zirkuliert fuer 2 min; dann Flow
    umdrehen und System leer pumpen fuer 1 min
12. Low-Flow-Pump pumpt leer ((Gesamtvolumen x 120 %) /5 mL/min x 1.1)
13. N2 Spuelung des System fuer 15 min at max flow

## Antworten (17.12.2026)

1. Gesamtvolumen = Zielvolumen des Ansatzes (`zielvolumen`, in der Excel "Pool volume").
2. Alles geht in den Phasentrenner; das Ventil Waste/Phasentrenner wird ausgebaut.
3. Die Anolyt-Pumpe laeuft im Post-Handling auf Maximum.
4. N2 "max flow" = 20 mL/min (Vollausschlag mfc2).

## Was sich gegenueber dem 07.12. aendert

| | 07.12.2026 | 17.12.2026 |
|---|---|---|
| Felder von posthandling | 9 (rate, vol_cyclohexan, vol_wasser_1/_2, 4 x leeren_..., n2_minuten) | 1 (`zielvolumen`) |
| Cyclohexan | Feld, einmal | 10 % von V, zweimal (neu: Schritte 8-10) |
| Wasser | zwei Felder | 20 % und 120 % von V |
| Entleerzeiten | vier Felder | Menge / 5 mL/min x 1,5; nach dem grossen Wasser x 1,1 |
| Anolyt-Pumpe | `rate` | "max" = 600 rpm, mit Schlauch 3,2x6,4 ca. 530 mL/min |
| Stickstoff | Feld n2_minuten | fest 15 min, 20 mL/min |
| Ziel | 3 x Phasentrenner, grosses Wasser in den Waste | alles Phasentrenner |
| Felder gesamtversuch_1k / _ohne_gc | 27 / 25 | 19 / 17 |

Beispiel V = 100 mL: leeren 30 min | Cyclohexan 10 mL | leeren 3 min | Wasser 20 mL | leeren 6 min | Cyclohexan
10 mL | leeren 3 min | Wasser 120 mL | leeren 26,4 min | Stickstoff 15 min. Mit Dosieren (pump1 hoechstens
4,64 mL/min) und Umpumpen dauert das Post-Handling rund 2 1/4 Stunden.

## Umsetzung

- Config: Werte, die mit "=" beginnen, rechnet LABS aus, nachdem die Parameter eingesetzt sind
  (`"= {zielvolumen} * 0.1 / 5 * 1.5"`). Erlaubt sind Zahlen, + - * / und Klammern
  (backend/experiments/experimentfactory.py, `rechnen`).
- WT600: `rate: "max"` / `"-max"` = Hoechstdrehzahl vorwaerts / rueckwaerts (backend/drivers/longer_wt600.py).
- Die Foerderrate der Low-Flow-Pumpe (5 mL/min) ist weiter geschaetzt und steht als Zahl in der Routine.
- Ventil: solange es noch haengt, stellt die Routine es zu Beginn auf Phasentrenner (Relais an) und laesst es dort.
  Ist es ausgebaut, schaltet das Relais ins Leere; der Schritt `post_ventil` und das Geraet `ventil_waste` koennen
  dann aus der Config.
- Die Bausteine post_umpumpen, post_reaktor_leeren, post_n2_spuelung sind unveraendert.

Tests: backend/test/test_posthandling.py, test_gesamtversuch.py, test_rechnen.py.
Gegen die Dummys und an der Anlage mit dieser Fassung noch NICHT gelaufen.
