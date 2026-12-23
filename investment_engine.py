"""Motore degli investimenti di lungo termine: quando comprare e quando vendere. Acquisto diretto di azioni su Scalable
Capital, senza leva (1x), per settimane o mesi. Un controllo ogni ora, dalle 9:45 alle 21:45 di Roma, dal lunedì al venerdì.

TITOLI: i componenti di S&P 500, Nasdaq 100, DAX 40 ed Euro Stoxx 50 e le grandi società delle altre borse di Europa, Canada,
Giappone, Hong Kong e Australia (world_universe.json): circa 980. A ogni controllo si guardano tutti, a qualsiasi ora; un titolo
si compra o si vende solo quando la sua borsa ha un prezzo di oggi: Europa dalle 9:45, America dalle 16:45, Asia e Australia la
mattina, al prezzo di chiusura. Un titolo scelto a borsa chiusa resta in attesa, con il posto occupato.

COMPRA per uno di questi due motivi:
1. BALZO: nell'ultima seduta conclusa il titolo è salito, più della media della sua zona, di almeno 5 volte la sua oscillazione
   giornaliera tipica (60 sedute) con almeno 4 volte i volumi normali (20 sedute). Quasi sempre è una notizia importante:
   conti, accordi, previsioni alzate. Nelle settimane dopo, in media, questi titoli salgono un po' più degli altri. Si
   compra il giorno dopo e si vende dopo 20 sedute, senza stop né target: nella prova storica uno stop stretto peggiora il
   risultato;
2. TENDENZA. Servono tutte queste condizioni:
   - prezzo > SMA 50 > SMA 200, sull'ultima chiusura e anche sul prezzo di adesso;
   - forza relativa: negli ultimi 3 mesi (63 sedute) il titolo è salito più dell'S&P 500;
   - RSI 14 tra 50 e 68;
   - ricavi e utili dell'ultimo trimestre (o dell'ultimo anno, se la società pubblica solo quello) in crescita sullo stesso
     periodo dell'anno prima, e utile positivo;
   - target price medio degli analisti sopra il prezzo, con almeno l'8% di margine: è la soglia a cui parte lo stop dinamico.
     Senza il target degli analisti non si compra;
   - l'indice della zona (ZONE: S&P 500 per gli Stati Uniti, Euro Stoxx 50 per l'euro e i paesi nordici, FTSE 100, SMI, S&P/TSX,
     Nikkei 225, Hang Seng, ASX 200) sopra la sua media a 200 sedute ("filtro_mercato" in REGOLE: False per toglierlo). Se
     nessuna zona lo è il bot lo scrive una volta su Telegram (ACQUISTI IN TENDENZA IN PAUSA).
Prima i balzi, dal più forte; poi la tendenza, dalla forza relativa più alta. Limiti: 5 investimenti attivi, al massimo 3 per
motivo (5 × 15% = 75% del conto: il resto serve per i segnali intraday), 2 acquisti al giorno e, tra i titoli in tendenza, 2 per
settore e uno per paese fuori dagli Stati Uniti. Mai due volte la stessa società.
  Prezzo di acquisto: quello del controllo, con un ordine limite non oltre l'1% in più. Per i titoli in un'altra valuta si salva
  anche il cambio di quel momento: il rendimento è sempre quello vero in euro, con i costi stimati di quel titolo (COSTI).
  Stop-Loss strutturale della tendenza: la SMA 50 del giorno dell'acquisto.
  Target stimato a 1-3 mesi: il movimento tipico (una deviazione standard) di 63 sedute, almeno l'8% e mai oltre il target
  medio degli analisti.

VENDI ORA, allo stesso controllo e prima di cercare nuovi acquisti, per ogni titolo di active_investments.json:
1. TAKE PROFIT: prezzo al target o sopra, oppure RSI 14 sopra 78, con il prezzo di adesso;
2. TRAILING STOP: dopo un guadagno di almeno l'8%, ultima chiusura sotto il massimo raggiunto di almeno il 4%;
3. STOP-LOSS STRUTTURALE: ultima chiusura giornaliera sotto la SMA 50 o sotto lo stop iniziale;
4. FINE DELLE 20 SEDUTE: solo per i balzi.
Gli stop guardano le chiusure e non i prezzi della giornata: nella prova con i prezzi di ogni ora vendere subito rendeva meno.
Il titolo venduto esce da active_investments.json e il risultato va in predictions_log.csv (motore «lungo termine»), dove
l'allenamento serale lo confronta con la previsione. Se un titolo fa uno split i prezzi salvati si adeguano da soli. Un
messaggio non partito si ripete al giro dopo; quelli partiti restano in sent_alerts_today.json, quindi niente doppioni.
Correzioni dell'allenamento ("appresi_lungo" in model_weights.json), solo per la tendenza: forza relativa minima e margine
dell'indice di zona sulla media.

Ogni acquisto e ogni vendita entrano nel conto di prova da €10.000 (paper_portfolio.py). La domenica nella finestra
17:55-18:20: saldo del conto, investimenti attivi con il rendimento in euro (cambio compreso) e titoli che oggi passerebbero
la selezione.

ATTENZIONE: la prova storica (PROVA, si rifà con --prova-storica) usa i titoli che OGGI sono grandi, cioè quelli andati
bene: i suoi rendimenti sono più alti del vero. Per questo accanto c'è il rendimento degli stessi titoli tenuti sempre.
Crescita dei conti e target degli analisti non hanno uno storico gratuito: nella prova non ci sono.

Uso:  python3 investment_engine.py                    controllo di adesso, a secco: stampa le vendite e gli acquisti
      python3 investment_engine.py --prova-storica    rifà la prova dal 2006 con queste stesse regole (circa un minuto)
"""
import collections
import datetime as dt
import json
import os
import sys
import time
import urllib.parse
from zoneinfo import ZoneInfo

import cloud_entrypoint as CE
import market_discovery as MD
import notifier as NT
import paper_portfolio as PP
import signal_engine as SE

UNIVERSO = ("sp500", "nasdaq100", "dax", "eurostoxx50")
MONDO = "world_universe.json"               # i titoli fuori da questi indici, con settore e ISIN: sta con il codice, non è memoria
RIF = "^GSPC"
REGOLE = {"rsi_min": 50.0, "rsi_max": 68.0, "forza_sedute": 63, "rsi_estremo": 78.0, "trailing_da_pct": 8.0,
          "trailing_pct": 4.0, "target_min_pct": 8.0, "limite_pct": 1.0, "posizioni_max": 5, "per_tipo": 3, "per_settore": 2,
          "per_paese": 1, "acquisti_al_giorno": 2, "candidati_max": 60, "analisti_max": 20, "filtro_mercato": True,
          "balzo_sigma": 5.0, "balzo_volume": 4.0, "balzo_sedute": 20}
# Costi stimati di acquisto più vendita, in %: lo spread (0,60% nelle altre valute è una mia ipotesi prudente) e le tasse sull'acquisto
# di Francia, Italia e Spagna, dalle prime due lettere dell'ISIN.
COSTI = {"spread": 0.20, "spread_altre_valute": 0.60, "tasse": {"FR": 0.40, "IT": 0.20, "ES": 0.20}}
VALUTE = ("GBP", "CHF", "SEK", "DKK", "NOK", "CAD", "JPY", "HKD", "AUD")               # oltre a euro e dollari
TIPI_CONTI = ("TotalRevenue", "OperatingRevenue", "NetIncome")
# La prova storica dal 2006 con queste regole, in euro e con i costi (--prova-storica la rifà). dopo_tasse: con il 26% sui guadagni di
# ogni anno. anni: [anno, portafoglio %, S&P 500 in euro %].
PROVA = {"dal": "2006-01-01", "al": "2026-12-21", "titoli": 974, "rendimento_annuo_pct": 19.6, "perdita_massima_pct": -28.7,
         "stessi_titoli_annuo_pct": 14.0, "stessi_titoli_perdita_pct": -46.5, "indice_annuo_pct": 9.4, "indice_perdita_pct": -53.2,
         "dopo_tasse_annuo_pct": 15.3, "senza_filtro_perdita_pct": -47.4,
         "insieme": {"acquisti": 1399, "in_guadagno_pct": 53.9, "netto_medio_pct": 2.0, "errore_pct": 0.67, "sedute_medie": 16.6,
                     "peggiore_pct": -44.3},
         "tendenza": {"acquisti": 839, "in_guadagno_pct": 51.8, "netto_medio_pct": 1.94, "errore_pct": 0.9, "sedute_medie": 14.4,
                      "peggiore_pct": -44.3},
         "balzo": {"acquisti": 560, "in_guadagno_pct": 57.0, "netto_medio_pct": 2.1, "errore_pct": 0.97, "sedute_medie": 20.0,
                   "peggiore_pct": -43.3},
         "uscite": {"TAKE PROFIT": 129, "STOP-LOSS STRUTTURALE": 383, "FINE DELLE 20 SEDUTE": 560, "TRAILING STOP": 327},
         "anni": [[2006, 11.7, 1.9], [2007, 17.4, -6.4], [2008, -14.3, -35.8], [2009, 34.8, 20.5], [2010, 31.4, 21.5], [2011, 9.3, 2.7],
                  [2012, 18.1, 11.1], [2013, 68.1, 24.1], [2014, 9.6, 26.5], [2015, -2.6, 10.4], [2016, 13.4, 13.3], [2017, 39.6, 5.8],
                  [2018, 30.9, -2.1], [2019, 54.3, 31.6], [2020, 24.3, 5.9], [2021, -12.3, 37.8], [2022, -5.7, -14.4], [2023, 39.8, 19.7],
                  [2024, 25.9, 31.2], [2025, 9.8, 3.1], [2026, 44.2, 18.1]]}


