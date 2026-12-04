import React, { useCallback, useEffect, useId, useMemo, useState } from "react";
import { normaliseBounds, planRender } from "./RasterMapViewer";

/**
 * Base maps offered in the layer control, like Leaflet's base layers.
 * Each provider's tile usage policy asks for its attribution, which the map
 * shows in its corner.
 */
export const BASE_MAPS = [
  {
    id: "osm",
    label: "OpenStreetMap",
    tiles: ["https://tile.openstreetmap.org/{z}/{x}/{y}.png"],
    maxzoom: 19,
    attribution: "© OpenStreetMap contributors",
  },
  {
    id: "osm-hot",
    label: "OpenStreetMap.HOT",
    tiles: [
      "https://a.tile.openstreetmap.fr/hot/{z}/{x}/{y}.png",
      "https://b.tile.openstreetmap.fr/hot/{z}/{x}/{y}.png",
    ],
    maxzoom: 19,
    attribution:
      "© OpenStreetMap contributors, tiles style by Humanitarian OpenStreetMap Team hosted by OpenStreetMap France",
  },
  {
    id: "topo",
    label: "OpenTopoMap",
    tiles: [
      "https://a.tile.opentopomap.org/{z}/{x}/{y}.png",
      "https://b.tile.opentopomap.org/{z}/{x}/{y}.png",
    ],
    maxzoom: 17,
    attribution: "Map data © OpenStreetMap contributors, SRTM | Map style © OpenTopoMap (CC-BY-SA)",
  },
  { id: "none", label: "No base map" },
];

// Invisible marker layers that keep the drawing order fixed whatever order
// the layers finish loading in: base map, then rasters, then vectors.
const BASE_TOP = "z-base-top";
const RASTER_TOP = "z-raster-top";
const VECTOR_TOP = "z-vector-top";
const MAP_STYLE = {
  version: 8,
  sources: {},
  layers: [
    { id: "background", type: "background", paint: { "background-color": "#f2efe9" } },
    { id: BASE_TOP, type: "background", layout: { visibility: "none" } },
    { id: RASTER_TOP, type: "background", layout: { visibility: "none" } },
    { id: VECTOR_TOP, type: "background", layout: { visibility: "none" } },
  ],
};

function boundsFromHeader(header) {
  if (!header) return null;
  const { minLon, minLat, maxLon, maxLat } = header;
  const values = [minLon, minLat, maxLon, maxLat];
  if (!values.every((n) => Number.isFinite(n))) return null;
  if (minLon > maxLon || minLat > maxLat) return null;
  if (minLon === maxLon && minLat === maxLat) return null;
  return [
    [minLon, minLat],
    [maxLon, maxLat],
  ];
}

function bboxOf(geojson) {
  let minX = 180;
  let minY = 90;
  let maxX = -180;
  let maxY = -90;
  const walk = (coords) => {
    if (!Array.isArray(coords)) return;
    if (typeof coords[0] === "number") {
      const [x, y] = coords;
      if (x < minX) minX = x;
      if (y < minY) minY = y;
      if (x > maxX) maxX = x;
      if (y > maxY) maxY = y;
      return;
    }
    coords.forEach(walk);
  };
  (geojson.features || []).forEach((f) => {
    if (f.geometry && f.geometry.coordinates) walk(f.geometry.coordinates);
  });
  if (minX > maxX) return null;
  return [
    [minX, minY],
    [maxX, maxY],
  ];
}

// Colours for vector layers, in order; a single layer keeps the first.
export const LAYER_COLOURS = [
  "#2563eb",
  "#d97706",
  "#059669",
  "#db2777",
  "#7c3aed",
  "#0891b2",
  "#65a30d",
  "#b91c1c",
];

const MAX_FEATURES = 100000;

function unionBounds(list) {
  const valid = list.filter(Boolean);
  if (!valid.length) return null;
  return [
    [Math.min(...valid.map((b) => b[0][0])), Math.min(...valid.map((b) => b[0][1]))],
    [Math.max(...valid.map((b) => b[1][0])), Math.max(...valid.map((b) => b[1][1]))],
  ];
}

