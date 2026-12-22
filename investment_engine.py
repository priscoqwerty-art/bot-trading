"""Motore degli investimenti di lungo termine: quando comprare e quando vendere. Acquisto diretto di azioni su Scalable
Capital, senza leva (1x), per settimane o mesi. Controllo dal lunedì al venerdì nella finestra 18:25-18:45 di Roma.

COMPRA, su tutti i componenti di S&P 500, Nasdaq 100, DAX 40 ed Euro Stoxx 50 (circa 600 titoli). Servono tutte queste
condizioni:
- tendenza primaria al rialzo: prezzo > SMA 50 > SMA 200, sull'ultima chiusura e anche sul prezzo di adesso;
- forza relativa: negli ultimi 3 mesi (63 sedute) il titolo è salito più dell'S&P 500;
- RSI 14 tra 50 e 68;
- ricavi e utili dell'ultimo trimestre (o dell'ultimo anno, se la società pubblica solo quello) in crescita sullo stesso
  periodo dell'anno prima, e utile positivo;
- target price medio degli analisti sopra il prezzo, con almeno l'8% di margine: è la soglia a cui parte lo stop dinamico.
  Senza il target degli analisti non si compra;
- S&P 500 sopra la sua media a 200 sedute ("filtro_mercato" in REGOLE: False per toglierlo). Nella prova storica senza
  questo filtro la perdita massima passa dal 34% al 66%. Quando la condizione manca il bot lo scrive una volta su
  Telegram (ACQUISTI IN PAUSA), con i titoli che passerebbero tutto il resto, e continua a controllare le vendite.
Tra i titoli che passano vince la forza relativa più alta. Limiti: al massimo 2 acquisti a sera, 2 per settore e 5
investimenti attivi (5 × 15% = 75% del conto: il resto serve per i segnali intraday).
  Prezzo di acquisto: quello del controllo, con un ordine limite non oltre l'1% in più. Per i titoli in dollari si salva anche il
  cambio EUR/USD di quel momento: il rendimento è sempre quello vero in euro.
  Stop-Loss strutturale: la SMA 50 del giorno dell'acquisto.
  Target stimato a 1-3 mesi: il movimento tipico (una deviazione standard) di 63 sedute, almeno l'8% e mai oltre il target
  medio degli analisti.

VENDI ORA, allo stesso controllo e prima di cercare nuovi acquisti, per ogni titolo di active_investments.json:
1. TAKE PROFIT: prezzo al target o sopra, oppure RSI 14 sopra 78;
2. TRAILING STOP: dopo un guadagno di almeno l'8%, prezzo sotto il massimo raggiunto di almeno il 4%. Il massimo si misura
   sulle chiusure e sui prezzi dei controlli serali;
3. STOP-LOSS STRUTTURALE: ultima chiusura giornaliera sotto la SMA 50 o sotto lo stop iniziale.
Il titolo venduto esce da active_investments.json e il risultato va in predictions_log.csv (motore «lungo termine»), dove
l'allenamento serale lo confronta con la previsione. Se un titolo fa uno split i prezzi salvati si adeguano da soli. Un
messaggio non partito si ripete al giro dopo; quelli partiti restano in sent_alerts_today.json, quindi niente doppioni.
Correzioni dell'allenamento ("appresi_lungo" in model_weights.json): forza relativa minima e margine dell'S&P 500 sulla media.

Ogni acquisto e ogni vendita entrano nel conto di prova da €10.000 (paper_portfolio.py). La domenica nella finestra
17:55-18:20: saldo del conto, investimenti attivi con il rendimento in euro (cambio compreso) e titoli che oggi passerebbero
la selezione.

ATTENZIONE: la prova storica (PROVA, si rifà con --prova-storica) usa i titoli che OGGI sono negli indici, cioè quelli andati
bene: i suoi rendimenti sono più alti del vero. Per questo accanto c'è il rendimento degli stessi titoli tenuti sempre.
Crescita dei conti e target degli analisti non hanno uno storico gratuito: nella prova non ci sono.

Uso:  python3 investment_engine.py                    controllo di adesso, a secco: stampa le vendite e gli acquisti
      python3 investment_engine.py --prova-storica    rifà la prova dal 2006 con queste stesse regole (circa un minuto)
"""
import datetime as dt
import json
import os
import sys
import time
import urllib.parse

import cloud_entrypoint as CE
import market_discovery as MD
import notifier as NT
import paper_portfolio as PP
import signal_engine as SE

UNIVERSO = ("sp500", "nasdaq100", "dax", "eurostoxx50")
RIF = "^GSPC"
REGOLE = {"rsi_min": 50.0, "rsi_max": 68.0, "forza_sedute": 63, "rsi_estremo": 78.0, "trailing_da_pct": 8.0,
          "trailing_pct": 4.0, "target_min_pct": 8.0, "limite_pct": 1.0, "posizioni_max": 5, "per_settore": 2,
          "acquisti_per_sera": 2, "candidati_max": 60, "analisti_max": 20, "filtro_mercato": True}
