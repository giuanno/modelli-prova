"""HTTP API exposing fuel station data from carburanti.db.

The server listens on http://localhost:4444 and exposes a single GET endpoint:

    GET /v1/data?t=<com|prov>&l=<location>

`t=com` filters by comune, `t=prov` filters by provincia. The response body is
JSON in the format documented in server/README.md.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import re
import sqlite3
import sys
import unicodedata
from contextlib import closing
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

LOGGER = logging.getLogger("api")

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = BASE_DIR / "database" / "carburanti.db"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 4444

API_PATH = "/v1/data"
ALLOWED_TYPES = {"com", "prov"}
MAX_LOCATION_LENGTH = 100
MAX_URI_LENGTH = 8192
MAX_QUERY_LENGTH = 2048
MAX_QUERY_FIELDS = 10
MAX_PRICE = 999.999
DB_TIMEOUT_SECONDS = 5

PERCENT_ENCODING_ERROR = re.compile(r"%(?![0-9A-Fa-f]{2})")
PROVINCIA_RE = re.compile(r"[A-Za-z]{2}")

REQUIRED_SCHEMA = {
    "impianto": (
        "id_impianto",
        "gestore",
        "bandiera",
        "nome_impianto",
        "indirizzo",
        "comune",
        "provincia",
        "latitudine",
        "longitudine",
    ),
    "prezzo": ("id_impianto", "desc_carburante", "is_self", "prezzo"),
}

STATION_QUERY_TEMPLATE = """\
SELECT
    i.id_impianto,
    i.nome_impianto,
    i.gestore,
    i.bandiera,
    i.indirizzo,
    i.comune,
    i.provincia,
    i.latitudine,
    i.longitudine,
    p.desc_carburante,
    p.is_self,
    p.prezzo
FROM impianto AS i
LEFT JOIN prezzo AS p ON p.id_impianto = i.id_impianto
WHERE i.{column} = ? COLLATE NOCASE
ORDER BY i.id_impianto, p.desc_carburante COLLATE NOCASE, p.is_self;
"""


class ServerError(Exception):
    """An internal error that prevents the server from starting or a response from completing."""


class RequestError(Exception):
    """An error that is returned to the client as a JSON response."""

    def __init__(
        self,
        status: HTTPStatus,
        message: str,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.headers = headers or {}


class RowValidationError(Exception):
    """An invalid value found in a database row."""


def _open_database(db_path: Path) -> sqlite3.Connection:
    """Open the database in read-only mode."""
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=DB_TIMEOUT_SECONDS)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON;")
    return conn


def validate_database(db_path: Path) -> None:
    """Check that the database exists, has the expected schema and is not corrupt."""
    try:
        if not db_path.exists():
            raise ServerError(f"Database file not found at {db_path}")
        if not db_path.is_file():
            raise ServerError(f"Database path {db_path} is not a regular file")
        if db_path.stat().st_size == 0:
            raise ServerError(f"Database file at {db_path} is empty")
    except OSError as exc:
        raise ServerError(f"Cannot access database file at {db_path}: {exc}") from exc

    try:
        with closing(_open_database(db_path)) as conn:
            tables = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table';")
            }
            for table, required_columns in REQUIRED_SCHEMA.items():
                if table not in tables:
                    raise ServerError(f"Database is missing the {table} table")

                columns = {row[1] for row in conn.execute(f'PRAGMA table_info("{table}");')}
                missing = set(required_columns) - columns
                if missing:
                    raise ServerError(f"Table {table} is missing columns: {', '.join(sorted(missing))}")

            quick_check = [row[0] for row in conn.execute("PRAGMA quick_check;")]
            if quick_check != ["ok"]:
                details = "; ".join(str(item) for item in quick_check) or "no result"
                raise ServerError(f"Database integrity check failed: {details}")

            foreign_key_errors = conn.execute("PRAGMA foreign_key_check;").fetchall()
            if foreign_key_errors:
                raise ServerError(f"Database has {len(foreign_key_errors)} foreign key violation(s)")
    except sqlite3.Error as exc:
        name = getattr(exc, "sqlite_errorname", type(exc).__name__)
        raise ServerError(f"Cannot open database at {db_path} ({name}): {exc}") from exc

    LOGGER.info("Database validated: %s", db_path)


def _read_text(
    value: Any,
    field: str,
    max_length: int,
    *,
    required: bool,
) -> str | None:
    """Validate a text column and return its normalized value."""
    if value is None:
        if required:
            raise RowValidationError(f"{field} is NULL")
        return None
    if not isinstance(value, str):
        raise RowValidationError(f"{field} is not text")

    text = " ".join(unicodedata.normalize("NFC", value).split())
    if not text:
        if required:
            raise RowValidationError(f"{field} is empty")
        return None

    if len(text) > max_length:
        raise RowValidationError(f"{field} is longer than {max_length} characters")
    if any(unicodedata.category(char) in {"Cc", "Cs"} for char in text):
        raise RowValidationError(f"{field} contains control characters")

    return text


def _read_number(
    value: Any,
    field: str,
    minimum: float,
    maximum: float,
    *,
    strict_minimum: bool = False,
) -> float:
    """Validate a numeric column and return it as a float."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RowValidationError(f"{field} is not a number")

    number = float(value)
    if not math.isfinite(number):
        raise RowValidationError(f"{field} is not finite")

    too_small = number <= minimum if strict_minimum else number < minimum
    if too_small or number > maximum:
        left = "(" if strict_minimum else "["
        raise RowValidationError(
            f"{field} is outside the allowed range {left}{minimum}, {maximum}]"
        )

    return number


