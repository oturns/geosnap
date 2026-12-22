#!/usr/bin/env python
"""Rebuild the published ``census/acs`` tables from raw ACS estimates.

The tables served by ``DataStore.acs()`` are the geosnap codebook applied to a
wide table of raw ACS estimates. When the codebook changes -- a corrected
formula, a renamed variable -- every published vintage has to be regenerated,
which is what this script does.

Raw inputs are read from a local copy of the ``demographic_profile`` tree when
one is given (``--local-raw-root``, e.g.
``~/Dropbox/projects/geosnap_data/demographic_profile``) and fetched from S3 only
for vintages missing there.

Raw inputs come from three places, depending on the vintage:

* 2022 and later: built from the ACS5 API by ``tools/build_acs5_api.py``, read
  from ``--raw-dir``.
* 2020-2021: the consolidated ``acs_demographic_profile_{year}_{level}.parquet``
  published under ``census/demographic_profile/{year}/`` on S3.
* 2012-2019: the per-subject layer files (``..._X01_AGE_AND_SEX_...``) from the
  same prefix, joined on GEOID the way ``convert_census_gdb`` joined the
  geodatabase layers they were dumped from.

Only the raw columns the codebook references are read, so a vintage costs a few
hundred columns of I/O rather than the ~18k columns the raw tables carry.
"""

import argparse
import json
import pathlib
import re
import warnings

import geopandas as gpd
import pandas as pd
import pyarrow.parquet as pq

from geosnap.io.util import _normalize_relation, _process_columns, process_acs

# The language tables moved from B16001 to C16001 in 2016, and B16001 stopped
# being tabulated below the state level, so the codebook names the current
# (C16001) table. For the vintages that predate it, fall back to the B16001
# equivalents rather than leaving four years of the series empty. The two
# tabulations are close but not identical (~0.2% apart where both exist), so
# the fallback is a continuity measure, not an exact substitution.
_B16001_LIMITED_ENGLISH = "+".join(
    f"B16001_{n:03d}E" for n in range(5, 120, 3)
)
LEGACY_LANGUAGE_RELATIONS = {
    "n_age_5_older": "B16001_001E",
    "n_other_language": "B16001_001E - B16001_002E",
    "n_limited_english": _B16001_LIMITED_ENGLISH,
}

# Census renumbers the columns of some tables. The codebook carries the codes of
# the current vintages (2022 on); these are the codes for earlier ones, as
# (first year, last year, relations). Checked against the table labels for every
# year and against the LTDB for 2012 and 2019.
VINTAGE_RELATIONS = [
    # "Asian alone by selected groups" was B02006 until 2014
    (2012, 2014, {"n_asian_indian_persons": "B02006_002E"}),
    (
        2015,
        2021,
        {
            "n_asian_indian_persons": "B02015_002E",
            "n_chinese_persons": "B02015_007E+B02015_020E",
            "n_filipino_persons": "B02015_008E",
            "n_japanese_persons": "B02015_011E",
            "n_korean_persons": "B02015_012E",
            "n_vietnamese_persons": "B02018_022E",
        },
    ),
    # Some columns of the 2017 geodatabase hold their neighbors' values: B02018
    # sits three columns early, and per capita income is under B19216_010E
    (
        2017,
        2017,
        {"n_vietnamese_persons": "B02018_019E", "per_capita_income": "B19216_010E"},
    ),
    (2012, 2012, {"n_russian_born_pop": "B05006_040E"}),
    (2013, 2018, {"n_russian_born_pop": "B05006_041E"}),
    (
        2012,
        2018,
        {
            "n_irish_born_pop": "B05006_008E",
            "n_scandinavian_born_pop": "B05006_009E+B05006_010E+B05006_011E+B05006_012E",
            # No table asks about the past ten years, only the decade of arrival.
            # Like the LTDB: 2000 to 2009 in 2012, 2010 or later in 2019.
            "n_recent_immigrant_pop": "B05005_007E",
        },
    ),
    # 2019 lists Ireland before Denmark; from 2020 it is the other way around
    (
        2019,
        2019,
        {
            "n_irish_born_pop": "B05006_004E",
            "n_scandinavian_born_pop": "B05006_005E+B05006_006E+B05006_007E+B05006_012E",
        },
    ),
]


def vintage_relations(year):
    """Codebook relations that differ from the current ones in ``year``."""
    relations = {}
    for first, last, changed in VINTAGE_RELATIONS:
        if first <= int(year) <= last:
            relations.update(changed)
    return relations

BUCKET = "spatial-ucr"
PROFILE_PREFIX = f"{BUCKET}/census/demographic_profile"
ACS_PREFIX = f"{BUCKET}/census/acs"
# vintages whose raw estimates were never published as a single wide table
LAYER_YEARS = range(2012, 2020)
CONSOLIDATED_YEARS = range(2020, 2022)


