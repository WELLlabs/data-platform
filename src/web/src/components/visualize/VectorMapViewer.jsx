import React, { useEffect, useMemo, useState } from "react";

const OSM_STYLE = {
  version: 8,
  sources: {
    osm: {
      type: "raster",
      tiles: ["https://tile.openstreetmap.org/{z}/{x}/{y}.png"],
      tileSize: 256,
      attribution: "© OpenStreetMap",
    },
  },
  layers: [{ id: "osm", type: "raster", source: "osm" }],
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

// Colours for layers, in order; a single layer keeps the first.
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

function VectorLayers({ Source, Layer, index, loaded, colour, visible }) {
  const visibility = visible ? "visible" : "none";
  const fill = { "fill-color": colour, "fill-opacity": 0.25 };
  const line = { "line-color": colour, "line-width": loaded.kind === "pmtiles" ? 1.5 : 2 };
  const circle = { "circle-radius": 4, "circle-color": colour };
  const id = `viz-${index}`;
  if (loaded.kind === "pmtiles") {
    return (
      <Source id={`${id}-pm`} type="vector" url={loaded.pmUrl}>
        <Layer id={`${id}-pm-fill`} type="fill" source-layer={loaded.sourceLayer} layout={{ visibility }} paint={fill} />
        <Layer id={`${id}-pm-line`} type="line" source-layer={loaded.sourceLayer} layout={{ visibility }} paint={line} />
        <Layer id={`${id}-pm-circle`} type="circle" source-layer={loaded.sourceLayer} layout={{ visibility }} paint={circle} />
      </Source>
    );
  }
  return (
    <Source id={`${id}-vector`} type="geojson" data={loaded.data}>
      <Layer
        id={`${id}-fill`}
        type="fill"
        filter={["match", ["geometry-type"], ["Polygon", "MultiPolygon"], true, false]}
        layout={{ visibility }}
        paint={fill}
      />
      <Layer
        id={`${id}-line`}
        type="line"
        filter={["match", ["geometry-type"], ["Point", "MultiPoint"], false, true]}
        layout={{ visibility }}
        paint={line}
      />
      <Layer
        id={`${id}-circle`}
        type="circle"
        filter={["match", ["geometry-type"], ["Point", "MultiPoint"], true, false]}
        layout={{ visibility }}
        paint={circle}
      />
    </Source>
  );
}

/**
 * Switch the layers of a multi-layer file on and off, like Leaflet's layers
 * control: a button on the map that opens a list of checkboxes.
 */
export function LayerControl({ layers, results, visible, onToggle, onAll, rastersNotShown, layersNotShown }) {
  const [open, setOpen] = useState(true);
  const isReady = (i) => Boolean(results[i] && results[i].status === "ready");
  const ready = layers.filter((_, i) => isReady(i)).length;
  const shown = layers.filter((_, i) => isReady(i) && visible[i]).length;
  return (
    <div className="map-layers">
      <button
        type="button"
        className="map-layers-toggle"
        aria-expanded={open}
        aria-controls="map-layers-panel"
        onClick={() => setOpen((o) => !o)}
      >
        Layers ({shown} of {ready} shown)
      </button>
      {open && (
        <div className="map-layers-panel" id="map-layers-panel">
          <div className="map-layers-all">
            <button type="button" onClick={() => onAll(true)}>Show all</button>
            <button type="button" onClick={() => onAll(false)}>Hide all</button>
          </div>
          <ul>
            {layers.map((layer, i) => {
              const r = results[i];
              const failed = r && r.status === "error";
              const loading = !r;
              return (
                <li key={`${layer.name}-${i}`}>
                  <label className={failed ? "is-failed" : undefined}>
                    <input
                      type="checkbox"
                      checked={Boolean(visible[i]) && !failed}
                      disabled={failed || loading}
                      onChange={() => onToggle(i)}
                    />
                    <span
                      className="map-layers-swatch"
                      style={{ background: LAYER_COLOURS[i % LAYER_COLOURS.length] }}
                      aria-hidden="true"
                    />
                    <span className="map-layers-name" title={layer.name}>
                      {layer.name || `Layer ${i + 1}`}
                    </span>
                    <span className="map-layers-meta">
                      {failed
                        ? "Could not load"
                        : loading
                          ? "Loading…"
                          : Number.isFinite(layer.feature_count)
                            ? layer.feature_count.toLocaleString("en-IN")
                            : ""}
                    </span>
                  </label>
                </li>
              );
            })}
          </ul>
          {(rastersNotShown > 0 || layersNotShown.length > 0) && (
            <p className="map-layers-note">
              {rastersNotShown > 0 &&
                `${rastersNotShown} raster ${rastersNotShown === 1 ? "layer is" : "layers are"} not shown in this preview. `}
              {layersNotShown.length > 0 &&
                `Not shown: ${layersNotShown.join(", ")}.`}
            </p>
          )}
        </div>
      )}
    </div>
  );
}

/**
 * Vector map preview. A file with several layers (a GeoPackage) passes
 * `layers`, each with its own URL and format, and gets a layer control;
 * otherwise `url` and `format` describe one layer.
 */
export default function VectorMapViewer({ url, format, layers, rastersNotShown = 0, layersNotShown = [] }) {
  const sources = useMemo(
    () =>
      Array.isArray(layers) && layers.length
        ? layers.map((l) => ({ ...l, url: l.access_url }))
        : [{ name: null, url, format }],
    [layers, url, format]
  );
  const multi = sources.length > 1;
  const [mapMod, setMapMod] = useState(null);
  const [results, setResults] = useState([]);
  const [visible, setVisible] = useState([]);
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
      (fmt === "pmtiles" ? loadPmtiles(src.url) : loadFlatgeobuf(src.url, isCancelled))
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
  }, [sources]);

  const settled = sources.every((_, i) => results[i]);
  const ready = results.filter((r) => r && r.status === "ready");
  const bounds = useMemo(
    () => (settled ? unionBounds(results.filter((r) => r && r.status === "ready").map((r) => r.bounds)) : null),
    [settled, results]
  );

  useEffect(() => {
    if (!settled || ready.length) return;
    const first = results.find((r) => r && r.error);
    if (multi) setError("None of this file's layers could be loaded.");
    else if (first && first.error === "This layer has no features to draw.") setError("This file has no features to draw.");
    else setError(`Could not load vector features for this file.${first && first.error ? ` ${first.error}` : ""}`);
  }, [settled, ready.length, results, multi]);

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
        mapStyle={OSM_STYLE}
        initialViewState={initialView}
        style={{ width: "100%", height: "70vh", borderRadius: 10 }}
        maxBounds={maxBounds}
      >
        {sources.map((_, i) =>
          results[i] && results[i].status === "ready" ? (
            <VectorLayers
              key={i}
              Source={Source}
              Layer={Layer}
              index={i}
              loaded={results[i]}
              colour={LAYER_COLOURS[i % LAYER_COLOURS.length]}
              visible={Boolean(visible[i])}
            />
          ) : null
        )}
      </Map>
      {multi && (
        <LayerControl
          layers={sources}
          results={results}
          visible={visible}
          onToggle={(i) => setVisible((v) => v.map((on, j) => (j === i ? !on : on)))}
          onAll={(on) => setVisible(sources.map(() => on))}
          rastersNotShown={rastersNotShown}
          layersNotShown={layersNotShown}
        />
      )}
      {!multi && (rastersNotShown > 0 || layersNotShown.length > 0) && (
        <p className="map-layers-note map-layers-note-solo">
          {rastersNotShown > 0 &&
            `${rastersNotShown} raster ${rastersNotShown === 1 ? "layer is" : "layers are"} not shown in this preview. `}
          {layersNotShown.length > 0 && `Not shown: ${layersNotShown.join(", ")}.`}
        </p>
      )}
    </div>
  );
}