# ---------------------------------------------------------------- le borse del mondo

Borsa = collections.namedtuple("Borsa", "paese calendario apre chiude indice")
# Dal suffisso del simbolo di Yahoo: paese, calendario di cloud_entrypoint.py ("US", "EU") o fuso orario con apertura e chiusura, e
# indice della zona, che fa da filtro per gli acquisti in tendenza.
BORSE = {"": Borsa("Stati Uniti", "US", None, None, "^GSPC"),
         **{k: Borsa(p, "EU", None, None, "^STOXX50E") for k, p in (
             ("DE", "Germania"), ("PA", "Francia"), ("AS", "Olanda"), ("MI", "Italia"), ("MC", "Spagna"), ("BR", "Belgio"),
             ("HE", "Finlandia"), ("IR", "Irlanda"), ("VI", "Austria"), ("LS", "Portogallo"))},
         "ST": Borsa("Svezia", "Europe/Stockholm", (9, 0), (17, 30), "^STOXX50E"),
         "CO": Borsa("Danimarca", "Europe/Copenhagen", (9, 0), (17, 0), "^STOXX50E"),
         "OL": Borsa("Norvegia", "Europe/Oslo", (9, 0), (16, 30), "^STOXX50E"),
         "L": Borsa("Regno Unito", "Europe/London", (8, 0), (16, 30), "^FTSE"),
         "SW": Borsa("Svizzera", "Europe/Zurich", (9, 0), (17, 30), "^SSMI"),
         "TO": Borsa("Canada", "America/Toronto", (9, 30), (16, 0), "^GSPTSE"),
         "T": Borsa("Giappone", "Asia/Tokyo", (9, 0), (15, 30), "^N225"),
         "HK": Borsa("Cina e Hong Kong", "Asia/Hong_Kong", (9, 30), (16, 10), "^HSI"),
         "AX": Borsa("Australia", "Australia/Sydney", (10, 0), (16, 12), "^AXJO")}
ZONE = {"^GSPC": "S&P 500", "^STOXX50E": "Euro Stoxx 50", "^FTSE": "FTSE 100", "^SSMI": "SMI", "^GSPTSE": "S&P/TSX", "^N225": "Nikkei 225",
        "^HSI": "Hang Seng", "^AXJO": "ASX 200"}


def borsa_di(sym):
    """La borsa di un titolo, o di un indice di ZONE; None se il bot non la conosce."""
    if sym.startswith("^"):
        return next((b for b in BORSE.values() if b.indice == sym), None)
    return BORSE.get(sym.rpartition(".")[2] if "." in sym else "")


def _fuso(b):
    return {"US": CE.NEW_YORK, "EU": CE.ROME}.get(b.calendario) or ZoneInfo(b.calendario)


def seduta_di(sym, giorno):
    """(apertura, chiusura) della borsa del titolo in un giorno locale; None nel fine settimana e nei festivi di New York e Xetra.
    I festivi delle altre borse si riconoscono dai dati: quel giorno il titolo non scambia."""
    b = borsa_di(sym)
    if b.calendario in ("US", "EU"):
        return CE.seduta(giorno, b.calendario)
    if giorno.weekday() >= 5:
        return None
    return tuple(dt.datetime.combine(giorno, dt.time(*x), _fuso(b)) for x in (b.apre, b.chiude))


def si_scambia(sym, ts, ora):
    """Si può operare adesso a un prezzo vero? Sì se la borsa del titolo è aperta da almeno 45 minuti e l'ultimo scambio (ts) è di
    oggi. Le borse di Asia e Australia chiudono prima o poco dopo l'apertura di Scalable: per loro vale il prezzo di chiusura di
    oggi, fino a 4 ore dopo."""
    fuso = _fuso(borsa_di(sym))
    oggi = ora.astimezone(fuso).date()
    s = seduta_di(sym, oggi)
    if not s or not ts or dt.datetime.fromtimestamp(ts, fuso).date() != oggi:
        return False
    if ora < s[1]:
        return ora >= s[0] + dt.timedelta(minutes=45)
    return s[1].astimezone(CE.ROME).hour < 11 and ora <= s[1] + dt.timedelta(hours=4)


def prossimo_controllo(sym, ora):
    """Il primo controllo da qui in poi in cui il titolo si potrà scambiare, se la sua borsa non è in festa."""
    q = ora.astimezone(CE.ROME).replace(minute=CE.CONTROLLO_DA.minute, second=0, microsecond=0)
    for _ in range(24 * 10):
        if q > ora and CE.controllo_dovuto(q, None) and si_scambia(sym, q.timestamp(), q):
            return q
        q += dt.timedelta(hours=1)
    return None


def fra_sedute(sym, giorno, n):
    """La data dell'n-esima seduta dopo `giorno`, come testo: indicativa per le borse di cui il bot non conosce i festivi."""
    while n:
        giorno += dt.timedelta(days=1)
        n -= int(seduta_di(sym, giorno) is not None)
    return giorno.isoformat()


def carica_mondo():
    """world_universe.json: {"titoli": {simbolo: [nome, "settore|industria", ISIN]}, "isin": {simbolo degli indici: ISIN}}."""
    with open(os.path.join(CE.HERE, MONDO), encoding="utf-8") as fh:
        return json.load(fh)


def isin_di(M, sym):
    return (M["titoli"].get(sym) or ("", "", ""))[2] or M["isin"].get(sym) or ""


def costo_pct(valuta, isin):
    """Quanto costano insieme l'acquisto e la vendita, in % (COSTI)."""
    return round((COSTI["spread"] if valuta in ("EUR", "USD") else COSTI["spread_altre_valute"]) + COSTI["tasse"].get((isin or "")[:2], 0.0), 2)


# ---------------------------------------------------------------- indicatori (le stesse funzioni dal vivo e nella prova storica)

def media_mobile(c, n):
    import numpy as np
    out = np.full(len(c), np.nan)
    if len(c) >= n:
        k = np.cumsum(np.r_[0.0, c])
        out[n - 1:] = (k[n:] - k[:-n]) / n
    return out


def rsi_serie(c, n=14):
    """RSI di Wilder a ogni chiusura."""
    import numpy as np
    out = np.full(len(c), np.nan)
    if len(c) <= n:
        return out
    d = np.diff(c)
    su, giu = np.maximum(d, 0.0), np.maximum(-d, 0.0)
    a, b = float(su[:n].mean()), float(giu[:n].mean())
    for i in range(n, len(c)):
        if i > n:
            a += (su[i - 1] - a) / n
            b += (giu[i - 1] - b) / n
        out[i] = 100.0 if b == 0 else 100 - 100 / (1 + a / b)
    return out


def indicatori(c, date, rif):
    """SMA 50, SMA 200, RSI 14, volatilità giornaliera a 63 sedute e forza relativa a 63 sedute (punti percentuali sull'S&P
    500) a ogni chiusura. date: ordinali; rif: (date, chiusure) dell'S&P 500."""
    import numpy as np
    n = REGOLE["forza_sedute"]
    lr = np.r_[0.0, np.diff(np.log(c))]
    m1, m2 = media_mobile(lr, n), media_mobile(lr ** 2, n)
    j = np.searchsorted(rif[0], date, side="right") - 1
    q = np.where(j >= 0, rif[1][np.maximum(j, 0)], np.nan)
    forza = np.full(len(c), np.nan)
    if len(c) > n:
        forza[n:] = ((c[n:] / c[:-n]) - (q[n:] / q[:-n])) * 100
    return {"c": c, "sma50": media_mobile(c, 50), "sma200": media_mobile(c, 200), "rsi": rsi_serie(c), "forza": forza,
            "vol": np.sqrt(np.maximum(m2 - m1 ** 2, 0.0))}


def acquisto_tecnico(x, forza_min=0.0):
    """TENDENZA. True dove valgono tendenza primaria, forza relativa e RSI (numeri o serie). forza_min: punti chiesti
    dall'allenamento."""
    return ((x["c"] > x["sma50"]) & (x["sma50"] > x["sma200"]) & (x["forza"] > forza_min) & (x["rsi"] >= REGOLE["rsi_min"])
            & (x["rsi"] <= REGOLE["rsi_max"]))


def rendimenti(c):
    """Il rendimento di ogni seduta; 0 alla prima e dove il salto supera il 60% (quasi sempre un errore dei dati)."""
    import numpy as np
    r = np.r_[0.0, c[1:] / c[:-1] - 1]
    return np.where(np.abs(r) > 0.6, 0.0, r)


def media_della_zona(serie):
    """(date, rendimento medio di quella seduta) dei titoli di una zona. serie: [(date, chiusure)]."""
    import numpy as np
    if not serie:
        return np.array([0]), np.array([0.0])
    date, pos = np.unique(np.concatenate([d[1:] for d, _ in serie]), return_inverse=True)
    r = np.concatenate([rendimenti(c)[1:] for _, c in serie])
    return date, np.bincount(pos, r) / np.bincount(pos)