def codebook_columns():
    """Raw ACS column names referenced by any codebook relation."""
    codebook = pd.read_csv(
        pathlib.Path(__file__).resolve().parents[1] / "geosnap" / "io" / "variables.csv"
    )
    relations = [_normalize_relation(r) for r in codebook["acs"].dropna()]
    relations += list(LEGACY_LANGUAGE_RELATIONS.values())
    for _, _, changed in VINTAGE_RELATIONS:
        relations += list(changed.values())
    return set(_process_columns(relations))


def _read_projected(handle, columns, geometry=False):
    """Read only ``columns`` (those that exist) from a parquet file."""
    parquet = pq.ParquetFile(handle)
    names = parquet.schema_arrow.names
    present = [c for c in names if c in columns]
    if not present:
        return None
    # GEOID is stored as the index in these files, and pyarrow only restores an
    # index it was asked to read -- omit it and every row silently keys on a
    # RangeIndex instead
    extra = ["GEOID"] + (["geometry"] if geometry else [])
    present += [c for c in extra if c in names and c not in present]
    frame = parquet.read(columns=present).to_pandas()
    if "GEOID" in frame.columns:
        frame = frame.set_index("GEOID")
    if geometry and "geometry" in frame.columns:
        # reading through pyarrow skips geopandas' metadata handling, so the CRS
        # has to be carried over by hand or the output is written without one
        geo = json.loads((parquet.metadata.metadata or {}).get(b"geo", b"{}"))
        crs = geo.get("columns", {}).get("geometry", {}).get("crs") or "EPSG:4269"
        frame = gpd.GeoDataFrame(
            frame, geometry=gpd.GeoSeries.from_wkb(frame["geometry"])
            if frame["geometry"].dtype == object
            else frame["geometry"],
        ).set_crs(crs, allow_override=True)
    return frame


def _read_boundaries(handle):
    """Read a boundary layer as a GeoDataFrame keyed on GEOID.

    The published layers are not uniform: the 2012 tract file had the ACS
    variable renamer applied to its geometry columns too, leaving the geometry
    under ``g_0omE`` while the file's geo metadata still names ``geometry``,
    which geopandas refuses to open. Take the geometry column from the metadata
    itself and decode the WKB directly.
    """
    parquet = pq.ParquetFile(handle)
    metadata = parquet.metadata.metadata or {}
    geo = json.loads(metadata[b"geo"]) if b"geo" in metadata else {}
    columns = geo.get("columns", {})
    names = parquet.schema_arrow.names
    column = next((c for c in columns if c in names), None)
    if column is None:
        column = "geometry" if "geometry" in names else None
    if column is None:
        raise RuntimeError("boundary layer has no geometry column")

    wanted = [column] + (["GEOID"] if "GEOID" in names else [])
    frame = parquet.read(columns=wanted).to_pandas()
    if "GEOID" in frame.columns:
        frame = frame.set_index("GEOID")
    crs = columns.get(column, {}).get("crs") or "EPSG:4269"
    geometry = gpd.GeoSeries.from_wkb(frame[column], crs=crs)
    return gpd.GeoDataFrame({"geometry": geometry}, index=frame.index, crs=crs)


class _Source:
    """File access for one vintage: a local directory if present, else S3."""

    def __init__(self, year, local_roots, fs):
        self.fs = fs
        self.local = None
        for root in local_roots or []:
            candidate = pathlib.Path(root).expanduser() / str(year)
            if candidate.is_dir():
                self.local = candidate
                break
        self.prefix = f"{PROFILE_PREFIX}/{year}"

    @property
    def kind(self):
        return "local" if self.local else "s3"

    def ls(self):
        if self.local:
            return [str(p) for p in sorted(self.local.glob("*.parquet"))]
        return self.fs.ls(self.prefix)

    def open(self, key):
        if self.local:
            return open(key, "rb")
        return self.fs.open(key)

    def find(self, name):
        """Return the key for ``name`` if this source has it."""
        for key in self.ls():
            if pathlib.Path(key).name == name:
                return key
        return None


def _strip_geoid_prefix(index):
    """``14000US01001020100`` -> ``01001020100`` (tracts), ``15000US`` for bgs."""
    return index.astype(str).str.replace(r"^\d+US", "", regex=True)


