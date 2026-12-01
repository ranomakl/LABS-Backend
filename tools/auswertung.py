#!/usr/bin/env python3
"""Auswertung der Versuchslogs im Nachhinein - liest logs/<Jahr>/<Monat>/<Tag>/<Experiment-ID>/
(values.json mit allen Messwerten, lauf.json mit Typ/Parametern/Einheiten, falls vorhanden).

Nur Standardbibliothek (kein pandas/matplotlib im venv noetig). Greift NICHT auf Geraete zu.

Aufruf aus der Repo-Wurzel:
    python tools/auswertung.py --liste                   # alle Laeufe mit Datum, Dauer, Observablen
    python tools/auswertung.py                           # neuester Lauf: Uebersicht + Tabelle (alle 10 s) im Terminal
    python tools/auswertung.py "<Experiment-ID>"         # bestimmter Lauf
    python tools/auswertung.py --html                    # BERICHT: logs/.../<ID>/bericht.html (Kurven + alle Messwerte)
    python tools/auswertung.py --html --tag 2026-10-08   # Tagesbericht mit allen Laeufen des Tages in einer Datei
    python tools/auswertung.py --html bericht.html       # Bericht an eigenen Pfad
    python tools/auswertung.py --takt 600                # Tabelle alle 10 Minuten (Frage 15 im Versuchsdokument)
    python tools/auswertung.py --takt 0                  # jeden einzelnen Messwert, kein Raster
    python tools/auswertung.py --csv werte.csv           # Tabelle als CSV (Excel-tauglich, Semikolon)
    python tools/auswertung.py --roh                     # Rohwerte je Observable untereinander (Zeit;Wert)

Der HTML-Bericht ist eine einzelne Datei ohne Internet-Abhaengigkeiten: Kopf (Typ, Parameter, Start,
Ende, Dauer), Kennzahlen je Observable, eine Kurve je Observable (mit Fadenkreuz beim Ueberfahren),
die Messwerttabelle im Raster --takt (Standard 10 s) und ein Knopf, der ALLE Rohwerte als CSV
herunterlaedt. Im Browser oeffnen, drucken oder per Mail verschicken. Ausnahme bei langen Laeufen:
Rohwerte ueber 2 MB liegen als <ID>_rohwerte.csv NEBEN dem Bericht (sonst wird die HTML-Datei
riesig, 13.10.2026: 93 MB) - beim Verschicken beide Dateien mitnehmen oder nur den Bericht.

Raster: pro Zeile steht der jeweils LETZTE Wert vor dem Rasterzeitpunkt (wie im Frontend);
"-" = noch kein Wert bis dahin. Geraetezustaende ("state") sind keine Spalte, nur eine Zaehlung.

Verdichtete Laeufe (01.12.2026, config `aufzeichnung:` -> steht in lauf.json): die Rohwerte-CSV hat eine
Zeile je Takt (takt_s) statt je Messwert; Spalten aus `nur_bei_messung` (microGC) sind nur in der Zeile
gefuellt, in der gemessen wurde; Einheiten stehen im Spaltenkopf ("name [Einheit]") statt in eigenen
Spalten. Lange Laeufe: Kurven zeigen hoechstens ~4000 Punkte (Minimum und Maximum je Abschnitt bleiben
erhalten), die Tabelle im Bericht hoechstens ~5000 Zeilen (Raster wird groeber, steht in der Ueberschrift).
"""
import argparse
import base64
import csv
import datetime as dt
import fnmatch
import glob
import html
import io
import json
import math
import os
import re
import sys

ROH_EINBETTEN_MAX = 2 * 1024 * 1024   # Rohwerte-CSV bis 2 MB im HTML einbetten, darueber als Datei daneben

_HIER = os.path.dirname(os.path.abspath(__file__))
LOGS = os.path.join(os.path.dirname(_HIER), "logs")


# ----------------------------------------------------------------------------- Daten lesen

def _lokal(ts: float, mit_datum: bool = False) -> str:
    fmt = "%Y-%m-%d %H:%M:%S" if mit_datum else "%H:%M:%S"
    return dt.datetime.fromtimestamp(ts).strftime(fmt)


class Lauf:
    def __init__(self, pfad, daten, info):
        self.pfad = pfad                       # Verzeichnis des Laufs
        self.id = os.path.basename(pfad)
        self.daten = daten                     # values.json
        self.info = info or {}                 # lauf.json (kann fehlen)
        self.reihen = _reihen(daten)
        zeiten = _messzeiten(daten)
        self.start = self.info.get("starting_time") or (min(zeiten) if zeiten else os.path.getmtime(os.path.join(pfad, "values.json")))
        self.ende = self.info.get("finishing_time") or (max(zeiten) if zeiten else self.start)
        self.einheiten = {f"{o[0]}.{o[1]}": (o[3] if len(o) > 3 else "") for o in self.info.get("observables", [])}
        # 01.12.2026 verdichtete Aufzeichnung (backend/experiments/aufzeichnung.py); fehlt bei aelteren Laeufen
        aufz = self.info.get("aufzeichnung") or {}
        self.roh_takt = float(aufz.get("takt_s") or 0)
        self.verdichtet = self.roh_takt > 0
        self.nur_bei_messung = {n for n in self.reihen
                                if any(fnmatch.fnmatchcase(n, m) for m in aufz.get("nur_bei_messung") or [])}
        # Einheiten-Reihen, die sich nie aendern (liquiline.*_unit): keine eigene Spalte, Einheit in den Kopf
        self.feste_einheiten = set()
        if self.verdichtet:
            for name, reihe in self.reihen.items():
                if name.endswith("_unit") and len({str(w) for _, w in reihe}) == 1:
                    self.feste_einheiten.add(name)
                    self.einheiten.setdefault(name[:-len("_unit")] + "_value", str(reihe[0][1]))

    @property
    def typ(self):
        return self.info.get("experiment_type") or "?"

    @property
    def dauer(self):
        return self.ende - self.start

    def einheit(self, name):
        return self.einheiten.get(name, "")