def misure_balzo(d, c, v, media):
    """(sigma, volume) di ogni seduta: di quante oscillazioni giornaliere tipiche (deviazione standard delle 60 sedute prima) il titolo è
    salito più della media della sua zona, e di quante volte il volume ha superato la media delle 20 sedute prima."""
    import numpy as np
    r, m = rendimenti(c), media[1][np.minimum(np.searchsorted(media[0], d), len(media[0]) - 1)]
    m1, m2 = media_mobile(r, 60), media_mobile(r ** 2, 60)
    n, somma = (media_mobile(x, 20) for x in ((v > 0).astype(float), v))
    prima = lambda x: np.r_[np.nan, x[:-1]]          # noqa: E731
    with np.errstate(divide="ignore", invalid="ignore"):
        sigma = (r - m) / prima(np.sqrt(np.maximum(m2 - m1 ** 2, 0.0)))
        volume = v / prima(somma / n)
    return np.where(np.isfinite(sigma), sigma, 0.0), np.where(np.isfinite(volume), volume, 0.0)


def balzo(sigma, volume):
    """BALZO. True dove il titolo è salito di almeno 5 oscillazioni tipiche con almeno 4 volte i volumi normali."""
    return (sigma >= REGOLE["balzo_sigma"]) & (volume >= REGOLE["balzo_volume"])


def mercato(rif, margine_pct=0.0):
    """(si può comprare?, ultima chiusura dell'indice, livello da superare): la media a 200 sedute più il margine chiesto
    dall'allenamento; il filtro di mercato si toglie in REGOLE."""
    c, m = float(rif[1][-1]), float(media_mobile(rif[1], 200)[-1]) * (1 + margine_pct / 100)
    return c > m or not REGOLE["filtro_mercato"], c, m


def target_stimato(ingresso, vol, analisti=None):
    """Target a 1-3 mesi: una deviazione standard di 63 sedute, almeno l'8%, mai oltre il target medio degli analisti."""
    t = ingresso * (1 + max(REGOLE["target_min_pct"] / 100, vol * REGOLE["forza_sedute"] ** 0.5))
    return min(t, analisti) if analisti else t


def stop_dinamico(ingresso, massimo):
    """Il livello dello stop dinamico: il 4% sotto il massimo raggiunto, attivo dopo un guadagno dell'8%; prima None."""
    return massimo * (1 - REGOLE["trailing_pct"] / 100) if massimo >= ingresso * (1 + REGOLE["trailing_da_pct"] / 100) else None


def motivo_vendita(p, prezzo, chiusura, sma50, rsi):
    """TENDENZA: quale regola di vendita è scattata, (tipo, spiegazione) oppure None. p: ingresso, stop, target e massimo (prezzi del
    titolo). prezzo e rsi: di adesso; chiusura e sma50: dell'ultima seduta conclusa."""
    num, r = NT.num, REGOLE
    if prezzo >= p["target"]:
        return "TAKE PROFIT", "target raggiunto"
    if rsi > r["rsi_estremo"]:
        return "TAKE PROFIT", f"ipercomprato estremo: RSI 14 a {num(rsi, 1)}, sopra {num(r['rsi_estremo'], 0)}"
    if chiusura <= (stop_dinamico(p["ingresso"], p["massimo"]) or 0.0):
        return "TRAILING STOP", (f"protezione del guadagno: ultima chiusura del {num((1 - chiusura / p['massimo']) * 100, 1)}% sotto il "
                                 "massimo raggiunto")
    if chiusura < sma50:
        return "STOP-LOSS STRUTTURALE", "ultima chiusura giornaliera sotto la SMA 50"
    if chiusura < p["stop"]:
        return "STOP-LOSS STRUTTURALE", "ultima chiusura giornaliera sotto lo stop iniziale"
    return None


# ---------------------------------------------------------------- dati

def chiusure_precedenti(simboli):
    """La chiusura della seduta prima di quella in corso, da una richiesta leggera di Yahoo ogni 20 titoli."""
    def blocco(k):
        elenco = urllib.parse.quote(",".join(simboli[k:k + 20]))
        r = json.loads(MD.http(f"https://query1.finance.yahoo.com/v7/finance/spark?symbols={elenco}&range=1d&interval=1d"))
        return {x["symbol"]: x["response"][0]["meta"].get("chartPreviousClose") for x in r["spark"]["result"]}
    out = {}
    for r in MD.in_parallelo(blocco, range(0, len(simboli), 20)).values():
        out.update(r)
    return out


def chiusura_dalle_barre(sym, t):
    """L'ultimo scambio del giorno dell'istante t, dalle barre a 5 minuti; None se quel giorno il titolo non ha scambiato."""
    import numpy as np
    A, meta = MD.grafico(sym, "5d", "5m")
    giorno, *date = MD.date_di({"t": np.r_[t, A["t"]]}, meta)
    return next((float(c) for g, c in zip(reversed(date), A["c"][::-1]) if g == giorno), None)


def completa(dati, precedenti=chiusure_precedenti, barre=chiusura_dalle_barre, log=print, adesso=None):
    """La mattina Yahoo lascia vuota la candela di ieri di quasi tutti i titoli. Se da allora il titolo non ha scambiato, la chiusura è
    l'ultimo prezzo; altrimenti è la chiusura precedente (chiusure_precedenti). Per alcuni indici però quella è vecchia di giorni: se
    coincide con una delle ultime 5 chiusure, o se manca, vale l'ultimo scambio di quel giorno (chiusura_dalle_barre). Lo stesso se
    anche l'ultimo prezzo è più vecchio della candela vuota: la mattina succede all'S&P 500."""
    import numpy as np
    buchi, trovate, adesso = [], {}, adesso or time.time()
    for s, (A, meta) in dati.items():
        ts, vuote = int(meta.get("regularMarketTime") or 0), (meta.get("vuote") or [])[-3:]
        if not vuote:
            continue
        date = MD.date_di({"t": A["t"][-5:]}, meta)
        *giorni, di_adesso = MD.date_di({"t": np.array([t for t, _ in vuote] + [ts])}, meta)
        prima = max((g for g in date + giorni if g < di_adesso), default=None)
        buchi += [(s, t, v, g == di_adesso, g == prima) for (t, v), g in zip(vuote, giorni) if g not in date and (g <= di_adesso or t < adesso)]
    chiedere = sorted({s for s, _, _, _, ieri in buchi if ieri})
    chieste = precedenti(chiedere) if chiedere else {}
    for s, t, _, ultima, ieri in buchi:
        c = dati[s][0]["c"][:np.searchsorted(dati[s][0]["t"], t)][-5:]
        p = float((dati[s][1].get("regularMarketPrice") if ultima else chieste.get(s) if ieri else 0) or 0)
        if p > 0 and (ultima or not np.isclose(c, p, rtol=1e-5, atol=0).any()):
            trovate[s, t] = p
    trovate.update(MD.in_parallelo(lambda x: barre(*x), [x[:2] for x in buchi if x[:2] not in trovate]))
    fatti = 0
    for s, t, v, _, _ in buchi:
        (A, meta), p = dati[s], trovate.get((s, t))
        k = int(np.searchsorted(A["t"], t))
        if p and (not k or 0.4 < p / A["c"][k - 1] < 2.5):
            dati[s], fatti = ({x: np.insert(A[x], k, t if x == "t" else v if x == "v" else p) for x in A}, meta), fatti + 1
    if buchi:
        log(f"candele mancanti su Yahoo: {len(buchi)}, chiusura recuperata per {fatti}")
    return dati


def in_sterline(A, meta):
    """Londra quota in pence: qui diventano sterline, come su Scalable. meta["scala"]: per quanto si sono divisi i prezzi."""
    if meta.get("currency") != "GBp":
        return A, dict(meta, scala=1)
    return ({k: x / 100 if k in "ohlc" else x for k, x in A.items()},
            dict(meta, currency="GBP", scala=100, regularMarketPrice=float(meta.get("regularMarketPrice") or 0) / 100))


def quadro(A, meta, sym, ora):
    """Le chiusure giornaliere concluse all'ora `ora` e il prezzo di adesso: {"date" (ordinali), "c", "v", "prezzo", "ts", "viva"}; viva:
    il prezzo è di una seduta che non è ancora tra le chiusure. None se lo storico non basta (200 sedute) o se il prezzo non è
    credibile. La candela di oggi conta come conclusa solo a borsa chiusa da almeno 20 minuti (i dati arrivano con 15 minuti di
    ritardo). Una chiusura fuori dal minimo e dal massimo del giorno è un errore di Yahoo: si riporta dentro. Un prezzo più vecchio
    dell'ultima chiusura non vale: resta la chiusura, con "ts" a None, e il titolo non si scambia finché non arriva un prezzo nuovo."""
    import numpy as np
    b = borsa_di(sym)
    if b is None or not len(A["t"]):
        return None
    oggi = ora.astimezone(_fuso(b)).date()
    s = seduta_di(sym, oggi)
    finita = s is None or ora >= s[1] + dt.timedelta(minutes=20)
    date = np.array([g.toordinal() for g in MD.date_di(A, meta)])
    k = (date <= oggi.toordinal() if finita else date < oggi.toordinal()) & np.r_[np.diff(date) > 0, True]
    date, c, v = date[k], np.clip(A["c"], A["l"], A["h"])[k], A["v"][k]
    if len(c) < 201:
        return None
    ts, prezzo = int(meta.get("regularMarketTime") or 0), float(meta.get("regularMarketPrice") or 0)
    giorno = dt.datetime.fromtimestamp(ts, _fuso(b)).date().toordinal()
    if not ts or ts > ora.timestamp() + 3600 or prezzo <= 0 or giorno < date[-1]:      # ora simulata nel passato o prezzo vecchio: vale l'ultima chiusura
        prezzo, ts = float(c[-1]), None
    if not 0.65 < prezzo / c[-1] < 1.55:
        return None
    return {"date": date, "c": c, "v": v, "prezzo": prezzo, "ts": ts, "viva": bool(ts) and giorno > date[-1]}


