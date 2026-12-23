"""Motore «di ogni ora»: S&P 500 e Nasdaq 100, LEVA LONG o LEVA SHORT per al massimo 3 ore, dalle 10:00 alle 20:30 di Roma.

Le tre regole sulle azioni (signal_engine.py) valgono solo in certe fasce orarie. Questo motore copre tutte le altre: ogni mezz'ora
un modello prevede il movimento delle 3 ore dopo dei due indici americani, attraverso i loro future (ES=F e NQ=F), che
scambiano anche quando New York è chiusa. Se il guadagno atteso dell'indice più forte arriva alla soglia parte un segnale.

Il modello (hourly_model.json): 100 piccoli alberi di regressione allenati su barre a 5 minuti dal 2005 al 2020 di S&P 500, Nasdaq 100
e Russell 2000. Guarda 24 misure, tutte in volatilità giornaliere: gap, ultimi giorni, distanza dalle medie a 20, 50 e 200 sedute,
movimento dall'apertura delle 9:00 e dall'apertura di New York, ultima ora, posizione tra minimo e massimo, ora del giorno.
Il calcolo è in Python puro: sul server non serve nessuna libreria di apprendimento.

Che cosa dicono le prove (GRUPPI, «prova»), decidendo ogni mezz'ora, con l'ingresso 10-15 minuti dopo i dati, una posizione alla
volta, lo stop e l'uscita di qui sotto, al netto di uno spread dello 0,02%:
- 2009-2020, ogni anno con un modello allenato solo sugli anni prima: in media un guadagno minuscolo, 6 anni positivi su 12;
- agosto 2024 - dicembre 2026, mai visti dal modello: positivo, ma con un errore grande quasi quanto il guadagno.
È un margine molto più piccolo di quello delle regole sulle azioni: le commissioni di due ordini possono mangiarlo tutto. I segnali
non arrivano a ogni ora di ogni giorno: nel secondo periodo ce n'era almeno uno nel 38% delle sedute, di solito con New York aperta.
Lo stesso metodo su DAX ed Euro Stoxx 50 non ha dato niente, e sulle azioni a ogni ora ha perso circa lo spread: per questo qui non
ci sono. L'oro (GC=F) è in pareggio: il bot lo osserva e lo registra, ma non manda segnali.

Un segnale, dall'inizio alla fine:
- ingresso subito, valido 10 minuti; FORTE (leva fino a 5x) o MODERATO (fino a 3x) secondo il guadagno atteso; quota dell'8% del
  conto; con lo scudo di liquidità al massimo 3x;
- stop-loss a una volatilità giornaliera (circa l'1% dell'indice);
- uscita dopo 3 ore, al massimo alle 21:50, o 30 minuti prima di una decisione sui tassi: il bot scrive CHIUDI ORA;
- niente segnali nei festivi e nelle mezze sedute di New York, con i segnali in pausa (/pausa) o sospesi dal circuit breaker, dopo
  due stop-loss di questo motore nella stessa giornata, o se dal vivo sta perdendo (freno dell'allenamento serale).

I dati dei future su Yahoo arrivano con 10 minuti di ritardo: è già contato nelle prove ed è scritto in ogni messaggio.

Uso:  python3 hourly_engine.py     le previsioni di adesso, senza mandare niente
"""
import datetime as dt
import json
import math
import os
import sys
import traceback

import cloud_entrypoint as CE
import market_discovery as MD
import notifier as NT
import signal_engine as SE

