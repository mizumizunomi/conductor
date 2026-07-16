import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Local dev tool for one user. The backend runs on :8787; proxy /api so the
// frontend can call it same-origin and CORS stays simple.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8787",
        changeOrigin: true,
      },
    },
  },
});
