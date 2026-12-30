"""Allenamento serale: ogni sera di borsa nella finestra 22:25-22:45 di Roma, una volta sola (bot_state.json). Confronta ciò che
il bot aveva previsto all'ingresso con ciò che è successo davvero sul mercato.

Il solo metro è il guadagno netto in euro rispetto al prezzo di ingresso, spread e cambio EUR/USD compresi. Un'operazione che
poi va dalla parte giusta ma tocca prima lo stop-loss, o in cui si entra troppo tardi, è un errore.

1. VERIFICA candela per candela (barre a 5 minuti di Yahoo) ogni caso intraday di predictions_log.csv, inviato o no, a seduta
   chiusa: il prezzo di ingresso è stato raggiunto entro la validità? Poi stop-loss, target oppure chiusura. Scrive il
   rendimento netto (meno lo 0,20% di spread), con la leva e in euro al cambio di entrata e di uscita, in R (1R = perdita
   netta allo stop); MAE e MFE (massimo movimento contro e a favore); la realtà dopo l'ingresso (indice, settore, VIX,
   Treasury, volumi) e il risultato che avrebbe dato uno stop più largo. Gli investimenti venduti hanno già il risultato: qui
   si aggiunge la realtà misurata sulle candele giornaliere.
2. SHADOW TRADES: i 3 casi scartati oggi con lo score più alto, fermati da un filtro oppure vicini a tutte le condizioni della
   loro regola, si verificano come se fossero partiti: il filtro è stato troppo timido o provvidenziale?
3. CONTO DI PROVA: le operazioni chiuse entrano in paper_portfolio.json, un conto virtuale partito da €10.000. Prima si verificano
   anche i segnali di ogni ora sugli indici (hourly_engine.py), sulle barre a 5 minuti dei future, e le idee del Quadro del
   mercato, che valgono solo come statistica. Il freno: se negli ultimi 60 giorni i segnali di ogni ora, da 20 in su, stanno
   perdendo in modo netto (FRENO), il bot smette di mandarli e continua a misurarli finché non migliorano.
4. DIAGNOSI: per ogni perdita, quale ipotesi della previsione è stata smentita (CAUSE), in quest'ordine:
   notizia contraria uscita dopo l'ingresso · stop-loss troppo stretto rispetto al MAE (con uno stop più largo l'operazione
   si sarebbe salvata) · inversione di indice o settore, picco di VIX o tassi · esaurimento dei volumi · falso breakout o
   ingresso tardivo. La diagnosi resta sempre nel registro, colonne «causa» e «diagnosi».
5. CORREZIONI in model_weights.json ("appresi" e "appresi_lungo"), con la protezione anti-staratura:
   - una causa cambia il suo parametro solo se si è ripetuta almeno 2 volte nelle ultime 20 operazioni, contando da capo
     dopo ogni modifica, e solo di un passo alla volta entro limiti fissi (SE.APPRESI): volumi → volume relativo minimo;
     mercato → punti tolti quando indice o settore non sono allineati; stop → ampiezza in ATR; falso breakout → soglia
     dello score; notizie → ore di notizie da leggere. Per gli investimenti: mercato → margine dell'S&P 500 sulla media a
     200 sedute; falso breakout → forza relativa minima. Le regole di vendita sono quelle dell'utente e non cambiano;
   - un'occasione mancata (un caso fermato solo da un parametro corretto, che ha chiuso in guadagno) lo allarga di un passo
     se si è ripetuta almeno 2 volte. Mai sotto il valore di base: le condizioni delle regole non si allargano da sole,
     perché due casi fortunati non smentiscono una prova su 689 sedute;
   - controprova: sui casi degli ultimi 60 giorni la modifica deve cambiarne almeno 25 (8 per gli investimenti, che sono pochi) e
     migliorare il netto, altrimenti la diagnosi si scrive ma il parametro resta com'è. Con 2 casi bastava un po' di sfortuna:
     rifacendo sera per sera le 689 sedute della ricerca quelle correzioni toglievano guadagno, con 25 quasi non ne tolgono;
   - dopo 10 operazioni senza che la causa si ripeta due volte si torna indietro di un passo.
6. PENALITÀ: una regola di ingresso in perdita perde punti: 35 × (perdita media / 0,30R) × n / (n + 20), da 5 casi in su. Una
   regola rispettata parte da circa 70 punti e per un segnale ne servono 65: bastano pochi punti per zittirla, e i casi
   osservati continuano a misurarla. Se torna a guadagnare la penalità scende da sola. Nessun premio a chi va bene.
   Il registro parte con i casi di una simulazione (origine «simulazione»): possono solo aggiungere prudenza. La penalità si
   calcola sui soli casi dal vivo e su tutti insieme, e vale la più alta.
7. Rinfresca daily_universe_cache.json per domani (statistiche e profili dei volumi con le chiusure di oggi, settori) e toglie
   dal registro i casi più vecchi di 90 sedute, che restano nella storia di Git.
8. REPORT su Telegram: risultato netto del giorno in euro, perché delle perdite, shadow trades, parametri aggiornati per domani.

Uso:  python3 daily_trainer.py            allenamento di stasera (salta se già fatto)
      python3 daily_trainer.py --forza    rifà anche se già fatto oggi
"""
import datetime as dt
import math
import sys
import time

import cloud_entrypoint as CE
import crash_alerts as CA
import hourly_engine as HE
import investment_engine as IE
import market_discovery as MD
import notifier as NT
import paper_portfolio as PP
import signal_engine as SE

Z95 = 1.959963984540054
CHIUSI = ("STOP", "TARGET", "CHIUSURA")
SEDUTE_REGISTRO = 90              # sedute tenute in predictions_log.csv
OMBRE = 3                         # shadow trades: quanti casi scartati si verificano ogni sera
AVVISI_RIGHE = 10                 # avvisi su crolli e salite scritti uno per uno nel report
FRENO = 1.5                       # motore di ogni ora: si ferma se la media dei casi recenti è sotto zero di oltre 1,5 errori standard
# I motivi scritti da signal_engine.valuta quando a fermare un caso è un parametro corretto dall'allenamento.
FILTRI_APPRESI = ("score sotto la soglia", "volume minimo dell'allenamento")
CAUSE = {"notizia": "notizia contraria uscita dopo l'ingresso", "stop": "stop-loss troppo stretto rispetto al MAE",
         "mercato": "inversione del mercato (indice, settore, VIX o tassi)", "volumi": "esaurimento dei volumi",
         "breakout": "falso breakout o ingresso tardivo", "cambio": "cambio EUR/USD contrario"}
# Da quanto, dall'ingresso all'uscita, un movimento contrario conta come inversione (% di indice, settore, VIX e Treasury) e
# sotto quale quota del volume relativo dell'ingresso i volumi si dicono esauriti: intraday e lungo termine.
INVERSIONE = {"intraday": {"indice": 0.30, "settore": 0.50, "vix": 5.0, "tnx": 1.5, "volumi": 0.60},
              "lungo termine": {"indice": 2.0, "settore": 3.0, "vix": 25.0, "tnx": 5.0, "volumi": 0.70}}


def wilson(k, n, z=Z95):
    if not n:
        return 0.0, 1.0
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return max(0.0, c - h), min(1.0, c + h)


def _f(x):
    try:
        return float(x) if x not in ("", None) else None
    except ValueError:
        return None


def intraday(righe):
    return [r for r in righe if (r.get("motore") or "intraday") == "intraday"]


def delle_ore(righe, chiuse=False):
    """Le operazioni del motore di ogni ora; con chiuse=True solo quelle finite con un risultato."""
    return [r for r in righe if r.get("motore") == HE.MOTORE and (not chiuse or (r.get("esito") in CHIUSI and netto(r) is not None))]


def dal_vivo(r):
    return r.get("origine") != "simulazione"


def netto(r):
    """Il metro di ogni operazione: il rendimento netto in euro, spread e cambio compresi, per 1x di leva (%). Senza la leva o il
    cambio resta il netto sul sottostante; None se l'operazione non è chiusa."""
    in_euro = _f(r.get("netto_leva_pct"))
    return _f(r.get("netto_pct")) if in_euro is None else in_euro / (_f(r.get("leva")) or 1.0)