def station_payload_from_row(row: sqlite3.Row) -> dict[str, Any] | None:
    """Build a station object, or return None if the row cannot be trusted."""
    try:
        station_id = row["id_impianto"]
        if isinstance(station_id, bool) or not isinstance(station_id, int) or station_id <= 0:
            raise RowValidationError("id_impianto is not a positive integer")

        bandiera = _read_text(row["bandiera"], "bandiera", 100, required=True)
        comune = _read_text(row["comune"], "comune", 100, required=True)
        provincia = _read_text(row["provincia"], "provincia", 2, required=True)
        indirizzo = _read_text(row["indirizzo"], "indirizzo", 255, required=False)

        if provincia is None or not PROVINCIA_RE.fullmatch(provincia):
            raise RowValidationError("provincia is not a two-letter code")
        provincia = provincia.upper()

        nome = _read_text(row["nome_impianto"], "nome_impianto", 255, required=False)
        if nome is None:
            nome = _read_text(row["gestore"], "gestore", 255, required=False)
        if nome is None:
            nome = bandiera

        latitudine = row["latitudine"]
        longitudine = row["longitudine"]
        if latitudine is None and longitudine is None:
            coordinate = {"latitudine": None, "longitudine": None}
        elif latitudine is None or longitudine is None:
            raise RowValidationError("only one coordinate is present")
        else:
            coordinate = {
                "latitudine": _read_number(latitudine, "latitudine", -90.0, 90.0),
                "longitudine": _read_number(longitudine, "longitudine", -180.0, 180.0),
            }

        return {
            "id": station_id,
            "nome": nome,
            "bandiera": bandiera,
            "indirizzo": indirizzo,
            "comune": comune,
            "provincia": provincia,
            "coordinate": coordinate,
            "prezzi": [],
        }
    except RowValidationError as exc:
        station_id = row["id_impianto"]
        LOGGER.warning("Skipping station %s: %s", station_id, exc)
        return None


