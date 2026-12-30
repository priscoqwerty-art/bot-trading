"""Motore dei segnali intraday a leva (pilastri 2 e 3) e scansione completa.

Il solo metro è il guadagno netto rispetto al prezzo di ingresso, spread compreso. Le condizioni di ingresso non sono
soglie astratte: sono le tre combinazioni che nella ricerca su 3.664 azioni e 689 sedute (22/04/2024 - 21/12/2026) hanno
dato un guadagno netto medio positivo in ogni gruppo di titoli provato, dopo 0,20% di spread per operazione.

  FORZA USA (LEVA LONG)              dalle 17:15 alle 17:45: titolo molto volatile (ATR giornaliero ≥ 5% del prezzo) già
                                     salito di almeno 1 ATR dall'apertura, con l'indice in rialzo di almeno lo 0,30%
                                     dall'apertura. Stop-loss a 1 ATR giornaliero, target a R:R netto 1,15.
  RIMBALZO FALLITO USA (LEVA SHORT)  dalle 16:20 alle 16:45: titolo ipervenduto (RSI 14 di ieri ≤ 30) che ha aperto in rialzo
                                     di almeno 0,25 ATR e poi è sceso sotto l'apertura di 0,25-0,50 ATR. Stop-loss a
                                     0,5 ATR, target a R:R netto 1,65.
  CROLLO EUROPA (LEVA SHORT)         dalle 11:00 alle 11:30: titolo con beta ≥ 1 che perde almeno 4 punti più del DAX e resta
                                     vicino al minimo della seduta. Stop-loss a 0,5 ATR, target a R:R netto 1,65.
  Per tutte: volume relativo ≥ 1,25 e prezzo dalla parte giusta dell'apertura e del VWAP; se non scatta né lo stop né il
  target si esce alla chiusura.
  Sulle grandi società della zona euro fuori dagli indici CROLLO EUROPA ha reso molto meno: lì un segnale è al massimo MODERATO e
  riporta la loro prova storica ("prova_altri").

ATTENZIONE: il passato non garantisce niente. Le regole sono le sopravvissute di quasi 1,9 milioni di combinazioni provate:
con così tante prove qualcuna resta positiva per caso. Le combinazioni scelte su un periodo e provate su quello dopo hanno
perso in media circa lo spread. Per questo ogni avviso riporta la prova storica della sua regola, ogni caso, inviato o no,
finisce nel registro, e l'allenamento serale spegne da solo una regola che dal vivo perde.

Che cosa succede a ogni scansione, per i 18 candidati di market_discovery.py e per gli indici:
1. Direzione: LONG se il prezzo è sopra l'apertura e il VWAP della seduta, SHORT se è sotto tutti e due. Mai LONG sotto il
   VWAP, mai SHORT sopra. Niente ingressi nei primi 15 minuti di seduta e negli ultimi 60.
2. Regola del mercato e della direzione: tutte le condizioni o niente segnale. In Europa nessuna regola LONG ha retto alla
   prova, e sugli indici nessuna regola supera lo spread: lì il bot osserva soltanto.
3. Conferme, da "pesi" in model_weights.json: 70 punti per la regola rispettata, volume relativo fino a 10, indice di
   riferimento dalla parte giusta +5 o contraria -5, settore allineato +5, ogni orizzonte (5 minuti, 15 minuti, 1 ora) +2
   o -2, tassi -10 (LONG su tecnologia e titoli di crescita se ^TNX sale oltre l'1,5% in giornata), meno penalità e
   correzioni dell'allenamento. Indice e settore si misurano dall'apertura di oggi. 80-100 SEGNALE FORTE, 65-79 MODERATO,
   sotto 65 FLAT / NON OPERARE. Con ^VIX sopra 25 servono 75 punti. A chi non rispetta la regola resta il 65% dei
   punti, quindi al massimo 62,4: serve solo a dire quanto è vicino (Quadro del mercato).
4. Blocchi: settore contrario, notizia critica contraria nelle ultime 12 ore, conti trimestrali entro un'ora, scudo eventi
   macro (nessun ingresso da 30 minuti prima a 30 minuti dopo le decisioni sui tassi di FED e BCE, DECISIONI_TASSI), dati in
   ritardo di oltre 20 minuti, prezzi di Finnhub e Yahoo distanti più dello 0,5%.
5. Ingresso: ENTRA ORA con un prezzo limite, valido 10 minuti. gap_guard: se il titolo ha aperto con un gap oltre 1,5 ATR
   giornalieri ENTRA ORA è vietato e resta ATTENDI PREZZO TARGET, un ordine limite tra VWAP ed EMA9 valido 30 minuti.
6. Leva: la più alta della fascia (FORTE fino a 5x, MODERATO fino a 3x, con lo scudo di liquidità 3x, con i conti
   trimestrali entro 24 ore 2x) con cui lo stop-loss costa al massimo il 10% del capitale investito; se nemmeno 2x ci sta
   si usa 2x, purché lo stop costi al massimo il 20%; oltre, nessun segnale.
7. Portafoglio: al massimo due segnali per settore nella stessa seduta e tre posizioni aperte insieme (sulle 689 sedute rendono
   più di uno e due); dopo due stop-loss di fila nessun nuovo segnale fino al giorno dopo. Dimensione: 15% del conto per
   un'azione, 8% per un indice.
8. Correzioni dell'allenamento serale ("appresi" in model_weights.json, limiti in APPRESI): volume relativo minimo più alto,
   punti in meno se indice o settore non sono allineati, stop-loss più largo, soglia dello score più alta, notizie lette più
   indietro nel tempo. Mai meno severe delle soglie di base; un caso fermato da una correzione resta osservato nel registro.
9. Shadow trades: dei casi scartati per poco (fermati da un filtro, o vicini a tutte le condizioni della regola) la sera si
   verifica come sarebbero andati, per capire se i filtri sono stati troppo timidi o provvidenziali.
Fuori da queste fasce orarie lavora il motore di ogni ora sugli indici americani (hourly_engine.py), e il Quadro del mercato mostra
a qualsiasi ora le azioni più forti e più deboli: idee da osservare, perché nelle prove perdono circa lo spread (PROVA_IDEE).

Uso:  python3 signal_engine.py      una scansione adesso (con BOT_ORA="AAAA-MM-GG HH:MM" a un'ora passata)
"""
import copy
import csv
import datetime as dt
import io
import os
import re
import sys
import time
import traceback

import cloud_entrypoint as CE
import market_discovery as MD
import notifier as NT

BAR = 300
PUNTI = ("regola", "rvol", "indice", "settore", "orizzonti", "tassi", "allenamento", "contesto")          # componenti dello score
PESI_FILE = "model_weights.json"
REGISTRO = "predictions_log.csv"
SOGLIE_UTENTE = {"moderato": 65, "forte": 80}
N_MIN = 15                        # casi storici minimi perché una regola possa dare segnali
SENZA_REGOLA = 0.65               # quota dei punti che resta a chi non rispetta tutta la regola: mai un segnale
QUASI = 0.80                      # vicinanza media alle condizioni da cui un titolo è un quasi-segnale (1 = tutte rispettate)
OMBRE_IN_MEMORIA = 6              # quasi-segnali tenuti da parte durante il giorno: la sera se ne verificano al massimo 3
# Le condizioni: [minimo, massimo], None = nessun limite. minuti: dall'apertura della borsa del titolo. movimento: dal
# prezzo di apertura, nel verso del segnale, in ATR giornalieri. gap: apertura contro chiusura di ieri, in ATR giornalieri
# (positivo = al rialzo). indice_oggi: variazione % dell'indice dall'apertura. forza_relativa: variazione % del titolo meno
# quella dell'indice, dalla chiusura di ieri. posizione: dove sta il prezzo tra minimo e massimo di oggi (1 = all'estremo
# nel verso del segnale). prova: i risultati della ricerca con barre a 60 minuti, uscita compresa, al netto dello 0,20%.
REGOLE = {
    "FORZA USA": {
        "mercato": "US", "lato": "LONG", "minuti": [105, 135], "stop_atr": 1.0, "rr": 1.15,
        "condizioni": {"rvol": [1.25, None], "movimento": [1.0, None], "atr_pct": [5.0, None], "indice_oggi": [0.30, None]},
        "prova": {"dal": "2024-04-22", "al": "2026-12-21", "sedute": 689, "casi": 608, "titoli": 272, "giorni": 156,
                  "in_guadagno_pct": 51.5, "netto_medio_pct": 0.198, "ev_r": 0.019}},
    "RIMBALZO FALLITO USA": {
        "mercato": "US", "lato": "SHORT", "minuti": [50, 75], "stop_atr": 0.5, "rr": 1.65,
        "condizioni": {"rvol": [1.25, None], "movimento": [0.25, 0.50], "gap": [0.25, None], "rsi_ieri": [None, 30.0]},
        "prova": {"dal": "2024-04-22", "al": "2026-12-21", "sedute": 689, "casi": 352, "titoli": 289, "giorni": 158,
                  "in_guadagno_pct": 53.1, "netto_medio_pct": 0.432, "ev_r": 0.144}},
    "CROLLO EUROPA": {
        "mercato": "EU", "lato": "SHORT", "minuti": [105, 135], "stop_atr": 0.5, "rr": 1.65,
        "condizioni": {"rvol": [1.25, None], "movimento": [0.25, None], "forza_relativa": [None, -4.0],
                       "posizione": [0.85, None], "beta": [1.0, None]},
        "prova": {"dal": "2024-04-22", "al": "2026-12-21", "sedute": 689, "casi": 163, "titoli": 71, "giorni": 98,
                  "in_guadagno_pct": 56.4, "netto_medio_pct": 0.498, "ev_r": 0.212},
        # Le grandi società della zona euro fuori dagli indici (MD.altri_europei), aggiunte il 30/12/2026: prova a parte, con la
        # forza misurata sul DAX come dal vivo. Gli stessi conti sui titoli degli indici danno 71 casi, 63,4% e +0,797%.
        "prova_altri": {"dal": "2024-04-26", "al": "2026-12-29", "sedute": 676, "casi": 31, "titoli": 11, "giorni": 28,
                        "in_guadagno_pct": 54.8, "netto_medio_pct": 0.227, "ev_r": 0.078}},
}
# Le idee del Quadro del mercato (idee(), qui sotto), provate a ogni ora sulle stesse 689 sedute: ingresso all'ora dopo, stop-loss a 1
# ATR, uscita alla chiusura, netto dello 0,20%. Perdono circa lo spread: per questo non sono mai segnali.
PROVA_IDEE = {"sedute": 689, "casi": 40494, "in_guadagno_pct": 40.6, "media_pct": -0.179}
# Nome, scala (di quanto una misura può mancare la soglia prima di valere zero nello score) e formato di ogni misura.
MISURE = {"rvol": ("volume relativo", 1.25, 2, ""), "movimento": ("movimento dall'apertura", 0.75, 2, " ATR"),
          "gap": ("gap di apertura", 0.5, 2, " ATR"), "atr_pct": ("ATR giornaliero", 3.0, 1, "%"),
          "indice_oggi": ("indice dall'apertura", 0.6, 2, "%"), "rsi_ieri": ("RSI 14 di ieri", 20.0, 0, ""),
          "forza_relativa": ("forza sul DAX", 4.0, 1, " punti"), "posizione": ("posizione nella seduta", 0.5, 2, ""),
          "beta": ("beta", 0.7, 2, "")}
