import type { Map as LibreMap } from "maplibre-gl";

const params = new URLSearchParams(location.search);
const city = params.get("city") ?? "";
const view = params.get("view");
const hop = params.get("hop");
const key = params.get("caadria") ?? "";
const cities = ["london", "shanghai", "new_york", "rome"] as const;
type City = (typeof cities)[number];

function readLink() {
  if (/^(london|shanghai|new_york|rome)-(coverage|brick)$|^london-(vegetation|shops|stone)$/.test(key))
    return { kind: "archive", key, city: key.split("-")[0] as City } as const;
  if (view === "cities" && params.get("prompt") === "saved-142" && ["london", "shanghai"].includes(city))
    return { kind: "live", key: city + "-brick", city: city as City } as const;
  if (view === "atlas" && params.get("query") === "st_pauls" && cities.some((id) => id === city)) {
    if (city === "london" && hop !== null && ["0", "1", "2", "4"].includes(hop))
      return { kind: "graph", key: "london-coverage", city, hop: Number(hop) } as const;
    if (hop === null) return { kind: "atlas", key: city + "-coverage", city: city as City } as const;
  }
}
export const replay = readLink();
export const linkedKm =
  view === "tsne" && city === "london" && ["2", "4", "8", "16", "32"].includes(params.get("km") ?? "")
    ? Number(params.get("km"))
    : undefined;

// MapLibre uses a 512 px world at zoom zero. Derive zoom from the plate's
// measured span so a portrait screen and a landscape screen both contain it.
export function fitPlate(
  map: LibreMap,
  center: number[],
  widthMetres: number,
  aspect: number,
  margin = 16,
) {
  const host = map.getContainer();
  const width = Math.max(
    1,
    Math.min(host.clientWidth - 2 * margin, (host.clientHeight - 2 * margin) * aspect),
  );
  const world = 40075016.686 * Math.cos((center[1] * Math.PI) / 180);
  map.jumpTo({ center: [center[0], center[1]], zoom: Math.log2((width * world) / (512 * widthMetres)) });
}
