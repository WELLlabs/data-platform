"""On-the-fly conversion of native uploads to cloud-native formats.

Runs only on the isolated Celery CPU worker (not the API process).
"""

from __future__ import annotations

import csv
import json
import logging
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence, Union

from services.formats import VECTOR_FEATURE_LIMIT
from services.spreadsheet_header import (
    HEADER_SCAN_ROWS,
    detect_header_offset,
    excel_column_letter,
    used_column_count,
)

logger = logging.getLogger(__name__)


class ConversionError(Exception):
    """Raised when a native file cannot be converted."""


def _run(
    cmd: list[str], timeout: int, env: Optional[dict] = None
) -> subprocess.CompletedProcess[str]:
    # Presigned URLs carry credentials in the query string; keep them out of logs.
    shown = [c.split("?", 1)[0] if c.startswith(("/vsicurl/", "http")) else c for c in cmd]
    logger.info("Conversion command: %s", " ".join(shown))
    try:
        return subprocess.run(
            cmd,
            check=True,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        raise ConversionError("Conversion timed out") from exc
    except FileNotFoundError as exc:
        raise ConversionError(f"Required tool is not installed: {cmd[0]}") from exc
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "")[-2000:]
        raise ConversionError(f"{cmd[0]} failed: {stderr}") from exc


def _soffice_bin() -> str:
    for name in ("soffice", "libreoffice"):
        path = shutil.which(name)
        if path:
            return path
    raise ConversionError("LibreOffice headless is not installed")


def convert_to_pdf(src: Path, dest_dir: Path, timeout: int) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    _run(
        [
            _soffice_bin(),
            "--headless",
            "--norestore",
            "--convert-to",
            "pdf",
            "--outdir",
            str(dest_dir),
            str(src),
        ],
        timeout=timeout,
    )
    pdfs = list(dest_dir.glob("*.pdf"))
    if not pdfs:
        raise ConversionError("LibreOffice did not produce a PDF")
    return pdfs[0]


