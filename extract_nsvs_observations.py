#!/usr/bin/env python3

from __future__ import annotations

import argparse
from functools import lru_cache
import linecache
from pathlib import Path
import sys

import astropy.units as u
from astropy.coordinates import EarthLocation, SkyCoord
from astropy.time import Time
from astropy.utils import iers

from download_nsvs_data_files import FieldRange, find_field_for_id, parse_fields_lines


DATA_DIR = Path("data")
OUTPUT_DIR = Path("output")
FIELDS_PATH = DATA_DIR / "fields.dat"
SKYDOT_PATH = DATA_DIR / "skydot.dat"
FRAMES_PATH = DATA_DIR / "frames.dat"

OBSERVATORY = EarthLocation.from_geodetic(
    lon=-(106 + 15 / 60 + 13 / 3600) * u.deg,
    lat=(35 + 52 / 60 + 9 / 3600) * u.deg,
    height=2300 * u.m,
)

HEADER = (
    "JD_UTC,HJD_UTC,BJD_TDB,Object,Frame,oRA,oDE,magcorr,e_magcorr,Flags,ExpTime"
)
ALLOWED_MEASUREMENT_FLAGS = {0, 2}
ALLOWED_EXPOSURE_TIMES = {20.0, 80.0}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Extract NSVS observations for one or more object IDs, keep only "
            "20 and 80 second exposures with measurement Flags in {0, 2}, "
            "prepend JD_UTC, HJD_UTC, and BJD_TDB, and append ExpTime to each "
            "comma-delimited output row."
        )
    )
    parser.add_argument("ids", nargs="+", type=int, help="NSVS object ID(s)")
    return parser.parse_args()


def get_object_coord(object_id: int) -> SkyCoord:
    line = linecache.getline(str(SKYDOT_PATH), object_id)
    if not line:
        raise ValueError(f"Object ID {object_id} is outside {SKYDOT_PATH}")

    fields = line.split()
    if len(fields) < 4:
        raise ValueError(f"Malformed skydot row for object ID {object_id}: {line!r}")

    ra_deg = float(fields[0])
    dec_deg = float(fields[2])
    return SkyCoord(ra=ra_deg * u.deg, dec=dec_deg * u.deg)


def get_frame_info(frame_id: int) -> tuple[float, float]:
    line = linecache.getline(str(FRAMES_PATH), frame_id)
    if not line:
        raise ValueError(f"Frame ID {frame_id} is outside {FRAMES_PATH}")

    fields = line.split("|")
    if len(fields) < 7:
        raise ValueError(f"Malformed frame row for frame ID {frame_id}: {line!r}")

    jd_utc = 2400000.5 + float(fields[3].strip())
    exp_time = float(fields[6].strip())
    return jd_utc, exp_time


def format_observation_row(coord: SkyCoord, raw_row: str) -> str:
    fields = raw_row.split()
    if len(fields) != 7:
        raise ValueError(f"Malformed observation row: {raw_row!r}")

    object_id, frame_id, ora, ode, magcorr, e_magcorr, flags = fields
    jd_utc, exp_time = get_frame_info(int(frame_id))
    timestamp = Time(jd_utc, format="jd", scale="utc", location=OBSERVATORY)

    hjd_utc = (timestamp.utc + timestamp.light_travel_time(coord, kind="heliocentric")).jd
    bjd_tdb = (timestamp.tdb + timestamp.light_travel_time(coord, kind="barycentric")).jd

    return (
        f"{jd_utc:.5f},{hjd_utc:.8f},{bjd_tdb:.8f},"
        f"{object_id},{frame_id},{ora},{ode},"
        f"{int(magcorr) / 1000:.3f},{int(e_magcorr) / 1000:.3f},{flags},{exp_time:.1f}"
    )


@lru_cache(maxsize=1)
def load_field_ranges() -> list[FieldRange]:
    """Load NSVS field ID ranges from fields.dat."""
    if not FIELDS_PATH.exists():
        raise FileNotFoundError(
            f"Missing {FIELDS_PATH}. Run download_nsvs_data_files.py to fetch NSVS catalog files."
        )
    return parse_fields_lines(FIELDS_PATH.read_text(encoding="ascii").splitlines())


def get_observation_path(object_id: int) -> tuple[FieldRange, Path]:
    """Resolve the field range and observation file path for an NSVS object ID."""
    field_range = find_field_for_id(load_field_ranges(), object_id)
    obs_path = DATA_DIR / f"skydotID_{field_range.field}.dat"
    if not obs_path.exists():
        raise FileNotFoundError(
            f"Missing {obs_path} for NSVS {object_id} (field {field_range.field}). "
            f"Run: ./download_nsvs_data_files.py {object_id}"
        )
    return field_range, obs_path


def extract_rows_for_id(
    object_id: int, observation_path: Path | None = None
) -> list[str]:
    if observation_path is None:
        _, observation_path = get_observation_path(object_id)
    coord = get_object_coord(object_id)
    output_rows: list[str] = []

    with observation_path.open("r", encoding="ascii") as handle:
        for line in handle:
            if not line.startswith(f"{object_id:8d}"):
                continue
            fields = line.split()
            if len(fields) != 7:
                raise ValueError(f"Malformed observation row: {line!r}")
            _, frame_id, *_prefix, flags = fields
            _, exp_time = get_frame_info(int(frame_id))
            if exp_time not in ALLOWED_EXPOSURE_TIMES:
                continue
            if int(flags) not in ALLOWED_MEASUREMENT_FLAGS:
                continue
            output_rows.append(format_observation_row(coord, line))

    return output_rows


def write_output(object_id: int, rows: list[str]) -> Path:
    OUTPUT_DIR.mkdir(exist_ok=True)
    output_path = OUTPUT_DIR / f"NSVS_{object_id}_Observations.dat"
    contents = "\n".join([HEADER, *rows]) + "\n"
    output_path.write_text(contents, encoding="ascii")
    return output_path


def main() -> int:
    iers.conf.auto_download = False

    args = parse_args()
    for object_id in args.ids:
        try:
            field_range, observation_path = get_observation_path(object_id)
            coord = get_object_coord(object_id)
            print(
                f"NSVS {object_id} (field {field_range.field}, {observation_path}): "
                f"RA = {coord.ra.deg:.5f} deg "
                f"({coord.ra.to_string(unit=u.hourangle, sep=':', precision=2, pad=True)}), "
                f"Dec = {coord.dec.deg:+.5f} deg "
                f"({coord.dec.to_string(unit=u.deg, sep=':', precision=1, alwayssign=True, pad=True)})"
            )
            rows = extract_rows_for_id(object_id, observation_path)
        except (FileNotFoundError, ValueError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

        output_path = write_output(object_id, rows)
        print(f"Wrote {len(rows)} observations to {output_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
