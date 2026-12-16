# Gesamtroutine und ein Excel fuer alles - Ueberlegungen (10.12.2026)

Stand: nur Ueberlegungen, nichts gebaut. Entscheidung vom 10.12.2026: erstmal nicht umsetzen.

## Ziel

Die Einzelroutinen von Messstand II sollen demnaechst zu EINER grossen Routine verknuepft werden:

    Vorbereitung (Ansatz) -> pH-Regelung -> Gashandling -> Elektrolyse -> Post-Handling

Dazu nur noch EIN Excel-Versuchsplan, der alle Parameter dieser Routine vorbelegt und nach dem Lauf mit den
Messwerten befuellt heruntergeladen wird.

## Die grosse Routine

Das Backend kann Routinen verketten: ein Befehl `[andere_routine, {kwargs}]` ruft eine Unterroutine auf und
wartet, bis sie fertig ist. `posthandling` ist schon so aus Bausteinen gebaut. Die Gesamtroutine waere im
Kern eine Liste der fuenf Teile. Zu beachten:

- Parameter: die grosse Routine braucht alle Parameter aller Teile zusammen (grob 30 Felder). Von Hand
  muehsam, mit Excel-Upload egal. Die kwargs muessen genau zum Parametersatz der Unterroutine passen, und die
  Unterroutine muss in der Config VOR der aufrufenden stehen.
- Abschalten: Unterroutinen fuehren am Ende NICHT die `final_commands` der Geraete aus (nur die oberste
  Routine). Jeder Teil muss selbst hinter sich aufraeumen. Bei `posthandling` ist das so gebaut
  (hold_position B, danach set_position A); bei Ansatz, pH-Regelung, Gashandling und Elektrolyse noch pruefen.
- Observablen und Abbruchbedingungen gelten von der obersten Routine: sie muss alle Observablen der Teile
  auffuehren.
- Fehler mittendrin: bricht ein Teil ab, steht der ganze Lauf. Es braucht eine Antwort, wie man ab der Mitte
  weitermacht. Einfachster Weg: die Einzelroutinen bleiben erhalten.
- Pumpe: zwischen zwei Pumpenbefehlen `run_and_stop` verwenden (nicht `run_for_minutes`), sonst kollidiert
  der Stopp mit dem naechsten Befehl (siehe fragen_posthandling_07-12-2026.txt, Dummy-Lauf posttest-2).

## Ein Excel fuer alles

Seit 10.12.2026 sucht der Upload ueber Blatt + Eintrag in Spalte A (Frontend-Repo,
app/experiments/versuchsplan_vorlagen/kolbe_flow_v1.yml, `suche: [Blatt, Eintrag]`). Die Gesamtroutine
bekommt dort einen eigenen Block unter `routinen` und einen unter `ausgabe`.

Offen ist, woher die Werte kommen, die heute nicht im Plan stehen:

- Regelparameter der pH-Regelung (toleranz, vol_gross, vol_klein, wartezeit_ph_messung)
- Post-Handling: vol_wasser_1, vol_wasser_2, die vier Entleerzeiten (leeren_...)
- Elektrolyse: Maximalspannung
- Leitsalz: der Plan gibt Na2SO4 in Gramm, LABS dosiert Fluessigkeit (alte offene Frage,
  fragen_excel_vorlage_18-11-2026.txt)

Zwei Wege, Empfehlung: mischen.

1. Fest in der Routine hinterlegen - was sich nie aendert (Geraetezeiten), ist dann kein Feld mehr.
2. Zusaetzliches Blatt im Plan (z.B. "LABS") mit Eintrag in Spalte A und Wert in Spalte B - was sich von
   Versuch zu Versuch aendert, traegt das Labor dort ein.

Welche Werte in welche Gruppe gehoeren, entscheidet das Labor.

Was der Plan fuer das Post-Handling heute hergibt:

| Parameter | im Plan? |
|---|---|
| rate | ja: Setup_parameter, "flow rate" |
| vol_cyclohexan | ja: Exp_postprocessing, "Rinsing of reactor and flasks with cyclohexane"; in Spalte B steht dort die Einheit, der Wert also daneben. Ob das die Menge fuer unsere Routine ist: Labor fragen |
| n2_minuten | indirekt: Analytics, "N2 purging after electrolysis" ist ein Volumen (150), keine Zeit; bei 20 mL/min = 7,5 min. Einheit vom Labor bestaetigen lassen |
| vol_wasser_1, vol_wasser_2, leeren_... | nein |

Ein-/Zwei-Kammer: der Eintrag "one- or two-chamber" wird bisher nur als Kontrolle gelesen (Hinweis, wenn
Plan und Routine nicht zusammenpassen). Fuer die Gesamtroutine koennte er die Variante bestimmen.

Download: gemeinsamer `ausgabe`-Block, der Ansatz (NaOH, End-pH), Elektrolyse-Protokoll und spaeter
Post-Handling in dieselbe Datei schreibt. Es fehlen heute: kumuliertes H2 (braucht GC-Daten) und alles im
Blatt Exp_postprocessing.

## Vorher zu erledigen

- `posthandling` ist noch nie an der echten Anlage gelaufen (Checkliste in fragen_posthandling_07-12-2026.txt).
  Erst einzeln testen, bevor es am Ende einer stundenlangen Kette haengt.
- Klaeren, ob es zwischen den Schritten Handgriffe gibt (umstecken, Probe ziehen, kontrollieren). Falls ja:
  Kette dort anhalten lassen oder den Schritt automatisieren.
- `ansatz_neu` und `posthandling` haben noch keine Zuordnung im Excel-Upload.

## Erster Schritt, wenn es losgeht

Liste aller Parameter der fuenf Teile, sortiert nach "steht im Plan", "fest in der Routine" und "neues Blatt".
Das ist die Grundlage fuer die Routine und fuer das Gespraech mit dem Labor.