TIPI_CONTI = ("TotalRevenue", "OperatingRevenue", "NetIncome")
# I numeri di --prova-storica del 22/12/2026 (586 titoli). dopo_tasse: con il 26% sui guadagni netti di ogni anno. ultimi_anni:
# questo motore rifatto sera per sera con i prezzi delle 18:30, spread e cambio compresi (periodo, metodo, S&P 500; % in euro).
PROVA = {"dal": "2006-01-01", "al": "2026-12-21", "acquisti": 1263, "in_guadagno_pct": 53.0, "netto_medio_pct": 1.97,
         "sedute_medie": 16.1, "peggiore_pct": -44.5, "rendimento_annuo_pct": 17.0, "dopo_tasse_annuo_pct": 13.1,
         "perdita_massima_pct": -34.2, "stessi_titoli_annuo_pct": 13.9, "stessi_titoli_perdita_pct": -51.8,
         "indice_annuo_pct": 8.8, "indice_perdita_pct": -56.8, "senza_filtro_annuo_pct": 15.1,
         "senza_filtro_perdita_pct": -65.8,
         "ultimi_anni": [["2024 (da febbraio)", 19.2, 26.0], ["2025", 13.8, 3.1], ["2026", -15.0, 18.1]]}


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
    """True dove valgono tendenza primaria, forza relativa e RSI (numeri o serie). forza_min: punti chiesti dall'allenamento."""
    return ((x["c"] > x["sma50"]) & (x["sma50"] > x["sma200"]) & (x["forza"] > forza_min) & (x["rsi"] >= REGOLE["rsi_min"])
            & (x["rsi"] <= REGOLE["rsi_max"]))


def mercato(rif, margine_pct=0.0):
    """(si può comprare?, chiusura dell'S&P 500, livello da superare): la media a 200 sedute più il margine chiesto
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
    """Quale regola di vendita è scattata: (tipo, spiegazione) oppure None. p: ingresso, stop, target e massimo (prezzi del
    titolo). prezzo e rsi: di adesso; chiusura e sma50: dell'ultima seduta conclusa."""
    num, r = NT.num, REGOLE
    if prezzo >= p["target"]:
        return "TAKE PROFIT", "target raggiunto"
    if rsi > r["rsi_estremo"]:
        return "TAKE PROFIT", f"ipercomprato estremo: RSI 14 a {num(rsi, 1)}, sopra {num(r['rsi_estremo'], 0)}"
    if prezzo <= (stop_dinamico(p["ingresso"], p["massimo"]) or 0.0):
        return "TRAILING STOP", (f"protezione del guadagno: prezzo sceso del {num((1 - prezzo / p['massimo']) * 100, 1)}% dal massimo "
                                 "raggiunto")
    if chiusura < sma50:
        return "STOP-LOSS STRUTTURALE", "ultima chiusura giornaliera sotto la SMA 50"
    if chiusura < p["stop"]:
        return "STOP-LOSS STRUTTURALE", "ultima chiusura giornaliera sotto lo stop iniziale"
    return None


# ---------------------------------------------------------------- dati

def quadro(A, meta, mercato, ora):
    """Le chiusure giornaliere concluse all'ora `ora` e il prezzo di adesso: {"date" (ordinali), "c", "prezzo", "ts"}; None se
    lo storico non basta (200 sedute) o se il prezzo non è credibile. La candela di oggi conta come conclusa solo a borsa
    chiusa da almeno 20 minuti (i dati europei arrivano con 15 minuti di ritardo)."""
    import numpy as np
    oggi, s = ora.date(), CE.seduta(ora.date(), mercato)
    finita = s is None or ora >= s[1] + dt.timedelta(minutes=20)
    date = np.array([g.toordinal() for g in MD.date_di(A, meta)])
    k = date <= oggi.toordinal() if finita else date < oggi.toordinal()
    date, c = date[k], A["c"][k]
    if len(c) < 201:
        return None
    ts, prezzo = int(meta.get("regularMarketTime") or 0), float(meta.get("regularMarketPrice") or 0)
    if not ts or ts > ora.timestamp() + 3600 or prezzo <= 0:      # ora simulata nel passato: vale l'ultima chiusura
        prezzo, ts = float(c[-1]), None
    if not 0.65 < prezzo / c[-1] < 1.55:
        return None
    return {"date": date, "c": c, "prezzo": prezzo, "ts": ts, "aperta": not finita}