async function loadPmtiles(url) {
  const maplibre = await import("maplibre-gl");
  const pm = await import("pmtiles");
  const { Protocol, PMTiles } = pm;
  const ml = maplibre.default || maplibre;
  if (!window.__pmtilesProtocol) {
    const protocol = new Protocol();
    ml.addProtocol("pmtiles", protocol.tile);
    window.__pmtilesProtocol = true;
  }
  const archive = new PMTiles(url);
  const header = await archive.getHeader();
  let layerName = "default";
  try {
    let meta = await archive.getMetadata();
    if (typeof meta === "string") meta = JSON.parse(meta);
    const layers = meta && (meta.vector_layers || meta.vectorLayers);
    const id = Array.isArray(layers) && layers[0] && (layers[0].id || layers[0].name);
    if (id) layerName = String(id);
  } catch {
    layerName = "default";
  }
  return {
    kind: "pmtiles",
    pmUrl: `pmtiles://${url}`,
    sourceLayer: layerName,
    bounds: boundsFromHeader(header),
  };
}

async function loadFlatgeobuf(url, isCancelled) {
  const fgb = await import("flatgeobuf");
  // Read the whole file with one plain GET and stream-decode it.
  // Passing the URL string makes flatgeobuf do a bounding-box query
  // with ranged reads, which throws when no box is given and also
  // needs Range in the bucket's CORS rules.
  const resp = await fetch(url);
  if (!resp.ok) throw new Error(`The file could not be read (HTTP ${resp.status}).`);
  const fc = { type: "FeatureCollection", features: [] };
  const iter = resp.body
    ? fgb.geojson.deserialize(resp.body)
    : fgb.geojson.deserialize(new Uint8Array(await resp.arrayBuffer()));
  for await (const feature of iter) {
    if (isCancelled()) return null;
    fc.features.push(feature);
    if (fc.features.length >= MAX_FEATURES) break;
  }
  if (!fc.features.length) throw new Error("This layer has no features to draw.");
  return { kind: "geojson", data: fc, bounds: bboxOf(fc) };
}

/** A raster layer through TiTiler, styled the way single raster previews are. */
async function loadRaster(url, titilerUrl) {
  if (!titilerUrl) throw new Error("Raster layers need the TiTiler service.");
  const getJson = async (path, extra) => {
    const params = new URLSearchParams({ url });
    Object.entries(extra || {}).forEach(([k, v]) => {
      (Array.isArray(v) ? v : [v]).forEach((item) => params.append(k, String(item)));
    });
    const resp = await fetch(`${titilerUrl}/${path}?${params.toString()}`);
    if (!resp.ok) throw new Error(`TiTiler ${path} returned ${resp.status}`);
    return resp.json();
  };
  const [tilejson, info] = await Promise.all([
    getJson("WebMercatorQuad/tilejson.json"),
    getJson("info"),
  ]);
  const bounds = normaliseBounds(tilejson && tilejson.bounds);
  if (bounds.invalid) throw new Error("This raster layer has no usable location.");
  const plan = await planRender(info || {}, { bidx: 1, rescale: null, getJson });
  if (plan.empty) throw new Error("This raster layer has no data to draw.");
  const params = new URLSearchParams({ url });
  plan.bands.forEach((b) => params.append("bidx", String(b)));
  if (plan.rescale) params.set("rescale", plan.rescale);
  if (plan.ramp) params.set("colormap_name", "viridis");
  if (plan.nodata != null) params.set("nodata", String(plan.nodata));
  return {
    kind: "raster",
    tiles: [`${titilerUrl}/tiles/WebMercatorQuad/{z}/{x}/{y}.png?${params.toString()}`],
    maxzoom: Number.isFinite(tilejson && tilejson.maxzoom) ? tilejson.maxzoom : 22,
    bounds: bounds.box,
    ramp: Boolean(plan.ramp),
  };
}

