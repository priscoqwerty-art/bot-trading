# Bot di trading per Scalable Capital, su GitHub Actions

Il bot gira da solo su GitHub, con il PC spento, e scrive su Telegram. Ha due motori separati:

- ⚡ **Intraday a leva:** ogni 5 minuti scansiona circa 700 titoli e manda segnali LEVA LONG o LEVA SHORT da chiudere in
  giornata; ogni mezz'ora, dalle 10:00 alle 20:30, cerca un segnale di 3 ore su S&P 500 e Nasdaq 100. Quattro volte al giorno, e ogni
  volta che lo chiedi con `/occasioni`, manda il Quadro del mercato: indici, oro, azioni più forti e più deboli del momento. Avvisa anche
  quando uno di otto titoli americani molto mossi crolla: a −5%, −8% e −10% da ieri.
- 🏛️ **Investimenti di lungo termine, senza leva:** ogni ora, dalle 9:45 alle 21:45, guarda circa 980 grandi società di tutto il
  mondo e dice quali comprare e, per quelle già comprate, quando venderle.

Ogni sera tra le 22:25 e le 22:45 confronta le previsioni con quello che è successo davvero, spiega ogni perdita, controlla i
segnali scartati per poco e corregge i parametri quando la stessa causa si ripete. Un conto di prova da €10.000 virtuali
misura, in euro, se tutto questo rende.

> Non è consulenza finanziaria personalizzata. Il bot può perdere e **non ha un vantaggio dimostrato**: leggi il punto 7
> prima di usarlo con soldi veri. Non invia ordini: su Scalable Capital li metti tu, sempre con un Ordine Limite.

## 1. Messaggi su Telegram

La prima riga dice sempre di che cosa si tratta:

| Prima riga | Che cosa contiene |
|---|---|
| `⚡ [INTRADAY A LEVA - CHIUDERE IN GIORNATA]` | `-> LEVA LONG` o `-> LEVA SHORT`: ingresso, stop-loss, target, leva massima e ora entro cui chiudere. `-> CHIUDI ORA`: stop o target toccato, oppure promemoria di fine seduta. `-> ANNULLA L'ORDINE`: ingresso non raggiunto in tempo. `-> QUADRO DEL MERCATO`: idee LONG e SHORT da osservare. `-> TITOLI CHE CROLLANO` e `-> TITOLI CHE SALGONO MOLTO`: titoli da valutare per la leva LONG o SHORT, non segnali. `-> STOP AI NUOVI SEGNALI`: due stop-loss di fila. `-> SEGNALI IN PAUSA` e `-> SEGNALI ATTIVI`: risposte ai comandi. |
| `🏛️ [INVESTIMENTO LUNGO TERMINE - SENZA LEVA (1x)]` | `-> ACQUISTO AZIONE`: prezzo, ISIN, quota e quando si vende. `-> VENDI ORA`: motivo e risultato in euro. `-> ACQUISTI IN TENDENZA IN PAUSA`: borse deboli in tutto il mondo. `-> STATO DEL PORTAFOGLIO`: risposta a /stato. `-> RIEPILOGO SETTIMANALE`: la domenica. |
| `⚙️ [SERVIZIO DEL BOT - NESSUNA OPERAZIONE DA FARE]` | Report serale, risposta a un comando sconosciuto, conferma dell'avvio a mano, avviso se il bot ha un problema. |

- **Prezzi.** Nella valuta del titolo (dollari, yen, sterline...) e in euro, al cambio del momento. I livelli scattano sul prezzo
  del titolo, non su quello del certificato.
- **Niente doppioni.** Gli avvisi già mandati stanno in `sent_alerts_today.json`: un titolo si ripete solo se passa da
  MODERATO a FORTE. È una conferma della stessa operazione: valgono i livelli del primo avviso, senza altro capitale.
- **Quadro del mercato.** Alle 10:30, 13:30, 16:15 e 19:00, anche se sono già partiti dei segnali: direzione prevista di S&P 500,
  Nasdaq 100 e oro per le 3 ore dopo, le 3 azioni più forti (idee LONG) e le 3 più deboli (idee SHORT) con il loro stop, i titoli più
  vicini a un segnale. **Sono idee da osservare, non segnali:** nelle prove le azioni scelte così hanno perso (punto 7).
- **Promemoria di chiusura:** 17:15 per l'Europa, 21:40 per gli USA, solo se c'è un segnale ancora aperto.

## 2. Comandi da scrivere al bot

| Comando | Che cosa fa |
|---|---|
| `/occasioni` | Il Quadro del mercato di adesso, a qualsiasi ora in cui si può entrare (09:15-21:00). Con le borse chiuse dice quando si riparte. |
| `/stato` | Saldo del conto di prova da €10.000, investimenti attivi ai prezzi di adesso, titoli scelti che aspettano l'apertura della loro borsa, zone del mondo in cui si compra. |
| `/pausa` | Niente nuovi segnali intraday, niente avvisi su crolli e salite e niente Quadro. Quelli già aperti si seguono fino alla chiusura, gli investimenti continuano. |
| `/riprendi` | I segnali intraday ripartono. |

Il bot legge i comandi all'inizio di ogni giro: risponde di solito entro 5-6 minuti a borse aperte, entro un'ora di notte e nel fine
settimana. Obbedisce solo alla chat di `TELEGRAM_CHAT_ID` e a ogni comando risponde una volta sola.

## 3. Installazione (una volta sola)

1. **Segreti.** Nel repository apri Settings → Secrets and variables → Actions → New repository secret e aggiungi:

   | Segreto | Da dove viene |
   |---|---|
   | `TELEGRAM_BOT_TOKEN` | Su Telegram scrivi a @BotFather, comando /newbot: ti dà il token. |
   | `TELEGRAM_CHAT_ID` | Manda un messaggio qualsiasi al tuo bot, poi apri nel browser `https://api.telegram.org/bot<TOKEN>/getUpdates` e copia il numero in `"chat":{"id": ...}`. |
   | `FINNHUB_API_KEY` | Chiave gratuita dopo la registrazione su finnhub.io. Senza, il bot usa solo Yahoo. |

   Le chiavi restano nei segreti di GitHub: il codice le legge solo con `os.environ.get` e non le scrive mai nei log. Non
   incollarle in chat né in un file.
