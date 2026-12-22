"""Unit tests for the ACS5 demographic-profile builder in geosnap.io.util.

These cover the pure (network-free) logic that previously produced duplicate
columns and crashed at assembly: estimate-column detection, API-key redaction,
and the chunk-assembly step. Assembly is exercised with synthetic chunks in
both the current lean format and the older "fat" format (carrying NAME/GEO_ID/
margins/annotations) to guard against regressions in either.
"""

import json
import pathlib

import pandas as pd
import pytest

from geosnap.io import util as _util
from geosnap.io.util import (
    Acs5RequestError,
    StateLevelTooLargeError,
    _assemble_acs5_chunks,
    _deduplicate_columns,
    _download_acs5_chunk,
    _is_estimate_column,
    _load_acs5_states,
    _load_acs5_variable_groups,
    _redact_key,
)


def test_is_estimate_column():
    assert _is_estimate_column("B19013_001E")
    assert _is_estimate_column("C24010_073E")
    # margins, annotations, and identifiers are not estimates
    assert not _is_estimate_column("B19013_001M")
    assert not _is_estimate_column("B19013_001EA")
    assert not _is_estimate_column("B19013_001MA")
    assert not _is_estimate_column("NAME")
    assert not _is_estimate_column("GEO_ID")
    assert not _is_estimate_column("state")
    assert not _is_estimate_column("E")


def test_redact_key():
    url = "https://api.census.gov/data/2021/acs/acs5?get=group(B01001)&key=SECRET&for=tract:*"
    redacted = _redact_key(url)
    assert "SECRET" not in redacted
    assert "key=***" in redacted


def test_deduplicate_columns():
    assert _deduplicate_columns(["a", "b", "a", "a"]) == ["a", "b", "a_1", "a_2"]


def _write_fat_chunk(path, geoids, group, values, extra_null_line=None):
    """Write a chunk in the legacy fat format (NAME/GEO_ID/margins/annotations)."""
    data = {
        "NAME": [f"Tract {g}" for g in geoids],
        f"{group}_001E": values,
        f"{group}_001EA": [None] * len(geoids),
        f"{group}_001M": [10] * len(geoids),
        f"{group}_001MA": [None] * len(geoids),
        "GEO_ID": [f"1400000US{g}" for g in geoids],
        "NAME_1": [f"Tract {g}" for g in geoids],
        "state": [g[:2] for g in geoids],
        "county": [g[2:5] for g in geoids],
        "tract": [g[5:] for g in geoids],
        "geoid": list(geoids),
    }
    if extra_null_line:
        # a second estimate line that is null in every row (e.g. a table not
        # tabulated for this geography) -- must be dropped at assembly
        data[f"{group}_{extra_null_line}E"] = [None] * len(geoids)
    pd.DataFrame(data).to_parquet(path)


def test_assemble_drops_identifiers_and_dedupes(tmp_path):
    chunk_dir = tmp_path / "chunks"
    chunk_dir.mkdir()

    # two groups across two states, legacy fat format
    _write_fat_chunk(chunk_dir / "tract_01_B19013.parquet",
                     ["01001020100", "01001020200"], "B19013", [50000, 60000])
    _write_fat_chunk(chunk_dir / "tract_06_B19013.parquet",
                     ["06001040100"], "B19013", [90000])
    _write_fat_chunk(chunk_dir / "tract_01_B25077.parquet",
                     ["01001020100", "01001020200"], "B25077", [150000, 175000])
    _write_fat_chunk(chunk_dir / "tract_06_B25077.parquet",
                     ["06001040100"], "B25077", [450000])

    out = _assemble_acs5_chunks("tract", "2021", chunk_dir, tmp_path)
    df = pd.read_parquet(out)

    # no duplicate columns, and none of the identifier junk leaks through
    assert not df.columns.duplicated().any()
    for junk in ("NAME", "NAME_1", "GEO_ID", "state", "county", "tract"):
        assert junk not in df.columns

    # GEOID is the key, estimates are numeric, all states present
    assert "GEOID" in df.columns
    assert set(df["GEOID"]) == {"01001020100", "01001020200", "06001040100"}
    assert {"B19013_001E", "B25077_001E"}.issubset(df.columns)
    assert pd.api.types.is_numeric_dtype(df["B19013_001E"])
    row = df.set_index("GEOID").loc["06001040100"]
    assert row["B19013_001E"] == 90000
    assert row["B25077_001E"] == 450000


