"""Punto di ingresso unico del bot di trading su GitHub Actions.

GitHub avvia il workflow ogni 5 minuti dalle 7 alle 22 UTC dal lunedì al venerdì, la domenica pomeriggio e una volta l'ora nel
fine settimana. Ogni giro comincia dai comandi Telegram (/occasioni, /stato, /pausa, /riprendi: notifier.py). Poi contano l'ora vera di
Europe/Rome (zoneinfo: ora solare e ora legale comprese) e il calendario delle borse:
- 09:15-21:55, a borsa aperta: SCANSIONE intraday a ogni giro (signal_engine.py). Due giri arrivati quasi insieme non
  scansionano due volte: servono almeno 3 minuti dall'ultima scansione, scritta in sent_alerts_today.json. Nell'ultima ora
  di seduta il bot non cerca nuovi ingressi: segue i segnali aperti e manda i promemoria di chiusura (17:15 e 21:40). Prima di
  ogni scansione guarda gli indici (hourly_engine.py) e, dall'apertura di New York a mezz'ora prima della chiusura, gli otto
  titoli degli avvisi su crolli e salite (crash_alerts.py);
- 9:45, 10:45 ... 21:45: controllo degli INVESTIMENTI di lungo termine (investment_engine.py), prima le vendite e poi gli
  acquisti. Una volta l'ora: l'ultimo riuscito è in active_investments.json, uno non riuscito si ripete al giro dopo;
- finestra 22:25-22:45: ALLENAMENTO serale (daily_trainer.py): risultato del giorno, perché delle perdite, quasi-segnali
  scartati, correzioni e report. Una volta a sera: la data è in bot_state.json;
- domenica, finestra 17:55-18:20: RIEPILOGO SETTIMANALE con il saldo del conto di prova, gli investimenti attivi e le nuove
  opportunità;
- sabato, giorni in cui Scalable Capital è chiusa e tutte le altre ore: solo i comandi, poi esce senza scaricare dati.
I server gratuiti di GitHub possono arrivare tardi. Il lavoro parte al primo giro dentro la finestra; se GitHub salta tutta la
finestra parte al primo giro dopo, la stessa sera (gli investimenti fino alle 22:24, l'allenamento alle 23:59, il riepilogo alle 21:59).
Nelle settimane in cui l'ora legale americana ed europea non coincidono (circa 3 l'anno) New York apre alle 14:30 di Roma
invece che alle 15:30 e chiude alle 21:00: gli orari americani si spostano da soli con la seduta.
I giri non si sovrappongono: su GitHub il gruppo di concorrenza «trading-bot» li mette in fila e qui un file di blocco
ferma un secondo giro avviato insieme.

Calendario (calcolato, nessun elenco da aggiornare a mano):
- New York (NYSE): Capodanno, Martin Luther King, Presidents' Day, Venerdì Santo, Memorial Day, Juneteenth,
  Independence Day, Labor Day, Thanksgiving, Natale (se cadono di sabato si chiude il venerdì prima, se di domenica
  il lunedì dopo; il 31 dicembre resta aperta anche se Capodanno è di sabato). Chiusura alle 13:00 di New York il
  giorno dopo il Thanksgiving, la vigilia di Natale e il 3 luglio quando sono giorni feriali di borsa aperta.
- Europa (calendario Xetra, che vale per DAX ed Euro Stoxx 50): 1° gennaio, Venerdì Santo, Lunedì dell'Angelo,
  1° maggio, 24, 25, 26 e 31 dicembre. L'ultima seduta dell'anno, di norma il 30 dicembre, chiude alle 14:00. Le chiusure
  di una sola borsa europea (per esempio Milano a Ferragosto) le scopre il bot dai dati: i titoli senza scambi di oggi
  restano fuori.
- Scalable Capital (gettex, EIX e Xetra): gli stessi giorni di Xetra. Quando è chiusa non si può comprare né vendere, quindi il bot
  sta fermo anche se New York è aperta (24 e 31 dicembre, Lunedì dell'Angelo, e il 30 dicembre dopo le 14:00).

Uso:
  python3 cloud_entrypoint.py                      decide e fa
  python3 cloud_entrypoint.py --decidi             decide soltanto: primo passo del workflow, senza dipendenze
                                                   (scrive azione=..., ora=... e salva=1 in GITHUB_OUTPUT). Risponde
                                                   ai comandi Telegram; all'avvio a mano manda subito la conferma
  python3 cloud_entrypoint.py --simula 2026-12-21  rifà a secco un'intera giornata intraday passata (tutte le scansioni
                                                   con i soli dati disponibili a ogni ora, poi l'allenamento serale);
                                                   stampa i messaggi e il risultato in euro, non invia niente. Con
                                                   --impara i casi (origine «simulazione») e i pesi allenati finiscono
                                                   nella memoria del bot
  python3 cloud_entrypoint.py --calendario 2026    festivi e mezze sedute dell'anno
Variabili d'ambiente (tutte facoltative; le chiavi si leggono solo con os.environ.get):
  BOT_ORA="2026-12-18 16:35"   ora simulata (Europe/Rome): decide con quell'ora e usa solo i dati di allora
  BOT_AZIONE=auto|scansione|investimenti|settimanale|allenamento|solo-conferma   azione scelta a mano (workflow_dispatch)
  BOT_MANUALE=1                avvio a mano: conferma immediata su Telegram
  BOT_DECISO=scansione+investimenti   le azioni decise dal primo passo del workflow (stesso giro)
  BOT_DRY=1                    prova a secco: messaggi solo nel terminale, file di memoria non modificati
  BOT_MEMORIA=cartella         cartella dei file di memoria (prove e simulazioni)
  BOT_CACHE=cartella           cartella delle barre a 5 minuti (di norma cache_5m/)
  BOT_MOTORE=diretto           richieste dirette a Yahoo invece di yfinance
  FINNHUB_API_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID   segreti del repository GitHub
"""
import datetime as dt
import functools
import json
import os
import shutil
import sys
import tempfile
import traceback
from zoneinfo import ZoneInfo