def misure(q, rif):
    """(indicatori dell'ultima chiusura conclusa, indicatori con il prezzo di adesso) da quadro(). Se dopo l'ultima chiusura il titolo
    non ha scambiato, i due momenti coincidono."""
    import numpy as np
    I = indicatori(q["c"], q["date"], rif)
    ultima = {k: float(v[-1]) for k, v in I.items()}
    if not q["viva"]:
        return ultima, ultima
    J = indicatori(np.r_[q["c"], q["prezzo"]], np.r_[q["date"], q["date"][-1] + 1], rif)
    return ultima, {k: float(v[-1]) for k, v in J.items()}


def _su_un_anno(dati, giorni_max):
    """(crescita % sullo stesso periodo di un anno prima, data del periodo, valore) dall'ultimo dato, o None se manca o se
    è più vecchio di `giorni_max` giorni."""
    ultima = max(dati, default=None) if dati else None
    if not ultima or (dt.date.today() - dt.date.fromisoformat(ultima)).days > giorni_max:
        return None
    for g, x in dati.items():
        if x and abs((dt.date.fromisoformat(ultima) - dt.date.fromisoformat(g)).days - 365) <= 20:
            return (dati[ultima] - x) / abs(x) * 100, ultima, dati[ultima]
    return None


def crescita(sym):
    """Crescita di ricavi e utile netto sullo stesso periodo dell'anno prima, dai bilanci su Yahoo: {"ricavi", "utili" (%),
    "utile" (ultimo valore), "periodo", "tipo" ("trimestre" o "anno")}, o None se mancano i dati."""
    tipi = ",".join(p + t for p in ("quarterly", "annual") for t in TIPI_CONTI)
    ora = int(time.time())
    url = (f"https://query1.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/{urllib.parse.quote(sym)}"
           f"?symbol={urllib.parse.quote(sym)}&type={tipi}&period1={ora - 86400 * 1000}&period2={ora}")
    d = {}
    for x in json.loads(MD.http(url))["timeseries"]["result"]:
        tipo = x["meta"]["type"][0]
        d[tipo] = {p["asOfDate"]: float(p["reportedValue"]["raw"]) for p in x.get(tipo) or [] if p}
    for prefisso, tipo, giorni in (("quarterly", "trimestre", 200), ("annual", "anno", 550)):
        ricavi = (_su_un_anno(d.get(prefisso + "TotalRevenue"), giorni)
                  or _su_un_anno(d.get(prefisso + "OperatingRevenue"), giorni))
        utili = _su_un_anno(d.get(prefisso + "NetIncome"), giorni)
        if ricavi and utili:
            return {"ricavi": ricavi[0], "utili": utili[0], "utile": utili[2], "periodo": utili[1], "tipo": tipo}
    return None


def analisti(sym):
    """Target price medio degli analisti: {"target", "numero", "fonte"}, o None. Prima Yahoo (con yfinance), poi per i titoli
    americani il sito del Nasdaq."""
    try:
        import yfinance as yf
        info = yf.Ticker(sym).info or {}
        if float(info.get("targetMeanPrice") or 0) > 0:
            return {"target": float(info["targetMeanPrice"]), "numero": int(info.get("numberOfAnalystOpinions") or 0) or None,
                    "fonte": "Yahoo"}
    except Exception:
        pass
    if MD.mercato_di(sym) == "US":
        try:
            r = json.loads(MD.http(f"https://api.nasdaq.com/api/analyst/{urllib.parse.quote(sym.replace('-', '.'))}/targetprice",
                                   timeout=8, tentativi=1))
            x = ((r.get("data") or {}).get("consensusOverview") or {})
            if float(x.get("priceTarget") or 0) > 0:
                n = sum(int(x.get(k) or 0) for k in ("buy", "hold", "sell"))
                return {"target": float(x["priceTarget"]), "numero": n or None, "fonte": "Nasdaq"}
        except Exception:
            pass
    return None


class Fonte:
    """I dati di adesso; i test ne usano una finta con gli stessi metodi. Conti e target degli analisti si chiedono una volta al giorno
    per titolo: quelli già letti restano in daily_universe_cache.json fino a sera."""

    def __init__(self, log=print):
        self.log, self.U, self.oggi = log, None, None

    def universo(self, ora):
        self.U, self.oggi = MD.carica_universo(), ora.date().isoformat()
        if (self.U.get("componenti") or {}).get("data") != self.oggi:
            MD.aggiorna_componenti(self.U, ora.date(), self.log)
            MD.salva_universo(self.U)
        return self.U

    def mondo(self):
        return carica_mondo()

    def giornaliere(self, simboli):
        dati = completa(MD.in_parallelo(lambda s: MD.grafico(s, "2y", "1d"), simboli), log=self.log)
        return {s: in_sterline(*x) for s, x in dati.items()}

    def _di_oggi(self, voce):
        if (self.U.get("lungo") or {}).get("data") != self.oggi:
            self.U["lungo"] = {"data": self.oggi, "conti": {}, "analisti": {}}
        return self.U["lungo"][voce]

    def crescita(self, simboli):
        noti = self._di_oggi("conti")
        noti.update(MD.in_parallelo(crescita, [s for s in simboli if s not in noti]))
        return noti

    def analisti(self, sym):
        noti = self._di_oggi("analisti")
        x = noti.get(sym) or analisti(sym)
        if x:
            noti[sym] = x
        return x

    def settori(self, U, simboli):
        MD.aggiorna_settori(self.U, simboli, self.log)
        U["settori"].update(self.U.get("settori") or {})

    def fine(self):
        """Salva quello che si è letto oggi: conti, target degli analisti, settori."""
        MD.salva_universo(self.U)

    def cambio(self, ora):
        return MD.cambio_eurusd_vivo(self.log)

    def cambi(self, valute):
        return cambi_vivi(valute)


def cambi_vivi(valute):
    """{valuta: {"valore": quante ne vale un euro, "ts"}} per le valute diverse dal dollaro. Solo libreria standard."""
    return {v: {"valore": x["valore"], "ts": x["ts"]} for v, x in MD.in_parallelo(lambda v: MD.prezzo_vivo(f"EUR{v}=X"), list(valute)).items()}


# ---------------------------------------------------------------- portafoglio (active_investments.json)

def carica():
    S = CE.leggi_json(CE.INVESTIMENTI)
    S = S if isinstance(S, dict) else {}
    for k, v in (("ultimo_controllo", None), ("ultimo_riepilogo", None), ("in_pausa_dal", None), ("cambio", None), ("zone", {}),
                 ("in_attesa", []), ("venduti", []), ("attivi", [])):
        S.setdefault(k, v)
    return S


def salva(S):
    CE.scrivi_json(CE.INVESTIMENTI, S)


def in_euro(prezzo, valuta, cambio):
    """Il prezzo in euro al cambio dato; None se quel cambio non c'è."""
    x = NT.tasso(valuta, cambio)
    return prezzo / x if x else None


def _arrotonda(x, d=4):
    return None if x is None else round(float(x), d)


def _tipo(p):
    return p.get("tipo") or "tendenza"


def aggiorna_cambi(S, leggi, altri, ora, log=print):
    """I cambi di adesso, salvati in S["cambio"]: {"valore", "ts", "fonte"} per EUR/USD e "altri" per le altre valute. leggi(ora) e
    altri: le fonti; dove non rispondono vale l'ultimo salvato, al massimo di 4 giorni fa."""
    vecchi = (S.get("cambio") or {}).get("altri") or {}
    recenti = {v: x for v, x in vecchi.items() if 0 <= ora.timestamp() - x["ts"] <= NT.CAMBIO_RISERVA_ORE * 3600}
    S["cambio"] = dict(NT.cambio_del_momento(S, leggi, ora, log) or {}, altri={**recenti, **altri})
    return S["cambio"]


def adegua_split(p, q, log=print):
    """Se il titolo ha fatto uno split, Yahoo riscrive tutte le chiusure passate: il rapporto tra la chiusura di riferimento
    salvata all'acquisto e quella di adesso dice di quanto adeguare i prezzi salvati."""
    k = [i for i, g in enumerate(q["date"]) if g == dt.date.fromisoformat(p["data_rif"]).toordinal()]
    if not k:
        return
    rapporto = float(q["c"][k[0]]) / p["chiusura_rif"]
    if abs(rapporto - 1) > 0.02:
        log(f"{p['ticker']}: split o raggruppamento, prezzi salvati moltiplicati per {rapporto:.5f}")
        for chiave in ("chiusura_rif", "prezzo_ingresso", "prezzo_ingresso_eur", "stop", "stop_eur", "target", "target_eur",
                       "massimo", "target_analisti"):
            if p.get(chiave):
                p[chiave] = _arrotonda(p[chiave] * rapporto)


def chiusure_dopo(p, q):
    """Le chiusure arrivate dopo l'acquisto: quelle dopo la chiusura di riferimento, l'ultima conclusa quando si è comprato."""
    return [float(x) for x in q["c"][q["date"] > dt.date.fromisoformat(p["data_rif"]).toordinal()]]


def aggiorna_posizione(p, q, cambio, ora):
    """Porta la posizione al prezzo di adesso: massimo raggiunto dalle chiusure, ultimo prezzo e rendimento netto in euro, costi
    compresi."""
    massimo = max([p["massimo"], *chiusure_dopo(p, q)])
    if massimo > p["massimo"]:
        p.update(massimo=_arrotonda(massimo), massimo_il=ora.date().isoformat())
    p["stop_dinamico"] = _arrotonda(stop_dinamico(p["prezzo_ingresso"], p["massimo"])) if _tipo(p) == "tendenza" else None
    p["sedute"] = len(chiusure_dopo(p, q))
    _valorizza(p, q["prezzo"], cambio, ora)


