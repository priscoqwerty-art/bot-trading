"""Avviso sui crolli: otto azioni americane molto mosse, quando toccano −5%, −8% e −10% dalla chiusura di ieri.

Serve a chi segue questi titoli per comprare dopo un crollo e rivendere in giornata. Il bot li guarda a ogni giro, dall'apertura di New
York a mezz'ora prima della chiusura, e scrive quando uno arriva a un livello nuovo: un messaggio per giro con tutti i titoli arrivati a
un livello, al massimo un avviso al giorno per titolo e livello. NON è un segnale: non ha uno score, non apre operazioni nel conto di
prova, non entra nel registro e continua anche dopo il circuit breaker. Con /pausa si ferma.

Che cosa dicono le prove (PROVE), sugli otto titoli: barre da 60 minuti dal 2024 al 23 dicembre 2026 (Nebius e CoreWeave da quando ci sono),
solo le sedute in cui il titolo nei 14 giorni prima oscillava di almeno il 5% al giorno. Acquisto all'inizio dell'ora dopo il tocco, vendita in
chiusura, certificato a leva fissa 5x con la sua leva vera (leva_vera) e costi dell'1,56%, la differenza tra acquisto e vendita vista
su un certificato di questo tipo; le medie sono per operazione.
- «dopo»: il livello è toccato durante la seduta. Aspettare −8% o −10% è andato meglio che comprare a −5%, ma il certificato guadagna
  comunque circa una volta su due e più il titolo è sceso più spesso si perde oltre il 30%.
- «apertura»: il titolo apre già sotto il livello. Comprarlo un'ora dopo non ha dato un vantaggio.
- RECENTI: le ultime sedute prima dell'avvio, dal 5 ottobre al 23 dicembre 2026, rifatte con questo file e con le barre da 5 minuti. Un 5x
  comprato al primo avviso di almeno quel livello, per ogni titolo e giorno, e venduto 20 minuti prima della chiusura. È andata peggio: in
  guadagno circa una volta su tre. In quel periodo gli otto titoli hanno perso tra il 29% e il 62%.
Da −5% si scende fino a −8% nel 44,4% dei casi e fino a −10% nel 22,3% (1.380 sedute).

La leva di un certificato a leva fissa si conta dalla chiusura di ieri: comprato con il titolo a −8%, un 5x da lì si muove 7,7 volte
il titolo, in su e in giù. Intorno a −16% un 5x si adegua a seduta aperta, e la formula non vale più.

Uso:  python3 crash_alerts.py     come stanno gli otto titoli adesso o nell'ultima seduta, senza mandare niente
"""
import datetime as dt
import os
import sys
import traceback

import cloud_entrypoint as CE
import market_discovery as MD
import notifier as NT
import signal_engine as SE

TITOLI = {"MSTR": "Strategy", "COIN": "Coinbase", "NBIS": "Nebius", "SNDK": "Sandisk", "ASTS": "AST SpaceMobile", "QBTS": "D-Wave", "IONQ": "IonQ",
          "CRWV": "CoreWeave"}
LIVELLI = (5, 8, 10)                      # % sotto la chiusura di ieri
TOLLERANZA = 0.05                         # −4,95% si legge −5,0%: vale come −5%
RISALITO = -3.0                           # se adesso il titolo è sopra −3% il crollo è già rientrato: niente avviso
FINE_MIN = 30                             # nell'ultima mezz'ora di seduta niente avvisi: non resta tempo per comprare e rivendere
SCARTO_IERI = 3.0                         # chiusura ufficiale di ieri e ultima barra di ieri più distanti di così (in %): dato da non usare
ADEGUAMENTO = -16.0                       # da qui in giù un certificato 5x si è già adeguato a seduta aperta
PROVE = {
    "dopo": {5: {"casi": 1147, "risale_pct": 48.6, "guadagno_pct": 45.1, "medio_pct": -1.32, "oltre30_pct": 8.2},
             8: {"casi": 529, "risale_pct": 51.2, "guadagno_pct": 48.2, "medio_pct": 0.78, "oltre30_pct": 12.5},
             10: {"casi": 265, "risale_pct": 54.3, "guadagno_pct": 50.2, "medio_pct": 0.42, "oltre30_pct": 19.2}},
    "apertura": {5: {"casi": 204, "risale_pct": 46.1, "guadagno_pct": 44.1, "medio_pct": -0.54, "oltre30_pct": 16.2},
                 8: {"casi": 53, "risale_pct": 52.8, "guadagno_pct": 47.2, "medio_pct": 0.17, "oltre30_pct": 17.0},
                 10: {"casi": 27, "risale_pct": 51.9, "guadagno_pct": 44.4, "medio_pct": -3.58, "oltre30_pct": 22.2}}}
