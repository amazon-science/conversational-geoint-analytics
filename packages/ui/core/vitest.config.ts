import { defineConfig } from "vitest/config";

export default defineConfig({
    test: {
        environment: "node",
        globals: true,
        include: ["__tests__/**/*.test.ts"],
        coverage: {
            provider: "v8",
            reporter: ["text", "lcov"],
            include: ["src/**/*.ts"],
            // Ratchet floor — only ever raise these. See CONTRIBUTING (coverage ratchet).
            // Thresholds re-baselined for vitest v4 (v8 coverage measurement changed).
            thresholds: {
                statements: 95.3,
                branches: 94.0,
                functions: 93.0,
                lines: 95.3,
            },
        },
    },
});