# Giorni in cui FED e BCE annunciano la decisione sui tassi, dai calendari ufficiali (letti il 22/12/2026). Da allungare qui
# quando escono le date nuove: il riepilogo della domenica avvisa 60 giorni prima che finiscano.
# FED, comunicato alle 14:00 di New York: https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm. La riunione del 26-27
# ottobre 2027 è sulla strategia, senza decisione. BCE, comunicato alle 14:15 di Francoforte:
# https://www.ecb.europa.eu/press/calendars/mgcgc/html/index.en.html
DECISIONI_TASSI = {
    "FED": ("2026-01-28", "2026-03-18", "2026-04-29", "2026-06-17", "2026-07-29", "2026-09-16", "2026-10-28", "2026-12-09",
            "2027-01-27", "2027-03-17", "2027-04-28", "2027-06-09", "2027-07-28", "2027-09-15", "2027-11-17", "2028-01-26"),
    "BCE": ("2026-02-05", "2026-03-19", "2026-04-30", "2026-06-11", "2026-07-23", "2026-09-10", "2026-10-29", "2026-12-17",
            "2027-02-04", "2027-03-18", "2027-04-29", "2027-06-10", "2027-07-22", "2027-09-09", "2027-10-28", "2027-12-16",
            "2028-02-03", "2028-03-23", "2028-05-04", "2028-06-08", "2028-07-20", "2028-09-07", "2028-10-12", "2028-12-07")}
ORA_ANNUNCIO = {"FED": (dt.time(14, 0), CE.NEW_YORK), "BCE": (dt.time(14, 15), CE.ROME)}
# Che cosa può correggere da solo l'allenamento serale, una voce per causa di errore: chiave in "appresi", valore di base,
# passo di ogni correzione e massimo. Si va solo verso la prudenza e mai oltre il massimo.
APPRESI = {"volumi": ("rvol_min", 1.25, 0.25, 2.0), "mercato": ("malus_contesto", 0, 5, 15), "stop": ("stop_x", 1.0, 0.1, 1.3),
           "breakout": ("soglia_extra", 0, 5, 15), "notizia": ("notizie_ore", 12, 6, 24)}
APPRESI_LUNGO = {"mercato": ("margine_mercato_pct", 0, 1, 3), "breakout": ("forza_min", 0, 10, 40)}          # investimenti
PESI_BASE = {
    "versione": 4,
    "pesi": {"regola": 70, "rvol": 10, "indice": 5, "settore_bonus": 5, "orizzonte": 2, "tassi_malus": 10},
    "filtri": {"gap_max_atr": 1.5, "volume_mercato_min": 0.70, "leva_scudo": 3, "tnx_max_pct": 1.5, "vix_max": 25,
               "soglia_con_vix": 75, "utili_leva2_ore": 24, "utili_flat_ore": 1, "scudo_macro_min": 30,
               "segnali_per_settore": 2, "posizioni_max": 3, "stop_di_fila_max": 2},
    "soglie": {"moderato": 65, "forte": 80},
    "appresi": {k: base for k, base, _, _ in APPRESI.values()},
    "appresi_lungo": {k: base for k, base, _, _ in APPRESI_LUNGO.values()},
    "appresi_dal": {},
    "leve": {"FORTE": 5, "MODERATO": 3},
    "dimensionamento": {"azione_pct": 15, "indice_pct": 8, "conto_esempio_eur": 10000},
    # commissione_eur: per ogni ordine. Scalable: 0,99 nel piano senza canone; con PRIME+ 0 per gli ordini da 250 € in su
    "parametri": {"spread_pct": 0.20, "spread_indici_pct": 0.02, "commissione_eur": 0.99, "rvol_pieno": 2.2, "indice_piatto_pct": 0.10, "limite_entra_atr": 0.10,
                  "validita_entra_min": 10, "validita_attesa_min": 30, "perdita_stop_ideale_pct": 10.0,
                  "perdita_stop_max_pct": 20.0, "ritardo_max_min": 20, "scarto_finnhub_max_pct": 0.5,
                  "minuti_iniziali_esclusi": 15, "minuti_finali_esclusi": 60},
    "apprendimento": {"penalita_max": 35, "perdita_piena_r": 0.30, "peso_prove": 20, "min_prove": 5, "finestra_giorni": 60,
                      "ripetizioni": 2, "casi_controprova": 25, "casi_controprova_lungo": 8, "ultime_operazioni": 20,
                      "operazioni_per_tornare": 10},
    "ogni_ora": {"spento": False},
    "penalita": {},
    "regole_spente": [],
    "storia": [],
}
# Il registro: la previsione fatta all'ingresso, poi il risultato e la realtà misurata dopo. inviato: «sì» segnale mandato, «no»
# caso che rispettava una regola ma un filtro ha fermato, «ombra» quasi-segnale a cui mancava poco per rispettarla. netto_pct:
# sul sottostante, meno lo spread. cambio_ingresso e cambio_uscita: EUR/USD, solo per i titoli in dollari. netto_leva_pct,
# netto_r: in euro, con spread, leva e cambio; netto_eur toglie anche le commissioni dei due ordini. Le colonne «_dopo» vanno dall'ingresso all'uscita: variazione % di
# indice, settore, VIX e Treasury, volume relativo di quelle ore. prove_stop: il netto_pct con lo stop a 1,0, 1,1, 1,2 e 1,3 volte
# quello della regola. margine_sp200 (lungo termine): quanto l'indice della zona era sopra la sua media a 200 sedute all'acquisto, in %.
COLONNE = ["data", "ora", "ts", "origine", "motore", "ticker", "nome", "mercato", "valuta", "gruppo", "lato", "classe",
           "score", "inviato", "motivo", "regola", "minuti", "rvol", "movimento", "gap", "atr_pct", "rsi_ieri", "beta",
           "forza_relativa", "posizione", "indice_rif", "indice_oggi", "settore_rif", "settore_oggi", "orizzonti", "vix",
           "tnx_pct", "scudo", "margine_sp200", *("pt_" + k for k in PUNTI), "timing", "prezzo", "limite", "valido_fino",
           "stop", "stop_x", "target", "rr", "atteso_pct", "uscita_entro", "leva", "quota_pct", "vwap", "esito", "ora_ingresso", "prezzo_ingresso",
           "data_uscita", "ora_uscita", "prezzo_uscita", "rend_pct", "netto_pct", "cambio_ingresso", "cambio_uscita",
           "netto_leva_pct", "netto_eur", "netto_r",
           "mae_pct", "mfe_pct", "indice_dopo", "settore_dopo", "vix_dopo", "tnx_dopo", "rvol_dopo", "prove_stop", "causa",
           "diagnosi", "verificato_il"]
# Parole che nel titolo di una notizia sulla società bloccano un segnale contrario. Bloccano soltanto: una parola di
# troppo costa un segnale mancato, mai un segnale in più.
NOTIZIE_NEGATIVE = ("downgrade", "cuts guidance", "cut its guidance", "lowers guidance", "lowers outlook", "cuts outlook",
                    "cuts forecast", "slashes", "profit warning", "misses", "missed estimates", "investigation", "probe",
                    "fraud", "lawsuit", "sues", "sued", "recall", "bankruptcy", "chapter 11", "halts", "halted", "delist",
                    "share offering", "stock offering", "data breach", "hacked", "steps down", "resigns", "ousted",
                    "rejects", "rejected", "fails", "failed trial", "short seller", "antitrust", "layoffs", "defaults")
NOTIZIE_POSITIVE = ("upgrade", "raises guidance", "raised its guidance", "boosts guidance", "raises outlook",
                    "lifts outlook", "raises forecast", "beats", "beat estimates", "tops estimates", "record revenue",
                    "record profit", "record sales", "approval", "approves", "approved", "takeover", "buyout",
                    "to be acquired", "acquired by", "bid for", "wins contract", "awarded", "buyback", "repurchase",
                    "special dividend")
PAROLE_GENERICHE = {"the", "bank", "american", "general", "first", "united", "international", "national", "new", "royal",
                    "southern", "western", "global", "applied", "advanced", "digital", "public", "state", "northern",
                    "standard", "universal", "deutsche", "home", "best", "old", "air", "west"}




# ---------------------------------------------------------------- pesi, soglie e regole

