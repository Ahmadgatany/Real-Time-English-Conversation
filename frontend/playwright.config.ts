import { defineConfig, devices } from "@playwright/test";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const tempDir = mkdtempSync(join(tmpdir(), "ielts-browser-e2e-"));
process.env.E2E_TEMP_DIR = tempDir;
const databasePath = join(tempDir, "e2e.sqlite").replaceAll("\\", "/");
const sharedEnv = {
  ENVIRONMENT: "test",
  E2E_TEST_MODE: "1",
  E2E_CONTROL_TOKEN: "local-e2e-control-token-only",
  E2E_TEMP_DIR: tempDir,
  DATABASE_URL: `sqlite+aiosqlite:///${databasePath}`,
  JWT_SECRET: "local-e2e-only-secret-with-32-plus-characters",
  GEMINI_API_KEY: "not-used-by-deterministic-test-provider",
  REDIS_URL: "redis://127.0.0.1:6379/0",
  CORS_ORIGINS: "http://127.0.0.1:3100",
  ALLOWED_HOSTS: "127.0.0.1,localhost",
  IELTS_PART1_QUESTIONS: "1",
  IELTS_PART3_QUESTIONS: "1",
  IELTS_PREPARATION_SECONDS: "60",
  IELTS_LONG_TURN_SECONDS: "120",
  REQUEST_RATE_LIMIT: "10000",
  REQUEST_RATE_WINDOW_SECONDS: "60",
  REALTIME_PROVIDER: "legacy",
  IELTS_TTS_MODE: "legacy",
  E2E_FAIL_FIRST_TTS: "1",
  NEXT_PUBLIC_API_URL: "http://127.0.0.1:8100",
  NEXT_PUBLIC_WS_URL: "ws://127.0.0.1:8100/ws/conversation",
  NEXT_TELEMETRY_DISABLED: "1",
  CI: "1",
};
Object.assign(process.env, sharedEnv);

export default defineConfig({
  testDir: "./e2e",
  testMatch: "**/*.pw.ts",
  fullyParallel: false,
  workers: 1,
  timeout: 180_000,
  expect: { timeout: 15_000 },
  reporter: "list",
  use: {
    ...devices["Desktop Chrome"],
    baseURL: "http://127.0.0.1:3100",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    video: "retain-on-failure",
    launchOptions: { args: ["--use-fake-device-for-media-stream", "--autoplay-policy=no-user-gesture-required"] },
  },
  webServer: [
    {
      command: "..\\backend\\.venv\\Scripts\\python.exe scripts\\e2e_server.py",
      cwd: "..\\backend",
      url: "http://127.0.0.1:8100/health",
      reuseExistingServer: false,
      timeout: 60_000,
      env: sharedEnv,
    },
    {
      command: "node e2e/start-frontend.mjs",
      cwd: ".",
      url: "http://127.0.0.1:3100",
      reuseExistingServer: false,
      timeout: 120_000,
      env: sharedEnv,
    },
  ],
  globalTeardown: "./e2e/global-teardown.ts",
});