def test_assemble_drops_all_null_columns(tmp_path):
    chunk_dir = tmp_path / "chunks"
    chunk_dir.mkdir()
    _write_fat_chunk(chunk_dir / "tract_01_B19013.parquet",
                     ["01001020100"], "B19013", [50000], extra_null_line="002")

    out = _assemble_acs5_chunks("tract", "2021", chunk_dir, tmp_path)
    df = pd.read_parquet(out)

    # the estimate line that was null in every row must be dropped
    assert "B19013_001E" in df.columns
    assert "B19013_002E" not in df.columns


def test_assemble_lean_chunks(tmp_path):
    """The current download format is geoid + estimate columns only."""
    chunk_dir = tmp_path / "chunks"
    chunk_dir.mkdir()
    pd.DataFrame(
        {"geoid": ["01001020100", "01001020200"], "B19013_001E": [50000, 60000]}
    ).to_parquet(chunk_dir / "tract_01_B19013.parquet")

    out = _assemble_acs5_chunks("tract", "2021", chunk_dir, tmp_path)
    df = pd.read_parquet(out)
    assert list(df.columns) == ["GEOID", "B19013_001E"]
    assert not df.columns.duplicated().any()


def test_assemble_requires_chunks(tmp_path):
    chunk_dir = tmp_path / "chunks"
    chunk_dir.mkdir()
    with pytest.raises(RuntimeError, match="No chunk files"):
        _assemble_acs5_chunks("tract", "2021", chunk_dir, tmp_path)


def test_assemble_joins_geometry(tmp_path):
    """When a geometry frame is passed, the output is a GeoDataFrame on GEOID."""
    gpd = pytest.importorskip("geopandas")
    from shapely.geometry import box

    chunk_dir = tmp_path / "chunks"
    chunk_dir.mkdir()
    pd.DataFrame(
        {"geoid": ["01001020100", "01001020200"], "B19013_001E": [50000, 60000]}
    ).to_parquet(chunk_dir / "tract_01_B19013.parquet")

    geom = gpd.GeoDataFrame(
        {
            "GEOID": ["01001020100", "01001020200"],
            "STATEFP": ["01", "01"],
            "geometry": [box(0, 0, 1, 1), box(1, 1, 2, 2)],
        },
        geometry="geometry",
        crs="EPSG:4269",
    )

    out = _assemble_acs5_chunks("tract", "2021", chunk_dir, tmp_path, geometry=geom)
    gdf = gpd.read_parquet(out)
    assert isinstance(gdf, gpd.GeoDataFrame)
    assert gdf.crs == "EPSG:4269"
    assert "geometry" in gdf.columns
    assert gdf.geometry.isna().sum() == 0
    assert {"GEOID", "STATEFP", "B19013_001E"}.issubset(gdf.columns)
    assert len(gdf) == 2


def _write_variables(tmp_path, variables):
    """Write a minimal ACS5 variables.json cache file for ``_load_acs5_variable_groups``."""
    path = tmp_path / "acs5_variables_2023.json"
    path.write_text(json.dumps({"variables": variables}))
    return tmp_path


def test_variable_groups_keeps_only_detail_tables(tmp_path):
    cache = _write_variables(
        tmp_path,
        {
            "B01001_001E": {"group": "B01001"},
            "B01001_001M": {"group": "B01001"},
            "C24010_073E": {"group": "C24010"},
            "B01001A_001E": {"group": "B01001A"},
            "B07001PR_001E": {"group": "B07001PR"},
            # the B99xxxx allocation tables carry six digits, not five
            "B992512_003E": {"group": "B992512"},
            # not real tables: metadata junk that costs one 400 per state
            "NAME": {"group": "N/A"},
            "GEO_ID": {"group": "B01001,B01002,B01003"},
            # profile tables live on a different endpoint
            "DP02_0001E": {"group": "DP02"},
            # predicate-only variables cannot be requested
            "B01001_001EA": {"group": "B01001", "predicateOnly": True},
        },
    )
    groups = _load_acs5_variable_groups("2023", cache)
    assert set(groups) == {"B01001", "C24010", "B01001A", "B07001PR", "B992512"}
    assert groups["B01001"] == ["B01001_001E", "B01001_001M"]


