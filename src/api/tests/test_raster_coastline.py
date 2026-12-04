"""Choosing a projection for a mislabelled raster by matching coastlines.

The fixture is the data mask of an all-India land raster (160 x 160 pixels)
whose file says WGS 84 degrees while its numbers are metres in an
India-centred Albers Equal Area projection. By box position alone, UTM 42N
also fits; the coastline check must prefer the Albers.
"""

from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("global_land_mask")

from services.raster_footprint import Footprint, LazyFootprint, _border_fill_value
from services.raster_georef import (
    CONFIRMED_SURFACE,
    GEOREF_ASSUMED,
    RasterGeoref,
    _crs_label,
    _load_crs,
    assess,
)

FIXTURE = Path(__file__).parent / "fixtures" / "rasters" / "india_albers_mask.npz"
ALBERS = (
    "+proj=aea +lat_1=28 +lat_2=12 +lat_0=20 +lon_0=78 "
    "+x_0=2000000 +y_0=2000000 +datum=WGS84 +units=m +no_defs"
)
CANDIDATES = ["EPSG:7755", "EPSG:3857", "EPSG:32643", "EPSG:32644", "EPSG:32642", ALBERS]
SOUTH_ASIA = (60.0, -5.0, 105.0, 40.0)


def _fixture():
    data = np.load(FIXTURE)
    shape = tuple(int(v) for v in data["shape"])
    valid = np.unpackbits(data["valid"])[: shape[0] * shape[1]].reshape(shape).astype(bool)
    x0, a, b, y0, d, e = (float(v) for v in data["geotransform"])
    cols, rows = np.meshgrid(np.arange(shape[1]) + 0.5, np.arange(shape[0]) + 0.5)
    xs = x0 + cols * a + rows * b
    ys = y0 + cols * d + rows * e
    width, height = (int(v) for v in data["size"])
    full_gt = (x0, a * shape[1] / width, 0.0, y0, 0.0, e * shape[0] / height)
    return Footprint(valid, xs, ys), RasterGeoref(width, height, full_gt, "EPSG:4326")


def test_the_right_projection_puts_the_data_on_land():
    footprint, _ = _fixture()
    assert footprint.has_outline
    albers = footprint.fit(ALBERS)
    utm42 = footprint.fit("EPSG:32642")
    assert albers.on_land and albers.surface >= CONFIRMED_SURFACE
    assert utm42.surface < 0.8  # a third of India lands in the Bay of Bengal
    assert albers.score > utm42.score


def test_coastline_check_overrides_the_list_order():
    footprint, info = _fixture()
    without = assess(info, CANDIDATES, SOUTH_ASIA)
    assert without.assign_crs == "EPSG:32642"  # box position alone

    decision = assess(info, CANDIDATES, SOUTH_ASIA, footprint)
    assert decision.status == GEOREF_ASSUMED
    assert decision.assign_crs == ALBERS
    assert "lines the data up best with real coastlines" in decision.note
    assert "Albers Equal Area centred on 78°E, 20°N (WGS 84)" in decision.note


def test_a_raster_without_an_outline_keeps_the_list_order():
    _, info = _fixture()
    full = Footprint(np.ones((50, 50), bool), np.zeros((50, 50)), np.zeros((50, 50)))
    assert not full.has_outline
    assert assess(info, CANDIDATES, SOUTH_ASIA, full).assign_crs == "EPSG:32642"


def test_the_overview_is_read_only_when_a_guess_is_checked():
    calls = []

    def loader():
        calls.append(1)
        return None

    lazy = LazyFootprint(loader)
    sound = RasterGeoref(10, 10, (77.0, 0.01, 0.0, 13.0, 0.0, -0.01), "EPSG:4326")
    assert assess(sound, CANDIDATES, SOUTH_ASIA, lazy).status == "ok"
    assert calls == []
    _, wrong = _fixture()
    assess(wrong, CANDIDATES, SOUTH_ASIA, lazy)
    assert calls == [1]


def test_undeclared_fill_value_around_the_data_is_treated_as_empty():
    data = np.full((20, 20), -9999.0)
    data[5:15, 5:15] = 3.0
    assert _border_fill_value(data, None) == -9999.0
    data = np.arange(400.0).reshape(20, 20)
    assert _border_fill_value(data, None) is None


def test_projections_given_as_proj_strings_get_a_readable_name():
    assert _crs_label(_load_crs(ALBERS)) == "Albers Equal Area centred on 78°E, 20°N (WGS 84)"
    assert _crs_label(_load_crs("EPSG:32643")) == "WGS 84 / UTM zone 43N (EPSG:32643)"
