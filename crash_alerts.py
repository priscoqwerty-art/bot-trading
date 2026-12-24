"""Avvisi su crolli e salite: le azioni americane crollate oggi, per chi valuta un certificato a leva LONG, e quelle salite molto, per chi
valuta un certificato a leva SHORT. Comprare lì e rivendere in giornata lo decide chi legge: qui c'è l'avviso, con una valutazione.

Che cosa guarda, a ogni giro dall'apertura di New York a mezz'ora prima della chiusura:
- gli otto titoli di TITOLI, sempre: crolli da −5% e salite da +8% rispetto alla chiusura di ieri;
- le altre azioni USA molto scambiate che oggi si muovono di più (gli elenchi di Yahoo dei peggiori e dei migliori): crolli da −8% e salite da
  +10%, al massimo un messaggio ogni RIPOSO_MIN minuti. Quelle con un movimento anomalo non fanno partire un messaggio: stanno in fondo al primo che parte.
Un messaggio per giro con i crolli e uno con le salite, al massimo un avviso al giorno per titolo e livello (LIVELLI). NON sono segnali: non
hanno uno score, non aprono operazioni nel conto di prova, non entrano nel registro e continuano anche dopo il circuit breaker. Con /pausa si
fermano. La sera il report dice com'è finito ogni avviso.

La valutazione (valuta). Le prove: azioni USA con almeno 100 milioni di dollari scambiati al giorno, barre da un'ora dal 29 gennaio 2024 al 23
dicembre 2026, e da 5 minuti nelle ultime 60 sedute; acquisto alla barra dopo il tocco, vendita a fine seduta, certificato 5x con la sua leva
vera, tolto lo spread dell'1,56% (la differenza tra acquisto e vendita vista su un certificato di questo tipo) ma non le commissioni, medie per operazione.
- CROLLO NORMALE: il titolo di solito si muove almeno del 5% al giorno e questo calo non è più di 2,2 volte tanto, non ha aperto già sotto −8% e
  non ha volumi enormi. Da −8% in giù il 5x long è stato in guadagno poco più di una volta su due e in media ha reso, nelle due metà del periodo;
  a −5% no. Nelle ultime 60 sedute in media ha perso.
- CROLLO ANOMALO: tutti gli altri, di solito dopo una notizia. In media ha perso in ogni periodo.
- SALITE, con un 5x short: in media ha perso in ogni periodo, anche sui titoli normali. Il caso peggiore è il titolo già salito di oltre il
  20% nell'ultimo mese: chi corre così spesso continua.
Aspettare che il titolo cominci a girare, o uno stop-loss vicino, non ha migliorato i risultati. Una vendita limite vicina (+1% del titolo) si prende
tre volte su quattro, ma in media non guadagna più che tenere fino a sera.

La leva di un certificato a leva fissa si conta dalla chiusura di ieri: comprato con il titolo a −8%, un 5x long da lì si muove 7,7 volte il
titolo, in su e in giù; uno short comprato con il titolo a +8%, 9 volte. Intorno a ±16% un 5x si adegua a seduta aperta.

Uso:  python3 crash_alerts.py     come stanno adesso, o nell'ultima seduta, gli otto titoli e gli altri che si muovono di più, senza mandare niente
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
VERSO = {"LONG": 1, "SHORT": -1}          # LONG dopo un crollo, SHORT dopo una salita
LIVELLI = {"LONG": (5, 8, 10, 12), "SHORT": (8, 10, 12)}          # % dalla chiusura di ieri, contro il verso dell'operazione
PRIMO = {"LONG": 8, "SHORT": 10}          # il primo livello dei titoli fuori da TITOLI
TOLLERANZA = 0.05                         # −4,95% si legge −5,0%: vale come −5%
RIENTRATO = 0.6                           # un livello vale solo se adesso il titolo è ancora almeno al 60% della strada: −3% per −5%, −4,8% per −8%
FINE_MIN = 30                             # nell'ultima mezz'ora di seduta niente avvisi: non resta tempo per comprare e rivendere
SCARTO_IERI = 3.0                         # chiusura ufficiale di ieri e ultima barra di ieri più distanti di così (in %): dato da non usare
ADEGUAMENTO = 16.0                        # da qui (% da ieri) un certificato 5x si adegua a seduta aperta
COSTO_PCT = 1.56                          # differenza tra acquisto e vendita di un certificato, in %
OSCILLA_MIN, SPROPORZIONE, SALTO, VOLUMI, CORSA = 5.0, 2.2, 8.0, 1.5, 20.0          # le soglie della valutazione: vedi valuta()
SCAMBI_MIN = {"normale": 300e6, "anomalo": 500e6}          # dollari scambiati al giorno: sotto, fuori da TITOLI, è difficile trovare un certificato
RIPOSO_MIN = 15                           # minuti tra due messaggi nello stesso verso con i soli titoli fuori da TITOLI
ELENCO_MIN, ELENCO_MAX = 6.0, 40          # dagli elenchi di Yahoo: chi si è mosso almeno di così (in %), al massimo tanti titoli
IN_DETTAGLIO, IN_BREVE = 3, 8             # titoli per messaggio: i primi per esteso, poi una riga a testa, poi solo la sigla
GIORNI_CONTO = 60                         # giorni degli esiti tenuti in bot_state.json
# (casi, % con almeno l'1% a favore prima di sera, % in guadagno, % media per operazione): dal 2024 e, sotto, nelle ultime 60 sedute
PROVE = {"LONG": {"normale": {5: (6610, 68.6, 47.0, -0.27), 8: (2232, 72.3, 51.8, 2.11), 10: (953, 77.0, 54.4, 3.73), 12: (366, 80.3, 54.4, 4.64)},
                  "anomalo": {5: (8999, 55.4, 44.5, -1.38), 8: (2516, 63.7, 44.1, -2.40), 10: (1394, 67.6, 44.2, -2.62), 12: (853, 70.9, 43.3, -2.93)}},
         "SHORT": {"normale": {8: (1958, 62.9, 42.1, -6.07), 10: (953, 64.6, 40.8, -7.51), 12: (469, 67.0, 39.4, -6.90)},
                   "anomalo": {8: (3314, 63.2, 43.8, -3.17), 10: (1929, 67.2, 43.0, -4.14), 12: (1281, 72.6, 44.5, -4.39)}}}
RECENTI = {"LONG": {"normale": {5: (1007, 67.7, 39.7, -3.25), 8: (370, 66.2, 41.4, -2.75), 10: (184, 71.2, 43.5, -2.48), 12: (67, 82.1, 44.8, -3.84)},
                    "anomalo": {5: (857, 57.2, 41.2, -2.63), 8: (218, 72.9, 47.2, -3.05), 10: (122, 77.9, 40.2, -5.22), 12: (90, 81.1, 46.7, -0.95)}},
           "SHORT": {"normale": {8: (268, 59.7, 45.9, -1.25), 10: (111, 61.3, 45.9, -2.10), 12: (38, 52.6, 34.2, -9.11)},
                     "anomalo": {8: (310, 73.5, 44.8, -1.68), 10: (195, 76.9, 44.1, -1.23), 12: (129, 82.2, 49.6, 0.50)}}}
# movimenti normali, la stessa media con un certificato 3x, la leva massima nei giorni di liquidità ridotta: (dal 2024, ultime 60 sedute)
TRE_X = {"LONG": {5: (-0.92, -2.45), 8: (0.17, -1.97), 10: (0.73, -1.59), 12: (1.14, -1.50)}, "SHORT": {8: (-4.18, -1.59), 10: (-5.32, -2.15), 12: (-5.86, -5.28)}}
# casi normali, da lì a sera: (ore che mancano alla chiusura, % a favore e % contro raggiunte una volta su due); il valore più prudente dei due periodi
STRADA = {"LONG": {5: ((4.5, 2.0, 2.3), (2.5, 0.9, 1.4), (0, 0.5, 0.9)), 8: ((4.5, 2.3, 2.4), (2.5, 1.5, 1.8), (0, 0.9, 1.0))},
          "SHORT": {8: ((4.5, 1.9, 2.1), (2.5, 0.9, 2.4), (0, 0.5, 0.9))}}


# ---------------------------------------------------------------- il certificato

def adeguato(m, lato):
    """Vero se oggi il titolo è già arrivato alla soglia a cui un certificato 5x si adegua a seduta aperta."""
    return -VERSO[lato] * m["estremi"][lato] >= ADEGUAMENTO


def leva_vera(leva, var, lato):
    """Di quante volte si muove da adesso un certificato a leva fissa, con il titolo a `var` % da ieri."""
    return leva * (1 + var / 100) / (1 + VERSO[lato] * leva * var / 100)


def perdita_adeguamento(leva, var, lato):
    """Quanto perde, in %, un certificato a leva fissa comprato adesso se il titolo arriva all'adeguamento (±16% da ieri)."""
    return (1 - (1 - leva * ADEGUAMENTO / 100) / (1 + VERSO[lato] * leva * var / 100)) * 100


