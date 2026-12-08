import nextJest from 'next/jest.js';

const createJestConfig = nextJest({
  // Provide the path to your Next.js app to load next.config.js and .env files in your test environment
  dir: './',
});

// Add any custom config to be passed to Jest
const config = {
  // Use V8 coverage instead of istanbul/babel to avoid minimatch v10 ESM issue
  coverageProvider: 'v8',
  coverageReporters: ['text', 'lcov'],

  // Without this, coverage is only computed over files a test happens to
  // import, so untested files are invisible instead of counting as 0%.
  collectCoverageFrom: [
    'app/**/*.{ts,tsx}',
    'components/**/*.{ts,tsx}',
    'hooks/**/*.{ts,tsx}',
    'lib/**/*.{ts,tsx}',
    '!**/*.d.ts',
    '!**/*.example.ts',
  ],

  // Ratchet floor — only ever raise these. See CONTRIBUTING (coverage ratchet).
  // Jest fails the run if coverage drops below any of these.
  // branches: 92.8 -> 92.7 when the flat-Script rework deleted the dead
  // plan-card renderer (a branch-heavy, fully-covered DAG-era file); removing
  // well-covered dead code lowers the aggregate without eroding real coverage,
  // so the floor is re-baselined to the post-deletion actual rather than backed
  // by artificial tests.
  coverageThreshold: {
    global: {
      statements: 91.8,
      branches: 92.7,
      functions: 92.7,
      lines: 91.8,
    },
  },

  // Add more setup options before each test is run
  setupFilesAfterEnv: ['<rootDir>/jest.setup.js'],

  // Indicate where test files are located
  testEnvironment: 'jest-environment-jsdom',

  // Match test files
  testMatch: [
    '**/__tests__/**/*.test.[jt]s?(x)',
    '**/?(*.)+(spec|test).[jt]s?(x)',
  ],

  // Exclude Playwright E2E tests from Jest
  testPathIgnorePatterns: ['/node_modules/', '<rootDir>/tests/e2e/'],

  // Transform TS/TSX/JS/JSX via babel with next/babel preset
  transform: {
    '^.+\\.(js|jsx|ts|tsx)$': ['babel-jest', { presets: ['next/babel'] }],
  },

  // Mock file imports for non-JS/TS files
  moduleNameMapper: {
    // Handle module aliases
    '^@/(.*)$': '<rootDir>/$1',
    // Mock problematic ESM modules
    '^nanoid$': '<rootDir>/__mocks__/nanoid.js',
    '^uncrypto$': '<rootDir>/__mocks__/uncrypto.js',
    '^react-markdown$': '<rootDir>/__mocks__/react-markdown.js',
    '^react-syntax-highlighter$': '<rootDir>/__mocks__/react-syntax-highlighter.js',
    '^react-syntax-highlighter/(.*)$': '<rootDir>/__mocks__/react-syntax-highlighter.js',
    // maplibre-gl v6 is ESM-only and GPU-bound: jest can't resolve it and jsdom
    // can't run it. map-viewport imports it directly (setWorkerUrl at load).
    '^maplibre-gl$': '<rootDir>/__mocks__/maplibre-gl.js',
    '^remark-gfm$': '<rootDir>/__mocks__/remark-plugin.js',
    '^remark-math$': '<rootDir>/__mocks__/remark-plugin.js',
    '^rehype-katex$': '<rootDir>/__mocks__/remark-plugin.js',
    // Mock lucide-react and all its internal paths
    '^lucide-react$': '<rootDir>/__mocks__/lucide-react.js',
    '^lucide-react/(.*)$': '<rootDir>/__mocks__/lucide-react.js',
    // Mock @radix-ui/react-slot specifically (used internally by primitives)
    '^@radix-ui/react-slot$': '<rootDir>/__mocks__/@radix-ui/react-slot.js',
    // Handle CSS imports
    '^.+\\.(css|sass|scss)$': '<rootDir>/__mocks__/styleMock.js',
    // Handle image imports
    '^.+\\.(png|jpg|jpeg|gif|webp|avif|ico|bmp)$':
      '<rootDir>/__mocks__/fileMock.js',
    // Handle SVG imports
    '^.+\\.svg$': '<rootDir>/__mocks__/svgMock.js',
  },
};

// better-auth and its runtime dependencies ship only ES modules, so the sign-in
// contract test (__tests__/lib/auth/sign-in-contract.test.ts) needs them
// transformed like source. next/jest only exempts Next's transpilePackages from
// its node_modules ignore pattern, so these are added to that exemption.
const ESM_ONLY_PACKAGES = [
  'better-auth',
  '@better-auth',
  'better-call',
  '@better-fetch',
  'jose',
  'defu',
  'nanostores',
  '@noble',
  'kysely',
  'rou3',
];

// createJestConfig is exported this way to ensure that next/jest can load the Next.js config which is async
export default async () => {
  const resolved = await createJestConfig(config)();
  const [nodeModules, ...rest] = resolved.transformIgnorePatterns;
  return {
    ...resolved,
    transformIgnorePatterns: [
      nodeModules.replace('(?!(', `(?!(${ESM_ONLY_PACKAGES.join('|')}|`),
      ...rest,
    ],
  };
};
