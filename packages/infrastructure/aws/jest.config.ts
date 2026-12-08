import type { Config } from "jest";

const config: Config = {
  testEnvironment: "node",
  roots: ["<rootDir>/test"],
  testMatch: ["**/*.test.ts"],
  transform: {
    "^.+\\.tsx?$": "ts-jest",
  },
  moduleFileExtensions: ["ts", "tsx", "js", "jsx", "json", "node"],
  collectCoverageFrom: ["lib/**/*.ts", "!lib/**/*.d.ts"],
  coverageDirectory: "coverage",
  coverageReporters: ["text", "text-summary", "lcov"],
  // V8 coverage avoids the babel-istanbul minimatch v10 ESM crash that the
  // default (babel) provider hits on aws-cdk-lib imports under --coverage.
  coverageProvider: "v8",
  // Node reports the HOST's CPU count, not the container's cgroup quota, so
  // jest's default (cpus - 1) scales with whichever runner the job lands on.
  // Each worker loads all of aws-cdk-lib and holds V8 coverage until the final
  // merge, so a fixed width keeps peak memory a property of the suite rather
  // than of the machine that happened to run it.
  maxWorkers: 2,
  // Ratchet floor — only ever raise these. See CONTRIBUTING (coverage ratchet).
  coverageThreshold: {
    global: {
      statements: 87.0,
      branches: 93.1,
      functions: 92.6,
      lines: 87.0,
    },
  },
  verbose: true,
  testTimeout: 30000,
};

export default config;