def _valorizza(p, prezzo, cambio, ora):
    """Il rendimento della posizione a questo prezzo e a questo cambio: nella valuta del titolo e in euro, costi compresi."""
    eur, costo = in_euro(prezzo, p["valuta"], cambio), p.get("costo_pct", COSTI["spread"])
    p.update(ultimo_prezzo=_arrotonda(prezzo), ultimo_prezzo_eur=_arrotonda(eur), ultimo_il=f"{ora:%Y-%m-%dT%H:%M}",
             cambio_ultimo=_arrotonda(NT.tasso(p["valuta"], cambio)) if p["valuta"] != "EUR" else None)
    p["rend_pct"] = _arrotonda((prezzo / p["prezzo_ingresso"] - 1) * 100 - costo, 3)
    p["rend_eur_pct"] = None if eur is None else _arrotonda((eur / p["prezzo_ingresso_eur"] - 1) * 100 - costo, 3)
    p["risultato_eur"] = None if eur is None else _arrotonda(p["importo_eur"] * p["rend_eur_pct"] / 100 - (p.get("commissioni_eur") or 0), 2)


def prezzi_di_adesso(S, ora, log=print):
    """Porta gli investimenti attivi al prezzo e al cambio di adesso, per rispondere a /stato; ritorna il cambio. Solo libreria
    standard. Dove Yahoo non risponde (o il prezzo salta come dopo uno split) resta il valore dell'ultimo controllo."""
    altre = {p["valuta"] for p in S["attivi"]} - {"EUR", "USD"}
    cambio = aggiorna_cambi(S, lambda _: MD.cambio_eurusd_vivo(), cambi_vivi(altre) if altre else {}, ora, log)
    prezzi = MD.in_parallelo(MD.prezzo_vivo, [p["ticker"] for p in S["attivi"]])
    for p in S["attivi"]:
        x = prezzi.get(p["ticker"])
        adesso = x["valore"] / p.get("scala", 1) if x else 0
        if NT.tasso(p["valuta"], cambio) and 0.65 < adesso / (p.get("ultimo_prezzo") or p["prezzo_ingresso"]) < 1.55:
            _valorizza(p, adesso, cambio, ora)
    return cambio


def riga_registro(p, tipo, spiegazione, q, ora):
    """La riga di predictions_log.csv di un investimento venduto."""
    dopo, ing, m = chiusure_dopo(p, q) + [q["prezzo"]], p["prezzo_ingresso"], p.get("mercato")
    r = dict.fromkeys(SE.COLONNE, "")
    r.update(data=p["data_ingresso"], ora=p["ora_ingresso"], origine="dal vivo", motore="lungo termine", ticker=p["ticker"],
             nome=p["nome"], mercato=m, valuta=p["valuta"], gruppo=p["settore"], lato="LONG", classe="COMPRA",
             inviato="sì", motivo=spiegazione, regola="BALZO" if _tipo(p) == "balzo" else "TREND E FORZA", rsi_ieri=p["rsi"],
             forza_relativa=p["forza"], prezzo=ing, limite=p["limite"], stop=p["stop"], target=p["target"], leva=1,
             quota_pct=p["quota_pct"], esito=tipo,
             ora_ingresso=p["ora_ingresso"], prezzo_ingresso=ing, data_uscita=f"{ora:%Y-%m-%d}", ora_uscita=f"{ora:%H:%M}",
             prezzo_uscita=p["ultimo_prezzo"], rend_pct=_arrotonda((p["ultimo_prezzo"] / ing - 1) * 100, 3),
             netto_pct=p["rend_pct"], netto_leva_pct=p["rend_eur_pct"], netto_eur=p["risultato_eur"],
             cambio_ingresso=p["cambio_ingresso"], cambio_uscita=p["cambio_ultimo"],
             mae_pct=_arrotonda(max(0.0, (1 - min(dopo) / ing) * 100), 3),
             mfe_pct=_arrotonda(max(0.0, (max(dopo) / ing - 1) * 100), 3), margine_sp200=p.get("margine_sp200"),
             verificato_il=f"{ora:%Y-%m-%d}")
    return {k: "" if v is None else v for k, v in r.items()}


# ---------------------------------------------------------------- ricerca degli acquisti

def titoli_del_mondo(U, M):
    """Tutti i titoli che il motore può comprare: gli indici di oggi e l'elenco mondiale."""
    comp = (U.get("componenti") or {}).get("indici") or {}
    return [s for s in dict.fromkeys([x for k in UNIVERSO for x in comp.get(k) or []] + list(M["titoli"])) if borsa_di(s)]


def candidati(U, M, dati, indici, ora, forza_min=0.0, margine_pct=0.0):
    """I titoli che con i dati di adesso passano l'esame tecnico: (balzi dell'ultima seduta conclusa, dal più forte; titoli in tendenza
    nelle zone sopra la media a 200 sedute, dalla forza relativa più alta)."""
    Q, per_zona = {}, collections.defaultdict(list)
    for s in titoli_del_mondo(U, M):
        q = quadro(*dati[s], s, ora) if s in dati else None
        if q and (dati[s][1].get("currency") or "").upper() in ("EUR", "USD") + VALUTE and ora.date().toordinal() - q["date"][-1] <= 5:
            Q[s] = q
            per_zona[borsa_di(s).indice].append(s)
    aperte = {z for z in per_zona if z in indici and mercato(indici[z], margine_pct)[0]}
    salti, tendenza = [], []
    for z, simboli in per_zona.items():
        media, ultimo_giorno = media_della_zona([(Q[s]["date"], Q[s]["c"]) for s in simboli]), max(Q[s]["date"][-1] for s in simboli)
        for s in simboli:
            q, meta = Q[s], dati[s][1]
            x = {"ticker": s, "nome": meta.get("longName") or meta.get("shortName") or (M["titoli"].get(s) or [""])[0] or MD.nome_di(U, s),
                 "isin": isin_di(M, s), "paese": borsa_di(s).paese, "borsa": meta.get("fullExchangeName") or "",
                 "mercato": MD.mercato_di(s) or borsa_di(s).paese, "valuta": meta["currency"].upper(), "scala": meta.get("scala", 1), "q": q,
                 "margine": (mercato(indici[z])[1] / mercato(indici[z])[2] - 1) * 100 if z in indici else None}
            sigma, volume = misure_balzo(q["date"][-90:], q["c"][-90:], q["v"][-90:], media)
            if q["date"][-1] == ultimo_giorno and balzo(sigma[-1], volume[-1]):
                salti.append(dict(x, tipo="balzo", m=misure(q, indici[RIF])[1], balzo={
                    "giorno": dt.date.fromordinal(int(q["date"][-1])).isoformat(), "pct": _arrotonda(rendimenti(q["c"][-2:])[-1] * 100, 2),
                    "sigma": _arrotonda(sigma[-1], 1), "volume": _arrotonda(volume[-1], 1)}))
            if z in aperte:
                ultima, adesso = misure(q, indici[RIF])
                if acquisto_tecnico(ultima, forza_min) and acquisto_tecnico(adesso, forza_min):
                    tendenza.append(dict(x, tipo="tendenza", m=adesso))
    return sorted(salti, key=lambda x: -x["balzo"]["sigma"]), sorted(tendenza, key=lambda x: -x["m"]["forza"])


def _chi(p):
    """Come riconoscere la stessa società in due quotazioni (ASML, Alphabet, Ferrovial): simbolo, nome e ISIN."""
    return {p[k].lower() for k in ("ticker", "nome", "isin") if p.get(k)}


def scegli(fonte, U, salti, tendenza, attivi, venduti, quanti, log=print):
    """Al massimo `quanti` titoli da comprare: prima i balzi, poi la tendenza più forte tra chi ha i conti in crescita e il target degli
    analisti. Ritorna (scelti, titoli rimasti fuori solo perché manca il target degli analisti)."""
    presi, senza, chiesti, nomi = [], [], 0, set().union(*map(_chi, list(attivi) + list(venduti)))
    del_tipo = lambda t: [p for p in list(attivi) + presi if _tipo(p) == t]          # noqa: E731

    def posto(tipo):
        return len(presi) < quanti and len(del_tipo(tipo)) < REGOLE["per_tipo"]
    fonte.settori(U, [x["ticker"] for x in salti])
    for x in salti:
        if posto("balzo") and not _chi(x) & nomi:
            presi.append(dict(x, settore=MD.gruppo_settore(U, x["ticker"])))
            nomi |= _chi(x)
    if not tendenza or not posto("tendenza"):
        return presi, senza
    tendenza = tendenza[:REGOLE["candidati_max"]]
    conti, ok = fonte.crescita([x["ticker"] for x in tendenza]), []
    for x in tendenza:
        g = conti.get(x["ticker"])
        if g and g["ricavi"] > 0 and g["utili"] > 0 and g["utile"] > 0:
            ok.append(dict(x, conti=g))
    log(f"candidati con la tendenza giusta: {len(tendenza)}; con ricavi e utili in crescita: {len(ok)}")
    fonte.settori(U, [x["ticker"] for x in ok])
    for x in ok:
        if not posto("tendenza") or chiesti >= REGOLE["analisti_max"] or len(senza) == chiesti == 8:       # 8 di fila senza: fonte ferma
            break
        settore, altri = MD.gruppo_settore(U, x["ticker"]), del_tipo("tendenza")
        if (_chi(x) & nomi or sum(1 for p in altri if p["settore"] == settore) >= REGOLE["per_settore"]
                or x["paese"] != BORSE[""].paese and sum(1 for p in altri if p.get("paese") == x["paese"]) >= REGOLE["per_paese"]):
            continue
        chiesti += 1
        a, prezzo = fonte.analisti(x["ticker"]), x["q"]["prezzo"]
        if a and x["scala"] > 1 and 0.3 < a["target"] / x["scala"] / prezzo < 3:           # Londra: il target può essere in pence
            a = dict(a, target=a["target"] / x["scala"])
        if not a or not 0.3 < a["target"] / prezzo < 3:           # mancante, o in un'altra valuta o prima di uno split
            senza.append(x["ticker"])
            continue
        if a["target"] < prezzo * (1 + REGOLE["target_min_pct"] / 100):
            continue
        presi.append(dict(x, settore=settore, analisti=a, target=target_stimato(prezzo, x["m"]["vol"], a["target"])))
        nomi |= _chi(x)
    if senza:
        log("target degli analisti non disponibile, quindi niente acquisto: " + ", ".join(senza))
    return presi, senza