def misure(q, rif):
    """(indicatori dell'ultima chiusura conclusa, indicatori con il prezzo di adesso) da quadro(). A borsa chiusa i due momenti
    coincidono."""
    import numpy as np
    I = indicatori(q["c"], q["date"], rif)
    ultima = {k: float(v[-1]) for k, v in I.items()}
    if not q["aperta"]:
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
    """I dati di adesso; i test ne usano una finta con gli stessi metodi."""

    def __init__(self, log=print):
        self.log = log

    def universo(self, ora):
        U = MD.carica_universo()
        if (U.get("componenti") or {}).get("data") != ora.date().isoformat():
            MD.aggiorna_componenti(U, ora.date(), self.log)
            MD.salva_universo(U)
        return U

    def giornaliere(self, simboli):
        return MD.in_parallelo(lambda s: MD.grafico(s, "2y", "1d"), simboli)

    def crescita(self, simboli):
        return MD.in_parallelo(crescita, simboli)

    def analisti(self, sym):
        return analisti(sym)

    def settori(self, U, simboli):
        if MD.aggiorna_settori(U, simboli, self.log):
            MD.salva_universo(U)

    def cambio(self, ora):
        return MD.cambio_eurusd_vivo(self.log)


# ---------------------------------------------------------------- portafoglio (active_investments.json)

def carica():
    S = CE.leggi_json(CE.INVESTIMENTI)
    S = S if isinstance(S, dict) else {}
    for k, v in (("ultimo_controllo", None), ("ultimo_riepilogo", None), ("in_pausa_dal", None), ("cambio", None),
                 ("attivi", [])):
        S.setdefault(k, v)
    return S


def salva(S):
    CE.scrivi_json(CE.INVESTIMENTI, S)


def in_euro(prezzo, valuta, cambio):
    """Il prezzo in euro al cambio dato; None se il titolo è in dollari e il cambio non c'è."""
    if valuta == "EUR":
        return prezzo
    return prezzo / float(cambio["valore"]) if valuta == "USD" and cambio else None


def _arrotonda(x, d=4):
    return None if x is None else round(float(x), d)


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


def aggiorna_posizione(p, q, cambio, ora):
    """Porta la posizione al prezzo di adesso: massimo raggiunto (chiusure dopo l'acquisto e prezzo di adesso), ultimo prezzo
    e rendimento netto in euro, spread compreso."""
    dopo = q["c"][q["date"] > dt.date.fromisoformat(p["data_ingresso"]).toordinal()]
    massimo = max([q["prezzo"], *map(float, dopo)])
    if massimo > p["massimo"]:
        p.update(massimo=_arrotonda(massimo), massimo_il=ora.date().isoformat())
    p["stop_dinamico"] = _arrotonda(stop_dinamico(p["prezzo_ingresso"], p["massimo"]))
    _valorizza(p, q["prezzo"], cambio, ora)


def _valorizza(p, prezzo, cambio, ora):
    """Il rendimento della posizione a questo prezzo e a questo cambio: nella valuta del titolo e in euro, spread compreso."""
    eur, spread = in_euro(prezzo, p["valuta"], cambio), SE.PESI_BASE["parametri"]["spread_pct"]
    p.update(ultimo_prezzo=_arrotonda(prezzo), ultimo_prezzo_eur=_arrotonda(eur), ultimo_il=f"{ora:%Y-%m-%dT%H:%M}",
             cambio_ultimo=_arrotonda((cambio or {}).get("valore")) if p["valuta"] == "USD" else None)
    p["rend_pct"] = _arrotonda((prezzo / p["prezzo_ingresso"] - 1) * 100 - spread, 3)
    p["rend_eur_pct"] = None if eur is None else _arrotonda((eur / p["prezzo_ingresso_eur"] - 1) * 100 - spread, 3)
    p["risultato_eur"] = None if eur is None else _arrotonda(p["importo_eur"] * p["rend_eur_pct"] / 100, 2)


def prezzi_di_adesso(S, ora, log=print):
    """Porta gli investimenti attivi al prezzo e al cambio di adesso, per rispondere a /stato; ritorna il cambio. Solo libreria
    standard. Dove Yahoo non risponde (o il prezzo salta come dopo uno split) resta il valore dell'ultimo controllo."""
    cambio = NT.cambio_del_momento(S, lambda _: MD.cambio_eurusd_vivo(), ora, log)
    prezzi = MD.in_parallelo(MD.prezzo_vivo, [p["ticker"] for p in S["attivi"]])
    for p in S["attivi"]:
        x = prezzi.get(p["ticker"])
        if x and in_euro(1.0, p["valuta"], cambio) and 0.65 < x["valore"] / (p.get("ultimo_prezzo") or p["prezzo_ingresso"]) < 1.55:
            _valorizza(p, x["valore"], cambio, ora)
    return cambio