ROME = ZoneInfo("Europe/Rome")
NEW_YORK = ZoneInfo("America/New_York")
HERE = os.path.dirname(os.path.abspath(__file__))
MEMORIA = "bot_state.json"                  # comandi Telegram già letti, pausa e data dell'ultimo allenamento
MEMORIA_VUOTA = {"ultimo_update_id": 0, "ultimo_comando": None, "paused": False, "in_pausa_dal": None, "quadro_chiesto": None,
                 "ultimo_allenamento": None, "idee": [],          # idee: [data, quante, in guadagno, somma % netta] degli ultimi 60 giorni
                 "crolli": []}          # esiti degli avvisi su crolli e salite: vedi crash_alerts.verifica
INVESTIMENTI = "active_investments.json"
STATO_AVVISI = "sent_alerts_today.json"     # lo stesso file di notifier.STATO_FILE: qui si legge solo l'ora
SCALABLE_DA, SCALABLE_FINO = dt.time(7, 30), dt.time(23, 0)              # gettex, dal lunedì al venerdì (EIX comincia alle 6:00)
SCANSIONE_DA = dt.time(9, 15)
OGNI_MINUTI = 5                             # una scansione ogni N minuti (15 in un repository privato, a pagamento)
# Finestre: si parte al primo giro utile, una volta sola. La fine comprende il recupero dei giri di GitHub in ritardo.
CONTROLLO_DA, CONTROLLO_FINO = dt.time(9, 45), dt.time(22, 24)           # investimenti: 9:45, 10:45 ... 21:45, dal lunedì al venerdì
ALLENAMENTO_DA, ALLENAMENTO_FINO = dt.time(22, 25), dt.time(23, 59)
SETTIMANALE_DA, SETTIMANALE_FINO = dt.time(17, 55), dt.time(21, 59)      # riepilogo della domenica
FINE_ANNO = ((12, 20), (1, 3))              # (mese, giorno): dal 20 dicembre al 3 gennaio, liquidità ridotta
GIORNI = ("lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica")
AZIONI = ("scansione", "investimenti", "settimanale", "allenamento")     # nell'ordine in cui si fanno
AZIONI_MANUALI = ("auto",) + AZIONI + ("solo-conferma",)


# ---------------------------------------------------------------- file di memoria

def percorso(nome):
    """Percorso di un file di memoria (model_weights.json, predictions_log.csv, ...): nella cartella del bot o in
    BOT_MEMORIA (prove e simulazioni)."""
    return os.path.join(os.environ.get("BOT_MEMORIA") or HERE, nome)


def a_secco():
    return os.environ.get("BOT_DRY", "").strip() not in ("", "0", "false", "no")


def scrivi_atomico(path, testo):
    """Scrive un file per intero (prima in un file temporaneo, poi lo sostituisce): mai file lasciati a metà."""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(testo)
    os.replace(tmp, path)


