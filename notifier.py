"""Telegram: messaggi, comandi e memoria degli avvisi del giorno.

Ogni messaggio comincia con un'etichetta che dice a quale operatività appartiene; `invia` rifiuta i testi senza etichetta e
la ripete in ogni parte dei messaggi lunghi:
  ⚡ [INTRADAY A LEVA - CHIUDERE IN GIORNATA]            segnali, aggiornamenti, Quadro del mercato, promemoria di chiusura
  🏛️ [INVESTIMENTO LUNGO TERMINE - SENZA LEVA (1x)]      ACQUISTO AZIONE, VENDI ORA, acquisti in pausa, riepilogo, /stato
  ⚙️ [SERVIZIO DEL BOT - NESSUNA OPERAZIONE DA FARE]     report serale, conferma dell'avvio a mano, avvisi di errore

Comandi dalla chat (`ascolta`, all'inizio di ogni giro): /occasioni chiede il Quadro del mercato di adesso, a qualsiasi ora di
borsa aperta; /stato risponde con il conto di prova e gli investimenti attivi; /pausa ferma i nuovi segnali intraday finché non
arriva /riprendi. Valgono solo i messaggi della chat TELEGRAM_CHAT_ID; l'ultimo letto, la pausa e la richiesta del Quadro restano
in bot_state.json, così nessun comando riceve due risposte.

sent_alerts_today.json (salvato nel repository a ogni giro):
- si azzera a ogni nuovo giorno di Europe/Rome;
- niente doppioni: un solo segnale per titolo e direzione nella stessa giornata. Il passaggio da MODERATO a FORTE arriva come
  conferma della stessa operazione, con i livelli di prima; nella direzione opposta serve che la prima posizione sia chiusa;
- limiti di portafoglio: due segnali per settore nella stessa seduta e tre posizioni aperte insieme (i setup scaduti o
  annullati liberano il posto). Le operazioni sugli indici del motore di ogni ora si contano a parte: una alla volta;
- tiene i segnali inviati, per seguirli (stop toccato, target raggiunto, setup annullato o scaduto: un solo messaggio
  ciascuno), e gli stop-loss di fila: al secondo il circuit breaker sospende i nuovi segnali fino al giorno dopo;
- Quadro del mercato: alle 10:30, 13:30, 16:15 e 19:00, e ogni volta che lo chiedi con /occasioni: la direzione prevista per S&P
  500, Nasdaq 100 e oro nelle prossime 3 ore, le 3 azioni più forti (LONG) e le 3 più deboli (SHORT) di adesso e i titoli più
  vicini a un segnale. Sono idee da osservare, non segnali, e la sera il bot verifica com'è andata;
- promemoria di chiusura: alle 17:15 per i segnali europei e alle 21:40 per gli americani (15 e 20 minuti prima della
  chiusura, anche nelle mezze sedute), solo se ce n'è almeno uno ancora aperto;
- tiene i quasi-segnali di oggi, da verificare la sera (shadow trades), e gli avvisi COMPRA e VENDI ORA già mandati;
- tiene l'ora dell'ultima scansione, con cui cloud_entrypoint.py tiene il ritmo delle scansioni.

Prezzi negli avvisi: i titoli europei in euro (€457,96); quelli americani in dollari con accanto il controvalore in
euro, $31,67 (~€29,67), al cambio EUR/USD del momento, scritto con la sua ora nel messaggio stesso (se non si scarica
vale l'ultimo salvato, al massimo di 4 giorni fa); quelli delle altre borse nello stesso modo, 3.120,00 JPY (~€17,05);
gli indici in punti. Ingresso, stop-loss e target scattano sempre sul prezzo del titolo sottostante: gli euro dei titoli
in un'altra valuta sono indicativi.
Con la liquidità ridotta (fine anno, mezze sedute, volumi di mercato sotto il 70% della media) ogni segnale porta la
scritta AVVISO_LIQUIDITA e la leva massima è 3x.

Segreti (GitHub: Settings → Secrets and variables → Actions), letti solo con os.environ.get:
  TELEGRAM_BOT_TOKEN   token del bot (da @BotFather)
  TELEGRAM_CHAT_ID     la chat a cui scrivere
Senza segreti, o con BOT_DRY=1, i messaggi restano nel terminale. Il token non compare mai nei log.
Errori gestiti: rete assente o lenta (timeout 20 s, 3 tentativi), limite di Telegram (429: attesa indicata, al
massimo 30 s), errori temporanei (5xx). Un invio fallito non ferma il bot.

Uso:  python3 notifier.py --prova     manda un messaggio di prova
"""
import datetime as dt
import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import cloud_entrypoint as CE

STATO_FILE = "sent_alerts_today.json"
LIMITE = 3900                     # Telegram: al massimo 4096 caratteri per messaggio
TIMEOUT = 20
TENTATIVI = 3
INTRADAY = "⚡ [INTRADAY A LEVA - CHIUDERE IN GIORNATA]"
LUNGO = "🏛️ [INVESTIMENTO LUNGO TERMINE - SENZA LEVA (1x)]"
SERVIZIO = "⚙️ [SERVIZIO DEL BOT - NESSUNA OPERAZIONE DA FARE]"
ETICHETTE = (INTRADAY, LUNGO, SERVIZIO)
QUADRO = (dt.time(10, 30), dt.time(13, 30), dt.time(16, 15), dt.time(19, 0))       # Quadro del mercato: da quest'ora, entro un'ora
PROMEMORIA_MIN = {"EU": 15, "US": 20}            # minuti prima della chiusura: 17:15 e 21:40
APERTI = ("in attesa", "attivo")                 # stati di un segnale ancora da seguire
PASSAGGIO = "passaggio da MODERATO a FORTE"      # la conferma di un segnale già inviato: stessa operazione, livelli di prima
NOMI_MERCATO = {"EU": "Europa", "US": "USA"}
AVVERTENZA = "Non è consulenza finanziaria personalizzata."
AVVISO_LIQUIDITA = "[ATTENZIONE: LIQUIDITÀ FESTIVA RIDOTTA - VERIFICARE SPREAD SU SCALABLE]"
ERRORI_PER_AVVISO = 3
CAMBIO_RISERVA_ORE = 96           # se il cambio non si scarica vale l'ultimo salvato, al massimo di 4 giorni fa
AIUTO = ("Comandi: /occasioni (il mercato di adesso, idee LONG e SHORT), /stato (conto di prova e investimenti attivi), /pausa (niente "
         "nuovi segnali intraday) e /riprendi. Rispondo al primo giro utile, di solito entro 5-15 minuti a borse aperte ed entro un'ora "
         "nel fine settimana")


# ---------------------------------------------------------------- numeri all'italiana

def num(v, d=2, segno=False):
    """12345.678 -> "12.345,68"; negativi con il segno meno tipografico; None -> "n/d"."""
    if v is None:
        return "n/d"
    s = f"{abs(v):,.{d}f}".replace(",", "§").replace(".", ",").replace("§", ".")
    if round(abs(v), d) == 0:
        return s                                   # zero dopo l'arrotondamento: senza segno
    if v < 0:
        return "−" + s
    return ("+" + s) if segno else s


def punti(score, d=0):
    """Uno score sempre arrotondato per difetto: 64,9 non si legge 65 e 79,6 non si legge 80."""
    return num(math.floor(score * 10 ** d + 1e-6) / 10 ** d, d)


def quanti(n, uno, tanti):
    """Un numero con la sua parola, al singolare o al plurale: "1 segnale", "3 segnali"."""
    return f"{n} {uno if n == 1 else tanti}"


def prezzo(v):
    if v is None:
        return "n/d"
    return num(v, 2 if abs(v) >= 1 else 4)


def pct(v, d=2):
    return "n/d" if v is None else num(v, d, segno=True) + "%"


# ---------------------------------------------------------------- prezzi in euro e in dollari

def _cambio_ok(cambio):
    try:
        return 0.5 < float(cambio["valore"]) < 2.5
    except (TypeError, KeyError, ValueError):
        return False


def tasso(valuta, cambio):
    """Quante unità della valuta vale un euro al cambio dato ({"valore": dollari, "altri": {"GBP": {"valore", "ts"}}}); None se manca."""
    val = (valuta or "").upper()
    if val == "EUR":
        return 1.0
    if val == "USD":
        return float(cambio["valore"]) if _cambio_ok(cambio) else None
    x = ((cambio or {}).get("altri") or {}).get(val)
    return float(x["valore"]) if x and x["valore"] > 0 else None


def cambio_del_momento(stato, leggi, ora, log=print):
    """Il cambio EUR/USD per gli euro accanto ai dollari: quello di adesso (`leggi(ora)`), salvato nello stato; se non si
    scarica, l'ultimo salvato (al massimo 4 giorni fa: la sua data è scritta nel messaggio); altrimenti None."""
    try:
        c = leggi(ora)
    except Exception as e:
        c = None
        log(f"cambio EUR/USD non disponibile ({type(e).__name__}: {str(e)[:100]})")
    if _cambio_ok(c):
        stato["cambio"] = {"valore": float(c["valore"]), "ts": int(c.get("ts") or ora.timestamp()),
                           "fonte": c.get("fonte") or "Yahoo"}
        return stato["cambio"]
    vecchio = stato.get("cambio")
    if _cambio_ok(vecchio) and 0 <= ora.timestamp() - float(vecchio.get("ts") or 0) <= CAMBIO_RISERVA_ORE * 3600:
        log("cambio EUR/USD: uso l'ultimo salvato, con la sua data nel messaggio")
        return vecchio
    log("cambio EUR/USD non disponibile: avvisi solo in dollari")
    return None


def riga_cambio(cambio):
    """Per la conferma dell'avvio a mano: il cambio letto adesso, con un esempio di prezzo in dollari ed euro."""
    if not _cambio_ok(cambio):
        return ("Cambio EUR/USD: non disponibile adesso. Gli avvisi useranno l'ultimo salvato (al massimo di 4 giorni fa) "
                "o, se manca, solo i dollari.")
    quando = dt.datetime.fromtimestamp(int(cambio.get("ts") or time.time()), CE.ROME)
    return (f"Cambio EUR/USD: {num(float(cambio['valore']), 4)} ({cambio.get('fonte') or 'Yahoo'}, {quando:%d/%m %H:%M}). "
            f"Esempio di prezzo negli avvisi: {importo(140.5, 'USD', cambio)}.")


