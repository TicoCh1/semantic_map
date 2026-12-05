import { useEffect, useRef, useState } from "react";
import * as ml from "maplibre-gl";
import { basemapById, basemapStyle } from "../state/basemaps";
import { fitPlate } from "./routes";
import {
  brickLoader,
  coverage,
  fixedLayer,
  frame,
  inspection,
  legend,
  link,
  palette,
  plate,
  title,
  type Layer,
  type Pin,
} from "./data";
import "./replay.css";

function selectedPhoto() {
  const id = Number(new URLSearchParams(location.search).get("panorama"));
  return inspection.find((p) => p.id === id);
}
export default function ReplayMap() {
  const host = useRef<HTMLDivElement>(null);
  const [photo, setPhoto] = useState(selectedPhoto);
  const [status, setStatus] = useState("Loading…");
  const [match, setMatch] = useState("");
  const markers = useRef<ml.Marker[]>([]);
  function selectPhoto(id?: number) {
    const url = new URL(location.href);
    if (id) url.searchParams.set("panorama", String(id));
    else url.searchParams.delete("panorama");
    history.replaceState(null, "", url);
    setPhoto(selectedPhoto());
  }
  useEffect(() => {
    for (const marker of markers.current) {
      const button = marker.getElement();
      if (button.dataset.photo)
        button.setAttribute("aria-pressed", String(Number(button.dataset.photo) === photo?.id));
    }
  }, [photo]);
  useEffect(() => {
    document.title = plate.city + " · " + title + " | Semantic Map";
    const map = new ml.Map({
      container: host.current!,
      style: basemapStyle(basemapById("openfreemap_dark")),
      center: [frame.center[0], frame.center[1]],
      zoom: 12,
      minZoom: 9,
      maxZoom: 19,
      renderWorldCopies: false,
      dragRotate: false,
      maxPitch: 0,
    });
    map.touchZoomRotate.disableRotation();
    map.addControl(new ml.NavigationControl({ showCompass: false }));
    const fit = () => fitPlate(map, frame.center, frame.widthMetres, frame.aspect, 24);
    fit();
    let moved = false;
    map.on("movestart", (e) => {
      if (e.originalEvent) moved = true;
    });
    map.on("resize", () => {
      if (!moved) fit();
    });
    let controller = new AbortController();
    const loadBrick = brickLoader();
    function pin(p: Pin) {
      const button = document.createElement("button");
      button.className = "urban-pin" + (!p.label ? " source" : "");
      button.textContent = p.label;
      if (link.kind === "atlas" && p.label === "1") button.classList.add("first-match");
      button.title = p.text;
      button.setAttribute("aria-label", (p.label + " " + p.text).trim());
      if (p.id) {
        button.dataset.photo = String(p.id);
        button.setAttribute("aria-pressed", String(selectedPhoto()?.id === p.id));
        button.onclick = () => selectPhoto(p.id);
      } else button.onclick = () => setMatch(p.text);
      markers.current.push(
        new ml.Marker({ element: button }).setLngLat([p.location[0], p.location[1]]).addTo(map),
      );
    }
    function display(layer: Layer) {
      const data: GeoJSON.FeatureCollection = { type: "FeatureCollection", features: layer.dots };
      const existing = map.getSource<ml.GeoJSONSource>("samples");
      if (existing) existing.setData(data);
      else {
        map.addSource("samples", { type: "geojson", data, maxzoom: 15, buffer: 16 });
        const compact = map.getContainer().clientWidth < 660;
        const radius = link.kind === "graph" ? (compact ? 3.5 : 5.5)
          : coverage ? (compact ? 0.55 : 0.85)
          : link.kind === "atlas" ? (compact ? 0.85 : 1.25)
          : compact ? 1 : 1.8;
        const baseZoom = Math.min(15, Math.max(9, map.getZoom()));
        map.addLayer({
          id: "scores",
          type: "circle",
          source: "samples",
          layout: { "circle-sort-key": ["get", "index"] },
          paint: {
            "circle-color": ["get", "color"],
            "circle-stroke-width": 0,
            "circle-radius": [
              "interpolate",
              ["exponential", 1.65],
              ["zoom"],
              baseZoom - 2,
              0.65,
              baseZoom,
              ["case", ["<", ["get", "index"], 0], 1.6, radius],
              baseZoom + 4,
              7,
            ],
          },
        });
        if (layer.outline) {
          map.addSource("outline", { type: "geojson", data: layer.outline });
          map.addLayer({
            id: "outline",
            type: "line",
            source: "outline",
            paint: { "line-color": "#ffc182", "line-width": 1.6 },
          });
        }
        layer.pins?.forEach(pin);
        if (link.kind === "atlas" && layer.pins?.length) setMatch("1 · " + layer.pins[0].text);
        map.on("click", "scores", (e) => {
          const point = e.features?.[0];
          if (point)
            new ml.Popup({ closeButton: false })
              .setLngLat(e.lngLat)
              .setText(point.properties.value)
              .addTo(map);
        });
      }
    }
    async function refresh() {
      controller.abort();
      controller = new AbortController();
      const { signal } = controller;
      setStatus("Loading…");
      try {
        const layer = await (link.kind === "live" ? loadBrick(map, signal) : fixedLayer(signal));
        if (signal.aborted) return;
        display(layer);
        const count = layer.dots.length;
        const rendered = () => {
          if (signal.aborted) return;
          if (!map.isSourceLoaded("samples")) return;
          if (layer.outline && !map.isSourceLoaded("outline")) return;
          map.off("render", rendered);
          setStatus(count.toLocaleString("en-GB") + " points");
        };
        map.on("render", rendered);
        signal.addEventListener("abort", () => map.off("render", rendered), { once: true });
        map.triggerRepaint();
      } catch (error) {
        if (!signal.aborted)
          setStatus(error instanceof Error ? error.message : "Could not load this map");
      }
    }
    map.once("style.load", () => {
      void refresh();
      if (link.kind === "live") map.on("moveend", refresh);
    });
    return () => {
      controller.abort();
      markers.current.forEach((marker) => marker.remove());
      markers.current = [];
      map.remove();
    };
  }, []);
  const back = link.kind === "atlas" || link.kind === "graph" ? "./?view=atlas&query=st_pauls" : "./";
  return (
    <main className="urban-replay">
      <header>
        <div>
          <a href={back}>Semantic Map ↗</a>
          <h1>
            {plate.city} · {title}
          </h1>
        </div>
        {!coverage && (
          <div className="urban-key">
            <div style={{ background: "linear-gradient(90deg," + palette.join(",") + ")" }} />
            {link.kind === "graph" ? (
              <>
                Low weight<span>High weight</span>
              </>
            ) : (
              <>
                z {legend[0].toFixed(2)}
                <span>{legend[1].toFixed(2)}</span>
              </>
            )}
          </div>
        )}
        <div className="urban-info">
          <output>{status}</output>
          {match && <div>{match}</div>}
        </div>
      </header>
      <div className="urban-stage">
        <div ref={host} className="urban-map" />
        {photo && (
          <aside>
            <button onClick={() => selectPhoto()} aria-label="Close panorama">
              ×
            </button>
            <strong>
              {photo === inspection[0] ? "A" : "B"} · Panorama {photo.id}
            </strong>
            <div>
              {photo.date.slice(0, 4)}-{photo.date.slice(4)} · z = {photo.score}
            </div>
            <a href={"./urban/" + photo.id + ".webp"} target="_blank" rel="noreferrer">
              <img src={"./urban/" + photo.id + ".webp"} alt={"London panorama " + photo.id} />
            </a>
          </aside>
        )}
      </div>
    </main>
  );
}
