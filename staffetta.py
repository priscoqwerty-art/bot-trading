"""Staffetta: avvia il bot ogni 5 minuti senza dipendere dal cron di GitHub, che può tardare di ore o saltare.

Ogni passaggio (.github/workflows/staffetta.yml) aspetta, prenota il passaggio dopo e avvia il bot (auto_trading.yml). L'attesa è il
timer di un ambiente di GitHub (Settings, Environments) e non occupa nessuna macchina. Se il timer non è impostato, nelle ore di
lavoro del bot aspetta il programma stesso; di notte e nei festivi la staffetta si ferma, e la riavvia il primo giro del bot.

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
FERMA = 2 * 3600                                             # secondi: un passaggio più vecchio di così non conta come in corso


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


def in_corso(adesso):
    """I passaggi non ancora finiti, come (catena, giro). La catena, uguale per tutti i passaggi della stessa staffetta, è il
    numero in fondo al titolo; il primo passaggio non ce l'ha e vale il numero del suo giro."""
    fuori = []
    for g in github("GET", f"actions/workflows/{STAFFETTA}/runs?per_page=50").get("workflow_runs") or []:
        if g["status"] != "completed" and adesso - dt.datetime.fromisoformat(g["created_at"].replace("Z", "+00:00")).timestamp() < FERMA:
            ultima = ((g.get("display_title") or "").split() or [""])[-1]
            fuori.append((int(ultima) if ultima.isdigit() else g["id"], g["id"]))
    return fuori


def lavoro(giorno):
    """Le ore di lavoro del bot in un giorno, dall'apertura della prima borsa a dopo l'allenamento: (inizio, fine) o None. La
    domenica quelle del riepilogo."""
    def alle(t):
        return dt.datetime.combine(giorno, t, CE.ROME)
    if giorno.weekday() == 6:
        return alle(CE.SETTIMANALE_DA), alle(dt.time(18, 20))
    sedute = [s[0] for s in (CE.seduta(giorno, m) for m in ("EU", "US")) if s]
    return (min(sedute), alle(FINE_LAVORO)) if sedute else None


def prossima_attesa(ora):
    """L'ambiente in cui aspettare il passaggio dopo: 5 minuti nelle ore di lavoro e nell'ora prima, così l'attesa lunga non le
    scavalca; un'ora in tutti gli altri momenti."""
    ore = lavoro(ora.date())
    return "attesa-5-minuti" if ore and ore[0] - dt.timedelta(hours=1) <= ora <= ore[1] else "attesa-60-minuti"


def aspetta(attesa, dalle, adesso=time.time, dormi=time.sleep):
    """True quando l'attesa prenotata alle `dalle` è finita. Se l'ambiente non ha il timer aspetta qui, ma non per un'ora: False."""
    manca = min(ATTESE[attesa] * 60, dalle + ATTESE[attesa] * 60 - adesso())
    if manca <= 60:
        return True
    if ATTESE[attesa] > 5:
        return False
    dormi(manca)
    return True


def passaggio(adesso=time.time, dormi=time.sleep, log=print):
    """Aspetta, prenota il passaggio dopo e avvia il bot. Ritorna True se la staffetta continua."""
    giro, attesa = int(os.environ.get("GITHUB_RUN_ID") or 0), os.environ.get("ATTESA")
    catena = int(os.environ.get("CATENA") or giro)
    if attesa in ATTESE and not aspetta(attesa, float(os.environ.get("DALLE") or 0), adesso, dormi):
        log(f"::notice title=Timer mancante::In Settings, Environments, {attesa} imposta il Wait timer a {ATTESE[attesa]} minuti: senza, "
            "la staffetta si ferma quando le borse sono chiuse e riparte con il primo giro del bot.")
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
    prenotato = prova(lambda: avvia(STAFFETTA, attesa=dopo, dalle=int(adesso()), catena=catena) or True, False)
    avviato = prova(lambda: avvia(BOT, azione="auto", automatico="true") or True, False)
    log(f"bot avviato: {'sì' if avviato else 'no'} · passaggio dopo prenotato: {'sì' if prenotato else 'no'} ({dopo})")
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
