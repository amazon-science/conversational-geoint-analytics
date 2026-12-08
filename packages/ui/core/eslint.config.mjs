import js from "@eslint/js";
import globals from "globals";
import tseslint from "typescript-eslint";

export default tseslint.config(
  { ignores: ["dist", "node_modules", "coverage"] },
  {
    extends: [js.configs.recommended, ...tseslint.configs.recommended],
    files: ["**/*.ts"],
    languageOptions: {
      ecmaVersion: 2022,
      globals: globals.browser,
    },
    rules: {
      "@typescript-eslint/no-unused-vars": [
        "error",
        {
          argsIgnorePattern: "^_",
          varsIgnorePattern: "^_",
          caughtErrorsIgnorePattern: "^_",
        },
      ],
      // crypto.randomUUID only exists in secure contexts (https/localhost).
      // Review envs serve over plain HTTP on an ELB hostname, where it is
      // undefined and throws. Use generateUUID from src/utils/uuid instead.
      "no-restricted-properties": [
        "error",
        {
          object: "crypto",
          property: "randomUUID",
          message:
            "crypto.randomUUID is undefined in insecure contexts (plain-HTTP review envs). Use generateUUID from @fangorn/core instead.",
        },
      ],
    },
  },
  {
    // The helper itself is the one allowed call site; tests may stub/spy it.
    files: ["src/utils/uuid.ts", "__tests__/**"],
    rules: {
      "no-restricted-properties": "off",
    },
  }
);