2. **Prova.** Apri Actions → Bot di trading → Run workflow, scegli `solo-conferma` e avvia. Entro un minuto arriva su Telegram la
   conferma, con lo stato delle borse e quali segreti sono presenti (mai il loro valore). Se il giro diventa rosso, aprilo: il motivo
   è scritto in rosso, di solito un segreto mancante o sbagliato.
3. **Facoltativo: i timer della staffetta.** Il cron di GitHub può tardare di ore: ad avviare il bot ogni 5 minuti pensa il workflow
   «Staffetta», che di notte si ferma e la mattina riparte da solo. Con due timer non si ferma mai e, mentre aspetta, non occupa una
   macchina di GitHub. Dal browser: Settings → Environments → `attesa-5-minuti`, spunta «Wait timer», scrivi 5 e salva con «Save
   protection rules»; poi lo stesso per `attesa-60-minuti`, con 60. Se un ambiente non c'è ancora, crealo con «New environment».
4. **Fatto.** Da qui il bot va da solo. Finché mancano i segreti di Telegram, i giri automatici partono ma non fanno nulla. Per
   fermare tutto: Actions → Bot di trading → «...» → Disable workflow. Per ripartire: Enable workflow, poi Run workflow.

Con Run workflow puoi avviare a mano anche `scansione`, `investimenti`, `settimanale` e `allenamento`.

Se carichi i file a mano, prendi anche la cartella nascosta `.github`: senza, il bot non parte. Se il passo «Salva la memoria
del bot» fallisce con un errore 403, in Settings → Actions → General → Workflow permissions scegli «Read and write permissions».

## 4. Motore intraday a leva

**Titoli.** A ogni giro il bot filtra i componenti di S&P 500, Nasdaq 100, DAX 40, Euro Stoxx 50 e FTSE MIB, altre 81 grandi
società della zona euro (Kering, Société Générale, ASM, BE Semiconductor...) e i migliori, i peggiori e i più scambiati del giorno
negli USA. Tiene i 18 più interessanti, al rialzo e al ribasso, con prezzo sopra 10 e volume relativo sopra 1,25; in più guarda
S&P 500, Nasdaq 100, DAX ed Euro Stoxx 50.

**Le tre regole di ingresso.** Un segnale parte solo se vale una di queste, tutta intera:

| Regola | Quando (Roma) | Condizioni | Stop | Target |
|---|---|---|---|---|
| **FORZA USA**, LEVA LONG | 17:15-17:45 | titolo molto volatile (ATR giornaliero ≥ 5% del prezzo) salito di almeno 1 ATR dall'apertura; indice in rialzo di almeno lo 0,30% dall'apertura | 1 ATR giornaliero | R:R netto 1,15 |
| **RIMBALZO FALLITO USA**, LEVA SHORT | 16:20-16:45 | RSI di ieri ≤ 30; apertura in rialzo di almeno 0,25 ATR, poi prezzo sotto l'apertura di 0,25-0,50 ATR | 0,5 ATR | R:R netto 1,65 |
| **CROLLO EUROPA**, LEVA SHORT | 11:00-11:30 | beta ≥ 1; perde almeno 4 punti più del DAX da ieri; vicino al minimo della seduta | 0,5 ATR | R:R netto 1,65 |

Per tutte: volume relativo ≥ 1,25 e prezzo dalla parte giusta dell'apertura e del VWAP. Se non scatta né lo stop né il target si
chiude a fine seduta. Queste tre regole valgono solo nelle loro fasce orarie: nelle ultime 689 sedute avrebbero dato 4,2 segnali a
settimana, con almeno un segnale nel 43% delle giornate. Le altre ore le copre il motore qui sotto.

- In Europa nessuna regola LONG ha retto alle prove, e sugli indici nessuna di queste supera lo spread.
- Sulle società europee fuori dagli indici CROLLO EUROPA ha reso molto meno (punto 7): lì un segnale è al massimo MODERATO, con leva
  fino a 3x, e l'avviso riporta la loro prova storica.
- **Score.** 70 punti per la regola, fino a 10 per i volumi, poi indice, settore, orizzonti a 5 minuti, 15 minuti e 1 ora,
  tassi, correzioni dell'allenamento. Di base da 80 SEGNALE FORTE (leva fino a 5x), da 65 MODERATO (fino a 3x), sotto 65
  niente. Con il VIX sopra 25 servono 75 punti.

**Il motore di ogni ora, sugli indici** (`hourly_engine.py`). Dalle 10:00 alle 20:30, ogni mezz'ora, un modello prevede il movimento di
S&P 500 e Nasdaq 100 nelle 3 ore dopo, attraverso i loro future, che scambiano anche quando New York è chiusa. Se il più forte dei due
arriva a +0,04% atteso parte un segnale LEVA LONG, a −0,04% LEVA SHORT (FORTE da 0,05%). È un guadagno atteso minuscolo: qui sotto e al
punto 7 c'è scritto perché.

- **Ingresso** subito, valido 10 minuti. **Stop-loss** a una volatilità giornaliera (circa l'1% dell'indice). **Uscita** dopo 3 ore, al
  massimo alle 21:50 e mezz'ora prima di una decisione sui tassi: arriva CHIUDI ORA. Una posizione alla volta.
- **Quanto spesso.** Da 4 a 6 segnali a settimana nelle prove, almeno uno in circa 4 giornate su 10: non a ogni ora di ogni giorno.
- **Il modello** (`hourly_model.json`): 100 piccoli alberi di regressione, allenati su barre a 5 minuti dal 2005 al 2020. Guarda gap,
  ultimi giorni, distanza dalle medie, movimento dall'apertura, ultima ora, ora del giorno.
- **Oro:** lo prevede e lo registra, ma non manda segnali, perché nelle prove è in pareggio. DAX ed Euro Stoxx 50 non hanno dato niente.
- **Freno.** Se negli ultimi 60 giorni dal vivo, con almeno 20 operazioni, sta perdendo in modo chiaro, si ferma da solo e lo scrive nel
  report serale. Dopo due stop-loss nella stessa giornata si riparte il giorno dopo.
