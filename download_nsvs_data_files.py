#!/usr/bin/env python3

from __future__ import annotations

import argparse
from bisect import bisect_left
from collections.abc import Iterable
from dataclasses import dataclass
import gzip
from pathlib import Path
import re
import shutil
import sys
import urllib.error
from urllib.parse import urljoin, urlparse
import urllib.request


DEFAULT_BASE_URL = "https://vizier.cfa.harvard.edu/ftp/cats/II/287/"
DEFAULT_DATA_DIR = Path("data")
ALLOWED_URL_SCHEMES = frozenset({"http", "https"})
FIELD_NAME_PATTERN = re.compile(r"^[0-9]{3}[a-d]$")
CHUNK_SIZE = 1024 * 1024
REQUEST_TIMEOUT = 60
INCOMPLETE_FIELDS = {"104a"}
USER_AGENT = "download_nsvs_data_files.py"


def validate_http_url(url: str, *, label: str = "URL") -> str:
    """Ensure url uses http or https with a non-empty network location."""
    parsed = urlparse(url)
    if parsed.scheme.lower() not in ALLOWED_URL_SCHEMES or not parsed.netloc:
        raise ValueError(
            f"Invalid {label} {url!r}: must use http:// or https:// with a host"
        )
    return url


def validate_base_url(base_url: str) -> str:
    """Validate --base-url and normalize it with a single trailing slash."""
    return validate_http_url(base_url, label="--base-url").rstrip("/") + "/"


def validate_field_name(field: str) -> str:
    """Ensure an NSVS field name matches the expected NNNa..NNNd format."""
    if not FIELD_NAME_PATTERN.fullmatch(field):
        raise ValueError(
            f"Invalid NSVS field name {field!r}: expected 3 digits followed by a-d"
        )
    return field


@dataclass(frozen=True)
class FieldRange:
    """Contiguous NSVS object ID range belonging to a single survey field."""

    field: str
    start_id: int
    end_id: int
    nobj: int
    ra_deg: float
    dec_deg: float

    def __post_init__(self) -> None:
        validate_field_name(self.field)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Resolve the NSVS field(s) for one or more NSVS object IDs and "
            "download and decompress the required catalog, frame, and field "
            "observation files from VizieR II/287 into the data directory."
        )
    )
    parser.add_argument("ids", nargs="+", type=int, help="NSVS object ID(s)")
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=DEFAULT_DATA_DIR,
        help="Destination directory for NSVS data files (default: data)",
    )
    parser.add_argument(
        "--base-url",
        type=str,
        default=DEFAULT_BASE_URL,
        help=f"Base URL for VizieR II/287 archive (default: {DEFAULT_BASE_URL})",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-download files even if they already exist locally",
    )
    parser.add_argument(
        "--keep-gz",
        action="store_true",
        help="Keep downloaded .gz archives after decompressing",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Resolve fields and report actions without writing any files",
    )
    return parser.parse_args()


def parse_fields_lines(lines: Iterable[str]) -> list[FieldRange]:
    """Parse fields.dat lines into contiguous 1-based NSVS object ID ranges."""
    ranges: list[FieldRange] = []
    running_total = 0

    for line_num, raw_line in enumerate(lines, start=1):
        stripped = raw_line.strip()
        if not stripped:
            continue

        parts = stripped.split("|")
        if len(parts) != 8:
            raise ValueError(
                f"Malformed fields.dat row on line {line_num}: {raw_line!r}"
            )

        field = parts[0].strip()
        try:
            validate_field_name(field)
        except ValueError as exc:
            raise ValueError(
                f"Malformed fields.dat row on line {line_num}: {exc}"
            ) from exc
        ra_deg = float(parts[1].strip())
        dec_deg = float(parts[2].strip())
        nobj = int(parts[6].strip())
        if nobj <= 0:
            raise ValueError(
                f"Invalid Nobj ({nobj}) for field {field!r} on line {line_num}"
            )

        start_id = running_total + 1
        end_id = running_total + nobj
        running_total = end_id
        ranges.append(
            FieldRange(
                field=field,
                start_id=start_id,
                end_id=end_id,
                nobj=nobj,
                ra_deg=ra_deg,
                dec_deg=dec_deg,
            )
        )

    if not ranges:
        raise ValueError("fields.dat contains no field definitions")

    return ranges