def alle_laeufe():
    laeufe = []
    for wurzel, _dirs, dateien in os.walk(LOGS):
        if "values.json" not in dateien:
            continue
        try:
            daten = json.load(open(os.path.join(wurzel, "values.json")))
        except (json.JSONDecodeError, OSError):
            continue
        info = None
        if "lauf.json" in dateien:
            try:
                info = json.load(open(os.path.join(wurzel, "lauf.json")))
            except (json.JSONDecodeError, OSError):
                info = None
        laeufe.append(Lauf(wurzel, daten, info))
    laeufe.sort(key=lambda l: l.start)
    return laeufe


def _messzeiten(daten):
    return [p[0] for obs in daten.values() for name, reihe in obs.items() if name != "state" for p in reihe]


def _reihen(daten):
    """{'geraet.observable': [(t, wert), ...]} ohne 'state', zeitlich sortiert."""
    out = {}
    for geraet, obs in daten.items():
        for name, reihe in obs.items():
            if name == "state" or not reihe:
                continue
            out[f"{geraet}.{name}"] = sorted((float(t), w) for t, w in reihe)
    return out


def _ist_zahl(w):
    return isinstance(w, (int, float)) and not isinstance(w, bool)


def _fmt(w):
    if w is None:
        return "-"
    if isinstance(w, bool):
        return "ja" if w else "nein"
    if isinstance(w, float):
        return f"{w:.4g}" if abs(w) < 1e4 else f"{w:.6g}"
    return str(w)


def _kennzahlen(reihe):
    werte = [w for _, w in reihe]
    zahlen = [w for w in werte if _ist_zahl(w)]
    k = {"n": len(reihe), "erster": werte[0], "letzter": werte[-1], "min": None, "max": None, "mittel": None, "takt": None}
    if zahlen:
        k.update(min=min(zahlen), max=max(zahlen), mittel=sum(zahlen) / len(zahlen))
    dauer = reihe[-1][0] - reihe[0][0]
    if len(reihe) > 1 and dauer > 0:
        k["takt"] = dauer / (len(reihe) - 1)
    return k


