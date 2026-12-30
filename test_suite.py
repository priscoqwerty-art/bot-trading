"""Prove formali del bot, senza rete e senza toccare i file di memoria veri.

    python3 -m pytest test_suite.py       (pytest si installa con: pip install pytest)
    python3 test_suite.py                 le stesse prove senza pytest

Che cosa controllano:
- calendario e orari: festivi, mezze sedute, ora legale sfasata, controlli di ogni ora, finestre delle 22:25 e della domenica alle
  18:00, giri di GitHub in ritardo, giorni di festa con dati vuoti;
- motore intraday: le tre regole di ingresso, condizione per condizione, e i veti (VWAP, orari, score), ^TNX, ^VIX, settore,
  indice, orizzonti, gap guard, R:R netto, leva, scudo di liquidità, scudo FED e BCE, conti trimestrali, notizie;
- portafoglio: due segnali per settore, tre posizioni, niente doppioni, circuit breaker, promemoria di chiusura;
- Quadro del mercato: orari, testo, idee e la loro verifica serale, /occasioni;
- motore di ogni ora: modello, misure, decisione, stop e uscita a tempo, freno, dati mancanti;
- avvisi su crolli e salite: livelli toccati, chiusura di ieri, estremi sbagliati, valutazione, orari, niente doppioni, titoli fuori
  dagli otto, leva vera, testo, guasti, esito della sera;
- messaggi: l'etichetta nella prima riga di ogni messaggio, dollari ed euro, effetto del cambio;
- comandi Telegram: /occasioni, /stato, /pausa e /riprendi, solo dalla chat giusta e una risposta sola per comando;
- allenamento: esito candela per candela, netto dall'ingresso, MAE e MFE, diagnosi di ogni causa di errore, shadow trades,
  correzioni e occasioni mancate solo dalla seconda ripetizione, controprova, penalità, registro di 90 sedute, report serale;
- conto di prova da €10.000: acquisti, vendite, intraday, liquidità, niente doppi conteggi;
- investimenti di lungo termine: borse del mondo e loro orari, tendenza e balzi, ogni condizione di acquisto e di vendita, limiti,
  attese a borsa chiusa, valute, candele mancanti di Yahoo, zone, split, riepilogo, prova storica;
- dati simulati di Yahoo, Finnhub e Telegram, rete assente, chiavi, contenuto dei workflow;
- staffetta: orari delle attese, una sola in corso, timer mancante, GitHub che non risponde o lascia un passaggio in coda, bot disattivato.
"""
import ast
import contextlib
import datetime as dt
import io
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.error
import urllib.parse

MEMORIA = tempfile.mkdtemp(prefix="prove-bot-")
os.environ.update(BOT_MEMORIA=MEMORIA, BOT_DRY="1", BOT_CACHE=os.path.join(MEMORIA, "cache_5m"), BOT_MOTORE="diretto")
for _k in ("BOT_ORA", "BOT_DECISO", "BOT_AZIONE", "BOT_MANUALE", "FINNHUB_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
    os.environ.pop(_k, None)

import numpy as np  # noqa: E402

import cloud_entrypoint as CE  # noqa: E402
import crash_alerts as CA  # noqa: E402
import daily_trainer as DT  # noqa: E402
import hourly_engine as HE  # noqa: E402
import investment_engine as IE  # noqa: E402
import market_discovery as MD  # noqa: E402
import notifier as NT  # noqa: E402
import paper_portfolio as PP  # noqa: E402
import signal_engine as SE  # noqa: E402
import staffetta as ST  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
R = CE.ROME
SILENZIO = lambda *a, **k: None  # noqa: E731
GIORNO = dt.date(2026, 11, 18)                # mercoledì, lontano dalle feste
FX = {"valore": 1.05, "ts": 1794999600, "fonte": "Yahoo"}


def ora(s):
    return dt.datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=R)


def pesi():
    return json.loads(json.dumps(SE.PESI_BASE))


def pochi():
    """Come pesi(), ma alla controprova dell'allenamento bastano 2 casi: per provare il meccanismo senza scriverne decine."""
    W = pesi()
    W["apprendimento"].update(casi_controprova=2, casi_controprova_lungo=2)
    return W


def lineare(a, b, n):
    return [float(x) for x in np.linspace(a, b, n + 1)[1:]]


def messaggi(log):
    """I testi dei messaggi mandati (a secco) che stanno in un log."""
    return [r.split("\n", 1)[1].rsplit("\n-----", 1)[0] for r in log if r.startswith("----- messaggio")]


def errore(funzione, *a, **k):
    """Il testo dell'errore che la funzione dà; None se non ne dà."""
    try:
        funzione(*a, **k)
    except Exception as e:
        return str(e)


def azzera_memoria():
    for nome in (NT.STATO_FILE, SE.REGISTRO, SE.PESI_FILE, CE.MEMORIA, CE.INVESTIMENTI, MD.UNIVERSO_FILE, PP.FILE):
        if os.path.exists(CE.percorso(nome)):
            os.remove(CE.percorso(nome))


class Sostituisci:
    """Mette al posto di alcune funzioni di un modulo quelle di prova e alla fine rimette le vere."""

    def __init__(self, modulo, **nuove):
        self.modulo, self.nuove = modulo, nuove

    def __enter__(self):
        self.vecchie = {k: getattr(self.modulo, k) for k in self.nuove}
        for k, v in self.nuove.items():
            setattr(self.modulo, k, v)

    def __exit__(self, *_):
        for k, v in self.vecchie.items():
            setattr(self.modulo, k, v)


# ---------------------------------------------------------------- dati sintetici a 5 minuti

def barre(apertura, chiusure, mercato="US", giorno=GIORNO, volume=2000.0, ieri=100.0, sedute=25, volume_ieri=1000.0):
    """Barre a 5 minuti: `sedute` sedute piatte a `ieri` e quella di `giorno`, da `apertura` alle `chiusure`."""
    giorni, n = [giorno], 78 if mercato == "US" else 102
    while len(giorni) <= sedute:
        giorni.append(CE.seduta_precedente(giorni[-1], mercato))
    A = {k: [] for k in "tohlcv"}
    for g in reversed(giorni):
        percorso, prec, vol = (chiusure, apertura, volume) if g == giorno else ([ieri] * n, ieri, volume_ieri)
        inizio = int(CE.seduta(g, mercato)[0].timestamp())
        for i, c in enumerate(percorso):
            for k, x in zip("tohlcv", (inizio + 300 * i, prec, max(prec, c) + 0.001, min(prec, c) - 0.001, c, vol)):
                A[k].append(x)
            prec = c
    return {k: np.array(v, dtype=np.int64 if k == "t" else float) for k, v in A.items()}


# La situazione ideale di ogni regola: ora vera, apertura, chiusure fino a quell'ora, statistiche, indice, settore.
IDEALI = {
    "FORZA USA": dict(ora="17:30", apertura=100.0, chiusure=lineare(100, 106, 24), prec=99.5, atr=5.5, rsi=60.0, beta=1.4,
                      indice=("^GSPC", 0.6, 0.5), settore=("SMH", 1.0, 0.8)),
    "RIMBALZO FALLITO USA": dict(ora="16:30", apertura=101.0, chiusure=lineare(101, 100.2, 12), prec=100.0, atr=2.0, rsi=25.0,
                                 beta=1.0, indice=("^GSPC", -0.2, -0.3), settore=("XLV", -0.2, -0.4)),
    "CROLLO EUROPA": dict(ora="11:15", apertura=97.0, chiusure=lineare(97, 95, 24), prec=100.0, atr=3.0, rsi=45.0, beta=1.2,
                          indice=("^GDAXI", 0.1, -0.2), settore=("SX7P.Z", -0.9, -0.5)),
}


def caso(regola, W=None, live=False, volume=2000.0, giorno=GIORNO, crescita=True, macro=None, scudo=None, conti=None, quota=None,
         meta=None, ticker=None, altri=False, **cambia):
    """La valutazione della situazione ideale di una regola, con qualche ingrediente cambiato."""
    c, m = dict(IDEALI[regola], **cambia), SE.REGOLE[regola]["mercato"]
    T, ritardo = ora(f"{giorno} {c['ora']}"), MD.RITARDO_STORICO.get(m, 0)
    rif = lambda q: q and dict(zip(("ticker", "var", "oggi"), q))          # noqa: E731
    x = {"ticker": ticker or ("TEST" if m == "US" else "TEST.DE"), "nome": "Prova SpA", "mercato": m, "borsa": "Borsa di prova",
         "valuta": "USD" if m == "US" else "EUR", "rvol_giorno": 1.8, "gruppo": "Technology", "crescita": crescita, "altri": altri,
         "prec": c["prec"], "atr_giorno": c["atr"], "rsi_ieri": c["rsi"], "beta": c["beta"]}
    return SE.valuta(x, barre(c["apertura"], c["chiusure"], m, giorno, volume), T, live, W or pesi(), CE.seduta(giorno, m),
                     indice=rif(c["indice"]), settore=rif(c["settore"]), macro=macro, scudo=scudo, conti=conti, quota=quota,
                     meta=meta, ritardo=ritardo)


# ---------------------------------------------------------------- calendario e orari

def test_calendario():
    from dateutil.easter import easter                                     # il calendario di un'altra libreria (arriva con pandas)
    assert CE.pasqua(2026) == dt.date(2026, 4, 5) and all(CE.pasqua(a) == easter(a) for a in range(1900, 2300))
    us = {dt.date(2026, m, d) for m, d in ((1, 1), (1, 19), (2, 16), (4, 3), (5, 25), (6, 19), (7, 3), (9, 7), (11, 26), (12, 25))}
    assert set(CE.festivi_usa(2026)) == us
    assert set(CE.mezze_sedute_usa(2026)) == {dt.date(2026, 11, 27), dt.date(2026, 12, 24)}
    eu = {dt.date(2026, m, d) for m, d in ((1, 1), (4, 3), (4, 6), (5, 1), (12, 24), (12, 25), (12, 31))}
    assert set(CE.festivi_europa(2026)) == eu
    assert dt.date(2027, 7, 5) in CE.festivi_usa(2027) and dt.date(2027, 12, 24) in CE.festivi_usa(2027)
    assert dt.date(2027, 6, 18) in CE.festivi_usa(2027)
    assert dt.date(2027, 12, 31) not in CE.festivi_usa(2027)           # Capodanno 2028 di sabato: NYSE aperta
    assert dt.date(2025, 7, 3) in CE.mezze_sedute_usa(2025) and dt.date(2034, 1, 2) in CE.festivi_usa(2034)      # Capodanno di domenica: chiusa il lunedì
    a, b = CE.seduta(dt.date(2026, 3, 10), "US")                       # USA già in ora legale, Europa no
    assert (a.strftime("%H:%M"), b.strftime("%H:%M")) == ("14:30", "21:00")
    assert CE.seduta(dt.date(2026, 12, 24), "US")[1].strftime("%H:%M") == "19:00"
    assert CE.seduta(dt.date(2026, 12, 24), "EU") is None and CE.seduta(dt.date(2026, 12, 19), "US") is None
    assert CE.seduta_precedente(dt.date(2026, 12, 21), "EU") == dt.date(2026, 12, 18)
    assert CE.seduta_precedente(dt.date(2027, 1, 4), "EU") == dt.date(2026, 12, 30)
    assert [CE.mezza_seduta_europa(a) for a in (2023, 2026, 2028)] == [dt.date(2023, 12, 29), dt.date(2026, 12, 30), dt.date(2028, 12, 29)]
    assert [f"{CE.seduta(dt.date(2026, 12, g), 'EU')[1]:%H:%M}" for g in (29, 30)] == ["17:30", "14:00"]      # Xetra: ultima seduta dell'anno
    righe = []
    CE.stampa_calendario(2026, righe.append)
    assert any("30/12 mercoledì: ultima seduta dell'anno" in r for r in righe) and "  27/11 venerdì: giorno dopo il Thanksgiving" in righe


NIENTE = {"scansione": None, "investimenti": None, "settimanale": False, "allenamento": False}
TUTTO = {"scansione": None, "investimenti": "9999", "settimanale": True, "allenamento": True}


def test_orari():
    """Che cosa si fa a ogni ora: giorno normale, vigilia e fine anno, fine settimana."""
    casi = {"2026-12-18 09:10": [], "2026-12-18 09:15": ["scansione"], "2026-12-18 09:44": ["scansione"],
            "2026-12-18 09:45": ["scansione", "investimenti"], "2026-12-18 12:00": ["scansione", "investimenti"],
            "2026-12-18 21:55": ["scansione", "investimenti"], "2026-12-18 22:05": ["investimenti"], "2026-12-18 22:24": ["investimenti"],
            "2026-12-18 22:25": ["allenamento"], "2026-12-18 23:50": ["allenamento"], "2026-12-19 18:30": [],
            "2026-12-20 17:54": [], "2026-12-20 17:55": ["settimanale"], "2026-12-20 18:20": ["settimanale"], "2026-12-20 21:40": ["settimanale"],
            "2026-12-20 22:30": [], "2026-12-24 10:00": [], "2026-12-24 16:00": [],          # Scalable chiusa: niente segnali, anche con New York aperta
            "2026-12-24 18:30": [], "2026-12-24 22:30": [], "2027-03-29 16:00": [], "2027-03-29 18:30": [], "2026-12-30 13:55": ["scansione", "investimenti"],
            "2026-12-30 14:00": [], "2026-12-30 16:00": [], "2026-12-30 18:30": [], "2026-12-30 22:30": ["allenamento"], "2026-12-25 10:00": [], "2026-12-25 16:00": [], "2026-12-25 18:30": [],
            "2026-12-25 22:30": [], "2026-12-26 16:00": [], "2026-12-27 18:00": ["settimanale"], "2026-12-31 10:00": [],
            "2026-12-31 16:00": [], "2026-12-31 18:30": [], "2027-01-01 16:00": [],
            "2027-01-01 18:30": [], "2027-01-03 18:20": ["settimanale"], "2027-01-04 09:30": ["scansione"],
            "2026-12-20 22:00": [], "2026-11-26 10:00": ["scansione", "investimenti"], "2026-11-26 18:00": ["investimenti"],
            "2027-03-16 14:35": ["scansione", "investimenti"], "2027-03-16 20:55": ["scansione", "investimenti"], "2027-03-16 21:05": ["investimenti"]}
    for s, atteso in casi.items():
        assert CE.azioni_per(ora(s), NIENTE)[0] == atteso, (s, CE.azioni_per(ora(s), NIENTE))
    assert CE.azioni_per(ora("2026-12-24 16:00"), NIENTE)[1] == "Scalable Capital chiusa (vigilia di Natale): oggi non si può operare"
    assert CE.azioni_per(ora("2026-12-30 16:00"), NIENTE)[1] == "Scalable Capital ha già chiuso" and "nessuna borsa aperta adesso (EU fuori seduta" in CE.azioni_per(ora("2026-12-30 08:00"), NIENTE)[1]
    assert [f"{x:%d/%m %H:%M}" for x in CE.scalable(dt.date(2026, 12, 23)) + CE.scalable(dt.date(2026, 12, 30))] == ["23/12 07:30", "23/12 23:00", "30/12 07:30", "30/12 14:00"]
    assert CE.mercati_aperti(ora("2026-12-24 16:00")) == {} == CE.mercati_aperti(ora("2026-12-30 16:00")) and set(CE.mercati_aperti(ora("2026-12-30 13:59"))) == {"EU"}
    for s in ("2026-12-18 18:40", "2026-12-18 22:40", "2026-12-20 18:20"):       # già fatto: non si ripete
        assert CE.azioni_per(ora(s), TUTTO)[0] == (["scansione"] if s.endswith("18:40") else []), s
    for minuti, atteso in ((2, []), (4, ["scansione"]), (5, ["scansione"])):     # due giri quasi insieme: una scansione sola
        assert CE.azioni_per(ora("2026-12-18 12:00") + dt.timedelta(minutes=minuti), dict(TUTTO, scansione=ora("2026-12-18 12:00")))[0] == atteso


def test_controllo_dovuto():
    """Un controllo degli investimenti ogni ora, dalle 9:45 alle 21:45: quello già riuscito non si ripete, uno mancato si recupera."""
    dovuto = lambda s, ultimo=None: CE.controllo_dovuto(ora(s), ultimo)          # noqa: E731
    casi = {"2026-12-23 09:44": None, "2026-12-23 09:45": "09:45", "2026-12-23 10:44": "09:45", "2026-12-23 10:45": "10:45", "2026-12-23 21:50": "21:45",
            "2026-12-23 22:24": "21:45", "2026-12-23 22:25": None, "2026-12-24 12:00": None, "2026-12-26 12:00": None, "2026-12-30 13:50": "13:45", "2026-12-30 14:00": None}
    for s, atteso in casi.items():
        assert dovuto(s) == (atteso and f"{s[:10]}T{atteso}"), s
    assert dovuto("2026-12-23 10:50", "2026-12-23T10:45") is None and dovuto("2026-12-23 10:50", "2026-12-23T09:45") == "2026-12-23T10:45"
    assert dovuto("2026-12-23 09:50", "2026-12-22T21:45") == dovuto("2026-12-23 09:50", "2026-12-22") == "2026-12-23T09:45"          # anche con la vecchia data
    fatti, ultimo = [], None
    for o in CE.orari_giri(GIORNO):
        q = CE.controllo_dovuto(o, ultimo)
        fatti, ultimo = fatti + ([q[-5:]] if q else []), q or ultimo
    assert fatti == [f"{h:02d}:45" for h in range(9, 22)]


def test_giri_di_github_in_ritardo():
    """Con i giri puntuali o in ritardo: scansioni ogni 5 minuti, investimenti una volta l'ora e, una volta sola e nella loro finestra,
    allenamento e riepilogo della domenica. Se GitHub salta la finestra si recupera la stessa sera."""
    for ritardo in (0, 4, 7, 11, 25):
        fatto, fatte = dict(NIENTE), {a: [] for a in CE.AZIONI}
        for o in CE.orari_giri(GIORNO):
            o += dt.timedelta(minutes=ritardo)
            for a in CE.azioni_per(o, fatto)[0]:
                fatte[a].append(o)
                fatto[a] = o if a == "scansione" else CE.controllo_dovuto(o, None) if a == "investimenti" else True
        s = fatte["scansione"]
        assert max((b - a).total_seconds() for a, b in zip(s, s[1:])) == 300 and f"{s[-1]:%H:%M}" >= "21:50", ritardo
        assert len(fatte["investimenti"]) == 13 and len(fatte["allenamento"]) == 1 and not fatte["settimanale"], ritardo
        assert all(45 <= o.minute < 50 for o in fatte["investimenti"]) and "22:25" <= f"{fatte['allenamento'][0]:%H:%M}" <= "22:45", ritardo
    # la domenica con i giri del cron */10 15-17 UTC: un riepilogo solo, d'estate e d'inverno
    for g in (dt.date(2026, 12, 20), dt.date(2026, 7, 19)):
        for ritardo in (0, 7, 13, 35, 50):
            fatto, quando = dict(NIENTE), []
            for h, m in [(h, m) for h in (15, 16, 17) for m in range(0, 60, 10)]:
                o = (dt.datetime.combine(g, dt.time(h, m), dt.timezone.utc) + dt.timedelta(minutes=ritardo)).astimezone(R)
                if CE.azioni_per(o, fatto)[0] == ["settimanale"]:
                    quando.append(f"{o:%H:%M}")
                    fatto["settimanale"] = True
            assert len(quando) == 1 and "17:55" <= quando[0] <= "18:20", (g, ritardo, quando)
    # GitHub salta tutta la finestra: il primo giro dopo recupera
    assert "investimenti" in CE.azioni_per(ora("2026-12-18 20:10"), NIENTE)[0] and CE.azioni_per(ora("2026-12-18 23:35"), NIENTE)[0] == ["allenamento"]


def test_festivi_con_dati_vuoti():
    """24, 25, 26 e 31 dicembre, 1° gennaio: nessun errore e nessun messaggio di operazioni, anche se i dati sono vuoti."""
    class Vuota:
        universo = lambda self, o: {"componenti": {"data": o.date().isoformat(), "indici": {"sp500": ["TEST"], "dax": ["TEST.DE"]}}}
        stato_oggi = lambda self, simboli, o: ({}, "0 titoli")
        contesto = lambda self, simboli, o: {}
        notizie = conti = cambio = lambda self, *a: None
        quote = lambda self, simboli: {}

        def barre5(self, s, o):
            raise RuntimeError("nessun dato")
    azzera_memoria()
    try:
        for s in ("2026-12-24 10:00", "2026-12-25 10:00", "2026-12-25 16:00", "2026-12-26 16:00", "2026-12-31 11:00", "2027-01-01 17:00"):
            log = []                                                      # borsa chiusa: niente da fare
            assert CE.azioni_per(ora(s), NIENTE)[0] == [] and SE.esegui_scansione(ora(s), fonte=Vuota(), log=log.append) == 0
            assert log[-1] == "nessuna borsa aperta: niente da scansionare" and not messaggi(log), (s, log)
        for s in ("2026-12-25 18:30", "2027-01-01 18:30"):
            log = []
            assert IE.controllo(ora(s), fonte=object(), log=log.append) == 0 and not messaggi(log) and "Scalable Capital è chiusa" in log[0]
            assert DT.allena(ora(s.replace("18:30", "22:30")), log=log.append) == 0 and not messaggi(log)
        # borsa appena aperta senza prezzi: non è un errore; più tardi il giro fallisce senza fermare il bot, e l'avviso di errore
        # parte una volta sola, al terzo giro di fila
        log = []
        assert SE.esegui_scansione(ora("2026-12-28 09:01"), fonte=Vuota(), log=log.append) == 0
        assert "borse appena aperte: i primi prezzi di oggi non sono ancora arrivati" in log
        assert [SE.esegui_scansione(ora(f"2026-12-28 10:{m}"), fonte=Vuota(), log=log.append) for m in (10, 15, 20, 25)] == [1] * 4
        assert [m.split("\n")[0] for m in messaggi(log)] == [NT.SERVIZIO] and "3 scansioni di fila" in messaggi(log)[0]
        assert NT.carica_stato(dt.date(2026, 12, 28))["quadri"] == {}     # niente Quadro del mercato senza dati
        for s, atteso in (("2026-11-27 18:39", []), ("2026-11-27 18:40", ["US"])):          # mezza seduta di New York: si chiude alle 19:00
            assert NT.promemoria_dovuti({"promemoria": {}, "segnali": {"A": {"stato": "attivo", "mercato": "US"}}}, ora(s), CE.mercati_aperti(ora(s))) == atteso
    finally:
        azzera_memoria()


def test_decisione_e_conferma():
    azzera_memoria()
    try:
        os.environ.update(BOT_AZIONE="solo-conferma", BOT_MANUALE="1")
        azioni, motivo, manuale, scelta = CE.decidi(ora("2026-12-18 10:00"))[2:]
        assert azioni == [] and manuale and scelta == "solo-conferma"
        for scelta_ in ("investimenti", "settimanale", "allenamento", "scansione"):
            os.environ.update(BOT_AZIONE=scelta_)
            assert CE.decidi(ora("2026-12-19 03:00"))[2] == [scelta_]      # a mano vale a qualunque ora
        os.environ.update(BOT_AZIONE="auto")
        assert CE.decidi(ora("2026-12-18 18:35"))[2] == ["scansione", "investimenti"]
        os.environ.update(BOT_DECISO="scansione+investimenti")
        assert CE.decidi(ora("2026-12-18 03:00"))[2] == ["scansione", "investimenti"]
    finally:
        for k in ("BOT_AZIONE", "BOT_MANUALE", "BOT_DECISO"):
            os.environ.pop(k, None)
    fx = {"valore": 1.0669, "ts": int(ora("2026-12-24 15:55").timestamp()), "fonte": "Yahoo"}
    t = CE.testo_conferma(ora("2026-12-24 16:00"), ["scansione"], "prova", "auto", (MD.prova_finnhub(), NT.riga_cambio(fx)))
    assert t.startswith(NT.SERVIZIO + "\n") and NT.INTRADAY + ":" in t and NT.LUNGO + ": COMPRA e VENDI ORA, controllo ogni ora dalle 09:45 alle 21:45" in t
    assert "Cambio EUR/USD: 1,0669 (Yahoo, 24/12 15:55). Esempio di prezzo negli avvisi: $140,50 (~€131,69)." in t
    assert "Europa (Xetra): chiusa oggi (vigilia di Natale)" in t and "USA (New York): aperta, seduta 15:30-19:00" in t
    assert "Scalable Capital: chiusa oggi, quindi nessun segnale" in t
    assert "Scalable Capital: si opera dalle 07:30 alle 23:00" in CE.testo_conferma(ora("2026-12-28 16:00"), [], "prova", "auto")
    assert "Finnhub: chiave mancante" in t and "TELEGRAM_BOT_TOKEN MANCANTE" in t and "non disponibile adesso" in NT.riga_cambio(None)
    assert "Scudo liquidità ridotta: ATTIVO (periodo festivo di fine anno (20/12-03/01))" in t
    assert "Scudo" not in CE.testo_conferma(GIORNO and ora("2026-11-18 16:00"), [], "prova", "auto")


def test_primo_passo_del_workflow():
    """`cloud_entrypoint.py --decidi` in un processo a parte, come su GitHub: scrive azione, ora e salva in GITHUB_OUTPUT."""
    casi = (("2026-12-18 09:35", "azione=scansione\nora=2026121809\nsalva=1\n"), ("2026-12-18 18:35", "azione=scansione+investimenti\nora=2026121818\nsalva=1\n"),
            ("2026-12-18 22:35", "azione=allenamento\nora=2026121822\nsalva=1\n"), ("2026-12-20 18:00", "azione=settimanale\nora=2026122018\nsalva=1\n"),
            ("2026-12-19 16:35", "azione=\nora=2026121916\nsalva=\n"))
    avviati = []
    for quando, atteso in casi:
        tmp = tempfile.mkdtemp(dir=MEMORIA)
        amb = dict(os.environ, BOT_ORA=quando, BOT_MEMORIA=tmp, GITHUB_OUTPUT=os.path.join(tmp, "github_output"))
        avviati.append((atteso, tmp, subprocess.Popen([sys.executable, os.path.join(HERE, "cloud_entrypoint.py"), "--decidi"], env=amb,
                                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)))
    for atteso, tmp, p in avviati:
        _, errori = p.communicate(timeout=60)
        assert p.returncode == 0, errori
        with open(os.path.join(tmp, "github_output"), encoding="utf-8") as fh:
            assert fh.read() == atteso


def test_su_github_senza_segreti():
    """Senza i segreti di Telegram i giri automatici non fanno nulla e non salvano nulla: i messaggi resterebbero nel log e risulterebbero già
    mandati. L'avvio a mano dà un giro rosso con il motivo, e lo stesso una conferma che Telegram rifiuta."""
    def giro(risposta=True, passo=("--decidi",), **ambiente):
        """(codice di uscita, testo stampato, GITHUB_OUTPUT o None, messaggi chiesti a Telegram, file rimasti nella memoria)"""
        prima, tmp, chiesti = dict(os.environ), tempfile.mkdtemp(dir=MEMORIA), []
        esiti = os.path.join(tempfile.mkdtemp(dir=MEMORIA), "esiti")
        for k in ("BOT_DRY", "BOT_AZIONE", "BOT_MANUALE"):
            os.environ.pop(k, None)
        os.environ.update({"GITHUB_ACTIONS": "true", "GITHUB_OUTPUT": esiti, "BOT_ORA": "2026-12-18 18:35", "BOT_MEMORIA": tmp, **ambiente})
        try:
            with contextlib.redirect_stdout(io.StringIO()) as s, Sostituisci(NT, _invia_parte=lambda tok, chat, t, log: chiesti.append(t) or risposta), \
                    Sostituisci(MD, prova_finnhub=lambda *a: "Finnhub: prova", cambio_eurusd_vivo=lambda *a: None), \
                    Sostituisci(CE, esegui=lambda *a, **k: chiesti.append("lavoro") or 0):
                codice = CE.main(passo)
        finally:
            os.environ.clear()
            os.environ.update(prima)
        return codice, s.getvalue(), open(esiti, encoding="utf-8").read() if os.path.exists(esiti) else None, chiesti, os.listdir(tmp)
    chiavi, mano = {"TELEGRAM_BOT_TOKEN": "123:abc", "TELEGRAM_CHAT_ID": "42"}, {"BOT_MANUALE": "1", "BOT_AZIONE": "solo-conferma"}
    for passo in (("--decidi",), ()):
        codice, testo, esiti, chiesti, file = giro(passo=passo)
        assert (codice, esiti, chiesti, file) == (0, None, [], []), passo
        assert "::notice title=Segreti mancanti::TELEGRAM_BOT_TOKEN e TELEGRAM_CHAT_ID: da aggiungere in Settings" in testo
    codice, testo, esiti, chiesti, _ = giro(TELEGRAM_BOT_TOKEN="123:abc", TELEGRAM_CHAT_ID="  ", **mano)
    assert (codice, esiti, chiesti) == (1, None, []) and "::error title=Segreti mancanti::TELEGRAM_CHAT_ID: da aggiungere" in testo
    codice, testo, esiti, chiesti, _ = giro(**chiavi, **mano)
    assert codice == 0 and esiti == "azione=\nora=2026121818\nsalva=\n" and "::" not in testo and "123:abc" not in testo
    assert len(chiesti) == 1 and "BOT DI TRADING: avvio manuale ricevuto" in chiesti[0] and "TELEGRAM_CHAT_ID presente" in chiesti[0]
    codice, testo, esiti, chiesti, _ = giro(risposta=False, **chiavi, **mano)
    assert codice == 1 and esiti == "azione=\nora=2026121818\nsalva=\n" and "::error title=Conferma non arrivata::Telegram ha rifiutato" in testo
    assert giro(**chiavi)[0::2][:2] == (0, "azione=scansione+investimenti\nora=2026121818\nsalva=1\n") and giro(passo=(), **chiavi)[3] == ["lavoro"]
    # fuori da GitHub, o a secco, il bot lavora anche senza Telegram: i messaggi restano nel terminale
    assert giro(passo=(), GITHUB_ACTIONS="")[3] == ["lavoro"] and giro(passo=(), BOT_DRY="1")[3] == ["lavoro"]


def test_un_errore_non_ferma_le_altre_azioni():
    fatte = []

    def rotta(*a, **k):
        raise RuntimeError("prova")
    with Sostituisci(SE, esegui_scansione=rotta), Sostituisci(IE, controllo=lambda o: fatte.append("investimenti") or 0), \
            Sostituisci(traceback, print_exc=SILENZIO):
        assert CE.esegui(["investimenti", "scansione"], ora("2026-12-18 18:30"), False) == 1 and fatte == ["investimenti"]


# ---------------------------------------------------------------- le regole di ingresso

def test_forza_usa():
    v = caso("FORZA USA")
    assert v["segnale"] and v["regola"] == "FORZA USA" and v["lato"] == "LONG" and v["classe"] == "FORTE", (v["veto"], v["blocchi"])
    assert v["timing"] == "ENTRA ORA" and v["prezzo"] == v["ingresso"] == 106 and abs(v["limite"] - 106.55) < 1e-9      # +0,10 ATR
    assert abs(v["stop"] - 100.5) < 1e-9 and v["valido_fino"] == ora("2026-11-18 17:40")                              # 1 ATR, 10 minuti
    perdita = (106 - 100.5) / 106 * 100 + 0.20
    assert abs(((v["target"] / 106 - 1) * 100 - 0.20) / perdita - 1.15) < 1e-9 and v["rr"] == 1.15                     # R:R al netto dello spread
    assert v["leva"] == 2 and abs(v["perdita_stop_pct"] - 2 * perdita) < 1e-9 and v["quota_pct"] == 15
    assert v["punti"]["regola"] == 70 and v["punti"]["indice"] == 5 and v["punti"]["settore"] == 5 and v["punti"]["orizzonti"] == 6
    assert abs(v["misure"]["rvol"] - 2) < 1e-9 and abs(v["misure"]["movimento"] - 6 / 5.5) < 1e-9 and abs(v["misure"]["atr_pct"] - 5.5 / 1.06) < 1e-9


def test_rimbalzo_fallito_usa():
    v = caso("RIMBALZO FALLITO USA")
    assert v["segnale"] and v["regola"] == "RIMBALZO FALLITO USA" and v["lato"] == "SHORT", (v["veto"], v["blocchi"])
    assert abs(v["stop"] - 101.2) < 1e-9 and v["target"] < v["prezzo"] < v["stop"] and abs(v["limite"] - 100.0) < 1e-9  # 0,5 ATR
    perdita = 1 / 100.2 * 100 + 0.20
    assert abs(((1 - v["target"] / 100.2) * 100 - 0.20) / perdita - 1.65) < 1e-9 and v["classe"] == "FORTE" and v["leva"] == 5
    assert caso("RIMBALZO FALLITO USA", scudo={"motivo": "prova"})["leva"] == 3


def test_crollo_europa():
    v = caso("CROLLO EUROPA")
    assert v["segnale"] and v["regola"] == "CROLLO EUROPA" and v["lato"] == "SHORT" and v["valuta"] == "EUR", (v["veto"], v["blocchi"])
    assert abs(v["misure"]["forza_relativa"] + 5.1) < 1e-9 and v["misure"]["posizione"] > 0.99
    assert v["ritardo"] == 15 and v["misure"]["minuti"] == 120 and v["valido_fino"] == ora("2026-11-18 11:25")         # scade all'ora vera


def test_europee_fuori_dagli_indici():
    """Le grandi società della zona euro fuori dagli indici si seguono come le altre, ma un segnale su di loro è al massimo MODERATO (3x) e
    porta la prova storica loro, più debole."""
    v, a = caso("CROLLO EUROPA"), caso("CROLLO EUROPA", altri=True)
    assert (v["classe"], v["leva"], v["segnale"]) == ("FORTE", 5, True) and (a["classe"], a["leva"], a["segnale"]) == ("MODERATO", 3, True)
    assert a["score"] == v["score"] >= 80 and [a[k] for k in ("ingresso", "stop", "target", "limite")] == [v[k] for k in ("ingresso", "stop", "target", "limite")]
    p = SE.REGOLE["CROLLO EUROPA"]
    assert v["prova"] is p["prova"] and a["prova"] is p["prova_altri"] and SE.N_MIN <= a["prova"]["casi"] < v["prova"]["casi"] and 0 < a["prova"]["netto_medio_pct"] < v["prova"]["netto_medio_pct"]
    basso = pesi()
    basso["pesi"]["regola"] = 40
    assert caso("CROLLO EUROPA", altri=True, W=basso)["classe"] == caso("CROLLO EUROPA", W=basso)["classe"] == "FLAT"          # la soglia resta 65
    assert caso("CROLLO EUROPA", altri=True, scudo={"motivo": "prova"})["leva"] == 3 and caso("FORZA USA")["classe"] == "FORTE"
    t, normale = (NT.testo_segnale(x, "", None, pesi()).split("\n") for x in (a, v))
    assert t[1] == "SEGNALE MODERATO · score 94/100 · leva massima 3x" and normale[1] == "SEGNALE FORTE · score 94/100 · leva massima 5x"
    assert ("Prova storica della regola sulle società europee fuori dai grandi indici, come questa: 31 casi in 676 sedute: in guadagno il 54,8%, in media +0,23% a "
            "operazione (senza leva, spread compreso). È un margine piccolo e il passato non lo garantisce: può perdere. Qui ha reso meno che sugli altri titoli: "
            "per questo il segnale è al massimo MODERATO") in t
    assert "Prova storica della regola: " + NT.prova_storica(p["prova"]) in normale and len(t) == len(normale)

    class Fuori(GiornataFinta):                                            # la scansione intera: TEST.DE non è in nessun indice
        def universo(self, o):
            return dict(super().universo(o), componenti={"indici": {"dax": ["SAP.DE"]}})
    azzera_memoria()
    giorno, log = dt.date(2026, 11, 26), []
    with Sostituisci(MD, carica_mondo=lambda: {"titoli": {"TEST.DE": ["Prova", "", ""], "SAP.DE": ["SAP", "", ""], "VOD.L": ["Vodafone", "", ""]}}):
        F = Fuori("CROLLO EUROPA", giorno, fine=91.0, ritardo=15)
        assert MD.simboli_universo(F.universo(None)) == ["SAP.DE", "TEST.DE"] and MD.altri_europei(F.universo(None)) == {"TEST.DE"}
        assert SE.esegui_scansione(ora(f"{giorno} 11:15"), fonte=F, log=log.append) == 0
        with Sostituisci(MD, prepara_universo=lambda *a, **k: F.universo(None), aggiorna_settori=lambda *a: 0):
            assert DT.prepara_domani(ora(f"{giorno} 22:30"), SILENZIO).startswith("Universo per domani: 2 titoli (dax 1, altri della zona euro 1), statistiche alla chiusura del ")
    r = SE.leggi_registro()
    assert "SEGNALE MODERATO" in messaggi(log)[0] and "31 casi in 676 sedute" in messaggi(log)[0] and (r[0]["ticker"], r[0]["classe"], r[0]["leva"], r[0]["inviato"]) == ("TEST.DE", "MODERATO", "3", "sì"), (r[0], log)
    azzera_memoria()


# Una condizione alla volta appena oltre la soglia: niente segnale, il motivo giusto e uno score sotto 65.
FUORI = {
    "FORZA USA": {"rvol": dict(volume=1240.0), "movimento": dict(atr=6.05), "atr_pct": dict(atr=5.25),
                  "indice_oggi": dict(indice=("^GSPC", 0.6, 0.29))},
    "RIMBALZO FALLITO USA": {"rvol": dict(volume=1240.0), "movimento": dict(chiusure=lineare(101, 99.98, 12)),
                             "gap": dict(prec=100.52), "rsi_ieri": dict(rsi=30.1)},
    "CROLLO EUROPA": {"rvol": dict(volume=1240.0), "movimento": dict(apertura=95.7, chiusure=lineare(95.7, 95, 24)),
                      "forza_relativa": dict(indice=("^GDAXI", -1.05, -0.2)),
                      "posizione": dict(chiusure=lineare(97, 94.6, 20) + lineare(94.6, 95, 4)), "beta": dict(beta=0.99)}}


def test_ogni_condizione_serve():
    for regola, r in SE.REGOLE.items():
        assert set(FUORI[regola]) == set(r["condizioni"]), regola
        for misura, cambia in FUORI[regola].items():
            v = caso(regola, **cambia)
            assert not v["segnale"] and not v["osservabile"] and v["regola"] == regola, (regola, misura)
            assert len(v["mancano"]) == 1 and v["mancano"][0].startswith(SE.MISURE[misura][0]), (regola, misura, v["mancano"])
            assert v["classe"] == "FLAT" and v["score"] <= 62.4, (regola, misura, v["score"])
    assert caso("RIMBALZO FALLITO USA", chiusure=lineare(101, 100.55, 12))["mancano"] == [
        "movimento dall'apertura 0,23 ATR (serve almeno 0,25 ATR)"]
    assert not caso("RIMBALZO FALLITO USA", rsi=None)["segnale"]          # un dato mancante non passa mai


def test_fasce_orarie_delle_regole():
    """Ogni regola vale solo nella sua fascia: 17:15-17:45, 16:20-16:45 e, con i dati in ritardo, 11:00-11:30."""
    fasce = {"FORZA USA": ("17:10", "17:15", "17:45", "17:50"), "RIMBALZO FALLITO USA": ("16:15", "16:20", "16:45", "16:50"),
             "CROLLO EUROPA": ("10:55", "11:00", "11:30", "11:35")}
    for regola, orari in fasce.items():
        c, m = IDEALI[regola], SE.REGOLE[regola]["mercato"]
        for o, dentro in zip(orari, (False, True, True, False)):
            n = int((ora(f"{GIORNO} {o}") - CE.seduta(GIORNO, m)[0]).total_seconds() / 300) - MD.RITARDO_STORICO.get(m, 0) // 5
            v = caso(regola, ora=o, chiusure=lineare(c["apertura"], c["chiusure"][-1], n))
            assert v["segnale"] is dentro, (regola, o, v["veto"])
            assert dentro or f"fuori dalla sua fascia oraria ({orari[1]}-{orari[2]})" in v["veto"][0], (regola, o, v["veto"])


def test_regole_dai_dati():
    """Ogni regola attiva ha la sua prova storica: almeno 15 casi, valore atteso positivo al netto dello spread. Niente regola
    per gli indici, per i LONG europei, per le regole spente a mano o con pochi casi."""
    W = pesi()
    for nome, r in SE.REGOLE.items():
        p = r["prova"]
        assert p["casi"] >= SE.N_MIN and p["netto_medio_pct"] > 0 and p["ev_r"] > 0 and p["sedute"] == 689, nome
        assert SE.regola_di("TEST", r["mercato"], r["lato"], W)[0] == nome
        assert SE.regola_di("^GSPC", r["mercato"], r["lato"], W) == (None, None)
        assert SE.regola_di("TEST", r["mercato"], r["lato"], dict(W, regole_spente=[nome])) == (None, None)
        with Sostituisci(SE, REGOLE={nome: dict(r, prova=dict(p, casi=14))}):
            assert SE.regola_di("TEST", r["mercato"], r["lato"], W) == (None, None)
    assert SE.regola_di("TEST.DE", "EU", "LONG", W) == (None, None)
    v = caso("FORZA USA", W=dict(W, regole_spente=["FORZA USA"]))
    assert not v["segnale"] and v["mancano"] == ["nessuna regola LEVA LONG attiva per gli USA"] and v["score"] < 65


# ---------------------------------------------------------------- i mattoni del motore, con i conti rifatti a mano

def test_medie_barre_e_volumi():
    """EMA, ATR di Wilder, barre da 15 e 60 minuti, tendenza, variazione di oggi, volume relativo: numeri piccoli, conti a mano."""
    assert abs(SE.ema([1, 2, 3], 2) - 23 / 9) < 1e-12 and abs(SE.ema([10, 20], 9) - 12) < 1e-12 and SE.ema([7.0], 9) == 7
    h, l, c = [2.0] * 5 + [12.0] * 9, [1.0] * 5 + [11.0] * 9, [1.5] * 5 + [11.5] * 9          # tra la barra 4 e la 5 un salto di 10
    assert abs(SE._wilder_tr(h, l, c, {5}) - 1) < 1e-12                   # la 5 apre una seduta: il salto non conta
    assert abs(SE._wilder_tr(h, l, c, set()) - (13 + 10.5) / 14) < 1e-12 and SE._wilder_tr(h[1:], l[1:], c[1:], set()) is None
    # tre sedute da 4, 5 e 5 barre, raggruppate a due a due: l'ultimo gruppo conta solo quando è finito
    t, x = [0, 300, 600, 900] + [86400 + 300 * i for i in range(5)] + [172800 + 300 * i for i in range(5)], np.arange(1.0, 15.0)
    B = {"t": np.array(t), "o": x, "h": x + 0.5, "l": x - 0.5, "c": x, "v": np.ones(14)}
    S = SE.sedute(B)
    assert S == [(0, 4), (4, 9), (9, 14)]
    for T, ultima in ((172800 + 1500, []), (172800 + 1800, [14.0])):
        assert SE.aggrega(B, S, T, 600) == ([2.5, 4.5, 6.5, 8.5, 9.5, 11.5, 13.5] + [z + 0.5 for z in ultima],
                                            [0.5, 2.5, 4.5, 6.5, 8.5, 9.5, 11.5] + [z - 0.5 for z in ultima],
                                            [2.0, 4.0, 6.0, 8.0, 9.0, 11.0, 13.0] + ultima, {0, 2, 5}), T
    assert [SE.tendenza(z) for z in (lineare(100, 122, 22), lineare(100, 123, 23), lineare(123, 100, 23), [5.0] * 30)] == [0, 1, -1, 0]
    # variazione di oggi, da ieri e dall'apertura; nel passato la barra in corso non si vede
    B, T = barre(102.0, [103.0, 104.0, 105.0], sedute=2), ora("2026-11-18 15:45").timestamp()
    f = SE.variazione_oggi
    assert abs(f(B, T, False) - 5) < 1e-9 and abs(f(B, T, False, True) - (105 / 102 - 1) * 100) < 1e-9
    assert abs(f(B, T - 300, False) - 4) < 1e-9 and abs(f(B, T - 300, True) - 5) < 1e-9 and f(B, T + 86400, False) is None          # dati fermi a ieri
    solo = {k: v[-3:] for k, v in B.items()}
    assert f(solo, T, False) is None and abs(f(solo, T, False, True) - (105 / 102 - 1) * 100) < 1e-9
    # volume relativo alla stessa distanza dall'apertura: servono 10 sedute con volumi
    for sedute, volume, e, atteso in ((12, 3000.0, 1200, 3.0), (12, 3000.0, 900, 4.0), (10, 500.0, 1200, 0.5), (9, 3000.0, 1200, None), (12, 0.0, 1200, None)):
        B = barre(100.0, [100.0] * 4, volume=volume, sedute=sedute)
        assert SE.rvol5(B, SE.sedute(B), e) == atteso, (sedute, volume, e)


def test_vicinanza_alla_regola():
    """Quanto manca a una condizione: 1 se è rispettata, soglia compresa, 0 se è lontana una scala intera o se il dato non c'è."""
    regola = {"rvol": [1.25, None], "movimento": [0.25, 0.50]}
    assert SE.confronta({"rvol": 1.25, "movimento": 0.25}, regola) == (1.0, 1.0, []) == SE.confronta({"rvol": 9, "movimento": 0.50}, regola)
    media, minima, mancano = SE.confronta({"rvol": 1.0, "movimento": 0.80}, regola)
    assert abs(media - (0.8 + 0.6) / 2) < 1e-9 and abs(minima - 0.6) < 1e-9
    assert mancano == ["volume relativo 1,00 (serve almeno 1,25)", "movimento dall'apertura 0,80 ATR (serve al massimo 0,50 ATR)"], mancano
    assert SE.confronta({"rvol": -5}, regola) == (0.0, 0.0, ["volume relativo −5,00 (serve almeno 1,25)", "movimento dall'apertura: dato non disponibile"])
    # nella scelta dei titoli da guardare: vale solo la regola di quel mercato e di quella direzione, da 10 minuti prima della sua fascia
    f = SE.precedenza({"^GSPC": {"var": 0.2, "oggi": 0.5}, "^GDAXI": {"var": 0.5, "oggi": 0.1}}, pesi())
    x = {"ticker": "TEST", "mercato": "US", "lato": "LONG", "minuti": 120, "indice": "^GSPC", "var_pct": 2.0, "rvol": 1.25, "movimento": 1.0, "atr_pct": 5.0}
    assert [f(dict(x, minuti=m)) for m in (94.9, 95, 120, 135, 135.1)] == [None, 1.0, 1.0, 1.0, None]
    assert f(dict(x, ticker="TEST.DE", mercato="EU", minuti=120)) is None and f(dict(x, indice="ALTRO")) == 0
    e = {"ticker": "TEST.DE", "mercato": "EU", "lato": "SHORT", "minuti": 110, "indice": "^GDAXI", "var_pct": -3.5, "rvol": 2, "movimento": 1, "posizione": 0.9, "beta": 1.2}
    assert f(e) == 1.0 and abs(f(dict(e, var_pct=-3.1)) - 0.9) < 1e-9 and f(dict(e, var_pct=None)) == 0 and f(dict(e, indice="ALTRO")) == 0


def test_stati_e_testi():
    """Indice, settore e conti trimestrali: lo stato giusto e la frase giusta."""
    s = SE.stato_indice(None, 1)
    assert (s["ticker"], s["testo"], s["allineato"]) == ("indice", "indice: dati non disponibili", False)
    assert SE.stato_indice({"ticker": "^GSPC", "oggi": None}, 1)["testo"] == "^GSPC: dati non disponibili"
    for oggi, side, stato in ((0.1, 1, "allineato"), (0.09, 1, "piatto"), (-0.09, -1, "piatto"), (-0.1, 1, "contrario"), (-0.1, -1, "allineato"), (0.1, -1, "contrario"),
                              (0.5, 0, "senza confronto")):
        s = SE.stato_indice({"ticker": "^GSPC", "oggi": oggi, "var": None}, side)
        assert (s["stato"], s["allineato"], s["testo"]) == (stato, stato == "allineato", f"^GSPC (S&P 500) {NT.pct(oggi)} dall'apertura: {stato}"), (oggi, side)
    T = ora("2026-11-18 16:30").timestamp()
    for ore, testo in ((5, "Conti trimestrali attesi 18/11 alle 21:30 circa: leva massima 2x"), (0.5, "Conti trimestrali attesi 18/11 alle 17:00 circa"),
                       (-1, "Conti trimestrali attesi 18/11 alle 15:30 circa"), (-3, "Conti trimestrali: nessuno nelle prossime 24 ore"), (30, "Conti trimestrali attesi 19/11 alle 22:30 circa")):
        assert SE.stato_conti({"inizio": T + ore * 3600, "fine": T + ore * 3600 + 7200}, T, pesi())["testo"] == testo, ore
    assert [SE.chiave_nome(n) for n in ("General Motors Company", "Bank of", "Bank of America Corp", "", None)] == ["general motors", "bank of", "bank of america", "", ""]


def test_dati_del_momento():
    """Come si leggono i dati di adesso: seduta appena iniziata, barra in corso, ora dell'ultimo scambio, dati di ieri mancanti."""
    T = ora("2026-11-18 17:30")
    x = {"ticker": "TEST", "nome": "Prova", "mercato": "US", "prec": 99.5, "atr_giorno": 5.5}
    vuote = {k: v[:0] for k, v in barre(100.0, [100.0]).items()}
    for B, quando in ((vuote, T), (barre(100.0, lineare(100, 106, 24)), T + dt.timedelta(days=1))):
        v = SE.valuta(x, B, quando, False, pesi(), CE.seduta(quando.date(), "US"))
        assert v["veto"] == ["seduta di oggi senza barre"] and v["score"] == 0 and not v["segnale"]
    assert caso("FORZA USA", ora="15:35", chiusure=[101.0])["veto"] == ["seduta appena iniziata"] != caso("FORZA USA", ora="15:40", chiusure=[101.0, 102.0])["veto"]
    # la barra in corso dà il prezzo, ma le medie dei tre orizzonti usano solo quelle concluse
    salita = lineare(100, 101, 24)
    v = caso("FORZA USA", live=True, chiusure=salita + [97.0], meta={"regularMarketTime": ora("2026-11-18 17:30").timestamp()})
    assert v["prezzo"] == 97 and v["orizzonti"]["5m"] == 1 and v["ritardo"] == 0
    assert caso("FORZA USA", live=True, ora="17:35", chiusure=salita + [97.0])["orizzonti"]["5m"] == -1
    # l'ora dei dati è quella dell'ultimo scambio, se cade dentro l'ultima barra; altrimenti la fine della barra
    for scambio, attesa in (("17:26", "17:26"), ("17:25", "17:25"), ("17:24", "17:28"), ("17:28", "17:28"), (None, "17:28")):
        meta = {"regularMarketTime": ora(f"2026-11-18 {scambio}").timestamp()} if scambio else None
        v = caso("FORZA USA", live=True, ora="17:28", chiusure=lineare(100, 106, 24), meta=meta)
        assert f"{v['ora_dati']:%H:%M}" == attesa and abs(v["ritardo"] - (28 - int(attesa[3:]))) < 1e-9, (scambio, v["ora_dati"])
    # EMA 9 delle ultime 240 barre; senza 9 barre non c'è. Chiusura di ieri e ATR mancanti si ricavano dalle barre
    B, v = barre(100.0, lineare(100, 106, 24)), caso("FORZA USA")
    assert abs(v["ema9"] - SE.ema(B["c"][-240:], 9)) < 1e-12 and abs(v["misure"]["posizione"] - (106 - 99.999) / (106.001 - 99.999)) < 1e-9
    for n in (8, 9):
        v = SE.valuta(x, barre(100.0, lineare(100, 104, n), sedute=0), ora("2026-11-18 15:30") + dt.timedelta(minutes=5 * n), False, pesi(), CE.seduta(GIORNO, "US"))
        assert (v["ema9"] is None) is (n == 8) and v["prezzo"] == 104
    v = caso("FORZA USA", prec=None)
    assert abs(v["var_pct"] - 6) < 1e-9 and v["gap_pct"] == 0 and abs(v["misure"]["atr_pct"] - 5.5 / 106 * 100) < 1e-9
    v = caso("FORZA USA", atr=None)
    assert abs(v["var_pct"] - (106 / 99.5 - 1) * 100) < 1e-9 and 0 < v["misure"]["atr_pct"] < 0.01
    assert caso("CROLLO EUROPA", indice=None)["misure"]["forza_relativa"] is None and caso("CROLLO EUROPA", prec=None)["misure"]["forza_relativa"] is not None
    # prezzo uguale al VWAP: non è dalla parte giusta
    B = barre(100.0, lineare(100, 106, 24))
    B["v"][-24:] = 0.0
    B["v"][-1], B["h"][-1], B["l"][-1] = 1.0, 106.0, 106.0
    v = SE.valuta(x, B, T, False, pesi(), CE.seduta(GIORNO, "US"))
    assert v["vwap"] == v["prezzo"] == 106 and "prezzo sotto il VWAP: mai LONG sotto il VWAP" in v["veto"]


def test_score_fuori_fascia_e_piano():
    """Fuori dalla fascia oraria i punti della regola calano con la distanza; ordine sul ritracciamento e testo del blocco di leva."""
    for o, fattore in (("17:05", 0.5 + 0.5 * 50 / 60), ("18:00", 0.5 + 0.5 * 45 / 60), ("20:00", 0.5)):
        n = int((ora(f"{GIORNO} {o}") - CE.seduta(GIORNO, "US")[0]).total_seconds() / 300)
        v = caso("FORZA USA", ora=o, chiusure=lineare(100, 106, n))
        assert abs(v["punti"]["regola"] - 70 * fattore) < 1e-9 and v["mancano"] == ["fuori dalla sua fascia oraria (17:15-17:45)"], (o, v["punti"], v["mancano"])
        assert abs(v["score"] - 0.65 * sum(v["punti"].values())) < 1e-9
    for regola, prec, side in (("FORZA USA", 100 - 1.51 * 5.5, 1), ("RIMBALZO FALLITO USA", 101 - 1.51 * 2, -1)):
        v = caso(regola, prec=prec)
        (lo, hi), media = v["fascia"], (v["vwap"] + v["ema9"]) / 2
        assert lo < hi and (lo if side > 0 else hi) == v["vwap"] and (hi if side > 0 else lo) == v["ema9"] and abs(v["limite"] - media) < 1e-9, (regola, v["fascia"])
    with Sostituisci(SE, REGOLE={"FORZA USA": dict(SE.REGOLE["FORZA USA"], minuti=[0, 400])}):          # gap estremo e meno di 9 barre: tutto sul VWAP
        x = {"ticker": "TEST", "nome": "Prova", "mercato": "US", "prec": 90.0, "atr_giorno": 5.5, "rvol_giorno": 2.0}
        v = SE.valuta(x, barre(100.0, lineare(100, 106, 8), sedute=0), ora("2026-11-18 16:10"), False, pesi(), CE.seduta(GIORNO, "US"), indice={"ticker": "^GSPC", "var": 1, "oggi": 1})
        assert v["segnale"] and v["fascia"] == (v["vwap"], v["vwap"]) and v["limite"] == v["vwap"], (v["veto"], v["blocchi"])
    v = caso("FORZA USA", atr=11.0, chiusure=lineare(100, 112, 24))
    costo = 2 * (11 / 112 * 100 + 0.2)
    assert not v["segnale"] and v["leva"] is None and v["blocchi"] == [f"titolo troppo volatile: con leva 2x lo stop costerebbe il {NT.num(costo, 1)}% del capitale investito (massimo 20%)"], v["blocchi"]


def test_riga_del_registro():
    """Ogni colonna scritta quando parte un segnale, e quelle vuote quando un dato manca."""
    v = caso("FORZA USA", macro={"vix": 18.0, "tnx": 4.5, "tnx_pct": 0.5}, scudo={"motivo": "periodo di prova", "volume": 0.6}, indice=("^GSPC", 0.6, 0.55))
    v["orizzonti"] = {"5m": 1, "15m": -1, "1h": 0}
    r = SE.riga_registro(v, True, "nuovo titolo")
    attesa = {"data": "2026-11-18", "ora": "17:30", "ts": int(ora("2026-11-18 17:30").timestamp()), "origine": "dal vivo", "motore": "intraday", "ticker": "TEST", "nome": "Prova SpA",
              "mercato": "US", "valuta": "USD", "gruppo": "Technology", "lato": "LONG", "classe": "FORTE", "score": round(v["score"], 2), "inviato": "sì", "motivo": "nuovo titolo",
              "regola": "FORZA USA", "minuti": 120, "rvol": 2.0, "movimento": 1.09, "gap": 0.09, "atr_pct": 5.19, "rsi_ieri": 60.0, "beta": 1.4, "forza_relativa": 5.93, "posizione": 1.0,
              "indice_rif": "^GSPC", "indice_oggi": 0.55, "settore_rif": "SMH", "settore_oggi": 0.8, "orizzonti": "5m+ 15m- 1h=", "vix": 18.0, "tnx_pct": 0.5, "scudo": "periodo di prova",
              "pt_regola": 70.0, "pt_rvol": round(v["punti"]["rvol"], 1), "pt_indice": 5.0, "pt_settore": 5.0, "pt_orizzonti": 6.0, "pt_tassi": 0.0, "pt_allenamento": 0.0, "pt_contesto": 0.0,
              "timing": "ENTRA ORA", "prezzo": 106.0, "limite": 106.55, "valido_fino": int(ora("2026-11-18 17:40").timestamp()), "stop": 100.5, "stop_x": 1.0,
              "target": round(v["target"], 5), "rr": 1.15, "leva": 2, "quota_pct": 15, "vwap": round(v["vwap"], 5)}
    assert r == attesa, {k: (r.get(k), attesa.get(k)) for k in set(r) | set(attesa) if r.get(k) != attesa.get(k)}
    assert set(r) <= set(SE.COLONNE)
    vuoto = SE.valuta({"ticker": "TEST", "nome": "Prova", "mercato": "US"}, {k: x[:0] for k, x in barre(100.0, [100.0]).items()}, ora("2026-11-18 17:30"), False, pesi(), CE.seduta(GIORNO, "US"))
    r = SE.riga_registro(dict(vuoto, macro=None), False, "prova", "simulazione")
    pieni = {"data", "ora", "ts", "origine", "motore", "ticker", "nome", "mercato", "classe", "score", "inviato", "motivo", "quota_pct", "indice_rif"} | {"pt_" + k for k in SE.PUNTI}
    assert {k for k, x in r.items() if x != ""} == pieni and r["inviato"] == "no" and r["origine"] == "simulazione", {k: x for k, x in r.items() if x != ""}


# ---------------------------------------------------------------- veti e filtri

def test_mai_dalla_parte_sbagliata_del_vwap():
    """LONG sotto il VWAP e SHORT sopra il VWAP sono sempre vietati, anche con uno score alto."""
    sopra = lineare(100, 118, 20) + lineare(118, 106, 4)                  # sale di 6 dall'apertura ma sta sotto il VWAP
    v = caso("FORZA USA", chiusure=sopra)
    assert v["prezzo"] < v["vwap"] and not v["segnale"] and "prezzo sotto il VWAP: mai LONG sotto il VWAP" in v["veto"], v["veto"]
    sotto = lineare(101, 96, 9) + lineare(96, 100.2, 3)
    v = caso("RIMBALZO FALLITO USA", chiusure=sotto)
    assert v["prezzo"] > v["vwap"] and not v["segnale"] and "prezzo sopra il VWAP: mai SHORT sopra il VWAP" in v["veto"], v["veto"]


def test_primi_15_e_ultimi_60_minuti():
    regola = dict(SE.REGOLE["FORZA USA"], minuti=[0, 400])                # anche con una regola valida tutto il giorno
    with Sostituisci(SE, REGOLE={"FORZA USA": regola}):
        for o, dentro in (("15:40", False), ("15:45", True), ("20:55", True), ("21:00", False), ("21:30", False)):
            n = int((ora(f"{GIORNO} {o}") - CE.seduta(GIORNO, "US")[0]).total_seconds() / 300)
            v = caso("FORZA USA", ora=o, chiusure=lineare(100, 106, n))
            assert v["segnale"] is dentro, (o, v["veto"], v["blocchi"])
            assert dentro or any(z.startswith("orario: ") for z in v["veto"]), v["veto"]


def test_tnx():
    """^TNX sopra +1,5% in giornata: 10 punti in meno ai LEVA LONG su tecnologia e crescita, a nessun altro."""
    base = caso("FORZA USA")["score"]
    for tnx, crescita, meno in ((1.6, True, 10), (1.5, True, 0), (1.6, False, 0), (None, True, 0), (-2.0, True, 0)):
        v = caso("FORZA USA", macro={"tnx_pct": tnx, "vix": 18.0}, crescita=crescita)
        assert abs(base - v["score"] - meno) < 1e-9 and v["punti"]["tassi"] == -meno, (tnx, crescita)
    assert caso("RIMBALZO FALLITO USA", macro={"tnx_pct": 3.0})["punti"]["tassi"] == 0                      # gli SHORT no
    v = caso("FORZA USA", macro={"tnx_pct": 1.6}, settore=None, indice=("^GSPC", 0.5, 0.5), volume=1300.0)
    assert v["score"] < 80 and v["classe"] == "MODERATO"
    # dalle barre: il rialzo maggiore tra quello sulla chiusura di ieri e quello sull'apertura
    B = barre(4.00, lineare(4.00, 4.08, 24), ieri=4.05)
    m = SE.stato_macro({"^TNX": B, "^VIX": barre(26.0, [26.5] * 24, ieri=20.0)}, ora("2026-11-18 17:30").timestamp(), False)
    assert abs(m["tnx_pct"] - 2.0) < 1e-9 and m["vix"] == 26.5 and SE.stato_macro({}, 0, False) == {"vix": None, "tnx": None, "tnx_pct": None}
    U = {"settori": {"NVDA": "Technology|Semiconductors", "KO": "Consumer Defensive|Beverages", "AMZN": "Consumer Cyclical|Internet Retail"},
         "componenti": {"indici": {"nasdaq100": ["NVDA", "AMZN"]}}}
    assert [MD.sensibile_ai_tassi(U, s) for s in ("NVDA", "KO", "AMZN", "^NDX")] == [True, False, True, True]


def test_vix():
    """Con ^VIX sopra 25 servono 75 punti."""
    debole = dict(settore=None, indice=("^GSPC", 0.5, 0.31), volume=1260.0, macro={"tnx_pct": 2.0, "vix": 25.0})
    v = caso("FORZA USA", **debole)
    assert 65 <= v["score"] < 75 and v["segnale"] and v["classe"] == "MODERATO", v["score"]
    v = caso("FORZA USA", **dict(debole, macro={"tnx_pct": 2.0, "vix": 25.1}))
    assert not v["segnale"] and v["osservabile"] and v["classe"] == "FLAT"
    assert v["blocchi"] == [f"score sotto la soglia: {NT.punti(v['score'], 1)} < 75 (VIX 25,10 sopra 25)"], v["blocchi"]
    assert caso("FORZA USA", macro={"vix": 40.0})["segnale"]              # con uno score alto si opera lo stesso


def test_settore_indice_e_orizzonti():
    base = caso("FORZA USA")
    for oggi, stato, punti in ((0.8, "allineato", 5), (0.05, "piatto", 0), (None, "non disponibile", 0)):
        v = caso("FORZA USA", settore=("SMH", 1.0, oggi))
        assert v["settore"]["stato"] == stato and v["punti"]["settore"] == punti and v["segnale"]
    v = caso("FORZA USA", settore=("SMH", 1.0, -0.2))                     # conta il movimento dall'apertura, non quello da ieri
    assert not v["segnale"] and v["osservabile"] and v["blocchi"] == [
        "settore contrario: SMH (semiconduttori) −0,20% dall'apertura, +1,00% da ieri: contrario"], v["blocchi"]
    assert caso("RIMBALZO FALLITO USA", settore=("XLV", 0.0, 0.5))["blocchi"][0].startswith("settore contrario")
    v = caso("RIMBALZO FALLITO USA", indice=("^GSPC", 0.0, 0.5))          # indice contrario: 5 punti in meno, non un divieto
    assert v["segnale"] and v["punti"]["indice"] == -5
    assert abs(base["score"] - sum(base["punti"].values())) < 1e-9 and base["orizzonti"] == {"5m": 1, "15m": 1, "1h": 1}
    v = SE.punteggio(1.0, 2.2, {"5m": -1, "15m": 1, "1h": -1}, 1, "piatto", "piatto", pesi())
    assert v["orizzonti"] == -2 and v["rvol"] == 10 and SE.punteggio(1.0, 1.24, {}, 1, "", "", pesi())["rvol"] == 0


def test_gap_guard():
    """Gap oltre 1,5 ATR giornalieri: ENTRA ORA vietato, solo un ordine limite tra VWAP ed EMA9."""
    for apertura, estremo in ((100.0, False), (103.0, False), (103.01, True), (97.0, False), (96.99, True)):
        pct, in_atr, e = SE.gap_guard(apertura, 100.0, 2.0, 1.5)
        assert e is estremo and abs(pct - (apertura - 100)) < 1e-9 and abs(in_atr - (apertura - 100) / 2) < 1e-9, apertura
    for dati in ((None, 100.0, 2.0), (101.0, None, 2.0), (101.0, 100.0, None)):
        assert SE.gap_guard(*dati, 1.5) == (None, None, False)
    assert caso("FORZA USA", prec=100 - 1.5 * 5.5)["timing"] == "ENTRA ORA"
    for regola, prec in (("FORZA USA", 100 - 1.51 * 5.5), ("FORZA USA", 100 + 1.51 * 5.5), ("RIMBALZO FALLITO USA", 101 - 1.51 * 2)):
        v = caso(regola, prec=prec)
        lo, hi = v["fascia"]
        assert v["segnale"] and v["gap_estremo"] and v["timing"] == "ATTENDI PREZZO TARGET" and lo <= v["limite"] <= hi, (regola, v["blocchi"])
        assert v["side"] * (v["prezzo"] - v["limite"]) > 0 and v["valido_fino"] - v["ora"] == dt.timedelta(minutes=30)
        t = NT.testo_segnale(v, "", FX, pesi())
        assert "ENTRA ORA" not in t and "ATTENDI PREZZO TARGET: ordine limite di" in t and "vietato entrare subito" in t
    # senza statistiche giornaliere chiusura di ieri e ATR si ricavano dalle barre a 5 minuti
    B = barre(103.0, [103.0] * 10)
    chiusura, atr = SE.atr_giornaliero(B, SE.sedute(B))
    assert chiusura == 100 and 0 < atr < 0.1


def test_rischio_rendimento_netto():
    """Il target paga il rapporto R:R della regola al netto dello 0,20% di spread; il valore atteso storico è positivo."""
    for stop, rr in ((1.0, 1.65), (5.0, 1.15), (0.3, 1.65)):
        t = SE.target_minimo(stop, 0.20, rr)
        assert abs((t - 0.20) / (stop + 0.20) - rr) < 1e-12
    for nome in SE.REGOLE:
        v = caso(nome)
        assert abs((v["target_pct"] - 0.20) / (v["stop_pct"] + 0.20) - SE.REGOLE[nome]["rr"]) < 1e-9
        assert abs(v["guadagno_target_pct"] / v["perdita_stop_pct"] - SE.REGOLE[nome]["rr"]) < 1e-9


def test_leva():
    """Leva: 5x FORTE, 3x MODERATO, 3x con lo scudo, 2x con i conti vicini; lo stop costa al massimo il 10% del capitale
    (20% con 2x), altrimenti nessun segnale."""
    W, scudo = pesi(), {"motivo": "prova"}
    assert [SE.leva_tetto(*a) for a in (("FORTE", W), ("MODERATO", W), ("FORTE", W, scudo), ("FORTE", W, scudo, True), ("FLAT", W))] == [5, 3, 3, 2, 3]
    assert [SE.leva_massima(5, p, W) for p in (1.0, 2.0, 2.01, 3.4, 5.0, 5.1, 10.0, 10.1)] == [5, 5, 4, 2, 2, 2, 2, None]
    v = caso("FORZA USA", apertura=100.0, chiusure=lineare(100, 111, 24), atr=10.9)
    assert not v["segnale"] and v["leva"] is None and "titolo troppo volatile" in v["blocchi"][0] and v["osservabile"]


def test_scudo_liquidita():
    """Dal 20 dicembre al 3 gennaio, nelle mezze sedute e con volumi sotto il 70% della media: avviso e leva massima 3x."""
    for g, atteso in ((dt.date(2026, 12, 19), False), (dt.date(2026, 12, 20), True), (dt.date(2026, 12, 31), True),
                      (dt.date(2027, 1, 3), True), (dt.date(2027, 1, 4), False), (GIORNO, False)):
        assert all(bool(CE.liquidita_festiva(g, m)) is atteso for m in ("EU", "US")), g
    assert CE.liquidita_festiva(dt.date(2026, 11, 27), "US") == "mezza seduta (giorno dopo il Thanksgiving)"
    assert CE.liquidita_festiva(dt.date(2026, 11, 27), "EU") == ""
    W = pesi()
    assert SE.scudo_liquidita(GIORNO, "US", 0.69, W)["motivo"] == "volumi di mercato al 69% della media a 20 sedute"
    assert SE.scudo_liquidita(GIORNO, "US", 0.70, W) is None and SE.scudo_liquidita(GIORNO, "US", None, W) is None
    s = SE.scudo_liquidita(dt.date(2026, 12, 22), "US", 0.5, W)
    assert "fine anno" in s["motivo"] and "50%" in s["motivo"]
    v = caso("RIMBALZO FALLITO USA", giorno=dt.date(2026, 12, 22), scudo=s)
    t = NT.testo_segnale(v, "", FX, W)
    assert v["segnale"] and v["classe"] == "FORTE" and v["leva"] == 3 and "Mai oltre 3x finché la liquidità è ridotta" in t
    assert t.split("\n")[1] == "[ATTENZIONE: LIQUIDITÀ FESTIVA RIDOTTA - VERIFICARE SPREAD SU SCALABLE]"
    assert "LIQUIDITÀ" not in NT.testo_segnale(caso("RIMBALZO FALLITO USA"), "", FX, W)
    # la misura dei volumi: controvalore dei componenti di oggi sulla media alla stessa ora
    nomi = [f"T{i}" for i in range(30)]
    U = {"componenti": {"indici": {"sp500": nomi}}, "profili": {"US": None},
         "statistiche": {"titoli": {x: {"adv5": 1_000_000} for x in nomi + ["ESTRANEO"]}}}
    aperti, f = {"US": CE.seduta(GIORNO, "US")}, MD.frazione(None, 195, "US")
    stato = {x: {"data": "2026-11-18", "prezzo": 10.0 + i, "volume": 0.6e6 * f} for i, x in enumerate(nomi)}
    stato["ESTRANEO"] = {"data": "2026-11-18", "prezzo": 500.0, "volume": 9e9}                   # non è un componente degli indici
    meta = ora("2026-11-18 18:45")
    assert abs(MD.volume_mercato(U, stato, meta, aperti)["US"] - 0.6) < 1e-9
    f15 = MD.frazione(None, 180, "US")                                    # dati in ritardo di 15 minuti: stessa ora dei dati
    assert abs(MD.volume_mercato(U, stato, meta, aperti, {"US": 15})["US"] - 0.6 * f / f15) < 1e-9
    assert MD.volume_mercato(U, stato, ora("2026-11-18 15:40"), aperti) == {}                    # troppo presto
    assert MD.volume_mercato(U, dict(list(stato.items())[:19]), meta, aperti) == {}              # troppo pochi titoli
    europa, T = [f"T{i}.DE" for i in range(30)], ora("2026-11-18 12:15")                         # in Europa contano solo gli indici, non le società aggiunte
    U = {"componenti": {"indici": {"dax": europa}}, "profili": {}, "statistiche": {"titoli": {x: {"adv5": 1_000_000} for x in europa + ["KER.PA"]}}}
    stato = dict({x: {"data": "2026-11-18", "prezzo": 20.0, "volume": 0.6e6 * MD.frazione(None, 195, "EU")} for x in europa}, **{"KER.PA": {"data": "2026-11-18", "prezzo": 500.0, "volume": 9e9}})
    assert "KER.PA" in MD.simboli_universo(U) and abs(MD.volume_mercato(U, stato, T, {"EU": CE.seduta(GIORNO, "EU")})["EU"] - 0.6) < 1e-9


def test_scudo_macro():
    """Nessun ingresso da 30 minuti prima a 30 minuti dopo le decisioni sui tassi di FED e BCE, da una tabella locale."""
    quando = lambda g: [(e, f"{q:%H:%M}") for e, q in SE.annunci_tassi(dt.date.fromisoformat(g))]          # noqa: E731
    assert quando("2026-12-09") == [("FED", "20:00")] and quando("2026-12-17") == [("BCE", "14:15")] and quando("2026-12-10") == []
    assert quando("2026-10-28") == quando("2027-03-17") == [("FED", "19:00")]          # ora legale solo da una parte dell'oceano
    assert quando("2027-07-22") == [("BCE", "14:15")] and quando("2027-10-27") == []            # riunione sulla strategia, senza decisione
    for ente, giorno_sett in (("FED", 2), ("BCE", 3)):
        date = [dt.date.fromisoformat(d) for d in SE.DECISIONI_TASSI[ente]]
        assert date == sorted(set(date)) and all(d.weekday() == giorno_sett and CE.seduta(d, "US") and CE.seduta(d, "EU") for d in date), ente
        assert sum(d.year == 2027 for d in date) >= 7 and date[-1] >= dt.date(2028, 1, 26)
    assert SE.date_in_scadenza(dt.date(2026, 12, 22)) == [] and SE.date_in_scadenza(dt.date(2027, 11, 27)) == [("FED", dt.date(2028, 1, 26))]
    assert SE.date_in_scadenza(dt.date(2027, 11, 26)) == [] and len(SE.date_in_scadenza(dt.date(2029, 1, 1))) == 2

    def con_annuncio(hhmm, regola="FORZA USA", **k):                          # la decisione cade oggi alle hhmm di Roma
        with Sostituisci(SE, DECISIONI_TASSI={"FED": (), "BCE": (GIORNO.isoformat(),)}, ORA_ANNUNCIO={"BCE": (dt.time.fromisoformat(hhmm), R)}):
            return caso(regola, **k)                                         # FORZA USA alle 17:30, CROLLO EUROPA alle 11:15
    for hhmm, fermo in (("18:01", False), ("18:00", True), ("17:30", True), ("17:01", True), ("17:00", False)):
        v = con_annuncio(hhmm)
        assert v["segnale"] is (not fermo) and v["osservabile"] is fermo, (hhmm, v["blocchi"])
        assert (v["blocchi"] == [f"scudo eventi macro: decisione sui tassi della BCE alle {hhmm}"]) is fermo, (hhmm, v["blocchi"])
    assert not con_annuncio("11:40", "CROLLO EUROPA")["segnale"] and con_annuncio("11:46", "CROLLO EUROPA")["segnale"]
    assert f"{con_annuncio('18:04')['valido_fino']:%H:%M}" == "17:34"      # l'ordine scade quando comincia lo scudo
    assert f"{con_annuncio('20:00')['valido_fino']:%H:%M}" == "17:40"
    v = con_annuncio("18:20", prec=100 - 1.51 * 5.5)                       # gap estremo: ordine limite, di solito valido 30 minuti
    assert v["timing"] == "ATTENDI PREZZO TARGET" and f"{v['valido_fino']:%H:%M}" == "17:50"
    t = NT.testo_segnale(con_annuncio("20:00"), "", FX, pesi())
    assert "Oggi alle 20:00 la BCE decide sui tassi: possibili scossoni. Se la posizione è ancora aperta, valuta di chiuderla prima" in t
    assert "decide sui tassi" not in NT.testo_segnale(con_annuncio("17:00"), "", FX, pesi()) + NT.testo_segnale(caso("FORZA USA"), "", FX, pesi())
    # la FED annuncia dopo la fascia di ogni regola e la BCE tra due fasce: oggi lo scudo non toglie nessun segnale
    for g in SE.DECISIONI_TASSI["FED"] + SE.DECISIONI_TASSI["BCE"]:
        g = dt.date.fromisoformat(g)
        for q in (q for _, q in SE.annunci_tassi(g)):
            for r in SE.REGOLE.values():
                inizio, attesa = CE.seduta(g, r["mercato"])[0], MD.RITARDO_STORICO.get(r["mercato"], 0)
                da, fino = (inizio + dt.timedelta(minutes=m + attesa) for m in r["minuti"])
                assert fino < q - dt.timedelta(minutes=30) or da >= q + dt.timedelta(minutes=30), (g, r)
    # nessuna chiamata al calendario economico di Finnhub, che è a pagamento (errore 403)
    for nome in os.listdir(HERE):
        if nome.endswith(".py") and nome != "test_suite.py":
            assert "calendar/economic" not in open(os.path.join(HERE, nome), encoding="utf-8").read(), nome
    conto = PP.riassunto(PP.carica(GIORNO), [], GIORNO)
    t = NT.testo_riepilogo([], [], conto, ora("2027-11-28 18:00"), FX, GIORNO, 5, None, (), SE.date_in_scadenza(dt.date(2027, 11, 28)))
    assert "Da fare: le date FED salvate per lo scudo macro arrivano al 26/01/2028. Aggiungi quelle nuove in DECISIONI_TASSI" in t


def test_conti_trimestrali():
    """Conti entro 24 ore: leva massima 2x. Entro un'ora o durante la seduta: FLAT."""
    T = ora("2026-11-18 16:30").timestamp()
    evento = lambda ore: {"inizio": T + ore * 3600, "fine": T + ore * 3600 + 7200}          # noqa: E731
    for ore, vicini, flat in ((24.1, False, False), (23.9, True, False), (1.1, True, False), (0.9, True, True), (-1, True, True), (-3, False, False)):
        s = SE.stato_conti(evento(ore), T, pesi())
        assert (s["vicini"], s["flat"]) == (vicini, flat), ore
    v = caso("RIMBALZO FALLITO USA", conti=evento(5))
    assert v["segnale"] and v["leva"] == 2 and "leva massima 2x" in v["conti"]["testo"]
    v = caso("RIMBALZO FALLITO USA", conti=evento(0.5))
    assert not v["segnale"] and v["osservabile"] and v["blocchi"] == ["conti trimestrali entro un'ora o durante la seduta"]
    assert "data non disponibile" in caso("RIMBALZO FALLITO USA")["conti"]["testo"]
    ny = lambda h: int(dt.datetime(2026, 11, 18, h, tzinfo=CE.NEW_YORK).timestamp())          # noqa: E731
    assert MD.finestra_conti(GIORNO, "bmo") == (ny(6), ny(9)) and MD.finestra_conti(GIORNO, "amc") == (ny(16), ny(18))
    U = {"conti": {"data": "2026-11-18", "eventi": {"NVDA": [ny(16), ny(18)]}}, "screener": {"conti": {"PIPPO": ny(16)}}}
    o = ora("2026-11-18 16:00")
    assert MD.conti_di(U, "NVDA", o)["inizio"] == ny(16) and MD.conti_di(U, "AAPL", o) == {"inizio": 0, "fine": 0}
    assert MD.conti_di({}, "PIPPO", o) is None and MD.conti_di(U, "SAP.DE", o) is None and MD.conti_di(U, "^GSPC", o)["inizio"] == 0


def test_notizie():
    """Una notizia critica contraria blocca il segnale; contano solo i titoli che parlano della società."""
    n = lambda *titoli: {"titoli": [{"ts": 1, "titolo": t} for t in titoli]}          # noqa: E731
    f = SE.notizie_critiche
    assert f(n("NVIDIA hit by antitrust probe"), "NVDA", "NVIDIA Corporation")["negative"]
    assert f(n("Nvidia beats estimates, raises guidance"), "NVDA", "NVIDIA Corporation") == {
        "negative": [], "positive": ["Nvidia beats estimates, raises guidance"]}
    assert f(n("AMD faces lawsuit", "Wall Street misses"), "NVDA", "NVIDIA Corporation") == {"negative": [], "positive": []}
    assert f(n("Why NVDA was hit by a downgrade"), "NVDA", "NVIDIA Corporation")["negative"]
    assert f(n("American Express sued"), "AAL", "American Airlines Group")["negative"] == []
    assert SE.chiave_nome("Bank of America Corporation") == "bank of america" and SE.chiave_nome("Enel SpA") == "enel"
    assert f(None, "NVDA", "NVIDIA") == {"negative": [], "positive": []}
    o = ora("2026-11-18 16:00")
    finte = [{"title": "vecchia", "providerPublishTime": o.timestamp() - 13 * 3600}, {"title": "nuova", "providerPublishTime": o.timestamp() - 60}]
    chieste = []
    with Sostituisci(MD, http=lambda url, **k: chieste.append(url) or json.dumps({"news": finte}).encode()):
        assert [x["titolo"] for x in MD.notizie_recenti("SAP.DE", "SAP SE", o, 12, SILENZIO)["titoli"]] == ["nuova"]
        assert "q=SAP+SE" in chieste[0]                                   # per gli europei si cerca il nome


# ---------------------------------------------------------------- portafoglio, doppioni, Radar, promemoria

def avviso(ticker="TEST", gruppo="Technology", **k):
    return dict(caso("FORZA USA"), ticker=ticker, gruppo=gruppo, **k)


def test_due_segnali_per_settore_e_tre_posizioni():
    """I limiti decisi il 22/12/2026, più larghi di prima: due segnali per settore e tre posizioni aperte insieme."""
    assert (pesi()["filtri"]["segnali_per_settore"], pesi()["filtri"]["posizioni_max"]) == (2, 3)
    st, W, aperti = NT.stato_vuoto(GIORNO), pesi(), {"US": 1, "EU": 1}
    NT.registra_invio(st, avviso("A"), "")
    assert NT.decidi_invio(st, avviso("B"), W, aperti)[0]
    NT.registra_invio(st, avviso("B"), "")
    assert NT.decidi_invio(st, avviso("C"), W, aperti) == (False, "limite per settore: oggi ci sono già A e B (Technology)")
    assert NT.decidi_invio(st, avviso("C", "Energy"), W, aperti)[0]
    NT.registra_invio(st, avviso("C", "Energy"), "")
    assert NT.decidi_invio(st, avviso("D", "Healthcare"), W, aperti) == (False, "limite di posizioni: già aperte A, B e C")


def test_limiti_di_portafoglio():
    """Lo stesso meccanismo con i limiti al minimo: un segnale per settore e due posizioni."""
    st, W, aperti = NT.stato_vuoto(GIORNO), pesi(), {"US": 1, "EU": 1}
    W["filtri"].update(segnali_per_settore=1, posizioni_max=2)
    NT.registra_invio(st, avviso("A"), "")
    assert NT.decidi_invio(st, avviso("B"), W, aperti) == (False, "limite per settore: oggi c'è già A (Technology)")
    st["segnali"]["A"].update(stato="chiuso", esito="STOP")               # anche se la prima è già chiusa: una al giorno
    assert not NT.decidi_invio(st, avviso("B"), W, aperti)[0]
    st["segnali"]["A"]["esito"] = "NON ESEGUITO"                          # mai entrati: il settore si libera
    assert NT.decidi_invio(st, avviso("B"), W, aperti)[0]
    st = NT.stato_vuoto(GIORNO)
    NT.registra_invio(st, avviso("A", "Energy"), "")
    assert NT.decidi_invio(st, avviso("B"), W, aperti)[0]
    NT.registra_invio(st, avviso("B"), "")
    assert NT.decidi_invio(st, avviso("C", "Healthcare"), W, aperti) == (False, "limite di posizioni: già aperte A e B")
    st["segnali"]["A"]["stato"] = "chiuso"
    assert NT.decidi_invio(st, avviso("C", "Healthcare"), W, aperti)[0]
    st["segnali"]["A"].update(stato="attivo", mercato="EU")               # borsa europea chiusa: non occupa più un posto
    assert NT.decidi_invio(st, avviso("C", "Healthcare"), W, {"US": 1})[0]


def test_niente_doppioni():
    st, W, aperti = NT.stato_vuoto(GIORNO), pesi(), {"US": 1}
    v = avviso(classe="MODERATO")
    assert NT.decidi_invio(st, v, W, aperti) == (True, "nuovo titolo")
    NT.registra_invio(st, v, "")
    assert not NT.decidi_invio(st, v, W, aperti)[0]
    assert NT.decidi_invio(st, dict(v, classe="FORTE"), W, aperti) == (True, "passaggio da MODERATO a FORTE")
    assert NT.decidi_invio(st, dict(v, lato="SHORT"), W, aperti) == (False, "già aperta la posizione opposta, LEVA LONG delle 17:30")
    st["segnali"]["TEST"]["stato"] = "chiuso"                             # già chiuso: niente secondo avviso
    assert not NT.decidi_invio(st, dict(v, classe="FORTE"), W, aperti)[0]
    assert NT.decidi_invio(st, dict(v, lato="SHORT"), W, aperti) == (True, "cambio di direzione (LONG → SHORT)")
    NT.registra_invio(st, dict(v, classe="FORTE"), "")
    assert not NT.decidi_invio(st, dict(v, classe="MODERATO"), W, aperti)[0]
    NT.salva_stato(st)
    assert NT.carica_stato(GIORNO)["segnali"] and NT.carica_stato(GIORNO + dt.timedelta(days=1))["segnali"] == {}
    azzera_memoria()


def test_conferma_da_moderato_a_forte():
    """Un segnale MODERATO che diventa FORTE è la stessa operazione: arriva una conferma sola, con i livelli del primo avviso; ingresso, stop
    e target seguiti dal vivo e la riga del registro restano quelli."""
    azzera_memoria()
    class F:
        notizie = staticmethod(lambda *a: [])
    st, W, aperti = NT.stato_vuoto(GIORNO), pesi(), {"US": 1}
    primo = avviso(classe="MODERATO", osservabile=True)
    dopo = dict(caso("FORZA USA", ora="17:35", chiusure=lineare(100, 107, 25)), gruppo="Technology", osservabile=True)
    assert dopo["classe"] == "FORTE" and dopo["segnale"] and dopo["stop"] != primo["stop"]
    giro = lambda v, stato=st, log=None: SE._avvisa(F, stato, [v], W, aperti, v["ora"], FX, "dal vivo", (log if log is not None else []).append)          # noqa: E731
    assert [r["classe"] for r in giro(primo)] == ["MODERATO"] and st["segnali"]["TEST"]["stato"] == "in attesa"
    prima, log = json.loads(json.dumps(st["segnali"]["TEST"])), []
    assert giro(dict(dopo), log=log) == [] and st["segnali"]["TEST"] == dict(prima, forte_dalle="17:35") and st["osservati"] == {}
    assert messaggi(log)[0].split("\n") == [
        "⚡ [INTRADAY A LEVA - CHIUDERE IN GIORNATA] -> LEVA LONG",
        f"CONFERMA: il segnale delle 17:30 passa da MODERATO a FORTE · score {NT.punti(dopo['score'])}/100 · ore 17:35",
        "TEST · Prova SpA (Borsa di prova, USD): adesso $107,00 (~€101,90)",
        "È la stessa operazione: non aggiungere altro capitale. Valgono i livelli di prima",
        "Ingresso sottostante: $106,55 (~€101,48) | Stop-Loss: $100,50 (~€95,71) | Target: $112,78 (~€107,41) | leva massima 2x",
        "Se non sei ancora entrato: l'Ordine Limite delle 17:30 vale fino alle 17:40, poi lascia perdere",
        f"Perché: regola FORZA USA · {NT._misure(dopo)}", NT.nota_livelli("USD", FX, False), NT.AVVERTENZA], messaggi(log)
    v = dict(dopo)
    assert giro(v, log=log) == [] and len(messaggi(log)) == 1 and v["esito_scan"] == "già inviato oggi alle 17:30 (MODERATO LONG)"          # una volta sola
    testo = lambda **k: NT.testo_conferma(dopo, dict(prima, **k), FX)          # noqa: E731
    assert "l'Ordine Limite delle 17:30 è scaduto alle 17:35, lascia perdere" in testo(valido_fino=int(dopo["ora"].timestamp()))
    assert "Ingresso sottostante: $106,20 (~€101,14) |" in testo(stato="attivo", ingresso=106.2) and "Se non sei ancora entrato" not in testo(stato="attivo", ingresso=106.2)
    assert NT.testo_conferma(dict(dopo, scudo={"motivo": "x"}), prima, FX).split("\n")[1] == NT.AVVISO_LIQUIDITA and NT.AVVISO_LIQUIDITA not in testo()
    # gli avvisi dopo dicono che era diventato FORTE; se il messaggio non parte non resta nessun segno e si riprova
    assert "LEVA LONG (MODERATO delle 17:30, FORTE dalle 17:35)\n" in NT.testo_aggiornamento("TEST", dict(st["segnali"]["TEST"], ingresso=106.2), "STOP TOCCATO", dopo["ora"], 100.5, -5.3)
    assert "LEVA LONG (MODERATO delle 17:30)\n" in NT.testo_aggiornamento("TEST", dict(prima, ingresso=106.2), "STOP TOCCATO", dopo["ora"], 100.5, -5.3)
    st2 = NT.stato_vuoto(GIORNO)
    giro(primo, st2)
    with Sostituisci(NT, invia=lambda *a, **k: False):
        assert giro(dict(dopo), st2) == [] and "forte_dalle" not in st2["segnali"]["TEST"]
    log = []
    assert giro(dict(dopo), st2, log) == [] and len(messaggi(log)) == 1 and st2["invii"][-1]["tipo"] == "conferma"
    azzera_memoria()


def test_una_volta_sola():
    """Un COMPRA o un VENDI ORA già partito oggi non si ripete, nemmeno se il giro si era interrotto prima di salvare il portafoglio."""
    azzera_memoria()
    log, o = [], ora("2026-11-18 18:30")
    testo = NT.LUNGO + " -> VENDI ORA"
    for _ in range(2):
        assert NT.invia_una_volta(testo, o, "VENDI ORA", "AZIONE", log.append)
    assert len(messaggi(log)) == 1 and "VENDI ORA AZIONE: già inviato oggi" in log
    assert NT.invia_una_volta(testo, o, "COMPRA", "AZIONE", log.append) and NT.invia_una_volta(testo, o, "VENDI ORA", "ALTRA", log.append) and len(messaggi(log)) == 3
    assert NT.invia_una_volta(testo, o + dt.timedelta(days=1), "VENDI ORA", "AZIONE", log.append) and len(messaggi(log)) == 4          # il giorno dopo sì
    with Sostituisci(NT, invia=lambda *a, **k: False):                     # non partito: niente segno, si riprova
        assert NT.invia_una_volta(testo, o, "COMPRA", "NUOVA", log.append) is False
    assert NT.invia_una_volta(testo, o, "COMPRA", "NUOVA", log.append) and len(messaggi(log)) == 5
    azzera_memoria()


def test_circuit_breaker():
    """Due stop-loss di fila: un messaggio e nessun nuovo segnale fino al giorno dopo. Un target in mezzo azzera il conto."""
    giu, su = barre(106.0, lineare(106, 95, 40)), barre(106.0, lineare(106, 120, 40))
    for in_mezzo, sospeso in ((giu, True), (su, False)):
        st, log, W = NT.stato_vuoto(GIORNO), [], pesi()
        for i, t in enumerate(("A", "B", "C")):
            NT.registra_invio(st, dict(avviso(t, t), ora=ora("2026-11-18 15:30") + dt.timedelta(minutes=5 * i), limite=107.0,
                                       valido_fino=ora("2026-11-18 16:00")), "", FX)
        dati = {"A": (giu, {}), "B": (in_mezzo, {})}
        SE.monitora(st, dati, ora("2026-11-18 19:00"), False, log.append, FX, {}, W)
        SE.monitora(st, dati, ora("2026-11-18 19:05"), False, log.append, FX, {}, W)                # niente doppi messaggi
        testi = messaggi(log)
        assert len(testi) == (3 if sospeso else 2) and bool(st["sospeso"]) is sospeso
        assert st["segnali"]["A"]["rend_pct"] == -5.189 and st["stop_di_fila"] == (["A alle 17:10", "B alle 17:10"] if sospeso else [])
        assert all(t.startswith(NT.INTRADAY + " -> CHIUDI ORA") for t in testi[:2]) and "STOP TOCCATO" in testi[0]
        assert "(~€" in testi[0] and "Risultato con leva 2x: −5,19% sul sottostante, circa −10,8% sul capitale investito, spread e cambio compresi" in testi[0], testi[0]
        assert NT.decidi_invio(st, avviso("D", "D"), W, {"US": 1})[0] is (not sospeso)
        if sospeso:
            assert "circuit breaker" in NT.decidi_invio(st, avviso("D", "D"), W, {"US": 1})[1] and testi[2].startswith(NT.INTRADAY)
            NT.salva_stato(st)
            assert NT.carica_stato(GIORNO + dt.timedelta(days=1))["sospeso"] is None
            azzera_memoria()
    # il numero di stop lo dicono i pesi; un setup scaduto si annulla all'ora in cui scade, senza risultato
    for quanti, sospeso in ((None, False), (1, True)):
        st, log, W = NT.stato_vuoto(GIORNO), [], pesi()
        W["filtri"]["stop_di_fila_max"] = quanti
        for t, limite in (("A", 107.0), ("SCADE", 90.0)):
            NT.registra_invio(st, dict(avviso(t, t), ora=ora("2026-11-18 15:30"), limite=limite, valido_fino=ora("2026-11-18 16:00")), "", FX)
        SE.monitora(st, {"A": (giu, {}), "SCADE": (giu, {})}, ora("2026-11-18 19:00"), False, log.append, FX, None, W if quanti else None)
        assert bool(st["sospeso"]) is sospeso and st["segnali"]["SCADE"]["esito"] == "NON ESEGUITO" and st["segnali"]["SCADE"]["rend_pct"] is None
        assert "SETUP SCADUTO: alle 16:00 il prezzo di ingresso non era ancora arrivato" in messaggi(log)[0] and "SCADE" in messaggi(log)[0]


def test_quadro_e_promemoria():
    st = NT.stato_vuoto(GIORNO)
    quando = lambda s: ora(f"2026-11-18 {s}")          # noqa: E731
    assert [NT.quadro_dovuto(st, quando(s)) for s in ("10:25", "10:30", "11:25", "11:30", "13:29", "13:30", "14:30", "16:10", "16:15", "17:15", "19:00", "19:59", "20:00")] == [
        None, "10:30", "10:30", None, None, "13:30", None, None, "16:15", None, "19:00", "19:00", None]
    NT.segna_quadro(st, "10:30", quando("10:30"))
    assert NT.quadro_dovuto(st, quando("10:35")) is None and NT.quadro_dovuto(st, quando("16:15")) == "16:15"
    NT.registra_invio(st, avviso("A"), "")
    assert NT.quadro_dovuto(st, quando("16:15")) == "16:15"               # arriva anche se oggi c'è già un segnale
    assert NT.quadro_dovuto(dict(st, pausa="dal 18/11/2026 alle 09:20"), quando("16:15")) is None          # in pausa no, ma se lo chiedo sì
    assert NT.quadro_dovuto(dict(st, pausa="dal 18/11/2026 alle 09:20"), quando("12:00"), chiesto=True) == "chiesto"
    NT.segna_quadro(st, "chiesto", quando("16:20"))                       # chiesto alle 16:20: quello delle 16:15 non serve più
    assert st["quadri"] == {"10:30": "10:30", "chiesto": "16:20", "16:15": "16:20"} and [x["fascia"] for x in st["invii"] if x["tipo"] == "quadro"] == ["10:30", "chiesto"]
    NT.segna_quadro(st, "chiesto", quando("18:00"))
    assert NT.quadro_dovuto(st, quando("19:00")) == "19:00"
    # promemoria: 17:15 per l'Europa, 21:40 per gli USA, una volta, solo se c'è un segnale aperto
    aperti = lambda s: CE.mercati_aperti(quando(s))          # noqa: E731
    NT.registra_invio(st, dict(avviso("E.DE", "Energy"), mercato="EU", valuta="EUR"), "")
    assert NT.promemoria_dovuti(st, quando("17:10"), aperti("17:10")) == []
    assert NT.promemoria_dovuti(st, quando("17:15"), aperti("17:15")) == ["EU"]
    NT.segna_promemoria(st, "EU", quando("17:15"))
    assert NT.promemoria_dovuti(st, quando("17:20"), aperti("17:20")) == [] and NT.promemoria_dovuti(st, quando("21:35"), aperti("21:35")) == []
    assert NT.promemoria_dovuti(st, quando("21:40"), aperti("21:40")) == ["US"]
    st["segnali"]["A"].update(stato="attivo", ingresso=100.0, ultimo=102.0)
    t = NT.testo_promemoria("US", st, quando("21:40"), quando("22:00"), FX, 0.20)
    assert t.startswith(NT.INTRADAY + " -> CHIUDI ORA") and "circa +3,6% sul capitale investito" in t and "E.DE" not in t
    st["segnali"]["A"].update(stato="in attesa", ingresso=None)            # ordine ancora aperto: niente risultato da mostrare
    t = NT.testo_promemoria("US", st, quando("21:40"), quando("22:00"), FX, 0.20)
    assert "- A " in t and "sul capitale investito" not in t, t
    st["segnali"]["A"]["stato"] = "chiuso"
    assert NT.promemoria_dovuti(st, quando("21:40"), aperti("21:40")) == []


def test_testo_del_quadro():
    """Il Quadro del mercato riga per riga, con i conti fatti a mano."""
    o = ora("2026-11-18 16:15")
    forte, vicino = caso("FORZA USA"), caso("FORZA USA", volume=1240.0)
    idee = SE.idee([forte])
    previsti = [dict(nome="S&P 500", atteso=0.0312, oggi=0.35, ora=-0.1, soglia=0.04, manda=True, aperta=None),
                dict(nome="Nasdaq 100", atteso=-0.0612, oggi=-0.2, ora=0.0, soglia=0.04, manda=True, aperta={"lato": "SHORT", "ora": "16:00"}),
                dict(nome="Oro", atteso=0.081, oggi=0.5, ora=0.2, soglia=0.07, manda=False, aperta=None)]
    t = NT.testo_quadro(o, {"US": 1, "EU": 1}, previsti, idee, [vicino], (24, 41.6667, -0.05), FX, "in pausa dal 18/11/2026 alle 09:20")
    assert t.split("\n") == [
        "⚡ [INTRADAY A LEVA - CHIUDERE IN GIORNATA] -> QUADRO DEL MERCATO", "Ore 16:15 · si può entrare in: Europa e USA",
        "Sono IDEE DA OSSERVARE, non segnali: quelli arrivano da soli, con scritto SEGNALE. Adesso sono fermi: in pausa dal 18/11/2026 alle 09:20",
        "INDICI USA E ORO, le prossime 3 ore:",
        "- S&P 500: LONG debole, nessun segnale. Atteso +0,03% in 3 ore (segnale da 0,04% in su) · dalle 9:00 +0,35%, ultima ora −0,10%",
        "- Nasdaq 100: SEGNALE SHORT aperto dalle 16:00. Atteso −0,06% in 3 ore (segnale da 0,04% in su) · dalle 9:00 −0,20%, ultima ora 0,00%",
        "- Oro: LONG, sopra la soglia, ma l'oro lo osservo soltanto: nelle prove è in pareggio. Atteso +0,08% in 3 ore (segnale da 0,07% in su) · dalle 9:00 +0,50%, ultima ora +0,20%",
        "AZIONI PIÙ FORTI ADESSO (idee LONG):",
        "1. TEST · Prova SpA: $106,00 (~€100,95), +6,53% da ieri, volume 2,0 volte la media · stop $100,50, a 5,2% da qui, chiudi entro le 21:40",
        "AZIONI PIÙ DEBOLI ADESSO (idee SHORT): nessuna con volumi sopra la media e dalla parte giusta del VWAP",
        "I PIÙ VICINI A UN SEGNALE:", "- TEST · Prova SpA: LONG, score " + NT.punti(vicino["score"]) + "/100, manca: volume relativo 1,24 (serve almeno 1,25)",
        "Attenzione: nelle prove le azioni scelte così, a ogni ora, hanno PERSO in media 0,179% a operazione, spread compreso e commissioni escluse (40.494 casi in 689 sedute, 40,6% in guadagno). "
        "Dal vivo, ultimi 60 giorni: 24 idee, 41,7% in guadagno, in media −0,05%. Se vuoi operare comunque: quota piccola, leva al massimo 2x, sempre lo stop",
        "Non è consulenza finanziaria personalizzata."], t
    piatto = dict(previsti[0], atteso=-0.0199)
    assert "- S&P 500: FLAT, nessuna direzione. Atteso −0,02%" in NT.testo_quadro(o, {"US": 1}, [piatto], {"LONG": [], "SHORT": []}, [], None)
    assert "SHORT, sopra la soglia. Atteso −0,04%" in NT._riga_previsione(dict(previsti[0], atteso=-0.04)) and "SHORT debole" in NT._riga_previsione(dict(previsti[0], atteso=-0.02))
    vuoto = NT.testo_quadro(o, {"EU": 1}, [], {"LONG": [], "SHORT": []}, [], None)
    assert "INDICI USA" not in vuoto and "VICINI" not in vuoto and "Dal vivo" not in vuoto and "Adesso sono fermi" not in vuoto
    # borse chiuse, ultima ora di seduta: quando si riparte
    chiuso = lambda s: NT.testo_quadro_chiuso(ora(s)).split("\n")[1]          # noqa: E731
    assert chiuso("2026-11-18 21:30").startswith("Ore 21:30: è l'ultima ora di seduta: adesso si chiude, non si apre. Si riparte giovedì 19/11 alle 09:15: riscrivimi /occasioni")
    assert chiuso("2026-11-18 03:00").startswith("Ore 03:00: le borse sono chiuse. Si riparte mercoledì 18/11 alle 09:15")
    assert "Si riparte lunedì 23/11 alle 09:15" in chiuso("2026-11-20 22:10")
    assert chiuso("2026-12-24 18:00").startswith("Ore 18:00: su Scalable oggi non si opera (vigilia di Natale). Si riparte lunedì 28/12 alle 09:15")
    assert chiuso("2026-12-26 18:00").startswith("Ore 18:00: le borse sono chiuse. Si riparte lunedì 28/12")


def test_idee():
    """Le idee del Quadro: volume, VWAP, movimento, conti; prima quelle con più volume e l'indice a favore; al massimo tre per lato."""
    base = caso("FORZA USA")
    v = lambda t, side=1, rvol=20, indice=10, mov=1.0, **k: dict(base, ticker=t, side=side, lato="LONG" if side > 0 else "SHORT", mancano=[], gravi=0,          # noqa: E731
                                                                 punti=dict(base["punti"], rvol=rvol, indice=indice), misure=dict(base["misure"], movimento=mov, rvol=2.0, atr_pct=4.0), **k)
    trovate = SE.idee([v("A", rvol=10), v("B"), v("C", mov=2.0), v("D", rvol=5), v("E", side=-1), v("^NDX")])
    assert [x["ticker"] for x in trovate["LONG"]] == ["C", "B", "A"] and [x["ticker"] for x in trovate["SHORT"]] == ["E"]
    assert trovate["LONG"][0]["idea"] == {"stop_pct": 4.0, "stop": 106 * 0.96} and trovate["SHORT"][0]["idea"]["stop"] == 106 * 1.04
    assert [x["ticker"] for x in SE.idee([v("Q", rvol=12, indice=0), v("P", rvol=10, indice=5)])["LONG"]] == ["P", "Q"]          # conta anche l'indice a favore
    # i più vicini a un segnale: solo se la fascia oraria della loro regola non è finita e se manca una condizione sola
    m = lambda t, minuti, **k: dict(base, ticker=t, misure=dict(base["misure"], minuti=minuti), veto=[], blocchi=[], **k)          # noqa: E731
    fine, stato, log = SE.REGOLE["FORZA USA"]["minuti"][1], NT.stato_vuoto(GIORNO), []
    SE._manda_quadro(None, stato, CE.memoria(), [m("DENTRO", fine - 1), m("TARDI", fine), m("GRAVE", 1, gravi=1, mancano=[]), m("QUASI", 1, gravi=1, mancano=["x"])],
                     "13:30", pesi(), ora("2026-11-26 13:30"), FX, log.append)
    vicini = [r[2:].partition(" ")[0] for r in messaggi(log)[0].partition("I PIÙ VICINI A UN SEGNALE:")[2].split("\n") if r.startswith("- ")]
    assert sorted(vicini) == ["DENTRO", "QUASI"], vicini
    fuori = [dict(v("V"), vwap=None), dict(v("F"), side=0), dict(v("G"), gravi=1), dict(v("H"), conti=dict(base["conti"], flat=True)),
             dict(v("I"), misure=dict(v("I")["misure"], rvol=1.24)), v("L", mov=0.24), dict(v("M"), misure=dict(v("M")["misure"], atr_pct=None))]
    assert SE.idee(fuori) == {"LONG": [], "SHORT": []}
    assert [x["ticker"] for x in SE.idee([dict(v("N"), gravi=1, mancano=["non ha rotto il massimo"])])["LONG"]] == ["N"]          # manca solo la condizione di una regola
    assert [x["ticker"] for x in SE.idee([dict(v("I"), misure=dict(v("I")["misure"], rvol=1.25)), v("L", mov=0.25)])["LONG"]] == ["I", "L"]          # ai limiti sì


# ---------------------------------------------------------------- messaggi

def posizione(**k):
    """Una posizione di lungo termine come la salva il motore."""
    return dict({"ticker": "AZIONE", "tipo": "tendenza", "nome": "Azione Inc.", "isin": "US0000000001", "paese": "Stati Uniti", "mercato": "US", "borsa": "NYSE",
                 "valuta": "USD", "scala": 1, "settore": "Technology", "costo_pct": 0.20, "balzo": None, "uscita": None,
                 "data_ingresso": "2026-11-02", "ora_ingresso": "18:30", "prezzo_ingresso": 100.0, "prezzo_ingresso_eur": 95.2381,
                 "cambio_ingresso": 1.05, "limite": 101.0, "stop": 92.0, "stop_eur": 87.619, "target": 115.0, "target_eur": 109.5238,
                 "massimo": 100.0, "massimo_il": "2026-11-02", "quota_pct": 15, "importo_eur": 1500.0, "sma50": 92.0, "sma200": 80.0,
                 "rsi": 60.0, "forza": 12.0, "conti": {"ricavi": 10.0, "utili": 20.0, "utile": 1e9, "periodo": "2026-09-30", "tipo": "trimestre"},
                 "target_analisti": 125.0, "analisti": {"target": 125.0, "numero": 30, "fonte": "Yahoo"}, "chiusura_rif": 99.0,
                 "data_rif": "2026-10-30"}, **k)


def posizione_balzo(**k):
    """Un balzo comprato a Tokyo il giorno dopo: niente stop né target."""
    return posizione(**{**dict(ticker="9999.T", tipo="balzo", nome="Balzo KK", isin="JP0000000009", paese="Giappone", mercato="Giappone", borsa="Tokyo", valuta="JPY",
                               settore="Industrials", costo_pct=0.60, prezzo_ingresso=3600.0, prezzo_ingresso_eur=20.0, cambio_ingresso=180.0, limite=3636.0, stop=None,
                               stop_eur=None, target=None, target_eur=None, massimo=3600.0, conti=None, analisti=None, target_analisti=None, uscita="2026-12-01",
                               balzo={"giorno": "2026-10-30", "pct": 14.26, "sigma": 7.24, "volume": 6.1}), **k})


ZONE = {k: {"nome": n, "compra": s >= 0, "scarto_pct": s, "margine_pct": 0, "dal": "2026-11-10"} for k, n, s in (
    ("^GSPC", "S&P 500", -0.91), ("^STOXX50E", "Euro Stoxx 50", 0.51), ("^FTSE", "FTSE 100", 2.1), ("^HSI", "Hang Seng", -9.9))}


def test_etichetta_in_ogni_messaggio():
    """La prima riga dice sempre a quale operatività appartiene il messaggio; un testo senza etichetta non parte."""
    o, W, st = ora("2026-11-18 18:30"), pesi(), NT.stato_vuoto(GIORNO)
    NT.registra_invio(st, avviso("A"), "")
    s = dict(st["segnali"]["A"], ingresso=106.0)
    venduta = posizione(ultimo_prezzo=110.0, rend_pct=9.8, rend_eur_pct=9.0, risultato_eur=135.0)
    intraday = [NT.testo_segnale(caso(r), "", FX, W) for r in SE.REGOLE] + [
        NT.testo_quadro(o, {"US": 1}, [], {"LONG": [], "SHORT": []}, [caso("FORZA USA", volume=1240.0)], None, FX), NT.testo_quadro_chiuso(o),
        NT.testo_promemoria("US", st, o, o, FX), NT.testo_sospensione(["A alle 16:00"], o),
        *(NT.testo_crolli(o, x, [scheda("MSTR", 8, mossa(y), x)], o, FX) for x, y in (("LONG", -8.0), ("SHORT", 8.0)))] + [
        NT.testo_aggiornamento("A", s, e, o, 105.0, -1.0, 105.5, FX, 0.2) for e in ("STOP TOCCATO", "TARGET RAGGIUNTO", "ANNULLATO", "SCADUTO")]
    conto = PP.riassunto(PP.carica(GIORNO), [venduta], GIORNO)
    lunghi = [NT.testo_compra(posizione(), o, FX, IE.PROVA), NT.testo_vendi(venduta, "TAKE PROFIT", "target raggiunto", o, FX),
              NT.testo_riepilogo([venduta], [posizione()], conto, o, FX, GIORNO, 5, ZONE), NT.testo_pausa(ZONE, o, IE.PROVA),
              NT.testo_compra(posizione_balzo(), o, FX, IE.PROVA), NT.testo_stato([venduta], conto, st, CE.MEMORIA_VUOTA, o, FX, 5, ZONE)]
    servizio = [DT.report(GIORNO, [], W, [], [], conto), CE.testo_conferma(o, [], "prova", "auto")]
    assert all(t.split("\n")[0].startswith("⚡ [INTRADAY A LEVA - CHIUDERE IN GIORNATA]") for t in intraday)
    assert all(t.split("\n")[0].startswith("🏛️ [INVESTIMENTO LUNGO TERMINE - SENZA LEVA (1x)]") for t in lunghi)
    assert [t.split("\n")[0].split("-> ")[1] for t in intraday[:3]] == ["LEVA LONG", "LEVA SHORT", "LEVA SHORT"]
    assert [t.split("\n")[0].split("-> ")[1] for t in lunghi] == [
        "ACQUISTO AZIONE", "VENDI ORA", "RIEPILOGO SETTIMANALE", "ACQUISTI IN TENDENZA IN PAUSA", "ACQUISTO AZIONE", "STATO DEL PORTAFOGLIO"]
    assert all(t.split("\n")[0].startswith("⚙️ [SERVIZIO DEL BOT - NESSUNA OPERAZIONE DA FARE]") for t in servizio)
    assert all("CHIUDI IN GIORNATA" in t for t in intraday[:3]) and all(NT.AVVERTENZA in t for t in intraday + lunghi + servizio[:1])
    assert "\nCOMPRA (TENDENZA): AZIONE" in lunghi[0] and "\nCOMPRA (BALZO): 9999.T" in lunghi[4] and all("VIETATI certificati ed ETP a leva" in lunghi[i] for i in (0, 4))
    assert all(len(t) < NT.LIMITE for t in lunghi)
    assert all("Ordine Limite" in t for t in intraday[:3] + lunghi[:2]) and all("$" in t and "€" in t for t in intraday[:2] + lunghi[:3])
    for t in ("ciao", "", None, "SEGNALE FORTE"):
        try:
            NT.invia(t, log=SILENZIO)
        except ValueError:
            continue
        raise AssertionError("un messaggio senza etichetta è partito")
    lungo = NT.parti(f"{NT.LUNGO} -> PROVA\n" + "\n".join(["riga " * 30] * 100))        # i messaggi lunghi ripetono l'etichetta
    assert len(lungo) > 3 and all(p.startswith(NT.LUNGO) and len(p) <= 4096 for p in lungo)
    sorgenti = "".join(open(os.path.join(HERE, f), encoding="utf-8").read() for f in ("signal_engine.py", "investment_engine.py", "daily_trainer.py"))
    assert "api.telegram.org" not in sorgenti                             # si scrive su Telegram solo passando da NT.invia


def test_testo_segnale():
    v = caso("FORZA USA")
    t = NT.testo_segnale(v, "nuovo titolo", {"valore": 1.05, "ts": int(v["ora"].timestamp()), "fonte": "Yahoo"}, pesi())
    for pezzo in (f"SEGNALE FORTE · score {NT.punti(v['score'])}/100 · leva massima 2x", "Ingresso sottostante: $106,00 (~€100,95) | Stop-Loss: $100,50 (~€95,71) | Target: $",
                  "ENTRA ORA, non sopra $106,55 (~€101,48): valido fino alle 17:40", "chiudi a mano entro le 21:40", "Dimensione: 15% del conto",
                  "regola FORZA USA", "608 casi in 689 sedute: in guadagno il 51,5%", "può perdere", "sempre con un Ordine Limite", "Leverage Shares, WisdomTree",
                  "certificato Turbo/Factor LONG", "al cambio EUR/USD 1,0500 (Yahoo, 18/11 17:30)", "5m al rialzo, 15m al rialzo, 1h al rialzo"):
        assert pezzo in t, (pezzo, t)
    t = NT.testo_segnale(caso("CROLLO EUROPA"), "", None, pesi())
    assert "Ingresso sottostante: €95,00 | Stop-Loss: €96,50" in t and "$" not in t and "~€" not in t and "entro le 17:15" in t
    assert "non sotto €94,70" in t and "in ritardo di 15 minuti: controlla quello vero su Scalable" in t
    assert NT.importo(140.5, "USD", {"valore": 1.05}) == "$140,50 (~€133,81)" and NT.importo(5912.4, "USD", FX, True) == "5.912,40 punti"
    assert NT.importo(31.67, "USD", {"valore": 0}) == "$31,67" and NT.importo_fascia(31.1, 31.3, "USD", FX) == "$31,10–31,30 (~€29,62–29,81)"
    assert [NT.punti(x) for x in (64.9, 79.99, 80.0, 65)] == ["64", "79", "80", "65"] and NT.punti(64.99, 1) == "64,9"
    assert NT.num(12345.678) == "12.345,68" and NT.pct(-0.004) == "0,00%" and NT.euro(-212.4) == "−€212" and NT.euro(0.3) == "€0"


PROVA = {"dal": "2006-01-03", "rendimento_annuo_pct": 12.5, "indice_annuo_pct": 9.4, "perdita_massima_pct": -34.2, "senza_filtro_perdita_pct": -65.8,
         "anni": [[2023, 1.0, 2.0], [2024, 5.0, 6.0], [2025, 10.0, 16.0], [2026, -6.0, 7.0]],
         "tendenza": {"acquisti": 1000, "in_guadagno_pct": 50.5, "netto_medio_pct": 1.5, "sedute_medie": 16.2, "peggiore_pct": -40.0},
         "balzo": {"acquisti": 500, "in_guadagno_pct": 57.0, "netto_medio_pct": 2.1, "sedute_medie": 20.0, "peggiore_pct": -44.0}}
CONTO = {"saldo": 10234.5, "rend_pct": 2.34, "iniziale": 10000, "dal": "2026-11-02", "liquidita": 5000.0, "investito": 5234.5, "perdita_massima_pct": -3.21,
         "sp500_eur_pct": 1.5, "settimana_eur": 12.3, "da_ieri_eur": -4.56, "motori": {
             "intraday": {"chiuse": 20, "in_guadagno": 11, "netto_eur": 150.4}, "ogni ora": {"chiuse": 0, "in_guadagno": 0, "netto_eur": 0},
             "lungo termine": {"chiuse": 2, "in_guadagno": 1, "netto_eur": -15.9}}}


def test_testo_completo_di_un_segnale():
    """Tutto il messaggio, riga per riga, con i conti fatti a mano: stop a 1 ATR (5,50 $), target netto a 1,15 volte la perdita netta."""
    v = caso("FORZA USA", macro={"vix": 18.0, "tnx_pct": 1.6})
    fx = {"valore": 1.05, "ts": int(v["ora"].timestamp())}
    W = pesi()
    W["dimensionamento"]["conto_esempio_eur"] = 20000
    assert NT.testo_segnale(v, "cambio di direzione (SHORT → LONG)", fx, W).split("\n") == [
        "⚡ [INTRADAY A LEVA - CHIUDERE IN GIORNATA] -> LEVA LONG",
        "SEGNALE FORTE · score 84/100 · leva massima 2x · cambio di direzione (SHORT → LONG)",
        "TEST · Prova SpA (Borsa di prova, USD) · ore 17:30",
        "Ingresso sottostante: $106,00 (~€100,95) | Stop-Loss: $100,50 (~€95,71) | Target: $112,78 (~€107,41)",
        "ENTRA ORA, non sopra $106,55 (~€101,48): valido fino alle 17:40, poi lascia perdere",
        "CHIUDI IN GIORNATA: se non scattano prima lo stop o il target, chiudi a mano entro le 21:40",
        "Dimensione: 15% del conto. Con leva 2x, spread compreso: allo stop −10,8% del capitale investito, al target +12,4% (su un conto di "
        "€20.000: −€323 e +€372, meno €1,98 di commissioni)",
        "Perché: regola FORZA USA · volume relativo 2,00 · movimento dall'apertura 1,09 ATR · ATR giornaliero 5,2% · indice dall'apertura +0,50%",
        f"Prova storica della regola: {NT.prova_storica(v['prova'])}",
        "Conferme: 5m al rialzo, 15m al rialzo, 1h al rialzo · ^GSPC (S&P 500) +0,50% dall'apertura, +0,60% da ieri: allineato · SMH "
        "(semiconduttori) +0,80% dall'apertura, +1,00% da ieri: allineato",
        "Macro: VIX 18,00, rendimento del Treasury a 10 anni +1,60% oggi (10 punti in meno ai titoli tecnologici e di crescita)",
        "Conti trimestrali: data non disponibile, controllala",
        "Prezzo del sottostante $106,00 (~€100,95) delle 17:30 (Yahoo)",
        "Su Scalable: ETP a leva (Leverage Shares, WisdomTree) o certificato Turbo/Factor LONG su Prova SpA, leva prudenziale fino a 2x, sempre con un "
        "Ordine Limite",
        "I livelli scattano sul prezzo del titolo sottostante in dollari; gli euro sono indicativi, al cambio EUR/USD 1,0500 (Yahoo, 18/11 17:30).",
        "Non è consulenza finanziaria personalizzata."]
    # SHORT senza cambio e senza pesi: il conto dell'esempio torna a €10.000, niente riga sui dati macro che mancano
    t = NT.testo_segnale(dict(caso("RIMBALZO FALLITO USA"), orizzonti={"5m": -1, "15m": 0, "1h": 1}), "nuovo titolo", None).split("\n")
    assert t[1] == "SEGNALE FORTE · score 82/100 · leva massima 5x" and t[3] == "Ingresso sottostante: $100,20 | Stop-Loss: $101,20 | Target: $98,02"
    assert not any("commissioni" in x for x in t)
    W["parametri"]["commissione_eur"] = 0                                   # con PRIME+ gli ordini da 250 euro in su non pagano
    assert "commissioni" not in NT.testo_segnale(v, "", fx, W) and NT.commissioni(W) == NT.commissioni(None) == NT.commissioni({}) == 0 and NT.commissioni(pesi()) == 1.98
    assert t[4] == "ENTRA ORA, non sotto $100,00: valido fino alle 16:40, poi lascia perdere"
    assert t[6].endswith("allo stop −6,0% del capitale investito, al target +9,9% (su un conto di €10.000: −€90 e +€148)")
    assert t[7] == ("Perché: regola RIMBALZO FALLITO USA · volume relativo 2,00 · movimento dall'apertura 0,40 ATR · gap di apertura +0,50 ATR · "
                    "RSI 14 di ieri 25")
    assert t[9].startswith("Conferme: 5m al ribasso, 15m piatto, 1h al rialzo · ") and t[10].startswith("Conti trimestrali") and len(t) == 15
    assert t[13].endswith("controvalore in euro non disponibile (cambio EUR/USD non scaricato).")
    for macro, riga in (({"vix": 18.0}, "Macro: VIX 18,00, rendimento del Treasury a 10 anni n/d oggi"),
                        ({"tnx_pct": -0.5}, "Macro: VIX n/d, rendimento del Treasury a 10 anni −0,50% oggi"), ({}, None)):
        t = NT.testo_segnale(caso("FORZA USA", macro=macro), "", FX, W)
        assert riga is None and "Macro:" not in t or riga and riga + "\n" in t, macro
    # gap estremo: un ordine limite tra VWAP ed EMA9, non subito
    t = NT.testo_segnale(caso("FORZA USA", prec=100 - 1.51 * 5.5), "", FX, W).split("\n")[4]
    assert t == ("ATTENDI PREZZO TARGET: ordine limite di acquisto a $104,02 (~€99,07), tra VWAP ed EMA9 ($103,04–105,00 (~€98,13–100,00)), "
                 "valido fino alle 18:00. Gap di apertura estremo (+1,5 ATR): vietato entrare subito"), t


def test_testi_completi_del_lungo_termine():
    """ACQUISTO, VENDI ORA, investimenti attivi, conto di prova, stato e riepilogo: ogni cifra calcolata a mano."""
    o = ora("2026-11-18 18:30")
    assert NT.testo_compra(posizione(), o, FX, PROVA, 20000).split("\n") == [
        "🏛️ [INVESTIMENTO LUNGO TERMINE - SENZA LEVA (1x)] -> ACQUISTO AZIONE",
        "COMPRA (TENDENZA): AZIONE · Azione Inc. (NYSE, Stati Uniti, USD) · Technology · 18/11/2026 ore 18:30",
        "Prezzo di Acquisto: $100,00 (~€95,24), con un Ordine Limite non oltre $101,00 (~€96,19)",
        "Su Scalable cercala con l'ISIN US0000000001. Se non c'è, o se tra prezzo di acquisto e di vendita passa più dello 0,60%, salta questo acquisto",
        "Stop-Loss strutturale: $92,00 (~€87,62) (−8,0%), la SMA 50 di oggi",
        "Target stimato a 1-3 mesi: $115,00 (~€109,52) (+15,0%)",
        "Quota: 15% del conto. Su un conto di €20.000 sono €3.000: circa −€240 allo stop e +€450 al target",
        "Compra direttamente il titolo su Scalable: VIETATI certificati ed ETP a leva",
        "Perché: prezzo sopra la SMA 50 ($92,00) e la SMA 200 ($80,00), +12,0 punti sull'S&P 500 in 3 mesi, RSI 14 a 60,0; ricavi +10,0% e utili +20,0% "
        "sull'anno prima (trimestre chiuso il 30/09/2026); target medio di 30 analisti $125,00 (+25,0%, Yahoo)",
        "Quando vendere: il bot la controlla ogni ora, dalle 9:45 alle 21:45, e ti scrive VENDI ORA. Fino ad allora si tiene",
        "Prova storica dal 2006 con i titoli che oggi sono grandi (quindi ottimista): 1.000 acquisti di questo tipo, in guadagno il 50,5%, in media "
        "+1,50% netto in 16 sedute, il peggiore −40,0%. Può perdere",
        "Tutto il portafoglio, in euro: +12,5% l'anno contro +9,4% dell'S&P 500, con una perdita massima del −34,2%. Ultimi anni, bot contro S&P 500: "
        "2024 +5,0% contro +6,0%, 2025 +10,0% contro +16,0%, 2026 −6,0% contro +7,0%",
        "Costi già contati: 0,20% tra acquisto e vendita (spread stimato e tassa sull'acquisto, dove c'è)",
        "I livelli scattano sul prezzo del titolo sottostante in dollari; gli euro sono indicativi, al cambio EUR/USD 1,0500 (Yahoo, 18/11 12:00).",
        "Non è consulenza finanziaria personalizzata."]
    yen = dict(FX, altri={"JPY": {"valore": 180.0, "ts": FX["ts"]}})
    assert NT.testo_compra(posizione_balzo(), o, yen, PROVA).split("\n")[1:10] == [
        "COMPRA (BALZO): 9999.T · Balzo KK (Tokyo, Giappone, JPY) · Industrials · 18/11/2026 ore 18:30",
        "Prezzo di Acquisto: 3.600,00 JPY (~€20,00), con un Ordine Limite non oltre 3.636,00 JPY (~€20,20)",
        "Su Scalable cercala con l'ISIN JP0000000009. Se non c'è, o se tra prezzo di acquisto e di vendita passa più dello 0,60%, salta questo acquisto",
        "Nessuno stop-loss e nessun target: si vende dopo 20 sedute, intorno al 01/12/2026. Nella prova storica uno stop stretto ha peggiorato il "
        "risultato: metti solo soldi che puoi lasciare fermi un mese",
        "Quota: 15% del conto. Su un conto di €10.000 sono €1.500: nel caso peggiore della prova storica circa −€660",
        "Compra direttamente il titolo su Scalable: VIETATI certificati ed ETP a leva",
        "Perché: +14,3% nella seduta del 30/10/2026, 7,2 volte la sua oscillazione tipica, con 6,1 volte i volumi normali. Dopo un balzo così, in media un "
        "titolo continua a salire un po' più degli altri per qualche settimana",
        "Prima di comprare guarda la notizia: se è un'offerta di acquisto (OPA) il prezzo è già fermo vicino all'offerta, salta",
        "Quando vendere: il bot la controlla ogni ora, dalle 9:45 alle 21:45, e ti scrive VENDI ORA. Fino ad allora si tiene"]
    t = NT.testo_compra(posizione_balzo(isin="", uscita=None), o, yen, PROVA)
    assert "Su Scalable cercala per nome. Se" in t and "si vende dopo 20 sedute. Nella" in t and "500 acquisti di questo tipo, in guadagno il 57,0%" in t
    assert "al cambio EUR/JPY 180,0000 (Yahoo, 18/11 12:00)." in t and "Costi già contati: 0,60%" in t
    assert "3.600,00 JPY, con" in NT.testo_compra(posizione_balzo(), o, FX, PROVA) and "in JPY; controvalore in euro non disponibile (cambio EUR/JPY non scaricato)." in NT.nota_livelli("JPY", FX)
    e = NT.testo_compra(posizione(ticker="E.DE", mercato="EU", valuta="EUR", borsa="XETRA", paese="Germania", analisti={"target": 110.0, "numero": None, "fonte": "Yahoo"}),
                        o, FX, PROVA)
    assert "Prezzo di Acquisto: €100,00, con un Ordine Limite non oltre €101,00\n" in e and "\nLivelli sul prezzo dell'azione in euro.\n" in e
    assert "target medio degli analisti €110,00 (+10,0%, Yahoo)" in e and "(XETRA, Germania, EUR)" in e
    # vendita: in euro con il cambio dell'acquisto; senza cambio, nella valuta del titolo
    v = posizione(ultimo_prezzo=110.0, massimo=112.0, rend_pct=9.8, rend_eur_pct=9.0, risultato_eur=135.0)
    assert NT.testo_vendi(v, "TAKE PROFIT", "target raggiunto", o, FX).split("\n") == [
        "🏛️ [INVESTIMENTO LUNGO TERMINE - SENZA LEVA (1x)] -> VENDI ORA",
        "VENDI: AZIONE · Azione Inc. (NYSE, Stati Uniti, USD) · 18/11/2026 ore 18:30", "TAKE PROFIT: target raggiunto",
        "Prezzo adesso: $110,00 (~€104,76) · comprata il 02/11/2026 a $100,00 (~€95,24) · massimo raggiunto $112,00",
        "Risultato: +9,00% in euro, cambio e costi compresi: nel conto di prova +€135 su €1.500 investiti",
        "Vendi tutta la posizione su Scalable con un Ordine Limite vicino al prezzo di adesso. Il titolo esce dagli investimenti attivi",
        "Non è consulenza finanziaria personalizzata."]
    assert "nel conto di prova +€133 su €1.500 investiti, tolte anche le commissioni\n" in NT.testo_vendi(dict(v, risultato_eur=133.02, commissioni_eur=1.98), "TAKE PROFIT", "x", o, FX)
    assert "tassa sull'acquisto, dove c'è). Da aggiungere €1,98 di commissioni per i due ordini\n" in NT.testo_compra(posizione(commissioni_eur=1.98), o, FX, PROVA)
    t = NT.testo_vendi(dict(v, valuta="EUR", rend_eur_pct=None), "TRAILING STOP", "x", o, FX)
    assert "comprata il 02/11/2026 a €100,00 · massimo" in t and "Risultato: +9,80% in EUR, costi compresi (cambio non disponibile)" in t
    assert "a $100,00 · massimo" in NT.testo_vendi(dict(v, prezzo_ingresso_eur=None), "TRAILING STOP", "x", o, FX)
    # un investimento attivo: il livello di vendita è il più alto tra stop iniziale, SMA 50 e stop dinamico; un balzo ha solo la data
    riga = lambda **k: NT._riga_attivo(1, dict(v, **k), FX)          # noqa: E731
    assert riga() == ("1. AZIONE · Azione Inc.: +9,00% in euro (+€135). Comprata il 02/11/2026 a $100,00, ora $110,00 (~€104,76). Si vende se chiude sotto $92,00 "
                      "(SMA 50 o stop iniziale) o al target $115,00")
    assert "sotto $107,52 (stop dinamico)" in riga(stop_dinamico=107.52) and "sotto $95,00 (SMA 50 o stop iniziale)" in riga(sma50=95.0, stop_dinamico=94.0)
    assert riga(ultimo_prezzo=None) == "1. AZIONE · Azione Inc.: comprata il 02/11/2026 a $100,00, prezzo di adesso non disponibile"
    b = posizione_balzo(ultimo_prezzo=3780.0, rend_eur_pct=4.4, risultato_eur=66.0)
    assert NT._riga_attivo(2, b, yen) == ("2. 9999.T · Balzo KK: +4,40% in euro (+€66). Comprata il 02/11/2026 a 3.600,00 JPY, ora 3.780,00 JPY (~€21,00). Balzo: si vende dopo 20 "
                                          "sedute, intorno al 01/12/2026")
    # il conto di prova
    assert NT._righe_conto(CONTO, "Ultima settimana +€12") == [
        "Conto di prova: €10.234,50, +2,34% dai €10.000 virtuali del 02/11/2026",
        "Ultima settimana +€12 · liquidità €5.000, investiti €5.234 · perdita massima dal punto più alto −3,2% · S&P 500 in euro nello stesso periodo +1,50%",
        "- Azioni intraday a leva: 20 operazioni, 11 in guadagno, +€150",
        "- Indici a ogni ora, a leva: nessuna operazione chiusa",
        "- Investimenti venduti: 2 operazioni, 1 in guadagno, −€16 · CAMPIONE INSUFFICIENTE (N < 20)"]
    assert NT._righe_conto(dict(CONTO, sp500_eur_pct=None), "x")[1].endswith("punto più alto −3,2%")
    assert [NT.quanti(n, "caso chiuso", "casi chiusi") for n in (0, 1, 2)] == ["0 casi chiusi", "1 caso chiuso", "2 casi chiusi"]
    # dove si compra e dove no
    assert NT._righe_zone(ZONE) == [
        "DOVE COMPRA IN TENDENZA (indice sopra la sua media a 200 sedute): FTSE 100 +2,10%, Euro Stoxx 50 +0,51%",
        "DOVE È FERMO (indice sotto): S&P 500 −0,91% dal 10/11, Hang Seng −9,90% dal 10/11", "I balzi si comprano in tutte le zone"]
    giu = {k: dict(z, compra=False, margine_pct=3) for k, z in ZONE.items()}
    assert NT._righe_zone(giu)[0] == "DOVE COMPRA IN TENDENZA (indice sopra la sua media a 200 sedute più il 3% chiesto dall'allenamento): in nessuna zona, per ora"
    assert len(NT._righe_zone({"^FTSE": ZONE["^FTSE"]})) == 2 and NT._righe_zone({}) == NT._righe_zone(None) == []
    t = NT.testo_pausa(giu, o, PROVA)
    assert "18/11/2026 ore 18:30: tutti gli indici sono sotto la loro media a 200 sedute" in t and "sarebbe stata −65,8% invece di −34,2%" in t and "FTSE 100 +2,10% dal 10/11" in t
    # /stato: quanti segnali di oggi sono ancora aperti, zone e titoli in attesa
    st = {"segnali": {"A": {"stato": "attivo"}, "B": {"stato": "in attesa"}, "C": {"stato": "chiuso"}}}
    t = NT.testo_stato([v], CONTO, st, CE.MEMORIA_VUOTA, o, FX, 5)
    assert "attivi, oggi 1 inviato e 1 ancora aperto. Entrano" in NT.testo_stato([], CONTO, {"segnali": {"A": {"stato": "attivo"}}}, CE.MEMORIA_VUOTA, o, None, 5)
    assert "Da ieri sera −€4,56 · liquidità" in t and "attivi, oggi 3 inviati e 2 ancora aperti" in t and "INVESTIMENTI ATTIVI: 1 su 5, rendimenti con cambio e costi compresi" in t
    assert "DOVE" not in t and "IN ATTESA" not in t and "INVESTIMENTI ATTIVI: 0 su 5\n" in NT.testo_stato([], CONTO, st, CE.MEMORIA_VUOTA, o, None, 5)
    attesa = [{"ticker": "NVDA", "nome": "NVIDIA", "paese": "Stati Uniti", "tipo": "balzo", "dalle": "2026-11-19T16:45"}, {"ticker": "X.L", "nome": "X", "paese": "Regno Unito", "tipo": "tendenza", "dalle": None}]
    t = NT.testo_stato([], CONTO, st, CE.MEMORIA_VUOTA, o, {"altri": {}}, 5, ZONE, attesa)
    assert "\nSCELTI, IN ATTESA CHE APRA LA LORO BORSA (non comprare prima del messaggio COMPRA): NVDA · NVIDIA (Stati Uniti) dalle 16:45 del 19/11; X.L · X (Regno Unito)\nDOVE COMPRA" in t
    assert "Euro al cambio" not in t
    ore_ = {"aperte": {"INDICI USA": {"inviato": True, "nome": "S&P 500", "lato": "LONG", "leva": 3, "ora": "14:00", "esci_ts": int(ora("2026-11-18 17:00").timestamp())},
                       "ORO": {"inviato": False}}, "chiuse": [{"inviato": True}, {"inviato": False}]}
    t = NT.testo_stato([v], CONTO, dict(st, ogni_ora=ore_), CE.MEMORIA_VUOTA, o, FX, 5)          # anche gli indici: uno aperto e uno chiuso
    assert "attivi, oggi 5 inviati e 3 ancora aperti. Entrano nel conto la sera, dopo la verifica\n- S&P 500: LEVA LONG 3x delle 14:00, si chiude alle 17:00\n" in t, t
    # il riepilogo della domenica: portafoglio pieno, nessun titolo, nuove opportunità, zone
    fine = lambda *a, **k: NT.testo_riepilogo(*a, CONTO, o, FX, dt.date(2026, 11, 23), 5, **k)          # noqa: E731
    assert "NUOVE OPPORTUNITÀ: nessuna, il portafoglio è pieno" in fine([v] * 5, []) and "NUOVE OPPORTUNITÀ: nessun titolo supera tutti i filtri" in fine([v] * 4, [])
    t = fine([], [posizione(), posizione_balzo()], zone=ZONE, senza=["Z.DE"])
    assert ("SOLO DA OSSERVARE: se le condizioni valgono ancora, il messaggio COMPRA parte lunedì 23/11, al primo controllo con la loro borsa aperta\n"
            "- AZIONE · Azione Inc. (Stati Uniti, Technology): $100,00 (~€95,24), target $115,00, stop $92,00; +12,0 punti sull'S&P 500 in 3 mesi") in t, t
    assert "\n- 9999.T · Balzo KK (Giappone, Industrials): 3.600,00 JPY; BALZO, +14,3% nella seduta del 30/10/2026, 7,2 volte la sua oscillazione tipica" in t
    assert "\nDOVE COMPRA IN TENDENZA" in t and "Esclusi perché il target degli analisti non è disponibile: Z.DE" in t and "Euro al cambio EUR/USD 1,0500" in t


def test_testi_di_chiusura():
    """Stop, target, setup annullato o scaduto e promemoria: un ordine non ancora eseguito si annulla, una posizione si chiude."""
    o, st = ora("2026-11-18 18:00"), NT.stato_vuoto(GIORNO)
    for t, m, val in (("USA1", "US", "USD"), ("USA2", "US", "USD"), ("EU.DE", "EU", "EUR"), ("VECCHIA", "US", "USD")):
        NT.registra_invio(st, dict(avviso(t, t), mercato=m, valuta=val, nome=f"Società {t}"), "")
    st["segnali"]["USA1"].update(stato="attivo", ingresso=100.0, ultimo=102.0, lato="SHORT")
    st["segnali"]["VECCHIA"].update(stato="chiuso", esito="STOP", ingresso=100.0, ultimo=90.0)
    s = st["segnali"]["USA2"]
    limite = NT.importo(s["limite"], "USD", FX)
    t = NT.testo_promemoria("US", st, o, ora("2026-11-18 22:00"), FX, 0.20).split("\n")
    assert t[1].startswith("PROMEMORIA delle 18:00: New York chiude alle 22:00. ") and t[2] == (
        f"- USA1 LEVA SHORT {st['segnali']['USA1']['leva']}x: ingresso $100,00 (~€95,24), ora $102,00 (~€97,14): circa −4,4% sul capitale investito, spread compreso")
    assert t[3] == f"- USA2 LEVA {s['lato']}: ingresso non ancora raggiunto, annulla l'ordine limite a {limite}" and len(t) == 5
    assert NT.testo_promemoria("EU", st, o, ora("2026-11-18 17:30"), FX).split("\n")[1].startswith("PROMEMORIA delle 18:00: le borse europee chiudono alle 17:30. ")
    x = dict(s, ingresso=106.0, cambio_ingresso=1.05)
    t = NT.testo_aggiornamento("USA2", x, "TARGET RAGGIUNTO", o, 112.0, 5.66, None, {"valore": 1.05, "ts": 1794999600}, 0.20).split("\n")
    assert t[1] == f"USA2 · Società USA2 · LEVA LONG ({s['classe']} delle {s['ora']})" and t[2] == "TARGET RAGGIUNTO alle 18:00 a $112,00 (~€106,67), ingresso a $106,00 (~€100,95)"
    assert t[3] == f"Risultato con leva {s['leva']}x: +5,66% sul sottostante, circa {NT.pct(5.46 * s['leva'], 1)} sul capitale investito, spread e cambio compresi"
    x.pop("nome")
    t = NT.testo_aggiornamento("USA2", x, "ANNULLATO", o, 99.0, None, 100.5, FX).split("\n")
    assert t[1].startswith("USA2 · USA2 · LEVA LONG") and t[2] == ("SETUP ANNULLATO: alle 18:00 una chiusura a 5 minuti a $99,00 (~€94,29) è passata dalla parte "
                                                                  "sbagliata del VWAP ($100,50 (~€95,71)) prima dell'ingresso. Annulla l'ordine limite e non entrare.")
    assert NT.testo_aggiornamento("USA2", x, "SCADUTO", o, None).split("\n")[2] == (
        "SETUP SCADUTO: alle 18:00 il prezzo di ingresso non era ancora arrivato. Annulla l'ordine limite e non entrare.")
    # a borsa chiusa i segnali ancora aperti di quel mercato diventano FINE SEDUTA; gli altri restano come sono
    NT.chiudi_fine_seduta(st, {"EU": None})
    assert {t: (s["stato"], s.get("esito")) for t, s in st["segnali"].items()} == {
        "USA1": ("chiuso", "FINE SEDUTA"), "USA2": ("chiuso", "FINE SEDUTA"), "EU.DE": ("in attesa", None), "VECCHIA": ("chiuso", "STOP")}


def test_cambio():
    fx = {"valore": 1.1716, "ts": int(ora("2026-12-18 16:45").timestamp()), "fonte": "Yahoo"}
    t0 = int(ora("2026-12-18 16:00").timestamp())
    A = {"t": np.arange(t0, t0 + 12 * 300, 300, dtype=np.int64), "c": np.round(1.17 + np.arange(12) * 0.001, 4)}
    assert MD.cambio_da_barre(A, t0 + 1800)["valore"] == 1.175 and MD.cambio_da_barre(A, t0) is None and MD.cambio_da_barre(None, t0) is None

    def yahoo(meta, chiusure=(1.17, 1.181, None)):
        res = {"meta": meta, "timestamp": [t0, t0 + 300, t0 + 600], "indicators": {"quote": [{"close": list(chiusure)}]}}
        return lambda *a, **k: json.dumps({"chart": {"result": [res]}}).encode()

    def guasto(*a, **k):
        raise RuntimeError("rete assente (prova)")
    for http, atteso in ((yahoo({"regularMarketPrice": 1.1716, "regularMarketTime": t0}), {"valore": 1.1716, "ts": t0, "fonte": "Yahoo"}),
                         (yahoo({}), {"valore": 1.181, "ts": t0 + 300, "fonte": "Yahoo"}), (yahoo({"regularMarketPrice": 0}, (None,) * 3), None), (guasto, None)):
        with Sostituisci(MD, http=http):
            assert MD.cambio_eurusd_vivo() == atteso
    st = NT.stato_vuoto(dt.date(2026, 12, 18))                            # riserva: l'ultimo salvato, al massimo di 4 giorni fa
    assert NT.cambio_del_momento(st, lambda o: dict(fx), ora("2026-12-18 16:50"), SILENZIO) == fx and st["cambio"] == fx
    assert NT.cambio_del_momento(st, guasto, ora("2026-12-21 16:00"), SILENZIO) == fx
    assert NT.cambio_del_momento(st, lambda o: {"valore": 0}, ora("2026-12-18 17:00"), SILENZIO) == fx
    assert NT.cambio_del_momento(st, lambda o: None, ora("2026-12-23 16:00"), SILENZIO) is None
    NT.salva_stato(st)
    assert NT.carica_stato(dt.date(2026, 12, 21))["cambio"] == fx         # giorno nuovo: resta solo il cambio
    azzera_memoria()
    o = ora("2026-12-18 16:50")
    assert NT.cambio_del_momento({}, lambda q: {"valore": 1.17}, o, SILENZIO) == {"valore": 1.17, "ts": int(o.timestamp()), "fonte": "Yahoo"}
    altra = NT.cambio_del_momento({}, lambda q: dict(fx, fonte="BCE"), o, SILENZIO)
    assert altra == dict(fx, fonte="BCE") and "1,1716 (BCE, 18/12 16:45)" in NT.nota_livelli("USD", altra)
    assert NT.riga_cambio(altra) == "Cambio EUR/USD: 1,1716 (BCE, 18/12 16:45). Esempio di prezzo negli avvisi: $140,50 (~€119,92)."
    assert "(Yahoo, 18/12 16:45)" in NT.riga_cambio({"valore": 1.17, "ts": fx["ts"]}) and "non disponibile adesso" in NT.riga_cambio(None)


# ---------------------------------------------------------------- allenamento: esito candela per candela

LONG = {"lato": "LONG", "limite": 106.5, "stop": 100.5, "target": 112.0, "timing": "ENTRA ORA"}


def segnale_alle(o, minuti=10, **k):
    T = int(ora(o).timestamp())
    return dict(LONG, ts=T, valido_fino=T + minuti * 60, **k)


def test_esito_candela_per_candela():
    """Ingresso solo se il prezzo è raggiunto in tempo; poi stop, target o chiusura. Rendimento, MAE e MFE dall'ingresso vero."""
    salita = lineare(100, 106, 24)
    fine = int(CE.seduta(GIORNO, "US")[1].timestamp())

    def esito(dopo, sig=None, **k):
        B = barre(100.0, salita + dopo)
        return SE.esito_operazione(B, dict(sig or segnale_alle("2026-11-18 17:30"), **k), fine + 300, True, fine)
    e = esito(lineare(106, 103, 10) + lineare(103, 114, 44))
    assert e["esito"] == "TARGET" and e["prezzo_ingresso"] == 106.0 and e["prezzo_uscita"] == 112.0
    assert abs(e["rend_pct"] - (112 / 106 - 1) * 100) < 1e-9 and abs(e["mae_pct"] - (1 - 102.999 / 106) * 100) < 1e-6
    assert abs(e["mfe_pct"] - e["rend_pct"]) < 1e-9 and e["dopo_stop"] is None
    e = esito(lineare(106, 108, 10) + lineare(108, 95, 44))
    assert e["esito"] == "STOP" and e["prezzo_uscita"] == 100.5 and abs(e["mfe_pct"] - (108.001 / 106 - 1) * 100) < 1e-6
    assert abs(e["mae_pct"] - (1 - 100.5 / 106) * 100) < 1e-9 and e["dopo_stop"] is False
    e = esito(lineare(106, 99, 10) + lineare(99, 115, 44))                # stop toccato e poi il target: resta uno stop
    assert e["esito"] == "STOP" and e["dopo_stop"] is True and e["rend_pct"] < 0
    e = esito([106.0] * 3 + [95.0] + [95.0] * 50)                         # crollo in una sola barra: si esce allo stop
    assert e["esito"] == "STOP" and e["prezzo_uscita"] == 100.5
    B = barre(100.0, salita + [106.0] * 3 + [95.0] * 51)
    k = int(np.flatnonzero(B["t"] == ora("2026-11-18 17:45").timestamp())[0])
    B["o"][k] = 96.0                                                      # barra che apre già oltre lo stop: vale l'apertura, peggiore
    assert SE.esito_operazione(B, segnale_alle("2026-11-18 17:30"), fine + 300, True, fine)["prezzo_uscita"] == 96.0
    B["h"][k + 1], B["l"][k + 1], B["l"][k], B["o"][k], B["c"][k] = 113.0, 99.0, 105.0, 106.0, 106.0
    e = SE.esito_operazione(B, segnale_alle("2026-11-18 17:30"), fine + 300, True, fine)
    assert e["esito"] == "STOP"                                           # stop e target nella stessa barra: per prudenza stop
    e = esito(lineare(106, 107, 54))
    assert e["esito"] == "CHIUSURA" and abs(e["prezzo_uscita"] - 107) < 1e-9 and e["ora_uscita"] == fine
    assert esito(lineare(106, 109, 54), limite=105.9)["esito"] == "NON ESEGUITO"        # il prezzo non torna mai al limite
    e = esito(lineare(106, 101, 54), timing="ATTENDI PREZZO TARGET", limite=99.0, valido_fino=fine)
    assert e["esito"] == "ANNULLATO" and e["rend_pct"] is None and e["prezzo_uscita"] < e["vwap"]
    # SHORT: tutto speculare
    B = barre(101.0, lineare(101, 100.2, 12) + lineare(100.2, 95, 66))
    corto = {"lato": "SHORT", "ts": int(ora("2026-11-18 16:30").timestamp()), "valido_fino": int(ora("2026-11-18 16:40").timestamp()),
             "limite": 100.0, "stop": 101.2, "target": 98.0, "timing": "ENTRA ORA"}
    e = SE.esito_operazione(B, corto, fine + 300, True, fine)
    assert e["esito"] == "TARGET" and abs(e["prezzo_ingresso"] - 100.2) < 1e-9 and abs(e["rend_pct"] - (1 - 98 / 100.2) * 100) < 1e-9


class FontePiatta:
    """Barre a 5 minuti e contesto fissi, notizie a scelta: la fonte dell'allenamento."""

    def __init__(self, B, ctx=None, notizie=()):
        self.B, self.ctx, self.titoli, self.chieste = B, ctx or {}, list(notizie), []

    def barre5(self, sym, o):
        return self.B, {}

    def contesto(self, simboli, o):
        return {s: self.ctx[s] for s in simboli if s in self.ctx}

    def notizie(self, sym, nome, o, ore):
        self.chieste.append((sym, ore))
        return {"fonte": "prova", "titoli": self.titoli}

    def cambio(self, o):
        return FX


def riga_inviata(regola="FORZA USA", **k):
    """La riga di registro di un segnale vero, come la scrive la scansione."""
    v = caso(regola)
    assert v["segnale"], (v["veto"], v["blocchi"])
    return dict({q: "" for q in SE.COLONNE}, **dict({q: str(x) for q, x in SE.riga_registro(v, True, "nuovo titolo", "dal vivo").items()}, **k))


def test_verifica_e_netto():
    """Il risultato si misura dal prezzo di ingresso, meno lo 0,20% di spread; accanto, la realtà dopo l'ingresso."""
    W, r = pesi(), riga_inviata()
    B = barre(100.0, lineare(100, 106, 24) + lineare(106, 104, 54), volume=2000.0)
    indice = barre(100.0, lineare(100, 100.5, 24) + lineare(100.5, 99.5, 54), ieri=100.0)
    vix = barre(16.0, [16.0] * 24 + lineare(16, 17.6, 54), ieri=16.0)
    F = FontePiatta(B, {"^GSPC": indice, "SMH": indice, "^VIX": vix})
    assert DT.verifica([r], ora("2026-11-18 21:00"), W, F, SILENZIO) == 0 and r["esito"] == ""      # seduta ancora aperta
    assert DT.verifica([r], ora("2026-11-18 22:30"), W, F, SILENZIO) == 1
    rend = (104 / 106 - 1) * 100
    assert r["esito"] == "CHIUSURA" and r["prezzo_ingresso"] == 106 and r["data_uscita"] == "2026-11-18" and r["ora_uscita"] == "22:00"
    assert r["rend_pct"] == round(rend, 3) and r["netto_pct"] == round(rend - 0.2, 3)
    stop = (1 - float(r["stop"]) / 106) * 100
    assert r["netto_r"] == round((rend - 0.2) / (stop + 0.2), 3) and r["netto_leva_pct"] == round((rend - 0.2) * 2, 3)
    assert r["netto_eur"] == round(10000 * 0.15 * (rend - 0.2) * 2 / 100 - 1.98, 2)                  # in euro si tolgono anche i due ordini da €0,99
    assert abs(r["indice_dopo"] - (99.5 / 100.5 - 1) * 100) < 1e-3 and r["settore_dopo"] == r["indice_dopo"]
    assert abs(r["vix_dopo"] - 10) < 1e-3 and r["tnx_dopo"] == "" and r["rvol_dopo"] == 2.0
    prove = [float(x) for x in r["prove_stop"].split()]
    assert len(prove) == 4 and all(abs(x - (rend - 0.2)) < 1e-3 for x in prove)                       # stop mai toccato: uguali
    assert DT.verifica([r], ora("2026-11-18 22:30"), W, F, SILENZIO) == 0                              # una volta sola
    vecchia = riga_inviata(data="2026-08-01")
    assert DT.verifica([vecchia], ora("2026-11-18 22:30"), W, F, SILENZIO) == 1 and vecchia["esito"] == "NON VERIFICABILE"
    for manca in ("limite", "stop", "target", "valido_fino", "lato"):                                # una riga rovinata non ferma le altre
        rotta, sana = riga_inviata(**{manca: ""}), riga_inviata()
        assert DT.verifica([rotta, sana], ora("2026-11-18 22:30"), W, F, SILENZIO) == 2, manca
        assert rotta["esito"] == "NON VERIFICABILE" and sana["esito"] == "CHIUSURA", manca
    # stop toccato, poi il prezzo risale: con lo stop più largo di 1,2 volte l'operazione si salva
    r = riga_inviata()
    giu = (1 - 0.055 * 1.05 * 100 / 106) * 106
    B = barre(100.0, lineare(100, 106, 24) + lineare(106, giu, 20) + lineare(giu, 109, 34))
    DT.verifica([r], ora("2026-11-18 22:30"), W, FontePiatta(B), SILENZIO)
    prove = [float(x) for x in r["prove_stop"].split()]
    assert r["esito"] == "STOP" and prove[0] == r["netto_pct"] < 0 < prove[1] == prove[2] == prove[3], (r["esito"], prove)


def test_esito_nei_casi_limite():
    """Prezzi che toccano esattamente i livelli, orari di uscita, dopo lo stop, seduta ancora in corso, asta di chiusura."""
    fine, salita = int(CE.seduta(GIORNO, "US")[1].timestamp()), lineare(100, 106, 24)
    ts = lambda o: int(ora(f"2026-11-18 {o}").timestamp())          # noqa: E731

    def tocca(sig, *candele, **k):
        """Dopo il segnale delle 17:30: le candele date (apertura, massimo, minimo, chiusura) dalle 17:30, poi 106 fino a sera."""
        B = barre(100.0, salita + [106.0] * 54)
        for i, z in enumerate(candele):
            for q, p in zip("ohlc", z):
                B[q][-54 + i] = p
        return SE.esito_operazione(B, sig, **dict(dict(fine_ts=fine + 300, fino_a_chiusura=True, chiusura_ts=fine), **k))
    lungo = segnale_alle("2026-11-18 17:30")
    corto = dict(lungo, lato="SHORT", limite=105.5, stop=112.0, target=100.0)
    entra = (106, 106.2, 105.8, 106)
    for sig, candela, esito, prezzo in ((lungo, (106, 106, 100.5, 101), "STOP", 100.5), (lungo, (100.5, 101, 100, 101), "STOP", 100.5), (lungo, (106, 112, 106, 111), "TARGET", 112),
                                        (lungo, (112, 113, 111, 111), "TARGET", 112), (lungo, (113, 114, 112, 112), "TARGET", 113), (corto, (106, 112, 106, 111), "STOP", 112),
                                        (corto, (112, 113, 111, 111), "STOP", 112), (corto, (106, 106, 100, 101), "TARGET", 100), (corto, (100, 101, 99, 101), "TARGET", 100)):
        e = tocca(sig, entra, candela)
        side = 1 if sig is lungo else -1
        assert (e["esito"], e["prezzo_uscita"], e["ora_uscita"]) == (esito, prezzo, ts("17:40")) and e["prezzo_ingresso"] == 106 and e["ora_ingresso"] == ts("17:30"), (candela, e)
        assert abs(e["rend_pct"] - side * (prezzo / 106 - 1) * 100) < 1e-9
        assert tocca(sig, entra, candela, chiusura_ts=None)["ora_uscita"] == ts("17:40")
    # dopo lo stop conta solo quello che succede dopo: non la candela dello stop, non quelle di prima
    for sig, stop, arriva, non_basta in ((lungo, (106, 112, 100, 101), (106, 112, 106, 106), (106, 111.9, 106, 106)), (corto, (106, 112, 100, 111), (106, 106, 100, 106), (106, 106, 100.1, 106))):
        assert [tocca(sig, entra, stop, x)["dopo_stop"] for x in (arriva, non_basta)] == [True, False], sig["lato"]
        assert tocca(sig, entra, stop, chiusura_ts=None)["dopo_stop"] is False
    # seguito durante la seduta: conta solo la candela conclusa
    crollo = (106, 106, 90, 91)
    e = tocca(lungo, entra, crollo, fine_ts=ts("17:39"), fino_a_chiusura=False, chiusura_ts=None)
    assert e["esito"] == "IN CORSO" and e["prezzo_ingresso"] == 106 and abs(e["mae_pct"] - (1 - 105.8 / 106) * 100) < 1e-9 and abs(e["mfe_pct"] - (106.2 / 106 - 1) * 100) < 1e-9
    assert tocca(lungo, entra, crollo, fine_ts=ts("17:40"), fino_a_chiusura=False, chiusura_ts=None)["esito"] == "STOP"
    assert tocca(lungo, fine_ts=ts("17:34"), fino_a_chiusura=False)["esito"] == "IN ATTESA" and tocca(dict(lungo, limite=100.0))["esito"] == "NON ESEGUITO"
    # ATTENDI: annullato dalla prima chiusura dalla parte sbagliata del VWAP, all'ora in cui quella candela finisce; sul VWAP esatto no
    e = tocca(dict(lungo, timing="ATTENDI PREZZO TARGET", limite=99.0, valido_fino=fine), entra, (106, 106, 101, 101.5))
    assert (e["esito"], e["prezzo_uscita"], e["ora_uscita"], e["prezzo_ingresso"]) == ("ANNULLATO", 101.5, ts("17:40"), None) and 101.5 < e["vwap"] < 104
    piatte = {k: v.copy() for k, v in barre(100.0, [100.0] * 78).items()}
    piatte["h"][:], piatte["l"][:] = 100.0, 100.0
    for lato, limite in (("LONG", 99.0), ("SHORT", 101.0)):
        sig = dict(lungo, lato=lato, limite=limite, timing="ATTENDI PREZZO TARGET", valido_fino=fine)
        assert SE.esito_operazione(piatte, sig, fine + 300, True, fine)["esito"] == "NON ESEGUITO", lato
    # la candela dell'asta di chiusura (22:00 a New York, 17:30 a Francoforte): si esce a quel prezzo, all'orario di chiusura
    W, r = pesi(), riga_inviata()
    B = barre(100.0, salita + lineare(106, 107, 54) + [108.0])
    assert int(B["t"][-1]) == fine and DT.verifica([r], ora("2026-11-18 22:30"), W, FontePiatta(B), SILENZIO) == 1
    assert (r["esito"], r["prezzo_uscita"], r["ora_uscita"]) == ("CHIUSURA", 108, "22:00") and [float(x) for x in r["prove_stop"].split()] == [r["netto_pct"]] * 4
    e = SE.esito_operazione(B, lungo, fine, True, fine)
    assert (e["esito"], e["prezzo_uscita"], e["ora_uscita"]) == ("CHIUSURA", 108, fine) and SE.esito_operazione(B, lungo, fine)["esito"] == "IN CORSO"
    # EUR/USD con le barre solo dal pomeriggio, dopo l'ingresso: il risultato resta senza cambio, nessun errore
    r = riga_inviata()
    fx = {k: v[-30:] for k, v in barre(1.05, [1.05] * 78, ieri=1.05).items()}
    assert DT.verifica([r], ora("2026-11-18 22:30"), W, FontePiatta(B, {MD.CAMBIO_EURUSD: fx}), SILENZIO) == 1
    assert r["esito"] == "CHIUSURA" and r["cambio_ingresso"] == r["cambio_uscita"] == "" and r["netto_leva_pct"] == round(2 * ((108 / 106 - 1) * 100 - 0.2), 3)
    # ATTENDI anche la sera: il setup annullato resta annullato, senza risultato
    r = riga_inviata(timing="ATTENDI PREZZO TARGET", limite="99", valido_fino=str(fine))
    assert DT.verifica([r], ora("2026-11-18 22:30"), W, FontePiatta(barre(100.0, salita + lineare(106, 100, 54))), SILENZIO) == 1
    assert r["esito"] == "ANNULLATO" and r["netto_pct"] == "" and r["prove_stop"] == "" and DT.verdetto(r) == "non sarebbe entrato: nessuna differenza"


def test_misure_della_realta():
    """Le misure da cui nasce la diagnosi, con i conti rifatti a mano: variazioni, volumi, prove dello stop."""
    B = barre(100.0, lineare(100, 78, 78), ieri=100.0)
    da, a = (int(ora(f"2026-11-18 {x}").timestamp()) for x in ("16:30", "18:00"))          # barre concluse: 12 e 30
    c = lineare(100, 78, 78)
    assert abs(DT.variazione_tra(B, da, a) - (c[29] / c[11] - 1) * 100) < 1e-9
    assert DT.variazione_tra(None, da, a) is None and DT.variazione_tra({k: v[:0] for k, v in B.items()}, da, a) is None
    assert DT.variazione_tra(B, int(B["t"][0]), a) is None and DT.variazione_tra(B, da, a + 6 * 86400) is None          # prima dei dati, dati fermi
    # volumi: tra le 16:30 e le 18:00 si scambia tre volte la media di quelle stesse ore, prima e dopo no
    B["v"][(B["t"] >= da) & (B["t"] < a)] = 3000.0
    B["v"][(B["t"] >= int(ora("2026-11-18 15:30").timestamp())) & (B["t"] < da)] = 500.0
    assert DT.rvol_tra(B, da, a) == 3.0 and DT.rvol_tra(B, int(ora("2026-11-18 15:30").timestamp()), da) == 0.5
    poche = {k: v[-78 * 10:] for k, v in B.items()}                        # 9 sedute prima: troppo poche per una media
    assert DT.rvol_tra(poche, da, a) is None and DT.rvol_tra({k: v[-78 * 11:] for k, v in B.items()}, da, a) == 3.0
    assert DT.rvol_tra(B, da + 10 * 86400, a + 10 * 86400) is None
    # prove dello stop: il prezzo va dritto a tutti i target, quindi ogni ampiezza incassa il suo R:R netto
    fine = ora("2026-11-18 22:00").timestamp()
    for lato, serie, x, riga in (("SHORT", B, 1.0, {"rr": "1.65"}), ("SHORT", B, 1.2, {"rr": "1.65", "stop_x": "1.2", "prezzo": "95"}),
                                 ("LONG", barre(100.0, lineare(100, 122, 78)), 1.0, {"rr": "", "stop_x": "", "prezzo": ""})):
        side = 1 if lato == "LONG" else -1
        limite = float(serie["o"][serie["t"] == da][0])
        previsto = float(riga.get("prezzo") or limite)
        sig = {"lato": lato, "ts": da, "limite": limite, "valido_fino": da + 600, "timing": "ENTRA ORA", "stop": previsto * (1 - side * 0.03 * x), "target": 0}
        prove = [float(z) for z in DT.prove_stop(serie, sig, riga, pesi(), fine).split()]
        rr = float(riga["rr"] or 1.0)
        attese = [side * (previsto * (1 + side * SE.target_minimo(3.0 * k, 0.2, rr) / 100) / limite - 1) * 100 - 0.2 for k in (1.0, 1.1, 1.2, 1.3)]
        assert all(abs(p - q) < 1.1e-3 for p, q in zip(prove, attese)) and len(prove) == 4, (lato, x, prove, attese)
    sig = dict(sig, timing="ATTENDI PREZZO TARGET")                      # con ATTENDI conta il prezzo limite, non quello del segnale
    assert DT.prove_stop(serie, sig, {"rr": "1.0", "prezzo": "50"}, pesi(), fine) == DT.prove_stop(serie, sig, {"rr": "1.0", "prezzo": ""}, pesi(), fine)
    # il motore di una riga: senza la colonna (o vuota) è intraday
    assert len(DT.intraday([{}, {"motore": ""}, {"motore": "intraday"}, {"motore": "lungo termine"}])) == 3


def test_effetto_del_cambio():
    """Il risultato vero è in euro: un titolo in dollari rende meno se il dollaro scende, di più se sale. Una volta sola, senza leva."""
    assert abs(NT.netto_in_euro(10, 1, 1.05, 1.10) - 5.0) < 1e-9 and abs(NT.netto_in_euro(10, 1, 1.05, 1.00) - 15.5) < 1e-9
    assert abs(NT.netto_in_euro(-2, 3, 1.05, 1.05) + 6) < 1e-9 and abs(NT.netto_in_euro(2, 3, 1.0, 1.25) - (1.06 / 1.25 - 1) * 100) < 1e-9
    assert abs(NT.netto_in_euro(2.0, 2) - 4) < 1e-9 and NT.netto_in_euro(2.0, 2, 1.05) == NT.netto_in_euro(2.0, 2, None, 1.05) == NT.netto_in_euro(2.0, 2)
    # nella verifica della sera: cambio all'ingresso (17:35) e alla chiusura (22:00), dalle barre di EUR/USD
    B = barre(100.0, lineare(100, 106, 24) + lineare(106, 108, 54))
    fx = barre(1.05, [1.05] * 25 + [1.1] * 53, ieri=1.05)
    r, senza = riga_inviata(), riga_inviata()
    assert DT.verifica([r], ora("2026-11-18 22:30"), pesi(), FontePiatta(B, {MD.CAMBIO_EURUSD: fx}), SILENZIO) == 1
    assert DT.verifica([senza], ora("2026-11-18 22:30"), pesi(), FontePiatta(B), SILENZIO) == 1
    netto = (108 / 106 - 1) * 100 - 0.2
    in_euro = ((1 + 2 * netto / 100) * 1.05 / 1.1 - 1) * 100
    assert (r["cambio_ingresso"], r["cambio_uscita"]) == (1.05, 1.1) and r["netto_pct"] == round(netto, 3) and r["netto_leva_pct"] == round(in_euro, 3)
    assert r["netto_eur"] == round(1500 * in_euro / 100 - 1.98, 2) and abs(DT.netto(r) - in_euro / 2) < 0.001 and abs(r["netto_r"] - in_euro / 2 / 5.4) < 0.01
    assert senza["cambio_ingresso"] == "" and senza["netto_leva_pct"] == round(2 * netto, 3)                 # senza cambio: solo il titolo
    europea = riga_inviata("CROLLO EUROPA")
    DT.verifica([europea], ora("2026-11-18 22:30"), pesi(), FontePiatta(barre(97.0, lineare(97, 95, 24) + lineare(95, 94.5, 78), "EU"), {MD.CAMBIO_EURUSD: fx}), SILENZIO)
    assert europea["cambio_ingresso"] == "" and europea["esito"] in DT.CHIUSI and abs(europea["netto_leva_pct"] - float(europea["leva"]) * europea["netto_pct"]) < 0.01
    # il titolo ha guadagnato ma il dollaro ha perso di più: è una perdita, con la sua causa, e non corregge nessun parametro
    DT.diagnosi(r)
    assert DT.netto(r) < 0 < r["netto_pct"] and r["causa"] == "cambio" and f"il titolo ha reso {NT.pct(netto)} netto, ma il cambio EUR/USD è passato da 1,0500 a 1,1000" in r["diagnosi"]
    lungo = venduta("breakout", netto=0.5, netto_leva_pct="-1.4", cambio_ingresso="1.05", cambio_uscita="1.07")
    DT.diagnosi(lungo)
    assert lungo["causa"] == "cambio" and "il titolo ha reso +0,50% netto" in lungo["diagnosi"] and "da 1,0500 a 1,0700" in lungo["diagnosi"]
    W = pesi()
    assert DT.correggi(W, [dict(r, ticker="A"), dict(r, ticker="B"), dict(lungo, ticker="C"), dict(lungo, ticker="D")], GIORNO) == ([], [])
    # i messaggi durante la seduta: con il cambio dell'ingresso e quello di adesso
    s = {"lato": "LONG", "classe": "FORTE", "ora": "17:30", "valuta": "USD", "leva": 2, "ingresso": 100.0, "nome": "Prova", "cambio_ingresso": 1.05}
    t = NT.testo_aggiornamento("TEST", s, "TARGET RAGGIUNTO", ora("2026-11-18 19:00"), 104.0, 4.0, None, {"valore": 1.08, "ts": 0}, 0.2)
    assert f"circa {NT.pct(NT.netto_in_euro(3.8, 2, 1.05, 1.08), 1)} sul capitale investito, spread e cambio compresi" in t, t
    t = NT.testo_aggiornamento("TEST", dict(s, cambio_ingresso=None), "TARGET RAGGIUNTO", ora("2026-11-18 19:00"), 104.0, 4.0, None, FX, 0.2)
    assert "circa +7,6% sul capitale investito, spread compreso" in t


# ---------------------------------------------------------------- allenamento: diagnosi, correzioni, penalità

def perdita(causa="volumi", netto=-1.5, n=0, **k):
    """Una riga chiusa in perdita per una causa precisa (o in guadagno, con netto > 0)."""
    r = riga_inviata(ticker=f"T{n}", ora=f"17:{15 + n % 30:02d}", data=(GIORNO - dt.timedelta(days=40 - n)).isoformat())
    r.update(esito="CHIUSURA", ora_ingresso="17:35", prezzo_ingresso="106", data_uscita=r["data"], ora_uscita="22:00", prezzo_uscita="104.6",
             rend_pct=netto + 0.2, netto_pct=netto, netto_r=round(netto / 5.7, 3), netto_leva_pct=2 * netto, mae_pct=2.0, mfe_pct=1.0,
             indice_dopo=0.1, settore_dopo=0.2, vix_dopo=0.0, tnx_dopo=0.0, rvol="2.0", rvol_dopo=1.8, prove_stop=" ".join([str(netto)] * 4))
    r.update({"volumi": {"rvol_dopo": 1.0}, "mercato": {"indice_dopo": -0.6}, "breakout": {}, "stop": {"esito": "STOP", "prove_stop": f"{netto} {netto} 0.8 0.8"},
              "notizia": {}}[causa])
    r.update(k)
    r["ts"] = str(int(ora(f"{r['data']} {r['ora']}").timestamp()))
    return r


def test_diagnosi_previsione_contro_realta():
    """Per ogni perdita: quale ipotesi è stata smentita, in ordine, con la previsione e la realtà scritte nel registro."""
    for causa, pezzi in {"volumi": ("volumi scesi a 1,00 volte la media (all'ingresso erano 2,00)",),
                         "mercato": ("il mercato si è girato: ^GSPC −0,60%",), "breakout": ("il movimento si è esaurito e girato: a favore fino a +1,00%",),
                         "stop": ("stop toccato, poi il prezzo è tornato indietro: con uno stop più largo avrebbe chiuso a +0,80% netto",),
                         "notizia": ("dopo l'ingresso è uscita la notizia «Prova SpA cuts guidance»",)}.items():
        r = perdita(causa)
        DT.diagnosi(r, ["Prova SpA cuts guidance"] if causa == "notizia" else ())
        assert r["causa"] == causa and all(p in r["diagnosi"] for p in pezzi), (causa, r["causa"], r["diagnosi"])
        assert r["diagnosi"].startswith("Previsione: regola FORZA USA, score ") and "volume relativo 2,00, dall'apertura ^GSPC +0,50% e SMH +0,80%. Realtà: " in r["diagnosi"]
        assert r["diagnosi"].endswith("Movimento massimo contro −2,00%, a favore +1,00%")
    r = perdita("volumi", indice_dopo=-0.6, vix_dopo=9.0, tnx_dopo=2.0)          # più ipotesi smentite: tutte scritte, la prima è la causa
    DT.diagnosi(r)
    assert r["causa"] == "mercato" and "VIX +9,00%, rendimento del Treasury +2,00%; volumi scesi" in r["diagnosi"]
    corto = perdita("breakout", lato="SHORT", indice_dopo=0.6, vix_dopo=9.0)      # per uno SHORT l'indice che sale è contro, il VIX che sale no
    DT.diagnosi(corto)
    assert corto["causa"] == "mercato" and "^GSPC +0,60%" in corto["diagnosi"] and "VIX" not in corto["diagnosi"]
    r = perdita("breakout", mfe_pct=0.1)
    DT.diagnosi(r)
    assert "il movimento atteso non è mai partito" in r["diagnosi"]
    r = perdita("stop", prove_stop="-1.5 -1.6 -1.7 -1.8")                         # uno stop più largo avrebbe perso di più: non è lo stop
    DT.diagnosi(r)
    assert r["causa"] == "breakout"
    for largo, causa in ((-0.75, "stop"), (-0.76, "breakout")):                    # deve almeno dimezzare la perdita (−1,50%)
        r = perdita("stop", prove_stop=f"-1.5 -1.5 -1.5 {largo}")
        DT.diagnosi(r)
        assert r["causa"] == causa, largo
    r = perdita("volumi", netto=0.7)
    DT.diagnosi(r)
    assert r["causa"] == r["diagnosi"] == ""                                       # in guadagno: niente diagnosi
    # le notizie si cercano solo per le operazioni inviate, e contano solo quelle uscite tra ingresso e uscita
    dentro, fuori_ = perdita("breakout", n=39), perdita("breakout", n=38, inviato="no")
    quando = lambda s: int(ora(f"{dentro['data']} {s}").timestamp())          # noqa: E731
    for t, causa in (("18:00", "notizia"), ("16:00", "breakout"), ("22:10", "breakout")):
        a, b = dict(dentro), dict(fuori_)
        F = FontePiatta(None, notizie=[{"ts": quando(t), "titolo": "Prova SpA cuts guidance after weak demand"}])
        assert len(DT.diagnostica([a, b], ora("2026-11-18 22:30"), F, None, SILENZIO)) == 2
        assert a["causa"] == causa and b["causa"] == "breakout" and [x[0] for x in F.chieste] == ["T39"], (t, a["causa"])
        assert DT.diagnostica([a, b], ora("2026-11-18 22:30"), F, None, SILENZIO) == []               # la diagnosi si fa una volta
    ingresso = ora(f"{dentro['data']} 17:35")
    assert F.chieste[0][1] == int((ora("2026-11-18 22:30") - ingresso).total_seconds() // 3600) + 1    # le notizie dall'ingresso in poi


def con_diagnosi(*righe):
    for r in righe:
        DT.diagnosi(r)
    return list(righe)


def sera_di(r):
    return dt.date.fromisoformat(r["data"])


def test_correzioni_dalla_seconda_ripetizione():
    """Protezione anti-staratura: un errore isolato si scrive e basta; dal secondo uguale il parametro si muove di un passo."""
    W = pochi()
    uno = con_diagnosi(perdita("volumi", n=1, rvol="1.3", rvol_dopo=0.5), perdita("breakout", netto=2.0, n=2))
    assert DT.correggi(W, uno, GIORNO) == ([], []) and W["appresi"] == pesi()["appresi"] and uno[0]["causa"] == "volumi" and uno[0]["diagnosi"]
    due = uno + con_diagnosi(perdita("volumi", n=3, rvol="1.4", rvol_dopo=0.5))
    fatte, ferme = DT.correggi(W, due, GIORNO)
    assert W["appresi"]["rvol_min"] == 1.5 and ferme == [] and fatte == [
        "volume relativo minimo 1,25 → 1,50 (esaurimento dei volumi, 2 volte nelle ultime 3 operazioni; avrebbe fermato 2 dei casi recenti, −3,00% netto in tutto)"]
    assert W["storia"][-1]["chiave"] == "rvol_min" and (W["storia"][-1]["prima"], W["storia"][-1]["dopo"]) == (1.25, 1.5)
    assert DT.correggi(W, due, GIORNO) == ([], []) and W["appresi"]["rvol_min"] == 1.5          # la sera dopo, senza casi nuovi: niente
    # la stessa cosa per ogni causa, un passo alla volta e mai oltre il massimo
    for causa, chiave, attesi, extra in (
            ("mercato", "malus_contesto", [5, 10, 15, 15], {"indice_oggi": "0.0", "score": "66"}), ("breakout", "soglia_extra", [5, 10, 15, 15], {"score": "66"}),
            ("stop", "stop_x", [1.1, 1.2, 1.3, 1.3], {"prove_stop": "-1.5 0.8 0.9 1.0", "esito": "STOP"}), ("notizia", "notizie_ore", [18, 24, 24, 24], {})):
        W, righe = pochi(), []
        for giro, atteso in enumerate(attesi):
            nuove = [perdita(causa, n=2 * giro + i, **dict(extra, **({"score": str(66 + 5 * giro)} if "score" in extra else {}))) for i in (0, 1)]
            for r in nuove:
                DT.diagnosi(r, ["taglia le stime"] if causa == "notizia" else ())
            righe += nuove
            DT.correggi(W, righe, sera_di(nuove[-1]))
            assert W["appresi"][chiave] == atteso, (causa, giro, W["appresi"])
        assert {k: v for k, v in W["appresi"].items() if k != chiave} == {k: v for k, v in pesi()["appresi"].items() if k != chiave}
    # controprova: se la correzione avrebbe tolto più guadagni che perdite, la diagnosi resta ma il parametro no
    W = pochi()
    righe = con_diagnosi(*[perdita("volumi", n=i, rvol="1.3", rvol_dopo=0.5) for i in (1, 2)], *[perdita("breakout", netto=4.0, n=i, rvol="1.4") for i in (3, 4)])
    fatte, ferme = DT.correggi(W, righe, GIORNO)
    assert fatte == [] and W["appresi"] == pesi()["appresi"] and "nessuna modifica, perché la correzione avrebbe fermato 4 dei casi recenti, +5,00%" in ferme[0]
    # e si torna indietro di un passo dopo 10 operazioni senza che la causa si ripeta
    W = pochi()
    righe = con_diagnosi(*[perdita("volumi", n=i, rvol="1.3", rvol_dopo=0.5) for i in (1, 2)])
    DT.correggi(W, righe, sera_di(righe[-1]))
    assert W["appresi"]["rvol_min"] == 1.5
    for i in range(3, 13):
        assert W["appresi"]["rvol_min"] == 1.5
        righe += con_diagnosi(perdita("breakout", netto=1.0, n=i, rvol="2.0"))
        fatte, _ = DT.correggi(W, righe, sera_di(righe[-1]))
    assert W["appresi"]["rvol_min"] == 1.25 and "volume relativo minimo 1,50 → 1,25 (in 10 operazioni" in fatte[0]
    # con i valori di base e nessuna ripetizione non c'è niente da cambiare, nemmeno dopo 12 operazioni; al massimo si resta finché la causa si ripete
    varie = con_diagnosi(*[perdita("breakout", netto=1.0, n=i, rvol="2.0") for i in range(1, 12)], perdita("volumi", n=12, rvol="2.0", rvol_dopo=0.5))
    W = pochi()
    assert DT.correggi(W, varie, GIORNO) == ([], []) and W["storia"] == [] and W["appresi_dal"] == {}
    W["appresi"]["rvol_min"] = 2.0
    ripetuta = varie + con_diagnosi(perdita("volumi", n=13, rvol="2.0", rvol_dopo=0.5))
    assert DT.correggi(W, ripetuta, GIORNO) == ([], []) and W["appresi"]["rvol_min"] == 2.0
    assert DT.correggi(W, varie, GIORNO)[0][0].startswith("volume relativo minimo 2,00 → 1,75 (in 12 operazioni") and W["appresi"]["rvol_min"] == 1.75
    # i casi solo osservati non fanno scattare correzioni
    W = pochi()
    DT.correggi(W, con_diagnosi(*[perdita("volumi", n=i, rvol="1.3", rvol_dopo=0.5, inviato="no") for i in range(1, 9)]), GIORNO)
    assert W["appresi"] == pesi()["appresi"]


def test_controprova():
    """Prima di cambiare un parametro si guarda che cosa avrebbe fatto sui casi recenti: qui i suoi mattoni, uno per uno."""
    W = pochi()
    A = dict(W["appresi"])
    r = perdita("volumi", rvol="1.5", score="67", indice_oggi="0.5", settore_oggi="0.8")
    assert DT.passa(r, W, A) and DT.passa(r, W, dict(A, rvol_min=1.5)) and not DT.passa(r, W, dict(A, rvol_min=1.51)) and not DT.passa(dict(r, rvol=""), W, A)
    assert not DT.passa(dict(r, score="64.9"), W, A) and not DT.passa(r, W, dict(A, soglia_extra=5)) and not DT.passa(dict(r, vix="26"), W, A)
    malus = dict(A, malus_contesto=5)
    assert DT.passa(r, W, malus)                                           # indice e settore allineati: nessun punto tolto
    for k in ("indice_oggi", "settore_oggi"):
        assert not DT.passa(dict(r, **{k: "0.05"}), W, malus) and DT.passa(dict(r, **{k: ""}), W, malus), k          # piatto sì, sconosciuto no
        assert not DT.passa(dict(r, **{k: "-0.5"}), W, malus) and DT.passa(dict(r, **{k: "0.1"}), W, malus), k
    corto = dict(r, lato="SHORT", indice_oggi="-0.5", settore_oggi="-0.8")
    assert DT.passa(corto, W, malus) and not DT.passa(dict(corto, indice_oggi="0.5"), W, malus)
    assert DT.passa(dict(r, score="62", pt_contesto="-5"), W, A) and not DT.passa(dict(r, score="62", pt_contesto="-5", indice_oggi="0"), W, malus)          # il malus già tolto non si conta due volte
    casi = [perdita("stop", n=i, prove_stop=x) for i, x in enumerate(("-1.5 -1.5 0.5 0.5", "-1.5 -1.0 0.5 0.5", "-1.5 -1.2 0.5 0.5", ""))]
    assert DT.controprova(casi, W, "stop_x", 1.0, 1.1) == (True, "avrebbe cambiato 2 dei casi recenti, +0,80% netto in tutto")
    assert DT.controprova(casi[:2], W, "stop_x", 1.0, 1.1)[0] is None and DT.controprova(casi, W, "stop_x", 1.2, 1.3)[0] is None
    assert DT.controprova([dict(x, prove_stop="-1.0 -1.4 -1.5 -1.6") for x in casi], W, "stop_x", 1.0, 1.1)[0] is False
    lunghi = [venduta(n=i, forza_relativa=str(f), netto=x) for i, (f, x) in enumerate(((5, -4), (10, 9), (3, -1)))]
    assert DT.controprova(lunghi, W, "forza_min", 0, 10) == (True, "avrebbe fermato 2 dei casi recenti, −5,00% netto in tutto")
    assert DT.controprova(lunghi, W, "forza_min", 0, 20)[0] is False and DT.controprova(lunghi, W, "forza_min", 5, 10)[0] is None


def test_occasioni_mancate():
    """Un parametro stretto dall'allenamento si allarga di un passo se ha fermato almeno 2 casi finiti in guadagno; mai sotto la base."""
    motivi = {"rvol_min": "volume minimo dell'allenamento: 1,30 < 1,50", "soglia_extra": "score sotto la soglia: 67,0 < 70",
              "malus_contesto": "score sotto la soglia: 62,0 < 65"}
    campi = {"rvol_min": {"rvol": "1.3", "score": "90"}, "soglia_extra": {"score": "67"}, "malus_contesto": {"score": "62", "pt_contesto": "-5", "indice_oggi": "0.0"}}
    stretti = {"rvol_min": 1.5, "soglia_extra": 5, "malus_contesto": 5}
    for chiave, largo in (("rvol_min", 1.25), ("soglia_extra", 0), ("malus_contesto", 0)):
        fermato = lambda n, netto=2.0, **k: perdita("breakout", netto=netto, n=n, **{"inviato": "no", "motivo": motivi[chiave], **campi[chiave], **k})          # noqa: E731, B023
        def sera(*righe, **k):                                              # noqa: B023
            W = pesi()
            W["appresi"][chiave] = stretti[chiave]                          # noqa: B023
            W.update(k)
            return W, *DT.correggi(W, con_diagnosi(*righe), GIORNO)
        W, fatte, ferme = sera(fermato(1), fermato(2))
        assert W["appresi"][chiave] == largo and ferme == [], (chiave, W["appresi"], ferme)
        assert "(filtro troppo timido, 2 occasioni mancate; con il valore più largo i 2 casi recenti fermati avrebbero dato +4,00% netto in tutto)" in fatte[0], fatte
        assert W["storia"][-1]["dopo"] == largo and W["appresi_dal"][f"appresi.{chiave}"] == ora(f"{GIORNO} 23:59").timestamp()
        # una volta sola non basta; due guadagni piccoli tra tante perdite nemmeno: il filtro stava facendo bene
        W, fatte, ferme = sera(fermato(1))
        assert W["appresi"][chiave] == stretti[chiave] and fatte == ferme == []
        W, fatte, ferme = sera(fermato(1, 0.5), fermato(2, 0.5), fermato(3, -3.0))
        assert W["appresi"][chiave] == stretti[chiave] and fatte == [] and "2 occasioni mancate per " in ferme[0]
        assert "nessuna modifica, perché con il valore più largo i 3 casi recenti fermati avrebbero dato −2,00% netto in tutto" in ferme[0], ferme
        # non contano: i casi fermati anche da un altro filtro, le ombre, i casi di prima dell'ultima modifica
        for altri in (dict(motivo="settore contrario: SMH −0,80%; " + motivi[chiave]), dict(motivo="limite per settore: oggi c'è già A"), dict(inviato="ombra")):
            assert sera(fermato(1, **altri), fermato(2, **altri))[0]["appresi"][chiave] == stretti[chiave], (chiave, altri)
        poi = int(ora(f"{sera_di(fermato(1))} 23:59").timestamp())
        assert sera(fermato(1), fermato(2), appresi_dal={f"appresi.{chiave}": poi})[1] == []
        assert sera(fermato(1), fermato(2), fermato(3), appresi_dal={f"appresi.{chiave}": poi})[0]["appresi"][chiave] == largo
        # con le regole di base non c'è niente da allargare
        W = pesi()
        assert DT.correggi(W, [fermato(1), fermato(2)], GIORNO) == ([], []) and W["appresi"] == pesi()["appresi"]


def test_correzioni_nel_motore():
    """I parametri corretti dall'allenamento cambiano davvero i segnali, solo verso la prudenza e dentro i limiti."""
    W = pesi()
    W["appresi"]["rvol_min"] = 2.0
    v = caso("FORZA USA", W, volume=1800.0)
    assert not v["segnale"] and v["osservabile"] and v["blocchi"] == ["volume minimo dell'allenamento: 1,80 < 2,00"], v["blocchi"]
    assert caso("FORZA USA", W, volume=2100.0)["segnale"]
    W = pesi()
    W["appresi"]["malus_contesto"] = 15
    pieno, piatto = caso("FORZA USA", W), caso("FORZA USA", W, settore=("SMH", 0.0, 0.0))
    assert pieno["punti"]["contesto"] == 0 and piatto["punti"]["contesto"] == -15 and caso("FORZA USA", W, settore=None)["punti"]["contesto"] == 0
    W = pesi()
    W["appresi"]["stop_x"] = 1.3
    base, largo = caso("FORZA USA"), caso("FORZA USA", W)
    assert abs(largo["stop_pct"] / base["stop_pct"] - 1.3) < 1e-9 and largo["target_pct"] > base["target_pct"] and largo["rr"] == base["rr"]
    assert abs((largo["target_pct"] - 0.2) / (largo["stop_pct"] + 0.2) - 1.15) < 1e-9 and SE.riga_registro(largo, True, "", "dal vivo")["stop_x"] == 1.3
    W = pesi()
    W["appresi"]["soglia_extra"] = 15
    assert SE.soglie(W) == (80, 95) and SE.soglie(pesi()) == (65, 80) and SE.soglie(pesi(), 26) == (75, 80) and SE.soglie(W, 26) == (80, 95)
    W["appresi"].update(rvol_min=9.0, malus_contesto=-30, stop_x=0.5, soglia_extra=99, notizie_ore=1)          # file toccato a mano: si torna nei limiti
    W["appresi_lungo"].update(forza_min=-5, margine_mercato_pct=50)
    SE.controlla_pesi(W)
    assert W["appresi"] == {"rvol_min": 2.0, "malus_contesto": 0, "stop_x": 1.0, "soglia_extra": 15, "notizie_ore": 12}
    assert W["appresi_lungo"] == {"margine_mercato_pct": 3, "forza_min": 0}
    vecchio = {"versione": 1, "soglie": {"moderato": 40, "forte": 50}, "penalita": {"FORZA USA": {"punti": 900}, "CROLLO EUROPA": {}}, "filtri": {"gap_max_atr": 1.4}}
    CE.scrivi_json(SE.PESI_FILE, vecchio)                                  # un file di una versione vecchia si completa da solo
    W = SE.carica_pesi()
    assert W["soglie"] == {"moderato": 65, "forte": 80} and W["appresi"] == pesi()["appresi"] and [W["penalita"][k]["punti"] for k in ("FORZA USA", "CROLLO EUROPA")] == [35, 0]
    assert W["filtri"] == dict(pesi()["filtri"], gap_max_atr=1.4) and W["filtri"]["scudo_macro_min"] == 30          # il resto dai valori di base
    azzera_memoria()


def test_penalita_alle_regole_che_perdono():
    """Da 5 casi in su una regola in perdita perde punti fino a non mandare più segnali; se torna a guadagnare li riprende."""
    oggi, W = GIORNO, pesi()
    male = [perdita("breakout", n=i, netto_r=-0.5) for i in range(1, 25)]
    assert DT.penalita(W, male[:4], oggi) == [] and W["penalita"]["FORZA USA"]["punti"] == 0
    testo = DT.penalita(W, male[:5], oggi)
    assert W["penalita"]["FORZA USA"]["punti"] == 7.0 and "regola FORZA USA: penalità 0,0 → 7,0 punti (5 casi negli ultimi 60 giorni, in media −0,50R)" in testo[0]
    DT.penalita(W, male, oggi)
    assert W["penalita"]["FORZA USA"]["punti"] == round(35 * 24 / 44, 1)
    v = caso("FORZA USA", W)
    assert v["punti"]["allenamento"] == -19.1 and abs(v["score"] - caso("FORZA USA")["score"] + 19.1) < 1e-9
    bene = [perdita("breakout", netto=2.0, n=i, netto_r=0.4) for i in range(1, 25)]
    DT.penalita(W, bene, oggi)
    assert W["penalita"]["FORZA USA"]["punti"] == 0                        # nessun premio: solo zero
    finti = [dict(r, origine="simulazione") for r in bene]                 # casi simulati buoni non coprono perdite vere
    DT.penalita(W, finti + [dict(r, ticker="V" + r["ticker"]) for r in male[:5]], oggi)
    assert W["penalita"]["FORZA USA"]["punti"] == 7.0 and W["penalita"]["FORZA USA"]["dal_vivo"] == 5
    vecchi = [dict(r, data="2026-06-01") for r in male]
    DT.penalita(W, vecchi, oggi)
    assert W["penalita"]["FORZA USA"]["punti"] == 0                        # fuori dai 60 giorni
    # nello stesso giorno un titolo conta una volta sola per direzione
    assert len(DT.casi_unici([male[0], dict(male[0], ora="17:40")])) == 1
    lo, hi = DT.wilson(8, 30)
    assert 0.12 < lo < 0.15 and 0.44 < hi < 0.46


def test_report_serale():
    """Risultato netto del giorno in euro, perché delle perdite, regole per domani."""
    r = perdita("volumi", n=40, rvol_dopo=0.9)
    assert r["data"] == GIORNO.isoformat()
    v = dict(perdita("breakout", netto=2.4, n=40), ticker="BUONO", netto_eur=72.0)
    DT.diagnosi(r)
    P = PP.carica(GIORNO)
    PP.chiudi_intraday(P, [], [r, v], GIORNO)
    PP.segna_saldo(P, [], GIORNO)
    t = DT.report(GIORNO, [r, v], pesi(), ["volume relativo minimo 1,25 → 1,50 (prova)"], ["stop: nessuna modifica (prova)"], PP.riassunto(P, [], GIORNO), "", FX)
    righe = t.split("\n")
    assert righe[0] == NT.SERVIZIO + " -> REPORT SERALE" and righe[1] == "Mercoledì 18/11/2026"
    assert righe[2] == "RISULTATO NETTO DEL GIORNO, commissioni comprese: +€27,00 (azioni intraday +€27,00, indici a ogni ora €0,00, investimenti venduti €0,00)", righe[2]
    assert righe[3] == "Conto di prova: €10.027,00, +0,27% dai €10.000 virtuali del 18/11/2026 · da ieri sera +€27,00, contando anche gli investimenti ancora aperti"
    for pezzo in ("⚡ AZIONI INTRADAY A LEVA: 2 segnali inviati", "⚡ INDICI A OGNI ORA: 0 segnali inviati\n", "🏛️ INVESTIMENTI VENDUTI: nessuno", "PERCHÉ LE PERDITE, PREVISIONE CONTRO REALTÀ\n- T40 −€45: ESAURIMENTO DEI VOLUMI. Previsione: ",
                  "SHADOW TRADES, I 3 QUASI-SEGNALI SCARTATI PER POCO: oggi nessuno",
                  "PARAMETRI AGGIORNATI PER DOMANI\n- volume relativo minimo 1,25 → 1,50 (prova)\n- stop: nessuna modifica (prova)", "Correzioni in vigore: nessuna, valgono le regole di base",
                  "CAMPIONE INSUFFICIENTE (N < 20)", NT.AVVERTENZA):
        assert pezzo in t, (pezzo, t)
    vuoto = DT.report(GIORNO, [dict(r, origine="simulazione")], pesi(), [], [], PP.riassunto(PP.carica(GIORNO), [], GIORNO))
    assert "RISULTATO NETTO DEL GIORNO, commissioni comprese: €0,00, nessuna operazione chiusa" in vuoto and "oggi nessuna operazione in perdita" in vuoto and "T40" not in vuoto
    assert "PARAMETRI AGGIORNATI PER DOMANI: nessuna modifica. Una causa di errore, o un'occasione mancata, deve ripetersi almeno 2 volte" in vuoto
    assert "ci sono anche 1 casi simulati prima dell'avvio" in vuoto
    misti = [dict(r, origine="simulazione"), dict(r, origine="simulazione", ticker="ANTICO", data="2026-06-01"), dict(r, ticker="VERO")]
    assert "ci sono anche 1 casi simulati prima dell'avvio" in DT.report(GIORNO, misti, pesi(), [], [], PP.riassunto(PP.carica(GIORNO), [], GIORNO))
    # investimenti venduti oggi, con il risultato in euro; quelli di ieri e i casi osservati di un altro giorno restano fuori
    oggi = {"data_uscita": GIORNO.isoformat()}
    lungo = con_diagnosi(venduta("mercato", ticker="VENDUTO", netto_leva_pct="-3.9", **oggi), venduta("breakout", netto=6.0, ticker="SOLO", netto_leva_pct="", netto_eur="", **oggi),
                         venduta("mercato", ticker="VECCHIO"))
    visti = con_diagnosi(perdita("volumi", n=40, ticker="V1", inviato="no"), perdita("volumi", n=40, ticker="V2", inviato="no"), perdita("mercato", n=40, ticker="V3", inviato="no"),
                         perdita("mercato", n=39, ticker="IERI", inviato="no"))
    t = DT.report(GIORNO, [r, v] + lungo + visti, pesi(), [], [], PP.riassunto(P, [], GIORNO))
    assert "🏛️ INVESTIMENTI VENDUTI: VENDUTO STOP-LOSS STRUTTURALE −3,90% (−€75), SOLO STOP-LOSS STRUTTURALE +6,00%\n" in t and "VECCHIO" not in t
    assert "- VENDUTO −€75: INVERSIONE DEL MERCATO (INDICE, SETTORE, VIX O TASSI). Previsione: tendenza al rialzo" in t
    senza = DT.report(GIORNO, [dict(r, netto_eur="")], pesi(), [], [])                                        # senza l'importo resta la percentuale
    assert "- T40 −1,50%: ESAURIMENTO DEI VOLUMI. Previsione: " in senza
    assert "Casi osservati ma non inviati (3): 3 casi chiusi" in t and "Nei casi solo osservati: inversione del mercato (indice, settore, VIX o tassi) 1, esaurimento dei volumi 2" in t
    vecchi = [perdita("volumi", n=i - 25, ticker=f"V{i}") for i in range(3)]                                # più di 60 giorni fa: fuori dal bilancio
    assert "Segnali sulle azioni inviati negli ultimi 60 giorni: 2 casi chiusi" in DT.report(GIORNO, [r, v] + vecchi + visti, pesi(), [], [])
    azzera_memoria()
    conto = DT.aggiorna_conto([dict(v, ticker="A"), dict(v, ticker="B", inviato="no"), dict(v, ticker="C", origine="simulazione")], GIORNO, pesi())
    assert conto["oggi"]["intraday"] == 70.02 and conto["chiuse_oggi"] == 1, conto                           # solo i segnali inviati davvero
    azzera_memoria()
    W = pesi()
    W["appresi"].update(rvol_min=1.5, soglia_extra=5)
    W["penalita"] = {"FORZA USA": {"punti": 7.0}}
    assert DT.correzioni_in_vigore(W) == ("volume relativo minimo 1,50 (di base 1,25); soglia dello score 70 (di base 65); regola FORZA USA con 7,0 punti di penalità")


def test_report_non_partito_e_cambio():
    """Il cambio EUR/USD si chiede solo se oggi è partito un segnale in dollari. Se Telegram non risponde l'allenamento resta fatto."""
    chiusa = dict(esito="CHIUSURA", ora_ingresso="17:35", prezzo_ingresso="106", data_uscita="2026-11-18", ora_uscita="22:00", prezzo_uscita="107", netto_pct="0.7", netto_leva_pct="1.4", netto_eur="21", netto_r="0.1", mae_pct="0.5", mfe_pct="1.2")
    usa = riga_inviata(**chiusa)
    for righe, chiesto in (([usa], 1), ([dict(usa, data="2026-11-17")], 0), ([dict(usa, inviato="no")], 0), ([dict(usa, ticker="TEST.DE", mercato="EU", valuta="EUR")], 0)):
        azzera_memoria()
        SE.scrivi_registro(righe)
        chiamate, log = [], []
        with Sostituisci(NT, cambio_del_momento=lambda *a: chiamate.append(1) or FX), Sostituisci(DT, prepara_domani=lambda *a: "prova"):          # noqa: B023
            assert DT.allena(ora("2026-11-18 22:30"), fonte=FontePiatta(barre(100.0, [100.0] * 78)), log=log.append) == 0
        assert len(chiamate) == chiesto and len(messaggi(log)) == 1 and not any("non inviato:" in x for x in log), (righe[0]["ticker"], chiamate)
    azzera_memoria()
    SE.scrivi_registro([usa])
    log = []
    with Sostituisci(NT, invia=lambda *a, **k: False), Sostituisci(DT, prepara_domani=lambda *a: "prova"):
        assert DT.allena(ora("2026-11-18 22:30"), fonte=FontePiatta(barre(100.0, [100.0] * 78)), log=log.append) == 0
    assert "report serale non inviato: i risultati restano nel registro" in log and CE.memoria()["ultimo_allenamento"] == "2026-11-18" and float(SE.leggi_registro()[0]["netto_eur"]) == 19.02
    azzera_memoria()


def ombra(ticker="O1", score=60.0, **k):
    """Un quasi-segnale come lo tiene da parte la scansione."""
    v = dict(caso("FORZA USA", volume=1240.0), ticker=ticker)
    assert SE.quasi_segnale(v)
    return dict({q: "" for q in SE.COLONNE}, **dict({q: str(x) for q, x in SE.riga_registro(v, False, "; ".join(v["mancano"]), "dal vivo").items()},
                                                    **dict({"inviato": "ombra", "score": str(score)}, **k)))


def test_quasi_segnali():
    """Quasi-segnale: nella sua fascia oraria, dalla parte giusta del VWAP, con tutte le condizioni rispettate o quasi."""
    assert SE.quasi_segnale(caso("FORZA USA", volume=1240.0)) and SE.quasi_segnale(caso("FORZA USA", chiusure=lineare(100, 105.3, 24)))
    assert not SE.quasi_segnale(caso("FORZA USA"))                         # rispetta tutto: è un segnale
    assert not SE.quasi_segnale(caso("FORZA USA", settore=("SMH", -1.0, -0.8)))          # fermato solo da un filtro: già nel registro
    lontano = caso("FORZA USA", volume=500.0, chiusure=lineare(100, 102, 24))
    assert lontano["vicinanza"] < SE.QUASI and not SE.quasi_segnale(lontano)
    fuori = caso("FORZA USA", ora="17:10", chiusure=lineare(100, 106, 20))
    assert fuori["vicinanza"] == 0 and not SE.quasi_segnale(fuori)         # fuori dalla fascia oraria
    assert not SE.quasi_segnale(caso("FORZA USA", volume=1240.0, chiusure=lineare(100, 107, 20) + lineare(107, 101, 4)))          # sotto il VWAP
    # una scansione dopo l'altra: per ogni titolo il momento con lo score più alto, e solo i migliori 6
    st, v = NT.stato_vuoto(GIORNO), caso("FORZA USA", volume=1240.0)
    SE.tieni_ombre(st, [dict(v, score=50.0), dict(caso("FORZA USA"), ticker="SEGNALE")], "dal vivo")
    assert list(st["ombre"]) == ["TEST LONG"] and st["ombre"]["TEST LONG"]["score"] == 50 and st["ombre"]["TEST LONG"]["inviato"] == "ombra"
    assert st["ombre"]["TEST LONG"]["motivo"] == "volume relativo 1,24 (serve almeno 1,25)" and st["ombre"]["TEST LONG"]["stop"]
    SE.tieni_ombre(st, [dict(v, score=49.0)], "dal vivo")
    assert st["ombre"]["TEST LONG"]["score"] == 50
    SE.tieni_ombre(st, [dict(v, score=51.0)] + [dict(v, ticker=f"T{i}", score=40.0 + i) for i in range(8)], "dal vivo")
    assert [r["score"] for r in st["ombre"].values()] == [51, 47, 46, 45, 44, 43] and len(st["ombre"]) == SE.OMBRE_IN_MEMORIA
    NT.salva_stato(st)
    assert NT.carica_stato(GIORNO)["ombre"] == json.loads(json.dumps(st["ombre"])) and NT.carica_stato(GIORNO + dt.timedelta(days=1))["ombre"] == {}
    azzera_memoria()


def test_shadow_trades():
    """I 3 scartati con lo score più alto si verificano come segnali veri: si raccontano nel report, ma non muovono nessun parametro."""
    fermato = riga_inviata(ticker="F1", inviato="no", score="72", motivo="settore contrario: SMH (semiconduttori) −0,80% dall'apertura")
    basso = riga_inviata(ticker="F2", inviato="no", score="40", motivo="settore contrario")
    ieri_ = riga_inviata(ticker="IERI", inviato="no", score="99", data="2026-11-17")
    righe = [riga_inviata(ticker="VERO"), fermato, basso, ieri_]
    vicini = [ombra("O1", 60), ombra("O2", 61.5), ombra("O3", 59), ombra("F1", 80), ombra("VERO", 90)]
    scelti = DT.scegli_ombre(righe, vicini, GIORNO)
    assert [r["ticker"] for r in scelti] == ["F1", "O2", "O1"] and scelti[0] is fermato          # chi è già nel registro non si conta due volte
    assert [r["ticker"] for r in righe] == ["VERO", "F1", "F2", "IERI", "O2", "O1"] and [r["inviato"] for r in righe[4:]] == ["ombra"] * 2
    assert DT.scegli_ombre(righe, vicini, GIORNO) == scelti and len(righe) == 6                   # allenamento rifatto: stessa scelta, nessun doppione
    # l'esito si calcola candela per candela come per i segnali
    B = barre(100.0, lineare(100, 106, 24) + lineare(106, 120, 54))
    assert DT.verifica(righe, ora("2026-11-18 22:30"), pesi(), FontePiatta(B), SILENZIO) == 6
    assert all(r["esito"] == "TARGET" and r["netto_pct"] > 0 for r in scelti)
    assert [r["ticker"] for r in DT.casi_unici(righe, lambda r: r["data"] == GIORNO.isoformat())] == ["F1", "F2", "VERO"]          # le ombre restano fuori dall'apprendimento
    assert DT.bilancio(scelti)[:2] == (3, 3)                               # ma nel bilancio degli scartati ci sono
    W = pesi()
    male = [dict(ombra(f"X{i}"), esito="STOP", netto_pct="-5", netto_leva_pct="-10", netto_r="-1", causa="breakout") for i in range(30)]
    assert DT.penalita(W, male, GIORNO) == [] and DT.correggi(W, male, GIORNO) == ([], []) and W["appresi"] == pesi()["appresi"]
    esiti = ((dict(esito="TARGET", netto_leva_pct="3"), "filtro TROPPO TIMIDO, avrebbe guadagnato"), (dict(esito="STOP", netto_leva_pct="-3"), "filtro PROVVIDENZIALE, avrebbe perso"),
             (dict(esito="CHIUSURA", netto_leva_pct="0"), "filtro PROVVIDENZIALE, avrebbe perso"), (dict(esito="NON ESEGUITO"), "non sarebbe entrato: nessuna differenza"),
             (dict(esito="ANNULLATO"), "non sarebbe entrato: nessuna differenza"), (dict(esito=""), "non ancora verificabile"),
             (dict(esito="TARGET", netto_leva_pct="3", motivo="segnali in pausa dal 18/11/2026 alle 09:20, si riparte con /riprendi"), "occasione persa per la pausa"))
    for k, atteso in esiti:
        assert DT.verdetto({**ombra(), "leva": "2", **k}) == atteso, k
    # nel report: che cosa mancava, come sarebbe andata, il verdetto
    r = {**ombra("O9", 62.44, ora="17:35"), "esito": "STOP", "netto_leva_pct": "-13.8", "leva": "2"}
    assert DT.riga_ombra(1, r) == ("1) 17:35 O9 LEVA LONG, score 62,4, regola FORZA USA. Scartato perché: volume relativo 1,24 (serve almeno 1,25) → STOP, netto −6,90% senza leva: "
                                   "filtro PROVVIDENZIALE, avrebbe perso")
    assert DT.riga_ombra(2, ombra("O8")).endswith("→ esito da verificare: non ancora verificabile")
    t = DT.report(GIORNO, righe, pesi(), [], [], ombre=scelti)
    assert "SHADOW TRADES, I 3 QUASI-SEGNALI SCARTATI PER POCO\n1) 17:30 F1 LEVA LONG" in t and "Tutti gli scartati degli ultimi 60 giorni: 4 casi chiusi, in guadagno netto 4" in t, t
    assert "⚡ AZIONI INTRADAY A LEVA: 1 segnale inviato\n" in t and "Casi osservati ma non inviati (2)" in t


def test_un_titolo_partito_non_e_scartato():
    """Fermato da un filtro alle 16:30 e partito alle 16:45, o partito e poi fermato: è un'operazione sola, quella inviata. Non finisce tra gli
    osservati, tra gli shadow trades o tra le occasioni mancate."""
    azzera_memoria()
    chiuso = dict(esito="TARGET", ora_ingresso="16:50", prezzo_ingresso="106", data_uscita=GIORNO.isoformat(), ora_uscita="18:00", prezzo_uscita="108", mae_pct="0.2", mfe_pct="2",
                  leva="2", netto_r="1.0")
    prima = riga_inviata(ticker="CAT", ora="16:30", inviato="no", score="69.5", motivo="settore contrario", netto_leva_pct="8", netto_eur="120", **chiuso)
    vero = riga_inviata(ticker="CAT", ora="16:45", score="73.8", netto_leva_pct="4", netto_eur="60", **chiuso)
    altro = riga_inviata(ticker="CAT", ora="16:35", lato="SHORT", inviato="no", score="66", motivo="settore contrario", netto_leva_pct="-4", netto_eur="-60", **chiuso)
    ieri_ = dict(prima, data="2026-11-17")
    righe = [prima, vero, altro, ieri_]
    assert DT.casi_unici(righe) == [ieri_, altro, vero] and DT.scartati(righe) == [altro, ieri_]          # l'altra direzione e gli altri giorni restano
    assert DT.casi_unici([prima, dict(prima, ora="16:40")]) == [prima]                               # senza un invio vale il primo
    scelti = DT.scegli_ombre(righe, [ombra("CAT", 90), ombra("O1", 60)], GIORNO)
    assert [(r["ticker"], r["lato"]) for r in scelti] == [("CAT", "SHORT"), ("O1", "LONG")]
    t = DT.report(GIORNO, righe, pesi(), [], [], ombre=scelti)
    assert "⚡ AZIONI INTRADAY A LEVA: 1 segnale inviato\n" in t and "Casi osservati ma non inviati (1): 1 caso chiuso, in guadagno netto 0" in t
    assert "Tutti gli scartati degli ultimi 60 giorni: 2 casi chiusi, in guadagno netto 1" in t and "Segnali sulle azioni inviati negli ultimi 60 giorni: 1 caso chiuso, in guadagno netto 1" in t
    assert "non sono stati inviati: 1\n- 16:35 CAT LEVA SHORT" in DT.riassunto_simulazione(righe, GIORNO, pesi())
    # volume minimo 1,50 imparato: CMI fermata alle 16:30 e partita alle 16:35 non è un'occasione mancata, le altre due sì
    W = pesi()
    W["appresi"]["rvol_min"] = 1.5
    perse = [riga_inviata(ticker=x, ora="16:30", inviato="no", score="84", rvol="1.32", motivo="volume minimo dell'allenamento: 1,32 < 1,50", netto_leva_pct="4", **chiuso)
             for x in ("CMI", "A", "B")]
    assert DT.occasioni_mancate(DT.casi_unici(perse), W, "rvol_min", 1.25, 0) == (3, 6.0, 3)
    partita = riga_inviata(ticker="CMI", ora="16:35", score="86", rvol="1.55", netto_leva_pct="4", **chiuso)
    assert DT.occasioni_mancate(DT.casi_unici(perse + [partita]), W, "rvol_min", 1.25, 0) == (2, 4.0, 2)

    # dopo l'invio lo stesso titolo nella stessa direzione non aggiunge righe al registro, qualunque filtro lo fermi
    class F:
        notizie = staticmethod(lambda *a: [])
    st, W, aperti = NT.stato_vuoto(GIORNO), pesi(), {"US": 1}
    giro = lambda v: SE._avvisa(F, st, [v], W, aperti, v["ora"], FX, "dal vivo", SILENZIO)          # noqa: E731
    v, fermo = avviso(classe="MODERATO", osservabile=True), avviso(segnale=False, osservabile=True)
    assert [r["inviato"] for r in giro(dict(v, veto=[], blocchi=[]))] == ["sì"] and giro(dict(fermo, veto=[], blocchi=["settore contrario"])) == [] and st["osservati"] == {}
    st["pausa"] = "dal 18/11/2026 alle 17:32"
    assert giro(dict(v, classe="FORTE", veto=[], blocchi=[])) == [] and st["osservati"] == {}             # nemmeno la conferma FORTE fermata dalla pausa
    st["pausa"] = None
    assert [r["inviato"] for r in giro(dict(fermo, ticker="ALTRO", veto=[], blocchi=["settore contrario"]))] == ["no"] and list(st["osservati"]) == ["ALTRO LONG"]
    assert giro(dict(fermo, ticker="ALTRO", veto=[], blocchi=["settore contrario"])) == []                # un caso osservato resta una riga sola
    azzera_memoria()


def test_registro_di_90_sedute():
    """predictions_log.csv tiene le ultime 90 sedute; un investimento conta dal giorno in cui è stato venduto."""
    g, sedute = GIORNO, [GIORNO]
    while len(sedute) < 91:
        g -= dt.timedelta(days=1)
        if CE.giorno_di_borsa(g):
            sedute.append(g)
    righe = [{"ticker": str(i), "data": d.isoformat()} for i, d in enumerate(sedute)]
    assert [r["ticker"] for r in DT.sfoltisci(righe, GIORNO)] == [str(i) for i in range(90)]          # la 91ª seduta, contando oggi, esce
    assert (sedute[89], sedute[90]) == (dt.date(2026, 7, 16), dt.date(2026, 7, 15)), sedute[89:]          # 18 settimane da 5 sedute
    lungo = {"ticker": "L", "data": "2025-11-03", "data_uscita": sedute[89].isoformat()}
    assert DT.sfoltisci([lungo, dict(lungo, data_uscita=sedute[90].isoformat()), dict(lungo, data_uscita="")], GIORNO) == [lungo]
    assert DT.sfoltisci(righe, GIORNO + dt.timedelta(days=3))[-1]["ticker"] == "87"                    # sabato: le sedute sono giovedì e venerdì più 88


def test_testi_degli_esiti():
    """Ogni esito in una riga, e i bilanci con la percentuale, l'intervallo di Wilson e il totale in euro."""
    r = perdita("volumi", n=40, netto_eur=-45.0, ora="17:30")
    DT.diagnosi(r)
    testa = "- 17:30 T40 LEVA LONG 2x, FORTE 94, regola FORZA USA: "
    assert DT.riga_esito(r, FX) == (testa + "ingresso $106,00 (~€100,95) alle 17:35 → CHIUSURA alle 22:00 a $104,60 (~€99,62). Netto −1,50% sul sottostante, "
                                    "−3,0% con la leva, −€45 (MAE −2,00%, MFE +1,00%) · esaurimento dei volumi")
    assert DT.riga_esito(dict(r, esito="NON ESEGUITO")) == testa + "NON ESEGUITO, il prezzo di ingresso non è stato raggiunto in tempo"
    assert DT.riga_esito(dict(r, esito="ANNULLATO")) == testa + "ANNULLATO prima dell'ingresso, prezzo dalla parte sbagliata del VWAP"
    assert DT.riga_esito(dict(r, esito="")) == testa + "da verificare" and DT.riga_esito(dict(r, esito="NON VERIFICABILE")) == testa + "NON VERIFICABILE"
    europea = DT.riga_esito(dict(r, ticker="SAP.DE", mercato="", valuta="", leva="", netto_eur="", causa=""), FX)
    assert europea == ("- 17:30 SAP.DE LEVA LONG, FORTE 94, regola FORZA USA: ingresso €106,00 alle 17:35 → CHIUSURA alle 22:00 a €104,60. "
                       "Netto −1,50% sul sottostante (MAE −2,00%, MFE +1,00%)")
    assert "ingresso 106,00 punti alle" in DT.riga_esito(dict(r, ticker="^GSPC"), FX) and DT.valuta_di({"ticker": "AAPL"}) == "USD" and DT.valuta_di({"mercato": "EU"}) == "EUR"
    righe = ([perdita("breakout", netto=2.0, n=i, netto_eur=60.0) for i in range(12)] + [perdita("volumi", netto=-1.0, n=i, netto_eur=-30.0) for i in range(12, 21)]
             + [perdita("volumi", netto=0.0, n=21, netto_eur="")])
    assert DT._riga_bilancio("Prova", righe) == "Prova: 22 casi chiusi, in guadagno netto 12 (54,5%, Wilson 95% 34,7-73,1%), in media +0,68% senza leva, totale +€450"
    assert DT._riga_bilancio("Prova", righe[:19]).endswith("in media +0,89% senza leva, totale +€510 · CAMPIONE INSUFFICIENTE (N < 20)")
    assert DT._riga_bilancio("Prova", []) == "Prova: nessun caso chiuso"


# ---------------------------------------------------------------- conto di prova da €10.000

def chiusa_intraday(ticker="UNO", o="17:35", netto_leva=10.0, quota=15, leva=2, data="2026-11-18", uscita="22:00"):
    return dict(perdita("breakout"), ticker=ticker, data=data, ora_ingresso=o, netto_leva_pct=netto_leva, quota_pct=str(quota), leva=str(leva),
                data_uscita=data, ora_uscita=uscita)


def test_conto_di_prova():
    """€10.000 virtuali dal primo giorno: acquisti, vendite, intraday una volta sola, mai più soldi di quelli che ci sono."""
    azzera_memoria()
    P = PP.carica()
    assert P["attivato_il"] is None and PP.saldo(P, []) == 10000                # senza data non si attiva
    P = PP.carica(GIORNO)
    assert P["attivato_il"] == "2026-11-18"
    p = posizione(importo_eur=0.0)
    p["importo_eur"] = PP.importo(P, [], 15)
    assert p["importo_eur"] == 1500.0
    PP.compra(P, p)
    assert P["liquidita"] == 8500 and PP.saldo(P, [p]) == 10000 and PP.importo(P, [p], 15) == 1500
    p["risultato_eur"] = 300.0
    assert PP.saldo(P, [p]) == 10300 and PP.importo(P, [p], 15) == 1545 and PP.importo(dict(P, liquidita=700.0), [p], 15) == 375      # 15% del saldo
    assert PP.importo(dict(P, liquidita=100.0), [p], 15) == 100 and PP.importo(dict(P, liquidita=0.0), [p], 15) == 0       # al massimo la liquidità
    # intraday: 15% del saldo con la leva dell'avviso; le stesse righe non si contano due volte; prima dell'avvio non contano
    a, b = chiusa_intraday("UNO"), chiusa_intraday("DUE", o="17:40", netto_leva=-5.0, quota=8)
    prima = chiusa_intraday("PRIMA", data="2026-11-17")
    assert PP.chiudi_intraday(P, [p], [prima, a, b], GIORNO) == 2 and PP.chiudi_intraday(P, [p], [prima, a, b], GIORNO) == 0
    assert a["netto_eur"] == round(10300 * 0.15 * 0.10, 2) == 154.5 and b["netto_eur"] == round(10300 * 0.08 * -0.05, 2)
    assert P["liquidita"] == round(8500 + 154.5 - 41.2, 2) and [o["ticker"] for o in P["operazioni"]] == ["UNO", "DUE"]
    # due operazioni insieme con poca liquidità: la seconda usa solo quello che resta; se la prima è già chiusa, tutto
    for seconda, atteso in (("18:00", 500.0), ("22:10", 1500.0)):
        Q = dict(PP.carica(GIORNO), liquidita=2000.0)
        soldi = posizione(importo_eur=8000.0)
        x, y = chiusa_intraday("X", o="17:35", netto_leva=0.0, uscita="22:00"), chiusa_intraday("Y", o=seconda, netto_leva=1.0, uscita="22:20")
        PP.chiudi_intraday(Q, [soldi], [x, y], GIORNO)
        assert [o["investito_eur"] for o in Q["operazioni"]] == [1500.0, atteso]
    # vendita: tornano importo e risultato; senza il cambio vale il rendimento del titolo
    PP.vendi(P, dict(p, rend_pct=20.0), ora("2026-11-18 18:30"))
    assert P["liquidita"] == round(8500 + 154.5 - 41.2 + 1800, 2) and P["operazioni"][-1]["netto_eur"] == 300 and P["operazioni"][-1]["dal"] == "2026-11-02 18:30"
    Q = dict(PP.carica(GIORNO), liquidita=0.0)
    PP.vendi(Q, posizione(risultato_eur=None, rend_pct=-4.0), ora("2026-11-18 18:30"))
    assert Q["liquidita"] == 1440
    # riassunto: saldo, settimana, perdita massima, confronto con l'S&P 500 in euro
    PP.segna_riferimento(P, 5000.0, FX)
    PP.segna_riferimento(P, 9999.0, FX)                                    # vale solo la prima volta
    P["andamento"] = [["2026-11-18", 12000.0], ["2026-11-25", 9000.0]]
    PP.segna_saldo(P, [], dt.date(2026, 11, 26))
    PP.segna_saldo(P, [], dt.date(2026, 11, 26))
    assert len(P["andamento"]) == 3
    r = PP.riassunto(P, [], dt.date(2026, 11, 26), 5500.0, {"valore": 1.10})
    assert abs(r["saldo"] - 10413.3) < 1e-9 and abs(r["rend_pct"] - 4.133) < 1e-9 and abs(r["perdita_massima_pct"] + 25) < 1e-9
    assert abs(r["settimana_eur"] - (10413.3 - 12000)) < 1e-6 and abs(r["da_ieri_eur"] - 1413.3) < 1e-6
    assert abs(r["sp500_eur_pct"] - (5500 / 1.10 / (5000 / 1.05) * 100 - 100)) < 1e-9
    assert r["motori"]["intraday"] == {"chiuse": 2, "in_guadagno": 1, "netto_eur": 113.3} and r["motori"]["lungo termine"]["chiuse"] == 1
    altre = [dict(P["operazioni"][0], netto_eur=x) for x in (1.0, 2.0, 3.0, -7.5, 0.0)]
    assert PP.riassunto(dict(P, operazioni=altre), [], GIORNO)["motori"]["intraday"] == {"chiuse": 5, "in_guadagno": 3, "netto_eur": -1.5}
    assert PP.riassunto(P, [], GIORNO)["oggi"] == {"intraday": 113.3, "ogni ora": 0, "lungo termine": 300.0} and PP.riassunto(P, [], GIORNO)["sp500_eur_pct"] is None
    # lo stesso indice alla stessa ora può arrivare dai due motori: sono due operazioni diverse, contate una volta ciascuna
    Q, uno = PP.carica(GIORNO), chiusa_intraday("ES=F")
    due = dict(uno, motore="ogni ora", quota_pct="8")
    assert PP.chiudi_intraday(Q, [], [uno, due], GIORNO) == 2 and PP.chiudi_intraday(Q, [], [uno, due], GIORNO) == 0
    assert [(o["motore"], o["investito_eur"]) for o in Q["operazioni"]] == [("intraday", 1500.0), ("ogni ora", 800.0)]
    assert PP.riassunto(Q, [], GIORNO)["oggi"] == {"intraday": 150.0, "ogni ora": 80.0, "lungo termine": 0}
    PP.salva(P)
    assert PP.carica(dt.date(2026, 12, 1)) == P                            # la data di avvio non cambia più
    # le commissioni dei due ordini: tolte da ogni operazione, tranne quelle senza più liquidità, mai aperte
    Q, uno = dict(PP.carica(GIORNO), liquidita=10000.0, operazioni=[]), chiusa_intraday("UNO")
    PP.chiudi_intraday(Q, [], [uno], GIORNO, 1.98)
    assert uno["netto_eur"] == 148.02 == Q["operazioni"][0]["netto_eur"] and Q["liquidita"] == 10148.02
    Q = dict(PP.carica(GIORNO), liquidita=0.0, operazioni=[])
    PP.chiudi_intraday(Q, [posizione(importo_eur=9000.0)], [chiusa_intraday("UNO")], GIORNO, 1.98)
    assert Q["operazioni"][0]["netto_eur"] == Q["liquidita"] == 0
    PP.vendi(Q, posizione(risultato_eur=None, rend_pct=-4.0, commissioni_eur=1.98), ora("2026-11-18 18:30"))
    assert Q["liquidita"] == 1438.02 and Q["operazioni"][-1]["netto_eur"] == -61.98
    azzera_memoria()


# ---------------------------------------------------------------- investimenti di lungo termine

VALUTA_DI = {"US": "USD", "EU": "EUR", "L": "GBP", "SW": "CHF", "TO": "CAD", "T": "JPY", "HK": "HKD", "AX": "AUD", "ST": "SEK", "CO": "DKK", "OL": "NOK"}
UN_EURO = {"GBP": 0.85, "CHF": 0.95, "SEK": 11.0, "DKK": 7.46, "NOK": 11.5, "CAD": 1.5, "JPY": 180.0, "HKD": 8.2, "AUD": 1.6}
SERA = ora("2026-11-18 16:45")                # il primo controllo con Wall Street e l'Europa aperte insieme
MATTINA = ora("2026-11-18 09:45")
CALENDARI = {}


def onda(su=1.3, giu=-0.9, n=300, da=50.0, fine=()):
    """Chiusure che alternano un giorno in rialzo e uno in calo (in %), poi le variazioni di `fine`."""
    passi = [su if i % 2 == 0 else giu for i in range(n - len(fine))] + list(fine)
    return da * np.cumprod(1 + np.array(passi) / 100)


def giorno_prima(sym, giorno):
    """L'ultima seduta conclusa prima di `giorno` sulla borsa del titolo."""
    giorno -= dt.timedelta(days=1)
    while not IE.seduta_di(sym, giorno):
        giorno -= dt.timedelta(days=1)
    return giorno


def storia(c, fino, sym="US", prezzo=None, alle=None, nome="Prova", volume=1e6, valuta=None):
    """Candele giornaliere (tutte uguali alla chiusura) fino alla seduta `fino` compresa, e i dati di testa con il prezzo di adesso.
    sym: un simbolo, che dà borsa e valuta, oppure "US" o "EU"."""
    sym = {"US": "X", "EU": "X.DE"}.get(sym, sym)
    b, chiave = IE.borsa_di(sym), (IE.borsa_di(sym).calendario, fino, len(c))
    if chiave not in CALENDARI:
        giorni = [fino]
        while len(giorni) < len(c):
            giorni.append(giorno_prima(sym, giorni[-1]))
        CALENDARI[chiave] = [int(IE.seduta_di(sym, g)[0].timestamp()) for g in giorni[::-1]]
    A = {k: np.array(c, float) for k in "ohlc"}
    A.update(t=np.array(CALENDARI[chiave], np.int64), v=np.full(len(c), volume) if np.isscalar(volume) else np.array(volume, float))
    fuso = {"US": "America/New_York", "EU": "Europe/Berlin"}.get(b.calendario, b.calendario)
    valuta = valuta or VALUTA_DI.get(b.calendario) or VALUTA_DI[sym.rpartition(".")[2] if "." in sym else next(k for k, x in IE.BORSE.items() if x is b)]
    return A, {"exchangeTimezoneName": fuso, "currency": valuta, "regularMarketPrice": float(c[-1] if prezzo is None else prezzo),
               "regularMarketTime": int((alle or ora(f"{fino} 21:00")).timestamp()), "longName": nome, "fullExchangeName": "Borsa di prova"}


BUONI = {"ricavi": 10.0, "utili": 20.0, "utile": 1e9, "periodo": "2026-09-30", "tipo": "trimestre"}


class FonteLunga:
    """I dati giornalieri sintetici di un controllo: titoli {simbolo: (settore, storia)}. Quelli con il punto nel simbolo, tranne i tedeschi,
    vengono dall'elenco mondiale. zone: le storie degli indici diverse dal solito (tutti sopra la media a 200 sedute)."""

    def __init__(self, sera, titoli, indice=None, conti=None, target=None, cambio=FX, zone=None, cambi=None):
        self.sera, self.fx, self.altri, self.finita = sera, cambio, UN_EURO if cambi is None else cambi, 0
        self.settori_, self.dati = {s: x[0] for s, x in titoli.items()}, {s: x[1] for s, x in titoli.items()}
        su = onda(0.5, -0.4, da=4000)
        self.dati.update({z: storia(su, giorno_prima(z, sera.date()), z, alle=sera) for z in IE.ZONE if z not in (zone or {})}, **(zone or {}))
        if indice:
            self.dati["^GSPC"] = indice
        self.conti, self.target = conti or {}, target or {}

    def universo(self, o):
        nomi = [s for s in self.settori_ if "." not in s or s.endswith(".DE")]
        return {"componenti": {"indici": {"sp500": [s for s in nomi if "." not in s], "dax": [s for s in nomi if "." in s]}},
                "settori": {s: self.settori_[s] + "|Prova" for s in nomi}}

    def mondo(self):
        return {"titoli": {s: [f"Mondo {s}", x + "|Prova", "FR0000000000" if s.endswith(".PA") else f"XX{s}"] for s, x in self.settori_.items()
                           if "." in s and not s.endswith(".DE")}, "isin": {"AAA": "US000000AAA0"}}

    def giornaliere(self, simboli):
        return {s: self.dati[s] for s in simboli if s in self.dati}

    def crescita(self, simboli):
        return {s: self.conti.get(s, BUONI) for s in simboli if self.conti.get(s, BUONI)}

    def analisti(self, sym):
        t = self.target.get(sym, 1.4)
        return t and {"target": self.dati[sym][1]["regularMarketPrice"] * t, "numero": 20, "fonte": "prova"}

    def settori(self, U, simboli):
        pass

    def fine(self):
        self.finita += 1

    def cambio(self, o):
        return self.fx

    def cambi(self, valute):
        return {v: {"valore": x, "ts": int(self.sera.timestamp())} for v, x in self.altri.items() if v in valute}


def paniere(sera, **scelte):
    """Titoli in tendenza, dal più forte al più debole; quello tedesco ha già la candela di oggi, a metà seduta."""
    out = {}
    for i, (s, settore) in enumerate((("AAA", "Technology"), ("BBB", "Technology"), ("CCC", "Technology"), ("DDD", "Energy"),
                                      ("EEE.DE", "Industrials"), ("FFF", "Healthcare"), ("GGG", "Utilities"))):
        oggi = sera.date() if "." in s and IE.seduta_di(s, sera.date()) else giorno_prima(s, sera.date())
        out[s] = (settore, storia(scelte.get(s, onda(1.40 - 0.02 * i)), oggi, s, alle=sera, nome=f"Società {s}"))
    return out


def saltato(sera, sym="JJJ", pct=9.0, volte=6.0, settore="Healthcare", alle=None, fino=None, calma=(0.3, -0.2), **k):
    """Un titolo tranquillo con un balzo nell'ultima seduta conclusa: (settore, storia)."""
    fino, v = fino or giorno_prima(sym, sera.date()), np.full(300, 1e6)
    v[-1] = volte * 1e6
    return settore, storia(onda(*calma, fine=[pct]), fino, sym, alle=alle or sera, volume=v, nome=f"Balzo {sym}", **k)


def esamina(F, o=SERA, **k):
    """(balzi, tendenza) dell'esame tecnico sui dati di una FonteLunga: solo i simboli."""
    indici = {z: (q["date"], q["c"]) for z in IE.ZONE if z in F.dati and (q := IE.quadro(*F.dati[z], z, o))}
    return tuple([x["ticker"] for x in elenco] for elenco in IE.candidati(F.universo(o), F.mondo(), F.dati, indici, o, **k))


def isin_valido(x):
    """Due lettere, nove caratteri e la cifra di controllo giusta."""
    cifre = "".join(str(int(c, 36)) for c in x)
    somma = sum(sum(divmod(int(c) * (1 + i % 2), 10)) for i, c in enumerate(reversed(cifre)))
    return bool(re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}\d", x)) and somma % 10 == 0


def test_borse_del_mondo():
    """Ogni titolo ha la sua borsa e i suoi orari: si compra e si vende solo a un prezzo di oggi."""
    assert [IE.borsa_di(s).paese for s in ("AAPL", "BRK-B", "SAP.DE", "7203.T", "0700.HK", "BHP.AX", "SHEL.L", "NESN.SW", "RY.TO", "^HSI", "^GSPC")] == [
        "Stati Uniti", "Stati Uniti", "Germania", "Giappone", "Cina e Hong Kong", "Australia", "Regno Unito", "Svizzera", "Canada", "Cina e Hong Kong", "Stati Uniti"]
    assert IE.borsa_di("PETR4.SA") is None and IE.borsa_di("^VIX") is None and {b.indice for b in IE.BORSE.values()} == set(IE.ZONE)
    orari = lambda s, g="2026-11-18": [f"{x.astimezone(R):%H:%M}" for x in IE.seduta_di(s, dt.date.fromisoformat(g))]          # noqa: E731  di Roma
    assert [orari(s) for s in ("AAPL", "SAP.DE", "SHEL.L", "NESN.SW", "VOLV-B.ST", "NOVO-B.CO", "EQNR.OL", "RY.TO", "7203.T", "0700.HK", "BHP.AX")] == [
        ["15:30", "22:00"], ["09:00", "17:30"], ["09:00", "17:30"], ["09:00", "17:30"], ["09:00", "17:30"], ["09:00", "17:00"], ["09:00", "16:30"], ["15:30", "22:00"],
        ["01:00", "07:30"], ["02:30", "09:10"], ["00:00", "06:12"]]
    assert orari("7203.T", "2026-07-15") == ["02:00", "08:30"] and orari("AAPL", "2026-03-16") == ["14:30", "21:00"]          # ora legale, anche sfasata
    assert IE.seduta_di("7203.T", dt.date(2026, 11, 21)) is None and IE.seduta_di("AAPL", dt.date(2026, 11, 26)) is None is not IE.seduta_di("RY.TO", dt.date(2026, 11, 26))
    # si può operare? Dai 45 minuti dopo l'apertura alla chiusura; l'Asia al prezzo di chiusura, per 4 ore; l'ultimo scambio deve essere di oggi
    casi = {"AAPL": (("09:45", False), ("16:14", False), ("16:15", True), ("21:59", True), ("22:00", False)), "SAP.DE": (("09:44", False), ("09:45", True), ("17:29", True), ("17:30", False)),
            "SHEL.L": (("09:44", False), ("09:45", True), ("17:45", False)), "RY.TO": (("15:45", False), ("16:45", True)), "7203.T": (("09:45", True), ("11:30", True), ("11:31", False)),
            "0700.HK": (("09:09", True), ("09:45", True), ("13:10", True), ("13:11", False)), "BHP.AX": (("09:45", True), ("10:12", True), ("10:45", False))}
    for s, prove in casi.items():
        for hhmm, atteso in prove:
            o = ora(f"2026-11-18 {hhmm}")
            fatto = min(o, IE.seduta_di(s, dt.date(2026, 11, 18))[1]).timestamp()
            assert IE.si_scambia(s, fatto, o) is atteso and not IE.si_scambia(s, fatto - 86400, o) and not IE.si_scambia(s, None, o), (s, hhmm)
    # il prossimo controllo utile: salta le ore di borsa chiusa, il fine settimana e i giorni in cui Scalable è chiusa
    for s, o, atteso in (("AAPL", "2026-11-18 09:45", "18 16:45"), ("AAPL", "2026-11-18 16:40", "18 16:45"), ("AAPL", "2026-11-18 16:45", "18 17:45"), ("AAPL", "2026-11-18 21:45", "19 16:45"),
                         ("AAPL", "2026-11-20 21:50", "23 16:45"), ("7203.T", "2026-11-18 11:45", "19 09:45"), ("SAP.DE", "2026-11-18 09:30", "18 09:45"), ("AAPL", "2026-12-23 21:45", "28 16:45"),
                         ("SAP.DE", "2026-12-29 17:45", "30 09:45"), ("AAPL", "2026-12-30 09:45", "04 16:45"), ("BHP.AX", "2026-07-15 10:45", "15 11:45")):
        assert f"{IE.prossimo_controllo(s, ora(o)):%d %H:%M}" == atteso, (s, o, IE.prossimo_controllo(s, ora(o)))
    with Sostituisci(IE, si_scambia=lambda *a: False):
        assert IE.prossimo_controllo("AAPL", SERA) is None
    assert [IE.fra_sedute(s, GIORNO, 20) for s in ("AAPL", "SAP.DE", "7203.T")] == ["2026-12-17", "2026-12-16", "2026-12-16"] and IE.fra_sedute("AAPL", GIORNO, 1) == "2026-11-19"


def test_elenco_mondiale():
    """world_universe.json è integro: borse conosciute, nomi e settori, ISIN con la cifra di controllo giusta; i costi stimati seguono l'ISIN."""
    M = MD.carica_mondo()
    assert 350 <= len(M["titoli"]) <= 450 and all(len(x) == 3 and x[0].strip() for x in M["titoli"].values()) and all(IE.borsa_di(s) and "." in s for s in M["titoli"])
    settori = {x[1].partition("|")[0] for x in M["titoli"].values()} - {""}
    assert settori <= {x[0] for x in MD.SETTORI["US"]} and sum(1 for x in M["titoli"].values() if not x[1] or not x[2]) <= 3, settori
    codici = [x[2] for x in M["titoli"].values() if x[2]]
    assert all(isin_valido(x) for x in codici + list(M["isin"].values())) and len(codici) == len(set(codici)) and len(M["isin"]) > 500
    assert isin_valido("US0378331005") and not isin_valido("US0378331006") and not isin_valido("US037833100")
    per_zona = [IE.borsa_di(s).indice for s in M["titoli"]]
    assert set(per_zona) == set(IE.ZONE) - {"^GSPC"} and min(per_zona.count(z) for z in set(per_zona)) >= 15
    assert (IE.isin_di(M, "AAPL"), IE.isin_di(M, "7203.T"), IE.isin_di(M, "NIENTE")) == ("US0378331005", "JP3633400001", "")
    assert [IE.costo_pct(v, i) for v, i in (("USD", "US0378331005"), ("EUR", "DE0007164600"), ("EUR", "FR0000121014"), ("EUR", "IT0003132476"), ("EUR", "ES0113900J37"),
                                            ("JPY", "JP3633400001"), ("GBP", ""), ("USD", None))] == [0.2, 0.2, 0.6, 0.4, 0.4, 0.6, 0.6, 0.2]
    U = {"componenti": {"indici": {"sp500": ["AAPL", "MSFT"], "nasdaq100": ["AAPL"], "dax": ["SAP.DE"], "eurostoxx50": ["SAP.DE", "MC.PA"], "stoxx600": ["ALTRO.DE"]}}}
    tutti = IE.titoli_del_mondo(U, {"titoli": {"7203.T": [], "IGNOTO.SA": []}})
    assert tutti == ["AAPL", "MSFT", "SAP.DE", "MC.PA", "7203.T"] and IE.titoli_del_mondo({}, {"titoli": {}}) == []


def test_condizioni_di_acquisto():
    """Tendenza, forza relativa e RSI: basta che ne manchi una e non si compra."""
    buono = {"c": 100.0, "sma50": 95.0, "sma200": 90.0, "forza": 5.0, "rsi": 60.0}
    assert IE.acquisto_tecnico(buono)
    for k, v in (("c", 94.9), ("sma200", 95.1), ("forza", 0.0), ("forza", -3.0), ("rsi", 49.9), ("rsi", 68.1)):
        assert not IE.acquisto_tecnico(dict(buono, **{k: v})), (k, v)
    assert IE.acquisto_tecnico(dict(buono, rsi=50.0)) and IE.acquisto_tecnico(dict(buono, rsi=68.0)) and not IE.acquisto_tecnico(buono, 5.0)
    c = onda()
    m = IE.media_mobile(c, 50)
    assert np.isnan(m[48]) and abs(m[49] - c[:50].mean()) < 1e-9 and abs(m[-1] - c[-50:].mean()) < 1e-9
    assert abs(IE.rsi_serie(c)[-1] - MD.rsi14(c)) < 1e-9 and np.isnan(IE.rsi_serie(c)[13]) and IE.rsi_serie(lineare(1, 2, 30))[-1] == 100
    date = np.arange(300)
    I = IE.indicatori(c, date, (date, onda(0.5, -0.4)))
    s = onda(0.5, -0.4)
    assert abs(I["vol"][-1] - np.log(c[-63:] / c[-64:-1]).std()) < 1e-12 and np.isnan(I["forza"][62])
    assert abs(I["forza"][-1] - ((c[-1] / c[-64]) - (s[-1] / s[-64])) * 100) < 1e-9 and IE.acquisto_tecnico({k: v[-1] for k, v in I.items()})
    assert IE.target_stimato(100, 0.02) == 100 * (1 + 0.02 * 63 ** 0.5) and IE.target_stimato(100, 0.001) == 108 and IE.target_stimato(100, 0.02, 112.0) == 112


def test_misure_dei_balzi():
    """Di quante oscillazioni tipiche un titolo è salito più della sua zona, e con quante volte i volumi: gli stessi conti rifatti a mano."""
    c, d, v = onda(0.5, -0.4, fine=[4.0]), np.arange(300), 1000.0 + np.arange(300)
    v[-1] = 8000.0
    media = (d, np.r_[np.zeros(299), 0.01])                                # la zona è salita dell'1% nell'ultima seduta
    sigma, volume = IE.misure_balzo(d, c, v, media)
    r = c[1:] / c[:-1] - 1
    assert abs(sigma[-1] - 0.03 / r[-61:-1].std()) < 1e-6 and abs(volume[-1] - 8000 / v[-21:-1].mean()) < 1e-9          # la seduta del balzo non conta nella normalità
    assert (sigma[:60] == 0).all() and (volume[:20] == 0).all() and len(sigma) == len(volume) == 300
    v[-11:-1] = 0                                                          # volumi mancanti: la media è solo su quelli veri
    assert abs(IE.misure_balzo(d, c, v, media)[1][-1] - 8000 / v[-21:-11].mean()) < 1e-9
    fermo = IE.misure_balzo(d, np.r_[np.full(299, 50.0), 60.0], np.zeros(300), media)
    assert (fermo[0] == 0).all() and (fermo[1] == 0).all()                 # nessuna oscillazione o nessun volume: niente balzo, niente errori
    assert IE.balzo(5.0, 4.0) and not IE.balzo(4.99, 9.0) and not IE.balzo(9.0, 3.99)
    assert np.allclose(IE.rendimenti(np.array([100.0, 110, 300, 100, 99])), [0, 0.1, 0, 0, -0.01]) and list(IE.rendimenti(np.array([100.0, 39.0]))) == [0, 0]
    # la media della zona: ogni giorno conta solo chi ha scambiato
    date, m = IE.media_della_zona([(np.array([1, 2, 3]), np.array([100.0, 110, 121])), (np.array([1, 3, 4]), np.array([50.0, 49, 49]))])
    assert list(date) == [2, 3, 4] and np.allclose(m, [0.1, (0.1 - 0.02) / 2, 0]) and [list(x) for x in IE.media_della_zona([])] == [[0], [0]]
    s1, _ = IE.misure_balzo(np.array(d) + 1, c, v, (np.array([5]), np.array([0.5])))          # date fuori da quelle della media: vale la più vicina
    assert abs(s1[-1] - (0.04 - 0.5) / r[-61:-1].std()) < 1e-6


def test_quadro_e_misure():
    """Quale candela conta come conclusa e quale prezzo è quello di adesso: sbagliarlo falserebbe acquisti e vendite."""
    oggi, ieri = dt.date(2026, 11, 18), dt.date(2026, 11, 17)
    c = onda(n=300)
    alle = lambda s: ora(f"2026-11-18 {s}")          # noqa: E731
    A, meta = storia(c, oggi, "EU", prezzo=c[-1] * 1.01, alle=alle("17:00"))
    q = IE.quadro(A, meta, "X.DE", alle("17:15"))                          # borsa aperta: la candela di oggi non è conclusa
    assert q["date"][-1] == ieri.toordinal() and q["c"][-1] == c[-2] and q["prezzo"] == c[-1] * 1.01 and q["viva"] and q["ts"] == alle("17:00").timestamp()
    assert IE.quadro(A, meta, "X.DE", alle("17:45"))["date"][-1] == ieri.toordinal()          # chiusa da 15 minuti: i dati sono ancora in ritardo
    q = IE.quadro(A, meta, "X.DE", alle("17:50"))
    assert q["date"][-1] == oggi.toordinal() and not q["viva"] and len(q["v"]) == len(q["c"]) == len(q["date"])
    rif = (np.array([g.toordinal() for g in MD.date_di(A, meta)]), onda(0.5, -0.4))
    ultima, adesso = IE.misure(q, rif)
    assert ultima == adesso and abs(ultima["rsi"] - MD.rsi14(c)) < 1e-9
    q = IE.quadro(A, meta, "X.DE", alle("17:15"))
    ultima, adesso = IE.misure(q, rif)
    assert abs(adesso["rsi"] - MD.rsi14(np.r_[c[:-1], q["prezzo"]])) < 1e-9 and adesso["c"] == q["prezzo"] and ultima["c"] == c[-2] and abs(ultima["rsi"] - MD.rsi14(c[:-1])) < 1e-9
    j = lambda g: rif[1][rif[0] == g][0]          # noqa: E731
    atteso = (q["prezzo"] / c[-64] - j(oggi.toordinal()) / j(int(rif[0][-64]))) * 100
    assert abs(adesso["forza"] - atteso) < 1e-9
    # ogni borsa ha il suo giorno: alle 9:45 di Roma Tokyo e Hong Kong hanno già chiuso, New York non ha ancora aperto
    for s, ultima, viva in (("7203.T", oggi, False), ("0700.HK", oggi, False), ("AAPL", ieri, False), ("SHEL.L", ieri, True)):
        q = IE.quadro(*storia(c, giorno_prima("AAPL", oggi) if s == "AAPL" else oggi, s, alle=min(alle("09:45"), IE.seduta_di(s, oggi if s != "AAPL" else ieri)[1])), s, alle("09:45"))
        assert q["date"][-1] == ultima.toordinal() and q["viva"] == viva, s
    assert IE.quadro(*storia(c, oggi, "0700.HK", alle=alle("09:10")), "0700.HK", alle("09:29"))["viva"]          # Hong Kong ha chiuso da 19 minuti
    # la domenica vale il venerdì; una chiusura fuori dal minimo o dal massimo del giorno torna dentro; le date doppie si tolgono
    q = IE.quadro(*storia(c, dt.date(2026, 11, 20), alle=ora("2026-11-20 22:00")), "X", ora("2026-11-22 18:00"))
    assert q["date"][-1] == dt.date(2026, 11, 20).toordinal() and not q["viva"]
    A, meta = storia(c, ieri, prezzo=c[-1], alle=SERA)
    A["c"][-1], A["c"][-2] = c[-1] * 1.3, c[-2] * 0.8
    q = IE.quadro(A, meta, "X", SERA)
    assert q["c"][-1] == c[-1] and q["c"][-2] == c[-2]
    doppia = {k: np.r_[v, v[-1]] for k, v in storia(c, ieri)[0].items()}
    assert len(IE.quadro(doppia, meta, "X", SERA)["c"]) == 300
    # storico corto, prezzo assurdo, dati di testa mancanti o del futuro, borsa sconosciuta
    assert IE.quadro(*storia(onda(n=200), ieri), "X", SERA) is None and IE.quadro(*storia(onda(n=201), ieri), "X", SERA) is not None
    assert IE.quadro(*storia(c, ieri, prezzo=c[-1] * 1.6), "X", SERA) is None and IE.quadro(*storia(c, ieri, prezzo=c[-1] * 0.6), "X", SERA) is None
    assert IE.quadro(*storia(c, ieri), "X.SA", SERA) is None and IE.quadro({"t": np.array([])}, {}, "X", SERA) is None
    for k, v in (("regularMarketTime", 0), ("regularMarketTime", int(SERA.timestamp()) + 7200), ("regularMarketPrice", 0)):
        A, meta = storia(c, ieri, prezzo=c[-1] * 1.02, alle=SERA)
        q = IE.quadro(A, dict(meta, **{k: v}), "X", SERA)
        assert q["prezzo"] == c[-1] and q["ts"] is None and not q["viva"], k
    # l'ultima chiusura è di martedì ma il prezzo è fermo a lunedì sera: vale la chiusura, e con quel prezzo non si compra né si vende
    q = IE.quadro(*storia(c, ieri, prezzo=c[-1] * 1.02, alle=ora("2026-11-16 22:00")), "X", SERA)
    assert q["prezzo"] == c[-1] and q["ts"] is None and not q["viva"] and not IE.si_scambia("X", q["ts"], SERA)
    q = IE.quadro(*storia(c, ieri, prezzo=c[-1] * 1.02, alle=ora("2026-11-17 22:00")), "X", SERA)          # di martedì sera: è buono, ma non è di oggi
    assert q["prezzo"] == c[-1] * 1.02 and q["ts"] == ora("2026-11-17 22:00").timestamp() and not q["viva"] and not IE.si_scambia("X", q["ts"], SERA)
    assert IE.in_euro(10.0, "EUR", None) == 10 and IE.in_euro(10.5, "USD", FX) == 10 and IE.in_euro(10.0, "USD", None) is None and IE.in_euro(10.0, "GBP", FX) is None
    assert IE.in_euro(360.0, "JPY", dict(FX, altri={"JPY": {"valore": 180.0, "ts": 0}})) == 2


def test_candele_mancanti():
    """La mattina Yahoo lascia vuota la candela di ieri: si completa con l'ultimo prezzo o con la chiusura precedente, mai con un valore vecchio."""
    lun, mar, mer = (dt.date(2026, 11, g) for g in (16, 17, 18))
    t = lambda g, s="X.DE": int(IE.seduta_di(s, g)[0].timestamp())          # noqa: E731
    c = onda(0.7, -0.5, n=230)
    base = lambda fino, vuote, quando, prezzo=None: (lambda A, m: (A, dict(m, vuote=vuote)))(*storia(c, fino, "EU", prezzo=prezzo, alle=ora(quando)))          # noqa: E731
    log, chieste, cercate = [], [], []

    def prova(serie, precedenti=None, barre=None, adesso="2026-11-18 09:45"):
        """La storia completata di un titolo solo, con le risposte di Yahoo che dico io."""
        log.clear(), chieste.clear(), cercate.clear()
        dati = IE.completa({"X.DE": serie}, lambda k: chieste.append(k) or precedenti or {}, lambda s, x: cercate.append((s, x)) or barre, log.append, ora(adesso).timestamp())
        return dati["X.DE"][0]
    # prima dell'apertura l'ultimo scambio è di ieri: la chiusura di ieri è l'ultimo prezzo
    A = prova(base(lun, [(t(mar), 700.0)], "2026-11-17 17:35", c[-1] * 1.01))
    assert [A[k][-1] for k in "ohlcv"] == [c[-1] * 1.01] * 4 + [700.0] and A["t"][-1] == t(mar) and A["t"].dtype == np.int64 and len(A["c"]) == 231 and not chieste and not cercate
    assert log == ["candele mancanti su Yahoo: 1, chiusura recuperata per 1"]
    # a borsa aperta: la chiusura precedente
    A = prova(base(lun, [(t(mar), 700.0)], "2026-11-18 09:30", c[-1] * 1.05), {"X.DE": c[-1] * 1.02})
    assert A["c"][-1] == c[-1] * 1.02 and chieste == [["X.DE"]] and not cercate and list(A["c"][:-1]) == list(c)
    # la chiusura precedente è vecchia (uguale a una delle ultime 5) o manca: l'ultimo scambio di quel giorno
    for vecchia in (c[-1], c[-5], c[-3] * (1 + 5e-6), None, 0):
        A = prova(base(lun, [(t(mar), 700.0)], "2026-11-18 09:30", c[-1] * 1.05), {"X.DE": vecchia}, c[-1] * 1.03)
        assert A["c"][-1] == c[-1] * 1.03 and cercate == [("X.DE", t(mar))], vecchia
    assert prova(base(lun, [(t(mar), 700.0)], "2026-11-18 09:30"), {"X.DE": c[-6]})["c"][-1] == c[-6] and not cercate          # una di 6 sedute fa può essere un caso
    # il prezzo è ancora quello di lunedì (l'S&P 500 del 23 dicembre 2026): martedì si prende dalle barre, senza chiedere la chiusura precedente
    A = prova(base(lun, [(t(mar), 0)], "2026-11-16 17:35", c[-1]), {"X.DE": c[-1] * 1.05}, c[-1] * 1.004)
    assert A["c"][-1] == c[-1] * 1.004 and A["t"][-1] == t(mar) and cercate == [("X.DE", t(mar))] and not chieste
    assert len(prova(base(lun, [(t(mar), 0)], "2026-11-16 17:35", c[-1]))["c"]) == 230 and cercate          # niente barre: resta mancante
    # nessuna risposta, o un prezzo assurdo: la candela resta mancante
    for precedente, barre in ((None, None), (c[-1] * 3, None), (c[-1] * 0.3, None)):
        assert len(prova(base(lun, [(t(mar), 700.0)], "2026-11-18 09:30", c[-1]), {"X.DE": precedente}, barre)["c"]) == 230
    assert log == ["candele mancanti su Yahoo: 1, chiusura recuperata per 0"]
    # due giorni mancanti: quello prima dell'ultimo scambio dalla chiusura precedente, l'altro dalle barre; e l'ordine resta giusto
    A = prova(base(dt.date(2026, 11, 13), [(t(lun), 1.0), (t(mar), 2.0)], "2026-11-18 09:30"), {"X.DE": c[-1] * 1.02}, c[-1] * 0.99)
    assert list(A["c"][-2:]) == [c[-1] * 0.99, c[-1] * 1.02] and list(A["t"][-2:]) == [t(lun), t(mar)] and list(A["v"][-2:]) == [1.0, 2.0] and cercate == [("X.DE", t(lun))]
    # la candela di oggi già piena resta l'ultima; un giorno che c'è già, o di domani, non è una candela mancante
    oggi = storia(c, mer, "EU", alle=ora("2026-11-18 10:00"))
    buco = {k: np.delete(v, -2) for k, v in oggi[0].items()}
    A = prova((buco, dict(oggi[1], vuote=[(t(mar), 5.0)])), {"X.DE": c[-2] * 1.001})
    assert list(A["c"]) == [*c[:-2], c[-2] * 1.001, c[-1]] and list(np.diff(A["t"]) > 0) == [True] * 229
    assert len(prova(base(mar, [(t(mar) + 60, 5.0)], "2026-11-18 09:30"))["c"]) == len(prova(base(mar, [(t(mer), 5.0)], "2026-11-17 17:35"), adesso="2026-11-18 08:55")["c"]) == 230 and log == []
    for m in ({"vuote": []}, {"vuote": [(t(mar), 1.0)], "regularMarketTime": 0}):          # niente da completare o ora sconosciuta
        assert len(prova((lambda A, x: (A, dict(x, **m)))(*storia(c, lun, "EU")))["c"]) == 230
    # le due richieste a Yahoo
    url = []
    risposta = {"spark": {"result": [{"symbol": "^HSI", "response": [{"meta": {"chartPreviousClose": 24000.5}}]}, {"symbol": "A", "response": [{"meta": {}}]}]}}
    with Sostituisci(MD, http=lambda u, **k: url.append(u) or json.dumps(risposta).encode()):
        assert IE.chiusure_precedenti(["^HSI", "A"] + [f"T{i}" for i in range(19)]) == {"^HSI": 24000.5, "A": None}
    assert len(url) == 2 and sorted(u.count("%2C") + 1 for u in url) == [1, 20] and any("symbols=%5EHSI%2CA%2CT0" in u and u.endswith("&range=1d&interval=1d") for u in url), url
    a, b = (int(ora(s).timestamp()) for s in ("2026-11-17 17:25", "2026-11-18 09:05"))
    with Sostituisci(MD, grafico=lambda *x: ({"t": np.array([a - 300, a, b]), "c": np.array([10.0, 11.0, 12.0])}, {"exchangeTimezoneName": "Europe/Berlin"})):
        assert [IE.chiusura_dalle_barre("X.DE", t(g)) for g in (lun, mar, mer)] == [None, 11.0, 12.0]
    # nel grafico giornaliero le candele senza prezzi vanno a parte, con il loro volume
    q = {"open": [1.0, 2.0, None], "high": [1.0, 2.0, None], "low": [1.0, 2.0, None], "close": [1.0, None, None], "volume": [9, 8, None]}
    with Sostituisci(MD, http=lambda *a, **k: json.dumps({"chart": {"result": [{"timestamp": [10, 20, 30], "indicators": {"quote": [q]}, "meta": {}}]}}).encode()):
        A, m = MD.grafico("X", "2y", "1d")
        assert list(A["t"]) == [10] and m["vuote"] == [(20, 8), (30, 0)] and "vuote" not in MD.grafico("X", "1d", "5m")[1]


def test_dati_di_adesso():
    """La fonte vera: Londra passa da pence a sterline; conti e target si chiedono una volta al giorno; le altre valute hanno il loro cambio."""
    A, m = storia(onda(n=230), dt.date(2026, 11, 17), "SHEL.L", prezzo=3000.0, valuta="GBp")
    B, n = IE.in_sterline(A, m)
    assert n["currency"] == "GBP" and n["scala"] == 100 and n["regularMarketPrice"] == 30 and m["currency"] == "GBp" and all(np.allclose(B[k], A[k] / 100) for k in "ohlc")
    assert (B["v"] == A["v"]).all() and (B["t"] == A["t"]).all() and IE.in_sterline(A, dict(m, currency="GBP"))[0] is A and IE.in_sterline(A, dict(m, currency="ZAc"))[1]["scala"] == 1
    azzera_memoria()
    chieste, F = [], IE.Fonte(SILENZIO)
    with Sostituisci(IE, crescita=lambda s: chieste.append(s) or (None if s == "VUOTO" else dict(BUONI)), analisti=lambda s: chieste.append(f"{s}?") or (None if s == "VUOTO" else {"target": 9.0})), \
            Sostituisci(MD, aggiorna_componenti=lambda U, g, log: chieste.append("indici") or U.update(componenti={"data": g.isoformat()})), \
            Sostituisci(MD, aggiorna_settori=lambda U, simboli, log: U.setdefault("settori", {}).update({s: "Energy|Oil" for s in simboli})):
        F.universo(SERA)
        assert set(F.crescita(["A", "VUOTO"])) == {"A"} and F.analisti("A") == {"target": 9.0} and F.analisti("VUOTO") is None
        F.fine()
        F = IE.Fonte(SILENZIO)                                             # un'ora dopo, in un altro processo: si chiede solo quello che mancava
        F.universo(SERA + dt.timedelta(hours=1))
        U = {"settori": {"B": "Technology|x"}}
        F.settori(U, ["A"])
        assert set(F.crescita(["A", "VUOTO", "B"])) == {"A", "B"} and F.analisti("A") == {"target": 9.0} and F.analisti("VUOTO") is None and U["settori"] == {"A": "Energy|Oil", "B": "Technology|x"}
        assert sorted(chieste) == ["A", "A?", "B", "VUOTO", "VUOTO", "VUOTO?", "VUOTO?", "indici"], chieste
        F.fine()
        F = IE.Fonte(SILENZIO)                                             # il giorno dopo si ricomincia
        F.universo(SERA + dt.timedelta(days=1))
        assert set(F.crescita(["A"])) == {"A"} and chieste[-2:] == ["indici", "A"]
    assert set(IE.Fonte(SILENZIO).mondo()) >= {"titoli", "isin"}
    with Sostituisci(MD, grafico=lambda s, *a: storia(onda(n=230), dt.date(2026, 11, 17), "SHEL.L", prezzo=3000.0, valuta="GBp") if s == "SHEL.L" else 1 / 0):
        d = IE.Fonte(SILENZIO).giornaliere(["SHEL.L", "ROTTO"])
        assert list(d) == ["SHEL.L"] and d["SHEL.L"][1]["regularMarketPrice"] == 30
    with Sostituisci(MD, prezzo_vivo=lambda s: {"valore": 180.0, "ts": 5, "fonte": "Yahoo"} if s == "EURJPY=X" else 1 / 0):
        assert IE.Fonte(SILENZIO).cambi(("JPY", "GBP")) == {"JPY": {"valore": 180.0, "ts": 5}}
    # i cambi salvati: se la fonte non risponde vale l'ultimo, ma non oltre 4 giorni
    adesso = int(SERA.timestamp())
    S = {"cambio": dict(FX, ts=adesso - 3600, altri={"JPY": {"valore": 179.0, "ts": adesso - 86400}, "GBP": {"valore": 0.8, "ts": adesso - 5 * 86400}, "CHF": {"valore": 1.0, "ts": adesso - 60}})}
    x = IE.aggiorna_cambi(S, lambda o: None, {"CHF": {"valore": 0.95, "ts": adesso}}, SERA, SILENZIO)
    assert x is S["cambio"] and x["valore"] == 1.05 and x["altri"] == {"JPY": {"valore": 179.0, "ts": adesso - 86400}, "CHF": {"valore": 0.95, "ts": adesso}}
    assert IE.aggiorna_cambi({}, lambda o: None, {}, SERA, SILENZIO) == {"altri": {}}
    azzera_memoria()


def test_regole_di_vendita():
    """Take profit, stop dinamico e stop strutturale: ognuno con la sua soglia esatta, e nient'altro. Gli stop guardano le chiusure."""
    p = {"ingresso": 100.0, "stop": 92.0, "target": 120.0, "massimo": 100.0}
    vendi = lambda prezzo=105.0, chiusura=105.0, sma=95.0, rsi=60.0, **k: IE.motivo_vendita(dict(p, **k), prezzo, chiusura, sma, rsi)      # noqa: E731
    assert vendi() is None and vendi(rsi=78.0) is None
    assert vendi(prezzo=120.0) == vendi(prezzo=125.0) == ("TAKE PROFIT", "target raggiunto") and vendi(prezzo=119.99) is None
    assert vendi(rsi=78.1) == ("TAKE PROFIT", "ipercomprato estremo: RSI 14 a 78,1, sopra 78")
    assert IE.stop_dinamico(100, 107.99) is None and abs(IE.stop_dinamico(100, 108.0) - 103.68) < 1e-9
    assert vendi(massimo=107.9, chiusura=103.0) is None                    # mai arrivato a +8%: lo stop dinamico non c'è
    assert vendi(massimo=112.0, chiusura=107.53) is None and vendi(massimo=112.0, chiusura=107.52)[0] == "TRAILING STOP"
    assert vendi(massimo=112.0, chiusura=107.0)[1] == "protezione del guadagno: ultima chiusura del 4,5% sotto il massimo raggiunto"
    assert vendi(massimo=112.0, prezzo=90.0, chiusura=108.0) is None       # crollato in giornata, ma la chiusura no: si aspetta
    assert vendi(chiusura=94.9) == ("STOP-LOSS STRUTTURALE", "ultima chiusura giornaliera sotto la SMA 50") and vendi(chiusura=95.0) is None
    assert vendi(chiusura=91.9, sma=80.0) == ("STOP-LOSS STRUTTURALE", "ultima chiusura giornaliera sotto lo stop iniziale")
    assert vendi(prezzo=90.0) is None


def test_selezione():
    """L'esame tecnico su tutte le borse e la scelta finale: ordine, zone, limiti per motivo, settore e paese, società doppie, target mancanti."""
    prima = giorno_prima("AAA", SERA.date())
    F = FonteLunga(SERA, dict(paniere(SERA), JJJ=saltato(SERA), KKK=saltato(SERA, "KKK", 12.0), **{"1111.T": ("Energy", storia(onda(1.6), GIORNO, "1111.T", alle=ora("2026-11-18 07:30")))}))
    assert esamina(F) == (["KKK", "JJJ"], ["1111.T", "AAA", "BBB", "CCC", "DDD", "EEE.DE", "FFF", "GGG"])
    # balzi: soglie esatte, e solo nell'ultima seduta conclusa della zona
    for k, atteso in ((dict(volte=4.0), True), (dict(volte=3.99), False), (dict(pct=0.6), True), (dict(pct=0.5), False), (dict(pct=-9.0), False)):          # la zona scende dello 0,7%
        assert ("JJJ" in esamina(FonteLunga(SERA, dict(paniere(SERA), JJJ=saltato(SERA, **k))))[0]) is atteso, k
    assert esamina(FonteLunga(SERA, dict(paniere(SERA), JJJ=saltato(SERA, fino=giorno_prima("JJJ", prima)))))[0] == []          # l'altro ieri: tardi
    assert esamina(F, ora("2026-11-19 16:45"))[0] == ["KKK", "JJJ"] and esamina(F, ora("2026-11-30 16:45")) == ([], [])          # storie ferme da più di 5 giorni: fuori
    # la zona sotto la media ferma la tendenza, non i balzi
    giu = storia(onda(0.5, -0.4, da=4000, fine=[-9.0]), prima, alle=SERA)
    assert esamina(FonteLunga(SERA, F_TITOLI := {s: (F.settori_[s], F.dati[s]) for s in F.settori_}, indice=giu)) == (["KKK", "JJJ"], ["1111.T", "EEE.DE"])
    assert esamina(FonteLunga(SERA, F_TITOLI, zone={"^N225": storia(onda(0.5, -0.4, da=4000, fine=[-9.0]), GIORNO, "^N225")}))[1][0] == "AAA"
    sp = F.dati["^GSPC"][0]["c"]
    sopra = (sp[-1] / sp[-200:].mean() - 1) * 100
    assert esamina(F, margine_pct=sopra + 0.01)[1] == [] and "AAA" in esamina(F, margine_pct=sopra - 0.01)[1]
    del (G := FonteLunga(SERA, F_TITOLI)).dati["^STOXX50E"]                # senza l'indice della zona niente acquisti in tendenza lì
    assert "EEE.DE" not in esamina(G)[1] and "AAA" in esamina(G)[1]
    # la forza minima chiesta dall'allenamento; ieri a posto e adesso sotto la SMA 50: fuori; una valuta sconosciuta: fuori
    assert esamina(F, forza_min=18)[1] == ["1111.T"]
    cede = FonteLunga(SERA, dict(paniere(SERA), AAA=("Technology", storia(onda(1.40), prima, prezzo=onda(1.40)[-1] * 0.93, alle=SERA))))
    assert "AAA" not in esamina(cede)[1] and "BBB" in esamina(cede)[1]
    F.dati["BBB"][1]["currency"], F.dati["CCC"][1]["currency"] = "BRL", None
    assert esamina(F)[1] == ["1111.T", "AAA", "DDD", "EEE.DE", "FFF", "GGG"]
    # il nome: da Yahoo, poi dall'elenco mondiale o da quello degli indici
    for s, chiavi in (("AAA", ("longName",)), ("DDD", ("longName", "shortName")), ("1111.T", ("longName", "shortName"))):
        F.dati[s][1].update(shortName=f"Breve {s}")
        for k in chiavi:
            del F.dati[s][1][k]
    indici = {z: (q["date"], q["c"]) for z in IE.ZONE if (q := IE.quadro(*F.dati[z], z, SERA))}
    U = dict(F.universo(SERA), nomi={"DDD": "Dagli Indici"})
    with Sostituisci(MD, nome_di=lambda U, s: U["nomi"][s]):
        assert {x["ticker"]: x["nome"] for x in IE.candidati(U, F.mondo(), F.dati, indici, SERA)[1][:3]} == {"1111.T": "Mondo 1111.T", "AAA": "Breve AAA", "DDD": "Dagli Indici"}
    # la scelta: prima i balzi; al massimo 3 per motivo, 2 per settore, uno per paese fuori dagli Stati Uniti
    q = {"prezzo": 100.0}
    alto = lambda i, **k: dict(dict(ticker=f"T{i}", nome=f"Nome {i}", isin=f"I{i}", paese="Stati Uniti", tipo="tendenza", scala=1, q=q, m={"vol": 0.02}), **k)          # noqa: E731
    G = FonteLunga(SERA, {})
    G.settori_ = {f"T{i}": f"Settore {i}" for i in range(12)}
    G.dati = {f"T{i}": (None, {"regularMarketPrice": 100.0}) for i in range(12)}
    U = G.universo(SERA)
    scelti = lambda salti=(), tendenza=(), attivi=(), venduti=(), quanti=5, U=U: [x["ticker"] for x in IE.scegli(G, U, list(salti), list(tendenza), list(attivi), list(venduti), quanti, SILENZIO)[0]]  # noqa: E731
    tanti, salti = [alto(i) for i in range(6)], [alto(i, tipo="balzo") for i in range(6, 11)]
    assert scelti(salti, tanti) == ["T6", "T7", "T8", "T0", "T1", "T2"][:5] and scelti(salti, tanti, quanti=2) == ["T6", "T7"] and scelti([], tanti, quanti=1) == ["T0"]
    gia = lambda tipo, n, **k: [dict({"ticker": f"A{i}", "nome": f"Attivo {i}", "isin": "", "settore": f"S{i}", "paese": "Stati Uniti", "tipo": tipo}, **k) for i in range(n)]          # noqa: E731
    assert scelti(salti, tanti, gia("balzo", 2)) == ["T6", "T0", "T1", "T2"] and scelti(salti, tanti, gia("tendenza", 3)) == ["T6", "T7", "T8"] == scelti(salti, tanti, gia(None, 3))
    assert scelti([], tanti, gia("tendenza", 2, settore="Settore 0")) == ["T1"] and scelti([], tanti, gia("balzo", 2, settore="Settore 0")) == ["T0", "T1", "T2"]
    stesso = dict(U, settori={f"T{i}": "Energy|x" for i in range(12)})
    assert scelti([], tanti, U=stesso) == ["T0", "T1"] and scelti(salti, U=stesso) == ["T6", "T7", "T8"]
    fuori = [alto(0, paese="Giappone"), alto(1, paese="Giappone"), alto(2, paese="Francia"), alto(3)]
    assert scelti([], fuori) == ["T0", "T2", "T3"] and scelti([], fuori, gia("tendenza", 1, paese="Francia")) == ["T0", "T3"]
    # mai la stessa società due volte: per simbolo, nome o ISIN, tra gli attivi, tra i venduti di oggi e tra i due motivi di acquisto
    for k, atteso in (({"ticker": "T0"}, ["T1"]), ({"nome": "NOME 0"}, ["T1"]), ({"isin": "I0"}, ["T1"]), ({"nome": "Nome"}, ["T0"]), ({"isin": ""}, ["T0"])):
        assert scelti([], tanti, gia("balzo", 1, **k), quanti=1) == scelti([], tanti, venduti=gia("balzo", 1, **k), quanti=1) == atteso, k
        assert scelti([alto(i, tipo="balzo") for i in (0, 1)], [], gia("tendenza", 1, **k), quanti=1) == atteso, k
    assert scelti([alto(0, tipo="balzo")], tanti, quanti=2) == ["T0", "T1"] and scelti([], [alto(0), alto(1, nome="Nome 0"), alto(2, isin="I0"), alto(3)]) == ["T0", "T3"]
    # conti in crescita e target degli analisti: dopo 8 titoli di fila senza target la fonte è ferma e ci si ferma
    tutti = [alto(i) for i in range(12)]
    G.target = {f"T{i}": None for i in range(12)}
    assert IE.scegli(G, U, [], tutti, [], [], 5, SILENZIO) == ([], [f"T{i}" for i in range(8)])
    G.target = {f"T{i}": None for i in range(7)}
    presi, senza = IE.scegli(G, U, [], tutti, [], [], 5, SILENZIO)
    assert [x["ticker"] for x in presi] == ["T7", "T8", "T9"] and senza == [f"T{i}" for i in range(7)]
    G.target = {"T0": 1.0799, "T1": 1.0801, "T2": 3.01, "T3": 0.29}
    assert scelti([], tanti[:4]) == ["T1"]
    assert IE.scegli(G, U, [], tanti[1:2], [], [], 1, SILENZIO)[0][0]["target"] == 100 * 1.0801          # mai oltre il target degli analisti
    G.target, G.conti = {}, {"T0": dict(BUONI, ricavi=0.0), "T1": dict(BUONI, utili=-0.1), "T2": dict(BUONI, utile=-1.0), "T3": None}
    assert scelti([], tanti) == ["T4", "T5"]
    G.conti = {}
    for t, atteso in ((3000.0, 30.0), (30.0, 30.0)):                       # Londra: il target degli analisti in pence o già in sterline
        with Sostituisci(G, analisti=lambda s: {"target": t, "numero": 1, "fonte": "prova"}):
            assert IE.scegli(G, U, [], [alto(0, scala=100, q={"prezzo": 25.0})], [], [], 1, SILENZIO)[0][0]["analisti"]["target"] == atteso
    with Sostituisci(G, crescita=lambda k: 1 / 0):                         # senza un posto libero, o senza titoli, i conti non si chiedono
        assert scelti([], tanti, gia("tendenza", 3)) == scelti([], []) == [] and scelti(salti, tanti, quanti=2) == ["T6", "T7"]
    with Sostituisci(IE, REGOLE=dict(IE.REGOLE, candidati_max=2, analisti_max=1)):
        G.target = {"T0": 1.05}
        assert scelti([], tanti) == []


def test_controllo_acquisti():
    """Il controllo di ogni ora: compra i più forti che passano tutto, li salva, rispetta i limiti e non ripete niente."""
    azzera_memoria()
    log, prima = [], giorno_prima("AAA", SERA.date())
    senza_utili, debole = dict(BUONI, utile=-1.0, utili=5.0), dict(BUONI, ricavi=-0.1)
    F = FonteLunga(SERA, dict(paniere(SERA), ROSSO=("Energy", storia(onda(1.5), prima, alle=SERA)), CALO=("Energy", storia(onda(1.48), prima, alle=SERA)),
                              TRISTE=("Energy", storia(onda(1.46), prima, alle=SERA)), IGNOTO=("Energy", storia(onda(1.44), prima, alle=SERA)),
                              GIU=("Energy", storia(onda(0.9, -1.0), prima, alle=SERA)), CORTO=("Energy", storia(onda(1.6, n=150), prima, alle=SERA))),
                   conti={"ROSSO": senza_utili, "CALO": debole}, target={"TRISTE": 1.05, "IGNOTO": None})
    assert IE.controllo(SERA, F, log.append) == 0 and F.finita == 1
    S, P, testi = IE.carica(), PP.carica(), messaggi(log)
    assert "titoli controllati: 13; balzi dell'ultima seduta: nessuno; in tendenza: 11" in log and float(re.search(r"controllo completato in ([\d.]+) s", log[-1]).group(1)) < 60
    assert [p["ticker"] for p in S["attivi"]] == ["AAA", "BBB"] and len(testi) == 2 and all(t.startswith(NT.LUNGO + " -> ACQUISTO AZIONE\nCOMPRA (TENDENZA): ") for t in testi)
    p, c = S["attivi"][0], F.dati["AAA"][0]["c"]
    assert p["data_ingresso"] == "2026-11-18" and p["prezzo_ingresso"] == round(c[-1], 4) == p["massimo"] and p["prezzo_ingresso_eur"] == round(c[-1] / 1.05, 4)
    assert p["stop"] == round(np.r_[c, c[-1]][-50:].mean(), 4) and p["target"] > p["prezzo_ingresso"] * 1.08 and p["limite"] == round(c[-1] * 1.01, 4) and p["quota_pct"] == 15
    sp = F.dati["^GSPC"][0]["c"]
    assert p["cambio_ingresso"] == 1.05 and p["margine_sp200"] == round((sp[-1] / sp[-200:].mean() - 1) * 100, 2) and abs(p["target_analisti"] / p["prezzo_ingresso"] - 1.4) < 1e-5
    assert (p["tipo"], p["isin"], p["paese"], p["costo_pct"], p["scala"], p["balzo"], p["uscita"], p["data_rif"]) == ("tendenza", "US000000AAA0", "Stati Uniti", 0.2, 1, None, None, "2026-11-17")
    assert "adesso" not in p and p["chiusura_rif"] == round(c[-1], 4) and p["stop_eur"] == round(p["stop"] / 1.05, 4)
    assert p["importo_eur"] == 1500 and P["liquidita"] == 7000 and P["attivato_il"] == "2026-11-18" and P["riferimento"]["cambio"] == 1.05
    assert S["ultimo_controllo"] == "2026-11-18T16:45" and S["in_attesa"] == [] and any("target degli analisti non disponibile, quindi niente acquisto: IGNOTO" in r for r in log)
    assert set(S["zone"]) == set(IE.ZONE) and all(z["compra"] and z["dal"] == "2026-11-18" and z["margine_pct"] == 0 for z in S["zone"].values())
    assert S["zone"]["^GSPC"]["scarto_pct"] == p["margine_sp200"] and S["cambio"]["altri"]["JPY"]["valore"] == 180
    for pezzo in ("COMPRA (TENDENZA): AAA · Società AAA (Borsa di prova, Stati Uniti, USD) · Technology", "Prezzo di Acquisto: $", "(~€", "Ordine Limite non oltre $", "ISIN US000000AAA0",
                  "Stop-Loss strutturale: $", "la SMA 50 di oggi", "Target stimato a 1-3 mesi: $", "Quota: 15% del conto. Su un conto di €10.000 sono €1.500",
                  "ricavi +10,0% e utili +20,0% sull'anno prima (trimestre chiuso il 30/09/2026)", "target medio di 20 analisti",
                  f"in guadagno il {NT.num(IE.PROVA['tendenza']['in_guadagno_pct'], 1)}%"):
        assert pezzo in testi[0], (pezzo, testi[0])
    # la stessa ora non si ripete; al controllo dopo il limite di 2 acquisti al giorno ferma la ricerca, anche se uno è già stato venduto
    assert CE.controllo_dovuto(SERA, S["ultimo_controllo"]) is None and CE.azioni_per(SERA, CE.gia_fatto(SERA.date()))[0] == ["scansione"]
    o, log = ora("2026-11-18 17:45"), []
    assert IE.controllo(o, FonteLunga(o, paniere(SERA)), log.append) == 0 and messaggi(log) == [] and any("2 investimenti attivi su 5, comprati oggi 2: nessun nuovo acquisto" in r for r in log)
    S, P = IE.carica(), PP.carica()
    S["venduti"], S["attivi"] = [{"ticker": "BBB", "nome": "Società BBB", "isin": "", "settore": "Technology", "data_ingresso": "2026-11-18", "il": "2026-11-18"}], S["attivi"][:1]
    IE.salva(S)
    PP.salva(dict(P, liquidita=8500.0))
    o, log = ora("2026-11-18 18:45"), []
    assert IE.controllo(o, FonteLunga(o, paniere(o)), log.append) == 0 and [p["ticker"] for p in IE.carica()["attivi"]] == ["AAA"] and any("comprati oggi 2" in r for r in log)
    # il giorno dopo ne entra uno solo: il terzo, poi la tendenza è al completo; e il venduto di ieri si può ricomprare
    o, log = ora("2026-11-19 16:45"), []
    assert IE.controllo(o, FonteLunga(o, paniere(o)), log.append) == 0
    assert [p["ticker"] for p in IE.carica()["attivi"]] == ["AAA", "BBB", "DDD"] and IE.carica()["venduti"] == []
    for quando, titoli in (("2026-11-20 16:45", ["AAA", "BBB", "DDD", "JJJ", "KKK"]), ("2026-11-23 16:45", ["AAA", "BBB", "DDD", "JJJ", "KKK"])):          # due posti restano per i balzi
        o, log = ora(quando), []
        assert IE.controllo(o, FonteLunga(o, dict(paniere(o), **{s: saltato(o, s) for s in ("JJJ", "KKK", "LLL")})), log.append) == 0
        assert [p["ticker"] for p in IE.carica()["attivi"]] == titoli, quando
    assert any("5 investimenti attivi su 5, comprati oggi 0: nessun nuovo acquisto" in r for r in log)
    assert 2300 < PP.carica()["liquidita"] < 2700                          # 5 × 15%: un quarto del conto resta per l'intraday
    # Scalable chiusa: niente; Yahoo dà meno di metà dei titoli: si riprova al giro dopo
    for quando in ("2026-12-25 16:45", "2026-12-24 16:45", "2026-12-30 14:00", "2026-11-18 07:29", "2026-11-18 23:00"):
        log = []
        assert IE.controllo(ora(quando), object(), log.append) == 0 and log == ["investimenti di lungo termine: Scalable Capital è chiusa, nessun controllo"], quando
    azzera_memoria()
    F = FonteLunga(SERA, paniere(SERA))
    for s in ("AAA", "BBB", "CCC", "DDD"):
        del F.dati[s]
    assert errore(IE.controllo, SERA, F, SILENZIO) == "storie giornaliere disponibili solo per 3 titoli su 7" and IE.carica()["ultimo_controllo"] is None
    del F.dati["^GSPC"]
    assert errore(IE.controllo, SERA, F, SILENZIO) == "storico dell'S&P 500 non disponibile"
    azzera_memoria()


def test_balzi():
    """Un balzo si compra il giorno dopo, prima dei titoli in tendenza e senza stop né target; si vende dopo 20 sedute, qualunque cosa succeda prima."""
    azzera_memoria()
    log, F = [], FonteLunga(SERA, dict(paniere(SERA), JJJ=saltato(SERA)))
    assert IE.controllo(SERA, F, log.append) == 0
    S, t = IE.carica(), messaggi(log)
    p, c = S["attivi"][0], F.dati["JJJ"][0]["c"]
    assert [x["ticker"] for x in S["attivi"]] == ["JJJ", "AAA"] and t[0].startswith(NT.LUNGO + " -> ACQUISTO AZIONE\nCOMPRA (BALZO): JJJ · Balzo JJJ (Borsa di prova, Stati Uniti, USD) · Healthcare")
    assert (p["tipo"], p["stop"], p["stop_eur"], p["target"], p["target_analisti"], p["uscita"], p["quota_pct"], p["importo_eur"]) == ("balzo", None, None, None, None, "2026-12-17", 15, 1500)
    assert p["balzo"]["giorno"] == "2026-11-17" and p["balzo"]["pct"] == 9.0 and p["balzo"]["volume"] == 6.0 and 25 < p["balzo"]["sigma"] < 40 and p["prezzo_ingresso"] == round(c[-1], 4)
    assert "+9,0% nella seduta del 17/11/2026" in t[0] and any("balzi dell'ultima seduta: JJJ; in tendenza: 7" in r for r in log)
    # crolla subito e resta sotto la SMA 50, oppure vola del 40% con l'RSI alle stelle: si tiene fino alla ventesima seduta
    giorni = [GIORNO]
    while len(giorni) < 22:
        giorni.append(next(g for i in range(1, 9) if IE.seduta_di("JJJ", g := giorni[-1] + dt.timedelta(days=i))))
    assert giorni[20].isoformat() == p["uscita"]
    for mossa in (-20.0, 40.0):
        for dopo in (1, 19, 20):                                           # quante sedute dopo quella dell'acquisto
            azzera_memoria()
            CE.scrivi_json(CE.INVESTIMENTI, {"attivi": [dict(p)]})
            PP.salva(dict(PP.carica(GIORNO), liquidita=8500.0))
            o, log = ora(f"{giorni[dopo]} 16:45"), []
            serie = storia(np.r_[c, c[-1] * (1 + mossa / 100) * np.ones(dopo)][-300:], giorni[dopo - 1], "JJJ", alle=o)
            assert IE.controllo(o, FonteLunga(o, {"JJJ": ("Healthcare", serie)}), log.append) == 0
            S, vende = IE.carica(), [t for t in messaggi(log) if "VENDI ORA" in t]
            assert (len(vende), len(S["attivi"])) == ((1, 0) if dopo == 20 else (0, 1)), (mossa, dopo, log)
            if dopo < 20:
                assert S["attivi"][0]["sedute"] == dopo and S["attivi"][0]["stop_dinamico"] is None and any("JJJ: " in r and "si tiene" in r for r in log)
        assert "FINE DELLE 20 SEDUTE: la regola dei balzi tiene il titolo 20 sedute e poi vende, in guadagno o in perdita" in vende[0]
        r = SE.leggi_registro()[0]
        assert (r["regola"], r["stop"], r["target"], r["esito"], r["motore"]) == ("BALZO", "", "", "FINE DELLE 20 SEDUTE", "lungo termine") and abs(float(r["netto_pct"]) - (mossa - 0.2)) < 0.01
        assert [x["ticker"] for x in S["venduti"]] == ["JJJ"] and S["venduti"][0]["il"] == "2026-12-17"
    # comprato a Tokyo alla chiusura del giorno del balzo: le 20 sedute si contano da quella dopo
    q = {"date": np.array([GIORNO.toordinal() + i for i in range(-3, 6)]), "c": np.arange(9.0)}
    assert IE.chiusure_dopo({"data_rif": "2026-11-18"}, q) == [4.0, 5.0, 6.0, 7.0, 8.0]
    azzera_memoria()


def test_attese_e_altre_valute():
    """A borsa chiusa un titolo scelto aspetta, con il posto occupato; in Asia si compra la mattina al prezzo di chiusura, nella valuta giusta."""
    azzera_memoria()
    prima, ieri = giorno_prima("AAA", GIORNO), ora("2026-11-17 22:00")
    titoli = {s: (x[0], storia(x[1][0]["c"], prima, s, alle=ieri, nome=f"Società {s}")) for s, x in paniere(MATTINA).items() if "." not in s}
    log = []
    assert IE.controllo(MATTINA, FonteLunga(MATTINA, titoli), log.append) == 0
    S = IE.carica()
    assert S["attivi"] == [] and messaggi(log) == [] and S["ultimo_controllo"] == "2026-11-18T09:45" and PP.carica()["liquidita"] == 10000
    assert S["in_attesa"] == [{"ticker": s, "nome": f"Società {s}", "paese": "Stati Uniti", "tipo": "tendenza", "dalle": "2026-11-18T16:45"} for s in ("AAA", "BBB")]
    assert any("AAA: scelto, ma la sua borsa è chiusa; si ricontrolla 18/11 alle 16:45" in r for r in log)
    assert "IN ATTESA CHE APRA LA LORO BORSA (non comprare prima del messaggio COMPRA): AAA · Società AAA (Stati Uniti) dalle 16:45 del 18/11" in NT.testo_stato(
        [], CONTO, NT.stato_vuoto(GIORNO), CE.MEMORIA_VUOTA, MATTINA, S["cambio"], 5, S["zone"], S["in_attesa"])
    # Tokyo ha chiuso alle 7:30: due titoli forti, uno per paese; il secondo posto resta per New York
    giappone = {s: ("Energy" if s[0] == "1" else "Utilities", storia(onda(x, da=3000), GIORNO, s, alle=ora("2026-11-18 07:30"), nome=f"Giapponese {s}")) for s, x in (("1111.T", 1.6), ("2222.T", 1.55))}
    F, log = FonteLunga(MATTINA, dict(titoli, **giappone)), []
    assert IE.controllo(MATTINA, F, log.append) == 0
    S, t = IE.carica(), messaggi(log)
    p, c = S["attivi"][0], giappone["1111.T"][1][0]["c"]
    assert len(t) == len(S["attivi"]) == 1 and [x["ticker"] for x in S["in_attesa"]] == ["AAA"] and "COMPRA (TENDENZA): 1111.T · Giapponese 1111.T (Borsa di prova, Giappone, JPY) · Energy" in t[0]
    assert (p["valuta"], p["cambio_ingresso"], p["costo_pct"], p["mercato"], p["isin"], p["data_rif"]) == ("JPY", 180.0, 0.6, "Giappone", "XX1111.T", "2026-11-18")
    assert p["prezzo_ingresso_eur"] == round(c[-1] / 180, 4) and f"{NT.num(c[-1], 2)} JPY (~{NT.euro(c[-1] / 180, False, 2)})" in t[0] and "Costi già contati: 0,60%" in t[0]
    # al controllo dopo: il rendimento comprende il cambio dello yen; se lo yen non c'è vale l'ultimo salvato
    for cambi, tasso in (({"JPY": 90.0}, 90.0), ({}, 180.0)):
        azzera_memoria()
        CE.scrivi_json(CE.INVESTIMENTI, {"attivi": [dict(p)], "cambio": dict(FX, altri={"JPY": {"valore": 180.0, "ts": int(MATTINA.timestamp())}})})
        o = ora("2026-11-18 10:45")
        assert IE.controllo(o, FonteLunga(o, giappone, cambi=cambi), SILENZIO) == 0
        x = IE.carica()["attivi"][0]
        assert x["cambio_ultimo"] == tasso and abs(x["rend_eur_pct"] - ((180 / tasso - 1) * 100 - 0.6)) < 0.01 and abs(x["rend_pct"] + 0.6) < 0.01
    # senza il cambio della sua valuta un titolo non si compra; con le borse degli Stati Uniti sotto la media il resto del mondo va avanti
    azzera_memoria()
    log = []
    assert IE.controllo(MATTINA, FonteLunga(MATTINA, giappone, cambi={}), log.append) == 0 and IE.carica()["attivi"] == [] and messaggi(log) == []
    giu = storia(onda(0.5, -0.4, da=4000, fine=[-9.0]), prima, alle=ieri)
    assert IE.controllo(MATTINA, FonteLunga(MATTINA, dict(titoli, **giappone), indice=giu), log.append) == 0
    S = IE.carica()
    assert [x["ticker"] for x in S["attivi"]] == ["1111.T"] and S["in_attesa"] == [] and S["in_pausa_dal"] is None and [k for k, z in S["zone"].items() if not z["compra"]] == ["^GSPC"]
    # una vendita scattata a borsa chiusa aspetta la riapertura; un titolo senza dati resta com'è
    azzera_memoria()
    CE.scrivi_json(CE.INVESTIMENTI, {"attivi": [posizione(chiusura_rif=100.0), posizione(ticker="SPARITO")]})
    c = onda() * 118 / onda()[-1]
    c[[g.isoformat() for g in MD.date_di(*storia(c, prima))].index("2026-10-30")] = 100.0
    log = []
    assert IE.controllo(MATTINA, FonteLunga(MATTINA, {"AZIONE": ("Technology", storia(c, prima, alle=ieri))}), log.append) == 0
    assert len(IE.carica()["attivi"]) == 2 and messaggi(log) == [] and any("TAKE PROFIT: target raggiunto (aspetto che la borsa riapra)" in r for r in log)
    assert any(r == "dati giornalieri non disponibili: SPARITO" for r in log) and any("SPARITO: prezzi mancanti o non credibili, resta com'è" in r for r in log)
    log = []
    assert IE.controllo(SERA, FonteLunga(SERA, {"AZIONE": ("Technology", storia(c, prima, alle=SERA))}), log.append) == 0
    assert [x["ticker"] for x in IE.carica()["attivi"]] == ["SPARITO"] and "TAKE PROFIT: target raggiunto\n" in messaggi(log)[0]
    azzera_memoria()


def con_posizione(sera, serie, fx=FX, indice=None, **k):
    """Un controllo con una sola posizione attiva; ritorna (codice, log, memoria, conto)."""
    azzera_memoria()
    if "chiusura_rif" not in k:                                            # la chiusura del 30 ottobre, come la salva il motore all'acquisto
        k["chiusura_rif"] = float(serie[0]["c"][[g.isoformat() for g in MD.date_di(*serie)].index("2026-10-30")])
    p, log = posizione(**k), []
    CE.scrivi_json(CE.INVESTIMENTI, {"attivi": [p]})
    PP.salva(dict(PP.carica(dt.date(2026, 11, 2)), liquidita=10000.0 - p["importo_eur"]))
    rc = IE.controllo(sera, FonteLunga(sera, {"AZIONE": ("Technology", serie)}, indice, cambio=fx), log.append)
    return rc, log, IE.carica(), PP.carica()


def test_controllo_vendite():
    """Le tre vendite della tendenza, con il risultato in euro nel registro e nel conto; il titolo venduto non si ricompra lo stesso giorno."""
    ieri, base = giorno_prima("AZIONE", SERA.date()), onda()
    base = base * 110 / base[-1]                                           # ultima chiusura 110, SMA 50 sotto
    sma50 = base[-50:].mean()
    dati = lambda prezzo, c=base: storia(c, ieri, prezzo=prezzo, alle=SERA)          # noqa: E731
    casi = (("TAKE PROFIT", dati(115.5), {}, "target raggiunto"),
            ("TRAILING STOP", dati(108.0, np.r_[base[:-1], 107.5]), {"massimo": 112.0}, "ultima chiusura del 4,0% sotto il massimo raggiunto"),
            ("STOP-LOSS STRUTTURALE", dati(91.0, np.r_[base[:-1] * 0.94, 90.0]), {}, "sotto la SMA 50"))
    for tipo, serie, extra, perche in casi:
        rc, log, S, P = con_posizione(SERA, serie, **extra)
        t, prezzo = messaggi(log), serie[1]["regularMarketPrice"]
        assert rc == 0 and S["attivi"] == [] and len(t) == 1 and t[0].startswith(NT.LUNGO + " -> VENDI ORA\nVENDI: AZIONE"), (tipo, log)
        assert f"{tipo}: " in t[0] and perche in t[0] and "(~€" in t[0]
        assert S["venduti"] == [{"ticker": "AZIONE", "nome": "Azione Inc.", "isin": "US0000000001", "settore": "Technology", "data_ingresso": "2026-11-02", "il": "2026-11-18"}]
        netto = (prezzo / 1.05 / 95.2381 - 1) * 100 - 0.2
        r = SE.leggi_registro()
        assert len(r) == 1 and r[0]["motore"] == "lungo termine" and r[0]["regola"] == "TREND E FORZA" and r[0]["esito"] == tipo and abs(float(r[0]["netto_eur"]) - 15 * netto) < 0.02
        assert abs(P["liquidita"] - (8500 + 1500 + 15 * netto)) < 0.02 and P["operazioni"][0]["motore"] == "lungo termine"
        dopo = [float(x) for x, g in zip(serie[0]["c"], MD.date_di(*serie)) if g > dt.date(2026, 10, 30)] + [prezzo]
        assert float(r[0]["rend_pct"]) == round((prezzo / 100 - 1) * 100, 3) and float(r[0]["netto_pct"]) == round((prezzo / 100 - 1) * 100 - 0.2, 3)
        assert float(r[0]["mae_pct"]) == round(max(0.0, 100 - min(dopo)), 3) and float(r[0]["mfe_pct"]) == round(max(0.0, max(dopo) - 100), 3)
        assert (r[0]["data"], r[0]["data_uscita"], r[0]["ora_uscita"], r[0]["prezzo_uscita"]) == ("2026-11-02", "2026-11-18", "16:45", str(prezzo))
    # RSI sopra 78 con il prezzo di adesso
    c = onda(1.0, -0.1)
    c = c * 110 / c[-1]
    rc, log, S, _ = con_posizione(SERA, dati(111.0, c), target=500.0, stop=50.0)
    assert S["attivi"] == [] and "TAKE PROFIT: ipercomprato estremo: RSI 14 a " in messaggi(log)[0]
    # niente da vendere: si tiene. Il massimo viene dalle chiusure dopo l'acquisto, non dal prezzo di adesso
    rc, log, S, _ = con_posizione(SERA, dati(112.0))
    p = S["attivi"][0]
    assert rc == 0 and p["massimo"] == round(base[-2], 4) < 111 and p["massimo_il"] == "2026-11-18" and p["ultimo_prezzo"] == 112 and p["sedute"] == 12
    assert p["stop_dinamico"] == round(p["massimo"] * 0.96, 4)
    assert abs(p["rend_pct"] - 11.8) < 1e-9 and p["sma50"] == round(sma50, 4) and not any("VENDI ORA" in x for x in messaggi(log))
    assert any("AZIONE: $112,00 (~€106,67), +11,80% in euro · si tiene" in r for r in log)
    c = base * 0.9                                                         # una chiusura alta di prima dell'acquisto non conta
    c[[g.isoformat() for g in MD.date_di(*dati(100.0))].index("2026-10-20")] = 150.0
    _, _, S, _ = con_posizione(SERA, dati(101.0, c), stop=10.0)
    assert S["attivi"][0]["massimo"] == 100.0
    # senza cambio resta il rendimento nella valuta del titolo; un titolo in euro non ha cambio
    p, e = posizione(), posizione(valuta="EUR", prezzo_ingresso_eur=100.0, costo_pct=0.6)
    IE._valorizza(p, 110.0, None, SERA)
    assert (p["rend_pct"], p["rend_eur_pct"], p["risultato_eur"], p["cambio_ultimo"], p["ultimo_prezzo_eur"]) == (9.8, None, None, None, None)
    IE._valorizza(p, 110.0, FX, SERA)
    IE._valorizza(e, 110.0, FX, SERA)
    assert (p["rend_eur_pct"], p["risultato_eur"], p["cambio_ultimo"]) == (9.8, 147.0, 1.05) and (e["rend_eur_pct"], e["risultato_eur"], e["cambio_ultimo"]) == (9.4, 141.0, None)
    e["commissioni_eur"] = 1.98                                            # i due ordini si tolgono dagli euro, non dalla percentuale
    IE._valorizza(e, 110.0, FX, SERA)
    assert (e["rend_eur_pct"], e["risultato_eur"]) == (9.4, 139.02)
    del e["costo_pct"]                                                     # una posizione aperta prima dei costi per titolo
    IE._valorizza(e, 110.0, FX, SERA)
    assert e["rend_eur_pct"] == 9.8 and IE._tipo({}) == "tendenza"
    # il guadagno del titolo mangiato dal cambio: +12% in dollari, ma l'euro è salito del 12%
    _, _, S, _ = con_posizione(SERA, dati(112.0), fx={"valore": 1.05 * 1.12, "ts": 0, "fonte": "prova"})
    assert abs(S["attivi"][0]["rend_eur_pct"] + 0.2) < 0.01 and abs(S["attivi"][0]["rend_pct"] - 11.8) < 1e-9
    azzera_memoria()


def test_messaggio_non_partito():
    """Se Telegram non risponde non si compra e non si vende niente: al giro dopo si riprova, senza doppioni."""
    ieri, base = giorno_prima("AZIONE", SERA.date()), onda()
    serie = storia(base * 110 / base[-1], ieri, prezzo=115.5, alle=SERA)
    with Sostituisci(NT, invia=lambda t, log=None: False):
        rc, log, S, P = con_posizione(SERA, serie)
        assert rc == 1 and len(S["attivi"]) == 1 and P["liquidita"] == 8500 and SE.leggi_registro() == [] and S["ultimo_controllo"] is None and S["venduti"] == []
    assert "investimenti" in CE.azioni_per(SERA + dt.timedelta(minutes=5), CE.gia_fatto(SERA.date()))[0]
    rc = IE.controllo(SERA + dt.timedelta(minutes=5), FonteLunga(SERA, {"AZIONE": ("Technology", serie)}), log.append)
    assert rc == 0 and IE.carica()["attivi"] == [] and len(SE.leggi_registro()) == 1 and IE.carica()["ultimo_controllo"] == "2026-11-18T16:45"
    azzera_memoria()
    with Sostituisci(NT, invia=lambda t, log=None: False):
        assert IE.controllo(SERA, FonteLunga(SERA, paniere(SERA)), SILENZIO) == 1
    assert IE.carica()["attivi"] == [] and PP.carica()["liquidita"] == 10000
    assert IE.controllo(SERA, FonteLunga(SERA, paniere(SERA)), SILENZIO) == 0 and len(IE.carica()["attivi"]) == 2
    azzera_memoria()                                                       # a mano, fuori dagli orari: vale come prova, non come controllo dell'ora
    o = ora("2026-11-18 08:30")
    assert IE.controllo(o, FonteLunga(o, {}), SILENZIO) == 0 and IE.carica()["ultimo_controllo"] is None
    azzera_memoria()


def test_pausa_del_mercato():
    """Tutte le zone sotto la media a 200 sedute: un solo messaggio, vendite e balzi attivi, e la tendenza riparte da sola."""
    azzera_memoria()
    giu = onda(0.5, -0.4, da=4000, fine=[-9.0])
    assert giu[-1] < giu[-200:].mean()
    zone = {z: storia(giu, giorno_prima(z, GIORNO), z, alle=SERA) for z in IE.ZONE}
    log = []
    with Sostituisci(NT, invia=lambda t, log=None: False):                 # non parte: si riprova
        assert IE.controllo(SERA, FonteLunga(SERA, paniere(SERA), zone=zone), log.append) == 1 and IE.carica()["in_pausa_dal"] is None
    for hhmm in ("16:45", "17:45"):
        o = ora(f"2026-11-18 {hhmm}")
        assert IE.controllo(o, FonteLunga(o, paniere(SERA), zone=zone), log.append) == 0
    t, S = messaggi(log), IE.carica()
    assert len(t) == 1 and t[0].startswith(NT.LUNGO + " -> ACQUISTI IN TENDENZA IN PAUSA") and "invece di −28,7%" in t[0] and "Hang Seng −" in t[0]
    assert S["attivi"] == [] and S["in_pausa_dal"] == "2026-11-18" and not any(z["compra"] for z in S["zone"].values())
    log = []                                                               # il giorno dopo: un balzo si compra anche in pausa, e il messaggio non si ripete
    o = ora("2026-11-19 16:45")
    assert IE.controllo(o, FonteLunga(o, dict(paniere(o), JJJ=saltato(o)), zone=zone), log.append) == 0
    assert [m.split("\n")[1][:19] for m in messaggi(log)] == ["COMPRA (BALZO): JJJ"] and IE.carica()["zone"]["^GSPC"]["dal"] == "2026-11-18"
    with Sostituisci(IE, REGOLE=dict(IE.REGOLE, filtro_mercato=False)):       # l'utente può togliere il filtro
        assert IE.mercato((np.arange(len(giu)), giu))[0]
    o = ora("2026-11-20 16:45")
    assert IE.controllo(o, FonteLunga(o, paniere(o)), log.append) == 0
    S = IE.carica()
    assert [p["ticker"] for p in S["attivi"]] == ["JJJ", "AAA", "BBB"] and S["in_pausa_dal"] is None and S["zone"]["^GSPC"]["dal"] == "2026-11-20"
    # il margine e la forza minima imparati dall'allenamento
    si = onda(0.5, -0.4)
    si, sopra = (np.arange(len(si)), si), (si[-1] / si[-200:].mean() - 1) * 100
    assert IE.mercato(si, sopra - 0.01)[0] and not IE.mercato(si, sopra + 0.01)[0]
    poco = {z: storia(onda(0.45, -0.4, da=4000), giorno_prima(z, GIORNO), z, alle=SERA) for z in IE.ZONE}          # indici sopra la media di circa il 2%
    for k, x, quanti in (("forza_min", 0, 2), ("forza_min", 40, 0), ("margine_mercato_pct", 1, 2), ("margine_mercato_pct", 3, 0)):
        azzera_memoria()
        W = pesi()
        W["appresi_lungo"][k] = x
        CE.scrivi_json(SE.PESI_FILE, W)
        assert IE.controllo(SERA, FonteLunga(SERA, paniere(SERA), zone=poco), SILENZIO) == 0 and len(IE.carica()["attivi"]) == quanti, (k, x)
    assert IE.carica()["zone"]["^GSPC"]["margine_pct"] == 3 and IE.carica()["in_pausa_dal"] == "2026-11-18"
    azzera_memoria()


def test_split_e_riepilogo():
    """Uno split non fa scattare lo stop; la domenica arriva il saldo in euro con attivi, zone e nuove opportunità, senza comprare."""
    ieri, base = giorno_prima("AZIONE", SERA.date()), onda()
    meta = base * 110 / base[-1] / 2                                       # split 2 a 1: tutta la storia dimezzata
    i = len(meta) - 13                                                     # il 30 ottobre, la chiusura di riferimento
    A, m = storia(meta, ieri, prezzo=55.5, alle=SERA)
    assert MD.date_di(A, m)[i].isoformat() == "2026-10-30"
    rc, log, S, _ = con_posizione(SERA, (A, m), chiusura_rif=round(meta[i] * 2, 4))
    p = S["attivi"][0]
    assert rc == 0 and abs(p["prezzo_ingresso"] - 50) < 0.001 and abs(p["stop"] - 46) < 0.001 and abs(p["target"] - 57.5) < 0.001 and abs(p["rend_pct"] - 10.8) < 0.01
    assert any("split o raggruppamento" in r for r in log)
    b = posizione_balzo(chiusura_rif=2.0)                                  # un balzo non ha stop né target da adeguare
    IE.adegua_split(b, {"date": np.array([dt.date(2026, 10, 30).toordinal()]), "c": np.array([1.0])}, SILENZIO)
    assert (b["prezzo_ingresso"], b["stop"], b["target"], b["massimo"]) == (1800.0, None, None, 1800.0)
    IE.adegua_split(b, {"date": np.array([1]), "c": np.array([9.0])}, SILENZIO)          # la chiusura di riferimento è uscita dalla storia
    assert b["prezzo_ingresso"] == 1800.0
    # domenica
    domenica, log = ora("2026-11-22 18:00"), []
    chiusura = ora("2026-11-20 22:00")
    titoli = {s: (x[0], storia(x[1][0]["c"], dt.date(2026, 11, 20), s, alle=chiusura, nome=f"Società {s}")) for s, x in paniere(domenica).items()}
    F = FonteLunga(domenica, dict(titoli, JJJ=saltato(domenica, alle=chiusura, settore="Energy"), AZIONE=("Healthcare", storia(meta, dt.date(2026, 11, 20), prezzo=55.5, alle=chiusura))))
    assert IE.riepilogo(domenica, F, log.append) == 0
    t, S = messaggi(log)[0], IE.carica()
    assert t.startswith(NT.LUNGO + " -> RIEPILOGO SETTIMANALE\nDomenica 22/11/2026\nConto di prova: €10.16"), t
    for pezzo in ("INVESTIMENTI ATTIVI: 1 su 5", "1. AZIONE · Azione Inc.: +10,80% in euro (+€162)", "NUOVE OPPORTUNITÀ con le ultime chiusure, SOLO DA OSSERVARE",
                  "parte lunedì 23/11, al primo controllo con la loro borsa aperta", "- JJJ · Balzo JJJ (Stati Uniti, Energy)", "BALZO, +9,0% nella seduta del 20/11/2026",
                  "- AAA · Società AAA (Stati Uniti, Technology)", "Azioni intraday a leva: nessuna operazione chiusa", "DOVE COMPRA IN TENDENZA"):
        assert pezzo in t, (pezzo, t)
    assert S["ultimo_riepilogo"] == "2026-11-22" and [p["ticker"] for p in S["attivi"]] == ["AZIONE"] and S["in_attesa"] == []
    assert CE.azioni_per(ora("2026-11-22 18:20"), CE.gia_fatto(domenica.date()))[0] == []
    # le nuove opportunità sono al massimo 3 e mai più dei posti liberi; un titolo senza dati resta com'era
    for quante, nuove in ((1, 3), (3, 2), (4, 1), (5, 0)):
        azzera_memoria()
        CE.scrivi_json(CE.INVESTIMENTI, {"attivi": [posizione(ticker=f"SPARITO{i}", nome=f"Sparito {i}", isin="", tipo="balzo" if i % 2 else "tendenza", settore=f"Settore {i}", ultimo_prezzo=104.0,
                                                              rend_pct=3.8, rend_eur_pct=3.8, risultato_eur=57.0) for i in range(quante)]})
        log = []
        assert IE.riepilogo(domenica, F, log.append) == 0
        t = messaggi(log)[0]
        elenco = [r for r in t.partition("NUOVE OPPORTUNITÀ")[2].split("\n") if r.startswith("- ") and (" · Società " in r or " · Balzo " in r)]
        assert len(elenco) == nuove and f"{quante}. SPARITO{quante - 1} · Sparito {quante - 1}: +3,80% in euro (+€57)" in t, (quante, elenco, t)
    with Sostituisci(NT, invia=lambda t, log=None: False):
        azzera_memoria()
        assert IE.riepilogo(domenica, F, SILENZIO) == 1 and IE.carica()["ultimo_riepilogo"] is None
    azzera_memoria()


def test_conti_e_analisti():
    """Crescita dai bilanci: trimestre su trimestre dell'anno prima, poi l'anno; il target degli analisti da Yahoo o dal Nasdaq."""
    g = lambda mesi: (dt.date.today().replace(day=1) - dt.timedelta(days=30 * mesi)).isoformat()          # noqa: E731
    anno = lambda s: (dt.date.fromisoformat(s) - dt.timedelta(days=365)).isoformat()          # noqa: E731

    def bilanci(**k):
        res = [{"meta": {"type": [t]}, t: [None] + [{"asOfDate": q, "reportedValue": {"raw": x}} for q, x in v.items()]} for t, v in k.items()]
        return lambda *a, **q: json.dumps({"timeseries": {"result": res}}).encode()
    q, a = g(2), g(9)
    casi = [(dict(quarterlyTotalRevenue={q: 110, anno(q): 100}, quarterlyNetIncome={q: 12, anno(q): 10}), (10.0, 20.0, "trimestre")),
            (dict(quarterlyOperatingRevenue={q: 90, anno(q): 100}, quarterlyNetIncome={q: 5, anno(q): -10}), (-10.0, 150.0, "trimestre")),
            (dict(quarterlyTotalRevenue={q: 110}, annualTotalRevenue={a: 120, anno(a): 100}, annualNetIncome={a: 3, anno(a): 2}), (20.0, 50.0, "anno")),
            (dict(quarterlyTotalRevenue={q: 110, anno(q): 100}), None), (dict(quarterlyNetIncome={q: 12, anno(q): 10}), None),
            (dict(quarterlyTotalRevenue={g(9): 110, anno(g(9)): 100}, quarterlyNetIncome={g(9): 12, anno(g(9)): 10}), None), ({}, None)]
    for dati, atteso in casi:
        with Sostituisci(MD, http=bilanci(**dati)):
            x = IE.crescita("PROVA")
        assert (x is None) == (atteso is None) and (x is None or (round(x["ricavi"], 6), round(x["utili"], 6), x["tipo"]) == atteso), (dati, x)

    chiesti = []                                                           # si chiedono gli ultimi 1000 giorni, trimestri e anni
    with Sostituisci(MD, http=lambda url, **k: chiesti.append(url) or bilanci()()):
        IE.crescita("BRK-B")
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(chiesti[0]).query)
    assert int(q["period2"][0]) - int(q["period1"][0]) == 86400 * 1000 and abs(int(q["period2"][0]) - time.time()) < 60 and q["symbol"] == ["BRK-B"]
    assert q["type"] == ["quarterlyTotalRevenue,quarterlyOperatingRevenue,quarterlyNetIncome,annualTotalRevenue,annualOperatingRevenue,annualNetIncome"]

    class Finta:
        def __init__(self, info):
            self.Ticker = lambda s: type("T", (), {"info": info})()
    nasdaq = lambda *a, **k: json.dumps({"data": {"consensusOverview": {"priceTarget": 150.0, "buy": 10, "hold": 5, "sell": 1}}}).encode()          # noqa: E731

    def guasto(*a, **k):
        raise RuntimeError("HTTP Error 403")
    vero = sys.modules.get("yfinance")
    try:
        for info, http, sym, atteso in (({"targetMeanPrice": 200.0, "numberOfAnalystOpinions": 40}, guasto, "AAPL", {"target": 200.0, "numero": 40, "fonte": "Yahoo"}),
                                        ({}, nasdaq, "AAPL", {"target": 150.0, "numero": 16, "fonte": "Nasdaq"}), ({}, guasto, "AAPL", None), ({}, nasdaq, "SAP.DE", None)):
            sys.modules["yfinance"] = Finta(info)
            with Sostituisci(MD, http=http):
                assert IE.analisti(sym) == atteso, (sym, info)
    finally:
        sys.modules.pop("yfinance", None)
        if vero:
            sys.modules["yfinance"] = vero


def test_prova_storica_del_metodo():
    """La prova storica usa le stesse regole: decide sulla chiusura, compra all'apertura dopo, paga costi, cambi e tasse."""
    n = 700
    d = np.array([dt.date(2023, 1, 2).toordinal() + i for i in range(n)])
    un = lambda c, o=None, **k: dict({"d": d, "c": c, "o": c if o is None else o, "v": np.full(len(c), 1e6), "valuta": "USD", "nome": f"Nome {c[-1]:.5f}",          # noqa: E731
                                      "settore": "Energy", "costo": 0.2}, **k)
    sp, cambi = un(onda(0.5, -0.4, n=n)), {"USD": (d, np.ones(n)), "JPY": (d, np.full(n, 180.0))}
    da, a = dt.date.fromordinal(int(d[300])), dt.date.fromordinal(int(d[-1]))
    P = lambda titoli, indice=sp, cambi=cambi, **zone: IE.prepara_prova({"^GSPC": indice, **zone, **titoli}, cambi)          # noqa: E731
    due = {"SU": un(onda(1.4, n=n)), "GIU": un(onda(0.9, -1.0, n=n))}
    x = IE.prova_storica(P(due), da, a)
    assert x["titoli"] == 2 and x["insieme"] == x["tendenza"] and x["insieme"]["acquisti"] > 0 and x["insieme"]["in_guadagno_pct"] == 100 and x["balzo"] == {"acquisti": 0}
    assert x["uscite"] == {"TAKE PROFIT": x["insieme"]["acquisti"]} and x["perdita_massima_pct"] > -3 and (x["dal"], x["al"]) == (da.isoformat(), (a - dt.timedelta(days=1)).isoformat())
    assert set(x) == set(IE.PROVA) - {"dopo_tasse_annuo_pct", "senza_filtro_perdita_pct"} and set(x["tendenza"]) == set(IE.PROVA["tendenza"])          # gli stessi campi di PROVA
    assert IE.prova_storica(P(due), da, a, tasse=0.26)["rendimento_annuo_pct"] < x["rendimento_annuo_pct"]
    caro = {"SU": dict(due["SU"], costo=2.0)}
    assert abs(IE.prova_storica(P(caro), da, a)["insieme"]["netto_medio_pct"] - x["insieme"]["netto_medio_pct"] + 1.8) < 0.02
    assert IE.prova_storica(P(due), da, a, forza_min=90)["insieme"]["acquisti"] == 0 == IE.prova_storica(P(due), da, a, tipi=("balzo",))["insieme"]["acquisti"]
    # l'indice della zona sotto la media: niente tendenza, salvo togliendo il filtro; conta la zona del titolo, non New York
    male = un(onda(0.4, -0.5, n=n))
    assert IE.prova_storica(P(due, male), da, a)["insieme"]["acquisti"] == 0 < IE.prova_storica(P(due, male), da, a, filtro=False)["insieme"]["acquisti"]
    jpy = {"SU.T": un(onda(1.4, n=n), valuta="JPY")}
    assert IE.prova_storica(P(jpy, male, **{"^N225": sp}), da, a)["insieme"] == IE.prova_storica(P(jpy, sp, **{"^N225": sp}), da, a)["insieme"] != {"acquisti": 0}
    assert IE.prova_storica(P(jpy, sp, **{"^N225": male}), da, a)["insieme"]["acquisti"] == 0 == IE.prova_storica(P(due), da, a, margine_pct=50)["insieme"]["acquisti"]
    # un titolo tranquillo con un balzo alla seduta 400: comprato all'apertura della 401, venduto a quella della 421, costi e cambio compresi
    c = onda(0.3, -0.2, n=n)
    c[400:] *= 1.09
    o, v = np.r_[c[0], c[:-1]] * 1.001, np.full(n, 1e6)
    v[400] = 6e6
    k = {"J": un(c, o, v=v), **{f"CALMO{i}": un(onda(0.3, -0.2, n=n), nome=f"Calmo {i}") for i in range(9)}}
    fx = np.linspace(1.0, 1.3, n)
    x = IE.prova_storica(P(k, cambi={"USD": (d, fx)}), da, a, tipi=("balzo",))
    netto = ((o[421] / fx[421]) / (o[401] / fx[401]) - 1) * 100 - 0.2
    assert x["balzo"] == dict(x["insieme"]) and x["balzo"]["acquisti"] == 1 and x["balzo"]["sedute_medie"] == 20 and x["uscite"] == {"FINE DELLE 20 SEDUTE": 1}
    assert x["balzo"]["netto_medio_pct"] == round(netto, 2) and abs(x["rendimento_annuo_pct"] - round(((1 + 0.15 * netto / 100) ** (252 / 399) - 1) * 100, 1)) <= 0.1
    v[400] = 3.9e6
    assert IE.prova_storica(P(k), da, a, tipi=("balzo",))["balzo"] == {"acquisti": 0}
    # al massimo 2 acquisti al giorno, 3 per motivo, 2 per settore; la stessa società in due quotazioni si compra una volta sola
    tanti = lambda nome=None, settore=None, paese="": {f"T{i}{paese}": un(onda(1.4 - 0.01 * i, n=n), nome=nome or f"N{i}", settore=settore or f"S{i}") for i in range(6)}          # noqa: E731

    def quante(T, eu=sp):
        """Quanti titoli compra la prova se non si vende mai."""
        prese, vero = [], IE.target_stimato
        with Sostituisci(IE, target_stimato=lambda e, vol, t=None: prese.append(e) or vero(e, vol), motivo_vendita=lambda *a: None):
            IE.prova_storica(P(T, **{"^STOXX50E": eu}), da, a)
        return len(prese)
    assert [quante(T) for T in (tanti(), tanti(settore="Energy"), tanti(nome="Uguale"), tanti(paese=".PA"), {**tanti(paese=".PA"), **tanti(paese=".DE")})] == [3, 2, 1, 1, 2]
    assert quante(tanti(paese=".DE"), eu=male) == 0
    # le storie: errori dei dati tolti, Londra in sterline
    buona, date = onda(0.5, -0.4, n=20), np.arange(20)
    rotta = buona.copy()
    rotta[10] *= 1.6                                                       # un giorno solo, e il giorno dopo torna com'era
    d1, c1, o1 = IE._pulisci(np.r_[date, 19], np.r_[rotta, buona[-1]], np.r_[buona, 7.0])
    assert list(d1) == [i for i in range(20) if i != 10] and len(c1) == len(o1) == 19 and o1[-1] == 7.0
    crollo = np.r_[buona[:10], buona[10:] * 0.6]
    assert len(IE._pulisci(date, crollo)[0]) == 20                         # un crollo vero resta
    with Sostituisci(MD, grafico=lambda s, *a, **k: storia(onda(n=230), dt.date(2026, 11, 17), "SHEL.L", valuta="GBp") if s == "SHEL.L" else 1 / 0):
        T = IE.storie(["SHEL.L", "ROTTO"])
    for m, nome in (({"longName": None, "shortName": "Breve"}, "Breve"), ({"longName": None}, "SHEL.L"), ({}, "Prova")):
        with Sostituisci(MD, grafico=lambda *a, **k: (lambda A, x: (A, dict(x, **m)))(*storia(onda(n=230), dt.date(2026, 11, 17), "SHEL.L"))):
            assert IE.storie(["SHEL.L"])["SHEL.L"]["nome"] == nome
    assert list(T) == ["SHEL.L"] and T["SHEL.L"]["valuta"] == "GBP" and abs(T["SHEL.L"]["c"][-1] - onda(n=230)[-1] / 100) < 1e-12 and set(T["SHEL.L"]) == {"d", "c", "o", "v", "valuta", "nome"}
    # i numeri scritti nei messaggi sono coerenti tra loro
    x = IE.PROVA
    assert x["tendenza"]["acquisti"] + x["balzo"]["acquisti"] == x["insieme"]["acquisti"] == sum(x["uscite"].values()) and x["anni"][0][0] == 2006 and x["anni"][-1][0] == 2026
    assert x["uscite"]["FINE DELLE 20 SEDUTE"] == x["balzo"]["acquisti"] and x["perdita_massima_pct"] < 0 and x["dopo_tasse_annuo_pct"] < x["rendimento_annuo_pct"]


def test_conti_della_prova_storica():
    """I conti in euro della prova storica rifatti a mano: costi, cambio, tasse con le perdite degli anni prima, valore giorno per giorno."""
    n = 2300                                                               # una seduta al giorno dal 2019 al 2025
    d = np.arange(n) + dt.date(2019, 1, 1).toordinal()
    anno = np.array([dt.date.fromordinal(int(g)).year for g in d])
    un = lambda c, o=None, **k: dict({"d": d, "c": c, "o": c if o is None else o, "v": np.full(len(c), 1e6), "valuta": "USD", "nome": f"Nome {c[-1]:.6f}",          # noqa: E731
                                      "settore": "Energy", "costo": 2.0}, **k)
    fx, sp = np.linspace(1.0, 1.4, n), onda(0.5, -0.4, n=n)
    calmi = {f"C{i}": un(onda(0.3, -0.2, n=n), nome=f"Calmo {i}") for i in range(8)}
    tardi = onda(1.5, -1.2, n=900)
    calmi["TARDI"] = un(tardi, d=d[-900:])                                 # una storia più corta: nella media conta solo da quando c'è

    def balzante(mosse):
        """Un titolo tranquillo che balza del 9% alle sedute `mosse` e poi per 22 sedute si muove della percentuale data: (chiusure, aperture, volumi)."""
        passi, v = np.where(np.arange(n) % 2 == 0, 0.3, -0.2), np.full(n, 1e6)
        for s, x in mosse.items():
            passi[s], passi[s + 1:s + 23], v[s] = 9.0, x, 9e6
        c = 50 * np.cumprod(1 + passi / 100)
        return c, np.r_[50.0, c[:-1]] * 1.004, v

    def rifatto(mosse, da, tasse=0.0):
        """La stessa prova rifatta a mano, un'operazione alla volta: (rendimento, perdita massima, anno per anno, [netto %])."""
        c, o, _ = balzante(mosse)
        curva, V, netti, guadagni = np.ones(n), 1.0, [], {}
        for s in sorted(mosse):
            entra, esce = s + 1, s + 21
            for fine in range(anno[da], anno[entra]):                      # le tasse degli anni finiti prima di questo acquisto
                V, curva = paga(V, curva, guadagni, fine, tasse)
            quota = 0.15 * V
            dentro = quota * 0.99 * (c / fx) / (o[entra] / fx[entra])
            curva[entra:esce] = V - quota + dentro[entra:esce]
            incasso = quota * 0.99 * (o[esce] / fx[esce]) / (o[entra] / fx[entra]) * 0.99
            guadagni[int(anno[esce])] = guadagni.get(int(anno[esce]), 0) + incasso - quota
            V += incasso - quota
            curva[esce:] = V
            netti.append((o[esce] / fx[esce] / (o[entra] / fx[entra]) - 1) * 100 - 2.0)
        for fine in range(anno[da], 2025):
            if fine >= max(guadagni):
                V, curva = paga(V, curva, guadagni, fine, tasse)
        k = curva[da:n - 1]
        ultimi = [np.flatnonzero(anno[da:n - 1] == y)[-1] for y in range(anno[da], 2026)]
        per_anno = [k[ultimi[0]] - 1] + [k[b] / k[a] - 1 for a, b in zip(ultimi, ultimi[1:])]
        return (k[-1] ** (252 / len(k)) - 1) * 100, (k / np.maximum.accumulate(k) - 1).min() * 100, [x * 100 for x in per_anno], netti

    def paga(V, curva, guadagni, fine, tasse):
        """Il primo giorno dell'anno dopo: il 26% dei guadagni dell'anno finito, tolte le perdite dei 4 anni prima non ancora usate."""
        if not tasse or fine in paga.fatti:
            return V, curva
        paga.fatti.add(fine)
        g = guadagni.get(fine, 0)
        if g < 0:
            paga.perdite[fine] = -g
            return V, curva
        for y in sorted(paga.perdite):
            usa = min(paga.perdite[y], g) if fine - y <= 4 else 0
            paga.perdite[y] -= usa
            g -= usa
        curva = curva.copy()
        curva[np.flatnonzero(anno == fine + 1)[0]:] -= tasse * g
        return V - tasse * g, curva
    uguali = lambda a, b, passo=0.0501: abs(a - b) <= passo          # noqa: E731  la prova arrotonda a un decimale
    da = 200
    # 2019 in perdita, 2021 guadagno che ne usa una parte, 2023 guadagno grande; poi una perdita del 2019 troppo vecchia per un guadagno del 2024
    for mosse in ({250: -6.0, 800: 1.5, 1500: 5.0, 1620: 5.0}, {250: -6.0, 1900: 6.0}, {250: -6.0, 1700: 6.0}, {300: 6.0, 700: -4.0}):
        c, o, v = balzante(mosse)
        R_ = IE.prepara_prova({"^GSPC": un(sp), "J": un(c, o, v=v), **calmi}, {"USD": (d, fx)})
        assert list(np.flatnonzero(R_["X"]["J"]["balzo"])) == sorted(mosse)
        esiti = []
        for tasse in (0.0, 0.26):
            paga.fatti, paga.perdite = set(), {}
            x = IE.prova_storica(R_, dt.date.fromordinal(int(d[da])), dt.date.fromordinal(int(d[-1])), tasse=tasse, tipi=("balzo",))
            annuo, calo, anni, netti = rifatto(mosse, da, tasse)
            assert uguali(x["rendimento_annuo_pct"], annuo) and uguali(x["perdita_massima_pct"], calo), (mosse, tasse, x["rendimento_annuo_pct"], annuo, x["perdita_massima_pct"], calo)
            assert [y for y, _, _ in x["anni"]] == list(range(2019, 2026)) and all(uguali(a[1], b) for a, b in zip(x["anni"], anni)), (mosse, tasse, x["anni"], anni)
            q = x["balzo"]
            assert q["acquisti"] == len(mosse) and q["netto_medio_pct"] == round(np.mean(netti), 2) and q["errore_pct"] == round(1.96 * np.std(netti) / len(netti) ** 0.5, 2)
            assert q["peggiore_pct"] == round(min(netti), 1) and q["in_guadagno_pct"] == round(np.mean(np.array(netti) > 0) * 100, 1)
            esiti.append(annuo)
        assert esiti[0] - esiti[1] > 0.3, mosse                            # la differenza delle tasse si vede davvero
    # l'indice e gli stessi titoli tenuti sempre, in euro; un salto oltre il 60% in un giorno è un errore dei dati e non conta
    k = slice(da, n - 1)
    sp_eur = sp / fx
    assert uguali(x["indice_annuo_pct"], ((sp_eur[n - 2] / sp_eur[da - 1]) ** (252 / (n - 1 - da)) - 1) * 100) and uguali(
        x["indice_perdita_pct"], (sp_eur[k] / np.maximum.accumulate(sp_eur[k]) - 1).min() * 100)
    assert all(uguali(a[2], b) for a, b in zip(x["anni"][1:], [(sp_eur[k][anno[k] == y][-1] / sp_eur[k][anno[k] == y - 1][-1] - 1) * 100 for y in range(2020, 2026)]))
    salta = onda(0.2, -0.1, n=n)
    salta[1000:] *= 1.8
    R_ = IE.prepara_prova({"^GSPC": un(sp), "SALTA": un(salta), "TARDI": calmi["TARDI"]}, {"USD": (d, fx)})
    r = np.full((2, n), np.nan)
    r[0, 1:], r[1, -899:] = salta[1:] / fx[1:] / (salta[:-1] / fx[:-1]) - 1, tardi[1:] / fx[-899:] / (tardi[:-1] / fx[-900:-1]) - 1
    r[0, 1000] = np.nan
    media = np.array([np.mean(q[~np.isnan(q)]) if (~np.isnan(q)).any() else 0 for q in r.T])
    y, tutti = IE.prova_storica(R_, dt.date.fromordinal(int(d[da])), dt.date.fromordinal(int(d[-1])), tipi=("balzo",)), np.cumprod(1 + media[k])
    assert uguali(y["stessi_titoli_annuo_pct"], (tutti[-1] ** (252 / len(tutti)) - 1) * 100) and uguali(y["stessi_titoli_perdita_pct"], (tutti / np.maximum.accumulate(tutti) - 1).min() * 100)
    # un balzo troppo vicino alla fine dei dati resta aperto, anche se crolla
    c, o, v = balzante({n - 12: -6.0})
    x = IE.prova_storica(IE.prepara_prova({"^GSPC": un(sp), "J": un(c, o, v=v), **calmi}, {"USD": (d, fx)}), dt.date.fromordinal(int(d[da])), dt.date.fromordinal(int(d[-1])), tipi=("balzo",))
    assert x["balzo"] == {"acquisti": 0} and x["uscite"] == {} and x["perdita_massima_pct"] < -5
    # un titolo in tendenza, sotto la SMA 50 fino al giorno prima del segnale, che apre in calo del 3%: si vende all'apertura dopo la prima chiusura al
    # target, contato dall'apertura; le chiusure di prima dell'acquisto non contano
    i = 349
    passi = np.where(np.arange(n) % 2 == 0, 1.4, -0.9)
    passi[i - 1], passi[i] = -12.0, 14.0
    c = 50 * np.cumprod(1 + passi / 100)
    o = np.r_[c[0], c[:-1]] * 1.002
    o[i + 1] = c[i] * 0.97
    c[i + 1:] *= 0.98
    vol = np.log(c[i - 62:i + 1] / c[i - 63:i]).std()
    esce = next(j for j in range(i + 1, n) if c[j] >= o[i + 1] * (1 + max(0.08, vol * 63 ** 0.5))) + 1
    R_ = IE.prepara_prova({"^GSPC": un(sp), "T": un(c, o)}, {"USD": (d, fx)})
    x = IE.prova_storica(R_, dt.date.fromordinal(int(d[i + 1])), dt.date.fromordinal(int(d[esce + 1])))
    assert x["tendenza"]["acquisti"] == 1 and x["uscite"] == {"TAKE PROFIT": 1} and x["tendenza"]["sedute_medie"] == esce - i - 1 > 10
    assert x["tendenza"]["netto_medio_pct"] == round((o[esce] / fx[esce] / (o[i + 1] / fx[i + 1]) - 1) * 100 - 2, 2)
    assert uguali(x["indice_annuo_pct"], ((sp_eur[esce] / sp_eur[i]) ** (252 / (esce - i)) - 1) * 100)
    # un titolo che sparisce dalla borsa il giorno in cui si dovrebbe vendere resta al suo ultimo prezzo, senza errori
    c2 = np.r_[c[:400], c[399] * 0.7]
    y = IE.prova_storica(IE.prepara_prova({"^GSPC": un(sp), "T": un(c2, d=d[:401], settore="Energy")}, {"USD": (d, fx)}), dt.date.fromordinal(int(d[380])), dt.date.fromordinal(int(d[420])))
    assert y["tendenza"] == {"acquisti": 0} and -7 < y["perdita_massima_pct"] < -3
    # il filtro guarda la chiusura prima dell'acquisto: l'indice che crolla il giorno stesso non si può sapere, il giorno dopo sì
    giu = sp.copy()
    giu[i + 1:] *= 0.8
    R_ = IE.prepara_prova({"^GSPC": un(giu), "T": un(c, o)}, {"USD": (d, fx)})
    compra = lambda g, **k: len(comprati(R_, g, g + 1, **k))          # noqa: E731

    def comprati(R_, da, a, **k):
        prese, vero = [], IE.target_stimato
        with Sostituisci(IE, target_stimato=lambda *q: prese.append(q[0]) or vero(*q)):
            IE.prova_storica(R_, dt.date.fromordinal(int(d[da])), dt.date.fromordinal(int(d[a])), **k)
        return prese
    assert compra(i + 1) == 1 and compra(i + 2) == 0
    margine = (sp[i] / sp[i - 199:i + 1].mean() - 1) * 100
    assert compra(i + 1, margine_pct=margine - 0.01) == 1 and compra(i + 1, margine_pct=margine + 0.01) == 0
    # tre balzi lo stesso giorno: due soli; e con tre in tendenza e tre balzi i posti sono cinque
    tre = {f"J{i}": un(*(lambda c, o, v: (c, o))(*balzante({400: 0.1 * i})), v=balzante({400: 0})[2], nome=f"J{i}", settore=f"S{i}") for i in range(3)}
    R_ = IE.prepara_prova({"^GSPC": un(sp), **tre, **calmi}, {"USD": (d, fx)})
    assert IE.prova_storica(R_, dt.date.fromordinal(int(d[300])), dt.date.fromordinal(int(d[500])), tipi=("balzo",))["balzo"]["acquisti"] == 2
    tre = {f"J{i}": un(*(lambda c, o, v: (c, o))(*balzante({400 + i: 0.1})), v=balzante({400 + i: 0})[2], nome=f"J{i}", settore=f"S{i}") for i in range(3)}
    forti = {f"T{i}": un(onda(1.4 - 0.01 * i, n=n), nome=f"T{i}", settore=f"T{i}") for i in range(3)}
    R_ = IE.prepara_prova({"^GSPC": un(sp), **tre, **forti, **calmi}, {"USD": (d, fx)})
    with Sostituisci(IE, motivo_vendita=lambda *a: None):
        assert IE.prova_storica(R_, dt.date.fromordinal(int(d[390])), dt.date.fromordinal(int(d[500])))["balzo"]["acquisti"] == 2          # il terzo balzo non trova posto


def venduta(causa="mercato", netto=-5.0, n=0, **k):
    """Una riga di investimento venduto, con la realtà già misurata."""
    r = dict.fromkeys(SE.COLONNE, "")
    uscita = GIORNO - dt.timedelta(days=30 - n)
    r.update(data=(uscita - dt.timedelta(days=20)).isoformat(), ora="18:30", origine="dal vivo", motore="lungo termine", ticker=f"L{n}", nome="Lungo", mercato="US",
             lato="LONG", inviato="sì", regola="TREND E FORZA", rsi_ieri="60", forza_relativa="15", prezzo_ingresso="100", stop="90", target="115", leva="1", quota_pct="15",
             esito="STOP-LOSS STRUTTURALE", ora_ingresso="18:30", data_uscita=uscita.isoformat(), ora_uscita="18:30", prezzo_uscita=str(100 + netto), rend_pct=str(netto + 0.2),
             netto_pct=str(netto), netto_leva_pct=str(netto), netto_eur=str(15 * netto), mae_pct="6", mfe_pct="0.5", margine_sp200="0.4", indice_rif="^GSPC", settore_rif="XLK",
             indice_dopo="0.5", settore_dopo="0.5", vix_dopo="0", tnx_dopo="0", rvol_dopo="1.0", atr_pct="2")
    r.update({"mercato": {"indice_dopo": "-2.5"}, "breakout": {}, "volumi": {"rvol_dopo": "0.6"}, "stop": {"stop": "97.5"}}[causa])
    r.update(k)
    return r


def test_quanti_casi_servono_per_correggere():
    """Una correzione passa solo se cambia abbastanza casi recenti: 25 per le azioni intraday, 8 per gli investimenti. Con meno resta la diagnosi."""
    assert (pesi()["apprendimento"]["casi_controprova"], pesi()["apprendimento"]["casi_controprova_lungo"]) == (25, 8)
    for quante, cambia in ((24, False), (25, True)):
        W = pesi()
        fatte, ferme = DT.correggi(W, con_diagnosi(*[perdita("volumi", n=i, rvol="1.30", rvol_dopo=0.5) for i in range(quante)]), GIORNO)
        assert (W["appresi"]["rvol_min"] > 1.25) is cambia and bool(fatte) is cambia and ("ne servono almeno 25 per decidere" in " ".join(ferme)) is not cambia, (quante, fatte, ferme)
    for quante, cambia in ((7, False), (8, True)):
        W = pesi()
        fatte, ferme = DT.correggi(W, con_diagnosi(*[venduta("mercato", n=i) for i in range(quante)]), GIORNO)
        assert (W["appresi_lungo"]["margine_mercato_pct"] > 0) is cambia and bool(fatte) is cambia and ("ne servono almeno 8 per decidere" in " ".join(ferme)) is not cambia, (quante, fatte, ferme)


def test_diagnosi_e_correzioni_degli_investimenti():
    """Anche gli investimenti chiusi in perdita passano dalla diagnosi; si correggono solo il margine del mercato e la forza minima."""
    for causa, pezzo in (("mercato", "^GSPC −2,50%"), ("breakout", "il movimento atteso non è mai partito: a favore al massimo +0,50%"), ("volumi", "volumi scesi a 0,60 volte la media"),
                         ("stop", "lo stop era a 2,50% dal prezzo, meno di 1,5 movimenti giornalieri tipici (ATR 2,00%)")):
        r = venduta(causa)
        DT.diagnosi(r)
        assert r["causa"] == causa and pezzo in r["diagnosi"] and "Previsione: tendenza al rialzo, +15,0 punti sull'S&P 500 in 3 mesi, RSI 14 a 60,0, target +15,0%" in r["diagnosi"]
    W = pochi()
    righe = con_diagnosi(venduta("mercato", n=1))
    assert DT.correggi(W, righe, GIORNO) == ([], []) and W["appresi_lungo"]["margine_mercato_pct"] == 0
    righe += con_diagnosi(venduta("mercato", n=2))
    fatte, _ = DT.correggi(W, righe, GIORNO)
    assert W["appresi_lungo"]["margine_mercato_pct"] == 1 and "investimenti: margine dell'indice di zona sulla media a 200 sedute 0% → 1%" in fatte[0].replace(" 0 → 1%", " 0% → 1%"), fatte
    assert W["appresi"] == pesi()["appresi"]                               # i parametri intraday non si toccano
    W = pochi()                                                             # una vendita senza ora vale da mezzanotte, senza errori
    assert DT.correggi(W, con_diagnosi(venduta("mercato", n=1, ora_uscita=""), venduta("mercato", n=2, ora_uscita="")), GIORNO)[0] and W["appresi_lungo"]["margine_mercato_pct"] == 1
    W = pochi()                                                             # forza: i passi che non cambierebbero niente si saltano
    righe = con_diagnosi(venduta("breakout", n=1, forza_relativa="25"), venduta("breakout", n=2, forza_relativa="28"))
    DT.correggi(W, righe, GIORNO)
    assert W["appresi_lungo"]["forza_min"] == 30
    for causa in ("volumi", "stop"):                                       # senza un parametro da correggere: solo la diagnosi
        W = pochi()
        assert DT.correggi(W, con_diagnosi(*[venduta(causa, n=i) for i in range(1, 5)]), GIORNO) == ([], []) and W["appresi_lungo"] == pesi()["appresi_lungo"]
    # un balzo ha solo la diagnosi: senza stop né target, e i parametri della tendenza non c'entrano
    balzi = [venduta("mercato", n=i, regola="BALZO", stop="", target="", esito="FINE DELLE 20 SEDUTE", margine_sp200="-3") for i in range(1, 5)]
    DT.diagnosi(balzi[0])
    assert balzi[0]["causa"] == "mercato" and "Previsione: dopo il balzo il titolo continua a salire per 20 sedute" in balzi[0]["diagnosi"]
    W = pochi()
    assert DT.correggi(W, con_diagnosi(*balzi), GIORNO) == ([], []) and W["appresi_lungo"] == pesi()["appresi_lungo"]
    # la realtà misurata sulle candele giornaliere, dall'acquisto alla vendita
    ieri = dt.date(2026, 11, 17)
    r = venduta("breakout", ticker="AZIONE", data="2026-11-02", data_uscita="2026-11-17", prezzo_ingresso="100")
    A, meta = storia(np.r_[np.full(289, 100.0), np.full(11, 95.0)], ieri, volume=1000.0)
    A["v"][-11:] = 600.0
    B = storia(np.r_[np.full(289, 5000.0), np.full(11, 4900.0)], ieri)
    DT.realta_lungo(r, {"AZIONE": (A, meta), "^GSPC": B})
    assert r["indice_dopo"] == -2 and r["rvol_dopo"] == 0.6 and r["settore_dopo"] == r["vix_dopo"] == "" and r["atr_pct"] == 0
    A["h"][:289], A["l"][:289] = 101.0, 99.0
    DT.realta_lungo(r := dict(r, prezzo_ingresso="80"), {"AZIONE": (A, meta)})
    assert r["atr_pct"] == 2.5 and r["indice_dopo"] == ""
    corta = {k: v[-24:] for k, v in A.items()}                             # 13 sedute prima dell'acquisto: niente media dei volumi né ATR
    DT.realta_lungo(r := dict(r), {"AZIONE": (corta, meta)})
    assert r["atr_pct"] == r["rvol_dopo"] == ""
    # dentro la diagnosi della sera: riferimenti giusti e notizie cercate anche per gli investimenti
    B, S_ = (storia(np.r_[np.full(289, x), np.full(11, x * 0.96)], ieri) for x in (5000.0, 200.0))
    U = {"componenti": {"indici": {"sp500": ["AZIONE"]}}, "settori": {"AZIONE": "Technology|Software"}, "versione": 0}
    r = venduta("breakout", ticker="AZIONE", data="2026-11-02", data_uscita="2026-11-17", indice_rif="", settore_rif="", indice_dopo="", rvol_dopo="")
    F = FontePiatta(None)
    with Sostituisci(MD, carica_universo=lambda: U):
        G = FonteLunga(SERA, {"AZIONE": ("Technology", storia(np.full(300, 100.0), ieri, volume=1000.0)), "XLK": ("", S_)}, indice=B)
        assert DT.diagnostica([r, perdita("volumi", netto=1.0)], ora("2026-11-18 22:30"), F, G, SILENZIO) == [r]
    assert (r["indice_rif"], r["settore_rif"], r["causa"]) == ("^GSPC", "XLK", "mercato") and r["indice_dopo"] == r["settore_dopo"] == -4 and [x[0] for x in F.chieste] == ["AZIONE"]
    # un titolo di Tokyo si confronta con il Nikkei; se il titolo ha reso ma in euro no, la causa è lo yen
    r = venduta("breakout", ticker="9999.T", valuta="JPY", data="2026-11-02", data_uscita="2026-11-17", indice_rif="", settore_rif="", indice_dopo="", rvol_dopo="", rend_pct="1.6",
                netto_pct="1.0", netto_leva_pct="-3.0", cambio_ingresso="180", cambio_uscita="187.5")
    with Sostituisci(MD, carica_universo=lambda: U):
        G = FonteLunga(SERA, {"9999.T": ("Energy", storia(np.full(300, 100.0), ieri, "9999.T"))}, zone={"^N225": storia(np.r_[np.full(289, 1000.0), np.full(11, 970.0)], ieri, "^N225")})
        DT.diagnostica([r], ora("2026-11-18 22:30"), FontePiatta(None), G, SILENZIO)
    assert (r["indice_rif"], r["indice_dopo"], r["causa"]) == ("^N225", -3, "cambio") and "il cambio EUR/JPY è passato da 180,0000 a 187,5000" in r["diagnosi"], r["diagnosi"]


# ---------------------------------------------------------------- avvisi su crolli e salite

def mossa(var, minimo=None, massimo=None, come="dopo", alle="16:15", ieri=100.0, apertura=0.0, volume=1e6):
    """La misura di un titolo a `var` % da ieri, con minimo e massimo del giorno in % (di norma lo stesso valore, o zero dall'altra parte)."""
    minimo, massimo = min(var, 0.0) if minimo is None else minimo, max(var, 0.0) if massimo is None else massimo
    contro = {"LONG": -minimo, "SHORT": massimo}
    return {"ieri": ieri, "adesso": ieri * (1 + var / 100), "var": var, "apertura": apertura, "volume": volume, "estremi": {"LONG": minimo, "SHORT": massimo},
            "tocchi": {lato: {x: (ora(f"2026-11-18 {alle}"), come) for x in CA.LIVELLI[lato] if contro[lato] >= x - CA.TOLLERANZA} for lato in CA.VERSO}}


def scheda(ticker, livello, m, lato="LONG", classe="normale", perche=(), solito=9.6, nome=None):
    return {"ticker": ticker, "nome": nome or CA.TITOLI.get(ticker, ticker), "livello": livello, "classe": classe, "giudizio": CA.giudizio(classe, livello, lato),
            "perche": list(perche), "misura": m, "solito": solito if classe else None, "scambi": 1e9}


class FonteCrolli:
    """Barre a 5 minuti sintetiche, {ticker: (apertura, chiusure)}, con ieri tutti a 100, e candele giornaliere: {ticker: (oscillazione %, azioni al giorno)};
    di norma 10% e 10 milioni. Dal vivo l'ultima barra è in corso. L'elenco dei più mossi ha tutti i titoli fuori da TITOLI."""

    def __init__(self, titoli, giorno=GIORNO, storico=False, meta=None, abitudini=None, elenco=True, notizie=None):
        self.titoli, self.storico, self.meta, self.chi, self.elenco, self.titoli_giornali, self.chieste, self.lette = titoli, storico, meta or {}, abitudini or {}, elenco, notizie or {}, [], []
        self.barre = {s: barre(*x, giorno=giorno, sedute=2) for s, x in titoli.items()}

    def barre5(self, s, o):
        self.chieste.append(s)
        return self.barre[s], self.meta.get(s, {})

    def giornaliere(self, s):
        self.lette.append(s)
        oscilla, volume = self.chi.get(s, (10.0, 1e7))
        A, meta = storia(np.full(40, 100.0), GIORNO, volume=volume)          # l'ultima candela è quella di oggi: non conta
        A["h"], A["l"], A["h"][-1], A["v"][-1] = A["h"] + oscilla / 2, A["l"] - oscilla / 2, 500.0, 9e9
        return A, meta

    def mossi(self, o):
        if not self.elenco:
            raise OSError("elenco spento")
        return {s: {"nome": f"Società {s}", "minimo": (min(c) - 100), "massimo": (max(c) - 100), "scambi": 100 * self.chi.get(s, (0, 1e7))[1]}
                for s, (_, c) in self.titoli.items() if s not in CA.TITOLI}

    def notizie(self, s, nome, o, ore):
        assert ore == 24
        return self.titoli_giornali.get(s)

    def cambio(self, o):
        return dict(FX, ts=int(o.timestamp()))


def test_crolli_misura():
    """I livelli toccati, a che ora e da che parte; la chiusura di ieri, quella ufficiale quando c'è; dal vivo gli estremi si controllano."""
    s = CE.seduta(GIORNO, "US")
    B = barre(99.0, [98.0, 95.06, 95.04, 91.0, 92.0, 87.9, 93.0])          # il minimo di ogni barra è 0,001 sotto la chiusura più bassa
    m = CA.misura(B, {}, ora("2026-11-18 16:10"), s, False)
    tocchi = lambda x, lato="LONG": {k: (f"{q:%H:%M}", c) for k, (q, c) in x["tocchi"][lato].items()}          # noqa: E731
    assert tocchi(m) == {5: ("15:40", "dopo"), 8: ("15:45", "dopo"), 10: ("15:55", "dopo"), 12: ("15:55", "dopo")} and m["tocchi"]["SHORT"] == {}, m
    assert m["ieri"] == 100 and m["adesso"] == 93 and abs(m["var"] + 7) < 1e-9 and abs(m["apertura"] + 1) < 1e-9 and m["volume"] == 7 * 2000.0
    assert abs(m["estremi"]["LONG"] + 12.101) < 1e-9 and abs(m["estremi"]["SHORT"] + 0.999) < 1e-9
    a = lambda o, live=False: CA.misura(B, {}, ora(f"2026-11-18 {o}"), s, live)          # noqa: E731
    assert a("15:34") is None and not a("15:30", True)["tocchi"]["LONG"] and a("15:30", True)["adesso"] == 98             # nel passato solo barre chiuse
    assert not a("15:40")["tocchi"]["LONG"] and list(a("15:40", True)["tocchi"]["LONG"]) == [5] == list(a("15:45")["tocchi"]["LONG"])       # −4,941% no, −4,961% sì: si legge −5,0%
    assert a("15:29", True) is None and CA.misura(B, {}, ora("2026-11-19 16:00"), CE.seduta(dt.date(2026, 11, 19), "US"), True) is None      # nessuno scambio oggi
    B = barre(91.9, [94.0, 91.0, 89.9])                                    # apre già sotto −8%: vale per −5% e −8%, non per −10%
    assert {k: c for k, (_, c) in CA.misura(B, {}, ora("2026-11-18 15:45"), s, False)["tocchi"]["LONG"].items()} == {5: "apertura", 8: "apertura", 10: "dopo"}
    B = barre(108.0, [107.0, 109.94, 109.96, 104.0])                      # e dall'altra parte: una salita, a +8% già all'apertura
    m = CA.misura(B, {}, ora("2026-11-18 15:50"), s, False)
    assert tocchi(m, "SHORT") == {8: ("15:30", "apertura"), 10: ("15:40", "dopo")} and m["tocchi"]["LONG"] == {} and abs(m["estremi"]["SHORT"] - 9.961) < 1e-9
    # la chiusura ufficiale di ieri vale più dell'ultima barra; se distano troppo (frazionamento, dato vecchio) il titolo si salta
    B, o = barre(99.0, [97.0, 96.5]), ora("2026-11-18 15:42")
    testa = lambda **k: dict({"exchangeTimezoneName": "America/New_York", "regularMarketTime": int(o.timestamp())}, **k)          # noqa: E731
    v = lambda **k: CA.misura(B, testa(**k), o, s, True)          # noqa: E731
    giu = lambda **k: list(v(**k)["tocchi"]["LONG"])          # noqa: E731
    assert v()["ieri"] == 100 and v(previousClose=102.0)["ieri"] == 102 and giu(previousClose=102.0) == [5] and giu() == []
    assert v(previousClose=103.1) is None and v(previousClose=50.0) is None and v(previousClose=97.2)["ieri"] == 97.2 and v(previousClose=96.9) is None
    assert CA.misura(B, testa(previousClose=102.0), o, s, False)["ieri"] == 100                                    # nel passato i dati di testa sono di oggi: non valgono
    # prezzo, minimo e massimo ufficiali: un estremo che non confermano è uno scambio sbagliato
    B["l"][-2], B["h"][-1] = 60.0, 140.0
    assert giu() == [5, 8, 10, 12] and giu(regularMarketDayLow=96.4) == [] and abs(v(regularMarketDayLow=96.4)["estremi"]["LONG"] + 3.6) < 1e-9
    assert giu(regularMarketDayLow=91.5) == [5, 8] and v(regularMarketPrice=95.5)["adesso"] == 95.5
    assert list(v()["tocchi"]["SHORT"]) == [8, 10, 12] and v(regularMarketDayHigh=99.2)["tocchi"]["SHORT"] == {} and abs(v(regularMarketDayHigh=99.2)["estremi"]["SHORT"] + 0.8) < 1e-9
    fermo = CA.misura(B, testa(regularMarketPrice=99.5, regularMarketDayLow=96.4, regularMarketTime=int(ora("2026-11-17 22:00").timestamp())), o, s, True)
    assert fermo["ieri"] == 99.5 and fermo["adesso"] == 96.5 and list(fermo["tocchi"]["LONG"]) == [5, 8, 10, 12]     # testa ancora ferma a ieri: il suo prezzo è la chiusura di ieri
    # manca la seduta di ieri: niente misura; con la chiusura ufficiale sì
    manca = {k: x[(B["t"] < ora("2026-11-17 00:00").timestamp()) | (B["t"] > ora("2026-11-18 00:00").timestamp())] for k, x in B.items()}
    assert CA.misura(manca, {}, o, s, True) is None and CA.misura(manca, testa(previousClose=100.0), o, s, True)["ieri"] == 100
    solo = {k: x[B["t"] > ora("2026-11-18 00:00").timestamp()] for k, x in B.items()}
    assert CA.misura(solo, {}, o, s, True) is None and CA.misura(solo, testa(previousClose=100.0), o, s, True)["ieri"] == 100


def test_crolli_valutazione():
    """Come si muove di solito un titolo e quando un movimento è anomalo, soglia per soglia."""
    c = np.r_[np.full(19, 100.0), np.linspace(101.0, 120.0, 20), 60.0]                 # l'ultima è la candela di oggi: non conta
    A, meta = storia(c, GIORNO, volume=np.r_[np.full(19, 5e6), np.full(20, 1e6), 9e9])
    A["h"], A["l"] = A["c"] + 6.0, A["c"] - 3.0                                        # ogni giorno 9 dollari di escursione, più del salto dalla chiusura prima
    x = CA.abitudini(A, meta, GIORNO)
    assert x == {"solito": 7.5, "volume": 1000000, "scambi": round(1e6 * np.linspace(101, 120, 20).mean()), "mese": 20.0}, x          # 9 su 120; +20% da 100
    A["h"][-3] = A["c"][-4] - 30.0                                                     # un salto notturno: conta la chiusura prima
    A["l"][-3] = A["c"][-4] - 51.0
    A["h"][-5], A["l"][-5] = A["c"][-6] + 40.0, A["c"][-6] + 20.0                      # e uno in su
    assert CA.abitudini(A, meta, GIORNO)["solito"] == round((9 * 12 + 51 + 40) / 14 / 120 * 100, 2)
    for B in ({k: v[-21:] for k, v in A.items()}, dict(A, v=A["v"] * 0)):              # 20 candele prima di oggi, o nessuno scambio
        assert errore(CA.abitudini, B, meta, GIORNO), "le abitudini senza dati"
    chi = {"solito": 6.0, "volume": 1e6, "scambi": 1e9, "mese": 0.0}
    classe = lambda m, lato="LONG", **k: CA.valuta(m, lato, dict(chi, **k))[0]          # noqa: E731
    assert CA.valuta(mossa(-8.0), "LONG", chi) == ("normale", []) and classe(mossa(-13.2)) == "normale" and classe(mossa(-13.3)) == "anomalo"          # 2,2 volte 6
    assert classe(mossa(-8.0), solito=5.0) == "normale" and classe(mossa(-8.0), solito=4.99) == "anomalo"
    assert classe(mossa(-9.0, apertura=-7.9)) == "normale" and classe(mossa(-9.0, apertura=-8.0)) == "anomalo" and classe(mossa(-9.0, apertura=8.0)) == "normale"
    assert classe(mossa(-8.0, volume=1.5e6)) == "normale" and classe(mossa(-8.0, volume=1.51e6)) == "anomalo"
    assert classe(mossa(-8.0), mese=60.0) == "normale" and classe(mossa(8.0), "SHORT", mese=19.9) == "normale" and classe(mossa(8.0), "SHORT", mese=20.0) == "anomalo"
    assert classe(mossa(9.0, apertura=8.0), "SHORT") == "anomalo" and classe(mossa(9.0, apertura=-8.0), "SHORT") == "normale"
    assert CA.valuta(mossa(14.0, apertura=9.0, volume=3e6), "SHORT", dict(chi, mese=57.4)) == ("anomalo", [
        "nell'ultimo mese era già salito del 57%, e chi corre così spesso continua", "di solito si muove solo del 6,0% al giorno",
        "ha aperto già a +9,0%: di solito c'è una notizia", "ha già scambiato 3,0 volte una giornata normale"])
    # il giudizio segue le prove: un crollo normale vale da dove in media ha reso; le tabelle hanno gli stessi livelli
    g = lambda *a: CA.giudizio(*a)          # noqa: E731
    assert [g("normale", x, "LONG") for x in (5, 8, 10, 12, 15)] == ["presto", "guarda", "guarda", "guarda", "guarda"] and g("anomalo", 8, "LONG") == "lascia" == g("anomalo", 8, "SHORT")
    assert g("normale", 12, "SHORT") == "rischio" and g(None, 8, "LONG") == "" and set(CA.PROVE) == set(CA.RECENTI) == set(CA.STRADA) == set(CA.LIVELLI) == set(CA.VERSO)
    for lato, livelli in CA.LIVELLI.items():
        assert tuple(CA.TRE_X[lato]) == livelli and all(abs(m) < 40 for v in CA.TRE_X[lato].values() for m in v)
        for tabella in (CA.PROVE, CA.RECENTI):
            assert {k: tuple(v) for k, v in tabella[lato].items()} == {"normale": livelli, "anomalo": livelli}
            assert all(n > 30 and 0 < m < 100 and 0 < p < 100 and -40 < media < 40 for v in tabella[lato].values() for n, m, p, media in v.values())
    assert CA.strada("LONG", 8, 6.4) == CA.strada("LONG", 12, 4.5) == (2.3, 2.4) and CA.strada("LONG", 8, 4.4) == (1.5, 1.8) and CA.strada("LONG", 5, 0.5) == (0.5, 0.9)
    assert CA.strada("SHORT", 10, 3.0) == (0.9, 2.4) and len(CA.TITOLI) == 8


def test_crolli_livelli_e_leva():
    f = lambda M, av=None, lato="LONG": [(t, liv) for t, liv, _ in CA.nuovi_livelli(M, {k: {"livello": x} for k, x in (av or {}).items()}, lato)]          # noqa: E731
    M = {"MSTR": mossa(-5.2), "COIN": mossa(-9.0, -10.4), "NBIS": mossa(-4.9), "SNDK": mossa(-2.9, -8.3), "ASTS": mossa(-3.0, -5.0), "IONQ": mossa(3.0), "AMD": mossa(-7.9),
         "NVDA": mossa(-8.0), "QBTS": mossa(-4.7, -8.3)}
    assert f(M) == [("MSTR", 5), ("COIN", 10), ("ASTS", 5), ("NVDA", 8), ("QBTS", 5)]          # il livello più lontano a cui il titolo è ancora vicino (60% della strada)
    assert f(M, {"COIN": 8, "MSTR": 5, "ASTS": 8}) == [("COIN", 10), ("NVDA", 8), ("QBTS", 5)] and f(M, {"COIN": 10, "MSTR": 5, "ASTS": 5, "NVDA": 8, "QBTS": 5}) == []
    M = {"MSTR": mossa(8.0), "COIN": mossa(4.7, massimo=8.0), "AMD": mossa(9.9), "NVDA": mossa(12.3), "NBIS": mossa(-12.0)}
    assert f(M, lato="SHORT") == [("MSTR", 8), ("NVDA", 12)]                                     # gli altri titoli da +10%
    # la leva vera è quella del meccanismo: +1% del titolo da −8% (cioè +0,92 punti da ieri) vale 5 × 0,92 = 4,6 punti su un certificato sceso a 60
    leve = lambda lato, *x: [round(CA.leva_vera(5, v, lato), 2) for v in x]          # noqa: E731
    assert leve("LONG", 0.0, -5.0, -8.0, -10.0, -12.0) == [5.0, 6.33, 7.67, 9.0, 11.0] and leve("SHORT", 0.0, 8.0, 10.0, 12.0) == [5.0, 9.0, 11.0, 14.0]
    assert abs(CA.leva_vera(5, -8.0, "LONG") - 4.6 / 60 * 100) < 1e-9 and round(CA.leva_vera(3, -10.0, "LONG"), 2) == 3.86
    assert [round(CA.perdita_adeguamento(5, x, "LONG"), 1) for x in (-5.0, -8.0, -10.0)] == [73.3, 66.7, 60.0] and round(CA.perdita_adeguamento(5, 8.0, "SHORT"), 1) == 66.7
    assert CA.adeguato(mossa(-9.0, -16.0), "LONG") and not CA.adeguato(mossa(-15.9), "LONG") and CA.adeguato(mossa(16.0), "SHORT") and not CA.adeguato(mossa(16.0), "LONG")
    # il valore del certificato (ieri = 1): a −16% ne resta un quinto e la leva riparte da lì; e di nuovo dopo un altro 16%
    v = lambda *a: round(CA.valore(5, *a), 6)          # noqa: E731
    assert v(-8.0, -8.0, "LONG") == 0.6 and v(8.0, 8.0, "SHORT") == 0.6 and v(-8.0, -15.9, "LONG") == 0.6 and v(8.0, -3.0, "LONG") == 1.4
    assert v(-16.0, -16.0, "LONG") == 0.2 and v(-8.0, -16.0, "LONG") == round(0.2 * (1 + 5 * (0.92 / 0.84 - 1)), 6) and v(-30.0, -30.0, "LONG") == round(0.04 * (1 + 5 * (0.70 / 0.7056 - 1)), 6)
    assert v(10.0, 16.0, "SHORT") == round(0.2 * (1 - 5 * (1.10 / 1.16 - 1)), 6)
    # il pareggio: rifatto a mano con 100 € di certificato, 0,99 € a ordine e l'1,56% tra acquisto e vendita
    p = CA.pareggio(5, -5.0, "LONG", 100, 0.99)
    assert abs((100 - 0.99) * (1 - 0.0156) * (1 + p / 100 * 5 * 0.95 / 0.75) - (100 + 0.99)) < 1e-9 and round(p, 2) == 0.57
    assert round(CA.pareggio(5, -5.0, "LONG", 500, 0.99), 2) == 0.31 and round(CA.pareggio(5, -8.0, "LONG", 100, 0.0), 2) == 0.21 and CA.pareggio(5, 8.0, "SHORT", 100, 0.99) > 0


def test_crolli_orari():
    """Dall'apertura di New York a mezz'ora prima della chiusura, solo se anche Scalable Capital è aperta."""
    f = lambda s: bool(CA.finestra(ora(s)))          # noqa: E731
    assert [f(f"2026-11-18 {x}") for x in ("10:00", "15:29", "15:30", "21:29", "21:30", "22:10")] == [False, False, True, True, False, False]
    assert [f(f"2026-11-27 {x}") for x in ("15:30", "18:29", "18:30")] == [True, True, False]                       # mezza seduta
    assert [f(f"2026-10-30 {x}") for x in ("14:29", "14:30", "20:29", "20:30")] == [False, True, True, False]         # ora legale sfasata
    assert not any(f(f"{g} 16:00") for g in ("2026-11-21", "2026-11-26", "2026-12-24", "2026-12-25", "2026-12-30", "2026-12-31", "2027-03-29")) and f("2026-12-28 15:30")


def test_crolli_testo():
    """Tutto il messaggio, riga per riga, per i crolli e per le salite."""
    o, fine, n = ora("2026-11-18 16:20"), ora("2026-11-18 22:00"), {"fonte": "Google News", "ts": int(ora("2026-11-18 14:05").timestamp()), "titolo": "Bitcoin  scende sotto\n48.000 dollari"}
    t = NT.testo_crolli(o, "LONG", [scheda("MSTR", 8, mossa(-8.0, -8.4, ieri=50.0))], fine, FX, notizie={"MSTR": n}, commissione=0.99)
    assert t.split("\n") == [
        "⚡ [INTRADAY A LEVA - CHIUDERE IN GIORNATA] -> TITOLI CHE CROLLANO, DA VALUTARE PER LA LEVA LONG", "Ore 16:20. Non sono segnali di acquisto", "",
        "MSTR · Strategy: ha toccato −8% alle 16:15", "Adesso $46,00 (~€43,81), −8,0% da ieri. Minimo di oggi −8,4%",
        "VALUTAZIONE: da guardare. È un crollo normale per questo titolo, che di solito in un giorno si muove del 9,6%",
        "Nei casi simili, da qui a sera: una volta su due è risalito almeno a $47,06 (~€44,82), +2,3%; una volta su due è sceso ancora almeno a $44,90 (~€42,76), −2,4%",
        "Un 5x Long comprato adesso si muove 7,7 volte il titolo (un 3x 3,6). Con 100 € torni in pari se il titolo arriva a $46,22 (~€44,02), +0,47%. Se arriva a −16% da ieri perdi il 67%",
        "Prossimi livelli: −10% a $45,00 (~€42,86), −12% a $44,00 (~€41,90)", "Ultima notizia (Google News, 18/11 14:05): Bitcoin scende sotto 48.000 dollari", "",
        "Com'è andata con un 5x comprato lì e venduto a fine seduta, tolto solo lo spread (dal 2024 | ultime 60 sedute):",
        "- crolli normali a −8%: in guadagno 52% | 41%, in media +2,1% | −2,8% (con un 3x +0,2% | −2,0%). Risaliti almeno dell'1% prima di sera: 72% | 66%",
        "Con 100 € togli anche €1,98 di commissioni per i due ordini", "",
        "Se compri, usa un Ordine Limite e vendi entro le 21:40: di notte un gap può azzerare un certificato",
        "I prezzi sono del titolo a New York, non del certificato; euro al cambio 1,0500", NT.AVVERTENZA], t
    t = NT.testo_crolli(o, "SHORT", [scheda("COIN", 8, mossa(8.0, massimo=8.6, come="apertura"), "SHORT", solito=8.1)], fine, None, {"motivo": "volumi bassi"}, commissione=0.0)
    assert t.split("\n") == [
        "⚡ [INTRADAY A LEVA - CHIUDERE IN GIORNATA] -> TITOLI CHE SALGONO MOLTO, DA VALUTARE PER LA LEVA SHORT", NT.AVVISO_LIQUIDITA,
        "Ore 16:20. Non sono segnali di acquisto: nelle prove la leva short dopo una salita in media ha perso", "",
        "COIN · Coinbase: ha aperto già sopra +8%", "Adesso $108,00, +8,0% da ieri. Massimo di oggi +8,6%",
        "VALUTAZIONE: rischioso, chi sale tanto spesso continua. È una salita normale per questo titolo, che di solito in un giorno si muove dell'8,1%",
        "Nei casi simili, da qui a sera: una volta su due è sceso almeno a $105,95, −1,9%; una volta su due è salito ancora almeno a $110,27, +2,1%",
        "Un 5x Short comprato adesso si muove 9,0 volte il titolo (un 3x 4,3). Con 100 € torni in pari se il titolo arriva a $107,81, −0,18%. Se arriva a +16% da ieri perdi il 67%",
        "Prossimi livelli: +10% a $110,00, +12% a $112,00", "",
        "Com'è andata con un 5x comprato lì e venduto a fine seduta, tolto solo lo spread (dal 2024 | ultime 60 sedute):",
        "- salite normali a +8%: in guadagno 42% | 46%, in media −6,1% | −1,2% (con un 3x −4,2% | −1,6%). Scesi almeno dell'1% prima di sera: 63% | 60%", "",
        "Se compri, usa un Ordine Limite e vendi entro le 21:40: di notte un gap può azzerare un certificato. Mai oltre 3x finché la liquidità è ridotta: volumi bassi",
        "I prezzi sono del titolo a New York, non del certificato", NT.AVVERTENZA], t
    # tre per esteso, gli altri in una riga; gli anomali solo se è uno degli otto; le prove una volta sola per livello
    S = [scheda("NVDA", 10, mossa(-10.2), nome="NVIDIA"), scheda("QBTS", 5, mossa(-5.5)), scheda("SNDK", 8, mossa(-17.0, -17.0), classe="anomalo", perche=["uno", "due"]),
         scheda("COIN", 5, mossa(-5.1)), scheda("CRWV", 5, mossa(-5.2), classe=None), scheda("AMD", 8, mossa(-9.0), classe="anomalo", perche=["ha aperto già a −9,0%", "due"], nome="AMD Inc")]
    r = NT.testo_crolli(o, "LONG", S, fine, None).split("\n")
    assert [x.split(" ·")[0] for x in r if " · " in x and not x.startswith("- ")] == ["NVDA", "QBTS", "SNDK"] and "VALUTAZIONE: meglio lasciarlo stare. Crollo anomalo: uno; due" in r
    assert "VALUTAZIONE: è presto, in casi simili ha reso solo da −8% in giù. È un calo normale per questo titolo, che di solito in un giorno si muove del 9,6%" in r
    assert r[r.index("ANCHE") + 1:r.index("ANCHE") + 4] == ["- COIN · Coinbase, −5,1% a $94,90: è presto, calo normale", "- CRWV · CoreWeave, −5,2% a $94,80: senza valutazione",
                                                            "- AMD · AMD Inc, −9,0% a $91,00: meglio lasciarlo stare, ha aperto già a −9,0%"]
    assert [x.split(":")[0] for x in r if x.startswith("- crolli")] == ["- crolli normali a −5%", "- crolli normali a −10%", "- crolli anomali a −8%"]
    assert ["con un 3x" in x for x in r if x.startswith("- crolli")] == [True, True, False]
    assert sum(x.startswith("Nei casi simili") for x in r) == 2 and sum("si sono adeguati a seduta aperta" in x for x in r) == 1 == sum("oltre −16%" in x for x in r)
    r = NT.testo_crolli(o, "LONG", [scheda("CRWV", 12, mossa(-12.5), classe=None)], fine, None).split("\n")
    assert "VALUTAZIONE: non disponibile, mancano le candele giornaliere" in r and not any("livelli" in x or x.startswith("- ") or "tolto solo lo spread" in x for x in r) and "\n\n\n" not in "\n".join(r)
    r = NT.testo_crolli(o, "SHORT", [scheda("AMD", 10, mossa(10.5), "SHORT", "anomalo", ["corre"]), scheda("MU", 10, mossa(10.1), "SHORT", nome="Micron")], fine, None).split("\n")
    assert [x for x in r if " · " in x] == ["MU · Micron: ha toccato +10% alle 16:15", "- AMD · AMD, +10,5% a $110,50: meglio lasciarlo stare, corre"]
    # un livello aggiunto a mano non ha prove: il messaggio esce lo stesso, senza inventarle
    with Sostituisci(CA, LIVELLI={"LONG": (5, 8, 10, 12, 15), "SHORT": (8, 10, 12)}):
        t = NT.testo_crolli(o, "LONG", [scheda("MSTR", 15, mossa(-15.2))], fine, FX)
        assert "MSTR · Strategy: ha toccato −15% alle 16:15" in t and "VALUTAZIONE: da guardare" in t and "tolto solo lo spread" not in t and "commissioni" not in t and "\n- " not in t and "\n\n\n" not in t
    # una giornata nera: tutti i titoli sono nominati, dodici in un messaggio solo; quaranta con nomi e notizie lunghissimi al massimo in due
    scudo, S = {"motivo": "periodo festivo di fine anno (20/12-03/01)"}, [scheda(x, 8, mossa(-8.5, ieri=123.0)) for x in [*CA.TITOLI, *(f"T{i:03d}" for i in range(32))]]
    t = NT.testo_crolli(o, "LONG", S[:12], fine, FX, scudo, {x["ticker"]: n for x in S}, 0.99)
    assert len(NT.parti(t)) == 1 and all(x["ticker"] in t for x in S[:12]) and "- e poi T003 −8,5%" in t
    t = NT.testo_crolli(o, "LONG", [dict(x, nome="Una società dal nome piuttosto lungo Inc") for x in S], fine, FX, scudo, {x["ticker"]: dict(n, titolo="parola " * 40) for x in S}, 0.99)
    assert len(NT.parti(t)) == 2 and all(x["ticker"] in t for x in S) and "- e poi T003 −8,5%, T004 −8,5%" in t and max(len(x) for x in t.split("\n") if x.startswith("Ultima")) < 175
    assert [NT.del_(x) for x in (0.47, 1.0, 1.9, 5.0, 8.1, 10.9, 11.2, 18.0, 80.0)] == ["dello 0,5%", "dell'1,0%", "dell'1,9%", "del 5,0%", "dell'8,1%", "del 10,9%", "dell'11,2%", "del 18,0%", "dell'80,0%"]


def test_crolli_giro():
    """Un avviso per titolo, livello e verso al giorno, anche tra giri diversi; con /pausa, senza Telegram e con i dati che mancano."""
    azzera_memoria()
    log, giro = [], lambda s, F, **k: CA.giro(ora(f"2026-11-18 {s}"), fonte=F, log=log.append, **k)
    piatti = {t: (100.0, [100.0] * 78) for t in CA.TITOLI}
    F = FonteCrolli(dict(piatti, MSTR=(99.0, [98.0, 94.9, 94.0, 91.5, 91.0, 89.5] + [89.8] * 72), IONQ=(100.0, [99.0] * 3 + [94.5] * 75)))
    # i titoli per esteso di ogni messaggio, con il loro livello
    titoli = lambda: [[x.split(" · ")[0] + x.split(": ha ")[1].split("%")[0].split()[-1].strip("−+") for x in t.split("\n") if ": ha " in x] for t in messaggi(log)]          # noqa: E731
    assert giro("15:20", F) == 0 and F.chieste == [] and not os.path.exists(CE.percorso(NT.STATO_FILE))              # borsa chiusa: non chiede nemmeno i dati
    assert giro("15:31", F) == 0 and sorted(F.chieste) == sorted(CA.TITOLI) and F.lette == [] and titoli() == []
    assert giro("15:36", F) == 0 and giro("15:41", F) == 0 and titoli() == [["MSTR5"]]
    assert giro("15:46", F) == 0 and titoli() == [["MSTR5"], ["MSTR8", "IONQ5"]]                                      # due insieme: un messaggio solo
    assert giro("15:51", F) == 0 and giro("15:56", F) == 0 and giro("16:01", F) == 0 and giro("21:25", F) == 0 and titoli()[2:] == [["MSTR10"]]
    st = NT.carica_stato(GIORNO)
    assert st["crolli"]["avvisati"] == {"LONG": {"MSTR": {"livello": 10, "classe": "normale"}, "IONQ": {"livello": 5, "classe": "normale"}}, "SHORT": {}} and F.lette == ["MSTR", "IONQ"]
    assert [(x["ora"], x["ticker"], x["livello"], x["ieri"]) for x in st["invii"]] == [("15:36", "MSTR", 5, 100.0), ("15:46", "MSTR", 8, 100.0), ("15:46", "IONQ", 5, 100.0), ("15:56", "MSTR", 10, 100.0)]
    assert {(x["tipo"], x["lato"], x["classe"]) for x in st["invii"]} == {("crollo", "LONG", "normale")} and st["invii"][0]["ts"] == ora("2026-11-18 15:36").timestamp()
    assert giro("21:30", F) == 0 and len(messaggi(log)) == 3 and NT.carica_stato(dt.date(2026, 11, 19))["crolli"] == {}                 # il giorno dopo si riparte da zero
    # crolli e salite insieme: un messaggio per verso, con la notizia; stesso titolo prima giù e poi su
    azzera_memoria()
    log.clear()
    N = {"fonte": "Finnhub", "titoli": [{"ts": 1795010000, "titolo": "vecchia"}, {"ts": 1795012000, "titolo": "nuova"}]}
    F = FonteCrolli(dict(piatti, MSTR=(99.0, [94.9] + [110.5] * 77), COIN=(100.0, [108.1] * 78)), notizie={"MSTR": N})
    assert giro("15:31", F) == 0 and giro("15:36", F) == 0 and giro("15:41", F) == 0 and titoli() == [["MSTR5"], ["COIN8"], ["MSTR10"]]
    t = messaggi(log)
    assert ["LEVA LONG" in x.split("\n")[0] for x in t] == [True, False, False] and ": nuova" in t[0] and "vecchia" not in t[0] and "Ultima notizia" not in t[1]
    assert [(x["tipo"], x["lato"]) for x in NT.carica_stato(GIORNO)["invii"]] == [("crollo", "LONG"), ("salita", "SHORT"), ("salita", "SHORT")]
    # in pausa non scrive e non segna: alla ripresa avvisa; se Telegram non risponde riprova al giro dopo
    azzera_memoria()
    log.clear()
    F = FonteCrolli(dict(piatti, MSTR=(99.0, [98.0, 94.9, 94.0, 91.5] + [91.0] * 74)))
    CE.ricorda(paused=True, in_pausa_dal="2026-11-18T09:20")
    assert giro("15:41", F) == 0 and F.chieste == [] and not messaggi(log)
    CE.ricorda(paused=False, in_pausa_dal=None)
    with Sostituisci(NT, invia=lambda t, log=None: False):
        assert giro("15:41", F) == 0 and NT.carica_stato(GIORNO)["crolli"]["avvisati"] == {"LONG": {}, "SHORT": {}} and NT.carica_stato(GIORNO)["invii"] == []
    assert giro("15:46", F) == 0 and titoli() == [["MSTR8"]]
    # nel passato conta solo la barra già chiusa; titoli che mancano: si va avanti con gli altri, e senza candele giornaliere l'avviso parte senza valutazione
    azzera_memoria()
    log.clear()
    P = FonteCrolli({k: F.titoli[k] for k in ("MSTR", "COIN")}, storico=True, elenco=False)
    P.giornaliere = lambda s: ({k: v[-5:] for k, v in FonteCrolli.giornaliere(P, s)[0].items()}, {})
    assert giro("15:36", P, storico=True) == 0 and titoli() == [] and giro("15:40", P, storico=True) == 0 and titoli() == [["MSTR5"]]
    assert "VALUTAZIONE: non disponibile" in messaggi(log)[0] and "crolli e salite, senza dati sicuri di oggi: NBIS, SNDK, ASTS, QBTS, IONQ, CRWV" in log
    assert "elenco dei titoli più mossi non disponibile (OSError: elenco spento): guardo solo gli otto di sempre" in log
    # nessun dato: il giro fallisce, un avviso di servizio al terzo di fila, e il contatore delle scansioni resta il suo
    azzera_memoria()
    log.clear()
    with Sostituisci(traceback, format_exc=lambda: "traccia"):
        assert [giro(f"16:{m:02d}", FonteCrolli({})) for m in (0, 5, 10, 15)] == [1] * 4
    assert [t.split("\n")[:3] for t in messaggi(log)] == [[NT.SERVIZIO, "3 letture di fila di crolli e salite non riuscite (ultima alle 16:10).",
                                                          "Errore: RuntimeError: barre a 5 minuti non disponibili per nessuno dei 8 titoli"]]
    st = NT.carica_stato(GIORNO)
    assert st["errori_consecutivi"] == 0 and st["crolli"]["errori_consecutivi"] == 4 and giro("16:20", F) == 0 and NT.carica_stato(GIORNO)["crolli"]["errori_consecutivi"] == 0
    # l'ordine nel giro vero, e un guasto qui non ferma la scansione
    fatte = []
    segna = lambda x, codice=0: lambda *a, **k: fatte.append(x) or codice          # noqa: E731
    with Sostituisci(HE, giro=segna("indici")), Sostituisci(CA, giro=segna("crolli", 1)), Sostituisci(SE, esegui_scansione=segna("scansione")):
        assert CE.esegui(["scansione"], ora("2026-11-18 16:00"), False) == 1 and fatte == ["indici", "crolli", "scansione"]
    azzera_memoria()


def test_crolli_altri_titoli():
    """I titoli fuori dagli otto: dagli elenchi di Yahoo, solo se molto scambiati, con un riposo tra un messaggio e l'altro; gli anomali accompagnano."""
    azzera_memoria()
    log, giro = [], lambda s, F: CA.giro(ora(f"2026-11-18 {s}"), fonte=F, log=log.append)
    piatti = {t: (100.0, [100.0] * 78) for t in CA.TITOLI}
    dalle = lambda n, p, prima=99.0: (99.0, [prima] * n + [p] * (78 - n))          # noqa: E731
    # NVDA giù alle 15:30, AMD anomalo (di solito si muove poco), MU poco scambiato, TSLA alle 15:35, ORCL sale del 9%: sotto il primo livello delle salite
    F = FonteCrolli(dict(piatti, NVDA=dalle(0, 91.5), AMD=dalle(0, 91.0), MU=dalle(0, 91.0), TSLA=dalle(1, 91.0), ORCL=dalle(0, 109.0), APP=dalle(0, 97.0)),
                    abitudini={"AMD": (3.0, 1e7), "MU": (10.0, 2.9e6), "ORCL": (10.0, 1e7)})
    righe = lambda t: [x for x in t.split("\n") if " · " in x]          # noqa: E731
    assert giro("15:31", F) == 0 and [righe(t) for t in messaggi(log)] == [[
        "NVDA · Società NVDA: ha toccato −8% alle 15:30", "- AMD · Società AMD, −9,0% a $91,00 (~€86,67): meglio lasciarlo stare, di solito si muove solo del 3,0% al giorno"]]
    assert "APP" not in F.chieste and "MU" in F.chieste and "MU" not in str(NT.carica_stato(GIORNO)["crolli"]["avvisati"])          # APP non si è mosso abbastanza per l'elenco
    assert giro("15:41", F) == 0 and len(messaggi(log)) == 1 and any(r.startswith("crolli a un livello nuovo, senza messaggio: TSLA −9,0% (normale)") for r in log)          # riposo di 15 minuti
    assert giro("15:46", F) == 0 and [r.split(":")[0] for r in righe(messaggi(log)[1])] == ["TSLA · Società TSLA"] and giro("16:20", F) == 0 and len(messaggi(log)) == 2
    # uno degli otto non aspetta il riposo e porta con sé gli altri; un titolo anomalo da solo non fa partire niente, e si dice una volta sola
    azzera_memoria()
    log.clear()
    F = FonteCrolli(dict(piatti, MSTR=dalle(3, 91.9), NVDA=dalle(0, 91.5), TSLA=dalle(2, 91.0), AMD=(99.0, [91.0] * 6 + [89.0] * 72), INTC=dalle(4, 91.0), META=dalle(7, 91.0)), abitudini={"AMD": (3.0, 1e7), "INTC": (3.0, 1e7)})
    assert [giro(x, F) for x in ("15:31", "15:41", "15:46")] == [0] * 3 and [[r.split(" ·")[0] for r in righe(t)] for t in messaggi(log)] == [["NVDA", "- AMD"], ["MSTR", "TSLA"]]
    assert giro("15:51", F) == 0 and giro("16:04", F) == 0 and len(messaggi(log)) == 2
    assert giro("16:10", F) == 0 and [r.split(" ·")[0] for r in righe(messaggi(log)[2])] == ["META", "- INTC"]          # AMD, scesa ancora, non si ripete
    assert NT.carica_stato(GIORNO)["crolli"]["avvisati"]["LONG"]["AMD"] == {"livello": 8, "classe": "anomalo"}
    # un titolo avvisato come normale che scende ancora e diventa anomalo si dice
    azzera_memoria()
    log.clear()
    F = FonteCrolli(dict(piatti, NVDA=(99.0, [91.5] * 6 + [84.0] * 72)), abitudini={"NVDA": (6.0, 1e7)})
    assert giro("15:31", F) == 0 and giro("16:05", F) == 0 and [righe(t)[0] for t in messaggi(log)] == [
        "NVDA · Società NVDA: ha toccato −8% alle 15:30", "- NVDA · Società NVDA, −16,0% a $84,00 (~€80,00): meglio lasciarlo stare, di solito si muove solo del 6,0% al giorno"]
    assert "\nANCHE\n" not in messaggi(log)[1] and "\nVISTI E SCARTATI\n" in messaggi(log)[1] and giro("16:30", F) == 0 and len(messaggi(log)) == 2
    # non più di ELENCO_MAX titoli dall'elenco, i più scambiati
    azzera_memoria()
    F = FonteCrolli(dict(piatti, **{f"T{i:03d}": dalle(0, 91.0) for i in range(60)}), abitudini={f"T{i:03d}": (10.0, 1e7 + i) for i in range(60)})
    assert giro("15:31", F) == 0 and sorted(set(F.chieste) - set(CA.TITOLI)) == [f"T{i:03d}" for i in range(20, 60)]
    azzera_memoria()


def test_crolli_elenchi_di_yahoo():
    """I più mossi dagli elenchi dei peggiori e dei migliori, solo azioni americane con scambi di oggi; nel passato, dal paniere."""
    o = ora("2026-11-18 16:00")
    r = lambda s, **k: dict({"symbol": s, "longName": f"{s} Inc ", "regularMarketPrice": 90.0, "regularMarketPreviousClose": 100.0, "regularMarketDayLow": 88.0, "regularMarketDayHigh": 101.0,          # noqa: E731
                             "averageDailyVolume3Month": 1e7, "regularMarketTime": int(o.timestamp()) - 60, "quoteType": "EQUITY"}, **k)
    elenchi = {"day_losers": [r("AAA"), r("BRK.B", longName=None, shortName="Berkshire"), r("VECCHIO", regularMarketTime=int(ora("2026-11-17 22:00").timestamp())), r("SPY", quoteType="ETF"),
                              r("ZERO", regularMarketPreviousClose=0), r("SENZA", regularMarketPrice=None), r("SAP.DE"), {"symbol": None}],
               "day_gainers": [r("SU", regularMarketPrice=112.0, regularMarketDayLow=None, regularMarketDayHigh=None)]}
    with Sostituisci(MD, righe_screener=lambda nome: elenchi[nome]):
        x = MD.mossi_vivi(o)
        assert list(x) == ["AAA", "BRK-B", "SU"] and {k: round(v, 6) if k != "nome" else v for k, v in x["AAA"].items()} == {"nome": "AAA Inc", "minimo": -12.0, "massimo": 1.0, "scambi": 9e8}
        assert x["BRK-B"]["nome"] == "Berkshire" and round(x["SU"]["minimo"], 6) == round(x["SU"]["massimo"], 6) == 12.0
        elenchi.pop("day_losers")                                          # ne basta uno; se non risponde nessuno è un errore
        assert list(MD.mossi_vivi(o)) == ["SU"] == list(MD.FonteViva(SILENZIO).mossi(o))
        elenchi.pop("day_gainers")
        assert errore(MD.mossi_vivi, o)
    F = MD.FonteStorica(GIORNO, SILENZIO)
    U = {"nomi": {"GIU": "Giù Inc"}, "statistiche": {"titoli": {s: {"prec": 100.0, "prec_data": "2026-11-17", "val20": 5e8} for s in ("GIU", "SAP.DE", "^GSPC")}}}
    with Sostituisci(F, universo=lambda ora: U, stato_oggi=lambda simboli, ora: ({s: {"minimo": 90.0, "massimo": 101.0} for s in simboli}, {})), Sostituisci(
            MD, prec_di=lambda st, seduta: st["prec"] if seduta == dt.date(2026, 11, 17) else None, nome_di=lambda U, s: U["nomi"][s]):
        x = F.mossi(o)
    assert list(x) == ["GIU"] and x["GIU"]["nome"] == "Giù Inc" and round(x["GIU"]["minimo"], 6) == -10 and round(x["GIU"]["massimo"], 6) == 1 and x["GIU"]["scambi"] == 5e8


def test_crolli_esito():
    """La sera: un 5x comprato alla prima barra dopo l'avviso, venduto alle 21:40 o nel punto migliore, tolto lo spread; il conto degli ultimi giorni."""
    azzera_memoria()
    s, netto = CE.seduta(GIORNO, "US"), lambda x: (x * (1 - 0.0156) - 1) * 100
    a = lambda alle="15:41", lato="LONG", t="MSTR", classe="normale", liv=8: {"tipo": "crollo" if lato == "LONG" else "salita", "ticker": t, "lato": lato, "livello": liv, "classe": classe, "ora": alle,          # noqa: E731
                                                                              "ts": int(ora(f"2026-11-18 {alle}").timestamp()), "ieri": 100.0}
    # 15:30 a 92, avviso alle 15:41, si compra all'apertura delle 15:45 (92); massimo 96,001 alle 16:00; alle 21:40 si vende a 94
    B = barre(99.0, [92.0, 92.0, 92.0, 92.0, 92.0, 92.0, 96.0] + [94.0] * 71, sedute=2)
    f, m = CA.esito(B, a(), s)
    assert abs(f - netto(0.70 / 0.60)) < 1e-9 and abs(m - netto((1 - 5 * 0.03999) / 0.60)) < 1e-9, (f, m)          # valori con ieri = 1: 0,60 comprato, 0,70 venduto
    B2 = dict(B, o=np.where(B["t"] == ora("2026-11-18 21:40").timestamp(), 97.0, B["o"]))                            # il prezzo di vendita è quello delle 21:40
    assert abs(CA.esito(B2, a(), s)[0] - netto(0.85 / 0.60)) < 1e-9 and CA.esito(B2, a(), s)[1] == CA.esito(B2, a(), s)[0]
    # lo stesso allo specchio, con un 5x short
    S = barre(101.0, [108.0, 108.0, 108.0, 108.0, 108.0, 108.0, 104.0] + [106.0] * 71, sedute=2)
    f, m = CA.esito(S, a(lato="SHORT"), s)
    assert abs(f - netto(0.70 / 0.60)) < 1e-9 and abs(m - netto((1 - 5 * 0.03999) / 0.60)) < 1e-9
    # se dopo l'acquisto il titolo arriva a −16% il certificato si adegua e la leva riparte da lì; se ci era già arrivato prima, si compra già adeguato
    G = barre(99.0, [92.0] * 6 + [84.0 - 1e-6, 92.0] + [92.0] * 70, sedute=2)
    dopo = 0.2 * (1 + 5 * (0.92 / 0.84 - 1))
    assert abs(CA.esito(G, a(), s)[0] - netto(dopo / 0.60)) < 1e-6
    G = dict(G, o=np.where(G["t"] == ora("2026-11-18 21:40").timestamp(), 94.0, G["o"]))
    assert abs(CA.esito(G, a("16:11"), s)[0] - netto(0.2 * (1 + 5 * (0.94 / 0.84 - 1)) / dopo)) < 1e-6
    assert CA.esito(B, a("21:36"), s) is None and CA.esito({k: v[:-5] for k, v in B.items()}, a(), s) is None          # niente barre dopo l'avviso, o dopo le 21:40
    # il conto: una riga per verso e classe, 60 giorni, rifatta se si ripete
    F = FonteCrolli({"MSTR": (99.0, [92.0] * 6 + [96.0] + [94.0] * 71), "COIN": (101.0, [108.0] * 78), "AMD": (99.0, [90.0] * 78)})
    st = dict(NT.stato_vuoto(GIORNO), invii=[a(t="AMD", classe="anomalo"), a("15:46", "SHORT", "COIN"), a(), a("15:50"), a(t="MANCA"), {"tipo": "segnale", "ticker": "X", "lato": "LONG"}])
    mem = {"crolli": [["2026-09-18", "LONG", "normale", 9, 9, 1.0, 1.0], ["2026-09-19", "LONG", "normale", 2, 1, -4.0, 10.0], ["2026-11-18", "LONG", "normale", 7, 7, 7.0, 7.0]]}
    assert CA.verifica(st, mem, ora("2026-11-18 21:59"), F, SILENZIO) == [] and len(mem["crolli"]) == 3                  # New York è ancora aperta
    log, E = [], CA.verifica(st, mem, ora("2026-11-18 22:25"), F, SILENZIO)
    assert [(x["ticker"], x["ora"], round(f, 1), round(m, 1)) for x, f, m in E] == [("COIN", "15:46", -1.6, -1.6), ("MSTR", "15:41", 14.8, 31.3), ("MSTR", "15:50", 14.8, 31.3), ("AMD", "15:41", -1.6, -1.6)], E
    assert mem["crolli"] == [["2026-09-19", "LONG", "normale", 2, 1, -4.0, 10.0], ["2026-11-18", "LONG", "anomalo", 1, 0, -1.56, round(E[3][2], 2)],
                             ["2026-11-18", "LONG", "normale", 2, 2, round(2 * E[1][1], 2), round(2 * E[1][2], 2)], ["2026-11-18", "SHORT", "normale", 1, 0, -1.56, round(E[0][2], 2)]], mem
    assert CA.verifica(dict(st, invii=[]), mem, ora("2026-11-18 22:25"), F, SILENZIO) == [] and CA.verifica(st, mem, ora("2026-11-26 22:25"), F, SILENZIO) == [] and len(mem["crolli"]) == 4
    r = DT.righe_avvisi(E, mem["crolli"])
    assert r == ["📣 AVVISI SU CROLLI E SALITE: 4. Con un 5x comprato a ogni avviso, tolto solo lo spread:", "- COIN +8% alle 15:46, Short: −1,6% a fine seduta, −1,6% nel punto migliore",
                 "- MSTR −8% alle 15:41, Long: +14,8% a fine seduta, +31,3% nel punto migliore", "- MSTR −8% alle 15:50, Long: +14,8% a fine seduta, +31,3% nel punto migliore",
                 "- AMD −8% alle 15:41, Long (sconsigliato): −1,6% a fine seduta, −1,6% nel punto migliore",
                 "Ultimi 60 giorni, crolli normali: 4 avvisi, 3 in guadagno a fine seduta, in media +6,4%; nel punto migliore +18,1%",
                 "Ultimi 60 giorni, crolli anomali: 1 avviso, 0 in guadagno a fine seduta, in media −1,6%; nel punto migliore −1,6%",
                 "Ultimi 60 giorni, salite normali: 1 avviso, 0 in guadagno a fine seduta, in media −1,6%; nel punto migliore −1,6%"], r
    assert DT.righe_avvisi(E, [], 1.98)[0].endswith("tolto solo lo spread (con 100 € togli anche €1,98 di commissioni):")
    assert DT.righe_avvisi([], mem["crolli"]) == [] and len([x for x in DT.righe_avvisi(E * 5, mem["crolli"]) if x.startswith("- ")]) == DT.AVVISI_RIGHE + 1 and "- e altri 10" in DT.righe_avvisi(E * 5, [])
    t = DT.report(GIORNO, [], pesi(), [], [], None, avvisi=r).split("\n")
    assert t.index(r[0]) < t.index(r[-1]) < next(i for i, x in enumerate(t) if x.startswith("🏛️ INVESTIMENTI VENDUTI"))
    # nell'allenamento vero: gli esiti nel messaggio della sera e in bot_state.json
    stato = NT.carica_stato(GIORNO)
    stato["invii"] = st["invii"][:4]
    NT.salva_stato(stato)
    F.quote = lambda *a: {}
    with Sostituisci(DT, prepara_domani=lambda *a: "", verifica=lambda *a: 0, verifica_ore=lambda *a: 0, diagnostica=lambda *a: []):
        assert DT.allena(ora("2026-11-18 22:30"), fonte=F, fonte_lungo=None, log=log.append) == 0
    assert "- MSTR −8% alle 15:41, Long: +14,8% a fine seduta, +31,3% nel punto migliore" in messaggi(log)[-1].split("\n") and [x[1:4] for x in CE.memoria()["crolli"]] == [
        ["LONG", "anomalo", 1], ["LONG", "normale", 2], ["SHORT", "normale", 1]] and CE.memoria()["ultimo_allenamento"] == "2026-11-18"
    azzera_memoria()


# ---------------------------------------------------------------- motore di ogni ora: S&P 500 e Nasdaq 100

def future(oggi, giorno=GIORNO, sedute=205, passo=300, chiusure=(100.0, 101.0), prima=dt.time(9, 0)):
    """Barre di un future dalle 9:00 alle 22:00 di Roma: `sedute` giorni feriali piatti, con le `chiusure` una dopo l'altra (l'ultimo giorno ha
    la prima), poi `giorno` con le chiusure delle barre `oggi`, la prima delle quali apre a 100."""
    giorni, n = [giorno], 13 * 3600 // passo
    while len(giorni) <= sedute:
        q = giorni[-1] - dt.timedelta(days=1)
        while q.weekday() > 4:
            q -= dt.timedelta(days=1)
        giorni.append(q)
    A = {k: [] for k in "tohlcv"}
    for i, g in reversed(list(enumerate(giorni))):
        prec = 100.0 if not i else chiusure[(i - 1) % len(chiusure)]
        inizio = int(dt.datetime.combine(g, prima, R).timestamp())
        for k, c in enumerate(oggi if not i else [prec] * n):
            for q, x in zip("tohlcv", (inizio + passo * k, prec, max(prec, c), min(prec, c), c, 1.0)):
                A[q].append(x)
            prec = c
    return {k: np.array(v, dtype=np.int64 if k == "t" else float) for k, v in A.items()}


class FonteOre:
    """I future di una giornata sintetica, visti all'ora in cui si chiedono e con `ritardo` minuti di ritardo, come su Yahoo."""
    storico = False

    def __init__(self, oggi, giorno=GIORNO, ritardo=10, simboli=("ES=F", "NQ=F", "GC=F")):
        self.oggi, self.giorno, self.ritardo, self.simboli, self.chieste = oggi, giorno, ritardo, simboli, []
        self.b60 = future([100.0], giorno, passo=3600)

    def barre5(self, s, o):
        self.chieste.append((s, f"{o:%H:%M}"))
        if s not in self.simboli:
            raise RuntimeError("nessun dato")
        fino = o.timestamp() - self.ritardo * 60
        B = future(self.oggi, self.giorno, sedute=20)
        k = B["t"] <= fino                                                # l'ultima barra è ancora aperta
        return {q: v[k] for q, v in B.items()}, {"regularMarketTime": int(fino)}

    def barre60(self, s, o):
        return self.b60

    def cambio(self, o):
        return FX

    def contesto(self, simboli, o):
        return {}


def previsto(atteso, prezzo=100.0, sigma=1.0, quando="2026-11-18 14:00", **k):
    return dict({"atteso": atteso, "sigma": sigma, "prezzo": prezzo, "ts": int(ora(quando).timestamp()) - 600, "oggi": 0.3, "ora": 0.1, "sma50": 2.0}, **k)


def test_modello_di_ogni_ora():
    """hourly_model.json è integro; la previsione segue i rami degli alberi, con i dati mancanti dalla parte scelta nell'allenamento."""
    M = HE.carica_modello()
    assert set(M) == {g["modello"] for g in HE.GRUPPI.values()} == {"indici", "oro"} and len(HE.MISURE) == len(set(HE.MISURE)) == 24
    for m in M.values():
        assert abs(m["base"]) < 0.1 and 50 <= len(m["alberi"]) <= 200
        for a in m["alberi"]:
            assert all(len(n) in (1, 5) for n in a) and all(np.isfinite(n[:4]).all() for n in a)
            assert all(0 <= n[0] < 24 and i < n[2] < len(a) and i < n[3] < len(a) and n[4] in (0, 1, True, False) for i, n in enumerate(a) if len(n) == 5)
        for x in ([math.nan] * 24, [0.0] * 24, [5.0] * 24, [-5.0] * 24):  # previsioni sempre piccole: mai oltre mezza volatilità giornaliera
            assert abs(HE.prevedi(m, x)) < 0.5
    piccolo = {"base": 0.5, "alberi": [[[0, 1.0, 1, 2, True], [10.0], [20.0]], [[2, -1.0, 1, 2, False], [1.0], [3, 0.0, 3, 4, True], [2.0], [4.0]]]}
    assert HE.prevedi(piccolo, [1.0, 9, -1.0, 9]) == 0.5 + 10 + 1 and HE.prevedi(piccolo, [1.1, 9, 0.0, 0.0]) == 0.5 + 20 + 2
    assert HE.prevedi(piccolo, [math.nan, 9, math.nan, 0.1]) == 0.5 + 10 + 4                                              # chi manca va a sinistra o a destra
    assert HE.prevedi({"base": 0, "alberi": [[[0, float(np.float32(0.1)), 1, 2, True], [1.0], [2.0]]]}, [0.1]) == 1.0          # precisione dell'allenamento: 0,1 in 32 bit
    vero = HE.MISURE
    with Sostituisci(HE, MISURE=vero[::-1]):
        assert "non corrisponde" in errore(HE.carica_modello)


def test_misure_di_ogni_ora():
    """Le 24 misure contro gli stessi conti rifatti con numpy su un giorno a caso; ora legale sfasata, buchi, storia corta."""
    caso_ = np.random.default_rng(7)
    oggi = (100 + np.cumsum(caso_.normal(0, 0.05, 96))).tolist()           # fino alle 17:00: New York è aperta da un'ora e mezza
    chiusure = (100 + caso_.normal(0, 1.5, 211)).tolist()
    B5, B60 = future(oggi, sedute=20, chiusure=chiusure), future([100.0], passo=3600, sedute=210, chiusure=chiusure)
    x, sigma, q = HE.misura(B5, B60, GIORNO)
    v, dc = dict(zip(HE.MISURE, x)), np.array(chiusure[:210][::-1])
    r = dc[1:] / dc[:-1] - 1
    s, y, C, O = r[-20:].std(), dc[-1], np.array(oggi), np.array([100.0] + oggi[:-1])
    H, L = np.maximum(O, C), np.minimum(O, C)
    attese = {"gap": (100 / y - 1) / s, "ieri": r[-1] / s, "sett": (y / dc[-6] - 1) / s, "sma20": (y / dc[-20:].mean() - 1) / s, "sma50": (y / dc[-50:].mean() - 1) / s,
              "sma200": (y / dc[-200:].mean() - 1) / s, "sigma": s * 100, "sigma_rel": s / r[-120:].std(), "mossa": (C[-1] / 100 - 1) / s, "mossa_rumore": (C[-1] / 100 - 1) / 1e-5,
              "ret1h": (C[-1] / C[-13] - 1) / s, "ret2h": (C[-1] / C[-25] - 1) / s, "twap": (C[-1] / ((H + L + C) / 3).mean() - 1) / s,
              "posizione": (C[-1] - L.min()) / (H.max() - L.min()), "ampiezza": (H.max() - L.min()) / C[-1] / s, "fatto": 480 / 780, "restano": 5.0,
              "ny_gap": (O[78] / y - 1) / s, "ny_mossa": (C[-1] / O[78] - 1) / s, "ny_rumore": (C[-1] / O[78] - 1) / 1e-5, "ny_twap": (C[-1] / ((H + L + C) / 3)[78:].mean() - 1) / s,
              "ny_posizione": (C[-1] - L[78:].min()) / (H[78:].max() - L[78:].min()), "ny_minuti": 1.5, "ny_prima": (O[78] / 100 - 1) / s}
    assert tuple(attese) == HE.MISURE and q == oggi[-1] and abs(sigma - s * 100) < 1e-12
    for k, atteso in attese.items():
        assert abs(v[k] - atteso) < 1e-9 * max(1, abs(atteso)), (k, v[k], atteso)
    mattina = dict(zip(HE.MISURE, HE.misura(future(oggi[:20], sedute=20, chiusure=chiusure), B60, GIORNO)[0]))
    assert all(math.isnan(mattina[k]) for k in HE.MISURE[17:]) and not any(math.isnan(mattina[k]) for k in HE.MISURE[:17])
    assert abs(mattina["ret2h"] - (oggi[19] / 100 - 1) / s) < 1e-9          # meno di due ore di barre: dall'apertura
    # l'apertura di New York nelle settimane di ora legale sfasata
    assert [HE.apertura_ny(dt.date(2026, *g)) for g in ((11, 18), (10, 28), (3, 18), (7, 1))] == [78, 66, 66, 78]
    # dati che non bastano: nessuna previsione
    assert HE.misura(B5, future([100.0], passo=3600, sedute=200), GIORNO) is None and HE.misura(B5, future([100.0], passo=3600, sedute=201), GIORNO)
    assert HE.misura(future(oggi, sedute=13), B60, GIORNO) is None and HE.misura(future(oggi[:2], sedute=20), B60, GIORNO) is None
    assert HE.misura(B5, B60, GIORNO + dt.timedelta(days=1)) is None                                                        # nessuna barra di oggi
    assert HE.misura(B5, future([100.0], passo=3600, sedute=205, chiusure=[100.0]), GIORNO) is None                       # volatilità zero
    # il rumore di New York: la mossa media degli stessi minuti dopo l'apertura, seduta per seduta
    mossi, base5 = future(oggi, sedute=20, chiusure=chiusure), future(oggi, sedute=20, chiusure=chiusure)
    vecchie = mossi["t"] < int(dt.datetime.combine(GIORNO, dt.time(9, 0), R).timestamp())
    dopo_ny = (mossi["t"] - int(dt.datetime.combine(dt.date(2026, 10, 1), dt.time(9, 0), R).timestamp())) % 86400 // 300          # numero della barra nel giorno, dalle 9:00
    corretta = [HE.apertura_ny(g) for g in MD.date_di(mossi, {"exchangeTimezoneName": "Europe/Rome"})]
    barra = np.array([int((dt.datetime.fromtimestamp(t, R) - dt.datetime.combine(dt.datetime.fromtimestamp(t, R).date(), dt.time(9, 0), R)).total_seconds()) // 300 for t in mossi["t"].tolist()])
    assert len(dopo_ny) == len(barra)
    alza = vecchie & (barra >= np.array(corretta) + 10)                    # dalla decima barra di New York in poi i prezzi salgono dell'1%
    for k in "ohlc":
        mossi[k] = np.where(alza, mossi[k] * 1.01, mossi[k])
    a_, b_ = (dict(zip(HE.MISURE, HE.misura(B, B60, GIORNO)[0])) for B in (base5, mossi))
    assert abs(b_["ny_rumore"] - (C[-1] / O[78] - 1) / 0.01) < 1e-9 and abs(a_["ny_rumore"] - (C[-1] / O[78] - 1) / 1e-5) < 1e-6
    # una seduta passata con poche barre e le barre di un giorno dopo non contano: le misure non cambiano
    def cambia(B, giorno, quante, passo):
        """Tiene solo le prime `quante` barre di `giorno`, con le chiusure più alte del 3%."""
        inizio = int(dt.datetime.combine(giorno, dt.time(9, 0), R).timestamp())
        quel = (B["t"] >= inizio) & (B["t"] < inizio + 13 * 3600)
        tolte = quel & (B["t"] >= inizio + passo * quante)
        return {k: (np.where(quel, v * 1.03, v) if k == "c" else v)[~tolte] for k, v in B.items()}
    def dopo(B):
        return {k: np.r_[v, v[-1:] + (86400 if k == "t" else 40.0)] for k, v in B.items()}
    tolto = dt.date(2026, 11, 10)
    lunghe = dict(chiusure=chiusure)
    B5, B60 = future(oggi, sedute=25, **lunghe), future([100.0], passo=3600, sedute=215, **lunghe)
    for poche, quasi, tutte, m in ((5, 100, 156, lambda n: HE.misura(cambia(B5, tolto, n, 300), B60, GIORNO)),
                                   (2, 9, 13, lambda n: HE.misura(B5, cambia(B60, tolto, n, 3600), GIORNO))):
        assert m(poche) == m(quasi) == m(0) != m(tutte)
    assert HE.misura(dopo(B5), dopo(B60), GIORNO) == HE.misura(B5, B60, GIORNO)
    assert HE.misura(B5, future([100.0], passo=3600, sedute=205, chiusure=[120.0, 121.0]), GIORNO) is None                # salto del 17% da ieri: contratto cambiato o errore
    # buchi: la barra che manca vale l'ultimo prezzo; una seduta con meno dell'80% delle barre non conta
    assert HE.riempi({1: (1, 3, 0, 2), 3: (5, 6, 4, 5)}, 5) == ([1, 1, 2, 5, 5], [1, 3, 2, 6, 5], [1, 0, 2, 4, 5], [1, 2, 2, 5, 5]) and HE.riempi({7: (1, 1, 1, 1)}, 5) is None
    piena = {k: 0 for k in range(10)}
    senza = lambda *k: {q: 0 for q in piena if q not in k}          # noqa: E731
    assert HE.completa(piena, 10, 1) and HE.completa(senza(4, 5), 10, 1) and not HE.completa(senza(4, 5, 6), 10, 1)
    assert not HE.completa(senza(0), 10, 1) and not HE.completa(senza(9), 10, 1) and HE.completa(senza(0), 10, 2) and HE.completa(senza(9), 10, 2)
    assert set(HE.giornate(future([100.0] * 3, sedute=6))) == {dt.date(2026, 11, g) for g in (10, 11, 12, 13, 16, 17, 18)}          # niente sabati e domeniche
    notte = future([100.0] * 3, sedute=1, prima=dt.time(8, 50))
    assert [sorted(g) for g in HE.giornate(notte).values()][-1] == [0]     # le barre prima delle 9:00 restano fuori
    B = future([1.0] * 10, sedute=0)
    assert len(HE.concluse(B, B["t"][4])["t"]) == 4 and len(HE.concluse(B, B["t"][4] + 295)["t"]) == 5


def test_decisione_di_ogni_ora():
    """Quando si decide, quando si esce, che cosa ferma un segnale, quale indice, quanta leva."""
    quando = lambda s: ora(f"2026-11-18 {s}")          # noqa: E731
    assert [HE.mezzora(quando(s)) for s in ("09:59", "10:00", "10:29", "10:30", "20:29", "20:30", "20:59", "21:00")] == [
        None, "10:00", "10:00", "10:30", "20:00", "20:30", "20:30", None]
    assert [f"{HE.uscita_prevista(quando(s)):%H:%M}" for s in ("10:00", "18:49", "18:50", "18:51", "20:30")] == ["13:00", "21:49", "21:50", "21:50", "21:50"]
    fed, bce = ora("2027-01-27 18:00"), ora("2027-02-04 12:00")           # decisioni alle 20:00 e alle 14:15
    assert HE.uscita_prevista(fed).strftime("%H:%M") == "19:30" and HE.uscita_prevista(bce).strftime("%H:%M") == "13:45"
    W, libero = pesi(), lambda: NT.stato_vuoto(GIORNO)
    assert HE.impedimenti(quando("14:00"), libero(), W) == "" and HE.impedimenti(quando("20:50"), libero(), W) == "" and "meno di un'ora" in HE.impedimenti(quando("20:51"), libero(), W)
    assert "New York" in HE.impedimenti(ora("2026-11-26 14:00"), libero(), W) and "New York" in HE.impedimenti(ora("2026-11-27 14:00"), libero(), W)          # Ringraziamento e mezza seduta
    assert HE.impedimenti(ora("2026-12-24 12:00"), libero(), W) and HE.impedimenti(ora("2026-11-21 12:00"), libero(), W)
    for g in ("2026-12-30", "2026-12-31", "2027-03-29"):                   # New York è aperta, ma Scalable Capital è chiusa o chiude alle 14:00
        assert HE.impedimenti(ora(g + " 11:00"), libero(), W) == "Scalable Capital è chiusa o chiude prima", g
    assert "decisione sui tassi" in HE.impedimenti(ora("2027-01-27 19:30"), libero(), W) and "decisione sui tassi" in HE.impedimenti(ora("2027-01-27 20:30"), libero(), W)
    assert "meno di un'ora" in HE.impedimenti(ora("2027-01-27 19:00"), libero(), W) and HE.impedimenti(ora("2027-01-27 18:30"), libero(), W) == ""
    assert HE.impedimenti(quando("14:00"), dict(libero(), pausa="dal 18/11/2026 alle 09:20"), W) == "segnali in pausa"
    assert "circuit breaker" in HE.impedimenti(quando("14:00"), dict(libero(), sospeso="16:00"), W)
    st = libero()
    HE.memoria_del_giorno(st)["chiuse"] += [{"esito": "STOP", "inviato": True}, {"esito": "STOP", "inviato": False}, {"esito": "TEMPO", "inviato": True}]
    assert HE.impedimenti(quando("14:00"), st, W) == ""                    # uno stop solo osservato non conta
    st["ogni_ora"]["chiuse"].append({"esito": "STOP", "inviato": True})
    assert "due stop-loss" in HE.impedimenti(quando("14:00"), st, W)
    W["ogni_ora"]["spento"] = True
    assert "freno" in HE.impedimenti(quando("14:00"), libero(), W)
    # la proposta: il più forte dei due indici, se arriva alla soglia
    W, o = pesi(), quando("14:00")
    assert HE.proposta("INDICI USA", {}, o, W) is None and HE.proposta("INDICI USA", {"ES=F": previsto(0.0399), "NQ=F": previsto(-0.03)}, o, W) is None
    p = HE.proposta("INDICI USA", {"ES=F": previsto(0.04), "NQ=F": previsto(-0.0612, 25000.0, 1.2), "GC=F": previsto(9)}, o, W)
    assert (p["ticker"], p["nome"], p["lato"], p["classe"], p["leva"], p["quota_pct"]) == ("NQ=F", "Nasdaq 100", "SHORT", "FORTE", 5, 8)
    assert p["stop"] == 25300.0 and p["stop_pct"] == 1.2 and p["esci_ts"] == quando("17:00").timestamp() and p["scudo"] == ""
    p = HE.proposta("INDICI USA", {"ES=F": previsto(0.04)}, o, W)
    assert (p["ticker"], p["lato"], p["classe"], p["leva"], p["stop"]) == ("ES=F", "LONG", "MODERATO", 3, 99.0)
    p = HE.proposta("INDICI USA", {"ES=F": previsto(0.09, quando="2026-12-22 14:00")}, ora("2026-12-22 14:00"), W)          # fine anno: scudo di liquidità
    assert p["classe"] == "FORTE" and p["leva"] == 3 and p["scudo"]
    assert HE.proposta("INDICI USA", {"ES=F": previsto(0.09, sigma=30.0)}, o, W) is None                                    # stop così largo che nessuna leva va bene
    assert [HE.proposta("INDICI USA", {"ES=F": previsto(0.09, sigma=x)}, o, W)["leva"] for x in (1.98, 1.985, 2.5)] == [5, 4, 3]          # stop più spread: 10% del capitale
    # le commissioni: un margine più grande le supera; con lo scudo di fine anno la leva 3x no; senza commissioni resta solo il margine
    riga = lambda p, W: NT.testo_ora(p, HE.GRUPPI["INDICI USA"], o, W).split("\n")[8 + bool(p["scudo"])]          # noqa: E731
    gratis = pesi()
    gratis["parametri"]["commissione_eur"] = 0
    forte, breve = HE.proposta("INDICI USA", {"ES=F": previsto(0.09)}, o, W), HE.proposta("INDICI USA", {"ES=F": previsto(-0.05)}, o, W)
    assert riga(forte, W) == "È un margine minuscolo: su €800 investiti vale in media circa +€2,80, +€0,82 tolti €1,98 per i due ordini"
    assert riga(forte, gratis) == "È un margine minuscolo: su €800 investiti vale in media circa +€2,80"
    assert riga(p, W).startswith("LE COMMISSIONI SI MANGIANO IL GUADAGNO: su €800 investiti vale in media circa +€1,68, ma i due ordini costano €1,98. In media conviene solo da circa €1.000 ")
    assert riga(breve, W).endswith("vale in media circa +€1,20, ma i due ordini costano €1,98. In media conviene solo da circa €1.400 investiti in su, cioè con un conto da "
                                   "€18.000: con meno, puoi saltarlo"), riga(breve, W)
    pari = dict(forte, leva=1, atteso=0.02 + 1.98 / 8)                     # valgono quanto costano: non conviene ancora
    assert "In media conviene solo da circa €800 investiti in su, cioè con un conto da €10.000: con" in riga(pari, W), riga(pari, W)
    p = HE.proposta("INDICI USA", {"ES=F": previsto(0.09, sigma=2.5)}, o, W)
    assert "| Stop-Loss: 97,50 punti (−2,50%). Nessun target" in NT.testo_ora(p, HE.GRUPPI["INDICI USA"], o, W)
    assert "Risultato" not in NT.testo_ora_chiudi(dict(p, ingresso=None), "STOP", o, FX, W) and "Risultato allo stop: −2,50%" in NT.testo_ora_chiudi(dict(p, ingresso=100.0), "STOP", o, FX, W)
    r = HE.riga_registro(HE.proposta("INDICI USA", {"ES=F": previsto(-0.05)}, o, W), True, "", "dal vivo")
    assert set(r) == set(SE.COLONNE) and (r["data"], r["ora"], r["motore"], r["inviato"], r["lato"], r["regola"]) == ("2026-11-18", "14:00", "ogni ora", "sì", "SHORT", "OGNI ORA INDICI USA")
    assert r["uscita_entro"] == quando("17:00").timestamp() and r["valido_fino"] == quando("14:10").timestamp() and r["limite"] == 98.0 and r["valuta"] == "USD"


def test_giro_di_ogni_ora():
    """Dal segnale alla chiusura: un messaggio per decisione, stop-loss, uscita a tempo, registro, oro solo osservato, guasti."""
    quando = lambda s: ora(f"2026-11-18 {s}")          # noqa: E731
    piatto, log = [100.0] * 156, []
    finto = lambda **k: Sostituisci(HE, previsioni=lambda f, o, m, simboli=None, log=print: {s: previsto(a, quando=f"{o:%Y-%m-%d %H:%M}") for s, a in k["prev"].items()})          # noqa: E731
    giro = lambda s, F: HE.giro(quando(s), fonte=F, log=log.append)          # noqa: E731
    memoria = lambda: NT.carica_stato(GIORNO)["ogni_ora"]          # noqa: E731
    titoli = lambda: [m.split("\n")[0].split("-> ")[1] for m in messaggi(log)]          # noqa: E731
    vivo = Sostituisci(MD, prezzo_vivo=lambda *a: None)
    azzera_memoria()
    F = FonteOre(piatto)
    with vivo, finto(prev={"ES=F": 0.045, "NQ=F": -0.06, "GC=F": 0.08}):
        assert giro("09:55", F) == 0 and F.chieste == [] and not messaggi(log)                                   # prima delle 10: non chiede niente
        assert giro("14:00", F) == 0 and titoli() == ["LEVA SHORT"]
        t = messaggi(log)[0].split("\n")
        assert t[1:5] == ["SEGNALE DI OGNI ORA · FORTE · leva massima 5x", "Nasdaq 100 · ore 14:00", "ENTRA ORA, valido fino alle 14:10, e CHIUDI ALLE 17:00: te lo ricordo io",
                          "Adesso: 100,00 punti (future, dato delle 13:50) | Stop-Loss: 101,00 punti (+1,00%). Nessun target: si esce a tempo"], t
        assert t[5] == "Dimensione: 8% del conto. Con leva 5x, spread compreso, lo stop costa −5,1% del capitale investito (su un conto di €10.000: −€41)", t[5]
        assert t[6] == ("Perché: il modello prevede −0,06% nelle prossime 3 ore (segnale da 0,04% in su). Nasdaq 100 +0,30% dalle 9:00, +0,10% nell'ultima ora, +2,0% dalla media a 50 sedute")
        assert "2009-2020 3.296 operazioni, 50,2% in guadagno, in media +0,011%; agosto 2024 - dicembre 2026, mai visti dal modello 278 operazioni, 58,6% in guadagno, in media +0,059%" in t[7]
        assert t[8] == ("LE COMMISSIONI SI MANGIANO IL GUADAGNO: su €800 investiti vale in media circa +€1,60, ma i due ordini costano €1,98. In media conviene solo da circa "          # 5 × (0,06 − 0,02)% di 800
                        "€1.000 investiti in su, cioè con un conto da €13.000: con meno, puoi saltarlo"), t[8]
        assert t[9] == "Su Scalable: certificato Turbo o Factor SHORT su Nasdaq 100, leva fino a 5x, con un Ordine Limite e lo stop-loss subito" and t[10] == NT.AVVERTENZA
        m = memoria()
        assert set(m["aperte"]) == {"INDICI USA", "ORO"} and m["decisioni"] == {"INDICI USA": "14:00", "ORO": "14:00"} and not m["aperte"]["ORO"]["inviato"]
        r = SE.leggi_registro()
        assert [(x["ticker"], x["inviato"], x["motore"], x["ora"]) for x in r] == [("NQ=F", "sì", "ogni ora", "14:00"), ("GC=F", "no", "ogni ora", "14:00")]
        assert "solo osservazione" in r[1]["motivo"] and float(r[0]["atteso_pct"]) == -0.06
        for ore_ in ("14:05", "14:25", "14:30", "16:30"):                 # stessa mezz'ora, poi le decisioni dopo: una posizione alla volta
            assert giro(ore_, F) == 0
        assert titoli() == ["LEVA SHORT"] and len(SE.leggi_registro()) == 2 and memoria()["decisioni"]["ORO"] == "16:30"
        assert memoria()["aperte"]["INDICI USA"]["ingresso"] == 100.0
        F.chieste.clear()
        assert HE.giro(quando("16:35"), fonte=F, log=log.append) == 0 and {s for s, _ in F.chieste} == {"NQ=F", "GC=F"}          # le aperte si seguono a ogni giro
        with Sostituisci(HE, previsioni=lambda *a, **k: 1 / 0):           # mezz'ora già decisa: si seguono le aperte senza rifare le previsioni
            assert giro("16:40", F) == 0
        assert giro("16:55", F) == 0 and titoli() == ["LEVA SHORT"]
        assert giro("16:57", F) == 0 and titoli() == ["LEVA SHORT", "CHIUDI ORA"]                               # tre minuti prima delle 17:00
        t = messaggi(log)[1].split("\n")
        assert t[1:4] == ["Nasdaq 100 · LEVA SHORT 5x · segnale di ogni ora delle 14:00 (FORTE)", "TEMPO SCADUTO: chiudi adesso, alle 17:00 l'operazione finisce comunque vada",
                          "Risultato con i dati di 10 minuti fa: 0,00% sull'indice, circa −0,1% sul capitale investito, spread compreso"], t
        assert memoria()["aperte"] == {} and [(x["ticker"], x["esito"], x["inviato"]) for x in memoria()["chiuse"]] == [("NQ=F", "TEMPO", True), ("GC=F", "TEMPO", False)]
        assert giro("17:00", F) == 0 and titoli()[-1] == "LEVA SHORT" and len(titoli()) == 3                     # finita una, alla mezz'ora dopo si può ripartire
    # niente di aperto e mezz'ora già decisa: il giro non chiede dati; il prezzo vero dell'indice si chiede solo dal vivo, con New York aperta
    chiesti = []
    adesso = lambda eta: Sostituisci(MD, prezzo_vivo=lambda s, log=None: chiesti.append(s) or {"valore": 25123.456, "ts": ora_del_giro[0].timestamp() - eta, "fonte": "Yahoo"})          # noqa: E731
    for s, eta, storico, atteso in (("16:00", 599, False, 25123.46), ("16:00", 600, False, None), ("14:00", 0, False, None), ("16:00", 0, True, None)):
        azzera_memoria()
        log.clear()
        chiesti.clear()
        ora_del_giro = [quando(s)]
        F = FonteOre(piatto)
        with adesso(eta), finto(prev={"NQ=F": -0.06}):
            assert HE.giro(quando(s), storico=storico, fonte=F, log=log.append) == 0
        assert memoria()["aperte"]["INDICI USA"]["indice"] == atteso and chiesti == (["^NDX"] if s == "16:00" and not storico else []), (s, eta, storico)
        assert ("25.123,46 punti (indice)" in messaggi(log)[0]) == bool(atteso), messaggi(log)[0]
    azzera_memoria()
    with vivo, finto(prev={"NQ=F": 0.01, "GC=F": 0.01}):
        F = FonteOre(piatto)
        assert giro("14:00", F) == 0 and memoria()["decisioni"] == {"INDICI USA": "14:00", "ORO": "14:00"} and memoria()["aperte"] == {}
        with Sostituisci(HE, previsioni=lambda *a, **k: 1 / 0), Sostituisci(MD, FonteViva=lambda log: 1 / 0):
            assert giro("14:05", F) == 0 and F.chieste == [] and giro("14:30", F) == 1
            assert HE.giro(quando("14:05"), log=log.append) == 0 == HE.giro(quando("21:05"), log=log.append)          # non apre nemmeno la fonte dei dati
    # stop-loss: il prezzo sale oltre l'1% contro uno SHORT
    azzera_memoria()
    log.clear()
    su = [100.0] * 66 + [100.5, 101.2] + [101.2] * 88
    with vivo, finto(prev={"NQ=F": -0.06}):
        F = FonteOre(su)
        assert giro("14:00", F) == 0 and giro("14:35", F) == 0 and titoli() == ["LEVA SHORT"]
        assert giro("14:50", F) == 0 and titoli() == ["LEVA SHORT", "CHIUDI ORA"] and "STOP-LOSS TOCCATO: se non è scattato da solo, chiudi adesso\nRisultato allo stop: −1,00% sull'indice" in messaggi(log)[1]
        assert memoria()["chiuse"][0]["esito"] == "STOP" and [x["tipo"] for x in NT.carica_stato(GIORNO)["invii"]] == ["ogni ora", "ogni ora, chiusura"]
    # il messaggio non parte: la decisione si rifà al giro dopo, e una chiusura si ripete finché non arriva
    azzera_memoria()
    log.clear()
    with vivo, finto(prev={"ES=F": 0.05}):
        F = FonteOre(piatto)
        with Sostituisci(NT, invia=lambda *a, **k: False):
            assert giro("14:00", F) == 0 and memoria()["aperte"] == {} and memoria()["decisioni"] == {} and SE.leggi_registro() == []
        assert giro("14:05", F) == 0 and titoli() == ["LEVA LONG"] and memoria()["aperte"]["INDICI USA"]["ora"] == "14:05"
        with Sostituisci(NT, invia=lambda *a, **k: False):
            assert giro("17:05", F) == 0 and memoria()["aperte"]
        assert giro("17:10", F) == 0 and titoli()[:2] == ["LEVA LONG", "CHIUDI ORA"]
    # in pausa: si osserva e si registra, senza messaggi; con New York chiusa non si decide
    azzera_memoria()
    log.clear()
    CE.ricorda(paused=True, in_pausa_dal="2026-11-18T09:20")
    with vivo, finto(prev={"ES=F": 0.05}):
        assert giro("14:00", F) == 0 and not messaggi(log) and [(x["inviato"], x["motivo"]) for x in SE.leggi_registro()] == [("no", "segnali in pausa")]
        azzera_memoria()
        assert HE.giro(ora("2026-11-27 14:00"), fonte=FonteOre(piatto, dt.date(2026, 11, 27)), log=log.append) == 0 and SE.leggi_registro() == [] and not messaggi(log)
        assert HE.giro(ora("2026-11-21 14:00"), fonte=FonteOre(piatto), log=log.append) == 0 and SE.leggi_registro() == []
    # guasti: il giro fallisce senza fermare le azioni, e l'avviso parte una volta sola, al terzo di fila
    azzera_memoria()
    log.clear()

    def rotta(*a, **k):
        raise RuntimeError("dati rotti")
    with vivo, Sostituisci(HE, previsioni=rotta):
        assert [giro(f"14:{m:02d}", FonteOre(piatto)) for m in (0, 5, 10, 15)] == [1] * 4
        assert len(messaggi(log)) == 1 and messaggi(log)[0].split("\n")[:3] == [NT.SERVIZIO, "3 previsioni di fila sugli indici non riuscite (ultima alle 14:10).", "Errore: RuntimeError: dati rotti"]
        assert NT.carica_stato(GIORNO)["errori_consecutivi"] == 0 and memoria()["errori_consecutivi"] == 4          # il contatore delle scansioni è un altro
    with vivo, finto(prev={"ES=F": 0.01}):
        assert giro("14:20", FonteOre(piatto)) == 0 and memoria()["errori_consecutivi"] == 0
    fatte = []
    with Sostituisci(HE, giro=rotta), Sostituisci(SE, esegui_scansione=lambda *a, **k: fatte.append(1) or 0), Sostituisci(traceback, print_exc=SILENZIO):
        assert CE.esegui(["scansione"], quando("14:00"), False) == 1 and fatte == [1]
    azzera_memoria()


def test_previsioni_di_ogni_ora():
    """I dati veri passano dalle misure al modello: barre concluse, ritardo, simboli senza dati; il Quadro riusa le previsioni fresche."""
    o, log, M = ora("2026-11-18 14:00"), [], {k: {"base": b, "alberi": []} for k, b in (("indici", 0.05), ("oro", -0.1))}
    F = FonteOre([100.0] * 40 + lineare(100, 100.5, 116), simboli=("ES=F", "GC=F"))
    P = HE.previsioni(F, o, M, log=log.append)
    assert set(P) == {"ES=F", "GC=F"} and "ogni ora: dati di NQ=F non disponibili" in log
    p, sigma = P["ES=F"], np.array([0.01, -1 / 101] * 10).std() * 100
    assert abs(p["sigma"] - sigma) < 1e-9 and abs(p["atteso"] - 0.05 * sigma) < 1e-9 and abs(P["GC=F"]["atteso"] + 0.1 * sigma) < 1e-9
    assert p["ts"] == ora("2026-11-18 13:50").timestamp() and p["prezzo"] == lineare(100, 100.5, 116)[17] and abs(p["oggi"] - (p["prezzo"] - 100)) < 1e-9          # 58 barre concluse alle 13:50
    vere = lineare(100, 100.5, 116)
    assert abs(p["ora"] - (vere[17] / vere[5] - 1) * 100) < 1e-9 and abs(p["sma50"] - (100 / 100.5 - 1) * 100) < 1e-9          # in %, non in volatilità
    assert HE.previsioni(FonteOre([100.0] * 156, ritardo=26), o, M, log=log.append) == {} and any("fermi alle 18/11 13:30" in r for r in log)
    assert HE.previsioni(FonteOre([100.0] * 156, ritardo=25), o, M, log=log.append)
    F.b60 = future([100.0], passo=3600, sedute=50)
    assert HE.previsioni(F, o, M, log=log.append) == {} and "ogni ora: storia di ES=F troppo corta per una previsione" in log
    # il Quadro: le previsioni dell'ultima decisione valgono finché il dato ha meno di 22 minuti
    st, F = NT.stato_vuoto(GIORNO), FonteOre([100.0] * 156)
    with Sostituisci(HE, carica_modello=lambda: M):
        q = HE.quadro(o, st, F, SILENZIO)
        assert [(x["nome"], x["manda"], x["soglia"], x["aperta"]) for x in q] == [("S&P 500", True, 0.04, None), ("Nasdaq 100", True, 0.04, None), ("Oro", False, 0.07, None)]
        st["ogni_ora"].update(previsioni={"NQ=F": previsto(0.07)}, aperte={"INDICI USA": {"ticker": "NQ=F", "inviato": True, "ora": "14:00", "lato": "LONG"}})
        F.chieste.clear()
        q = HE.quadro(ora("2026-11-18 14:10"), st, F, SILENZIO)
        assert [x["nome"] for x in q] == ["Nasdaq 100"] and q[0]["atteso"] == 0.07 and q[0]["aperta"]["ora"] == "14:00" and F.chieste == []
        st["ogni_ora"]["aperte"]["INDICI USA"]["inviato"] = False
        assert HE.quadro(ora("2026-11-18 14:12"), st, F, SILENZIO)[0]["aperta"] is None and F.chieste == []
        assert len(HE.quadro(ora("2026-11-18 14:13"), st, F, SILENZIO)) == 3 and F.chieste                     # dato di 23 minuti fa: si rifanno
        F.chieste.clear()
        assert HE.quadro(ora("2026-11-26 14:00"), st, F, SILENZIO) == [] == HE.quadro(ora("2026-11-27 14:00"), st, F, SILENZIO) and F.chieste == []
        F.barre5 = lambda *a: 1 / 0
        assert HE.quadro(ora("2026-11-18 15:00"), NT.stato_vuoto(GIORNO), F, SILENZIO) == []
        with Sostituisci(HE, previsioni=lambda *a, **k: 1 / 0):
            assert HE.quadro(ora("2026-11-18 15:00"), NT.stato_vuoto(GIORNO), F, log.append) == [] and "previsioni non disponibili (ZeroDivisionError" in log[-1]


def test_cambio_di_contratto():
    """Yahoo passa da un contratto del future a quello dopo nel mezzo della giornata: il salto di prezzo non è un movimento."""
    assert MD.contratti("ES=F", dt.date(2026, 12, 14)) == ["ESZ26.CME", "ESH27.CME", "ESM27.CME"] and MD.contratti("NQ=F", dt.date(2026, 4, 1), 1) == ["NQM26.CME"]
    assert MD.contratti("GC=F", dt.date(2026, 12, 31)) == ["GCZ26.CMX", "GCG27.CMX", "GCJ27.CMX"]
    nuovo, chiesti = future(lineare(100, 100.8, 70) + [100.8] * 30, sedute=3), []
    n, colonne = len(nuovo["t"]), "ohlcv"
    copia = lambda B, da=0, a=None: {q: v[da:a].copy() for q, v in B.items()}          # noqa: E731
    fonti = {"ESH27.CME": nuovo, "ESM27.CME": {q: v * 1.012 if q in "ohlc" else v for q, v in nuovo.items()}}
    leggi = Sostituisci(MD, grafico=lambda s, periodo, passo, **k: (chiesti.append((s, periodo, passo)), (fonti[s], {}))[1])

    def prima(quante, k=0.99):
        """Yahoo: il contratto vecchio, più basso dell'1%, fino alla barra `quante`, che apre su quello e chiude sul nuovo."""
        A = copia(nuovo)
        for q in "ohlc":
            A[q][:quante] *= k
        A["o"][quante] *= k
        A["l"][quante] *= k
        return A
    with leggi:
        A = prima(n - 40)
        R = MD.raccorda("ES=F", A, "5m")
        assert all(np.allclose(R[q], nuovo[q], rtol=1e-12) for q in "tohlcv") and np.allclose(R["f"][:n - 40], 1 / 0.99) and (R["f"][n - 40:] == 1).all()
        assert sorted(chiesti) == [("ESH27.CME", "1mo", "5m"), ("ESM27.CME", "1mo", "5m"), ("ESZ26.CME", "1mo", "5m")] and A["c"][0] == nuovo["c"][0] * 0.99
        assert MD.raccorda("AAPL", A, "5m") is A and len(chiesti) == 3 and MD.raccorda("ES=F", nuovo, "5m") is nuovo and MD.raccorda("ES=F", R, "60m") is R
        assert chiesti[-1][1:] == ("3mo", "60m") and MD.raccorda("ES=F", copia(nuovo, 0, 0), "5m")["t"].size == 0
        for quante, cambio in ((3, False), (4, True)):                    # poche barre diverse: ultimi scambi letti in un altro istante
            A = copia(nuovo)
            A["c"][n - 20 - quante:n - 20] *= 1.004
            assert ("f" in MD.raccorda("ES=F", A, "5m")) == cambio, quante
        A = copia(nuovo)
        A["c"][1:3] *= 1.004                                              # vicino all'inizio devono essere diverse tutte
        assert MD.raccorda("ES=F", A, "5m") is A
        for scarto, cambio in ((1.0014, True), (1.0016, False)):          # l'ultimo prezzo può essere di qualche secondo dopo, non di un altro contratto
            A = prima(n - 40)
            A["c"][-1] *= scarto
            assert ("f" in MD.raccorda("ES=F", A, "5m")) == cambio, scarto
        for manca, cambio in ((2, True), (3, False)):                     # un contratto senza gli ultimi scambi non è quello in uso
            fonti["ESH27.CME"] = copia(nuovo, 0, n - manca)
            assert ("f" in MD.raccorda("ES=F", prima(n - 40), "5m")) == cambio, manca
        k = np.r_[np.arange(n - 50), np.arange(n - 42, n)]                # il contratto nuovo non ha scambi poco prima del cambio
        fonti["ESH27.CME"] = {q: v[k] for q, v in nuovo.items()}
        assert np.allclose(MD.raccorda("ES=F", prima(n - 42), "5m")["c"], nuovo["c"], rtol=1e-12)
        A = prima(2)
        assert np.allclose(MD.raccorda("ES=F", A, "5m")["c"], nuovo["c"], rtol=1e-12)                          # il cambio nelle prime barre
        # le due fonti dei dati, dal vivo e storica
        fonti.update({"ESH27.CME": nuovo, "ES=F": prima(n - 40)})
        with Sostituisci(MD, carica5=lambda s, *a, **k: (fonti[s], {"fonte": s})):
            for F, anni in ((MD.FonteViva(SILENZIO), "1y"), (MD.FonteStorica(GIORNO, SILENZIO), "2y")):
                chiesti.clear()
                B, meta = F.barre5("ES=F", ora("2026-11-18 18:00"))
                assert np.allclose(B["c"], nuovo["c"], rtol=1e-12) and meta == {"fonte": "ES=F"} and np.allclose(F.barre60("ES=F", None)["c"], nuovo["c"], rtol=1e-12)
                assert ("ES=F", anni, "60m") in chiesti
    f = MD.al_livello_di(R, int(nuovo["t"][n - 41]))
    assert np.allclose(f["c"][-1], 100.8 * 0.99) and np.allclose(f["c"][:n - 40], nuovo["c"][:n - 40] * 0.99) and (f["v"] == nuovo["v"]).all() and f["f"][0] == 1
    assert (MD.al_livello_di(R, int(nuovo["t"][n - 40]))["c"] == R["c"]).all() and MD.al_livello_di(nuovo, 0) is nuovo and MD.al_livello_di(R, 0)["c"][-1] == 100.8 * R["f"][-1] / R["f"][0]

    # un'operazione aperta durante il cambio: lo stop-loss non scatta per il salto e il risultato è quello vero
    class Cambio(FonteOre):
        def barre5(self, s, o):
            B, meta = super().barre5(s, o)
            f = np.where(B["t"] < self.cambio_alle, 1.01, 1.0)
            return (dict({q: v * 1.01 if q in "ohlc" else v for q, v in B.items()}, f=f) if (f == 1).any() else B), meta
    scende = [100.0] * 60 + lineare(100, 99.6, 30) + [99.6] * 66
    for alle in ("13:55", "15:00"):                                       # fra il dato del messaggio e il messaggio, oppure dopo
        azzera_memoria()
        log, F = [], Cambio(scende)
        F.cambio_alle = ora(f"2026-11-18 {alle}").timestamp()
        with Sostituisci(MD, prezzo_vivo=lambda *a: None), Sostituisci(HE, previsioni=lambda *a, **k: {"ES=F": previsto(-0.06)}):
            for s in ("14:00", "14:30", "15:15", "16:30", "16:57"):
                assert HE.giro(ora(f"2026-11-18 {s}"), fonte=F, log=log.append) == 0
        t = [m.split("\n") for m in messaggi(log)]
        assert [x[0].split("-> ")[1] for x in t] == ["LEVA SHORT", "CHIUDI ORA"] and t[1][3].startswith("Risultato con i dati di 10 minuti fa: +0,40% sull'indice"), (alle, t[1])
        F.ritardo, r = 0, SE.leggi_registro()
        assert DT.verifica_ore(r, ora("2026-11-18 22:30"), pesi(), F, SILENZIO) == 1 and (r[0]["esito"], r[0]["prezzo_ingresso"]) == ("CHIUSURA", 100.0), (alle, r[0])
        assert r[0]["netto_pct"] == 0.38
    azzera_memoria()


def test_verifica_e_freno_di_ogni_ora():
    """La sera: esito sulle barre del future, spread dello 0,02%, conto di prova, report; il freno ferma il motore solo con prove dal vivo."""
    o, W = ora("2026-11-18 22:30"), pesi()
    fai = lambda atteso=0.05, s="14:00", inviato=True, g="INDICI USA", sym="ES=F": {k: str(v) for k, v in HE.riga_registro(          # noqa: E731
        HE.proposta(g, {sym: previsto(atteso, quando=f"2026-11-18 {s}")}, ora(f"2026-11-18 {s}"), W), inviato, "" if inviato else "solo osservazione", "dal vivo").items()}
    sale = [100.0] * 60 + lineare(100, 100.6, 36) + [100.6] * 60           # dalle 14:00 alle 17:00 +0,6%
    F = FonteOre(sale, ritardo=0)
    r, breve, oro = fai(), fai(-0.05, "15:30"), fai(0.08, inviato=False, g="ORO", sym="GC=F")
    righe = [r, breve, oro, dict(fai(), esito="STOP"), dict(fai(), data="2026-09-01", ts="1")]
    assert DT.verifica_ore(righe, o, W, F, SILENZIO) == 4 and righe[4]["esito"] == "NON VERIFICABILE" and righe[3]["esito"] == "STOP"
    assert (r["esito"], r["ora_ingresso"], r["ora_uscita"], r["prezzo_ingresso"], r["netto_pct"]) == ("CHIUSURA", "14:00", "17:00", 100.0, 0.58), r
    assert r["netto_leva_pct"] == 2.9 and r["netto_eur"] == 21.22 and r["data_uscita"] == "2026-11-18"          # 5x, 8% di 10.000: 800 × 2,9%, meno i due ordini
    assert breve["esito"] == "CHIUSURA" and breve["ora_uscita"] == "18:30" and abs(breve["netto_pct"] + 0.02 + (100.6 / sale[77] - 1) * 100) < 0.001
    assert DT.verifica_ore(righe, o, W, F, SILENZIO) == 0 and DT.verifica_ore([fai(s="19:30")], ora("2026-11-18 21:00"), W, F, SILENZIO) == 0          # già fatte, o ancora aperte
    r2 = fai(s="19:30")
    assert DT.verifica_ore([r2], o, W, FonteOre(sale[:140], ritardo=0), SILENZIO) == 0 and r2["esito"] == ""                                            # mancano le barre dell'uscita
    assert DT.verifica_ore([fai(sym="NQ=F")], o, W, FonteOre(sale, simboli=()), SILENZIO) == 0
    for barre_, atteso in ((94, 1), (93, 0)):                             # uscita alle 17:00: servono almeno le barre fino alle 16:50
        assert DT.verifica_ore([fai()], o, W, FonteOre(sale[:barre_], ritardo=0), SILENZIO) == atteso, barre_
    assert DT.delle_ore([dict(r, netto_pct="", netto_leva_pct="")], chiuse=True) == [] == DT.delle_ore([dict(r, esito="NON VERIFICABILE")], chiuse=True) and DT.delle_ore([r], chiuse=True) == [r]
    # non entrano nelle regole sulle azioni né nella diagnosi delle perdite
    assert DT.casi_unici(righe) == [] and DT.diagnostica([breve], o, F, None, SILENZIO) == [] and DT.intraday(righe) == [] and len(DT.delle_ore(righe)) == 5
    assert DT.bilancio([r, breve])[:2] == (2, 1) and DT.riga_ora(r, FX) == (
        "- 14:00 S&P 500 LEVA LONG 5x, FORTE, atteso +0,050%: dalle 14:00 alle 17:00, uscita a tempo. Netto +0,58% sull'indice, +2,9% con la leva, +€21,22")
    assert DT.riga_ora(fai()).endswith("atteso +0,050%: da verificare")
    P = PP.carica(GIORNO)
    assert PP.chiudi_intraday(P, [], [x for x in righe if x["inviato"] == "sì" and x.get("netto_leva_pct")], GIORNO) == 2
    conto = PP.riassunto(P, [], GIORNO)
    t = DT.report(GIORNO, righe[:3], W, [], [], conto, idee=["2026-11-18", 4, 1, -0.8])
    assert "⚡ INDICI A OGNI ORA: 2 segnali inviati\n- 14:00 S&P 500 LEVA LONG 5x" in t and conto["oggi"]["ogni ora"] == conto["motori"]["ogni ora"]["netto_eur"] != 0
    assert "Idee del Quadro del mercato, solo da osservare: 4 verificate, 1 in guadagno, in media −0,20% netto senza leva" in t
    assert "Segnali di ogni ora inviati negli ultimi 60 giorni: 2 casi chiusi, in guadagno netto 1" in t and "GC=F" not in t and "Oro" not in t
    assert "motore fermato dal freno" in DT.report(GIORNO, righe[:3], dict(W, ogni_ora={"spento": True}), [], [], conto)
    s = DT.riassunto_simulazione(righe[:3], GIORNO, W)
    assert "Segnali di ogni ora: 2 sugli indici, più 1 solo osservati\n" in s and "Oro LEVA LONG" in s and "non inviato perché: solo osservazione" in s and ": 2 casi chiusi" in s
    # il freno: almeno 20 casi dal vivo degli ultimi 60 giorni con una media sotto −1,5 errori standard
    caso_ = lambda n, netto, **k: dict(fai(), esito="CHIUSURA", netto_pct=str(netto + (0.1 if n % 2 else -0.1)), **k)          # noqa: E731
    male = [caso_(n, -0.04) for n in range(20)]                           # errore standard 0,0229: −0,04 è sotto −0,0344
    for lista, spento in ((male[:19], False), (male, True), ([caso_(n, -0.03) for n in range(20)], False), ([caso_(n, 0.2) for n in range(40)], False),
                          ([dict(x, origine="simulazione") for x in male], False), ([dict(x, data="2026-09-01") for x in male], False),
                          ([dict(x, gruppo="ORO") for x in male], False), ([dict(x, inviato="no") for x in male], True)):
        W = pesi()
        fatte = DT.freno_ore(W, lista, GIORNO)
        assert W["ogni_ora"]["spento"] is spento and len(fatte) == len(W["storia"]) == int(spento), (len(lista), W["ogni_ora"])
    W = pesi()                                                             # l'errore standard divide per n − 1: qui −0,03357 contro il limite di −0,03441
    assert DT.freno_ore(W, [caso_(n, -0.1 * 0.3357) for n in range(20)], GIORNO) == [] and W["ogni_ora"]["spento"] is False
    W = pesi()
    fatte = DT.freno_ore(W, male, GIORNO)
    assert fatte == ["segnali di ogni ora sugli indici FERMATI, li osservo soltanto (20 operazioni negli ultimi 60 giorni, in media −0,040% netto senza leva)"]
    assert "RIATTIVATI" in DT.freno_ore(W, male[:10], GIORNO)[0] and W["ogni_ora"]["spento"] is False and SE.controlla_pesi(W) == W
    azzera_memoria()


def test_verifica_delle_idee():
    """Le idee del Quadro si verificano la sera come operazioni vere: ingresso subito, stop, uscita all'ora del promemoria."""
    o, W = ora("2026-11-18 22:30"), pesi()
    B = {"SU": barre(100.0, lineare(100, 104, 74) + [90.0] * 4), "GIU": barre(100.0, lineare(100, 96, 78)), "EU.DE": barre(100.0, [100.0] * 102, "EU")}
    F = FontePiatta(None)
    F.barre5 = lambda s, q: (B[s], {})
    ts, prezzo = int(ora("2026-11-18 16:15").timestamp()), lambda s: float(B[s]["c"][list(B[s]["t"]).index(ts - 300)])
    idea = lambda s, lato, **k: {f"{s} {lato}": dict({"ts": ts, "mercato": "US", "prezzo": prezzo(s), "stop": prezzo(s) * (0.97 if lato == "LONG" else 1.03)}, **k)}          # noqa: E731
    st, mem = dict(NT.stato_vuoto(GIORNO), idee={**idea("SU", "LONG"), **idea("GIU", "LONG"), **idea("GIU", "SHORT"), "MANCA LONG": {"ts": ts, "mercato": "US", "prezzo": 1, "stop": 0.9},
                                                 **idea("SU", "SHORT", ts=int(ora("2026-11-18 21:35").timestamp()))}), {"idee": [["2026-09-18", 5, 5, 9.0], ["2026-09-19", 3, 1, -1.0], ["2026-11-18", 9, 9, 99.0]]}
    fine = lambda s: float(B[s]["c"][-78:][73])          # noqa: E731  chiusura della barra delle 21:35: si esce alle 21:40, prima del crollo finale
    netti = [(fine("SU") / prezzo("SU") - 1) * 100 - 0.2, (fine("GIU") / prezzo("GIU") - 1) * -100 - 0.2]
    r = DT.verifica_idee(st, mem, o, W, F, SILENZIO)
    assert r[:3] == ["2026-11-18", 3, 2] and abs(r[3] - (sum(netti) - 3.2)) < 0.002, (r, netti)
    assert mem["idee"] == [["2026-09-19", 3, 1, -1.0], r]                   # 60 giorni di memoria, una riga al giorno
    assert DT.verifica_idee(NT.stato_vuoto(GIORNO), mem, o, W, F, SILENZIO) is None and DT.verifica_idee(dict(st, idee=dict(list(st["idee"].items())[3:4])), mem, o, W, F, SILENZIO) is None
    assert DT.verifica_idee(st, {"idee": []}, ora("2026-11-18 21:50"), W, F, SILENZIO) is None                                      # New York è ancora aperta
    # un'apertura oltre il 2% più in alto dell'idea non è eseguibile; l'ultima barra che conta è quella che finisce alle 21:40
    k = list(B["SU"]["t"]).index(ts)
    B["SU"] = {q: (np.where(np.arange(len(x)) >= k, x * 1.05, x) if q in "ohlc" else x) for q, x in B["SU"].items()}
    assert DT.verifica_idee(dict(st, idee=idea("SU", "LONG", stop=1.0)), {"idee": []}, o, W, F, SILENZIO) is None
    ultima = barre(100.0, [100.0] * 73 + [103.0] + [90.0] * 4)
    B["SU"] = ultima
    assert DT.verifica_idee(dict(st, idee=idea("SU", "LONG")), {"idee": []}, o, W, F, SILENZIO)[3] == 2.8


def test_occasioni():
    """/occasioni: a borse aperte risponde la scansione dello stesso giro, anche appena dopo un'altra; altrimenti la risposta è immediata."""
    assert [sorted(CE.mercati_di_ingresso(ora(f"2026-11-18 {s}"))) for s in ("09:14", "09:15", "15:44", "15:45", "16:29", "16:30", "20:59", "21:00")] == [
        [], ["EU"], ["EU"], ["EU", "US"], ["EU", "US"], ["US"], ["US"], []]
    assert [NT.comando_di(t) for t in ("/occasioni", "Occasioni", "/occasioni@bot")] == ["occasioni"] * 3
    log, quando = [], lambda s: ora(f"2026-11-18 {s}")          # noqa: E731
    F = GiornataFinta()
    giro = lambda s: NT.ascolta(quando(s), log.append)          # noqa: E731
    with Chat() as C:
        CE.scrivi_json(CE.INVESTIMENTI, {"ultimo_controllo": "9999"})         # qui contano solo le scansioni
        C.scrivi(1, "/occasioni", "2026-11-18 03:00")
        assert giro("03:05") and len(C.risposte) == 1 and "le borse sono chiuse. Si riparte mercoledì 18/11 alle 09:15" in C.risposte[0] and CE.memoria()["quadro_chiesto"] is None
        CE.scrivi_json(NT.STATO_FILE, dict(NT.stato_vuoto(GIORNO), ultima_scansione="2026-11-18T17:00+01:00", quadri={"16:15": "16:15"}))
        assert CE.azioni_per(quando("17:01"))[0] == []
        C.scrivi(2, "/occasioni", "2026-11-18 17:00")
        assert giro("17:01") and len(C.risposte) == 1 and CE.memoria()["quadro_chiesto"] == "2026-11-18T17:01"          # risponde la scansione
        assert CE.azioni_per(quando("17:01"))[0] == ["scansione"]
        assert SE.esegui_scansione(quando("17:01"), storico=True, fonte=F, log=SILENZIO) == 0
        assert len(C.risposte) == 2 and "-> QUADRO DEL MERCATO\nOre 17:01" in C.risposte[1] and CE.memoria()["quadro_chiesto"] is None
        assert "chiesto" in NT.carica_stato(GIORNO)["quadri"] and list(NT.carica_stato(GIORNO)["idee"]) == ["TEST LONG"]
        assert CE.azioni_per(quando("17:02"))[0] == [] and SE.esegui_scansione(quando("17:05"), storico=True, fonte=F, log=SILENZIO) == 0 and len(C.risposte) == 2
        # chiesto alle 20:59 e letto quando l'ultima ora è già cominciata: la risposta arriva lo stesso
        C.scrivi(3, "/occasioni", "2026-11-18 20:58")
        assert giro("20:59") and len(C.risposte) == 2 and SE.esegui_scansione(quando("21:00"), storico=True, fonte=F, log=SILENZIO) == 0
        assert len(C.risposte) == 3 and "è l'ultima ora di seduta" in C.risposte[2] and CE.memoria()["quadro_chiesto"] is None
        # Telegram non risponde: il Quadro resta da mandare e si riprova
        C.scrivi(4, "/occasioni", "2026-11-18 19:00")
        assert giro("18:00")
        C.sordo = True
        with Sostituisci(NT.time, sleep=SILENZIO):
            assert SE.esegui_scansione(quando("18:00"), storico=True, fonte=F, log=SILENZIO) == 0 and CE.memoria()["quadro_chiesto"]
        C.sordo = False
        assert SE.esegui_scansione(quando("18:05"), storico=True, fonte=F, log=SILENZIO) == 0 and CE.memoria()["quadro_chiesto"] is None and len(C.risposte) == 4
        # una richiesta di ieri non fa partire niente
        CE.ricorda(quadro_chiesto="2026-11-17T20:59")
        assert CE.gia_fatto(GIORNO)["quadro"] is False
    # un titolo già segnalato non è anche un'idea; con almeno 20 idee verificate compare il loro risultato dal vivo
    azzera_memoria()
    CE.ricorda(idee=[["2026-11-17", 20, 9, -3.0]])
    st, fatti = NT.stato_vuoto(GIORNO), []
    v = caso("FORZA USA")
    manda = lambda: SE._manda_quadro(F, st, CE.memoria(), [v], "16:15", pesi(), v["ora"], FX, fatti.append)          # noqa: E731
    with Sostituisci(HE, quadro=lambda *a: []):
        manda()
        assert "1. TEST · Prova SpA" in messaggi(fatti)[0] and "Dal vivo, ultimi 60 giorni: 20 idee, 45,0% in guadagno, in media −0,15%" in messaggi(fatti)[0]
        NT.registra_invio(st, dict(v, limite=1, valido_fino=v["ora"]), "")
        manda()
        assert "1. TEST" not in messaggi(fatti)[1] and "I PIÙ VICINI" not in messaggi(fatti)[1].split("Attenzione")[0].replace("I PIÙ VICINI A UN SEGNALE:\n- TEST", "")
        st["sospeso"] = "17:00"
        manda()
        assert "Adesso sono fermi: circuit breaker fino a domani" in messaggi(fatti)[2]
    azzera_memoria()


# ---------------------------------------------------------------- una giornata intera, dalla scansione al report

class GiornataFinta:
    """I dati di una giornata sintetica: la situazione ideale di una regola, poi il prezzo va fino a `fine` alla chiusura. Con
    `ritardo` i dati arrivano dopo quei minuti, come le borse europee su Yahoo."""

    def __init__(self, regola="FORZA USA", giorno=GIORNO, fine=116.0, ritardo=0, settore_oggi=None, notizie=()):
        c, m = IDEALI[regola], SE.REGOLE[regola]["mercato"]
        self.giorno, self.titoli, self.ritardo = giorno, list(notizie), dt.timedelta(minutes=ritardo)
        self.sym, self.indice, self.settore, n = "TEST" if m == "US" else "TEST.DE", c["indice"][0], c["settore"][0], 78 if m == "US" else 102
        def intera(ieri, var, oggi):                                      # indice o settore: `var` da ieri e `oggi` dall'apertura all'ora del segnale
            ora_, k = ieri * (1 + var / 100), len(c["chiusure"])
            a = ora_ / (1 + oggi / 100)
            return barre(a, lineare(a, ora_, k) + [ora_] * (n - k), m, giorno, ieri=ieri)
        self.barre = {self.sym: barre(c["apertura"], c["chiusure"] + lineare(c["chiusure"][-1], fine, n - len(c["chiusure"])), m, giorno, 2000.0, ieri=c["prec"]),
                      self.indice: intera(5000.0, *c["indice"][1:]), self.settore: intera(200.0, c["settore"][1], c["settore"][2] if settore_oggi is None else settore_oggi)}
        self.stat = {"adv5": 1000 * n, "val20": 1e9, "atr14": c["atr"], "rsi14": c["rsi"], "beta": c["beta"], "prec": c["prec"], "borsa": "Borsa di prova",
                     "data_prec": CE.seduta_precedente(giorno, m).isoformat(), "valuta": "USD" if m == "US" else "EUR", "nome": "Società di prova"}

    def universo(self, o):
        gruppo = "Technology|Semiconductors" if self.sym == "TEST" else "Financial Services|Banks—Regional"
        indice = dict(self.stat, prec=5000.0)
        return {"componenti": {"indici": {"sp500" if self.sym == "TEST" else "dax": [self.sym]}}, "settori": {self.sym: gruppo},
                "statistiche": {"titoli": {self.sym: dict(self.stat), self.indice: indice, self.settore: dict(self.stat, prec=200.0)}}}

    def _fino(self, o):
        return (o - self.ritardo).timestamp()

    def stato_oggi(self, simboli, o):
        B = SE.taglia(self.barre[self.sym], self._fino(o), False)
        a, b = SE.sedute(B)[-1]
        if self.sym not in simboli or dt.datetime.fromtimestamp(int(B["t"][a]), R).date() != self.giorno:
            return {}, "nessun titolo ha ancora scambiato (prova)"
        return {self.sym: {"data": self.giorno.isoformat(), "apertura": float(B["o"][a]), "prezzo": float(B["c"][b - 1]), "massimo": float(B["h"][a:b].max()),
                           "minimo": float(B["l"][a:b].min()), "volume": float(B["v"][a:b].sum())}}, "1/1 titoli (prova)"

    def barre5(self, sym, o):                                              # gli altri indici mancano: la scansione va avanti lo stesso
        B = SE.taglia(self.barre[sym], self._fino(o), False) if self.ritardo else self.barre[sym]
        return B, {"regularMarketTime": int(self._fino(o))}

    def contesto(self, simboli, o):
        return {s: self.barre5(s, o)[0] for s in simboli if s in self.barre}

    def quote(self, simboli):
        return {}

    def notizie(self, sym, nome, o, ore):
        return {"fonte": "prova", "titoli": [{"ts": int(o.timestamp()) - 3600, "titolo": t} for t in self.titoli]}

    def conti(self, U, sym, o):
        return MD.conti_di({}, sym, o)

    def cambio(self, o):
        return dict(FX, ts=int(o.timestamp()))


def test_giornata_intera():
    """Scansione, avviso con tutti i filtri, niente doppioni, target raggiunto, verifica serale, conto di prova e report."""
    azzera_memoria()
    giorno, quando = dt.date(2026, 12, 22), lambda s: ora(f"2026-12-22 {s}")          # dentro il periodo festivo: scudo attivo
    F, log = GiornataFinta(giorno=giorno, fine=125.0), []
    assert SE.esegui_scansione(quando("17:30"), storico=True, fonte=F, log=log.append) == 0
    t = messaggi(log)
    assert len(t) == 1 and t[0].startswith(NT.INTRADAY + " -> LEVA LONG\n" + NT.AVVISO_LIQUIDITA), log
    for pezzo in ("Ingresso sottostante: $106,00 (~€100,95) | Stop-Loss: $100,50 (~€95,71)", "leva massima 2x", "regola FORZA USA", "^GSPC (S&P 500) +0,50% dall'apertura", "SMH (semiconduttori) +0,80% dall'apertura",
                  "Mai oltre 3x finché la liquidità è ridotta", "al cambio EUR/USD 1,0500 (Yahoo, 22/12 17:30)"):
        assert pezzo in t[0], (pezzo, t[0])
    righe = SE.leggi_registro()
    assert len(righe) == 1 and list(righe[0]) == SE.COLONNE and righe[0]["inviato"] == "sì" and righe[0]["origine"] == "simulazione" and righe[0]["settore_rif"] == "SMH"
    log.clear()                                                            # cinque minuti dopo: nessun doppione
    assert SE.esegui_scansione(quando("17:35"), storico=True, fonte=F, log=log.append) == 0 and messaggi(log) == [] and len(SE.leggi_registro()) == 1
    s = NT.carica_stato(giorno)["segnali"]["TEST"]                         # la barra delle 17:30 è arrivata al prezzo di ingresso
    assert s["stato"] == "attivo" and s["ingresso"] <= s["limite"]
    assert SE.esegui_scansione(quando("21:30"), storico=True, fonte=F, log=log.append) == 0
    t = messaggi(log)
    assert len(t) == 1 and "TARGET RAGGIUNTO alle" in t[0] and t[0].startswith(NT.INTRADAY + " -> CHIUDI ORA")
    assert SE.esegui_scansione(quando("21:45"), storico=True, fonte=F, log=log.append) == 0 and len(messaggi(log)) == 1      # niente promemoria: è già chiuso
    log.clear()
    assert DT.allena(quando("22:30"), storico=True, fonte=F, log=log.append) == 0
    r = SE.leggi_registro()[0]
    assert r["esito"] == "TARGET" and abs(float(r["netto_pct"]) - (float(r["rend_pct"]) - 0.2)) < 1e-6 and abs(float(r["netto_leva_pct"]) - 2 * float(r["netto_pct"])) < 0.002
    t = messaggi(log)
    assert len(t) == 1 and t[0].startswith(NT.SERVIZIO + " -> REPORT SERALE\nMartedì 22/12/2026") and CE.memoria()["ultimo_allenamento"] == "2026-12-22" and "TEST" in t[0]
    assert DT.allena(quando("22:35"), storico=True, fonte=F, log=log.append) == 0 and len(messaggi(log)) == 1        # una volta a sera
    assert not os.path.exists(CE.percorso(PP.FILE))                        # la simulazione non tocca il conto di prova
    azzera_memoria()


def test_giornata_simulata():
    """--simula: tutti i giri del cron con i dati di quel giorno, a secco. Il registro contiene solo i giorni prima; la memoria vera e le variabili
    d'ambiente restano come prima, salvo impara=True."""
    azzera_memoria()
    chiuso = dict(esito="TARGET", netto_pct="2", netto_leva_pct="4", netto_r="1", netto_eur="60", ora_ingresso="17:35", ora_uscita="18:00", mae_pct="0.2", mfe_pct="2")
    prima, dopo = (riga_inviata(ticker=t, data=g, data_uscita=g, **chiuso) for t, g in (("PRIMA", "2026-11-17"), ("DOPO", "2026-11-19")))
    vera = riga_inviata(ticker="VERA", data_uscita=GIORNO.isoformat(), **chiuso)
    venduta_dopo = venduta(ticker="LUNGO", data="2026-11-02", data_uscita="2026-11-25")
    SE.scrivi_registro([prima, venduta_dopo, vera, dopo])
    file = lambda: {n: open(CE.percorso(n), encoding="utf-8").read() if os.path.exists(CE.percorso(n)) else None for n in (SE.REGISTRO, SE.PESI_FILE, NT.STATO_FILE, CE.MEMORIA)}          # noqa: E731
    memoria_vera, ambiente, log = file(), dict(os.environ), []
    righe = CE.simula_giornata(GIORNO, log.append, GiornataFinta(fine=125.0))
    assert [(r["ticker"], r["inviato"], r["esito"], r["origine"]) for r in righe] == [("TEST", "sì", "TARGET", "simulazione")]
    assert file() == memoria_vera and dict(os.environ) == ambiente
    assert any(r == "(giri di scansione simulati: 153)" for r in log), [r for r in log if "simulati" in r]
    t = messaggi(log)[-5:]                                                 # prima c'è solo l'avviso dei giri europei: qui l'universo ha un titolo solo, americano
    assert [m.split("\n")[0].split("-> ")[1] for m in t] == ["QUADRO DEL MERCATO", "LEVA LONG", "CHIUDI ORA", "QUADRO DEL MERCATO", "REPORT SERALE"], [m.split("\n")[0] for m in t]
    assert "Segnali sulle azioni inviati negli ultimi 60 giorni: 2 casi chiusi, in guadagno netto 2" in t[-1] and "LUNGO" not in t[-1], t[-1]          # PRIMA e quello di oggi
    assert "Segnali che il bot avrebbe inviato: 1 (TARGET 1)" in log[-1] and "TEST LEVA LONG 2x" in log[-1]
    assert CE.simula_giornata(dt.date(2026, 12, 25), log.append) == [] and "Scalable Capital chiusa" in log[-1]
    # con impara=True i casi simulati entrano nella memoria vera, senza toccare quelli veri dello stesso giorno
    CE.simula_giornata(GIORNO, log.append, GiornataFinta(fine=125.0), impara=True)
    assert [(r["ticker"], r["origine"]) for r in SE.leggi_registro()] == [("PRIMA", "dal vivo"), ("LUNGO", "dal vivo"), ("VERA", "dal vivo"), ("DOPO", "dal vivo"), ("TEST", "simulazione")]
    CE.simula_giornata(GIORNO, log.append, GiornataFinta(fine=125.0), impara=True)
    assert len(SE.leggi_registro()) == 5 and "memoria del bot aggiornata: 1 casi" in log[-1]              # rifatta: nessun doppione
    azzera_memoria()


def test_giornata_vera_in_perdita():
    """Dal vivo: lo stop scatta, la sera la perdita entra nel conto di prova con la diagnosi, e i parametri non cambiano al primo caso."""
    azzera_memoria()
    F, log = GiornataFinta(fine=92.0), []
    quando = lambda s: ora(f"2026-11-18 {s}")          # noqa: E731
    for s in ("17:30", "17:40", "21:30"):
        assert SE.esegui_scansione(quando(s), fonte=F, log=log.append) == 0
    t = messaggi(log)
    assert len(t) == 2 and NT.AVVISO_LIQUIDITA not in t[0] and "STOP TOCCATO" in t[1], log
    log.clear()
    with Sostituisci(DT, prepara_domani=lambda o, log: "Universo per domani: prova."):
        assert DT.allena(quando("22:30"), fonte=F, log=log.append) == 0
    t, r, P, W = messaggi(log)[0], SE.leggi_registro()[0], PP.carica(), SE.carica_pesi()
    netto = float(r["netto_leva_pct"])
    assert r["esito"] == "STOP" and r["origine"] == "dal vivo" and netto < -10 and abs(float(r["netto_eur"]) - (15 * netto - 1.98)) < 0.01
    assert abs(P["liquidita"] - (10000 + 15 * netto - 1.98)) < 0.02 and len(P["operazioni"]) == 1 and P["andamento"] == [["2026-11-18", P["liquidita"]]]
    assert "RISULTATO NETTO DEL GIORNO, commissioni comprese: −€" in t and "PERCHÉ LE PERDITE, PREVISIONE CONTRO REALTÀ\n- TEST" in t and r["causa"] and r["diagnosi"] in t
    assert "PARAMETRI AGGIORNATI PER DOMANI: nessuna modifica" in t and W["appresi"] == pesi()["appresi"] and "Universo per domani: prova." in t
    azzera_memoria()


def test_scansione_con_i_filtri():
    """Settore contrario e notizia negativa: nessun avviso, il motivo resta nel registro. Alle 16:15 parte il Quadro del mercato."""
    for extra, motivo in ((dict(settore_oggi=-0.8), "settore contrario: SMH (semiconduttori) −0,80% dall'apertura"), (dict(notizie=["Società di prova cuts guidance after weak demand"]), "notizia critica contraria: «Società di prova cuts guidance")):
        azzera_memoria()
        log = []
        assert SE.esegui_scansione(ora("2026-11-18 17:30"), storico=True, fonte=GiornataFinta(**extra), log=log.append) == 0
        r = SE.leggi_registro()
        assert messaggi(log) == [] and len(r) == 1 and r[0]["inviato"] == "no" and motivo in r[0]["motivo"], (motivo, r)
    azzera_memoria()
    log = []
    assert SE.esegui_scansione(ora("2026-11-18 16:15"), storico=True, fonte=GiornataFinta(), log=log.append) == 0
    t = messaggi(log)
    assert len(t) == 1 and "-> QUADRO DEL MERCATO\nOre 16:15 · si può entrare in: Europa e USA\n" in t[0] and "1. TEST · Società di prova: $" in t[0] and SE.leggi_registro() == []
    assert SE.esegui_scansione(ora("2026-11-18 16:20"), storico=True, fonte=GiornataFinta(), log=log.append) == 0 and len(messaggi(log)) == 1
    # borse chiuse o dati ancora vuoti: nessun errore
    assert SE.esegui_scansione(ora("2026-12-25 16:00"), storico=True, fonte=GiornataFinta(), log=log.append) == 0
    prima = GiornataFinta(giorno=dt.date(2026, 12, 28))
    assert SE.esegui_scansione(ora("2026-12-28 09:00"), storico=True, fonte=prima, log=log.append) == 0 and any("borse appena aperte" in r for r in log)
    azzera_memoria()


def test_pausa_dei_segnali():
    """In pausa: nessun nuovo segnale e niente Radar, il caso resta nel registro; i segnali già aperti si seguono. /riprendi e si riparte."""
    azzera_memoria()
    CE.ricorda(paused=True, in_pausa_dal="2026-11-18T15:05")
    F, log, quando = GiornataFinta(fine=125.0), [], lambda s: ora(f"2026-11-18 {s}")
    assert SE.esegui_scansione(quando("16:15"), storico=True, fonte=F, log=log.append) == 0 and "SEGNALI IN PAUSA dal 18/11/2026 alle 15:05" in log[0]
    assert SE.esegui_scansione(quando("17:30"), storico=True, fonte=F, log=log.append) == 0 and messaggi(log) == [] and NT.carica_stato(GIORNO)["segnali"] == {}
    r = SE.leggi_registro()
    assert len(r) == 1 and r[0]["inviato"] == "no" and r[0]["motivo"] == "segnali in pausa dal 18/11/2026 alle 15:05, si riparte con /riprendi", r
    CE.ricorda(paused=False, in_pausa_dal=None)
    assert SE.esegui_scansione(quando("17:35"), storico=True, fonte=F, log=log.append) == 0
    assert len(messaggi(log)) == 1 and messaggi(log)[0].startswith(NT.INTRADAY + " -> LEVA LONG") and [r["inviato"] for r in SE.leggi_registro()] == ["no", "sì"]
    CE.ricorda(paused=True, in_pausa_dal="2026-11-18T17:40")               # pausa con un segnale aperto: target e stop arrivano lo stesso
    assert SE.esegui_scansione(quando("21:30"), storico=True, fonte=F, log=log.append) == 0
    assert len(messaggi(log)) == 2 and "TARGET RAGGIUNTO" in messaggi(log)[1]
    azzera_memoria()


def test_movimenti_di_indici_e_settori():
    """Da ieri e dall'apertura: in simulazione l'Europa si ferma 15 minuti prima, e la chiusura ufficiale di ieri vale più dell'ultima barra."""
    E, A = (barre(5000.0, [5000.0 + i for i in range(1, n + 1)], m, ieri=4950.0) for m, n in (("EU", 102), ("US", 78)))        # un punto ogni 5 minuti
    st = {"^GDAXI": {"prec": 4900.0, "data_prec": "2026-11-17"}, "^GSPC": {"prec": 4900.0, "data_prec": "2026-11-16"}}
    ctx, dati = {"^GDAXI": E, "SX7P.Z": E, "^GSPC": A}, {"^NDX": (A, {}), "^GSPC": (E, {})}
    da = lambda adesso, prima: (adesso / prima - 1) * 100          # noqa: E731
    for live, eu, us in ((False, 5087, 5012), (True, 5091, 5013)):
        m = SE.movimenti(["^GDAXI", "SX7P.Z", "^GSPC", "^NDX", "SMH"], ctx, dati, st, ora("2026-11-18 16:30"), live, {"EU": 15})
        for r, var, oggi in (("^GDAXI", da(eu, 4900), da(eu, 5000)), ("SX7P.Z", da(eu, 4950), da(eu, 5000)), ("^GSPC", da(us, 4950), da(us, 5000)), ("^NDX", da(us, 4950), da(us, 5000))):
            assert m[r]["ticker"] == r and abs(m[r]["var"] - var) < 1e-9 and abs(m[r]["oggi"] - oggi) < 1e-9, (live, r, m[r], var, oggi)
        assert m["SMH"] == {"ticker": "SMH", "var": None, "oggi": None}
    m = SE.movimenti(["^GDAXI"], ctx, dati, st, ora("2026-11-18 09:10"), False, {"EU": 15})["^GDAXI"]          # nessuna barra di oggi
    assert m["var"] is None and m["oggi"] is None


def test_candidati():
    """I primi minuti senza prezzi non sono un errore, dopo sì; ai titoli caldi si aggiungono gli indici delle borse aperte."""
    class Paniere:
        stato = {}

        def stato_oggi(self, simboli, o):
            self.chiesti = simboli
            return self.stato, "prova"
    st = {"adv5": 1_000_000, "val20": 100e6, "atr14": 2.0, "prec": 100.0, "data_prec": "2026-11-17"}
    U = {"componenti": {"indici": {"dax": ["A.DE", "B.DE", "C.DE"], "sp500": ["USA"]}}, "statistiche": {"titoli": {f"{x}.DE": dict(st) for x in "ABC"}}, "profili": {}}
    F, W, log, eu, us = Paniere(), pesi(), [], {"EU": CE.seduta(GIORNO, "EU")}, {"US": CE.seduta(GIORNO, "US")}
    cerca = lambda o, aperti, ritardo: SE._candidati(F, U, ora(f"2026-11-18 {o}"), aperti, ritardo, {}, W, log.append)          # noqa: E731
    fuori = Sostituisci(MD, carica_mondo=lambda: {"titoli": {"C.DE": [], "E.PA": [], "F.L": [], "G.T": []}})          # C.DE è già nel DAX, Londra e Tokyo restano fuori
    for o, aperti, ritardo, quanti in (("09:04", eu, {}, None), ("09:05", eu, {}, 4), ("09:19", eu, {"EU": 15}, None), ("09:20", eu, {"EU": 15}, 4), ("15:31", us, {"EU": 15}, None), ("15:31", dict(eu, **us), {"EU": 15}, 5)):
        with fuori:
            if quanti:
                assert errore(cerca, o, aperti, ritardo) == f"nessun prezzo disponibile per i {quanti} titoli dei mercati aperti", (o, ritardo)
            else:
                assert cerca(o, aperti, ritardo) == ({}, {}) and "borse appena aperte" in log[-1]
    f = MD.frazione(None, 180, "EU")
    F.stato = {f"{x}.DE": {"data": "2026-11-18", "apertura": a, "prezzo": p, "massimo": 103.0, "minimo": 96.0, "volume": 3e6 * f} for x, a, p in (("A", 100.5, 102.0), ("B", 100.5, 101.5), ("C", 99.5, 97.0))}
    with fuori:
        cand, stato = cerca("12:00", eu, {})
    assert F.chiesti == ["A.DE", "B.DE", "C.DE", "E.PA"] and stato is F.stato and set(cand) == {"A.DE", "B.DE", "C.DE", "^GDAXI", "^STOXX50E"} and cand["^GDAXI"] == {"ticker": "^GDAXI", "mercato": "EU"}
    assert "selezionati 3 (2 al rialzo, 1 al ribasso, 0 vicini a una regola)" in log[-1]


def test_ingranaggi_della_scansione():
    """Dati mancanti, settori nuovi, prezzi di Finnhub, riserve per la borsa e per la chiusura di ieri."""
    azzera_memoria()
    T, W, us = ora("2026-11-18 17:30"), pesi(), {"US": CE.seduta(GIORNO, "US")}
    file_universo = CE.percorso(MD.UNIVERSO_FILE)

    def cerca(F, live=False, seguiti=()):
        log = []
        return SE._cerca(F, T, live, W, NT.stato_vuoto(GIORNO), us, us, list(seguiti), log.append), log

    class SenzaSettore(GiornataFinta):
        def universo(self, o):
            return dict(super().universo(o), settori={})
    with Sostituisci(MD, settore_yahoo=lambda s: "Technology|Semiconductors", volume_mercato=lambda *a: {"US": 0.764}):
        for F, live, salvato in ((GiornataFinta(), True, False), (SenzaSettore(), False, False), (SenzaSettore(), True, True)):
            (valutati, dati, cambio, ritardo), log = cerca(F, live)
            assert os.path.exists(file_universo) is salvato, (type(F).__name__, live)          # i settori appena imparati si salvano, dal vivo
            v = next(x for x in valutati if x["ticker"] == "TEST")
            assert v["segnale"] and v["settore"]["ticker"] == "SMH" and v["indice"]["ticker"] == "^GSPC" and cambio["valore"] == 1.05
        testo = "\n".join(log)
        assert "volume complessivo sulla media a 20 sedute: US 76% · VIX n/d" in testo, testo
        assert "contesto non disponibile: ^NDX, " in testo and "^GSPC," not in testo and "SMH" not in testo.split("contesto non disponibile")[1].split("\n")[0]
        assert "barre a 5 minuti non disponibili: ^NDX\n" in testo
        F = GiornataFinta()
        F.barre["^NDX"] = F.barre["^GSPC"]                                 # tutti i candidati hanno le barre: nessun avviso, nessun errore
        (valutati, _, _, _), log = cerca(F, seguiti=["SEGUITO"])
        assert len(valutati) == 3 and "barre a 5 minuti non disponibili: SEGUITO" in log
        contesto = F.contesto(list(F.barre), T)
        F.contesto, F.barre5 = lambda *a: contesto, lambda *a: 1 / 0
        assert errore(cerca, F) == "barre a 5 minuti non disponibili per nessuno dei 3 candidati"
    assert "non ancora misurabile" in "\n".join(cerca(GiornataFinta())[1])
    # la chiusura ufficiale di ieri dell'indice, dalle statistiche
    F = GiornataFinta()
    stat = F.universo(T)
    stat["statistiche"]["titoli"]["^GSPC"]["prec"] = 4000.0
    F.universo = lambda o: stat
    v = next(x for x in cerca(F)[0][0] if x["ticker"] == "TEST")
    assert abs(v["indice"]["var"] - (5000 * 1.006 / 4000 - 1) * 100) < 1e-6 and abs(v["indice"]["oggi"] - 0.5) < 1e-9
    # Finnhub si chiede solo dal vivo, per i titoli con le barre e non per gli indici; borsa e chiusura di ieri, quando mancano, dai dati di testa
    B, chieste, cand = barre(100.0, lineare(100, 106, 24)), [], {"TEST": {"mercato": "US"}, "SENZA": {"mercato": "US"}, "^GSPC": {"mercato": "US"}}
    F.quote = lambda simboli: chieste.append(simboli) or {"TEST": {"prezzo": 106.5, "ts": T.timestamp()}}
    meta = {"fullExchangeName": "NasdaqGS", "currency": "USD", "regularMarketTime": T.timestamp() - 5, "previousClose": 90.0, "exchangeTimezoneName": "America/New_York"}
    st = {"val20": 1e9, "atr14": 5.5, "rsi14": 60.0, "beta": 1.4, "prec": 95.0, "data_prec": "2026-11-16"}
    for live, borsa, prezzo, prec in ((True, "", 106.5, 90.0), (False, "", 106.0, 100.0), (True, "NYSE", 106.5, 90.0)):
        chieste.clear()
        U = {"statistiche": {"titoli": {"TEST": dict(st, borsa=borsa)}}}
        out = SE._valuta_tutti(F, U, cand, {"TEST": (B, meta), "^GSPC": (B, {})}, {}, T, live, W, us, None, {}, {}, SILENZIO)
        assert [x["ticker"] for x in out] == ["TEST", "^GSPC"] and chieste == ([["TEST"]] if live else [])
        assert out[0]["borsa"] == (borsa or "NasdaqGS") and out[0]["valuta"] == "USD" and out[0]["prezzo"] == prezzo and abs(out[0]["gap_pct"] - (100 / prec - 1) * 100) < 1e-9
    F, log = GiornataFinta(), []
    F.barre["^VIX"] = barre(29.0, [30.0] * 78, ieri=29.0)
    assert SE.esegui_scansione(ora("2026-11-18 16:15"), storico=True, fonte=F, log=log.append) == 0
    assert "mercati aperti: EU, US" in log[0] and "· VIX 30,00 ·" in "\n".join(log)
    # ultima ora: si seguono solo i segnali aperti, e il cambio serve solo se uno è in dollari
    st, chiesto = NT.carica_stato(GIORNO), []
    F.cambio = lambda o: chiesto.append(o) or dict(FX, ts=int(o.timestamp()))
    for seguito, testo in ((None, "solo il calendario"), ("TEST", "seguo TEST")):
        if seguito:
            NT.registra_invio(st, dict(avviso(), ora=T, valido_fino=T + dt.timedelta(minutes=10)), "", FX)
            NT.salva_stato(st)
        log.clear()
        assert SE.esegui_scansione(ora("2026-11-18 21:20"), storico=True, fonte=F, log=log.append) == 0
        assert any("ultima ora di seduta" in r and testo in r for r in log) and len(chiesto) == (1 if seguito else 0), log
    log.clear()
    assert SE.esegui_scansione(ora("2026-12-25 16:00"), storico=True, fonte=F, log=log.append) == 0 and "mercati aperti: nessuno" in log[0]
    azzera_memoria()


def test_giornata_con_un_quasi_segnale():
    """Un titolo a cui manca poco: nessun avviso, la sera si dice come sarebbe andata e i parametri restano quelli."""
    azzera_memoria()
    F, log, quando = GiornataFinta(fine=125.0), [], lambda s: ora(f"2026-11-18 {s}")
    F.barre["TEST"]["v"][F.barre["TEST"]["v"] == 2000.0] = 1240.0          # volume relativo 1,24: ne serve 1,25
    for s in ("17:30", "17:35"):
        assert SE.esegui_scansione(quando(s), storico=True, fonte=F, log=log.append) == 0
    assert messaggi(log) == [] and SE.leggi_registro() == [] and list(NT.carica_stato(GIORNO)["ombre"]) == ["TEST LONG"]
    assert DT.allena(quando("22:30"), storico=True, fonte=F, log=log.append) == 0
    t, r = messaggi(log)[0], SE.leggi_registro()
    assert len(r) == 1 and r[0]["inviato"] == "ombra" and r[0]["esito"] == "TARGET" and float(r[0]["netto_pct"]) > 0
    assert "SHADOW TRADES, I 3 QUASI-SEGNALI SCARTATI PER POCO\n1) 17:3" in t and "volume relativo 1,24 (serve almeno 1,25) → TARGET, netto +" in t and "filtro TROPPO TIMIDO, avrebbe guadagnato" in t, t
    assert "PARAMETRI AGGIORNATI PER DOMANI: nessuna modifica" in t and SE.carica_pesi()["appresi"] == pesi()["appresi"]
    assert DT.allena(quando("22:40"), forza=True, storico=True, fonte=F, log=log.append) == 0 and len(SE.leggi_registro()) == 1 and "1) 17:3" in messaggi(log)[1]
    azzera_memoria()


def test_europa_con_i_dati_in_ritardo():
    """Dal vivo i dati europei arrivano dopo 15 minuti: le condizioni si misurano all'ora dei dati, il setup non scade prima del tempo."""
    azzera_memoria()
    giorno = dt.date(2026, 11, 26)                                          # Thanksgiving: è aperta solo l'Europa
    F, log, quando = GiornataFinta("CROLLO EUROPA", giorno, fine=91.0, ritardo=15), [], lambda s: ora(f"{giorno} {s}")
    assert SE.esegui_scansione(quando("11:15"), fonte=F, log=log.append) == 0
    t, r = messaggi(log), SE.leggi_registro()
    assert len(t) == 2 and "-> QUADRO DEL MERCATO\nOre 11:15 · si può entrare in: Europa\n" in t[1] and t[0].startswith(NT.INTRADAY + " -> LEVA SHORT") and "delle 11:00" in t[0] and "in ritardo di 15 minuti" in t[0] and "valido fino alle 11:25" in t[0], log
    assert r[0]["regola"] == "CROLLO EUROPA" and r[0]["ora"] == "11:15" and "$" not in t[0]
    log.clear()
    for s in ("11:20", "11:25", "11:30"):                                  # i dati arrivano alle 11:05, 11:10 e 11:15
        assert SE.esegui_scansione(quando(s), fonte=F, log=log.append) == 0 and NT.carica_stato(giorno)["segnali"]["TEST.DE"]["stato"] == "in attesa", s
    assert messaggi(log) == [] and SE.esegui_scansione(quando("11:35"), fonte=F, log=log.append) == 0
    s = NT.carica_stato(giorno)["segnali"]["TEST.DE"]                      # arriva la barra delle 11:15: ingresso
    assert s["stato"] == "attivo" and s["ingresso"] >= s["limite"]
    assert SE.esegui_scansione(quando("17:20"), fonte=F, log=log.append) == 0
    t = messaggi(log)
    assert len(t) == 1 and ("PROMEMORIA delle 17:20" in t[0] or "TARGET RAGGIUNTO" in t[0]), t
    assert abs(MD.ritardo_dati({"^GDAXI": F.barre5("^GDAXI", quando("11:15"))}, "EU", quando("11:15")) - 15) < 1e-9
    azzera_memoria()


# ---------------------------------------------------------------- scoperta dei titoli

def test_componenti_e_simboli():
    righe = MD.leggi_csv_componenti("Symbol,Name\nBRK.B,Berkshire\nAAPL,Apple\nSAP.DE,SAP SE\n")
    assert righe == [("BRK-B", "Berkshire"), ("AAPL", "Apple"), ("SAP.DE", "SAP SE")]
    assert MD.mercato_di("ENI.MI") == "EU" and MD.mercato_di("BRK-B") == "US" and MD.mercato_di("^GDAXI") == "EU"
    assert MD.mercato_di("^VIX") is None and MD.simbolo_yahoo("bf.b") == "BF-B"
    U = {"componenti": {"indici": {"nasdaq100": ["AAPL"]}}}
    assert MD.indice_rif(U, "AAPL") == "^NDX" and MD.indice_rif(U, "KO") == "^GSPC" and MD.indice_rif(U, "ENI.MI") == "^GDAXI"
    sigle = ["ADS.DE", "AIR.PA", "ASML.AS", "ENEL.MI", "IBE.MC", "ABI.BR", "NOKIA.HE"] * 7
    html = "<table><tr><th>Ticker</th><th>Name</th></tr>" + "".join(f"<tr><td>{s}</td><td>Nome {i}</td></tr>" for i, s in enumerate(sigle)) + "</table>"
    assert set(MD.eurostoxx_da_html(html)) == set(sigle[:7])
    righe = [("ADS", "Xetra"), ("AIR", "Euronext Paris"), ("ASML", "Euronext Amsterdam"), ("ENEL", "Borsa Italiana"), ("IBE", "Bolsa de Madrid (BME)")] * 9
    html = "<table><tr><th>Ticker</th><th>Main listing</th></tr>" + "".join(f"<tr><td>{t}{i}</td><td>{b}</td></tr>" for i, (t, b) in enumerate(righe)) + "</table>"
    out = MD.eurostoxx_da_html(html)
    assert len(out) == 45 and out[0] == "ADS0.DE" and out[1] == "AIR1.PA" and out[4] == "IBE4.MC"
    tabella = lambda testa, r: f"<table><tr>{''.join(f'<th>{x}</th>' for x in testa)}</tr>" + "".join(f"<tr>{''.join(f'<td>{x}</td>' for x in y)}</tr>" for y in r) + "</table>"          # noqa: E731
    lunga = tabella(["Ticker"], [[f"T{i}.DE"] for i in range(80)])         # un altro elenco, più lungo di un Euro Stoxx 50
    nomi = [(f"Società {i}", f"{t}{i}", b) for i, (t, b) in enumerate(righe)] + [("Fuori", "EQNR", "Oslo Børs"), ("Vuota", "? ?", "Xetra")]
    assert MD.eurostoxx_da_html(lunga) == [] and MD.eurostoxx_da_html(lunga + tabella(["Name", "Ticker", "Main listing"], nomi)) == out
    assert MD.eurostoxx_da_html(tabella(["Name", "Ticker"], [x[:2] for x in nomi])) == [] and MD.eurostoxx_da_html(tabella(["Name", "Exchange"], [x[::2] for x in nomi])) == []
    assert MD.eurostoxx_da_html("<p>nessuna tabella</p>") == []
    # un elenco troppo diverso da quello salvato è un errore della fonte: si tiene il vecchio
    vecchio = [f"T{i}" for i in range(100)]
    assert MD.elenco_credibile(vecchio[:75] + ["NUOVO"] * 5, vecchio, 50) and not MD.elenco_credibile(vecchio[:60], vecchio, 50) and not MD.elenco_credibile(vecchio[:10], None, 50)
    with open(os.path.join(HERE, MD.UNIVERSO_FILE), encoding="utf-8") as fh:      # la memoria consegnata con il bot
        U = json.load(fh)
    n = {k: len(v) for k, v in U["componenti"]["indici"].items()}
    assert n["sp500"] >= 495 and n["nasdaq100"] >= 95 and n["dax"] == 40 and n["eurostoxx50"] == 50 and len(MD.simboli_universo(U, con_screener=False, con_altri=False)) >= 600
    tutti, altri = MD.simboli_universo(U, con_screener=False), MD.altri_europei(U)          # e le altre grandi società della zona euro, una volta sola
    assert len(tutti) == len(set(tutti)) and 60 <= len(altri) <= 114 and {"KER.PA", "GLE.PA", "ASM.AS"} <= altri <= set(tutti) and not altri & {x for v in U["componenti"]["indici"].values() for x in v}
    assert {MD.mercato_di(x) for x in altri} == {"EU"} and all(x in MD.carica_mondo()["titoli"] for x in altri)
    attesi = {"NVDA": "SMH", "AMD": "SMH", "AAPL": "XLK", "MSFT": "XLK", "JPM": "XLF", "UCG.MI": "SX7P.Z", "SAP.DE": "SX8P.Z", "^NDX": None}
    assert {sym: MD.settore_rif(U, sym) for sym in attesi} == attesi


def test_settori():
    """SMH per i semiconduttori, XLK per la tecnologia, XLF per la finanza; in Europa gli indici STOXX. Chiesto a Yahoo una volta."""
    casi = {("US", "Technology|Semiconductors"): "SMH", ("US", "Technology|Semiconductor Equipment & Materials"): "SMH",
            ("US", "Technology|Software—Infrastructure"): "XLK", ("US", "Financial Services|Banks—Diversified"): "XLF",
            ("US", "Energy|Oil & Gas Integrated"): "XLE", ("EU", "Financial Services|Banks—Regional"): "SX7P.Z",
            ("EU", "Financial Services|Insurance—Diversified"): "SXIP.Z", ("EU", "Technology|Semiconductors"): "SX8P.Z",
            ("EU", "Consumer Cyclical|Auto Manufacturers"): "SXAP.Z", ("EU", "Real Estate|Real Estate Services"): None,
            ("US", ""): None, ("US", None): None, (None, "Technology|Semiconductors"): None}
    for (mercato, settore), atteso in casi.items():
        assert MD.riferimento_settore(mercato, settore) == atteso, (mercato, settore)
    assert {rif for righe in MD.SETTORI.values() for _, _, rif in righe} == set(MD.NOMI_SETTORE)
    chiamate = []

    def yahoo(url, **k):
        chiamate.append(url)
        if "GUASTO" in url:
            raise RuntimeError("rete assente (prova)")
        return json.dumps({"quotes": [{"symbol": "ALTRO", "sector": "Energy", "industry": "Oil & Gas"},
                                      {"symbol": "NVDA", "sector": "Technology", "industry": "Semiconductors"}]}).encode()
    U = {}
    with Sostituisci(MD, http=yahoo):
        assert MD.aggiorna_settori(U, ["NVDA", "GUASTO", "IGNOTO", "^NDX"], SILENZIO) == 2 and U["settori"] == {"NVDA": "Technology|Semiconductors", "IGNOTO": ""}
        n = len(chiamate)
        assert MD.aggiorna_settori(U, ["NVDA", "IGNOTO"], SILENZIO) == 0 and len(chiamate) == n
    assert MD.settore_rif(U, "NVDA") == "SMH" and MD.settore_rif(U, "IGNOTO") is None and MD.gruppo_settore(U, "IGNOTO") == "settore sconosciuto"


def test_candela_di_ieri_mancante():
    """La mattina Yahoo lascia vuota la candela di ieri dei titoli europei: gap e direzione usano la chiusura ufficiale di ieri, mai
    quella di due sedute fa."""
    ieri, o = dt.date(2026, 12, 21), ora("2026-12-22 09:40")
    base = {"exchangeTimezoneName": "Europe/Berlin", "regularMarketPrice": 322.0, "previousClose": 323.1}
    testa = lambda quando: dict(base, regularMarketTime=int(ora(quando).timestamp()))          # noqa: E731
    assert MD.chiusura_del(testa("2026-12-22 09:20"), ieri, "EU") == 323.1               # oggi ha già scambiato
    assert MD.chiusura_del(testa("2026-12-21 17:35"), ieri, "EU") == 322.0               # non ancora: l'ultimo prezzo
    assert MD.chiusura_del(testa("2026-12-18 17:35"), ieri, "EU") is None and MD.chiusura_del({}, ieri, "EU") is None
    giorni = [g for g in (ora("2026-11-02 09:00") + dt.timedelta(days=k) for k in range(51)) if g.weekday() < 5]        # fino al 22 dicembre

    def yahoo(url, **k):
        """Candele giornaliere a 302 con quella del 21 dicembre vuota, oggi a 322; a 5 minuti solo i dati di testa."""
        res = {"meta": testa("2026-12-22 09:20"), "indicators": {"quote": [{}]}}
        if "interval=1d" in url:
            c = [None if g.date() == ieri else 322.0 if g.date() == o.date() else 302.0 for g in giorni]
            res["timestamp"] = [int(g.timestamp()) for g in giorni]
            res["indicators"]["quote"] = [{"open": [x and x - 2 for x in c], "high": [x and x + 1 for x in c],
                                           "low": [x and x - 3 for x in c], "close": c, "volume": [x and 1e6 for x in c]}]
        return json.dumps({"chart": {"result": [res]}}).encode()
    log, U = [], {"profili": {}}
    with Sostituisci(MD, http=yahoo):
        assert MD.aggiorna_statistiche(U, ["PROVA.DE"], o, log.append) == 1 and MD.prec_di(U["statistiche"]["titoli"]["PROVA.DE"], ieri) is None
        assert MD.completa_chiusure(U, ["PROVA.DE", "PROVA.DE", "^VIX"], o, log.append) == 1
        assert MD.completa_chiusure(U, ["PROVA.DE"], o, log.append) == 0 and len(log) == 2         # una volta sola
    st = U["statistiche"]["titoli"]["PROVA.DE"]
    st["adv5"], stato = 1e5, {"PROVA.DE": {"data": "2026-12-22", "apertura": 320.0, "massimo": 323.0, "minimo": 319.0, "prezzo": 322.0, "volume": 1e6}}
    assert (st["prec"], st["prec_del"], st["data_prec"]) == (323.1, "2026-12-21", "2026-12-18"), st
    assert MD.prec_di(st, ieri) == 323.1 and MD.prec_di(st, o.date()) is None and MD.prec_di({}, ieri) is None
    assert MD.prec_di({"prec": 302.0, "data_prec": "2026-12-18"}, ieri) is None
    # sopra l'apertura e la chiusura di venerdì, ma sotto quella di ieri: la direzione non è netta
    aperti = {"EU": (ora("2026-12-22 09:00"), ora("2026-12-22 17:30"))}
    assert MD.seleziona(U, stato, o, aperti) == ([], {"direzione non netta": 1})
    st["prec"] = 319.0
    assert [round(x["var_pct"], 2) for x in MD.seleziona(U, stato, o, aperti)[0]] == [0.94]
    del st["prec_del"]                                                     # chiusura di ieri ignota: titolo escluso
    assert MD.seleziona(U, stato, o, aperti) == ([], {"chiusura di ieri mancante": 1})


def test_volumi_a_seduta_aperta():
    """Il volume di oggi e quello medio sono tutti e due somme di barre a 5 minuti: il volume giornaliero di Yahoo comprende le aste e
    a seduta aperta falserebbe il confronto. Chi non ha avuto il volume medio per un errore di rete riprova alla scansione dopo."""
    o = ora("2026-11-18 12:00")
    B = barre(98.0, lineare(98, 100, 33), "EU", GIORNO, volume=2000.0)      # fino alle 11:45: a mezzogiorno Yahoo è indietro di 15 minuti
    giorni = np.array([d.toordinal() for d in MD.date_di(B, {"exchangeTimezoneName": "Europe/Berlin"})])
    rotti = {"GUASTO.DE"}

    def yahoo(url, **k):
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        sym, rng, passo = urllib.parse.unquote(url.split("/chart/")[1].split("?")[0]), q["range"][0], q["interval"][0]
        meta = {"exchangeTimezoneName": "Europe/Berlin", "regularMarketTime": int(o.timestamp()) - 900, "regularMarketPrice": 100.2, "currency": "EUR"}
        if passo == "5m" and sym in rotti:
            raise RuntimeError("HTTP Error 404: Not Found")
        tutti = np.unique(giorni)
        if passo == "1d":                                                  # la candela giornaliera ha il doppio del volume: ci sono anche le aste
            k = [int(np.flatnonzero(giorni == g)[-1]) for g in tutti]
            t, vol = [int(B["t"][i]) for i in k], [float(B["v"][giorni == g].sum()) * 2 for g in tutti]
        else:
            k = np.flatnonzero(np.isin(giorni, tutti[-1:] if rng == "1d" else tutti[-6:] if sym == "NUOVO.DE" else tutti[-23:]))
            t, vol = [int(x) for x in B["t"][k]], [float(x) for x in B["v"][k]]
        quote = {n: [float(x) for x in B[n[0]][k]] for n in ("open", "high", "low", "close")}
        return json.dumps({"chart": {"result": [{"meta": meta, "timestamp": t, "indicators": {"quote": [dict(quote, volume=vol)]}}]}}).encode()
    U, tre, aperti = {"profili": {}}, ["PROVA.DE", "GUASTO.DE", "NUOVO.DE"], {"EU": CE.seduta(GIORNO, "EU")}
    with Sostituisci(MD, http=yahoo):
        assert MD.aggiorna_statistiche(U, tre, o, SILENZIO) == 3
        T = U["statistiche"]["titoli"]
        assert T["PROVA.DE"]["adv5"] == 102 * 1000 and T["PROVA.DE"]["val20"] == 102 * 1000 * 2 * 100 and "adv5" not in T["GUASTO.DE"] and T["NUOVO.DE"]["adv5"] is None
        stato, info = MD.stato_oggi_vivo(["PROVA.DE", "NUOVO.DE"], SILENZIO)
        assert stato["PROVA.DE"] == {"data": "2026-11-18", "apertura": 98.0, "massimo": 100.001, "minimo": 97.999, "prezzo": 100.2, "volume": 33 * 2000.0}, stato
        assert info.startswith("2/2 titoli in ") and info.endswith(" s (richieste dirette 2)")
        stato["GUASTO.DE"] = stato["PROVA.DE"]
        scelti, esclusi = MD.seleziona(U, stato, o, aperti, ritardo={"EU": 15})
        assert [(x["ticker"], round(x["rvol_giorno"], 9)) for x in scelti] == [("PROVA.DE", 2.0)] and esclusi == {"statistiche mancanti": 2}      # il doppio del solito
        rotti.clear()
        assert MD.aggiorna_statistiche(U, tre, o, SILENZIO) == 1 and T["GUASTO.DE"]["adv5"] == 102 * 1000
        assert MD.aggiorna_statistiche(U, tre, o, SILENZIO) == 0
    ieri = MD.stato_da_barre("PROVA.DE", {k: v[:-33] for k, v in B.items()})          # nessuno scambio oggi: resta la seduta di ieri, che la selezione scarta
    assert ieri == {"data": "2026-11-17", "apertura": 100.0, "massimo": 100.001, "minimo": 99.999, "prezzo": 100.0, "volume": 102 * 1000.0}
    assert MD.stato_da_barre("PROVA.DE", {k: v[:0] for k, v in B.items()}) is None


def test_paniere_e_contesto_con_yfinance():
    """Paniere e contesto si scaricano a blocchi con yf.download, a 5 minuti; quello che manca, o tutto se la libreria non risponde, arriva
    con le richieste dirette."""
    import pandas as pd
    A = {"US": barre(50.0, lineare(50, 51, 12), "US", GIORNO, sedute=1), "EU": barre(20.0, lineare(20, 19, 60), "EU", GIORNO, sedute=1)}
    chiamate, dirette = [], []

    class Finta:
        def __init__(self, mancano=(), guasto=False, gonfi=()):
            self.mancano, self.guasto, self.gonfi = mancano, guasto, gonfi

        def download(self, simboli, **k):
            chiamate.append((len(simboli), k["period"], k["interval"]))
            if self.guasto:
                raise RuntimeError("Too Many Requests")
            serie = {}
            for s in simboli:
                if s not in self.mancano:
                    b = A[MD.mercato_di(s) or "US"]
                    if s in self.gonfi:
                        b = dict(b, v=np.r_[b["v"][:-3], 116000.0 if s.endswith(".DE") else 20000.0, b["v"][-2:]])
                    serie.update({(s, n): pd.Series(b[n[0].lower()], index=pd.to_datetime(b["t"], unit="s", utc=True)) for n in ("Open", "High", "Low", "Close", "Volume")})
            return pd.DataFrame(serie)

    def diretta(sym, *a, **k):
        dirette.append(sym)
        return A[MD.mercato_di(sym) or "US"], {"regularMarketPrice": 77.0}
    paniere = [f"T{i}" for i in range(200)] + ["PROVA.DE"]
    vero = sys.modules.get("yfinance")
    try:
        with Sostituisci(MD, solo_diretto=lambda: False, grafico=diretta):
            sys.modules["yfinance"] = Finta(mancano=("T3",))
            stato, info = MD.stato_oggi_vivo(paniere, SILENZIO)
            assert chiamate == [(160, "1d", "5m"), (41, "1d", "5m")] and dirette == ["T3"] and set(stato) == set(paniere)
            assert stato["T1"] == {"data": "2026-11-18", "apertura": 50.0, "massimo": 51.001, "minimo": 49.999, "prezzo": 51.0, "volume": 24000.0}, stato["T1"]
            assert stato["PROVA.DE"]["volume"] == 120000 and stato["PROVA.DE"]["prezzo"] == 19 and stato["T3"]["prezzo"] == 77 and info.endswith("(yfinance 200, richieste dirette 1)")
            chiamate.clear(), dirette.clear()
            sys.modules["yfinance"] = Finta(mancano=paniere[:40])          # manca un quarto del primo blocco: il resto con le richieste dirette
            stato, info = MD.stato_oggi_vivo(paniere, SILENZIO)
            assert len(chiamate) == 1 and len(dirette) == 81 and len(stato) == 201 and info.endswith("(yfinance 120, richieste dirette 81)")
            chiamate.clear(), dirette.clear()
            simboli = MD.simboli_contesto(("US",))
            sys.modules["yfinance"] = Finta(mancano=("SMH",))
            C = MD.contesto_vivo(simboli, SILENZIO)
            assert chiamate == [(len(simboli), "5d", "5m")] and dirette == ["SMH"] and set(C) == set(simboli) and list(C["XLK"]["c"]) == list(A["US"]["c"])
            # una barra con il volume di tutta la giornata: si chiede di nuovo a Yahoo, che lì dà anche il volume ufficiale; se non risponde resta la stima
            chiamate.clear(), dirette.clear()
            sys.modules["yfinance"] = Finta(gonfi=("T7", "PROVA.DE"))
            stato, info = MD.stato_oggi_vivo(paniere, SILENZIO)
            assert sorted(dirette) == ["PROVA.DE", "T7"] and stato["T7"]["volume"] == 24000 and stato["T7"]["prezzo"] == 77 and stato["T1"]["prezzo"] == 51
            assert info.endswith("(yfinance 201, richieste dirette 2, 2 per un volume dubbio)")
            with Sostituisci(MD, in_parallelo=lambda f, elementi: {}):
                stato, info = MD.stato_oggi_vivo(paniere, SILENZIO)
                assert stato["T7"]["volume"] == 24000 and stato["T7"]["prezzo"] == 51 and stato["PROVA.DE"]["volume"] == 120000 and len(stato) == 201
                sys.modules["yfinance"] = Finta(gonfi=("XLK",))
                assert MD.contesto_vivo(simboli, SILENZIO)["XLK"]["v"][-12:].sum() == 24000
            dirette.clear()
            C = MD.contesto_vivo(simboli, SILENZIO)
            assert dirette == ["XLK"] and C["XLK"] is A["US"] and C["XLF"]["v"][-12:].sum() == 24000
            chiamate.clear(), dirette.clear()
            log = []
            sys.modules["yfinance"] = Finta(guasto=True)
            assert set(MD.contesto_vivo(simboli, log.append)) == set(simboli) == set(dirette) and "yfinance non disponibile (RuntimeError: Too Many Requests)" in log[0]
            dirette.clear()
            stato, info = MD.stato_oggi_vivo(paniere, log.append)
            assert len(stato) == 201 == len(dirette) and "yfinance non disponibile" in log[2] and info.endswith("(richieste dirette 201)")
    finally:
        sys.modules.pop("yfinance", None)
        if vero:
            sys.modules["yfinance"] = vero


def test_selezione_dei_titoli_caldi():
    """I migliori del momento, al rialzo e al ribasso: prezzo sopra 10, volume relativo sopra 1,25, liquidità, direzione netta."""
    o, oggi = ora("2026-12-18 12:00"), "2026-12-18"
    aperti = {"EU": (ora("2026-12-18 09:00"), ora("2026-12-18 17:30"))}
    st = {"adv5": 1_000_000, "val20": 100e6, "atr14": 2.0, "prec": 100.0, "data_prec": "2026-12-17"}
    U = {"statistiche": {"titoli": {f"{s}.DE": dict(st) for s in "ABCDEFGH"}}, "profili": {"EU": None}}
    U["statistiche"]["titoli"]["F.DE"]["val20"], U["statistiche"]["titoli"]["E.DE"]["prec"] = 5e6, 9.0
    f = MD.frazione(None, 180, "EU")                                       # 3 ore su 8,5: volume atteso
    riga = lambda a, p, k, data=oggi: {"data": data, "apertura": a, "prezzo": p, "volume": k * 1_000_000 * f}          # noqa: E731
    stato = {"A.DE": riga(100.5, 102.0, 3), "B.DE": riga(100.2, 101.0, 1.5), "C.DE": riga(100.0, 101.0, 1.0), "D.DE": riga(102.0, 101.0, 3), "E.DE": riga(9.0, 9.5, 3),
             "F.DE": riga(100.0, 102.0, 3), "G.DE": riga(100.0, 102.0, 3, "2026-12-17"), "H.DE": riga(99.5, 97.0, 2)}
    scelti, esclusi = MD.seleziona(U, stato, o, aperti)
    assert [x["ticker"] for x in scelti] == ["H.DE", "A.DE", "B.DE"] and scelti[0]["mov_atr"] < 0, scelti
    assert dict(esclusi) == {"volume relativo ≤ 1,25": 1, "direzione non netta": 1, "prezzo ≤ 10": 1, "liquidità bassa": 1, "nessuno scambio oggi": 1}
    assert abs(next(x for x in scelti if x["ticker"] == "A.DE")["rvol_giorno"] - 3.0) < 1e-9
    tardi, _ = MD.seleziona(U, stato, o, aperti, ritardo={"EU": 15})        # dati di 15 minuti fa: volume relativo più alto
    assert abs(next(x for x in tardi if x["ticker"] == "A.DE")["rvol_giorno"] - 3.0 * f / MD.frazione(None, 165, "EU")) < 1e-9
    # chi è vicino a una regola passa davanti, anche con il volume di poco sotto la soglia
    scelti, _ = MD.seleziona(U, stato, o, aperti, precedenza=lambda q: 0.9 if q["ticker"] == "C.DE" else 0.5)
    assert "C.DE" in [x["ticker"] for x in scelti] and next(x for x in scelti if x["ticker"] == "C.DE")["vicino"] == 0.9
    molti = [{"ticker": f"S{i}", "mercato": "US", "mov_atr": 1.0 if i < 60 else -1.0, "calore": 100 - i, "vicino": 0.0, "netto": True} for i in range(80)]
    presi = MD.bilancia(molti, 18)                                         # al massimo 18, con spazio per tutte e due le direzioni
    assert len(presi) == 18 and sum(1 for x in presi if x["mov_atr"] < 0) >= 6
    v = lambda t, mov, calore, vicino=0.0, netto=True: {"ticker": t, "mov_atr": mov, "calore": calore, "vicino": vicino, "netto": netto}          # noqa: E731
    lista = [v("GIU1", -1, 99), v("GIU2", -1, 98), v("GIU3", -1, 97), v("SU1", 1, 50), v("SU2", 1, 49), v("SU3", 1, 48), v("REGOLA1", 1, 5, 0.8), v("REGOLA2", -1, 9, 0.9),
             v("FERMO", 1, 100, netto=False)]
    ordine = lambda n: [x["ticker"] for x in MD.bilancia(lista, n)]          # noqa: E731
    assert ordine(5) == ["REGOLA2", "REGOLA1", "GIU1", "SU1", "SU2"]       # prima le regole, poi i tre posti rimasti: due al rialzo e uno al ribasso
    assert ordine(6) == ["REGOLA2", "REGOLA1", "GIU1", "GIU2", "SU1", "SU2"]
    assert ordine(1) == ["REGOLA2"] and sorted(ordine(50)) == sorted(x["ticker"] for x in lista if x["ticker"] != "FERMO")          # nessuno due volte
    prof = [i / 102 for i in range(1, 103)]
    assert abs(MD.frazione(prof, 255, "EU") - 0.5) < 1e-9 and MD.frazione(prof, 1, "EU") == MD.FILTRI["frazione_min"]
    B, P = {"t": np.array([0, 300, 600]), "v": np.zeros(3)}, {"t": np.array([300, 600, 900]), "v": np.array([5.0, 7.0, 9.0])}
    assert list(MD.con_volume_proxy(B, P)["v"]) == [0.0, 5.0, 7.0]
    assert list(MD.con_volume_proxy(B, {k: x[:1] for k, x in P.items()})["v"]) == [0.0, 5.0, 0.0]          # l'ETF finisce prima dell'indice


def test_misure_per_le_regole():
    """Alla selezione serve sapere quanto un titolo è vicino a una regola: gap, variazione, posizione nella giornata, ATR e beta misurati giusti."""
    o, oggi, viste = ora("2026-12-18 12:00"), "2026-12-18", {}
    st = {"adv5": 1_000_000, "val20": 100e6, "atr14": 4.0, "prec": 100.0, "data_prec": "2026-12-17", "rsi14": 41.0, "beta": 1.3}
    U = {"statistiche": {"titoli": {s: dict(st) for s in ("SU.DE", "GIU.DE", "FERMO.DE", "PIATTO.DE")}}}
    base = {"data": oggi, "volume": 1_000_000.0}
    stato = {"SU.DE": dict(base, apertura=101.0, prezzo=103.0, massimo=104.0, minimo=100.0), "GIU.DE": dict(base, apertura=99.0, prezzo=96.0, massimo=99.5, minimo=95.0),
             "FERMO.DE": dict(base, apertura=100.0, prezzo=100.0, massimo=100.0, minimo=100.0), "PIATTO.DE": dict(base, apertura=98.0, prezzo=97.0)}
    def misura(q):
        viste[q["ticker"]] = {k: round(x, 6) if isinstance(x, float) else x for k, x in q.items() if k not in ("ticker", "mercato", "rvol")}
    MD.seleziona(U, stato, o, {"EU": CE.seduta(o.date(), "EU")}, ritardo={"EU": 15}, precedenza=misura)
    comune = {"minuti": 165.0, "rsi_ieri": 41.0, "beta": 1.3, "indice": "^GDAXI"}
    assert viste == {
        "SU.DE": dict(comune, lato="LONG", movimento=0.5, gap=0.25, atr_pct=round(400 / 103, 6), var_pct=3.0, posizione=0.75),
        "GIU.DE": dict(comune, lato="SHORT", movimento=0.75, gap=-0.25, atr_pct=round(400 / 96, 6), var_pct=-4.0, posizione=round(3.5 / 4.5, 6)),
        "PIATTO.DE": dict(comune, lato="SHORT", movimento=0.25, gap=-0.5, atr_pct=round(400 / 97, 6), var_pct=-3.0, posizione=0.5)}, viste          # senza massimo e minimo: a metà


def test_beta_e_statistiche_giornaliere():
    """Beta sulle ultime 120 sedute in comune con l'indice, con almeno 40; statistiche solo con 21 sedute e scambi veri."""
    rng, giorni = np.random.default_rng(3), [dt.date(2026, 1, 1) + dt.timedelta(days=i) for i in range(161)]
    ind = rng.normal(0, 0.01, 161)
    ind[ind == 0] = 0.001
    propri = np.where(np.arange(161) > 40, 1.5 * ind, -3.0 * ind)          # le 120 più recenti seguono l'indice 1,5 a 1, quelle prima no
    c = 100 * np.cumprod(1 + propri)
    indice = {g: float(x) for g, x in zip(giorni, ind)}
    assert abs(MD.beta_di(c, giorni, indice) - 1.5) < 1e-9 and abs(MD.beta_di(c[:41], giorni[:41], indice) + 3.0) < 1e-9
    assert MD.beta_di(c[:40], giorni[:40], indice) is None                 # 39 rendimenti
    meno = {g: x for g, x in indice.items() if g > giorni[121]}
    assert MD.beta_di(c, giorni, meno) is None and abs(MD.beta_di(c, giorni, {**meno, giorni[121]: indice[giorni[121]]}) - 1.5) < 1e-9          # 39 e 40 in comune
    t = np.array([int(dt.datetime(2026, 3, 2 + i, 12, tzinfo=dt.timezone.utc).timestamp()) for i in range(3)])
    assert {g.day: round(x, 9) for g, x in MD.rendimenti({"t": t, "c": np.array([100.0, 110.0, 99.0])}, {}).items()} == {3: 0.1, 4: -0.1}
    n = 25
    A = {"t": np.array([int(dt.datetime(2026, 3, 1, 12, tzinfo=dt.timezone.utc).timestamp()) + 86400 * i for i in range(n)]), "v": np.full(n, 1000.0)}
    A.update({k: np.full(n, x) for k, x in (("o", 10.0), ("h", 10.5), ("l", 9.5), ("c", 10.0))})
    x = MD.statistiche(A, {"shortName": "Prova", "exchangeName": "XETRA"}, dt.date(2026, 4, 1))
    assert (x["val20"], x["atr14"], x["nome"], x["borsa"], x["valuta"], x["beta"], x["data_prec"]) == (10000, 1.0, "Prova", "XETRA", "", None, "2026-03-25"), x
    assert x["rsi14"] == 100.0 and x["prec"] == 10.0                       # mai scesa: RSI 100
    x = MD.statistiche(A, {"longName": "Prova SpA", "shortName": "Prova", "fullExchangeName": "Xetra", "currency": "EUR"}, dt.date(2026, 4, 1))
    assert (x["nome"], x["borsa"], x["valuta"]) == ("Prova SpA", "Xetra", "EUR")
    assert MD.statistiche(A, {}, dt.date(2026, 3, 21)) is None and MD.statistiche(A, {}, dt.date(2026, 3, 22))["data_prec"] == "2026-03-21"          # 20 e 21 sedute
    assert MD.statistiche(dict(A, v=np.zeros(n)), {}, dt.date(2026, 4, 1)) is None


def test_quanto_storico_scaricare():
    """Le barre a 5 minuti in cache si completano con la richiesta più piccola che basta; quelle vecchie di tre mesi si buttano."""
    adesso, chieste, giorno = int(ora("2026-12-18 12:00").timestamp()), [], 86400
    def cache(*eta):
        t = np.array([adesso - int(e) for e in eta], dtype=np.int64)
        return dict({k: np.ones(len(t)) for k in "ohlcv"}, t=t), {"currency": "EUR", "longName": "Prova"}
    def rete(sym, rng, passo, timeout=0):
        chieste.append((rng, passo))
        return {k: np.array([adesso - 600], dtype=np.int64) if k == "t" else np.full(1, 2.0) for k in "tohlcv"}, {"currency": None, "regularMarketPrice": 2.0}
    casi = {"60d": [(), (49 * giorno, 3600)], "1d": [(51 * giorno, 1200), (51 * giorno, 11 * 3600)],         # le 11:40 e l'una di notte: stesso giorno
            "5d": [(51 * giorno, 13 * 3600), (51 * giorno, 19 * 3600), (51 * giorno, 4 * giorno)], "1mo": [(80 * giorno, 6 * giorno)]}
    for attesa, liste in casi.items():
        for eta in liste:
            with Sostituisci(MD, leggi5=lambda sym, e=eta: cache(*e) if e else (None, None), grafico=rete, _scrivi5=SILENZIO):
                B, meta = MD.carica5("PROVA.DE", adesso=adesso)
            assert chieste.pop() == (attesa, "5m") and len(B["t"]) == len(eta) + 1 and B["c"][-1] == 2.0, (attesa, eta)
            assert meta == {"currency": "EUR", "longName": "Prova", "regularMarketPrice": 2.0} if eta else meta == {"regularMarketPrice": 2.0}
    with Sostituisci(MD, leggi5=lambda sym: cache((MD.GIORNI_5M + 1) * giorno, (MD.GIORNI_5M - 1) * giorno, 3600), grafico=rete, _scrivi5=SILENZIO):
        assert len(MD.carica5("PROVA.DE", adesso=adesso)[0]["t"]) == 3          # la più vecchia non c'è più, quella nuova sì
    with Sostituisci(MD, leggi5=lambda sym: (None, None)):
        assert errore(MD.carica5, "PROVA.DE", rete=False) == "PROVA.DE: nessuna barra a 5 minuti"
    with Sostituisci(MD, leggi5=lambda sym: (cache(3600)[0], None), grafico=None):
        assert MD.carica5("PROVA.DE", rete=False)[1] == {}
    assert [os.path.basename(MD._file5(s)) for s in ("BRK-B", "^GSPC", "SAP.DE", "EURUSD=X", "A/B_C")] == ["BRK-B.npz", "_GSPC.npz", "SAP.DE.npz", "EURUSD_X.npz", "A_B_C.npz"]


def test_tentativi_di_rete():
    """Un simbolo che non esiste non si richiede; gli altri errori si riprovano dopo una breve attesa, cambiando indirizzo."""
    for testo, tentativi, indirizzi, attese in (("HTTP Error 404: Not Found", 3, 1, []), ("HTTP Error 400: Bad Request", 3, 1, []),
                                                ("HTTP Error 502: Bad Gateway", 3, 3, [0.4, 0.8, 1.2]), ("timed out", 2, 2, [0.4, 0.8])):
        chiamate, pause = [], []
        def guasto(url, testo=testo, chiamate=chiamate, **k):
            chiamate.append(url.split("/")[2].split(".")[0])
            raise RuntimeError(testo)
        class Orologio:
            sleep = pause.append
            time = staticmethod(time.time)
        with Sostituisci(MD, http=guasto, time=Orologio):
            assert errore(MD.grafico, "PROVA", "1d", "5m", tentativi=tentativi) == f"PROVA 5m: {testo}"
        assert chiamate == ["query1", "query2", "query1"][:indirizzi] and [round(x, 6) for x in pause] == attese, (testo, chiamate, pause)
    assert MD.in_parallelo(len, []) == {} and MD.in_parallelo(lambda s: 1 / int(s), ["0", "2"]) == {"2": 0.5}
    assert (MD.tz_di("SAP.DE").key, MD.tz_di("AAPL").key) == ("Europe/Berlin", "America/New_York") and [MD.simbolo_finnhub(s) for s in ("BRK-B", "NOVO-B.DE")] == ["BRK.B", "NOVO-B.DE"]
    prezzo = lambda v: lambda *a, **k: json.dumps({"chart": {"result": [{"meta": {"regularMarketPrice": v, "regularMarketTime": 77}}]}}).encode()          # noqa: E731
    for v, atteso in ((12.5, {"valore": 12.5, "ts": 77, "fonte": "Yahoo"}), (0, None), (-3.0, None), (None, None)):
        with Sostituisci(MD, http=prezzo(v)):
            assert MD.prezzo_vivo("PROVA", SILENZIO) == atteso, v
    A = {"t": np.array([1000, 1300]), "c": np.array([1.1, 1.2])}
    assert MD.cambio_da_barre(A, 1599) == {"valore": 1.1, "ts": 1300, "fonte": "Yahoo"} and MD.cambio_da_barre(A, 1600) == {"valore": 1.2, "ts": 1600, "fonte": "Yahoo"}
    assert MD.cambio_da_barre(A, 1400, live=True) == {"valore": 1.2, "ts": 1400, "fonte": "Yahoo"}


def test_cache_dell_universo():
    """La cache salvata non contiene gli screener né i titoli usciti; settori e conti trimestrali si leggono come serve."""
    azzera_memoria()
    try:
        MD.salva_universo({"versione": 1})                                 # ancora vuota: nessun errore
        U = {"versione": 1, "componenti": {"indici": {"sp500": ["AAA"], "nasdaq100": ["BBB", "CCC"], "dax": [], "ftsemib": [], "eurostoxx50": []}},
             "screener": {"conti": {"AAA": 1000}}, "statistiche": {"titoli": {"AAA": {"prec": 1.0}, "USCITO": {"prec": 2.0}, "^GSPC": {"prec": 3.0}}},
             "settori": {"AAA": "Consumer Cyclical|XLY", "BBB": "Consumer Cyclical|XLY", "CCC": "Healthcare|XLV"}}
        MD.salva_universo(U)
        letto = MD.carica_universo()
        assert "screener" not in letto and set(letto["statistiche"]["titoli"]) == {"AAA", "^GSPC"} and letto["settori"] == U["settori"]
    finally:
        azzera_memoria()
    assert MD.carica_universo() == {"versione": 1}                         # senza file si parte da zero
    assert [MD.sensibile_ai_tassi(U, s) for s in ("AAA", "BBB", "CCC")] == [False, True, False]          # ciclico, ma fuori dal Nasdaq 100; dentro; dentro, ma sanitario
    assert MD.conti_di(U, "AAA", ora("2026-12-18 12:00")) == {"inizio": 1000, "fine": 4600}
    log = []
    with Sostituisci(MD, settore_yahoo=lambda s: "Technology|XLK" if s == "D1" else None):
        assert MD.aggiorna_settori(U, ["AAA", "D1", "D2", "D3", "^GSPC"], log.append) == 1 and U["settori"]["D1"] == "Technology|XLK"
        assert log == ["settore non disponibile per 2 titoli su 3: si riprova"] and MD.aggiorna_settori(U, ["AAA", "D1"], log.append) == 0
    with Sostituisci(MD, settore_yahoo=lambda s: "Energy|XLE"):
        assert MD.aggiorna_settori(U, ["D2", "D3"], log.append) == 2 and len(log) == 1
    # le statistiche si provano una volta di giorno e una di sera; con l'indice irraggiungibile manca solo il beta
    T = {"NUOVO": {"val20": 1.0, "beta": 1.0, "adv5": 5.0, "data_prec": "2026-11-16", "prec": 9.0}}
    V = {"statistiche": {"titoli": T}}
    with Sostituisci(MD, grafico=lambda *a, **k: 1 / 0):
        for quando, fatti, fase in (("17:59", 0, "2026-11-18:giorno"), ("18:00", 0, "2026-11-18:sera")):
            log.clear()
            assert MD.aggiorna_statistiche(V, ["NUOVO"], ora(f"2026-11-18 {quando}"), log.append) == fatti and T["NUOVO"]["ctrl"] == fase and len(log) == 1
            assert T["NUOVO"]["prec"] == 9.0 and MD.aggiorna_statistiche(V, ["NUOVO"], ora(f"2026-11-18 {quando}"), log.append) == 0 and len(log) == 1
        assert MD.aggiorna_statistiche(V, ["MAI"], ora("2026-11-18 18:00"), log.append) == 0 and T["MAI"] == {"ctrl": "2026-11-18:sera"}
    giorni = [dt.date(2026, 11, 17) - dt.timedelta(days=i) for i in range(30)][::-1]
    A = {k: np.array([int(dt.datetime(g.year, g.month, g.day, 15, tzinfo=dt.timezone.utc).timestamp()) for g in giorni]) if k == "t" else np.full(30, 10.0) for k in "tohlcv"}
    def solo_titolo(sym, rng, passo, **k):
        if sym.startswith("^") or passo == "5m":
            raise RuntimeError("timed out")
        return A, {}
    with Sostituisci(MD, grafico=solo_titolo):
        assert MD.aggiorna_statistiche(V, ["NUOVO"], ora("2026-11-19 12:00"), log.append) == 1
        assert T["NUOVO"]["beta"] is None and "adv5" not in T["NUOVO"] and T["NUOVO"]["prec"] == 10.0


# ---------------------------------------------------------------- reti simulate: Yahoo, Finnhub, Telegram, errori

def test_barre_di_yahoo():
    """L'ultima barra provvisoria di Yahoo entra nella sua barra da 5 minuti; un titolo senza scambi oggi non è un errore."""
    t0 = int(ora("2026-12-22 09:00").timestamp())
    A = {"t": np.array([t0, t0 + 300, t0 + 535]), "o": np.array([10.0, 11.0, 11.8]), "h": np.array([11.0, 11.5, 11.8]),
         "l": np.array([9.9, 10.9, 11.8]), "c": np.array([11.0, 11.4, 11.8]), "v": np.array([5.0, 3.0, 0.0])}
    G = MD.in_griglia(A)
    assert {k: list(x) for k, x in G.items()} == {"t": [t0, t0 + 300], "o": [10.0, 11.0], "h": [11.0, 11.8], "l": [9.9, 10.9],
                                                  "c": [11.0, 11.8], "v": [5.0, 3.0]}
    solo = {k: x[2:] for k, x in A.items()}                                # primo scambio di un intervallo nuovo
    assert list(MD.in_griglia(solo)["t"]) == [t0 + 300] and MD.in_griglia(G) is G

    def yahoo(righe):
        """Risposta di Yahoo con queste barre: (secondi dall'apertura, prezzo, volume)."""
        res = {"meta": {"regularMarketTime": t0, "exchangeTimezoneName": "Europe/Berlin"}, "indicators": {"quote": [{}]}}
        if righe:
            res["timestamp"] = [t0 + x[0] for x in righe]
            res["indicators"]["quote"] = [dict({k: [x[1] for x in righe] for k in ("open", "high", "low", "close")}, volume=[x[2] for x in righe])]
        return lambda *a, **k: json.dumps({"chart": {"result": [res]}}).encode()
    with Sostituisci(MD, http=yahoo([(0, 10.0, 7), (300, 11.0, 4), (490, 11.2, 0)])):
        B, _ = MD.carica5("PROVA.DE", adesso=t0 + 500)
        assert list(B["t"]) == [t0, t0 + 300] and B["c"][-1] == 11.2
    with Sostituisci(MD, http=yahoo([(300, 11.0, 9), (600, 11.5, 2), (720, 11.6, 0)])):     # cinque minuti dopo: nessuna barra di troppo
        B, _ = MD.carica5("PROVA.DE", adesso=t0 + 730)
        assert list(B["t"]) == [t0, t0 + 300, t0 + 600] and list(B["v"]) == [7, 9, 2] and B["c"][-1] == 11.6
    with Sostituisci(MD, http=yahoo([])):                                  # nessuno scambio oggi: resta lo storico
        assert len(MD.carica5("PROVA.DE", adesso=t0 + 86400)[0]["t"]) == 3
        A, meta = MD.grafico("PROVA.DE", "1d", "5m")
        assert not len(A["t"]) and MD.statistiche(A, meta, dt.date(2026, 12, 22)) is None


def test_barre_mancanti_nelle_mezze_sedute():
    """Il 24/12/2026 (New York chiude alle 13:00) Yahoo con range= si fermava al giorno prima: le barre di oggi si chiedono con le date esatte."""
    ny = lambda g, h, m=0: int(dt.datetime(2026, 12, g, h, m, tzinfo=MD.tz_di("STRC")).timestamp())
    viste = []

    def yahoo(vecchie, nuove, ufficiale, fuso="America/New_York"):
        """Con range= le barre vecchie, con le date quelle nuove (None: la richiesta fallisce); una barra è (ora, prezzo, volume)."""
        def http(url, **k):
            viste.append(url)
            date = "period1=" in url
            if date and nuove is None:
                raise OSError("Data doesn't exist")
            b = nuove if date else vecchie
            q = dict({k: [x[1] for x in b] for k in ("open", "high", "low", "close")}, volume=[x[2] for x in b])
            return json.dumps({"chart": {"result": [{"timestamp": [x[0] for x in b], "indicators": {"quote": [q]}, "meta": {
                "regularMarketTime": ufficiale + 60 * date, "regularMarketPrice": 101.5 if date else 101.0, "exchangeTimezoneName": fuso}}]}}).encode()
        viste.clear()
        return http

    ieri = [(ny(23, 9, 30) + 300 * i, 100.0, 10) for i in range(78)]
    oggi = [(ny(24, 9, 30) + 300 * i, 101.0, 10) for i in range(6)]
    with Sostituisci(MD, http=yahoo(ieri, ieri[-3:] + oggi, ny(24, 10, 1))):
        A, meta = MD.grafico("STRC", "1d", "5m")
        assert list(A["t"]) == [x[0] for x in ieri + oggi] and A["c"][-1] == A["h"][-1] == 101.0 and A["v"].sum() == 840
        assert (meta["regularMarketPrice"], meta["regularMarketTime"]) == (101.5, ny(24, 10, 2))
        assert len(viste) == 2 and "range=1d" in viste[0] and f"?period1={ieri[-1][0] + 1}&period2=" in viste[1] and "range=" not in viste[1], viste
        viste.clear()
        assert len(MD.grafico("STRC", (ny(23, 0), ny(24, 11)), "5m")[0]["t"]) == 9 and len(viste) == 1        # con le date già esatte, una richiesta sola
    with Sostituisci(MD, http=yahoo([], ieri, ny(24, 10, 1))):                      # un periodo passato, chiesto con le date: niente barre dopo
        assert len(MD.grafico("STRC", (ny(23, 0), ny(23, 17)), "5m")[0]["t"]) == 78 and len(viste) == 1
    with Sostituisci(MD, http=yahoo(ieri, None, ny(24, 10, 1))):                    # la seconda richiesta fallisce: restano le barre di prima
        assert len(MD.grafico("STRC", "1d", "5m")[0]["t"]) == 78 and len(viste) == 2
    with Sostituisci(MD, http=yahoo(ieri, oggi, ny(23, 16))):                       # seduta normale già finita
        assert len(MD.grafico("STRC", "1d", "5m")[0]["t"]) == 78 and len(viste) == 1
    with Sostituisci(MD, http=yahoo([], oggi, ny(24, 10, 1))):                      # un titolo senza nessuna barra
        assert not len(MD.grafico("STRC", "1d", "5m")[0]["t"]) and len(viste) == 1
    giorni = [(ny(g, 9, 30), 100.0, 10) for g in (22, 23)]
    with Sostituisci(MD, http=yahoo(giorni, [(ny(24, 9, 30), 101.0, 10)], ny(24, 10, 1))):      # anche la candela del giorno
        assert list(MD.grafico("STRC", "6mo", "1d")[0]["c"]) == [100.0, 100.0, 101.0] and len(viste) == 2
    with Sostituisci(MD, http=yahoo(giorni, [], ny(23, 16))):
        assert len(MD.grafico("STRC", "6mo", "1d")[0]["c"]) == 2 and len(viste) == 1
    notte = int(ora("2026-12-24 01:00").timestamp())                                # le valute: la candela di oggi parte a mezzanotte di Londra
    with Sostituisci(MD, http=yahoo([(notte - 86400, 1.0, 0), (notte, 1.0, 0)], [(notte + 50000, 1.0, 0)], notte + 85000, "Europe/London")):
        assert len(MD.grafico("EURUSD=X", "6mo", "1d")[0]["c"]) == 2 and len(viste) == 1
    with Sostituisci(MD, http=yahoo([(ny(23, 9, 30), 100.0, 10)], oggi, ny(23, 13, 29))):       # un titolo che oggi ha scambiato solo all'apertura
        assert len(MD.grafico("STRC", "1d", "5m")[0]["t"]) == 1 and len(viste) == 1


def test_volumi_sbagliati_di_yahoo():
    """In qualche barra Yahoo scrive il volume di tutta la giornata: torna al volume delle vicine. Gli scambi veri di grossa taglia restano."""
    t0 = int(ora("2026-12-22 15:30").timestamp())
    vero = [9000.0] + [1000.0 + 10 * (i % 7) for i in range(1, 60)]

    def sedute(*liste):
        """Barre a 5 minuti di più sedute, l'ultima oggi: una lista di volumi per seduta."""
        t = [t0 - 86400 * (len(liste) - 1 - n) + 300 * i for n, x in enumerate(liste) for i in range(len(x))]
        return dict({k: np.ones(len(t)) for k in "ohlc"}, t=np.array(t, dtype=np.int64), v=np.array([y for x in liste for y in x], dtype=float))

    def con(base, **sbagliate):
        return [sbagliate.get(f"b{i}", x) for i, x in enumerate(base)]

    def meta(volume, dopo=59 * 300 + 60):
        return {"regularMarketVolume": volume, "regularMarketTime": t0 + dopo}

    def fino(base, i):
        return sum(base[:i + 1])
    sana = sedute(vero, vero)
    for m in (None, {}, meta(sum(vero)), meta(sum(vero) * 2)):             # in Europa quello ufficiale è il doppio: comprende le aste
        assert MD.volumi_puliti(sana, m) is sana and MD.volumi_puliti(sana, m, stima=True) is sana
    assert not MD.volume_dubbio(sana)

    # nella seduta in corso, con il volume ufficiale: ogni barra che vale quanto tutta la giornata fino a lì torna normale
    storta = con(vero, b2=fino(vero, 2), b12=fino(vero, 12), b30=2 * fino(vero, 30), b59=fino(vero, 59))
    A = sedute(vero, storta)
    for ufficiale in (sum(vero), sum(vero) * 1.04):
        P = MD.volumi_puliti(A, meta(ufficiale))
        oggi = list(P["v"][60:])
        assert P is not A and list(P["v"][:60]) == vero and [i for i in range(60) if abs(oggi[i] - vero[i]) > 60] == [] and abs(sum(oggi) / sum(vero) - 1) < 0.01, oggi
        assert MD.volumi_puliti(P, meta(ufficiale)) is P and all(P[k] is A[k] for k in "tohlc") and A["v"][72] == fino(vero, 12)      # la seconda volta non cambia niente
    assert MD.volume_dubbio(A) and not MD.volume_dubbio(P)
    P = MD.volumi_puliti(sedute(con(vero, b33=fino(vero, 33))), meta(sum(vero)))
    assert P["v"][33] == 1025.0                                            # la mediana delle tre barre prima e delle tre dopo
    asta = sum(vero) + 60000                                               # in Europa la barra sbagliata comprende l'asta di apertura
    P = MD.volumi_puliti(sedute(con(vero, b40=fino(vero, 40) + 60000)), meta(asta))
    assert abs(P["v"][40] - vero[40]) <= 60

    # uno scambio vero, anche enorme, sta dentro il volume ufficiale: resta; senza quello ufficiale non si può sapere
    for i, q in ((20, 1.1), (20, 2.4), (45, 0.9), (20, 30.0), (1, 5.0)):
        blocco = con(vero, **{f"b{i}": round(q * fino(vero, i - 1))})
        A = sedute(vero, blocco)
        assert MD.volumi_puliti(A, meta(sum(blocco))) is A and MD.volumi_puliti(A, meta(sum(blocco) * 1.02)) is A and MD.volumi_puliti(A) is A, (i, q)
        S = MD.volumi_puliti(A, stima=True)
        assert (S is A) == (i < 6 or q > 2.5) and (S is A or abs(S["v"][60 + i] - vero[i]) <= 60), (i, q)
        assert MD.volume_dubbio(A) == (i >= 2)

    # la stima vale solo per l'ultima seduta, dopo la prima mezz'ora e per barre molto più grandi delle vicine
    for i in (5, 6, 7):
        A = sedute(con(vero, b30=fino(vero, 30)), con(vero, **{f"b{i}": fino(vero, i)}))
        S = MD.volumi_puliti(A, stima=True)
        assert (S is A) == (i < 6) and S["v"][30] == fino(vero, 30), i

    # dopo una barra a zero vale in ogni seduta, anche senza volume ufficiale; prima il volume mancava, dopo c'è tutto
    buco = con(vero, b29=0.0, b30=fino(vero, 30))
    P = MD.volumi_puliti(sedute(buco, vero))
    assert abs(P["v"][30] - vero[30]) <= 60 and P["v"][29] == 0 and list(P["v"][60:]) == vero
    for caso in (con(vero, b29=0.0), con(vero, b29=0.0, b30=round(0.7 * fino(vero, 28))), con(vero, b29=0.0, b31=fino(vero, 31)), [0.0] + vero[1:], [0.0, 0.0] + vero,
                 [1000.0, 0.0, 2400.0] + vero[3:]):                        # all'apertura barre così sono normali
        A = sedute(caso, vero)
        assert MD.volumi_puliti(A) is A, caso[28:33]

    # il volume ufficiale di un altro giorno non conta; se la somma resta troppo alta si riporta a quella ufficiale
    A = sedute(vero, con(vero, b30=fino(vero, 30)))
    for m in (meta(sum(vero), -3600), meta(sum(vero), 15 * 3600), meta(None), meta(0)):
        assert MD.volumi_puliti(A, m) is A, m
    parziale = sedute(vero, con(vero, b30=9000.0))                         # la barra ne vale 9, non tutta la giornata: non è riconoscibile
    P = MD.volumi_puliti(parziale, meta(sum(vero)))
    assert abs(P["v"][60:].sum() - sum(vero)) < 1e-6 and list(P["v"][:60]) == vero and abs(P["v"][90] / P["v"][91] - 9000 / vero[31]) < 1e-9
    assert MD.volumi_puliti(parziale, meta(sum(parziale["v"][60:]) / 1.02)) is parziale

    for A in (sedute([]), sedute([5.0]), sedute([0.0] * 10, [0.0] * 10)):
        assert MD.volumi_puliti(A, meta(100.0), stima=True) is A or A["v"].any(), A["v"]
        assert not MD.volume_dubbio(A)

    # dalla risposta di Yahoo al volume relativo
    def yahoo(*a, **k):
        q = dict({n: [10.0] * 60 for n in ("open", "high", "low", "close")}, volume=storta)
        return json.dumps({"chart": {"result": [{"meta": dict(meta(sum(vero)), regularMarketPrice=10.0), "timestamp": [t0 + 300 * i for i in range(60)],
                                                 "indicators": {"quote": [q]}}]}}).encode()
    with Sostituisci(MD, http=yahoo):
        assert abs(MD._da_grafico("PROVA")["volume"] / sum(vero) - 1) < 0.01 < sum(storta) / sum(vero) - 1
        assert list(MD.grafico("PROVA", "1d", "1h")[0]["v"]) == storta      # solo le barre a 5 minuti hanno questo difetto


def test_finnhub():
    """Senza chiave nessuna chiamata; 0 o errore sui titoli europei: vale Yahoo; prezzo distante da Yahoo: niente ingresso."""
    risposta = lambda url, **k: json.dumps({"c": 0 if "SAP" in url or "ENI" in url else 106.05, "t": 1766074500}).encode()          # noqa: E731
    log = []
    with Sostituisci(MD, http=risposta):
        assert MD.quote_vive(["AAPL", "SAP.DE"], log.append) == {} and log == []
        os.environ.update(FINNHUB_API_KEY="chiave-di-prova")
        try:
            assert MD.quota_finnhub("BRK-B") == {"prezzo": 106.05, "ts": 1766074500} and MD.quota_finnhub("SAP.DE") is None
            assert set(MD.quote_vive(["AAPL", "SAP.DE", "ENI.MI", "MSFT"], log.append)) == {"AAPL", "MSFT"}
            assert "Finnhub non copre i titoli europei: vale il prezzo di Yahoo, in ritardo di circa 15 minuti" in log
        finally:
            os.environ.pop("FINNHUB_API_KEY", None)
    T = int(ora(f"{GIORNO} 17:30").timestamp())
    vicino = caso("FORZA USA", live=True, meta={"regularMarketTime": T}, quota={"prezzo": 106.05, "ts": T - 20})
    assert vicino["fonte_prezzo"] == "Finnhub" and vicino["prezzo"] == 106.05
    lontano = caso("FORZA USA", live=True, meta={"regularMarketTime": T}, quota={"prezzo": 112.0, "ts": T - 20})
    assert not lontano["segnale"] and any("Finnhub" in z for z in lontano["blocchi"]), lontano["blocchi"]


def test_telegram():
    """Il token non finisce mai nei log, i messaggi lunghi si dividono, un errore non ferma il bot."""
    righe, inviati = [], []
    testo = f"{NT.SERVIZIO}\n" + "\n".join(["riga " * 20] * 60)

    class Risposta:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"ok": true}'

    def rifiuta(req, timeout=0):
        raise RuntimeError("HTTP Error 401 https://api.telegram.org/bot123:abc/sendMessage")
    os.environ.pop("BOT_DRY", None)
    vecchio = NT.urllib.request.urlopen
    try:
        assert NT.invia(testo, log=righe.append) and "non configurato" in righe[0]
        os.environ.update(TELEGRAM_BOT_TOKEN="123:abc", TELEGRAM_CHAT_ID="42")
        NT.urllib.request.urlopen = lambda req, timeout=0: inviati.append(req) or Risposta()
        assert NT.invia(testo, log=righe.append) and len(inviati) == len(NT.parti(testo)) >= 2
        NT.urllib.request.urlopen = rifiuta
        with Sostituisci(NT.time, sleep=SILENZIO):
            assert NT.invia(testo, log=righe.append) is False and "123:abc" not in " ".join(righe)
    finally:
        NT.urllib.request.urlopen = vecchio
        os.environ.update(BOT_DRY="1")
        for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
            os.environ.pop(k, None)


def test_errori_di_telegram():
    """429, 5xx e rete lenta si riprovano dopo la giusta attesa, al massimo tre volte; gli altri errori no."""
    attese, log, coda = [], [], []

    def rete(req, timeout=0):
        x = coda.pop(0)
        if isinstance(x, Exception):
            raise x
        return io.BytesIO(x)
    errore = lambda codice, corpo=b"": urllib.error.HTTPError("https://api.telegram.org/x", codice, "errore", None, io.BytesIO(corpo))          # noqa: E731
    troppi = lambda s: errore(429, json.dumps({"parameters": {"retry_after": s}}).encode())          # noqa: E731
    bene, vecchio = b'{"ok": true}', NT.urllib.request.urlopen
    casi = [([bene], True, [], None), ([b'{"ok": false}'], False, [], "Telegram: risposta senza conferma di invio"),
            ([troppi(7), bene], True, [7], None), ([troppi(0), troppi(100), bene], True, [1, 30], None), ([errore(429, b"?"), bene], True, [5], None),
            ([troppi(1), troppi(2), troppi(3)], False, [1, 2], "Telegram: errore HTTP 429"),
            ([errore(500), errore(599), bene], True, [2, 4], None), ([errore(502) for _ in range(3)], False, [2, 4], "Telegram: errore HTTP 502"),
            ([errore(499)], False, [], "Telegram: errore HTTP 499"), ([errore(600)], False, [], "Telegram: errore HTTP 600"),
            *[([errore(c)], False, [], f"Telegram: errore HTTP {c} (token o chat non validi?)") for c in (400, 401, 403, 404)],
            ([TimeoutError(), bene], True, [2], None), ([TimeoutError()] * 3, False, [2, 4], "Telegram: invio non riuscito (TimeoutError)")]
    try:
        NT.urllib.request.urlopen = rete
        with Sostituisci(NT.time, sleep=attese.append):
            for risposte, riuscito, pause, riga in casi:
                coda[:], attese[:], log[:] = risposte, [], []
                assert NT._invia_parte("123:abc", "42", "testo", log.append) is riuscito and attese == pause and coda == [], (risposte, attese, log)
                assert log == ([riga] if riga else [])
    finally:
        NT.urllib.request.urlopen = vecchio


def test_messaggi_lunghi():
    """Si va a capo solo quando serve; ogni parte dopo la prima ripete l'etichetta e nessuna supera il limite."""
    assert NT.parti("") == NT.parti(None) == [""] and NT.parti("ab\ncd", 5) == ["ab\ncd"] and NT.parti("ab\ncd\nef", 5) == ["ab\ncd", "ef"]
    assert NT.parti("ab\ncd\nef", 4) == ["ab", "cd", "ef"] and NT.parti("abcdefghij\nkl", 4) == ["abcd", "efgh", "ij", "kl"]
    assert NT.parti("ab\nabcdefgh", 5) == ["ab", "abcde", "fgh"] and NT.parti("abcdefghij\nkl", 5) == ["abcde", "fghij", "kl"]
    testo = NT.SERVIZIO + "\n" + "\n".join(f"{i:03d} " + "x" * 46 for i in range(200))
    p, testa = NT.parti(testo), NT.SERVIZIO + " (continua)\n"
    assert len(p) == 3 and all(NT.LIMITE - 60 - len(testa) < len(x) <= NT.LIMITE for x in p[:2]) and p[0].startswith(NT.SERVIZIO + "\n000 ")
    assert all(x.startswith(testa) for x in p[1:]) and "\n".join([p[0]] + [x[len(testa):] for x in p[1:]]) == testo


class Chat:
    """Un Telegram finto: consegna i messaggi scritti al bot, come getUpdates, e tiene le risposte."""

    def __init__(self):
        self.coda, self.risposte, self.chieste, self.guasto, self.sordo = [], [], [], None, False

    def scrivi(self, numero, testo, quando, chat=42):
        self.coda.append({"update_id": numero, "message": {"date": int(ora(quando).timestamp()), "chat": {"id": chat}, "text": testo}})

    def __call__(self, req, timeout=0):
        dati = dict(urllib.parse.parse_qsl(req.data.decode()))
        if req.full_url == "https://api.telegram.org/bot123:abc/sendMessage":
            assert dati["chat_id"] == "42"
            if self.sordo:
                raise RuntimeError("https://api.telegram.org/bot123:abc/sendMessage")
            self.risposte.append(dati["text"])
            return io.BytesIO(b'{"ok": true}')
        assert req.full_url == "https://api.telegram.org/bot123:abc/getUpdates"
        self.chieste.append(dati)
        if self.guasto:
            raise self.guasto
        return io.BytesIO(json.dumps({"ok": True, "result": [u for u in self.coda if u["update_id"] >= int(dati.get("offset") or 0)]}).encode())

    def __enter__(self):
        azzera_memoria()
        os.environ.pop("BOT_DRY", None)
        os.environ.update(TELEGRAM_BOT_TOKEN="123:abc", TELEGRAM_CHAT_ID="42")
        self.vero, NT.urllib.request.urlopen = NT.urllib.request.urlopen, self
        return self

    def __exit__(self, *_):
        NT.urllib.request.urlopen = self.vero
        os.environ.update(BOT_DRY="1")
        for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
            os.environ.pop(k, None)
        azzera_memoria()


def test_comandi_telegram():
    """/occasioni, /stato, /pausa e /riprendi: solo dalla mia chat, una risposta sola per comando, con la memoria in bot_state.json."""
    assert [NT.comando_di(t) for t in ("/stato", "stato", " /STATO@il_mio_bot adesso", "/pausa", "Riprendi", "/riprendi", "/start", "/pippo", "ciao", "", None, "la /pausa")] == [
        "stato", "stato", "stato", "pausa", "riprendi", "riprendi", "aiuto", "aiuto", None, None, None, None]
    log, quando = [], lambda s: ora(f"2026-11-18 {s}")          # noqa: E731
    giro = lambda s: NT.ascolta(quando(s), log.append)          # noqa: E731
    with Chat() as C, Sostituisci(MD, prezzo_vivo=lambda *a: None):
        assert giro("09:00") is False and C.risposte == [] and CE.memoria() == CE.MEMORIA_VUOTA and "offset" not in C.chieste[-1]
        C.scrivi(700, "/start", "2026-11-18 08:59")                      # la prima cosa che si scrive a un bot nuovo
        assert giro("09:05") is True and len(C.risposte) == 1 and C.risposte[0].startswith(NT.SERVIZIO + " -> COMANDI\nComandi: /occasioni (il mercato di adesso, idee LONG e SHORT), /stato (")
        assert CE.memoria()["ultimo_update_id"] == 700 and CE.memoria()["ultimo_comando"] == quando("08:59").timestamp()
        assert giro("09:10") is False and len(C.risposte) == 1 and C.chieste[-1]["offset"] == "701"          # già letto: nessuna seconda risposta
        # la chat di un altro e i messaggi che non sono comandi: letti e basta
        C.scrivi(701, "/pausa", "2026-11-18 09:11", chat=99)
        C.scrivi(702, "ciao bot", "2026-11-18 09:12")
        C.coda.append({"update_id": 703, "edited_message": {}})
        assert giro("09:15") is True and len(C.risposte) == 1 and CE.memoria()["paused"] is False and CE.memoria()["ultimo_update_id"] == 703
        # la pausa resta finché non arriva /riprendi, anche se il comando si ripete
        C.scrivi(704, "/pausa", "2026-11-18 09:16")
        assert giro("09:20") and CE.memoria()["paused"] is True and CE.memoria()["in_pausa_dal"] == "2026-11-18T09:20"
        assert C.risposte[1].startswith(NT.INTRADAY + " -> SEGNALI IN PAUSA\nNiente nuovi segnali intraday, niente avvisi su crolli e salite e niente Quadro del mercato, dal 18/11/2026 alle 09:20 e finché non scrivi /riprendi. /occasioni funziona lo stesso.")
        C.scrivi(705, "pausa", "2026-11-19 10:00")
        assert NT.ascolta(ora("2026-11-19 10:05"), log.append) and CE.memoria()["in_pausa_dal"] == "2026-11-18T09:20" and "dal 18/11/2026 alle 09:20" in C.risposte[2]
        C.scrivi(706, "/riprendi", "2026-11-19 10:06")
        assert NT.ascolta(ora("2026-11-19 10:10"), log.append) and CE.memoria()["paused"] is False and CE.memoria()["in_pausa_dal"] is None
        assert C.risposte[3].startswith(NT.INTRADAY + " -> SEGNALI ATTIVI") and "Erano in pausa dal 18/11/2026 alle 09:20" in C.risposte[3]
        C.scrivi(707, "/riprendi", "2026-11-19 10:11")
        assert NT.ascolta(ora("2026-11-19 10:15"), log.append) and "erano già attivi" in C.risposte[4]
        # più comandi insieme: tra pausa e riprendi vale l'ultimo, i doppi hanno una risposta sola
        for n, t in ((708, "/riprendi"), (709, "/stato"), (710, "/pausa"), (711, "/stato"), (712, "/aiuto")):
            C.scrivi(n, t, "2026-11-19 11:00")
        assert NT.ascolta(ora("2026-11-19 11:05"), log.append) and CE.memoria()["paused"] is True and len(C.risposte) == 8
        assert [t.split("\n")[0].split("-> ")[1] for t in C.risposte[5:]] == ["SEGNALI IN PAUSA", "STATO DEL PORTAFOGLIO", "COMANDI"]
        assert "SEGNALI INTRADAY: in pausa dal 19/11/2026 alle 11:05, scrivi /riprendi per riattivarli" in C.risposte[6]
        C.scrivi(713, "/pausa", "2026-11-19 11:06")
        C.scrivi(714, "/riprendi", "2026-11-19 11:07")
        assert NT.ascolta(ora("2026-11-19 11:10"), log.append) and CE.memoria()["paused"] is False and len(C.risposte) == 9
        # la risposta non parte: la pausa vale lo stesso e al giro dopo si risponde
        C.sordo = True
        C.scrivi(715, "/pausa", "2026-11-19 12:00")
        with Sostituisci(NT.time, sleep=SILENZIO):
            assert NT.ascolta(ora("2026-11-19 12:05"), log.append) and CE.memoria()["paused"] is True and CE.memoria()["ultimo_update_id"] == 714
        C.sordo = False
        assert NT.ascolta(ora("2026-11-19 12:10"), log.append) and C.risposte[9].startswith(NT.INTRADAY + " -> SEGNALI IN PAUSA") and CE.memoria()["ultimo_update_id"] == 715
        assert CE.memoria()["in_pausa_dal"] == "2026-11-19T12:05"
        # dopo una settimana di silenzio Telegram può ripartire da numeri più bassi: allora conta l'ora del messaggio
        C.coda = [u for u in C.coda if u["update_id"] == 715]
        C.scrivi(20, "/riprendi", "2026-11-26 09:00")
        assert NT.ascolta(ora("2026-11-26 09:05"), log.append) and "offset" not in C.chieste[-1] and CE.memoria()["paused"] is False and len(C.risposte) == 11
        C.coda = C.coda[1:]
        assert CE.memoria()["ultimo_update_id"] == 20 and NT.ascolta(ora("2026-11-26 09:10"), log.append) is False
        # rete o Telegram non disponibili: il giro va avanti, il token non finisce nei log
        for guasto in (urllib.error.HTTPError("https://api.telegram.org/bot123:abc/getUpdates", 409, "Conflict", None, None), RuntimeError("bot123:abc")):
            C.guasto = guasto
            assert NT.ascolta(ora("2026-11-26 09:15"), log.append) is False and "comandi non letti" in log[-1]
        assert "409" in " ".join(log) and "123:abc" not in " ".join(log)
        quante = len(C.chieste)
        os.environ["BOT_DRY"] = "1"                                        # a secco o senza chiavi non si chiede niente
        assert NT.ascolta(ora("2026-11-26 09:20"), log.append) is False
        os.environ.pop("BOT_DRY")
        os.environ.pop("TELEGRAM_CHAT_ID")
        assert NT.ascolta(ora("2026-11-26 09:20"), log.append) is False and len(C.chieste) == quante


def test_risposta_a_stato():
    """/stato: saldo del conto di prova e investimenti attivi ai prezzi di adesso; se Yahoo non risponde, quelli dell'ultimo controllo."""
    P = PP.carica(dt.date(2026, 11, 2))
    a = posizione(ultimo_prezzo=104.0, cambio_ultimo=1.05, rend_pct=3.8, rend_eur_pct=3.8, risultato_eur=57.0)
    b = posizione(ticker="EURO.DE", nome="Euro AG", mercato="EU", valuta="EUR", prezzo_ingresso=50.0, prezzo_ingresso_eur=50.0, cambio_ingresso=None, stop=46.0, sma50=46.5,
                  target=58.0, massimo=50.0, ultimo_prezzo=50.0, importo_eur=1000.0, rend_pct=-0.2, rend_eur_pct=-0.2, risultato_eur=-2.0)
    PP.compra(P, a)
    PP.compra(P, b)
    prezzi = {"AZIONE": 110.0, "EURO.DE": 49.0, MD.CAMBIO_EURUSD: 1.10}

    def rispondi(manca=(), **vivi):
        azzera_memoria()
        S = dict(IE.carica(), attivi=[dict(a), dict(b)], cambio=dict(FX, ts=int(ora("2026-11-17 18:30").timestamp())), zone=ZONE,
                 in_attesa=[{"ticker": "NVDA", "nome": "NVIDIA", "paese": "Stati Uniti", "tipo": "balzo", "dalle": "2026-11-18T16:45"}])
        IE.salva(S)
        PP.salva(P)
        prima = open(CE.percorso(CE.INVESTIMENTI), encoding="utf-8").read()
        q = {k: {"valore": v, "ts": int(ora("2026-11-18 11:59").timestamp()), "fonte": "Yahoo"} for k, v in dict(prezzi, **vivi).items() if k not in manca}
        with Sostituisci(MD, prezzo_vivo=lambda s, *x: q.get(s)):
            t = NT._risposta_stato(ora("2026-11-18 12:00"), CE.memoria(), SILENZIO)
        assert open(CE.percorso(CE.INVESTIMENTI), encoding="utf-8").read() == prima          # rispondere non cambia il portafoglio
        return t
    t = rispondi()
    rend_a = (110 / 1.10 / 95.2381 - 1) * 100 - 0.2
    ris_a, ris_b = round(15 * round(rend_a, 3), 2), -22.0
    saldo = 10000 + ris_a + ris_b
    righe = t.split("\n")
    assert righe[0] == NT.LUNGO + " -> STATO DEL PORTAFOGLIO" and righe[1] == "Mercoledì 18/11/2026 ore 12:00"
    assert righe[2] == f"Conto di prova: {NT.euro(saldo, False, 2)}, {NT.pct((saldo / 10000 - 1) * 100)} dai €10.000 virtuali del 02/11/2026", righe[2]
    assert "INVESTIMENTI ATTIVI: 2 su 5, rendimenti con cambio e costi compresi, senza dividendi e tasse" in t
    assert f"1. AZIONE · Azione Inc.: {NT.pct(rend_a)} in euro ({NT.euro(ris_a)}). Comprata il 02/11/2026 a $100,00, ora $110,00 (~€100,00)" in t, t
    assert "2. EURO.DE · Euro AG: −2,20% in euro (−€22). Comprata il 02/11/2026 a €50,00, ora €49,00. Si vende se chiude sotto €46,50" in t
    assert "DOVE È FERMO (indice sotto): S&P 500 −0,91% dal 10/11, Hang Seng −9,90% dal 10/11" in t and "SEGNALI INTRADAY: attivi, oggi 0 inviati e 0 ancora aperti" in t
    assert "dalle 16:45 del 18/11" in t and "Euro al cambio EUR/USD 1,1000" in t and t.endswith(NT.AVVERTENZA)
    fermo = rispondi(manca=("AZIONE", "EURO.DE"))                         # niente prezzi nuovi: i valori dell'ultimo controllo
    assert "1. AZIONE · Azione Inc.: +3,80% in euro (+€57)" in fermo and "2. EURO.DE · Euro AG: −0,20% in euro (−€2)" in fermo
    assert "1. AZIONE · Azione Inc.: +3,80% in euro (+€57)" in rispondi(AZIONE=55.0)            # prezzo dimezzato di colpo: uno split, non un crollo
    vecchio = rispondi(manca=(MD.CAMBIO_EURUSD,))                         # il cambio dell'ultimo controllo, di ieri sera
    assert "Euro al cambio EUR/USD 1,0500" in vecchio and "ora $110,00 (~€104,76)" in vecchio
    a["ultimo_prezzo"] = 180.0                                             # il salto si misura dall'ultimo prezzo; comprata stasera, da quello di acquisto
    assert "ora $170,00" in rispondi(AZIONE=170.0) and "ora $110,00" not in rispondi(AZIONE=110.0)
    del a["ultimo_prezzo"]
    assert "ora $110,00" in rispondi(AZIONE=110.0) and "ora $170,00" not in rispondi(AZIONE=170.0)
    # Londra: Yahoo dà i pence e la posizione è in sterline; il cambio della sterlina si chiede solo se serve
    a.update(ticker="SHEL.L", valuta="GBP", scala=100, prezzo_ingresso=25.0, prezzo_ingresso_eur=30.0, ultimo_prezzo=25.0, stop=23.0, sma50=23.0, target=29.0, massimo=25.0, costo_pct=0.6)
    t = rispondi(**{"SHEL.L": 2600.0, "EURGBP=X": 0.8})
    assert f"1. SHEL.L · Azione Inc.: {NT.pct((26 / 0.8 / 30 - 1) * 100 - 0.6)} in euro" in t and "ora 26,00 GBP (~€32,50)" in t, t
    assert "1. SHEL.L · Azione Inc.: " in rispondi(**{"SHEL.L": 2600.0}) and "ora 26,00 GBP" not in rispondi(**{"SHEL.L": 2600.0})          # senza cambio: l'ultimo controllo
    azzera_memoria()


def test_comandi_prima_delle_dipendenze():
    """I comandi si leggono nel primo passo del workflow, quando numpy, pandas e yfinance non sono ancora installati."""
    codice = """
import io, json, sys, urllib.request
for m in ("numpy", "pandas", "yfinance", "requests"):
    sys.modules[m] = None                                   # da qui importarli è un errore
risposte = []
def finta(req, timeout=0):
    url = req if isinstance(req, str) else req.full_url
    if url.endswith("/getUpdates"):
        return io.BytesIO(json.dumps({"ok": True, "result": [{"update_id": 5, "message": {"date": 1794999000, "chat": {"id": 42}, "text": "/stato"}}]}).encode())
    if url.endswith("/sendMessage"):
        risposte.append(dict(urllib.parse.parse_qsl(req.data.decode()))["text"])
        return io.BytesIO(b'{"ok": true}')
    return io.BytesIO(json.dumps({"chart": {"result": [{"meta": {"regularMarketPrice": 1.05, "regularMarketTime": 1794999000}}]}}).encode())
urllib.request.urlopen = finta
import cloud_entrypoint as CE, notifier as NT
CE.scrivi_json(CE.INVESTIMENTI, {"attivi": [json.loads(sys.argv[1])]})
assert NT.ascolta(CE.dt.datetime(2026, 11, 18, 12, 0, tzinfo=CE.ROME)) is True
assert len(risposte) == 1 and "STATO DEL PORTAFOGLIO" in risposte[0] and "AZIONE" in risposte[0], risposte
print("risposto")
"""
    amb = {k: v for k, v in os.environ.items() if k != "BOT_DRY"}
    amb.update(TELEGRAM_BOT_TOKEN="123:abc", TELEGRAM_CHAT_ID="42", BOT_MEMORIA=tempfile.mkdtemp(dir=MEMORIA), PYTHONPATH=HERE)
    p = subprocess.run([sys.executable, "-c", codice, json.dumps(posizione(ultimo_prezzo=1.05, prezzo_ingresso=1.0, rend_eur_pct=1.0, risultato_eur=1.0))], env=amb,
                       cwd=MEMORIA, capture_output=True, text=True, timeout=60)
    assert p.returncode == 0 and p.stdout.strip().endswith("risposto"), p.stderr[-2000:]


def test_rete_assente():
    """Senza rete nessun blocco: errore nel log, un solo avviso dopo tre giri, e il controllo degli investimenti si riprova."""
    def guasto(*a, **k):
        raise RuntimeError("rete assente (prova)")
    azzera_memoria()
    righe = []
    with Sostituisci(MD, **{n: guasto for n in ("grafico", "http", "screener_usa", "screener_eurozona", "stato_oggi_vivo")}):
        for minuti in ("10:30", "10:35", "10:40"):                         # dentro la finestra del primo Quadro del mercato
            assert SE.esegui_scansione(ora(f"2026-12-18 {minuti}"), log=righe.append) == 1
        st = NT.carica_stato(dt.date(2026, 12, 18))
        assert st["errori_consecutivi"] == 3 and sum(t.startswith(NT.SERVIZIO) for t in messaggi(righe)) == len(messaggi(righe)) == 1
        assert st["quadri"] == {} and st["ultima_scansione"] is None
        assert CE.esegui(["investimenti"], ora("2026-12-18 18:30"), False) == 1 and IE.carica()["ultimo_controllo"] is None
    azzera_memoria()


# ---------------------------------------------------------------- la staffetta che avvia il bot

def test_staffetta_orari():
    for quando, minuti in (("2026-12-23 07:59", 60), ("2026-12-23 08:00", 5), ("2026-12-23 22:50", 5), ("2026-12-23 22:51", 60), ("2026-12-24 14:30", 60),
                           ("2026-12-30 16:00", 5), ("2026-12-31 16:00", 60), ("2026-12-25 12:00", 60), ("2026-12-26 12:00", 60), ("2026-12-27 16:54", 60), ("2026-12-27 16:55", 5),
                           ("2026-12-27 18:20", 5), ("2026-12-27 18:21", 60), ("2027-01-18 08:00", 5)):          # 18/01: chiusa solo New York
        assert ST.ATTESE[ST.prossima_attesa(ora(quando))] == minuti, quando
    # tre settimane di passaggi, da qualunque minuto si parta e a cavallo dell'ora legale: nessuna ora di lavoro resta scoperta
    for partenza in ("2026-12-19 00:00", "2026-12-21 07:47", "2027-03-20 03:33"):
        t, fine = ora(partenza).astimezone(dt.timezone.utc), ora(partenza).astimezone(dt.timezone.utc) + dt.timedelta(days=21)
        passaggi = []
        while t < fine:
            passaggi.append(t)
            t += dt.timedelta(minutes=ST.ATTESE[ST.prossima_attesa(t.astimezone(R))], seconds=20)
        for g in range(1, 20):
            giorno = ora(partenza).date() + dt.timedelta(days=g)
            ore = ST.lavoro(giorno)
            dentro = [p for p in passaggi if ore and ore[0] <= p <= ore[1]]
            if ore:
                assert (dentro[0] - ore[0]).total_seconds() < 330 and (ore[1] - dentro[-1]).total_seconds() < 330, giorno
                assert max((b - a).total_seconds() for a, b in zip(dentro, dentro[1:])) == 320, giorno
            assert sum(p.astimezone(R).date() == giorno for p in passaggi) < 200, giorno


def staffetta(altre=(), stato="active", guasti=(), adesso=None, torna=None, bloccati=0, **ambiente):
    """Un passaggio con un GitHub finto: (continua, avvii chiesti, secondi aspettati, log). altre: (id, titolo, stato, minuti fa).
    I passaggi prenotati aspettano il loro orario, tranne i primi `bloccati`: restano in coda, con o senza il titolo."""
    adesso, avvii, dormite, log, prima = adesso or ora("2026-12-23 11:00").timestamp(), [], [], [], dict(os.environ)
    altre, bloccati = list(altre), [bloccati]
    if ambiente.get("GITHUB_RUN_ID") != "controlla":                                                           # nell'elenco c'è anche lui
        altre.append((500, f"Staffetta {ambiente.get('CATENA', '')}".strip(), "in_progress", 5))

    def github(metodo, percorso, corpo=None):
        nome = percorso.split("/")[2].split("?")[0]
        if (metodo, nome) in guasti and (torna is None or sum(dormite) < torna):
            raise urllib.error.URLError("prova")
        if metodo == "POST":
            assert percorso.endswith("/dispatches") and corpo["ref"] == "main"
            if nome == "staffetta.yml" and corpo["inputs"]:
                bloccati[0] -= 1
                titolo = "Staffetta" if bloccati[0] > 0 and bloccati[0] % 2 else f"Staffetta {corpo['inputs']['catena']}"
                altre.append((600 + len(altre), titolo, "queued" if bloccati[0] >= 0 else "waiting", 0))
            return avvii.append((nome, corpo["inputs"])) or {}
        if percorso.endswith("/runs?per_page=50"):
            return {"workflow_runs": [{"id": i, "display_title": t, "status": s, "created_at":
                                       dt.datetime.fromtimestamp(adesso - 60 * m, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")} for i, t, s, m in altre]}
        return {"state": stato}
    os.environ.update({"GITHUB_RUN_ID": "500", "GITHUB_REF_NAME": "main", **ambiente})
    try:
        with Sostituisci(ST, github=github):
            if ambiente.get("GITHUB_RUN_ID") == "controlla":
                return ST.controlla(lambda: adesso, log.append), avvii, dormite, " ".join(log)
            return ST.passaggio(lambda: adesso + sum(dormite), dormite.append, log.append), avvii, dormite, " ".join(log)
    finally:
        os.environ.clear()
        os.environ.update(prima)


def test_staffetta_passaggio():
    t = int(ora("2026-12-23 11:00").timestamp())
    bot = ("auto_trading.yml", {"azione": "auto", "automatico": "true"})
    def dopo(catena, attesa="attesa-5-minuti", dalle=t):  # noqa: E306
        return ("staffetta.yml", {"attesa": attesa, "dalle": str(dalle), "catena": str(catena)})
    visto = [ST.PARTENZA]                                                                                     # il controllo del passaggio prenotato
    assert staffetta()[:3] == (True, [dopo(500), bot], visto)                                                 # il primo passaggio non aspetta
    assert staffetta(CATENA="300", ATTESA="attesa-5-minuti", DALLE=str(t - 305))[:3] == (True, [dopo(300), bot], visto)
    assert staffetta(adesso=ora("2026-12-23 23:00").timestamp())[1][0] == dopo(500, "attesa-60-minuti", int(ora("2026-12-23 23:00").timestamp()))
    # più staffette insieme: resta quella più vecchia; dentro la stessa, il giro più nuovo
    for altre, continua in (([(400, "Staffetta", "waiting", 3)], False), ([(600, "Staffetta 400", "in_progress", 3)], False), ([(600, "Staffetta 550", "queued", 1)], True),
                            ([(400, "Staffetta", "queued", 9)], False), ([(400, "Staffetta", "queued", 11)], True), ([(400, "Staffetta", "in_progress", 11)], False),
                            ([(400, "Staffetta", "completed", 3)], True), ([(400, "Staffetta", "waiting", 121)], True), ([(500, "Staffetta", "in_progress", 0)], True)):
        assert staffetta(altre)[:2] == (continua, [dopo(500), bot] if continua else []), altre
    for giro, continua in ((501, False), (499, True)):
        assert staffetta([(giro, "Staffetta 300", "waiting", 1)], CATENA="300", ATTESA="attesa-5-minuti", DALLE=str(t - 300))[0] is continua, giro
    # bot disattivato, e GitHub che risponde a metà: un errore non ferma né il bot né la staffetta
    assert staffetta(stato="disabled_manually")[:2] == (False, [])
    assert staffetta(guasti=[("GET", "staffetta.yml"), ("GET", "auto_trading.yml")])[:2] == (True, [dopo(500), bot])
    r = staffetta(guasti=[("POST", "staffetta.yml")])
    assert r[:3] == (False, [bot], [60] * 10) and "::warning title=GitHub non risponde" in r[3] and "prenotato: no" in r[3]
    r = staffetta(guasti=[("POST", "staffetta.yml")], torna=180)                                              # GitHub torna dopo tre minuti
    assert r[:3] == (True, [bot, dopo(500, dalle=t + 180)], [60] * 3 + visto) and "prenotato: sì" in r[3]
    r = staffetta(guasti=[("POST", "auto_trading.yml")])
    assert r[:2] == (True, [dopo(500)]) and "bot avviato: no" in r[3] and "bot avviato: sì" in staffetta()[3]


def test_staffetta_passaggio_bloccato_in_coda():
    """Il 29/12/2026 GitHub ha lasciato in coda per sempre un passaggio prenotato: dopo un minuto se ne prenota un altro."""
    t = int(ora("2026-12-23 11:00").timestamp())
    c = {"CATENA": "300", "ATTESA": "attesa-5-minuti", "DALLE": str(t - 305)}
    for bloccati, prenotati, controlli in ((0, 1, 1), (1, 2, 2), (2, 3, 3), (9, 4, 3)):
        r = staffetta(bloccati=bloccati, **c)
        prenotazioni = [d for nome, d in r[1] if nome == "staffetta.yml"]
        assert r[0] is True and len(prenotazioni) == prenotati and r[2] == [ST.PARTENZA] * controlli, bloccati
        assert [int(d["dalle"]) - t for d in prenotazioni] == [ST.PARTENZA * i for i in range(prenotati)] and {d["catena"] for d in prenotazioni} == {"300"}
        assert sum(nome == "auto_trading.yml" for nome, _ in r[1]) == 1 and r[3].count("Passaggio bloccato") == prenotati - 1, bloccati
    # il passaggio di un'altra staffetta non vale come quello prenotato; se GitHub non risponde al controllo non si prenota alla cieca
    assert len([1 for nome, _ in staffetta([(700, "Staffetta 650", "waiting", 0)], bloccati=1, **c)[1] if nome == "staffetta.yml"]) == 2
    r = staffetta(guasti=[("GET", "staffetta.yml")], bloccati=9, **c)
    assert len(r[1]) == 2 and r[2] == [ST.PARTENZA] * 3
    # quello bloccato, quando si sveglia, trova il più nuovo della stessa staffetta e si ferma; il più nuovo va avanti
    assert staffetta([(601, "Staffetta 300", "waiting", 1)], **c)[0] is False
    assert staffetta([(400, "Staffetta 300", "in_progress", 9)], **c)[0] is True
    # l'attesa più lunga dei controlli sta sempre dentro i 5 minuti prima del passaggio dopo, e tutto dentro il tempo massimo del workflow
    assert 3 * ST.PARTENZA < ST.ATTESE["attesa-5-minuti"] * 60 and ST.BLOCCATO > ST.ATTESE["attesa-5-minuti"] * 60 + ST.PARTENZA
    y = open(os.path.join(HERE, ".github", "workflows", ST.STAFFETTA), encoding="utf-8").read()
    assert (60 + 10) * 60 + 3 * ST.PARTENZA < int(re.search(r"timeout-minutes: (\d+)", y).group(1)) * 60


def test_staffetta_timer_mancante():
    """Senza il timer dell'ambiente il passaggio parte subito: 5 minuti si aspettano qui, un'ora solo se il lavoro è vicino."""
    t = int(ora("2026-12-23 11:00").timestamp())
    continua, avvii, dormite, _ = staffetta(CATENA="300", ATTESA="attesa-5-minuti", DALLE=str(t - 10))
    visto = [ST.PARTENZA]
    assert continua and dormite == [290] + visto and avvii[0][1]["dalle"] == str(t + 290)
    assert staffetta(CATENA="300", ATTESA="attesa-5-minuti", DALLE=str(t - 239))[2] == [61] + visto and staffetta(ATTESA="attesa-5-minuti", DALLE=str(t - 240))[2] == visto
    assert staffetta(ATTESA="attesa-5-minuti", DALLE=str(t + 900))[2] == [300] + visto                        # orologi sfasati: mai più di 5 minuti
    # la notte si ferma, da 3 ore prima dell'inizio del lavoro (le 8 di Roma) aspetta; nei festivi e nel fine settimana si ferma
    for quando, continua in (("2026-12-22 22:51", False), ("2026-12-23 04:59", False), ("2026-12-23 05:00", True), ("2026-12-23 07:44", True), ("2026-12-25 07:44", False),
                             ("2026-12-24 08:00", False), ("2026-12-24 11:30", False), ("2026-12-26 12:00", False), ("2026-12-27 13:54", False), ("2026-12-27 13:55", True),
                             ("2026-12-27 18:30", False), ("2026-12-27 23:00", False), ("2026-12-28 05:30", True)):
        t = int(ora(quando).timestamp())
        r = staffetta(adesso=t, CATENA="300", ATTESA="attesa-60-minuti", DALLE=str(t - 10))
        assert r[0] is continua and r[2] == ([3590] + visto if continua else []) and len(r[1]) == 2 * continua and ("riparte da sola" in r[3]) is not continua, quando
        assert staffetta(adesso=t, CATENA="300", ATTESA="attesa-60-minuti", DALLE=str(t - 3540))[0::2] == (True, visto), quando   # con il timer l'attesa è già finita


def test_staffetta_riparte_la_mattina():
    """Tre settimane senza timer, con il cron di GitHub che parte di rado: da qualunque orario la riavvii, il bot lavora dall'apertura."""
    def corsa(partenza, fine):
        """Le ore dei passaggi, da un avvio del cron fino a quando la staffetta si ferma o alla `fine`."""
        t, attesa, fuori = partenza, None, []
        while t < fine:
            orologio, dormite = t, []
            if attesa and not ST.aspetta(attesa, t, lambda: orologio, dormite.append):
                break
            t += sum(dormite) + 20
            fuori.append(t)
            attesa = ST.prossima_attesa(dt.datetime.fromtimestamp(t, R))
        return fuori
    for giorno in [dt.date(2026, 12, 21) + dt.timedelta(days=g) for g in range(21)] + [dt.date(2027, 3, 29), dt.date(2027, 4, 5)]:
        ore = ST.lavoro(giorno)
        if not ore:
            continue
        apre, chiude = (x.timestamp() for x in ore)
        for anticipo in (4 * 3600 - 60, 3 * 3600 + 61, 2 * 3600, 3660, 3540, 60, 0, -600):
            passi = corsa(apre - anticipo, chiude + 7200)
            dentro = [p for p in passi if apre <= p <= chiude]
            assert dentro and dentro[0] - max(apre, apre - anticipo) < 330 and chiude - dentro[-1] < 330, (giorno, anticipo)
            assert max(b - a for a, b in zip(dentro, dentro[1:])) == 320 and passi[-1] - chiude < 330, (giorno, anticipo)      # poi si ferma
        assert len(corsa(apre - 5 * 3600, chiude)) == 1, giorno                                                    # troppo presto: si ferma subito


def test_staffetta_controllata_dal_bot():
    c = {"GITHUB_RUN_ID": "controlla"}
    assert staffetta(**c)[:2] == (True, [("staffetta.yml", {})])
    assert staffetta([(400, "Staffetta 300", "waiting", 4)], **c)[:2] == (False, []) and staffetta([(400, "Staffetta", "waiting", 200)], **c)[0] is True
    # in coda da poco è in corso; in coda da più di dieci minuti è bloccato, e la staffetta riparte
    assert staffetta([(400, "Staffetta", "queued", 2)], **c)[:2] == (False, []) and staffetta([(400, "Staffetta", "queued", 11)], **c)[:2] == (True, [("staffetta.yml", {})])
    r = staffetta(guasti=[("GET", "staffetta.yml")], **c)
    assert r[:2] == (False, []) and "::warning title=Staffetta non controllata" in r[3]


def test_staffetta_api_di_github():
    risposte, chieste, dormite = [], [], []

    def finta(req, timeout=0):
        chieste.append(req)
        r = risposte.pop(0)
        if isinstance(r, int):
            raise urllib.error.HTTPError(req.full_url, r, "prova", {}, None)
        if isinstance(r, Exception):
            raise r
        return io.BytesIO(r)
    prima = dict(os.environ)
    os.environ.update(GITHUB_REPOSITORY="chi/bot", GH_TOKEN="gettone", GITHUB_REF_NAME="main")
    os.environ.pop("GITHUB_API_URL", None)
    try:
        with Sostituisci(ST.urllib.request, urlopen=finta):
            risposte[:] = [502, urllib.error.URLError("prova"), 429, b'{"state": "active"}']
            assert ST.github("GET", "actions/workflows/x.yml", dormi=dormite.append) == {"state": "active"} and dormite == [3, 6, 9]
            assert chieste[0].full_url == "https://api.github.com/repos/chi/bot/actions/workflows/x.yml" and chieste[0].data is None
            assert chieste[0].get_header("Authorization") == "Bearer gettone" and chieste[0].get_method() == "GET"
            for guasti, tentativi in (([403], 1), ([404], 1), ([500] * 4, 4), ([TimeoutError("prova")] * 4, 4)):
                risposte[:], chieste[:] = guasti, []
                assert errore(ST.github, "GET", "x", dormi=SILENZIO) is not None and len(chieste) == tentativi and not risposte
            risposte[:], chieste[:] = [b""], []
            ST.avvia("staffetta.yml", dalle=12)
            assert chieste[0].get_method() == "POST" and chieste[0].full_url.endswith("/actions/workflows/staffetta.yml/dispatches")
            assert json.loads(chieste[0].data) == {"ref": "main", "inputs": {"dalle": "12"}}
            for ramo in ("altro", ""):
                risposte[:], chieste[:] = [b"{}"], []
                os.environ["GITHUB_REF_NAME"] = ramo
                ST.avvia("staffetta.yml")
                assert json.loads(chieste[0].data) == {"ref": ramo or "main", "inputs": {}}
    finally:
        os.environ.clear()
        os.environ.update(prima)


def test_staffetta_workflow():
    """Gli input che la staffetta manda esistono nei due workflow, i permessi ci sono e il programma gira senza installare niente."""
    def leggi(nome):
        return open(os.path.join(HERE, ".github", "workflows", nome), encoding="utf-8").read()
    testi = {n: leggi(n) for n in (ST.BOT, ST.STAFFETTA)}
    for nome, dati in staffetta()[1]:
        for k in dati:
            assert re.search(rf"^      {k}:$", testi[nome], re.M), (nome, k)
    y = testi[ST.STAFFETTA]
    for pezzo in ("run-name: Staffetta ${{ inputs.catena }}", "environment: ${{ inputs.attesa }}", "actions: write", "- cron: '23 * * * *'", "- cron: '3-58/5 4-8 * * 1-5'", "run: python3 staffetta.py\n",
                  "ATTESA: ${{ inputs.attesa }}", "DALLE: ${{ inputs.dalle }}", "CATENA: ${{ inputs.catena }}", "GH_TOKEN: ${{ github.token }}"):
        assert pezzo in y, pezzo
    b = testi[ST.BOT]
    assert "github.event_name == 'workflow_dispatch' && !inputs.automatico && '1'" in b and "contents: write\n  actions: write" in b
    assert "if: always() && !inputs.automatico" in b and b.index("staffetta.py --controlla") > b.index("cloud_entrypoint.py --decidi")
    p = subprocess.run([sys.executable, "-c", "import sys\nfor m in ('numpy', 'pandas', 'yfinance', 'requests'):\n    sys.modules[m] = None\nimport staffetta"],
                       cwd=MEMORIA, env=dict(os.environ, PYTHONPATH=HERE), capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr[-1500:]


# ---------------------------------------------------------------- regole del codice e dei workflow

def test_chiavi_solo_con_environ_get():
    """Le chiavi si leggono solo con os.environ.get: niente os.environ[...] né os.getenv nel codice del bot."""
    usate = set()
    for nome in sorted(os.listdir(HERE)):
        if not nome.endswith(".py") or nome == "test_suite.py":
            continue
        for nodo in ast.walk(ast.parse(open(os.path.join(HERE, nome), encoding="utf-8").read())):
            if isinstance(nodo, ast.Subscript):
                assert ast.unparse(nodo.value) != "os.environ" or isinstance(nodo.ctx, ast.Store), (nome, ast.unparse(nodo))
            if isinstance(nodo, ast.Call):
                f = ast.unparse(nodo.func)
                assert f not in ("os.getenv", "getenv", "os.environ.__getitem__"), (nome, f)
                if f == "os.environ.get" and nodo.args and isinstance(nodo.args[0], ast.Constant):
                    usate.add(nodo.args[0].value)
    assert {"FINNHUB_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"} <= usate, usate


def test_nessuna_chiave_nei_file():
    """Nessun file del repository contiene token di Telegram, di GitHub o chiavi assegnate in chiaro."""
    sospetti = re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}"
                          r"|(?:FINNHUB_API_KEY|TELEGRAM_BOT_TOKEN|TELEGRAM_CHAT_ID)[\"']?\s*[:=]\s*[\"']?[A-Za-z0-9:_-]{6,}")
    assert sospetti.search("TELEGRAM_CHAT_ID: 123456789") and sospetti.search("12345678:" + "A" * 35)
    visti = 0
    for cartella, sotto, nomi in os.walk(HERE):
        sotto[:] = [d for d in sotto if d not in (".git", "__pycache__", "cache_5m", ".pytest_cache")]
        for nome in nomi:
            if nome == "test_suite.py" or nome.endswith((".pyc", ".npz", ".lock")):
                continue
            with open(os.path.join(cartella, nome), encoding="utf-8", errors="replace") as fh:
                trovato = sospetti.search(fh.read())
            assert not trovato, (nome, trovato.group(0)[:12] + "...")
            visti += 1
    assert visti >= 12


def test_workflow():
    y = open(os.path.join(HERE, ".github", "workflows", "auto_trading.yml"), encoding="utf-8").read()
    for pezzo in ("cron: '*/5 7-22 * * 1-5'", "cron: '*/10 15-17 * * 0'", "cron: '25 7-20 * * 6,0'", "outputs.salva != ''", "workflow_dispatch:", "permissions:\n  contents: write", "group: trading-bot",
                  "cancel-in-progress: false", "cache: pip", "cloud_entrypoint.py --decidi", "secrets.FINNHUB_API_KEY", "secrets.TELEGRAM_BOT_TOKEN",
                  "secrets.TELEGRAM_CHAT_ID", "ref: ${{ github.ref_name }}", "solo-conferma"):
        assert pezzo in y, pezzo
    salva = y[y.index("Salva la memoria"):]
    for nome in ("sent_alerts_today.json", "bot_state.json", "model_weights.json", "predictions_log.csv", "active_investments.json",
                 "paper_portfolio.json", "daily_universe_cache.json"):
        assert nome in salva, nome
    assert 0 < salva.index("git add") < salva.index("git commit") < salva.index("git pull --rebase") < salva.index("git push")
    req = open(os.path.join(HERE, "requirements.txt"), encoding="utf-8").read()
    assert "yfinance==" in req and "numpy" in req and "pandas" in req
    # gli orari del cron coprono davvero ogni ora di lavoro, d'inverno e d'estate
    for giorno in (dt.date(2026, 12, 18), dt.date(2026, 7, 15)):
        for hhmm in ("09:15", "18:30", "21:55", "22:30"):
            utc = ora(f"{giorno} {hhmm}").astimezone(dt.timezone.utc)
            assert 7 <= utc.hour <= 22 and utc.weekday() < 5, (giorno, hhmm)
    for giorno in (dt.date(2026, 12, 20), dt.date(2026, 7, 19)):
        assert ora(f"{giorno} 18:00").astimezone(dt.timezone.utc).hour in (16, 17) and giorno.weekday() == 6


def main():
    """Le stesse prove senza pytest: una riga per prova; esce con 1 se una non passa."""
    prove = [(nome, f) for nome, f in globals().items() if nome.startswith("test_") and callable(f)]
    falliti = 0
    for nome, f in prove:
        try:
            f()
            print(f"ok      {nome}")
        except Exception:
            falliti += 1
            print(f"FALLITA {nome}\n{traceback.format_exc()}")
    print(f"\n{len(prove) - falliti}/{len(prove)} prove superate")
    return 1 if falliti else 0


if __name__ == "__main__":
    sys.exit(main())
