import { defineConfig } from "@playwright/test";
import { login } from "./e2e/server";

export default defineConfig({
  testDir: "./e2e",
  globalSetup: "./e2e/server.ts",
  workers: 1,
  forbidOnly: true,
  reporter: "list",
  use: {
    launchOptions: { executablePath: process.env.CHROMIUM_PATH },
    trace: "retain-on-failure",
    extraHTTPHeaders: { "Tailscale-User-Login": login },
  },
});