RECENTI = {5: {"casi": 210, "guadagno_pct": 33.3, "medio_pct": -5.00, "oltre30_pct": 18.1},
           8: {"casi": 107, "guadagno_pct": 33.6, "medio_pct": -4.38, "oltre30_pct": 17.8},
           10: {"casi": 65, "guadagno_pct": 36.9, "medio_pct": -6.26, "oltre30_pct": 21.5}}


def leva_vera(leva, m):
    """Di quante volte si muove da adesso un certificato a leva fissa sul titolo misurato in `m`; None se si è già adeguato."""
    r = m["var"] / 100
    return leva * (1 + r) / (1 + leva * r) if min(m["var"], m["min_var"]) > ADEGUAMENTO else None


def perdita_adeguamento(leva, m):
    """Quanto perde, in %, un certificato a leva fissa comprato adesso se il titolo scende fino all'adeguamento (−16% da ieri)."""
    return (1 - (1 + leva * ADEGUAMENTO / 100) / (1 + leva * m["var"] / 100)) * 100


def misura(B, meta, ora, seduta, live):
    """Come sta un titolo: {"ieri", "adesso", "minimo" (prezzi), "var", "min_var" (% da ieri), "tocchi": {livello: (ora, "apertura" o "dopo")}}.
    None senza scambi di oggi o senza una chiusura di ieri sicura. B, meta: barre a 5 minuti e dati di testa di Yahoo; live: l'ultima barra può
    essere in corso e valgono anche prezzo e minimo ufficiali."""
    import numpy as np
    B, meta, da = SE.taglia(B, ora.timestamp(), live), meta or {}, seduta[0].timestamp()
    oggi = np.flatnonzero((B["t"] >= da) & (B["t"] < seduta[1].timestamp()))
    if not len(oggi):
        return None
    ieri, prima = CE.seduta_precedente(ora.date(), "US"), int(oggi[0]) - 1
    barra = float(B["c"][prima]) if prima >= 0 and dt.datetime.fromtimestamp(int(B["t"][prima]), CE.NEW_YORK).date() == ieri else None
    rif = (MD.chiusura_del(meta, ieri, "US") if live else None) or barra
    if not rif or barra and abs(rif / barra - 1) * 100 > SCARTO_IERI:      # frazionamento o dato vecchio: meglio nessun avviso che uno falso
        return None
    bassi, adesso = (B["l"][oggi] / rif - 1) * 100, float(B["c"][oggi[-1]])
    if live and int(meta.get("regularMarketTime") or 0) >= da:
        adesso = float(meta.get("regularMarketPrice") or adesso)
        if meta.get("regularMarketDayLow"):                       # un minimo che il dato ufficiale non conferma è un prezzo sbagliato
            bassi = np.maximum(bassi, (float(meta["regularMarketDayLow"]) / rif - 1) * 100)
    tocchi = {}
    for liv in LIVELLI:
        k = np.flatnonzero(bassi <= TOLLERANZA - liv)
        if len(k):
            sotto = (float(B["o"][oggi[0]]) / rif - 1) * 100 <= TOLLERANZA - liv
            tocchi[liv] = (dt.datetime.fromtimestamp(int(B["t"][oggi[k[0]]]), CE.ROME), "apertura" if sotto else "dopo")
    return {"ieri": rif, "adesso": adesso, "minimo": rif * (1 + float(bassi.min()) / 100), "var": (adesso / rif - 1) * 100,
            "min_var": float(bassi.min()), "tocchi": tocchi}


def finestra(ora):
    """La seduta di New York se adesso gli avvisi possono partire, altrimenti None. Serve aperta anche Scalable Capital."""
    s = CE.mercati_aperti(ora).get("US")
    return s if s and ora < s[1] - dt.timedelta(minutes=FINE_MIN) else None