# ---------------------------------------------------------------- 1. verifica: il risultato e la realtà dopo l'ingresso

def variazione_tra(B, da, a):
    """Variazione % di un indice, un settore, il VIX o il Treasury tra due istanti (epoch), dalle ultime barre a 5 minuti
    concluse a quegli istanti; None senza dati."""
    import numpy as np
    if B is None or not len(B["t"]):
        return None
    i, j = (int(np.searchsorted(B["t"], x - SE.BAR, side="right")) - 1 for x in (da, a))
    if i < 0 or a - int(B["t"][j]) > 5 * 86400:
        return None
    return (float(B["c"][j]) / float(B["c"][i]) - 1) * 100


def rvol_tra(B, da, a):
    """Volume scambiato tra due istanti della stessa seduta diviso la media delle 20 sedute prima nelle stesse ore."""
    import numpy as np
    S = SE.sedute(B)
    k = next((n for n, (x, y) in enumerate(S) if 0 <= da - int(B["t"][x]) < 14 * 3600), None)
    if k is None:
        return None

    def volume(x, y):
        t = B["t"][x:y] - B["t"][x]
        inizio = int(B["t"][S[k][0]])
        return float(B["v"][x:y][(t >= da - inizio) & (t < a - inizio)].sum())
    base = [v for v in (volume(x, y) for x, y in S[max(0, k - 20):k]) if v > 0]
    return volume(*S[k]) / float(np.mean(base)) if len(base) >= 10 else None


def prove_stop(B, sig, r, W, fine):
    """Il netto % della stessa operazione con ogni ampiezza dello stop che l'allenamento può scegliere (SE.APPRESI: 1,0, 1,1,
    1,2 e 1,3 volte quella della regola), con il target che paga lo stesso R:R netto."""
    _, base, passo, massimo = SE.APPRESI["stop"]
    spread, side = W["parametri"]["spread_pct"], 1 if sig["lato"] == "LONG" else -1
    previsto = sig["limite"] if sig["timing"].startswith("ATTENDI") else _f(r.get("prezzo")) or sig["limite"]
    una = abs(previsto - sig["stop"]) / previsto * 100 / (_f(r.get("stop_x")) or 1.0)
    out = []
    for k in range(round((massimo - base) / passo) + 1):
        stop = una * (base + k * passo)
        target = SE.target_minimo(stop, spread, _f(r.get("rr")) or 1.0)
        e = SE.esito_operazione(B, dict(sig, stop=previsto * (1 - side * stop / 100), target=previsto * (1 + side * target / 100)),
                                fine + SE.BAR, fino_a_chiusura=True, chiusura_ts=fine)
        out.append("" if e["rend_pct"] is None else f"{e['rend_pct'] - spread:.3f}")
    return " ".join(out)


def _esito_in_riga(r, e, W, oggi, B=None, ctx=None):
    """Scrive nella riga del registro l'esito, i suoi numeri netti e la realtà misurata tra l'ingresso e l'uscita. ctx: le barre a
    5 minuti di indici, settori, VIX, Treasury ed EUR/USD."""
    spread = W["parametri"]["spread_indici_pct" if r.get("motore") == HE.MOTORE else "spread_pct"]
    conto = W["dimensionamento"]["conto_esempio_eur"]
    ora_txt = lambda x: dt.datetime.fromtimestamp(x, CE.ROME).strftime("%H:%M") if x else ""          # noqa: E731
    r.update(esito=e["esito"], ora_ingresso=ora_txt(e["ora_ingresso"]), prezzo_ingresso=SE._r(e["prezzo_ingresso"], 5),
             data_uscita=r["data"] if e["ora_uscita"] else "", ora_uscita=ora_txt(e["ora_uscita"]),
             prezzo_uscita=SE._r(e["prezzo_uscita"], 5), rend_pct=SE._r(e["rend_pct"], 3), verificato_il=oggi.isoformat())
    if e["esito"] not in CHIUSI:
        return
    ingresso, leva, quota, ctx = e["prezzo_ingresso"], _f(r.get("leva")), _f(r.get("quota_pct")) or 0.0, ctx or {}
    da, a = e["ora_ingresso"], e["ora_uscita"]
    r.update(netto_pct=SE._r(e["rend_pct"] - spread, 3), mae_pct=SE._r(e["mae_pct"], 3), mfe_pct=SE._r(e["mfe_pct"], 3))
    if valuta_di(r) == "USD":
        prima, dopo = (MD.cambio_da_barre(ctx.get(MD.CAMBIO_EURUSD), x) for x in (da, a))
        if prima and dopo:
            r.update(cambio_ingresso=SE._r(prima["valore"], 5), cambio_uscita=SE._r(dopo["valore"], 5))
    if leva:
        in_euro = NT.netto_in_euro(e["rend_pct"] - spread, leva, _f(r.get("cambio_ingresso")), _f(r.get("cambio_uscita")))
        r.update(netto_leva_pct=SE._r(in_euro, 3), netto_eur=SE._r(NT.quota_euro(conto, quota, in_euro) - NT.commissioni(W), 2))
    r["netto_r"] = SE._r(netto(r) / (abs(_f(r["stop"]) / ingresso - 1) * 100 + spread), 3)
    r.update({k: SE._r(variazione_tra(ctx.get(sym), da, a), 3) for k, sym in (
        ("indice_dopo", r.get("indice_rif")), ("settore_dopo", r.get("settore_rif")), ("vix_dopo", MD.VIX), ("tnx_dopo", MD.TNX))},
        rvol_dopo=SE._r(rvol_tra(B, da, a) if B is not None else None, 2))


def verifica(righe, ora, W, fonte=None, log=print):
    """Verifica i casi intraday senza esito la cui seduta è chiusa. Ritorna quanti ne ha verificati."""
    da_fare, oggi = {}, ora.date()
    limite_vecchie = (oggi - dt.timedelta(days=55)).isoformat()       # oltre, Yahoo non dà più le barre a 5 minuti
    fatte = 0
    for r in intraday(righe):
        if r.get("esito") or not r.get("ts"):
            continue
        s = CE.seduta(dt.date.fromisoformat(r["data"]), r["mercato"])
        if r["data"] < limite_vecchie:
            r.update(esito="NON VERIFICABILE", verificato_il=oggi.isoformat())
            fatte += 1
        elif not s or s[1] <= ora:                                    # solo a seduta chiusa
            da_fare.setdefault(r["ticker"], []).append(r)
    if not da_fare:
        return fatte
    fonte = fonte or MD.FonteViva(log)
    dati = MD.in_parallelo(lambda s: fonte.barre5(s, ora), list(da_fare), worker=12)
    rif = {r.get(k) for lista in da_fare.values() for r in lista for k in ("indice_rif", "settore_rif")} - {None, ""}
    ctx = fonte.contesto(sorted(rif) + [MD.VIX, MD.TNX, MD.CAMBIO_EURUSD], ora)
    for tic, lista in da_fare.items():
        if tic not in dati:
            log(f"verifica {tic}: barre a 5 minuti non disponibili, riprovo domani")
            continue
        for r in lista:
            sig = {"lato": r["lato"], "ts": int(float(r["ts"])), "limite": _f(r["limite"]),
                   "valido_fino": int(float(r["valido_fino"] or 0)), "stop": _f(r["stop"]), "target": _f(r["target"]),
                   "timing": r.get("timing") or ""}
            if None in (sig["limite"], sig["stop"], sig["target"]) or not sig["valido_fino"] or not r["lato"]:
                r.update(esito="NON VERIFICABILE", verificato_il=oggi.isoformat())
                fatte += 1
                continue
            s = CE.seduta(dt.date.fromisoformat(r["data"]), r["mercato"])
            fine = s[1].timestamp() if s else sig["ts"] + 86400
            B = dati[tic][0]
            e = SE.esito_operazione(B, sig, fine + SE.BAR, fino_a_chiusura=True, chiusura_ts=fine)
            if e["esito"] == "IN CORSO":
                continue                                              # barre della chiusura non ancora disponibili
            if e["esito"] == "IN ATTESA":
                e["esito"] = "NON VERIFICABILE"
            _esito_in_riga(r, e, W, oggi, B, ctx)
            if e["esito"] in CHIUSI:
                r["prove_stop"] = prove_stop(B, sig, r, W, fine)
            fatte += 1
    return fatte