MOTORE = "ogni ora"
MODELLO_FILE = "hourly_model.json"
BAR = 300
MINUTI = 780                                 # la giornata del modello: dalle 9:00 alle 22:00 di Roma
BARRE = MINUTI // 5
STORIA = 201                                 # sedute passate che servono (media a 200 sedute)
ORE = 3                                      # l'orizzonte del modello e la durata massima di un'operazione
OGNI = 30                                    # una decisione ogni mezz'ora
PRIMA, ULTIMA = dt.time(10, 0), dt.time(20, 30)
CHIUSURA = dt.time(21, 50)                   # nessuna operazione aperta dopo quest'ora
DURATA_MIN = 60                              # se prima dell'uscita restano meno minuti di così non si entra
VALIDITA_MIN = 10
RITARDO_MAX_MIN = 25                         # dati più vecchi: nessuna decisione
RITARDO_FUTURE = 600                         # secondi: su Yahoo i prezzi dei future sono di 10 minuti prima
STOP_SIGMA = 1.0
MISURE = ("gap", "ieri", "sett", "sma20", "sma50", "sma200", "sigma", "sigma_rel", "mossa", "mossa_rumore", "ret1h", "ret2h",
          "twap", "posizione", "ampiezza", "fatto", "restano", "ny_gap", "ny_mossa", "ny_rumore", "ny_twap", "ny_posizione",
          "ny_minuti", "ny_prima")
# simboli: future di Yahoo → (nome, indice in tempo reale quando New York è aperta). soglia, forte: guadagno atteso minimo in %.
# manda: False = solo osservazione. prova: (periodo, operazioni, per settimana, % in guadagno, media %), netto dello spread.
GRUPPI = {
    "INDICI USA": {"modello": "indici", "soglia": 0.04, "forte": 0.05, "manda": True,
                   "simboli": {"ES=F": ("S&P 500", "^GSPC"), "NQ=F": ("Nasdaq 100", "^NDX")},
                   "prova": (("2009-2020", 3296, 5.9, 50.2, 0.0109), ("agosto 2024 - dicembre 2026, mai visti dal modello", 278, 3.6, 58.6, 0.0591))},
    "ORO": {"modello": "oro", "soglia": 0.07, "forte": 0.07, "manda": False,
            "simboli": {"GC=F": ("Oro", None)},
            "prova": (("2009-2020", 1442, 2.5, 49.4, 0.0023), ("agosto 2024 - dicembre 2026, mai visti dal modello", 152, 1.9, 46.1, 0.0680))},
}
NOMI = {s: n for g in GRUPPI.values() for s, (n, _) in g["simboli"].items()}


# ---------------------------------------------------------------- modello

def carica_modello():
    with open(os.path.join(CE.HERE, MODELLO_FILE), encoding="utf-8") as fh:
        J = json.load(fh)
    if tuple(J["misure"]) != MISURE or J["ore"] != ORE:
        raise ValueError(f"{MODELLO_FILE} non corrisponde alle misure di questo programma")
    return J["modelli"]


def prevedi(modello, x):
    """Il rendimento atteso nelle prossime 3 ore, in volatilità giornaliere. x: le misure in ordine; nan = non c'è ancora."""
    import numpy as np
    x, somma = np.asarray(x, dtype=np.float32).tolist(), modello["base"]          # la stessa precisione dell'allenamento
    for albero in modello["alberi"]:
        nodo = albero[0]
        while len(nodo) > 1:                                      # [misura, soglia, sinistra, destra, a sinistra se manca]
            v = x[nodo[0]]
            nodo = albero[nodo[2] if (nodo[4] if v != v else v <= nodo[1]) else nodo[3]]
        somma += nodo[0]
    return somma


# ---------------------------------------------------------------- misure

