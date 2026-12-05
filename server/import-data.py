"""Import MIMIT fuel station metadata and price datasets into SQLite (carburanti.db).

This script reads the pipe-separated CSV files downloaded from MIMIT:
- anagrafica_impianti_attivi_latest.csv
- prezzo_alle_8_latest.csv

It backs up any existing database into a backup directory, builds the new database
in a staging file enforcing all constraints, and atomically overwrites the target database.
"""

from __future__ import annotations

import argparse
import csv
import logging
import os
import re
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

LOGGER = logging.getLogger("import-data")

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = BASE_DIR / "database" / "carburanti.db"
DEFAULT_BACKUP_DIR = BASE_DIR / "database" / "backups"
DEFAULT_DOWNLOADS_DIR = BASE_DIR / "downloads" / "carburanti"
DEFAULT_ANAGRAFICA_PATH = DEFAULT_DOWNLOADS_DIR / "anagrafica_impianti_attivi_latest.csv"
DEFAULT_PREZZO_PATH = DEFAULT_DOWNLOADS_DIR / "prezzo_alle_8_latest.csv"

DEFAULT_SCHEMA_PATH = BASE_DIR / "schema.sql"

UPSERT_IMPIANTO_SQL = """\
INSERT INTO impianto (
    id_impianto, gestore, bandiera, tipo_impianto, nome_impianto,
    indirizzo, comune, provincia, latitudine, longitudine
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(id_impianto) DO UPDATE SET
    gestore = excluded.gestore,
    bandiera = excluded.bandiera,
    tipo_impianto = excluded.tipo_impianto,
    nome_impianto = excluded.nome_impianto,
    indirizzo = excluded.indirizzo,
    comune = excluded.comune,
    provincia = excluded.provincia,
    latitudine = excluded.latitudine,
    longitudine = excluded.longitudine;
"""

UPSERT_PREZZO_SQL = """\
INSERT INTO prezzo (
    id_impianto, desc_carburante, is_self, prezzo, dt_comu
) VALUES (?, ?, ?, ?, ?)
ON CONFLICT(id_impianto, desc_carburante, is_self) DO UPDATE SET
    prezzo = excluded.prezzo,
    dt_comu = excluded.dt_comu
WHERE excluded.dt_comu >= prezzo.dt_comu;
"""

EXTRACTION_RE = re.compile(r"Estrazione del\s+(\d{4}-\d{2}-\d{2})", re.IGNORECASE)


class ImportDataError(Exception):
    """An error that aborts the run.

    Attributes:
        hint: optional line explaining how to recover from the error.
    """

    def __init__(self, message: str, hint: str | None = None) -> None:
        super().__init__(message)
        self.hint = hint

    @classmethod
    def from_sqlite(cls, err: sqlite3.Error) -> ImportDataError:
        """Build an error from an SQLite error, keeping its symbolic name."""
        name = getattr(err, "sqlite_errorname", type(err).__name__)
        return cls(f"SQLite error ({name}): {err}")


def load_schema(schema_path: Path = DEFAULT_SCHEMA_PATH) -> str:
    """Read and validate the SQL schema from an external .sql file."""
    try:
        content = schema_path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise ImportDataError(f"Cannot read schema file at {schema_path}: {exc}") from exc

    if not content:
        raise ImportDataError(f"Schema file at {schema_path} is empty.")

    LOGGER.debug("Read %d characters of schema from %s", len(content), schema_path)
    return content


def backup_database(db_path: Path, backup_dir: Path) -> Path | None:
    """Create a consistent online backup of the SQLite database if it exists."""
    if not db_path.is_file() or db_path.stat().st_size == 0:
        LOGGER.info("No existing database to backup at %s", db_path)
        return None

    try:
        backup_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ImportDataError(f"Cannot create backup directory {backup_dir}: {exc}") from exc

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = backup_dir / f"carburanti_backup_{timestamp}.db"
    LOGGER.info("Backing up current database to %s ...", backup_path)

    try:
        with closing(sqlite3.connect(db_path)) as src_conn, closing(sqlite3.connect(backup_path)) as dst_conn:
            src_conn.backup(dst_conn)
        LOGGER.info("Backup successfully created at %s", backup_path)
        return backup_path
    except sqlite3.Error as err:
        LOGGER.error("Backup failed: %s", err)
        raise ImportDataError.from_sqlite(err) from err