def importo(v, valuta, cambio=None, indice=False):
    """Un prezzo del sottostante: €457,96 per i titoli in euro; $31,67 (~€29,67) per quelli in dollari e 3.120,00 JPY (~€17,05)
    per le altre valute, al cambio `cambio` (tasso()); gli indici in punti, senza conversione."""
    if v is None:
        return "n/d"
    if indice:
        return f"{prezzo(v)} punti"
    val = (valuta or "").upper()
    if val == "EUR":
        return f"€{prezzo(v)}"
    x = tasso(val, cambio)
    return (f"${prezzo(v)}" if val == "USD" else f"{prezzo(v)} {val}".strip()) + (f" (~€{prezzo(v / x)})" if x else "")


def importo_fascia(lo, hi, valuta, cambio=None, indice=False):
    """Una fascia di prezzi: €56,95–56,98; $190,23–193,21 (~€178,24–181,03); 5.910,00–5.925,50 punti."""
    if indice:
        return f"{prezzo(lo)}–{prezzo(hi)} punti"
    val = (valuta or "").upper()
    if val == "EUR":
        return f"€{prezzo(lo)}–{prezzo(hi)}"
    if val == "USD":
        s = f"${prezzo(lo)}–{prezzo(hi)}"
        if _cambio_ok(cambio):
            c = float(cambio["valore"])
            s += f" (~€{prezzo(lo / c)}–{prezzo(hi / c)})"
        return s
    return f"{prezzo(lo)}–{prezzo(hi)} {valuta}".strip()


def nota_livelli(valuta, cambio=None, indice=False):
    """La riga che dice su che cosa scattano i livelli e, per i titoli in un'altra valuta, a che cambio sono gli euro."""
    if indice:
        return "I livelli sono valori dell'indice (punti), non prezzi del certificato."
    val = (valuta or "").upper()
    if val in ("", "EUR"):
        return "I livelli scattano sul prezzo del titolo sottostante, non su quello del certificato."
    x, moneta = tasso(val, cambio), "dollari" if val == "USD" else val
    if x:
        c = cambio if val == "USD" else cambio["altri"][val]
        quando = dt.datetime.fromtimestamp(int(c.get("ts") or time.time()), CE.ROME)
        return (f"I livelli scattano sul prezzo del titolo sottostante in {moneta}; gli euro sono indicativi, al cambio "
                f"EUR/{val} {num(x, 4)} ({c.get('fonte') or 'Yahoo'}, {quando:%d/%m %H:%M}).")
    return (f"I livelli scattano sul prezzo del titolo sottostante in {moneta}; controvalore in euro non disponibile "
            f"(cambio EUR/{val} non scaricato).")


# ---------------------------------------------------------------- Telegram

