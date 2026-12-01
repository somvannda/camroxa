import { defineConfig } from "vitest/config";

/**
 * AI foundation tests import the vendored editor source directly. They run in
 * their own Vitest project so the desktop `tsc` config stays focused on the
 * shell and host code.
 */
export default defineConfig({
  test: {
    environment: "node",
    include: ["tests/ai/**/*.test.ts"],
  },
});