def valore(leva, var, estremo, lato):
    """Quanto vale un certificato a leva fissa (ieri = 1) con il titolo a `var` % da ieri, se il punto peggiore di oggi è `estremo` %: a ogni
    adeguamento la leva riparte da lì."""
    v, rif = 1.0, 1.0
    while VERSO[lato] * ((1 + estremo / 100) / rif - 1) <= -ADEGUAMENTO / 100 + 1e-9:
        v, rif = v * (1 - leva * ADEGUAMENTO / 100), rif * (1 - VERSO[lato] * ADEGUAMENTO / 100)
    return v * max(1 + VERSO[lato] * leva * ((1 + var / 100) / rif - 1), 0.0)


def pareggio(leva, var, lato, importo, commissione):
    """Di quanto deve muoversi il titolo da adesso, in % a favore, perché `importo` euro di certificato tornino in pari, spese comprese."""
    serve = (importo + commissione) / (importo - commissione) / (1 - COSTO_PCT / 100) - 1
    return serve / leva_vera(leva, var, lato) * 100


# ---------------------------------------------------------------- misura e valutazione

def misura(B, meta, ora, seduta, live):
    """Come sta un titolo: {"ieri", "adesso" (prezzi), "var", "apertura" (% da ieri), "volume" (azioni di oggi), "estremi": {"LONG": minimo,
    "SHORT": massimo, in % da ieri}, "tocchi": {lato: {livello: (ora, "apertura" o "dopo")}}}. None senza scambi di oggi o senza una chiusura di
    ieri sicura. B, meta: barre a 5 minuti e dati di testa di Yahoo; live: l'ultima barra può essere in corso e valgono anche i prezzi ufficiali."""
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
    da_ieri = lambda p: (p / rif - 1) * 100          # noqa: E731
    bassi, alti, adesso = da_ieri(B["l"][oggi]), da_ieri(B["h"][oggi]), float(B["c"][oggi[-1]])
    if live and int(meta.get("regularMarketTime") or 0) >= da:             # un estremo che il dato ufficiale non conferma è un prezzo sbagliato
        adesso = float(meta.get("regularMarketPrice") or adesso)
        bassi = np.maximum(bassi, da_ieri(float(meta["regularMarketDayLow"]))) if meta.get("regularMarketDayLow") else bassi
        alti = np.minimum(alti, da_ieri(float(meta["regularMarketDayHigh"]))) if meta.get("regularMarketDayHigh") else alti
    apertura, tocchi = da_ieri(float(B["o"][oggi[0]])), {}
    for lato, contro, inizio in (("LONG", -bassi, -apertura), ("SHORT", alti, apertura)):          # quanto va contro l'operazione, in positivo
        tocchi[lato] = {}
        for liv in LIVELLI[lato]:
            k = np.flatnonzero(contro >= liv - TOLLERANZA)
            if len(k):
                tocchi[lato][liv] = (dt.datetime.fromtimestamp(int(B["t"][oggi[k[0]]]), CE.ROME), "apertura" if inizio >= liv - TOLLERANZA else "dopo")
    return {"ieri": rif, "adesso": adesso, "var": da_ieri(adesso), "apertura": apertura, "volume": float(B["v"][oggi].sum()),
            "estremi": {"LONG": float(bassi.min()), "SHORT": float(alti.max())}, "tocchi": tocchi}


