"""Staffetta: avvia il bot ogni 5 minuti senza dipendere dal cron di GitHub, che può tardare di ore o saltare.

Ogni passaggio (.github/workflows/staffetta.yml) aspetta, prenota il passaggio dopo e avvia il bot (auto_trading.yml). Prima di finire
controlla che GitHub abbia preso in carico il passaggio prenotato: se è rimasto in coda ne prenota un altro. Nelle ore di lavoro del
bot aspetta il programma stesso. Di notte e nei festivi la staffetta si ferma; prima dell'apertura la riavvia il cron di
GitHub, che ha molte occasioni a partire da 3 ore prima, e da lì aspetta l'apertura. Chi vuole può impostare i timer dei due ambienti
(Settings, Environments): allora l'attesa non occupa nessuna macchina e la staffetta non si ferma nemmeno di notte.

Uso, solo dentro GitHub Actions:
  python3 staffetta.py              un passaggio
  python3 staffetta.py --controlla  avvia una staffetta se non ce n'è nessuna in corso (lo fa ogni giro del bot non avviato da lei)

Ambiente: GH_TOKEN (il token del giro, permesso «actions: write»), ATTESA, DALLE e CATENA (gli input di staffetta.yml).
"""
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.request

import cloud_entrypoint as CE

BOT, STAFFETTA = "auto_trading.yml", "staffetta.yml"
ATTESE = {"attesa-5-minuti": 5, "attesa-60-minuti": 60}      # ambienti di GitHub e minuti del loro timer
FINE_LAVORO = dt.time(22, 50)                                # dopo l'allenamento serale
VICINE = 3                                                   # ore prima del lavoro in cui, senza timer, si aspetta anche per un'ora
FERMA = 2 * 3600                                             # secondi: un passaggio più vecchio di così non conta come in corso
CODA = ("queued", "requested", "pending")                    # stati di un giro che GitHub non ha ancora preso in carico
BLOCCATO = 10 * 60                                           # secondi: in coda da più di così è bloccato e non conta come in corso
PARTENZA = 60                                                # secondi in cui il passaggio prenotato esce dalla coda, se tutto va bene


