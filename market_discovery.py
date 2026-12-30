"""Scoperta dei titoli su tutto il mercato (pilastro 1). Nessuna lista personale: l'elenco si ricostruisce ogni giorno.

1. Universo (circa 700 titoli liquidi): componenti ufficiali di S&P 500, Nasdaq 100, DAX 40, Euro Stoxx 50 e FTSE MIB,
   scaricati una volta al giorno e salvati in daily_universe_cache.json; le altre grandi società della zona euro, come
   Kering o ASM (world_universe.json); e i titoli del giorno negli USA: i migliori
   (day_gainers), i peggiori (day_losers) e i più scambiati (most_actives) degli screener di Yahoo, presi con yfinance e,
   se non risponde, con una richiesta diretta. Se mancano anche quelli restano i componenti degli indici; se la fonte di
   un indice non risponde, o dà un elenco troppo diverso da quello di ieri, resta l'elenco salvato.
2. Filtro veloce dell'intero paniere, a ogni scansione, sulle barre a 5 minuti di oggi: yf.download(..., threads=24) a
   blocchi (threads=True userebbe 2 connessioni per processore: troppo lento per stare sotto i 10 secondi), con riserva
   automatica su richieste parallele dirette a Yahoo se yfinance è lento o incompleto. Restano i titoli con:
   - prezzo > 10 (dollari o euro);
   - alta liquidità: controvalore medio a 20 sedute ≥ 50 milioni di dollari (USA) o ≥ 20 milioni di euro (Europa);
   - volume relativo > 1,25: volume di oggi fino a questo momento diviso il volume medio a 20 sedute nella stessa
     frazione di seduta (profilo dei volumi a 5 minuti delle ultime 20 sedute). Oggi e media sono tutti e due somme di
     barre a 5 minuti: il volume giornaliero di Yahoo comprende le aste (in Europa oltre metà degli scambi), che a
     seduta aperta mancano ancora, e il confronto sarebbe falsato;
   - un movimento dall'apertura di almeno 0,25 ATR giornalieri.
3. I 18 migliori del momento: prima i titoli già vicini a una delle regole di ingresso di signal_engine.py, quando la sua
   fascia oraria è aperta o sta per aprirsi; gli altri posti metà al rialzo (LEVA LONG) e metà al ribasso (LEVA SHORT),
   ordinati per calore (volume relativo, al massimo 4, per movimento dall'apertura in ATR) e solo se il titolo va nello
   stesso verso anche rispetto alla chiusura di ieri. In più gli indici Nasdaq 100, S&P 500, DAX ed Euro Stoxx 50.
4. Contesto in un blocco solo (yf.download a 5 minuti): indici, ETF settoriali, volatilità ^VIX, rendimento del Treasury a
   10 anni ^TNX e cambio EURUSD=X.
5. Solo per i candidati: barre a 5 minuti degli ultimi 60 giorni (cache in cache_5m/, aggiornata a ogni giro) e prezzo dal
   vivo di Finnhub (FINNHUB_API_KEY; al massimo 55 chiamate al minuto, sotto il limite di 60 del piano gratuito). Per i
   titoli europei Finnhub gratuito risponde 0 o errore: vale il prezzo di Yahoo, in ritardo di circa 15 minuti, e l'avviso
   lo dice. Gli indici senza volumi su Yahoo usano quelli dell'ETF corrispondente (DAX: EXS1.DE).
6. Settore: ogni titolo ha il suo riferimento settoriale (tabella SETTORI: SMH semiconduttori, XLK tecnologia, XLF
   banche e finanza e gli altri ETF settoriali americani; in Europa gli indici settoriali STOXX). Il settore del titolo
   lo dice la ricerca di Yahoo, una volta sola: resta in daily_universe_cache.json.
7. Conti trimestrali dei prossimi giorni: calendario di Finnhub, una chiamata al giorno; per i titoli del giorno senza
   Finnhub la data che danno gli screener di Yahoo. Notizie delle ultime 12 ore: Finnhub per gli USA, ricerca di Yahoo per
   l'Europa e come riserva; si leggono solo per un segnale pronto a partire.
8. Volume complessivo di ogni mercato: controvalore scambiato oggi dai componenti degli indici diviso la media a 20
   sedute alla stessa ora. Sotto il 70% scatta lo scudo di liquidità di signal_engine.py.
9. Difetti dei dati di Yahoo a cui il bot rimedia da solo:
   - i prezzi europei arrivano con circa 15 minuti di ritardo: volumi e tempi si confrontano con l'ora dei dati;
   - la mattina la candela giornaliera di ieri è vuota per molti titoli europei: la chiusura ufficiale si prende da un
     altro campo di Yahoo (completa_chiusure). Un titolo senza chiusura di ieri non si usa;
   - durante la seduta l'ultima barra a 5 minuti può essere provvisoria e fuori griglia: si scarta.

Uso:  python3 market_discovery.py              universo, statistiche e selezione di adesso
      python3 market_discovery.py --aggiorna   rinfresca componenti, statistiche e profili dei volumi
"""
import csv
import datetime as dt
import io
import json
import logging
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from itertools import zip_longest
from zoneinfo import ZoneInfo

import cloud_entrypoint as CE

HERE = CE.HERE
C5 = os.environ.get("BOT_CACHE") or os.path.join(HERE, "cache_5m")     # BOT_CACHE: cartella di prova
UNIVERSO_FILE = "daily_universe_cache.json"
MONDO = "world_universe.json"     # le grandi società fuori dagli indici, con settore e ISIN: sta con il codice, non è memoria
UA = {"User-Agent": "Mozilla/5.0", "Accept": "*/*"}
THREADS = 24                      # richieste parallele a Yahoo
TIMEOUT = 10                      # secondi per richiesta
BLOCCO_YF = 160                   # titoli per chiamata a yf.download
BUDGET_YF = 8.0                   # secondi: oltre, i titoli rimasti passano alle richieste dirette
N_CALDI = 18
SCREENER_OGNI_MIN = 30
SCREENER_MAX = 240
GIORNI_5M = 92                    # giorni di calendario in cache: Yahoo dà circa 60 sedute di barre a 5 minuti
FONTI = {
    "sp500": ["https://raw.githubusercontent.com/yfiua/index-constituents/main/docs/constituents-sp500.csv",
              "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv"],
    "nasdaq100": ["https://raw.githubusercontent.com/yfiua/index-constituents/main/docs/constituents-nasdaq100.csv"],
    "dax": ["https://raw.githubusercontent.com/yfiua/index-constituents/main/docs/constituents-dax.csv"],
    "ftsemib": ["https://raw.githubusercontent.com/yfiua/index-constituents/main/docs/constituents-ftsemib.csv"],
}
WIKI_EUROSTOXX = "https://en.wikipedia.org/wiki/EURO_STOXX_50"
MINIMI_INDICE = {"sp500": 450, "nasdaq100": 90, "dax": 35, "ftsemib": 35, "eurostoxx50": 40}
INDICI = {"^NDX": ("Nasdaq 100", "US"), "^GSPC": ("S&P 500", "US"), "^GDAXI": ("DAX 40", "EU"),
          "^STOXX50E": ("Euro Stoxx 50", "EU")}
RIF_INDICE = {"^NDX": "^GSPC", "^GSPC": "^NDX", "^GDAXI": "^STOXX50E", "^STOXX50E": "^GDAXI"}
PROXY_VOLUME = {"^GDAXI": "EXS1.DE", "^STOXX50E": "EXW1.DE"}
VIX, TNX = "^VIX", "^TNX"
CAMBIO_EURUSD = "EURUSD=X"        # Yahoo: dollari per un euro
RIF_TASSI = {"SMH", "XLK", "XLC", "SX8P.Z"}      # settori tecnologici e di crescita: soffrono il rialzo dei tassi
PROFILO = {"US": ("SPY", "AAPL", "MSFT"), "EU": ("SAP.DE", "SIE.DE", "ALV.DE")}
SLOT = {"US": 78, "EU": 102}       # barre da 5 minuti in una seduta intera
RITARDO_STORICO = {"EU": 15}      # minuti di ritardo dei prezzi europei: le simulazioni li riproducono
# Riferimento settoriale di ogni titolo: (settore di Yahoo, parola nell'industria, riferimento); vale la prima riga che
# corrisponde. USA: gli ETF settoriali (SMH per i semiconduttori, XLK per la tecnologia, XLF per le banche...). Europa:
# gli indici settoriali STOXX, quelli replicati dagli ETF iShares (EXV1 banche, EXV3 tecnologia, EXH5 assicurazioni...):
# sono calcolati di continuo, mentre gli ETF su Xetra scambiano poco e il loro ultimo prezzo può essere vecchio di un'ora.
SETTORI = {
    "US": (("Technology", "semiconductor", "SMH"), ("Technology", "", "XLK"), ("Financial Services", "", "XLF"),
           ("Healthcare", "", "XLV"), ("Energy", "", "XLE"), ("Utilities", "", "XLU"), ("Industrials", "", "XLI"),
           ("Communication Services", "", "XLC"), ("Basic Materials", "", "XLB"), ("Consumer Cyclical", "packaging", "XLB"),
           ("Consumer Cyclical", "", "XLY"), ("Consumer Defensive", "", "XLP"), ("Real Estate", "", "XLRE")),
    "EU": (("Financial Services", "bank", "SX7P.Z"), ("Financial Services", "insurance", "SXIP.Z"),
           ("Financial Services", "", "SXFP.Z"), ("Technology", "", "SX8P.Z"), ("Healthcare", "", "SXDP.Z"),
           ("Energy", "", "SXEP.Z"), ("Utilities", "", "SX6P.Z"), ("Communication Services", "telecom", "SXKP.Z"),
           ("Communication Services", "", "SXMP.Z"), ("Industrials", "engineering", "SXOP.Z"),
           ("Industrials", "building", "SXOP.Z"), ("Industrials", "airlines", "SXTE.Z"), ("Industrials", "", "SXNP.Z"),
           ("Basic Materials", "chemical", "SX4P.Z"), ("Basic Materials", "agricultural", "SX4P.Z"),
           ("Basic Materials", "building", "SXOP.Z"), ("Basic Materials", "", "SXPP.Z"),
           ("Consumer Cyclical", "auto man", "SXAP.Z"), ("Consumer Cyclical", "auto parts", "SXAP.Z"),
           ("Consumer Cyclical", "retail", "SXRE.Z"), ("Consumer Cyclical", "stores", "SXRE.Z"),
           ("Consumer Cyclical", "travel", "SXTE.Z"), ("Consumer Cyclical", "lodging", "SXTE.Z"),
           ("Consumer Cyclical", "resort", "SXTE.Z"), ("Consumer Cyclical", "gambling", "SXTE.Z"),
           ("Consumer Cyclical", "leisure", "SXTE.Z"), ("Consumer Cyclical", "restaurant", "SXTE.Z"),
           ("Consumer Cyclical", "construction", "SXOP.Z"), ("Consumer Cyclical", "packaging", "SXNP.Z"),
           ("Consumer Cyclical", "", "SXQE.Z"), ("Consumer Defensive", "household", "SXQE.Z"),
           ("Consumer Defensive", "stores", "SXRE.Z"), ("Consumer Defensive", "distribution", "SXRE.Z"),
           ("Consumer Defensive", "", "SX3P.Z")),
}
NOMI_SETTORE = {"SMH": "semiconduttori", "XLK": "tecnologia", "XLF": "banche e finanza", "XLV": "salute", "XLE": "energia",
                "XLU": "servizi pubblici", "XLC": "comunicazioni", "XLI": "industria", "XLB": "materiali",
                "XLY": "consumi ciclici", "XLP": "consumi di base", "XLRE": "immobiliare",
                "SX7P.Z": "banche STOXX 600", "SXIP.Z": "assicurazioni STOXX 600", "SXFP.Z": "servizi finanziari STOXX 600",
                "SX8P.Z": "tecnologia STOXX 600", "SXDP.Z": "salute STOXX 600", "SXEP.Z": "energia STOXX 600",
                "SX6P.Z": "servizi pubblici STOXX 600", "SXKP.Z": "telecomunicazioni STOXX 600", "SXMP.Z": "media STOXX 600",
                "SXOP.Z": "costruzioni STOXX 600", "SXNP.Z": "industria STOXX 600", "SX4P.Z": "chimica STOXX 600",
                "SXPP.Z": "risorse di base STOXX 600", "SXAP.Z": "auto STOXX 600", "SX3P.Z": "alimentari STOXX 600",
                "SXRE.Z": "commercio Euro Stoxx", "SXTE.Z": "viaggi e tempo libero Euro Stoxx",
                "SXQE.Z": "beni personali e lusso Euro Stoxx"}