def verifica_ore(righe, ora, W, fonte=None, log=print):
    """Verifica le operazioni del motore di ogni ora già finite, sulle barre a 5 minuti del future. Ritorna quante ne ha verificate."""
    da_fare, oggi, fatte = {}, ora.date(), 0
    limite_vecchie = (oggi - dt.timedelta(days=55)).isoformat()
    for r in delle_ore(righe):
        if r.get("esito"):
            continue
        if r["data"] < limite_vecchie:
            r.update(esito="NON VERIFICABILE", verificato_il=oggi.isoformat())
            fatte += 1
        elif float(r["uscita_entro"]) <= ora.timestamp():
            da_fare.setdefault(r["ticker"], []).append(r)
    if not da_fare:
        return fatte
    fonte = fonte or MD.FonteViva(log)
    dati, ctx = MD.in_parallelo(lambda s: fonte.barre5(s, ora), list(da_fare)), fonte.contesto([MD.CAMBIO_EURUSD], ora)
    for tic, lista in da_fare.items():
        if tic not in dati:
            log(f"verifica {tic}: barre a 5 minuti non disponibili, riprovo domani")
            continue
        B = dati[tic][0]
        for r in lista:
            p = {"ts": int(float(r["ts"])), "esci_ts": int(float(r["uscita_entro"])), "lato": r["lato"], "prezzo": _f(r["prezzo"]), "stop": _f(r["stop"])}
            if not len(B["t"]) or int(B["t"][-1]) + SE.BAR < p["esci_ts"] - 600:
                continue                                              # barre dell'uscita non ancora disponibili
            _esito_in_riga(r, HE.esito(MD.al_livello_di(B, p["ts"] - HE.RITARDO_FUTURE), p, p["esci_ts"]), W, oggi, None, ctx)
            fatte += 1
    return fatte


def freno_ore(W, righe, oggi):
    """Il motore di ogni ora può mandare segnali? Lo decide il netto dei suoi casi dal vivo degli ultimi 60 giorni, mandati o solo
    osservati durante una pausa. Ritorna le modifiche (testo)."""
    da = (oggi - dt.timedelta(days=W["apprendimento"]["finestra_giorni"])).isoformat()
    x = [_f(r["netto_pct"]) for r in delle_ore(righe, chiuse=True) if dal_vivo(r) and r["data"] >= da and HE.GRUPPI.get(r["gruppo"], {}).get("manda")]
    n, media, prima = len(x), sum(x) / len(x) if x else 0.0, bool((W.get("ogni_ora") or {}).get("spento"))
    errore = math.sqrt(sum((v - media) ** 2 for v in x) / (n - 1) / n) if n > 1 else 0.0
    spento = n >= 20 and media < -FRENO * errore
    W["ogni_ora"] = {"spento": spento, "casi": n, "media_pct": round(media, 4), "aggiornata": oggi.isoformat()}
    if spento == prima:
        return []
    prova = f"{n} operazioni negli ultimi {W['apprendimento']['finestra_giorni']} giorni, in media {NT.pct(media, 3)} netto senza leva"
    W["storia"].append({"data": oggi.isoformat(), "chiave": "ogni_ora spento", "prima": prima, "dopo": spento, "prova": prova})
    return [f"segnali di ogni ora sugli indici {'FERMATI, li osservo soltanto' if spento else 'RIATTIVATI'} ({prova})"]


def verifica_idee(stato, memoria, ora, W, fonte, log=print):
    """Le idee del Quadro del mercato di oggi, come se si fosse entrati subito con lo stop-loss indicato e usciti all'orario del
    promemoria: [data, quante, in guadagno, somma % netta], o None se oggi non ce ne sono. Solo statistica: resta in bot_state.json."""
    if not stato["idee"]:
        return None
    dati = MD.in_parallelo(lambda s: fonte.barre5(s, ora), sorted({k.split()[0] for k in stato["idee"]}), worker=12)
    netti = []
    for k, d in stato["idee"].items():
        tic, lato = k.split()
        s = CE.seduta(ora.date(), d["mercato"])
        fine = (s[1] - dt.timedelta(minutes=NT.PROMEMORIA_MIN[d["mercato"]])).timestamp()
        if tic not in dati or s[1] > ora or d["ts"] > fine - 600:
            continue
        B, side = dati[tic][0], 1 if lato == "LONG" else -1
        tra = B["t"] + SE.BAR <= fine + 5
        e = SE.esito_operazione({n: v[tra] for n, v in B.items()}, {"lato": lato, "ts": d["ts"], "limite": d["prezzo"] * (1 + side * 0.02),
                                "valido_fino": d["ts"] + 900, "stop": d["stop"], "target": math.inf if side > 0 else 0.0, "timing": "ENTRA ORA"},
                                fine + 5, fino_a_chiusura=True, chiusura_ts=fine)
        if e["rend_pct"] is not None:
            netti.append(e["rend_pct"] - W["parametri"]["spread_pct"])
    if not netti:
        return None
    riga, da = [ora.date().isoformat(), len(netti), sum(1 for x in netti if x > 0), round(sum(netti), 3)], (ora.date() - dt.timedelta(days=60)).isoformat()
    memoria["idee"] = [x for x in memoria["idee"] if da <= x[0] != riga[0]] + [riga]
    log(f"idee del Quadro verificate: {riga[1]}, in guadagno {riga[2]}, somma netta {riga[3]:+.2f}%")
    return riga


def realta_lungo(r, dati):
    """La realtà di un investimento venduto, dalle candele giornaliere tra l'acquisto e la vendita: indice, settore, VIX,
    Treasury e volumi (media dei giorni dopo l'acquisto sulla media delle 20 sedute prima)."""
    import numpy as np
    da, a = (dt.date.fromisoformat(r[k]).toordinal() for k in ("data", "data_uscita"))

    def serie(sym):
        if sym not in dati:
            return None
        A, meta = dati[sym]
        return np.array([g.toordinal() for g in MD.date_di(A, meta)]), A

    def variazione(sym):
        x = serie(sym)
        if x is None:
            return None
        i, j = (int(np.searchsorted(x[0], g, side="right")) - 1 for g in (da, a))
        return (float(x[1]["c"][j]) / float(x[1]["c"][i]) - 1) * 100 if i >= 0 else None
    r.update({k: SE._r(variazione(sym), 3) for k, sym in (("indice_dopo", r.get("indice_rif")), ("settore_dopo", r.get("settore_rif")),
                                                          ("vix_dopo", MD.VIX), ("tnx_dopo", MD.TNX))})
    x = serie(r["ticker"])
    if x is not None:
        g, A = x
        prima, dopo = A["v"][g <= da][-20:], A["v"][(g > da) & (g <= a)]
        r["rvol_dopo"] = SE._r(float(dopo.mean() / prima.mean()), 2) if len(dopo) and len(prima) == 20 and prima.mean() > 0 else ""
        tr = np.maximum(A["h"][1:], A["c"][:-1]) - np.minimum(A["l"][1:], A["c"][:-1])
        tr = tr[g[1:] <= da][-14:]
        r["atr_pct"] = SE._r(float(tr.mean()) / _f(r["prezzo_ingresso"]) * 100, 2) if len(tr) == 14 else ""


def sfoltisci(righe, oggi):
    """Il registro delle ultime 90 sedute, oggi compresa: le righe più vecchie escono (un investimento conta dal giorno della
    vendita). I risultati restano in paper_portfolio.json, le righe tolte nella storia di Git."""
    da, sedute = oggi, int(CE.giorno_di_borsa(oggi))
    while sedute < SEDUTE_REGISTRO:
        da -= dt.timedelta(days=1)
        sedute += CE.giorno_di_borsa(da)
    return [r for r in righe if max(r.get("data") or "", r.get("data_uscita") or "") >= da.isoformat()]


# ---------------------------------------------------------------- 2. shadow trades