def riga_registro(p, tipo, spiegazione, q, ora):
    """La riga di predictions_log.csv di un investimento venduto."""
    dopo = [float(x) for x in q["c"][q["date"] > dt.date.fromisoformat(p["data_ingresso"]).toordinal()]] + [q["prezzo"]]
    ing = p["prezzo_ingresso"]
    r = dict.fromkeys(SE.COLONNE, "")
    r.update(data=p["data_ingresso"], ora=p["ora_ingresso"], origine="dal vivo", motore="lungo termine", ticker=p["ticker"],
             nome=p["nome"], mercato=p["mercato"], valuta=p["valuta"], gruppo=p["settore"], lato="LONG", classe="COMPRA",
             inviato="sì", motivo=spiegazione, regola="TREND E FORZA", rsi_ieri=p["rsi"], forza_relativa=p["forza"],
             prezzo=ing, limite=p["limite"], stop=p["stop"], target=p["target"], leva=1, quota_pct=p["quota_pct"], esito=tipo,
             ora_ingresso=p["ora_ingresso"], prezzo_ingresso=ing, data_uscita=f"{ora:%Y-%m-%d}", ora_uscita=f"{ora:%H:%M}",
             prezzo_uscita=p["ultimo_prezzo"], rend_pct=_arrotonda((p["ultimo_prezzo"] / ing - 1) * 100, 3),
             netto_pct=p["rend_pct"], netto_leva_pct=p["rend_eur_pct"], netto_eur=p["risultato_eur"],
             cambio_ingresso=p["cambio_ingresso"], cambio_uscita=p["cambio_ultimo"],
             mae_pct=_arrotonda(max(0.0, (1 - min(dopo) / ing) * 100), 3),
             mfe_pct=_arrotonda(max(0.0, (p["massimo"] / ing - 1) * 100), 3), margine_sp200=p.get("margine_sp200"),
             verificato_il=f"{ora:%Y-%m-%d}")
    return {k: "" if v is None else v for k, v in r.items()}


# ---------------------------------------------------------------- ricerca degli acquisti

def candidati(U, dati, rif, mercati, ora, forza_min=0.0):
    """I titoli dell'universo che passano l'esame tecnico, dal più forte: [{ticker, ..., misure}]."""
    comp = (U.get("componenti") or {}).get("indici") or {}
    out = []
    for s in dict.fromkeys(x for k in UNIVERSO for x in comp.get(k) or []):
        if s not in dati or MD.mercato_di(s) not in mercati:
            continue
        A, meta = dati[s]
        q = quadro(A, meta, MD.mercato_di(s), ora)
        valuta = (meta.get("currency") or "").upper()
        if q is None or valuta not in ("EUR", "USD"):
            continue
        ultima, adesso = misure(q, rif)
        if acquisto_tecnico(ultima, forza_min) and acquisto_tecnico(adesso, forza_min):
            out.append({"ticker": s, "nome": meta.get("longName") or meta.get("shortName") or MD.nome_di(U, s),
                        "mercato": MD.mercato_di(s), "borsa": meta.get("fullExchangeName") or "", "valuta": valuta, "q": q,
                        "m": adesso})
    return sorted(out, key=lambda x: -x["m"]["forza"])


def scegli(fonte, U, cand, attivi, venduti, quanti, log=print):
    """I migliori candidati che passano anche l'esame dei conti e degli analisti, entro i limiti di portafoglio. Ritorna
    (scelti, titoli rimasti fuori solo perché manca il target degli analisti)."""
    cand = cand[:REGOLE["candidati_max"]]
    conti = fonte.crescita([x["ticker"] for x in cand])
    ok = []
    for x in cand:
        g = conti.get(x["ticker"])
        if g and g["ricavi"] > 0 and g["utili"] > 0 and g["utile"] > 0:
            ok.append(dict(x, conti=g))
    log(f"candidati con la tendenza giusta: {len(cand)}; con ricavi e utili in crescita: {len(ok)}")
    fonte.settori(U, [x["ticker"] for x in ok])
    presi, chiesti, senza = [], 0, []
    # Mai due volte lo stesso titolo, né due titoli della stessa società (ASML, Alphabet): contano simbolo e nome.
    nomi = {p[k].lower() for p in list(attivi) + list(venduti) for k in ("ticker", "nome")}
    for x in ok:
        if len(presi) >= quanti or chiesti >= REGOLE["analisti_max"] or len(senza) == chiesti == 8:       # 8 di fila senza: fonte ferma
            break
        settore = MD.gruppo_settore(U, x["ticker"])
        nel_settore = sum(1 for p in attivi if p["settore"] == settore) + sum(1 for p in presi if p["settore"] == settore)
        if {x["ticker"].lower(), x["nome"].lower()} & nomi or nel_settore >= REGOLE["per_settore"]:
            continue
        chiesti += 1
        a, prezzo = fonte.analisti(x["ticker"]), x["q"]["prezzo"]
        if not a or not 0.3 < a["target"] / prezzo < 3:           # mancante, o in un'altra valuta o prima di uno split
            senza.append(x["ticker"])
            continue
        if a["target"] < prezzo * (1 + REGOLE["target_min_pct"] / 100):
            continue
        presi.append(dict(x, settore=settore, analisti=a, target=target_stimato(prezzo, x["m"]["vol"], a["target"])))
        nomi.add(x["nome"].lower())
    if senza:
        log("target degli analisti non disponibile, quindi niente acquisto: " + ", ".join(senza))
    return presi, senza


