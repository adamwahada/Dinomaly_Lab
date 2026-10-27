import react from "@vitejs/plugin-react";
import { defineConfig, type ProxyOptions } from "vite";

// Development and preview only: forward /api to a running backend. In
// production the HTTPS proxy serves the build and /api from one origin.
const target = process.env.DINOMALY_DEV_API ?? "https://127.0.0.1:8091";

const backend = new URL(target);
// A plain-HTTP backend is reached the way the production HTTPS proxy reaches
// it: the proxy says the request arrived over HTTPS (trusted from 127.0.0.1).
const viaHttpsProxy = backend.protocol === "http:";

const api: ProxyOptions = {
  target,
  changeOrigin: true,
  secure: false, // the Lab backend uses a self-signed certificate
  // The backend accepts writes only from its own origin; the dev server is a
  // different origin, so present the request as coming from the backend.
  headers: viaHttpsProxy
    ? { Origin: `https://${backend.host}`, "X-Forwarded-Proto": "https" }
    : { Origin: backend.origin },
};

export default defineConfig({
  plugins: [react()],
  server: { proxy: { "/api": api } },
  preview: { proxy: { "/api": api } },
  build: { outDir: "dist", sourcemap: true },
});
