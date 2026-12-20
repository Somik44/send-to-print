import { defineConfig } from "vite";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const apiTarget = "http://127.0.0.1:8000";
const webDir = path.dirname(fileURLToPath(import.meta.url));
const adminDir = path.resolve(webDir, "../admin");

function serveAdminPanel(server) {
  server.middlewares.use((req, res, next) => {
    let requestUrl;
    try {
      requestUrl = new URL(req.url || "/", "http://vite.local");
    } catch {
      return next();
    }

    if (requestUrl.pathname !== "/admin-panel" && !requestUrl.pathname.startsWith("/admin-panel/")) {
      return next();
    }
    if (req.method !== "GET" && req.method !== "HEAD") return next();

    let relativePath;
    try {
      relativePath = decodeURIComponent(requestUrl.pathname.slice("/admin-panel".length) || "/");
    } catch {
      res.statusCode = 400;
      res.end("Invalid path");
      return;
    }
    if (relativePath === "/" || relativePath.endsWith("/")) relativePath += "index.html";

    const filePath = path.resolve(adminDir, `.${relativePath}`);
    if (filePath !== adminDir && !filePath.startsWith(`${adminDir}${path.sep}`)) {
      res.statusCode = 403;
      res.end("Forbidden");
      return;
    }

    fs.readFile(filePath, (error, contents) => {
      if (error) {
        res.statusCode = error.code === "ENOENT" ? 404 : 500;
        res.end(error.code === "ENOENT" ? "Not found" : "Unable to read file");
        return;
      }

      const contentTypes = {
        ".html": "text/html; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".js": "text/javascript; charset=utf-8",
        ".png": "image/png",
        ".ico": "image/x-icon",
      };
      res.statusCode = 200;
      res.setHeader("Content-Type", contentTypes[path.extname(filePath).toLowerCase()] || "application/octet-stream");
      res.setHeader("Cache-Control", "no-cache");
      res.end(req.method === "HEAD" ? undefined : contents);
    });
  });
}

export default defineConfig({
  plugins: [{
    name: "serve-admin-panel",
    configureServer: serveAdminPanel,
  }],
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    proxy: {
      "/auth": { target: apiTarget, changeOrigin: true },
      "/admin/": { target: apiTarget, changeOrigin: true },
      "/orders": { target: apiTarget, changeOrigin: true },
      "/files": { target: apiTarget, changeOrigin: true },
    },
  },
});