def create_staging_path(db_path: Path) -> Path:
    """Create a unique SQLite staging file in the target database directory."""
    try:
        fd, staging_name = tempfile.mkstemp(
            prefix = f".{db_path.name}",
            suffix = ".tmp",
            dir = db_path.parent,
        )
        os.close(fd)
    except OSError as exc:
        raise ImportDataError(f"Cannot create staging database in {db_path.parent}: {exc}") from exc

    return Path(staging_name)


def remove_staging_file(staging_db: Path) -> None:
    """Remove one specific staging file, preserving other concurrent imports."""
    if staging_db.exists():
        try:
            staging_db.unlink()
        except OSError as exc:
            LOGGER.debug("Could not remove staging file %s: %s", staging_db, exc)


# according to Gemini, this approach changes the time for date parsing from around 2 seconds using datetime to around 0.3 seconds
def parse_timestamp(dt_str: str) -> str | None:
    """Convert DD/MM/YYYY HH:MM:SS to ISO-8601 YYYY-MM-DD HH:MM:SS."""
    dt_str = dt_str.strip()
    if len(dt_str) == 19 and dt_str[2] == "/" and dt_str[5] == "/" and dt_str[10] == " ":
        d, m, y = dt_str[0:2], dt_str[3:5], dt_str[6:10]
        time_part = dt_str[11:19]
        if d.isdigit() and m.isdigit() and y.isdigit():
            return f"{y}-{m}-{d} {time_part}"
    try:
        dt = datetime.strptime(dt_str, "%d/%m/%Y %H:%M:%S")
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def parse_coordinates(lat_str: str, lon_str: str) -> tuple[float | None, float | None]:
    """Parse coordinates ensuring the (lat is None) == (lon is None) constraint."""
    lat_str = lat_str.strip()
    lon_str = lon_str.strip()
    if not lat_str or not lon_str:
        return None, None
    try:
        lat = float(lat_str)
        lon = float(lon_str)
    except ValueError:
        return None, None

    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None, None

    return lat, lon


def parse_price(price_str: str) -> float | None:
    """Parse a positive price with at most three decimal places."""
    try:
        price = Decimal(price_str.strip())
    except (InvalidOperation, ValueError):
        return None

    if not price.is_finite():
        return None
    if price <= 0 or price > Decimal("999.999"):
        return None
    if price != price.quantize(Decimal("0.001")):
        return None

    return float(price)


def _flush_batch(cursor: sqlite3.Cursor, sql: str, batch: list[tuple]) -> tuple[int, int]:
    """Execute batch insert, falling back to row-by-row on error to isolate bad rows.

    Returns:
        (inserted_count, failed_count)
    """
    if not batch:
        return 0, 0
    try:
        cursor.executemany(sql, batch)
        return len(batch), 0
    except sqlite3.Error as exc:
        LOGGER.warning("Batch insert failed (%s); isolating individual rows...", exc)
        inserted_count = 0
        failed_count = 0
        for row in batch:
            try:
                cursor.execute(sql, row)
                inserted_count += 1
            except sqlite3.Error as row_err:
                LOGGER.error("Failed to insert record %s: %s", row[0] if row else row, row_err)
                failed_count += 1
        return inserted_count, failed_count


