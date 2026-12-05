import type { Feature, Point, MultiLineString } from "geojson";
import type { Map as LibreMap } from "maplibre-gl";
import { MercatorCoordinate } from "maplibre-gl";
import { decodeQuery, type Index, type City } from "../atlas/data";
import { runtimeConfig } from "../state/runtimeConfig";
import catalog from "./catalog.json";
import views from "./views.json";
import { replay } from "./routes";

export const link = replay!;
export const plate = catalog[link.key as keyof typeof catalog];
export const channel = plate.channels[0];
export const coverage = link.kind === "archive" && !channel.limits.length;
export const inspection = link.key === "london-vegetation" ? views.inspection : [];
export const frame = link.kind === "graph" ? views.graph : { ...plate, center: plate.camera };
export const title =
  link.kind === "graph"
    ? "St Paul’s · " + link.hop + " " + (link.hop === 1 ? "hop" : "hops")
    : link.kind === "atlas"
      ? "St Paul’s · Area similarity"
      : link.kind === "live"
        ? "Brick façade · November catalogue"
        : plate.title;
const lower = link.kind === "live" ? views.live.center - 2 : views.atlas.range.lower;
const upper = link.kind === "live" ? views.live.center + 2 : views.atlas.range.upper;
const api = runtimeConfig.defaultRemoteBackendUrl + "/api/";
export const palette =
  link.kind === "graph"
    ? views.palettes.hops
    : link.kind === "atlas"
      ? views.palettes.boundary
      : link.kind === "live"
        ? views.palettes.brick
        : channel.colors.map((rgb) => "rgb(" + rgb.join(",") + ")");
export const limits = link.kind === "archive" ? channel.limits : [lower, upper];
// Archive limits are the boundaries halfway between adjacent palette entries.
const halfStep = link.kind === "archive" && limits.length > 1 ? (limits[1] - limits[0]) / 2 : 0;
export const legend = [limits[0] - halfStep, limits[limits.length - 1] + halfStep];

function interpolate(stops: string[]) {
  const rgb = stops.map((hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16)));
  return Array.from({ length: 256 }, (_, i) => {
    const position = (i * (rgb.length - 1)) / 255;
    const left = Math.min(Math.floor(position), rgb.length - 2);
    const values = rgb[left].map((a, j) => Math.round(a + (rgb[left + 1][j] - a) * (position - left)));
    return "rgb(" + values.join(",") + ")";
  });
}
const colors = link.kind === "archive" ? palette : interpolate(palette);
type Sample = { index: number; color: string; value: string };
export type Dot = Feature<Point, Sample>;
export type Pin = { location: number[]; label: string; text: string; id?: number };
export type Layer = { dots: Dot[]; outline?: MultiLineString; pins?: Pin[] };