def github(metodo, percorso, corpo=None, tentativi=4, dormi=time.sleep):
    """Una richiesta all'API di GitHub su questo repository; riprova se GitHub o la rete non rispondono. Ritorna il JSON."""
    base = os.environ.get("GITHUB_API_URL") or "https://api.github.com"
    req = urllib.request.Request(f"{base}/repos/{os.environ.get('GITHUB_REPOSITORY')}/{percorso}", method=metodo,
                                 data=None if corpo is None else json.dumps(corpo).encode(),
                                 headers={"Authorization": f"Bearer {os.environ.get('GH_TOKEN')}", "Accept": "application/vnd.github+json",
                                          "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "Mozilla/5.0"})
    for i in range(tentativi):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                testo = r.read()
            return json.loads(testo) if testo.strip() else {}
        except urllib.error.HTTPError as e:                  # 4xx: riprovare non serve, tranne quando GitHub chiede di rallentare
            if i == tentativi - 1 or (e.code < 500 and e.code != 429):
                raise
        except OSError:
            if i == tentativi - 1:
                raise
        dormi(3 * (i + 1))


def avvia(workflow, **dati):
    github("POST", f"actions/workflows/{workflow}/dispatches",
           {"ref": os.environ.get("GITHUB_REF_NAME") or "main", "inputs": {k: str(v) for k, v in dati.items()}})


def passaggi(adesso):
    """I passaggi non ancora finiti, come (catena, giro, è in coda, secondi di vita). La catena, uguale per tutti i passaggi della
    stessa staffetta, è il numero in fondo al titolo; il primo passaggio non ce l'ha e vale il numero del suo giro."""
    fuori = []
    for g in github("GET", f"actions/workflows/{STAFFETTA}/runs?per_page=50").get("workflow_runs") or []:
        if g["status"] != "completed":
            ultima = ((g.get("display_title") or "").split() or [""])[-1]
            fuori.append((int(ultima) if ultima.isdigit() else g["id"], g["id"], g["status"] in CODA,
                          adesso - dt.datetime.fromisoformat(g["created_at"].replace("Z", "+00:00")).timestamp()))
    return fuori


def in_corso(adesso):
    """I passaggi in corso, come (catena, giro): senza quelli troppo vecchi e quelli che GitHub ha lasciato bloccati in coda."""
    return [(c, g) for c, g, in_coda, eta in passaggi(adesso) if eta < (BLOCCATO if in_coda else FERMA)]


def lavoro(giorno):
    """Le ore di lavoro del bot in un giorno, dall'apertura della prima borsa a dopo l'allenamento: (inizio, fine) o None. La
    domenica quelle del riepilogo."""
    def alle(t):
        return dt.datetime.combine(giorno, t, CE.ROME)
    if giorno.weekday() == 6:
        return alle(CE.SETTIMANALE_DA), alle(dt.time(18, 20))
    return (CE.seduta(giorno, "EU")[0], alle(FINE_LAVORO)) if CE.giorno_di_borsa(giorno) else None


def prossima_attesa(ora):
    """L'ambiente in cui aspettare il passaggio dopo: 5 minuti nelle ore di lavoro e nell'ora prima, così l'attesa lunga non le
    scavalca; un'ora in tutti gli altri momenti."""
    ore = lavoro(ora.date())
    return "attesa-5-minuti" if ore and ore[0] - dt.timedelta(hours=1) <= ora <= ore[1] else "attesa-60-minuti"


def aspetta(attesa, dalle, adesso=time.time, dormi=time.sleep):
    """True quando l'attesa prenotata alle `dalle` è finita. Se l'ambiente non ha il timer aspetta qui; l'ora intera solo quando
    il lavoro è vicino, altrimenti False: una macchina di GitHub resterebbe ferma ad aspettare tutta la notte."""
    manca = min(ATTESE[attesa] * 60, dalle + ATTESE[attesa] * 60 - adesso())
    if manca <= 60:
        return True
    ora = dt.datetime.fromtimestamp(adesso(), CE.ROME)
    if ATTESE[attesa] > 5 and not any(prossima_attesa(ora + dt.timedelta(hours=h)) == "attesa-5-minuti" for h in range(1, VICINE + 1)):
        return False
    dormi(manca)
    return True


def passaggio(adesso=time.time, dormi=time.sleep, log=print):
    """Aspetta, prenota il passaggio dopo e avvia il bot. Ritorna True se la staffetta continua."""
    giro, attesa = int(os.environ.get("GITHUB_RUN_ID") or 0), os.environ.get("ATTESA")
    catena = int(os.environ.get("CATENA") or giro)
    if attesa in ATTESE and not aspetta(attesa, float(os.environ.get("DALLE") or 0), adesso, dormi):
        log("::notice title=Borse chiuse::La staffetta si ferma e riparte da sola prima della prossima apertura.")
        return False

    def prova(cosa, altrimenti=None):                        # un errore dell'API non deve fermare la staffetta
        try:
            return cosa()
        except (OSError, ValueError, KeyError) as e:
            log(f"::warning title=GitHub non risponde::{type(e).__name__}: {str(e)[:120]}")
            return altrimenti

    altre = [x for x in prova(lambda: in_corso(adesso()), []) if x[1] != giro]
    if any(c < catena or (c == catena and g > giro) for c, g in altre):       # due staffette insieme: resta la più vecchia
        log("un'altra staffetta è già in corso: questa si ferma")
        return False
    if prova(lambda: github("GET", f"actions/workflows/{BOT}")["state"], "active") != "active":
        log("il workflow «Bot di trading» è disattivato: la staffetta si ferma")
        return False
    dopo = prossima_attesa(dt.datetime.fromtimestamp(adesso(), CE.ROME))

    def prenota():
        return prova(lambda: avvia(STAFFETTA, attesa=dopo, dalle=int(adesso()), catena=catena) or True, False)
    prenotato = prenota()
    avviato = prova(lambda: avvia(BOT, azione="auto", automatico="true") or True, False)
    for _ in range(10):                                      # GitHub non risponde: senza prenotazione la staffetta finirebbe qui
        if prenotato:
            break
        dormi(60)
        prenotato = prenota()
    log(f"bot avviato: {'sì' if avviato else 'no'} · passaggio dopo prenotato: {'sì' if prenotato else 'no'} ({dopo})")
    for _ in range(3 if prenotato else 0):                   # GitHub può lasciare per ore in coda il passaggio prenotato
        dormi(PARTENZA)
        vivi = prova(lambda: passaggi(adesso()))
        if vivi is not None:
            if any(c == catena and g > giro and not in_coda for c, g, in_coda, _ in vivi):
                break
            log("::warning title=Passaggio bloccato::GitHub ha lasciato in coda il passaggio prenotato: ne prenoto un altro")
            prenota()                                        # se poi parte anche il primo si ferma da solo: resta il più nuovo
    return prenotato


def controlla(adesso=time.time, log=print):
    """Avvia una staffetta se non ce n'è nessuna in corso. Ritorna True se l'ha avviata."""
    try:
        if in_corso(adesso()):
            return False
        avvia(STAFFETTA)
    except (OSError, ValueError, KeyError) as e:
        log(f"::warning title=Staffetta non controllata::{type(e).__name__}: {str(e)[:120]}")
        return False
    log("la staffetta era ferma: riavviata")
    return True


if __name__ == "__main__":
    controlla() if "--controlla" in sys.argv[1:] else passaggio()
