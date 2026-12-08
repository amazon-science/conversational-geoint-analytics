import { defineConfig } from "vitest/config";

export default defineConfig({
    test: {
        environment: "jsdom",
        globals: true,
        include: ["__tests__/**/*.test.{ts,tsx}"],
        setupFiles: ["./vitest.setup.ts"],
        coverage: {
            provider: "v8",
            reporter: ["text", "lcov"],
            include: ["src/**/*.{ts,tsx}"],
            // Ratchet floor — only ever raise these. See CONTRIBUTING (coverage ratchet).
            thresholds: {
                statements: 90.2,
                branches: 86.2,
                functions: 79.5,
                lines: 90.2,
            },
        },
    },
});