def leggi_json(nome, predefinito=None):
    try:
        with open(percorso(nome), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return predefinito


def scrivi_json(nome, dati):
    if a_secco() and not os.environ.get("BOT_MEMORIA"):
        return                         # prova a secco sui file veri: non si tocca niente
    scrivi_atomico(percorso(nome), json.dumps(dati, ensure_ascii=False, indent=1) + "\n")


def memoria():
    """bot_state.json, con i valori di partenza per quello che manca."""
    letta = leggi_json(MEMORIA)
    return {**MEMORIA_VUOTA, **(letta if isinstance(letta, dict) else {})}


def ricorda(**valori):
    """Cambia qualche valore di bot_state.json e lascia gli altri come sono."""
    scrivi_json(MEMORIA, {**memoria(), **valori})


# ---------------------------------------------------------------- calendario delle borse

def pasqua(anno):
    """Domenica di Pasqua (calendario gregoriano, algoritmo di Meeus/Jones/Butcher)."""
    a, b, c = anno % 19, anno // 100, anno % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    return dt.date(anno, (h + l - 7 * m + 114) // 31, (h + l - 7 * m + 114) % 31 + 1)


def _ennesimo(anno, mese, giorno_sett, n):
    """L'n-esimo giorno della settimana (0 = lunedì) del mese; n = -1: l'ultimo."""
    if n > 0:
        d = dt.date(anno, mese, 1)
        return d + dt.timedelta(days=(giorno_sett - d.weekday()) % 7 + 7 * (n - 1))
    d = (dt.date(anno + 1, 1, 1) if mese == 12 else dt.date(anno, mese + 1, 1)) - dt.timedelta(days=1)
    return d - dt.timedelta(days=(d.weekday() - giorno_sett) % 7)


def _osservato(d):
    """Regola della NYSE: festivo di sabato -> venerdì prima, di domenica -> lunedì dopo."""
    if d.weekday() == 5:
        return d - dt.timedelta(days=1)
    if d.weekday() == 6:
        return d + dt.timedelta(days=1)
    return d


@functools.lru_cache(maxsize=None)
def festivi_usa(anno):
    p = pasqua(anno)
    f = {_ennesimo(anno, 1, 0, 3): "Martin Luther King Day", _ennesimo(anno, 2, 0, 3): "Presidents' Day",
         p - dt.timedelta(days=2): "Venerdì Santo", _ennesimo(anno, 5, 0, -1): "Memorial Day",
         _osservato(dt.date(anno, 7, 4)): "Independence Day", _ennesimo(anno, 9, 0, 1): "Labor Day",
         _ennesimo(anno, 11, 3, 4): "Thanksgiving", _osservato(dt.date(anno, 12, 25)): "Natale"}
    if anno >= 2022:
        f[_osservato(dt.date(anno, 6, 19))] = "Juneteenth"
    capodanno = dt.date(anno, 1, 1)
    if capodanno.weekday() < 5:
        f[capodanno] = "Capodanno"
    elif capodanno.weekday() == 6:
        f[capodanno + dt.timedelta(days=1)] = "Capodanno"
    return {d: n for d, n in f.items() if d.weekday() < 5}


@functools.lru_cache(maxsize=None)
def mezze_sedute_usa(anno):
    """Giorni in cui New York chiude alle 13:00 locali."""
    f = festivi_usa(anno)
    out = {_ennesimo(anno, 11, 3, 4) + dt.timedelta(days=1): "giorno dopo il Thanksgiving"}
    for d, n in ((dt.date(anno, 12, 24), "vigilia di Natale"), (dt.date(anno, 7, 3), "vigilia dell'Independence Day")):
        if d.weekday() < 5 and d not in f:
            out[d] = n
    return out


@functools.lru_cache(maxsize=None)
def festivi_europa(anno):
    p = pasqua(anno)
    f = {dt.date(anno, 1, 1): "Capodanno", p - dt.timedelta(days=2): "Venerdì Santo",
         p + dt.timedelta(days=1): "Lunedì dell'Angelo", dt.date(anno, 5, 1): "Festa del lavoro",
         dt.date(anno, 12, 24): "vigilia di Natale", dt.date(anno, 12, 25): "Natale",
         dt.date(anno, 12, 26): "Santo Stefano", dt.date(anno, 12, 31): "San Silvestro"}
    return {d: n for d, n in f.items() if d.weekday() < 5}


def mezza_seduta_europa(anno):
    """L'ultima seduta dell'anno: Xetra chiude alle 14:00. Vale per tutti i titoli europei, per prudenza."""
    d = dt.date(anno, 12, 30)
    while d.weekday() >= 5:
        d -= dt.timedelta(days=1)
    return d


def seduta(giorno, mercato):
    """(apertura, chiusura) della seduta del giorno come datetime di Europe/Rome, oppure None se la borsa è chiusa.
    mercato: "EU" (09:00-17:30 di Roma, fino alle 14:00 nell'ultima seduta dell'anno) o "US" (09:30-16:00 di New York, fino
    alle 13:00 nelle mezze sedute)."""
    if giorno.weekday() >= 5:
        return None
    if mercato == "EU":
        if giorno in festivi_europa(giorno.year):
            return None
        fine = dt.time(14, 0) if giorno == mezza_seduta_europa(giorno.year) else dt.time(17, 30)
        return dt.datetime.combine(giorno, dt.time(9, 0), ROME), dt.datetime.combine(giorno, fine, ROME)
    if giorno in festivi_usa(giorno.year):
        return None
    fine = dt.time(13, 0) if giorno in mezze_sedute_usa(giorno.year) else dt.time(16, 0)
    a = dt.datetime.combine(giorno, dt.time(9, 30), NEW_YORK).astimezone(ROME)
    b = dt.datetime.combine(giorno, fine, NEW_YORK).astimezone(ROME)
    return a, b


def liquidita_festiva(giorno, mercato):
    """Perché, secondo il calendario, quel giorno la liquidità del mercato è ridotta: periodo di fine anno (dal 20
    dicembre al 3 gennaio) o mezza seduta prefestiva di New York; stringa vuota negli altri giorni."""
    if (giorno.month, giorno.day) >= FINE_ANNO[0] or (giorno.month, giorno.day) <= FINE_ANNO[1]:
        return "periodo festivo di fine anno (20/12-03/01)"
    if mercato == "US" and giorno in mezze_sedute_usa(giorno.year):
        return f"mezza seduta ({mezze_sedute_usa(giorno.year)[giorno]})"
    return ""


def motivo_chiusura(giorno, mercato):
    if giorno.weekday() >= 5:
        return GIORNI[giorno.weekday()]
    f = festivi_europa(giorno.year) if mercato == "EU" else festivi_usa(giorno.year)
    return f.get(giorno)


def scalable(giorno):
    """(apertura, chiusura) delle borse di Scalable Capital quel giorno, in ora di Roma; None quando non si può comprare né vendere: i
    festivi di Xetra, anche se New York è aperta. Nell'ultima seduta dell'anno chiudono alle 14:00."""
    if not seduta(giorno, "EU"):
        return None
    fine = dt.time(14, 0) if giorno == mezza_seduta_europa(giorno.year) else SCALABLE_FINO
    return dt.datetime.combine(giorno, SCALABLE_DA, ROME), dt.datetime.combine(giorno, fine, ROME)


def mercati_aperti(ora):
    """I mercati in seduta all'istante `ora` (datetime con fuso): {"EU": (apertura, chiusura), "US": (...)}. Nessuno quando Scalable
    Capital è chiusa: un segnale non si potrebbe eseguire."""
    ora = ora.astimezone(ROME)
    out, banco = {}, scalable(ora.date())
    for m in ("EU", "US"):
        s = seduta(ora.date(), m)
        if s and banco and s[0] <= ora < min(s[1], banco[1]):
            out[m] = s
    return out


def mercati_di_ingresso(ora, iniziali=15, finali=60):
    """Come mercati_aperti, ma solo le borse in cui adesso si può entrare: dopo i primi `iniziali` minuti di seduta e prima degli
    ultimi `finali`."""
    out = {}
    for m, s in mercati_aperti(ora).items():
        da, fino = finestra_ingressi(s, iniziali, finali)
        if da <= ora < fino:
            out[m] = s
    return out


def controllo_dovuto(ora, ultimo):
    """Il controllo degli investimenti da fare all'ora data, scritto "2026-12-23T10:45": uno ogni ora, dalle 9:45 alle 21:45, nei giorni e
    nelle ore in cui Scalable Capital è aperta. None se è troppo presto o se è già riuscito (ultimo: l'ultimo riuscito)."""
    banco, q = scalable(ora.date()), ora.replace(minute=CONTROLLO_DA.minute, second=0, microsecond=0)
    q -= dt.timedelta(hours=int(q > ora))
    if not banco or not banco[0] <= ora < banco[1] or q.time() < CONTROLLO_DA or ora.time() > CONTROLLO_FINO:
        return None
    s = f"{q:%Y-%m-%dT%H:%M}"
    return None if ultimo and ultimo >= s else s


def giorno_di_borsa(giorno):
    """True se quel giorno si può operare: Scalable Capital è aperta, e con lei Xetra."""
    return scalable(giorno) is not None


def seduta_precedente(giorno, mercato):
    """Il giorno di borsa aperta precedente a `giorno` per quel mercato."""
    d = giorno - dt.timedelta(days=1)
    while not seduta(d, mercato):
        d -= dt.timedelta(days=1)
    return d


# ---------------------------------------------------------------- cosa fare a un'ora

def finestra_ingressi(sessione, iniziali, finali):
    """(da, fino): quando si può entrare in una seduta, dopo i primi `iniziali` minuti e prima degli ultimi `finali`."""
    return sessione[0] + dt.timedelta(minutes=iniziali), sessione[1] - dt.timedelta(minutes=finali)


def ultima_scansione(giorno):
    """L'ora dell'ultima scansione di oggi (Europe/Rome) dallo stato degli avvisi, oppure None."""
    s = leggi_json(STATO_AVVISI)
    if not isinstance(s, dict) or s.get("data") != giorno.isoformat() or not s.get("ultima_scansione"):
        return None
    try:
        return dt.datetime.fromisoformat(s["ultima_scansione"]).astimezone(ROME)
    except (TypeError, ValueError):
        return None


def gia_fatto(giorno):
    """Che cosa risulta già fatto dai file di memoria: ultima scansione di oggi, controllo degli investimenti, riepilogo
    settimanale e allenamento."""
    inv = leggi_json(INVESTIMENTI)
    inv, oggi = inv if isinstance(inv, dict) else {}, giorno.isoformat()
    return {"scansione": ultima_scansione(giorno), "investimenti": inv.get("ultimo_controllo"),
            "settimanale": inv.get("ultimo_riepilogo") == oggi, "allenamento": memoria()["ultimo_allenamento"] == oggi,
            "quadro": (memoria()["quadro_chiesto"] or "").startswith(oggi)}


def azioni_per(ora, fatto=None):
    """Cosa fare all'ora `ora` (datetime con fuso): (lista di azioni, motivo). fatto: gia_fatto(), letto dai file se manca."""
    ora = ora.astimezone(ROME)
    giorno, t = ora.date(), ora.time().replace(second=0, microsecond=0)
    fatto = gia_fatto(giorno) if fatto is None else fatto
    if giorno.weekday() == 6 and SETTIMANALE_DA <= t <= SETTIMANALE_FINO:
        return ([], "riepilogo settimanale già mandato") if fatto["settimanale"] else (["settimanale"], "riepilogo della domenica")
    if giorno.weekday() >= 5:
        return [], f"{GIORNI[giorno.weekday()]}: borse chiuse"
    if not giorno_di_borsa(giorno):
        return [], f"Scalable Capital chiusa ({motivo_chiusura(giorno, 'EU')}): oggi non si può operare"
    if t >= ALLENAMENTO_DA:
        return ([], "allenamento serale già fatto oggi") if fatto["allenamento"] else (["allenamento"], "allenamento serale")
    fare, motivi, aperti, chiusa = [], [], mercati_aperti(ora), ora >= scalable(giorno)[1]
    if chiusa:
        motivi.append("Scalable Capital ha già chiuso")
    elif not aperti:
        motivi.append("nessuna borsa aperta adesso (" + ", ".join(
            f"{m} {motivo_chiusura(giorno, m) or 'fuori seduta'}" for m in ("EU", "US")) + ")")
    elif t < SCANSIONE_DA:
        motivi.append("scansioni dalle 09:15")
    else:
        passati = None if fatto["scansione"] is None else (ora - fatto["scansione"]).total_seconds() / 60
        if passati is not None and 0 <= passati < max(3, OGNI_MINUTI - 3) and not fatto.get("quadro"):     # margine per i giri in ritardo
            motivi.append(f"ultima scansione {passati:.0f} minuti fa")
        else:
            fare.append("scansione")
            motivi.append(f"scansione ogni {OGNI_MINUTI} minuti, aperti: " + ", ".join(sorted(aperti)))
    controllo = controllo_dovuto(ora, fatto["investimenti"])
    if controllo:
        fare.append("investimenti")
        motivi.append(f"controllo degli investimenti delle {controllo[-5:]}")
    return fare, "; ".join(motivi)


def orari_giri(giorno):
    """I giri nominali del cron di GitHub in un giorno, in ora di Roma (per la simulazione di una giornata)."""
    out = []
    t = dt.datetime.combine(giorno, dt.time(0, 0), dt.timezone.utc).replace(hour=7)
    fine = t.replace(hour=22, minute=55)
    while t <= fine:
        out.append(t.astimezone(ROME))
        t += dt.timedelta(minutes=5)
    return out


def ora_corrente():
    """L'ora vera di Roma, o quella di BOT_ORA ("AAAA-MM-GG HH:MM") per le prove: (datetime, simulata)."""
    s = (os.environ.get("BOT_ORA") or "").strip()
    if s:
        return dt.datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=ROME), True
    return dt.datetime.now(ROME), False


