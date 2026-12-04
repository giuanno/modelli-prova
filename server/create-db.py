"""Create the carburanti SQLite database"""

import argparse
import logging
import sqlite3
import sys
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path
from typing import NamedTuple

LOGGER = logging.getLogger("create-db")

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = BASE_DIR / "database" / "carburanti.db"
DEFAULT_SCHEMA_PATH = BASE_DIR / "schema.sql"

EXPECTED_INDEXES = (
    "idx_prezzo_carburante",
    "idx_prezzo_dt_comu",
    "idx_impianto_provincia",
    "idx_impianto_comune",
)

LOCATION_INDEXES = {
    "idx_impianto_comune": "comune",
    "idx_impianto_provincia": "provincia",
}


class TableSpec(NamedTuple):
    """Expected structure of a table.

    Column order is ignored; primary-key order matters.
    """

    columns: tuple[str, ...]
    primary_key: tuple[str, ...]
    # (local column, referenced table, referenced column)
    foreign_keys: tuple[tuple[str, str, str], ...] = ()


EXPECTED_TABLES = {
    "impianto": TableSpec(
        columns = (
            "id_impianto",
            "gestore",
            "bandiera",
            "tipo_impianto",
            "nome_impianto",
            "indirizzo",
            "comune",
            "provincia",
            "latitudine",
            "longitudine",
        ),
        primary_key = ("id_impianto",),
    ),
    "prezzo": TableSpec(
        columns = ("id_impianto", "desc_carburante", "is_self", "prezzo", "dt_comu"),
        primary_key = ("id_impianto", "desc_carburante", "is_self"),
        foreign_keys = (("id_impianto", "impianto", "id_impianto"),),
    ),
}


class CreateDBError(Exception):
    """An error that aborts the run.

    Attributes:
        hint: optional line explaining how to recover from the error.
    """

    def __init__(self, message: str, hint: str | None = None) -> None:
        super().__init__(message)
        self.hint = hint

    @classmethod
    def from_sqlite(cls, err: sqlite3.Error) -> "CreateDBError":
        """Build an error from an SQLite error, keeping its symbolic name."""
        name = getattr(err, "sqlite_errorname", type(err).__name__)
        return cls(f"SQLite error ({name}): {err}")


def _has_content(db_path: Path) -> bool:
    """Return True if db_path is a non-empty regular file."""
    return db_path.is_file() and db_path.stat().st_size > 0


def _remove_database_file(db_path: Path) -> None:
    """Remove a non-empty database file left behind by a failed run.

    Empty files are kept: they hold no data and are re-initialized on the next run.
    """
    if not _has_content(db_path):
        return
    try:
        db_path.unlink()
        LOGGER.info("Removed the incomplete database file %s", db_path)
    except OSError as exc:
        LOGGER.error("Cannot remove the database file %s: %s", db_path, exc)


def _objects(conn: sqlite3.Connection, kind: str) -> set[str]:
    """Return the names of the sqlite_master objects of the given kind."""
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = ?;", (kind,))
    return {row[0] for row in rows}


def _names(names: Iterable[str]) -> str:
    """Join names in a stable, readable order."""
    return ", ".join(sorted(names)) or "none"


