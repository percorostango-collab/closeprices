# Cosa sa fare Prezzi Vicini — e cosa no

Questo documento dice le cose come stanno. L'app mostra gli stessi limiti nella schermata di ogni prodotto,
sotto il titolo "Cosa non sappiamo".

## In una frase
Scansioni un codice a barre e l'app ti dice **cosa è stato verificato** su quel prodotto: quale catalogo online lo
contiene (provato dal codice a barre nella scheda), quali negozi vicini appartengono a quelle catene. Dove non ha una
prova, lo scrive: **"non trovato" è una risposta normale, e in molti casi sarà quella che vedrai.**

## Cosa NON fa
0. **Prezzi online di riferimento (novità).** Come nell'app originale, l'app mostra i prezzi trovati su Google Shopping (serve una chiave SerpApi, quota gratuita limitata). Ogni riga dichiara se è stata trovata col codice a barre o solo per somiglianza di nome: **non sono verificati** sulla pagina del negozio e non dicono nulla sul negozio fisico vicino.
1. **Non mostra il prezzo sullo scaffale di un negozio.** Non è un dato pubblico e non lo stimiamo. Il prezzo che a volte
   compare è quello del *catalogo online* della catena, e l'app lo dice ("prezzo del sito online").
2. **Non sa se il negozio vicino ha il prodotto.** Sa solo che il catalogo della catena lo contiene.
   Gli assortimenti cambiano da negozio a negozio, soprattutto nelle catene a franchising.
3. **Non copre tutte le catene.** Misura del 24/11/2026 su 63 siti di catene (sonda in `prezzi-vicini-probe/results`):
   - il codice a barre risulta nella scheda (con prezzo) solo per pochissime catene: Prezzemolo & Vitale, e solo in
     parte Lidl e Carrefour; cercando per codice è stato confermato anche su Todis a Casa;
   - circa 19 siti respingono gli accessi automatici da server esterni;
   - 6 mostrano i prodotti solo con JavaScript;
   - per Esselunga e Pam le schede esistono ma non riportano né codice né prezzo nel testo della pagina;
   - per le altre catene la misura non è stata decisiva.
   Dove il catalogo non è consultabile, l'app non dice nulla su quella catena: non la nasconde, la conta come "non consultabile".
4. **Non riconosce i prodotti che non sono in Open Food Facts.** Li chiama "non riconosciuti" e non propone nomi ipotetici.
   Puoi proporre nome e marca: valgono per tutti solo quando 3 utenti diversi concordano.
5. **I negozi arrivano da OpenStreetMap**, caricati una volta. Per impostazione predefinita sono supermercati e alimentari.
   A Roma e Napoli circa metà dei negozi ha l'identificativo ufficiale della marca; gli altri si riconoscono dal nome e
   quelli che non si riconoscono compaiono tra "altri negozi, nessuna informazione".
   Elettronica, casa e bellezza non sono caricate di default.
6. **I dati invecchiano.** Una conferma di catalogo vale 30 giorni, poi viene rifatta alla scansione successiva.

## Come leggere la fiducia
| Etichetta | Significa | Si mostra |
|---|---|---|
| Verificato (dati strutturati) | il codice a barre è dichiarato nei dati della scheda del catalogo | sempre |
| Verificato (testo della scheda) | il codice compare nella pagina di UN solo prodotto | sempre |
| Probabile | marchio proprio della catena, dal prefisso del codice (oggi solo Eurospin) | con l'etichetta "Probabile" |
| Nessuna informazione | negozio vicino di una catena su cui non sappiamo nulla | in una sezione chiusa |

Una pagina che elenca più prodotti, o che cita il codice in un riquadro "altri prodotti", **non** vale come prova.
Un nome simile **non** vale come prova.

## Come migliorare la copertura (in ordine di costo)
1. Aggiungere connettori mirati per le catene che espongono un'API o una ricerca per codice (servono misure per catena).
2. Un browser automatico per i siti con JavaScript: fragile e al limite dei termini d'uso di molti siti.
3. Dati a pagamento di un fornitore: l'unico modo di avere prezzi di negozio affidabili.


## Aggiunte del 26/11/2026
- **Somiglianze per nome nei cataloghi**: quando il codice non compare in nessuna scheda, si cerca per nome e si accetta una scheda solo se il titolo ha la stessa marca, lo stesso formato, la stessa confezione e nessuna variante in più (per esempio "plant-based", "zero", "light"). Compaiono in una sezione a parte, come *"possibile corrispondenza, NON verificata col codice a barre"*, e **non** sbloccano i negozi vicini.
- **Più banche dati per riconoscere il prodotto**: se Open Food Facts non conosce il codice si prova Open Beauty Facts, Open Pet Food Facts e Open Products Facts.
- **Suggerimento di nome**: per un prodotto non riconosciuto, il titolo indicato da Google Shopping viene mostrato come suggerimento *non verificato*; il prodotto resta "non riconosciuto".

## Aggiunte del 27/11/2026
- **Una conferma non può più essere l'eco della ricerca.** Sui siti veri alcune pagine di ricerca ripetevano il codice cercato (casella,
  titolo, intestazione "Risultati per…", indirizzo con `?s=…`) e venivano scambiate per prodotti. Ora un codice dopo un `?`, in un
  campo di ricerca o dopo una frase come "Risultati per" non conta. Un codice nel *percorso* di un indirizzo di prodotto
  (`/p/nome/8001250120267.html`) invece sì. Le conferme false salvate prima della correzione sono state cancellate.
- **Schede che citano altri codici** (prodotti correlati): valgono se la pagina dichiara un solo prodotto e il titolo è coerente col prodotto cercato.
- **Ricerca aperta sul web (OmniRoute)**: vedi `docs/RENDER_TURSO.md`, sezione 7. Limiti: dipende da ciò che i provider di ricerca restituiscono; un sito che blocca
  sia i nostri server sia quelli di OmniRoute resta invisibile; un prezzo letto dall'LLM è sempre un riferimento, non un prezzo certificato.

## Aggiunte del 15/12/2026
- **Indipendenza da SerpApi:** mai usato in automatico; se risponde "ricerche esaurite" il servizio lo ricorda fino a fine mese. La ricerca web gira con
  una chiave gratuita a scelta (Tavily, Serper, Jina, Brave) oppure, senza chiavi, con DuckDuckGo (non ufficiale, può bloccare i server in cloud).
- **Prezzi online dalle pagine lette dal servizio** (etichetta "codice a barre verificato nella pagina"): sono prezzi del sito online del negozio,
  non dello scaffale. Google Shopping, se disponibile, si aggiunge.
- **Risultati tardivi:** le catene che non finiscono entro 6-8 secondi continuano in secondo piano e si salvano da sole; l'app si aggiorna ogni 12 secondi.
- **Ricerca mirata:** per le catene con negozi vicini e nessuna prova, si cerca direttamente sul loro sito. Serve una ricerca web non a quota stretta;
  i negozi online di Conad ed Esselunga non hanno una ricerca leggibile dal servizio, quindi si trovano solo così.