def price_payload_from_row(row: sqlite3.Row) -> dict[str, Any] | None:
    """Build a price object, or return None if the row cannot be trusted."""
    try:
        tipo = _read_text(row["desc_carburante"], "desc_carburante", 60, required=True)

        is_self = row["is_self"]
        if isinstance(is_self, bool) or is_self not in (0, 1):
            raise RowValidationError("is_self is not 0 or 1")

        prezzo = _read_number(
            row["prezzo"],
            "prezzo",
            0.0,
            MAX_PRICE,
            strict_minimum=True,
        )

        return {"tipo": tipo, "self": bool(is_self), "prezzo": prezzo}
    except RowValidationError as exc:
        LOGGER.warning(
            "Skipping price for station %s (%s): %s",
            row["id_impianto"],
            row["desc_carburante"],
            exc,
        )
        return None


def build_response_payload(rows: list[sqlite3.Row]) -> dict[str, Any]:
    """Group joined station/price rows into the API response structure."""
    stations: dict[int, dict[str, Any]] = {}
    invalid_stations: set[int] = set()

    for row in rows:
        station_id = row["id_impianto"]
        if station_id in invalid_stations:
            continue

        if station_id not in stations:
            station = station_payload_from_row(row)
            if station is None:
                if isinstance(station_id, int):
                    invalid_stations.add(station_id)
                continue
            stations[station_id] = station

        if row["desc_carburante"] is None:
            continue

        price = price_payload_from_row(row)
        if price is not None:
            stations[station_id]["prezzi"].append(price)

    for station in stations.values():
        station["prezzi"].sort(key=lambda price: (price["tipo"].casefold(), price["self"]))
        del station["id"]

    return {"distributori": list(stations.values())}


def fetch_distributori(conn: sqlite3.Connection, search_type: str, location: str) -> list[sqlite3.Row]:
    """Return joined station/price rows matching the requested location."""
    column = "comune" if search_type == "com" else "provincia"
    sql = STATION_QUERY_TEMPLATE.format(column=column)
    return conn.execute(sql, (location,)).fetchall()


def normalize_location(raw_location: str, search_type: str) -> str:
    """Validate and normalize the `l` query parameter."""
    location = unicodedata.normalize("NFC", raw_location).strip()
    if not location:
        raise RequestError(HTTPStatus.BAD_REQUEST, "'l' must not be empty")
    if any(unicodedata.category(char) in {"Cc", "Cs"} for char in location):
        raise RequestError(HTTPStatus.BAD_REQUEST, "'l' contains control characters")

    location = " ".join(location.split())

    if search_type == "prov":
        if not PROVINCIA_RE.fullmatch(location):
            raise RequestError(
                HTTPStatus.BAD_REQUEST,
                "When t=prov, l must be a two-letter province code",
            )
        return location.upper()

    if len(location) > MAX_LOCATION_LENGTH:
        raise RequestError(
            HTTPStatus.BAD_REQUEST,
            f"'l' must be at most {MAX_LOCATION_LENGTH} characters",
        )
    return location.upper()


