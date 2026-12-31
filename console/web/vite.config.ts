import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

// The defaults match the macOS launcher. Environment overrides keep the API
// proxy aligned when a developer needs alternate local ports.
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ".", "CONSOLE_");
  const backendPort = env.CONSOLE_BACKEND_PORT || "8787";
  const frontendPort = Number(env.CONSOLE_FRONTEND_PORT || "5173");

  return {
    plugins: [react()],
    server: {
      port: frontendPort,
      proxy: {
        "/api": {
          target: `http://127.0.0.1:${backendPort}`,
          changeOrigin: true,
        },
      },
    },
  };
});