def import_anagrafica(conn: sqlite3.Connection, csv_path: Path, batch_size: int) -> tuple[int, int, int]:
    """Parse and insert stations into the 'impianto' table.

    Returns:
        (total_read, inserted_count, skipped_count)
    """
    LOGGER.info("Importing stations from %s ...", csv_path)
    if not csv_path.is_file():
        raise FileNotFoundError(f"Anagrafica file not found: {csv_path}")

    total_read = 0
    inserted = 0
    skipped = 0

    try:
        with open(csv_path, mode="r", encoding="utf-8-sig", newline="") as f:
            # Line 1: preamble
            preamble = f.readline()
            match = EXTRACTION_RE.search(preamble)
            if match:
                LOGGER.info("Anagrafica dataset extraction date: %s", match.group(1))

            reader = csv.reader(f, delimiter="|", quoting=csv.QUOTE_NONE, strict=True)
            try:
                raw_headers = next(reader)
            except StopIteration:
                LOGGER.error("Empty anagrafica file.")
                raise RuntimeError(f"Anagrafica file {csv_path} is empty.")

            header_map = {name.strip().lower(): idx for idx, name in enumerate(raw_headers)}
            required_cols = ["idimpianto", "gestore", "bandiera", "tipo impianto", "comune", "provincia"]
            for col in required_cols:
                if col not in header_map:
                    raise ValueError(f"Missing required header '{col}' in anagrafica CSV")

            idx_id = header_map["idimpianto"]
            idx_gestore = header_map["gestore"]
            idx_bandiera = header_map["bandiera"]
            idx_tipo = header_map["tipo impianto"]
            idx_nome = header_map.get("nome impianto")
            idx_addr = header_map.get("indirizzo")
            idx_comune = header_map["comune"]
            idx_prov = header_map["provincia"]
            idx_lat = header_map.get("latitudine")
            idx_lon = header_map.get("longitudine")

            batch: list[tuple] = []
            cursor = conn.cursor()

            for line_num, row in enumerate(reader, start=3):
                total_read += 1
                if len(row) <= max(idx_id, idx_gestore, idx_bandiera, idx_tipo, idx_comune, idx_prov):
                    LOGGER.debug("Line %d: malformed row with insufficient columns", line_num)
                    skipped += 1
                    continue

                try:
                    id_impianto = int(row[idx_id].strip())
                except ValueError:
                    LOGGER.debug("Line %d: invalid id_impianto '%s'", line_num, row[idx_id])
                    skipped += 1
                    continue

                gestore = row[idx_gestore].strip() or "SCONOSCIUTO"
                bandiera = row[idx_bandiera].strip() or "NON SPECIFICATA"
                tipo_impianto = row[idx_tipo].strip() or "SCONOSCIUTO"
                nome_impianto = row[idx_nome].strip() if (idx_nome is not None and idx_nome < len(row)) else ""
                nome_val = nome_impianto if nome_impianto else None

                indirizzo = row[idx_addr].strip() if (idx_addr is not None and idx_addr < len(row)) else ""
                indirizzo_val = indirizzo if indirizzo else None

                comune = row[idx_comune].strip() or "SCONOSCIUTO"
                provincia = row[idx_prov].strip().upper()[:2] or "ND"

                lat_raw = row[idx_lat] if (idx_lat is not None and idx_lat < len(row)) else ""
                lon_raw = row[idx_lon] if (idx_lon is not None and idx_lon < len(row)) else ""
                lat_val, lon_val = parse_coordinates(lat_raw, lon_raw)

                # Constraint: chk_location_required (indirizzo IS NOT NULL OR latitudine IS NOT NULL)
                if indirizzo_val is None and lat_val is None:
                    LOGGER.debug("Line %d: station %d has no address and no coordinates, skipping", line_num, id_impianto)
                    skipped += 1
                    continue

                batch.append((
                    id_impianto, gestore, bandiera, tipo_impianto, nome_val,
                    indirizzo_val, comune, provincia, lat_val, lon_val
                ))

                if len(batch) >= batch_size:
                    ins_count, fails_count = _flush_batch(cursor, UPSERT_IMPIANTO_SQL, batch)
                    inserted += ins_count
                    skipped += fails_count
                    batch.clear()

            if batch:
                ins_count, fails_count = _flush_batch(cursor, UPSERT_IMPIANTO_SQL, batch)
                inserted += ins_count
                skipped += fails_count
                batch.clear()

    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        LOGGER.error("Cannot read anagrafica file %s: %s", csv_path, exc)
        raise

    if inserted == 0:
        raise RuntimeError(
            f"No valid stations could be imported from {csv_path} (read: {total_read}). "
            "Aborting to prevent database corruption."
        )

    conn.commit()
    LOGGER.info("Anagrafica import complete: %d read, %d inserted/updated, %d skipped.", total_read, inserted, skipped)
    return total_read, inserted, skipped


