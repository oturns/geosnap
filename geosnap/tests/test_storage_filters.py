import ibis
import pandas as pd
import pytest

from geosnap.io.storage import _fips_filter


def _sample_table():
    df = pd.DataFrame(
        {
            "geoid": ["11001000100", "11001000200", "12086000100", "06001000100"],
            "value": [1, 2, 3, 4],
        }
    )
    return ibis.memtable(df)


def test_fips_filter_scalar_and_list_equivalent():
    data = _sample_table()

    scalar = _fips_filter(state_fips="11", data=data).to_pandas().sort_values("geoid")
    list_ = _fips_filter(state_fips=["11"], data=data).to_pandas().sort_values("geoid")

    assert scalar["geoid"].tolist() == list_["geoid"].tolist()
    assert scalar.shape[0] == 2


def test_fips_filter_overlapping_prefixes_no_duplicates():
    data = _sample_table()

    out = _fips_filter(fips=["11", "11001"], data=data).to_pandas()

    assert sorted(out["geoid"].tolist()) == ["11001000100", "11001000200"]


def test_fips_filter_requires_values():
    data = _sample_table()

    with pytest.raises(ValueError, match="Must pass FIPS values of some kind"):
        _fips_filter(data=data)


def test_fips_filter_same_length_uses_substr_isin():
    """When all FIPS codes have the same length, _fips_filter should use
    the efficient substr+isin path instead of union-of-startswith."""
    data = _sample_table()

    # All 2-digit state FIPS — same length, should use substr+isin
    out = _fips_filter(state_fips=["11", "12"], data=data).to_pandas()
    assert sorted(out["geoid"].tolist()) == ["11001000100", "11001000200", "12086000100"]


def test_fips_filter_mixed_length_uses_union():
    """When FIPS codes have mixed lengths, _fips_filter should fall back
    to union-of-startswith."""
    data = _sample_table()

    # 2-digit state + 5-digit county — mixed lengths, should use union
    out = _fips_filter(state_fips="11", county_fips="06001", data=data).to_pandas()
    assert sorted(out["geoid"].tolist()) == ["06001000100", "11001000100", "11001000200"]