def scegli_ombre(righe, vicini, giorno):
    """Gli shadow trades di oggi: i 3 casi non inviati con lo score più alto, tra quelli fermati da un filtro (già nel registro) e i
    quasi-segnali tenuti da parte dalle scansioni (vicini, da sent_alerts_today.json). I quasi-segnali scelti entrano nel
    registro come «ombra»: si verificano e si raccontano, ma non contano per le penalità e le correzioni."""
    oggi = [r for r in intraday(righe) if r["data"] == giorno.isoformat()]
    visti, casi = {(r["ticker"], r["lato"]) for r in oggi}, scartati(oggi)
    if not any(r["inviato"] == "ombra" for r in oggi):            # altrimenti è un allenamento rifatto: la scelta è già nel registro
        casi += [r for r in vicini if (r["ticker"], r["lato"]) not in visti]
    scelti = sorted(casi, key=lambda r: -(_f(r["score"]) or 0))[:OMBRE]
    righe += [r for r in scelti if r["inviato"] == "ombra" and (r["ticker"], r["lato"]) not in visti]
    return scelti


def verdetto(r):
    """Il filtro che ha fermato un caso è stato provvidenziale o troppo timido? (testo per il report)"""
    if r.get("esito") not in CHIUSI:
        return "non ancora verificabile" if not r.get("esito") else "non sarebbe entrato: nessuna differenza"
    if netto(r) <= 0:
        return "filtro PROVVIDENZIALE, avrebbe perso"
    return "occasione persa per la pausa" if r["motivo"].startswith("segnali in pausa") else "filtro TROPPO TIMIDO, avrebbe guadagnato"


# ---------------------------------------------------------------- 3. penalità alle regole che perdono

def scartati(righe):
    """I casi intraday non inviati, osservati o quasi-segnali. Un titolo partito lo stesso giorno nella stessa direzione non è
    stato scartato, nemmeno se prima o dopo un filtro lo aveva fermato."""
    partiti = {(r["data"], r["ticker"], r["lato"]) for r in righe if r.get("inviato") == "sì"}
    return [r for r in intraday(righe) if r.get("inviato") != "sì" and (r["data"], r["ticker"], r["lato"]) not in partiti]


def casi_unici(righe, filtro=lambda r: True, ombre=False):
    """I casi intraday chiusi con un risultato netto, uno per titolo, direzione e giorno: quello inviato, se c'è, altrimenti il
    primo. I quasi-segnali («ombra») restano fuori, salvo ombre=True."""
    visti, out, quando = set(), [], lambda z: (z["data"], z["ora"], z["ticker"])
    for r in sorted(intraday(righe), key=lambda z: (z.get("inviato") != "sì", quando(z))):
        chiave = (r["data"], r["ticker"], r["lato"])
        if (r.get("esito") in CHIUSI and netto(r) is not None and chiave not in visti and (ombre or r.get("inviato") != "ombra")
                and filtro(r)):
            visti.add(chiave)
            out.append(r)
    return sorted(out, key=quando)


def penalita(W, righe, oggi):
    """Le penalità di ogni regola di ingresso, dai suoi casi degli ultimi 60 giorni, inviati e osservati: la più alta tra
    quella dei soli casi dal vivo e quella di tutti, simulati compresi. Ritorna l'elenco delle modifiche (testo)."""
    cfg = W["apprendimento"]
    da = (oggi - dt.timedelta(days=cfg["finestra_giorni"])).isoformat()
    modifiche, nuove = [], {}

    def misura(casi):
        """(penalità in punti, numero di casi, risultato medio in R)."""
        r = [_f(x["netto_r"]) for x in casi]
        n = len(r)
        media = sum(r) / n if n else 0.0
        if n < cfg["min_prove"]:
            return 0.0, n, media
        return cfg["penalita_max"] * min(1.0, max(0.0, -media / cfg["perdita_piena_r"])) * n / (n + cfg["peso_prove"]), n, media

    for nome in SE.REGOLE:
        della_regola = [r for r in righe if r.get("regola") == nome and r.get("data", "") >= da]
        vivi = casi_unici(della_regola, dal_vivo)
        punti, n, media = max(misura(casi_unici(della_regola)), misura(vivi), key=lambda z: z[0])
        nuove[nome] = {"punti": round(punti, 1), "casi": n, "dal_vivo": len(vivi), "media_r": round(media, 3),
                       "aggiornata": oggi.isoformat()}
        prima = float((W["penalita"].get(nome) or {}).get("punti") or 0)
        if round(prima, 1) != round(punti, 1):
            modifiche.append(f"regola {nome}: penalità {NT.num(prima, 1)} → {NT.num(punti, 1)} punti ({n} casi negli ultimi "
                             f"{cfg['finestra_giorni']} giorni, in media {NT.num(media, 2, True)}R)")
            W["storia"].append({"data": oggi.isoformat(), "chiave": f"penalita {nome}", "prima": prima, "dopo": round(punti, 1),
                                "prova": f"{n} casi, media {media:+.3f}R"})
    W["penalita"] = nuove
    return modifiche


# ---------------------------------------------------------------- 4. diagnosi delle perdite: previsione contro realtà

def smentite(r, contrarie=()):
    """Le ipotesi della previsione che la realtà ha smentito, nell'ordine di CAUSE: [(causa, che cosa è successo)].
    contrarie: titoli delle notizie critiche contrarie uscite tra l'ingresso e l'uscita."""
    lungo = r.get("motore") == "lungo termine"
    q, side, perso = INVERSIONE["lungo termine" if lungo else "intraday"], 1 if r["lato"] == "LONG" else -1, _f(r["netto_pct"])
    pct, out = NT.pct, []
    if perso > 0:                                                 # il titolo è andato bene: ha perso il dollaro
        return [("cambio", f"il titolo ha reso {pct(perso)} netto, ma il cambio EUR/{valuta_di(r)} è passato da {NT.num(_f(r['cambio_ingresso']), 4)} "
                 f"a {NT.num(_f(r['cambio_uscita']), 4)} e in euro il risultato è negativo")]
    if contrarie:
        out.append(("notizia", f"dopo l'ingresso è uscita la notizia «{contrarie[0][:120]}»"))
    if lungo:
        stop, atr = abs((_f(r["stop"]) or 0) / _f(r["prezzo_ingresso"]) - 1) * 100, _f(r.get("atr_pct"))
        if r["esito"].startswith("STOP") and atr and stop < 1.5 * atr:
            out.append(("stop", f"lo stop era a {pct(stop)[1:]} dal prezzo, meno di 1,5 movimenti giornalieri tipici (ATR {pct(atr)[1:]})"))
    else:
        larghi = [_f(x) for x in (r.get("prove_stop") or "").split()]
        if r["esito"] == "STOP" and larghi and (larghi[-1] > 0 or larghi[-1] - perso >= abs(perso) / 2):
            out.append(("stop", f"stop toccato, poi il prezzo è tornato indietro: con uno stop più largo avrebbe chiuso a {pct(larghi[-1])} netto"))
    contro = []
    for k, segno in (("indice", -side), ("settore", -side), ("vix", side)):
        x = _f(r.get(k + "_dopo"))
        if x is not None and segno * x >= q[k]:
            contro.append(f"{'VIX' if k == 'vix' else r[k + '_rif']} {pct(x)}")
    if side > 0 and (_f(r.get("tnx_dopo")) or 0) >= q["tnx"]:
        contro.append(f"rendimento del Treasury {pct(_f(r['tnx_dopo']))}")
    if contro:
        out.append(("mercato", "dopo l'ingresso il mercato si è girato: " + ", ".join(contro)))
    prima, dopo = 1.0 if lungo else _f(r.get("rvol")), _f(r.get("rvol_dopo"))
    if prima and dopo is not None and dopo < q["volumi"] * prima:
        out.append(("volumi", f"volumi scesi a {NT.num(dopo)} volte la media" + ("" if lungo else f" (all'ingresso erano {NT.num(prima)})")))
    if not out:
        mfe = _f(r.get("mfe_pct")) or 0.0
        out.append(("breakout", "il movimento atteso non è mai partito: a favore al massimo " + pct(mfe) if mfe < abs(perso) / 4 else
                    f"il movimento si è esaurito e girato: a favore fino a {pct(mfe)}, poi contro"))
    return out


