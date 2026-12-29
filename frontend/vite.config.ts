import path from "node:path";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// During development the React app runs on http://localhost:5173 and sends every /api request to the FastAPI
// server (port 8010 on this machine), so the browser sees one site: no CORS problems, and the login cookie works.
export default defineConfig({
  plugins: [react()],
  resolve: { alias: { "@": path.resolve(__dirname, "src") } },
  server: {
    port: 5173,
    proxy: {
      "/api": { target: process.env.CAREVOICE_API ?? "http://127.0.0.1:8010", changeOrigin: true },
    },
  },
});