def configurato():
    return bool((os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip() and (os.environ.get("TELEGRAM_CHAT_ID") or "").strip())


def etichetta_di(testo):
    """L'etichetta con cui comincia il testo, o None."""
    return next((e for e in ETICHETTE if (testo or "").startswith(e)), None)


def parti(testo, limite=LIMITE):
    """Divide il testo in messaggi di al massimo `limite` caratteri, possibilmente a fine riga. Ogni parte dopo la prima
    ricomincia con l'etichetta del messaggio."""
    if len(testo or "") <= limite:
        return [testo or ""]
    etichetta = etichetta_di(testo)
    testa = f"{etichetta} (continua)\n" if etichetta else ""
    out, cur = [], ""
    spazio = limite - len(testa)
    for riga in testo.split("\n"):
        while len(riga) > spazio:
            if cur:
                out.append(cur)
                cur = ""
            out.append(riga[:spazio])
            riga = riga[spazio:]
        if cur and len(cur) + 1 + len(riga) > spazio:
            out.append(cur)
            cur = riga
        else:
            cur = f"{cur}\n{riga}" if cur else riga
    if cur:
        out.append(cur)
    return out[:1] + [testa + p for p in out[1:]]


def _invia_parte(tok, chat, testo, log):
    data = urllib.parse.urlencode({"chat_id": chat, "text": testo, "disable_web_page_preview": "true"}).encode()
    for tentativo in range(TENTATIVI):
        ultimo = tentativo == TENTATIVI - 1
        try:
            req = urllib.request.Request(f"https://api.telegram.org/bot{tok}/sendMessage", data=data)
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                if json.load(r).get("ok"):
                    return True
            log("Telegram: risposta senza conferma di invio")
            return False
        except urllib.error.HTTPError as e:
            if e.code == 429 and not ultimo:
                try:
                    attesa = int(json.load(e).get("parameters", {}).get("retry_after", 5))
                except Exception:
                    attesa = 5
                time.sleep(min(max(attesa, 1), 30))
                continue
            if 500 <= e.code < 600 and not ultimo:
                time.sleep(2 * (tentativo + 1))
                continue
            log(f"Telegram: errore HTTP {e.code}" + (" (token o chat non validi?)" if e.code in (400, 401, 403, 404) else ""))
            return False
        except Exception as e:                       # rete assente, timeout, risposta non leggibile
            if not ultimo:
                time.sleep(2 * (tentativo + 1))
                continue
            log(f"Telegram: invio non riuscito ({type(e).__name__})")
            return False
    return False


def invia(testo, log=print):
    """Invia il testo (in più messaggi se è lungo). In prova a secco o senza segreti lo stampa nel terminale.
    Ritorna False solo se un invio vero non è riuscito (il bot allora riprova al giro dopo). Un testo senza una delle tre
    etichette nella prima riga è un errore di programmazione: non parte."""
    if not etichetta_di(testo):
        raise ValueError("messaggio senza etichetta: " + (testo or "")[:60])
    log = log or (lambda *_: None)
    if CE.a_secco():
        log("----- messaggio Telegram (prova a secco, non inviato) -----\n" + testo + "\n-----")
        return True
    if not configurato():
        log("----- messaggio (Telegram non configurato: solo nel terminale) -----\n" + testo + "\n-----")
        return True
    tok = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    chat = (os.environ.get("TELEGRAM_CHAT_ID") or "").strip()
    ok = True
    for p in parti(testo):
        ok = _invia_parte(tok, chat, p, log) and ok
    log("Telegram: messaggio inviato" if ok else "Telegram: messaggio NON inviato")
    return ok


# ---------------------------------------------------------------- comandi dalla chat: /occasioni, /stato, /pausa, /riprendi

def _messaggi_nuovi(m, adesso):
    """I messaggi mandati al bot dopo l'ultimo letto, dal più vecchio (getUpdates di Telegram, che li conserva per 24 ore). m:
    CE.memoria(). Dopo una settimana senza messaggi Telegram ricomincia da un update_id a caso: in quel caso non si filtra
    sul numero ma sull'ora, altrimenti il comando andrebbe perso."""
    ultimo, quando = int(m["ultimo_update_id"] or 0), float(m["ultimo_comando"] or 0)
    in_fila = adesso - quando < 6 * 86400
    dati = {"timeout": 0, "allowed_updates": '["message"]', **({"offset": ultimo + 1} if in_fila else {})}
    tok = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    req = urllib.request.Request(f"https://api.telegram.org/bot{tok}/getUpdates", data=urllib.parse.urlencode(dati).encode())
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        arrivati = json.load(r).get("result") or []
    return sorted((u for u in arrivati if (u["update_id"] > ultimo if in_fila else (u.get("message") or {}).get("date", 0) > quando)),
                  key=lambda u: u["update_id"])


def comando_di(testo):
    """Il comando scritto in un messaggio, con o senza la barra: "occasioni", "stato", "pausa", "riprendi"; "aiuto" per ogni altro
    comando con la barra; None se non è un comando."""
    prima = ((testo or "").split() or [""])[0]
    parola = prima.lstrip("/").partition("@")[0].lower()
    return parola if parola in ("occasioni", "stato", "pausa", "riprendi") else "aiuto" if prima.startswith("/") else None


def ascolta(ora, log=print):
    """Legge i comandi arrivati dalla chat e risponde. Ritorna True se bot_state.json è cambiato. La pausa vale subito; il
    messaggio si segna come letto solo se la risposta è partita. Un problema di rete non ferma mai il giro."""
    if CE.a_secco() or not configurato():
        return False
    m, chat = CE.memoria(), (os.environ.get("TELEGRAM_CHAT_ID") or "").strip()
    try:
        nuovi = _messaggi_nuovi(m, ora.timestamp())
    except Exception as e:                           # mai il testo dell'errore: potrebbe contenere l'indirizzo con il token
        log(f"Telegram: comandi non letti ({type(e).__name__} {getattr(e, 'code', '')})")
        return False
    if not nuovi:
        return False
    miei = [u["message"] for u in nuovi if str(((u.get("message") or {}).get("chat") or {}).get("id")) == chat]
    comandi = [c for c in map(comando_di, (x.get("text") for x in miei)) if c]
    ordini = [c for c in comandi if c in ("pausa", "riprendi")][-1:]              # tra pausa e riprendi vale l'ultimo
    era_in_pausa = m["in_pausa_dal"] if m["paused"] else None
    if ordini == ["pausa"] and not m["paused"]:
        m.update(paused=True, in_pausa_dal=f"{ora:%Y-%m-%dT%H:%M}")
    elif ordini == ["riprendi"]:
        m.update(paused=False, in_pausa_dal=None)
    chiuso = "occasioni" in comandi and not CE.mercati_di_ingresso(ora)           # a borse aperte risponde la scansione di questo giro
    CE.ricorda(paused=m["paused"], in_pausa_dal=m["in_pausa_dal"],
               quadro_chiesto=f"{ora:%Y-%m-%dT%H:%M}" if "occasioni" in comandi and not chiuso else m["quadro_chiesto"])
    try:
        testi = [testo_pausa_intraday(m["in_pausa_dal"]) if c == "pausa" else testo_ripresa(era_in_pausa, ora) if c == "riprendi"
                 else _risposta_stato(ora, m, log) if c == "stato" else testo_quadro_chiuso(ora) if c == "occasioni"
                 else f"{SERVIZIO} -> COMANDI\n{AIUTO}."
                 for c in dict.fromkeys(ordini + [c for c in comandi if c in ("stato", "aiuto") or c == "occasioni" and chiuso])]
        ok = all([invia(t, log=log) for t in testi])
    except Exception as e:
        log(f"Telegram: risposta ai comandi non riuscita ({type(e).__name__}: {str(e)[:100]})")
        ok = False
    if comandi:
        log("comandi ricevuti: " + ", ".join(comandi))
    if ok:
        CE.ricorda(ultimo_update_id=nuovi[-1]["update_id"],
                   ultimo_comando=max([m["ultimo_comando"] or 0] + [(u.get("message") or {}).get("date", 0) for u in nuovi]))
    return True


def _risposta_stato(ora, m, log):
    import investment_engine as IE
    import paper_portfolio as PP
    S, P = IE.carica(), PP.carica(ora.date())
    cambio = IE.prezzi_di_adesso(S, ora, log)
    return testo_stato(S["attivi"], PP.riassunto(P, S["attivi"], ora.date()), carica_stato(ora.date()), m, ora, cambio,
                       IE.REGOLE["posizioni_max"], S["zone"], S["in_attesa"])


# ---------------------------------------------------------------- memoria del giorno

def stato_vuoto(giorno):
    return {"data": giorno.isoformat(), "segnali": {}, "osservati": {}, "ombre": {}, "ogni_ora": {}, "crolli": {}, "quadri": {}, "idee": {},
            "promemoria": {}, "stop_di_fila": [], "sospeso": None, "pausa": None, "invii": [], "errori_consecutivi": 0,
            "avviso_errori": None, "ultima_scansione": None}


def carica_stato(giorno):
    """Lo stato degli avvisi di oggi (Europe/Rome); un giorno nuovo riparte da zero, tranne l'ultimo cambio EUR/USD."""
    s = CE.leggi_json(STATO_FILE)
    if not isinstance(s, dict) or s.get("data") != giorno.isoformat():
        vecchio = s if isinstance(s, dict) else {}
        s = stato_vuoto(giorno)
        s["errori_consecutivi"] = int(vecchio.get("errori_consecutivi") or 0)
        if _cambio_ok(vecchio.get("cambio")):
            s["cambio"] = vecchio["cambio"]        # l'ultimo cambio EUR/USD resta come riserva
    for k, v in stato_vuoto(giorno).items():
        s.setdefault(k, v)
    return s


def salva_stato(stato):
    CE.scrivi_json(STATO_FILE, stato)


def invia_una_volta(testo, ora, tipo, ticker, log=print):
    """Manda un COMPRA o un VENDI ORA e lo scrive tra gli avvisi di oggi; se oggi è già partito non lo ripete. Ritorna False solo
    se l'invio non è riuscito."""
    stato = carica_stato(ora.date())
    if any(x.get("tipo") == tipo and x.get("ticker") == ticker for x in stato["invii"]):
        log(f"{tipo} {ticker}: già inviato oggi")
        return True
    if not invia(testo, log=log):
        return False
    stato["invii"].append({"ora": f"{ora:%H:%M}", "tipo": tipo, "ticker": ticker})
    salva_stato(stato)
    return True


def posizioni_aperte(stato, aperti):
    """I segnali ancora in attesa o attivi nelle borse aperte. Non contano quelli di una borsa per cui è già partito il
    promemoria di chiusura."""
    return {t: s for t, s in stato["segnali"].items() if s.get("stato") in APERTI and s.get("mercato") in aperti
            and s.get("mercato") not in stato["promemoria"]}


def chiudi_fine_seduta(stato, aperti):
    """A borsa chiusa i segnali di quel mercato non si seguono più: l'esito lo calcola l'allenamento serale."""
    for s in stato["segnali"].values():
        if s.get("stato") in APERTI and s.get("mercato") not in aperti:
            s.update(stato="chiuso", esito="FINE SEDUTA")


def insieme(nomi):
    """"A", "A e B", "A, B e C"."""
    return " e ".join(x for x in (", ".join(nomi[:-1]), nomi[-1]) if x)


def decidi_invio(stato, v, W, aperti):
    """(invia?, motivo). Un solo segnale per titolo e direzione, salvo la conferma PASSAGGIO, circuit breaker, al massimo due
    segnali per settore e tre posizioni aperte insieme (i limiti in «filtri»)."""
    f = W["filtri"]
    prima = stato["segnali"].get(v["ticker"])
    aperta = bool(prima) and prima.get("stato") in APERTI
    if prima and prima["lato"] == v["lato"] and not (aperta and prima["classe"] == "MODERATO" and v["classe"] == "FORTE"
                                                     and not prima.get("forte_dalle")):
        return False, f"già inviato oggi alle {prima['ora']} ({prima['classe']} {prima['lato']})"
    if aperta and prima["lato"] != v["lato"]:
        return False, f"già aperta la posizione opposta, LEVA {prima['lato']} delle {prima['ora']}"
    if stato.get("pausa"):
        return False, f"segnali in pausa {stato['pausa']}, si riparte con /riprendi"
    if stato.get("sospeso"):
        return False, f"circuit breaker: nuovi segnali sospesi dalle {stato['sospeso']} dopo {f['stop_di_fila_max']} stop-loss di fila"
    altri = {t: s for t, s in stato["segnali"].items() if t != v["ticker"]}
    stesso = [t for t, s in altri.items() if s.get("gruppo") == v.get("gruppo")
              and (s.get("stato") in APERTI or s.get("esito") in ("STOP", "TARGET", "FINE SEDUTA"))]
    if len(stesso) >= f["segnali_per_settore"]:
        ci = "ci sono" if len(stesso) > 1 else "c'è"
        return False, f"limite per settore: oggi {ci} già {insieme(stesso)} ({v.get('gruppo')})"
    aperte = [t for t in posizioni_aperte(stato, aperti) if t != v["ticker"]]
    if len(aperte) >= f["posizioni_max"]:
        return False, f"limite di posizioni: già aperte {insieme(aperte)}"
    if not prima:
        return True, "nuovo titolo"
    if prima["lato"] != v["lato"]:
        return True, f"cambio di direzione ({prima['lato']} → {v['lato']})"
    return True, PASSAGGIO


def registra_invio(stato, v, motivo, cambio=None):
    stato["segnali"][v["ticker"]] = {
        "lato": v["lato"], "classe": v["classe"], "score": round(v["score"], 2), "ora": f"{v['ora']:%H:%M}",
        "ts": int(v["ora"].timestamp()), "mercato": v["mercato"], "nome": v["nome"], "valuta": v["valuta"],
        "gruppo": v.get("gruppo") or "", "regola": v["regola"], "timing": v["timing"], "limite": v["limite"],
        "valido_fino": int(v["valido_fino"].timestamp()), "stop": v["stop"], "target": v["target"], "leva": v["leva"],
        "quota_pct": v["quota_pct"], "stato": "in attesa", "ingresso": None, "motivo": motivo,
        "cambio_ingresso": float(cambio["valore"]) if v["valuta"] == "USD" and _cambio_ok(cambio) else None}
    stato["invii"].append({"ora": f"{v['ora']:%H:%M}", "tipo": "segnale", "ticker": v["ticker"],
                           "classe": v["classe"], "lato": v["lato"]})


def segna_conferma(stato, v):
    """Il segnale già inviato passa a FORTE: ingresso, stop, target e leva restano i suoi."""
    stato["segnali"][v["ticker"]]["forte_dalle"] = f"{v['ora']:%H:%M}"
    stato["invii"].append({"ora": f"{v['ora']:%H:%M}", "tipo": "conferma", "ticker": v["ticker"], "classe": v["classe"], "lato": v["lato"]})


def quadro_dovuto(stato, ora, chiesto=None):
    """Il Quadro del mercato da mandare adesso: "chiesto" se l'utente ha scritto /occasioni, altrimenti la fascia ("10:30", "13:30",
    "16:15" o "19:00") non ancora mandata, se i segnali non sono in pausa; None se non serve."""
    if chiesto:
        return "chiesto"
    if stato.get("pausa"):
        return None
    for da in QUADRO:
        fino = (dt.datetime.combine(ora.date(), da) + dt.timedelta(hours=1)).time()
        if da <= ora.time() < fino and f"{da:%H:%M}" not in stato["quadri"]:
            return f"{da:%H:%M}"
    return None


def segna_quadro(stato, fascia, ora):
    """Il Quadro è partito: vale anche per la fascia di adesso, così chi lo ha appena chiesto non lo riceve due volte."""
    stato["quadri"][fascia] = f"{ora:%H:%M}"
    if fascia == "chiesto" and (altra := quadro_dovuto(stato, ora)):
        stato["quadri"][altra] = f"{ora:%H:%M}"
    stato["invii"].append({"ora": f"{ora:%H:%M}", "tipo": "quadro", "fascia": fascia})


def promemoria_dovuti(stato, ora, aperti):
    """Le borse per cui è ora del promemoria di chiusura: 17:15 per l'Europa, 21:40 per gli USA (prima nelle mezze sedute),
    se c'è almeno un segnale ancora aperto."""
    return [m for m, s in sorted(aperti.items()) if m not in stato["promemoria"]
            and ora >= s[1] - dt.timedelta(minutes=PROMEMORIA_MIN[m])
            and any(x.get("stato") in APERTI and x.get("mercato") == m for x in stato["segnali"].values())]


def segna_promemoria(stato, mercato, ora):
    stato["promemoria"][mercato] = f"{ora:%H:%M}"
    stato["invii"].append({"ora": f"{ora:%H:%M}", "tipo": "promemoria", "mercato": mercato})


def errore_scansione(stato, errore, ora, log=print, conto=None, cosa="scansioni di fila non riuscite"):
    """Conta le scansioni fallite di fila; alla terza manda un solo avviso al giorno. conto: il dizionario con il contatore, se non è
    quello delle scansioni (il motore di ogni ora ha il suo: un guasto lì non si confonde con le scansioni riuscite)."""
    c = stato if conto is None else conto
    c["errori_consecutivi"] = int(c.get("errori_consecutivi") or 0) + 1
    if c["errori_consecutivi"] >= ERRORI_PER_AVVISO and c.get("avviso_errori") != stato["data"]:
        invia(f"{SERVIZIO}\n{c['errori_consecutivi']} {cosa} (ultima alle {ora:%H:%M}).\n"
              f"Errore: {str(errore)[:300]}\nIl bot riprova da solo al prossimo giro.", log=log)
        c["avviso_errori"] = stato["data"]


def scansione_riuscita(stato):
    stato["errori_consecutivi"] = 0


# ---------------------------------------------------------------- testi: intraday a leva

def quota_euro(conto, quota_pct, netto_leva_pct):
    """Quanto vale in euro un risultato netto con leva sulla quota investita: 15% di 10.000 € a −5% = −75 €."""
    return conto * quota_pct / 100 * netto_leva_pct / 100


def commissioni(W):
    """Quanto costano in euro i due ordini di un'operazione, acquisto e vendita (parametri.commissione_eur in model_weights.json)."""
    return round(2 * float(((W or {}).get("parametri") or {}).get("commissione_eur") or 0), 2)


def netto_in_euro(netto_pct, leva=1, cambio_ingresso=None, cambio_uscita=None):
    """Il rendimento % in euro del capitale investito in un titolo: il netto sul sottostante per la leva, poi il cambio
    EUR/USD tra l'ingresso e l'uscita (titoli in dollari). Il cambio pesa una volta sola: la leva moltiplica il movimento del
    titolo, non quello del dollaro."""
    fx = cambio_ingresso / cambio_uscita if cambio_ingresso and cambio_uscita else 1.0
    return ((1 + netto_pct * leva / 100) * fx - 1) * 100


def _netto_adesso(rend_pct, s, cambio, spread):
    """Il risultato di un segnale al cambio di adesso, come testo: "circa −13,9% sul capitale investito, spread e cambio compresi"."""
    fx = (s.get("cambio_ingresso"), float(cambio["valore"])) if s.get("cambio_ingresso") and _cambio_ok(cambio) else ()
    return (f"circa {pct(netto_in_euro(rend_pct - spread, s.get('leva') or 1, *fx), 1)} sul capitale investito, "
            + ("spread e cambio compresi" if fx else "spread compreso"))


def euro(v, segno=True, d=0):
    """+€243 / −€212: importi del conto, di norma senza centesimi."""
    if v is None:
        return "n/d"
    s = num(abs(v), d)
    return ("" if round(abs(v), d) == 0 else "−" if v < 0 else "+" if segno else "") + "€" + s


def riga_conto(c):
    """Il saldo del conto di prova in una riga (c: paper_portfolio.riassunto)."""
    return (f"Conto di prova: {euro(c['saldo'], False, 2)}, {pct(c['rend_pct'])} dai {euro(c['iniziale'], False)} virtuali del "
            f"{dt.date.fromisoformat(c['dal']):%d/%m/%Y}")


def _misure(v):
    """Le misure della regola in una riga: solo quelle che la regola controlla."""
    import signal_engine as SE
    m, out = v["misure"], []
    for k in SE.REGOLE[v["regola"]]["condizioni"]:
        nome, _, d, unita = SE.MISURE[k]
        out.append(f"{nome} {num(m[k], d, segno=k in ('gap', 'indice_oggi', 'forza_relativa'))}{unita}")
    return " · ".join(out)


def prova_storica(p):
    """La prova storica di una regola, in una riga: va in ogni avviso."""
    return (f"{p['casi']} casi in {p['sedute']} sedute: in guadagno il {num(p['in_guadagno_pct'], 1)}%, in media "
            f"{pct(p['netto_medio_pct'])} a operazione (senza leva, spread compreso). È un margine piccolo e il passato non "
            f"lo garantisce: può perdere")


def _riga_prova(v):
    """La prova storica della regola del segnale; per le società europee fuori dagli indici è la loro, più debole."""
    if v.get("altri"):
        return (f"Prova storica della regola sulle società europee fuori dai grandi indici, come questa: {prova_storica(v['prova'])}. "
                f"Qui ha reso meno che sugli altri titoli: per questo il segnale è al massimo MODERATO")
    return f"Prova storica della regola: {prova_storica(v['prova'])}"


def testo_segnale(v, motivo="", cambio=None, W=None):
    """Avviso di un segnale FORTE o MODERATO. I prezzi dei titoli in dollari hanno accanto il controvalore in euro al
    cambio EUR/USD `cambio` (quello della scansione)."""
    val, ind, scudo = v["valuta"], v["ticker"].startswith("^"), v.get("scudo")
    conto = ((W or {}).get("dimensionamento") or {}).get("conto_esempio_eur") or 10000
    imp = lambda x: importo(x, val, cambio, ind)          # noqa: E731
    verso, prodotto = ("acquisto", "LONG") if v["lato"] == "LONG" else ("vendita", "SHORT")
    chiudi = v["fine_seduta"] - dt.timedelta(minutes=PROMEMORIA_MIN[v["mercato"]])
    righe = [f"{INTRADAY} -> LEVA {v['lato']}"]
    if scudo:
        righe.append(AVVISO_LIQUIDITA)
    righe += [f"SEGNALE {v['classe']} · score {punti(v['score'])}/100 · leva massima {v['leva']}x"
              + (f" · {motivo}" if motivo and motivo != "nuovo titolo" else ""),
              f"{v['ticker']} · {v['nome']} ({v['borsa']}, {val}) · ore {v['ora']:%H:%M}",
              f"Ingresso sottostante: {imp(v['ingresso'])} | Stop-Loss: {imp(v['stop'])} | Target: {imp(v['target'])}"]
    if v["timing"] == "ENTRA ORA":
        righe.append(f"ENTRA ORA, {'non sopra' if v['lato'] == 'LONG' else 'non sotto'} {imp(v['limite'])}: valido fino alle "
                     f"{v['valido_fino']:%H:%M}, poi lascia perdere")
    else:
        righe.append(f"ATTENDI PREZZO TARGET: ordine limite di {verso} a {imp(v['limite'])}, tra VWAP ed EMA9 "
                     f"({importo_fascia(*v['fascia'], val, cambio, ind)}), valido fino alle {v['valido_fino']:%H:%M}. Gap di apertura "
                     f"estremo ({num(v['gap_atr'], 1, True)} ATR): vietato entrare subito")
    eur = lambda x: euro(quota_euro(conto, v["quota_pct"], x))          # noqa: E731
    meno_ordini = f", meno {euro(commissioni(W), False, 2)} di commissioni" if commissioni(W) else ""
    righe += [f"CHIUDI IN GIORNATA: se non scattano prima lo stop o il target, chiudi a mano entro le {chiudi:%H:%M}",
              f"Dimensione: {num(v['quota_pct'], 0)}% del conto. Con leva {v['leva']}x, spread compreso: allo stop "
              f"{pct(-v['perdita_stop_pct'], 1)} del capitale investito, al target {pct(v['guadagno_target_pct'], 1)} "
              f"(su un conto di €{num(conto, 0)}: {eur(-v['perdita_stop_pct'])} e {eur(v['guadagno_target_pct'])}{meno_ordini})",
              f"Perché: regola {v['regola']} · {_misure(v)}",
              _riga_prova(v),
              "Conferme: " + ", ".join(f"{k} {'al rialzo' if s > 0 else 'al ribasso' if s < 0 else 'piatto'}" for k, s in v["orizzonti"].items())
              + f" · {v['indice']['testo']} · {v['settore']['testo']}"]
    m = v.get("macro") or {}
    if m.get("vix") is not None or m.get("tnx_pct") is not None:
        righe.append(f"Macro: VIX {num(m.get('vix'))}, rendimento del Treasury a 10 anni {pct(m.get('tnx_pct'))} oggi"
                     + (" (10 punti in meno ai titoli tecnologici e di crescita)" if v["tassi"] else ""))
    righe += [f"Oggi alle {q:%H:%M} la {ente} decide sui tassi: possibili scossoni. Se la posizione è ancora aperta, valuta di chiuderla prima"
              for ente, q in v.get("annunci") or []]
    righe += [v["conti"]["testo"],
              f"Prezzo del sottostante {imp(v['prezzo'])} delle {v['ora_dati']:%H:%M} ({v['fonte_prezzo']})"
              + (f", in ritardo di {v['ritardo']:.0f} minuti: controlla quello vero su Scalable prima di entrare" if v["ritardo"] >= 5 else ""),
              f"Su Scalable: ETP a leva (Leverage Shares, WisdomTree) o certificato Turbo/Factor {prodotto} su {v['nome']}, leva "
              f"prudenziale fino a {v['leva']}x, sempre con un Ordine Limite"
              + (f". Mai oltre {W['filtri']['leva_scudo'] if W else 3}x finché la liquidità è ridotta: {scudo['motivo']}" if scudo else ""),
              nota_livelli(val, cambio, ind), AVVERTENZA]
    return "\n".join(righe)


def testo_conferma(v, prima, cambio=None):
    """Un segnale MODERATO già inviato che diventa FORTE. È la stessa operazione: valgono i livelli del primo avviso."""
    val, ind, quando = v["valuta"], v["ticker"].startswith("^"), dt.datetime.fromtimestamp(prima["valido_fino"], v["ora"].tzinfo)
    imp = lambda x: importo(x, val, cambio, ind)          # noqa: E731
    righe = [f"{INTRADAY} -> LEVA {v['lato']}", *([AVVISO_LIQUIDITA] if v.get("scudo") else []),
             f"CONFERMA: il segnale delle {prima['ora']} passa da MODERATO a FORTE · score {punti(v['score'])}/100 · ore {v['ora']:%H:%M}",
             f"{v['ticker']} · {v['nome']} ({v['borsa']}, {val}): adesso {imp(v['prezzo'])}",
             "È la stessa operazione: non aggiungere altro capitale. Valgono i livelli di prima",
             f"Ingresso sottostante: {imp(prima['ingresso'] or prima['limite'])} | Stop-Loss: {imp(prima['stop'])} | Target: {imp(prima['target'])} | "
             f"leva massima {prima['leva']}x"]
    if prima["stato"] == "in attesa":
        righe.append(f"Se non sei ancora entrato: l'Ordine Limite delle {prima['ora']} "
                     + (f"vale fino alle {quando:%H:%M}, poi lascia perdere" if v["ora"] < quando else f"è scaduto alle {quando:%H:%M}, lascia perdere"))
    return "\n".join(righe + [f"Perché: regola {v['regola']} · {_misure(v)}", nota_livelli(val, cambio, ind), AVVERTENZA])


def _riga_previsione(p):
    """La direzione prevista per un indice o per l'oro nelle prossime 3 ore. p: hourly_engine.quadro()."""
    verso = "LONG" if p["atteso"] > 0 else "SHORT"
    if p["aperta"]:
        cosa = f"SEGNALE {p['aperta']['lato']} aperto dalle {p['aperta']['ora']}"
    elif abs(p["atteso"]) >= p["soglia"]:
        cosa = f"{verso}, sopra la soglia" + ("" if p["manda"] else ", ma l'oro lo osservo soltanto: nelle prove è in pareggio")
    elif abs(p["atteso"]) >= p["soglia"] / 2:
        cosa = f"{verso} debole, nessun segnale"
    else:
        cosa = "FLAT, nessuna direzione"
    return (f"- {p['nome']}: {cosa}. Atteso {pct(p['atteso'])} in 3 ore (segnale da {num(p['soglia'], 2)}% in su) · dalle 9:00 "
            f"{pct(p['oggi'])}, ultima ora {pct(p['ora'])}")


def _riga_idea(i, v, cambio):
    """Un'azione forte o debole di adesso, con il suo stop."""
    d = v["idea"]
    return (f"{i}. {v['ticker']} · {v['nome']}: {importo(v['prezzo'], v['valuta'], cambio)}, {pct(v.get('var_pct'))} da ieri, volume "
            f"{num(v['rvol'], 1)} volte la media · stop {importo(d['stop'], v['valuta'])}, a {num(d['stop_pct'], 1)}% da qui, chiudi entro le "
            f"{v['fine_seduta'] - dt.timedelta(minutes=PROMEMORIA_MIN[v['mercato']]):%H:%M}")


def testo_quadro(ora, aperti, indici, idee, vicini, bilancio, cambio=None, fermi=""):
    """Il Quadro del mercato: indici, oro, le azioni più forti e più deboli, i titoli più vicini a un segnale. aperti: le borse in cui
    si può entrare; indici: hourly_engine.quadro(); idee: {"LONG": [...], "SHORT": [...]} (signal_engine.idee); vicini: i titoli
    con lo score più alto; bilancio: (numero, % in guadagno, media %) delle idee già verificate, None se sono troppo poche; fermi:
    perché oggi non partono nuovi segnali, se è così."""
    import signal_engine as SE
    righe = [f"{INTRADAY} -> QUADRO DEL MERCATO",
             f"Ore {ora:%H:%M} · si può entrare in: {insieme([NOMI_MERCATO[m] for m in sorted(aperti)])}",
             "Sono IDEE DA OSSERVARE, non segnali: quelli arrivano da soli, con scritto SEGNALE" + (f". Adesso sono fermi: {fermi}" if fermi else "")]
    if indici:
        righe += ["INDICI USA E ORO, le prossime 3 ore:", *map(_riga_previsione, indici)]
    for lato, titolo in (("LONG", "AZIONI PIÙ FORTI ADESSO (idee LONG)"), ("SHORT", "AZIONI PIÙ DEBOLI ADESSO (idee SHORT)")):
        righe.append(titolo + (":" if idee[lato] else ": nessuna con volumi sopra la media e dalla parte giusta del VWAP"))
        righe += [_riga_idea(i, v, cambio) for i, v in enumerate(idee[lato], 1)]
    if vicini:
        righe.append("I PIÙ VICINI A UN SEGNALE:")
        righe += [f"- {v['ticker']} · {v['nome']}: {v['lato']}, score {punti(v['score'])}/100, manca: {'; '.join(v['veto'] + v['blocchi']) or 'niente'}"
                  for v in vicini]
    p = SE.PROVA_IDEE
    righe.append(f"Attenzione: nelle prove le azioni scelte così, a ogni ora, hanno PERSO in media {num(-p['media_pct'], 3)}% a operazione, spread "
                 f"compreso e commissioni escluse ({num(p['casi'], 0)} casi in {p['sedute']} sedute, {num(p['in_guadagno_pct'], 1)}% in guadagno)"
                 + (f". Dal vivo, ultimi 60 giorni: {bilancio[0]} idee, {num(bilancio[1], 1)}% in guadagno, in media {pct(bilancio[2])}" if bilancio else "")
                 + ". Se vuoi operare comunque: quota piccola, leva al massimo 2x, sempre lo stop")
    return "\n".join(righe + [AVVERTENZA])


def testo_quadro_chiuso(ora):
    """Risposta a /occasioni quando non si può entrare da nessuna parte."""
    q, aperti = ora, CE.mercati_aperti(ora)
    while not CE.mercati_di_ingresso(q):
        q += dt.timedelta(minutes=5)
    festa = CE.motivo_chiusura(ora.date(), "EU")
    perche = ("è l'ultima ora di seduta: adesso si chiude, non si apre" if aperti else
              f"su Scalable oggi non si opera ({festa})" if festa and ora.weekday() < 5 else "le borse sono chiuse")
    return "\n".join([f"{INTRADAY} -> QUADRO DEL MERCATO",
                      f"Ore {ora:%H:%M}: {perche}. Si riparte {CE.GIORNI[q.weekday()]} {q:%d/%m} alle {q:%H:%M}: riscrivimi /occasioni da "
                      "quell'ora e ti mando indici, oro e azioni più forti e più deboli del momento.", AVVERTENZA])


def testo_ora(p, g, ora, W):
    """Un segnale del motore di ogni ora (hourly_engine.py). p: l'operazione; g: il suo gruppo, con le prove."""
    conto, spread = W["dimensionamento"]["conto_esempio_eur"], W["parametri"]["spread_indici_pct"]
    side, esci, investito = 1 if p["lato"] == "LONG" else -1, dt.datetime.fromtimestamp(p["esci_ts"], CE.ROME), conto * p["quota_pct"] / 100
    entro, dati = ora + dt.timedelta(minutes=10), dt.datetime.fromtimestamp(p["prezzo_ts"], CE.ROME)
    prezzo_ora, fonte = (p["indice"], "indice") if p.get("indice") else (p["prezzo"], f"future, dato delle {dati:%H:%M}")
    perdita, resa = p["leva"] * (p["stop_pct"] + spread), p["leva"] * (abs(p["atteso"]) - spread) / 100          # resa: per ogni euro investito
    atteso, ordini = investito * resa, commissioni(W)
    resto = round(atteso - ordini, 2)
    vale = f"su €{num(investito, 0)} investiti vale in media circa {euro(atteso, d=2)}"
    if resto > 0:
        margine = f"È un margine minuscolo: {vale}" + (f", {euro(resto, d=2)} tolti {euro(ordini, False, 2)} per i due ordini" if ordini else "")
    else:
        pari = math.ceil(ordini / max(resa, 1e-6) / 100) * 100
        margine = (f"LE COMMISSIONI SI MANGIANO IL GUADAGNO: {vale}, ma i due ordini costano {euro(ordini, False, 2)}. In media conviene solo da circa "
                   f"€{num(pari, 0)} investiti in su, cioè con un conto da €{num(math.ceil(pari / p['quota_pct'] / 10) * 1000, 0)}: con meno, puoi saltarlo")
    righe = [f"{INTRADAY} -> LEVA {p['lato']}", *([AVVISO_LIQUIDITA] if p["scudo"] else []),
             f"SEGNALE DI OGNI ORA · {p['classe']} · leva massima {p['leva']}x",
             f"{p['nome']} · ore {ora:%H:%M}",
             f"ENTRA ORA, valido fino alle {entro:%H:%M}, e CHIUDI ALLE {esci:%H:%M}: te lo ricordo io",
             f"Adesso: {num(prezzo_ora)} punti ({fonte}) | Stop-Loss: {num(prezzo_ora * (1 - side * p['stop_pct'] / 100))} punti "
             f"({pct(-side * p['stop_pct'])}). Nessun target: si esce a tempo",
             f"Dimensione: {num(p['quota_pct'], 0)}% del conto. Con leva {p['leva']}x, spread compreso, lo stop costa {pct(-perdita, 1)} del capitale "
             f"investito (su un conto di €{num(conto, 0)}: {euro(-investito * perdita / 100)})",
             f"Perché: il modello prevede {pct(p['atteso'])} nelle prossime {round((p['esci_ts'] - p['ts']) / 3600)} ore (segnale da {num(g['soglia'], 2)}% in su). "
             f"{p['nome']} {pct(p['oggi'])} dalle 9:00, {pct(p['ultima_ora'])} nell'ultima ora, {pct(p['sma50'], 1)} dalla media a 50 sedute",
             "Prova storica, spread compreso e senza leva: " + "; ".join(
                 f"{nome} {num(n, 0)} operazioni, {num(vinte, 1)}% in guadagno, in media {pct(media, 3)}" for nome, n, _, vinte, media in g["prova"]),
             margine,
             f"Su Scalable: certificato Turbo o Factor {p['lato']} su {p['nome']}, leva fino a {p['leva']}x, con un Ordine Limite e lo stop-loss subito"
             + (f". Mai oltre {W['filtri']['leva_scudo']}x finché la liquidità è ridotta: {p['scudo']}" if p["scudo"] else ""),
             AVVERTENZA]
    return "\n".join(righe)


def testo_ora_chiudi(p, tipo, ora, cambio, W):
    """CHIUDI ORA per un'operazione del motore di ogni ora: tipo "STOP" o "TEMPO"."""
    side = 1 if p["lato"] == "LONG" else -1
    fine = p["stop"] if tipo == "STOP" else p.get("ultimo")
    righe = [f"{INTRADAY} -> CHIUDI ORA", f"{p['nome']} · LEVA {p['lato']} {p['leva']}x · segnale di ogni ora delle {p['ora']} ({p['classe']})",
             "STOP-LOSS TOCCATO: se non è scattato da solo, chiudi adesso" if tipo == "STOP" else
             f"TEMPO SCADUTO: chiudi adesso, alle {dt.datetime.fromtimestamp(p['esci_ts'], CE.ROME):%H:%M} l'operazione finisce comunque vada"]
    if p.get("ingresso") and fine:
        r = side * (fine / p["ingresso"] - 1) * 100
        righe.append(f"Risultato {'allo stop' if tipo == 'STOP' else 'con i dati di 10 minuti fa'}: {pct(r)} sull'indice, "
                     + _netto_adesso(r, p, cambio, W["parametri"]["spread_indici_pct"]))
    return "\n".join(righe + ["Chiudi con un Ordine Limite vicino al prezzo di adesso.", AVVERTENZA])


def testo_aggiornamento(ticker, s, evento, ora_evento, livello, rend_pct=None, vwap=None, cambio=None, spread=0.0):
    """Aggiornamento di un segnale inviato: STOP TOCCATO, TARGET RAGGIUNTO, ANNULLATO, SCADUTO. I prezzi dei titoli in
    dollari hanno accanto gli euro al cambio EUR/USD `cambio` (quello della scansione)."""
    val, ind, leva = s.get("valuta") or "", ticker.startswith("^"), s.get("leva") or 1
    imp = lambda x: importo(x, val, cambio, ind)          # noqa: E731
    chi = (f"{ticker} · {s.get('nome') or ticker} · LEVA {s['lato']} ({s['classe']} delle {s['ora']}"
           + (f", FORTE dalle {s['forte_dalle']}" if s.get("forte_dalle") else "") + ")")
    if evento in ("STOP TOCCATO", "TARGET RAGGIUNTO"):
        return "\n".join([f"{INTRADAY} -> CHIUDI ORA", chi,
                          f"{evento} alle {ora_evento:%H:%M} a {imp(livello)}, ingresso a {imp(s.get('ingresso'))}",
                          f"Risultato con leva {leva}x: {pct(rend_pct)} sul sottostante, {_netto_adesso(rend_pct, s, cambio, spread)}",
                          "Chiudi la posizione con un Ordine Limite, se è ancora aperta.", nota_livelli(val, cambio, ind), AVVERTENZA])
    perche = (f"alle {ora_evento:%H:%M} una chiusura a 5 minuti a {imp(livello)} è passata dalla parte sbagliata del VWAP ({imp(vwap)}) "
              "prima dell'ingresso" if evento == "ANNULLATO" else f"alle {ora_evento:%H:%M} il prezzo di ingresso non era ancora arrivato")
    return "\n".join([f"{INTRADAY} -> ANNULLA L'ORDINE", chi, f"SETUP {evento}: {perche}. Annulla l'ordine limite e non entrare.", AVVERTENZA])


def testo_promemoria(mercato, stato, ora, chiusura, cambio=None, spread=0.0):
    """Promemoria di fine seduta: i segnali di quel mercato ancora aperti, da chiudere adesso."""
    righe = [f"{INTRADAY} -> CHIUDI ORA",
             f"PROMEMORIA delle {ora:%H:%M}: {'le borse europee chiudono' if mercato == 'EU' else 'New York chiude'} alle {chiusura:%H:%M}. "
             "Chiudi adesso le posizioni intraday a leva: di notte un gap può azzerare un certificato."]
    for t, s in stato["segnali"].items():
        if s.get("mercato") != mercato or s.get("stato") not in APERTI:
            continue
        imp = lambda x: importo(x, s.get("valuta"), cambio, t.startswith("^"))          # noqa: E731, B023
        if s.get("ingresso") and s.get("ultimo"):
            r = (1 if s["lato"] == "LONG" else -1) * (s["ultimo"] / s["ingresso"] - 1) * 100
            righe.append(f"- {t} LEVA {s['lato']} {s.get('leva')}x: ingresso {imp(s['ingresso'])}, ora {imp(s['ultimo'])}: "
                         + _netto_adesso(r, s, cambio, spread))
        else:
            righe.append(f"- {t} LEVA {s['lato']}: ingresso non ancora raggiunto, annulla l'ordine limite a {imp(s['limite'])}")
    righe.append(AVVERTENZA)
    return "\n".join(righe)


def del_(v, d=1):
    """Una percentuale con la sua preposizione: "del 9,6%", "dell'8,9%", "dello 0,5%"."""
    n = num(v, d)
    intero = n.split(",")[0]
    return ("dello " if intero == "0" else "dell'" if intero in ("1", "11") or intero[0] == "8" else "del ") + n + "%"


def _giudizio_crollo(s, lato):
    """La valutazione di un crollo o di una salita, in parole."""
    import crash_alerts as CA
    crollo = lato == "LONG"
    if s["giudizio"] == "lascia":
        return f"meglio lasciarlo stare. {'Crollo anomalo' if crollo else 'Salita anomala'}: " + "; ".join(s["perche"])
    if not s["giudizio"]:
        return "non disponibile, mancano le candele giornaliere"
    return {"guarda": "da guardare. È un crollo normale", "presto": "è presto, in casi simili ha reso solo da "
            f"−{min(x for x, p in CA.PROVE['LONG']['normale'].items() if p[3] > 0)}% in giù. È un calo normale",
            "rischio": "rischioso, chi sale tanto spesso continua. È una salita normale"}[s["giudizio"]] + f" per questo titolo, che di solito in un giorno si muove {del_(s['solito'])}"


def _scheda_crollo(s, lato, ore, cambio, notizia, commissione):
    """Un titolo per esteso nell'avviso sui crolli (lato LONG) o sulle salite (SHORT). ore: quante ne mancano alla chiusura; commissione: euro per ordine."""
    import crash_alerts as CA
    m, liv, var, verso, crollo = s["misura"], s["livello"], s["misura"]["var"], CA.VERSO[lato], lato == "LONG"
    segno, dove = "−" if crollo else "+", lambda x, d=1: f"{importo(m['adesso'] * (1 + x / 100), 'USD', cambio)}, {pct(x, d)}"
    quando, come = m["tocchi"][lato][liv]
    righe = [f"{s['ticker']} · {s['nome']}: " + (f"ha aperto già {'sotto' if crollo else 'sopra'} {segno}{liv}%" if come == "apertura" else f"ha toccato {segno}{liv}% alle {quando:%H:%M}"),
             f"Adesso {importo(m['adesso'], 'USD', cambio)}, {pct(var, 1)} da ieri. {'Minimo' if crollo else 'Massimo'} di oggi {pct(m['estremi'][lato], 1)}",
             "VALUTAZIONE: " + _giudizio_crollo(s, lato)]
    if s["classe"] == "normale":
        su, giu = CA.strada(lato, liv, ore)
        righe.append(f"Nei casi simili, da qui a sera: una volta su due è {'risalito' if crollo else 'sceso'} almeno a {dove(verso * su)}; "
                     f"una volta su due è {'sceso' if crollo else 'salito'} ancora almeno a {dove(-verso * giu)}")
    limite = f"{segno}{num(CA.ADEGUAMENTO, 0)}%"
    if CA.adeguato(m, lato):
        righe.append(f"Oggi è già arrivato oltre {limite}: i certificati 5x si sono adeguati a seduta aperta, controlla la leva vera sulla scheda del prodotto")
    else:
        righe.append(f"Un 5x {lato.capitalize()} comprato adesso si muove {num(CA.leva_vera(5, var, lato), 1)} volte il titolo (un 3x {num(CA.leva_vera(3, var, lato), 1)}). Con 100 € torni in "
                     f"pari se il titolo arriva a {dove(verso * CA.pareggio(5, var, lato, 100, commissione), 2)}. Se arriva a {limite} da ieri perdi il {num(CA.perdita_adeguamento(5, var, lato), 0)}%")
    if altri := [x for x in CA.LIVELLI[lato] if x > liv]:
        righe.append("Prossimi livelli: " + ", ".join(f"{segno}{x}% a {importo(m['ieri'] * (1 - verso * x / 100), 'USD', cambio)}" for x in altri))
    if notizia:
        titolo = " ".join(notizia["titolo"].split())
        righe.append(f"Ultima notizia ({notizia['fonte']}, {dt.datetime.fromtimestamp(notizia['ts'], CE.ROME):%d/%m %H:%M}): {titolo[:120]}{'…' if len(titolo) > 120 else ''}")
    return righe


def testo_crolli(ora, lato, schede, chiusura, cambio=None, scudo=None, notizie=None, commissione=0.0):
    """I titoli di crash_alerts.py crollati oggi (lato LONG) o saliti molto (SHORT), con la loro valutazione: non sono segnali. schede:
    crash_alerts.completa(); i primi per esteso, gli altri in una riga. notizie: {ticker: ultima notizia}."""
    import crash_alerts as CA
    crollo, segno = lato == "LONG", "−" if lato == "LONG" else "+"
    righe = [f"{INTRADAY} -> TITOLI CHE {'CROLLANO' if crollo else 'SALGONO MOLTO'}, DA VALUTARE PER LA LEVA {lato}", *([AVVISO_LIQUIDITA] if scudo else []),
             f"Ore {ora:%H:%M}. Non sono segnali di acquisto" + ("" if crollo else ": nelle prove la leva short dopo una salita in media ha perso")]
    estesi = [s for s in schede if s["ticker"] in CA.TITOLI or s["giudizio"] != "lascia"][:CA.IN_DETTAGLIO]
    for s in estesi:
        righe += ["", *_scheda_crollo(s, lato, (chiusura - ora).total_seconds() / 3600, cambio, (notizie or {}).get(s["ticker"]), commissione)]
    if resto := [s for s in schede if s not in estesi]:
        breve = {"guarda": "da guardare, crollo normale", "presto": "è presto, calo normale", "rischio": "rischioso, salita normale", "": "senza valutazione"}
        righe += ["", "ANCHE" if estesi else "VISTI E SCARTATI"] + [f"- {s['ticker']} · {s['nome']}, {pct(s['misura']['var'], 1)} a {importo(s['misura']['adesso'], 'USD', cambio)}: "
                                  + (breve.get(s["giudizio"]) or f"meglio lasciarlo stare, {s['perche'][0]}") for s in resto[:CA.IN_BREVE]]
        righe += ["- e poi " + ", ".join(f"{s['ticker']} {pct(s['misura']['var'], 1)}" for s in resto[CA.IN_BREVE:])] if len(resto) > CA.IN_BREVE else []
    prove = []
    for classe, liv in sorted({(s["classe"], s["livello"]) for s in estesi if s["classe"]}, key=lambda x: (x[0] == "anomalo", x[1])):
        if liv in CA.PROVE[lato][classe]:                                            # un livello aggiunto a mano non ha prove
            (_, t1, g1, m1), (_, t2, g2, m2) = CA.PROVE[lato][classe][liv], CA.RECENTI[lato][classe][liv]
            nome = {"normale": "crolli normali" if crollo else "salite normali", "anomalo": "crolli anomali" if crollo else "salite anomale"}[classe]
            tre = CA.TRE_X[lato].get(liv) if classe == "normale" else None
            prove.append(f"- {nome} a {segno}{liv}%: in guadagno {num(g1, 0)}% | {num(g2, 0)}%, in media {pct(m1, 1)} | {pct(m2, 1)}"
                         + (f" (con un 3x {pct(tre[0], 1)} | {pct(tre[1], 1)})" if tre else "") + ". "
                         f"{'Risaliti' if crollo else 'Scesi'} almeno dell'1% prima di sera: {num(t1, 0)}% | {num(t2, 0)}%")
    righe += ["", "Com'è andata con un 5x comprato lì e venduto a fine seduta, tolto solo lo spread (dal 2024 | ultime 60 sedute):", *prove,
              *([f"Con 100 € togli anche {euro(2 * commissione, False, 2)} di commissioni per i due ordini"] if commissione else [])] if prove else []
    fine = chiusura - dt.timedelta(minutes=PROMEMORIA_MIN["US"])
    return "\n".join(righe + ["", f"Se compri, usa un Ordine Limite e vendi entro le {fine:%H:%M}: di notte un gap può azzerare un certificato"
                              + (f". Mai oltre 3x finché la liquidità è ridotta: {scudo['motivo']}" if scudo else ""),
                              "I prezzi sono del titolo a New York, non del certificato" + (f"; euro al cambio {num(tasso('USD', cambio), 4)}" if tasso("USD", cambio) else ""),
                              AVVERTENZA])


def testo_sospensione(stop_di_fila, ora):
    """Circuit breaker: due stop-loss di fila, niente nuovi segnali fino a domani."""
    return "\n".join([f"{INTRADAY} -> STOP AI NUOVI SEGNALI",
                      f"CIRCUIT BREAKER delle {ora:%H:%M}: {len(stop_di_fila)} stop-loss di fila ({', '.join(stop_di_fila)}). Per oggi il bot "
                      "non manda altri segnali: domani si riparte. Non cercare di recuperare subito la perdita.", AVVERTENZA])


def dal(iso):
    """"2026-12-22T15:05" -> "dal 22/12/2026 alle 15:05"."""
    return f"dal {dt.datetime.fromisoformat(iso):%d/%m/%Y alle %H:%M}" if iso else "da una data non registrata"


def testo_pausa_intraday(da):
    """Risposta a /pausa. da: da quando i segnali sono in pausa."""
    return "\n".join([f"{INTRADAY} -> SEGNALI IN PAUSA",
                      f"Niente nuovi segnali intraday, niente avvisi su crolli e salite e niente Quadro del mercato, {dal(da)} e finché non scrivi /riprendi. /occasioni funziona "
                      "lo stesso.",
                      "Continuo a seguire i segnali già aperti (stop, target, promemoria di chiusura), gli investimenti di lungo termine, "
                      "il conto di prova e i report.", AVVERTENZA])


def testo_ripresa(da, ora):
    """Risposta a /riprendi. da: da quando i segnali erano in pausa, None se non lo erano."""
    return "\n".join([f"{INTRADAY} -> SEGNALI ATTIVI",
                      f"Ore {ora:%H:%M}: i nuovi segnali intraday ripartono dalla prossima scansione. Erano in pausa {dal(da)}." if da
                      else "I segnali intraday erano già attivi: non cambia niente.", AVVERTENZA])


# ---------------------------------------------------------------- testi: investimenti di lungo termine, senza leva

def _conti(c):
    """Ricavi e utili sull'anno prima, in poche parole."""
    g = dt.date.fromisoformat(c["periodo"])
    return (f"ricavi {pct(c['ricavi'], 1)} e utili {pct(c['utili'], 1)} sull'anno prima ({c['tipo']} chiuso il {g:%d/%m/%Y})")


def _analisti(p):
    """Il target medio degli analisti con il margine sul prezzo di acquisto."""
    a = p["analisti"]
    chi = f"target medio di {a['numero']} analisti" if a.get("numero") else "target medio degli analisti"
    return f"{chi} {importo(a['target'], p['valuta'])} ({pct((a['target'] / p['prezzo_ingresso'] - 1) * 100, 1)}, {a['fonte']})"


def _del_balzo(p):
    """Il balzo che ha fatto scattare l'acquisto."""
    b = p["balzo"]
    return (f"{pct(b['pct'], 1)} nella seduta del {dt.date.fromisoformat(b['giorno']):%d/%m/%Y}, {num(b['sigma'], 1)} volte la sua oscillazione "
            f"tipica, con {num(b['volume'], 1)} volte i volumi normali")


def _dove(p):
    """La borsa, il paese e la valuta di un titolo."""
    return ", ".join(x for x in (p.get("borsa"), p.get("paese"), p["valuta"]) if x)


def _prova(prova, tipo):
    """La prova storica in due righe: il tipo di acquisto e il portafoglio intero. prova: investment_engine.PROVA."""
    x, anni = prova[tipo], prova["anni"][-3:]
    return [f"Prova storica dal {prova['dal'][:4]} con i titoli che oggi sono grandi (quindi ottimista): {num(x['acquisti'], 0)} acquisti di "
            f"questo tipo, in guadagno il {num(x['in_guadagno_pct'], 1)}%, in media {pct(x['netto_medio_pct'])} netto in {num(x['sedute_medie'], 0)} "
            f"sedute, il peggiore {pct(x['peggiore_pct'], 1)}. Può perdere",
            f"Tutto il portafoglio, in euro: {pct(prova['rendimento_annuo_pct'], 1)} l'anno contro {pct(prova['indice_annuo_pct'], 1)} dell'S&P 500, "
            f"con una perdita massima del {pct(prova['perdita_massima_pct'], 1)}. Ultimi anni, bot contro S&P 500: "
            + ", ".join(f"{a} {pct(m, 1)} contro {pct(i, 1)}" for a, m, i in anni)]


def testo_compra(p, ora, cambio, prova, conto=10000):
    """COMPRA: p è la posizione che finisce in active_investments.json; prova i numeri della prova storica; conto: quello
    dell'esempio in euro."""
    imp = lambda x: importo(x, p["valuta"], cambio)          # noqa: E731
    var = lambda x: (x / p["prezzo_ingresso"] - 1) * 100          # noqa: E731
    eur, balzo = conto * p["quota_pct"] / 100, p["tipo"] == "balzo"
    righe = [
        f"{LUNGO} -> ACQUISTO AZIONE",
        f"COMPRA ({'BALZO' if balzo else 'TENDENZA'}): {p['ticker']} · {p['nome']} ({_dove(p)}) · {p['settore']} · {ora:%d/%m/%Y} ore {ora:%H:%M}",
        f"Prezzo di Acquisto: {imp(p['prezzo_ingresso'])}, con un Ordine Limite non oltre {imp(p['limite'])}",
        "Su Scalable cercala " + (f"con l'ISIN {p['isin']}" if p["isin"] else "per nome")
        + ". Se non c'è, o se tra prezzo di acquisto e di vendita passa più dello 0,60%, salta questo acquisto"]
    if balzo:
        righe += [
            "Nessuno stop-loss e nessun target: si vende dopo 20 sedute" + (f", intorno al {dt.date.fromisoformat(p['uscita']):%d/%m/%Y}" if p.get("uscita") else "")
            + ". Nella prova storica uno stop stretto ha peggiorato il risultato: metti solo soldi che puoi lasciare fermi un mese",
            f"Quota: {num(p['quota_pct'], 0)}% del conto. Su un conto di €{num(conto, 0)} sono €{num(eur, 0)}: nel caso peggiore della prova "
            f"storica circa {euro(eur * prova['balzo']['peggiore_pct'] / 100)}"]
    else:
        righe += [
            f"Stop-Loss strutturale: {imp(p['stop'])} ({pct(var(p['stop']), 1)}), la SMA 50 di oggi",
            f"Target stimato a 1-3 mesi: {imp(p['target'])} ({pct(var(p['target']), 1)})",
            f"Quota: {num(p['quota_pct'], 0)}% del conto. Su un conto di €{num(conto, 0)} sono €{num(eur, 0)}: circa "
            f"{euro(eur * var(p['stop']) / 100)} allo stop e {euro(eur * var(p['target']) / 100)} al target"]
    righe += ["Compra direttamente il titolo su Scalable: VIETATI certificati ed ETP a leva"]
    if balzo:
        righe += [f"Perché: {_del_balzo(p)}. Dopo un balzo così, in media un titolo continua a salire un po' più degli altri per qualche settimana",
                  "Prima di comprare guarda la notizia: se è un'offerta di acquisto (OPA) il prezzo è già fermo vicino all'offerta, salta"]
    else:
        righe += [f"Perché: prezzo sopra la SMA 50 ({importo(p['sma50'], p['valuta'])}) e la SMA 200 ({importo(p['sma200'], p['valuta'])}), "
                  f"{pct(p['forza'], 1).replace('%', ' punti')} sull'S&P 500 in 3 mesi, RSI 14 a {num(p['rsi'], 1)}; {_conti(p['conti'])}; {_analisti(p)}"]
    return "\n".join(righe + [
        "Quando vendere: il bot la controlla ogni ora, dalle 9:45 alle 21:45, e ti scrive VENDI ORA. Fino ad allora si tiene",
        *_prova(prova, p["tipo"]), f"Costi già contati: {num(p['costo_pct'])}% tra acquisto e vendita (spread stimato e tassa sull'acquisto, dove c'è)"
        + (f". Da aggiungere {euro(p['commissioni_eur'], False, 2)} di commissioni per i due ordini" if p.get("commissioni_eur") else ""),
        nota_livelli(p["valuta"], cambio) if p["valuta"] != "EUR" else "Livelli sul prezzo dell'azione in euro.", AVVERTENZA])


def testo_vendi(p, tipo, spiegazione, ora, cambio):
    """VENDI ORA: la regola scattata, il risultato in euro e i prezzi. p: la posizione già aggiornata al prezzo di adesso."""
    d = dt.date.fromisoformat(p["data_ingresso"])
    ingresso = importo(p["prezzo_ingresso"], p["valuta"]) + (
        f" (~€{prezzo(p['prezzo_ingresso_eur'])})" if p["valuta"] != "EUR" and p.get("prezzo_ingresso_eur") else "")
    in_eur = (f"{pct(p['rend_eur_pct'])} in euro, cambio e costi compresi: nel conto di prova {euro(p['risultato_eur'])} su "
              f"€{num(p['importo_eur'], 0)} investiti" + (", tolte anche le commissioni" if p.get("commissioni_eur") else "")
              if p.get("rend_eur_pct") is not None else f"{pct(p['rend_pct'])} in {p['valuta']}, costi compresi (cambio non disponibile)")
    return "\n".join([
        f"{LUNGO} -> VENDI ORA",
        f"VENDI: {p['ticker']} · {p['nome']} ({_dove(p)}) · {ora:%d/%m/%Y} ore {ora:%H:%M}",
        f"{tipo}: {spiegazione}",
        f"Prezzo adesso: {importo(p['ultimo_prezzo'], p['valuta'], cambio)} · comprata il {d:%d/%m/%Y} a {ingresso} · massimo raggiunto "
        f"{importo(p['massimo'], p['valuta'])}",
        f"Risultato: {in_eur}",
        "Vendi tutta la posizione su Scalable con un Ordine Limite vicino al prezzo di adesso. Il titolo esce dagli investimenti attivi",
        AVVERTENZA])


def _riga_attivo(i, p, cambio):
    """Un investimento attivo in /stato e nel riepilogo della domenica."""
    d = dt.date.fromisoformat(p["data_ingresso"])
    if p.get("ultimo_prezzo") is None:
        return f"{i}. {p['ticker']} · {p['nome']}: comprata il {d:%d/%m/%Y} a {importo(p['prezzo_ingresso'], p['valuta'])}, prezzo di adesso non disponibile"
    righe = (f"{i}. {p['ticker']} · {p['nome']}: {pct(p['rend_eur_pct'])} in euro ({euro(p['risultato_eur'])}). Comprata il {d:%d/%m/%Y} a "
             f"{importo(p['prezzo_ingresso'], p['valuta'])}, ora {importo(p['ultimo_prezzo'], p['valuta'], cambio)}. ")
    if p.get("tipo") == "balzo":
        return righe + ("Balzo: si vende dopo 20 sedute" + (f", intorno al {dt.date.fromisoformat(p['uscita']):%d/%m/%Y}" if p.get("uscita") else ""))
    livello = max(x for x in (p["stop"], p.get("sma50"), p.get("stop_dinamico")) if x)
    return righe + (f"Si vende se chiude sotto {importo(livello, p['valuta'])} "
                    f"({'stop dinamico' if livello == p.get('stop_dinamico') else 'SMA 50 o stop iniziale'}) o al target {importo(p['target'], p['valuta'])}")


def _riga_nuova(p, cambio):
    """Un titolo che passa la selezione, solo da osservare."""
    testa = f"- {p['ticker']} · {p['nome']} ({p['paese']}, {p['settore']}): {importo(p['prezzo_ingresso'], p['valuta'], cambio)}"
    if p["tipo"] == "balzo":
        return f"{testa}; BALZO, {_del_balzo(p)}"
    return (f"{testa}, target {importo(p['target'], p['valuta'])}, stop {importo(p['stop'], p['valuta'])}; "
            f"{pct(p['forza'], 1).replace('%', ' punti')} sull'S&P 500 in 3 mesi, RSI 14 a {num(p['rsi'], 1)}; {_conti(p['conti'])}; {_analisti(p)}")


def _riga_senza(senza):
    return ["Esclusi perché il target degli analisti non è disponibile: " + ", ".join(senza)] if senza else []


def _righe_zone(zone):
    """Dove si può comprare in tendenza: l'ultima chiusura dell'indice di ogni zona rispetto alla sua media a 200 sedute (più il margine
    dell'allenamento). zone: S["zone"] di investment_engine.py."""
    if not zone:
        return []
    ordine = sorted(zone.values(), key=lambda z: -z["scarto_pct"])
    margine = ordine[0]["margine_pct"]
    si, no = [", ".join(f"{z['nome']} {pct(z['scarto_pct'])}" + ("" if k else f" dal {dt.date.fromisoformat(z['dal']):%d/%m}")
                        for z in ordine if z["compra"] is k) for k in (True, False)]
    livello = "media a 200 sedute" + (f" più il {num(margine, 0)}% chiesto dall'allenamento" if margine else "")
    return [f"DOVE COMPRA IN TENDENZA (indice sopra la sua {livello}): {si or 'in nessuna zona, per ora'}",
            *([f"DOVE È FERMO (indice sotto): {no}"] if no else []), "I balzi si comprano in tutte le zone"]


def _righe_attesa(attesa):
    """I titoli già scelti la cui borsa è chiusa."""
    if not attesa:
        return []
    nomi = [f"{p['ticker']} · {p['nome']} ({p['paese']})" + (f" dalle {dt.datetime.fromisoformat(p['dalle']):%H:%M del %d/%m}" if p["dalle"] else "")
            for p in attesa]
    return ["SCELTI, IN ATTESA CHE APRA LA LORO BORSA (non comprare prima del messaggio COMPRA): " + "; ".join(nomi)]


def testo_pausa(zone, ora, prova):
    """ACQUISTI IN TENDENZA IN PAUSA: nessuna zona è sopra la media a 200 sedute. Parte una volta sola, quando la pausa comincia."""
    return "\n".join([
        f"{LUNGO} -> ACQUISTI IN TENDENZA IN PAUSA",
        f"{ora:%d/%m/%Y} ore {ora:%H:%M}: tutti gli indici sono sotto la loro media a 200 sedute. Finché resta così il bot non compra titoli in "
        "tendenza; controlla ogni ora i titoli già in portafoglio e compra solo i balzi",
        f"Perché: nella prova storica dal {prova['dal'][:4]}, comprando anche in questi periodi la perdita massima del portafoglio sarebbe stata "
        f"{pct(prova['senza_filtro_perdita_pct'], 1)} invece di {pct(prova['perdita_massima_pct'], 1)}",
        *_righe_zone(zone), "Quando un indice torna sopra la media gli acquisti in quella zona ripartono da soli", AVVERTENZA])


def _righe_conto(c, periodo):
    """Il conto di prova in poche righe: saldo, liquidità, perdita massima e operazioni chiuse. periodo: il risultato più recente,
    già scritto ("Ultima settimana +€12")."""
    righe = [riga_conto(c), f"{periodo} · liquidità {euro(c['liquidita'], False)}, investiti {euro(c['investito'], False)} · "
             f"perdita massima dal punto più alto {pct(c['perdita_massima_pct'], 1)}"
             + (f" · S&P 500 in euro nello stesso periodo {pct(c['sp500_eur_pct'])}" if c["sp500_eur_pct"] is not None else "")]
    for motore, nome in (("intraday", "Azioni intraday a leva"), ("ogni ora", "Indici a ogni ora, a leva"), ("lungo termine", "Investimenti venduti")):
        x = c["motori"][motore]
        righe.append(f"- {nome}: " + (f"{quanti(x['chiuse'], 'operazione', 'operazioni')}, {x['in_guadagno']} in guadagno, {euro(x['netto_eur'])}"
                                      + (" · CAMPIONE INSUFFICIENTE (N < 20)" if x["chiuse"] < 20 else "") if x["chiuse"] else "nessuna operazione chiusa"))
    return righe


def _righe_attivi(attivi, posti, cambio):
    return [f"INVESTIMENTI ATTIVI: {len(attivi)} su {posti}" + (", rendimenti con cambio e costi compresi, senza dividendi e tasse" if attivi else ""),
            *[_riga_attivo(i, p, cambio) for i, p in enumerate(attivi, 1)]]


def testo_stato(attivi, conto, stato, m, ora, cambio, posti, zone=None, attesa=()):
    """Risposta a /stato: conto di prova, investimenti attivi e stato dei segnali intraday. conto: paper_portfolio.riassunto();
    stato: gli avvisi di oggi; m: CE.memoria(); zone e attesa: S["zone"] e S["in_attesa"] di investment_engine.py."""
    ore = stato.get("ogni_ora") or {}
    indici = [p for p in (ore.get("aperte") or {}).values() if p.get("inviato")]
    aperti = sum(1 for s in stato["segnali"].values() if s.get("stato") in APERTI) + len(indici)
    inviati = len(stato["segnali"]) + len(indici) + sum(1 for p in ore.get("chiuse") or [] if p.get("inviato"))
    return "\n".join([
        f"{LUNGO} -> STATO DEL PORTAFOGLIO", f"{CE.GIORNI[ora.weekday()].capitalize()} {ora:%d/%m/%Y} ore {ora:%H:%M}",
        *_righe_conto(conto, f"Da ieri sera {euro(conto['da_ieri_eur'], d=2)}"), *_righe_attivi(attivi, posti, cambio),
        *_righe_attesa(attesa), *_righe_zone(zone),
        "SEGNALI INTRADAY: " + (f"in pausa {dal(m['in_pausa_dal'])}, scrivi /riprendi per riattivarli" if m["paused"] else
                                f"attivi, oggi {quanti(inviati, 'inviato', 'inviati')} e {quanti(aperti, 'ancora aperto', 'ancora aperti')}. Entrano nel conto la sera, dopo la verifica"),
        *(f"- {p['nome']}: LEVA {p['lato']} {p['leva']}x delle {p['ora']}, si chiude alle {dt.datetime.fromtimestamp(p['esci_ts'], CE.ROME):%H:%M}" for p in indici),
        *([f"Euro al cambio EUR/USD {num(tasso('USD', cambio), 4)}"] if tasso("USD", cambio) else []), AVVERTENZA])


def testo_riepilogo(attivi, nuove, conto, ora, cambio, prossimo, posti, zone=None, senza=(), scadenze=()):
    """Il riepilogo della domenica: saldo del conto di prova, investimenti attivi e nuove opportunità. conto:
    paper_portfolio.riassunto(). zone: _righe_zone(). senza: titoli esclusi perché manca il target degli analisti.
    scadenze: signal_engine.date_in_scadenza()."""
    righe = [f"{LUNGO} -> RIEPILOGO SETTIMANALE", f"{CE.GIORNI[ora.weekday()].capitalize()} {ora:%d/%m/%Y}",
             *_righe_conto(conto, f"Ultima settimana {euro(conto['settimana_eur'])}"), *_righe_attivi(attivi, posti, cambio)]
    righe += _righe_zone(zone)
    if nuove:
        righe.append("NUOVE OPPORTUNITÀ con le ultime chiusure, SOLO DA OSSERVARE: se le condizioni valgono ancora, il messaggio COMPRA parte "
                     f"{CE.GIORNI[prossimo.weekday()]} {prossimo:%d/%m}, al primo controllo con la loro borsa aperta")
        righe += [_riga_nuova(p, cambio) for p in nuove]
    else:
        righe.append("NUOVE OPPORTUNITÀ: " + ("nessuna, il portafoglio è pieno" if len(attivi) >= posti else "nessun titolo supera tutti i filtri"))
    righe += _riga_senza(senza)
    righe += [f"Da fare: le date {ente} salvate per lo scudo macro arrivano al {d:%d/%m/%Y}. Aggiungi quelle nuove in DECISIONI_TASSI "
              "(signal_engine.py)" for ente, d in scadenze]
    if tasso("USD", cambio):
        righe.append(f"Euro al cambio EUR/USD {num(tasso('USD', cambio), 4)}")
    righe.append(AVVERTENZA)
    return "\n".join(righe)


def main(argv):
    if "--prova" in argv:
        if not configurato():
            print("Telegram non configurato: mancano TELEGRAM_BOT_TOKEN o TELEGRAM_CHAT_ID")
            return 1
        ok = invia(f"{SERVIZIO}\nProva del bot di trading: Telegram è configurato correttamente.")
        return 0 if ok else 1
    print(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