def _spreadsheet_to_csv(src: Path, dest_dir: Path, timeout: int) -> Path:
    """LibreOffice reads xls, xlsm, xlsb, and the template formats DuckDB cannot."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    _run(
        [
            _soffice_bin(),
            "--headless",
            "--norestore",
            "--convert-to",
            "csv",
            "--outdir",
            str(dest_dir),
            str(src),
        ],
        timeout=timeout,
    )
    csvs = list(dest_dir.glob("*.csv"))
    if not csvs:
        raise ConversionError("Could not convert spreadsheet to CSV")
    return csvs[0]


# Columns inspected while looking for a title row above the real header.
_XLSX_SNIFF_COLUMNS = 128


def _sql_path(path: Path) -> str:
    return str(path).replace("'", "''")


def _header_skip(rows: Sequence[Sequence[object]]) -> int:
    try:
        skip = detect_header_offset(rows)
    except Exception:
        logger.exception("Spreadsheet header detection failed")
        return 0
    if not isinstance(skip, int) or skip <= 0:
        return 0
    return min(skip, HEADER_SCAN_ROWS - 1)


def _sample_delimited(path: Path, delimiter: str) -> list[list[str]]:
    rows: list[list[str]] = []
    with path.open(newline="", encoding="utf-8-sig", errors="replace") as handle:
        reader = csv.reader(handle, delimiter=delimiter)
        for index, row in enumerate(reader):
            if index >= HEADER_SCAN_ROWS:
                break
            rows.append(row)
    return rows


def _delimited_source(path_s: str, delimiter: str, skip: int) -> str:
    sql_delim = "\\t" if delimiter == "\t" else delimiter
    skip_sql = f", skip={int(skip)}" if skip > 0 else ""
    return f"read_csv_auto('{path_s}', delim='{sql_delim}', header=true{skip_sql})"


def _copy_query(con, source_sql: str, dest_s: str) -> None:
    con.execute(
        f"COPY (SELECT * FROM {source_sql}) TO '{dest_s}' (FORMAT PARQUET)"
    )


def _copy_delimited_to_parquet(
    con, src: Path, dest_s: str, delimiter: str
) -> None:
    skip = _header_skip(_sample_delimited(src, delimiter))
    if skip:
        logger.info(
            "Skipping %s leading rows before the header in %s", skip, src.name
        )
    _copy_query(con, _delimited_source(_sql_path(src), delimiter, skip), dest_s)


def _sniff_xlsx(con, src_s: str):
    end = excel_column_letter(_XLSX_SNIFF_COLUMNS)
    # An explicit range keeps blank rows between a title and the header.
    # Without it, DuckDB stops at the first empty row.
    return con.execute(
        "SELECT * FROM read_xlsx("
        f"'{src_s}', header=false, all_varchar=true, "
        f"range='A1:{end}{HEADER_SCAN_ROWS}')"
    ).fetchall()


def _xlsx_source(src_s: str, skip: int, width: int) -> str:
    if skip <= 0:
        return f"read_xlsx('{src_s}', header=true)"
    start = skip + 1
    end = excel_column_letter(max(width, 1))
    return (
        f"read_xlsx('{src_s}', header=true, stop_at_empty=true, "
        f"range='A{start}:{end}')"
    )


def _copy_xlsx_to_parquet(con, src_s: str, dest_s: str) -> None:
    con.execute("INSTALL excel")
    con.execute("LOAD excel")
    skip = 0
    width = 1
    try:
        sample = _sniff_xlsx(con, src_s)
        skip = _header_skip(sample)
        width = used_column_count(sample, _XLSX_SNIFF_COLUMNS) if sample else 1
    except Exception:
        logger.exception("Could not detect the Excel header; using the first row")
        skip = 0
    if skip:
        logger.info("Skipping %s leading Excel rows before the header", skip)
    try:
        _copy_query(con, _xlsx_source(src_s, skip, width), dest_s)
    except Exception:
        if skip <= 0:
            raise
        logger.exception("Header-aware Excel read failed; using the first row")
        _copy_query(con, _xlsx_source(src_s, 0, width), dest_s)


def convert_to_parquet(src: Path, dest: Path, timeout: int) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        import duckdb
    except ImportError as exc:
        raise ConversionError("DuckDB is not installed on the conversion worker") from exc

    con = duckdb.connect(database=":memory:")
    src_s = str(src).replace("'", "''")
    dest_s = str(dest).replace("'", "''")
    suffix = src.suffix.lower()
    other_excel = {".xls", ".xlsm", ".xlsb", ".xlt", ".xltx", ".xltm"}
    try:
        if suffix in {".csv", ".tsv"}:
            _copy_delimited_to_parquet(
                con, src, dest_s, "\t" if suffix == ".tsv" else ","
            )
        elif suffix in other_excel:
            csv_path = _spreadsheet_to_csv(src, dest.parent / "excel_csv", timeout)
            _copy_delimited_to_parquet(con, csv_path, dest_s, ",")
        else:
            try:
                _copy_xlsx_to_parquet(con, src_s, dest_s)
            except Exception:
                csv_path = _spreadsheet_to_csv(src, dest.parent / "xlsx_csv", timeout)
                _copy_delimited_to_parquet(con, csv_path, dest_s, ",")
    except ConversionError:
        raise
    except Exception as exc:
        raise ConversionError(f"Parquet conversion failed: {exc}") from exc
    finally:
        con.close()
    if not dest.exists():
        raise ConversionError("Parquet file was not created")
    return dest


def _ogr2ogr() -> str:
    path = shutil.which("ogr2ogr")
    if not path:
        raise ConversionError("GDAL ogr2ogr is not installed")
    return path


def _ogrinfo() -> Optional[str]:
    return shutil.which("ogrinfo")


def _count_features(src: Path, timeout: int) -> int:
    info = _ogrinfo()
    if not info:
        raise ConversionError("GDAL ogrinfo is not installed")
    proc = _run([info, "-so", "-al", str(src)], timeout=min(timeout, 120))
    total = 0
    found = False
    for line in (proc.stdout or "").splitlines():
        if "Feature Count" not in line:
            continue
        try:
            count = int(line.split(":")[-1].strip())
        except ValueError:
            continue
        if count < 0:
            continue
        total += count
        found = True
    if not found:
        raise ConversionError("Could not count vector features")
    return total


def _write_flatgeobuf(
    ogr: str, out: Path, src: Path, timeout: int, layer: Optional[str] = None
) -> None:
    """Write FlatGeobuf for the map preview.

    FlatGeobuf's spatial index rejects a feature with no geometry, and one
    such feature (for example a point at ``[nan, nan]``) stops the whole
    conversion. Those features have no place on a map, so the conversion is
    run again leaving them out; every other feature is kept.
    """
    cmd = [
        ogr, "-f", "FlatGeobuf", "-t_srs", "EPSG:4326",
        "-nlt", "PROMOTE_TO_MULTI", str(out), str(src),
    ]
    if layer is not None:
        cmd.append(layer)
    try:
        _run(cmd, timeout=timeout)
        return
    except ConversionError as exc:
        if "NULL geometry" not in str(exc):
            raise
    logger.info("Leaving out features without geometry from the preview of %s", src.name)
    if out.exists():
        out.unlink()
    _run([cmd[0], "-skipfailures", *cmd[1:]], timeout=timeout)


def convert_vector(src: Path, dest_dir: Path, timeout: int) -> tuple[Path, str]:
    dest_dir.mkdir(parents=True, exist_ok=True)
    count = _count_features(src, timeout)
    ogr = _ogr2ogr()
    if count > VECTOR_FEATURE_LIMIT:
        dest = dest_dir / "converted.pmtiles"
        _run(
            [ogr, "-f", "PMTiles", "-t_srs", "EPSG:4326", str(dest), str(src)],
            timeout=timeout,
        )
        if not dest.exists():
            raise ConversionError("PMTiles conversion failed")
        return dest, "pmtiles"
    dest = dest_dir / "converted.fgb"
    _write_flatgeobuf(ogr, dest, src, timeout)
    if not dest.exists():
        raise ConversionError("FlatGeobuf conversion failed")
    return dest, "flatgeobuf"


@dataclass(frozen=True)
class VectorLayer:
    name: str
    feature_count: Optional[int]
    geometry_type: Optional[str]


_LAYER_LINE = re.compile(r"^\s*\d+:\s+(.+?)\s+\(([^()]*)\)\s*$")


def _layers_from_json(text: str) -> list[VectorLayer]:
    doc = json.loads(text or "{}")
    layers: list[VectorLayer] = []
    for layer in doc.get("layers") or []:
        name = str(layer.get("name") or "").strip()
        fields = layer.get("geometryFields") or []
        if not name or not fields:
            continue  # attribute-only tables have nothing to draw
        count = layer.get("featureCount")
        geom = fields[0].get("type") if isinstance(fields[0], dict) else None
        layers.append(
            VectorLayer(
                name,
                int(count) if isinstance(count, int) and count >= 0 else None,
                str(geom) if geom else None,
            )
        )
    return layers


def _layers_from_text(text: str) -> list[VectorLayer]:
    layers: list[VectorLayer] = []
    for line in (text or "").splitlines():
        m = _LAYER_LINE.match(line)
        if not m:
            continue
        name, geom = m.group(1).strip(), m.group(2).strip()
        if geom.lower() == "none":
            continue
        layers.append(VectorLayer(name, None, geom or None))
    return layers


def list_vector_layers(src: Path, timeout: int) -> list[VectorLayer]:
    """Vector layers with geometry, in the file's own order.

    Uses ``ogrinfo -json`` (GDAL 3.7 and later) and falls back to the plain
    listing. Raster tables of a GeoPackage are not vector layers.
    """
    info = _ogrinfo()
    if not info:
        raise ConversionError("GDAL ogrinfo is not installed")
    try:
        proc = _run([info, "-so", "-json", str(src)], timeout=min(timeout, 120))
        return _layers_from_json(proc.stdout)
    except (ConversionError, ValueError):
        logger.info("ogrinfo -json unavailable; listing layers as text")
    proc = _run([info, "-so", "-q", str(src)], timeout=min(timeout, 120))
    return _layers_from_text(proc.stdout)


def _layer_feature_count(src: Path, layer: str, timeout: int) -> int:
    info = _ogrinfo()
    if not info:
        raise ConversionError("GDAL ogrinfo is not installed")
    proc = _run([info, "-so", str(src), layer], timeout=min(timeout, 120))
    for line in (proc.stdout or "").splitlines():
        if "Feature Count" in line:
            try:
                return max(0, int(line.split(":")[-1].strip()))
            except ValueError:
                break
    raise ConversionError(f"Could not count features in layer {layer}")


def convert_vector_layer(
    src: Path, layer: VectorLayer, dest: Path, timeout: int
) -> tuple[Path, str, int]:
    """Convert one layer: FlatGeobuf, or PMTiles above the feature limit.

    ``dest`` is the path without its suffix. Returns the file, its format
    and the feature count.
    """
    if layer.name.startswith("-"):
        raise ConversionError(f"Unsupported layer name: {layer.name}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    count = layer.feature_count
    if count is None:
        count = _layer_feature_count(src, layer.name, timeout)
    ogr = _ogr2ogr()
    if count > VECTOR_FEATURE_LIMIT:
        out = dest.with_suffix(".pmtiles")
        _run(
            [ogr, "-f", "PMTiles", "-t_srs", "EPSG:4326", str(out), str(src), layer.name],
            timeout=timeout,
        )
        fmt = "pmtiles"
    else:
        out = dest.with_suffix(".fgb")
        _write_flatgeobuf(ogr, out, src, timeout, layer.name)
        fmt = "flatgeobuf"
    if not out.exists():
        raise ConversionError(f"Layer {layer.name} was not converted")
    return out, fmt, count


def geopackage_raster_tables(src: Path, timeout: int) -> list[tuple[str, str]]:
    """Raster tables of a GeoPackage as (table name, GDAL dataset name).

    A GeoPackage is an SQLite file; its ``gpkg_contents`` table lists every
    layer with its type ("features", "tiles" or "2d-gridded-coverage"), so
    the raster tables are read from there in the file's own order. Falls
    back to GDAL's subdataset list when the table cannot be read.
    """
    import sqlite3

    try:
        con = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
        try:
            rows = con.execute(
                "SELECT table_name FROM gpkg_contents "
                "WHERE data_type IN ('tiles', '2d-gridded-coverage') ORDER BY rowid"
            ).fetchall()
        finally:
            con.close()
        names = [str(r[0]) for r in rows if r and r[0]]
        return [(name, f"GPKG:{src}:{name}") for name in names]
    except Exception as exc:
        logger.info("Could not read gpkg_contents of %s: %s", src.name, exc)
    found = raster_tables(src, timeout)
    if found == [str(src)]:
        return [(src.stem, str(src))]
    return [(name.rsplit(":", 1)[-1], name) for name in found]


def raster_tables(src: Path, timeout: int) -> list[str]:
    """GDAL names of the raster tables in a GeoPackage, first one first.

    A GeoPackage with one raster table opens as that raster; one with several
    lists them as subdatasets (``GPKG:<path>:<table>``).
    """
    try:
        from services.raster_inspect import gdalinfo_json

        doc = gdalinfo_json(str(src), _run, timeout=min(timeout, 120))
    except Exception:
        return []
    # Several raster tables: GDAL lists subdatasets and reports no bands
    # (the container's own size is a placeholder, so it is not checked).
    subs = ((doc.get("metadata") or {}).get("SUBDATASETS")) or {}
    names = []
    i = 1
    while f"SUBDATASET_{i}_NAME" in subs:
        names.append(str(subs[f"SUBDATASET_{i}_NAME"]))
        i += 1
    if names:
        return names
    return [str(src)] if doc.get("bands") else []


_COG_LAYOUT = re.compile(r"layout\s*[=:]\s*['\"]?COG\b", re.IGNORECASE)


def identify_cog(source: Union[str, Path], timeout: int) -> Optional[bool]:
    """Ask ``gdal dataset identify <file> --detailed`` whether ``source`` is a COG.

    A cloud-optimized GeoTIFF is reported as ``layout=COG``. Returns None when
    the ``gdal`` command is missing or cannot identify the file, so the caller
    can fall back to another check.
    """
    gdal = shutil.which("gdal")
    if not gdal:
        return None
    from services.raster_inspect import GDAL_HTTP_ENV

    try:
        proc = _run(
            [gdal, "dataset", "identify", str(source), "--detailed"],
            timeout=min(timeout, 120),
            env={**os.environ, **GDAL_HTTP_ENV},
        )
    except ConversionError:
        return None
    text = f"{proc.stdout or ''}\n{proc.stderr or ''}"
    if _COG_LAYOUT.search(text):
        return True
    # The command ran. No COG layout means this is not already optimized.
    return False


def source_has_raster(src: Path, timeout: int) -> bool:
    """True when GDAL can read ``src`` as a raster (GeoTIFF or raster GeoPackage)."""
    try:
        from services.raster_inspect import gdalinfo_json

        doc = gdalinfo_json(str(src), _run, timeout=min(timeout, 120))
    except Exception:
        return False
    bands = doc.get("bands") or []
    size = doc.get("size") or []
    width = int(size[0]) if len(size) == 2 else 0
    return bool(bands) or width > 0


def is_cog(src: Path, timeout: int) -> bool:
    """True when GDAL reports the file is already a Cloud Optimized GeoTIFF."""
    return identify_cog(src, timeout) is True


def convert_cog(
    src: Path,
    dest: Path,
    timeout: int,
    assign_srs: Optional[str] = None,
    warp_gcps: bool = False,
) -> Path:
    """Write a Cloud Optimized GeoTIFF.

    ``assign_srs`` replaces a missing or wrong CRS label without touching the
    pixels or coordinates. ``warp_gcps`` resamples a GCP-referenced image onto
    a regular grid, which TiTiler needs.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    common = [
        "-of", "COG",
        "-co", "COMPRESS=DEFLATE",
        "-co", "BIGTIFF=IF_SAFER",
        "-co", "NUM_THREADS=ALL_CPUS",
    ]
    if warp_gcps:
        gdalwarp = shutil.which("gdalwarp")
        if not gdalwarp:
            raise ConversionError("GDAL gdalwarp is not installed")
        _run([gdalwarp, *common, "-multi", str(src), str(dest)], timeout=timeout)
    else:
        gdal_translate = shutil.which("gdal_translate")
        if not gdal_translate and assign_srs:
            raise ConversionError("GDAL gdal_translate is not installed")
        if gdal_translate:
            cmd = [gdal_translate, *common, "-co", "OVERVIEWS=IGNORE_EXISTING"]
            if assign_srs:
                cmd += ["-a_srs", assign_srs]
            _run([*cmd, str(src), str(dest)], timeout=timeout)
        else:
            try:
                from rio_cogeo.cogeo import cog_translate
                from rio_cogeo.profiles import cog_profiles
            except ImportError as exc:
                raise ConversionError(
                    "Neither gdal_translate nor rio-cogeo is installed"
                ) from exc
            cog_translate(
                str(src), str(dest), cog_profiles.get("deflate"), in_memory=False, quiet=True
            )
    if not dest.exists():
        raise ConversionError("COG conversion failed")
    return dest


def convert_native(
    src: Path,
    work_dir: Path,
    conversion: str,
    timeout: int,
) -> tuple[Path, str]:
    if conversion == "pdf":
        return convert_to_pdf(src, work_dir / "pdf", timeout), "pdf"
    if conversion == "parquet":
        dest = work_dir / "converted.parquet"
        return convert_to_parquet(src, dest, timeout), "parquet"
    if conversion == "vector":
        return convert_vector(src, work_dir / "vector", timeout)
    if conversion == "cog":
        dest = work_dir / "converted.tif"
        return convert_cog(src, dest, timeout), "cog"
    raise ConversionError(f"Unknown conversion: {conversion}")