def previsione_di(r):
    """Che cosa aveva previsto il bot all'ingresso, in poche parole."""
    if r.get("regola") == "BALZO":
        return f"dopo il balzo il titolo continua a salire per {IE.REGOLE['balzo_sedute']} sedute"
    if r.get("motore") == "lungo termine":
        return (f"tendenza al rialzo, {NT.pct(_f(r['forza_relativa']), 1).replace('%', ' punti')} sull'S&P 500 in 3 mesi, RSI 14 a "
                f"{NT.num(_f(r['rsi_ieri']), 1)}, target {NT.pct((_f(r['target']) / _f(r['prezzo_ingresso']) - 1) * 100, 1)}")
    rif = [f"{r[k + '_rif']} {NT.pct(_f(r[k + '_oggi']))}" for k in ("indice", "settore") if _f(r.get(k + "_oggi")) is not None]
    return (f"regola {r['regola']}, score {NT.punti(_f(r['score']))}, volume relativo {NT.num(_f(r['rvol']))}"
            + (f", dall'apertura {' e '.join(rif)}" if rif else ""))


def diagnosi(r, contrarie=()):
    """Scrive nella riga la causa principale e la diagnosi completa di una perdita; niente se il netto è positivo."""
    if netto(r) is None or netto(r) > 0:
        r.update(causa="", diagnosi="")
        return
    trovate = smentite(r, contrarie)
    r.update(causa=trovate[0][0], diagnosi=f"Previsione: {previsione_di(r)}. Realtà: {'; '.join(t for _, t in trovate)}. "
             f"Movimento massimo contro {NT.pct(-_f(r['mae_pct']))}, a favore {NT.pct(_f(r['mfe_pct']))}")


def notizie_dopo(r, fonte, ora, log=print):
    """I titoli delle notizie critiche contrarie uscite tra l'ingresso e l'uscita di un'operazione."""
    quando = lambda g, o: dt.datetime.strptime(f"{g} {o}", "%Y-%m-%d %H:%M").replace(tzinfo=CE.ROME)          # noqa: E731
    da, a = quando(r["data"], r["ora_ingresso"]), quando(r["data_uscita"], r["ora_uscita"])
    try:
        n = fonte.notizie(r["ticker"], r["nome"], ora, math.ceil((ora - da).total_seconds() / 3600))
    except Exception as e:
        log(f"notizie di {r['ticker']} non disponibili ({type(e).__name__}): la diagnosi va avanti senza")
        return []
    dopo = [x for x in (n or {}).get("titoli") or [] if da.timestamp() <= x["ts"] <= a.timestamp()]
    return SE.notizie_critiche({"titoli": dopo}, r["ticker"], r["nome"])["negative" if r["lato"] == "LONG" else "positive"]


def diagnostica(righe, ora, fonte, fonte_lungo=None, log=print):
    """La diagnosi di tutte le perdite chiuse che non ce l'hanno ancora. Le notizie si cercano solo per le operazioni inviate. I segnali
    di ogni ora restano fuori: vengono da un modello, non da una regola con volumi e breakout da controllare."""
    da_fare = [r for r in righe if (r.get("esito") in CHIUSI or r.get("motore") == "lungo termine") and r.get("motore") != HE.MOTORE
               and not r.get("diagnosi") and netto(r) is not None and netto(r) <= 0]
    lunghi = [r for r in da_fare if r.get("motore") == "lungo termine"]
    if lunghi:
        U = MD.carica_universo()
        for r in lunghi:
            r.update(indice_rif=IE.borsa_di(r["ticker"]).indice, settore_rif=MD.settore_rif(U, r["ticker"]) or "")
        servono = {r[k] for r in lunghi for k in ("ticker", "indice_rif", "settore_rif") if r[k]} | {MD.VIX, MD.TNX}
        dati = (fonte_lungo or IE.Fonte(log)).giornaliere(sorted(servono))
        for r in lunghi:
            realta_lungo(r, dati)
    for r in da_fare:
        diagnosi(r, notizie_dopo(r, fonte, ora, log) if r.get("inviato") == "sì" else ())
    return da_fare


# ---------------------------------------------------------------- 5. correzioni dei parametri

# Nome, decimali, unità e valore da sommare per scrivere ogni parametro corretto in un messaggio.
NOMI_PARAMETRI = {
    "rvol_min": ("volume relativo minimo", 2, "", 0), "malus_contesto": ("punti tolti se indice o settore non sono allineati", 0, "", 0),
    "stop_x": ("ampiezza dello stop", 1, " volte quella della regola", 0), "soglia_extra": ("soglia dello score", 0, "", SE.SOGLIE_UTENTE["moderato"]),
    "notizie_ore": ("notizie lette nelle ultime ore", 0, "", 0), "forza_min": ("forza relativa minima", 0, " punti", 0),
    "margine_mercato_pct": ("margine dell'indice di zona sulla media a 200 sedute", 0, "%", 0)}


def testo_modifica(chiave, prima, dopo):
    nome, d, unita, base = NOMI_PARAMETRI[chiave]
    return f"{nome} {NT.num(base + prima, d)} → {NT.num(base + dopo, d)}{unita}"


def passa(r, W, appresi):
    """True se un caso intraday del registro sarebbe un segnale anche con questi parametri: volume relativo e score."""
    side, piatto = 1 if r["lato"] == "LONG" else -1, W["parametri"]["indice_piatto_pct"]
    if (_f(r.get("rvol")) or 0) < appresi["rvol_min"] - 1e-9:
        return False
    fuori = any(x is not None and side * x < piatto for x in (_f(r.get("indice_oggi")), _f(r.get("settore_oggi"))))
    score = _f(r["score"]) - (_f(r.get("pt_contesto")) or 0.0) - (appresi["malus_contesto"] if fuori else 0)
    return score >= SE.soglie(dict(W, appresi=appresi), _f(r.get("vix")))[0]


def controprova(casi, W, chiave, prima, dopo):
    """Che cosa avrebbe fatto il passaggio di un parametro da `prima` a `dopo` sui casi chiusi degli ultimi giorni: (migliora?,
    spiegazione); None al posto di sì o no se ne avrebbe cambiati troppo pochi per capirlo (casi_controprova)."""
    minimo = W["apprendimento"]["casi_controprova_lungo" if chiave in W["appresi_lungo"] else "casi_controprova"]
    if chiave == "notizie_ore":
        return True, "sui casi passati non si può misurare"
    if chiave == "stop_x":
        _, base, passo, _ = SE.APPRESI["stop"]
        i, j = (round((x - base) / passo) for x in (prima, dopo))
        prove = [x for x in ((r.get("prove_stop") or "").split() for r in casi) if len(x) > max(i, j) and x[i] != x[j]]
        diff = sum(float(x[j]) - float(x[i]) for x in prove)
        return (diff > 0 if len(prove) >= minimo else None), (f"avrebbe cambiato {len(prove)} dei casi recenti, {NT.pct(diff)} netto in tutto"
                                                              + ("" if len(prove) >= minimo else f": ne servono almeno {minimo}"))
    if chiave in ("forza_min", "margine_mercato_pct"):
        colonna = {"forza_min": "forza_relativa", "margine_mercato_pct": "margine_sp200"}[chiave]
        tolti = [r for r in casi if prima <= (_f(r.get(colonna)) or 0) < dopo]
    else:
        ora_, poi = (dict(W["appresi"], **{chiave: x}) for x in (prima, dopo))
        tolti = [r for r in casi if passa(r, W, ora_) and not passa(r, W, poi)]
    somma = sum(netto(r) for r in tolti)
    prova = f"avrebbe fermato {len(tolti)} dei casi recenti, {NT.pct(somma)} netto in tutto"
    return (None, f"{prova}: ne servono almeno {minimo} per decidere") if len(tolti) < minimo else (somma < 0, prova)


def occasioni_mancate(casi, W, chiave, meno, dal):
    """I casi che un parametro corretto ha fermato e che con il valore `meno`, più largo di un passo, sarebbero stati segnali:
    (quanti hanno chiuso in guadagno dopo l'ultima modifica, il netto % di tutti, quanti in tutto)."""
    largo = dict(W["appresi"], **{chiave: meno})
    fermati = [r for r in casi if r.get("inviato") == "no" and all(x.startswith(FILTRI_APPRESI) for x in (r.get("motivo") or "").split("; "))
               and not passa(r, W, W["appresi"]) and passa(r, W, largo)]
    return sum(1 for r in fermati if netto(r) > 0 and float(r["ts"]) > dal), sum(netto(r) for r in fermati), len(fermati)