- Niente segnali quando New York è chiusa o fa mezza seduta.

**Gli avvisi su crolli e salite** (`crash_alerts.py`). Per chi compra un certificato a leva LONG quando un titolo è crollato, o a leva SHORT
quando è salito molto, e lo rivende in giornata. Dall'apertura di New York a mezz'ora prima della chiusura, a ogni giro, il bot guarda:

- **otto titoli, sempre:** Strategy, Coinbase, Nebius, Sandisk, AST SpaceMobile, D-Wave, IonQ e CoreWeave, che si muovono spesso del 5-10% al
  giorno. Avvisa a **−5%, −8%, −10% e −12%** da ieri, e a **+8%, +10% e +12%**;
- **le altre azioni americane che si muovono di più** (gli elenchi di Yahoo dei peggiori e dei migliori), se scambiano almeno 300 milioni di
  dollari al giorno: da **−8%** in giù e da **+10%** in su, al massimo un messaggio ogni 15 minuti.

Ogni avviso ha una **valutazione**:

| Valutazione | Quando |
|---|---|
| Da guardare | Crollo normale da −8% in giù: il titolo di solito si muove almeno del 5% al giorno, il calo non è più di 2,2 volte tanto, non ha aperto già sotto −8% e non ha volumi enormi. Dal 2024 in media ha reso, nelle ultime 60 sedute no |
| È presto | Crollo normale, ma solo a −5%: in media non ha reso |
| Meglio lasciarlo stare | Crollo o salita anomali, di solito dopo una notizia, oppure un titolo già salito di oltre il 20% nell'ultimo mese che sale ancora. In media ha perso |
| Rischioso | Salita normale: comprare lì un certificato SHORT in media ha perso |

- **Che cosa c'è nel messaggio:** il prezzo di adesso, dove il titolo è arrivato una volta su due nei casi simili, a che prezzo torni in pari
  con €100 dopo spread e commissioni, quanto perdi se il titolo arriva a ±16% da ieri, i prossimi livelli e l'ultima notizia.
- **È un avviso, non un segnale:** decide chi legge. Non ha uno score, non entra nel conto di prova e arriva anche dopo il circuit breaker.
- **Niente doppioni:** uno al giorno per titolo, livello e verso. Se il titolo è già rientrato (meno del 60% della strada) l'avviso non parte.
- **La sera** il report dice com'è finito ogni avviso con un 5x comprato subito dopo, a fine seduta e nel punto migliore, tolto lo spread ma non le
  commissioni. E il conto degli ultimi 60 giorni.
- **Leva vera.** La leva di un certificato a leva fissa si conta dalla chiusura di ieri. Un 5x LONG comprato con il titolo a −5% da lì si muove
  6,3 volte il titolo, a −8% 7,7 volte, a −10% 9 volte, in su e in giù; un 5x SHORT comprato a +8% 9 volte, a +10% 11 volte.
- **Prezzi controllati.** Se le due chiusure di ieri di Yahoo non vanno d'accordo, o il minimo o il massimo di una barra non è confermato da
  quello ufficiale della giornata, il bot non avvisa per quel dato.
- Per cambiare titoli o livelli modifica `TITOLI` e `LIVELLI` in `crash_alerts.py`.

**Protezioni**

| Protezione | Regola |
|---|---|
| VWAP | Mai LONG sotto, mai SHORT sopra. |
| Orari | Niente ingressi nei primi 15 minuti e nell'ultima ora di seduta. |
| FED e BCE | Da 30 minuti prima a 30 minuti dopo l'annuncio sui tassi (BCE alle 14:15, FED alle 20:00) nessun nuovo ingresso a leva. |
| Settore | Se l'ETF di settore (`SMH`, `XLK`, `XLF` e gli altri; in Europa gli indici STOXX) va contro il segnale, niente segnale. |
| Tassi | Con `^TNX` in rialzo di oltre l'1,5% in giornata, 10 punti in meno ai LONG su tecnologia e crescita. |
| Gap di apertura | Oltre 1,5 ATR è vietato entrare subito: ordine limite tra VWAP ed EMA9, valido 30 minuti. |
| Notizie e trimestrali | Una notizia critica contraria nelle ultime 12 ore blocca il segnale. Conti entro 24 ore: leva massima 2x. Entro un'ora: niente segnale. |
| Liquidità ridotta | Dal 20 dicembre al 3 gennaio, nelle mezze sedute e con volumi sotto il 70% della media: avviso `[ATTENZIONE: LIQUIDITÀ FESTIVA RIDOTTA - VERIFICARE SPREAD SU SCALABLE]` e leva massima 3x. |
| Concentrazione | Due segnali per settore a seduta, tre posizioni aperte insieme (oltre a quella sugli indici). |
| Circuit breaker | Due stop-loss di fila: nessun nuovo segnale fino al giorno dopo. |
| Leva | La più alta con cui lo stop costa al massimo il 10% del capitale investito. Se nemmeno 2x ci sta si usa 2x, purché lo stop costi al massimo il 20%. |

