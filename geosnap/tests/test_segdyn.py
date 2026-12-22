import numpy as np
from numpy.testing import assert_array_almost_equal
from segregation.singlegroup import Entropy

from geosnap import DataStore
from geosnap.analyze.segdyn import *
from geosnap.io import get_census

reno = get_census(msa_fips="39900", datastore=DataStore())
groups = [
    "n_nonhisp_black_persons",
    "n_nonhisp_white_persons",
    "n_hispanic_persons",
    "n_asian_persons",
]
gdf = reno.to_crs(reno.estimate_utm_crs())
gdf = gdf.fillna(0)


def _assert_indices(df, expected):
    """Compare by index name, so indices added to `segregation` don't break tests."""
    assert_array_almost_equal(
        df.loc[list(expected)].values, np.array(list(expected.values())), decimal=2
    )


def test_multigroup_tempdyn():
    np.seterr(divide="ignore", invalid="ignore")
    df = multigroup_tempdyn(gdf.copy(), groups=groups)
    expected = {
        "GlobalDistortion": [0.0133, 0.0203, 0.0199],
        "MultiDissim": [0.2887, 0.3492, 0.3639],
        "MultiDivergence": [0.039, 0.0802, 0.1172],
        "MultiDiversity": [0.5663, 0.725, 0.8488],
        "MultiGini": [0.3893, 0.4691, 0.4984],
        "MultiInfoTheory": [0.0689, 0.1107, 0.1381],
        "MultiNormExposure": [0.0662, 0.127, 0.1509],
        "MultiRelativeDiversity": [0.052, 0.1151, 0.1395],
        "MultiSquaredCoefVar": [0.0295, 0.0563, 0.0775],
        "SimpsonsConcentration": [0.7303, 0.6154, 0.5307],
        "SimpsonsInteraction": [0.2697, 0.3846, 0.4693],
    }
    _assert_indices(df, expected)


def test_singlegroup_tempdyn():

    df = singlegroup_tempdyn(
        gdf.copy(), group_pop_var="n_nonhisp_black_persons", total_pop_var="n_total_pop"
    )
    expected = {
        "AbsoluteCentralization": [0.9727, 0.9803, 0.9715],
        "AbsoluteClustering": [0.0147, 0.0077, 0.017],
        "AbsoluteConcentration": [0.9912, 0.9934, 0.9809],
        "Atkinson": [0.1817, 0.1315, 0.3124],
        "BiasCorrectedDissim": [0.329, 0.2763, 0.4114],
        "BoundarySpatialDissim": [0.3197, 0.2687, 0.387],
        "ConProf": [0.0247, 0.0156, 0.0323],
        "CorrelationR": [0.0209, 0.0116, 0.0283],
        "Delta": [0.9492, 0.9387, 0.9544],
        "DensityCorrectedDissim": [0.3158, 0.2752, 0.3246],
        "Dissim": [0.3304, 0.2786, 0.4128],
        "DistanceDecayInteraction": [0.9711, 0.9741, 0.9733],
        "DistanceDecayIsolation": [0.0373, 0.0279, 0.0408],
        "Entropy": [0.0768, 0.0526, 0.1147],
        "Gini": [0.4602, 0.3918, 0.5623],
        "Interaction": [0.9584, 0.9689, 0.9495],
        "Isolation": [0.0416, 0.0311, 0.0505],
        "MinMax": [0.4967, 0.4357, 0.5844],
        "ModifiedDissim": [0.305, 0.2493, 0.3874],
        "ModifiedGini": [0.4307, 0.3559, 0.5352],
        "PARDissim": [0.3299, 0.2767, 0.4083],
        "RelativeCentralization": [0.2272, 0.2951, 0.2304],
        "RelativeClustering": [1.0345, 0.7278, 1.2996],
        "RelativeConcentration": [0.7205, 0.775, 0.5045],
        "SpatialDissim": [0.3172, 0.2676, 0.3878],
        "SpatialProxProf": [0.0557, 0.046, 0.0485],
        "SpatialProximity": [1.0136, 1.0067, 1.016],
    }
    _assert_indices(df, expected)


def test_spacetime_dyn():

    df = spacetime_dyn(
        gdf.copy(),
        segregation_index=Entropy,
        group_pop_var="n_nonhisp_black_persons",
        total_pop_var="n_total_pop",
        distances=range(1000, 2000, 1000),
    )
    assert_array_almost_equal(
        df.values,
        np.array(
            [[0.07684793, 0.05255198, 0.11470159], [0.07635796, 0.05217017, 0.10912089]]
        ),
        decimal=2,
    )