def apri(x, cambio, ora, W, margine):
    """La posizione da salvare in active_investments.json per un titolo scelto (importo_eur, la cifra del conto di prova, si
    calcola all'invio). margine: di quanto l'S&P 500 è sopra la media a 200 sedute, in %."""
    prezzo, D, m = x["q"]["prezzo"], W["dimensionamento"], x["m"]
    eur = lambda v: _arrotonda(in_euro(v, x["valuta"], cambio))          # noqa: E731
    return {"ticker": x["ticker"], "nome": x["nome"], "mercato": x["mercato"], "borsa": x["borsa"], "valuta": x["valuta"],
            "settore": x["settore"], "data_ingresso": ora.date().isoformat(), "ora_ingresso": f"{ora:%H:%M}",
            "prezzo_ingresso": _arrotonda(prezzo), "prezzo_ingresso_eur": eur(prezzo),
            "cambio_ingresso": _arrotonda((cambio or {}).get("valore")) if x["valuta"] == "USD" else None,
            "limite": _arrotonda(prezzo * (1 + REGOLE["limite_pct"] / 100)), "stop": _arrotonda(m["sma50"]),
            "stop_eur": eur(m["sma50"]), "target": _arrotonda(x["target"]), "target_eur": eur(x["target"]),
            "massimo": _arrotonda(prezzo), "massimo_il": ora.date().isoformat(), "quota_pct": D["azione_pct"],
            "importo_eur": 0.0, "margine_sp200": _arrotonda(margine, 2), "sma50": _arrotonda(m["sma50"]),
            "sma200": _arrotonda(m["sma200"]), "rsi": _arrotonda(m["rsi"], 1), "forza": _arrotonda(m["forza"], 1),
            "conti": x["conti"], "target_analisti": x["analisti"]["target"], "analisti": x["analisti"],
            "chiusura_rif": _arrotonda(x["q"]["c"][-1]), "data_rif": dt.date.fromordinal(int(x["q"]["date"][-1])).isoformat()}


def cerca_acquisti(fonte, U, S, W, ora, dati, rif, mercati, quanti, venduti=(), log=print):
    """I titoli che adesso passano tutta la selezione: (posizioni pronte, dalla forza relativa più alta; titoli rimasti fuori
    solo perché manca il target degli analisti). W: model_weights.json."""
    if quanti <= 0:
        log(f"{len(S['attivi'])} investimenti attivi su {REGOLE['posizioni_max']}: nessun nuovo acquisto")
        return [], []
    cambio, (_, sp, media) = S["cambio"], mercato(rif)
    cand = [x for x in candidati(U, dati, rif, mercati, ora, W["appresi_lungo"]["forza_min"]) if in_euro(1.0, x["valuta"], cambio)]
    scelti, senza = scegli(fonte, U, cand, S["attivi"], venduti, quanti, log)
    return [apri(x, cambio, ora, W, (sp / media - 1) * 100) for x in scelti], senza


# ---------------------------------------------------------------- controllo serale e riepilogo della domenica

def _scarica(fonte, S, ora, log):
    """(universo, serie giornaliere di tutto l'universo e dei titoli attivi, S&P 500 come (date, chiusure))."""
    U = fonte.universo(ora)
    comp = (U.get("componenti") or {}).get("indici") or {}
    dati = fonte.giornaliere(list(dict.fromkeys([RIF] + [p["ticker"] for p in S["attivi"]]
                                                + [x for k in UNIVERSO for x in comp.get(k) or []])))
    q = quadro(*dati[RIF], "US", ora) if RIF in dati else None
    if q is None:
        raise RuntimeError("storico dell'S&P 500 non disponibile")
    mancano = [p["ticker"] for p in S["attivi"] if p["ticker"] not in dati]
    if mancano:
        log("dati giornalieri non disponibili per gli investimenti attivi: " + ", ".join(mancano))
    S["cambio"] = NT.cambio_del_momento(S, fonte.cambio, ora, log)
    return U, dati, (q["date"], q["c"])


