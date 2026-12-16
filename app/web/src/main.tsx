import React from "react";
import ReactDOM from "react-dom/client";
import SetupGate from "./Setup";
import "./styles.css";

// Apply the saved theme before the first paint so there is no flash.
const savedTheme = localStorage.getItem("xdrumer:theme");
document.documentElement.dataset.theme = savedTheme === "light" ? "light" : "dark";

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <SetupGate />
  </React.StrictMode>,
);