function VectorLayers({ Source, Layer, index, loaded, colour, visible }) {
  const visibility = visible ? "visible" : "none";
  const fill = { "fill-color": colour, "fill-opacity": 0.25 };
  const line = { "line-color": colour, "line-width": loaded.kind === "pmtiles" ? 1.5 : 2 };
  const circle = { "circle-radius": 4, "circle-color": colour };
  const id = `viz-${index}`;
  if (loaded.kind === "pmtiles") {
    return (
      <Source id={`${id}-pm`} type="vector" url={loaded.pmUrl}>
        <Layer id={`${id}-pm-fill`} type="fill" source-layer={loaded.sourceLayer} beforeId={VECTOR_TOP} layout={{ visibility }} paint={fill} />
        <Layer id={`${id}-pm-line`} type="line" source-layer={loaded.sourceLayer} beforeId={VECTOR_TOP} layout={{ visibility }} paint={line} />
        <Layer id={`${id}-pm-circle`} type="circle" source-layer={loaded.sourceLayer} beforeId={VECTOR_TOP} layout={{ visibility }} paint={circle} />
      </Source>
    );
  }
  return (
    <Source id={`${id}-vector`} type="geojson" data={loaded.data}>
      <Layer
        id={`${id}-fill`}
        type="fill"
        beforeId={VECTOR_TOP}
        filter={["match", ["geometry-type"], ["Polygon", "MultiPolygon"], true, false]}
        layout={{ visibility }}
        paint={fill}
      />
      <Layer
        id={`${id}-line`}
        type="line"
        beforeId={VECTOR_TOP}
        filter={["match", ["geometry-type"], ["Point", "MultiPoint"], false, true]}
        layout={{ visibility }}
        paint={line}
      />
      <Layer
        id={`${id}-circle`}
        type="circle"
        beforeId={VECTOR_TOP}
        filter={["match", ["geometry-type"], ["Point", "MultiPoint"], true, false]}
        layout={{ visibility }}
        paint={circle}
      />
    </Source>
  );
}

function RasterLayer({ Source, Layer, index, loaded, visible }) {
  return (
    <Source
      id={`viz-${index}-raster`}
      type="raster"
      tiles={loaded.tiles}
      tileSize={256}
      maxzoom={loaded.maxzoom}
      // Only ask TiTiler for tiles that touch the raster; others return 404.
      bounds={loaded.bounds ? loaded.bounds.flat() : undefined}
    >
      <Layer
        id={`viz-${index}-raster-layer`}
        type="raster"
        beforeId={RASTER_TOP}
        layout={{ visibility: visible ? "visible" : "none" }}
        paint={{ "raster-opacity": 0.85 }}
      />
    </Source>
  );
}

function LayersIcon() {
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinejoin="round" aria-hidden="true">
      <path d="m12 3 9 5-9 5-9-5 9-5Z" />
      <path d="m3 13 9 5 9-5" />
    </svg>
  );
}

function Swatch({ layer, index }) {
  if (layer.kind === "raster") {
    return <span className="map-lc-swatch is-raster" aria-hidden="true" />;
  }
  return (
    <span
      className="map-lc-swatch"
      style={{ background: LAYER_COLOURS[index % LAYER_COLOURS.length] }}
      aria-hidden="true"
    />
  );
}

/**
 * Layer control in the style of Leaflet's L.control.layers: base maps as
 * radio buttons, a divider, then each layer of the file as a checkbox. It
 * starts open on wide screens and folds into a layers button on small ones.
 */