def _vendi(S, P, dati, rif, mercati, ora, log):
    """Controlla ogni investimento attivo e manda i VENDI ORA. Ritorna (posizioni vendute, tutto a posto?)."""
    venduti, ok = [], True
    for p in list(S["attivi"]):
        q = quadro(*dati[p["ticker"]], p["mercato"], ora) if p["ticker"] in dati else None
        if q is None or p["mercato"] not in mercati:
            continue
        adegua_split(p, q, log)
        aggiorna_posizione(p, q, S["cambio"], ora)
        ultima, adesso = misure(q, rif)
        p.update(sma50=_arrotonda(ultima["sma50"]), rsi=_arrotonda(adesso["rsi"], 1))
        motivo = motivo_vendita(dict(p, ingresso=p["prezzo_ingresso"]), q["prezzo"], ultima["c"], ultima["sma50"], adesso["rsi"])
        log(f"{p['ticker']}: {NT.importo(q['prezzo'], p['valuta'], S['cambio'])}, {NT.pct(p['rend_eur_pct'])} in euro · "
            + (": ".join(motivo) if motivo else "si tiene"))
        if not motivo:
            continue
        if NT.invia_una_volta(NT.testo_vendi(p, *motivo, ora, S["cambio"]), ora, "VENDI ORA", p["ticker"], log):
            S["attivi"].remove(p)
            SE.aggiungi_al_registro([riga_registro(p, *motivo, q, ora)])
            PP.vendi(P, p, ora)
            venduti.append(p)
            salva(S)
            PP.salva(P)
        else:
            ok = False
    return venduti, ok


def _compra(fonte, U, S, P, dati, rif, mercati, venduti, ora, log):
    """Manda i COMPRA e salva le posizioni; se il filtro di mercato ferma gli acquisti lo scrive una volta sola, con i
    titoli che passerebbero il resto. Ritorna False se un messaggio non è partito."""
    W = SE.carica_pesi()
    margine = W["appresi_lungo"]["margine_mercato_pct"]
    si, sp, livello = mercato(rif, margine)
    posti = REGOLE["posizioni_max"] - len(S["attivi"])
    if si:
        S["in_pausa_dal"], ok = None, True
        for p in cerca_acquisti(fonte, U, S, W, ora, dati, rif, mercati, min(REGOLE["acquisti_per_sera"], posti), venduti, log)[0]:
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
    log(f"S&P 500 a {NT.num(sp)}, sotto il livello che serve per comprare ({NT.num(livello)}): acquisti in pausa"
        + (f" dal {S['in_pausa_dal']}" if S["in_pausa_dal"] else ""))
    if not S["in_pausa_dal"]:
        nuove, senza = cerca_acquisti(fonte, U, S, W, ora, dati, rif, mercati, min(3, posti), venduti, log)
        if not NT.invia(NT.testo_pausa(nuove, sp, livello, margine, ora, S["cambio"], PROVA, senza), log=log):
            return False
        S["in_pausa_dal"] = ora.date().isoformat()
    return True


def controllo_serale(ora, fonte=None, log=print):
    """Il controllo serale: prima le vendite, poi gli acquisti. Ritorna 0 se è andato tutto a buon fine."""
    t0, fonte = time.time(), fonte or Fonte(log)
    S, P = carica(), PP.carica(ora.date())
    mercati = [m for m in ("EU", "US") if CE.seduta(ora.date(), m) and ora >= CE.seduta(ora.date(), m)[0]]
    log(f"== investimenti di lungo termine {ora:%d/%m/%Y %H:%M} · attivi {len(S['attivi'])} · borse di oggi: "
        f"{', '.join(mercati) or 'nessuna'}")
    if not mercati:
        return 0
    U, dati, rif = _scarica(fonte, S, ora, log)
    PP.segna_riferimento(P, float(rif[1][-1]), S["cambio"])
    venduti, vendite_ok = _vendi(S, P, dati, rif, mercati, ora, log)
    acquisti_ok = _compra(fonte, U, S, P, dati, rif, mercati, venduti, ora, log)
    if vendite_ok and acquisti_ok and ora.time() >= CE.CONTROLLO_DA:       # un controllo a mano di mattina non vale per la sera
        S["ultimo_controllo"] = ora.date().isoformat()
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
    U, dati, rif = _scarica(fonte, S, ora, log)
    for p in S["attivi"]:
        q = quadro(*dati[p["ticker"]], p["mercato"], ora) if p["ticker"] in dati else None
        if q is not None:
            adegua_split(p, q, log)
            aggiorna_posizione(p, q, S["cambio"], ora)
            p["sma50"] = _arrotonda(misure(q, rif)[0]["sma50"])
    si, sp, livello = mercato(rif, W["appresi_lungo"]["margine_mercato_pct"])
    PP.segna_riferimento(P, sp, S["cambio"])
    nuove, senza = cerca_acquisti(fonte, U, S, W, ora, dati, rif, ("EU", "US"), min(3, REGOLE["posizioni_max"] - len(S["attivi"])), log=log)
    prossimo = next(g for g in (ora.date() + dt.timedelta(days=i) for i in range(1, 15)) if CE.giorno_di_borsa(g))
    ok = NT.invia(NT.testo_riepilogo(S["attivi"], nuove, PP.riassunto(P, S["attivi"], ora.date(), sp, S["cambio"]), ora, S["cambio"],
                                     prossimo, REGOLE["posizioni_max"],
                                     None if si else (sp, livello, W["appresi_lungo"]["margine_mercato_pct"]), senza,
                                     SE.date_in_scadenza(ora.date())), log=log)
    if ok:
        S["ultimo_riepilogo"] = ora.date().isoformat()
    salva(S)
    PP.salva(P)
    return 0 if ok else 1