def import_prezzo(conn: sqlite3.Connection, csv_path: Path, batch_size: int) -> tuple[int, int, int]:
    """Parse and insert fuel prices into the 'prezzo' table.

    Returns:
        (total_read, inserted_count, skipped_count)
    """
    LOGGER.info("Importing prices from %s ...", csv_path)
    if not csv_path.is_file():
        raise FileNotFoundError(f"Prezzo file not found: {csv_path}")

    # Load existing station IDs to enforce foreign key integrity
    cursor = conn.cursor()
    cursor.execute("SELECT id_impianto FROM impianto;")
    valid_station_ids = {row[0] for row in cursor.fetchall()}
    LOGGER.info("Known valid stations in DB: %d", len(valid_station_ids))

    total_read = 0
    inserted = 0
    skipped = 0

    try:
        with open(csv_path, mode="r", encoding="utf-8-sig", newline="") as f:
            preamble = f.readline()
            match = EXTRACTION_RE.search(preamble)
            if match:
                LOGGER.info("Prezzo dataset extraction date: %s", match.group(1))

            reader = csv.reader(f, delimiter="|", quoting=csv.QUOTE_NONE, strict=True)
            try:
                raw_headers = next(reader)
            except StopIteration:
                LOGGER.error("Empty prezzo file.")
                raise RuntimeError(f"Prezzo file {csv_path} is empty.")

            header_map = {name.strip().lower(): idx for idx, name in enumerate(raw_headers)}
            required_cols = ["idimpianto", "desccarburante", "prezzo", "isself", "dtcomu"]
            for col in required_cols:
                if col not in header_map:
                    raise ValueError(f"Missing required header '{col}' in prezzo CSV")

            idx_id = header_map["idimpianto"]
            idx_desc = header_map["desccarburante"]
            idx_prezzo = header_map["prezzo"]
            idx_self = header_map["isself"]
            idx_dt = header_map["dtcomu"]

            batch: list[tuple] = []

            for line_num, row in enumerate(reader, start=3):
                total_read += 1
                if len(row) <= max(idx_id, idx_desc, idx_prezzo, idx_self, idx_dt):
                    skipped += 1
                    continue

                try:
                    id_impianto = int(row[idx_id].strip())
                except ValueError:
                    skipped += 1
                    continue

                # Foreign key check in memory: prevent transaction failure
                if id_impianto not in valid_station_ids:
                    LOGGER.debug("Line %d: station %d not found in impianto, skipping orphan price", line_num, id_impianto)
                    skipped += 1
                    continue

                desc_carburante = row[idx_desc].strip()
                if not desc_carburante:
                    skipped += 1
                    continue

                is_self = 1 if row[idx_self].strip() == "1" else 0

                prezzo = parse_price(row[idx_prezzo])
                if prezzo is None:
                    LOGGER.debug("Line %d: invalid price '%s'", line_num, row[idx_prezzo])
                    skipped += 1
                    continue

                dt_comu = parse_timestamp(row[idx_dt])
                if not dt_comu:
                    LOGGER.debug("Line %d: unparseable dtComu '%s'", line_num, row[idx_dt])
                    skipped += 1
                    continue

                batch.append((id_impianto, desc_carburante, is_self, prezzo, dt_comu))

                if len(batch) >= batch_size:
                    ins_count, fails_count = _flush_batch(cursor, UPSERT_PREZZO_SQL, batch)
                    inserted += ins_count
                    skipped += fails_count
                    batch.clear()

            if batch:
                ins_count, fails_count = _flush_batch(cursor, UPSERT_PREZZO_SQL, batch)
                inserted += ins_count
                skipped += fails_count
                batch.clear()

    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        LOGGER.error("Cannot read prezzo file %s: %s", csv_path, exc)
        raise

    if inserted == 0:
        raise RuntimeError(
            f"No valid prices could be imported from {csv_path} (read: {total_read}). "
            "Aborting to prevent database corruption."
        )

    conn.commit()
    LOGGER.info("Prezzo import complete: %d read, %d inserted/updated, %d skipped.", total_read, inserted, skipped)
    return total_read, inserted, skipped