def _fondi(base, sopra):
    """Copia profonda di base con sopra applicato: chi modifica il risultato non tocca mai PESI_BASE."""
    out = copy.deepcopy(base)
    for k, v in (sopra or {}).items():
        out[k] = _fondi(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else copy.deepcopy(v)
    return out


def controlla_pesi(W):
    """Limiti che l'allenamento non può superare: soglie mai sotto 65 e 80, correzioni tra la base e il massimo di APPRESI,
    penalità solo in meno e mai oltre il massimo. Le condizioni di ingresso stanno in REGOLE, non in model_weights.json."""
    for k in ("moderato", "forte"):
        W["soglie"][k] = max(float(W["soglie"][k]), SOGLIE_UTENTE[k])
    for dove, tabella in (("appresi", APPRESI), ("appresi_lungo", APPRESI_LUNGO)):
        for k, base, _, massimo in tabella.values():
            W[dove][k] = round(_c(float(W[dove].get(k, base)), base, massimo), 4)
    for q in W["penalita"].values():
        q["punti"] = _c(float(q.get("punti") or 0), 0.0, float(W["apprendimento"]["penalita_max"]))
    return W


def carica_pesi():
    return controlla_pesi(_fondi(PESI_BASE, CE.leggi_json(PESI_FILE) or {}))


def regola_di(ticker, mercato, lato, W):
    """(nome, regola) che vale per quel mercato e quella direzione; (None, None) per gli indici, per i LONG europei e per le
    regole spente a mano in model_weights.json ("regole_spente") o con meno di 15 casi storici."""
    if ticker.startswith("^"):
        return None, None
    return next(((n, r) for n, r in REGOLE.items() if r["mercato"] == mercato and r["lato"] == lato
                 and n not in W["regole_spente"] and r["prova"]["casi"] >= N_MIN), (None, None))


def soglie(W, vix=None):
    """(soglia MODERATO, soglia FORTE) in vigore: quelle dell'utente più la correzione dell'allenamento; con il VIX sopra 25
    servono almeno 75 punti."""
    extra, f = W["appresi"]["soglia_extra"], W["filtri"]
    moderato = max(W["soglie"]["moderato"] + extra, f["soglia_con_vix"] if (vix or 0) > f["vix_max"] else 0)
    return moderato, max(W["soglie"]["forte"] + extra, moderato)


def _soglia(x, limite, d):
    """La misura con i decimali che servono a vedere che manca la soglia (1,249 e non 1,25 quando servono 1,25)."""
    return NT.num(x, d) if NT.num(x, d) != NT.num(limite, d) else NT.num(x, d + 2)


def confronta(misure, condizioni):
    """Le misure contro le condizioni di una regola: (vicinanza media, vicinanza minima, [condizioni mancanti]). La
    vicinanza va da 1 (condizione rispettata) a 0 (lontana almeno una scala intera, o dato mancante)."""
    vicine, mancano = [], []
    for k, (lo, hi) in condizioni.items():
        nome, scala, d, unita = MISURE[k]
        x = misure.get(k)
        if x is None:
            vicine.append(0.0)
            mancano.append(f"{nome}: dato non disponibile")
            continue
        limite, parola = (lo, "almeno") if lo is not None and x < lo - 1e-9 else (hi, "al massimo") if (
            hi is not None and x > hi + 1e-9) else (None, "")
        vicine.append(1.0 if limite is None else _c(1 - abs(x - limite) / scala))
        if limite is not None:
            mancano.append(f"{nome} {_soglia(x, limite, d)}{unita} (serve {parola} {NT.num(limite, d)}{unita})")
    return sum(vicine) / len(vicine), min(vicine), mancano


def precedenza(indici, W):
    """Per la selezione dei candidati (MD.seleziona): la funzione che dice quanto un titolo del paniere è vicino alla regola
    del suo mercato e della sua direzione, da 0 a 1; None se la regola non c'è o se la sua fascia oraria è lontana."""
    def vicinanza(x):
        _, r = regola_di(x["ticker"], x["mercato"], x["lato"], W)
        if not r or not r["minuti"][0] - 10 <= x["minuti"] <= r["minuti"][1]:
            return None
        rif = indici.get(x["indice"]) or {}
        fr = None if rif.get("var") is None or x["var_pct"] is None else x["var_pct"] - rif["var"]
        return confronta(dict(x, indice_oggi=rif.get("oggi"), forza_relativa=fr), r["condizioni"])[1]
    return vicinanza


# ---------------------------------------------------------------- barre e indicatori

def taglia(B, T, live):
    """Le barre disponibili a T: dal vivo quelle iniziate entro T (l'ultima può essere in corso); nel passato solo
    quelle già chiuse a T (nessun dato futuro)."""
    import numpy as np
    b = int(np.searchsorted(B["t"], T if live else T - BAR, side="right"))
    return {k: v[:b] for k, v in B.items()}


def sedute(B):
    """[(a, b)] indici di ogni seduta: una seduta nuova quando tra due barre passano più di 2 ore."""
    import numpy as np
    t = B["t"]
    if not len(t):
        return []
    cut = np.flatnonzero(np.r_[True, np.diff(t) > 7200])
    return [(int(a), int(b)) for a, b in zip(cut, np.r_[cut[1:], len(t)])]


def ema(x, n):
    a = 2 / (n + 1)
    e = float(x[0])
    for z in x[1:]:
        e = a * float(z) + (1 - a) * e
    return e


def _wilder_tr(h, l, c, primi):
    """ATR 14 di Wilder; nelle barre `primi` (inizio seduta) conta solo l'escursione della barra."""
    tr = []
    for i in range(len(c)):
        if i == 0 or i in primi:
            tr.append(h[i] - l[i])
        else:
            tr.append(max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])))
    return MD._wilder(tr, 14)