def apri(x, cambio, ora, W):
    """La posizione da salvare in active_investments.json per un titolo scelto (importo_eur, la cifra del conto di prova, si
    calcola all'invio). Un balzo non ha stop né target: si vende dopo 20 sedute."""
    prezzo, m, trend = x["q"]["prezzo"], x["m"], x["tipo"] == "tendenza"
    eur = lambda v: _arrotonda(in_euro(v, x["valuta"], cambio)) if v else None          # noqa: E731
    stop, target, uscita = (m["sma50"], x["target"], None) if trend else (None, None, fra_sedute(x["ticker"], ora.date(), REGOLE["balzo_sedute"]))
    return {"ticker": x["ticker"], "tipo": x["tipo"], "nome": x["nome"], "isin": x["isin"], "paese": x["paese"], "mercato": x["mercato"],
            "borsa": x["borsa"], "valuta": x["valuta"], "scala": x["scala"], "settore": x["settore"], "data_ingresso": ora.date().isoformat(),
            "ora_ingresso": f"{ora:%H:%M}", "prezzo_ingresso": _arrotonda(prezzo), "prezzo_ingresso_eur": eur(prezzo),
            "cambio_ingresso": _arrotonda(NT.tasso(x["valuta"], cambio)) if x["valuta"] != "EUR" else None,
            "limite": _arrotonda(prezzo * (1 + REGOLE["limite_pct"] / 100)), "costo_pct": costo_pct(x["valuta"], x["isin"]),
            "commissioni_eur": NT.commissioni(W), "stop": _arrotonda(stop), "stop_eur": eur(stop), "target": _arrotonda(target), "target_eur": eur(target),
            "massimo": _arrotonda(prezzo), "massimo_il": ora.date().isoformat(), "quota_pct": W["dimensionamento"]["azione_pct"],
            "importo_eur": 0.0, "margine_sp200": _arrotonda(x["margine"], 2), "sma50": _arrotonda(m["sma50"]),
            "sma200": _arrotonda(m["sma200"]), "rsi": _arrotonda(m["rsi"], 1), "forza": _arrotonda(m["forza"], 1),
            "conti": x.get("conti"), "target_analisti": x["analisti"]["target"] if trend else None, "analisti": x.get("analisti"),
            "balzo": x.get("balzo"), "uscita": uscita, "chiusura_rif": _arrotonda(x["q"]["c"][-1]),
            "data_rif": dt.date.fromordinal(int(x["q"]["date"][-1])).isoformat()}


def cerca_acquisti(fonte, S, W, ora, dati, indici, quanti, log=print):
    """I titoli che adesso passano tutta la selezione, su tutte le borse: (posizioni pronte, in ordine di preferenza; titoli rimasti
    fuori solo perché manca il target degli analisti). Ogni posizione ha "adesso": il titolo si può comprare subito?"""
    U, M, appresi = fonte.universo(ora), fonte.mondo(), W["appresi_lungo"]
    U = dict(U, settori={**{s: x[1] for s, x in M["titoli"].items()}, **(U.get("settori") or {})})
    mancano = [s for s in titoli_del_mondo(U, M) if s not in dati]
    nuovi = fonte.giornaliere(mancano)
    if len(nuovi) < len(mancano) / 2:                             # Yahoo non risponde: si riprova al giro dopo
        raise RuntimeError(f"storie giornaliere disponibili solo per {len(nuovi)} titoli su {len(mancano)}")
    dati = {**dati, **nuovi}
    salti, tendenza = candidati(U, M, dati, indici, ora, appresi["forza_min"], appresi["margine_mercato_pct"])
    log(f"titoli controllati: {sum(1 for s in dati if s not in ZONE)}; balzi dell'ultima seduta: {', '.join(x['ticker'] for x in salti) or 'nessuno'}; in tendenza: {len(tendenza)}")
    con_cambio = lambda k: [x for x in k if NT.tasso(x["valuta"], S["cambio"])]          # noqa: E731
    scelti, senza = scegli(fonte, U, con_cambio(salti), con_cambio(tendenza), S["attivi"], S["venduti"], quanti, log)
    fonte.fine()
    return [dict(apri(x, S["cambio"], ora, W), adesso=si_scambia(x["ticker"], x["q"]["ts"], ora)) for x in scelti], senza


# ---------------------------------------------------------------- controllo di ogni ora e riepilogo della domenica

def _scarica(fonte, S, ora, log):
    """(serie giornaliere degli indici e dei titoli attivi, {indice: (date, chiusure)}); aggiorna i cambi in S."""
    dati = fonte.giornaliere(list(dict.fromkeys([*ZONE, *(p["ticker"] for p in S["attivi"])])))
    indici = {k: (q["date"], q["c"]) for k in ZONE if k in dati and (q := quadro(*dati[k], k, ora))}
    if RIF not in indici:
        raise RuntimeError("storico dell'S&P 500 non disponibile")
    mancano = [p["ticker"] for p in S["attivi"] if p["ticker"] not in dati] + [k for k in ZONE if k not in indici]
    if mancano:
        log("dati giornalieri non disponibili: " + ", ".join(mancano))
    aggiorna_cambi(S, fonte.cambio, fonte.cambi(VALUTE), ora, log)
    return dati, indici


def _aggiorna_zone(S, indici, margine, ora):
    """Lo stato del filtro di mercato di ogni zona, per /stato e per il riepilogo: sopra o sotto la media, di quanto e da quando."""
    prima, S["zone"] = S["zone"], {}
    for k, rif in indici.items():
        si, c, livello = mercato(rif, margine)
        vecchia = prima.get(k) or {}
        S["zone"][k] = {"nome": ZONE[k], "compra": si, "scarto_pct": _arrotonda((c / livello - 1) * 100, 2), "margine_pct": margine,
                        "dal": vecchia["dal"] if vecchia.get("compra") is si else ora.date().isoformat()}


def _vendi(S, P, dati, indici, ora, log):
    """Controlla ogni investimento attivo e manda i VENDI ORA. Una vendita scattata a borsa chiusa parte al primo controllo in cui il
    titolo si scambia. Ritorna True se è tutto a posto."""
    ok = True
    for p in list(S["attivi"]):
        q = quadro(*dati[p["ticker"]], p["ticker"], ora) if p["ticker"] in dati else None
        if q is None:
            log(f"{p['ticker']}: prezzi mancanti o non credibili, resta com'è e si riprova al prossimo controllo")
            continue
        adegua_split(p, q, log)
        aggiorna_posizione(p, q, S["cambio"], ora)
        ultima, adesso = misure(q, indici[RIF])
        p.update(sma50=_arrotonda(ultima["sma50"]), rsi=_arrotonda(adesso["rsi"], 1))
        if _tipo(p) == "balzo":
            finita = p["sedute"] >= REGOLE["balzo_sedute"]
            motivo = ("FINE DELLE 20 SEDUTE", "la regola dei balzi tiene il titolo 20 sedute e poi vende, in guadagno o in perdita") if finita else None
        else:
            motivo = motivo_vendita(dict(p, ingresso=p["prezzo_ingresso"]), q["prezzo"], ultima["c"], ultima["sma50"], adesso["rsi"])
        si = si_scambia(p["ticker"], q["ts"], ora)
        log(f"{p['ticker']}: {NT.importo(q['prezzo'], p['valuta'], S['cambio'])}, {NT.pct(p['rend_eur_pct'])} in euro · "
            + (": ".join(motivo) + ("" if si else " (aspetto che la borsa riapra)") if motivo else "si tiene"))
        if not motivo or not si:
            continue
        if NT.invia_una_volta(NT.testo_vendi(p, *motivo, ora, S["cambio"]), ora, "VENDI ORA", p["ticker"], log):
            S["attivi"].remove(p)
            S["venduti"].append({**{k: p.get(k) for k in ("ticker", "nome", "isin", "settore", "data_ingresso")}, "il": ora.date().isoformat()})
            SE.aggiungi_al_registro([riga_registro(p, *motivo, q, ora)])
            PP.vendi(P, p, ora)
            salva(S)
            PP.salva(P)
        else:
            ok = False
    return ok


