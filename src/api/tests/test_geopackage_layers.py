"""Multi-layer GeoPackage previews: listing layers, keys, and the payload."""

import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

import services.conversion as conversion
from services.formats import STATUS_AVAILABLE, STATUS_REMOVED, derived_keys
from services.visualization import VisualizationService
from tests.fakes import FakeSession

OGRINFO_JSON = {
    "layers": [
        {"name": "wells", "featureCount": 2, "geometryFields": [{"type": "Point"}]},
        {"name": "tank boundaries", "featureCount": 1, "geometryFields": [{"type": "Polygon"}]},
        {"name": "attrs", "featureCount": 2, "geometryFields": []},
    ]
}


def test_layers_are_read_from_ogrinfo_json_without_attribute_tables():
    layers = conversion._layers_from_json(json.dumps(OGRINFO_JSON))
    assert [(l.name, l.feature_count, l.geometry_type) for l in layers] == [
        ("wells", 2, "Point"),
        ("tank boundaries", 1, "Polygon"),
    ]


def test_plain_listing_is_the_fallback():
    text = "INFO: Open of `x.gpkg'\n1: wells (Point)\n2: tank boundaries (Polygon)\n3: attrs (None)\n"
    layers = conversion._layers_from_text(text)
    assert [l.name for l in layers] == ["wells", "tank boundaries"]
    assert layers[0].feature_count is None


def _gdalinfo(doc, monkeypatch):
    import services.raster_inspect as ri

    monkeypatch.setattr(ri, "gdalinfo_json", lambda *a, **k: doc)


def test_raster_tables(monkeypatch, tmp_path):
    src = tmp_path / "a.gpkg"
    _gdalinfo({"size": [20, 20], "bands": [{}]}, monkeypatch)
    assert conversion.raster_tables(src, 10) == [str(src)]
    # Several tables: subdatasets, no bands, and a placeholder size.
    _gdalinfo(
        {
            "size": [512, 512],
            "bands": [],
            "metadata": {
                "SUBDATASETS": {
                    "SUBDATASET_1_NAME": "GPKG:a.gpkg:dem",
                    "SUBDATASET_2_NAME": "GPKG:a.gpkg:rain",
                }
            },
        },
        monkeypatch,
    )
    assert conversion.raster_tables(src, 10) == ["GPKG:a.gpkg:dem", "GPKG:a.gpkg:rain"]
    _gdalinfo({}, monkeypatch)
    assert conversion.raster_tables(src, 10) == []


def test_layer_names_cannot_become_command_options(tmp_path):
    layer = conversion.VectorLayer("-overwrite", 1, "Point")
    try:
        conversion.convert_vector_layer(tmp_path / "a.gpkg", layer, tmp_path / "out", 10)
    except conversion.ConversionError as exc:
        assert "Unsupported layer name" in str(exc)
    else:
        raise AssertionError("expected ConversionError")


LAYERS = {
    "layers": [
        {"name": "wells", "key": "c/f/r/layer-1.fgb", "format": "flatgeobuf", "feature_count": 2, "geometry_type": "Point"},
        {"name": "parcels", "key": "c/f/r/layer-2.pmtiles", "format": "pmtiles", "feature_count": 250000, "geometry_type": "Polygon"},
    ],
    "rasters_not_shown": 1,
    "layers_not_shown": ["broken"],
}


def test_derived_keys_cover_every_layer_but_never_the_upload():
    assert derived_keys("c/f/r/layer-1.fgb", LAYERS, "uploads/a.gpkg") == [
        "c/f/r/layer-1.fgb",
        "c/f/r/layer-2.pmtiles",
    ]
    assert derived_keys("uploads/a.fgb", None, "uploads/a.fgb") == []
    assert derived_keys("", None, "x") == []


class Storage:
    def __init__(self):
        self.deleted = []

    async def get_presigned_download_url(self, key, inline=False, content_type=None):
        return {"download_url": f"https://signed/{key}", "expires_in": 3600}

    async def delete_object(self, key):
        self.deleted.append(key)


def _row(**kw):
    values = dict(
        cloud_file_id=uuid4(),
        native_file_id=uuid4(),
        file_key="c/f/r/layer-1.fgb",
        format="flatgeobuf",
        status=STATUS_AVAILABLE,
        layers=LAYERS,
        created_on=None,
    )
    values.update(kw)
    return SimpleNamespace(**values)


def test_preview_payload_lists_each_layer_with_its_own_url():
    svc = VisualizationService(FakeSession(), Storage())
    out = asyncio.run(svc._presign(_row()))
    assert out["access_url"] == "https://signed/c/f/r/layer-1.fgb"
    assert [(l["name"], l["format"], l["access_url"]) for l in out["layers"]] == [
        ("wells", "flatgeobuf", "https://signed/c/f/r/layer-1.fgb"),
        ("parcels", "pmtiles", "https://signed/c/f/r/layer-2.pmtiles"),
    ]
    assert out["rasters_not_shown"] == 1
    assert out["layers_not_shown"] == ["broken"]