Le date di FED e BCE stanno in `signal_engine.py` (`DECISIONI_TASSI`), copiate dai calendari ufficiali: la
[FED](https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm) fino a gennaio 2028, la
[BCE](https://www.ecb.europa.eu/press/calendars/mgcgc/html/index.en.html) fino a dicembre 2028. Il riepilogo della domenica
avvisa 60 giorni prima che finiscano. Oggi nessuna delle tre fasce orarie cade vicino a un annuncio: lo scudo serve se le
fasce cambieranno.

**Dimensione:** 15% del conto per un'azione, 8% per un indice. Lo stop di FORZA USA è largo, in media il 6,8% dal prezzo: con
leva 2x costa circa il 14% della cifra investita, cioè circa il 2% del conto.

## 5. Motore degli investimenti di lungo termine

Azioni comprate direttamente, senza leva, da tenere settimane. **Titoli:** S&P 500, Nasdaq 100, DAX 40, Euro Stoxx 50 e altre 390 grandi
società di Regno Unito, Svizzera, paesi nordici, resto dell'euro, Canada, Giappone, Hong Kong e Australia: circa 980.

**A ogni ora si guardano tutti**, anche quelli la cui borsa è chiusa. Si compra e si vende però solo a un prezzo di oggi: Europa dalle 9:45,
America dalle 16:45, Asia e Australia la mattina, al prezzo di chiusura. Un titolo scelto a borsa chiusa resta in attesa, con il posto
occupato: lo vedi con `/stato`.

**COMPRA** per uno di questi due motivi. Prima vengono i balzi.

1. **BALZO.** Nell'ultima seduta il titolo è salito, più della media della sua zona, di almeno 5 volte la sua oscillazione giornaliera
   tipica, con almeno 4 volte i volumi normali: quasi sempre conti, accordi o previsioni alzate. Si compra il giorno dopo e **si vende
   dopo 20 sedute**, senza stop né target: nella prova uno stop stretto peggiora il risultato. Prima di comprare guarda la notizia: con
   un'offerta di acquisto (OPA) il prezzo resta fermo, e si salta.
2. **TENDENZA.** Servono tutte queste condizioni:
   - prezzo > SMA 50 > SMA 200;
   - negli ultimi 3 mesi il titolo è salito più dell'S&P 500;
   - RSI 14 tra 50 e 68;
   - ricavi e utili in crescita sull'anno prima, e utile positivo;
   - target medio degli analisti almeno l'8% sopra il prezzo;
   - l'indice della sua zona sopra la media a 200 sedute (S&P 500, Euro Stoxx 50, FTSE 100, SMI, S&P/TSX, Nikkei 225, Hang Seng, ASX 200).

   Vince la forza relativa più alta. Stop-loss: la SMA 50 del giorno dell'acquisto. Target a 1-3 mesi: il movimento tipico di 63 sedute,
   almeno l'8% e mai oltre il target degli analisti.

**Limiti:** 5 investimenti attivi, il 15% del conto ciascuno (75% in tutto: il resto serve per l'intraday), al massimo 3 per motivo e 2
acquisti al giorno. Tra i titoli in tendenza, 2 per settore e uno per paese fuori dagli Stati Uniti. Mai due volte la stessa società.

**VENDI ORA**, allo stesso controllo e prima dei nuovi acquisti. Un balzo si vende dopo 20 sedute. Un titolo in tendenza alla prima di queste
condizioni:

1. **TAKE PROFIT:** target raggiunto, oppure RSI sopra 78, con il prezzo di adesso.
2. **TRAILING STOP:** dopo un guadagno di almeno l'8%, una chiusura del 4% sotto il massimo raggiunto.
3. **STOP-LOSS STRUTTURALE:** una chiusura sotto la SMA 50 o sotto lo stop iniziale.

Gli stop guardano le chiusure e non i prezzi della giornata: su 59.202 acquisti simulati, vendere appena il prezzo li tocca rendeva meno.

**Costi.** Il rendimento è in euro, con il cambio dell'acquisto e della vendita e con i costi stimati di ogni titolo: 0,20% di spread (0,60% se
non è in euro o in dollari: è una mia ipotesi prudente) e le tasse sull'acquisto di Francia (0,40%), Italia (0,20%) e Spagna (0,20%). Nel
conto di prova si aggiungono €0,99 per ogni ordine (punto 7, «Commissioni»).
**Prima di comprare cerca il titolo su Scalable con l'ISIN:** se non c'è, o se tra prezzo di acquisto e di vendita passa più di quanto dice il
messaggio, salta. Guarda anche i costi che Scalable mostra prima dell'ordine, soprattutto per i titoli inglesi.

**Il filtro sulle zone** non era tra le condizioni richieste: l'ha aggiunto chi ha scritto il bot, perché nella prova storica senza di lui la
perdita massima passa dal 28,7% al 47,4%. Riguarda solo la tendenza: i balzi si comprano sempre. Se nessuna zona è sopra la media arriva una
volta il messaggio ACQUISTI IN TENDENZA IN PAUSA. Per toglierlo, in `investment_engine.py` scrivi `"filtro_mercato": False`.

## 6. Conto di prova e allenamento serale

**Conto di prova** (`paper_portfolio.json`): €10.000 virtuali dal primo giorno in cui il bot gira. Segue tutti gli avvisi, al
netto dei costi stimati (0,20% di spread; per gli investimenti quelli del punto 5), di €0,99 per ogni ordine e con l'effetto del cambio, e non mette mai più soldi di quelli che ha. Le operazioni
intraday entrano solo se il prezzo di ingresso è stato raggiunto davvero. Il saldo arriva ogni sera nel report, la domenica
nel riepilogo accanto al rendimento dell'S&P 500 in euro, e quando scrivi `/stato`. Non conta dividendi e tasse.

**Allenamento**, dal lunedì al venerdì tra le 22:25 e le 22:45, una volta a sera:

1. **Verifica** ogni segnale candela per candela: ingresso, stop, target o chiusura, risultato netto in euro dal prezzo di
   ingresso, massimo movimento contro (MAE) e a favore (MFE).
2. **Previsioni di ogni ora e idee.** Confronta con il prezzo vero ogni previsione su S&P 500, Nasdaq 100 e oro, anche quelle senza
   segnale, e ogni idea del Quadro. Il report dice quante erano giuste.
3. **Diagnosi di ogni perdita sulle azioni, previsione contro realtà.** La causa è la prima che trova:

   | Causa | Quando |
   |---|---|
   | Notizia contraria | È uscita dopo l'ingresso. |
   | Stop troppo stretto | Con uno stop più largo l'operazione avrebbe guadagnato, o perso meno della metà. |
   | Mercato girato | Indice, settore, VIX o tassi sono andati contro. |
   | Volumi esauriti | I volumi dopo l'ingresso sono scesi sotto il 60% di quelli del segnale. |
   | Falso breakout o ingresso tardivo | Nessuna delle altre: il movimento si è girato o non è mai partito. |
   | Cambio | Il titolo ha guadagnato, ma il dollaro ha perso di più. Non corregge nessun parametro. |

4. **Shadow trades.** I 3 candidati migliori scartati per poco si verificano come segnali veri: il report dice se il filtro è
   stato provvidenziale o troppo timido. Quelli che non rispettavano una regola si raccontano soltanto.
5. **Correzione, solo dalla seconda volta e solo con le prove.** Un errore isolato si scrive e basta. Se la stessa causa torna
   almeno 2 volte nelle ultime 20 operazioni, il parametro collegato si muove di un passo, ma solo se la correzione avrebbe migliorato
   il risultato su almeno 25 casi del registro (8 per il lungo termine, che fa meno operazioni). Con meno casi correggeva per caso e
   perdeva segnali buoni (punto 7). Torna indietro di un passo dopo 10 operazioni senza ripetizioni, oppure dopo almeno 2 occasioni
   mancate, se in tutto avrebbero guadagnato. Non scende mai sotto il valore di base.

   | Causa | Parametro | Da | Al massimo |
   |---|---|---|---|
   | Volumi | volume relativo minimo | 1,25 | 2,00 |
   | Mercato | punti tolti se indice o settore non sono allineati | 0 | 15 |
   | Stop | ampiezza dello stop | 1,0 | 1,3 volte |
   | Falso breakout | soglia dello score | 65 | 80 |
   | Notizia | ore di notizie lette | 12 | 24 |
   | Mercato (lungo termine, solo tendenza) | margine dell'indice di zona sulla media | 0% | 3% |
   | Falso breakout (lungo termine, solo tendenza) | forza relativa minima | 0 | 40 punti |

6. **Penalità.** Una regola che perde in media negli ultimi 60 giorni perde punti, fino a non mandare più segnali.
7. **Report** con il risultato netto del giorno in euro, il perché delle perdite, gli shadow trades, le previsioni di ogni ora e i
   parametri per domani.

I parametri sono in `model_weights.json`, con la storia di ogni modifica; per azzerare le correzioni basta cancellare la voce
`appresi`. Il registro tiene le ultime 90 sedute.

**Allenamento iniziale.** Nel registro ci sono già i casi delle 36 sedute dal 2 novembre al 21 dicembre 2026, simulate con dati veri e
segnati `simulazione`: servono all'allenamento e non entrano né nei risultati del report né nel conto di prova. Da quei pochi casi il bot
aveva alzato le soglie a 75 e 90. Il 22 dicembre 2026 sono tornate a 65 e 80: su 689 sedute i segnali tagliati guadagnavano in media lo
0,272%.

## 7. Che cosa dicono le prove (leggilo)

**Commissioni.** Il bot conta €0,99 per ogni ordine, il prezzo del piano di Scalable senza canone: due ordini, €1,98 a operazione. Con un
conto di €10.000 il guadagno medio delle prove diventa:

| Operazione | Investiti | Guadagno medio nelle prove | Tolti i due ordini |
|---|---|---|---|
| Azioni intraday, leva 2x | €1.500 | +€11,85 | +€9,87 |
| Indici di ogni ora, leva 5x | €800 | +€2,36 | +€0,38 |
| Indici di ogni ora, leva 3x (dal 20 dicembre al 3 gennaio) | €800 | +€1,42 | −€0,56 |
| Lungo termine, tendenza | €1.500 | +€29,10 | +€27,12 |
| Lungo termine, balzo | €1.500 | +€31,50 | +€29,52 |

- **I segnali sugli indici sono quelli che ne soffrono.** Ogni messaggio dice quanto vale in media l'operazione, tolti i due ordini, e da quanti
  euro investiti conviene. Sotto quella cifra puoi saltarlo.
- **Più soldi per operazione, meno pesano gli ordini:** €1,98 sono lo 0,13% di €1.500 e lo 0,66% di €300.
- **Con PRIME+** gli ordini da €250 in su non pagano commissioni, anche sui certificati di alcuni emittenti. Però le
  [condizioni di Scalable](https://it.scalable.capital/condizioni-particolari) dicono che comprare e vendere spesso derivati nello stesso giorno
  non rientra nell'uso previsto: leggile prima di cambiare piano per l'intraday.
- Per cambiare la cifra scrivi `commissione_eur` nella voce `parametri` di `model_weights.json` (0 se il tuo piano non fa pagare gli ordini).

**Avvisi su crolli e salite.** Azioni americane con almeno 100 milioni di dollari scambiati al giorno. Si compra un certificato 5x alla barra
dopo il tocco e si vende a fine seduta: la leva è quella vera, i costi l'1,56% (la differenza tra acquisto e vendita vista su un certificato di
questo tipo), commissioni escluse. Dal 29 gennaio 2024 al 23 dicembre 2026 con le barre da un'ora, e solo le ultime 60 sedute con quelle da 5 minuti:

| Movimento | Casi dal 2024 | In guadagno | In media | Ultime 60 sedute, in guadagno | In media |
|---|---|---|---|---|---|
| Crollo normale a −5%, 5x LONG | 6.610 | 47,0% | −0,27% | 39,7% | −3,25% |
| Crollo normale a −8% | 2.232 | 51,8% | +2,11% | 41,4% | −2,75% |
| Crollo normale a −10% | 953 | 54,4% | +3,73% | 43,5% | −2,48% |
| Crollo normale a −12% | 366 | 54,4% | +4,64% | 44,8% | −3,84% |
| Crollo anomalo a −8% | 2.516 | 44,1% | −2,40% | 47,2% | −3,05% |
| Crollo anomalo a −10% | 1.394 | 44,2% | −2,62% | 40,2% | −5,22% |
| Salita normale a +8%, 5x SHORT | 1.958 | 42,1% | −6,07% | 45,9% | −1,25% |
| Salita normale a +10% | 953 | 40,8% | −7,51% | 45,9% | −2,10% |
| Salita anomala a +10% | 1.929 | 43,0% | −4,14% | 44,1% | −1,23% |

- **Le commissioni non sono nella tabella, e con poche decine o centinaia di euro contano.** Con €0,99 a ordine un 5x comprato a −8% lascia in media
  +€0,13 a operazione dal 2024 e −€4,73 nelle ultime 60 sedute se ci metti €100, +€8,59 e −€15,71 se ce ne metti €500.
- **Con un 3x, la leva massima nei giorni di liquidità ridotta, non resta quasi niente.** Lo stesso acquisto a −8% rende in media +0,17% dal 2024 e −1,97%
  nelle ultime 60 sedute, a −10% +0,73% e −1,59%, sempre prima delle commissioni e con lo stesso spread dell'1,56%.
- **I crolli normali da −8% in giù sono il caso migliore, ma non un vantaggio dimostrato.** Hanno reso in tutte e due le metà del periodo, e nelle
  ultime 60 sedute hanno perso: il certificato guadagna circa una volta su due. Le perdite si concentrano nei giorni in cui crollano in tanti: contando ogni
  giornata una volta sola, a −8% la media è +2,60% (455 sedute) e a −10% +4,68% (281). Le soglie della valutazione sono scelte su questi stessi dati.
- **Dal punto più basso i titoli risalgono, ma il punto più basso si conosce solo dopo.** Comprando al tocco di −8%, il titolo è salito almeno dell'1%
  prima di sera nel 72,3% dei casi (66,2% nelle ultime 60 sedute), e una volta su due è sceso ancora di un altro 1-2,4%, secondo l'ora.
- **La leva SHORT dopo una salita ha perso in media in ogni periodo.** Peggio di tutti i titoli già saliti di oltre il 20% nell'ultimo mese: a +10%, −7,30%
  in 621 casi. Un giorno solo pesa molto, il 9 aprile 2025; anche senza quello la media resta negativa.
- **Una vendita limite vicina fa vincere più spesso, non di più.** Dopo un crollo normale a −8%, con il limite a +1% del titolo il 5x guadagna 77 volte su cento
  fino a giugno 2025, 73 dopo e 69 nelle ultime 60 sedute, ma in media fa +0,46%, −0,36% e −3,45%. Tenendo fino a sera: +3,54%, +1,00% e −2,75%.
- **Non hanno migliorato i risultati** aspettare da 15 minuti a 2 ore, comprare solo quando il titolo ha cominciato a girare, uno stop-loss a −2% o −3%.
- **Quanti messaggi.** Rifatte con questo codice, le ultime 59 sedute danno 7,1 messaggi al giorno in media, 6 in una giornata tipica e 22 nella più agitata.

**Intraday.** Le tre regole sono le sopravvissute di quasi 1,9 milioni di combinazioni provate su 3.664 azioni e 689 sedute, dal 22
aprile 2024 al 21 dicembre 2026. Risultati senza leva, al netto dello 0,20% di spread:

| Regola | Casi | In guadagno | Guadagno medio | Valore atteso |
|---|---|---|---|---|
| FORZA USA | 608 | 51,5% | +0,198% | +0,019R |
| RIMBALZO FALLITO USA | 352 | 53,1% | +0,432% | +0,144R |
| CROLLO EUROPA | 163 | 56,4% | +0,498% | +0,212R |

- **Tutte insieme, con i limiti di portafoglio del bot** (3 posizioni aperte, 2 segnali per settore): 578 segnali, 4,2 a settimana, 54,0%
  in guadagno, +0,395% in media (incertezza ±0,253%). Con 2 posizioni e un segnale per settore erano 451, +0,342% in media.
- **Allargare le regole le peggiora.** I casi aggiunti da condizioni un po' più larghe perdono: FORZA USA −0,203%, RIMBALZO FALLITO
  −0,065%, CROLLO EUROPA −0,229% in media.
- **Più titoli europei, più segnali, quasi lo stesso guadagno.** Dal 30 dicembre 2026 il bot guarda anche 81 società della zona euro fuori
  dagli indici. CROLLO EUROPA rifatta come la misura dal vivo, contro il DAX, su 676 sedute fino al 29 dicembre 2026: sui titoli degli
  indici 71 casi, 63,4% in guadagno, +0,797% in media; sulle società aggiunte 31 casi, 54,8%, +0,227%, che non si distingue da zero; a
  Londra e Zurigo 16 casi, 37,5%, −0,663%: quelle borse restano fuori. Con i limiti di portafoglio le operazioni passano da 66 a 92 e la
  somma dei guadagni senza leva da +46% a +51%.
- **Le azioni più forti e più deboli a qualsiasi ora perdono.** 40.494 casi su 689 sedute, tenuti fino a 3 ore: 40,6% in guadagno, −0,179%
  in media, cioè circa lo spread. Per questo il Quadro del mercato le chiama idee, non segnali.
- **Non sono una prova di guadagno futuro.** Con così tante combinazioni qualcuna resta positiva per caso. Quando le migliori
  regole del 2024-2025 sono state provate sul 2026, hanno perso in media circa lo spread: tra −0,03% e −0,28% a operazione.
- **Le ultime 36 sedute** (2 novembre - 21 dicembre 2026) rifatte con questo codice, €10.000, leva degli avvisi, spread e cambio
  compresi: 46 segnali, 6,4 a settimana, 51% in guadagno, +€964. Ma quelle sedute sono tra i dati usati per scegliere le regole.
- **L'allenamento serale finora non ha migliorato il risultato.** Su 689 sedute, somma dei rendimenti senza leva: +230,4% senza
  allenamento, +221,2% con le correzioni di adesso, +200,5% con quelle di prima, che si fidavano di 2 casi.
- **I filtri sui quasi-segnali funzionano.** I 60 shadow trades di quelle 36 sedute avrebbero perso in media lo 0,21% l'uno.

**Motore di ogni ora sugli indici.** Senza leva, al netto di uno spread dello 0,02% (è una mia ipotesi: quello vero dei Turbo guardalo su
Scalable):

| Periodo | Operazioni | A settimana | In guadagno | Guadagno medio | Incertezza |
|---|---|---|---|---|---|
| 2009-2020, anni mai visti dal modello che li prevedeva | 3.296 | 5,9 | 50,2% | +0,011% | ±0,023% |
| Agosto 2024 - dicembre 2026, mai visti | 278 | 3,6 | 58,6% | +0,059% | ±0,064% |

- **Le commissioni se lo mangiano quasi tutto** (tabella qui sopra). Questo motore serve a esserci a ogni ora, non a guadagnare di più: se
  paghi gli ordini, i segnali che contano sono quelli delle tre regole sulle azioni.
- Con il codice vero sulle 35 sedute dal 13 ottobre al 22 dicembre 2026: 45 operazioni, 60,0% in guadagno, +0,130% in media. Pochi casi.

**Lungo termine.** Prova storica con le stesse regole tecniche su 974 titoli, 5 posizioni, in euro, cambi e costi compresi, senza dividendi:

| Periodo | Metodo, all'anno | Dopo il 26% di tasse | Perdita massima | Gli stessi titoli sempre in mano | S&P 500 in euro |
|---|---|---|---|---|---|
| 2006-2015 | +16,5% | +12,6% | −22,6% | +12,4% | +5,9% |
| 2016-2026 | +22,7% | +18,1% | −28,7% | +15,4% | +12,6% |
| 2006-2026 | +19,6% | +15,3% | −28,7% | +14,0% | +9,4% |

| Motivo | Acquisti | In guadagno | Guadagno medio | Incertezza | Il peggiore |
|---|---|---|---|---|---|
| Tendenza | 839 | 51,8% | +1,94% | ±0,90% | −44,3% |
| Balzo | 560 | 57,0% | +2,10% | ±0,97% | −43,3% |

- **I numeri sono più alti del vero:** i titoli sono quelli che OGGI sono grandi, cioè quelli andati bene. Il confronto giusto è con gli
  stessi titoli tenuti sempre in mano, non con l'S&P 500: dopo le tasse il metodo fa poco meglio, con meno perdite.
- **Il caso pesa.** La prova 2016-2026 su metà dei titoli presi a sorte, ripetuta 40 volte, rende +17,8% all'anno (valore di mezzo; 8 volte su
  10 tra +12,6% e +24,6%) e, prima delle tasse, batte gli stessi titoli tenuti fermi nel 73% delle volte.
