"""Conto di prova da €10.000 virtuali (rodaggio reale): paper_portfolio.json, salvato nel repository.

Parte dal primo giorno in cui il bot gira e segue tutti gli avvisi mandati, al netto dei costi: di norma lo 0,20% di spread, più la
commissione di ogni ordine (commissione_eur in model_weights.json):
- COMPRA: 15% del saldo (8% per ETF e indici) nel titolo, senza leva, al prezzo dell'avviso; VENDI ORA: incassa il risultato in
  euro, con il cambio e i costi stimati di quel titolo. Lo tiene aggiornato investment_engine.py a ogni controllo;
- segnali intraday a leva: 15% del saldo (8% per gli indici) con la leva dell'avviso. Entrano la sera, dopo la verifica candela
  per candela di daily_trainer.py: solo se il prezzo di ingresso è stato raggiunto davvero, con lo stop, il target o la
  chiusura che si sono verificati e con il cambio EUR/USD di entrata e di uscita;
- segnali di ogni ora sugli indici americani (hourly_engine.py): nello stesso modo, con l'8% e uno spread dello 0,02%, in un conto a
  parte («ogni ora»).
Saldo = liquidità + valore degli investimenti attivi ai prezzi dell'ultimo controllo. Se la liquidità non basta entra solo
quella che c'è. Non conta dividendi, tasse e costi di finanziamento dei certificati.
Contenuto del file: attivato_il, capitale_iniziale, liquidita, operazioni (chiuse, una riga ciascuna), andamento ([data,
saldo] ogni sera) e riferimento (S&P 500 e cambio del primo giorno, per il confronto con chi compra solo l'indice).
"""
import datetime as dt

import cloud_entrypoint as CE

FILE = "paper_portfolio.json"
MOTORI = ("intraday", "ogni ora", "lungo termine")
CAPITALE = 10000.0
VUOTO = {"attivato_il": None, "capitale_iniziale": CAPITALE, "liquidita": CAPITALE, "riferimento": None, "operazioni": [], "andamento": []}


def carica(oggi=None):
    """Il conto di prova; con `oggi` si attiva da quel giorno, se non era ancora partito."""
    letto = CE.leggi_json(FILE)
    P = {k: (letto or {}).get(k, v if not isinstance(v, list) else list(v)) for k, v in VUOTO.items()}
    if oggi and not P["attivato_il"]:
        P["attivato_il"] = oggi.isoformat()
    return P


def salva(P):
    CE.scrivi_json(FILE, P)


def valore_investito(attivi):
    """Il valore di adesso degli investimenti attivi, in euro (al prezzo di acquisto finché manca il prezzo nuovo)."""
    return sum(p["importo_eur"] + (p.get("risultato_eur") or 0.0) for p in attivi)


def saldo(P, attivi):
    return P["liquidita"] + valore_investito(attivi)


def importo(P, attivi, quota_pct):
    """Quanto si mette in un nuovo investimento: la quota del saldo, al massimo la liquidità che c'è."""
    return round(max(0.0, min(saldo(P, attivi) * quota_pct / 100, P["liquidita"])), 2)


def compra(P, p):
    """Un investimento appena segnalato: l'importo esce dalla liquidità."""
    P["liquidita"] = round(P["liquidita"] - p["importo_eur"], 2)


def _chiusa(P, oggi, motore, ticker, lato, leva, investito, netto, dal, al):
    P["operazioni"].append({"motore": motore, "ticker": ticker, "lato": lato, "leva": leva, "dal": dal, "al": al,
                            "investito_eur": round(investito, 2), "netto_eur": round(netto, 2), "contata_il": oggi.isoformat()})


def vendi(P, p, ora):
    """Un investimento venduto: importo e risultato tornano nella liquidità. Senza il cambio vale il rendimento del titolo."""
    netto = p["risultato_eur"] if p.get("risultato_eur") is not None else p["importo_eur"] * p["rend_pct"] / 100 - (p.get("commissioni_eur") or 0)
    P["liquidita"] = round(P["liquidita"] + p["importo_eur"] + netto, 2)
    _chiusa(P, ora.date(), "lungo termine", p["ticker"], "LONG", 1, p["importo_eur"], netto, f"{p['data_ingresso']} {p['ora_ingresso']}",
            f"{ora:%Y-%m-%d %H:%M}")


