# Render + Turso + GitHub Actions

Architettura: **Render** ospita il servizio (risponde alle scansioni), **Turso** conserva i dati, **GitHub Actions**
fa il lavoro lento (carica i negozi, scopre i cataloghi, verifica i prodotti in coda). Nessun computer tuo acceso.

## 1. Variabili su Render (Environment)
| Nome | Valore |
|---|---|
| `PV_TURSO_URL` | l'indirizzo del database, quello che inizia con `libsql://...turso.io` (va bene così) |
| `PV_TURSO_TOKEN` | un token **del database** (non dell'account): in Turso, scheda del database → *Create token* |
| `PV_CONTACT` | la tua email (viene inviata ai siti che interroghiamo, come chiedono le loro regole) |

Le variabili vanno su **Render** (il servizio) e, come *Secrets*, su **GitHub** (vedi punto 4). Su Turso non si mette nulla.

## 2. Dopo il deploy: apri `/v1/diag`
`https://prezzi-vicini-api.onrender.com/v1/diag` mostra lo stato **senza mai mostrare il token**.
- `"database": "ok"` e un elenco di `tabelle` → tutto a posto.
- `"database": "errore"` → leggi `errore`:
  - *"Turso ha rifiutato il token"* → token sbagliato o scaduto: creane uno nuovo **per il database** e aggiornalo su Render.
  - *"connessione a Turso non riuscita"* → `PV_TURSO_URL` sbagliato (controlla `turso_host` nella stessa pagina).
  - *"Turso ha risposto HTTP 404"* → l'indirizzo non è quello di un database.
  - *"errore SQL"* → copia il testo e mandamelo.
- `turso_url_impostato` / `turso_token_impostato` a `false` → la variabile non è arrivata al servizio (Render → Environment → *Save* → *Manual Deploy*).

`/v1/health` risponde sempre (non usa il database); `/v1/coverage` e `/v1/scan` ora rispondono **503 con il motivo**
quando il database non risponde, invece di un "Internal Server Error" muto.

## 3. Cosa è stato corretto rispetto al pacchetto che mi hai mandato
1. La libreria `libsql` restituisce le righe come tuple, mentre il servizio le legge per nome (`riga["catena"]`):
   ogni query avrebbe dato errore anche con la connessione giusta. Ora il servizio parla con Turso via HTTPS con `requests`
   (nessuna libreria nativa, nessun WebSocket), e le righe si leggono per nome come con SQLite.
2. Lo schema delle tabelle veniva ricreato a ogni richiesta (10 comandi di rete a scansione): ora una volta per avvio.
3. **`server/cli.py` apriva il database senza le impostazioni** (riga 46): la manutenzione su GitHub avrebbe scritto su un
   file locale del computer di GitHub, perso a fine corsa, senza alcun errore e senza mai arrivare su Turso. Corretto, e
   un test controlla che i dati finiscano nel database giusto.

## 4. GitHub Actions
Nel repository: *Settings → Secrets and variables → Actions → New repository secret*, tre volte:
`PV_TURSO_URL`, `PV_TURSO_TOKEN`, `PV_CONTACT` (stessi valori di Render).
Poi **una volta a mano**: *Actions → Manutenzione Prezzi Vicini → Run workflow*. Fa tre cose di seguito
(verifica prodotti in coda, scoperta dei cataloghi, caricamento dei negozi da OpenStreetMap) e può durare un'ora.
Da lì in poi gira da solo: ogni ora la coda dei prodotti, ogni giorno la scoperta dei cataloghi, il primo del mese i negozi.

## 5. Limiti dei piani gratuiti
- **Render gratuito** si addormenta dopo un periodo di inattività: la prima scansione dopo la pausa può richiedere circa
  un minuto (l'app lo spiega e aspetta fino a 100 secondi).
- **Turso gratuito**: le fonti consultate il 24/11/2026 indicano circa 500 milioni di righe lette e 10 milioni scritte al
  mese e 5 GB (qualcuna parla di 9 GB): controlla i numeri sul tuo account. Questo servizio ne usa una frazione minima.
  Superata la quota, le richieste vengono rifiutate: lo vedresti in `/v1/diag`.
- **GitHub Actions**: le esecuzioni programmate non sono puntuali al minuto; nei repository pubblici di norma vengono
  sospese dopo molti giorni senza attività nel repository: se succede, riattivale dalla scheda Actions.
- **Indirizzi dei server**: 19 dei 63 siti di catene respingono i server in cloud (GitHub e, probabilmente, Render).
  È un limite dei siti, non risolvibile da qui.

## 6. Prezzi online di riferimento (Google Shopping via SerpApi)
È la fonte che dava sempre un riferimento di prezzo nell'app originale, ora dentro il servizio con cache e quota controllata.

1. Su **Render → Environment** aggiungi `PV_SERPAPI_KEY` con la chiave SerpApi che già usavi (serpapi.com → Manage API key). Poi *Save*: il servizio si riavvia.
2. Controlla `/v1/diag`: `serpapi_key_impostata` deve essere `true`.

**Quota.** Il piano gratuito di SerpApi indica 250 ricerche al mese e 50 all'ora (pagina prezzi, 26/11/2026: verifica sul tuo account). Il servizio:
- cerca per codice a barre (1 ricerca) e, solo se non trova nulla, per nome (altra ricerca);
- ricorda il risultato per 3 giorni (1 giorno se non ha trovato nulla): lo stesso prodotto non costa altre ricerche;
- si ferma da solo a 200 ricerche al mese (`PV_SHOPPING_MONTHLY_LIMIT`) e lo dice nell'app ("quota esaurita"): mostra i prezzi già salvati.
Con questi numeri bastano per circa 100-200 prodotti diversi al mese. Se superi la quota gratuita dovresti passare a un piano a pagamento: non è gratuito oltre.

**Come si leggono i prezzi.** Ogni riga dice come è stata trovata: *"trovato cercando il codice a barre"* oppure *"somiglianza di nome: controlla che sia lo stesso prodotto"*. Non sono verificati sulla pagina del negozio.

## 7. Ricerca aperta sul web (gratuita)
Per trovare i negozi online che non sono nel registro (SpesaSicura, Carrefour, grossisti, ecc.) il servizio fa una ricerca sul web e
**verifica ogni pagina trovata** leggendola davvero: il codice a barre nella pagina vera (non l'eco di una ricerca) è una prova; un titolo
con stessa marca, formato e confezione è solo una "possibile corrispondenza", dichiarata come tale. Un prezzo letto dall'LLM vale solo se
la frase che lo contiene esiste identica nella pagina. Gli indirizzi interni (localhost, reti private) non si leggono mai.

**Non serve ospitare OmniRoute.** Il suo stesso manuale indica come minimo 2 GB di memoria per dashboard e chat leggera, mentre il piano
gratuito di Render ha 512 MB e un disco che si cancella a ogni riavvio. Le tre funzioni che servono sono separate e si collegano
direttamente a servizi gratuiti.

**SerpApi non viene mai usato in automatico** (il piano gratuito è di sole 250 ricerche al mese e si esaurisce): è attivo soltanto se imposti
tu `PV_SEARCH_BACKEND=serpapi`. Se SerpApi risponde "ricerche esaurite" il servizio lo ricorda per tutto il mese e non ritenta.

**Senza nessuna chiave la ricerca web funziona lo stesso**, con DuckDuckGo (versione HTML, gratuita, non ufficiale): è il ripiego quando non c'è
altro servizio configurato. Può bloccare le richieste dei server in cloud: in quel caso `/v1/diag/web` lo dice, e basta aggiungere una chiave
gratuita qui sotto. Si spegne con `PV_SEARCH_BACKEND=off`.

**I prezzi online** vengono prima di tutto dalle **pagine dei negozi che il servizio ha letto e verificato** (etichetta "codice a barre
verificato nella pagina"): non costano nulla e non dipendono da nessuno. Google Shopping (SerpApi) si aggiunge solo se la chiave c'è e ha ancora
ricerche.

**Per una ricerca più affidabile** aggiungi una di queste chiavi gratuite (il servizio sceglie la prima disponibile in quest'ordine, prima del ripiego senza chiave):
| Variabile | Servizio | Note (controlla sul sito: i piani cambiano) |
|---|---|---|
| `PV_TAVILY_KEY` | Tavily | piano gratuito con crediti mensili |
| `PV_SERPER_KEY` | Serper | crediti gratuiti iniziali |
| `PV_JINA_KEY` | Jina | crediti gratuiti iniziali |
| `PV_BRAVE_KEY` | Brave Search | |
| `PV_SEARCH_BACKEND` | per forzare la scelta (`tavily`, `serper`, `jina`, `brave`, `serpapi`, `omniroute`) | |

**Lettura delle pagine che bloccano i nostri server:** automatica con Jina Reader (gratuito senza chiave, circa 20 richieste al minuto).
Si spegne con `PV_FETCH_FALLBACK=off`.

**LLM (consigliato, gratuito):** serve a leggere il prezzo da pagine senza dati strutturati e a confermare le somiglianze di nome.
Un modello principale e fino a 5 ripieghi, con questi nomi (solo su Render, mai nel codice):
```
LLM_PROVIDER=gemini
LLM_MODEL=<modello gratuito di Gemini>
LLM_API_KEY=<chiave>
LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta
LLM_TIMEOUT_SECONDS=120

LLM_FALLBACK_1_PROVIDER=openrouter
LLM_FALLBACK_1_MODEL=<modello gratuito con suffisso :free>
LLM_FALLBACK_1_API_KEY=<chiave>
LLM_FALLBACK_1_BASE_URL=https://openrouter.ai/api/v1

LLM_FALLBACK_2_PROVIDER=groq
LLM_FALLBACK_2_MODEL=<modello gratuito>
LLM_FALLBACK_2_API_KEY=<chiave>
LLM_FALLBACK_2_BASE_URL=https://api.groq.com/openai/v1
```
`gemini` usa l'API nativa di Google; ogni altro provider l'API compatibile con OpenAI. Se un modello dà errore, esaurisce la quota o non
risponde in tempo, il servizio passa al successivo e lo mette in pausa per 90 secondi, così le scansioni dopo non aspettano. L'LLM non ha
mai l'ultima parola: ciò che dice viene sempre verificato dal nostro codice sulla pagina.

**OmniRoute resta supportato** se lo ospiti dove c'è memoria (`PV_OMNIROUTE_URL`, `PV_OMNIROUTE_KEY`, `PV_LLM_MODEL`).

**Prova dal vivo:** apri `https://prezzi-vicini-api.onrender.com/v1/diag/web`. Dice quale servizio di ricerca usa, se la ricerca e la lettura
funzionano, quali domini ha trovato per un prodotto di prova e se l'LLM risponde. Mai chiavi né contenuti.

**Tempi.** La scoperta parte insieme al resto della scansione e la scansione aspetta fino a 25 secondi (`PV_DISCOVERY_BUDGET_S`); se non ha
finito, risponde comunque e l'app si aggiorna da sola ogni 12 secondi.

## 8. Le chiavi che servono davvero (e perché)
Nessuna chiave si può creare al posto tuo: ogni servizio chiede la tua email e l'accettazione dei suoi termini. Sono pochi minuti ciascuna.
| Per cosa | Dove | Variabile su Render |
|---|---|---|
| Ricerca web (la più importante) | Tavily o Serper (crediti gratuiti) | `PV_TAVILY_KEY` oppure `PV_SERPER_KEY` |
| Lettura pagine che bloccano i nostri server | Jina (la lettura **senza chiave dà 403 da Render**, verificato con `/v1/diag/web`) | `PV_JINA_KEY` |
| Giudizio e prezzi (LLM) | Google AI Studio (Gemini), poi OpenRouter e Groq come ripieghi | `LLM_*` come sopra |

**SerpApi.** Se è esaurita (250 su 250 al mese) non serve fare nulla: il servizio lo rileva, lo ricorda fino a fine mese e mostra i prezzi delle pagine
verificate. Puoi anche toglierne la variabile `PV_SERPAPI_KEY` da Render.

**Tempi.** Una risposta arriva entro circa 6-8 secondi (`PV_INDEX_BUDGET_S`, `PV_DISCOVERY_BUDGET_S`); ciò che non ha finito **continua in
secondo piano e si salva da solo**, e l'app si aggiorna ogni 12 secondi. Per ogni catena con negozi vicini e nessuna prova, la ricerca mirata
cerca direttamente sul suo sito (`PV_DISCOVERY_TARGETED_CHAINS`, predefinito 3).

**Per segnalarmi un problema:** nella schermata del risultato c'è il pulsante *Copia dettagli tecnici*: incolla qui il testo e vedo tutto
quello che il servizio ha fatto per quel prodotto.