def test_load_acs5_states_uses_api_and_caches(tmp_path, monkeypatch):
    calls = []

    def fake_request(year, params, **kwargs):
        calls.append(params)
        return [["NAME", "state"], ["Alabama", "01"], ["Puerto Rico", "72"]]

    monkeypatch.setattr(_util, "_acs5_request", fake_request)
    assert _load_acs5_states("2023", tmp_path) == ["01", "72"]
    # second call is served from the cache file, not the API
    assert _load_acs5_states("2023", tmp_path) == ["01", "72"]
    assert len(calls) == 1


def test_load_acs5_states_falls_back_to_local_table(tmp_path, monkeypatch):
    def boom(year, params, **kwargs):
        raise Acs5RequestError("no network")

    monkeypatch.setattr(_util, "_acs5_request", boom)
    with pytest.warns(UserWarning):
        states = _load_acs5_states("2023", tmp_path)
    # legacy/territory codes the ACS does not publish are filtered out
    assert "01" in states and "72" in states
    assert not {"60", "66", "69", "74", "78"} & set(states)


@pytest.mark.parametrize("code", [None, 500, 502, 503, 504, 413, 414])
def test_state_level_request_falls_back_on_size_and_timeout(monkeypatch, tmp_path, code):
    """A whole-state request that times out or 5xxs must be retried by county."""

    def fail(year, params, **kwargs):
        raise Acs5RequestError("boom", code=code, body="")

    monkeypatch.setattr(_util, "_acs5_request", fail)
    with pytest.raises(StateLevelTooLargeError):
        _download_acs5_chunk(
            "2023", "blockgroup", "06", None, "B25010",
            tmp_path / "chunk.parquet", state_level=True,
        )


def test_client_error_is_not_mistaken_for_a_size_problem(monkeypatch, tmp_path):
    def fail(year, params, **kwargs):
        raise Acs5RequestError("bad request", code=400, body="error: invalid key")

    monkeypatch.setattr(_util, "_acs5_request", fail)
    with pytest.raises(Acs5RequestError):
        _download_acs5_chunk(
            "2023", "tract", "06", None, "B25010",
            tmp_path / "chunk.parquet", state_level=True,
        )


def _raw_frame():
    """A minimal raw ACS frame with the columns a few codebook variables need."""
    import geopandas as gpd
    from shapely.geometry import Point

    return gpd.GeoDataFrame(
        {
            "GEOID": ["01001020100", "01001020200"],
            "B01003_001E": [1000.0, 2000.0],          # n_total_pop
            "B25002_001E": [400.0, 500.0],            # n_total_housing_units
            "B25002_002E": [320.0, 400.0],            # n_occupied_housing_units
            "B25003_002E": [250.0, 300.0],            # n_owner_occupied_housing_units
            "B23001_007E": [10.0, 20.0],              # a term of n_employed_over_16
            "B23001_014E": [5.0, 6.0],                # another term
            "geometry": [Point(0, 0), Point(1, 1)],
        },
        geometry="geometry",
        crs="EPSG:4269",
    )


def test_process_acs_computes_counts_and_rates():
    from geosnap.io.util import process_acs

    with pytest.warns(UserWarning):  # most codebook inputs are absent here
        out = process_acs(_raw_frame())
    assert out.index.name == "GEOID"
    assert out.crs == "EPSG:4269"
    assert out["n_total_pop"].tolist() == [1000, 2000]
    # the homeownership rate: owner-occupied over *occupied* units
    assert out["p_owner_occupied_units"].tolist() == [78.125, 75.0]