- **Ci sono anni pessimi:** 2021 −12,3% contro +37,8% dell'S&P 500 in euro, 2022 −5,7% contro −14,4%, 2024 +25,9% contro +31,2%.
- **I balzi sono la parte più solida, ma il guadagno è piccolo.** La regola è stata scelta su Stati Uniti ed Europa e poi provata su Giappone,
  Hong Kong, Canada, Australia e paesi nordici, mai guardati prima: 1.042 casi, +1,03% più della media di quelle borse in 20 sedute. In
  assoluto va in guadagno poco più di un caso su due.
- **Allargare al mondo aiuta poco il rendimento:** con i soli titoli degli indici +17,7% all'anno, con tutti +19,6%. Serve ad avere
  occasioni a ogni ora.
- **Il motore di prima** (solo tendenza, solo S&P 500 come filtro), rifatto sera per sera da febbraio 2024 al 21 dicembre 2026: +39,9% in euro
  contro +53,4% dell'S&P 500. Quello nuovo, dal vivo, non ha ancora storia: la misura il conto di prova.
- Crescita dei conti e target degli analisti non hanno uno storico gratuito: nella prova non ci sono.
- **Le commissioni non sono nella tabella.** Con €0,99 a ordine e un conto che resta di €10.000 il metodo passa da +19,6% a +18,0%
  all'anno, e dopo le tasse da +15,3% a +14,0%.

