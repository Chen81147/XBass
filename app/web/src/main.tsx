import React from "react";
import ReactDOM from "react-dom/client";
import SetupGate from "./Setup";
import "./styles.css";

// Apply the saved theme before the first paint so there is no flash of the
// defaults.
const savedTheme = localStorage.getItem("xbass:theme");
const theme = savedTheme === "light" ? "light" : "dark";
document.documentElement.dataset.theme = theme;

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <SetupGate />
  </React.StrictMode>,
);