def parse_request(raw_path: str) -> tuple[str, str]:
    """Parse and validate the request target, returning (search_type, location)."""
    if len(raw_path) > MAX_URI_LENGTH:
        raise RequestError(HTTPStatus.REQUEST_URI_TOO_LONG, "Request URI is too long")

    try:
        parts = urlsplit(raw_path)
    except ValueError as exc:
        raise RequestError(HTTPStatus.BAD_REQUEST, "Malformed request URI") from exc
    if parts.scheme or parts.netloc:
        raise RequestError(HTTPStatus.BAD_REQUEST, "Absolute request URIs are not supported")
    if parts.fragment:
        raise RequestError(HTTPStatus.BAD_REQUEST, "Fragments are not allowed")
    if parts.path != API_PATH:
        raise RequestError(HTTPStatus.NOT_FOUND, f"Not found: {parts.path or '/'}")

    query = parts.query
    if len(query) > MAX_QUERY_LENGTH:
        raise RequestError(HTTPStatus.REQUEST_URI_TOO_LONG, "Query string is too long")
    if PERCENT_ENCODING_ERROR.search(query):
        raise RequestError(HTTPStatus.BAD_REQUEST, "Invalid percent-encoding in query string")

    try:
        params = parse_qs(
            query,
            keep_blank_values=True,
            strict_parsing=True,
            max_num_fields=MAX_QUERY_FIELDS,
            encoding="utf-8",
            errors="strict",
        )
    except (ValueError, UnicodeDecodeError) as exc:
        raise RequestError(HTTPStatus.BAD_REQUEST, f"Malformed query string: {exc}") from exc

    unknown = set(params) - {"t", "l"}
    if unknown:
        raise RequestError(
            HTTPStatus.BAD_REQUEST,
            f"Unknown query parameter(s): {', '.join(sorted(unknown))}",
        )

    for name in ("t", "l"):
        if name not in params:
            raise RequestError(
                HTTPStatus.BAD_REQUEST,
                f"Missing required query parameter '{name}'",
            )
        if len(params[name]) != 1:
            raise RequestError(
                HTTPStatus.BAD_REQUEST,
                f"Query parameter '{name}' must be provided exactly once",
            )

    search_type = params["t"][0].strip().lower()
    if search_type not in ALLOWED_TYPES:
        raise RequestError(
            HTTPStatus.BAD_REQUEST,
            "Query parameter 't' must be either 'com' or 'prov'",
        )

    location = normalize_location(params["l"][0], search_type)
    return search_type, location