def verify_database(conn: sqlite3.Connection) -> None:
    """Run integrity and sanity checks on the populated database."""
    LOGGER.info("Running database integrity checks...")
    cursor = conn.cursor()

    # 1. Foreign keys
    fk_errors = cursor.execute("PRAGMA foreign_key_check;").fetchall()
    if fk_errors:
        LOGGER.error("Foreign key integrity check FAILED: %d violations found: %s", len(fk_errors), fk_errors[:5])
        raise RuntimeError("Database failed foreign_key_check")

    # 2. Check coordinate pair constraint: (lat is NULL) == (lon is NULL)
    coord_errors = cursor.execute(
        "SELECT count(*) FROM impianto WHERE (latitudine IS NULL) != (longitudine IS NULL);"
    ).fetchone()[0]
    if coord_errors > 0:
        LOGGER.error("Coordinate pair check FAILED: %d rows violate chk_coordinate_pair", coord_errors)
        raise RuntimeError("Database failed coordinate pair constraint check")

    # 3. Check location requirement constraint: indirizzo IS NOT NULL OR latitudine IS NOT NULL
    loc_errors = cursor.execute(
        "SELECT count(*) FROM impianto WHERE indirizzo IS NULL AND latitudine IS NULL;"
    ).fetchone()[0]
    if loc_errors > 0:
        LOGGER.error("Location requirement check FAILED: %d rows have neither address nor coords", loc_errors)
        raise RuntimeError("Database failed location requirement constraint check")

    # 4. SQLite structural and physical integrity
    quick_check = cursor.execute("PRAGMA quick_check;").fetchall()
    LOGGER.debug("quick_check result: %s", quick_check)
    if quick_check != [("ok",)]:
        details = "; ".join(str(row[0]) for row in quick_check) or "no result"
        LOGGER.error("SQLite quick_check FAILED: %s", details)
        raise RuntimeError(f"Database failed PRAGMA quick_check: {details}")

    # 5. Count rows
    station_count = cursor.execute("SELECT count(*) FROM impianto;").fetchone()[0]
    price_count = cursor.execute("SELECT count(*) FROM prezzo;").fetchone()[0]
    LOGGER.info("Integrity check PASSED. Current contents: %d stations, %d prices.", station_count, price_count)


