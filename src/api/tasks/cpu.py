"""CPU-bound visualization conversion, isolated from the API and email workers."""

from __future__ import annotations

import logging
import tempfile
from pathlib import Path
from uuid import UUID

from celery.exceptions import SoftTimeLimitExceeded
from core.celery import celery_app
from core.config import settings
from services.upload import get_s3_client

logger = logging.getLogger(__name__)


def _download(bucket: str, key: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    get_s3_client().download_file(bucket, key, str(dest))


def _upload(bucket: str, key: str, src: Path, content_type: str) -> None:
    extra = {"ContentType": content_type}
    get_s3_client().upload_file(str(src), bucket, key, ExtraArgs=extra)


def _convert_raster(session, row, native, bucket: str) -> dict:
    """Serve a GeoTIFF as uploaded when it is already sound, else write a fixed COG.

    1. Read only the header with ``gdalinfo`` over a presigned URL. The
       file is downloaded only when a derivative has to be written.
    2. Decide (``raster_inspect.plan_raster``): a real COG (``gdal dataset
       identify --detailed`` reports ``layout=COG``) with sound georeferencing
       is reused as is, with no conversion. A missing or
       mislabelled CRS, or GCP-only georeferencing, gets a fixed derivative.
       A file that cannot be placed is reused and the preview explains why.
    3. Check the derivative with ``gdalinfo`` before publishing it.
    """
    from datetime import datetime, timezone

    from services.cog_check import is_s3_object_cog, rio_cog_validate
    from services.conversion import ConversionError, _run, convert_cog, identify_cog
    from services.formats import STATUS_AVAILABLE, mime_for_cloud_format
    from services.raster_footprint import LazyFootprint, footprint_from_dataset
    from services.raster_georef import GEOREF_UNPLACEABLE, parse_candidates, parse_region
    from services.raster_inspect import GDAL_HTTP_ENV, gdalinfo_json, plan_raster, verify_output

    candidates = parse_candidates(settings.RASTER_CRS_CANDIDATES)
    region = parse_region(settings.RASTER_EXPECTED_REGION)
    client = get_s3_client()
    key = native.file_key

    def finish(file_key: str, decision, reused: bool) -> dict:
        row.bucket = bucket
        row.file_key = file_key
        row.format = "cog"
        row.status = STATUS_AVAILABLE
        row.georef_status = decision.status
        row.georef_note = decision.note or None
        row.last_accessed = datetime.now(timezone.utc)
        session.commit()
        return {
            "ok": True,
            "key": file_key,
            "format": "cog",
            "reused_native": reused,
            "georef": decision.status,
        }

    suffix = Path(key).suffix or ".tif"
    with tempfile.TemporaryDirectory(prefix="raster-") as tmp:
        work = Path(tmp)
        src = work / f"native{suffix}"
        downloaded = False
        doc = None
        url = None
        try:
            url = client.generate_presigned_url(
                "get_object", Params={"Bucket": bucket, "Key": key}, ExpiresIn=3600
            )
            doc = gdalinfo_json(f"/vsicurl/{url}", _run, timeout=180)
        except Exception as exc:
            # Fall back to a local copy, e.g. when outbound HTTPS to S3 is blocked.
            logger.warning("Remote raster header read failed for %s: %s", key, exc)
        if doc is None:
            _download(bucket, key, src)
            downloaded = True
            try:
                doc = gdalinfo_json(str(src), _run, timeout=180)
            except Exception as exc:
                raise ConversionError(f"GDAL cannot read this raster: {exc}") from exc

        def structural_cog() -> bool:
            # GDAL 3.13: `gdal dataset identify <file> --detailed` prints
            # layout=COG when the GeoTIFF is already cloud optimized.
            source = str(src) if downloaded else (f"/vsicurl/{url}" if url else None)
            if source is not None:
                identified = identify_cog(source, timeout=120)
                if identified is not None:
                    return identified
            if downloaded:
                verdict = rio_cog_validate(str(src))
                if verdict is not None:
                    return verdict
            return is_s3_object_cog(client, bucket, key)

        def read_footprint():
            # A small overview is enough; a COG serves it from its overviews.
            nonlocal downloaded
            if downloaded:
                return footprint_from_dataset(str(src))
            if url:
                import rasterio

                with rasterio.Env(**GDAL_HTTP_ENV):
                    found = footprint_from_dataset(f"/vsicurl/{url}")
                if found is not None:
                    return found
            _download(bucket, key, src)
            downloaded = True
            return footprint_from_dataset(str(src))

        footprint = LazyFootprint(read_footprint)
        plan = plan_raster(doc, structural_cog, candidates, region, footprint)
        logger.info(
            "Raster %s: georef=%s reuse_native=%s assign_crs=%s gcps=%s",
            key,
            plan.decision.status,
            plan.reuse_native,
            plan.decision.assign_crs,
            plan.decision.warp_gcps,
        )
        if plan.reuse_native:
            return finish(key, plan.decision, True)

        if not downloaded:
            _download(bucket, key, src)
        out = convert_cog(
            src,
            work / "out" / "converted.tif",
            timeout=1700,
            assign_srs=plan.decision.assign_crs,
            warp_gcps=plan.decision.warp_gcps,
        )
        try:
            decision = verify_output(
                gdalinfo_json(str(out), _run, timeout=120),
                plan.decision,
                candidates,
                region,
            )
        except Exception:
            logger.exception("Could not verify the raster derivative for %s", key)
            decision = plan.decision
        if decision.status == GEOREF_UNPLACEABLE:
            return finish(key, decision, True)

        dest_key = f"converted/{native.file_id}/{row.cloud_file_id}.tif"
        _upload(bucket, dest_key, out, mime_for_cloud_format("cog"))
        return finish(dest_key, decision, False)


def _convert_geopackage(session, row, native, bucket: str) -> dict:
    """Convert a GeoPackage for the map preview, one file per layer.

    Every vector layer becomes FlatGeobuf (PMTiles above the feature limit)
    and every raster table a COG, so the preview can switch each layer on
    and off. They are listed in ``row.layers`` in the file's order, vectors
    first; ``file_key`` and ``format`` describe the first layer. A layer that
    fails is left out and named in the preview.

    A GeoPackage holding a single raster table and nothing else takes the
    ordinary raster path, with its georeferencing checks.
    """
    from datetime import datetime, timezone

    from services.conversion import (
        ConversionError,
        convert_cog,
        convert_vector_layer,
        geopackage_raster_tables,
        list_vector_layers,
    )
    from services.formats import (
        MAX_PREVIEW_LAYERS,
        STATUS_AVAILABLE,
        mime_for_cloud_format,
    )

    suffix = Path(native.file_key).suffix or ".gpkg"
    with tempfile.TemporaryDirectory(prefix="gpkg-") as tmp:
        work = Path(tmp)
        src = work / f"native{suffix}"
        _download(bucket, native.file_key, src)
        vectors = list_vector_layers(src, 180)
        rasters = geopackage_raster_tables(src, 180)

        if not vectors and not rasters:
            raise ConversionError(
                "This GeoPackage has no layers that can be drawn on a map."
            )
        if not vectors and len(rasters) == 1:
            return _convert_raster(session, row, native, bucket)

        planned = [("vector", layer) for layer in vectors] + [
            ("raster", table) for table in rasters
        ]
        shown = planned[:MAX_PREVIEW_LAYERS]
        converted: list[dict] = []
        failed: list[str] = []
        prefix = f"converted/{native.file_id}/{row.cloud_file_id}"
        try:
            for i, (kind, item) in enumerate(shown, start=1):
                if kind == "vector":
                    name = item.name
                    try:
                        out, fmt, count = convert_vector_layer(
                            src, item, work / "out" / f"layer-{i}", timeout=1700
                        )
                    except ConversionError as exc:
                        logger.warning(
                            "GeoPackage layer %r of %s was not converted: %s",
                            name, native.file_id, exc,
                        )
                        failed.append(name)
                        continue
                    entry = {
                        "kind": "vector",
                        "feature_count": count,
                        "geometry_type": item.geometry_type,
                    }
                else:
                    name, gdal_name = item
                    try:
                        out = convert_cog(
                            Path(gdal_name), work / "out" / f"layer-{i}.tif", timeout=1700
                        )
                    except ConversionError as exc:
                        logger.warning(
                            "GeoPackage raster %r of %s was not converted: %s",
                            name, native.file_id, exc,
                        )
                        failed.append(name)
                        continue
                    fmt = "cog"
                    entry = {"kind": "raster", "feature_count": None, "geometry_type": None}
                key = f"{prefix}/layer-{i}{out.suffix}"
                _upload(bucket, key, out, mime_for_cloud_format(fmt))
                converted.append({"name": name, "key": key, "format": fmt, **entry})
        except Exception:
            # Do not leave half a set of layer files behind.
            client = get_s3_client()
            for layer in converted:
                try:
                    client.delete_object(Bucket=bucket, Key=layer["key"])
                except Exception:
                    logger.warning("Could not delete partial layer %s", layer["key"])
            raise
        if not converted:
            raise ConversionError("No layer of this GeoPackage could be converted.")

        first = converted[0]
        row.bucket = bucket
        row.file_key = first["key"]
        row.format = first["format"]
        row.layers = {
            "layers": converted,
            "rasters_not_shown": 0,
            "layers_not_shown": failed + [
                (item.name if kind == "vector" else item[0])
                for kind, item in planned[MAX_PREVIEW_LAYERS:]
            ],
        }
        row.status = STATUS_AVAILABLE
        row.last_accessed = datetime.now(timezone.utc)
        session.commit()
        return {
            "ok": True,
            "key": first["key"],
            "format": first["format"],
            "layers": len(converted),
        }


@celery_app.task(
    name="cpu.convert_file",
    bind=True,
    acks_late=True,
    soft_time_limit=1800,
    time_limit=2100,
)
def convert_file(self, cloud_file_id: str) -> dict:
    import sys
    from pathlib import Path

    root = str(Path(__file__).resolve().parent.parent)
    if root not in sys.path:
        sys.path.insert(0, root)

    from datetime import datetime, timezone

    try:
        from db.sync_session import SyncSession
        from models.converted_file import ConvertedFile
        from models.file import File
        from services.conversion import ConversionError, convert_native
        from services.formats import (
            STATUS_AVAILABLE,
            STATUS_REMOVED,
            mime_for_cloud_format,
            plan_for_format,
        )
    except Exception:
        logger.exception("Conversion worker cannot import application packages")
        raise

    session = SyncSession()
    try:
        row = session.get(ConvertedFile, UUID(cloud_file_id))
        if row is None:
            logger.warning("converted_files row missing: %s", cloud_file_id)
            return {"ok": False, "error": "missing"}
        native = session.get(File, row.native_file_id)
        if native is None:
            row.status = STATUS_REMOVED
            session.commit()
            return {"ok": False, "error": "native missing"}
        plan = plan_for_format(native.file_format, native.file_key)
        if plan is None or plan.conversion == "none":
            row.status = STATUS_REMOVED
            session.commit()
            return {"ok": False, "error": "unsupported"}

        bucket = native.bucket or settings.S3_BUCKET

        if plan.conversion == "cog":
            try:
                return _convert_raster(session, row, native, bucket)
            except SoftTimeLimitExceeded:
                raise
            except ConversionError as exc:
                logger.exception("Raster conversion failed for %s: %s", cloud_file_id, exc)
                row.status = STATUS_REMOVED
                session.commit()
                return {"ok": False, "error": str(exc)}

        if plan.conversion == "geopackage":
            try:
                return _convert_geopackage(session, row, native, bucket)
            except SoftTimeLimitExceeded:
                raise
            except ConversionError as exc:
                logger.exception("GeoPackage conversion failed for %s: %s", cloud_file_id, exc)
                row.status = STATUS_REMOVED
                session.commit()
                return {"ok": False, "error": str(exc)}

        suffix = Path(native.file_key).suffix or ".bin"
        with tempfile.TemporaryDirectory(prefix="convert-") as tmp:
            work = Path(tmp)
            src = work / f"native{suffix}"
            _download(bucket, native.file_key, src)
            try:
                out_path, out_fmt = convert_native(
                    src, work / "out", plan.conversion, timeout=1700
                )
            except SoftTimeLimitExceeded:
                raise
            except ConversionError as exc:
                logger.exception("Conversion failed for %s: %s", cloud_file_id, exc)
                row.status = STATUS_REMOVED
                session.commit()
                return {"ok": False, "error": str(exc)}

            dest_key = f"converted/{native.file_id}/{row.cloud_file_id}{out_path.suffix}"
            _upload(bucket, dest_key, out_path, mime_for_cloud_format(out_fmt))
            row.bucket = bucket
            row.file_key = dest_key
            row.format = out_fmt
            row.status = STATUS_AVAILABLE
            row.last_accessed = datetime.now(timezone.utc)
            session.commit()
            return {"ok": True, "key": dest_key, "format": out_fmt}
    except SoftTimeLimitExceeded:
        logger.exception("Conversion timed out for %s", cloud_file_id)
        try:
            row = session.get(ConvertedFile, UUID(cloud_file_id))
            if row is not None:
                row.status = STATUS_REMOVED
                session.commit()
        except Exception:
            session.rollback()
        return {"ok": False, "error": "timeout"}
    except Exception:
        logger.exception("Unexpected conversion error for %s", cloud_file_id)
        session.rollback()
        try:
            row = session.get(ConvertedFile, UUID(cloud_file_id))
            if row is not None:
                row.status = STATUS_REMOVED
                session.commit()
        except Exception:
            session.rollback()
        return {"ok": False, "error": "unexpected"}
    finally:
        session.close()


@celery_app.task(name="cpu.cleanup_orphaned_uploads")
def cleanup_orphaned_uploads() -> dict:
    import json
    from datetime import datetime, timedelta, timezone

    import redis
    from db.sync_session import SyncSession
    from services.orphan_cleanup import cleanup_orphaned_uploads as run_cleanup

    if not settings.AUTO_REMOVE_ORPHANED_UPLOADS:
        return {"ok": True, "skipped": True}

    hours = max(1, int(settings.ORPHANED_UPLOAD_EXPIRY_HOURS))
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    jobs = redis.Redis.from_url(settings.UPLOAD_JOBS_BACKEND)

    def job_is_open(job_id) -> bool:
        raw = jobs.get(f"job:{job_id}")
        if not raw:
            return False
        try:
            return json.loads(raw).get("status") in ("open", "in_progress")
        except ValueError:
            return True

    session = SyncSession()
    try:
        counts = run_cleanup(session, get_s3_client(), job_is_open, cutoff)
        logger.info("Orphaned upload cleanup: %s", counts)
        return {"ok": True, **counts}
    except Exception:
        session.rollback()
        logger.exception("Orphaned upload cleanup failed")
        return {"ok": False}
    finally:
        session.close()
        jobs.close()


@celery_app.task(name="cpu.purge_expired_converted_files")
def purge_expired_converted_files() -> dict:
    from datetime import datetime, timedelta, timezone

    from db.sync_session import SyncSession
    from models.converted_file import ConvertedFile
    from services.formats import STATUS_AVAILABLE, STATUS_REMOVED

    if not settings.AUTO_REMOVE_CONVERTED_FILES:
        return {"ok": True, "removed": 0, "skipped": True}

    days = max(1, int(settings.CONVERTED_FILES_EXPIRY_TIME_DAYS))
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    session = SyncSession()
    removed = 0
    try:
        from sqlalchemy import select

        rows = list(
            session.execute(
                select(ConvertedFile)
                .where(ConvertedFile.status == STATUS_AVAILABLE)
                .where(ConvertedFile.last_accessed.isnot(None))
                .where(ConvertedFile.last_accessed < cutoff)
            ).scalars().all()
        )
        from models.file import File

        from services.formats import derived_keys

        client = get_s3_client()
        for row in rows:
            native = session.get(File, row.native_file_id)
            native_key = native.file_key if native is not None else None
            for key in derived_keys(row.file_key, row.layers, native_key):
                try:
                    client.delete_object(Bucket=row.bucket, Key=key)
                except Exception:
                    logger.warning("Failed to delete expired converted key %s", key)
            row.status = STATUS_REMOVED
            removed += 1
        session.commit()
        return {"ok": True, "removed": removed}
    except Exception:
        session.rollback()
        logger.exception("Failed to purge expired converted files")
        return {"ok": False, "removed": removed}
    finally:
        session.close()