def aggrega(B, S, T, passo=3600):
    """Barre da `passo` secondi (60 minuti, 15 minuti) costruite da quelle a 5 minuti e allineate all'inizio di ogni
    seduta; solo quelle concluse a T: (massimi, minimi, chiusure, indici delle prime barre di seduta)."""
    import numpy as np
    if not S:
        return [], [], [], set()
    da, a = S[0][0], S[-1][1]
    inizi = np.array([x for x, _ in S]) - da
    apertura = np.repeat(B["t"][da:a][inizi], np.diff(np.r_[inizi, a - da]))       # l'ora di inizio della seduta di ogni barra
    fine = apertura + ((B["t"][da:a] - apertura) // passo + 1) * passo             # quando si chiude la barra grande che la contiene
    tagli = np.flatnonzero(np.r_[True, fine[1:] != fine[:-1]])
    concluse = (fine[tagli] <= T) | (tagli < inizi[-1])
    h, l = np.maximum.reduceat(B["h"][da:a], tagli), np.minimum.reduceat(B["l"][da:a], tagli)
    c = B["c"][da:a][np.r_[tagli[1:], a - da] - 1]
    return (h[concluse].tolist(), l[concluse].tolist(), c[concluse].tolist(),
            set(np.flatnonzero(np.isin(tagli, inizi)[concluse]).tolist()))


def tendenza(chiusure, veloce=9, lenta=21):
    """+1 se l'EMA9 è sopra l'EMA21, −1 se è sotto, 0 se è uguale o se le chiusure sono troppo poche."""
    c = [float(x) for x in chiusure[-120:]]
    if len(c) < lenta + 2:
        return 0
    a, b = ema(c, veloce), ema(c, lenta)
    return (a > b) - (a < b)


def vwap_cumulato(B, a, b):
    import numpy as np
    tp = (B["h"][a:b] + B["l"][a:b] + B["c"][a:b]) / 3
    cv = np.cumsum(B["v"][a:b])
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(cv > 0, np.cumsum(tp * B["v"][a:b]) / np.where(cv > 0, cv, 1), np.nan)


def variazione_oggi(B, T, live, da_apertura=False):
    """Variazione % dell'ultimo prezzo disponibile a T (epoch) sull'ultimo prezzo della seduta precedente (o, con
    da_apertura, sull'apertura di oggi); None se la seduta di oggi non ha ancora barre."""
    Bc = taglia(B, T, live)
    S = sedute(Bc)
    if len(S) < (1 if da_apertura else 2) or T - int(Bc["t"][S[-1][0]]) > 14 * 3600:
        return None
    base = Bc["o"][S[-1][0]] if da_apertura else Bc["c"][S[-1][0] - 1]
    return float(Bc["c"][-1] / base - 1) * 100


def atr_giornaliero(B, S):
    """(chiusura di ieri, ATR 14 giornaliero) dalle barre a 5 minuti delle sedute prima dell'ultima: riserva per il gap
    di apertura quando mancano le statistiche giornaliere."""
    g = S[max(0, len(S) - 41):len(S) - 1]
    if not g:
        return None, None
    h, l, c = ([float(f(B[k][a:b])) for a, b in g] for k, f in (("h", max), ("l", min), ("c", lambda z: z[-1])))
    return c[-1], _wilder_tr(h, l, c, set())


def gap_guard(apertura, chiusura_ieri, atr, limite):
    """Filtro del gap di apertura: (gap % sulla chiusura di ieri, gap in ATR giornalieri, estremo o no). Con un gap oltre
    `limite` ATR, in su o in giù, l'ingresso immediato è vietato. (None, None, False) se manca un dato."""
    if not apertura or not chiusura_ieri or not atr:
        return None, None, False
    in_atr = (apertura - chiusura_ieri) / atr
    return (apertura / chiusura_ieri - 1) * 100, in_atr, abs(in_atr) > limite


def rvol5(B, S, e):
    """Volume della seduta in corso fino a `e` secondi dall'apertura diviso la media delle 20 sedute prima fino alla
    stessa distanza dall'apertura (servono almeno 10 sedute con volumi)."""
    import numpy as np
    a, b = S[-1]
    oggi = float(B["v"][a:b].sum())
    base = []
    for x, y in S[max(0, len(S) - 21):len(S) - 1]:
        k = np.arange(x, y)
        base.append(float(B["v"][k[(B["t"][k] + BAR - B["t"][x]) <= e + 1]].sum()))
    base = [z for z in base if z > 0]
    if len(base) < 10 or oggi <= 0:
        return None
    return oggi / float(np.mean(base))


def _c(x, lo=0.0, hi=1.0):
    return min(hi, max(lo, x))


# ---------------------------------------------------------------- score, leva, macro, notizie

def annunci_tassi(giorno):
    """Le decisioni sui tassi di quel giorno: [("FED", ora dell'annuncio a Roma), ...], in ordine di ora. Di solito la FED
    annuncia alle 20:00 di Roma; alle 19:00 nelle settimane in cui l'ora legale americana ed europea non coincidono."""
    out = []
    for ente, date in DECISIONI_TASSI.items():
        if giorno.isoformat() in date:
            ora, fuso = ORA_ANNUNCIO[ente]
            out.append((ente, dt.datetime.combine(giorno, ora, fuso).astimezone(CE.ROME)))
    return sorted(out, key=lambda x: x[1])


def date_in_scadenza(oggi, giorni=60):
    """Le banche centrali di cui DECISIONI_TASSI finisce entro `giorni` giorni: [(ente, ultima data)]."""
    ultime = ((ente, dt.date.fromisoformat(date[-1])) for ente, date in DECISIONI_TASSI.items())
    return [(ente, d) for ente, d in ultime if (d - oggi).days <= giorni]


def target_minimo(stop_pct, spread, rr):
    """La distanza % del target che paga il rapporto R:R netto richiesto: (target - spread) / (stop + spread) = rr."""
    return rr * (stop_pct + spread) + spread


def punteggio(vicinanza, rvol, orizzonti, side, indice, settore, W, tassi=False, penalita=0.0):
    """Punti di ogni componente dello score (pesi di model_weights.json). vicinanza: 1 se la regola è rispettata in tutto;
    indice e settore: "allineato", "contrario" o altro (0 punti); tassi: True se il rialzo del Treasury pesa su questo LEVA
    LONG; penalita: punti tolti dall'allenamento serale alla regola. contesto: la correzione dell'allenamento quando indice
    o settore sono piatti o contrari."""
    w, par = W["pesi"], W["parametri"]
    r_min = 1.25
    return {"regola": w["regola"] * vicinanza,
            "rvol": 0.0 if not rvol or rvol < r_min else w["rvol"] * (0.2 + 0.8 * _c((rvol - r_min) / (par["rvol_pieno"] - r_min))),
            "indice": {"allineato": float(w["indice"]), "contrario": -float(w["indice"])}.get(indice, 0.0),
            "settore": {"allineato": float(w["settore_bonus"])}.get(settore, 0.0),
            "orizzonti": float(w["orizzonte"] * sum(side * s for s in orizzonti.values())),
            "tassi": -float(w["tassi_malus"]) if tassi else 0.0, "allenamento": -float(penalita),
            "contesto": -float(W["appresi"]["malus_contesto"]) if {"piatto", "contrario"} & {indice, settore} else 0.0}


def leva_tetto(classe, W, scudo=None, conti_vicini=False):
    """La leva massima della fascia (FORTE 5x, MODERATO 3x), ridotta dallo scudo di liquidità (3x) e dai conti trimestrali
    entro 24 ore (2x)."""
    tetto = W["leve"].get(classe) or W["leve"]["MODERATO"]
    if scudo:
        tetto = min(tetto, W["filtri"]["leva_scudo"])
    return 2 if conti_vicini else tetto


def leva_massima(tetto, perdita_pct, W):
    """La leva più alta fino a `tetto` con cui lo stop-loss costa al massimo il 10% del capitale investito; se nemmeno 2x ci
    sta, 2x purché costi al massimo il 20%; altrimenti None. perdita_pct: la perdita allo stop con leva 1, spread compreso."""
    par = W["parametri"]
    leva = next((L for L in range(tetto, 1, -1) if L * perdita_pct <= par["perdita_stop_ideale_pct"]), None)
    return leva or (2 if 2 * perdita_pct <= par["perdita_stop_max_pct"] else None)


def scudo_liquidita(giorno, mercato, volume, W):
    """Scudo per la liquidità ridotta di un mercato: periodo di fine anno e mezze sedute (calendario) oppure volume
    complessivo di oggi sotto il 70% della media a 20 sedute alla stessa ora. None se la liquidità è normale."""
    motivi = [CE.liquidita_festiva(giorno, mercato)]
    if volume is not None and volume < W["filtri"]["volume_mercato_min"]:
        motivi.append(f"volumi di mercato al {NT.num(volume * 100, 0)}% della media a 20 sedute")
    motivi = [m for m in motivi if m]
    return {"motivo": "; ".join(motivi), "volume": volume} if motivi else None


def stato_macro(ctx, T, live):
    """VIX e rendimento del Treasury a 10 anni dalle barre del contesto: {"vix", "tnx", "tnx_pct"}; None dove il dato
    manca. tnx_pct: rialzo % di oggi, il maggiore tra quello sulla chiusura di ieri e quello sull'apertura."""
    out = {"vix": None, "tnx": None, "tnx_pct": None}
    for chiave, sym in (("vix", MD.VIX), ("tnx", MD.TNX)):
        B = taglia(ctx[sym], T, live) if sym in ctx else None
        if B is not None and len(B["t"]) and T - int(B["t"][-1]) < 5 * 86400:
            out[chiave] = float(B["c"][-1])
    if MD.TNX in ctx:
        var = [v for v in (variazione_oggi(ctx[MD.TNX], T, live), variazione_oggi(ctx[MD.TNX], T, live, True)) if v is not None]
        out["tnx_pct"] = max(var) if var else None
    return out


def stato_indice(rif, side, piatto=0.10):
    """Un riferimento (indice o settore) rispetto al segnale, dal suo movimento dall'apertura di oggi: allineato, contrario,
    piatto (sotto lo 0,10%) o non disponibile. rif: {"ticker", "var" da ieri, "oggi" dall'apertura}."""
    if not rif or rif.get("oggi") is None:
        nome = (rif or {}).get("ticker") or "indice"
        return {"ticker": nome, "var": None, "oggi": None, "stato": "non disponibile", "allineato": False,
                "testo": f"{nome}: dati non disponibili"}
    x = rif["oggi"]
    stato = ("piatto" if abs(x) < piatto else "senza confronto" if not side      # titolo senza direzione: neutro
             else "allineato" if (x > 0) == (side > 0) else "contrario")
    nome = MD.NOMI_SETTORE.get(rif["ticker"]) or (MD.INDICI.get(rif["ticker"]) or ("",))[0]
    ieri = "" if rif.get("var") is None else f", {NT.pct(rif['var'])} da ieri"
    return {"ticker": rif["ticker"], "var": rif.get("var"), "oggi": x, "stato": stato, "allineato": stato == "allineato",
            "testo": f"{rif['ticker']}{f' ({nome})' if nome else ''} {NT.pct(x)} dall'apertura{ieri}: {stato}"}


def stato_settore(rif, side, piatto=0.10):
    """Come stato_indice; "non disponibile" se il titolo non ha un riferimento settoriale (nessun punto, nessun blocco)."""
    if rif:
        return stato_indice(rif, side, piatto)
    return {"ticker": "", "var": None, "oggi": None, "stato": "non disponibile", "allineato": False,
            "testo": "riferimento settoriale non disponibile"}


def stato_conti(evento, T, W):
    """I prossimi conti trimestrali rispetto all'istante T (epoch). evento: {"inizio", "fine"} (epoch) o None se la data
    non si conosce. Ritorna {"noto", "vicini" (entro 24 ore: leva massima 2x), "flat" (entro un'ora o durante la seduta),
    "testo"}."""
    if not evento:
        return {"noto": False, "vicini": False, "flat": False, "testo": "Conti trimestrali: data non disponibile, controllala"}
    ore, f = (evento["inizio"] - T) / 3600, W["filtri"]
    quando = dt.datetime.fromtimestamp(int(evento["inizio"]), CE.ROME)
    in_corso = ore <= 0 and T <= evento["fine"]
    flat = in_corso or 0 < ore < f["utili_flat_ore"]
    vicini = flat or 0 < ore < f["utili_leva2_ore"]
    testo = (f"Conti trimestrali attesi {quando:%d/%m} alle {quando:%H:%M} circa" if ore > 0 or in_corso else
             "Conti trimestrali: nessuno nelle prossime 24 ore")
    return {"noto": True, "vicini": vicini, "flat": flat, "testo": testo + (": leva massima 2x" if vicini and not flat else "")}


def chiave_nome(nome):
    """La parola che identifica la società nei titoli delle notizie ("NVIDIA Corporation" → "nvidia"); due parole
    quando la prima è generica ("Bank of America" → "bank of america")."""
    parole = [p for p in re.findall(r"[\w&'’\-]+", (nome or "").lower())]
    if not parole:
        return ""
    if parole[0] not in PAROLE_GENERICHE:
        return parole[0]
    n = 3 if len(parole) > 2 and parole[1] in ("of", "and", "&") else 2
    return " ".join(parole[:n])


def notizie_critiche(notizie, sym, nome):
    """Le notizie critiche sulla società: {"negative": [...], "positive": [...]} (titoli). notizie: MD.notizie_recenti().
    Contano solo i titoli che nominano la società o il suo simbolo."""
    out = {"negative": [], "positive": []}
    chiave, tic = chiave_nome(nome), re.escape(sym.split(".")[0])
    for n in (notizie or {}).get("titoli") or []:
        titolo = n.get("titolo") or ""
        basso = titolo.lower()
        if not ((chiave and re.search(rf"\b{re.escape(chiave)}\b", basso)) or re.search(rf"\b{tic}\b", titolo)):
            continue
        for tipo, parole in (("negative", NOTIZIE_NEGATIVE), ("positive", NOTIZIE_POSITIVE)):
            if any(re.search(rf"\b{re.escape(p)}", basso) for p in parole):
                out[tipo].append(titolo)
    return out


# ---------------------------------------------------------------- valutazione di un candidato

def valuta(x, B, T, live, W, sessione, indice=None, settore=None, macro=None, scudo=None, conti=None, quota=None,
           meta=None, ritardo=0.0):
    """Valuta un candidato all'istante T (datetime). x: ticker, nome, mercato, borsa, valuta, rvol_giorno, gruppo (settore
    per il limite di concentrazione), crescita (True se sensibile ai tassi), altri (True per le società europee fuori dagli
    indici: mai FORTE) e, dalle statistiche giornaliere, prec (chiusura di ieri), atr_giorno, rsi_ieri, beta. B: barre a 5
    minuti (indici: volumi dell'ETF). indice, settore: {"ticker", "var", "oggi"} dei riferimenti (None se non c'è). macro:
    stato_macro(). scudo: scudo_liquidita() del mercato. conti: {"inizio",
    "fine"} dei prossimi conti trimestrali. sessione: (apertura, chiusura) di oggi del mercato. ritardo: minuti di ritardo
    dei dati del mercato (borse europee: circa 15); le misure si fanno all'ora dei dati, le scadenze all'ora vera.
    Ritorna il dizionario con tutti i campi dell'avviso."""
    import numpy as np
    par, filtri, app = W["parametri"], W["filtri"], W["appresi"]
    Ts, spread, macro, piatto = T.timestamp(), par["spread_pct"], macro or {}, par["indice_piatto_pct"]
    v = dict(x, ora=T, veto=[], blocchi=[], gravi=0, classe="FLAT", segnale=False, osservabile=False, score=0.0, lato=None,
             side=0, regola=None, prova=None, misure={}, mancano=[], rvol=x.get("rvol_giorno"), timing=None, limite=None,
             fascia=None, valido_fino=None, ingresso=None, stop=None, stop_pct=None, target=None, target_pct=None, rr=None,
             leva=None, perdita_stop_pct=None, guadagno_target_pct=None, spread_pct=spread, vwap=None, ema9=None, prezzo=None,
             fonte_prezzo="Yahoo", ora_dati=T, ritardo=0.0, orizzonti={}, indice=stato_indice(indice, 0, piatto),
             settore=stato_settore(settore, 0, piatto), macro=macro, tassi=False, gap_pct=None, gap_atr=None, gap_estremo=False,
             scudo=scudo, conti=stato_conti(conti, Ts, W), fine_seduta=sessione[1], annunci=[], vicinanza=0.0,
             quota_pct=W["dimensionamento"]["indice_pct" if x["ticker"].startswith("^") else "azione_pct"],
             punti=dict.fromkeys(PUNTI, 0.0))

    def ferma(testo, dove="blocchi", grave=True):
        """Annota un motivo di FLAT. grave=False: la regola resta rispettata, il caso si osserva comunque nel registro."""
        v[dove].append(testo)
        v["gravi"] += 1 if grave else 0

    T_dati = Ts - ritardo * 60                                    # l'istante a cui arrivano i dati
    Bc = taglia(B, Ts if live else T_dati, live)
    S = sedute(Bc)
    tz = MD.tz_di(x["ticker"])
    if not S or dt.datetime.fromtimestamp(int(Bc["t"][S[-1][0]]), tz).date() != T.astimezone(tz).date():
        ferma("seduta di oggi senza barre", "veto")
        return v
    a, b = S[-1]
    if b - a < 2:
        ferma("seduta appena iniziata", "veto")
        return v
    t, o, h, l, c = Bc["t"], Bc["o"], Bc["h"], Bc["l"], Bc["c"]
    e = T_dati - int(t[a])
    O, P = float(o[a]), float(c[b - 1])
    inizio, ora_dati = int(t[b - 1]), min(int(t[b - 1]) + BAR, Ts)
    scambio = int((meta or {}).get("regularMarketTime") or 0) if live else 0
    if inizio <= scambio < ora_dati:                              # ora dell'ultimo scambio, dentro l'ultima barra
        ora_dati = scambio
    if quota and Ts - quota["ts"] <= 600 and quota["prezzo"] > 0:
        scarto = abs(quota["prezzo"] / P - 1) * 100
        if scarto > par["scarto_finnhub_max_pct"]:
            ferma(f"prezzo non confermato: Finnhub e Yahoo distanti {NT.num(scarto)}%")
        else:
            P, ora_dati, v["fonte_prezzo"] = quota["prezzo"], quota["ts"], "Finnhub"
    v["ora_dati"] = dt.datetime.fromtimestamp(ora_dati, CE.ROME)
    v["ritardo"] = (Ts - ora_dati) / 60 if live else ritardo
    if v["ritardo"] > par["ritardo_max_min"]:
        ferma(f"dati in ritardo di {v['ritardo']:.0f} minuti")
    # 1. misure
    vw = vwap_cumulato(Bc, a, b)
    vwap = float(vw[-1]) if not np.isnan(vw[-1]) else None
    k0 = max(0, b - 240)
    ema9 = ema(c[k0:b], 9) if b - k0 >= 9 else None
    bc = b - 1 if live and int(t[b - 1]) + BAR > T_dati else b    # le barre concluse
    massimo, minimo = max(float(h[a:b].max()), P), min(float(l[a:b].min()), P)
    r5 = rvol5(Bc, S, e)
    rvol = r5 if r5 is not None else x.get("rvol_giorno")
    side = 1 if P > O else -1 if P < O else 0
    prec, atr_g = x.get("prec"), x.get("atr_giorno")
    if not prec or not atr_g:
        prec5, atr5g = atr_giornaliero(Bc, S)
        prec, atr_g = prec or prec5, atr_g or atr5g
    gap_pct, gap_atr, gap_estremo = gap_guard(O, prec, atr_g, filtri["gap_max_atr"])
    orizzonti = {"5m": tendenza(c[:bc]), "15m": tendenza(aggrega(Bc, S[-12:], T_dati, 900)[2]),
                 "1h": tendenza(aggrega(Bc, S[-25:], T_dati)[2])}
    idx, sett = stato_indice(indice, side, piatto), stato_settore(settore, side, piatto)
    var = (P / prec - 1) * 100 if prec else None
    misure = {"minuti": e / 60, "rvol": rvol, "movimento": side * (P - O) / atr_g if atr_g else None, "gap": gap_atr,
              "atr_pct": atr_g / P * 100 if atr_g else None, "rsi_ieri": x.get("rsi_ieri"), "beta": x.get("beta"),
              "indice_oggi": idx["oggi"], "forza_relativa": None if var is None or idx["var"] is None else var - idx["var"],
              "posizione": ((P - minimo) if side > 0 else (massimo - P)) / (massimo - minimo) if massimo > minimo else 0.5}
    v.update(prezzo=P, apertura=O, vwap=vwap, ema9=ema9, rvol=rvol, side=side, lato={1: "LONG", -1: "SHORT"}.get(side),
             var_pct=var, misure=misure, gap_pct=gap_pct, gap_atr=gap_atr, gap_estremo=gap_estremo, orizzonti=orizzonti,
             indice=idx, settore=sett,
             tassi=bool(side > 0 and x.get("crescita") and (macro.get("tnx_pct") or 0) > filtri["tnx_max_pct"]))
    # 2. direzione e orario (veto assoluto)
    if side == 0:
        ferma("prezzo uguale all'apertura: nessuna direzione", "veto")
        return v
    if vwap is None:
        ferma("VWAP non disponibile (nessun volume)", "veto")
    elif side * (P - vwap) <= 0:
        ferma(f"prezzo {'sotto' if side > 0 else 'sopra'} il VWAP: mai {v['lato']} {'sotto' if side > 0 else 'sopra'} il VWAP", "veto")
    entra_da, entra_fino = CE.finestra_ingressi(sessione, par["minuti_iniziali_esclusi"], par["minuti_finali_esclusi"])
    if T_dati < entra_da.timestamp():                             # servono 15 minuti di seduta nei dati
        ferma(f"orario: primi {par['minuti_iniziali_esclusi']} minuti di seduta", "veto")
    elif T >= entra_fino:
        ferma(f"orario: ultima ora di seduta (ingressi fino alle {entra_fino:%H:%M})", "veto")
    margine = dt.timedelta(minutes=filtri["scudo_macro_min"])
    v["annunci"] = [(ente, q) for ente, q in annunci_tassi(T.date()) if T < q + margine]
    for ente, q in v["annunci"]:                                  # scudo macro: né segnali né ordini ancora validi
        if T >= q - margine:
            ferma(f"scudo eventi macro: decisione sui tassi della {ente} alle {q:%H:%M}", grave=False)
        else:
            entra_fino = min(entra_fino, q - margine)
    # 3. la regola di ingresso
    nome, r = regola_di(x["ticker"], x["mercato"], v["lato"], W)
    if r is None:                                                 # solo osservazione: score con le due misure comuni
        media = confronta(misure, {"rvol": [1.25, None], "movimento": [1.0, None]})[0] / 2
        v["mancano"] = ["sugli indici nessuna regola supera lo spread: solo osservazione" if x["ticker"].startswith("^") else
                        f"nessuna regola LEVA {v['lato']} attiva per {'le borse europee' if x['mercato'] == 'EU' else 'gli USA'}"]
    else:
        media, _, mancano = confronta(misure, r["condizioni"])
        v["vicinanza"] = media
        lo, hi = r["minuti"]
        if not lo <= misure["minuti"] <= hi:
            da, fino = (sessione[0] + dt.timedelta(minutes=round(q + ritardo)) for q in (lo, hi))
            mancano.insert(0, f"fuori dalla sua fascia oraria ({da:%H:%M}-{fino:%H:%M})")
            v["vicinanza"] = 0.0
            media *= 0.5 + 0.5 * _c(1 - max(lo - misure["minuti"], misure["minuti"] - hi) / 60)
        v.update(regola=nome, prova=r["prova_altri"] if x.get("altri") else r["prova"], mancano=mancano)
    if v["mancano"]:
        ferma("; ".join(v["mancano"]), "veto")
    # 4. conferme e blocchi
    if sett["stato"] == "contrario":
        ferma(f"settore contrario: {sett['testo']}", grave=False)
    if v["conti"]["flat"]:
        ferma("conti trimestrali entro un'ora o durante la seduta", grave=False)
    if r is not None and rvol is not None and rvol < app["rvol_min"] and not v["mancano"]:
        ferma(f"volume minimo dell'allenamento: {_soglia(rvol, app['rvol_min'], 2)} < {NT.num(app['rvol_min'])}", grave=False)
    penalita = (W["penalita"].get(nome) or {}).get("punti") or 0.0
    v["punti"] = punteggio(media, rvol, orizzonti, side, idx["stato"], sett["stato"], W, v["tassi"], penalita)
    v["score"] = _c(sum(v["punti"].values()) * (SENZA_REGOLA if v["mancano"] else 1.0), 0.0, 100.0)
    soglia, forte = soglie(W, macro.get("vix"))
    v["classe"] = "FLAT" if v["score"] < soglia else "FORTE" if v["score"] >= forte and not x.get("altri") else "MODERATO"
    if v["classe"] == "FLAT" and not v["mancano"]:
        ferma(f"score sotto la soglia: {NT.punti(v['score'], 1)} < {NT.num(soglia, 0)}"
              + (f" (VIX {NT.num(macro['vix'])} sopra {NT.num(filtri['vix_max'], 0)})" if soglia != soglie(W)[0] else ""), grave=False)
    if r is None or vwap is None or not atr_g:
        return v
    # 5. piano operativo: ingresso, stop-loss, target
    if not gap_estremo:
        v.update(timing="ENTRA ORA", ingresso=P, limite=P + side * par["limite_entra_atr"] * atr_g,
                 valido_fino=min(T + dt.timedelta(minutes=par["validita_entra_min"]), entra_fino))
    else:                                                         # gap_guard: solo sul ritracciamento verso VWAP ed EMA9
        e9 = ema9 if ema9 is not None else vwap
        lo, hi = (vwap, max(vwap, min(e9, P))) if side > 0 else (min(vwap, max(e9, P)), vwap)
        limite = (lo + hi) / 2
        v.update(timing="ATTENDI PREZZO TARGET", ingresso=limite, limite=limite, fascia=(lo, hi),
                 valido_fino=min(T + dt.timedelta(minutes=par["validita_attesa_min"]), entra_fino))
    ingresso = v["ingresso"]
    stop_pct = r["stop_atr"] * app["stop_x"] * atr_g / ingresso * 100
    target_pct = target_minimo(stop_pct, spread, r["rr"])
    v.update(stop=ingresso * (1 - side * stop_pct / 100), stop_pct=stop_pct, target=ingresso * (1 + side * target_pct / 100),
             target_pct=target_pct, rr=r["rr"], stop_x=app["stop_x"])
    # 6. leva
    leva = leva_massima(leva_tetto(v["classe"], W, scudo, v["conti"]["vicini"]), stop_pct + spread, W)
    if leva is None:
        ferma(f"titolo troppo volatile: con leva 2x lo stop costerebbe il {NT.num(2 * (stop_pct + spread), 1)}% del capitale "
              f"investito (massimo {NT.num(par['perdita_stop_max_pct'], 0)}%)", grave=False)
    else:
        v.update(leva=leva, perdita_stop_pct=leva * (stop_pct + spread), guadagno_target_pct=leva * (target_pct - spread))
    v["segnale"] = not v["veto"] and not v["blocchi"]
    v["osservabile"] = v["gravi"] == 0 and not v["segnale"]
    return v


# ---------------------------------------------------------------- esito di un'operazione (monitoraggio e verifica)

def esito_operazione(B, sig, fine_ts, fino_a_chiusura=False, chiusura_ts=None):
    """Simula l'operazione di un segnale sulle barre a 5 minuti che iniziano dopo il segnale, fino a fine_ts.
    sig: lato, ts, limite, valido_fino (epoch), stop, target, timing.
    - Ingresso: prima barra con minimo ≤ limite (LONG) o massimo ≥ limite (SHORT) entro valido_fino, al prezzo
      migliore tra l'apertura della barra e il limite. Per ATTENDI, una chiusura dalla parte sbagliata del VWAP prima
      dell'ingresso annulla il setup.
    - Dopo l'ingresso, barra per barra: stop toccato (prima, per prudenza), target toccato; con fino_a_chiusura, uscita
      all'ultima barra.
    Ritorna {"esito", "ora_ingresso", "prezzo_ingresso", "ora_uscita", "prezzo_uscita", "rend_pct", "vwap", "mae_pct",
    "mfe_pct", "dopo_stop"}: esito è NON ESEGUITO, IN ATTESA, ANNULLATO, IN CORSO, STOP, TARGET o CHIUSURA (all'orario di
    chiusura chiusura_ts, se dato). mae_pct e mfe_pct: il massimo movimento contro e a favore, in % dall'ingresso, fino
    all'uscita. dopo_stop: solo con esito STOP, True se più tardi nella stessa seduta il target è arrivato comunque."""
    import numpy as np
    side = 1 if sig["lato"] == "LONG" else -1
    t0 = int(sig["ts"])
    S = sedute(B)
    seg = next(((a, b) for a, b in S if 0 <= t0 - int(B["t"][a]) < 14 * 3600), None)      # la seduta del segnale
    out = {"esito": "IN ATTESA" if fine_ts < int(sig["valido_fino"]) else "NON ESEGUITO", "ora_ingresso": None,
           "prezzo_ingresso": None, "ora_uscita": None, "prezzo_uscita": None, "rend_pct": None, "vwap": None,
           "mae_pct": None, "mfe_pct": None, "dopo_stop": None}
    if seg is None:
        return out
    a, b = seg
    vw = vwap_cumulato(B, a, b)
    inizio = -(-t0 // BAR) * BAR                                # prima barra che inizia dopo il segnale
    ingresso = None
    contro = favore = 0.0
    stop, target = float(sig["stop"]), float(sig["target"])
    for i in range(a, b):
        ts = int(B["t"][i])
        if ts < inizio:
            continue
        if ts + BAR > fine_ts and not (fino_a_chiusura and i == b - 1):
            break
        o, h, l, c = (float(B[k][i]) for k in ("o", "h", "l", "c"))
        vwi = vw[i - a]
        if ingresso is None:
            if ts >= int(sig["valido_fino"]):
                out["esito"] = "NON ESEGUITO"
                return out
            lim = float(sig["limite"])
            if (side > 0 and l <= lim) or (side < 0 and h >= lim):
                ingresso = min(o, lim) if side > 0 else max(o, lim)
                out.update(ora_ingresso=ts, prezzo_ingresso=ingresso)
            else:
                if sig.get("timing", "").startswith("ATTENDI") and not np.isnan(vwi) and side * (c - vwi) < 0:
                    out.update(esito="ANNULLATO", ora_uscita=ts + BAR, prezzo_uscita=c, vwap=float(vwi))
                    return out
                continue
        peggio, meglio = (l, h) if side > 0 else (h, l)
        if side * (peggio - stop) <= 0:
            esci, esito = stop if side * (o - stop) > 0 else o, "STOP"
            contro = max(contro, -side * (esci / ingresso - 1) * 100)
        else:
            contro = max(contro, -side * (peggio / ingresso - 1) * 100)
            if side * (meglio - target) >= 0:
                esci, esito = target if side * (target - o) > 0 else o, "TARGET"
                favore = max(favore, side * (esci / ingresso - 1) * 100)
            else:
                favore = max(favore, side * (meglio / ingresso - 1) * 100)
                if not (fino_a_chiusura and i == b - 1):
                    continue
                esci, esito = c, "CHIUSURA"
        fine_barra = ts + BAR if chiusura_ts is None else min(ts + BAR, int(chiusura_ts))
        dopo = (B["h"] if side > 0 else B["l"])[i + 1:b]
        out.update(esito=esito, ora_uscita=fine_barra, prezzo_uscita=esci, rend_pct=side * (esci / ingresso - 1) * 100,
                   vwap=None if np.isnan(vwi) else float(vwi), mae_pct=contro, mfe_pct=favore,
                   dopo_stop=bool((side * (dopo - target) >= 0).any()) if esito == "STOP" else None)
        return out
    if ingresso is not None:
        out.update(esito="IN CORSO", mae_pct=contro, mfe_pct=favore)
    return out


# ---------------------------------------------------------------- registro (predictions_log.csv)

def _r(x, d=4):
    return "" if x is None else round(float(x), d)


def riga_registro(v, inviato, motivo, origine="dal vivo"):
    pt, m, mis = v["punti"], v.get("macro") or {}, v["misure"]
    return {"data": f"{v['ora']:%Y-%m-%d}", "ora": f"{v['ora']:%H:%M}", "ts": int(v["ora"].timestamp()), "origine": origine,
            "motore": "intraday", "ticker": v["ticker"], "nome": v["nome"], "mercato": v["mercato"],
            "valuta": v.get("valuta") or "", "gruppo": v.get("gruppo") or "", "lato": v["lato"] or "", "classe": v["classe"],
            "score": _r(v["score"], 2), "inviato": "sì" if inviato else "no", "motivo": motivo, "regola": v["regola"] or "",
            "minuti": _r(mis.get("minuti"), 0), "rvol": _r(mis.get("rvol"), 2), "movimento": _r(mis.get("movimento"), 2),
            "gap": _r(mis.get("gap"), 2), "atr_pct": _r(mis.get("atr_pct"), 2), "rsi_ieri": _r(mis.get("rsi_ieri"), 1),
            "beta": _r(mis.get("beta"), 2), "forza_relativa": _r(mis.get("forza_relativa"), 2),
            "posizione": _r(mis.get("posizione"), 2), "indice_rif": v["indice"]["ticker"],
            "indice_oggi": _r(v["indice"]["oggi"], 3), "settore_rif": v["settore"]["ticker"],
            "settore_oggi": _r(v["settore"]["oggi"], 3),
            "orizzonti": " ".join(f"{k}{'+' if s > 0 else '-' if s < 0 else '='}" for k, s in v["orizzonti"].items()),
            "vix": _r(m.get("vix"), 2), "tnx_pct": _r(m.get("tnx_pct"), 2), "scudo": (v["scudo"] or {}).get("motivo") or "",
            **{f"pt_{k}": _r(pt[k], 1) for k in PUNTI},
            "timing": v["timing"] or "", "prezzo": _r(v["prezzo"], 5), "limite": _r(v["limite"], 5),
            "valido_fino": int(v["valido_fino"].timestamp()) if v["valido_fino"] else "", "stop": _r(v["stop"], 5),
            "stop_x": v.get("stop_x") or "", "target": _r(v["target"], 5), "rr": _r(v["rr"], 2), "leva": v["leva"] or "", "quota_pct": v["quota_pct"],
            "vwap": _r(v["vwap"], 5)}


def leggi_registro():
    try:
        with open(CE.percorso(REGISTRO), encoding="utf-8", newline="") as fh:
            return list(csv.DictReader(fh))
    except OSError:
        return []


def scrivi_registro(righe):
    if CE.a_secco() and not os.environ.get("BOT_MEMORIA"):
        return
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLONNE, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    for r in righe:
        w.writerow({k: r.get(k, "") for k in COLONNE})
    CE.scrivi_atomico(CE.percorso(REGISTRO), buf.getvalue())


def aggiungi_al_registro(nuove):
    if nuove:
        scrivi_registro(leggi_registro() + nuove)


# ---------------------------------------------------------------- scansione completa

def _tabella(valutati, log):
    log(f"{'titolo':10s} {'lato':5s} {'score':>5s} {'RVOL':>5s} {'mov':>6s} {'regola':21s} esito")
    for v in sorted(valutati, key=lambda z: -z["score"]):
        esito = v.get("esito_scan") or "; ".join(v["veto"] + v["blocchi"])[:150]
        log(f"{v['ticker']:10s} {(v['lato'] or '-'):5s} {v['score']:5.1f} {(v['rvol'] or 0):5.2f} "
            f"{(v['misure'].get('movimento') or 0):+6.2f} {(v['regola'] or '-'):21s} {esito}")


def monitora(stato, dati, ora, live, log, cambio=None, ritardo=None, W=None):
    """Segue i segnali inviati oggi: ingresso, stop, target, setup annullato o scaduto (un messaggio ciascuno), in ordine
    di tempo. Dopo due stop-loss di fila scatta il circuit breaker: nessun nuovo segnale fino al giorno dopo.
    cambio: EUR/USD della scansione, per gli euro accanto ai prezzi in dollari. ritardo: minuti di ritardo dei dati di
    ogni mercato: un setup si dichiara scaduto solo quando i dati coprono tutta la sua validità."""
    Ts, W = ora.timestamp(), W or carica_pesi()
    spread, eventi = W["parametri"]["spread_pct"], []
    for tic, s in stato["segnali"].items():
        if s.get("stato") not in ("in attesa", "attivo") or tic not in dati:
            continue
        B = taglia(dati[tic][0], Ts, live)
        e = esito_operazione(B, s, Ts - (ritardo or {}).get(s.get("mercato"), 0) * 60)
        evento = {"STOP": "STOP TOCCATO", "TARGET": "TARGET RAGGIUNTO", "ANNULLATO": "ANNULLATO",
                  "NON ESEGUITO": "SCADUTO"}.get(e["esito"])
        if e["prezzo_ingresso"] is not None and s["stato"] == "in attesa":
            s.update(stato="attivo", ingresso=round(e["prezzo_ingresso"], 5))
        if len(B["t"]):
            s["ultimo"] = round(float(B["c"][-1]), 5)
        if evento:
            eventi.append((e["ora_uscita"] or s["valido_fino"], tic, s, evento, e))
    for quando, tic, s, evento, e in sorted(eventi, key=lambda z: (z[0], z[1])):
        ora_evento = dt.datetime.fromtimestamp(quando, CE.ROME)
        if not NT.invia(NT.testo_aggiornamento(tic, s, evento, ora_evento, e["prezzo_uscita"], e["rend_pct"], e["vwap"],
                                               cambio=cambio, spread=spread), log=log):
            continue
        s.update(stato="chiuso", esito=e["esito"], rend_pct=None if e["rend_pct"] is None else round(e["rend_pct"], 3))
        stato["invii"].append({"ora": f"{ora:%H:%M}", "tipo": "aggiornamento", "ticker": tic, "evento": evento})
        if evento == "TARGET RAGGIUNTO":
            stato["stop_di_fila"] = []
        elif evento == "STOP TOCCATO":
            stato["stop_di_fila"] = stato["stop_di_fila"] + [f"{tic} alle {ora_evento:%H:%M}"]
    if len(stato["stop_di_fila"]) >= W["filtri"]["stop_di_fila_max"] and not stato.get("sospeso"):
        if NT.invia(NT.testo_sospensione(stato["stop_di_fila"], ora), log=log):
            stato["sospeso"] = f"{ora:%H:%M}"
            stato["invii"].append({"ora": f"{ora:%H:%M}", "tipo": "circuit breaker"})


def movimenti(simboli, ctx, dati, T_stat, ora, live, ritardo):
    """I movimenti di indici e settori: {simbolo: {"ticker", "var" % dalla chiusura di ieri, "oggi" % dall'apertura}}. Nelle
    simulazioni i dati europei si fermano 15 minuti prima, come dal vivo."""
    out = {}
    for r in simboli:
        europeo = MD.mercato_di(r) == "EU" or r.endswith(".Z")
        Ts = ora.timestamp() - (ritardo.get("EU", 0) * 60 if europeo and not live else 0)
        B = ctx[r] if r in ctx else (dati.get(r) or (None,))[0]
        if B is None:
            out[r] = {"ticker": r, "var": None, "oggi": None}
            continue
        prec = MD.prec_di(T_stat.get(r), CE.seduta_precedente(ora.date(), MD.mercato_di(r))) if MD.mercato_di(r) else None
        var = variazione_oggi(B, Ts, live)
        if var is not None and prec:                              # con la chiusura ufficiale di ieri, quando c'è
            var = (float(taglia(B, Ts, live)["c"][-1]) / prec - 1) * 100
        out[r] = {"ticker": r, "var": var, "oggi": variazione_oggi(B, Ts, live, True)}
    return out


def _candidati(fonte, U, ora, ingressi, ritardo, indici, W, log):
    """Il paniere di adesso e i candidati: ({ticker: dati della selezione}, stato del paniere)."""
    simboli = [s for s in MD.simboli_universo(U) if MD.mercato_di(s) in ingressi]
    st_oggi, info = fonte.stato_oggi(simboli, ora)
    if not st_oggi:
        if all(ora.timestamp() - ritardo.get(m, 0) * 60 < s[0].timestamp() + BAR for m, s in ingressi.items()):
            log("borse appena aperte: i primi prezzi di oggi non sono ancora arrivati")
            return {}, {}
        raise RuntimeError(f"nessun prezzo disponibile per i {len(simboli)} titoli dei mercati aperti")
    caldi, esclusi = MD.seleziona(U, st_oggi, ora, ingressi, ritardo=ritardo, precedenza=precedenza(indici, W))
    su = sum(1 for c in caldi if c["mov_atr"] > 0)
    log(f"paniere: {info} · selezionati {len(caldi)} ({su} al rialzo, {len(caldi) - su} al ribasso, "
        f"{sum(1 for c in caldi if c['vicino'])} vicini a una regola) · esclusi: "
        + ", ".join(f"{k} {n}" for k, n in esclusi.most_common()))
    cand = {c["ticker"]: c for c in caldi}
    cand.update({i: {"ticker": i, "mercato": MD.mercato_di(i)} for i in MD.INDICI if MD.mercato_di(i) in ingressi})
    return cand, st_oggi


def _cerca(fonte, ora, live, W, stato, aperti, ingressi, seguiti, log):
    """Scoperta e valutazione dei candidati. Ritorna (valutati, barre a 5 minuti, cambio EUR/USD, ritardo dei dati)."""
    U = fonte.universo(ora)
    ctx = fonte.contesto(MD.simboli_contesto(ingressi), ora)
    mancano = [s for s in MD.simboli_contesto(ingressi) if s not in ctx]
    if mancano:
        log("contesto non disponibile: " + ", ".join(mancano))
    indici = [i for i in MD.INDICI if MD.mercato_di(i) in ingressi]
    dati = MD.in_parallelo(lambda s: fonte.barre5(s, ora), indici + [MD.PROXY_VOLUME[i] for i in indici if i in MD.PROXY_VOLUME])
    ritardo = {m: MD.ritardo_dati(dati, m, ora) if live else MD.RITARDO_STORICO.get(m, 0) for m in aperti}
    T_stat = (U.get("statistiche") or {}).get("titoli") or {}
    rif = movimenti(indici, ctx, dati, T_stat, ora, live, ritardo)
    cand, st_oggi = _candidati(fonte, U, ora, ingressi, ritardo, rif, W, log)
    if cand and MD.aggiorna_settori(U, list(cand), log) and live:
        MD.salva_universo(U)                                      # settori appena imparati: chiesti una volta sola
    servono = [s for s in dict.fromkeys(list(cand) + seguiti) if s not in dati]
    dati.update(MD.in_parallelo(lambda s: fonte.barre5(s, ora), servono, worker=12))
    mancano = [s for s in servono if s not in dati]
    if mancano:
        log("barre a 5 minuti non disponibili: " + ", ".join(mancano))
    if cand and not any(t in dati for t in cand):
        raise RuntimeError(f"barre a 5 minuti non disponibili per nessuno dei {len(cand)} candidati")
    for s, proxy in MD.PROXY_VOLUME.items():
        if s in dati:
            dati[s] = (MD.con_volume_proxy(dati[s][0], (dati.get(proxy) or (None,))[0]), dati[s][1])
    volumi = MD.volume_mercato(U, st_oggi, ora, ingressi, ritardo)
    scudo = {m: scudo_liquidita(ora.date(), m, volumi.get(m), W) for m in ingressi}
    macro = stato_macro(ctx, ora.timestamp(), live)
    log("volume complessivo sulla media a 20 sedute: "
        + (", ".join(f"{m} {NT.num(q * 100, 0)}%" for m, q in sorted(volumi.items())) or "non ancora misurabile")
        + f" · VIX {NT.num(macro['vix'])} · Treasury 10 anni {NT.num(macro['tnx'], 3)} ({NT.pct(macro['tnx_pct'])})"
        + "".join(f" · scudo di liquidità {m}: {s['motivo']}" for m, s in sorted(scudo.items()) if s))
    rif.update(movimenti({r for r in (MD.settore_rif(U, t) for t in cand) if r}, ctx, dati, T_stat, ora, live, ritardo))
    valutati = _valuta_tutti(fonte, U, cand, dati, rif, ora, live, W, aperti, macro, scudo, ritardo, log)
    cambio = NT.cambio_del_momento(stato, lambda q: MD.cambio_da_barre(ctx.get(MD.CAMBIO_EURUSD), q.timestamp(), live)
                                   or fonte.cambio(q), ora, log) if "US" in aperti else None
    return valutati, dati, cambio, ritardo


def quasi_segnale(v):
    """True se a un titolo mancava poco per rispettare la sua regola: nella fascia oraria giusta, dalla parte giusta del VWAP,
    con le condizioni rispettate o quasi (vicinanza media almeno QUASI) e nessun altro motivo grave per scartarlo."""
    return bool(v["mancano"]) and v["gravi"] == 1 and v["vicinanza"] >= QUASI and v["stop"] is not None


def tieni_ombre(stato, valutati, origine):
    """Aggiorna i quasi-segnali di oggi in sent_alerts_today.json: per ogni titolo e direzione il momento con lo score più alto,
    e solo i migliori. La sera daily_trainer.py verifica come sarebbero andati."""
    ombre = stato["ombre"]
    for v in valutati:
        chiave = f"{v['ticker']} {v['lato']}"
        if quasi_segnale(v) and v["score"] > float((ombre.get(chiave) or {}).get("score") or 0):
            ombre[chiave] = dict(riga_registro(v, False, "; ".join(v["mancano"] + v["blocchi"]), origine), inviato="ombra")
    stato["ombre"] = dict(sorted(ombre.items(), key=lambda z: -float(z[1]["score"]))[:OMBRE_IN_MEMORIA])


def idee(valutati, n=3):
    """Per il Quadro del mercato: le azioni più forti (LONG) e più deboli (SHORT) di adesso tra i candidati, a qualsiasi ora. Prezzo
    dalla parte giusta di apertura e VWAP, almeno 0,25 ATR dall'apertura, volume relativo da 1,25 in su, dati freschi e niente conti
    trimestrali a ridosso; prima quelle con più volume e con l'indice dalla loro parte (il criterio misurato in PROVA_IDEE). Ogni
    idea porta con sé v["idea"]: lo stop-loss a 1 ATR giornaliero."""
    out = {"LONG": [], "SHORT": []}
    for v in sorted(valutati, key=lambda z: (-(z["punti"]["rvol"] + z["punti"]["indice"]), -(z["misure"].get("movimento") or 0))):
        m = v["misure"]
        if (v["ticker"].startswith("^") or not v["side"] or v["vwap"] is None or v["gravi"] > bool(v["mancano"]) or v["conti"]["flat"]
                or (m.get("rvol") or 0) < 1.25 or (m.get("movimento") or 0) < 0.25 or not m.get("atr_pct") or len(out[v["lato"]]) >= n):
            continue
        v["idea"] = {"stop_pct": m["atr_pct"], "stop": v["prezzo"] * (1 - v["side"] * m["atr_pct"] / 100)}
        out[v["lato"]].append(v)
    return out


def _manda_quadro(fonte, stato, memoria, valutati, fascia, W, ora, cambio, log):
    """Il Quadro del mercato, alle sue ore o su richiesta. Le idee restano nello stato di oggi: la sera daily_trainer.py le verifica."""
    import hourly_engine as HE
    trovate = idee([v for v in valutati if v["ticker"] not in stato["segnali"]])
    vicini = [v for v in sorted(valutati, key=lambda z: -z["score"])          # solo se la fascia oraria della loro regola deve ancora finire
              if v["regola"] and v["misure"]["minuti"] < REGOLE[v["regola"]]["minuti"][1] and v["gravi"] <= bool(v["mancano"])][:3]
    n, vinte, somma = (sum(x[k] for x in memoria["idee"]) for k in (1, 2, 3))
    testo = NT.testo_quadro(ora, CE.mercati_di_ingresso(ora), HE.quadro(ora, stato, fonte, log), trovate, vicini,
                            (n, vinte / n * 100, somma / n) if n >= 20 else None, cambio,
                            "circuit breaker fino a domani" if stato["sospeso"] else f"in pausa {stato['pausa']}" if stato["pausa"] else "")
    if not NT.invia(testo, log=log):
        return
    NT.segna_quadro(stato, fascia, ora)
    if fascia == "chiesto":
        CE.ricorda(quadro_chiesto=None)
    for v in trovate["LONG"] + trovate["SHORT"]:
        stato["idee"].setdefault(f"{v['ticker']} {v['lato']}", {"ts": int(ora.timestamp()), "mercato": v["mercato"],
                                                               "prezzo": round(v["prezzo"], 5), "stop": round(v["idea"]["stop"], 5)})


def _avvisa(fonte, stato, valutati, W, aperti, ora, cambio, origine, log):
    """Manda i segnali, dal più forte, con i limiti di portafoglio e il controllo delle notizie. Ritorna le righe nuove del
    registro: i segnali inviati e, una volta al giorno per titolo e direzione, i casi che rispettavano una regola ma non
    sono partiti."""
    nuove = []
    for v in sorted(valutati, key=lambda z: -z["score"]):
        partito = (stato["segnali"].get(v["ticker"]) or {}).get("lato") == v["lato"]          # il caso è già nel registro come inviato
        if v["segnale"]:
            invia, motivo = NT.decidi_invio(stato, v, W, aperti)
            if invia:
                critiche = notizie_critiche(fonte.notizie(v["ticker"], v["nome"], ora, W["appresi"]["notizie_ore"]),
                                            v["ticker"], v["nome"])
                contrarie = critiche["negative" if v["side"] > 0 else "positive"]
                if contrarie:
                    invia, motivo = False, f"notizia critica contraria: «{contrarie[0][:120]}»"
            conferma = invia and motivo == NT.PASSAGGIO
            testo = (NT.testo_conferma(v, stato["segnali"][v["ticker"]], cambio) if conferma else
                     NT.testo_segnale(v, motivo, cambio, W) if invia else "")
            if invia and NT.invia(testo, log=log):
                if conferma:                                      # stessa operazione: nessuna riga in più nel registro
                    NT.segna_conferma(stato, v)
                else:
                    NT.registra_invio(stato, v, motivo, cambio)
                    nuove.append(riga_registro(v, True, motivo, origine))
                v["esito_scan"] = f"INVIATO ({motivo})"
                continue
            v["esito_scan"] = "invio non riuscito: si riprova al prossimo giro" if invia else motivo
            if invia:
                continue
            v["blocchi"].append(motivo)
        chiave = f"{v['ticker']} {v['lato']}"
        if (v["segnale"] or v["osservabile"]) and not partito and chiave not in stato["osservati"]:
            stato["osservati"][chiave] = f"{ora:%H:%M}"
            nuove.append(riga_registro(v, False, "; ".join(v["veto"] + v["blocchi"]), origine))
    tieni_ombre(stato, valutati, origine)
    return nuove


def esegui_scansione(ora, storico=False, fonte=None, log=print):
    """Una scansione completa all'ora `ora`: scoperta, valutazione, avvisi, Quadro del mercato, promemoria, registro. Nell'ultima ora
    di seduta, quando non si può più entrare, segue solo i segnali già inviati. Ritorna 0 se riuscita."""
    t0 = time.time()
    live = not storico
    aperti = CE.mercati_aperti(ora)
    stato, memoria, W = NT.carica_stato(ora.date()), CE.memoria(), carica_pesi()
    stato["pausa"] = NT.dal(memoria["in_pausa_dal"]) if memoria["paused"] else None
    par, chiesto = W["parametri"], (memoria["quadro_chiesto"] or "").startswith(ora.date().isoformat())
    log(f"== scansione {ora:%d/%m/%Y %H:%M}{' (dati storici)' if storico else ''} · mercati aperti: "
        f"{', '.join(sorted(aperti)) or 'nessuno'} · soglie {'/'.join(NT.num(x, 0) for x in soglie(W))}"
        + (f" · SEGNALI IN PAUSA {stato['pausa']}" if stato["pausa"] else ""))
    if not aperti:
        log("nessuna borsa aperta: niente da scansionare")
        return 0
    try:
        fonte = fonte or (MD.FonteStorica(ora.date(), log) if storico else MD.FonteViva(log))
        NT.chiudi_fine_seduta(stato, aperti)
        seguiti = [t for t, s in stato["segnali"].items() if s.get("stato") in NT.APERTI]
        ingressi = {m: s for m, s in aperti.items()
                    if ora < CE.finestra_ingressi(s, par["minuti_iniziali_esclusi"], par["minuti_finali_esclusi"])[1]}
        if ingressi:
            valutati, dati, cambio, ritardo = _cerca(fonte, ora, live, W, stato, aperti, ingressi, seguiti, log)
        else:
            log("ultima ora di seduta: nessun nuovo ingresso, seguo " + (", ".join(seguiti) or "solo il calendario"))
            if chiesto and NT.invia(NT.testo_quadro_chiuso(ora), log=log):      # /occasioni arrivato all'ultimo minuto utile
                CE.ricorda(quadro_chiesto=None)
            valutati, dati = [], MD.in_parallelo(lambda s: fonte.barre5(s, ora), seguiti)
            ritardo = {m: MD.ritardo_dati(dati, m, ora) if live else MD.RITARDO_STORICO.get(m, 0) for m in aperti}
            cambio = NT.cambio_del_momento(stato, fonte.cambio, ora, log) if any(MD.mercato_di(s) == "US" for s in seguiti) else None
        monitora(stato, dati, ora, live, log, cambio, ritardo, W)
        nuove = _avvisa(fonte, stato, valutati, W, aperti, ora, cambio, "simulazione" if storico else "dal vivo", log)
        aggiungi_al_registro(nuove)
        fascia = NT.quadro_dovuto(stato, ora, chiesto)
        if fascia and valutati:                                   # senza titoli valutati si riprova al giro dopo
            _manda_quadro(fonte, stato, memoria, valutati, fascia, W, ora, cambio, log)
        for m in NT.promemoria_dovuti(stato, ora, aperti):
            if NT.invia(NT.testo_promemoria(m, stato, ora, aperti[m][1], cambio, par["spread_pct"]), log=log):
                NT.segna_promemoria(stato, m, ora)
        NT.scansione_riuscita(stato)
        stato["ultima_scansione"] = ora.astimezone(CE.ROME).isoformat(timespec="minutes")
        if valutati:
            _tabella(valutati, log)
        log(f"(scansione completata in {time.time() - t0:.1f} s; righe nuove nel registro: {len(nuove)})")
        return 0
    except Exception as e:
        log(traceback.format_exc())
        NT.errore_scansione(stato, f"{type(e).__name__}: {e}", ora, log)
        return 1
    finally:
        NT.salva_stato(stato)


def _valuta_tutti(fonte, U, cand, dati, rif, ora, live, W, aperti, macro, scudo, ritardo, log):
    """La valutazione di tutti i candidati con le barre disponibili."""
    T, altri = (U.get("statistiche") or {}).get("titoli") or {}, MD.altri_europei(U)
    quote = fonte.quote([t for t in cand if t in dati and not t.startswith("^")]) if live else {}
    out = []
    for tic, c in cand.items():
        if tic not in dati:
            continue
        st, meta, m = T.get(tic) or {}, dati[tic][1], c["mercato"]
        ieri = CE.seduta_precedente(ora.date(), m)
        x = {"ticker": tic, "nome": MD.nome_di(U, tic), "mercato": m,
             "borsa": st.get("borsa") or meta.get("fullExchangeName") or "", "valuta": st.get("valuta") or meta.get("currency") or "",
             "rvol_giorno": c.get("rvol_giorno"), "atr_giorno": st.get("atr14"), "rsi_ieri": st.get("rsi14"), "beta": st.get("beta"),
             "gruppo": MD.gruppo_settore(U, tic), "crescita": MD.sensibile_ai_tassi(U, tic), "altri": tic in altri,
             "prec": MD.prec_di(st, ieri) or (MD.chiusura_del(meta, ieri, m) if live else None)}
        try:
            out.append(valuta(x, dati[tic][0], ora, live, W, aperti[m], indice=rif.get(MD.indice_rif(U, tic)),
                              settore=rif.get(MD.settore_rif(U, tic)), macro=macro, scudo=scudo.get(m),
                              conti=fonte.conti(U, tic, ora), quota=quote.get(tic), meta=meta, ritardo=ritardo.get(m, 0.0)))
        except Exception as e:
            log(f"{tic}: valutazione non riuscita ({type(e).__name__}: {str(e)[:120]})")
    return out


def main(argv):
    ora, simulata = CE.ora_corrente()
    return esegui_scansione(ora, storico=simulata)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