def _table_info(conn: sqlite3.Connection, table: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return the column names and the ordered primary key columns of a table."""
    rows = conn.execute(f'PRAGMA table_info("{table}");').fetchall()
    columns = tuple(row[1] for row in rows)
    keyed = sorted((row[5], row[1]) for row in rows if row[5])
    return columns, tuple(name for _, name in keyed)


def _foreign_keys(conn: sqlite3.Connection, table: str) -> set[tuple[str, str, str]]:
    """Return the (local column, referenced table, referenced column) triples."""
    rows = conn.execute(f'PRAGMA foreign_key_list("{table}");')
    return {(row[3], row[2], row[4]) for row in rows}


def _location_index_matches(conn: sqlite3.Connection, index: str, column: str) -> bool:
    """Return whether a location index has the required column and collation."""
    indexed_columns = [
        (row[0], row[1].upper())
        for row in conn.execute(
            'SELECT name, coll FROM pragma_index_xinfo(?) WHERE "key" = 1',
            (index,),
        )
    ]
    return indexed_columns == [(column, "NOCASE")]


def _format_foreign_keys(keys: Iterable[tuple[str, str, str]]) -> str:
    """Format foreign key triples for log messages."""
    return ", ".join(
        f"{column} -> {table}({target})"
        for column, table, target in sorted(keys)
    )


def load_schema(schema_path: Path) -> str:
    """Read and validate the SQL schema from an external .sql file."""
    try:
        content = schema_path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise CreateDBError(f"Cannot read schema file at {schema_path}: {exc}") from exc

    if not content:
        raise CreateDBError(f"Schema file at {schema_path} is empty")

    LOGGER.debug("Read %d characters of schema from %s", len(content), schema_path)
    return content


def create_database(db_path: Path, schema_path: Path) -> None:
    """Create the database file and apply the schema."""
    try:
        db_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise CreateDBError(f"Cannot prepare output directory {db_path.parent}: {exc}") from exc

    LOGGER.debug("Output directory ready: %s", db_path.parent)
    schema_sql = load_schema(schema_path)

    LOGGER.info("Creating database at %s", db_path)
    try:
        with closing(sqlite3.connect(db_path)) as conn:
            conn.executescript(schema_sql)
    except sqlite3.Error as exc:
        raise CreateDBError.from_sqlite(exc) from exc

    LOGGER.info("Schema applied successfully")


def _verify_table(conn: sqlite3.Connection, table: str, spec: TableSpec) -> None:
    """Check the columns, primary key and foreign keys of one table."""
    columns, primary_key = _table_info(conn, table)
    LOGGER.debug("Table %s columns: %s", table, list(columns))
    LOGGER.debug("Table %s primary key: %s", table, list(primary_key))

    missing_columns = set(spec.columns) - set(columns)
    if missing_columns:
        raise CreateDBError(f"Table {table} is missing columns: {_names(missing_columns)}")
    unexpected_columns = set(columns) - set(spec.columns)
    if unexpected_columns:
        raise CreateDBError(f"Table {table} has unexpected columns: {_names(unexpected_columns)}")

    if primary_key != spec.primary_key:
        raise CreateDBError(
            f"Table {table} has primary key ({', '.join(primary_key) or 'none'}), "
            f"expected ({', '.join(spec.primary_key)})"
        )

    foreign_keys = _foreign_keys(conn, table)
    LOGGER.debug("Table %s foreign keys: %s", table, sorted(foreign_keys))
    missing_keys = set(spec.foreign_keys) - foreign_keys
    if missing_keys:
        raise CreateDBError(
            f"Table {table} is missing foreign keys: {_format_foreign_keys(missing_keys)}"
        )
    unexpected_keys = foreign_keys - set(spec.foreign_keys)
    if unexpected_keys:
        raise CreateDBError(
            f"Table {table} has unexpected foreign keys: {_format_foreign_keys(unexpected_keys)}"
        )


def _verify_structure(conn: sqlite3.Connection) -> None:
    """Check tables, indexes and the structure of every expected table."""
    tables = _objects(conn, "table")
    LOGGER.debug("Found tables: %s", sorted(tables))
    missing_tables = set(EXPECTED_TABLES) - tables
    if missing_tables:
        raise CreateDBError(f"Missing tables: {_names(missing_tables)}")

    indexes = _objects(conn, "index")
    LOGGER.debug("Found indexes: %s", sorted(indexes))
    missing_indexes = set(EXPECTED_INDEXES) - indexes
    if missing_indexes:
        raise CreateDBError(f"Missing indexes: {_names(missing_indexes)}")

    for table, spec in EXPECTED_TABLES.items():
        _verify_table(conn, table, spec)

    for index, column in LOCATION_INDEXES.items():
        if not _location_index_matches(conn, index, column):
            raise CreateDBError(f"Index {index} must index impianto.{column} with NOCASE collation")


def verify_database(db_path: Path) -> None:
    """Check that the database matches the expected schema and is not corrupt."""
    if not db_path.is_file():
        raise CreateDBError(f"Database file not found at {db_path}")

    try:
        uri = f"{db_path.resolve().as_uri()}?mode=rw"
        with closing(sqlite3.connect(uri, uri = True)) as conn:
            conn.execute("PRAGMA query_only = ON;")
            _verify_structure(conn)
            result = [row[0] for row in conn.execute("PRAGMA quick_check;")]
            LOGGER.debug("quick_check result: %s", result)
            if result != ["ok"]:
                raise CreateDBError(f"Integrity check failed: {'; '.join(result) or 'no result'}")
    except sqlite3.Error as exc:
        raise CreateDBError.from_sqlite(exc) from exc

    LOGGER.info(
        "Verification passed: tables %s, indexes %s, columns, keys and integrity OK",
        sorted(EXPECTED_TABLES), sorted(EXPECTED_INDEXES),
    )


def run(db_path: Path, schema_path: Path) -> None:
    """Create the database if needed, otherwise verify the existing one."""
    db_path = db_path.expanduser()

    if db_path.exists() and not db_path.is_file():
        raise CreateDBError(f"Target path {db_path} exists and is not a regular file")

    if _has_content(db_path):
        LOGGER.info("Database already present at %s, verifying it without changes", db_path)
        try:
            verify_database(db_path)
        except CreateDBError as exc:
            hint = f"Remove {db_path} and run the script again to recreate it"
            raise CreateDBError(str(exc), hint=hint) from exc
        return

    if db_path.is_file():
        LOGGER.info("File at %s is empty, initializing it", db_path)

    create_database(db_path, schema_path)
    verify_database(db_path)


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line argument parser."""
    parser = argparse.ArgumentParser(description = __doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--db-path", type=Path, default=DEFAULT_DB_PATH,
        help=f"path to the database file (default: {DEFAULT_DB_PATH})",
    )
    parser.add_argument(
        "--schema", type=Path, default=None,
        help=f"path to the schema file (default: {DEFAULT_SCHEMA_PATH})",
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true",
        help="enable debug logging",
    )
    return parser


def main() -> None:
    """Parse the command line and run the database creation workflow."""
    args = build_parser().parse_args()
    level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(level=level, format="%(levelname)s: %(message)s")

    db_path: Path = args.db_path.expanduser()
    schema_path: Path = args.schema or DEFAULT_SCHEMA_PATH
    db_has_content = _has_content(db_path)

    if db_has_content and args.schema is not None:
        LOGGER.warning("Ignoring --schema because the database at %s already exists", db_path)

    try:
        run(db_path, schema_path)
    except CreateDBError as exc:
        LOGGER.error("%s", exc)
        if exc.hint:
            LOGGER.error("%s", exc.hint)
        if not db_has_content:
            _remove_database_file(db_path)
        sys.exit(1)


if __name__ == "__main__":
    main()