def giornate(B, passo=BAR):
    """Le barre tra le 9 e le 22 di Roma dei giorni feriali: {data: {numero della barra dalle 9: (o, h, l, c)}}."""
    out, minuti = {}, passo // 60
    for t, o, h, l, c in zip(B["t"].tolist(), B["o"].tolist(), B["h"].tolist(), B["l"].tolist(), B["c"].tolist()):
        q = dt.datetime.fromtimestamp(t, CE.ROME)
        m = q.hour * 60 + q.minute - 540
        if 0 <= m < MINUTI and q.weekday() < 5:
            out.setdefault(q.date(), {})[m // minuti] = (o, h, l, c)
    return out


def riempi(g, n):
    """Le prime n barre di una giornata senza buchi (dove manca una barra vale l'ultimo prezzo): liste o, h, l, c. None se è vuota."""
    prime = [k for k in g if k < n]
    if not prime:
        return None
    ultimo, out = g[min(prime)][0], ([], [], [], [])
    for k in range(n):
        b = g.get(k) or (ultimo,) * 4
        for lista, x in zip(out, b):
            lista.append(x)
        ultimo = b[3]
    return out


def completa(g, n, bordo):
    """Una seduta passata vale se ha almeno l'80% delle barre e scambi nelle prime e nelle ultime `bordo` barre."""
    return (len(g) >= 0.8 * n and any(k in g for k in range(bordo)) and any(k in g for k in range(n - bordo, n)))


def apertura_ny(giorno):
    """La barra a 5 minuti (dalle 9 di Roma) in cui apre New York: 78 alle 15:30, 66 nelle settimane di ora legale sfasata."""
    q = dt.datetime.combine(giorno, dt.time(9, 30), CE.NEW_YORK).astimezone(CE.ROME)
    return (q.hour * 60 + q.minute - 540) // 5


def _std(x):
    m = sum(x) / len(x)
    return math.sqrt(sum((v - m) ** 2 for v in x) / len(x))


def _media(x):
    return sum(x) / len(x)


def misura(B5, B60, giorno):
    """Le 24 misure del modello con le barre concluse di `giorno`: (lista, volatilità giornaliera in %, ultimo prezzo). B5: barre a 5
    minuti di almeno 15 sedute, l'ultima fino ad adesso; B60: barre a 60 minuti di almeno 201 sedute. None se i dati non bastano."""
    ore = giornate(B60, 3600)
    passate = [riempi(ore[d], MINUTI // 60) for d in sorted(ore) if d < giorno and completa(ore[d], MINUTI // 60, 1)]
    cinque = giornate(B5)
    oggi = cinque.get(giorno)
    prima = [d for d in sorted(cinque) if d < giorno and completa(cinque[d], BARRE, 3)][-14:]
    if len(passate) < STORIA or not oggi or len(prima) < 14:
        return None
    dc = [g[3][-1] for g in passate]
    r = [b / a - 1 for a, b in zip(dc, dc[1:])]
    y, sg, sl = dc[-1], _std(r[-20:]), _std(r[-120:])
    e = max(oggi)
    O, H, L, C = riempi(oggi, e + 1)
    A, q, nan = O[0], C[e], math.nan
    if e < 2 or sg <= 0 or abs(A / y - 1) > 0.15:
        return None
    vecchie = {d: riempi(cinque[d], BARRE) for d in prima}
    alto, basso = max(H), min(L)
    tipico = _media([(h + l + c) / 3 for h, l, c in zip(H, L, C)])
    rumore = _media([abs(g[3][e] / g[0][0] - 1) for g in vecchie.values()])
    minuti = 5.0 * (e + 1)
    x = [(A / y - 1) / sg, r[-1] / sg, (y / dc[-6] - 1) / sg, *((y / _media(dc[-w:]) - 1) / sg for w in (20, 50, 200)), sg * 100, sg / sl,
         (q / A - 1) / sg, (q / A - 1) / max(rumore, 1e-5), (q / (C[e - 12] if e >= 12 else A) - 1) / sg,
         (q / (C[e - 24] if e >= 24 else A) - 1) / sg, (q / tipico - 1) / sg, (q - basso) / (alto - basso) if alto > basso else 0.5,
         (alto - basso) / q / sg, minuti / MINUTI, (MINUTI - minuti) / 60]
    b = apertura_ny(giorno)
    if e < b:
        return x + [nan] * 7, sg * 100, q
    a, m = O[b], e - b
    alto, basso = max(H[b:]), min(L[b:])
    tipico = _media([(h + l + c) / 3 for h, l, c in zip(H[b:], L[b:], C[b:])])
    da_ny = [abs(g[3][k + m] / g[0][k] - 1) for d, g in vecchie.items() for k in [apertura_ny(d)] if k + m < BARRE]
    x += [(a / y - 1) / sg, (q / a - 1) / sg, (q / a - 1) / max(_media(da_ny), 1e-5) if da_ny else nan, (q / tipico - 1) / sg,
          (q - basso) / (alto - basso) if alto > basso else 0.5, 5.0 * (m + 1) / 60, (a / A - 1) / sg]
    return x, sg * 100, q


def concluse(B, fino):
    """Le barre a 5 minuti finite entro `fino` (epoch)."""
    k = B["t"] + BAR <= fino + 5
    return {n: v[k] for n, v in B.items()}


def previsioni(fonte, ora, modelli, simboli=None, log=print):
    """La previsione di adesso per ogni future: {simbolo: {"atteso" % in 3 ore, "sigma" %, "prezzo", "ts" del dato, "oggi" % dalle 9,
    "ora" % nell'ultima ora, "sma50" % dalla media a 50 sedute}}. I simboli senza dati freschi restano fuori."""
    simboli = simboli or list(NOMI)
    cinque = MD.in_parallelo(lambda s: fonte.barre5(s, ora), simboli)
    sessanta = MD.in_parallelo(lambda s: fonte.barre60(s, ora), simboli)
    out = {}
    for g in GRUPPI.values():
        for s in g["simboli"]:
            if s not in cinque or s not in sessanta:
                if s in simboli:
                    log(f"ogni ora: dati di {s} non disponibili")
                continue
            B, meta = cinque[s]
            scambio = 0 if fonte.storico else int(meta.get("regularMarketTime") or 0)
            B = concluse(B, min(ora.timestamp(), scambio or ora.timestamp()))
            fino = int(B["t"][-1]) + BAR if len(B["t"]) else 0
            if ora.timestamp() - fino > RITARDO_MAX_MIN * 60:
                log(f"ogni ora: dati di {s} fermi alle {dt.datetime.fromtimestamp(fino, CE.ROME):%d/%m %H:%M}")
                continue
            trovate = misura(B, sessanta[s], ora.date())
            if not trovate:
                log(f"ogni ora: storia di {s} troppo corta per una previsione")
                continue
            x, sigma, q = trovate
            v = dict(zip(MISURE, x))
            out[s] = {"atteso": prevedi(modelli[g["modello"]], x) * sigma, "sigma": sigma, "prezzo": q, "ts": fino,
                      "oggi": v["mossa"] * sigma, "ora": v["ret1h"] * sigma, "sma50": v["sma50"] * sigma}
    return out


# ---------------------------------------------------------------- decisione

def mezzora(ora):
    """L'orario della decisione che vale adesso ("14:30"), o None prima delle 10:00 e dalle 21:00 in poi."""
    q = ora.replace(minute=ora.minute - ora.minute % OGNI, second=0, microsecond=0)
    return f"{q:%H:%M}" if PRIMA <= q.time() <= ULTIMA else None


def uscita_prevista(ora):
    """Quando chiudere un'operazione aperta adesso: dopo 3 ore, alle 21:50 o 30 minuti prima di una decisione sui tassi."""
    fine = min(ora + dt.timedelta(hours=ORE), dt.datetime.combine(ora.date(), CHIUSURA, CE.ROME))
    for _, q in SE.annunci_tassi(ora.date()):
        if ora < q:
            fine = min(fine, q - dt.timedelta(minutes=30))
    return fine


def fermo_oggi(giorno):
    """Perché quel giorno il motore sta fermo (testo), o stringa vuota: servono New York e Scalable Capital aperte fino a sera."""
    if not CE.seduta(giorno, "US") or giorno in CE.mezze_sedute_usa(giorno.year):
        return "New York è chiusa o fa mezza seduta"
    banco = CE.scalable(giorno)
    return "" if banco and banco[1].time() > CHIUSURA else "Scalable Capital è chiusa o chiude prima"


def impedimenti(ora, stato, W):
    """Perché adesso non può partire un segnale (testo), o stringa vuota."""
    if fermo_oggi(ora.date()):
        return fermo_oggi(ora.date())
    if any(abs((q - ora).total_seconds()) <= 1800 for _, q in SE.annunci_tassi(ora.date())):
        return "scudo eventi macro: decisione sui tassi entro 30 minuti"
    if (uscita_prevista(ora) - ora).total_seconds() < DURATA_MIN * 60:
        return "resta meno di un'ora prima dell'uscita"
    if stato.get("pausa"):
        return "segnali in pausa"
    if stato.get("sospeso"):
        return "circuit breaker: nuovi segnali sospesi fino a domani"
    if sum(1 for x in memoria_del_giorno(stato)["chiuse"] if x.get("esito") == "STOP" and x.get("inviato")) >= W["filtri"]["stop_di_fila_max"]:
        return "due stop-loss di questo motore oggi: si riparte domani"
    if (W.get("ogni_ora") or {}).get("spento"):
        return "freno dell'allenamento: dal vivo questo motore sta perdendo"
    return ""


def memoria_del_giorno(stato):
    """La parte di sent_alerts_today.json di questo motore: decisioni prese, previsioni, operazioni aperte e chiuse."""
    m = stato.setdefault("ogni_ora", {})
    for k, v in (("decisioni", {}), ("previsioni", {}), ("aperte", {}), ("chiuse", [])):
        m.setdefault(k, v)
    return m


def proposta(gruppo, prev, ora, W):
    """L'operazione da fare adesso in un gruppo, o None se nessuna previsione arriva alla soglia."""
    g, par = GRUPPI[gruppo], W["parametri"]
    scelte = [(abs(prev[s]["atteso"]), s) for s in g["simboli"] if s in prev]
    if not scelte or max(scelte)[0] < g["soglia"]:
        return None
    forza, sym = max(scelte)
    p, side = prev[sym], 1 if prev[sym]["atteso"] > 0 else -1
    classe, scudo = "FORTE" if forza >= g["forte"] else "MODERATO", SE.scudo_liquidita(ora.date(), "US", None, W)
    stop_pct, spread = STOP_SIGMA * p["sigma"], par["spread_indici_pct"]
    leva = SE.leva_massima(SE.leva_tetto(classe, W, scudo), stop_pct + spread, W)
    if leva is None:
        return None
    return {"gruppo": gruppo, "ticker": sym, "nome": g["simboli"][sym][0], "lato": "LONG" if side > 0 else "SHORT", "classe": classe,
            "ora": f"{ora:%H:%M}", "ts": int(ora.timestamp()), "esci_ts": int(uscita_prevista(ora).timestamp()), "leva": leva,
            "quota_pct": W["dimensionamento"]["indice_pct"], "atteso": round(p["atteso"], 4), "sigma": round(p["sigma"], 4),
            "stop_pct": round(stop_pct, 4), "prezzo": round(p["prezzo"], 4), "prezzo_ts": p["ts"],
            "stop": round(p["prezzo"] * (1 - side * stop_pct / 100), 4), "oggi": round(p["oggi"], 4), "ultima_ora": round(p["ora"], 4),
            "sma50": round(p["sma50"], 3), "scudo": (scudo or {}).get("motivo") or "", "ingresso": None}


def riga_registro(p, inviato, motivo, origine):
    """La riga di predictions_log.csv di un'operazione: l'ingresso è l'apertura della prima barra dopo il messaggio."""
    side = 1 if p["lato"] == "LONG" else -1
    return {**dict.fromkeys(SE.COLONNE, ""), "data": f"{dt.datetime.fromtimestamp(p['ts'], CE.ROME):%Y-%m-%d}", "ora": p["ora"], "ts": p["ts"],
            "origine": origine, "motore": MOTORE, "ticker": p["ticker"], "nome": p["nome"], "mercato": "US", "valuta": "USD",
            "gruppo": p["gruppo"], "lato": p["lato"], "classe": p["classe"], "atteso_pct": p["atteso"], "inviato": "sì" if inviato else "no",
            "motivo": motivo, "regola": "OGNI ORA " + p["gruppo"], "atr_pct": round(p["sigma"], 3), "timing": "ENTRA ORA", "prezzo": p["prezzo"],
            "limite": round(p["prezzo"] * (1 + side * 0.02), 4), "valido_fino": p["ts"] + VALIDITA_MIN * 60, "uscita_entro": p["esci_ts"],
            "stop": p["stop"], "leva": p["leva"], "quota_pct": p["quota_pct"], "scudo": p["scudo"]}


def esito(B, p, adesso):
    """L'operazione p sulle barre a 5 minuti B fino ad `adesso` (epoch), come SE.esito_operazione: ingresso all'apertura della prima
    barra dopo il messaggio, poi stop-loss oppure uscita all'ora prevista."""
    giorno = dt.datetime.fromtimestamp(p["ts"], CE.ROME).date()
    da = dt.datetime.combine(giorno, dt.time(9, 0), CE.ROME).timestamp()
    finita = adesso >= p["esci_ts"]
    k = (B["t"] >= da) & (B["t"] + BAR <= min(adesso, p["esci_ts"]) + 5)
    side = 1 if p["lato"] == "LONG" else -1
    sig = {"lato": p["lato"], "ts": p["ts"], "limite": p["prezzo"] * (1 + side * 0.02), "valido_fino": p["ts"] + VALIDITA_MIN * 60,
           "stop": p["stop"], "target": math.inf if side > 0 else 0.0, "timing": "ENTRA ORA"}
    return SE.esito_operazione({n: v[k] for n, v in B.items()}, sig, min(adesso, p["esci_ts"]) + 5, fino_a_chiusura=finita, chiusura_ts=p["esci_ts"])


# ---------------------------------------------------------------- un giro

def _segui(m, fonte, ora, cambio, W, stato, log):
    """Le operazioni aperte: stop-loss toccato o ora di uscita arrivata (3 minuti prima, perché i giri sono ogni 5)."""
    adesso = ora.timestamp()
    dati = MD.in_parallelo(lambda s: fonte.barre5(s, ora), sorted({p["ticker"] for p in m["aperte"].values()}))
    for gruppo, p in list(m["aperte"].items()):
        B, meta = dati.get(p["ticker"]) or (None, {})
        B = MD.al_livello_di(B, p["ts"] - RITARDO_FUTURE) if B is not None else None
        fino = min(adesso, int(meta.get("regularMarketTime") or adesso)) if not fonte.storico else adesso
        e = esito(concluse(B, fino), p, min(fino, p["esci_ts"] - 1)) if B is not None else {"esito": "IN ATTESA", "prezzo_ingresso": None}
        if e["prezzo_ingresso"]:
            p["ingresso"] = round(e["prezzo_ingresso"], 4)
        if B is not None and len(B["t"]):
            p["ultimo"] = round(float(concluse(B, fino)["c"][-1]), 4)
        tipo = "STOP" if e["esito"] == "STOP" else "TEMPO" if adesso >= p["esci_ts"] - 180 else None
        if not tipo:
            continue
        if p["inviato"] and not NT.invia(NT.testo_ora_chiudi(p, tipo, ora, cambio, W), log=log):
            continue
        del m["aperte"][gruppo]
        m["chiuse"].append({"ticker": p["ticker"], "lato": p["lato"], "ora": p["ora"], "esito": tipo, "inviato": p["inviato"], "chiusa": f"{ora:%H:%M}"})
        if p["inviato"]:
            stato["invii"].append({"ora": f"{ora:%H:%M}", "tipo": "ogni ora, chiusura", "ticker": p["ticker"], "evento": tipo})


def _decidi(m, prev, fascia, ora, stato, W, origine, log):
    """Una decisione per gruppo e mezz'ora. Ritorna le righe nuove del registro."""
    nuove, fermo = [], impedimenti(ora, stato, W)
    for gruppo, g in GRUPPI.items():
        if m["decisioni"].get(gruppo) == fascia or not any(s in prev for s in g["simboli"]):
            continue
        p = None if gruppo in m["aperte"] else proposta(gruppo, prev, ora, W)
        if p and not fermo.startswith(("New York", "Scalable", "scudo", "resta")):
            p["inviato"] = g["manda"] and not fermo
            motivo = "" if p["inviato"] else fermo or "solo osservazione: nelle prove questo gruppo è in pareggio"
            if p["inviato"]:
                rif = g["simboli"][p["ticker"]][1]
                vivo = MD.prezzo_vivo(rif, log) if rif and "US" in CE.mercati_aperti(ora) and origine == "dal vivo" else None
                p["indice"] = round(vivo["valore"], 2) if vivo and ora.timestamp() - vivo["ts"] < 600 else None
                if not NT.invia(NT.testo_ora(p, g, ora, W), log=log):
                    continue                                      # si riprova al prossimo giro
                stato["invii"].append({"ora": f"{ora:%H:%M}", "tipo": "ogni ora", "ticker": p["ticker"], "classe": p["classe"], "lato": p["lato"]})
            m["aperte"][gruppo] = p
            nuove.append(riga_registro(p, p["inviato"], motivo, origine))
        m["decisioni"][gruppo] = fascia
        log(f"ogni ora {fascia} {gruppo}: " + ", ".join(f"{NOMI[s]} {NT.pct(prev[s]['atteso'], 3)}" for s in g["simboli"] if s in prev)
            + f" (soglia {NT.num(g['soglia'], 2)}%)" + (f" -> {p['lato']} {p['nome']} {'inviato' if p['inviato'] else 'osservato'}" if gruppo in m["aperte"] and p else ""))
    return nuove


def giro(ora, storico=False, fonte=None, log=print):
    """Un giro del motore, dopo ogni scansione: segue le operazioni aperte e, una volta ogni mezz'ora, decide. Ritorna 0 se riuscito."""
    fascia = mezzora(ora)
    stato, memoria = NT.carica_stato(ora.date()), CE.memoria()
    m = memoria_del_giorno(stato)
    if not m["aperte"] and (not fascia or all(m["decisioni"].get(g) == fascia for g in GRUPPI)):
        return 0
    try:
        W, fonte = SE.carica_pesi(), fonte or (MD.FonteStorica(ora.date(), log) if storico else MD.FonteViva(log))
        stato["pausa"] = NT.dal(memoria["in_pausa_dal"]) if memoria["paused"] else None
        if m["aperte"]:
            cambio = NT.cambio_del_momento(stato, fonte.cambio, ora, log)
            _segui(m, fonte, ora, cambio, W, stato, log)
        if fascia and any(m["decisioni"].get(g) != fascia for g in GRUPPI):
            prev = previsioni(fonte, ora, carica_modello(), log=log)
            m["previsioni"] = {s: {k: round(v, 4) for k, v in p.items()} for s, p in prev.items()}
            SE.aggiungi_al_registro(_decidi(m, prev, fascia, ora, stato, W, "simulazione" if storico else "dal vivo", log))
        m["errori_consecutivi"] = 0
        return 0
    except Exception as e:
        log(traceback.format_exc())
        NT.errore_scansione(stato, f"{type(e).__name__}: {e}", ora, log, m, "previsioni di fila sugli indici non riuscite")
        return 1
    finally:
        NT.salva_stato(stato)


def quadro(ora, stato, fonte, log=print):
    """Le previsioni di adesso per il Quadro del mercato, una voce per future. Quelle dell'ultima decisione valgono per una decina di
    minuti, poi si rifanno. Lista vuota nei giorni in cui il motore sta fermo, o senza dati."""
    if fermo_oggi(ora.date()):
        return []
    m = memoria_del_giorno(stato)
    prev = m["previsioni"]
    if not prev or min(p["ts"] for p in prev.values()) < ora.timestamp() - 22 * 60:
        try:
            prev = previsioni(fonte, ora, carica_modello(), log=log)
        except Exception as e:
            log(f"ogni ora: previsioni non disponibili ({type(e).__name__}: {str(e)[:100]})")
            return []
    return [{"nome": NOMI[s], "atteso": prev[s]["atteso"], "oggi": prev[s]["oggi"], "ora": prev[s]["ora"], "soglia": g["soglia"],
             "manda": g["manda"], "aperta": next((p for p in m["aperte"].values() if p["ticker"] == s and p["inviato"]), None)}
            for g in GRUPPI.values() for s in g["simboli"] if s in prev]


def main(argv):
    ora, simulata = CE.ora_corrente()
    prev = previsioni(MD.FonteStorica(ora.date()) if simulata else MD.FonteViva(), ora, carica_modello())
    for s, p in prev.items():
        print(f"{NOMI[s]:11s} {NT.prezzo(p['prezzo'])} alle {dt.datetime.fromtimestamp(p['ts'], CE.ROME):%H:%M} · atteso in {ORE} ore "
              f"{NT.pct(p['atteso'], 3)} · dalle 9:00 {NT.pct(p['oggi'])} · volatilità giornaliera {NT.num(p['sigma'])}%")
    return 0 if prev else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