def find_field_for_id(field_ranges: list[FieldRange], object_id: int) -> FieldRange:
    """Locate the FieldRange containing the given 1-based NSVS object ID."""
    if not field_ranges:
        raise ValueError("No field ranges loaded")

    max_id = field_ranges[-1].end_id
    if object_id < 1 or object_id > max_id:
        raise ValueError(
            f"NSVS object ID {object_id} is out of range (valid range: 1..{max_id})"
        )

    end_ids = [fr.end_id for fr in field_ranges]
    idx = bisect_left(end_ids, object_id)
    match = field_ranges[idx]
    if not (match.start_id <= object_id <= match.end_id):
        raise ValueError(f"NSVS object ID {object_id} did not map to any field")
    return match


def _format_mib(num_bytes: int) -> str:
    return f"{num_bytes / (1024 * 1024):.1f} MiB"


def fetch_text(url: str) -> str:
    """Fetch a small text resource from a URL into memory."""
    validate_http_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as response:
        return response.read().decode("ascii")


def download_file(url: str, dest: Path) -> None:
    """Stream-download a URL to dest via a temporary .part file."""
    validate_http_url(url)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest.with_name(dest.name + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    is_tty = sys.stdout.isatty()

    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as response:
            total_header = response.headers.get("Content-Length")
            total_bytes = (
                int(total_header)
                if total_header is not None and total_header.isdigit()
                else None
            )
            downloaded = 0
            next_report_bytes = 10 * 1024 * 1024

            if total_bytes is not None:
                print(f"Downloading {url} ({_format_mib(total_bytes)}) -> {dest}")
            else:
                print(f"Downloading {url} -> {dest}")

            with tmp_path.open("wb") as out_handle:
                while True:
                    chunk = response.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    out_handle.write(chunk)
                    downloaded += len(chunk)

                    if is_tty:
                        if total_bytes:
                            pct = min(100.0, downloaded * 100.0 / total_bytes)
                            msg = (
                                f"\r  {_format_mib(downloaded)} / "
                                f"{_format_mib(total_bytes)} ({pct:.1f}%)"
                            )
                        else:
                            msg = f"\r  {_format_mib(downloaded)}"
                        sys.stdout.write(msg)
                        sys.stdout.flush()
                    elif downloaded >= next_report_bytes:
                        if total_bytes:
                            pct = min(100.0, downloaded * 100.0 / total_bytes)
                            print(
                                f"  progress: {_format_mib(downloaded)} / "
                                f"{_format_mib(total_bytes)} ({pct:.1f}%)"
                            )
                        else:
                            print(f"  progress: {_format_mib(downloaded)}")
                        next_report_bytes += 10 * 1024 * 1024

            if is_tty:
                sys.stdout.write("\n")
                sys.stdout.flush()

        tmp_path.replace(dest)
    except BaseException:
        if is_tty:
            sys.stdout.write("\n")
            sys.stdout.flush()
        if tmp_path.exists():
            tmp_path.unlink()
        raise


def decompress_gzip(gz_path: Path, dest: Path) -> None:
    """Decompress a .gz file to dest via a temporary .part file."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest.with_name(dest.name + ".part")
    print(f"Decompressing {gz_path} -> {dest}")

    try:
        with gzip.open(gz_path, "rb") as gz_handle, tmp_path.open("wb") as out_handle:
            shutil.copyfileobj(gz_handle, out_handle, length=CHUNK_SIZE)
        tmp_path.replace(dest)
    except BaseException:
        if tmp_path.exists():
            tmp_path.unlink()
        raise


def ensure_file(
    base_url: str,
    remote_relpath: str,
    dest: Path,
    *,
    compressed: bool,
    force: bool,
    keep_gz: bool,
    dry_run: bool,
) -> str:
    """Ensure dest exists locally, downloading (and decompressing) if needed."""
    if dest.exists() and dest.stat().st_size > 0 and not force:
        print(f"Skipping {dest} (already exists)")
        return "skipped"

    url = urljoin(base_url, remote_relpath)
    if dry_run:
        action = "and decompress " if compressed else ""
        print(f"Would download {url} {action}-> {dest}")
        return "dry-run"

    if not compressed:
        download_file(url, dest)
        return "downloaded"

    gz_path = dest.with_name(dest.name + ".gz")
    try:
        if force or not (gz_path.exists() and gz_path.stat().st_size > 0):
            download_file(url, gz_path)
        else:
            print(f"Using existing archive {gz_path}")
        decompress_gzip(gz_path, dest)
    finally:
        if not keep_gz and gz_path.exists():
            gz_path.unlink()

    return "downloaded"


def load_fields(
    base_url: str,
    data_dir: Path,
    *,
    force: bool,
    dry_run: bool,
) -> list[FieldRange]:
    """Load field definitions from local fields.dat or fetch from VizieR."""
    fields_path = data_dir / "fields.dat"
    has_local = fields_path.exists() and fields_path.stat().st_size > 0

    if has_local and not force:
        lines = fields_path.read_text(encoding="ascii").splitlines()
    elif dry_run:
        fields_url = urljoin(base_url, "fields.dat")
        print(f"Would download {fields_url} -> {fields_path}")
        lines = fetch_text(fields_url).splitlines()
    else:
        ensure_file(
            base_url,
            "fields.dat",
            fields_path,
            compressed=False,
            force=force,
            keep_gz=False,
            dry_run=False,
        )
        lines = fields_path.read_text(encoding="ascii").splitlines()

    return parse_fields_lines(lines)


def main() -> int:
    args = parse_args()
    try:
        base_url = validate_base_url(args.base_url)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    try:
        field_ranges = load_fields(
            base_url,
            args.data_dir,
            force=args.force,
            dry_run=args.dry_run,
        )
    except urllib.error.HTTPError as exc:
        print(
            f"Error fetching fields.dat from {base_url}: HTTP {exc.code} {exc.reason}",
            file=sys.stderr,
        )
        return 1
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"Error loading fields.dat: {exc}", file=sys.stderr)
        return 1

    unique_fields: list[str] = []
    seen_fields: set[str] = set()

    for object_id in args.ids:
        try:
            match = find_field_for_id(field_ranges, object_id)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

        print(
            f"NSVS {object_id} -> field {match.field} "
            f"(IDs {match.start_id}..{match.end_id}, "
            f"center RA={match.ra_deg:.1f} deg, Dec={match.dec_deg:+.1f} deg)"
        )
        if match.field in INCOMPLETE_FIELDS:
            print(
                f"Warning: per data/ReadMe, field {match.field} archive "
                f"(skydotID_{match.field}.dat.gz) is marked incomplete.",
                file=sys.stderr,
            )

        if match.field not in seen_fields:
            seen_fields.add(match.field)
            unique_fields.append(match.field)

    required_files: list[tuple[str, Path, bool]] = [
        ("skydot.dat.gz", args.data_dir / "skydot.dat", True),
        ("frames.dat.gz", args.data_dir / "frames.dat", True),
    ]
    for field in unique_fields:
        required_files.append(
            (
                f"id/skydotID_{field}.dat.gz",
                args.data_dir / f"skydotID_{field}.dat",
                True,
            )
        )

    for remote_relpath, dest_path, compressed in required_files:
        try:
            ensure_file(
                base_url,
                remote_relpath,
                dest_path,
                compressed=compressed,
                force=args.force,
                keep_gz=args.keep_gz,
                dry_run=args.dry_run,
            )
        except urllib.error.HTTPError as exc:
            if exc.code == 404 and remote_relpath.startswith("id/skydotID_"):
                missing_name = Path(remote_relpath).name
                print(
                    f"Error: {missing_name} was not found (HTTP 404) in the VizieR "
                    f"II/287 id/ archive. Some fields listed in fields.dat "
                    f"(such as 050a-058a and 052d) have no observation file in id/.",
                    file=sys.stderr,
                )
            else:
                print(
                    f"Error downloading {remote_relpath}: HTTP {exc.code} {exc.reason}",
                    file=sys.stderr,
                )
            return 1
        except (urllib.error.URLError, OSError, EOFError) as exc:
            print(f"Error processing {remote_relpath}: {exc}", file=sys.stderr)
            return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
