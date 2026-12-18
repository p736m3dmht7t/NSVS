# NSVS Observation Downloader & Extractor

Tools for downloading Northern Sky Variability Survey (NSVS / SkyDOT, VizieR catalog [`II/287`](https://vizier.cfa.harvard.edu/ftp/cats/II/287/)) archive files and extracting filtered, time-corrected photometric observations for individual NSVS object IDs.

## Features

* **Automatic field resolution:** Maps 1-based NSVS object IDs to their survey field (`001a`–`161d`) using cumulative object counts in `data/fields.dat`.
* **Resumable archive downloads:** Streams and decompresses `fields.dat`, `skydot.dat`, `frames.dat`, and only the required `skydotID_<field>.dat` files from the CfA VizieR mirror using temporary `.part` files.
* **Filtered light-curve extraction:** Keeps only `20.0 s` and `80.0 s` exposures with measurement `Flags` in `{0, 2}`, converts magnitudes from millimagnitudes to magnitudes, and computes `JD_UTC`, `HJD_UTC`, and `BJD_TDB` for the ROTSE-I site in Los Alamos, New Mexico.

## Repository Layout

```text
.
├── download_nsvs_data_files.py   # Resolves fields and downloads/decompresses VizieR II/287 files
├── extract_nsvs_observations.py  # Extracts filtered, time-corrected observations per NSVS ID
├── data/                         # Local NSVS catalog, frame, and field observation files
│   ├── ReadMe                    # VizieR II/287 format documentation
│   └── fields.dat                # Survey field definitions (644 fields)
└── output/                       # Extracted CSV-formatted observation files
```

Large downloaded files (`data/skydot.dat`, `data/frames.dat`, `data/skydotID_*.dat`, and `.gz` archives) and extracted files under `output/` are ignored by `.gitignore`.

## Requirements

* **Python 3.9+**
* **`astropy`** (required by `extract_nsvs_observations.py`; `download_nsvs_data_files.py` uses only the Python standard library)

### Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install astropy
```

## Usage

Run both scripts from the repository root directory.

### 1. Download Required Data Files

Resolve the field(s) for one or more NSVS object IDs and download/decompress the needed files into `data/`:

```bash
./download_nsvs_data_files.py <NSVS_ID> [<NSVS_ID> ...]
```

For example:

```bash
./download_nsvs_data_files.py 1234567 7654321
```

#### Options

| Flag | Default | Description |
| --- | --- | --- |
| `--data-dir PATH` | `data` | Destination directory for downloaded and decompressed files |
| `--base-url URL` | `https://vizier.cfa.harvard.edu/ftp/cats/II/287/` | Base URL for the VizieR `II/287` archive |
| `--force` | `false` | Re-download files even if they already exist locally |
| `--keep-gz` | `false` | Keep `.gz` archives after decompression |
| `--dry-run` | `false` | Resolve fields and print planned actions without writing files |

> **Note:** On the first run, `skydot.dat.gz` (~399 MiB) and `frames.dat.gz` (~10 MiB) will be downloaded and decompressed if not already present. Existing non-empty files are skipped automatically on subsequent runs.

### 2. Extract Observations

Extract filtered observations for one or more NSVS object IDs (after their data files have been downloaded):

```bash
python3 extract_nsvs_observations.py <NSVS_ID> [<NSVS_ID> ...]
```

For each object ID, the script:
1. Looks up the J2000 centroid coordinates (`RA`, `Dec`) in `data/skydot.dat` and prints them in both decimal degrees and sexagesimal format.
2. Reads the matching `data/skydotID_<field>.dat` file and joins each measurement with `data/frames.dat`.
3. Keeps only rows with `ExpTime` in `{20.0, 80.0}` seconds and measurement `Flags` in `{0, 2}`.
4. Computes heliocentric (`HJD_UTC`) and barycentric (`BJD_TDB`) Julian dates using the Los Alamos ROTSE-I location (`106°15'13" W`, `35°52'09" N`, `2300 m` elevation; `iers.conf.auto_download` is disabled for offline reproducibility).
5. Writes a comma-delimited file to `output/NSVS_<NSVS_ID>_Observations.dat`.

## Output Format

Each file in `output/NSVS_<NSVS_ID>_Observations.dat` has the following columns:

| Column | Units / Format | Description |
| --- | --- | --- |
| `JD_UTC` | days (`%.5f`) | Julian Date (UTC), computed as `2400000.5 + MJD` from `frames.dat` |
| `HJD_UTC` | days (`%.8f`) | Heliocentric Julian Date (UTC) |
| `BJD_TDB` | days (`%.8f`) | Barycentric Julian Date (TDB) |
| `Object` | integer | NSVS object ID |
| `Frame` | integer | Frame ID (`1..184006`) |
| `oRA` | `1/32000 deg` | Right ascension offset from median centroid (`3.125e-6 deg` units) |
| `oDE` | `1/32000 deg` | Declination offset from median centroid (`3.125e-6 deg` units) |
| `magcorr` | mag (`%.3f`) | Corrected unfiltered ROTSE-I magnitude (converted from `mmag`) |
| `e_magcorr` | mag (`%.3f`) | Magnitude uncertainty (converted from `mmag`) |
| `Flags` | integer | Measurement quality flag (filtered to `0` or `2`) |
| `ExpTime` | seconds (`%.1f`) | Frame exposure time (filtered to `20.0` or `80.0`) |

## Known Archive Caveats

Per `data/ReadMe` and the VizieR `II/287` archive:
* Field `104a` (`skydotID_104a.dat.gz`) is marked **incomplete**; `download_nsvs_data_files.py` prints a warning when an ID resolves to this field.
* A small number of fields listed in `fields.dat` (such as `050a`–`058a` and `052d`) have no corresponding observation archive in `id/` and will return HTTP 404.

## Data Source & Acknowledgment

Data are retrieved from VizieR Catalog [`II/287`](https://vizier.cfa.harvard.edu/ftp/cats/II/287/) (*Northern Sky Variability Survey: Public Data Release*, Woźniak et al. 2004, *AJ*, 127, 2436, [`2004AJ....127.2436W`](https://ui.adsabs.harvard.edu/abs/2004AJ....127.2436W/abstract)).

If you use NSVS data in published work, please include the official acknowledgment from `data/ReadMe`:

> This publication makes use of the data from the Northern Sky Variability Survey created jointly by the Los Alamos National Laboratory and University of Michigan. The NSVS was funded by the Department of Energy, the National Aeronautics and Space Administration, and the National Science Foundation.

## License

This project is licensed under the [MIT License](LICENSE).
