import { defineConfig, loadEnv } from "vite";
import path from "path";
import { copyFileSync, mkdirSync, readdirSync } from "node:fs";

function copyDirSync(src: string, dest: string) {
  mkdirSync(dest, { recursive: true });
  for (const entry of readdirSync(src, { withFileTypes: true })) {
    const srcPath = path.join(src, entry.name);
    const destPath = path.join(dest, entry.name);
    if (entry.isDirectory()) copyDirSync(srcPath, destPath);
    else copyFileSync(srcPath, destPath);
  }
}

// https://vitejs.dev/config/
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  const proxy = {
    "/api": {
      target: process.env.ZHOUXU_API_TARGET || env.ZHOUXU_API_TARGET || "http://127.0.0.1:8010",
      changeOrigin: true,
      rewrite: (url: string) => url.replace(/^\/api/, ""),
    },
  };
  return {
    server: {
      host: "::",
      port: Number(process.env.ZHOUXU_WEB_PORT || env.ZHOUXU_WEB_PORT || 4173),
      strictPort: true,
      proxy,
      hmr: {
        overlay: false,
      },
    },
    preview: { proxy },
    esbuild: { jsx: "automatic" },
    plugins: [{
      name: "paper-reader-assets",
      closeBundle() {
        for (const folder of ["cmaps", "standard_fonts", "wasm"]) {
          copyDirSync(path.resolve(__dirname, "node_modules/pdfjs-dist", folder), path.resolve(__dirname, "dist/pdfjs", folder));
        }
      },
    }],
    resolve: {
      alias: {
        "@": path.resolve(__dirname, "./src"),
      },
    },
  };
});