**Consiglio:** qualche settimana di solo conto di prova, prima di metterci soldi veri.

## 8. Orari (ora di Roma, ora legale compresa)

| Quando | Che cosa fa |
|---|---|
| Lun-Ven, 09:15-22:00 | Scansione ogni 5 minuti se almeno una borsa è aperta |
| Lun-Ven, 10:00-20:30 | Ogni mezz'ora, previsione a 3 ore su S&P 500, Nasdaq 100 e oro |
| Lun-Ven, 10:30, 13:30, 16:15 e 19:00 | Quadro del mercato |
| Lun-Ven, 15:30-21:30 | Avvisi su crolli e salite delle azioni americane, a ogni giro |
| Lun-Ven, 09:45, 10:45 ... 21:45 | Controllo degli investimenti su tutte le borse: prima le vendite, poi gli acquisti |
| Lun-Ven, 22:25-22:45 | Allenamento e report |
| Domenica, 17:55-18:20 | Riepilogo settimanale |
| Sabato, domenica e giorni in cui Scalable è chiusa, un giro all'ora | Solo i comandi `/occasioni`, `/stato`, `/pausa`, `/riprendi` |

Ogni compito si fa una volta sola: se GitHub ritarda o salta la finestra, parte al primo giro utile.
**Chi avvia i giri.** Il workflow «Staffetta» (`staffetta.py`): nelle ore di lavoro del bot ogni passaggio aspetta 5 minuti, prenota
il passaggio dopo e avvia il bot. Se GitHub lascia in coda il passaggio prenotato, dopo un minuto ne prenota un altro. Di notte e
nei festivi la staffetta si ferma. La mattina la riavvia il cron di GitHub: dalle 5 di Roma (le 6 d'estate) ha un'occasione ogni
5 minuti e gliene basta una. Se parte prima dell'apertura, la staffetta la aspetta. Con i due timer del punto 3 continua anche di
notte, con un passaggio l'ora. Un giro di troppo esce subito, e ogni giro del bot avviato dal cron riavvia la staffetta se si è
fermata o se è bloccata in coda da più di dieci minuti.

**Quando Scalable è chiusa il bot sta fermo**, anche se New York è aperta: un segnale non si potrebbe eseguire. Scalable segue i festivi di
Xetra: 1° gennaio, Venerdì Santo, Lunedì dell'Angelo, 1° maggio, 24, 25, 26 e 31 dicembre. Nell'ultima seduta dell'anno, di norma il 30
dicembre, chiude alle 14:00, quindi quel giorno niente segnali americani. Le date e le mezze sedute di New York sono calcolate:
nessun elenco da aggiornare. Quando l'ora legale di Stati Uniti ed Europa è sfasata, le fasce americane si spostano da sole.

## 9. Dati e limiti

- **Europa in ritardo.** I prezzi europei di Yahoo arrivano con circa 15 minuti di ritardo: ogni avviso scrive l'ora dei dati.
  Guarda sempre il prezzo su Scalable prima di un ordine.
- **Future in ritardo.** Il motore di ogni ora guarda i future di S&P 500, Nasdaq 100 e oro, che Yahoo dà con 10 minuti di ritardo: il
  messaggio scrive l'ora dei dati. Il prezzo di riferimento resta quello su Scalable.
- **Cambio di contratto dei future.** Quattro volte l'anno per gli indici, circa sei per l'oro, Yahoo passa al contratto successivo nel mezzo
  della giornata: il prezzo salta di circa un punto senza che il mercato si sia mosso. Il motore confronta le barre con quelle dei singoli
  contratti e toglie il salto, anche dalle operazioni già aperte e dalla verifica della sera. Nella prova da agosto 2024 quei salti toccavano
  11 operazioni su 278: senza, ne restano 267, il 58,4% in guadagno, in media +0,064%.
- **USA.** Prezzo dal vivo di Finnhub per i titoli selezionati, al massimo 55 chiamate al minuto. Se Finnhub non copre un titolo vale
  Yahoo.
- **Yahoo è gratuito e senza garanzie.** Se non risponde, il giro si salta e si riprova dopo 5 minuti; dopo tre giri falliti di fila
  arriva un messaggio ⚙️.
- **Candele mancanti.** La mattina Yahoo lascia vuota la candela di ieri di quasi tutti i titoli: il motore di lungo termine la completa con
  l'ultimo prezzo o con la chiusura precedente, e la controlla con quelle dei giorni prima. Se non ci riesce, quel titolo aspetta.
- **Festivi delle altre borse.** Il bot conosce quelli di New York e di Xetra; per Tokyo, Londra e le altre se ne accorge dai dati, perché quel
  giorno il titolo non scambia. La data di vendita di un balzo può quindi spostarsi di qualche giorno.
- **Volume relativo.** Confronta il volume di oggi con la media delle ultime 20 sedute alla stessa ora, sempre sulle barre a 5 minuti.
  Il volume giornaliero di Yahoo comprende le aste, che in Europa pesano oltre metà degli scambi, e a seduta aperta ingannerebbe.
- **Mezze sedute di New York.** Quando Wall Street chiude alle 19:00 italiane (il 24 dicembre 2026, il giorno dopo il Ringraziamento),
  Yahoo si ferma alle barre del giorno prima: il bot se ne accorge dal prezzo ufficiale, che va avanti, e chiede quelle di oggi con le
  date esatte.
- **Volumi sbagliati di Yahoo.** A seduta aperta, in qualche barra a 5 minuti Yahoo scrive il volume di tutta la giornata: la sera del
  22 dicembre 2026 succedeva in 182 titoli USA su 516, e il volume risultava fino a 3,6 volte quello vero. Il bot riconosce queste
  barre dal volume ufficiale di giornata e le corregge prima di ogni calcolo; gli scambi veri di grossa taglia restano.
- **Certificati.** Il bot non conosce i prodotti di Scalable (ISIN, barriere, spread vero): il prezzo limite sul prodotto lo ricavi tu.
- **Euro Stoxx 50.** L'elenco iniziale è ricostruito dai comunicati di STOXX di settembre 2026; poi si aggiorna da Wikipedia.
- **GitHub.** Nei repository pubblici i minuti di Actions sono gratuiti, ma codice, memoria e log sono visibili a tutti; i segreti no.
  In uno privato i 2.000 minuti gratuiti al mese non bastano. Il cron può tardare o saltare, per questo c'è la staffetta (punto 8).
- **Condizioni di GitHub.** Actions è pensato per attività legate al progetto del repository, senza carichi sproporzionati
  ([condizioni](https://docs.github.com/en/site-policy/github-terms/github-terms-for-additional-products-and-features)): GitHub
  potrebbe limitare o fermare un bot come questo. I giri durano meno di un minuto e l'attesa non occupa macchine.

## 10. File

| File | Contenuto |
|---|---|
| `market_discovery.py` | Universo, prezzi, settori, notizie, cambio. |
| `signal_engine.py` | Regole intraday, score, protezioni, leva, date di FED e BCE. |
| `hourly_engine.py`, `hourly_model.json` | Motore di ogni ora su S&P 500, Nasdaq 100 e oro, con il suo modello. |
| `crash_alerts.py` | Avvisi sulle azioni americane crollate o salite molto oggi, con la valutazione e l'esito della sera. |
| `investment_engine.py`, `world_universe.json` | Investimenti di lungo termine, con l'elenco dei titoli fuori dagli indici principali e gli ISIN. |
| `paper_portfolio.py` | Conto di prova. |
| `daily_trainer.py` | Verifica, diagnosi, shadow trades, correzioni, report. |
| `notifier.py` | Testi e invio dei messaggi, comandi. |
| `staffetta.py` | Avvia il bot ogni 5 minuti senza dipendere dal cron di GitHub. |
| `cloud_entrypoint.py`, `.github/workflows/auto_trading.yml` | Orari, calendario, salvataggio della memoria. |
| `test_suite.py` | Prove automatiche, senza rete. |

Memoria, salvata nel repository a ogni giro che la cambia (non modificarla mentre il bot lavora): `predictions_log.csv` (ogni
segnale e ogni caso osservato, con esito e diagnosi), `model_weights.json`, `active_investments.json`, `paper_portfolio.json`,
`sent_alerts_today.json`, `bot_state.json` (ultimo comando letto, pausa, ultimo allenamento, esiti degli avvisi), `daily_universe_cache.json`.

## 11. Prove in locale (facoltative)

Servono Python 3.11 o più recente e `pip install -r requirements.txt pytest`.

```bash
python3 -m pytest -q test_suite.py
```

```bash
python3 cloud_entrypoint.py --simula 2026-12-21
```

Rifà a secco una giornata passata, al massimo 60 giorni fa, senza mandare messaggi.

```bash
python3 crash_alerts.py
```

Come stanno adesso, o nell'ultima seduta, gli otto titoli degli avvisi e gli altri che si muovono di più.

```bash
python3 investment_engine.py
```

Il controllo degli investimenti di adesso, a secco.

```bash
python3 investment_engine.py --prova-storica
```

Rifà la prova storica del motore di lungo termine: scarica le storie dal 2005, circa un minuto.

Variabili d'ambiente: `BOT_ORA="AAAA-MM-GG HH:MM"` (ora di Roma simulata), `BOT_DRY=1` (stampa i messaggi invece di mandarli),
`BOT_MEMORIA` e `BOT_CACHE` (cartelle della memoria e delle barre), `BOT_MOTORE=diretto` (richieste dirette a Yahoo, senza yfinance).