def _compra(fonte, S, P, dati, indici, ora, log):
    """Manda i COMPRA e salva le posizioni. Un titolo scelto la cui borsa è chiusa resta in attesa, con il posto occupato. Se nessuna
    zona è sopra la media lo scrive una volta sola: allora si comprano solo i balzi. Ritorna False se un messaggio non è partito."""
    W, oggi = SE.carica_pesi(), ora.date().isoformat()
    _aggiorna_zone(S, indici, W["appresi_lungo"]["margine_mercato_pct"], ora)
    if any(z["compra"] for z in S["zone"].values()):
        S["in_pausa_dal"] = None
    elif not S["in_pausa_dal"]:
        if not NT.invia(NT.testo_pausa(S["zone"], ora, PROVA), log=log):
            return False
        S["in_pausa_dal"] = oggi
    S["in_attesa"], ok = [], True
    di_oggi = sum(1 for p in S["attivi"] + S["venduti"] if p["data_ingresso"] == oggi)
    posti, ancora = REGOLE["posizioni_max"] - len(S["attivi"]), REGOLE["acquisti_al_giorno"] - di_oggi
    if min(posti, ancora) <= 0:
        log(f"{len(S['attivi'])} investimenti attivi su {REGOLE['posizioni_max']}, comprati oggi {di_oggi}: nessun nuovo acquisto")
        return True
    for p in cerca_acquisti(fonte, S, W, ora, dati, indici, min(posti, ancora), log)[0]:
        if not p.pop("adesso"):
            quando = prossimo_controllo(p["ticker"], ora)
            S["in_attesa"].append({**{k: p[k] for k in ("ticker", "nome", "paese", "tipo")}, "dalle": f"{quando:%Y-%m-%dT%H:%M}" if quando else None})
            log(f"{p['ticker']}: scelto, ma la sua borsa è chiusa; si ricontrolla {f'{quando:%d/%m alle %H:%M}' if quando else 'quando riapre'}")
            continue
        p["importo_eur"] = PP.importo(P, S["attivi"], p["quota_pct"])
        testo = NT.testo_compra(p, ora, S["cambio"], PROVA, W["dimensionamento"]["conto_esempio_eur"])
        if NT.invia_una_volta(testo, ora, "COMPRA", p["ticker"], log):
            PP.compra(P, p)
            S["attivi"].append(p)
            salva(S)
            PP.salva(P)
        else:
            ok = False
    return ok


def controllo(ora, fonte=None, log=print):
    """Il controllo di ogni ora: prima le vendite, poi gli acquisti. Ritorna 0 se è andato tutto a buon fine."""
    t0, fonte, banco = time.time(), fonte or Fonte(log), CE.scalable(ora.date())
    if not banco or not banco[0] <= ora < banco[1]:
        log("investimenti di lungo termine: Scalable Capital è chiusa, nessun controllo")
        return 0
    S, P, oggi = carica(), PP.carica(ora.date()), ora.date().isoformat()
    S["venduti"] = [x for x in S["venduti"] if x["il"] == oggi]
    log(f"== investimenti di lungo termine {ora:%d/%m/%Y %H:%M} · attivi {len(S['attivi'])}")
    dati, indici = _scarica(fonte, S, ora, log)
    PP.segna_riferimento(P, float(indici[RIF][1][-1]), S["cambio"])
    vendite_ok = _vendi(S, P, dati, indici, ora, log)
    acquisti_ok = _compra(fonte, S, P, dati, indici, ora, log)
    if vendite_ok and acquisti_ok:
        S["ultimo_controllo"] = CE.controllo_dovuto(ora, None) or S["ultimo_controllo"]
    salva(S)
    PP.salva(P)
    log(f"(controllo completato in {time.time() - t0:.1f} s; investimenti attivi: {len(S['attivi'])}; conto di prova "
        f"€{NT.num(PP.saldo(P, S['attivi']))})")
    return 0 if vendite_ok and acquisti_ok else 1


def riepilogo(ora, fonte=None, log=print):
    """Il riepilogo della domenica: saldo del conto di prova, investimenti attivi con il rendimento in euro e nuove
    opportunità."""
    fonte = fonte or Fonte(log)
    S, P, W = carica(), PP.carica(ora.date()), SE.carica_pesi()
    S["venduti"] = []
    dati, indici = _scarica(fonte, S, ora, log)
    for p in S["attivi"]:
        q = quadro(*dati[p["ticker"]], p["ticker"], ora) if p["ticker"] in dati else None
        if q is not None:
            adegua_split(p, q, log)
            aggiorna_posizione(p, q, S["cambio"], ora)
            p["sma50"] = _arrotonda(misure(q, indici[RIF])[0]["sma50"])
    sp = float(indici[RIF][1][-1])
    _aggiorna_zone(S, indici, W["appresi_lungo"]["margine_mercato_pct"], ora)
    PP.segna_riferimento(P, sp, S["cambio"])
    posti = min(3, REGOLE["posizioni_max"] - len(S["attivi"]))
    nuove, senza = cerca_acquisti(fonte, S, W, ora, dati, indici, posti, log) if posti > 0 else ([], [])
    prossimo = next(g for g in (ora.date() + dt.timedelta(days=i) for i in range(1, 15)) if CE.giorno_di_borsa(g))
    ok = NT.invia(NT.testo_riepilogo(S["attivi"], nuove, PP.riassunto(P, S["attivi"], ora.date(), sp, S["cambio"]), ora, S["cambio"],
                                     prossimo, REGOLE["posizioni_max"], S["zone"], senza, SE.date_in_scadenza(ora.date())), log=log)
    if ok:
        S["ultimo_riepilogo"] = ora.date().isoformat()
    salva(S)
    PP.salva(P)
    return 0 if ok else 1


# ---------------------------------------------------------------- prova storica (stesse funzioni del motore)

def _pulisci(d, c, *altre):
    """Toglie le date doppie e i giorni in cui il prezzo fa un salto oltre il 30% e il giorno dopo torna indietro: errori dei dati."""
    import numpy as np
    k = np.r_[np.diff(d) > 0, True]
    d, c, altre = d[k], c[k], [x[k] for x in altre]
    lr = np.diff(np.log(c))
    k = np.ones(len(c), bool)
    k[1:-1] = ~((np.abs(lr[:-1]) > 0.3) & (np.abs(lr[1:]) > 0.3) & (np.abs(lr[:-1] + lr[1:]) < 0.1))
    return (d[k], c[k], *(x[k] for x in altre))


def storie(simboli, dal=2005):
    """{simbolo: {"d" (date), "c", "o", "v", "valuta", "nome"}} dal gennaio dell'anno `dal`."""
    import numpy as np
    da = int(dt.datetime(dal, 1, 1, tzinfo=dt.timezone.utc).timestamp())

    def una(s):
        A, meta = in_sterline(*MD.grafico(s, (da, int(time.time())), "1d", timeout=40, tentativi=3))
        d, c, o, v = _pulisci(np.array([g.toordinal() for g in MD.date_di(A, meta)]), A["c"], A["o"], A["v"])
        return {"d": d, "c": c, "o": o, "v": v, "valuta": meta.get("currency") or "EUR", "nome": meta.get("longName") or meta.get("shortName") or s}
    return MD.in_parallelo(una, simboli, worker=12)


def prepara_prova(T, cambi):
    """Indicatori, segnali e prezzi in euro di ogni titolo, uguali per tutte le prove. T: storie() di indici e titoli, con "settore" e
    "costo" (in %) per i titoli; cambi: {valuta: (date, quante ne vale un euro)}."""
    import numpy as np
    noto = lambda x, d: x[1][np.maximum(np.searchsorted(x[0], d, side="right") - 1, 0)]          # noqa: E731  l'ultimo valore a ogni data
    indici = {k: (T[k]["d"], T[k]["c"]) for k in ZONE if k in T}
    G, X, per_zona = indici[RIF][0], {}, collections.defaultdict(list)
    somma, conta = np.zeros(len(G) + 1), np.zeros(len(G) + 1)
    for s, x in T.items():
        if s in ZONE or len(x["c"]) < 260 or np.abs(np.diff(np.log(x["c"]))).max() > 1.2:       # più di tre volte tanto in un giorno: errore
            continue
        e, b = 1.0 if x["valuta"] == "EUR" else noto(cambi[x["valuta"]], x["d"]), borsa_di(s)
        X[s] = dict(x, ce=x["c"] / e, oe=x["o"] / e, I=indicatori(x["c"], x["d"], indici[RIF]), zona=b.indice, paese=b.paese)
        per_zona[b.indice].append(s)
        quando = np.searchsorted(G, x["d"][1:])
        r = np.diff(X[s]["ce"]) / X[s]["ce"][:-1]
        k = np.abs(r) < 0.6
        somma, conta = somma + np.bincount(quando[k], r[k], len(G) + 1), conta + np.bincount(quando[k], minlength=len(G) + 1)
    for simboli in per_zona.values():
        media = media_della_zona([(X[s]["d"], X[s]["c"]) for s in simboli])
        for s in simboli:
            sigma, volume = misure_balzo(X[s]["d"], X[s]["c"], X[s]["v"], media)
            X[s].update(sigma=sigma, balzo=balzo(sigma, volume) & (np.arange(len(sigma)) >= 62))
    return {"G": G, "sp": indici[RIF][1] / noto(cambi["USD"], G), "X": X, "tutti": (somma / np.maximum(conta, 1))[:-1],
            "sopra": {z: noto((d, c / media_mobile(c, 200)), G) for z, (d, c) in indici.items()}}


def _riassumi(chiuse):
    """I numeri di un gruppo di operazioni chiuse: [(netto %, sedute)]."""
    import numpy as np
    if not chiuse:
        return {"acquisti": 0}
    r = np.array([x[0] for x in chiuse])
    return {"acquisti": len(r), "in_guadagno_pct": round(float((r > 0).mean() * 100), 1), "netto_medio_pct": round(float(r.mean()), 2),
            "errore_pct": round(float(1.96 * r.std() / len(r) ** 0.5), 2), "sedute_medie": round(float(np.mean([x[1] for x in chiuse])), 1),
            "peggiore_pct": round(float(r.min()), 1)}


