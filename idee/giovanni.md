## \## Tema

## Ambiente — Piattaforma per visualizzare gli eventi sismici recenti in Italia e raccogliere segnalazioni della popolazione ("Hai sentito il terremoto?").

## 

## \## Dati o API

## API pubbliche dell'INGV (Istituto Nazionale di Geofisica e Vulcanologia) per recuperare in tempo reale lista, magnitudo, profondità e coordinate degli eventi sismici.

## 

## \## Tre funzionalità minime

## 1\. \*\*Integrazione API INGV e archivio locale:\*\* recupero degli ultimi terremoti tramite API esterna, con filtri per magnitudo minima e area geografica, e salvataggio degli eventi rilevanti nel database relazionale.

## 2\. \*\*Segnalazioni degli utenti (CRUD + testo libero):\*\* gli utenti registrati possono compilare un form con testo libero per descrivere cosa hanno percepito nella propria zona, modificare o cancellare le proprie segnalazioni.

## 3\. \*\*Sistema di ruoli e gestione:\*\* ruolo \*Utente\* (consulta la mappa/lista, invia e gestisce le proprie segnalazioni) e ruolo \*Moderatore/Admin\* (verifica e valida le segnalazioni, può rimuovere contenuti inappropriati e aggiungere note ufficiali agli eventi).

## 

## \## Perché mi piace

## Lavorare con un'API esterna reale rende l'app subito viva e dinamica senza dover gestire manualmente file enormi. È un progetto chiaro da sviluppare come MVP con il coding agent, ma abbastanza strutturato (chiamate HTTP esterne, autenticazione, database, input utente) da far emergere spunti interessanti quando lanceremo SonarQube e Fortify.

