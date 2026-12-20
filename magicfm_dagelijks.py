#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Magic FM dagelijkse ophaler
===========================

Haalt de playlist van de laatste N dagen (standaard 4: vandaag + 3 dagen terug) op bij
https://magicfm.nl/wp-content/themes/proradio-child/includes/getPlaylist.php?hour=H&date=DD-MM-JJJJ
en voegt die toe aan een SQLite-database. Omdat elke dag 3 dagen overlappen met de vorige run,
worden gaten of ontbrekende uren vanzelf aangevuld. Bestaande rijen worden niet dubbel opgeslagen.

Volgorde: vandaag vanaf het huidige uur omlaag tot uur 0, dan gisteren van uur 23 tot 0, enzovoort.

Alleen de standaardbibliotheek van Python 3.8 of nieuwer is nodig (voor --importeer-excel ook openpyxl).

Gebruik
-------
  python magicfm_dagelijks.py                      # dagelijkse run: 4 dagen, database magicfm.db naast dit bestand
  python magicfm_dagelijks.py --dagen 14           # langer terug (bijvoorbeeld na een pauze van meer dan 3 dagen)
  python magicfm_dagelijks.py --status             # overzicht van de database en eventuele gaten
  python magicfm_dagelijks.py --importeer-csv oud.csv           # CSV uit het Chrome-script inlezen
  python magicfm_dagelijks.py --importeer-excel lijsten.xlsx    # Excel van 2022-2023 inlezen
  python magicfm_dagelijks.py --export-csv alles.csv            # alles als CSV (past in magicfm_generator.py --controle)

Afsluitcode: 0 = alles gelukt, 2 = een of meer uren konden niet worden opgehaald (zie magicfm_log.txt).
"""
import argparse, csv, datetime as dt, os, sqlite3, sys, time, urllib.error, urllib.request
from html.parser import HTMLParser

BASIS_URL = 'https://magicfm.nl/wp-content/themes/proradio-child/includes/getPlaylist.php'
HERE = os.path.dirname(os.path.abspath(__file__))


# ------------------------------------------------------------------ HTML lezen
class SpelParser(HTMLParser):
    """Leest de tabel van getPlaylist.php: per rij <strong>TITEL</strong><br/>ARTIEST en in de tweede cel de tijd."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.kop = ''; self.rijen = []
        self._h3 = False; self._tr = False; self._td = -1; self._strong = False; self._na_br = False
        self._titel = []; self._artiest = []; self._tijd = []

    def handle_starttag(self, tag, attrs):
        if tag == 'h3': self._h3 = True
        elif tag == 'tr':
            self._tr = True; self._td = -1; self._strong = False; self._na_br = False
            self._titel, self._artiest, self._tijd = [], [], []
        elif tag == 'td' and self._tr: self._td += 1
        elif tag == 'strong' and self._td == 0: self._strong = True
        elif tag == 'br' and self._td == 0: self._na_br = True

    def handle_endtag(self, tag):
        if tag == 'h3': self._h3 = False
        elif tag == 'strong': self._strong = False
        elif tag == 'tr' and self._tr:
            self._tr = False
            titel, artiest, tijd = _schoon(self._titel), _schoon(self._artiest), ''.join(self._tijd).strip()
            if titel and tijd: self.rijen.append((tijd, artiest, titel))

    def handle_data(self, data):
        if self._h3: self.kop += data
        elif self._td == 0:
            if self._strong: self._titel.append(data)
            elif self._na_br: self._artiest.append(data)
        elif self._td == 1: self._tijd.append(data)


def _schoon(delen):
    return ' '.join(''.join(delen).split()).upper()


def parse_uur(html):
    """Geeft (datum_in_kop als dd-mm-jjjj of '', [(HH:MM, artiest, titel), ...])."""
    p = SpelParser(); p.feed(html); p.close()
    kop = ''
    for woord in p.kop.replace(':', ' ').split():
        if len(woord) == 10 and woord[2] == '-' and woord[5] == '-': kop = woord
    rijen = []
    for tijd, artiest, titel in p.rijen:
        try:
            u, m = tijd.split(':'); rijen.append((f'{int(u):02d}:{int(m):02d}', artiest, titel))
        except ValueError:
            pass
    return kop, rijen