function dot(coordinates: number[], index: number, value: string): Dot {
  const color = index < 0 ? "#8994a1" : colors[index];
  if (!color || !coordinates.slice(0, 2).every(Number.isFinite)) throw Error("Invalid map sample");
  return {
    type: "Feature",
    geometry: { type: "Point", coordinates },
    properties: { index, color, value },
  };
}
function scored(coordinates: number[], z: number) {
  const index = Math.round(255 * Math.max(0, Math.min(1, (z - lower) / (upper - lower))));
  return dot(coordinates, index, "z = " + z.toFixed(3));
}
async function get(url: string, signal: AbortSignal) {
  const response = await fetch(url, { signal, credentials: "omit" });
  if (response.status !== 200) throw Error("Map data unavailable (HTTP " + response.status + ")");
  return response;
}
async function archive(signal: AbortSignal): Promise<Layer> {
  const response = await get("./urban/" + link.key + ".bin", signal);
  const bytes = new DataView(
    await new Response(response.body!.pipeThrough(new DecompressionStream("gzip"))).arrayBuffer(),
  );
  if (bytes.byteLength !== plate.count * 9) throw Error("Incomplete archive");
  const ranges = colors.map((_, i) => {
    if (coverage) return "Archived panorama";
    const lo = limits[i - 1],
      hi = limits[i];
    if (i === 0) return "z ≤ " + hi.toFixed(3);
    if (i === limits.length) return "z > " + lo.toFixed(3);
    return lo.toFixed(3) + " < z ≤ " + hi.toFixed(3);
  });
  const dots = Array.from({ length: plate.count }, (_, i) => {
    const offset = i * 9;
    const index = bytes.getUint8(offset + 8);
    return dot(
      [bytes.getInt32(offset, true) / 1e6, bytes.getInt32(offset + 4, true) / 1e6],
      index,
      ranges[index],
    );
  });
  const outline = coverage
    ? await (await get("./urban/" + link.city + ".geojson", signal)).json()
    : undefined;
  return {
    dots,
    outline,
    pins: inspection.map((p, i) => ({ ...p, label: i ? "B" : "A", text: "Panorama " + p.id })),
  };
}
async function atlas(city: City, signal: AbortSignal): Promise<Layer> {
  const base = api + "region-atlas/";
  const [index, bytes, positions] = await Promise.all([
    get(base + "query/geocheck_v3_index", signal).then((r) => r.json() as Promise<Index>),
    get(base + "query/geocheck_v3_st_pauls", signal).then((r) => r.arrayBuffer()),
    get(base + "city/" + city, signal).then((r) => r.arrayBuffer()),
  ]);
  const query = index.queries.find((q) => q.id === views.atlas.query);
  if (!query || positions.byteLength !== index.cities[city] * 8)
    throw Error("Incomplete St Paul’s data");
  const coords = new DataView(positions);
  const dots = decodeQuery(bytes, index, query)[city].map(({ z }, i) =>
    scored([coords.getInt32(i * 8, true) / 1e5, coords.getInt32(i * 8 + 4, true) / 1e5], z),
  );
  const pins = query.targets[city].hits.slice(0, 5).map((hit) => ({
    location: hit.coordinates,
    label: String(hit.rank),
    text: hit.district + " · z = " + hit.sim_z.toFixed(2),
  }));
  const outline: MultiLineString | undefined =
    city === "london" ? { type: "MultiLineString", coordinates: query.area } : undefined;
  return { dots, pins, outline };
}
export function fixedLayer(signal: AbortSignal): Promise<Layer> {
  if (link.kind === "atlas") return atlas(link.city, signal);
  if (link.kind === "graph") {
    const column = 2 + views.graph.steps.indexOf(link.hop);
    const dots = views.graph.points.map((row) => {
      const weight = row[column];
      const index = weight > 0 ? Math.round((255 * Math.log1p(900 * weight)) / Math.log(901)) : -1;
      return dot(row.slice(0, 2), index, "Weight " + weight.toPrecision(4));
    });
    return Promise.resolve({
      dots,
      pins: [{ location: views.graph.source, label: "", text: "Source" }],
    });
  }
  return archive(signal);
}

// Request full-detail November scores throughout the plate. At city scale
// use the catalogue's coarser tiles to bound the number of parallel requests.
export function brickLoader() {
  const cache = new Map<string, Dot[]>();
  return async (map: LibreMap, signal: AbortSignal): Promise<Layer> => {
    const bounds = map.getBounds();
    const nw = MercatorCoordinate.fromLngLat(bounds.getNorthWest());
    const se = MercatorCoordinate.fromLngLat(bounds.getSouthEast());
    let zoom = 13;
    while (zoom > 10 && (1 + (se.x - nw.x) * 2 ** zoom) * (1 + (se.y - nw.y) * 2 ** zoom) > 100) zoom--;
    const n = 2 ** zoom;
    const urls: string[] = [];
    for (let x = Math.floor(nw.x * n); x <= Math.floor(se.x * n); x++) {
      for (let y = Math.floor(nw.y * n); y <= Math.floor(se.y * n); y++) {
        urls.push(
          api +
            "scoring/results/" +
            link.city +
            "_512_8_45_8B/saved-142/revisions/catalog500-20261124-v1/tiles/" +
            [zoom, x, y].join("/") +
            ".geojson",
        );
      }
    }
    const tiles = await Promise.all(
      urls.map(async (url) => {
        const saved = cache.get(url);
        if (saved) return saved;
        const response = await get(url, signal);
        const data: GeoJSON.FeatureCollection<Point, { zscore: number }> = await response.json();
        const dots = data.features.map((f) => scored(f.geometry.coordinates, f.properties.zscore));
        cache.set(url, dots);
        if (cache.size > 160) cache.delete(cache.keys().next().value!);
        return dots;
      }),
    );
    return { dots: tiles.flat() };
  };
}
