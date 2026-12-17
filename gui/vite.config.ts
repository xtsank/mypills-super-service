import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  base: process.env.VITE_BASE_PATH || "/legacy/",
  plugins: [react()],
  server: {
    host: true,
    port: 5173,
    proxy: {
      "/api/": process.env.VITE_API_PROXY_TARGET || "http://127.0.0.1:8088"
    }
  },
  preview: {
    host: true,
    port: 5173
  }
});