def chiudi_intraday(P, attivi, righe, oggi, commissioni=0.0):
    """Mette nel conto le operazioni intraday chiuse che non ci sono ancora e scrive nella riga del registro il loro risultato
    in euro. righe: segnali inviati dal vivo con l'esito, in ordine di tempo; commissioni: i due ordini di ogni operazione.
    Ritorna quante ne ha aggiunte."""
    fatte = {(o["motore"], o["ticker"], o["dal"]) for o in P["operazioni"]}
    nuove, base = [], saldo(P, attivi)
    for r in righe:
        dal, motore = f"{r['data']} {r['ora_ingresso']}", r.get("motore") or "intraday"
        if (motore, r["ticker"], dal) in fatte or r["data"] < P["attivato_il"]:
            continue
        insieme = sum(x for quando, fino, x in nuove if quando <= dal < fino)      # soldi ancora fermi in operazioni aperte
        investito = min(round(base * float(r["quota_pct"]) / 100, 2), max(0.0, round(P["liquidita"] - insieme, 2)))
        netto = round(investito * float(r["netto_leva_pct"]) / 100 - (commissioni if investito else 0), 2)
        r["netto_eur"] = netto
        P["liquidita"] = round(P["liquidita"] + netto, 2)
        _chiusa(P, oggi, motore, r["ticker"], r["lato"], int(float(r["leva"])), investito, netto, dal, f"{r['data_uscita']} {r['ora_uscita']}")
        nuove.append((dal, f"{r['data_uscita']} {r['ora_uscita']}", investito))
    return len(nuove)


def segna_saldo(P, attivi, oggi):
    """Il saldo di stasera nell'andamento (uno al giorno)."""
    if P["andamento"] and P["andamento"][-1][0] == oggi.isoformat():
        P["andamento"].pop()
    P["andamento"].append([oggi.isoformat(), round(saldo(P, attivi), 2)])


def segna_riferimento(P, sp500, cambio):
    """S&P 500 e cambio EUR/USD del primo controllo, per confrontare il conto con l'indice in euro."""
    if not P["riferimento"] and sp500 and (cambio or {}).get("valore"):
        P["riferimento"] = {"sp500": round(sp500, 2), "cambio": round(float(cambio["valore"]), 5)}


def riassunto(P, attivi, oggi, sp500=None, cambio=None):
    """I numeri del conto per i messaggi: saldo, rendimento, risultato di oggi e dell'ultima settimana, perdita massima,
    operazioni per motore e rendimento dell'S&P 500 in euro nello stesso periodo (None se manca)."""
    adesso, inizio = saldo(P, attivi), P["capitale_iniziale"]
    prima = [v for g, v in P["andamento"] if g <= (oggi - dt.timedelta(days=7)).isoformat()]
    ieri = [v for g, v in P["andamento"] if g < oggi.isoformat()]
    di_oggi = [o for o in P["operazioni"] if o["contata_il"] == oggi.isoformat()]
    massimo = calo = 0.0
    for v in [inizio] + [v for _, v in P["andamento"]] + [adesso]:
        massimo = max(massimo, v)
        calo = min(calo, v / massimo - 1)
    motori = {}
    for m in MOTORI:
        netti = [o["netto_eur"] for o in P["operazioni"] if o["motore"] == m]
        motori[m] = {"chiuse": len(netti), "in_guadagno": sum(1 for x in netti if x > 0), "netto_eur": round(sum(netti), 2)}
    rif, indice = P["riferimento"], None
    if rif and sp500 and (cambio or {}).get("valore"):
        indice = (sp500 / float(cambio["valore"])) / (rif["sp500"] / rif["cambio"]) * 100 - 100
    return {"dal": P["attivato_il"], "saldo": adesso, "iniziale": inizio, "rend_pct": (adesso / inizio - 1) * 100,
            "settimana_eur": adesso - (prima[-1] if prima else inizio), "da_ieri_eur": adesso - (ieri[-1] if ieri else inizio),
            "oggi": {m: round(sum(o["netto_eur"] for o in di_oggi if o["motore"] == m), 2) for m in MOTORI},
            "chiuse_oggi": len(di_oggi), "liquidita": P["liquidita"], "investito": valore_investito(attivi),
            "perdita_massima_pct": calo * 100, "motori": motori, "sp500_eur_pct": indice}