# ------------------------------------------------------------------ database
def open_db(pad):
    db = sqlite3.connect(pad)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS plays(
        datum TEXT NOT NULL,          -- jjjj-mm-dd
        tijd TEXT NOT NULL,           -- uu:mm
        uur INTEGER NOT NULL,
        artiest TEXT NOT NULL,
        titel TEXT NOT NULL,
        bron TEXT,                    -- site, csv of excel
        opgehaald TEXT,
        PRIMARY KEY (datum, tijd));
    CREATE INDEX IF NOT EXISTS plays_nummer ON plays(artiest, titel);
    CREATE TABLE IF NOT EXISTS ophaallog(
        run TEXT, datum TEXT, uur INTEGER, aantal INTEGER, nieuw INTEGER, gewijzigd INTEGER, status TEXT);
    """)
    return db


def bewaar(db, datum, uur, rijen, bron, nu):
    """Voegt rijen toe. Geeft (nieuw, gewijzigd) terug. Bestaande, gelijke rijen blijven ongemoeid."""
    bestaand = {t: (a, ti) for t, a, ti in db.execute('SELECT tijd, artiest, titel FROM plays WHERE datum=? AND uur=?', (datum, uur))}
    nieuw = gewijzigd = 0
    for tijd, artiest, titel in rijen:
        if tijd not in bestaand:
            db.execute('INSERT INTO plays VALUES (?,?,?,?,?,?,?)', (datum, tijd, uur, artiest, titel, bron, nu)); nieuw += 1
        elif bestaand[tijd] != (artiest, titel):
            db.execute('UPDATE plays SET artiest=?, titel=?, opgehaald=? WHERE datum=? AND tijd=?', (artiest, titel, nu, datum, tijd)); gewijzigd += 1
    return nieuw, gewijzigd


# ------------------------------------------------------------------ ophalen
def haal_op(basis, uur, datum_dmy, pogingen=3, wacht=2.0, timeout=30):
    url = f'{basis}?hour={uur}&date={datum_dmy}'
    laatste = None
    for p in range(1, pogingen + 1):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (magicfm-dagelijks)', 'Accept': 'text/html'})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode('utf-8', errors='replace'), None
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            laatste = str(e); time.sleep(wacht * p)
    return None, laatste


def venster(tot, dagen):
    """Alle (datum, uur) van 'tot' omlaag: eerste dag van uur 'tot' tot 0, volgende dagen van 23 tot 0."""
    uit = []
    for d in range(dagen):
        dag = (tot - dt.timedelta(days=d)).date()
        for u in range(tot.hour if d == 0 else 23, -1, -1): uit.append((dag, u))
    return uit


def run(a):
    db = open_db(a.db)
    tot = dt.datetime.strptime(a.tot, '%Y-%m-%d %H') if a.tot else dt.datetime.now()
    nu = dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    uren = venster(tot, a.dagen); mislukt = []; tot_nieuw = tot_gew = 0; leeg = []; reeks = 0
    print(f'Ophalen: {uren[-1][0]} t/m {uren[0][0]} {uren[0][1]:02d}u ({len(uren)} uren) uit {a.basis_url}')
    for i, (dag, uur) in enumerate(uren):
        dmy = dag.strftime('%d-%m-%Y'); iso = dag.isoformat()
        html, fout = haal_op(a.basis_url, uur, dmy)
        if html is None:
            mislukt.append((iso, uur, fout)); db.execute('INSERT INTO ophaallog VALUES (?,?,?,?,?,?,?)', (nu, iso, uur, 0, 0, 0, 'fout: ' + fout)); reeks += 1
            if reeks >= 6: print('6 uren na elkaar mislukt: stoppen, de site is onbereikbaar.'); break
            continue
        reeks = 0
        kop, rijen = parse_uur(html)
        status = 'ok'
        if kop and kop != dmy:
            status = f'kop {kop} wijkt af'; rijen = []
        gefilterd = [r for r in rijen if int(r[0][:2]) == uur]
        if len(gefilterd) != len(rijen): status += f'; {len(rijen) - len(gefilterd)} rijen met ander uur genegeerd'
        n, g = bewaar(db, iso, uur, gefilterd, 'site', nu); tot_nieuw += n; tot_gew += g
        if not gefilterd: leeg.append((iso, uur))
        db.execute('INSERT INTO ophaallog VALUES (?,?,?,?,?,?,?)', (nu, iso, uur, len(gefilterd), n, g, status))
        if i % 24 == 23: db.commit()
        time.sleep(a.pauze)
    db.commit()
    regels = [f'{nu}  run klaar: {len(uren)} uren, {tot_nieuw} nieuwe rijen, {tot_gew} gewijzigd, {len(mislukt)} mislukt, {len(leeg)} zonder nummers']
    for iso, uur, fout in mislukt: regels.append(f'   MISLUKT {iso} uur {uur:02d}: {fout}')
    for iso, uur in leeg: regels.append(f'   LEEG    {iso} uur {uur:02d}')
    tekst = '\n'.join(regels); print(tekst)
    with open(os.path.join(os.path.dirname(os.path.abspath(a.db)), 'magicfm_log.txt'), 'a', encoding='utf-8') as f: f.write(tekst + '\n')
    gaten(db, tot.date() - dt.timedelta(days=a.dagen - 1), tot)
    return 2 if mislukt else 0


def gaten(db, vanaf, tot):
    """Meldt ontbrekende of verdacht korte uren in volledig afgesloten dagen en in het verleden van vandaag."""
    tot_uur = tot.replace(minute=0, second=0, microsecond=0)
    per = {(d, u): n for d, u, n in db.execute("SELECT datum, uur, COUNT(*) FROM plays WHERE datum>=? GROUP BY datum, uur", (vanaf.isoformat(),))}
    ontbreekt, kort = [], []
    dag = vanaf
    while dag <= tot.date():
        for u in range(24):
            if dt.datetime.combine(dag, dt.time(u)) >= tot_uur: break
            n = per.get((dag.isoformat(), u), 0)
            if n == 0: ontbreekt.append(f'{dag} {u:02d}u')
            elif n < 12: kort.append(f'{dag} {u:02d}u ({n})')
        dag += dt.timedelta(days=1)
    print(f'Gatencontrole {vanaf} t/m {tot.date()}: {len(ontbreekt)} uren zonder nummers, {len(kort)} uren met minder dan 12 nummers')
    if ontbreekt: print('   zonder nummers:', ', '.join(ontbreekt[:30]) + (' ...' if len(ontbreekt) > 30 else ''))
    if kort: print('   weinig nummers:', ', '.join(kort[:30]) + (' ...' if len(kort) > 30 else ''))


def status(a):
    db = open_db(a.db)
    n, d1, d2, nd = db.execute('SELECT COUNT(*), MIN(datum), MAX(datum), COUNT(DISTINCT datum) FROM plays').fetchone()
    print(f'Database {a.db}\n  {n} plays van {d1} t/m {d2} ({nd} dagen met data)')
    for bron, c in db.execute('SELECT bron, COUNT(*) FROM plays GROUP BY bron'): print(f'    bron {bron}: {c}')
    print(f'  unieke nummers: {db.execute("SELECT COUNT(*) FROM (SELECT 1 FROM plays GROUP BY artiest, titel)").fetchone()[0]}')
    if n:
        eind = dt.datetime.strptime(d2, '%Y-%m-%d') + dt.timedelta(days=1)
        dagen = db.execute('SELECT datum FROM plays GROUP BY datum ORDER BY datum').fetchall()
        alle = {x[0] for x in dagen}; dag = dt.date.fromisoformat(d1); mist = []
        while dag.isoformat() <= d2:
            if dag.isoformat() not in alle: mist.append(dag.isoformat())
            dag += dt.timedelta(days=1)
        print(f'  dagen zonder enige data tussen eerste en laatste dag: {len(mist)}' + (' (' + ', '.join(mist[:8]) + (' ...' if len(mist) > 8 else '') + ')' if mist else ''))
        laag = db.execute('SELECT datum, COUNT(DISTINCT uur) c FROM plays GROUP BY datum HAVING c < 24 ORDER BY datum DESC LIMIT 8').fetchall()
        if laag: print('  recente dagen met minder dan 24 uren:', ', '.join(f'{d} ({c})' for d, c in laag))


# ------------------------------------------------------------------ importeren en exporteren
def _tijd(t):
    if hasattr(t, 'hour'): return f'{t.hour:02d}:{t.minute:02d}'
    u, m = str(t).strip().split(':')[:2]; return f'{int(u):02d}:{int(m):02d}'


def importeer_csv(a):
    db = open_db(a.db); nu = dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S'); n = skip = 0
    with open(a.importeer_csv, encoding='utf-8-sig', newline='') as f:
        for r in csv.DictReader(f, delimiter=';'):
            r = {k.strip().lower(): (v or '').strip() for k, v in r.items() if k}
            try:
                datum = dt.datetime.strptime(r['datum'].replace('/', '-'), '%d-%m-%Y').date(); tijd = _tijd(r['tijd'])
            except (KeyError, ValueError):
                skip += 1; continue
            nw, _ = bewaar(db, datum.isoformat(), int(tijd[:2]), [(tijd, r['artiest'].upper(), r['titel'].upper())], 'csv', nu); n += nw
    db.commit(); print(f'CSV ingelezen: {n} nieuwe rijen, {skip} rijen overgeslagen')


def importeer_excel(a):
    try:
        import openpyxl
    except ImportError:
        sys.exit('Voor --importeer-excel is openpyxl nodig:  pip install openpyxl')
    db = open_db(a.db); nu = dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S'); n = skip = 0
    ws = openpyxl.load_workbook(a.importeer_excel, read_only=True, data_only=True)[a.blad]
    for i, r in enumerate(ws.iter_rows(values_only=True)):
        if i == 0: continue
        _, _plaats, _duur, artiest, titel, datum, tijd, *_ = r[:10]
        if datum is None or tijd is None or artiest is None or titel is None or str(artiest).strip() in ('', '0'): skip += 1; continue
        t = _tijd(tijd); nw, _ = bewaar(db, datum.date().isoformat(), int(t[:2]), [(t, str(artiest).strip().upper(), str(titel).strip().upper())], 'excel', nu); n += nw
    db.commit(); print(f'Excel ingelezen: {n} nieuwe rijen, {skip} rijen overgeslagen')


def exporteer(a):
    db = open_db(a.db); n = 0
    with open(a.export_csv, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f, delimiter=';'); w.writerow(['datum', 'tijd', 'artiest', 'titel'])
        for d, t, ar, ti in db.execute('SELECT datum, tijd, artiest, titel FROM plays ORDER BY datum, tijd'):
            w.writerow([dt.date.fromisoformat(d).strftime('%d-%m-%Y'), t, ar, ti]); n += 1
    print(f'{n} rijen geschreven naar {a.export_csv}')


def main():
    ap = argparse.ArgumentParser(description='Magic FM dagelijkse ophaler', formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__.split('Gebruik')[1])
    ap.add_argument('--db', default=os.path.join(HERE, 'magicfm.db'), help='pad naar de SQLite-database (standaard magicfm.db naast dit bestand)')
    ap.add_argument('--dagen', type=int, default=4, help='aantal dagen terug, vandaag meegeteld (standaard 4)')
    ap.add_argument('--tot', help='rekent alsof het dit moment is: "jjjj-mm-dd uu" (voor testen)')
    ap.add_argument('--pauze', type=float, default=0.4, help='seconden wachten tussen aanvragen (standaard 0,4)')
    ap.add_argument('--basis-url', default=BASIS_URL)
    ap.add_argument('--status', action='store_true', help='toon overzicht van de database')
    ap.add_argument('--importeer-csv'); ap.add_argument('--importeer-excel'); ap.add_argument('--blad', default='DATABASE NAME DATE TIME')
    ap.add_argument('--export-csv')
    a = ap.parse_args()
    if a.status: return status(a)
    if a.importeer_csv: return importeer_csv(a)
    if a.importeer_excel: return importeer_excel(a)
    if a.export_csv: return exporteer(a)
    sys.exit(run(a))


if __name__ == '__main__':
    main()
