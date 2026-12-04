## Tema
Trasporti — Web app per monitorare e confrontare i prezzi dei carburanti nei distributori della propria zona, con possibilità di lasciare segnalazioni sullo stato degli impianti.

## Dati o API
Dataset ufficiali del MIMIT (Prezzi Carburanti e Impianti) in formato CSV, importabili direttamente nel database relazionale dell'applicazione.

## Tre funzionalità minime
1. **Importazione e ricerca prezzi:** caricamento del dataset MIMIT (lato Admin) e ricerca dei distributori più economici filtrati per comune, provincia e tipo di carburante (benzina, diesel, GPL, metano).
2. **Gestione preferiti e segnalazioni (CRUD + testo libero):** gli utenti autenticati possono salvare i propri distributori preferiti e scrivere brevi recensioni o segnalazioni testuali (es. "self-service guasto", "prezzo non aggiornato").
3. **Autenticazione con due ruoli:** ruolo *Utente* (cerca impianti, gestisce preferiti e proprie segnalazioni) e ruolo *Admin* (carica/aggiorna i file CSV dei prezzi e modera o elimina le segnalazioni).

## Perché mi piace
È un'app concreta e utile nella vita di tutti i giorni. Inoltre, combinando l'upload di file CSV, un database relazionale, il login a due ruoli e i form con testo libero, permette di coprire quasi tutte le funzionalità suggerite e offre ottimo materiale su cui testare l'analisi statica (sicurezza dell'upload, sanitizzazione degli input, query al DB).