def tabelle(lauf, takt):
    """([spalten], [(uhrzeit, versuchszeit_s, {name: wert})]) - Raster 'letzter Wert bis dahin' oder alle Punkte.
    Spalten aus lauf.nur_bei_messung stehen nur in der Zeile, in der ein neuer Wert kam (sonst leer)."""
    reihen = {n: r for n, r in lauf.reihen.items() if n not in lauf.feste_einheiten}
    einzeln = lauf.nur_bei_messung
    zeiten = _messzeiten(lauf.daten)
    if not zeiten:
        return [], []
    t0, t1 = min(zeiten), max(zeiten)
    if takt > 0:
        raster = [t0 + i * takt for i in range(int((t1 - t0) // takt) + 1)]
        if raster[-1] < t1:
            raster.append(t1)
    else:
        raster = sorted(set(zeiten))
    zeilen, idx, letzter = [], {n: 0 for n in reihen}, {n: None for n in reihen}
    for t in raster:
        for name, reihe in reihen.items():
            i = idx[name]
            if name in einzeln:
                letzter[name] = None
            while i < len(reihe) and reihe[i][0] <= t + 1e-6:
                letzter[name] = reihe[i][1]
                i += 1
            idx[name] = i
        zeilen.append((t, t - t0, dict(letzter)))
    return list(reihen), zeilen


# ----------------------------------------------------------------------------- microGC (Messplan-Dateien)

GC_IMMER = ["H2", "O2", "N2", "CO2"]
GC_LAUFDAUER_S = 456   # typische Dauer eines Laufs (7,6 min, am 08.10.2026 gemessen)


def _gc_zeit(iso):
    """runTimeStamp des microGC ('2026-10-08T08:44:58.319Z', UTC) -> Epoch-Sekunden."""
    try:
        return dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return None


def gc_messungen(lauf, vorlauf=600, nachlauf=900):
    """microGC-Laeufe aus <Tagesordner>/microgc/*.json|csv (tools/kolbe_gc_messplan.py), deren
    Startzeit in das Zeitfenster des Laufs faellt. Liefert [(t_epoch, name, {label: konz_%})]."""
    ordner = os.path.join(os.path.dirname(lauf.pfad), "microgc")
    if not os.path.isdir(ordner):
        return []
    out = []
    for jpfad in glob.glob(os.path.join(ordner, "*.json")):
        try:
            daten = json.load(open(jpfad))
        except (json.JSONDecodeError, OSError):
            continue
        # Zeitbasis: Die Geraeteuhr des microGC geht falsch (08.10.2026: ~11,5 min nach), deshalb
        # NICHT runTimeStamp, sondern die Speicherzeit der Datei (Pi-Uhr = Backend-Uhr) am Ende des
        # Laufs, abzueglich der typischen Laufdauer (GC_LAUFDAUER_S). Das ist der geschaetzte Start.
        t = os.path.getmtime(jpfad) - GC_LAUFDAUER_S
        if not (lauf.start - vorlauf <= t <= lauf.ende + nachlauf):
            continue
        name = os.path.splitext(os.path.basename(jpfad))[0]
        anm = daten.get("annotations") or {}
        if isinstance(anm, dict) and anm.get("name"):
            name = str(anm["name"])
        # Geplanter Zeitpunkt aus dem Namen ("26174_10 min") - genauer als die Schaetzung
        m = re.search(r"_(\d+)\s*min$", name)
        if m and lauf.info.get("starting_time"):
            t = lauf.start + 60 * int(m.group(1))
        konz = {}
        cpfad = os.path.splitext(jpfad)[0] + ".csv"
        if os.path.exists(cpfad):
            for r in csv.DictReader(open(cpfad, encoding="utf-8")):
                try:
                    konz[r["label"]] = float(r["concentration"])
                except (KeyError, ValueError, TypeError):
                    pass
        out.append((t, name, konz))
    out.sort()
    return out


def gc_spalten(messungen):
    """Stoffe, die angezeigt werden: die vier Hauptgase immer, sonst alles, was irgendwann > 0.001 % war."""
    alle = []
    for _, _, konz in messungen:
        for k in konz:
            if k not in alle:
                alle.append(k)
    return [k for k in alle if k in GC_IMMER or any(m[2].get(k, 0) > 0.001 for m in messungen)]


# ----------------------------------------------------------------------------- Terminal

def uebersicht(lauf):
    print(f"Lauf:        {lauf.id}")
    print(f"Typ:         {lauf.typ}")
    if lauf.info.get("parameters"):
        print("Parameter:   " + ", ".join(f"{k} = {v['value']} {v['unit'] or ''}".strip() for k, v in lauf.info["parameters"].items()))
    if not lauf.reihen:
        print("  (keine Messwerte, nur Geraetezustaende)")
        return
    print(f"Start:       {_lokal(lauf.start, True)}")
    print(f"Ende:        {_lokal(lauf.ende, True)}   Dauer {lauf.dauer:.0f} s")
    print(f"Geraete:     {', '.join(lauf.daten)}")
    print("Observablen:")
    for name, reihe in lauf.reihen.items():
        k = _kennzahlen(reihe)
        if k["min"] is not None:
            stat = f"min {_fmt(k['min'])}  max {_fmt(k['max'])}  mittel {_fmt(k['mittel'])}"
        else:
            stat = f"werte {sorted(set(_fmt(w) for _, w in reihe))}"
        takt = f", ~{k['takt']:.2f} s Takt" if k["takt"] else ""
        einheit = f" [{lauf.einheit(name)}]" if lauf.einheit(name) else ""
        print(f"  {name + einheit:<30} n={k['n']:<5} {stat}  (erster {_fmt(k['erster'])}, letzter {_fmt(k['letzter'])}{takt})")
    print(f"Zustandswechsel (nicht in Tabelle): { {g: len(o.get('state', [])) for g, o in lauf.daten.items()} }")
    gc = gc_messungen(lauf)
    if gc:
        sp = gc_spalten(gc)
        print(f"microGC-Messungen im Zeitfenster: {len(gc)}  (Stoffe: {', '.join(sp)})")
        for t, name, konz in gc:
            print(f"  {_lokal(t)}  t={_fmt_zeit(t - lauf.start):>7}  {name:<16} " + "  ".join(f"{k} {konz.get(k, 0):.3g}%" for k in sp))
    print()


def drucke_tabelle(spalten, zeilen):
    kopf = ["Uhrzeit", "t/s"] + spalten
    rows = [[_lokal(t), f"{s:.0f}"] + [_fmt(w.get(c)) for c in spalten] for t, s, w in zeilen]
    breiten = [max(len(str(z[i])) for z in [kopf] + rows) for i in range(len(kopf))]
    for z in [kopf] + rows:
        print("  ".join(str(v).rjust(b) for v, b in zip(z, breiten)))


def csv_text(lauf, spalten, zeilen):
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";", lineterminator="\n")
    kopf = [f"{c} [{lauf.einheit(c)}]" if lauf.verdichtet and lauf.einheit(c) else c for c in spalten]
    w.writerow(["experiment", "datum_uhrzeit", "t_s"] + kopf)
    for t, s, werte in zeilen:
        w.writerow([lauf.id, _lokal(t, True), f"{s:.1f}"] + ["" if werte.get(c) is None else werte[c] for c in spalten])
    return buf.getvalue()


def drucke_roh(lauf):
    for name, reihe in lauf.reihen.items():
        print(f"## {name}  (n={len(reihe)})")
        for t, w in reihe:
            print(f"{_lokal(t, True)};{t:.3f};{_fmt(w)}")
        print()


# ----------------------------------------------------------------------------- HTML-Bericht

def _nice_ticks(lo, hi, n=4):
    if hi <= lo:
        pad = abs(lo) * 0.05 or 1.0
        lo, hi = lo - pad, hi + pad
    roh = (hi - lo) / n
    mag = 10 ** math.floor(math.log10(roh))
    for f in (1, 2, 2.5, 5, 10):
        schritt = f * mag
        if roh <= schritt:
            break
    start = math.floor(lo / schritt) * schritt
    ticks = []
    t = start
    while t <= hi + schritt * 1e-6:
        ticks.append(round(t, 10))
        t += schritt
    return ticks[0], ticks[-1], ticks


def _zeit_ticks(dauer):
    for schritt in (1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200):
        if dauer / schritt <= 8:
            break
    n = int(dauer // schritt) + 1
    return [i * schritt for i in range(n)], schritt


def _fmt_zeit(s):
    s = int(round(s))
    if s >= 3600:
        return f"{s // 3600}:{(s % 3600) // 60:02d}:{s % 60:02d}"
    return f"{s // 60}:{s % 60:02d}"


KURVE_MAX_PUNKTE = 4000


def _ausduennen(pts, maximal=KURVE_MAX_PUNKTE):
    """Lange Reihen fuer die Kurve ausduennen: je Abschnitt bleiben der kleinste und der groesste Wert
    (in zeitlicher Reihenfolge), Spitzen gehen also nicht verloren. Kurze Reihen unveraendert."""
    if len(pts) <= maximal:
        return pts
    breite = math.ceil(len(pts) / (maximal // 2))
    out = []
    for i in range(0, len(pts), breite):
        teil = pts[i:i + breite]
        lo, hi = min(teil, key=lambda p: p[1]), max(teil, key=lambda p: p[1])
        out.extend(sorted({lo, hi}))
    if out[0] != pts[0]:
        out.insert(0, pts[0])
    if out[-1] != pts[-1]:
        out.append(pts[-1])
    return out


TABELLE_MAX_ZEILEN = 5000


def _tabellen_takt(lauf, takt):
    """Raster der Berichtstabelle: wie gewuenscht, bei langen Laeufen groeber (hoechstens TABELLE_MAX_ZEILEN)."""
    if takt <= 0:
        return takt
    for schritt in (takt, 30, 60, 120, 300, 600, 900, 1800, 3600):
        if schritt >= takt and lauf.dauer / schritt <= TABELLE_MAX_ZEILEN:
            return schritt
    return 3600


def _svg_kurve(lauf, name, reihe, idx):
    """Eine Kurve (kleines Vielfaches) als SVG-String; Punkte fuer das Fadenkreuz stehen in data-pts."""
    W, H, L, R, T, B = 760, 190, 64, 72, 14, 30
    t0 = lauf.start
    boolean = all(isinstance(w, bool) for _, w in reihe)
    if boolean:
        pts = [(t - t0, 1 if w else 0) for t, w in reihe]
        ylo, yhi, yticks = -0.1, 1.1, [0, 1]
    else:
        pts = [(t - t0, w) for t, w in reihe if _ist_zahl(w)]
        if not pts:
            return ""
        ylo, yhi, yticks = _nice_ticks(min(p[1] for p in pts), max(p[1] for p in pts))
    pts = _ausduennen(pts)
    xmax = max(lauf.dauer, pts[-1][0], 1.0)
    xticks, _ = _zeit_ticks(xmax)
    sx = lambda x: L + (W - L - R) * x / xmax
    sy = lambda y: T + (H - T - B) * (1 - (y - ylo) / (yhi - ylo))
    g = []
    for y in yticks:
        lab = ("ja" if y == 1 else "nein") if boolean else _fmt(float(y))
        g.append(f'<line class="grid" x1="{L}" x2="{W - R}" y1="{sy(y):.1f}" y2="{sy(y):.1f}"/>'
                 f'<text class="tick" x="{L - 8}" y="{sy(y) + 4:.1f}" text-anchor="end">{html.escape(lab)}</text>')
    for x in xticks:
        g.append(f'<text class="tick" x="{sx(x):.1f}" y="{H - 10}" text-anchor="middle">{_fmt_zeit(x)}</text>')
    g.append(f'<line class="axis" x1="{L}" x2="{W - R}" y1="{sy(ylo):.1f}" y2="{sy(ylo):.1f}"/>')
    if boolean:
        # Stufenlinie: Zustand gilt bis zum naechsten Messpunkt
        d = []
        for i, (x, y) in enumerate(pts):
            d.append(f"{'M' if i == 0 else 'L'}{sx(x):.1f},{sy(y):.1f}")
            if i + 1 < len(pts):
                d.append(f"L{sx(pts[i + 1][0]):.1f},{sy(y):.1f}")
        pfad = " ".join(d)
    else:
        pfad = " ".join(f"{'M' if i == 0 else 'L'}{sx(x):.1f},{sy(y):.1f}" for i, (x, y) in enumerate(pts))
    g.append(f'<path class="line" d="{pfad}"/>')
    if len(pts) <= 40:
        g.extend(f'<circle class="dot" cx="{sx(x):.1f}" cy="{sy(y):.1f}" r="4"/>' for x, y in pts)
    letzter = pts[-1]
    lab = ("ja" if letzter[1] else "nein") if boolean else _fmt(float(letzter[1]))
    g.append(f'<text class="label" x="{sx(letzter[0]) + 8:.1f}" y="{sy(letzter[1]) + 4:.1f}">{html.escape(lab)}</text>')
    # Fadenkreuz-Elemente (per JS gesteuert)
    g.append(f'<line class="cross" x1="0" x2="0" y1="{T}" y2="{H - B}" visibility="hidden"/>'
             f'<circle class="crossdot" cx="0" cy="0" r="5" visibility="hidden"/>'
             f'<rect class="hit" x="{L}" y="{T}" width="{W - L - R}" height="{H - T - B}" fill="transparent"/>')
    daten = json.dumps([[round(x, 3), (1 if y else 0) if boolean else y] for x, y in pts])
    einheit = lauf.einheit(name)
    titel = f"{name}" + (f" [{einheit}]" if einheit else "")
    return (f'<figure class="chart" id="c{idx}">'
            f'<figcaption>{html.escape(titel)} <span class="muted">n = {len(reihe)}</span></figcaption>'
            f'<div class="chartwrap"><svg viewBox="0 0 {W} {H}" data-pts=\'{daten}\' data-bool="{int(boolean)}" '
            f'data-unit="{html.escape(einheit)}" data-x0="{L}" data-x1="{W - R}" data-xmax="{xmax:.3f}" '
            f'data-y0="{T}" data-y1="{H - B}" data-ylo="{ylo}" data-yhi="{yhi}">{"".join(g)}</svg>'
            f'<div class="tip" hidden></div></div></figure>')


def sicher_gc(lauf):
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in lauf.id)


def _abschnitt(lauf, takt, nr, ordner=None):
    p = lauf.info.get("parameters") or {}
    param_html = ("<dl class='params'>" + "".join(
        f"<dt>{html.escape(k)}</dt><dd>{html.escape(str(v['value']))} {html.escape(v['unit'] or '')}</dd>" for k, v in p.items()
    ) + "</dl>") if p else "<p class='muted'>Parameter nicht aufgezeichnet (Lauf vor Einfuehrung von lauf.json).</p>"
    kopf = (f"<table class='meta'><tr><th>Typ</th><td>{html.escape(lauf.typ)}</td>"
            f"<th>Start</th><td>{_lokal(lauf.start, True)}</td></tr>"
            f"<tr><th>Geraete</th><td>{html.escape(', '.join(lauf.daten))}</td>"
            f"<th>Ende</th><td>{_lokal(lauf.ende, True)}</td></tr>"
            f"<tr><th>Endzustand</th><td>{html.escape(str(lauf.info.get('final_state') or '?'))}</td>"
            f"<th>Dauer</th><td>{_fmt_zeit(lauf.dauer)} min:s ({lauf.dauer:.0f} s)</td></tr></table>")
    if not lauf.reihen:
        return f"<section id='l{nr}'><h2>{html.escape(lauf.id)}</h2>{kopf}{param_html}<p>Keine Messwerte.</p></section>"
    kz = ["<table class='kenn'><thead><tr><th>Observable</th><th>Einheit</th><th>n</th><th>Takt</th><th>min</th><th>max</th><th>Mittel</th><th>erster</th><th>letzter</th></tr></thead><tbody>"]
    for name, reihe in lauf.reihen.items():
        k = _kennzahlen(reihe)
        kz.append(f"<tr><td>{html.escape(name)}</td><td>{html.escape(lauf.einheit(name))}</td><td>{k['n']}</td>"
                  f"<td>{(f'{k[chr(116)+chr(97)+chr(107)+chr(116)]:.2f} s' if k['takt'] else '-')}</td>"
                  f"<td>{_fmt(k['min'])}</td><td>{_fmt(k['max'])}</td><td>{_fmt(k['mittel'])}</td>"
                  f"<td>{_fmt(k['erster'])}</td><td>{_fmt(k['letzter'])}</td></tr>")
    kz.append("</tbody></table>")
    kurven = "".join(_svg_kurve(lauf, name, reihe, f"{nr}_{i}") for i, (name, reihe) in enumerate(lauf.reihen.items()))
    takt = _tabellen_takt(lauf, takt)
    spalten, zeilen = tabelle(lauf, takt)
    tab = ["<table class='werte'><thead><tr><th>Uhrzeit</th><th>t</th>"]
    tab.extend(f"<th>{html.escape(c)}<br><span class='muted'>{html.escape(lauf.einheit(c))}</span></th>" for c in spalten)
    tab.append("</tr></thead><tbody>")
    for t, s, w in zeilen:
        tab.append(f"<tr><td>{_lokal(t)}</td><td>{_fmt_zeit(s)}</td>" + "".join(f"<td>{_fmt(w.get(c))}</td>" for c in spalten) + "</tr>")
    tab.append("</tbody></table>")
    gc = gc_messungen(lauf)
    gc_html = ""
    if gc:
        sp = gc_spalten(gc)
        for k in sp:
            lauf.einheiten[f"microGC.{k}"] = "%"
        gc_kurven = "".join(_svg_kurve(lauf, f"microGC.{k}", [(t, konz.get(k, 0.0)) for t, _, konz in gc], f"{nr}_gc{i}")
                            for i, k in enumerate(sp))
        gc_tab = ["<table class='werte'><thead><tr><th>Uhrzeit</th><th>t</th><th>Messung</th>"]
        gc_tab.extend(f"<th>{html.escape(k)}<br><span class='muted'>%</span></th>" for k in sp)
        gc_tab.append("</tr></thead><tbody>")
        for t, name, konz in gc:
            gc_tab.append(f"<tr><td>{_lokal(t)}</td><td>{_fmt_zeit(t - lauf.start)}</td><td>{html.escape(name)}</td>"
                          + "".join(f"<td>{konz.get(k, 0):.3g}</td>" for k in sp) + "</tr>")
        gc_tab.append("</tbody></table>")
        gc_buf = io.StringIO(); w = csv.writer(gc_buf, delimiter=";", lineterminator="\n")
        w.writerow(["messung", "datum_uhrzeit", "t_s"] + sp)
        for t, name, konz in gc:
            w.writerow([name, _lokal(t, True), f"{t - lauf.start:.0f}"] + [konz.get(k, "") for k in sp])
        gc_csv = base64.b64encode(gc_buf.getvalue().encode("utf-8")).decode("ascii")
        gc_html = (f"<h3>microGC-Messungen ({len(gc)}, Konzentration in %)</h3>"
                   f"<p class='muted'>Aus tools/kolbe_gc_messplan.py (logs/.../microgc/), zugeordnet ueber die Startzeit. "
                   f"Gezeigt: H2, O2, N2, CO2 und alle Stoffe, die irgendwann ueber 0,001 % lagen.</p>"
                   f"<div class='charts'>{gc_kurven}</div>"
                   f"<p class='dl'><a download='{sicher_gc(lauf)}_microgc.csv' href='data:text/csv;base64,{gc_csv}'>GC-Tabelle als CSV</a></p>"
                   f"<div class='scroll'>{''.join(gc_tab)}</div>")
    _, alle = tabelle(lauf, lauf.roh_takt)   # verdichtete Laeufe: eine Zeile je Takt, sonst jeder Messwert
    sicher = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in lauf.id)
    roh_text = csv_text(lauf, spalten, alle)
    if len(roh_text) > ROH_EINBETTEN_MAX and ordner is not None:
        # 13.10.2026: Beim 3,7-h-Lauf 26175 (2-s-Takt, ~80 Spalten) wurde die eingebettete Rohwerte-CSV
        # 85 MB gross (Base64 im HTML) - der Bericht war 93 MB und im Browser kaum zu oeffnen.
        # Grosse Rohwerte liegen deshalb als eigene Datei NEBEN dem Bericht, der Knopf verweist darauf.
        roh_datei = f"{sicher}_rohwerte.csv"
        with open(os.path.join(ordner, roh_datei), "w", encoding="utf-8") as f:
            f.write(roh_text)
        roh_link = (f"<a href='{roh_datei}' download>Alle Rohwerte als CSV ({len(alle)} Zeilen, "
                    f"{len(roh_text) / 1048576:.0f} MB, Datei neben dem Bericht)</a>")
    else:
        roh_csv = base64.b64encode(roh_text.encode("utf-8")).decode("ascii")
        roh_link = f"<a download='{sicher}_rohwerte.csv' href='data:text/csv;base64,{roh_csv}'>Alle Rohwerte als CSV ({len(alle)} Zeilen)</a>"
    raster_csv = base64.b64encode(csv_text(lauf, spalten, zeilen).encode("utf-8")).decode("ascii")
    takt_txt = f"alle {takt:g} s" if takt > 0 else "jeder Messwert"
    return (f"<section id='l{nr}'><h2>{html.escape(lauf.id)}</h2>{kopf}<h3>Parameter</h3>{param_html}"
            f"<h3>Kennzahlen</h3>{''.join(kz)}<h3>Verlauf</h3><div class='charts'>{kurven}</div>{gc_html}"
            f"<h3>Messwerte ({takt_txt}, {len(zeilen)} Zeilen)</h3>"
            f"<p class='dl'>{roh_link} "
            f"<a download='{sicher}_tabelle.csv' href='data:text/csv;base64,{raster_csv}'>Diese Tabelle als CSV</a></p>"
            f"<div class='scroll'>{''.join(tab)}</div></section>")


_CSS = """
:root{color-scheme:light;--bg:#fcfcfb;--surface:#ffffff;--text:#0b0b0b;--text-2:#52514e;--muted:#7a7974;--border:#e3e2dd;
--grid:#ececea;--axis:#c9c8c2;--series:#2a78d6;--link:#1c5cab;--tip-bg:#0b0b0b;--tip-text:#ffffff}
@media (prefers-color-scheme:dark){:root:not([data-theme=light]){color-scheme:dark;--bg:#1a1a19;--surface:#222221;--text:#ffffff;
--text-2:#c3c2b7;--muted:#9a998f;--border:#3a3a37;--grid:#2c2c2a;--axis:#4a4a46;--series:#3987e5;--link:#86b6ef;--tip-bg:#f0efec;--tip-text:#0b0b0b}}
:root[data-theme=dark]{color-scheme:dark;--bg:#1a1a19;--surface:#222221;--text:#ffffff;--text-2:#c3c2b7;--muted:#9a998f;--border:#3a3a37;
--grid:#2c2c2a;--axis:#4a4a46;--series:#3987e5;--link:#86b6ef;--tip-bg:#f0efec;--tip-text:#0b0b0b}
*{box-sizing:border-box}body{margin:0;padding:20px 16px 48px;background:var(--bg);color:var(--text);
font:15px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}main{max-width:1000px;margin:0 auto}
h1{font-size:1.5rem;margin:0 0 4px}h2{font-size:1.2rem;margin:36px 0 10px;padding-top:16px;border-top:1px solid var(--border)}
h3{font-size:1rem;margin:22px 0 8px;color:var(--text-2)}.muted{color:var(--muted);font-weight:normal}a{color:var(--link)}
table{border-collapse:collapse;font-variant-numeric:tabular-nums}th,td{padding:4px 10px;text-align:right;border-bottom:1px solid var(--border)}
th:first-child,td:first-child{text-align:left}thead th{color:var(--text-2);font-weight:600;position:sticky;top:0;background:var(--bg)}
table.meta th{text-align:left;color:var(--text-2);font-weight:600;padding-right:6px}table.meta td{text-align:left;padding-right:28px}
dl.params{display:grid;grid-template-columns:max-content 1fr;gap:2px 14px;margin:0}dl.params dt{color:var(--text-2)}dl.params dd{margin:0}
.charts{display:grid;gap:14px}figure.chart{margin:0;padding:10px 12px 6px;background:var(--surface);border:1px solid var(--border);border-radius:8px}
figcaption{font-weight:600;margin-bottom:4px}.chartwrap{position:relative}svg{width:100%;height:auto;display:block}
.grid{stroke:var(--grid);stroke-width:1}.axis{stroke:var(--axis);stroke-width:1}.tick,.label{fill:var(--text-2);font-size:12px}
.label{font-weight:600}.line{fill:none;stroke:var(--series);stroke-width:2;stroke-linejoin:round;stroke-linecap:round}
.dot{fill:var(--series);stroke:var(--surface);stroke-width:2}.cross{stroke:var(--axis);stroke-width:1;stroke-dasharray:3 3}
.crossdot{fill:var(--series);stroke:var(--surface);stroke-width:2}.hit{cursor:crosshair}
.tip{position:absolute;pointer-events:none;background:var(--tip-bg);color:var(--tip-text);padding:4px 8px;border-radius:6px;font-size:12px;white-space:nowrap}
.scroll{overflow:auto;max-height:70vh;border:1px solid var(--border);border-radius:8px}.scroll table{width:100%}
p.dl a{display:inline-block;margin:0 10px 6px 0;padding:6px 12px;border:1px solid var(--border);border-radius:6px;text-decoration:none;background:var(--surface)}
nav ol{columns:2;padding-left:20px}@media print{.scroll{max-height:none;overflow:visible}p.dl,.tip{display:none}}
"""

_JS = """
document.querySelectorAll('figure.chart svg').forEach(function(svg){
  var pts=JSON.parse(svg.dataset.pts), bool=svg.dataset.bool==='1', unit=svg.dataset.unit;
  var x0=+svg.dataset.x0, x1=+svg.dataset.x1, xmax=+svg.dataset.xmax, y0=+svg.dataset.y0, y1=+svg.dataset.y1, ylo=+svg.dataset.ylo, yhi=+svg.dataset.yhi;
  var cross=svg.querySelector('.cross'), dot=svg.querySelector('.crossdot'), hit=svg.querySelector('.hit'), tip=svg.parentNode.querySelector('.tip');
  var vb=svg.viewBox.baseVal;
  function fmtT(s){s=Math.round(s);var h=Math.floor(s/3600),m=Math.floor(s%3600/60),r=s%60;return (h?h+':'+String(m).padStart(2,'0'):m)+':'+String(r).padStart(2,'0');}
  function fmtV(v){return bool?(v?'ja':'nein'):(Math.abs(v)<1e4?+v.toPrecision(4):+v.toPrecision(6));}
  hit.addEventListener('mousemove',function(e){
    var r=svg.getBoundingClientRect(), px=(e.clientX-r.left)*vb.width/r.width, xs=(px-x0)/(x1-x0)*xmax;
    var lo=0,hi=pts.length-1; while(lo<hi){var mid=(lo+hi)>>1; if(pts[mid][0]<xs) lo=mid+1; else hi=mid;}
    if(lo>0 && Math.abs(pts[lo-1][0]-xs)<Math.abs(pts[lo][0]-xs)) lo--;
    var p=pts[lo], sx=x0+(x1-x0)*p[0]/xmax, sy=y0+(y1-y0)*(1-(p[1]-ylo)/(yhi-ylo));
    cross.setAttribute('x1',sx);cross.setAttribute('x2',sx);cross.setAttribute('visibility','visible');
    dot.setAttribute('cx',sx);dot.setAttribute('cy',sy);dot.setAttribute('visibility','visible');
    tip.hidden=false; tip.textContent='t = '+fmtT(p[0])+'   '+fmtV(p[1])+(unit?' '+unit:'');
    var left=sx*r.width/vb.width, top=sy*r.height/vb.height;
    tip.style.left=Math.min(left+12, r.width-tip.offsetWidth-4)+'px'; tip.style.top=Math.max(top-34,0)+'px';
  });
  hit.addEventListener('mouseleave',function(){cross.setAttribute('visibility','hidden');dot.setAttribute('visibility','hidden');tip.hidden=true;});
});
"""


def schreibe_html(laeufe, pfad, takt, titel):
    teile = []
    if len(laeufe) > 1:
        teile.append("<nav><h3>Laeufe</h3><ol>" + "".join(
            f"<li><a href='#l{i}'>{html.escape(l.id)}</a> <span class='muted'>{html.escape(l.typ)}, {_lokal(l.start)}, {_fmt_zeit(l.dauer)}</span></li>"
            for i, l in enumerate(laeufe)) + "</ol></nav>")
    ordner = os.path.dirname(os.path.abspath(pfad))
    os.makedirs(ordner, exist_ok=True)
    teile.extend(_abschnitt(l, takt, i, ordner) for i, l in enumerate(laeufe))
    erzeugt = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    doc = (f"<!doctype html><html lang='de'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
           f"<title>{html.escape(titel)}</title><style>{_CSS}</style></head><body><main>"
           f"<h1>{html.escape(titel)}</h1><p class='muted'>LABS-Versuchslog, erzeugt {erzeugt} mit tools/auswertung.py. "
           f"Kurven: Fadenkreuz beim Ueberfahren. Zeitachse = Versuchszeit ab Start (min:s).</p>"
           f"{''.join(teile)}</main><script>{_JS}</script></body></html>")
    with open(pfad, "w", encoding="utf-8") as f:
        f.write(doc)
    print(f"Bericht geschrieben: {pfad} ({os.path.getsize(pfad) / 1024:.0f} kB, {len(laeufe)} Lauf/Laeufe)")


# ----------------------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("experiment", nargs="?", help="Experiment-ID (Verzeichnisname); Standard: neuester Lauf")
    ap.add_argument("--liste", action="store_true", help="alle Laeufe auflisten und beenden")
    ap.add_argument("--tag", help="Datum JJJJ-MM-TT: fuer --liste als Filter, fuer --html ein Tagesbericht mit allen Laeufen")
    ap.add_argument("--html", nargs="?", const=True, metavar="DATEI", help="HTML-Bericht schreiben (Standardpfad im Log-Ordner)")
    ap.add_argument("--takt", type=float, default=10.0, help="Rasterbreite der Tabelle in s (0 = jeder Messwert); Standard 10")
    ap.add_argument("--csv", metavar="DATEI", help="Tabelle als CSV schreiben")
    ap.add_argument("--roh", action="store_true", help="statt Tabelle: Rohwerte je Observable")
    ap.add_argument("--keine-tabelle", action="store_true", help="nur die Uebersicht ausgeben")
    args = ap.parse_args()

    laeufe = alle_laeufe()
    if not laeufe:
        sys.exit(f"Keine values.json unter {LOGS} gefunden.")

    if args.liste:
        for l in laeufe:
            if args.tag and _lokal(l.start, True)[:10] != args.tag:
                continue
            obs = ", ".join(l.reihen) or "(nur Zustaende)"
            print(f"{_lokal(l.start, True)}  {l.dauer:5.0f} s  {l.typ:<20} {l.id:<32} {obs}")
        return

    if args.html and args.tag and not args.experiment:
        auswahl = [l for l in laeufe if _lokal(l.start, True)[:10] == args.tag]
        if not auswahl:
            sys.exit(f"Keine Laeufe am {args.tag}.")
        pfad = args.html if isinstance(args.html, str) else os.path.join(os.path.dirname(auswahl[0].pfad), f"versuchstag_{args.tag}.html")
        schreibe_html(auswahl, pfad, args.takt, f"Versuchstag {args.tag}")
        return

    if args.experiment:
        treffer = [l for l in laeufe if l.id == args.experiment]
        if not treffer:
            sys.exit(f"Lauf '{args.experiment}' nicht gefunden. Vorhandene Laeufe: --liste")
        lauf = treffer[-1]
    else:
        lauf = laeufe[-1]

    if args.html:
        pfad = args.html if isinstance(args.html, str) else os.path.join(lauf.pfad, "bericht.html")
        schreibe_html([lauf], pfad, args.takt, f"Versuchsbericht {lauf.id}")
        return

    uebersicht(lauf)
    if args.roh:
        drucke_roh(lauf)
        return
    spalten, zeilen = tabelle(lauf, args.takt)
    if not args.keine_tabelle and zeilen:
        drucke_tabelle(spalten, zeilen)
    if args.csv and zeilen:
        with open(args.csv, "w", encoding="utf-8", newline="") as f:
            f.write(csv_text(lauf, spalten, zeilen))
        print(f"CSV geschrieben: {args.csv} ({len(zeilen)} Zeilen)")


if __name__ == "__main__":
    main()
