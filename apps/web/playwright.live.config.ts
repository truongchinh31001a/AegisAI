import { defineConfig, devices } from "@playwright/test";

// Explicitly opt-in: never run real inference as part of the offline/CI suite.
export default defineConfig({
  testDir: "./e2e",
  testMatch: "**/*.live.spec.ts",
  outputDir: "./test-results/live",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 180_000,
  reporter: "list",
  use: {
    baseURL: "http://127.0.0.1:3000",
    trace: "retain-on-failure",
  },
  projects: [
    { name: "live-desktop", use: { ...devices["Desktop Chrome"] } },
    {
      name: "live-mobile",
      use: { ...devices["iPhone 13"], browserName: "chromium" },
    },
  ],
});
