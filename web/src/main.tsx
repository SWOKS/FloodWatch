import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "@fontsource-variable/manrope";
import "@fontsource-variable/jetbrains-mono";
import MonitoringPage from "./monitoring/MonitoringPage";
import ModelReport from "./models/ModelReport";
import "./styles.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    {window.location.pathname === "/models" ? <ModelReport /> : <MonitoringPage />}
  </StrictMode>,
);