def prova_storica(R, da, a, tasse=0.0, filtro=True, forza_min=0.0, margine_pct=0.0, tipi=("balzo", "tendenza")):
    """Il portafoglio in euro che il motore avrebbe tenuto tra le date `da` e `a`, con le stesse regole tecniche, di vendita e di
    portafoglio e con i costi di ogni titolo: si decide sulla chiusura; all'apertura dopo prima si vende e poi si compra, 15% del
    conto per titolo. Senza conti, analisti e dividendi. R: prepara_prova(). tasse: aliquota sui guadagni netti di ogni anno (0.26),
    con le perdite compensabili nei quattro anni dopo. filtro: la tendenza compra solo nelle zone sopra la media a 200 sedute. forza_min
    e margine_pct: le correzioni che l'allenamento può fare (SE.APPRESI_LUNGO). Ritorna i numeri della prova."""
    import numpy as np
    G, X, r, segnali = R["G"], R["X"], REGOLE, collections.defaultdict(list)
    for s, x in X.items():
        for tipo, si, forza in (("tendenza", acquisto_tecnico(x["I"], forza_min), x["I"]["forza"]), ("balzo", x["balzo"], x["sigma"])):
            for i in np.flatnonzero(si[:-1]) if tipo in tipi else ():
                segnali[int(x["d"][i])].append((tipo == "balzo", float(forza[i]), s, int(i)))
    i0, i1 = (max(1, int(k)) for k in np.searchsorted(G, (da.toordinal(), a.toordinal())))
    cassa, valore, pos, curva, chiuse, uscite = 1.0, 1.0, {}, [], {"balzo": [], "tendenza": []}, collections.Counter()
    anno, utile, perdite = None, 0.0, {}
    for t in range(i0, i1):
        g = int(G[t])
        if dt.date.fromordinal(g).year != anno:                   # anno nuovo: le tasse sui guadagni netti di quello finito
            for vecchio in sorted(perdite):
                usa = min(perdite[vecchio], max(utile, 0.0)) if anno and anno - vecchio <= 4 else 0.0
                perdite[vecchio], utile = perdite[vecchio] - usa, utile - usa
            cassa -= tasse * max(utile, 0.0)
            if utile < 0:
                perdite[anno] = -utile
            anno, utile = dt.date.fromordinal(g).year, 0.0
        # apertura: prima le vendite decise ieri sera, poi gli acquisti sui segnali arrivati dopo l'ultima apertura
        for s, p in list(pos.items()):
            x, j = X[s], p["esci"]
            if j is not None and int(x["d"][j]) <= g:
                incasso = p["investito"] * float(x["oe"][j]) / p["eur"] * (1 - x["costo"] / 200)
                cassa, utile = cassa + incasso, utile + incasso - p["quota"]
                chiuse[p["tipo"]].append(((float(x["oe"][j]) / p["eur"] - 1) * 100 - x["costo"], j - p["da"]))
                uscite[p["motivo"]] += 1
                del pos[s]
        fatti = 0
        for salto, forza, s, i in sorted((y for k in range(int(G[t - 1]), g) for y in segnali.get(k, ())), reverse=True):
            x, tipo = X[s], "balzo" if salto else "tendenza"
            altri = [X[k] for k, p in pos.items() if p["tipo"] == tipo]
            piena = 0.15 * valore
            quota = min(piena, cassa)
            if len(pos) >= r["posizioni_max"] or fatti >= r["acquisti_al_giorno"] or quota < piena / 2:
                break
            if len(altri) >= r["per_tipo"] or s in pos or any(X[k]["nome"] == x["nome"] for k in pos):
                continue
            if not salto and (filtro and not R["sopra"][x["zona"]][t - 1] > 1 + margine_pct / 100
                              or sum(1 for y in altri if y["settore"] == x["settore"]) >= r["per_settore"]
                              or x["paese"] != BORSE[""].paese and sum(1 for y in altri if y["paese"] == x["paese"]) >= r["per_paese"]):
                continue
            e, cassa, fatti, fine = float(x["o"][i + 1]), cassa - quota, fatti + 1, i + 1 + r["balzo_sedute"]
            pos[s] = {"tipo": tipo, "ingresso": e, "eur": float(x["oe"][i + 1]), "stop": float(x["I"]["sma50"][i]),
                      "target": target_stimato(e, float(x["I"]["vol"][i])), "massimo": e, "quota": quota, "investito": quota * (1 - x["costo"] / 200),
                      "i": i, "da": i + 1, "esci": fine if salto and fine < len(x["d"]) else None, "motivo": "FINE DELLE 20 SEDUTE"}
        # chiusura: il valore del conto e le vendite da fare domani
        valore = cassa
        for s, p in pos.items():
            x, I = X[s], X[s]["I"]
            fino = max(p["i"], int(np.searchsorted(x["d"], g, side="right")) - 1)
            for j in range(p["i"] + 1, fino + 1) if p["tipo"] == "tendenza" and p["esci"] is None else ():
                p["massimo"], c = max(p["massimo"], float(x["c"][j])), float(x["c"][j])
                m = motivo_vendita(p, c, c, I["sma50"][j], I["rsi"][j])
                if m and j + 1 < len(x["d"]):
                    p.update(esci=j + 1, motivo=m[0])
                    break
            p["i"] = fino
            valore += p["investito"] * float(x["ce"][max(fino, p["da"])]) / p["eur"]
        curva.append(valore)
    anni = (i1 - i0) / 252
    per_anno = lambda c: round(float((c[-1] ** (1 / anni) - 1) * 100), 1)          # noqa: E731
    calo = lambda c: round(float((c / np.maximum.accumulate(c) - 1).min()) * 100, 1)          # noqa: E731
    curva, tutti, indice = np.array(curva), np.cumprod(1 + R["tutti"][i0:i1]), R["sp"][i0:i1] / R["sp"][i0 - 1]
    quale = np.array([dt.date.fromordinal(int(g)).year for g in G[i0:i1]])
    ultimi = {y: int(np.flatnonzero(quale == y)[-1]) for y in np.unique(quale)}
    da_anno = lambda c, y: round(float((c[ultimi[y]] / (c[ultimi[y - 1]] if y - 1 in ultimi else 1.0) - 1) * 100), 1)          # noqa: E731
    return {"dal": da.isoformat(), "al": dt.date.fromordinal(int(G[i1 - 1])).isoformat(), "titoli": len(X), "rendimento_annuo_pct": per_anno(curva),
            "perdita_massima_pct": calo(curva), "stessi_titoli_annuo_pct": per_anno(tutti), "stessi_titoli_perdita_pct": calo(tutti),
            "indice_annuo_pct": per_anno(indice), "indice_perdita_pct": calo(indice), "insieme": _riassumi(chiuse["balzo"] + chiuse["tendenza"]),
            "tendenza": _riassumi(chiuse["tendenza"]), "balzo": _riassumi(chiuse["balzo"]), "uscite": dict(uscite),
            "anni": [[int(y), da_anno(curva, y), da_anno(indice, y)] for y in ultimi]}


def dati_prova(log=print):
    """Le storie dal 2005 di tutti i titoli, degli indici e dei cambi, pronte per prova_storica()."""
    U, M = MD.carica_universo(), carica_mondo()
    simboli, settori = titoli_del_mondo(U, M), {**{s: x[1] for s, x in M["titoli"].items()}, **(U.get("settori") or {})}
    T = storie([*ZONE, *simboli])
    for s, x in T.items():
        x.update(settore=(settori.get(s) or s).partition("|")[0], costo=costo_pct(x["valuta"], isin_di(M, s)))
    log(f"storie scaricate: {len(T)} su {len(simboli) + len(ZONE)}")
    return prepara_prova(T, {v: (x["d"], x["c"]) for v in ("USD",) + VALUTE for x in [storie([f"EUR{v}=X"])[f"EUR{v}=X"]]})


def rifai_prova(log=print):
    """Stampa PROVA rifatta da capo, poi le due metà, i due motivi di acquisto da soli e la prova senza filtro di mercato."""
    R, oggi = dati_prova(log), dt.date.today()
    x = prova_storica(R, dt.date(2006, 1, 1), oggi)
    x.update(dopo_tasse_annuo_pct=prova_storica(R, dt.date(2006, 1, 1), oggi, tasse=0.26)["rendimento_annuo_pct"],
             senza_filtro_perdita_pct=prova_storica(R, dt.date(2006, 1, 1), oggi, filtro=False)["perdita_massima_pct"])
    log("PROVA = " + json.dumps(x, ensure_ascii=False))
    for nome, k in (("tutto", {}), ("solo tendenza", {"tipi": ("tendenza",)}), ("solo balzi", {"tipi": ("balzo",)}), ("senza filtro di mercato", {"filtro": False})):
        for da, a in ((dt.date(2006, 1, 1), dt.date(2016, 1, 1)), (dt.date(2016, 1, 1), oggi), (dt.date(2006, 1, 1), oggi)):
            y = prova_storica(R, da, a, **k)
            log(f"{nome}, {da.year}-{a.year}: {y['rendimento_annuo_pct']:+.1f}% l'anno, perdita massima {y['perdita_massima_pct']:.1f}%, "
                f"S&P 500 in euro {y['indice_annuo_pct']:+.1f}% ({y['indice_perdita_pct']:.1f}%); {y['insieme']}")
    return 0


def main(argv):
    if "--prova-storica" in argv:
        return rifai_prova()
    os.environ["BOT_DRY"] = "1"
    return controllo(CE.ora_corrente()[0])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