SUFFISSI_EU = (".DE", ".PA", ".AS", ".MI", ".MC", ".BR", ".HE", ".IR", ".LS", ".VI")
BORSE_EU = {"xetra": ".DE", "frankfurt": ".DE", "deutsche": ".DE", "paris": ".PA", "amsterdam": ".AS",
            "milan": ".MI", "italiana": ".MI", "milano": ".MI", "madrid": ".MC", "bme": ".MC", "spanish": ".MC",
            "brussels": ".BR", "helsinki": ".HE", "dublin": ".IR", "lisbon": ".LS"}
RE_TICKER_EU = re.compile(r"^[A-Z0-9][A-Z0-9\-]{0,9}\.(DE|PA|AS|MI|MC|BR|HE|IR|LS|VI)$")
FILTRI = {"prezzo_min": 10.0, "liquidita_min": {"US": 50e6, "EU": 20e6}, "rvol_min": 1.25, "movimento_min_atr": 0.25,
          "frazione_min": 0.03}

logging.getLogger("yfinance").setLevel(logging.CRITICAL)


# ---------------------------------------------------------------- simboli

def mercato_di(sym):
    if sym in INDICI:
        return INDICI[sym][1]
    if sym.endswith(SUFFISSI_EU):
        return "EU"
    if sym.startswith("^") or "=" in sym:
        return None
    return "US" if "." not in sym else None


def simbolo_yahoo(s):
    """Simbolo come lo vuole Yahoo: per le azioni USA il punto delle classi diventa trattino (BRK.B -> BRK-B)."""
    s = (s or "").strip().upper()
    if not s or s.endswith(SUFFISSI_EU) or s.startswith("^"):
        return s
    return s.replace(".", "-")


def tz_di(sym):
    return ZoneInfo("Europe/Berlin" if mercato_di(sym) == "EU" else "America/New_York")


# ---------------------------------------------------------------- rete

def http(url, timeout=TIMEOUT, tentativi=2, intestazioni=None):
    err = None
    for i in range(tentativi):
        try:
            req = urllib.request.Request(url, headers=dict(UA, **(intestazioni or {})))
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            err = e
            if e.code in (400, 401, 403, 404):
                break
        except Exception as e:
            err = e
        if i + 1 < tentativi:
            time.sleep(0.6 * (i + 1))
    raise RuntimeError(f"{url.split('?')[0][:90]}: {str(err)[:120]}")


def solo_diretto():
    """True se BOT_MOTORE=diretto: niente yfinance, solo richieste dirette a Yahoo."""
    return (os.environ.get("BOT_MOTORE") or "").strip().lower() == "diretto"


def in_griglia(A, passo=300):
    """Durante la seduta Yahoo aggiunge in coda una barra provvisoria con l'ora dell'ultimo scambio (per esempio
    09:03:55): qui entra nella sua barra da 5 minuti (09:00). Se restasse a parte, ogni scansione ne lascerebbe una in
    più nella cache e falserebbe EMA9 e ATR."""
    import numpy as np
    if not (A["t"] % passo).any():
        return A
    g = A["t"] - A["t"] % passo
    i = np.flatnonzero(np.r_[True, g[1:] != g[:-1]])
    return {"t": g[i], "o": A["o"][i], "h": np.maximum.reduceat(A["h"], i), "l": np.minimum.reduceat(A["l"], i),
            "c": A["c"][np.r_[i[1:], len(g)] - 1], "v": np.add.reduceat(A["v"], i)}