def abitudini(A, meta, giorno):
    """Come si muove di solito un titolo, dalle candele giornaliere prima di `giorno`: {"solito" (oscillazione media di 14 sedute, in % del
    prezzo), "volume" e "scambi" (azioni e dollari al giorno, media di 20 sedute), "mese" (% nelle ultime 20 sedute)}."""
    import numpy as np
    k = np.array(MD.date_di(A, meta)) < giorno
    c, h, l, v = (A[x][k][-25:] for x in "chlv")
    if len(c) < 21 or v[-20:].sum() <= 0:
        raise RuntimeError("meno di 21 candele giornaliere")
    escursioni = np.maximum(h[1:], c[:-1]) - np.minimum(l[1:], c[:-1])
    return {"solito": round(float(escursioni[-14:].mean() / c[-1] * 100), 2), "volume": round(float(v[-20:].mean())),
            "scambi": round(float((c * v)[-20:].mean())), "mese": round(float(c[-1] / c[-21] - 1) * 100, 1)}


def valuta(m, lato, chi):
    """La valutazione di un crollo (LONG) o di una salita (SHORT): ("normale" o "anomalo", i perché). chi: abitudini(). Un movimento è normale
    se il titolo di solito oscilla almeno di OSCILLA_MIN % al giorno, il movimento di adesso è al massimo SPROPORZIONE volte tanto, non ha
    aperto già oltre SALTO % e non ha già scambiato VOLUMI volte una giornata intera; una salita, anche se nell'ultimo mese non era già salito di CORSA %."""
    perche = []
    if lato == "SHORT" and chi["mese"] >= CORSA:
        perche.append(f"nell'ultimo mese era già salito del {NT.num(chi['mese'], 0)}%, e chi corre così spesso continua")
    if chi["solito"] < OSCILLA_MIN or abs(m["var"]) > SPROPORZIONE * chi["solito"]:
        perche.append(f"di solito si muove solo del {NT.num(chi['solito'], 1)}% al giorno")
    if -VERSO[lato] * m["apertura"] >= SALTO:
        perche.append(f"ha aperto già a {NT.pct(m['apertura'], 1)}: di solito c'è una notizia")
    if m["volume"] > VOLUMI * chi["volume"]:
        perche.append(f"ha già scambiato {NT.num(m['volume'] / chi['volume'], 1)} volte una giornata normale")
    return ("anomalo" if perche else "normale"), perche