def nuovi_livelli(misure, avvisati):
    """I titoli che oggi hanno toccato un livello più basso dell'ultimo avvisato, dal più caduto: [(ticker, livello più basso, misura)]."""
    out = [(t, max(m["tocchi"]), m) for t, m in misure.items() if m["tocchi"] and m["var"] <= RISALITO]
    return sorted((x for x in out if x[1] > avvisati.get(x[0], 0)), key=lambda x: x[2]["var"])


def leggi(fonte, ora, seduta, log=print):
    """Le misure di adesso: {ticker: misura}. Un titolo senza dati sicuri si salta; se non arriva niente per nessuno è un errore."""
    dati = MD.in_parallelo(lambda s: fonte.barre5(s, ora), list(TITOLI))
    if not dati:
        raise RuntimeError(f"barre a 5 minuti non disponibili per nessuno dei {len(TITOLI)} titoli")
    misure = {t: misura(*dati[t], ora, seduta, not fonte.storico) if t in dati else None for t in TITOLI}
    if not all(misure.values()):
        log("crolli, senza dati sicuri di oggi: " + ", ".join(t for t, m in misure.items() if not m))
    return {t: m for t, m in misure.items() if m}


def giro(ora, storico=False, fonte=None, log=print):
    """Un controllo, prima di ogni scansione. Ritorna 0 se riuscito, anche quando non c'è niente da scrivere."""
    seduta = finestra(ora)
    if not seduta or CE.memoria()["paused"]:
        return 0
    stato = NT.carica_stato(ora.date())
    m = stato["crolli"]
    avvisati = m.setdefault("avvisati", {})
    try:
        fonte = fonte or (MD.FonteStorica(ora.date(), log) if storico else MD.FonteViva(log))
        nuovi = nuovi_livelli(leggi(fonte, ora, seduta, log), avvisati)
        if nuovi:
            cambio = NT.cambio_del_momento(stato, fonte.cambio, ora, log)
            scudo = SE.scudo_liquidita(ora.date(), "US", None, SE.carica_pesi())
            if NT.invia(NT.testo_crolli(ora, nuovi, seduta[1], cambio, scudo), log=log):          # se non parte si riprova al giro dopo
                avvisati.update({t: liv for t, liv, _ in nuovi})
                stato["invii"] += [{"ora": f"{ora:%H:%M}", "tipo": "crollo", "ticker": t, "livello": liv} for t, liv, _ in nuovi]
        m["errori_consecutivi"] = 0
        return 0
    except Exception as e:
        log(traceback.format_exc())
        NT.errore_scansione(stato, f"{type(e).__name__}: {e}", ora, log, m, "letture di fila dei titoli che crollano non riuscite")
        return 1
    finally:
        NT.salva_stato(stato)


def main(argv):
    ora, simulata = CE.ora_corrente()
    giorno = ora.date()
    if not CE.seduta(giorno, "US") or ora < CE.seduta(giorno, "US")[0]:                       # borsa chiusa: l'ultima seduta, per intero
        giorno = CE.seduta_precedente(giorno, "US")
        ora = CE.seduta(giorno, "US")[1]
    seduta = CE.seduta(giorno, "US")
    misure = leggi(MD.FonteStorica(giorno) if simulata else MD.FonteViva(), ora, seduta)
    print(f"New York, {CE.GIORNI[giorno.weekday()]} {giorno:%d/%m/%Y}, " + (f"alle {ora:%H:%M}" if ora < seduta[1] else "a fine seduta"))
    for t, m in sorted(misure.items(), key=lambda x: x[1]["var"]):
        print(f"{t:4s} {TITOLI[t]:15s} {NT.prezzo(m['adesso']):>7s} $  {NT.pct(m['var']):>7s} da ieri  minimo {NT.prezzo(m['minimo']):>7s} $ ({NT.pct(m['min_var'])})  "
              + " · ".join(f"−{x}% a {NT.prezzo(m['ieri'] * (1 - x / 100))} $" + (f", toccato alle {m['tocchi'][x][0]:%H:%M}" if x in m["tocchi"] else "")
                           for x in LIVELLI))
    return 0 if misure else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
