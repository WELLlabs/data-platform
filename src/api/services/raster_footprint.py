"""Check a candidate projection against real coastlines.

When a raster's coordinate label is missing or wrong, several projections
can put its box in a plausible place, and the box alone cannot tell them
apart. The data's outline can. Most rasters have empty pixels (nodata)
around the data, and where the data stops at a coast, that edge should fall
on a real coastline. For each candidate projection, a small overview of the
raster is placed on a global land/sea mask and scored:

* surface: the share of data pixels on one surface (land for a land-cover
  raster, sea for a sea-surface one). The right projection gives close to 1.
* edge: the share of the empty pixels just outside the data that are on the
  other surface. Only coasts count here; inland borders are land on both
  sides, so this is lower than 1 even for the right projection, but a
  projection that pushes the data inland or out to sea scores near 0.

A raster with no empty pixels, or almost no data, has no outline to check,
and the caller falls back to the configured order of candidates.

Needs numpy, rasterio and global-land-mask (1 km GLOBE land mask), which
the conversion worker installs with the ``visualization`` extra.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Any, Optional

logger = logging.getLogger(__name__)

# Longest side of the overview that is scored, in pixels.
OVERVIEW_SIZE = 512
# A mask with less data than this, or more, has no outline worth scoring.
_MIN_SHARE = 0.02
_MAX_SHARE = 0.98
# Pixels of empty ring checked around the data.
_RING = 2
# Weights of the two scores in the combined fit.
_SURFACE_WEIGHT = 0.7
_EDGE_WEIGHT = 0.3


@dataclass(frozen=True)
class Fit:
    """How well one projection lines the data up with real coastlines."""

    score: float  # combined, 0 to 1
    surface: float  # share of data on one surface (land or sea)
    edge: float  # share of the ring just outside the data on the other surface
    on_land: bool  # True when the data sits on land, False when at sea


def _dilate(mask, steps: int):
    import numpy as np

    out = mask.copy()
    for _ in range(steps):
        grown = out.copy()
        grown[1:, :] |= out[:-1, :]
        grown[:-1, :] |= out[1:, :]
        grown[:, 1:] |= out[:, :-1]
        grown[:, :-1] |= out[:, 1:]
        out = grown
    return out


class Footprint:
    """The data mask of a raster overview, with each pixel's coordinates.

    ``xs`` and ``ys`` are the pixel centres in the file's own coordinate
    numbers, whatever its label says they mean.
    """

    def __init__(self, valid, xs, ys):
        import numpy as np

        self.valid = np.asarray(valid, dtype=bool)
        self.xs = np.asarray(xs, dtype=float)
        self.ys = np.asarray(ys, dtype=float)
        self.ring = _dilate(self.valid, _RING) & ~self.valid
        share = float(self.valid.mean()) if self.valid.size else 0.0
        self.has_outline = (
            _MIN_SHARE <= share <= _MAX_SHARE and bool(self.ring.any())
        )

    def fit(self, crs_value: Any) -> Optional[Fit]:
        """Score one projection, or None when it cannot place the data."""
        import numpy as np
        from global_land_mask import globe
        from pyproj import CRS, Transformer

        if not self.has_outline:
            return None
        try:
            crs = crs_value if hasattr(crs_value, "to_wkt") else CRS.from_user_input(crs_value)
            transformer = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
            lon, lat = transformer.transform(self.xs, self.ys)
        except Exception:
            return None
        lon = np.asarray(lon, dtype=float)
        lat = np.asarray(lat, dtype=float)
        placed = np.isfinite(lon) & np.isfinite(lat) & (np.abs(lat) <= 90)
        if placed[self.valid].mean() < 0.99:
            return None
        land = np.zeros(self.valid.shape, dtype=bool)
        land[placed] = globe.is_land(lat[placed], ((lon[placed] + 180.0) % 360.0) - 180.0)
        on_land_share = float(land[self.valid].mean())
        on_land = on_land_share >= 0.5
        surface = on_land_share if on_land else 1.0 - on_land_share
        ring_land = land[self.ring & placed]
        if ring_land.size == 0:
            edge = 0.0
        else:
            edge = float((~ring_land).mean() if on_land else ring_land.mean())
        score = _SURFACE_WEIGHT * surface + _EDGE_WEIGHT * edge
        return Fit(round(score, 4), round(surface, 4), round(edge, 4), on_land)


def _border_fill_value(data, nodata):
    """A fill value the file does not declare: the commonest edge value.

    Many rasters pad the area around the data with 0 or -9999 without
    marking it as nodata. When one value covers most of the image border,
    it is treated as empty.
    """
    import numpy as np

    border = np.concatenate([data[0, :], data[-1, :], data[:, 0], data[:, -1]])
    if nodata is not None and not (isinstance(nodata, float) and math.isnan(nodata)):
        border = border[border != nodata]
    if border.size == 0:
        return None
    values, counts = np.unique(border, return_counts=True)
    i = int(np.argmax(counts))
    return values[i] if counts[i] >= 0.6 * border.size else None


def footprint_from_dataset(path: str, size: int = OVERVIEW_SIZE) -> Optional[Footprint]:
    """Read a small overview of band 1 and build its data mask.

    ``path`` is anything rasterio opens: a local file or a ``/vsicurl/`` URL.
    Uses the file's overviews when it has them, so only a little is read.
    """
    import numpy as np
    import rasterio
    from rasterio.enums import Resampling

    try:
        with rasterio.open(path) as ds:
            scale = max(ds.width, ds.height) / float(size)
            scale = max(scale, 1.0)
            h = max(1, int(round(ds.height / scale)))
            w = max(1, int(round(ds.width / scale)))
            data = ds.read(1, out_shape=(h, w), resampling=Resampling.nearest)
            mask = ds.read_masks(1, out_shape=(h, w), resampling=Resampling.nearest) > 0
            nodata = ds.nodata
            transform = ds.transform * ds.transform.scale(ds.width / w, ds.height / h)
    except Exception as exc:
        logger.info("Could not read a raster overview for the coastline check: %s", exc)
        return None

    valid = mask
    if np.issubdtype(data.dtype, np.floating):
        valid = valid & np.isfinite(data)
    if valid.all():
        fill = _border_fill_value(data, nodata)
        if fill is not None:
            valid = data != fill
    cols, rows = np.meshgrid(np.arange(w) + 0.5, np.arange(h) + 0.5)
    xs, ys = transform * (cols, rows)
    return Footprint(valid, xs, ys)


class LazyFootprint:
    """A footprint read only if a guess has to be checked.

    Files with a sound label never need their pixels read, so the worker
    passes this and the overview is fetched on first use.
    """

    def __init__(self, loader):
        self._loader = loader
        self._loaded = False
        self._footprint: Optional[Footprint] = None

    def _get(self) -> Optional[Footprint]:
        if not self._loaded:
            self._loaded = True
            try:
                self._footprint = self._loader()
            except Exception as exc:
                logger.info("Coastline check unavailable: %s", exc)
                self._footprint = None
        return self._footprint

    @property
    def has_outline(self) -> bool:
        fp = self._get()
        return bool(fp is not None and fp.has_outline)

    def fit(self, crs_value: Any) -> Optional[Fit]:
        fp = self._get()
        return fp.fit(crs_value) if fp is not None else None