# ---------------------------------------------------------------- prova storica (stesse funzioni del motore)

def _pulisci(d, c, o):
    """Toglie i giorni in cui il prezzo fa un salto oltre il 30% e il giorno dopo torna indietro: errori dei dati."""
    import numpy as np
    lr = np.diff(np.log(c))
    k = np.ones(len(c), bool)
    k[1:-1] = ~((np.abs(lr[:-1]) > 0.3) & (np.abs(lr[1:]) > 0.3) & (np.abs(lr[:-1] + lr[1:]) < 0.1))
    return d[k], c[k], o[k]


def storie(simboli, dal=2005):
    """{simbolo: (date, chiusure, aperture)} dal gennaio dell'anno `dal`."""
    import numpy as np
    da = int(dt.datetime(dal, 1, 1, tzinfo=dt.timezone.utc).timestamp())

    def una(s):
        A, meta = MD.grafico(s, (da, int(time.time())), "1d", timeout=40, tentativi=3)
        return _pulisci(np.array([g.toordinal() for g in MD.date_di(A, meta)]), A["c"], A["o"])
    return MD.in_parallelo(una, simboli, worker=12)


def prova_storica(serie, rif, settori, da, a, spread_pct=0.20, tasse=0.0, filtro=True, forza_min=0.0, margine_pct=0.0):
    """Il portafoglio che il motore avrebbe tenuto tra le date `da` e `a`, con le stesse regole tecniche, di vendita e di
    portafoglio: decide sulla chiusura e compra o vende all'apertura dopo, 15% del conto per titolo. Senza conti, analisti e
    dividendi. serie: storie(); rif: (date, chiusure, aperture) dell'S&P 500. tasse: aliquota sui guadagni netti di ogni anno
    (0.26), con le perdite compensabili nei quattro anni dopo. filtro: compra solo con l'S&P 500 sopra la media a 200 sedute.
    forza_min e margine_pct: le due correzioni che l'allenamento può fare (SE.APPRESI_LUNGO). Ritorna i numeri della prova."""
    import numpy as np
    G, sp = rif[0], rif[1]
    sp200, base, segnali = media_mobile(sp, 200), {}, {}
    for s, (d, c, o) in serie.items():
        if len(c) < 260:
            continue
        I = indicatori(c, d, (G, sp))
        base[s] = (d, c, o, I)
        for i in np.flatnonzero(acquisto_tecnico(I, forza_min)[:-1]):
            segnali.setdefault(int(d[i]), []).append((float(I["forza"][i]), s, int(i)))
    i0, i1 = np.searchsorted(G, (da.toordinal(), a.toordinal()))
    cassa, pos, curva, chiuse, lato = 1.0, {}, [], [], spread_pct / 200
    rend = {s: dict(zip(d[1:].tolist(), (c[1:] / c[:-1] - 1).tolist())) for s, (d, c, _, _) in base.items()}
    tenuti, anno, utile, perdite = [], None, 0.0, {}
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
        valore = cassa
        for s, p in list(pos.items()):
            d, c, o, I = base[s]
            i = int(np.searchsorted(d, g, side="right")) - 1
            if p["esci"] is None and i > p["i"]:                  # nuove chiusure dopo l'acquisto
                for j in range(p["i"] + 1, i + 1):
                    p["massimo"] = max(p["massimo"], float(c[j]))
                    m = motivo_vendita(p, float(c[j]), float(c[j]), I["sma50"][j], I["rsi"][j])
                    p["i"] = j
                    if m and j + 1 < len(c):
                        p["esci"] = (j + 1, m[0])
                        break
            if p["esci"] and int(d[p["esci"][0]]) <= g:
                j, tipo = p["esci"]
                r = float(o[j]) / p["ingresso"] - 1
                utile += p["valore"] * ((1 + r) * (1 - lato) - 1 / (1 - lato))
                cassa += p["valore"] * (1 + r) * (1 - lato)
                valore += p["valore"] * (1 + r) * (1 - lato)
                chiuse.append((r - 2 * lato, j - p["da"], tipo, g))
                del pos[s]
            else:
                valore += p["valore"] * float(c[min(p["i"], len(c) - 1)]) / p["ingresso"]
        curva.append(valore)
        tenuti.append(np.mean([x for x in (r.get(g) for r in rend.values()) if x is not None and abs(x) < 0.6]))
        fatti = 0
        for forza, s, i in sorted(segnali.get(g, []), reverse=True) if sp[t] > sp200[t] * (1 + margine_pct / 100) or not filtro else ():
            if len(pos) >= REGOLE["posizioni_max"] or fatti >= REGOLE["acquisti_per_sera"]:
                break
            settore = (settori.get(s) or "").partition("|")[0]
            if s in pos or (settore and sum(1 for z in pos if (settori.get(z) or "").partition("|")[0] == settore) >= REGOLE["per_settore"]):
                continue
            d, c, o, I = base[s]
            e, quota = float(o[i + 1]), min(0.15 * valore, cassa)
            if quota < 0.075 * valore:
                break
            cassa -= quota
            pos[s] = {"ingresso": e, "stop": float(I["sma50"][i]), "target": target_stimato(e, float(I["vol"][i])), "massimo": e,
                      "valore": quota * (1 - lato), "i": i, "da": i + 1, "esci": None}
            fatti += 1
    anni = (i1 - i0) / 252
    per_anno = lambda c: (c[-1] ** (1 / anni) - 1) * 100          # noqa: E731
    calo = lambda c: float((c / np.maximum.accumulate(c) - 1).min()) * 100          # noqa: E731
    curva, tenuti, indice = np.array(curva), np.cumprod(1 + np.array(tenuti)), sp[i0:i1] / sp[i0]
    if not chiuse:
        return {"dal": da.isoformat(), "acquisti": 0, "rendimento_annuo_pct": round(per_anno(curva), 1),
                "perdita_massima_pct": round(calo(curva), 1), "stessi_titoli_annuo_pct": round(per_anno(tenuti), 1),
                "indice_annuo_pct": round(per_anno(indice), 1)}
    r = np.array([x[0] for x in chiuse]) * 100
    return {"dal": da.isoformat(), "al": dt.date.fromordinal(int(G[i1 - 1])).isoformat(), "titoli": len(base), "acquisti": len(r),
            "in_guadagno_pct": round(float((r > 0).mean() * 100), 1), "netto_medio_pct": round(float(r.mean()), 2),
            "sedute_medie": round(float(np.mean([x[1] for x in chiuse])), 1), "peggiore_pct": round(float(r.min()), 1),
            "rendimento_annuo_pct": round(per_anno(curva), 1), "perdita_massima_pct": round(calo(curva), 1),
            "stessi_titoli_annuo_pct": round(per_anno(tenuti), 1), "stessi_titoli_perdita_pct": round(calo(tenuti), 1),
            "indice_annuo_pct": round(per_anno(indice), 1), "indice_perdita_pct": round(calo(indice), 1),
            "uscite": {k: sum(1 for x in chiuse if x[2] == k) for k in ("TAKE PROFIT", "TRAILING STOP", "STOP-LOSS STRUTTURALE")}}