def _correggi_motore(W, ops, casi, tabella, dove, oggi):
    """Le correzioni di un motore: (modifiche, cause ripetute ma non corrette). ops: le ultime operazioni inviate, in ordine di
    tempo; casi: tutti i casi chiusi recenti, per la controprova."""
    cfg, appresi, dal = W["apprendimento"], W[dove], W.setdefault("appresi_dal", {})
    fatte, ferme, stasera = [], [], int(dt.datetime.combine(oggi, dt.time(23, 59), CE.ROME).timestamp())

    def cambia(chiave, nuovo, perche):
        prima, appresi[chiave] = appresi[chiave], round(nuovo, 4)
        dal[f"{dove}.{chiave}"] = stasera                         # da qui le ripetizioni si contano da capo
        fatte.append(f"{testo_modifica(chiave, prima, appresi[chiave])} ({perche})")
        W["storia"].append({"data": oggi.isoformat(), "chiave": chiave, "prima": prima, "dopo": appresi[chiave], "prova": perche})

    for causa, (chiave, base, passo, massimo) in tabella.items():
        nuove = [r for r in ops[-cfg["ultime_operazioni"]:] if r["_ts"] > dal.get(f"{dove}.{chiave}", 0)]
        volte, valore = sum(1 for r in nuove if r.get("causa") == causa), appresi[chiave]
        if volte >= cfg["ripetizioni"] and valore < massimo:
            nuovo = min(massimo, valore + passo)
            meglio, prova = controprova(casi, W, chiave, valore, nuovo)
            while meglio is None and chiave == "forza_min" and nuovo < massimo:      # si comprano i più forti: i primi passi sono vuoti
                nuovo += passo
                meglio, prova = controprova(casi, W, chiave, valore, nuovo)
            motivo = f"{CAUSE[causa]}, {volte} volte nelle ultime {len(nuove)} operazioni"
            if meglio:
                cambia(chiave, nuovo, f"{motivo}; {prova}")
            else:
                ferme.append(f"{motivo}: nessuna modifica, perché la correzione {prova}")
            continue
        if valore <= base or volte >= cfg["ripetizioni"]:
            continue
        meno = max(base, valore - passo)
        if len(nuove) >= cfg["operazioni_per_tornare"]:
            cambia(chiave, meno, f"in {len(nuove)} operazioni la causa «{CAUSE[causa]}» non si è ripetuta due volte")
        elif chiave in ("rvol_min", "malus_contesto", "soglia_extra"):
            perse, somma, quanti = occasioni_mancate(casi, W, chiave, meno, dal.get(f"{dove}.{chiave}", 0))
            if perse >= cfg["ripetizioni"]:
                prova = f"con il valore più largo i {quanti} casi recenti fermati avrebbero dato {NT.pct(somma)} netto in tutto"
                if somma > 0:
                    cambia(chiave, meno, f"filtro troppo timido, {perse} occasioni mancate; {prova}")
                else:
                    ferme.append(f"{perse} occasioni mancate per {NOMI_PARAMETRI[chiave][0]}: nessuna modifica, perché {prova}")
    return fatte, ferme


def correggi(W, righe, oggi):
    """Le correzioni di stasera ai parametri dei due motori: (modifiche, cause ripetute ma non corrette), come testo."""
    da = (oggi - dt.timedelta(days=W["apprendimento"]["finestra_giorni"])).isoformat()
    ts = lambda g, o: int(dt.datetime.strptime(f"{g} {o or '00:00'}", "%Y-%m-%d %H:%M").replace(tzinfo=CE.ROME).timestamp())          # noqa: E731
    casi = casi_unici(righe, lambda r: r["data"] >= da)
    ops = [dict(r, _ts=ts(r["data"], r["ora"])) for r in casi_unici(righe, lambda r: r.get("inviato") == "sì")]
    fatte, ferme = _correggi_motore(W, ops, casi, SE.APPRESI, "appresi", oggi)
    lunghi = sorted((dict(r, _ts=ts(r["data_uscita"], r["ora_uscita"])) for r in righe if r.get("motore") == "lungo termine"
                     and r.get("regola") != "BALZO" and netto(r) is not None), key=lambda r: r["_ts"])     # i parametri sono della tendenza
    f2, n2 = _correggi_motore(W, lunghi, lunghi, SE.APPRESI_LUNGO, "appresi_lungo", oggi)
    W["storia"] = W["storia"][-100:]
    SE.controlla_pesi(W)
    return fatte + ["investimenti: " + x for x in f2], ferme + ["investimenti: " + x for x in n2]


# ---------------------------------------------------------------- 6. testi: esiti e report serale

def valuta_di(r):
    if r.get("valuta"):
        return r["valuta"]
    return "USD" if (r.get("mercato") or MD.mercato_di(r.get("ticker") or "")) == "US" else "EUR"


def riga_esito(r, cambio=None):
    """L'esito di un caso in una riga di testo."""
    imp = lambda x: NT.importo(_f(x), valuta_di(r), cambio, (r.get("ticker") or "").startswith("^"))          # noqa: E731
    leva = f" {r['leva']}x" if r.get("leva") else ""
    base = f"- {r['ora']} {r['ticker']} LEVA {r['lato']}{leva}, {r['classe']} {NT.punti(_f(r['score']))}, regola {r['regola']}: "
    e = r.get("esito") or "da verificare"
    if e in CHIUSI:
        eur = _f(r.get("netto_eur"))
        return (base + f"ingresso {imp(r['prezzo_ingresso'])} alle {r['ora_ingresso']} → {e} alle {r['ora_uscita']} a "
                f"{imp(r['prezzo_uscita'])}. Netto {NT.pct(_f(r['netto_pct']))} sul sottostante"
                + (f", {NT.pct(_f(r['netto_leva_pct']), 1)} con la leva{' e il cambio' if r.get('cambio_uscita') else ''}, {NT.euro(eur)}"
                   if eur is not None else "")
                + f" (MAE {NT.pct(-_f(r['mae_pct']))}, MFE {NT.pct(_f(r['mfe_pct']))})"
                + (f" · {CAUSE[r['causa']]}" if r.get("causa") else ""))
    if e == "NON ESEGUITO":
        return base + "NON ESEGUITO, il prezzo di ingresso non è stato raggiunto in tempo"
    if e == "ANNULLATO":
        return base + "ANNULLATO prima dell'ingresso, prezzo dalla parte sbagliata del VWAP"
    return base + e


def riga_ora(r, cambio=None):
    """Un'operazione del motore di ogni ora in una riga di testo."""
    base = f"- {r['ora']} {r['nome']} LEVA {r['lato']} {r['leva']}x, {r['classe']}, atteso {NT.pct(_f(r['atteso_pct']), 3)}: "
    if r.get("esito") not in CHIUSI:
        return base + (r.get("esito") or "da verificare")
    eur = _f(r.get("netto_eur"))
    return (base + f"dalle {r['ora_ingresso']} alle {r['ora_uscita']}, {'STOP' if r['esito'] == 'STOP' else 'uscita a tempo'}. Netto "
            f"{NT.pct(_f(r['netto_pct']))} sull'indice, {NT.pct(_f(r['netto_leva_pct']), 1)} con la leva"
            f"{' e il cambio' if r.get('cambio_uscita') else ''}" + (f", {NT.euro(eur, d=2)}" if eur is not None else ""))


def bilancio(righe):
    """(casi chiusi, in guadagno netto, netto medio % senza leva, somma in euro) di un gruppo di righe."""
    c = casi_unici(righe, ombre=True) + delle_ore(righe, chiuse=True)
    netti = [netto(r) for r in c]
    return len(c), sum(1 for x in netti if x > 0), sum(netti) / len(c) if c else None, sum(_f(r.get("netto_eur")) or 0 for r in c)


def _riga_bilancio(nome, righe):
    n, k, media, somma = bilancio(righe)
    if not n:
        return f"{nome}: nessun caso chiuso"
    lo, hi = wilson(k, n)
    return (f"{nome}: {NT.quanti(n, 'caso chiuso', 'casi chiusi')}, in guadagno netto {k} ({NT.num(k / n * 100, 1)}%, Wilson 95% {NT.num(lo * 100, 1)}-"
            f"{NT.num(hi * 100, 1)}%), in media {NT.pct(media)} senza leva, totale {NT.euro(somma)}"
            + (" · CAMPIONE INSUFFICIENTE (N < 20)" if n < 20 else ""))