export function LayerControl({
  baseMap,
  onBaseMap,
  layers,
  results,
  visible,
  onToggle,
  onAll,
  rastersNotShown = 0,
  layersNotShown = [],
}) {
  const uid = useId();
  const [open, setOpen] = useState(
    () => typeof window === "undefined" || !window.matchMedia || !window.matchMedia("(max-width: 640px)").matches
  );
  const isReady = (i) => Boolean(results[i] && results[i].status === "ready");
  const ready = layers.filter((_, i) => isReady(i)).length;
  const shown = layers.filter((_, i) => isReady(i) && visible[i]).length;

  if (!open) {
    return (
      <div className="map-lc">
        <button
          type="button"
          className="map-lc-collapsed"
          onClick={() => setOpen(true)}
          aria-expanded="false"
          aria-controls={`${uid}-panel`}
          aria-label={`Layers (${shown} of ${ready} shown)`}
          title="Layers"
        >
          <LayersIcon />
        </button>
      </div>
    );
  }

  return (
    <div className="map-lc">
      <div className="map-lc-panel" id={`${uid}-panel`}>
        <div className="map-lc-head">
          <span className="map-lc-title">
            Layers <span className="map-lc-count">({shown} of {ready} shown)</span>
          </span>
          <button
            type="button"
            className="map-lc-close"
            onClick={() => setOpen(false)}
            aria-expanded="true"
            aria-controls={`${uid}-panel`}
            aria-label="Hide the layers list"
            title="Hide"
          >
            ×
          </button>
        </div>

        <fieldset className="map-lc-group">
          <legend className="sr-only">Base map</legend>
          {BASE_MAPS.map((b) => (
            <label key={b.id} className="map-lc-row">
              <input
                type="radio"
                name={`${uid}-base`}
                value={b.id}
                checked={baseMap === b.id}
                onChange={() => onBaseMap(b.id)}
              />
              <span className="map-lc-name">{b.label}</span>
            </label>
          ))}
        </fieldset>

        <div className="map-lc-sep" role="presentation" />

        <fieldset className="map-lc-group">
          <legend className="sr-only">Layers in this file</legend>
          {layers.map((layer, i) => {
            const r = results[i];
            const failed = r && r.status === "error";
            const loading = !r;
            const meta = failed
              ? "Could not load"
              : loading
                ? "Loading…"
                : layer.kind === "raster"
                  ? "Raster"
                  : Number.isFinite(layer.feature_count)
                    ? layer.feature_count.toLocaleString("en-IN")
                    : "";
            return (
              <label
                key={`${layer.name}-${i}`}
                className={"map-lc-row" + (failed ? " is-failed" : "")}
                title={failed && r.error ? r.error : layer.name}
              >
                <input
                  type="checkbox"
                  checked={Boolean(visible[i]) && !failed}
                  disabled={failed || loading}
                  onChange={() => onToggle(i)}
                />
                <Swatch layer={layer} index={i} />
                <span className="map-lc-name">{layer.name || `Layer ${i + 1}`}</span>
                <span className="map-lc-meta">{meta}</span>
              </label>
            );
          })}
        </fieldset>

        {layers.length > 2 && (
          <div className="map-lc-all">
            <button type="button" onClick={() => onAll(true)}>Show all</button>
            <button type="button" onClick={() => onAll(false)}>Hide all</button>
          </div>
        )}
        {(rastersNotShown > 0 || layersNotShown.length > 0) && (
          <p className="map-lc-note">
            {rastersNotShown > 0 &&
              `${rastersNotShown} raster ${rastersNotShown === 1 ? "layer is" : "layers are"} not shown in this preview. `}
            {layersNotShown.length > 0 && `Not shown: ${layersNotShown.join(", ")}.`}
          </p>
        )}
      </div>
    </div>
  );
}

/**
 * Map preview for vector files and multi-layer GeoPackages. A file with
 * several layers passes `layers`, each with its own URL, format and kind
 * (vector or raster); otherwise `url` and `format` describe one vector layer.
 * Raster layers are drawn through TiTiler (`titilerUrl`).
 */
