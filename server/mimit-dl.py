"""Download the MIMIT fuel-price CSV datasets.

The files are saved exactly as published: no CSV data is parsed, converted or
inserted into a database. Two copies are kept for each dataset: a dated one
(e.g. "prezzo_alle_8_2026-11-20.csv") and an overwritten "*_latest.csv".
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import re
import shutil
import sys
import tempfile
import time
from datetime import UTC, datetime
from email.message import Message
from email.utils import parsedate_to_datetime
from enum import StrEnum
from http import HTTPStatus
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

LOGGER = logging.getLogger("web-getter")

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT_DIR = BASE_DIR / "downloads" / "carburanti"

CSV_BASE_URL = "https://www.mimit.gov.it/images/exportCSV/"
USER_AGENT = "MMQS-QD/1.0"

DATASETS = {
    "prezzo_alle_8": {
        "url": CSV_BASE_URL + "prezzo_alle_8.csv",
        "required_headers": ("idimpianto", "desccarburante", "prezzo", "isself", "dtcomu")
    },
    "anagrafica_impianti_attivi": {
        "url": CSV_BASE_URL + "anagrafica_impianti_attivi.csv",
        "required_headers": ("idimpianto", "gestore", "bandiera", "tipo impianto", "comune", "provincia")
    }
}

EXTRACTION_RE = re.compile(r"Estrazione del\s+(\d{4}-\d{2}-\d{2})", re.IGNORECASE | re.ASCII)
ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)
CHUNK_SIZE = 64 * 1024
EXTRACTION_LINE_MAX_BYTES = 512
CSV_HEADER_MAX_BYTES = 16_384
SERVER_ERROR_CODES = {status.value for status in HTTPStatus if status.is_server_error}
RETRYABLE_CODES = SERVER_ERROR_CODES | {HTTPStatus.REQUEST_TIMEOUT, HTTPStatus.TOO_MANY_REQUESTS}
MAX_BACKOFF_DELAY = 8
MAX_RETRY_DELAY = 60
LOCK_TIMEOUT_SECONDS = 180
LOCK_POLL_INTERVAL = 0.1

class DownloadError(RuntimeError):
    """A download could not be completed."""


class NotFoundError(DownloadError):
    """The remote URL no longer exists."""


class DownloadStatus(StrEnum):
    DOWNLOADED = "downloaded"
    UNCHANGED = "unchanged"
    SKIPPED = "skipped"
    FAILED = "failed"


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def _positive_float(value: str) -> float:
    number = float(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be greater than 0")
    return number


def _unlink(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        LOGGER.warning("Could not remove %s: %s", path, exc)


def _retry_after_delay(value: str) -> int | None:
    """Parse Retry-After as delta-seconds or an HTTP date."""
    try:
        return min(max(int(value.strip()), 0), MAX_RETRY_DELAY)
    except ValueError:
        LOGGER.debug("Retry-After value %r is not integer seconds; trying HTTP date", value)

    try:
        retry_at = parsedate_to_datetime(value)
    except(TypeError, ValueError, OverflowError):
        return None

    if retry_at.tzinfo is None:
        retry_at = retry_at.replace(tzinfo=UTC)
    seconds = math.ceil((retry_at - datetime.now(UTC)).total_seconds())
    return min(max(seconds, 0), MAX_RETRY_DELAY)


def _backoff(attempt: int, exc: Exception, retry_after: str | None = None) -> None:
    delay = min(2 ** (attempt - 1), MAX_BACKOFF_DELAY)
    if retry_after:
        retry_delay = _retry_after_delay(retry_after)
        if retry_delay is not None:
            delay = retry_delay
    LOGGER.warning("Attempt %d failed (%s); retrying in %ds", attempt, exc, delay)
    time.sleep(delay)


def _get_content_len(headers: Message) -> int | None:
    raw = headers.get("Content-Length")
    if raw:
        try:
            return int(raw)
        except ValueError:
            LOGGER.debug("Ignoring invalid Content-Length header %r", raw)
            return None
    return None


def _load_metadata(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # Invalid or missing metadata disables conditional requests.
        return {}
    return data if isinstance(data, dict) else {}


def _record_metadata(path: Path, metadata: dict, headers: Message, extraction_date: str) -> None:
    if headers.get("ETag"):
        metadata["etag"] = headers["ETag"]
    if headers.get("Last-Modified"):
        metadata["last_modified"] = headers["Last-Modified"]
    if extraction_date:
        metadata["extraction_date"] = extraction_date
    metadata["checked_at"] = datetime.now(UTC).isoformat(timespec="seconds")

    temp_path: Path | None = None
    try:
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{path.name}",
            suffix=".tmp",
            dir=path.parent
        )
        temp_path = Path(temp_name)
        os.close(fd)
        temp_path.write_text(
            json.dumps(metadata, indent=2, sort_keys=True) + "\n",
            encoding="utf-8"
        )
        os.replace(temp_path, path)
    except OSError as exc:
        if temp_path is not None:
            _unlink(temp_path)
        LOGGER.warning("Could not write metadata %s: %s", path, exc)


def _get_extraction_date(path: Path, headers: Message) -> str:
    """Read the extraction date from the CSV preamble.

    Falls back to the Last-Modified header, then to today's UTC date.
    """
    try:
        with path.open("rb") as handle:
            first_line = handle.readline(EXTRACTION_LINE_MAX_BYTES).decode("utf-8-sig", errors="replace")
            match = EXTRACTION_RE.search(first_line)
            if match:
                return match.group(1)
    except OSError as exc:
        LOGGER.debug("Could not read extraction date from %s: %s", path, exc)

    last_modified = headers.get("Last-Modified")
    if last_modified:
        try:
            return parsedate_to_datetime(last_modified).date().isoformat()
        except (TypeError, ValueError) as exc:
            LOGGER.debug("Could not parse Last-Modified header %r: %s", last_modified, exc)

    LOGGER.warning("Extraction date not found; using today's UTC date")
    return datetime.now(UTC).date().isoformat()


def _looks_like_csv(path: Path, required_headers: tuple[str, ...]) -> bool:
    try:
        with path.open("rb") as handle:
           preamble = handle.readline(EXTRACTION_LINE_MAX_BYTES + 1)
           header_line = handle.readline(CSV_HEADER_MAX_BYTES + 1)
        if (
            not preamble
            or len(preamble) > EXTRACTION_LINE_MAX_BYTES
            or not header_line
            or len(header_line) > CSV_HEADER_MAX_BYTES
        ):
            return False
        headers = {
            field.strip().lower()
            for field in header_line.decode("utf-8-sig").strip().split("|")
        }
    except (OSError, UnicodeDecodeError):
        return False
    return bool(required_headers) and set(required_headers).issubset(headers)


def _ensure_valid_csv(path: Path, label: str, required_headers: tuple[str, ...], expected_size: int | None = None) -> None:
    if not _looks_like_csv(path, required_headers):
        raise DownloadError(f"{label} {path.name} is not a valid CSV file")
    if expected_size is None:
        return
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise DownloadError(f"cannot stat {label} {path.name}: {exc}")
    if size != expected_size:
        raise DownloadError(f"size mismatch for {label} {path.name}: {size} bytes, expected {expected_size}")


def _files_identical(first: Path, second: Path) -> bool:
    """Compare file contents without loading entire datasets into memory."""
    with first.open("rb") as first_file, second.open("rb") as second_file:
        while True:
            first_chunk = first_file.read(CHUNK_SIZE)
            second_chunk = second_file.read(CHUNK_SIZE)
            if first_chunk != second_chunk:
                return False
            if not first_chunk:
                return True


def _restore_from_cache(
    name: str,
    dated_path: Path | None,
    latest_path: Path,
    meta_path: Path,
    metadata: dict,
    headers: Message,
    required_headers: tuple[str, ...],
) -> DownloadStatus | None:
    extraction_date = metadata.get("extraction_date", "")
    if dated_path and dated_path.exists():
        _ensure_valid_csv(dated_path, "dated file", required_headers)
        shutil.copyfile(dated_path, latest_path)
    elif latest_path.exists() and dated_path:
        _ensure_valid_csv(latest_path, "latest file", required_headers)
        shutil.copyfile(latest_path, dated_path)
    else:
        return None
    _record_metadata(meta_path, metadata, headers, extraction_date)
    LOGGER.info("%s: server reports no changes", name)
    return DownloadStatus.UNCHANGED


def _download_to_file(
    url: str,
    part_path: Path,
    timeout: float,
    retries: int,
    conditional_headers: dict[str, str] | None = None,
) -> tuple[Message, HTTPStatus, int]:
    """Stream a URL to ``part_path`` and return (headers, status, bytes)."""
    for attempt in range(1, retries + 1):
        try:
            request = Request(url, headers={"User-Agent": USER_AGENT, **(conditional_headers or {})})
            response = urlopen(request, timeout=timeout)
            headers = response.headers
            status = response.status
            if status == HTTPStatus.NOT_MODIFIED:
                return headers, status, 0
            if status != HTTPStatus.OK:
                raise DownloadError(f"unexpected HTTP status {status} for {url}")

            expected = _get_content_len(headers)
            written = 0
            part_path.parent.mkdir(parents = True, exist_ok = True)
            with part_path.open("wb") as handle:
                while True:
                    chunk = response.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    handle.write(chunk)
                    written += len(chunk)

            if expected is not None and written != expected:
                raise DownloadError(f"incomplete download: got {written} bytes, expected {expected}")
            if written == 0:
                raise DownloadError(f"empty response from {url}")

            return headers, status, written

        except HTTPError as exc:
            if exc.code == HTTPStatus.NOT_MODIFIED:
                # urllib may expose a 304 as an HTTPError instead of a response.
                headers = exc.headers if exc.headers is not None else Message()
                return headers, HTTPStatus.NOT_MODIFIED, 0
            if exc.code == HTTPStatus.NOT_FOUND or exc.code  == HTTPStatus.GONE:
                raise NotFoundError(f"HTTP {exc.code} for {url}") from exc
            if exc.code in RETRYABLE_CODES and attempt < retries:
                _unlink(part_path)
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                _backoff(attempt, exc, retry_after)
                continue
            raise DownloadError(f"HTTP {exc.code} for {url}") from exc
        except (OSError, HTTPException) as exc:
            if attempt < retries:
                _unlink(part_path)
                _backoff(attempt, exc)
                continue
            raise DownloadError(f"could not download {url}: {exc}") from exc

    raise DownloadError(f"could not download {url}")


def _safe_dated_path(output_dir: Path, name: str, extraction_date: str) -> Path:
    """Build a dated CSV path strictly contained within ``output_dir``."""
    if name not in DATASETS:
        raise DownloadError(f"unknown dataset name: {name!r}")
    if not ISO_DATE_RE.fullmatch(extraction_date):
        raise DownloadError(f"invalid extraction date format: {extraction_date!r}")
    try:
        parsed_date = datetime.strptime(extraction_date, "%Y-%m-%d").date().isoformat()
    except ValueError as exc:
        raise DownloadError(f"invalid extraction date value: {extraction_date!r}") from exc

    resolved_dir = output_dir.resolve()
    candidate = (resolved_dir / f"{name}_{parsed_date}.csv").resolve()
    if candidate.parent != resolved_dir:
        raise DownloadError(f"resolved path escapes output directory: {candidate}")
    return candidate


def _create_part_path(output_dir: Path, name: str) -> Path:
    """Create an empty temporary file for a partial download and return its path."""
    fd, part_name = tempfile.mkstemp(
        prefix=f".{name}.",
        suffix=".part",
        dir=output_dir,
    )
    os.close(fd)
    return Path(part_name)


def download_dataset(
    name: str,
    dataset: dict,
    output_dir: Path,
    timeout: float,
    retries: int,
    force: bool = False,
) -> DownloadStatus:
    """Download one dataset, using cached validators and dated files when possible.
    """
    part_path = _create_part_path(output_dir, name)
    try:
        url = dataset["url"]
        latest_path = output_dir / f"{name}_latest.csv"
        meta_path = output_dir / f".{name}.meta.json"
        metadata = _load_metadata(meta_path)
        required_headers = dataset["required_headers"]

        conditional: dict[str, str] = {}
        if not force and metadata.get("etag"):
            conditional["If-None-Match"] = metadata["etag"]
            if metadata.get("last_modified"):
                conditional["If-Modified-Since"] = metadata["last_modified"]

        headers, status, written = _download_to_file(url, part_path, timeout, retries, conditional)

        extraction_date = metadata.get("extraction_date", "")
        dated_path: Path | None = None
        if extraction_date:
            try:
                dated_path = _safe_dated_path(output_dir, name, extraction_date)
            except DownloadError as exc:
                LOGGER.warning("%s: ignoring invalid cached extraction_date (%s)", name, exc)

        if status == HTTPStatus.NOT_MODIFIED:
            cached = _restore_from_cache(name, dated_path, latest_path, meta_path, metadata, headers, required_headers)
            if cached is not None:
                return cached
            LOGGER.warning("%s: cached files missing despite %s; downloading again", name, HTTPStatus.NOT_MODIFIED)

            headers, status, written = _download_to_file(url, part_path, timeout, retries)
            if status == HTTPStatus.NOT_MODIFIED:
                raise DownloadError(f"unexpected 304 Not Modified from {url}")

        if not _looks_like_csv(part_path, required_headers):
            raise DownloadError(f"response from {url} does not look like a CSV file")

        extraction_date = _get_extraction_date(part_path, headers)
        dated_path = _safe_dated_path(output_dir, name, extraction_date)

        # If for any reason we get HTTP 200 despite having the file already, we check if our file is corrupted/invalid.
        # If it isn't then we skip the extraction.
        if dated_path.exists() and not force:
            try:
                _ensure_valid_csv(dated_path, "dated file", required_headers, written)
            except DownloadError as exc:
                LOGGER.warning("%s: %s; replacing it with the fresh download", name, exc)
            else:
                if _files_identical(dated_path, part_path):
                    shutil.copyfile(dated_path, latest_path)
                    _record_metadata(meta_path, metadata, headers, extraction_date)
                    LOGGER.info("%s: extraction %s already saved; skipped", name, extraction_date)
                    return DownloadStatus.SKIPPED
                LOGGER.info("%s: extraction %s changed; replacing the saved copy", name, extraction_date)

        os.replace(part_path, latest_path)
        shutil.copyfile(latest_path, dated_path)
        _record_metadata(meta_path, metadata, headers, extraction_date)
        LOGGER.info("%s: saved %s bytes to %s (extraction %s)", name, f"{written:,}", dated_path.name, extraction_date)
        return DownloadStatus.DOWNLOADED
    finally:
        _unlink(part_path)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR,
        help=f"where to save the CSV files (default: {DEFAULT_OUTPUT_DIR})"
    )
    parser.add_argument(
        "--force", action="store_true",
        help="overwrite a dated file if it already exists"
    )
    parser.add_argument(
        "--timeout", type=_positive_float, default=30.0,
        help="per-request timeout in seconds (default: 30.0)"
    )
    parser.add_argument(
        "--retries", type=_positive_int, default=3,
        help="maximum attempts per request (default: 3)"
    )
    verbosity=parser.add_mutually_exclusive_group()
    verbosity.add_argument(
        "-v", "--verbose", action="store_true",
        help="enable debug logging"
    )
    verbosity.add_argument(
        "-q", "--quiet", action="store_true",
        help="errors only"
    )

    parsed = parser.parse_args(argv)
    level = logging.DEBUG if parsed.verbose else logging.WARNING if parsed.quiet else logging.INFO
    logging.basicConfig(level=level, format="%(levelname)s: %(message)s")

    return parsed


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    try:
        output_dir = args.output_dir.expanduser().resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        LOGGER.error("Cannot prepare output directory %s: %s", args.output_dir, exc)
        return 1
    LOGGER.info("Output directory: %s", output_dir)

    outcomes: list[tuple[str, DownloadStatus]] = []
    for name, dataset in DATASETS.items():
        try:
            status = download_dataset(name, dataset, output_dir, args.timeout, args.retries, args.force)
            outcomes.append((name, status))
        except DownloadError as exc:
            LOGGER.error("%s: %s", name, exc)
            outcomes.append((name, DownloadStatus.FAILED))
        except OSError as exc:
            LOGGER.error("%s: filesystem error: %s", name, exc)
            outcomes.append((name, DownloadStatus.FAILED))

    summary = ", ".join(f"{name}={status}" for name, status in outcomes)
    LOGGER.info("Done: %s", summary)
    return 1 if any(status == DownloadStatus.FAILED for _, status in outcomes) else 0


if __name__ == "__main__":
    sys.exit(main())