def decidi(ora=None):
    """(ora, simulata, azioni, motivo, manuale, scelta) secondo l'orario, l'avvio a mano e il primo passo."""
    if ora is None:
        ora, simulata = ora_corrente()
    else:
        simulata = True
    manuale = (os.environ.get("BOT_MANUALE") or "").strip() not in ("", "0", "false")
    scelta = (os.environ.get("BOT_AZIONE") or "auto").strip() or "auto"
    if scelta not in AZIONI_MANUALI:
        scelta = "auto"
    deciso = [a for a in (os.environ.get("BOT_DECISO") or "").strip().split("+") if a in AZIONI]
    if deciso:
        return ora, simulata, deciso, "decise all'inizio del giro", manuale, scelta
    if scelta == "solo-conferma":
        return ora, simulata, [], "solo conferma richiesta a mano", manuale, scelta
    if scelta != "auto":
        return ora, simulata, [scelta], "scelta a mano", manuale, scelta
    azioni, motivo = azioni_per(ora)
    return ora, simulata, azioni, motivo, manuale, scelta


def testo_conferma(ora, azioni, motivo, scelta, righe_dati=()):
    """Messaggio di conferma dell'avvio a mano (workflow_dispatch). righe_dati: le prove già fatte (Finnhub, cambio)."""
    import notifier
    righe = [notifier.SERVIZIO, "BOT DI TRADING: avvio manuale ricevuto",
             f"Ora: {GIORNI[ora.weekday()]} {ora:%d/%m/%Y %H:%M} (Europe/Rome)",
             f"Scelta: {scelta} · azione: {' + '.join(azioni) or 'nessuna'} ({motivo})"]
    for m, nome in (("EU", "Europa (Xetra)"), ("US", "USA (New York)")):
        s = seduta(ora.date(), m)
        if not s:
            righe.append(f"{nome}: chiusa oggi ({motivo_chiusura(ora.date(), m)})")
        else:
            stato = "aperta" if s[0] <= ora < s[1] else "chiusa adesso"
            righe.append(f"{nome}: {stato}, seduta {s[0]:%H:%M}-{s[1]:%H:%M}")
    banco = scalable(ora.date())
    righe.append("Scalable Capital: " + (f"si opera dalle {banco[0]:%H:%M} alle {banco[1]:%H:%M}" if banco else
                                         "chiusa oggi, quindi nessun segnale"))
    scudo = {m: liquidita_festiva(ora.date(), m) for m in ("EU", "US") if seduta(ora.date(), m)}
    if any(scudo.values()):
        righe.append("Scudo liquidità ridotta: ATTIVO (" + "; ".join(sorted({t for t in scudo.values() if t}))
                     + "). Ogni segnale intraday porta l'avviso sullo spread e la leva massima è 3x")
    chiavi = [f"{k} {'presente' if (os.environ.get(k) or '').strip() else 'MANCANTE'}"
              for k in ("FINNHUB_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")]
    righe += ["Segreti: " + ", ".join(chiavi), *righe_dati,
              "Riceverai tre tipi di messaggi, riconoscibili dalla prima riga:",
              f"{notifier.INTRADAY}: segnali a leva, da chiudere in giornata",
              f"{notifier.LUNGO}: COMPRA e VENDI ORA, controllo ogni ora dalle {CONTROLLO_DA:%H:%M} alle 21:45, riepilogo la domenica alle 18:00 circa",
              f"{notifier.SERVIZIO}: messaggi come questo e il report delle {ALLENAMENTO_DA:%H:%M}",
              notifier.AIUTO,
              "Se leggi questo messaggio, Telegram è configurato correttamente."]
    return "\n".join(righe)