def _del_livello(tabella, livello):
    """La riga di una tabella {livello: …} per un livello: la sua o, se non c'è, quella del livello prima."""
    return tabella[max(x for x in tabella if x <= livello)]


def giudizio(classe, livello, lato):
    """"guarda" (crollo normale, a un livello che dal 2024 in media ha reso), "presto" (crollo normale, a un livello che no), "rischio" (salita
    normale: in media ha perso), "lascia" (movimento anomalo), "" senza valutazione."""
    if classe != "normale":
        return "lascia" if classe else ""
    return "rischio" if lato == "SHORT" else "guarda" if _del_livello(PROVE[lato][classe], livello)[3] > 0 else "presto"


def strada(lato, livello, ore):
    """Da lì a sera, nei casi normali: (% a favore, % contro) che il titolo ha raggiunto una volta su due. ore: quante ne mancano alla chiusura."""
    return next((su, giu) for da, su, giu in _del_livello(STRADA[lato], livello) if ore >= da)


def finestra(ora):
    """La seduta di New York se adesso gli avvisi possono partire, altrimenti None. Serve aperta anche Scalable Capital."""
    s = CE.mercati_aperti(ora).get("US")
    return s if s and ora < s[1] - dt.timedelta(minutes=FINE_MIN) else None


def nuovi_livelli(misure, avvisati, lato):
    """I titoli arrivati oggi a un livello più lontano dell'ultimo avvisato, e ancora lì vicino: [(ticker, livello, misura)]."""
    out = []
    for t, m in misure.items():
        livelli = [x for x in m["tocchi"][lato] if (t in TITOLI or x >= PRIMO[lato]) and -VERSO[lato] * m["var"] >= RIENTRATO * x]
        if livelli and max(livelli) > (avvisati.get(t) or {}).get("livello", 0):
            out.append((t, max(livelli), m))
    return out


# ---------------------------------------------------------------- un giro

