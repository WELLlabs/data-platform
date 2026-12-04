import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import VectorMapViewer from "../VectorMapViewer";

jest.mock("maplibre-gl/dist/maplibre-gl.css", () => ({}), { virtual: true });
jest.mock("maplibre-gl", () => ({ addProtocol: jest.fn() }), { virtual: true });
jest.mock(
  "react-map-gl/maplibre",
  () => {
    const React = require("react");
    return {
      Map: ({ children }) => <div data-testid="map">{children}</div>,
      Source: ({ children, id }) => <div data-testid={`source-${id}`}>{children}</div>,
      Layer: ({ id, layout }) => (
        <span data-testid={`layer-${id}`} data-visibility={layout ? layout.visibility : "visible"} />
      ),
    };
  },
  { virtual: true }
);
jest.mock(
  "flatgeobuf",
  () => ({
    geojson: {
      deserialize: async function* deserialize() {
        yield { type: "Feature", properties: {}, geometry: { type: "Point", coordinates: [77.6, 12.9] } };
      },
    },
  }),
  { virtual: true }
);

const layers = [
  { name: "wells", format: "flatgeobuf", feature_count: 2, access_url: "https://s/1.fgb" },
  { name: "tank boundaries", format: "flatgeobuf", feature_count: 1250, access_url: "https://s/2.fgb" },
  { name: "broken", format: "flatgeobuf", feature_count: 3, access_url: "https://s/3.fgb" },
];

beforeEach(() => {
  jest.spyOn(global, "fetch").mockImplementation((url) =>
    Promise.resolve(
      url.endsWith("3.fgb")
        ? { ok: false, status: 403 }
        : { ok: true, status: 200, body: null, arrayBuffer: async () => new ArrayBuffer(0) }
    )
  );
});

afterEach(() => jest.restoreAllMocks());

test("each layer can be switched on and off", async () => {
  render(<VectorMapViewer layers={layers} rastersNotShown={1} layersNotShown={["attrs"]} />);
  const toggle = await screen.findByRole("button", { name: "Layers (2 of 2 shown)" });
  expect(toggle).toHaveAttribute("aria-expanded", "true");

  const wells = screen.getByRole("checkbox", { name: /wells/ });
  expect(wells).toBeChecked();
  expect(screen.getByText("1,250")).toBeInTheDocument();
  expect(screen.getByRole("checkbox", { name: /broken/ })).toBeDisabled();
  expect(screen.getByText("Could not load")).toBeInTheDocument();
  expect(screen.getByText(/1 raster layer is not shown/)).toBeInTheDocument();
  expect(screen.getByText(/Not shown: attrs/)).toBeInTheDocument();

  fireEvent.click(wells);
  expect(wells).not.toBeChecked();
  expect(screen.getByRole("button", { name: "Layers (1 of 2 shown)" })).toBeInTheDocument();
  expect(screen.getByTestId("layer-viz-0-circle")).toHaveAttribute("data-visibility", "none");
  expect(screen.getByTestId("layer-viz-1-circle")).toHaveAttribute("data-visibility", "visible");

  fireEvent.click(screen.getByRole("button", { name: "Hide all" }));
  expect(screen.getByTestId("layer-viz-1-circle")).toHaveAttribute("data-visibility", "none");
  fireEvent.click(screen.getByRole("button", { name: "Show all" }));
  expect(screen.getByRole("checkbox", { name: /wells/ })).toBeChecked();
});

test("a single-layer file has no layer control", async () => {
  render(<VectorMapViewer url="https://s/1.fgb" format="flatgeobuf" />);
  await screen.findByTestId("map");
  expect(screen.queryByRole("button", { name: /Layers/ })).not.toBeInTheDocument();
});

test("an error is shown when no layer loads", async () => {
  render(<VectorMapViewer layers={[layers[2], { ...layers[2], name: "also broken" }]} />);
  await waitFor(() =>
    expect(screen.getByText("None of this file's layers could be loaded.")).toBeInTheDocument()
  );
});