# ---------------------------------------------------------------- esecuzione

def segreti_mancanti():
    """Su GitHub, i segreti di Telegram che mancano. Senza, il bot non deve lavorare: i messaggi resterebbero nel log e nella
    memoria risulterebbero già mandati."""
    if os.environ.get("GITHUB_ACTIONS") != "true" or a_secco():
        return []
    return [k for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID") if not (os.environ.get(k) or "").strip()]


def _blocco():
    """Un solo giro alla volta (file di blocco); ritorna il file aperto o None se un altro giro è in corso."""
    try:
        import fcntl
    except ImportError:                 # Windows: nessun blocco (su GitHub gira su Linux)
        return open(os.devnull, "w")
    fh = open(os.path.join(HERE, ".bot.lock"), "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fh
    except OSError:
        fh.close()
        return None


def esegui(azioni, ora, simulata, forza=False):
    """Fa le azioni una dopo l'altra, nello stesso processo; un errore in una non ferma le altre. La scansione comincia dagli indici
    (hourly_engine) e dai titoli che crollano (crash_alerts): è un attimo, e le chiusure e gli avvisi non aspettano le azioni. Ritorna il codice
    di uscita: 0 se sono riuscite tutte."""
    uscita = 0
    for azione in [p for a in AZIONI if a in azioni for p in (("indici", "crolli", a) if a == "scansione" else (a,))]:
        try:
            if azione == "indici":
                import hourly_engine
                codice = hourly_engine.giro(ora, storico=simulata)
            elif azione == "crolli":
                import crash_alerts
                codice = crash_alerts.giro(ora, storico=simulata)
            elif azione == "scansione":
                import signal_engine
                codice = signal_engine.esegui_scansione(ora, storico=simulata)
            elif azione == "allenamento":
                import daily_trainer
                codice = daily_trainer.allena(ora, forza=forza, storico=simulata)
            else:
                import investment_engine
                codice = investment_engine.controllo(ora) if azione == "investimenti" else investment_engine.riepilogo(ora)
        except Exception:
            traceback.print_exc()
            codice = 1
        uscita = uscita or codice
    return uscita


def simula_giornata(giorno, log=print, fonte=None, impara=False):
    """Rifà a secco la parte intraday della giornata `giorno`: ogni giro del cron con i soli dati disponibili a quell'ora,
    poi l'allenamento serale e il risultato in euro. Nel registro restano solo i casi dei giorni prima; i parametri sono quelli
    di adesso. Memoria in una cartella temporanea, nessun messaggio inviato. impara:
    alla fine i casi e i pesi allenati passano nella memoria vera del bot. Ritorna le righe del registro di quel giorno."""
    import crash_alerts
    import daily_trainer
    import hourly_engine
    import market_discovery
    import signal_engine
    if not giorno_di_borsa(giorno):
        log(f"{giorno:%d/%m/%Y}: Scalable Capital chiusa, niente da simulare")
        return []
    vecchi, data = {k: os.environ.get(k) for k in ("BOT_MEMORIA", "BOT_DRY", "BOT_ORA")}, giorno.isoformat()
    with tempfile.TemporaryDirectory(prefix="simula-") as tmp:
        for nome in (signal_engine.PESI_FILE, signal_engine.REGISTRO, market_discovery.UNIVERSO_FILE):
            if os.path.exists(percorso(nome)):
                shutil.copy(percorso(nome), os.path.join(tmp, nome))
        os.environ.update(BOT_MEMORIA=tmp, BOT_DRY="1")
        os.environ.pop("BOT_ORA", None)
        try:
            signal_engine.scrivi_registro([r for r in signal_engine.leggi_registro() if (r["data_uscita"] or r["data"]) < data])          # solo il passato
            fonte = fonte or market_discovery.FonteStorica(giorno, log=log)
            log(f"SIMULAZIONE di {GIORNI[giorno.weekday()]} {giorno:%d/%m/%Y} (dati veri di quel giorno, nessun invio)")
            scansioni = 0
            for ora in orari_giri(giorno):
                fatto = {"scansione": None, "investimenti": "9999", "settimanale": True, "allenamento": True}      # solo le scansioni
                if "scansione" in azioni_per(ora, fatto)[0]:
                    scansioni += 1
                    hourly_engine.giro(ora, storico=True, fonte=fonte, log=log)
                    crash_alerts.giro(ora, storico=True, fonte=fonte, log=log)
                    signal_engine.esegui_scansione(ora, storico=True, fonte=fonte, log=log)
            log(f"(giri di scansione simulati: {scansioni})")
            daily_trainer.allena(dt.datetime.combine(giorno, ALLENAMENTO_DA, ROME), forza=True, storico=True, fonte=fonte, log=log)
            righe = [r for r in signal_engine.leggi_registro() if r["data"] == data]
            pesi = leggi_json(signal_engine.PESI_FILE)
        finally:
            for k, v in vecchi.items():
                os.environ.pop(k, None)
            os.environ.update({k: v for k, v in vecchi.items() if v is not None})
    log(daily_trainer.riassunto_simulazione(righe, giorno, signal_engine.carica_pesi()))
    if impara:
        vecchie = [r for r in signal_engine.leggi_registro() if r["data"] != data or r["origine"] != "simulazione"]
        vivi = {(r["ticker"], r["lato"]) for r in vecchie if r["data"] == data}      # i casi veri valgono più di quelli simulati
        nuove = [r for r in righe if (r["ticker"], r["lato"]) not in vivi]
        signal_engine.scrivi_registro(vecchie + nuove)
        scrivi_json(signal_engine.PESI_FILE, pesi)
        log(f"memoria del bot aggiornata: {len(nuove)} casi della simulazione in {signal_engine.REGISTRO}, pesi in "
            f"{signal_engine.PESI_FILE}")
    return righe


def stampa_calendario(anno, log=print):
    log(f"Festivi USA (NYSE) {anno}:")
    for d, n in sorted(festivi_usa(anno).items()):
        log(f"  {d:%d/%m} {GIORNI[d.weekday()]}: {n}")
    log(f"Mezze sedute USA {anno} (chiusura 13:00 di New York = 19:00 di Roma):")
    for d, n in sorted(mezze_sedute_usa(anno).items()):
        log(f"  {d:%d/%m} {GIORNI[d.weekday()]}: {n}")
    log(f"Festivi Europa (Xetra) {anno}: anche Scalable Capital è chiusa")
    for d, n in sorted(festivi_europa(anno).items()):
        log(f"  {d:%d/%m} {GIORNI[d.weekday()]}: {n}")
    d = mezza_seduta_europa(anno)
    log(f"Mezza seduta Europa {anno} (Xetra e Scalable Capital chiudono alle 14:00):\n  {d:%d/%m} {GIORNI[d.weekday()]}: ultima seduta dell'anno")


def main(argv=()):
    argv = list(argv)
    if "--calendario" in argv:
        i = argv.index("--calendario")
        stampa_calendario(int(argv[i + 1]) if i + 1 < len(argv) else dt.date.today().year)
        return 0
    if "--simula" in argv:
        i = argv.index("--simula")
        simula_giornata(dt.date.fromisoformat(argv[i + 1]), impara="--impara" in argv)
        return 0
    ora, simulata, azioni, motivo, manuale, scelta = decidi()
    print(f"{GIORNI[ora.weekday()]} {ora:%d/%m/%Y %H:%M} Europe/Rome{' (simulata)' if simulata else ''}: "
          f"{' + '.join(azioni) or 'niente da fare'} ({motivo})", flush=True)
    mancano = segreti_mancanti()
    if mancano:                                                   # avvio a mano: giro rosso, così si vede che la prova non è riuscita
        print(f"::{'error' if manuale else 'notice'} title=Segreti mancanti::{' e '.join(mancano)}: da aggiungere in Settings, Secrets and "
              "variables, Actions. Fino ad allora il bot non fa nulla.", flush=True)
        return 1 if manuale else 0
    import notifier
    gia_letti = (os.environ.get("BOT_DECISO") or "").strip()      # il primo passo del workflow ha già risposto ai comandi
    comandi = False if simulata or gia_letti else notifier.ascolta(ora)
    if comandi and scelta == "auto":                              # /occasioni può chiedere una scansione anche subito dopo l'ultima
        azioni, motivo = azioni_per(ora)
    if "--decidi" in argv:
        partita = True
        if manuale:
            import market_discovery
            dati = (market_discovery.prova_finnhub(), notifier.riga_cambio(market_discovery.cambio_eurusd_vivo(print)))
            partita = notifier.invia(testo_conferma(ora, azioni, motivo, scelta, dati))
        uscita = os.environ.get("GITHUB_OUTPUT")
        if uscita:
            with open(uscita, "a", encoding="utf-8") as fh:
                fh.write(f"azione={'+'.join(azioni)}\nora={ora:%Y%m%d%H}\nsalva={'1' if azioni or comandi else ''}\n")
        if not partita:
            print("::error title=Conferma non arrivata::Telegram ha rifiutato il messaggio: controlla TELEGRAM_BOT_TOKEN e TELEGRAM_CHAT_ID, "
                  "e di aver scritto almeno una volta al tuo bot.", flush=True)
        return 0 if partita else 1
    if not azioni:
        return 0
    lock = _blocco()
    if lock is None:
        print("un altro giro del bot è in corso: esco", flush=True)
        return 0
    try:
        return esegui(azioni, ora, simulata, forza=(scelta != "auto"))
    finally:
        lock.close()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
