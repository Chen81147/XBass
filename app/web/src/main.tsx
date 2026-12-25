import React from "react";
import ReactDOM from "react-dom/client";
import SetupGate from "./Setup";
import "./styles.css";

// Apply the saved theme before mounting so there is no flash of the defaults.
// New installs default to the light theme; only an explicit "dark" opts out.
let savedTheme: string | null = null;
try {
  savedTheme = localStorage.getItem("xbass:theme");
} catch {
  // Storage may be unavailable; fall back to the light default.
}
const theme = savedTheme === "dark" ? "dark" : "light";
document.documentElement.dataset.theme = theme;

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <SetupGate />
  </React.StrictMode>,
);