def _mediana(x):
    x, n = sorted(x), len(x)
    return (x[(n - 1) // 2] + x[n // 2]) / 2 if n else 0.0


def _ultima_seduta(t):
    """Posizione della prima barra dell'ultima seduta (fra una seduta e l'altra passano più di 4 ore)."""
    import numpy as np
    k = np.flatnonzero(np.diff(t) > 4 * 3600)
    return int(k[-1]) + 1 if len(k) else 0


def volumi_puliti(A, meta=None, stima=False):
    """In qualche barra a 5 minuti Yahoo scrive il volume di tutta la giornata fino a lì al posto di quello dei 5 minuti: il
    22/12/2026 alle 20:23 succedeva in 182 titoli USA su 516, SPY e QQQ compresi, e il volume di oggi usciva fino a 3,6 volte
    quello vero. Qui la barra sbagliata prende il volume delle vicine. Si riconosce così:
    - nella seduta in corso Yahoo dà anche il volume ufficiale (meta). Tolte le barre dopo, resta quello ufficiale a quell'ora:
      una barra che da sola lo riempie, quando anche quelle prima pesano, non può essere vera;
    - in ogni seduta: viene subito dopo una barra a zero e vale quasi quanto tutte quelle prima;
    - con stima=True, per l'ultima seduta senza volume ufficiale (yf.download non lo dà): dopo la prima mezz'ora, vale quasi
      quanto tutte quelle prima e più di 5 volte le vicine.
    Se la somma di oggi supera ancora il volume ufficiale, si riporta a quello. Se va tutto bene ritorna A stesso."""
    import numpy as np
    t, w = A["t"], A["v"].tolist()
    if not any(w):
        return A
    ufficiale, ora = (float((meta or {}).get(k) or 0) for k in ("regularMarketVolume", "regularMarketTime"))
    tagli = [0, *(np.flatnonzero(np.diff(t) > 4 * 3600) + 1).tolist(), len(t)]
    for a, b in zip(tagli, tagli[1:]):
        ultima = b == len(t) > a
        in_corso = ultima and ufficiale > 0 and 0 <= ora - t[a] < 14 * 3600
        a_occhio = ultima and stima
        if in_corso:
            resta = ufficiale
            for i in range(b - 1, a, -1):
                if resta > 0 and w[i] >= 0.75 * resta and (w[i] > 1.03 * resta or w[i] <= 2.5 * sum(w[a:i])):
                    w[i] = _mediana(w[max(a, i - 3):i] + w[i + 1:min(b, i + 4)])
                resta -= w[i]
        if a_occhio or 0 in w[a:b]:
            prima = w[a]
            for i in range(a + 1, b):
                m = _mediana(w[max(a, i - 6):i])
                if m > 0 and w[i] > 5 * m and w[i] >= 0.8 * (prima + m) and (
                        w[i - 1] == 0 or (a_occhio and i - a >= 6 and w[i] <= 2.5 * (prima + m))):
                    w[i] = m
                prima += w[i]
        if in_corso and sum(w[a:b]) > 1.03 * ufficiale:
            k = ufficiale / sum(w[a:b])
            w[a:b] = [x * k for x in w[a:b]]
    return A if w == A["v"].tolist() else dict(A, v=np.array(w))


def volume_dubbio(A):
    """True se nell'ultima seduta una barra vale quasi quanto tutte quelle prima: può essere l'errore di volumi_puliti o uno
    scambio vero, e per saperlo serve il volume ufficiale, che yf.download non dà."""
    v = A["v"][_ultima_seduta(A["t"]):]
    return bool(((v[2:] > 0) & (v[2:] >= 0.8 * v.cumsum()[1:-1])).any())


def aggiungi_mancanti(res, leggi, intervallo):
    """Nelle mezze sedute di New York (24/12/2026), chieste con range=, le barre dei titoli USA si fermano alla seduta prima, mentre il
    prezzo ufficiale va avanti: quelle che mancano si chiedono con le date esatte e si aggiungono in coda. Negli altri giorni la risposta
    resta com'è. leggi: la funzione che scarica un periodo."""
    ts, meta = res.get("timestamp") or [], res.get("meta") or {}
    ufficiale = int(meta.get("regularMarketTime") or 0)
    giorno = lambda t: dt.datetime.fromtimestamp(t, ZoneInfo(meta.get("exchangeTimezoneName") or "UTC")).date()
    if not ts or (giorno(ufficiale) <= giorno(ts[-1]) if intervallo == "1d" else ufficiale - ts[-1] < 4 * 3600):
        return res
    try:
        nuovo = leggi(f"period1={ts[-1] + 1}&period2={int(time.time()) + 60}")
        q, n, ultima = res["indicators"]["quote"][0], nuovo["indicators"]["quote"][0], ts[-1]
        for i, t in enumerate(nuovo.get("timestamp") or []):
            if t > ultima:
                for k in ("open", "high", "low", "close", "volume"):
                    q.setdefault(k, [None] * len(ts)).append(n[k][i])
                ts.append(t)
        meta.update({k: v for k, v in nuovo["meta"].items() if v and k in ("regularMarketPrice", "regularMarketTime", "regularMarketVolume")})
    except Exception:                                # niente barre nuove: restano quelle di prima
        pass
    return res


def grafico(sym, rng, intervallo, timeout=TIMEOUT, tentativi=2):
    """Candele di Yahoo (v8/finance/chart): ({t, o, h, l, c, v} come array numpy, meta). rng: il periodo ("1d", "6mo", "2y") o
    la coppia (da, a) in epoch. Un titolo che oggi non ha ancora scambiato dà zero barre, non un errore."""
    import numpy as np
    err = None
    periodo = f"range={rng}" if isinstance(rng, str) else f"period1={rng[0]}&period2={rng[1]}"
    for i, host in enumerate(("query1", "query2", "query1")[:max(1, tentativi)]):
        def leggi(quando):
            url = (f"https://{host}.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}"
                   f"?{quando}&interval={intervallo}&includePrePost=false")
            return json.loads(http(url, timeout=timeout, tentativi=1))["chart"]["result"][0]
        try:
            res = leggi(periodo)
            if isinstance(rng, str):
                res = aggiungi_mancanti(res, leggi, intervallo)
            ts = res.get("timestamp") or []
            q = res["indicators"]["quote"][0] if ts else {k: [] for k in ("open", "high", "low", "close")}
            vol = q.get("volume") or [None] * len(ts)
            keep = [k for k, (o, h, l, c) in enumerate(zip(q["open"], q["high"], q["low"], q["close"]))
                    if None not in (o, h, l, c) and min(o, h, l, c) > 0]
            A = {"t": np.array([ts[k] for k in keep], dtype=np.int64)}
            for n in ("open", "high", "low", "close"):
                A[n[0]] = np.array([q[n][k] for k in keep], dtype=float)
            A["v"] = np.array([vol[k] or 0 for k in keep], dtype=float)
            meta = res.get("meta") or {}
            if intervallo == "1d":                   # le candele senza prezzi: (epoch, volume), da investment_engine.completa()
                meta["vuote"] = [(ts[k], vol[k] or 0) for k in sorted(set(range(len(ts))) - set(keep))]
            return volumi_puliti(in_griglia(A), meta) if intervallo == "5m" else A, meta
        except Exception as e:
            err = e
            if "404" in str(e) or "400" in str(e):
                break
            time.sleep(0.4 * (i + 1))
    raise RuntimeError(f"{sym} {intervallo}: {str(err)[:140]}")


def in_parallelo(funzione, elementi, worker=THREADS):
    """Applica funzione a ogni elemento in parallelo; ritorna {elemento: risultato} solo per quelli riusciti."""
    def uno(x):
        try:
            return x, funzione(x)
        except Exception:
            return x, None
    with ThreadPoolExecutor(max_workers=max(1, min(worker, len(elementi) or 1))) as ex:
        return {x: r for x, r in ex.map(uno, elementi) if r is not None}


# ---------------------------------------------------------------- componenti degli indici

def leggi_csv_componenti(testo):
    """CSV con colonna Symbol (e Name o Security): [(simbolo Yahoo, nome)]."""
    out = []
    for r in csv.DictReader(io.StringIO(testo)):
        s = simbolo_yahoo(r.get("Symbol") or r.get("symbol") or "")
        if s:
            out.append((s, (r.get("Name") or r.get("Security") or r.get("name") or "").strip()))
    return out


def eurostoxx_da_html(html):
    """Simboli Yahoo dell'Euro Stoxx 50 dalle tabelle della pagina Wikipedia: colonna con i simboli già completi
    (ADS.DE) oppure colonna del simbolo più colonna della borsa principale (Xetra, Euronext Paris, ...)."""
    import pandas as pd
    try:
        tabelle = pd.read_html(io.StringIO(html))
    except Exception:
        return []
    for t in tabelle:
        if len(t) < 40 or len(t) > 70:
            continue
        cols = list(t.columns)
        for c in cols:
            v = [str(x).strip().upper() for x in t[c].dropna()]
            ok = [x for x in v if RE_TICKER_EU.match(x)]
            if len(ok) >= 40:
                return list(dict.fromkeys(ok))
        nomi = {c: str(c).lower() for c in cols}
        c_tic = next((c for c in cols if any(k in nomi[c] for k in ("ticker", "symbol", "simbolo"))), None)
        c_bor = next((c for c in cols if any(k in nomi[c] for k in ("listing", "exchange", "borsa", "market"))), None)
        if c_tic is None or c_bor is None:
            continue
        out = []
        for tic, bor in zip(t[c_tic], t[c_bor]):
            tic, bor = str(tic).strip().upper(), str(bor).lower()
            suf = next((s for k, s in BORSE_EU.items() if k in bor), None)
            if suf and re.match(r"^[A-Z0-9][A-Z0-9\-]{0,9}$", tic):
                out.append(tic + suf)
        if len(out) >= 40:
            return list(dict.fromkeys(out))
    return []


def screener_eurozona():
    """Riserva per l'Euro Stoxx 50: le società della zona euro con capitalizzazione ≥ 25 miliardi (screener di Yahoo
    via yfinance), una sola quotazione per società (la più scambiata)."""
    import yfinance as yf
    from yfinance import EquityQuery as Q
    q = Q("and", [Q("is-in", ["exchange", "GER", "PAR", "AMS", "MIL", "MCE", "BRU", "HEL", "ISE"]),
                  Q("gte", ["intradaymarketcap", 25e9])])
    res = yf.screen(q, size=120, sortField="intradaymarketcap", sortAsc=False) or {}
    migliori = {}
    for x in res.get("quotes") or []:
        s = simbolo_yahoo(x.get("symbol") or "")
        if mercato_di(s) != "EU":
            continue
        nome = (x.get("longName") or x.get("shortName") or s).strip()
        valore = float(x.get("averageDailyVolume3Month") or 0) * float(x.get("regularMarketPrice") or 0)
        if nome not in migliori or valore > migliori[nome][1]:
            migliori[nome] = (s, valore, nome)
    return [(s, n) for s, _, n in migliori.values()]


def righe_screener(nome):
    """Un elenco predefinito di Yahoo (day_gainers, day_losers, most_actives): prima yfinance, poi la stessa richiesta fatta
    direttamente."""
    if not solo_diretto():
        try:
            import yfinance as yf
            righe = (yf.screen(nome, count=100) or {}).get("quotes")
            if righe:
                return righe
        except Exception:
            pass
    url = f"https://query1.finance.yahoo.com/v1/finance/screener/predefined/saved?scrIds={nome}&count=100"
    return json.loads(http(url))["finance"]["result"][0]["quotes"]


def screener_usa(log=print):
    """I titoli USA del giorno: i migliori, i peggiori, i più scambiati. {"simboli", "nomi", "conti"}; conti: data (epoch)
    dei prossimi conti trimestrali, quando Yahoo la indica."""
    liste, nomi, conti = [], {}, {}
    for nome in ("day_gainers", "day_losers", "most_actives"):
        try:
            righe = righe_screener(nome)
        except Exception as e:
            log(f"screener {nome} non disponibile ({str(e)[:80]})")
            continue
        lista = []
        for x in righe:
            s = simbolo_yahoo(x.get("symbol") or "")
            if (mercato_di(s) != "US" or x.get("quoteType") not in (None, "EQUITY")
                    or float(x.get("regularMarketPrice") or 0) <= FILTRI["prezzo_min"]):
                continue
            lista.append(s)
            nomi[s] = (x.get("longName") or x.get("shortName") or s).strip()
            quando = x.get("earningsTimestampStart") or x.get("earningsTimestamp")
            if quando:
                conti[s] = int(quando)
        liste.append(lista)
    # un titolo per lista a turno, così il limite non taglia via una lista intera
    turno = [s for gruppo in zip_longest(*liste) for s in gruppo if s]
    simboli = list(dict.fromkeys(turno))[:SCREENER_MAX]
    return {"simboli": simboli, "nomi": {s: nomi[s] for s in simboli}, "conti": {s: conti[s] for s in simboli if s in conti}}


def mossi_vivi(ora):
    """Le azioni USA che oggi si muovono di più, dagli elenchi di Yahoo dei peggiori e dei migliori: {ticker: {"nome", "minimo", "massimo"
    (% da ieri), "scambi" (dollari al giorno, media di tre mesi)}}. Un errore se non risponde nessuno dei due elenchi."""
    elenchi = in_parallelo(righe_screener, ["day_losers", "day_gainers"])
    if not elenchi:
        raise RuntimeError("gli elenchi dei peggiori e dei migliori non rispondono")
    out, oggi = {}, ora.astimezone(CE.NEW_YORK).date()
    for x in (x for righe in elenchi.values() for x in righe):
        s, ieri, prezzo = simbolo_yahoo(x.get("symbol") or ""), float(x.get("regularMarketPreviousClose") or 0), float(x.get("regularMarketPrice") or 0)
        quando = dt.datetime.fromtimestamp(int(x.get("regularMarketTime") or 0), CE.NEW_YORK).date()
        if mercato_di(s) == "US" and x.get("quoteType") in (None, "EQUITY") and ieri > 0 and prezzo > 0 and quando == oggi:          # non quelli di ieri
            out[s] = {"nome": (x.get("longName") or x.get("shortName") or s).strip(), "minimo": (float(x.get("regularMarketDayLow") or prezzo) / ieri - 1) * 100,
                      "massimo": (float(x.get("regularMarketDayHigh") or prezzo) / ieri - 1) * 100, "scambi": float(x.get("averageDailyVolume3Month") or 0) * prezzo}
    return out


def elenco_credibile(nuovo, vecchio, minimo):
    """Un elenco di componenti si accetta se è abbastanza lungo e ha almeno il 70% dei titoli di quello salvato: gli indici
    cambiano pochi titoli l'anno, un elenco molto diverso è un errore della fonte."""
    nuovo = set(nuovo)
    return len(nuovo) >= minimo and (not vecchio or len(nuovo & set(vecchio)) >= 0.7 * len(set(vecchio)))


def aggiorna_componenti(U, oggi, log=print):
    """Componenti degli indici di oggi; una fonte che non risponde lascia l'elenco precedente."""
    comp = U.setdefault("componenti", {"data": None, "indici": {}, "fonti": {}, "nomi": {}})
    for indice, urls in FONTI.items():
        for url in urls:
            try:
                righe = leggi_csv_componenti(http(url).decode("utf-8", "replace"))
                if elenco_credibile([s for s, _ in righe], comp["indici"].get(indice), MINIMI_INDICE[indice]):
                    comp["indici"][indice] = [s for s, _ in righe]
                    comp["nomi"].update({s: n for s, n in righe if n})
                    comp["fonti"][indice] = url.split("/")[3] + " (" + oggi.isoformat() + ")"
                    break
            except Exception as e:
                log(f"componenti {indice}: fonte non disponibile ({str(e)[:80]})")
    vecchio, es, fonte = comp["indici"].get("eurostoxx50"), [], ""
    try:
        es, fonte = eurostoxx_da_html(http(WIKI_EUROSTOXX, timeout=15).decode("utf-8", "replace")), "Wikipedia"
    except Exception as e:
        log(f"componenti eurostoxx50: Wikipedia non disponibile ({str(e)[:80]})")
    if not vecchio and len(es) < MINIMI_INDICE["eurostoxx50"]:            # nessun elenco salvato: lo screener come riserva
        try:
            righe = screener_eurozona()
            es, fonte = [s for s, _ in righe], "screener Yahoo (grandi società della zona euro)"
            comp["nomi"].update({s: n for s, n in righe if n})
        except Exception as e:
            log(f"componenti eurostoxx50: screener non disponibile ({str(e)[:80]})")
    if elenco_credibile(es, vecchio, 30):
        comp["indici"]["eurostoxx50"] = es
        comp["fonti"]["eurostoxx50"] = f"{fonte} ({oggi.isoformat()})"
    comp["data"] = oggi.isoformat()
    return U


def aggiorna_screener(U, ora, log=print):
    """Titoli degli screener USA, al massimo ogni 30 minuti. Stanno in cache_5m/screener.json (non nel repository:
    cambiano spesso) e in memoria in U["screener"]."""
    try:
        with open(os.path.join(C5, "screener.json"), encoding="utf-8") as fh:
            U["screener"] = json.load(fh)
    except (OSError, ValueError):
        pass
    sc = U.setdefault("screener", {"ora": None, "simboli": [], "nomi": {}, "conti": {}})
    try:
        prima = dt.datetime.fromisoformat(sc["ora"]) if sc.get("ora") else None
    except ValueError:
        prima = None
    apertura = CE.seduta(ora.date(), "US")
    fresco = prima and prima.date() == ora.date() and (ora - prima).total_seconds() < SCREENER_OGNI_MIN * 60
    if fresco and not (apertura and prima < apertura[0] <= ora):      # all'apertura le liste sono ancora quelle di ieri
        return U
    nuovo = screener_usa(log)
    if nuovo["simboli"]:
        sc.update(nuovo)
    else:
        log("screener USA non disponibili: restano i componenti degli indici")
    sc["ora"] = ora.isoformat(timespec="minutes")
    try:
        os.makedirs(C5, exist_ok=True)
        CE.scrivi_atomico(os.path.join(C5, "screener.json"), json.dumps(sc, ensure_ascii=False))
    except OSError:
        pass
    return U


def carica_mondo():
    """world_universe.json: {"titoli": {simbolo: [nome, "settore|industria", ISIN]}, "isin": {simbolo degli indici: ISIN}}."""
    with open(os.path.join(HERE, MONDO), encoding="utf-8") as fh:
        return json.load(fh)


def simboli_universo(U, con_screener=True, con_altri=True):
    """I titoli del motore intraday: componenti degli indici, altre grandi società della zona euro (con_altri) e titoli del
    giorno degli screener USA."""
    comp = (U.get("componenti") or {}).get("indici") or {}
    tutti = []
    for k in ("sp500", "nasdaq100", "dax", "eurostoxx50", "ftsemib"):
        tutti += comp.get(k) or []
    if con_altri:
        tutti += list(carica_mondo()["titoli"])                   # l'ultima riga tiene solo quelli della zona euro
    if con_screener:
        tutti += (U.get("screener") or {}).get("simboli") or []
    return [s for s in dict.fromkeys(tutti) if mercato_di(s) in ("US", "EU")]


def altri_europei(U):
    """Le grandi società della zona euro che oggi non sono in nessuno degli indici: su di loro la regola CROLLO EUROPA ha una
    prova storica a parte, più debole ("prova_altri" in signal_engine.py)."""
    dentro = set(simboli_universo(U, con_screener=False, con_altri=False))
    return {s for s in simboli_universo(U, con_screener=False) if s not in dentro}


def nome_di(U, sym):
    if sym in INDICI:
        return INDICI[sym][0]
    st = ((U.get("statistiche") or {}).get("titoli") or {}).get(sym) or {}
    return (st.get("nome") or ((U.get("componenti") or {}).get("nomi") or {}).get(sym)
            or ((U.get("screener") or {}).get("nomi") or {}).get(sym) or sym)


def indice_rif(U, sym):
    """Indice che conferma il segnale: DAX per l'Europa, Nasdaq 100 (membri) o S&P 500 per gli USA."""
    if sym in RIF_INDICE:
        return RIF_INDICE[sym]
    if mercato_di(sym) == "EU":
        return "^GDAXI"
    nd = set(((U.get("componenti") or {}).get("indici") or {}).get("nasdaq100") or [])
    return "^NDX" if sym in nd else "^GSPC"


# ---------------------------------------------------------------- settore di ogni titolo ed ETF di riferimento

def settore_yahoo(sym):
    """"Settore|Industria" di un'azione secondo la ricerca di Yahoo ("" se Yahoo non lo indica)."""
    url = "https://query1.finance.yahoo.com/v1/finance/search?" + urllib.parse.urlencode(
        {"q": sym, "quotesCount": 8, "newsCount": 0, "listsCount": 0, "enableFuzzyQuery": "false"})
    for q in json.loads(http(url, timeout=8, tentativi=2)).get("quotes") or []:
        if (q.get("symbol") or "").upper() == sym:
            return f"{q['sector']}|{q.get('industry') or ''}" if q.get("sector") else ""
    return ""


def riferimento_settore(mercato, settore):
    """L'ETF (USA) o l'indice settoriale (Europa) di un "Settore|Industria" di Yahoo; None se non c'è."""
    nome, _, industria = (settore or "").partition("|")
    return next((rif for s, parola, rif in SETTORI.get(mercato) or () if s == nome and parola in industria.lower()), None)


def settore_rif(U, sym):
    """Il riferimento settoriale di un titolo; None per gli indici e per i titoli di cui non si conosce il settore."""
    if sym.startswith("^"):
        return None
    return riferimento_settore(mercato_di(sym), (U.get("settori") or {}).get(sym))


def gruppo_settore(U, sym):
    """Il settore ai fini del limite di concentrazione: il settore principale di Yahoo, lo stesso per USA ed Europa. Gli
    indici fanno gruppo insieme, i titoli dal settore sconosciuto pure."""
    if sym.startswith("^"):
        return "Indici"
    return ((U.get("settori") or {}).get(sym) or "").partition("|")[0] or "settore sconosciuto"


def sensibile_ai_tassi(U, sym):
    """True per tecnologia e titoli di crescita: settori SMH, XLK, XLC e tecnologia STOXX, il Nasdaq 100 e i suoi
    componenti dei consumi ciclici (per esempio Amazon e Tesla)."""
    nd = ((U.get("componenti") or {}).get("indici") or {}).get("nasdaq100") or []
    return sym == "^NDX" or settore_rif(U, sym) in RIF_TASSI or (sym in nd and gruppo_settore(U, sym) == "Consumer Cyclical")


def aggiorna_settori(U, simboli, log=print):
    """Chiede a Yahoo il settore dei titoli che non l'hanno ancora in U["settori"] (il settore non cambia: una volta
    sola per titolo). Ritorna quanti ne ha imparati; se Yahoo non risponde si riprova alla prossima scansione."""
    noti = U.setdefault("settori", {})
    da_fare = [s for s in simboli if s not in noti and mercato_di(s) and not s.startswith("^")]
    if not da_fare:
        return 0
    ris = in_parallelo(settore_yahoo, da_fare)
    noti.update(ris)
    if len(ris) < len(da_fare):
        log(f"settore non disponibile per {len(da_fare) - len(ris)} titoli su {len(da_fare)}: si riprova")
    return len(ris)


# ---------------------------------------------------------------- statistiche giornaliere (volume medio, ATR14, RSI14, beta)

def _wilder(x, n=14):
    import numpy as np
    if len(x) < n:
        return None
    a = float(np.mean(x[:n]))
    for z in x[n:]:
        a += (float(z) - a) / n
    return a


def rsi14(c):
    """RSI di Wilder a 14 sedute sull'ultima chiusura."""
    import numpy as np
    d = np.diff(np.asarray(c, dtype=float))
    su, giu = _wilder(np.maximum(d, 0)), _wilder(np.maximum(-d, 0))
    if su is None:
        return None
    return 100.0 if not giu else 100 - 100 / (1 + su / giu)


def date_di(A, meta):
    """La data di borsa (locale) di ogni candela, giornaliera o a 5 minuti."""
    tz, note, out = ZoneInfo(meta.get("exchangeTimezoneName") or "UTC"), {}, []
    for t in A["t"].tolist():
        k = t // 900                          # nello stesso quarto d'ora la data è la stessa in ogni fuso orario
        if k not in note:
            note[k] = dt.datetime.fromtimestamp(t, tz).date()
        out.append(note[k])
    return out


def rendimenti(A, meta):
    """{data: rendimento giornaliero} di un indice, per il beta."""
    g = date_di(A, meta)
    return {g[i]: float(A["c"][i] / A["c"][i - 1] - 1) for i in range(1, len(g))}


def beta_di(c, date, indice, sedute=120):
    """Beta delle ultime `sedute` sedute contro i rendimenti di un indice; None con meno di 40 sedute in comune."""
    import numpy as np
    coppie = [(c[i] / c[i - 1] - 1, indice[date[i]]) for i in range(max(1, len(c) - sedute), len(c)) if date[i] in indice]
    if len(coppie) < 40:
        return None
    x = np.array(coppie)
    return float(np.cov(x[:, 0], x[:, 1])[0, 1] / np.var(x[:, 1], ddof=1))


def statistiche(A, meta, prima_di, indice=None):
    """Statistiche delle sedute concluse prima del giorno `prima_di` (date locali della borsa). indice: i rendimenti
    giornalieri dell'indice di riferimento, per il beta."""
    import numpy as np
    if len(A["t"]) < 21:
        return None
    date = np.array(date_di(A, meta))
    k = date < prima_di
    c, h, l, v = A["c"][k], A["h"][k], A["l"][k], A["v"][k]
    if len(c) < 21 or v[-20:].sum() <= 0:
        return None
    tr = np.maximum(h[1:] - l[1:], np.maximum(np.abs(h[1:] - c[:-1]), np.abs(l[1:] - c[:-1])))
    atr, rsi, beta = _wilder(tr, 14), rsi14(c), beta_di(c, date[k], indice) if indice else None
    return {"val20": round(float((v[-20:] * c[-20:]).mean())),
            "atr14": round(atr, 5) if atr else None, "rsi14": None if rsi is None else round(rsi, 2),
            "beta": None if beta is None else round(beta, 3), "prec": round(float(c[-1]), 5),
            "data_prec": date[k][-1].isoformat(), "valuta": meta.get("currency") or "",
            "borsa": meta.get("fullExchangeName") or meta.get("exchangeName") or "",
            "nome": meta.get("longName") or meta.get("shortName") or ""}


def volume_medio5(A, meta, prima_di, sedute=20):
    """Volume medio per seduta, dalla somma delle barre a 5 minuti, delle ultime `sedute` sedute prima del giorno `prima_di`;
    None con meno di 10 sedute."""
    import numpy as np
    g = np.array([d.toordinal() for d in date_di(A, meta)], dtype=int)
    vol = [float(A["v"][g == x].sum()) for x in np.unique(g[g < prima_di.toordinal()])[-sedute:]]
    return round(float(np.mean(vol))) if len(vol) >= 10 and sum(vol) > 0 else None


def richiesta_dati(mercato, ora):
    """Ultima seduta conclusa che le statistiche devono contenere a quell'ora."""
    oggi = ora.date()
    s = CE.seduta(oggi, mercato)
    if s and ora >= s[1]:
        return oggi
    return CE.seduta_precedente(oggi, mercato)


def chiusura_del(meta, seduta, mercato):
    """Chiusura ufficiale di una seduta conclusa, dai dati di testa di una richiesta a 5 minuti di Yahoo: l'ultimo
    prezzo se il titolo non ha più scambiato da allora, altrimenti `previousClose`. None se non si ricava."""
    ts = int((meta or {}).get("regularMarketTime") or 0)
    if not ts or not seduta:
        return None
    g = dt.datetime.fromtimestamp(ts, ZoneInfo(meta.get("exchangeTimezoneName") or "UTC")).date()
    p = (meta.get("regularMarketPrice") if g == seduta else
         meta.get("previousClose") if CE.seduta_precedente(g, mercato) == seduta else None)
    return float(p) if p else None


def prec_di(st, seduta):
    """Chiusura precedente salvata nelle statistiche, solo se è proprio quella della seduta indicata: con una candela
    mancante sarebbe la chiusura di due sedute fa, e gap e direzione sarebbero falsati."""
    del_giorno = (st or {}).get("prec_del") or (st or {}).get("data_prec")
    return st["prec"] if del_giorno and seduta and del_giorno == seduta.isoformat() and st.get("prec") else None


def aggiorna_statistiche(U, simboli, ora, log=print, forza=False):
    """Rinfresca le statistiche dei simboli rimasti indietro (al massimo un tentativo per giorno e fase; chi non ha avuto il
    volume medio per un errore di rete riprova alla scansione dopo)."""
    st = U.setdefault("statistiche", {"titoli": {}})
    T = st.setdefault("titoli", {})
    fase = f"{ora.date().isoformat()}:{'sera' if ora.hour >= 18 else 'giorno'}"
    da_fare = []
    for s in simboli:
        m = mercato_di(s)
        if not m:
            continue
        x = T.get(s) or {}
        incompleta = x.get("val20") and not ("beta" in x and "adv5" in x)          # versione precedente del bot, o errore di rete
        if forza or incompleta or (x.get("data_prec") or "") < richiesta_dati(m, ora).isoformat():
            if forza or incompleta or x.get("ctrl") != fase:
                da_fare.append(s)
    if not da_fare:
        return 0
    t0 = time.time()
    rif = list(dict.fromkeys(indice_rif(U, s) for s in da_fare))
    ris = in_parallelo(lambda s: grafico(s, "6mo", "1d"), list(dict.fromkeys(da_fare + rif)))
    prima_di = {m: richiesta_dati(m, ora) + dt.timedelta(days=1) for m in ("EU", "US")}
    medi = in_parallelo(lambda s: (volume_medio5(*grafico(s, "1mo", "5m"), prima_di[mercato_di(s)]),), da_fare)
    indici = {i: rendimenti(*ris[i]) for i in rif if i in ris}
    ok = 0
    for s in da_fare:
        r = ris.get(s)
        x = statistiche(r[0], r[1], prima_di[mercato_di(s)], indici.get(indice_rif(U, s))) if r else None
        if x:
            T[s] = dict(x, ctrl=fase, **({"adv5": medi[s][0]} if s in medi else {}))
            ok += 1
        elif s in T:
            T[s]["ctrl"] = fase
        else:
            T[s] = {"ctrl": fase}
    st["aggiornate"] = ora.isoformat(timespec="minutes")
    log(f"statistiche giornaliere: {ok} titoli aggiornati su {len(da_fare)} in {time.time() - t0:.1f} s")
    return ok


def completa_chiusure(U, simboli, ora, log=print):
    """La mattina Yahoo lascia spesso vuota la candela di ieri dei titoli europei. Per i simboli senza la chiusura di
    ieri si prende quella ufficiale dai dati di testa di una richiesta a 5 minuti (`prec`, con la sua data in
    `prec_del`): una richiesta leggera per titolo, ripetuta alla scansione dopo solo per chi non ha risposto."""
    T = (U.get("statistiche") or {}).get("titoli") or {}
    ieri = {m: CE.seduta_precedente(ora.date(), m) for m in ("EU", "US")}
    buchi = [s for s in dict.fromkeys(simboli) if mercato_di(s) and (T.get(s) or {}).get("val20")
             and not prec_di(T[s], ieri[mercato_di(s)]) and richiesta_dati(mercato_di(s), ora) < ora.date()]
    if not buchi:
        return 0
    fatti = 0
    for s, (_, meta) in in_parallelo(lambda s: grafico(s, "1d", "5m"), buchi).items():
        p = chiusura_del(meta, ieri[mercato_di(s)], mercato_di(s))
        if p:
            T[s].update(prec=round(p, 5), prec_del=ieri[mercato_di(s)].isoformat())
            fatti += 1
    log(f"candela di ieri mancante su Yahoo per {len(buchi)} titoli: chiusura ufficiale recuperata per {fatti}")
    return fatti


# ---------------------------------------------------------------- profilo dei volumi nella seduta

def profilo_da_barre(serie, mercato, prima_di, sedute=20):
    """Frazione cumulata del volume della seduta alla fine di ogni barra da 5 minuti (mediana delle ultime `sedute`
    sedute intere di ogni serie): [frazione dopo 5 minuti, dopo 10, ...]."""
    import numpy as np
    n = SLOT[mercato]
    curve = []
    for A in serie:
        if A is None or not len(A["t"]):
            continue
        giorni = {}
        for t, v in zip(A["t"], A["v"]):
            d = dt.datetime.fromtimestamp(int(t), CE.ROME).date()
            if d < prima_di:
                giorni.setdefault(d, []).append((int(t), float(v)))
        for d in sorted(giorni)[-sedute:]:
            s = CE.seduta(d, mercato)
            if not s or (s[1] - s[0]).total_seconds() < n * 300 - 1:
                continue                                   # mezze sedute escluse
            vol = np.zeros(n)
            for t, v in giorni[d]:
                i = int((t - s[0].timestamp()) // 300)
                vol[min(max(i, 0), n - 1)] += v
            if vol.sum() > 0:
                curve.append(np.cumsum(vol) / vol.sum())
    if len(curve) < 5:
        return None
    return [round(float(x), 5) for x in np.median(np.array(curve), axis=0)]


def frazione(profilo, minuti, mercato):
    """Frazione del volume della seduta attesa dopo `minuti` dall'apertura."""
    import numpy as np
    n = SLOT[mercato]
    if not profilo:                                    # senza profilo: volume uniforme nella seduta
        return min(1.0, max(FILTRI["frazione_min"], minuti / (n * 5)))
    xs = np.arange(1, len(profilo) + 1) * 5.0
    f = float(np.interp(minuti, np.r_[0.0, xs], np.r_[0.0, profilo]))
    return min(1.0, max(FILTRI["frazione_min"], f))


def aggiorna_profili(U, ora, log=print):
    """Profili dei volumi delle ultime 20 sedute concluse (la seduta in corso non conta)."""
    P = U.setdefault("profili", {})
    rif = max(richiesta_dati("US", ora), richiesta_dati("EU", ora)).isoformat()
    if P.get("data_rif") == rif and P.get("US") and P.get("EU"):
        return
    for m, simboli in PROFILO.items():
        ris = in_parallelo(lambda s: grafico(s, "1mo", "5m"), list(simboli))
        prof = profilo_da_barre([r[0] for r in ris.values()], m, richiesta_dati(m, ora) + dt.timedelta(days=1))
        if prof:
            P[m] = prof
    P["data_rif"] = rif
    log("profili dei volumi aggiornati (US: %s barre, EU: %s barre)" % (len(P.get("US") or []), len(P.get("EU") or [])))


# ---------------------------------------------------------------- universo completo (cache giornaliera)

def carica_universo():
    U = CE.leggi_json(UNIVERSO_FILE, {}) or {}
    U.setdefault("versione", 1)
    return U


def salva_universo(U):
    """Salva la cache giornaliera: senza gli screener, che cambiano ogni mezz'ora e stanno in cache_5m/, e senza le
    statistiche dei titoli usciti dall'universo."""
    st = U.get("statistiche") or {}
    if st.get("titoli"):
        dentro = set(simboli_universo(U)) | set(INDICI)
        st["titoli"] = {s: x for s, x in st["titoli"].items() if s in dentro}
    CE.scrivi_json(UNIVERSO_FILE, {k: v for k, v in U.items() if k != "screener"})


def prepara_universo(ora, log=print, componenti=True, screener=True):
    """Universo pronto per la scansione: componenti del giorno, screener, statistiche e profili aggiornati."""
    U = carica_universo()
    oggi = ora.date()
    if componenti and (U.get("componenti") or {}).get("data") != oggi.isoformat():
        aggiorna_componenti(U, oggi, log)
    aperti = CE.mercati_aperti(ora)
    if screener and "US" in aperti:
        aggiorna_screener(U, ora, log)
    aggiorna_conti(U, ora, log)
    simboli = [s for s in simboli_universo(U, con_screener=screener) if mercato_di(s) in aperti or not aperti]
    simboli += [s for s in INDICI if mercato_di(s) in aperti]
    aggiorna_statistiche(U, simboli, ora, log)
    if aperti:
        completa_chiusure(U, simboli, ora, log)
    try:
        aggiorna_profili(U, ora, log)
    except Exception as e:
        log(f"profili dei volumi non aggiornati ({str(e)[:80]})")
    salva_universo(U)
    return U


# ---------------------------------------------------------------- stato di oggi dell'intero paniere

def stato_da_barre(sym, A, prezzo=None):
    """La seduta più recente di un titolo dalle sue barre a 5 minuti: {"data", "apertura", "massimo", "minimo", "prezzo",
    "volume"}, o None senza barre. prezzo: l'ultimo scambio, se si conosce (altrimenti la chiusura dell'ultima barra)."""
    if not len(A["t"]):
        return None
    tz = tz_di(sym)
    g = dt.datetime.fromtimestamp(int(A["t"][-1]), tz).date()
    i = int(A["t"].searchsorted(dt.datetime.combine(g, dt.time(), tz).timestamp()))
    return {"data": g.isoformat(), "apertura": float(A["o"][i]), "massimo": float(A["h"][i:].max()),
            "minimo": float(A["l"][i:].min()), "prezzo": float(prezzo or A["c"][-1]), "volume": float(A["v"][i:].sum())}


def _da_grafico(sym):
    A, meta = grafico(sym, "1d", "5m")
    return stato_da_barre(sym, A, meta.get("regularMarketPrice"))


def stato_oggi_vivo(simboli, log=print):
    """Prezzo, apertura, massimo, minimo e volume di oggi di tutto il paniere, dalle barre a 5 minuti: yf.download a blocchi
    entro il tempo massimo, poi richieste dirette in parallelo per i titoli rimasti o mancanti."""
    t0 = time.time()
    out, motore, dubbi = {}, [], []
    resto = list(simboli)
    if not solo_diretto():
        try:
            import yfinance as yf
            while resto and time.time() - t0 < BUDGET_YF:
                blocco, resto = resto[:BLOCCO_YF], resto[BLOCCO_YF:]
                t1 = time.time()
                df = yf.download(blocco, period="1d", interval="5m", group_by="ticker", auto_adjust=False,
                                 actions=False, threads=THREADS, progress=False, timeout=TIMEOUT)
                presi = barre_da_yfinance(df, blocco)
                dubbi += [s for s, A in presi.items() if volume_dubbio(A)]
                out.update({s: stato_da_barre(s, volumi_puliti(A, stima=True)) for s, A in presi.items()})
                if len(presi) < 0.8 * len(blocco) or time.time() - t1 > BUDGET_YF / 2:
                    break                                  # yfinance lento o incompleto: si passa alla riserva
            motore.append(f"yfinance {len(out)}")
        except Exception as e:
            log(f"yfinance non disponibile ({type(e).__name__}: {str(e)[:80]}): uso le richieste dirette")
    mancanti = [s for s in simboli if s not in out]
    if mancanti or dubbi:                                      # i volumi dubbi si verificano con quello ufficiale
        ris = in_parallelo(_da_grafico, mancanti + dubbi)
        out.update(ris)
        motore.append(f"richieste dirette {len(ris)}" + (f", {len(dubbi)} per un volume dubbio" if dubbi else ""))
    return out, f"{len(out)}/{len(simboli)} titoli in {time.time() - t0:.1f} s ({', '.join(motore)})"


# ---------------------------------------------------------------- contesto: indici, settori, VIX, Treasury, cambio

def simboli_contesto(aperti):
    """I simboli del contesto per i mercati indicati, da scaricare in un blocco solo."""
    settori = [rif for m in aperti for _, _, rif in SETTORI[m]]
    return list(dict.fromkeys([i for i in INDICI if mercato_di(i) in aperti] + settori + [VIX, TNX, CAMBIO_EURUSD]))


def barre_da_yfinance(df, simboli):
    """Le barre a 5 minuti di ogni simbolo da una tabella di yf.download: {simbolo: {t, o, h, l, c, v}}."""
    import numpy as np
    import pandas as pd
    out = {}
    if df is None or getattr(df, "empty", True):
        return out
    ix = df.index.tz_convert("UTC") if df.index.tz is not None else df.index.tz_localize("UTC")
    ts = ix.as_unit("s").asi8
    multi = isinstance(df.columns, pd.MultiIndex)
    for s in simboli:
        try:
            d = df[s] if multi else df
            q = {k[0].lower(): d[k].to_numpy(dtype=float) for k in ("Open", "High", "Low", "Close")}
            vol = np.nan_to_num(d["Volume"].to_numpy(dtype=float)) if "Volume" in d else np.zeros(len(ts))
        except (KeyError, TypeError, ValueError):
            continue
        ok = np.logical_and.reduce([np.nan_to_num(x) > 0 for x in q.values()])
        if ok.any():
            out[s] = in_griglia({"t": ts[ok].astype(np.int64), **{k: x[ok] for k, x in q.items()}, "v": vol[ok]})
    return out


def contesto_vivo(simboli, log=print):
    """Barre a 5 minuti degli ultimi giorni di tutto il contesto in un blocco solo (yf.download multi-thread); i simboli
    che mancano si chiedono direttamente a Yahoo, in parallelo."""
    t0, out = time.time(), {}
    if not solo_diretto():
        try:
            import yfinance as yf
            out = barre_da_yfinance(yf.download(simboli, period="5d", interval="5m", group_by="ticker", auto_adjust=False,
                                                actions=False, threads=THREADS, progress=False, timeout=TIMEOUT), simboli)
        except Exception as e:
            log(f"contesto: yfinance non disponibile ({type(e).__name__}: {str(e)[:80]}), uso le richieste dirette")
    mancanti = [s for s in simboli if s not in out or volume_dubbio(out[s])]
    out = {s: volumi_puliti(A, stima=True) for s, A in out.items()}
    out.update({s: r[0] for s, r in in_parallelo(lambda s: grafico(s, "5d", "5m"), mancanti).items() if len(r[0]["t"])})
    log(f"contesto (indici, settori, VIX, Treasury, cambio): {len(out)}/{len(simboli)} in {time.time() - t0:.1f} s")
    return out


# ---------------------------------------------------------------- volume complessivo del mercato

def ritardo_dati(dati, mercato, ora):
    """Minuti di ritardo dei dati di un mercato all'istante `ora`: dall'ora dell'ultimo scambio più recente fra i
    simboli di quel mercato in `dati` ({simbolo: (barre, meta)}). Yahoo dà le borse europee con circa 15 minuti di
    ritardo. Al massimo 30; 0 se non si sa."""
    ultimi = [int(meta.get("regularMarketTime") or 0) for s, (_, meta) in dati.items() if mercato_di(s) == mercato]
    return min(30.0, max(0.0, (ora.timestamp() - max(ultimi)) / 60)) if ultimi and max(ultimi) else 0.0


def volume_mercato(U, stato, ora, aperti, ritardo=None):
    """Volume complessivo di oggi (controvalore scambiato da tutti i componenti degli indici) diviso quello medio a 20
    sedute alla stessa ora, per ogni mercato con almeno 15 minuti di dati: {"US": 0.93, "EU": 1.05}. ritardo: minuti
    di ritardo dei dati di ogni mercato."""
    T = (U.get("statistiche") or {}).get("titoli") or {}
    prof = U.get("profili") or {}
    componenti, oggi = set(simboli_universo(U, con_screener=False, con_altri=False)), ora.date().isoformat()
    out = {}
    for m, (apertura, _) in aperti.items():
        minuti = (ora - apertura).total_seconds() / 60 - (ritardo or {}).get(m, 0)
        if minuti < 15:
            continue
        fatto = medio = 0.0
        n = 0
        for s, o in stato.items():
            adv = (T.get(s) or {}).get("adv5")
            if s in componenti and mercato_di(s) == m and o.get("data") == oggi and adv and o.get("prezzo"):
                fatto += o["volume"] * o["prezzo"]
                medio += adv * o["prezzo"]
                n += 1
        if n >= 20 and medio > 0:
            out[m] = fatto / (medio * frazione(prof.get(m), minuti, m))
    return out


# ---------------------------------------------------------------- selezione dei titoli caldi

def bilancia(scelti, n):
    """I migliori n: prima i titoli vicini a una regola di ingresso, poi quelli con la direzione netta ordinati per calore,
    metà al rialzo e metà al ribasso; i posti che un lato non riempie vanno all'altro."""
    vicini = sorted((x for x in scelti if x["vicino"]), key=lambda x: (-x["vicino"], -x["calore"]))[:n]
    resto = [x for x in scelti if not x["vicino"] and x["netto"]]
    posti = n - len(vicini)
    su, giu = [x for x in resto if x["mov_atr"] > 0], [x for x in resto if x["mov_atr"] < 0]
    presi = su[:(posti + 1) // 2] + giu[:posti // 2]
    altri = [x for x in resto if x not in presi]
    return vicini + sorted(presi + altri[:posti - len(presi)], key=lambda x: -x["calore"])


def seleziona(U, stato, ora, aperti, n=N_CALDI, ritardo=None, precedenza=None):
    """I titoli migliori del momento, al rialzo e al ribasso: (lista, conteggio degli esclusi per motivo). ritardo: minuti
    di ritardo dei dati di ogni mercato (il volume di oggi si confronta con quello medio alla stessa ora dei dati).
    precedenza: funzione di signal_engine.py che dice quanto un titolo è vicino a una regola di ingresso (0-1 o None); da
    0,75 in su il titolo passa davanti, anche con il volume relativo misurato qui di poco sotto la soglia: quello esatto si
    ricalcola dopo, sulle barre a 5 minuti del titolo."""
    T = (U.get("statistiche") or {}).get("titoli") or {}
    prof = U.get("profili") or {}
    oggi = ora.date().isoformat()
    scelti, esclusi = [], Counter()
    for s, o in stato.items():
        m = mercato_di(s)
        if s in INDICI or m not in aperti:
            continue
        st = T.get(s) or {}
        if o.get("data") != oggi:
            esclusi["nessuno scambio oggi"] += 1
            continue
        if not st.get("adv5") or not st.get("atr14"):
            esclusi["statistiche mancanti"] += 1
            continue
        px, op, vol = o["prezzo"], o["apertura"], o["volume"]
        prec = prec_di(st, CE.seduta_precedente(ora.date(), m))
        if px <= FILTRI["prezzo_min"]:
            esclusi["prezzo ≤ 10"] += 1
            continue
        if st["val20"] < FILTRI["liquidita_min"][m]:
            esclusi["liquidità bassa"] += 1
            continue
        if not prec:
            esclusi["chiusura di ieri mancante"] += 1
            continue
        minuti = (ora - aperti[m][0]).total_seconds() / 60 - (ritardo or {}).get(m, 0)
        rvol = vol / (st["adv5"] * frazione(prof.get(m), minuti, m))
        mov, lato = (px - op) / st["atr14"], 1 if px > op else -1
        hi, lo = max(o.get("massimo") or px, px), min(o.get("minimo") or px, px)
        vicino = precedenza({"ticker": s, "mercato": m, "lato": "LONG" if lato > 0 else "SHORT", "minuti": minuti, "rvol": rvol,
                             "movimento": abs(mov), "gap": (op - prec) / st["atr14"], "atr_pct": st["atr14"] / px * 100,
                             "rsi_ieri": st.get("rsi14"), "beta": st.get("beta"), "var_pct": (px / prec - 1) * 100,
                             "posizione": ((px - lo) if lato > 0 else (hi - px)) / (hi - lo) if hi > lo else 0.5,
                             "indice": indice_rif(U, s)}) if precedenza and px != op else None
        vicino = vicino if vicino and vicino >= 0.75 else 0.0
        if rvol <= FILTRI["rvol_min"] and not vicino:
            esclusi["volume relativo ≤ 1,25"] += 1
            continue
        netto = mov * (px - prec) > 0 and abs(mov) >= FILTRI["movimento_min_atr"]
        if not netto and not vicino:
            esclusi["direzione non netta"] += 1
            continue
        scelti.append({"ticker": s, "mercato": m, "prezzo": px, "apertura": op, "prec": prec, "rvol_giorno": rvol,
                       "mov_atr": mov, "var_pct": (px / prec - 1) * 100, "vicino": vicino, "netto": netto,
                       "calore": min(rvol, 4.0) * abs(mov)})
    scelti.sort(key=lambda x: -x["calore"])
    return bilancia(scelti, n), esclusi


# ---------------------------------------------------------------- barre a 5 minuti (cache)

def _file5(sym):
    return os.path.join(C5, "".join(ch if ch.isalnum() or ch in "-._" else "_" for ch in sym) + ".npz")


def leggi5(sym):
    import numpy as np
    try:
        z = np.load(_file5(sym), allow_pickle=False)
        return {k: z[k] for k in ("t", "o", "h", "l", "c", "v")}, json.loads(str(z["meta"]))
    except Exception:
        return None, None


def _scrivi5(sym, Z, meta):
    import numpy as np
    os.makedirs(C5, exist_ok=True)
    keep = {k: meta.get(k) for k in ("exchangeTimezoneName", "currency", "fullExchangeName", "longName", "shortName",
                                     "regularMarketTime", "regularMarketPrice")}
    tmp = _file5(sym) + ".tmp.npz"
    np.savez_compressed(tmp, **Z, meta=np.array(json.dumps(keep)))
    os.replace(tmp, _file5(sym))


def unisci5(Z, N):
    """Unione per orario: a parità di orario vince la barra nuova (l'ultima può essere ancora in corso)."""
    import numpy as np
    if Z is None or not len(Z["t"]):
        return N
    if N is None or not len(N["t"]):
        return Z
    keep = ~np.isin(Z["t"], N["t"])
    out = {k: np.concatenate([Z[k][keep], N[k]]) for k in ("t", "o", "h", "l", "c", "v")}
    order = np.argsort(out["t"], kind="stable")
    return {k: v[order] for k, v in out.items()}


def carica5(sym, adesso=None, rete=True):
    """Barre a 5 minuti degli ultimi ~60 giorni: cache più le barre nuove. Ritorna (barre, meta)."""
    Z, meta = leggi5(sym)
    adesso = adesso or time.time()
    if rete:
        primo = int(Z["t"][0]) if Z is not None and len(Z["t"]) else adesso
        ultimo = int(Z["t"][-1]) if Z is not None and len(Z["t"]) else 0

        def oggi(t):                       # il primo giro del giorno riprende anche le ultime sedute: ieri la cache può
            return dt.datetime.fromtimestamp(t, tz_di(sym)).date()        # essersi fermata prima della chiusura
        if primo > adesso - 50 * 86400:
            rng = "60d"
        elif oggi(ultimo) == oggi(adesso):
            rng = "1d"
        elif adesso - ultimo < 5 * 86400:
            rng = "5d"
        else:
            rng = "1mo"
        N, nuovo = grafico(sym, rng, "5m", timeout=15)
        Z = unisci5(Z, N)
        meta = dict(meta or {}, **{k: v for k, v in nuovo.items() if v is not None})
        cut = Z["t"] >= adesso - GIORNI_5M * 86400
        Z = {k: v[cut] for k, v in Z.items()}
        _scrivi5(sym, Z, meta)
    if Z is None or not len(Z["t"]):
        raise RuntimeError(f"{sym}: nessuna barra a 5 minuti")
    return Z, meta or {}


def con_volume_proxy(B, P):
    """Volumi dell'ETF (P) messi sulle barre dell'indice (B) con lo stesso orario: servono per VWAP e volume relativo
    degli indici che su Yahoo non hanno volumi (DAX, Euro Stoxx 50)."""
    import numpy as np
    v = np.zeros(len(B["t"]))
    if P is not None and len(P["t"]):
        i = np.searchsorted(P["t"], B["t"])
        ok = (i < len(P["t"])) & (P["t"][np.minimum(i, len(P["t"]) - 1)] == B["t"])
        v[ok] = P["v"][i[ok]]
    return dict(B, v=v)


# ---------------------------------------------------------------- Finnhub: prezzi dal vivo, notizie, conti trimestrali

_FINNHUB = []                     # orari delle ultime chiamate (limite: 55 al minuto)
_FINNHUB_TURNO = threading.Lock()


def finnhub(percorso, parametri):
    """Una chiamata a Finnhub: il JSON della risposta. Solleva RuntimeError senza chiave o se Finnhub non risponde. La
    chiave viaggia solo nell'intestazione della richiesta: non compare mai negli indirizzi né nei messaggi."""
    key = (os.environ.get("FINNHUB_API_KEY") or "").strip()
    if not key:
        raise RuntimeError("FINNHUB_API_KEY mancante")
    with _FINNHUB_TURNO:
        adesso = time.time()
        _FINNHUB[:] = [t for t in _FINNHUB if adesso - t < 60]
        if len(_FINNHUB) >= 55:
            time.sleep(max(0.0, 60.5 - (adesso - _FINNHUB[0])))
        _FINNHUB.append(time.time())
    return json.loads(http(f"https://finnhub.io/api/v1/{percorso}?" + urllib.parse.urlencode(parametri), timeout=8, tentativi=1,
                           intestazioni={"X-Finnhub-Token": key}))


def simbolo_finnhub(sym):
    """BRK-B → BRK.B per gli USA; i simboli europei restano com'erano (SAP.DE)."""
    return sym if mercato_di(sym) == "EU" else sym.replace("-", ".")


def quota_finnhub(sym):
    """Ultimo prezzo di Finnhub: {"prezzo", "ts"}, oppure None se risponde 0 o con un errore (è il caso dei titoli europei
    con il piano gratuito)."""
    try:
        d = finnhub("quote", {"symbol": simbolo_finnhub(sym)})
        return {"prezzo": float(d["c"]), "ts": int(d.get("t") or 0)} if d.get("c") else None
    except Exception:
        return None


def quote_vive(simboli, log=print):
    """Prezzi dal vivo di Finnhub per i candidati, in parallelo. Per i titoli europei prova il primo: se Finnhub non lo
    copre, tutti gli europei usano Yahoo, in ritardo di circa 15 minuti."""
    if not (os.environ.get("FINNHUB_API_KEY") or "").strip():
        return {}
    eu, usa = [s for s in simboli if mercato_di(s) == "EU"], [s for s in simboli if mercato_di(s) == "US"]
    out = {}
    if eu:
        prima = quota_finnhub(eu[0])
        if prima:
            out[eu[0]] = prima
            usa += eu[1:]
        else:
            log("Finnhub non copre i titoli europei: vale il prezzo di Yahoo, in ritardo di circa 15 minuti")
    out.update(in_parallelo(quota_finnhub, usa, worker=8))
    log(f"Finnhub: {len(out)} prezzi dal vivo su {len(simboli)} candidati")
    return out


def prova_finnhub():
    """Per la conferma dell'avvio a mano: una riga che dice se la chiave di Finnhub funziona."""
    if not (os.environ.get("FINNHUB_API_KEY") or "").strip():
        return "Finnhub: chiave mancante, il bot usa solo Yahoo (azioni USA quasi in tempo reale, Europa in ritardo di 15 minuti)"
    try:
        d = finnhub("quote", {"symbol": "AAPL"})
        return f"Finnhub: chiave valida (Apple ${float(d['c']):.2f})".replace(".", ",") if d.get("c") else "Finnhub: risposta vuota"
    except Exception as e:
        codice = re.search(r"HTTP Error (\d+)", str(e))
        return "Finnhub: NON risponde" + (f" (errore {codice.group(1)}: controlla la chiave)" if codice else "")


def notizie_finnhub(sym, ora, ore):
    """Titoli delle notizie sulla società nelle ultime `ore` ore: [{"ts", "titolo"}] (solo società americane)."""
    da = ora - dt.timedelta(hours=ore)
    righe = finnhub("company-news", {"symbol": simbolo_finnhub(sym), "from": da.date().isoformat(), "to": ora.date().isoformat()})
    return [{"ts": int(x.get("datetime") or 0), "titolo": x.get("headline") or ""} for x in righe
            if da.timestamp() <= int(x.get("datetime") or 0) <= ora.timestamp()]


def notizie_yahoo(sym, nome, ora, ore):
    """Le stesse dalla ricerca di Yahoo: per simbolo gli americani, per nome gli europei."""
    q = nome if mercato_di(sym) == "EU" and nome else sym
    url = "https://query1.finance.yahoo.com/v1/finance/search?" + urllib.parse.urlencode(
        {"q": q, "quotesCount": 1, "newsCount": 20, "enableFuzzyQuery": "false"})
    da = (ora - dt.timedelta(hours=ore)).timestamp()
    return [{"ts": int(x.get("providerPublishTime") or 0), "titolo": x.get("title") or ""}
            for x in json.loads(http(url, timeout=8)).get("news") or [] if da <= int(x.get("providerPublishTime") or 0) <= ora.timestamp()]


def notizie_recenti(sym, nome, ora, ore, log=print):
    """{"fonte", "titoli": [...]} delle ultime `ore` ore; None se nessuna fonte risponde."""
    fonti = [("Finnhub", lambda: notizie_finnhub(sym, ora, ore))] if (
        mercato_di(sym) == "US" and (os.environ.get("FINNHUB_API_KEY") or "").strip()) else []
    for fonte, leggi in fonti + [("Yahoo", lambda: notizie_yahoo(sym, nome, ora, ore))]:
        try:
            return {"fonte": fonte, "titoli": leggi()}
        except Exception as e:
            log(f"notizie di {sym}: {fonte} non disponibile ({str(e)[:80]})")
    return None


def finestra_conti(giorno, quando):
    """Il momento dei conti secondo il calendario di Finnhub, (inizio, fine) in epoch: "bmo" prima dell'apertura di New York,
    "amc" dopo la chiusura, "dmh" durante la seduta; se non è indicato vale tutta la giornata."""
    da, a = {"bmo": (6, 9), "amc": (16, 18), "dmh": (9, 16)}.get(quando or "", (6, 18))
    ny = lambda h: int(dt.datetime.combine(giorno, dt.time(h, 0), ZoneInfo("America/New_York")).timestamp())     # noqa: E731
    return ny(da), ny(a)


def aggiorna_conti(U, ora, log=print):
    """Il calendario dei conti trimestrali di oggi e dei prossimi 3 giorni (Finnhub, società americane): una chiamata al
    giorno, salvata in U["conti"]."""
    oggi = ora.date()
    if (U.get("conti") or {}).get("data") == oggi.isoformat() or not (os.environ.get("FINNHUB_API_KEY") or "").strip():
        return
    try:
        righe = finnhub("calendar/earnings", {"from": oggi.isoformat(), "to": (oggi + dt.timedelta(days=3)).isoformat()})
        dentro = set(simboli_universo(U))
        eventi = {}
        for x in righe.get("earningsCalendar") or []:
            s = simbolo_yahoo(x.get("symbol") or "")
            if s in dentro and x.get("date"):
                f = finestra_conti(dt.date.fromisoformat(x["date"]), x.get("hour"))
                eventi[s] = min(eventi.get(s, f), f)
        U["conti"] = {"data": oggi.isoformat(), "eventi": eventi}
        log(f"conti trimestrali nei prossimi 3 giorni: {len(eventi)} società dell'universo")
    except Exception as e:
        log(f"calendario dei conti non disponibile ({str(e)[:80]})")


def conti_di(U, sym, ora):
    """I prossimi conti trimestrali di un titolo: {"inizio", "fine"} (epoch; 0 se si sa che non ce ne sono nei prossimi
    giorni), oppure None se la data non si conosce (sempre per gli europei)."""
    if sym.startswith("^"):
        return {"inizio": 0, "fine": 0}
    cal = U.get("conti") or {}
    if mercato_di(sym) == "US" and cal.get("data") == ora.date().isoformat():
        inizio, fine = cal["eventi"].get(sym) or (0, 0)
        return {"inizio": inizio, "fine": fine}
    quando = ((U.get("screener") or {}).get("conti") or {}).get(sym)
    return {"inizio": int(quando), "fine": int(quando) + 3600} if quando else None


# ---------------------------------------------------------------- cambio EUR/USD (controvalore in euro negli avvisi)

def _cambio_valido(v):
    try:
        return v is not None and 0.5 < float(v) < 2.5
    except (TypeError, ValueError):
        return False


def cambio_da_barre(A, T, live=False):
    """Chiusura dell'ultima barra a 5 minuti di EUR/USD finita entro T (epoch), dal vivo anche quella in corso: {"valore",
    "ts", "fonte"} o None."""
    import numpy as np
    if A is None or not len(A.get("t", [])):
        return None
    b = int(np.searchsorted(A["t"], T if live else T - 300, side="right"))
    if b < 1 or not _cambio_valido(A["c"][b - 1]):
        return None
    return {"valore": float(A["c"][b - 1]), "ts": int(min(A["t"][b - 1] + 300, T)), "fonte": "Yahoo"}


def prezzo_vivo(sym, log=None, valido=lambda v: bool(v) and float(v) > 0):
    """L'ultimo prezzo di un titolo o di un cambio: {"valore", "ts", "fonte"} oppure None (rete o Yahoo non disponibili: mai un
    errore). Solo libreria standard: serve anche al primo passo del workflow, prima che si installino le dipendenze."""
    err = "nessun prezzo nella risposta"
    for host in ("query1", "query2"):
        url = f"https://{host}.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?range=1d&interval=5m"
        try:
            res = json.loads(http(url, timeout=8, tentativi=1))["chart"]["result"][0]
            meta = res.get("meta") or {}
            if valido(meta.get("regularMarketPrice")):
                return {"valore": float(meta["regularMarketPrice"]),
                        "ts": int(meta.get("regularMarketTime") or time.time()), "fonte": "Yahoo"}
            chiusure = ((res.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
            for t, c in reversed(list(zip(res.get("timestamp") or [], chiusure))):      # ultima barra a 5 minuti
                if valido(c):
                    return {"valore": float(c), "ts": int(t), "fonte": "Yahoo"}
        except Exception as e:
            err = str(e)[:100]
    if log:
        log(f"prezzo di {sym} non disponibile: {err}")
    return None


def cambio_eurusd_vivo(log=None):
    """Cambio EUR/USD di adesso, come prezzo_vivo."""
    return prezzo_vivo(CAMBIO_EURUSD, log, _cambio_valido)


# ---------------------------------------------------------------- future: il cambio di contratto

# Radice, mesi in scambio e borsa dei singoli contratti su Yahoo (ES=F -> ESH27.CME)
CONTRATTI = {"ES=F": ("ES", "HMUZ", "CME"), "NQ=F": ("NQ", "HMUZ", "CME"), "GC=F": ("GC", "GJMQVZ", "CMX")}


def contratti(sym, giorno, quanti=3):
    """I primi contratti di un future che scadono dal mese di `giorno` in poi, con il nome di Yahoo."""
    radice, mesi, borsa = CONTRATTI[sym]
    return [f"{radice}{m}{a % 100:02d}.{borsa}" for a in (giorno.year, giorno.year + 1) for n, m in enumerate("FGHJKMNQUVXZ", 1)
            if m in mesi and (a, n) >= (giorno.year, giorno.month)][:quanti]


def raccorda(sym, A, passo):
    """Le barre di un future misurate tutte sul contratto che Yahoo usa adesso. Yahoo passa da un contratto al successivo nel mezzo
    della giornata, e quel salto (circa un punto sugli indici, quattro volte l'anno) non è un movimento vero. Il contratto in uso è
    quello con lo stesso ultimo prezzo: le barre di quello prima si moltiplicano per il rapporto fra i due prezzi, e la barra del
    cambio, che li contiene tutti e due, si prende dal contratto. "f" è il moltiplicatore di ogni barra; manca se non c'è un cambio."""
    import numpy as np
    if sym not in CONTRATTI or not len(A["t"]):
        return A
    giorno = dt.datetime.fromtimestamp(int(A["t"][-1]), CE.ROME).date()
    singoli = in_parallelo(lambda s: grafico(s, "1mo" if passo == "5m" else "3mo", passo)[0], contratti(sym, giorno))
    trovati = []
    for s, K in singoli.items():
        _, i, k = np.intersect1d(A["t"], K["t"], return_indices=True)
        d = K["c"][k] / A["c"][i] - 1
        if len(i) > 1 and i[-1] >= len(A["t"]) - 3 and abs(d[-1]) <= 0.0015:
            trovati.append((-i[-1], abs(d[-1]), s, i, k, d))
    if not trovati:
        return A
    _, _, s, i, k, d = min(trovati, key=lambda x: x[:2])
    for n in range(len(d) - 2, -1, -1):
        # prima del cambio sono diverse tutte: una barra diversa da sola è solo un ultimo scambio letto in un altro istante
        w = d[max(0, n - 4):n + 1]
        diverse = w[np.abs(w) > 0.0002]
        if abs(d[n]) > 0.0002 and len(diverse) >= min(4, n + 1):
            j, f = i[n + 1], np.ones(len(A["t"]))
            f[:j] = 1 + np.median(diverse)
            B = {q: v * f if q in "ohlc" else v.copy() for q, v in A.items()}
            for q in "ohlcv":
                B[q][j] = singoli[s][q][k[n + 1]]
            return dict(B, f=f)
    return A


def al_livello_di(B, ts):
    """Le barre riportate ai prezzi dell'istante `ts`: l'ingresso e lo stop-loss scritti allora valgono anche dopo un cambio di contratto."""
    import numpy as np
    if "f" not in B:
        return B
    f = B["f"][max(0, int(np.searchsorted(B["t"], ts, side="right")) - 1)]
    return {q: v / f if q in "ohlcf" else v for q, v in B.items()}


# ---------------------------------------------------------------- fonti dei dati: dal vivo e storica

class FonteViva:
    """Dati di adesso: universo dalla cache giornaliera, stato del paniere da yfinance, barre a 5 minuti e Finnhub."""
    storico = False

    def __init__(self, log=print):
        self.log = log

    def universo(self, ora):
        return prepara_universo(ora, self.log)

    def stato_oggi(self, simboli, ora):
        return stato_oggi_vivo(simboli, self.log)

    def barre5(self, sym, ora):
        A, meta = carica5(sym, ora.timestamp())
        return raccorda(sym, A, "5m"), meta

    def barre60(self, sym, ora):
        return raccorda(sym, grafico(sym, "1y", "60m")[0], "60m")

    def giornaliere(self, sym):
        return grafico(sym, "3mo", "1d")

    def mossi(self, ora):
        return mossi_vivi(ora)

    def contesto(self, simboli, ora):
        return contesto_vivo(simboli, self.log)

    def quote(self, simboli):
        return quote_vive(simboli, self.log)

    def notizie(self, sym, nome, ora, ore):
        return notizie_recenti(sym, nome, ora, ore, self.log)

    def conti(self, U, sym, ora):
        return conti_di(U, sym, ora)

    def cambio(self, ora):
        return cambio_eurusd_vivo(self.log)


class FonteStorica:
    """Dati di un giorno passato, come erano disponibili a ogni ora (per --simula e BOT_ORA): statistiche fino alla
    seduta precedente, barre a 5 minuti chiuse entro l'ora della scansione (le europee 15 minuti prima). Niente screener (i migliori e i peggiori di
    quel giorno si conoscono solo a posteriori), niente prezzi di Finnhub, notizie e date dei conti di allora."""
    storico = True

    def __init__(self, giorno, log=print):
        self.giorno, self.log = giorno, log
        self._U, self._oggi5, self._b5, self._b60 = None, {}, {}, {}
        self._fx, self._fx_letto = None, False

    def universo(self, ora):
        if self._U is None:
            U = carica_universo()
            if not (U.get("componenti") or {}).get("indici"):
                aggiorna_componenti(U, ora.date(), self.log)
            simboli = simboli_universo(U, con_screener=False)
            T = {}
            ris = in_parallelo(lambda s: grafico(s, "1y", "1d"), simboli + list(INDICI))
            rif = {i: rendimenti(*ris[i]) for i in INDICI if i in ris}
            for s, (A, meta) in ris.items():
                x = statistiche(A, meta, self.giorno, rif.get(indice_rif(U, s)))
                if x:
                    T[s] = x
            U["statistiche"] = {"titoli": T, "aggiornate": f"storico fino al {self.giorno - dt.timedelta(days=1)}"}
            U["screener"] = {"simboli": [], "nomi": {}, "conti": {}}
            prof = {}
            for m, sim in PROFILO.items():
                r = in_parallelo(lambda s: grafico(s, "60d", "5m"), list(sim))
                prof[m] = profilo_da_barre([x[0] for x in r.values()], m, self.giorno)
            U["profili"] = prof
            t0 = time.time()
            ris = in_parallelo(lambda s: self._barre_giorno(s), list(T))
            self._oggi5 = {s: r[0] for s, r in ris.items() if r[0] is not None}
            for s, (_, adv5, prec5) in ris.items():
                T[s]["adv5"] = adv5
                prima = CE.seduta_precedente(self.giorno, mercato_di(s) or "US")
                if prec5 and prima and not prec_di(T[s], prima):       # candela giornaliera mancante
                    T[s].update(prec=round(prec5, 5), prec_del=prima.isoformat())
            self.log(f"dati storici del {self.giorno:%d/%m/%Y}: statistiche di {len(T)} titoli, barre a 5 minuti di "
                     f"{len(self._oggi5)} titoli ({time.time() - t0:.1f} s)")
            self._U = U
        return self._U

    def _barre_giorno(self, sym):
        """(barre a 5 minuti del giorno, volume medio per seduta delle 20 prima, ultimo prezzo della seduta precedente)."""
        import numpy as np
        giorni = (dt.date.today() - self.giorno).days
        A, meta = grafico(sym, "1mo" if giorni <= 20 else "60d", "5m")
        d = np.array(date_di(A, meta))
        k = d == self.giorno
        ieri = CE.seduta_precedente(self.giorno, mercato_di(sym) or "US")
        prec5 = float(A["c"][d == ieri][-1]) if (d == ieri).any() else None
        return ({n: v[k] for n, v in A.items()} if k.any() else None), volume_medio5(A, meta, self.giorno), prec5

    def stato_oggi(self, simboli, ora):
        import numpy as np
        out = {}
        for s in simboli:
            A = self._oggi5.get(s)
            if A is None:
                continue
            T = ora.timestamp() - RITARDO_STORICO.get(mercato_di(s), 0) * 60
            b = int(np.searchsorted(A["t"], T - 300, side="right"))     # barre chiuse entro T
            if b < 1:
                continue
            out[s] = stato_da_barre(s, {n: v[:b] for n, v in A.items()})
        return out, f"{len(out)}/{len(simboli)} titoli (dati storici a 5 minuti fino alle {ora:%H:%M})"

    def barre5(self, sym, ora):
        if sym not in self._b5:
            A, meta = carica5(sym)
            self._b5[sym] = raccorda(sym, A, "5m"), meta
        return self._b5[sym]

    def barre60(self, sym, ora):
        if sym not in self._b60:
            self._b60[sym] = raccorda(sym, grafico(sym, "2y", "60m")[0], "60m")
        return self._b60[sym]

    def giornaliere(self, sym):
        return grafico(sym, "1y", "1d")

    def mossi(self, ora):
        """Come mossi_vivi, ma solo tra i titoli del paniere: gli elenchi di Yahoo di quel giorno non ci sono più."""
        U, ieri, out = self.universo(ora), CE.seduta_precedente(self.giorno, "US"), {}
        T = U["statistiche"]["titoli"]
        for s, x in self.stato_oggi([s for s in T if s not in INDICI and mercato_di(s) == "US"], ora)[0].items():
            if p := prec_di(T[s], ieri):
                out[s] = {"nome": nome_di(U, s), "minimo": (x["minimo"] / p - 1) * 100, "massimo": (x["massimo"] / p - 1) * 100, "scambi": T[s]["val20"]}
        return out

    def contesto(self, simboli, ora):
        return {s: r[0] for s, r in in_parallelo(lambda s: self.barre5(s, ora), simboli).items()}

    def quote(self, simboli):
        return {}

    def notizie(self, sym, nome, ora, ore):
        return None

    def conti(self, U, sym, ora):
        return conti_di({}, sym, ora)

    def cambio(self, ora):
        """Cambio EUR/USD dell'ultima barra a 5 minuti chiusa entro `ora` (barre scaricate una volta sola)."""
        if not self._fx_letto:
            self._fx_letto = True
            try:
                giorni = (dt.date.today() - self.giorno).days
                self._fx = grafico(CAMBIO_EURUSD, "1mo" if giorni <= 20 else "60d", "5m")[0]
            except Exception as e:
                self.log(f"cambio EUR/USD non disponibile: {str(e)[:100]}")
        return cambio_da_barre(self._fx, ora.timestamp())


# ---------------------------------------------------------------- uso da terminale

def main(argv):
    ora, _ = CE.ora_corrente()
    if "--aggiorna" in argv:
        U = carica_universo()
        aggiorna_componenti(U, ora.date())
        aggiorna_screener(U, ora)
        simboli = simboli_universo(U) + list(INDICI)
        aggiorna_statistiche(U, simboli, ora, forza=True)
        U.setdefault("profili", {})["data_rif"] = None
        aggiorna_profili(U, ora)
        salva_universo(U)
    fonte = FonteStorica(ora.date()) if CE.ora_corrente()[1] else FonteViva()
    U = fonte.universo(ora)
    comp = (U.get("componenti") or {}).get("indici") or {}
    print("universo: " + ", ".join(f"{k} {len(v)}" for k, v in comp.items())
          + f", altri della zona euro {len(altri_europei(U))}, screener {len((U.get('screener') or {}).get('simboli') or [])} -> "
          + f"{len(simboli_universo(U))} titoli unici")
    aperti = CE.mercati_aperti(ora)
    if not aperti:
        print("nessuna borsa aperta adesso: niente selezione")
        return 0
    simboli = [s for s in simboli_universo(U) if mercato_di(s) in aperti]
    stato, info = fonte.stato_oggi(simboli, ora)
    print("paniere:", info)
    scelti, esclusi = seleziona(U, stato, ora, aperti)
    print("esclusi:", dict(esclusi))
    for x in scelti:
        print(f"{x['ticker']:9s} {nome_di(U, x['ticker'])[:28]:28s} calore {x['calore']:.2f} RVOL {x['rvol_giorno']:.2f} "
              f"movimento {x['mov_atr']:+.2f} ATR var {x['var_pct']:+.2f}%{' vicino a una regola' if x['vicino'] else ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
