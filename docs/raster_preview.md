# Raster preview

How a GeoTIFF upload becomes a map preview, and what happens when its
georeferencing is wrong.

## Flow

1. **API fast path** (`services/visualization.py::_sound_native_cog`). A few
   ranged reads of the TIFF header (`services/cog_check.py::inspect_tiff`)
   give the COG layout, the grid, and the EPSG code. When the file is a COG,
   names an EPSG code, and converts cleanly to longitude/latitude, it is
   served as uploaded. No conversion, no worker, no download.
2. **Worker** (`tasks/cpu.py::_convert_raster`) for everything else.
   `gdalinfo -json` reads only the header over a presigned URL, and
   `services/raster_inspect.py::plan_raster` decides:

   | Situation | Result |
   | --- | --- |
   | Sound georeferencing, already a COG (GDAL `LAYOUT=COG` or COG structure from another tool) | Served as uploaded |
   | Sound georeferencing, not a COG | Converted to COG |
   | CRS missing or mislabelled, true CRS identifiable | COG written with the corrected CRS (`gdal_translate -a_srs`) |
   | Ground control points only | Warped to a regular grid (`gdalwarp`) |
   | No location information, or the true CRS cannot be identified safely | Served as uploaded; the preview explains why there is no map |

   A derivative is checked again with `gdalinfo` before it is published.
3. **Viewer** (`RasterMapViewer.jsx`) draws paletted rasters with their own
   colours, red/green/blue imagery as RGB, and other rasters as one band
   stretched between its 2nd and 98th percentiles.

The downloaded file is never changed. A file name or format label containing
"cog" is not trusted; the file itself is checked.

## Identifying a wrong or missing CRS

`services/raster_georef.py::assess` handles:

* No CRS, coordinates in degrees: WGS 84 (EPSG:4326) is assumed.
* Labelled in degrees, coordinates in metres (for example NRSC/Bhuvan LULC
  250K exports, which are really EPSG:7755, India NSF LCC).
* Labelled in metres, coordinates in degrees: EPSG:4326 is assumed.
* No CRS, coordinates in metres.
* Labelled with a projection the coordinates cannot be converted from.

For the metre cases each projection in `RASTER_CRS_CANDIDATES` is tried, so
every raster with a geotransform is placed on the map:

1. A candidate that places the data inside `RASTER_EXPECTED_REGION`. When
   several do (a UTM file without a zone fits every zone over India), the
   first in the list wins, so **the order of the list is the priority**.
   UTM 43N and 44N come first because they cover Karnataka and Maharashtra.
2. Otherwise a candidate that places the data inside that projection's own
   area of use, anywhere in the world (for example Web Mercator metres over
   Europe).

### Checking guesses against coastlines

Several candidates can put a raster's box in the expected region; for
example, an all-India raster in metres fits both UTM 42N and an
India-centred Albers by box alone, but UTM 42N moves it about 500 km east.
When the raster has empty pixels around its data,
`services/raster_footprint.py` reads a small overview (at most 512 pixels a
side, from the COG's overviews) and places its data mask on a global 1 km
land/sea mask (`global-land-mask`) under each candidate:

* **surface**: the share of data pixels on one surface, land or sea.
* **edge**: the share of empty pixels just outside the data that are on the
  other surface, that is, how much of the data's edge follows a coastline.

The candidate with the best combined score (70 per cent surface, 30 per cent
edge) wins, whatever its position in the list. At 95 per cent surface or more
the note says the projection lines the data up with real coastlines; below
that it says the location is uncertain. A fill value that is not declared as
nodata (for example 0 or -9999 around the data) is detected from the image
border. Rasters with no empty pixels, or with almost no data, have no outline
to check, and the list order decides as before. The overview is read only
when a guess is needed, so files with a sound label cost nothing extra.

`RASTER_CRS_CANDIDATES` accepts EPSG codes and PROJ strings. The default
list ends with the India-centred Albers Equal Area
(`+proj=aea +lat_1=28 +lat_2=12 +lat_0=20 +lon_0=78 +x_0=2000000 +y_0=2000000 +datum=WGS84`),
which is not in the EPSG registry.

Every guess is stored as `assumed`, and the viewer shows a note naming the
projection used, and the alternatives when several fit. A CRS that converts
the coordinates cleanly is always used as is.

Only a raster with no geotransform and no ground control points, or with
coordinates no candidate can convert, is `unplaceable`. The viewer then
shows it as a flat image from TiTiler's `/preview` endpoint, without a map.

Previews made before this check (`converted_files.georef_status` is NULL),
and previews marked `unplaceable`, are checked again from the TIFF header the
next time they are opened. An `unplaceable` preview is redone only when the
current rules would place it, so a file with no location is not converted on
every view.