def load_raw(year, level, raw_dir, fs, columns, local_root=None):
    """Return the wide raw-estimate table for ``year``/``level``.

    ``level`` is the S3 slug (``tract`` or ``bg``).
    """
    year = int(year)
    local_level = {"tract": "tract", "bg": "blockgroup"}[level]

    if year not in LAYER_YEARS and year not in CONSOLIDATED_YEARS:
        path = pathlib.Path(
            raw_dir, f"acs_demographic_profile_{year}_{local_level}.parquet"
        )
        if not path.exists():
            raise FileNotFoundError(
                f"No raw table for {year} {level} at {path}. Build it first with "
                "tools/build_acs5_api.py."
            )
        with path.open("rb") as f:
            return _read_projected(f, columns, geometry=True)

    source = _Source(year, local_root, fs)
    print(f"  reading {source.kind} raw data")

    if year in CONSOLIDATED_YEARS:
        name = f"acs_demographic_profile_{year}_{level}.parquet"
        key = source.find(name)
        handle = source.open(key) if key else fs.open(f"{PROFILE_PREFIX}/{year}/{name}")
        with handle as f:
            return _read_projected(f, columns, geometry=True)

    # per-layer files: every X* layer holds estimates keyed on a prefixed GEOID,
    # and the one layer with an "ACS_" name holds the boundaries
    keys = [k for k in source.ls() if k.endswith(f"_{level}.parquet")]
    geom_keys = [k for k in keys if re.search(r"ACS[_0-9]", pathlib.Path(k).name)]
    layer_keys = [k for k in keys if k not in geom_keys]

    frames = []
    for key in sorted(layer_keys):
        with source.open(key) as f:
            frame = _read_projected(f, columns)
        if frame is None or not len(frame.columns):
            continue
        frame.index = _strip_geoid_prefix(frame.index)
        frames.append(frame.loc[~frame.index.duplicated()])
    if not frames:
        raise RuntimeError(f"no layer files with codebook columns for {year} {level}")

    estimates = pd.concat(frames, axis=1)

    if not geom_keys:
        raise RuntimeError(f"no boundary layer found for {year} {level}")
    with source.open(sorted(geom_keys)[0]) as f:
        geoms = _read_boundaries(f)
    geoms.index = _strip_geoid_prefix(geoms.index)
    geoms = geoms.loc[~geoms.index.duplicated()]

    # The boundary layer defines the geography universe. Some layer files are
    # mislabeled -- 2012's ancestry, foreign-born and place-of-birth "bg" files
    # actually hold tract rows -- and unioning those in would add 74k phantom
    # rows to a block-group table.
    merged = geoms.join(estimates, how="left")
    # ...and geographies the estimate layers never covered are dropped: 2017's
    # boundary layer carries 132 more tracts (407 more block groups) than its
    # estimate layers do, and the published tables follow the estimate universe.
    merged = merged.loc[merged.index.isin(estimates.index)]
    return gpd.GeoDataFrame(merged, geometry="geometry", crs=geoms.crs)


def rebuild(year, level, raw_dir, output_dir, fs, columns, local_root=None):
    raw = load_raw(year, level, raw_dir, fs, columns, local_root=local_root)
    raw = raw.reset_index().rename(columns={"index": "GEOID"})
    overrides = vintage_relations(year)
    if "C16001_001E" not in raw.columns and "B16001_001E" in raw.columns:
        overrides.update(LEGACY_LANGUAGE_RELATIONS)
        print("  using pre-2016 B16001 language tables")
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        out = process_acs(raw, overrides=overrides)
        for w in caught:
            print(f"  {w.message}")
    # Variables whose source tables are not tabulated for this geography come
    # out entirely null (26 of them at block-group level in 2012); the published
    # tables drop those rather than carrying empty columns.
    values = out.drop(columns="geometry", errors="ignore")
    empty = [c for c in values.columns if values[c].isna().all()]
    if empty:
        out = out.drop(columns=empty)
        print(f"  dropped {len(empty)} all-null column(s)")

    # the published tables carry GEOID as the index, not a column; keep the
    # layout identical so consumers see no schema change
    path = pathlib.Path(output_dir, f"acs_{year}_{level}.parquet")
    out.to_parquet(path)
    print(f"  wrote {path} {out.shape}")
    return path


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--years", nargs="+", required=True)
    parser.add_argument("--levels", nargs="+", default=["tract", "bg"], choices=["tract", "bg"])
    parser.add_argument("--raw-dir", default=".", help="where locally built raw tables live")
    parser.add_argument("--output-dir", default=".")
    parser.add_argument(
        "--local-raw-root",
        nargs="*",
        default=[],
        help=(
            "local copies of the demographic_profile tree (one directory per "
            "vintage), searched in order; vintages absent from all of them are "
            "read from S3"
        ),
    )
    return parser.parse_args()


def main():
    import s3fs

    args = parse_args()
    outdir = pathlib.Path(args.output_dir)
    outdir.mkdir(parents=True, exist_ok=True)
    fs = s3fs.S3FileSystem(anon=True)
    columns = codebook_columns()
    print(f"codebook references {len(columns)} raw ACS columns")

    for year in args.years:
        for level in args.levels:
            print(f"Rebuilding acs_{year}_{level}")
            rebuild(
                year, level, args.raw_dir, outdir, fs, columns,
                local_root=args.local_raw_root,
            )


if __name__ == "__main__":
    main()
