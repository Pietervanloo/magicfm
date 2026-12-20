#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Magic FM cloud-ophaler (bedoeld voor GitHub Actions)
====================================================

Haalt elke keer de laatste N dagen (standaard 4: vandaag + 3 dagen terug) op bij magicfm.nl en voegt ze toe aan
maandbestanden in de map data/:

    data/plays_2026-12.csv        datum;tijd;artiest;titel     (jjjj-mm-dd, uu:mm)
    data/index.json               lijst van de bestanden, gebruikt door het laptop-programma

Omdat elke run 3 dagen overlapt met de vorige, vullen gaten zich vanzelf aan. Bestaande rijen worden niet dubbel
opgeslagen. Het script heeft alleen Python 3.8+ nodig en gebruikt magicfm_dagelijks.py voor het ophalen en lezen.

  python magicfm_cloud.py                         # 4 dagen, map data/
  python magicfm_cloud.py --dagen 14              # na een lange onderbreking
Afsluitcode 0 = gelukt, 2 = uren mislukt of de site lijkt geblokkeerd (GitHub toont dan een rode run en mailt je).
"""
import argparse, csv, datetime as dt, io, json, os, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import magicfm_dagelijks as md


def nu_brussel():
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.now(ZoneInfo('Europe/Brussels')).replace(tzinfo=None)
    except Exception:
        return dt.datetime.now()


def lees_maand(pad):
    rijen = {}
    if os.path.exists(pad):
        with open(pad, encoding='utf-8-sig', newline='') as f:
            for r in csv.DictReader(f, delimiter=';'):
                rijen[(r['datum'], r['tijd'])] = (r['artiest'], r['titel'])
    return rijen


def schrijf_maand(pad, rijen):
    """Schrijft het bestand alleen als de inhoud verandert. Geeft True terug als er geschreven is."""
    buf = io.StringIO(); w = csv.writer(buf, delimiter=';', lineterminator='\n'); w.writerow(['datum', 'tijd', 'artiest', 'titel'])
    for (d, t), (a, ti) in sorted(rijen.items()): w.writerow([d, t, a, ti])
    tekst = buf.getvalue()
    if os.path.exists(pad):
        with open(pad, encoding='utf-8-sig', newline='') as f:
            if f.read() == tekst: return False
    tmp = pad + '.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='') as f: f.write(tekst)
    os.replace(tmp, pad); return True


def schrijf_index(map_):
    bestanden = []
    for naam in sorted(os.listdir(map_)):
        if naam.startswith('plays_') and naam.endswith('.csv'):
            r = lees_maand(os.path.join(map_, naam)); datums = sorted({d for d, _ in r})
            if r: bestanden.append({'naam': naam, 'rijen': len(r), 'eerste': datums[0], 'laatste': datums[-1]})
    tekst = json.dumps({'formaat': 1, 'bestanden': bestanden}, indent=1, ensure_ascii=False) + '\n'
    pad = os.path.join(map_, 'index.json')
    if not os.path.exists(pad) or open(pad, encoding='utf-8').read() != tekst:
        with open(pad, 'w', encoding='utf-8', newline='') as f: f.write(tekst)


def main():
    ap = argparse.ArgumentParser(description='Magic FM cloud-ophaler', formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__.split('Magic FM cloud-ophaler')[1])
    ap.add_argument('--map', default='data'); ap.add_argument('--dagen', type=int, default=4)
    ap.add_argument('--tot', help='"jjjj-mm-dd uu" (voor testen)'); ap.add_argument('--pauze', type=float, default=0.4)
    ap.add_argument('--basis-url', default=md.BASIS_URL)
    a = ap.parse_args()
    tot = dt.datetime.strptime(a.tot, '%Y-%m-%d %H') if a.tot else nu_brussel()
    os.makedirs(a.map, exist_ok=True)
    uren = md.venster(tot, a.dagen); maanden = {}; nieuw = gewijzigd = 0; mislukt = []; leeg = []; reeks = 0; afgebroken = False
    print(f'Ophalen: {uren[-1][0]} t/m {uren[0][0]} {uren[0][1]:02d}u ({len(uren)} uren)')
    for dag, uur in uren:
        dmy, iso = dag.strftime('%d-%m-%Y'), dag.isoformat()
        html, fout = md.haal_op(a.basis_url, uur, dmy)
        if html is None:
            mislukt.append((iso, uur, fout)); reeks += 1
            if reeks >= 6: afgebroken = True; break
            continue
        reeks = 0
        kop, rijen = md.parse_uur(html)
        rijen = [r for r in rijen if int(r[0][:2]) == uur] if (not kop or kop == dmy) else []
        if not rijen: leeg.append((iso, uur))
        m = iso[:7]
        if m not in maanden: maanden[m] = lees_maand(os.path.join(a.map, f'plays_{m}.csv'))
        data = maanden[m]
        for tijd, artiest, titel in rijen:
            k = (iso, tijd)
            if k not in data: data[k] = (artiest, titel); nieuw += 1
            elif data[k] != (artiest, titel): data[k] = (artiest, titel); gewijzigd += 1
        time.sleep(a.pauze)
    geschreven = sum(schrijf_maand(os.path.join(a.map, f'plays_{m}.csv'), d) for m, d in maanden.items() if d)
    schrijf_index(a.map)
    print(f'Klaar: {nieuw} nieuwe rijen, {gewijzigd} gewijzigd, {len(mislukt)} uren mislukt, {len(leeg)} uren zonder nummers, {geschreven} bestand(en) bijgewerkt')
    for iso, uur, fout in mislukt: print(f'  MISLUKT {iso} uur {uur:02d}: {fout}')
    for iso, uur in leeg[:30]: print(f'  LEEG    {iso} uur {uur:02d}')
    if afgebroken:
        print('FOUT: 6 uren na elkaar mislukt, de rest is niet geprobeerd. De site is onbereikbaar of blokkeert dit.'); return 2
    if len(uren) > 5 and (len(mislukt) + len(leeg)) > 0.5 * len(uren):
        print('FOUT: meer dan de helft van de uren gaf niets terug. De site blokkeert dit mogelijk of is veranderd.'); return 2
    return 2 if mislukt else 0


if __name__ == '__main__':
    sys.exit(main())