def execute_import(
    db_path: Path,
    backup_dir: Path,
    anagrafica_path: Path,
    prezzo_path: Path,
    schema_path: Path = DEFAULT_SCHEMA_PATH,
    batch_size: int = 5000,
    perform_backup: bool = True,
    dry_run: bool = False,
) -> None:
    """Execute the full backup, staging, ingestion, verification, and atomic overwrite workflow."""
    db_path = db_path.resolve()
    backup_dir = backup_dir.resolve()
    anagrafica_path = anagrafica_path.resolve()
    prezzo_path = prezzo_path.resolve()
    schema_path = schema_path.resolve()

    schema_sql = load_schema(schema_path)

    try:
        db_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ImportDataError(f"Cannot prepare output directory {db_path.parent}: {exc}") from exc

    if dry_run:
        LOGGER.info("=== DRY RUN MODE: No modifications will be made to the target database ===")
    else:
        # Step 1: Backup existing database if requested
        if perform_backup:
            backup_database(db_path, backup_dir)

    # Step 2: Initialize a unique staging file
    # Both normal imports and dry runs use a staging database.
    staging_db = create_staging_path(db_path)

    LOGGER.info("Initializing staging database at %s ...", staging_db)
    try:
        staging_conn = sqlite3.connect(staging_db)
    except sqlite3.Error as exc:
        remove_staging_file(staging_db)
        raise ImportDataError.from_sqlite(exc) from exc
    success = False

    try:
        staging_conn.execute("PRAGMA foreign_keys = ON;")
        staging_conn.execute("PRAGMA synchronous = OFF;")
        staging_conn.execute("PRAGMA journal_mode = MEMORY;")
        staging_conn.execute("PRAGMA temp_store = MEMORY;")
        staging_conn.execute("PRAGMA cache_size = -64000;")

        staging_conn.executescript(schema_sql)
        staging_conn.commit()

        # Step 3: Ingest anagrafica
        stations_read, stations_ins, stations_skip = import_anagrafica(staging_conn, anagrafica_path, batch_size)

        # Step 4: Ingest prezzo
        prices_read, prices_ins, prices_skip = import_prezzo(staging_conn, prezzo_path, batch_size)

        # Step 5: Verification
        verify_database(staging_conn)

        success = True

        print("\n" + "=" * 60)
        print(" IMPORT SUMMARY")
        print("=" * 60)
        print(f" Stations (impianto): {stations_ins:,} imported/updated, {stations_skip:,} skipped (total read: {stations_read:,})")
        print(f" Prices (prezzo):     {prices_ins:,} imported/updated, {prices_skip:,} skipped (total read: {prices_read:,})")
        print("=" * 60 + "\n")

    except (OSError, UnicodeDecodeError, ValueError, RuntimeError) as exc:
        raise ImportDataError(f"{type(exc).__name__}: {exc}. Target database was NOT modified.") from exc
    finally:
        staging_conn.close()
        if (not success or dry_run) and staging_db.exists():
            remove_staging_file(staging_db)

    if dry_run:
        LOGGER.info("Dry run finished successfully. Target database unchanged.")
        return

    LOGGER.info("Atomically replacing target database %s with fresh data...", db_path)
    # os.replace handles atomic overwrite on both Windows and POSIX
    try:
        os.replace(staging_db, db_path)
    except OSError as exc:
        remove_staging_file(staging_db)
        raise ImportDataError(f"Cannot replace target database {db_path}: {exc}") from exc
    LOGGER.info("Database successfully updated.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--db-path", type=Path, default=DEFAULT_DB_PATH,
        help=f"path to target SQLite database (default: {DEFAULT_DB_PATH})",
    )
    parser.add_argument(
        "--backup-dir", type=Path, default=DEFAULT_BACKUP_DIR,
        help=f"directory for database backups (default: {DEFAULT_BACKUP_DIR})",
    )
    parser.add_argument(
        "--no-backup", action="store_true",
        help="disable backup of existing database before update",
    )
    parser.add_argument(
        "--anagrafica", type=Path, default=DEFAULT_ANAGRAFICA_PATH,
        help=f"path to anagrafica CSV (default: {DEFAULT_ANAGRAFICA_PATH})",
    )
    parser.add_argument(
        "--prezzo", type=Path, default=DEFAULT_PREZZO_PATH,
        help=f"path to prezzo CSV (default: {DEFAULT_PREZZO_PATH})",
    )
    parser.add_argument(
        "--schema", type=Path, default=DEFAULT_SCHEMA_PATH,
        help=f"path to schema SQL file (default: {DEFAULT_SCHEMA_PATH})",
    )
    parser.add_argument(
        "--batch-size", type=int, default=5000,
        help="batch size for SQL inserts (default: 5000)",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="validate and simulate import without overwriting target database",
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true",
        help="enable debug logging",
    )
    parser.add_argument(
        "-q", "--quiet", action="store_true",
        help="show warnings and errors only",
    )

    args = parser.parse_args()

    level = logging.WARNING if args.quiet else logging.DEBUG if args.verbose else logging.INFO

    logging.basicConfig(level=level, format="%(levelname)s: %(message)s")

    try:
        execute_import(
            db_path=args.db_path,
            backup_dir=args.backup_dir,
            anagrafica_path=args.anagrafica,
            prezzo_path=args.prezzo,
            schema_path=args.schema,
            batch_size=args.batch_size,
            perform_backup=not args.no_backup,
            dry_run=args.dry_run,
        )
    except ImportDataError as exc:
        LOGGER.error("%s", exc)
        if exc.hint:
            LOGGER.error("%s", exc.hint)
        sys.exit(1)


if __name__ == "__main__":
    main()
