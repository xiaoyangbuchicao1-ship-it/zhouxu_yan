import { createRoot } from "react-dom/client";
import App from "./app/App.tsx";
import "./index.css";
import "./shared/styles/tokens.css";
import "./shared/styles/kit.css";

createRoot(document.getElementById("root")!).render(<App />);