def leggi(fonte, ora, seduta, log=print):
    """Le misure di adesso, {ticker: misura}, e i nomi, {ticker: nome}: TITOLI e gli altri titoli USA più mossi di oggi. Un titolo senza dati
    sicuri si salta; se non arriva niente per nessuno è un errore."""
    nomi = dict(TITOLI)
    try:
        altri = [(s, x) for s, x in fonte.mossi(ora).items() if max(-x["minimo"], x["massimo"]) >= ELENCO_MIN and x["scambi"] >= 0.8 * SCAMBI_MIN["normale"]]
        nomi.update({s: x["nome"] for s, x in sorted(altri, key=lambda e: -e[1]["scambi"])[:ELENCO_MAX] if s not in nomi})
    except Exception as e:
        log(f"elenco dei titoli più mossi non disponibile ({type(e).__name__}: {str(e)[:100]}): guardo solo gli otto di sempre")
    dati = MD.in_parallelo(lambda s: fonte.barre5(s, ora), list(nomi))
    if not dati:
        raise RuntimeError(f"barre a 5 minuti non disponibili per nessuno dei {len(nomi)} titoli")
    misure = {t: misura(*dati[t], ora, seduta, not fonte.storico) if t in dati else None for t in nomi}
    if mancano := [t for t in TITOLI if not misure[t]]:
        log("crolli e salite, senza dati sicuri di oggi: " + ", ".join(mancano))
    return {t: m for t, m in misure.items() if m}, nomi


def completa(nuovi, lato, chi, nomi, fonte, ora):
    """Le schede dei livelli nuovi, dalla più importante: prima i movimenti normali, con TITOLI davanti agli altri, poi gli anomali. Aggiunge a
    `chi` le abitudini lette adesso. Un titolo di TITOLI senza candele giornaliere resta, senza valutazione; gli altri senza candele, o poco scambiati, no."""
    chi.update(MD.in_parallelo(lambda s: abitudini(*fonte.giornaliere(s), ora.date()), [t for t, _, _ in nuovi if t not in chi]))
    schede = []
    for t, liv, m in nuovi:
        c = chi.get(t)
        classe, perche = valuta(m, lato, c) if c else (None, [])
        if t in TITOLI or c and c["scambi"] >= SCAMBI_MIN[classe]:
            schede.append({"ticker": t, "nome": nomi[t], "livello": liv, "classe": classe, "giudizio": giudizio(classe, liv, lato), "perche": perche,
                           "misura": m, "solito": c["solito"] if c else None, "scambi": c["scambi"] if c else 0})
    posto = {"guarda": 0, "rischio": 0, "presto": 1, "": 1, "lascia": 2}
    return sorted(schede, key=lambda s: (posto[s["giudizio"]], s["ticker"] not in TITOLI, VERSO[lato] * s["misura"]["var"] if s["ticker"] in TITOLI else -s["scambi"]))


def ultima_notizia(fonte, ticker, nome, ora):
    """L'ultima notizia delle ultime 24 ore su un titolo: {"fonte", "ts", "titolo"}, o None."""
    n = fonte.notizie(ticker, nome, ora, 24) or {}
    return dict(max(n["titoli"], key=lambda x: x["ts"]), fonte=n["fonte"]) if n.get("titoli") else None