def rifai_prova(log=print):
    U = MD.carica_universo()
    comp = U["componenti"]["indici"]
    simboli = list(dict.fromkeys(x for k in UNIVERSO for x in comp.get(k) or []))
    H = storie([RIF] + simboli)
    rif = H.pop(RIF)
    oggi = dt.date.today()
    for da, a in ((dt.date(2006, 1, 1), dt.date(2016, 1, 1)), (dt.date(2016, 1, 1), oggi), (dt.date(2006, 1, 1), oggi)):
        settori = U.get("settori") or {}
        x, senza = prova_storica(H, rif, settori, da, a), prova_storica(H, rif, settori, da, a, filtro=False)
        x.update(dopo_tasse_annuo_pct=prova_storica(H, rif, settori, da, a, tasse=0.26)["rendimento_annuo_pct"],
                 senza_filtro_annuo_pct=senza["rendimento_annuo_pct"], senza_filtro_perdita_pct=senza["perdita_massima_pct"])
        log(json.dumps(x, ensure_ascii=False, default=float))
    for anno in range(oggi.year - 9, oggi.year + 1):
        x = prova_storica(H, rif, U.get("settori") or {}, dt.date(anno, 1, 1), dt.date(anno + 1, 1, 1))
        log(f"{anno}: metodo {x['rendimento_annuo_pct']:+.1f}%, gli stessi titoli sempre in mano {x['stessi_titoli_annuo_pct']:+.1f}%, "
            f"S&P 500 {x['indice_annuo_pct']:+.1f}%")
    return 0


def main(argv):
    if "--prova-storica" in argv:
        return rifai_prova()
    os.environ["BOT_DRY"] = "1"
    return controllo_serale(CE.ora_corrente()[0])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