def correzioni_in_vigore(W):
    """I parametri che l'allenamento ha spostato dalla base, come testo."""
    out = []
    for dove, tabella in (("appresi", SE.APPRESI), ("appresi_lungo", SE.APPRESI_LUNGO)):
        for chiave, base, _, _ in tabella.values():
            if W[dove][chiave] != base:
                nome, d, unita, somma = NOMI_PARAMETRI[chiave]
                out.append(f"{nome} {NT.num(somma + W[dove][chiave], d)}{unita} (di base {NT.num(somma + base, d)})")
    out += [f"regola {k} con {NT.num(x['punti'], 1)} punti di penalità" for k, x in W["penalita"].items() if (x.get("punti") or 0) > 0]
    return "; ".join(out) or "nessuna, valgono le regole di base"


def riga_ombra(i, r):
    """Uno shadow trade in una riga: che cosa mancava, come sarebbe andato, se il filtro ha fatto bene."""
    prova = (f"{r['esito']}, netto {NT.pct(netto(r))} senza leva" if r.get("esito") in CHIUSI else r.get("esito") or "esito da verificare")
    return (f"{i}) {r['ora']} {r['ticker']} LEVA {r['lato']}, score {NT.punti(_f(r['score']), 1)}, regola {r['regola']}. Scartato perché: "
            f"{r['motivo'].replace('; ', ', ')} → {prova}: {verdetto(r)}")


def righe_avvisi(esiti, conto, commissioni=0.0):
    """Le righe del report sugli avvisi di crolli e salite: com'è finito ognuno e il conto degli ultimi giorni (crash_alerts.verifica).
    commissioni: gli euro dei due ordini, che non sono nelle percentuali."""
    if not esiti:
        return []
    out = [f"📣 AVVISI SU CROLLI E SALITE: {len(esiti)}. Con un 5x comprato a ogni avviso, tolto solo lo spread"
           + (f" (con 100 € togli anche {NT.euro(commissioni, False, 2)} di commissioni)" if commissioni else "") + ":"]
    out += [f"- {a['ticker']} {NT.pct(-CA.VERSO[a['lato']] * a['livello'], 0)} alle {a['ora']}, {a['lato'].capitalize()}{' (sconsigliato)' if a['classe'] == 'anomalo' else ''}: "
            f"{NT.pct(finale, 1)} a fine seduta, {NT.pct(meglio, 1)} nel punto migliore" for a, finale, meglio in esiti[:AVVISI_RIGHE]]
    out += [f"- e altri {len(esiti) - AVVISI_RIGHE}"] if len(esiti) > AVVISI_RIGHE else []
    for lato, classe in (("LONG", "normale"), ("LONG", "anomalo"), ("SHORT", "normale"), ("SHORT", "anomalo")):
        x = [r[3:] for r in conto if r[1:3] == [lato, classe]]
        if n := sum(r[0] for r in x):
            out.append(f"Ultimi {CA.GIORNI_CONTO} giorni, {'crolli' if lato == 'LONG' else 'salite'} {'normali' if classe == 'normale' else 'anomali' if lato == 'LONG' else 'anomale'}: "
                       f"{NT.quanti(n, 'avviso', 'avvisi')}, {sum(r[1] for r in x)} in guadagno a fine seduta, in media {NT.pct(sum(r[2] for r in x) / n, 1)}; nel punto migliore "
                       f"{NT.pct(sum(r[3] for r in x) / n, 1)}")
    return out


def report(oggi, righe, W, modifiche, ferme, conto=None, info="", cambio=None, simulata=False, ombre=(), idee=None, avvisi=()):
    """Il report serale: risultato netto del giorno in euro, perché delle perdite (previsione contro realtà), shadow trades,
    parametri aggiornati per domani. Conta solo i casi dal vivo (in una giornata simulata, quelli simulati). conto:
    paper_portfolio.riassunto(), None nelle simulazioni. cambio: EUR/USD del momento, per gli euro accanto ai dollari. idee: il
    risultato di verifica_idee(). avvisi: righe_avvisi()."""
    tutti = [r for r in righe if simulata or dal_vivo(r)]
    di_oggi = [r for r in intraday(tutti) if r.get("data") == oggi.isoformat()]
    inviati, osservati = [r for r in di_oggi if r.get("inviato") == "sì"], [r for r in scartati(di_oggi) if r.get("inviato") == "no"]
    venduti = [r for r in tutti if r.get("motore") == "lungo termine" and r.get("data_uscita") == oggi.isoformat()]
    ore = [r for r in delle_ore(tutti) if r.get("data") == oggi.isoformat() and r.get("inviato") == "sì"]
    out = [f"{NT.SERVIZIO} -> REPORT SERALE", f"{CE.GIORNI[oggi.weekday()].capitalize()} {oggi:%d/%m/%Y}"]
    netto_di = "RISULTATO NETTO DEL GIORNO" + (", commissioni comprese" if NT.commissioni(W) else "")
    if conto:
        o = conto["oggi"]
        out.append(f"{netto_di}: {NT.euro(sum(o.values()), d=2)}"
                   + (f" (azioni intraday {NT.euro(o['intraday'], d=2)}, indici a ogni ora {NT.euro(o['ogni ora'], d=2)}, investimenti venduti "
                      f"{NT.euro(o['lungo termine'], d=2)})"
                      if conto["chiuse_oggi"] else ", nessuna operazione chiusa"))
        out.append(NT.riga_conto(conto) + f" · da ieri sera {NT.euro(conto['da_ieri_eur'], d=2)}, contando anche gli investimenti ancora aperti")
    else:
        out.append(f"{netto_di} (simulato, conto di €{NT.num(W['dimensionamento']['conto_esempio_eur'], 0)}): "
                   + NT.euro(bilancio(inviati + ore)[3], d=2))
    out.append(f"⚡ AZIONI INTRADAY A LEVA: {NT.quanti(len(inviati), 'segnale inviato', 'segnali inviati')}")
    out += [riga_esito(r, cambio) for r in inviati]
    if osservati:
        out.append(_riga_bilancio(f"Casi osservati ma non inviati ({len(osservati)})", osservati))
    out.append(f"⚡ INDICI A OGNI ORA: {NT.quanti(len(ore), 'segnale inviato', 'segnali inviati')}"
               + (", motore fermato dal freno: lo osservo soltanto" if (W.get("ogni_ora") or {}).get("spento") else ""))
    out += [riga_ora(r, cambio) for r in ore]
    if idee:
        out.append(f"Idee del Quadro del mercato, solo da osservare: {NT.quanti(idee[1], 'verificata', 'verificate')}, {idee[2]} in guadagno, in media "
                   f"{NT.pct(idee[3] / idee[1])} netto senza leva")
    out += avvisi
    soldi = lambda r: None if _f(r.get("netto_eur")) is None else NT.euro(_f(r["netto_eur"]))          # noqa: E731
    out.append("🏛️ INVESTIMENTI VENDUTI: " + (", ".join(f"{r['ticker']} {r['esito']} {NT.pct(_f(r['netto_leva_pct']) or _f(r['netto_pct']))}"
                                                        + (f" ({soldi(r)})" if soldi(r) else "") for r in venduti) if venduti else "nessuno"))
    perdite = [r for r in inviati + venduti if r.get("causa")]
    out.append("PERCHÉ LE PERDITE, PREVISIONE CONTRO REALTÀ" + ("" if perdite else ": oggi nessuna operazione in perdita"))
    out += [f"- {r['ticker']} {soldi(r) or NT.pct(netto(r))}: {CAUSE[r['causa']].upper()}. {r['diagnosi']}" for r in perdite]
    conta = [sum(1 for r in casi_unici(osservati) if r.get("causa") == c) for c in CAUSE]
    if any(conta):
        out.append("Nei casi solo osservati: " + ", ".join(f"{CAUSE[c]} {n}" for c, n in zip(CAUSE, conta) if n))
    giorni = W["apprendimento"]["finestra_giorni"]
    da = (oggi - dt.timedelta(days=giorni)).isoformat()
    out.append(f"SHADOW TRADES, I {OMBRE} QUASI-SEGNALI SCARTATI PER POCO" + ("" if ombre else ": oggi nessuno"))
    out += [riga_ombra(i, r) for i, r in enumerate(ombre, 1)]
    fuori = scartati([r for r in tutti if r.get("data", "") >= da])
    if fuori:
        out.append(_riga_bilancio(f"Tutti gli scartati degli ultimi {giorni} giorni", fuori))
    out.append("PARAMETRI AGGIORNATI PER DOMANI" + ("" if modifiche else ": nessuna modifica. Una causa di errore, o un'occasione mancata, deve "
               f"ripetersi almeno {W['apprendimento']['ripetizioni']} volte"))
    out += ["- " + m for m in modifiche]
    out += ["- " + m for m in ferme]
    out.append("Correzioni in vigore: " + correzioni_in_vigore(W))
    recenti = [r for r in tutti if r.get("data", "") >= da and r.get("inviato") == "sì"]
    out.append(_riga_bilancio(f"Segnali sulle azioni inviati negli ultimi {giorni} giorni", intraday(recenti)))
    out.append(_riga_bilancio(f"Segnali di ogni ora inviati negli ultimi {giorni} giorni", delle_ore(recenti)))
    finti = 0 if simulata else sum(1 for r in casi_unici(righe, lambda r: not dal_vivo(r) and r["data"] >= da))
    if finti:
        out.append(f"(In memoria ci sono anche {finti} casi simulati prima dell'avvio: servono all'allenamento, non contano qui sopra.)")
    if info:
        out.append(info)
    out.append(NT.AVVERTENZA)
    return "\n".join(out)


