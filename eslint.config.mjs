import importPlugin from "eslint-plugin-import";
import boundariesPlugin from "eslint-plugin-boundaries";
import tsParser from "@typescript-eslint/parser";

import { localPlugin } from "./eslint-local-rules/index.mjs";

const sourceFiles = [
  "apps/**/*.{js,cjs,mjs,jsx,ts,tsx}",
  "packages/**/*.{js,cjs,mjs,jsx,ts,tsx}",
];

const testFiles = [
  "**/*.{test,spec}.{js,cjs,mjs,jsx,ts,tsx}",
  "**/*.{test,spec}.jest.{js,cjs,mjs}",
];

export default [
  {
    ignores: [
      "**/node_modules/**",
      "**/coverage/**",
      "**/.next/**",
      "**/dist/**",
      "**/.turbo/**",
    ],
  },
  {
    files: sourceFiles,
    languageOptions: {
      ecmaVersion: "latest",
      sourceType: "module",
      parserOptions: {
        ecmaFeatures: {
          jsx: true,
        },
      },
    },
    plugins: {
      import: importPlugin,
      boundaries: boundariesPlugin,
      local: localPlugin,
    },
    settings: {
      "boundaries/dependency-nodes": ["import", "export"],
      "boundaries/elements": [],
    },
    rules: {
      "max-lines": [
        "warn",
        { max: 300, skipBlankLines: true, skipComments: true },
      ],
      "max-lines-per-function": [
        "warn",
        { max: 60, skipBlankLines: true, skipComments: true },
      ],
      "max-params": ["warn", { max: 3 }],
      "max-statements": ["warn", { max: 15 }],
      "import/no-cycle": "error",
      "import/no-default-export": "error",
      "local/index-reexports-only": "error",
      "local/main-no-exports": "error",
      "local/no-classes-for-data": "error",
      "local/predicate-boolean-names": "error",
      "local/primary-export-name": "error",
      "local/require-directory-index": "error",
      "local/require-function-jsdoc": "error",
    },
  },
  {
    files: ["apps/**/*.{ts,tsx}", "packages/**/*.{ts,tsx}"],
    languageOptions: {
      parser: tsParser,
    },
  },
  {
    files: testFiles,
    rules: {
      "max-lines": "off",
      "max-lines-per-function": "off",
      "max-params": "off",
      "max-statements": "off",
    },
  },
  {
    files: [
      "architecture-fitness.config.mjs",
      "eslint.config.mjs",
      "eslint-local-rules.test.js",
      "eslint-local-rules/**/*.mjs",
      "scripts/**/*.mjs",
    ],
    languageOptions: {
      ecmaVersion: "latest",
      sourceType: "module",
    },
    plugins: {
      import: importPlugin,
    },
    rules: {
      "import/no-cycle": "error",
      "import/no-default-export": "error",
    },
  },
  {
    files: ["eslint.config.mjs", "architecture-fitness.config.mjs"],
    rules: {
      "import/no-default-export": "off",
    },
  },
];