def _encode_json(payload: dict[str, Any]) -> bytes:
    """Serialize a payload as strict, UTF-8 encoded JSON."""
    try:
        text = json.dumps(
            payload,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
    except (TypeError, ValueError, UnicodeError) as exc:
        raise ServerError(f"Cannot serialize JSON response: {exc}") from exc
    try:
        return text.encode("utf-8")
    except UnicodeError as exc:
        raise ServerError(f"Cannot encode JSON response: {exc}") from exc


def _sanitize_log(value: str, limit: int = 300) -> str:
    """Make a request string safe to write to a log."""
    cleaned = "".join(
        "?" if unicodedata.category(char) == "Cc" else char for char in value
    )
    return cleaned[:limit]


class ApiHandler(BaseHTTPRequestHandler):
    """Handle requests to the single /v1/data endpoint."""

    protocol_version = "HTTP/1.1"
    server_version = "CarburantiAPI/1.0"
    sys_version = ""
    timeout = 15

    def do_GET(self) -> None:
        """Serve the data endpoint."""
        if "Content-Length" in self.headers or "Transfer-Encoding" in self.headers:
            self.close_connection = True
        try:
            search_type, location = parse_request(self.path)
            db_path = getattr(self.server, "db_path", None)
            if not isinstance(db_path, Path):
                raise ServerError("Server is not configured with a database path")
            with closing(_open_database(db_path)) as conn:
                rows = fetch_distributori(conn, search_type, location)
            body = _encode_json(build_response_payload(rows))
            self._send_bytes(HTTPStatus.OK, body)
            LOGGER.info(
                "%s GET %s -> %d (%d bytes)",
                self.client_address[0],
                _sanitize_log(self.path),
                HTTPStatus.OK,
                len(body),
            )
        except RequestError as exc:
            self._send_json(exc.status, {"error": exc.message}, exc.headers)
        except sqlite3.Error:
            LOGGER.exception(
                "Database error while serving %s", _sanitize_log(self.path)
            )
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": "Database error"},
            )
        except ServerError:
            LOGGER.exception(
                "Internal server error while serving %s",
                _sanitize_log(self.path),
            )
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": "Internal server error"},
            )
        except Exception:
            LOGGER.exception(
                "Unexpected error while serving %s", _sanitize_log(self.path)
            )
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": "Internal server error"},
            )

    def _method_not_allowed(self) -> None:
        """Send a 405 response with the allowed methods."""
        self.close_connection = True
        self._send_json(
            HTTPStatus.METHOD_NOT_ALLOWED,
            {"error": "Method not allowed; only GET is supported"},
            {"Allow": "GET"},
        )
        LOGGER.info(
            "%s %s %s -> %d",
            self.client_address[0],
            _sanitize_log(self.command),
            _sanitize_log(self.path),
            HTTPStatus.METHOD_NOT_ALLOWED,
        )

    do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = _method_not_allowed

    def _send_json(
        self,
        status: HTTPStatus,
        payload: dict[str, Any],
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        """Send a JSON response."""
        try:
            body = _encode_json(payload)
        except ServerError:
            LOGGER.exception("Cannot encode error response")
            status = HTTPStatus.INTERNAL_SERVER_ERROR
            body = b'{"error":"Internal server error"}'
            extra_headers = None
        self._send_bytes(status, body, extra_headers)

    def _send_bytes(
        self,
        status: HTTPStatus,
        body: bytes,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        """Send a JSON body with the appropriate response headers."""
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Access-Control-Allow-Origin", "*") # Currently every origin is allowed for testing purposes
            if self.close_connection:
                self.send_header("Connection", "close")
            for name, value in (extra_headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
            LOGGER.debug("Client disconnected before the response was sent")

    def log_message(self, format: str, *args: Any) -> None:
        """Route base-class log messages through logging, safely."""
        try:
            message = format % args
        except (TypeError, ValueError):
            message = format
        LOGGER.debug("%s - %s", self.client_address[0], _sanitize_log(message))


class ApiServer(ThreadingHTTPServer):
    """Threaded HTTP server carrying the path of the database to read."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        request_handler: type[BaseHTTPRequestHandler],
        db_path: Path,
    ) -> None:
        self.db_path = db_path
        super().__init__(server_address, request_handler)


def serve(host: str, port: int, db_path: Path) -> None:
    """Validate the database and serve requests until interrupted."""
    db_path = db_path.expanduser()
    validate_database(db_path)

    server = ApiServer((host, port), ApiHandler, db_path)
    address, actual_port = server.server_address[:2]
    LOGGER.info("Listening on http://%s:%s%s", address, actual_port, API_PATH)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        LOGGER.info("Server stopped")
    finally:
        server.server_close()


def parse_port(value: str) -> int:
    """Parse and validate a TCP port."""
    try:
        port = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("port must be an integer") from exc
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be between 1 and 65535")
    return port


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line argument parser."""
    parser = argparse.ArgumentParser(description = __doc__, formatter_class = argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--db-path", type = Path, default = DEFAULT_DB_PATH,
        help = f"path to the SQLite database (default: {DEFAULT_DB_PATH})",
    )
    parser.add_argument(
        "--host", default = DEFAULT_HOST,
        help = f"address to bind to (default: {DEFAULT_HOST})",
    )
    parser.add_argument(
        "--port", type = parse_port, default = DEFAULT_PORT,
        help = f"TCP port to bind to (default: {DEFAULT_PORT})",
    )
    parser.add_argument(
        "-v", "--verbose", action = "store_true",
        help = "enable debug logging",
    )
    parser.add_argument(
        "-q", "--quiet", action = "store_true",
        help = "show warnings and errors only",
    )
    return parser


def main() -> None:
    """Parse the command line and start the API server."""
    args = build_parser().parse_args()

    level = logging.WARNING if args.quiet else logging.DEBUG if args.verbose else logging.INFO

    logging.basicConfig(level = level, format = "%(levelname)s: %(message)s")

    try:
        serve(args.host, args.port, args.db_path)
    except ServerError as exc:
        LOGGER.error("%s", exc)
        sys.exit(1)
    except OSError as exc:
        LOGGER.error("Cannot listen on %s:%s: %s", args.host, args.port, exc)
        sys.exit(1)


if __name__ == "__main__":
    main()