def riassunto_simulazione(righe, giorno, W, cambio=None):
    """Il risultato di una giornata simulata, per il terminale: ogni segnale con ora, ingresso, esito e netto in euro."""
    conto = W["dimensionamento"]["conto_esempio_eur"]
    di_oggi = [r for r in intraday(righe) if r["data"] == giorno.isoformat()]
    inviati, osservati = [r for r in di_oggi if r.get("inviato") == "sì"], [r for r in scartati(di_oggi) if r.get("inviato") == "no"]
    esiti = {e: sum(1 for r in inviati if r.get("esito") == e) for e in CHIUSI + ("NON ESEGUITO", "ANNULLATO")}
    out = [f"\n=== RISULTATO DELLA SIMULAZIONE DEL {giorno:%d/%m/%Y} ===",
           f"Segnali che il bot avrebbe inviato: {len(inviati)}" + (" (" + ", ".join(f"{k} {n}" for k, n in esiti.items() if n) + ")" if inviati else "")]
    out += [riga_esito(r, cambio) for r in inviati]
    ore = [r for r in delle_ore(righe) if r["data"] == giorno.isoformat()]
    if ore:
        out.append(f"Segnali di ogni ora: {sum(1 for r in ore if r['inviato'] == 'sì')} sugli indici, più {sum(1 for r in ore if r['inviato'] == 'no')} solo osservati")
        out += [riga_ora(r, cambio) + ("" if r["inviato"] == "sì" else f" · non inviato perché: {r['motivo']}") for r in ore]
    out.append(_riga_bilancio(f"Totale su un conto di €{NT.num(conto, 0)}", inviati + [r for r in ore if r["inviato"] == "sì"]))
    if osservati:
        out.append(f"Casi che rispettavano una regola ma non sono stati inviati: {len(osservati)}")
        out += [riga_esito(r, cambio) + f" · non inviato perché: {r['motivo']}" for r in osservati]
    return "\n".join(out)


# ---------------------------------------------------------------- allenamento completo

def aggiorna_conto(righe, giorno, W):
    """Le operazioni intraday chiuse entrano nel conto di prova, con il saldo di stasera. Ritorna i numeri per il report."""
    attivi, P = IE.carica()["attivi"], PP.carica(giorno)
    chiuse = [r for r in casi_unici(righe) + delle_ore(righe, chiuse=True) if r.get("inviato") == "sì" and dal_vivo(r)]
    PP.chiudi_intraday(P, attivi, sorted(chiuse, key=lambda r: (r["data"], r["ora_ingresso"])), giorno, NT.commissioni(W))
    PP.segna_saldo(P, attivi, giorno)
    PP.salva(P)
    return PP.riassunto(P, attivi, giorno)


def prepara_domani(ora, log=print):
    """Rinfresca l'universo per domani e ritorna la riga del report."""
    try:
        U = MD.prepara_universo(ora, log, componenti=True, screener=False)
        if MD.aggiorna_settori(U, MD.simboli_universo(U, con_screener=False), log):
            MD.salva_universo(U)
        comp = (U.get("componenti") or {}).get("indici") or {}
        date = [d.get("data_prec") for d in ((U.get("statistiche") or {}).get("titoli") or {}).values()
                if isinstance(d, dict) and d.get("data_prec")]
        ultima = f"{dt.date.fromisoformat(max(date)):%d/%m/%Y}" if date else "dato non disponibile"
        return (f"Universo per domani: {len(MD.simboli_universo(U, con_screener=False))} titoli ("
                + ", ".join(f"{k} {len(v)}" for k, v in comp.items()) + f", altri della zona euro {len(MD.altri_europei(U))}), "
                f"statistiche alla chiusura del {ultima}.")
    except Exception as e:
        info = f"Universo per domani non aggiornato ({type(e).__name__}): resta quello di oggi."
        log(info)
        return info


def impara(righe, W, giorno):
    """Penalità e correzioni di stasera in W: (modifiche, cause ripetute ma non corrette)."""
    modifiche = penalita(W, righe, giorno) + freno_ore(W, righe, giorno)
    fatte, ferme = correggi(W, righe, giorno)
    return fatte + modifiche, ferme


def allena(ora, forza=False, storico=False, fonte=None, fonte_lungo=None, log=print):
    giorno = ora.date()
    if not forza and not CE.giorno_di_borsa(giorno):
        log(f"{giorno:%d/%m/%Y}: borse chiuse, niente allenamento")
        return 0
    if not forza and CE.memoria()["ultimo_allenamento"] == giorno.isoformat():
        log("allenamento già fatto oggi")
        return 0
    t0 = time.time()
    log(f"== allenamento serale {ora:%d/%m/%Y %H:%M}{' (dati storici)' if storico else ''}")
    fonte = fonte or (MD.FonteStorica(giorno, log) if storico else MD.FonteViva(log))
    W, righe, stato = SE.carica_pesi(), sfoltisci(SE.leggi_registro(), giorno), NT.carica_stato(giorno)
    ombre = scegli_ombre(righe, list(stato["ombre"].values()), giorno)
    log(f"casi verificati: {verifica(righe, ora, W, fonte, log)}, di ogni ora: {verifica_ore(righe, ora, W, fonte, log)}")
    memoria = CE.memoria()
    trovate = verifica_idee(stato, memoria, ora, W, fonte, log)
    avvisi = CA.verifica(stato, memoria, ora, fonte, log)
    log(f"perdite con la diagnosi: {len(diagnostica(righe, ora, fonte, fonte_lungo, log))}")
    conto = None if storico else aggiorna_conto(righe, giorno, W)
    SE.scrivi_registro(righe)
    modifiche, ferme = impara(righe, W, giorno)
    CE.scrivi_json(SE.PESI_FILE, W)
    for m in modifiche:
        log("imparato: " + m)
    info, cambio = "" if storico else prepara_domani(ora, log), None
    if any(r.get("data") == giorno.isoformat() and r.get("inviato") == "sì" and valuta_di(r) == "USD" for r in intraday(righe)):
        cambio = NT.cambio_del_momento(stato, fonte.cambio, ora, log)
    if not NT.invia(report(giorno, righe, W, modifiche, ferme, conto, info, cambio, simulata=storico, ombre=ombre, idee=trovate,
                           avvisi=righe_avvisi(avvisi, memoria["crolli"], NT.commissioni(W))), log=log):
        log("report serale non inviato: i risultati restano nel registro")
    CE.ricorda(ultimo_allenamento=giorno.isoformat(), idee=memoria["idee"], crolli=memoria["crolli"])
    log(f"(allenamento completato in {time.time() - t0:.1f} s)")
    return 0


def main(argv):
    ora, simulata = CE.ora_corrente()
    return allena(ora, forza="--forza" in argv, storico=simulata)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
