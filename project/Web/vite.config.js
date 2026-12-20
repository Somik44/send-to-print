import { defineConfig } from "vite";

const apiTarget = "http://127.0.0.1:8000";

export default defineConfig({
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    proxy: {
      "/auth": { target: apiTarget, changeOrigin: true },
      "/orders": { target: apiTarget, changeOrigin: true },
      "/files": { target: apiTarget, changeOrigin: true },
    },
  },
});
