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

startMobileDiagnostics();
startDemoFrontendMonitor();

ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>
    <DemoErrorBoundary>
      {preset ? <PublishedMap /> : <App />}
    </DemoErrorBoundary>
  </React.StrictMode>
);