def test_single_layer_rows_have_no_layer_list():
    svc = VisualizationService(FakeSession(), Storage())
    out = asyncio.run(svc._presign(_row(layers=None)))
    assert "layers" not in out


def test_removing_the_copy_deletes_every_layer_file():
    storage = Storage()
    row = _row()

    class Service(VisualizationService):
        async def _rows(self, native_file_id, include_removed=False):
            return [row]

    svc = Service(FakeSession(), storage)
    native = SimpleNamespace(file_id=row.native_file_id, file_key="uploads/a.gpkg")
    result = asyncio.run(svc.remove_cloud_native(native))
    assert storage.deleted == ["c/f/r/layer-1.fgb", "c/f/r/layer-2.pmtiles"]
    assert result["deleted_objects"] == 2
    assert row.status == STATUS_REMOVED


def test_features_without_geometry_are_left_out_of_flatgeobuf(monkeypatch, tmp_path):
    calls = []

    def fake_run(cmd, timeout, env=None):
        calls.append(cmd)
        if "-skipfailures" not in cmd:
            raise conversion.ConversionError(
                "ogr2ogr failed: ERROR 1: ICreateFeature: NULL geometry not supported with spatial index"
            )
        (tmp_path / "out" / "converted.fgb").write_bytes(b"fgb")
        return SimpleNamespace(stdout="", stderr="")

    monkeypatch.setattr(conversion, "_run", fake_run)
    monkeypatch.setattr(conversion, "_count_features", lambda src, timeout: 98003)
    monkeypatch.setattr(conversion, "_ogr2ogr", lambda: "ogr2ogr")
    out, fmt = conversion.convert_vector(tmp_path / "t.geojson", tmp_path / "out", 60)
    assert fmt == "flatgeobuf" and out.exists()
    assert len(calls) == 2 and calls[1][1] == "-skipfailures"


def test_other_flatgeobuf_errors_still_fail(monkeypatch, tmp_path):
    def fake_run(cmd, timeout, env=None):
        raise conversion.ConversionError("ogr2ogr failed: Unable to open datasource")

    monkeypatch.setattr(conversion, "_run", fake_run)
    monkeypatch.setattr(conversion, "_count_features", lambda src, timeout: 10)
    monkeypatch.setattr(conversion, "_ogr2ogr", lambda: "ogr2ogr")
    try:
        conversion.convert_vector(tmp_path / "t.geojson", tmp_path / "out", 60)
    except conversion.ConversionError as exc:
        assert "Unable to open" in str(exc)
    else:
        raise AssertionError("expected ConversionError")


def test_raster_tables_are_read_from_gpkg_contents(tmp_path):
    import sqlite3

    src = tmp_path / "multi-file.gpkg"
    con = sqlite3.connect(src)
    con.execute("CREATE TABLE gpkg_contents (table_name TEXT, data_type TEXT)")
    con.executemany(
        "INSERT INTO gpkg_contents VALUES (?, ?)",
        [("bbox", "features"), ("multi-file", "tiles"), ("wucs", "features"), ("dem", "2d-gridded-coverage")],
    )
    con.commit()
    con.close()
    assert conversion.geopackage_raster_tables(src, 10) == [
        ("multi-file", f"GPKG:{src}:multi-file"),
        ("dem", f"GPKG:{src}:dem"),
    ]


MIXED = {
    "layers": [
        {"name": "bbox", "kind": "vector", "key": "c/1.fgb", "format": "flatgeobuf", "feature_count": 1},
        {"name": "multi-file", "kind": "raster", "key": "c/3.tif", "format": "cog"},
    ]
}


def test_a_geopackage_with_raster_layers_gets_one_map_with_titiler(monkeypatch):
    from core.config import settings
    from services.formats import plan_for_format

    monkeypatch.setattr(settings, "TITILER_BASE_URL", "/titiler")
    svc = VisualizationService(FakeSession(), Storage())
    row = _row(layers=MIXED, file_key="c/1.fgb")
    native = SimpleNamespace(file_id=row.native_file_id, file_key="u/multi-file.gpkg", file_format="gpkg")
    plan = plan_for_format("gpkg", "u/multi-file.gpkg")
    extra = asyncio.run(svc._presign(row))
    body = svc._payload(native, plan, row, extra)
    assert body["viewer"] == "vector_map"
    assert body["titiler_url"] == "/titiler/cog"
    assert [(l["name"], l["kind"]) for l in body["layers"]] == [("bbox", "vector"), ("multi-file", "raster")]


def test_raster_only_geopackages_with_several_tables_are_layered_too():
    two_rasters = {"layers": [{"name": "dem", "key": "a.tif", "format": "cog"}, {"name": "rain", "key": "b.tif", "format": "cog"}]}
    assert VisualizationService._is_layered(_row(layers=two_rasters, format="cog"))
    one_raster = {"layers": [], "rasters_not_shown": 1}
    assert not VisualizationService._is_layered(_row(layers=one_raster, format="cog"))
    assert not VisualizationService._is_layered(_row(layers=None))
