import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e",
  timeout: 60000,
  use: {
    baseURL: "http://127.0.0.1:5174",
    headless: true,
    launchOptions: {
      args: [
        "--use-fake-ui-for-media-stream",
        "--use-fake-device-for-media-stream",
      ],
    },
  },
  webServer: [
    {
      command:
        "cd ../backend && .\\.venv\\Scripts\\uvicorn.exe app.main:app --host 127.0.0.1 --port 8003",
      url: "http://127.0.0.1:8003/health",
      reuseExistingServer: false,
      timeout: 30000,
    },
    {
      command: "npm run dev -- --host 127.0.0.1 --port 5174",
      url: "http://127.0.0.1:5174",
      reuseExistingServer: false,
      timeout: 30000,
      env: {
        VITE_BACKEND_URL: "http://127.0.0.1:8003",
      },
    },
  ],
});
