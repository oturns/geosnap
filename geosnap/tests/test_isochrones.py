from geosnap.analyze import (
    isochrones_from_id,
    isochrones_from_gdf,
)
from geosnap import DataStore
from geosnap.io import get_acs, get_network_from_gdf, project_network
import pandarm as pdna
import geopandas as gpd
import os
import pytest
from numpy.testing import assert_almost_equal
import osmnx as ox
import requests
from osmnx._errors import ResponseStatusCodeError

def get_data():
    if not os.path.exists("./41740.h5"):
        import quilt3 as q3

        b = q3.Bucket("s3://spatial-ucr")
        b.fetch("osm/metro_networks_8k/41740.h5", "./41740.h5")
    sd_network = pdna.Network.from_hdf5("41740.h5")
    example_origin = 1985327805

    return example_origin, sd_network

@pytest.mark.xdist_group(name="group1")
def test_isos_from_ids():
    example_origin, sd_network = get_data()
    iso = isochrones_from_id(example_origin, sd_network, threshold=1600, hull='libpysal')
    assert_almost_equal(iso.area.round(6).astype(float).tolist()[0], 0.000128)

@pytest.mark.xdist_group(name="group1")
def test_isos_from_gdf_pysal():
    example_origin, sd_network = get_data()
    sd_network.nodes_df["geometry"] = gpd.points_from_xy(
        sd_network.nodes_df.x, sd_network.nodes_df.y
    )
    example_point = gpd.GeoDataFrame(
        sd_network.nodes_df.loc[[example_origin]]
    )
    example_point = example_point.set_crs(4326)
    t = isochrones_from_gdf(
        origins=example_point,
        network=sd_network,
        threshold=1600,
        hull='libpysal'
    )
    assert_almost_equal(t.area.astype(float).round(8).tolist()[0], 0.00012821)

@pytest.mark.xdist_group(name="group1")
def test_isos_from_gdf_shapely():
    example_origin, sd_network = get_data()
    sd_network.nodes_df["geometry"] = gpd.points_from_xy(
        sd_network.nodes_df.x, sd_network.nodes_df.y
    )
    example_point = gpd.GeoDataFrame(
        sd_network.nodes_df.loc[[example_origin]]
    )
    example_point = example_point.set_crs(4326)
    t = isochrones_from_gdf(
        origins=example_point,
        network=sd_network,
        threshold=1600,
    )
    assert_almost_equal(t.area.astype(float).round(8).tolist()[0], 0.00012474)


@pytest.fixture(scope="module")
def loving_county():
    """Tracts and walk network for Loving County, TX, from the live Overpass API.

    OSM is edited continuously, so tests check the structure of the network and
    not its size, and an Overpass outage skips them.
    """
    tracts = get_acs(DataStore(), county_fips="48301", level="tract", years=2015)
    try:
        walk_net = get_network_from_gdf(tracts)
        facilities = ox.features.features_from_polygon(
            tracts.union_all(), {"amenity": "fuel"}
        )
    except (ResponseStatusCodeError, requests.exceptions.RequestException) as e:
        pytest.skip(f"Overpass API unavailable: {e}")
    return tracts, walk_net, facilities


@pytest.mark.xdist_group(name="overpass")
def test_network_constructor(loving_county):
    _, walk_net, _ = loving_county
    edges, nodes = walk_net.edges_df, walk_net.nodes_df
    assert len(edges) > 0
    assert edges.geometry.notna().all()
    assert edges["from"].isin(nodes.index).all()
    assert edges["to"].isin(nodes.index).all()


@pytest.mark.xdist_group(name="overpass")
def test_isos_with_edges(loving_county):
    _, walk_net, facilities = loving_county
    near, far = (
        isochrones_from_gdf(
            facilities, network=walk_net, threshold=threshold, use_edges=True
        )
        for threshold in (1000, 2000)
    )
    assert len(far) == len(facilities)
    assert (far.area > 0).all()
    assert far.area.sum() > near.area.sum()


@pytest.mark.xdist_group(name="overpass")
def test_project_network(loving_county):
    tracts, walk_net, _ = loving_county
    tracts = tracts.to_crs(tracts.estimate_utm_crs())
    projected = project_network(walk_net, output_crs=tracts.crs)
    nodes = projected.get_node_ids(tracts.centroid.x, tracts.centroid.y)
    assert nodes.isin(projected.nodes_df.index).all()
    # nodes of the county's roads fall within the projected county
    xmin, ymin, xmax, ymax = tracts.total_bounds
    assert projected.nodes_df.x.between(xmin - 1000, xmax + 1000).all()
    assert projected.nodes_df.y.between(ymin - 1000, ymax + 1000).all()
