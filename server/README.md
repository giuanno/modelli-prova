# MMQS-QD Carburanti

These scripts download MIMIT fuel-station data, import it into SQLite and serve it though a small HTTP API.   
The service requires [SQLite](https://www.sqlite.org) and Python 3.11 (or later) to work properly.

## Download datasets (`mimit-dl`)

`mimit-dl` downloads the two CSV datasets published on the
[MIMIT "Carburanti - prezzi praticati e anagrafica degli impianti"](https://www.mimit.gov.it/it/open-data/elenco-dataset/carburanti-prezzi-praticati-e-anagrafica-degli-impianti)
page using only the Python standard library.

### Usage

From the repository root: 

```bash
python server/mimit-dl.py
```

Options:

```
--output-dir PATH     where to save the files (default: server/downloads/carburanti)
--force               forces overwrite of already present dated files
--timeout SECONDS     per-request timeout (default: 30)
--retries N           maximum retries per request (default: 3)
-v, --verbose         enables debug logging
-q, --quiet           errors only
```

### Output

For each dataset the script writes:

- `<name>_<extraction-date>.csv` -- archival copy, e.g. `prezzo_alle_8_2026-11-23.csv`
- `<name>_latest.csv` -- current data, overwritten on every new extraction
- `.<name>.meta.json` -- hidden metadata used for conditional requests (ETag/ Last-Modified)  

The extraction date is read from the first line of the CSV (`Estrazione del YYYY-MM-DD`).   
If it is missing or invalid, the response's `Last-Modified` header is used.   
If that is unavailable or inalid, the current UTC date is used.   
The metadata sidecar stores the extraction date and HTTP validators for conditional requests.

If a dated file already exists and matches the fresh download, the download is skipped unless `--force` is given.  
A corrupt or truncated dated file is replaced when a fresh CSV is downloaded.   
If the server returns `304 Not Modified`, the cached dated and latest file are checked and synchronized, and the metadata is refreshed.   
If the cache is missing after a `304`, the script retries without conditional headers; other cache-validation failures are reported rather than automatically redownloaded.   

The downloader checks the response's CSV preamble and required headers, and checks the downloaded size against `Content-Length` when provided.

### Notes on the source data

- The files are saved as published. They are pipe (`|`) separated despite being CSV files.
- The first line of the CSV files is an extraction-date preamble. The header is located on the second line.
- Data is sourced from the Ministero delle Imprese e del Made in Italy under the [IODL 2.0](http://www.dati.gov.it/iodl/2.0/) license.

## Create the database (`create-db`)

`create-db` creates an SQLite database able to contain the downloaded CSV datasets.

### Usage

from the repository root:  

```bash
python server/create-db.py
```

Options:

```
--db-path PATH     path to the database file (default: server/database/carburanti.db)
--schema PATH      path to the schema file (default: server/schema.sql)
-v, --verbose      enables debug logging
```

`~` in `--db-path` is expanded. Missing parent directories are created automatically.  
`--schema` is only read when the database is created: it is ignored when an existing database is verified, and a warning is logged if it is passed explicitly.

### Output

The script creates a `carburanti.db` file at the given path.  
If a non-empty `carburanti.db` database is already present, only a verification is run and the existing database remains untouched; if verification fails, the path to delete is reported.   
An empty file is treated as a missing database and initialized.  
If creation or verification of a new database fails, the file just created is removed.

Verification checks the expected tables, indexes, columns, primary keys and foreign keys, and runs SQLite's `quick_check` on the database. The database is opened read-only during verification.

`carburanti.db` contains two tables:
- `impianto` dedicated to data about fuel stations
- `prezzo` dedicated to prices

`impianto` contains the following columns:
- `id_impianto (PRIMARY KEY)`
- `gestore (NOT NULL)`
- `bandiera (NOT NULL)`
- `tipo_impianto (NOT NULL)`
- `nome_impianto`
- `indirizzo`
- `comune (NOT NULL)`
- `provincia (NOT NULL)`
- `latitudine`
- `longitudine`

`nome_impianto`, `indirizzo`, `latitudine` and `longitudine` are sometimes empty in the data given by the MIMIT, so they are allowed to be NULL.  
The lack of a name doesn't necessarely impact how the service works, so no constraint is placed to avoid it.  
A constraint is placed between the values of `latitudine` and `longitudine` to ensure both either have a value or are NULL.
This is done to avoid possible mistakes in location due to a wrong sanity check on the data.  
Another constraint is placed between the `(latitudine, longitudine)` couple and `indirizzo` so that at least one of the two must have a value.   
With this constraint, every station will have at least one way of being located.  


`prezzo` has the following columns:
- `id_impianto (PRIMARY KEY, FOREIGN KEY -> impianto(id_impianto))`
- `desc_carburante (PRIMARY KEY)`
- `is_self (PRIMARY KEY)`
- `prezzo (NOT NULL)`
- `dt_comu (NOT NULL)`

`id_impianto`, `desc_carburante` and `is_self` make up the primary key of the table.  
The table stores one current price per station, fuel type and service mode.

### Notes on the database

- The current version of the database uses SQLite; it may not be appropriate for a large-scale service
- Indexes on `impianto.comune`, `impianto.provincia`, `prezzo.desc_carburante` and `prezzo.dt_comu` can speed up queries.


## Import data (`import-data`)

`import-data` takes the CSV files downloaded by `mimit-dl` and rebuilds the database using the schema from `create-db` 

### Usage

from the repository root:  

```bash
python server/import-data.py
```

Options:

```
--db-path       path to the target SQLite database (default: server/database/carburanti.db)
--backup-dir    directory for database backups (default: server/database/backups)
--no-backup     disable backup of the existing database before update
--anagrafica    path to the anagrafica CSV (default: server/downloads/carburanti/anagrafica_impianti_attivi_latest.csv)
--prezzo        path to the prezzo CSV (default: server/downloads/carburanti/prezzo_alle_8_latest.csv)
--schema        path to the schema of the target database (default: server/schema.sql)
--batch-size    batch size for SQL inserts (default: 5000)
--dry-run       validate and simulate import without overwriting target
-v, --verbose   enable debug logging
-q, --quiet     show warnings and errors only
```

### Output

The import is built in a temporary staging database and atomically replaces the target after all steps succeed.   
It does not append to the existing database.   

By default, a backup is made if the target is an existing non-empty database.   
The backup directory is created when needed.

## HTTP API (`api`)

`api` exposes the contents of `carburanti.db` through a small HTTP server.    
The server validates the database before starting, then answers requests using read-only connections.

###  Usage

from the repository root:

```bash
python server/api.py
```

Options:

```
--db-path PATH   path to the SQLite database (default: server/database/carburanti.db)
--host ADDRESS   address to bind to (default: 127.0.0.1)
--port PORT      TCP port to bind to (default: 4444)
-v, --verbose    enable debug logging
-q, --quiet      show warnings and errors only
```

The server binds to `127.0.0.1:4444` by default (`http://localhost:4444`) and exposes one endpoint:

```
GET /v1/data?t=<com|prov>&l=<location>
```

- `t=com` filters stations by `comune`; `t=prov` filters them by `provincia`.
- `l` is the location to search for. Matching is case-insensitive and leading/trailing or repeated spaces are collapsed; control characters are rejected.
- With `t=com`, `l` must be non-empty and at most 100 characters.
- With `t=prov`, `l` must be exactly two ASCII letters (for example `RM`).
- `t` and `l` must each appear exactly once; unknown query parameters are rejected.
- A location with no matching stations returns `200 OK` with an empty `distributori` array.
- Invalid or missing query parameters return `400 Bad Request` with a JSON error body.
- Response include `Access-Control-Allow-Origin: *`
- Only `GET` is supported. `HEAD`, `POST`, `PUT`, `PATCH`, `DELETE` and `OPTIONS` return `405 Method Not Allowed`; other methods are rejected with `501 Not Implemented`.
- For `GET` requests, unknown paths return `404 Not Found` and oversized request URIs return `414 URI Too Long`.
- Database or unexpected internal errors return `500 Internal Server Error` with a JSON error body.

Error responses generated by the API use the shape `{"error": "<message>"}`.

### Response format

```json
{
  "distributori": [
    {
      "id": 12345
      "nome": "PetroSud Gravina",
      "bandiera": "PetroSud",
      "indirizzo": "Via delle Murge, 125",
      "comune": "Gravina in Puglia",
      "provincia": "BA",
      "coordinate": {
        "latitudine": 40.819650,
        "longitudine": 16.421850
      },
      "prezzi": [
        { "tipo": "Benzina", "self": false, "prezzo": 1.849 },
        { "tipo": "Benzina", "self": true, "prezzo": 1.729 }
      ]
    }
  ]
}
```

`nome` uses `nome_impianto` and falls back to `gestore` (and then `bandiera`) when the station has no name.  
`indirizzo` is `null` when the database has no address.  
`coordinate` contains `null` values when the station has no coordinates.  
`prezzi` is a list because the same fuel can have both a self-service and a served price.

### Sanity checks

At startup the API checks that the database file exists and is not empty, that the expected tables and columns are present, and that SQLite's `quick_check` and `foreign_key_check` pass.  
On every request, database rows are validated before being serialized: text fields must be non-empty where required, coordinates must be either both absent or both finite and within valid ranges, and prices must be finite and positive. Invalid stations are omitted; invalid individual prices are logged and skipped while the rest of the station is returned.  
Query parameters are validated for value, length, encoding, duplicates and unknown keys. User input is passed to SQL through bound parameters, and the filtered column is selected from a fixed whitelist.