def test_process_acs_keeps_components_of_summed_relations():
    """Summed relations need every term kept, not just whole-relation columns."""
    from geosnap.io.util import process_acs

    with pytest.warns(UserWarning):
        out = process_acs(_raw_frame())
    # n_employed_over_16 sums ~20 B23001 lines; only two are present here, and
    # the rest are absent, so the eval falls over -- what must not happen is the
    # terms being dropped before evaluation
    assert "B23001_007E" not in out.columns
    assert out.columns.is_unique


def test_process_acs_overrides_replace_codebook_relations():
    from geosnap.io.util import process_acs

    raw = _raw_frame()
    with pytest.warns(UserWarning):
        out = process_acs(raw, overrides={"n_total_pop": "B25002_001E"})
    assert out["n_total_pop"].tolist() == [400, 500]


def test_process_acs_without_geometry_returns_dataframe():
    from geosnap.io.util import process_acs

    raw = _raw_frame().drop(columns="geometry")
    with pytest.warns(UserWarning):
        out = process_acs(pd.DataFrame(raw))
    assert "geometry" not in out.columns
    assert out["n_total_pop"].tolist() == [1000, 2000]


def test_download_file_rejects_non_zip_body(tmp_path, monkeypatch):
    """A 200 carrying an HTML rejection page must not be cached as a zip."""
    import io

    from geosnap.io import util

    monkeypatch.setattr(
        util, "urlopen",
        lambda url, timeout=None: io.BytesIO(b"<html>Request Rejected</html>"),
    )
    dest = tmp_path / "tl_2024_38_tract.zip"
    with pytest.raises(RuntimeError, match="failed to download"):
        util._download_file("https://example.test/x.zip", dest, max_retries=2, backoff=0)
    assert not dest.exists()
    assert not dest.with_suffix(".zip.part").exists()


def test_tiger_geometry_fails_rather_than_dropping_a_state(tmp_path, monkeypatch):
    """An unreadable state stops the build and leaves no partial national cache."""
    from geosnap.io import util

    def fake_download(url, dest, timeout=120):
        pathlib.Path(dest).write_bytes(b"<html>Request Rejected</html>")
        return dest

    monkeypatch.setattr(util, "_download_file", fake_download)
    with pytest.raises(RuntimeError, match="could not be read for 1 state"):
        util._load_tiger_geometry("2024", "tract", ["38"], tmp_path, workers=1)
    assert not (tmp_path / "tiger_tract_2024.parquet").exists()


def test_clean_acs5_estimates_masks_api_sentinels():
    from geosnap.io.util import _clean_acs5_estimates

    raw = pd.DataFrame(
        {
            "B19013_001E": ["-666666666", "52000", "0"],
            "B25077_001E": [-999999999, -888888888, 250000],
        }
    )
    out = _clean_acs5_estimates(raw)
    assert (out.dtypes == "float64").all()
    assert out["B19013_001E"].isna().tolist() == [True, False, False]
    assert out["B19013_001E"].iloc[2] == 0  # a real zero is not a sentinel
    assert out["B25077_001E"].isna().tolist() == [True, True, False]


def test_assemble_turns_sentinels_into_nulls_and_drops_emptied_columns(tmp_path):
    from geosnap.io.util import _assemble_acs5_chunks

    chunks = tmp_path / "chunks"
    chunks.mkdir()
    pd.DataFrame(
        {
            "geoid": ["01001020100", "01001020200"],
            "B19013_001E": ["-666666666", "61000"],
            "B99999_001E": ["-666666666", "-999999999"],  # nothing real in it
        }
    ).to_parquet(chunks / "tract_01_B19013.parquet")
    out = pd.read_parquet(_assemble_acs5_chunks("tract", "2024", chunks, tmp_path))
    assert out["B19013_001E"].isna().tolist() == [True, False]
    assert "B99999_001E" not in out.columns


def test_process_acs_treats_sentinels_as_missing():
    from geosnap.io.util import process_acs

    codebook = pd.read_csv(
        pathlib.Path(__file__).resolve().parents[1] / "io" / "variables.csv"
    )
    income = codebook.loc[codebook["acs"] == "B19013_001E", "variable"].iloc[0]
    raw = _raw_frame()
    raw["B19013_001E"] = [-666666666, 61000]
    with pytest.warns(UserWarning):
        out = process_acs(raw)
    assert out[income].isna().tolist() == [True, False]