def giro(ora, storico=False, fonte=None, log=print):
    """Un controllo, prima di ogni scansione. Ritorna 0 se riuscito, anche quando non c'è niente da scrivere."""
    seduta = finestra(ora)
    if not seduta or CE.memoria()["paused"]:
        return 0
    stato = NT.carica_stato(ora.date())
    m = stato["crolli"]
    chi = m.setdefault("titoli", {})          # le abitudini dei titoli già valutati oggi
    try:
        fonte = fonte or (MD.FonteStorica(ora.date(), log) if storico else MD.FonteViva(log))
        misure, nomi = leggi(fonte, ora, seduta, log)
        for lato in VERSO:
            avvisati = m.setdefault("avvisati", {}).setdefault(lato, {})          # {ticker: {"livello", "classe"}}
            prima = lambda s: (avvisati.get(s["ticker"]) or {}).get("classe")          # noqa: E731, B023
            schede = [s for s in completa(nuovi_livelli(misure, avvisati, lato), lato, chi, nomi, fonte, ora)
                      if s["ticker"] in TITOLI or s["giudizio"] != "lascia" or prima(s) != "anomalo"]          # gli altri titoli anomali si dicono una volta sola
            riposa = ora.timestamp() - m.setdefault("ultimo", {}).get(lato, 0) < RIPOSO_MIN * 60
            # fanno partire un messaggio TITOLI, sempre, e dopo il riposo anche gli altri, se il movimento è normale o lo era nell'ultimo avviso
            parte = any(s["ticker"] in TITOLI or not riposa and (s["giudizio"] != "lascia" or prima(s) == "normale") for s in schede)
            if schede:
                log(f"{'crolli' if lato == 'LONG' else 'salite'} a un livello nuovo{'' if parte else ', senza messaggio'}: "
                    + ", ".join(f"{s['ticker']} {NT.pct(s['misura']['var'], 1)} ({s['classe'] or 'non valutato'})" for s in schede))
            if not parte:
                continue
            notizie = MD.in_parallelo(lambda s: ultima_notizia(fonte, *s, ora), [(s["ticker"], s["nome"]) for s in schede[:IN_DETTAGLIO]])
            cambio, pesi = NT.cambio_del_momento(stato, fonte.cambio, ora, log), SE.carica_pesi()
            testo = NT.testo_crolli(ora, lato, schede, seduta[1], cambio, SE.scudo_liquidita(ora.date(), "US", None, pesi),
                                    {s: n for (s, _), n in notizie.items()}, pesi["parametri"]["commissione_eur"])
            if NT.invia(testo, log=log):                                             # se non parte si riprova al giro dopo
                m["ultimo"][lato] = int(ora.timestamp())
                avvisati.update({s["ticker"]: {"livello": s["livello"], "classe": s["classe"]} for s in schede})
                stato["invii"] += [{"ora": f"{ora:%H:%M}", "ts": int(ora.timestamp()), "tipo": "crollo" if lato == "LONG" else "salita", "ticker": s["ticker"],
                                    "lato": lato, "livello": s["livello"], "classe": s["classe"], "ieri": round(s["misura"]["ieri"], 5)} for s in schede]
        m["errori_consecutivi"] = 0
        return 0
    except Exception as e:
        log(traceback.format_exc())
        NT.errore_scansione(stato, f"{type(e).__name__}: {e}", ora, log, m, "letture di fila di crolli e salite non riuscite")
        return 1
    finally:
        NT.salva_stato(stato)


# ---------------------------------------------------------------- la sera: com'è finito ogni avviso

def esito(B, a, seduta):
    """Com'è finito un avviso (una riga di stato["invii"]) con un certificato 5x comprato all'inizio della prima barra dopo il messaggio: (% netta
    all'orario del promemoria, % netta nel punto migliore fino a lì), tolto lo spread, commissioni escluse. None se mancano le barre."""
    import numpy as np
    v, da = VERSO[a["lato"]], lambda k: (B[k] / a["ieri"] - 1) * 100          # % da ieri
    apre, contro, favore = da("o"), *((da("l"), da("h")) if v > 0 else (da("h"), da("l")))
    fine = (seduta[1] - dt.timedelta(minutes=NT.PROMEMORIA_MIN["US"])).timestamp()
    inizio, i, j, chiude = (int(x) for x in np.searchsorted(B["t"], [seduta[0].timestamp(), a["ts"], fine, seduta[1].timestamp()]))
    if not i < j < chiude:
        return None
    peggio = lambda *x: v * min(v * y for y in x)          # noqa: E731
    corso = peggio(apre[i], *contro[inizio:i])             # il punto peggiore di oggi, un momento dopo l'altro: decide gli adeguamenti
    comprato = valore(5, apre[i], corso, a["lato"])
    meglio = 0.0
    for k in range(i, j):
        meglio = max(meglio, valore(5, favore[k], corso, a["lato"]))
        corso = peggio(corso, contro[k])
    finale = valore(5, apre[j], peggio(corso, apre[j]), a["lato"])
    netta = lambda x: float((x / comprato * (1 - COSTO_PCT / 100) - 1) * 100)          # noqa: E731
    return netta(finale), netta(max(meglio, finale))


