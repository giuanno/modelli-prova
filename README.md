# ⛽ Prezzi Carburanti — Progetto "Qualità discutibile"

Applicazione web per il monitoraggio e il confronto dei prezzi dei carburanti in Italia, basata sugli Open Data giornalieri del Ministero delle Imprese e del Made in Italy (MIMIT), con visualizzazione su mappa interattiva e sistema di segnalazioni degli utenti sullo stato degli impianti.


---

## 1. Nome e descrizione

**Nome del progetto:** Prezzi Carburanti (`MMQS-QD Carburanti`)

### Il problema che risolve
Il costo del carburante può variare sensibilmente anche tra stazioni di servizio situate a pochi chilometri di distanza. Inoltre, i prezzi esposti o lo stato operativo delle colonnine (es. *self-service guasto*, *impianto temporaneamente chiuso*, *prezzo non corrispondente*) non sono sempre immediatamente verificabili prima di recarsi sul posto.

**Prezzi Carburanti** risolve questo problema aggregando i dataset ufficiali pubblicati quotidianamente dal MIMIT in un database locale interrogabile rapidamente: permette di cercare i distributori per **comune** o **provincia**, filtrarli per tipologia di carburante (**Benzina**, **Gasolio**, **GPL**, **Metano**), ordinarli automaticamente dal più conveniente al più costoso, localizzarli su una mappa interattiva che evidenzia il miglior prezzo di zona e consultare o inviare segnalazioni testuali sullo stato degli impianti.

### Chi la usa
- **Automobilisti e cittadini (Visitatori / Utenti registrati):** consultano rapidamente i prezzi nella propria zona per risparmiare sul rifornimento, individuano gli impianti sulla mappa e condividono segnalazioni utili con gli altri utenti.
- **Amministratori / Moderatori (Admin):** aggiornano i dati dei prezzi tramite caricamento di file CSV dall'interfaccia web e moderano le segnalazioni pubblicate dagli utenti per mantenere affidabili le informazioni.

---

## 2. Gruppo

Gruppo **Qualità discutibile**:

- **Serena Paparella** — GitHub: [@serenauniba](https://github.com/serenauniba)
- **Giovanni Perrucci** — GitHub: [@giuanno](https://github.com/giuanno)
- **Matteo Moro** — GitHub: [@MMoro-Uni](https://github.com/MMoro-Uni)

---

## 3. Dati

### Dataset utilizzato
L'applicazione utilizza il dataset pubblico ufficiale **"Carburanti - prezzi praticati e anagrafica degli impianti"**, composto da due file CSV (separati dal carattere pipe `|` e preceduti da una riga di intestazione con la data di estrazione `Estrazione del YYYY-MM-DD`):

1. **Anagrafica impianti attivi** (`anagrafica_impianti_attivi.csv`): identificativo impianto, gestore, bandiera, tipologia impianto, nome, indirizzo, comune, provincia e coordinate geografiche (`latitudine`, `longitudine`).
2. **Prezzi praticati alle ore 8:00** (`prezzo_alle_8.csv`): identificativo impianto, descrizione carburante, modalità di servizio (`isSelf`), prezzo praticato e data/ora di comunicazione (`dtComu`).

- **Fonte:** Ministero delle Imprese e del Made in Italy (MIMIT) — Osservaprezzi Carburanti
- **Link alla pagina del dataset:** https://www.mimit.gov.it/it/open-data/elenco-dataset/carburanti-prezzi-praticati-e-anagrafica-degli-impianti
- **Link diretti ai file CSV:**
  - `https://www.mimit.gov.it/images/exportCSV/anagrafica_impianti_attivi.csv`
  - `https://www.mimit.gov.it/images/exportCSV/prezzo_alle_8.csv`
- **Licenza:** **Italian Open Data License v2.0 (IODL 2.0)** — http://www.dati.gov.it/iodl/2.0/

### Come vengono importati i dati nell'applicazione
L'acquisizione e l'importazione dei dati avvengono tramite una pipeline in tre fasi situata nella cartella [`server/`](server/) (documentata in dettaglio in [`server/README.md`](server/README.md)):

1. **Download (`python server/mimit-dl.py`):** scarica i due CSV dal portale MIMIT utilizzando la sola libreria standard Python. Valida il preambolo con la data di estrazione, le colonne obbligatorie e la dimensione della risposta (`Content-Length`), salvando in `server/downloads/carburanti/` sia una copia storicizzata (`<nome>_<YYYY-MM-DD>.csv`) sia la copia corrente (`<nome>_latest.csv`), oltre a un file `.meta.json` per supportare richieste HTTP condizionali (`ETag` / `Last-Modified` / `304 Not Modified`).
2. **Inizializzazione/verifica schema (`python server/create-db.py`):** crea il database SQLite `server/database/carburanti.db` a partire da [`server/schema.sql`](server/schema.sql) (tabelle `impianto` e `prezzo` con chiavi esterne, vincoli `CHECK` sulla presenza di coordinate valide o indirizzo, e indici `COLLATE NOCASE` su comune e provincia) oppure ne verifica l'integrità se già esistente.
3. **Importazione atomica (`python server/import-data.py`):** legge i file `*_latest.csv` separati da `|`, crea automaticamente un backup online del database precedente in `server/database/backups/`, popola un database temporaneo di *staging* con inserimenti batch (`UPSERT` che mantengono il prezzo più recente per impianto/carburante/modalità), valida i vincoli relazionali e sostituisce in modo atomico `server/database/carburanti.db`.
4. **Caricamento da interfaccia Web (Admin):** gli utenti con ruolo `admin` dispongono inoltre nella home page della sezione *"Carica CSV prezzi"*, che invia un file `.csv` all'endpoint `POST /api/upload-csv` per aggiornare i prezzi senza accedere al terminale.

---

## 4. Funzionalità

### Cosa fa l'applicazione
- **Ricerca geografica per Comune o Provincia:** interrogazione dei distributori tramite nome del comune (es. `Bari`) o sigla automobilistica della provincia a due lettere (es. `BA`), case-insensitive.
- **Filtro per carburante e ordinamento per convenienza:** selezione immediata tra **Benzina**, **Gasolio**, **GPL** e **Metano**; il frontend individua il miglior prezzo disponibile per ciascun impianto (includendo varianti self/servito e gasoli speciali) e ordina la lista in ordine crescente di prezzo (`€/l`).
- **Mappa interattiva con evidenziazione del miglior prezzo:** visualizzazione geografica su mappa **Leaflet / OpenStreetMap** con centramento automatico sui risultati (`fitBounds`), popup informativi protetti da XSS (costruiti tramite DOM API) e marker differenziati per colore:
  - **Verde** (raggio maggiore): distributore/i con il **prezzo più basso** nell'area cercata;
  - **Blu**: altri distributori con prezzo disponibile;
  - **Grigio**: impianti privi di prezzo per il carburante selezionato.
- **Segnalazioni testuali sugli impianti (CRUD):** ogni scheda distributore include una sezione espandibile *"Segnalazioni"* in cui è possibile leggere i messaggi lasciati dagli utenti, inviare nuove note (fino a 1000 caratteri), modificarle inline o eliminarle.
- **Pannello Admin di caricamento CSV:** form multipart riservato agli amministratori per il caricamento di file CSV aggiornati.

### Ruoli utente
L'applicazione prevede tre livelli di accesso:

| Ruolo | Permessi e funzionalità disponibili |
| :--- | :--- |
| **Visitatore (non autenticato)** | Cerca i distributori per comune/provincia e tipo di carburante, visualizza lista ordinata e mappa interattiva, legge le segnalazioni esistenti. |
| **Utente autenticato (`user`)** | Tutte le funzionalità del visitatore + invio di nuove segnalazioni testuali sui distributori e **modifica / eliminazione delle proprie segnalazioni**. |
| **Amministratore (`admin`)** | Tutte le funzionalità dell'utente autenticato + **moderazione (modifica ed eliminazione) delle segnalazioni di qualsiasi utente** + accesso al pannello **"Carica CSV prezzi"** per aggiornare il dataset da interfaccia web. |

### Screenshot


- Vista ricerca e mappa: `![Ricerca e mappa](docs/screenshots/home.png)`
- Segnalazioni e pannello Admin: `![Pannello Admin](docs/screenshots/admin.png)`
- - pagina id login: `![login](docs/screenshots/login.png)`


---

## 5. Architettura

### Stack tecnologico
- **Linguaggi:** Python 3.11+, HTML5 (template Jinja2), CSS3, JavaScript (ES6+ vanilla).
- **Framework e librerie:**
  - **Servizio dati e pipeline ETL (`server/`):** interamente basato sulla **Python Standard Library** (`http.server.ThreadingHTTPServer`, `sqlite3`, `urllib.request`, `csv`, `decimal`, `argparse`), senza dipendenze di terze parti. Espone l'endpoint REST `GET /v1/data?t=<com|prov>&l=<luogo>` su `127.0.0.1:4444`.
  - **Web App, autenticazione e segnalazioni:** **Flask** con template **Jinja2** ([`templates/`](templates/)), compatibile sia con `Flask-Login` (`current_user`) sia con sessioni Flask native (`session['username']`, `session['role']`), preposto a servire le pagine HTML e gli endpoint `/login`, `/logout`, `/api/reports` e `/api/upload-csv`.
  - **Frontend (`static/`):** JavaScript vanilla modulare diviso in [`ui.js`](static/js/ui.js) (ricerca, normalizzazione dati, filtri, CRUD segnalazioni, upload CSV) e [`map.js`](static/js/map.js) (rendering mappa), sincronizzati tramite l'evento DOM custom `stationsUpdated`, con foglio di stile responsive in [`style.css`](static/css/style.css).
- **Database:** **SQLite 3** (`server/database/carburanti.db`). Il server `api.py` apre il database esclusivamente in modalità **read-only** (`?mode=ro` e `PRAGMA query_only = ON`), validando integrità (`quick_check`, `foreign_key_check`) all'avvio e sanitizzando ogni riga prima della serializzazione JSON.
- **API e risorse esterne:**
  - **MIMIT Open Data CSV** (`https://www.mimit.gov.it/images/exportCSV/`) per il download dei dataset;
  - **OpenStreetMap** (`https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png`) per le tile cartografiche;
  - **Leaflet 1.9.4** (caricato via CDN `https://unpkg.com/leaflet@1.9.4/`) per la mappa interattiva.

### Struttura principale delle cartelle
```text
.
├── idee/                         # Proposte progettuali iniziali dei membri del gruppo
│   ├── giovanni.md
│   ├── matteo.md
│   └── serena.md
├── server/                       # Pipeline dati MIMIT, database SQLite e HTTP API prezzi
│   ├── api.py                    # Server HTTP REST read-only (GET /v1/data su 127.0.0.1:4444)
│   ├── create-db.py              # Creazione e verifica integrità del database SQLite
│   ├── import-data.py            # Importazione CSV con staging, validazione e backup automatico
│   ├── mimit-dl.py               # Downloader dataset CSV ufficiali del MIMIT
│   ├── schema.sql                # Schema relazionale SQLite (tabelle impianto e prezzo + indici)
│   ├── README.md                 # Documentazione tecnica dettagliata dei moduli backend dati
│   ├── downloads/carburanti/     # (Generata a runtime) CSV scaricati e metadati ETag/Last-Modified
│   └── database/                 # (Generata a runtime) carburanti.db e cartella backups/
├── static/                       # Asset statici del frontend
│   ├── css/
│   │   └── style.css             # Stile grafico responsive dell'applicazione
│   └── js/
│       ├── map.js                # Modulo mappa Leaflet/OpenStreetMap e gestione marker/popup
│       └── ui.js                 # Logica filtri, lista impianti, CRUD segnalazioni e upload CSV
├── templates/                    # Template HTML Jinja2 per l'applicazione Flask
│   ├── base.html                 # Layout comune, topbar e stato autenticazione/ruolo
│   ├── index.html                # Pagina principale (filtri, upload CSV admin, mappa e lista)
│   └── login.html                # Pagina di autenticazione utente
├── .gitignore
└── README.md                     # Questo documento
```

---

## 6. Come avviarla

### Requisiti
- **Python 3.11** o versione successiva (con il modulo standard `sqlite3` abilitato)
- **SQLite 3**
- Connessione Internet attiva (necessaria al primo avvio per scaricare i CSV dal sito del MIMIT e, nel browser, per caricare Leaflet e le mappe di OpenStreetMap)

### Installazione

1. **Clonare il repository e posizionarsi nella cartella di progetto:**
   ```bash
   git clone https://github.com/mmqs-qualitaDiscutibile/progetto-mmqs/blob/main/README.md
   cd progetto-mmqs
   ```

2. **Creare e attivare un ambiente virtuale Python:**
   - Su **Windows (PowerShell):**
     ```powershell
     python -m venv .venv
     .\.venv\Scripts\Activate.ps1
     ```
   - Su **Linux / macOS:**
     ```bash
     python3 -m venv .venv
     source .venv/bin/activate
     ```

3. **Installare le dipendenze:**
   > Gli script in `server/` usano esclusivamente la libreria standard di Python. Per il server web dei template/autenticazione è richiesto **Flask** (o eventuale `requirements.txt` se presente):
   ```bash
   pip install flask
   ```
   
4. **Scaricare i dataset MIMIT e popolare il database SQLite:**
   Dalla radice del repository eseguire in sequenza:
   ```bash
   python server/mimit-dl.py
   python server/create-db.py
   python server/import-data.py
   ```
   Al termine verrà generato il database `server/database/carburanti.db` con tutti gli impianti attivi e i prezzi aggiornati.

### Variabili d'ambiente da impostare
- **Servizio API dati (`server/api.py`):** **nessuna variabile d'ambiente richiesta** (eventuali personalizzazioni di porta, host o percorso DB si passano da riga di comando con `--host`, `--port`, `--db-path`).
- **Applicazione Web Flask:** impostare la chiave di sessione e il modulo principale prima dell'avvio:
  - Su **Windows (PowerShell):**
    ```powershell
    $env:FLASK_APP = "app.py"          # [DA VERIFICARE se il file entry-point Flask ha un altro nome]
    $env:SECRET_KEY = "chiave-segreta-sviluppo-locale"
    ```
  - Su **Linux / macOS:**
    ```bash
    export FLASK_APP="app.py"          # [DA VERIFICARE se il file entry-point Flask ha un altro nome]
    export SECRET_KEY="chiave-segreta-sviluppo-locale"
    ```

### Comando di avvio
L'architettura prevede due processi locali distinti:

1. **Terminale 1 — Avviare l'API REST dei prezzi carburanti** (in ascolto su `http://127.0.0.1:4444`):
   ```bash
   python server/api.py
   ```
   È possibile verificare subito che l'API risponda visitando o interrogando:
   `http://127.0.0.1:4444/v1/data?t=prov&l=BA`

2. **Terminale 2 — Avviare il server web Flask** (con l'ambiente virtuale attivo):
   ```bash
   flask run
   ```
   *(Nota: verificare i **Limiti noti** in fondo al documento qualora il file entry-point Flask non sia ancora stato unito nel branch corrente; una volta avviato, aprire `http://127.0.0.1:5000` nel browser).*

### Utenti di prova (inventati)

Credenziali di prova fittizie per testare i diversi ruoli dell'applicazione:

| Username | Password | Ruolo | Descrizione utilizzo |
| :--- | :--- | :--- | :--- |
| `admin` | `AdminDemo!2026` | `admin` | Accesso al caricamento CSV prezzi e moderazione di tutte le segnalazioni |
| `mario.rossi` | `UtenteDemo!2026` | `user` | Invio, modifica e cancellazione delle proprie segnalazioni |
| `giulia.verdi` | `UtenteDemo!2026` | `user` | Secondo account utente per verificare l'isolamento dei permessi sulle segnalazioni altrui |

### Come lanciare i test
Nel repository attuale non è ancora presente una suite di test unitari automatizzati (`pytest` / `unittest`), ma gli script backend integrano controlli di verifica strutturale e simulazione eseguibili da terminale:

```bash
# Verifica di integrità dello schema, chiavi esterne, indici e PRAGMA quick_check sul DB
python server/create-db.py -v

# Simulazione completa dell'importazione CSV (dry-run) senza sovrascrivere il database
python server/import-data.py --dry-run -v
```

---

## 7. Sviluppo con i coding agent



### Agent e modelli utilizzati
- **Google Antigravity** (modello *Gemini*) — analisi del progetto e redazione della documentazione.
- **OpenCode** (modello *BigPickle* e *Deepseek*) - analisi del progetto, scrittura e revisione di codice
- **GitHub Copilot** - analisi del progetto, scrittura e revisione di codice

### Approccio utilizzato
Il lavoro è stato suddiviso in componenti disaccoppiati con contratti d'interfaccia concordati in anticipo (formato JSON dell'endpoint `GET /v1/data`, evento DOM `stationsUpdated` tra logica UI e mappa Leaflet, variabili di sessione nei template Jinja2).
- **[DA COMPILARE: specificare la modalità operativa adottata con gli agent — es. *Plan Mode* per progettare schema DB e contratti API prima dell'implementazione, iterazioni guidate step-by-step o *Full Auto*]**.

### `AGENTS.md`
Nel repository **non è presente** un file `AGENTS.md`.
*(Se uno o più membri hanno utilizzato un file di istruzioni locale non tracciato da Git, descriverne qui brevemente il contenuto).*

### Skill utilizzate
Nel repository non sono presenti skill custom committate (nessuna directory `.agents/skills/` o analoga).
- **[DA COMPILARE: indicare eventuali skill usate nei rispettivi coding agent e la loro provenienza — es. skill built-in dell'IDE/agent, marketplace o nessuna skill specifica]**.

---

## 8. Lavoro di gruppo

### Suddivisione dei compiti
A partire dalle proposte individuali raccolte nella cartella [`idee/`](idee/) ([`serena.md`](idee/serena.md), [`matteo.md`](idee/matteo.md), [`giovanni.md`](idee/giovanni.md)), il gruppo ha scelto il tema del monitoraggio dei prezzi carburanti MIMIT suddividendo lo sviluppo dei moduli:


| Membro | Attività / Moduli sviluppati | Branch principali | Pull Request principali |
| :--- | :--- | :--- | :--- |
| **Matteo Moro** (`MMoro-Uni`) | * Backend e API * |
| **Serena Paparella** (`serenauniba`) | * Modulo mappa interattiva Leaflet (`static/js/map.js`)|
| **Giovanni Perrucci** (`giuanno`) | * Frontend e integrazione mappa (`templates/base.html`, `templates/index.html`, `templates/login.html` , `static/css/style.css`, `static/js/ui.js`) |

---

## 9. Limiti noti

Di seguito sono elencate le funzionalità non ancora completate o rimaste fuori dal perimetro dell'MVP attuale:

1. **Integrazione del server Flask nel branch corrente:** i template HTML ([`templates/`](templates/)) e il modulo JavaScript ([`static/js/ui.js`](static/js/ui.js)) sono completi e predisposti per dialogare con le route Flask `/login`, `/logout`, `/api/reports` (lettura, creazione, modifica, cancellazione segnalazioni) e `/api/upload-csv` (caricamento CSV lato Admin), ma nella cartella corrente non è ancora presente il file Python dell'applicazione Flask che espone tali endpoint e persiste utenti e segnalazioni.
2. **Mancanza dello storico prezzi e della schedulazione automatica:** lo schema attuale della tabella `prezzo` conserva esclusivamente l'ultima rilevazione per ciascuna tripla `(id_impianto, desc_carburante, is_self)`; non è quindi ancora disponibile il grafico dell'andamento temporale dei prezzi ipotizzato in fase di proposta, e l'aggiornamento dei dati (`mimit-dl.py` + `import-data.py`) va lanciato manualmente o tramite uno scheduler di sistema esterno (`cron` / Utilità di pianificazione).
3. **Gestione dei distributori preferiti esclusa dall'MVP:** la possibilità per gli utenti registrati di salvare una lista personale di impianti preferiti è rimasta fuori dall'MVP.
4. **Identificativo impianto lato client per le segnalazioni:** `server/api.py` omette il campo `id` interno nella serializzazione finale di `/v1/data`; di conseguenza [`ui.js`](static/js/ui.js) costruisce un identificativo testuale deterministico di fallback (`nome|indirizzo|comune|provincia`) per collegare le segnalazioni ai distributori.
5. **Policy CORS e scalabilità del database:** `server/api.py` invia l'header `Access-Control-Allow-Origin: *` per consentire le richieste cross-port in locale tra la pagina Flask e la porta `4444`, configurazione adatta allo sviluppo/MVP ma da restringere in produzione; analogamente, SQLite è pensato per un utilizzo locale o a bassa concorrenza.
6. **Assenza di una suite di test automatizzati:** pur essendo presenti rigorosi controlli di validazione dell'input, sanitizzazione dell'output e modalità `--dry-run`, manca ancora una suite di test automatici unitari e di integrazione (`pytest`).
