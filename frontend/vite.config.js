import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// In dev, /api is proxied to the local Python server (backend/local_server.py).
// On Amplify, set VITE_API_URL to the API Gateway URL from the SAM stack output.
export default defineConfig({
  plugins: [react()],
  server: { proxy: { "/api": "http://127.0.0.1:8787" } },
});