def verifica(stato, memoria, ora, fonte, log=print):
    """L'esito degli avvisi di oggi, per il report serale: [(avviso, % netta all'orario del promemoria, % netta nel punto migliore)]. Aggiunge a
    memoria["crolli"] le righe di oggi [data, lato, classe, quanti, in guadagno, somma % netta, somma % nel punto migliore]."""
    seduta = CE.seduta(ora.date(), "US")
    avvisi = [x for x in stato["invii"] if x.get("tipo") in ("crollo", "salita") and x.get("ieri")]
    if not avvisi or not seduta or ora < seduta[1]:
        return []
    dati = MD.in_parallelo(lambda s: fonte.barre5(s, ora), sorted({x["ticker"] for x in avvisi}))
    esiti = [(a, *e) for a in avvisi if a["ticker"] in dati and (e := esito(dati[a["ticker"]][0], a, seduta))]
    esiti.sort(key=lambda e: e[0]["ticker"] not in TITOLI)          # prima gli otto di sempre, poi gli altri, in ordine di ora
    gruppi = {}
    for a, finale, meglio in esiti:
        g = gruppi.setdefault((a["lato"], a["classe"] or "normale"), [0, 0, 0.0, 0.0])
        g[0], g[1], g[2], g[3] = g[0] + 1, g[1] + (finale > 0), g[2] + finale, g[3] + meglio
    oggi, da = ora.date().isoformat(), (ora.date() - dt.timedelta(days=GIORNI_CONTO)).isoformat()
    memoria["crolli"] = [x for x in memoria["crolli"] if da <= x[0] != oggi] + [[oggi, *k, n, su, round(f, 2), round(b, 2)] for k, (n, su, f, b) in sorted(gruppi.items())]
    log(f"avvisi su crolli e salite verificati: {len(esiti)} su {len(avvisi)}")
    return esiti


# ---------------------------------------------------------------- uso da terminale

def main(argv):
    ora, simulata = CE.ora_corrente()
    giorno = ora.date()
    if not CE.seduta(giorno, "US") or ora < CE.seduta(giorno, "US")[0]:                       # borsa chiusa: l'ultima seduta, per intero
        giorno = CE.seduta_precedente(giorno, "US")
        ora = CE.seduta(giorno, "US")[1]
    seduta, fonte, chi = CE.seduta(giorno, "US"), MD.FonteStorica(giorno) if simulata else MD.FonteViva(), {}
    misure, nomi = leggi(fonte, ora, seduta)
    print(f"New York, {CE.GIORNI[giorno.weekday()]} {giorno:%d/%m/%Y}, " + (f"alle {ora:%H:%M}" if ora < seduta[1] else "a fine seduta"))
    for t in sorted((t for t in misure if t in TITOLI), key=lambda t: misure[t]["var"]):
        m = misure[t]
        print(f"{t:4s} {TITOLI[t]:15s} {NT.prezzo(m['adesso']):>7s} $  {NT.pct(m['var']):>7s} da ieri  minimo {NT.pct(m['estremi']['LONG'])}, massimo {NT.pct(m['estremi']['SHORT'])}  "
              + " · ".join(f"−{x}% a {NT.prezzo(m['ieri'] * (1 - x / 100))} $" + (f", toccato alle {m['tocchi']['LONG'][x][0]:%H:%M}" if x in m["tocchi"]["LONG"] else "")
                           for x in LIVELLI["LONG"][:3]))
    for lato, titolo in (("LONG", "CROLLI"), ("SHORT", "SALITE")):
        schede = completa(nuovi_livelli(misure, {}, lato), lato, chi, nomi, fonte, ora)
        print(f"{titolo}, da valutare per la leva {lato}: " + ("" if schede else "nessuno"))
        for s in schede:
            m, (quando, _) = s["misura"], s["misura"]["tocchi"][lato][s["livello"]]
            print(f"  {s['ticker']:5s} {s['nome'][:28]:28s} {NT.prezzo(m['adesso']):>8s} $ {NT.pct(m['var'], 1):>7s}, {NT.pct(-VERSO[lato] * s['livello'], 0)} alle {quando:%H:%M}: "
                  + (f"{s['classe']}" + (f" ({'; '.join(s['perche'])})" if s["perche"] else "") if s["classe"] else "senza candele giornaliere"))
    return 0 if misure else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