export default function VectorMapViewer({
  url,
  format,
  layers,
  titilerUrl = "",
  rastersNotShown = 0,
  layersNotShown = [],
}) {
  const sources = useMemo(
    () =>
      Array.isArray(layers) && layers.length
        ? layers.map((l) => ({ ...l, url: l.access_url, kind: l.kind || (l.format === "cog" ? "raster" : "vector") }))
        : [{ name: null, url, format, kind: "vector" }],
    [layers, url, format]
  );
  const [mapMod, setMapMod] = useState(null);
  const [results, setResults] = useState([]);
  const [visible, setVisible] = useState([]);
  const [baseMap, setBaseMap] = useState("osm");
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const reactMap = await import("react-map-gl/maplibre");
        await import("maplibre-gl/dist/maplibre-gl.css");
        if (!cancelled) setMapMod(reactMap);
      } catch (e) {
        if (!cancelled) setError("Could not load the map viewer.");
      }
    })();
    return () => { cancelled = true; };
  }, []);

  useEffect(() => {
    let cancelled = false;
    setError("");
    setResults([]);
    setVisible(sources.map(() => true));
    const isCancelled = () => cancelled;
    sources.forEach((src, i) => {
      const fmt = (src.format || "").toLowerCase();
      const load =
        src.kind === "raster"
          ? loadRaster(src.url, titilerUrl)
          : fmt === "pmtiles"
            ? loadPmtiles(src.url)
            : loadFlatgeobuf(src.url, isCancelled);
      load
        .then((loaded) => {
          if (cancelled || !loaded) return;
          setResults((prev) => {
            const next = [...prev];
            next[i] = { status: "ready", ...loaded };
            return next;
          });
        })
        .catch((e) => {
          if (cancelled) return;
          const detail = e && e.message ? e.message : "";
          setResults((prev) => {
            const next = [...prev];
            next[i] = { status: "error", error: detail };
            return next;
          });
        });
    });
    return () => { cancelled = true; };
  }, [sources, titilerUrl]);

  const settled = sources.every((_, i) => results[i]);
  const ready = results.filter((r) => r && r.status === "ready");
  const bounds = useMemo(
    () => (settled ? unionBounds(results.filter((r) => r && r.status === "ready").map((r) => r.bounds)) : null),
    [settled, results]
  );
  const multi = sources.length > 1;

  useEffect(() => {
    if (!settled || ready.length) return;
    const first = results.find((r) => r && r.error);
    if (multi) setError("None of this file's layers could be loaded.");
    else if (first && first.error === "This layer has no features to draw.") setError("This file has no features to draw.");
    else setError(`Could not load vector features for this file.${first && first.error ? ` ${first.error}` : ""}`);
  }, [settled, ready.length, results, multi]);

  const toggle = useCallback((i) => setVisible((v) => v.map((on, j) => (j === i ? !on : on))), []);
  const showAll = useCallback((on) => setVisible(sources.map(() => on)), [sources]);

  const initialView = useMemo(() => {
    if (!bounds) return { longitude: 78.96, latitude: 20.59, zoom: 4 };
    const [[w, s], [e, n]] = bounds;
    // A single point has no extent to fit.
    if (w === e && s === n) return { longitude: w, latitude: s, zoom: 12 };
    return { bounds, fitBoundsOptions: { padding: 32, maxZoom: 16 } };
  }, [bounds]);

  if (error) {
    return (
      <div className="preview-empty">
        <h3 className="display">Map unavailable</h3>
        <p>{error}</p>
      </div>
    );
  }
  if (!mapMod || !settled) return <div className="empty"><p>Loading map…</p></div>;

  const { Map, Source, Layer } = mapMod;
  const maxBounds = bounds
    ? [
        Math.max(-180, bounds[0][0] - 0.5),
        Math.max(-85, bounds[0][1] - 0.5),
        Math.min(180, bounds[1][0] + 0.5),
        Math.min(85, bounds[1][1] + 0.5),
      ]
    : undefined;

  return (
    <div className="preview-map">
      <Map
        key={bounds ? bounds.flat().join(",") : "default"}
        mapLib={import("maplibre-gl")}
        mapStyle={MAP_STYLE}
        initialViewState={initialView}
        style={{ width: "100%", height: "70vh", borderRadius: 10 }}
        maxBounds={maxBounds}
      >
        {BASE_MAPS.filter((b) => b.tiles).map((b) => (
          <Source
            key={b.id}
            id={`base-${b.id}`}
            type="raster"
            tiles={b.tiles}
            tileSize={256}
            maxzoom={b.maxzoom}
            attribution={b.attribution}
          >
            <Layer
              id={`base-${b.id}-layer`}
              type="raster"
              beforeId={BASE_TOP}
              layout={{ visibility: baseMap === b.id ? "visible" : "none" }}
            />
          </Source>
        ))}
        {sources.map((src, i) => {
          const r = results[i];
          if (!r || r.status !== "ready") return null;
          return r.kind === "raster" ? (
            <RasterLayer key={i} Source={Source} Layer={Layer} index={i} loaded={r} visible={Boolean(visible[i])} />
          ) : (
            <VectorLayers
              key={i}
              Source={Source}
              Layer={Layer}
              index={i}
              loaded={r}
              colour={LAYER_COLOURS[i % LAYER_COLOURS.length]}
              visible={Boolean(visible[i])}
            />
          );
        })}
      </Map>
      <LayerControl
        baseMap={baseMap}
        onBaseMap={setBaseMap}
        layers={sources.map((s, i) => ({ ...s, name: s.name || (multi ? `Layer ${i + 1}` : "This file") }))}
        results={results}
        visible={visible}
        onToggle={toggle}
        onAll={showAll}
        rastersNotShown={rastersNotShown}
        layersNotShown={layersNotShown}
      />
    </div>
  );
}
