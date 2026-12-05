import React from "react";
import ReactDOM from "react-dom/client";
import "maplibre-gl/dist/maplibre-gl.css";
import "./styles/app.css";
import "@form-glass/react/styles.css";
import "./styles/minimal.css";
import "./styles/glass.css";
import { PublishedMap, preset } from "./PublishedMap";
import { App } from "./App";
import { DemoErrorBoundary } from "./components/DemoErrorBoundary";
import { startDemoFrontendMonitor } from "./state/demoMonitor";
import { startMobileDiagnostics } from "./state/mobileDiagnostics";

import { replay } from "./replay/routes";
const ReplayMap = React.lazy(() => import("./replay/ReplayMap"));
startMobileDiagnostics();
startDemoFrontendMonitor();

ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>
    <DemoErrorBoundary>
      {preset ? <PublishedMap /> : replay ? <React.Suspense fallback={<div>Loading map…</div>}><ReplayMap /></React.Suspense> : <App />}
    </DemoErrorBoundary>
  </React.StrictMode>
);
