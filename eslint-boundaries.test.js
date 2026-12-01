import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";

import { ESLint } from "eslint";

import {
  createArchitectureBoundaryConfig,
  getSourceRoots,
} from "./eslint-boundaries/createArchitectureBoundaryConfig.mjs";
import { validateBoundaryConfig } from "./eslint-boundaries/validateBoundaryConfig.mjs";
import { boundaryConfig as monorepoConfig } from "./examples/monorepo/boundaries.config.mjs";
import { boundaryConfig as singlePackageConfig } from "./examples/single-package/boundaries.config.mjs";

/**
 * Write a source file so ESLint can resolve local imports in the temporary repo.
 *
 * @param {string} repoRoot The temporary repository root.
 * @param {string} relativePath The file path relative to the repository.
 * @param {string} source Source text to write.
 * @returns {string} The absolute path passed to ESLint.
 */
function writeFile(repoRoot, relativePath, source) {
  const filePath = path.join(repoRoot, relativePath);
  fs.mkdirSync(path.dirname(filePath), { recursive: true });
  fs.writeFileSync(filePath, source);
  return filePath;
}

/**
 * Lint files using the real translator and the import targets named by the test.
 *
 * @param {import("node:test").TestContext} t Registers temporary repository cleanup.
 * @param {object} config The boundary registry for this scenario.
 * @param {string[]} [importTargets] Repository-relative files needed for import resolution.
 * @returns {(relativePath: string, source: string) => Promise<import("eslint").Linter.LintMessage[]>}
 * A function that lints a source file and returns its complete list of diagnostics.
 */
function createLintFixture(t, config, importTargets = []) {
  const repoRoot = fs.mkdtempSync(
    path.join(os.tmpdir(), "architecture-boundaries-"),
  );
  t.after(() => fs.rmSync(repoRoot, { recursive: true, force: true }));

  for (const target of importTargets) {
    writeFile(repoRoot, target, "export {};\n");
  }

  const eslint = new ESLint({
    cwd: repoRoot,
    overrideConfigFile: true,
    overrideConfig: [
      {
        files: ["**/*.{js,cjs,mjs,jsx,ts,cts,mts,tsx}"],
        languageOptions: { ecmaVersion: "latest", sourceType: "module" },
      },
      createArchitectureBoundaryConfig({ boundaryConfig: config, repoRoot }),
    ],
  });

  return async function lint(relativePath, source) {
    const filePath = writeFile(repoRoot, relativePath, source);
    const [result] = await eslint.lintText(source, { filePath });
    return result.messages;
  };
}

/**
 * Check the complete diagnostic list, including the import line and reported reason.
 *
 * @param {import("eslint").Linter.LintMessage[]} messages All diagnostics for one file.
 * @param {string} ruleId Expected ESLint rule.
 * @param {number} line Source line that should be rejected.
 * @param {RegExp} reason Expected text identifying the rejected target or policy.
 * @returns {void}
 */
function assertOnlyDiagnostic(messages, ruleId, line, reason) {
  assert.deepEqual(
    messages.map((message) => [message.ruleId, message.line]),
    [[ruleId, line]],
    JSON.stringify(messages, null, 2),
  );
  assert.match(messages[0].message, reason);
}

test("accepts the shipped single-package registry", () => {
  assert.equal(validateBoundaryConfig(singlePackageConfig), singlePackageConfig);
});

test("accepts the shipped monorepo registry", () => {
  assert.equal(validateBoundaryConfig(monorepoConfig), monorepoConfig);
});

test("returns the root src directory for the single-package example", () => {
  assert.deepEqual(getSourceRoots(singlePackageConfig), ["src"]);
});

test("returns the app and two package source roots for the monorepo example", () => {
  assert.deepEqual(getSourceRoots(monorepoConfig), [
    "apps/customer-portal/src",
    "packages/commerce/src",
    "packages/generated-api/src",
  ]);
});

test("rejects a workspace dependency on an unknown workspace", () => {
  const config = structuredClone(monorepoConfig);
  config.workspaces.portal.allowedWorkspaceDependencies = ["missing"];

  assert.throws(() => validateBoundaryConfig(config), {
    message: "Workspace 'portal' references unknown workspace 'missing'.",
  });
});

test("rejects a dependency cycle from order-intake to order-history and back", () => {
  const config = structuredClone(singlePackageConfig);
  const modules = config.workspaces.application.modules;
  modules["order-intake"].allowedModuleDependencies = ["order-history"];
  modules["order-history"].allowedModuleDependencies = ["order-intake"];

  assert.throws(() => validateBoundaryConfig(config), {
    message: "module dependency graph for workspace 'application' contains a permitted cycle: " +
      "order-intake -> order-history -> order-intake.",
  });
});

test("rejects a wildcard in a module's external provider permissions", () => {
  const config = structuredClone(singlePackageConfig);
  const history = config.workspaces.application.modules["order-history"];
  history.allowedExternalDependencies = ["@vendor/*"];

  assert.throws(() => validateBoundaryConfig(config), {
    message: "module 'application/order-history'.allowedExternalDependencies must contain exact external import specifiers.",
  });
});

test("requires a reason for a technical workspace exception", () => {
  const config = structuredClone(monorepoConfig);
  const workspace = config.workspaces["generated-api"];
  workspace.architectureRole = "documented-technical-exception";
  delete workspace.exceptionReason;

  assert.throws(() => validateBoundaryConfig(config), {
    message: "workspace 'generated-api'.exceptionReason must explain the concrete technical exception.",
  });
});

test("requires a reason for a technical module exception", () => {
  const config = structuredClone(monorepoConfig);
  const client = config.workspaces["generated-api"].modules.client;
  client.architectureRole = "documented-technical-exception";
  delete client.exceptionReason;

  assert.throws(() => validateBoundaryConfig(config), {
    message: "module 'generated-api/client'.exceptionReason must explain the concrete technical exception.",
  });
});

test("a declared module edge allows the public index and rejects a private file", async (t) => {
  const config = structuredClone(monorepoConfig);
  config.workspaces.portal.modules.checkout.allowedModuleDependencies = ["order-tracking"];
  const lint = createLintFixture(t, config, [
    "apps/customer-portal/src/order-tracking/index.js",
    "apps/customer-portal/src/order-tracking/internal.js",
  ]);

  const messages = await lint(
    "apps/customer-portal/src/checkout/use-order.js",
    [
      'import "../order-tracking/index.js";',
      'import "../order-tracking/internal.js";',
    ].join("\n"),
  );

  assertOnlyDiagnostic(
    messages,
    "boundaries/dependencies",
    2,
    /to elements of type "module:portal\/order-tracking"/u,
  );
});

test("reports a file in an undeclared module of a registered workspace", async (t) => {
  const config = structuredClone(monorepoConfig);
  config.workspaces.portal.modules = {};
  config.workspaces.portal.compositionFiles = {};
  const lint = createLintFixture(t, config);

  const messages = await lint(
    "apps/customer-portal/src/undeclared/example.js",
    "export {};",
  );

  assertOnlyDiagnostic(
    messages,
    "boundaries/no-unknown-files",
    1,
    /does not belong to any known element/u,
  );
});

test("reports an undeclared workspace inside a production source glob", async (t) => {
  const config = structuredClone(monorepoConfig);
  config.productionFiles = ["apps/*/src/**/*.js"];
  const lint = createLintFixture(t, config);

  const messages = await lint("apps/undeclared/src/new-concept/example.js", "export {};");

  assertOnlyDiagnostic(
    messages,
    "boundaries/no-unknown-files",
    1,
    /does not belong to any known element/u,
  );
});

test("a declared workspace edge allows its exact package root and rejects a package subpath", async (t) => {
  const config = structuredClone(monorepoConfig);
  config.workspaces.portal.allowedWorkspaceDependencies = ["commerce"];
  config.workspaces.commerce.packageName = "@example/commerce";
  const lint = createLintFixture(t, config);

  const messages = await lint(
    "apps/customer-portal/src/checkout/use-commerce.js",
    [
      'import "@example/commerce";',
      'import "@example/commerce/private.js";',
    ].join("\n"),
  );

  assertOnlyDiagnostic(
    messages,
    "boundaries/dependencies",
    2,
    /module source "@example\/commerce"/u,
  );
});

test("rejects the exact package root of a registered workspace when the importing workspace has no edge", async (t) => {
  const config = structuredClone(monorepoConfig);
  config.workspaces.portal.allowedWorkspaceDependencies = [];
  config.workspaces.commerce.packageName = "@example/commerce";
  const lint = createLintFixture(t, config);

  const messages = await lint(
    "apps/customer-portal/src/checkout/use-commerce.js",
    'import "@example/commerce";',
  );

  assertOnlyDiagnostic(
    messages,
    "boundaries/dependencies",
    1,
    /module source "@example\/commerce"/u,
  );
});

test("rejects a relative import into a workspace even when its package root is permitted", async (t) => {
  const config = structuredClone(monorepoConfig);
  config.workspaces.portal.allowedWorkspaceDependencies = ["commerce"];
  const lint = createLintFixture(t, config, ["packages/commerce/src/ordering/index.js"]);

  const messages = await lint(
    "apps/customer-portal/src/checkout/use-commerce.js",
    'import "../../../../packages/commerce/src/ordering/index.js";',
  );

  assertOnlyDiagnostic(
    messages,
    "boundaries/dependencies",
    1,
    /to elements of type "module:commerce\/ordering"/u,
  );
});

test("only the module that lists react may import it", async (t) => {
  const config = structuredClone(monorepoConfig);
  const modules = config.workspaces.portal.modules;
  modules.checkout.allowedExternalDependencies = ["react"];
  modules["order-tracking"].allowedExternalDependencies = [];
  const lint = createLintFixture(t, config);

  const checkout = await lint(
    "apps/customer-portal/src/checkout/view.js",
    'import "react";',
  );
  const tracking = await lint(
    "apps/customer-portal/src/order-tracking/view.js",
    'import "react";',
  );

  assert.deepEqual(checkout, []);
  assertOnlyDiagnostic(tracking, "boundaries/dependencies", 1, /module source "react"/u);
});

test("only the module that lists node:fs may import it", async (t) => {
  const config = structuredClone(monorepoConfig);
  const modules = config.workspaces.portal.modules;
  modules.checkout.allowedCoreDependencies = [];
  modules["order-tracking"].allowedCoreDependencies = ["node:fs"];
  const lint = createLintFixture(t, config);

  const checkout = await lint(
    "apps/customer-portal/src/checkout/storage.js",
    'import "node:fs";',
  );
  const tracking = await lint(
    "apps/customer-portal/src/order-tracking/storage.js",
    'import "node:fs";',
  );

  assertOnlyDiagnostic(checkout, "boundaries/dependencies", 1, /module source "node:fs"/u);
  assert.deepEqual(tracking, []);
});

for (const [syntax, statement] of [
  ["a re-export", 'export { price } from "left-pad";'],
  ["require()", 'require("left-pad");'],
  ["dynamic import()", 'await import("left-pad");'],
]) {
  test(`rejects an undeclared provider accessed through ${syntax}`, async (t) => {
    const config = structuredClone(monorepoConfig);
    config.workspaces.portal.modules.checkout.allowedExternalDependencies = [];
    const lint = createLintFixture(t, config);

    const messages = await lint("apps/customer-portal/src/checkout/use-provider.js", statement);

    assertOnlyDiagnostic(
      messages,
      "boundaries/dependencies",
      1,
      /module source "left-pad"/u,
    );
  });
}

test("a production module cannot import a test helper in its own module", async (t) => {
  const config = structuredClone(monorepoConfig);
  config.testFilePatterns = ["**/*.test.js"];
  const lint = createLintFixture(t, config, [
    "apps/customer-portal/src/checkout/helper.test.js",
  ]);

  const messages = await lint(
    "apps/customer-portal/src/checkout/use-helper.js",
    'import "./helper.test.js";',
  );

  assertOnlyDiagnostic(
    messages,
    "boundaries/dependencies",
    1,
    /^Production code may not import test files\.$/u,
  );
});

test("a colocated test can import private files in its own module", async (t) => {
  const config = structuredClone(monorepoConfig);
  config.testFilePatterns = ["**/*.test.js"];
  const lint = createLintFixture(t, config, [
    "apps/customer-portal/src/checkout/internal.js",
  ]);

  const messages = await lint(
    "apps/customer-portal/src/checkout/use-helper.test.js",
    'import "./internal.js";',
  );

  assert.deepEqual(messages, []);
});

test("a composition file may import a declared module's index and cannot import its private files", async (t) => {
  const config = structuredClone(singlePackageConfig);
  const main = config.workspaces.application.compositionFiles["main.ts"];
  main.allowedModuleDependencies = ["order-intake"];
  const lint = createLintFixture(t, config, [
    "src/order-intake/index.js",
    "src/order-intake/internal.js",
  ]);

  const messages = await lint(
    "src/main.ts",
    [
      'import "./order-intake/index.js";',
      'import "./order-intake/internal.js";',
    ].join("\n"),
  );

  assertOnlyDiagnostic(
    messages,
    "boundaries/dependencies",
    2,
    /to elements of type "module:application\/order-intake"/u,
  );
});

test("a composition file reports the production-to-test violation for a private test helper", async (t) => {
  const config = structuredClone(singlePackageConfig);
  const main = config.workspaces.application.compositionFiles["main.ts"];
  main.allowedModuleDependencies = ["order-intake"];
  config.testFilePatterns = ["**/*.test.js"];
  const lint = createLintFixture(t, config, ["src/order-intake/helper.test.js"]);

  const messages = await lint("src/main.ts", 'import "./order-intake/helper.test.js";');

  assertOnlyDiagnostic(
    messages,
    "boundaries/dependencies",
    1,
    /^Production code may not import test files\.$/u,
  );
});

test("a composition file cannot import a permitted public index classified as a test", async (t) => {
  const config = structuredClone(singlePackageConfig);
  const main = config.workspaces.application.compositionFiles["main.ts"];
  main.allowedModuleDependencies = ["order-intake"];
  config.testFilePatterns = ["**/index.ts"];
  const lint = createLintFixture(t, config, [
    "src/order-intake/index.js",
    "src/order-intake/index.ts",
  ]);

  const messages = await lint(
    "src/main.ts",
    [
      'import "./order-intake/index.js";',
      'import "./order-intake/index.ts";',
    ].join("\n"),
  );

  assertOnlyDiagnostic(
    messages,
    "boundaries/dependencies",
    2,
    /^Production code may not import test files\.$/u,
  );
});

test("a composition file can import only the listed external provider subpath", async (t) => {
  const config = structuredClone(singlePackageConfig);
  const main = config.workspaces.application.compositionFiles["main.ts"];
  main.allowedExternalDependencies = ["dotenv/config"];
  const lint = createLintFixture(t, config);

  const messages = await lint(
    "src/main.ts",
    [
      'import "dotenv/config";',
      'import "dotenv/other";',
    ].join("\n"),
  );

  assertOnlyDiagnostic(messages, "boundaries/dependencies", 2, /module source "dotenv"/u);
});

test("a global test-only provider is available in tests and denied in production", async (t) => {
  const config = structuredClone(singlePackageConfig);
  config.testAllowedExternalDependencies = ["vitest"];
  config.workspaces.application.modules["order-intake"].allowedExternalDependencies = [];
  const lint = createLintFixture(t, config);

  const spec = await lint("src/order-intake/provider.test.js", 'import "vitest";');
  const production = await lint("src/order-intake/provider.js", 'import "vitest";');

  assert.deepEqual(spec, []);
  assertOnlyDiagnostic(production, "boundaries/dependencies", 1, /module source "vitest"/u);
});

test("a global test-only Node.js permission is available in tests and denied in production", async (t) => {
  const config = structuredClone(singlePackageConfig);
  config.testAllowedCoreDependencies = ["node:assert/strict"];
  config.workspaces.application.modules["order-intake"].allowedCoreDependencies = [];
  const lint = createLintFixture(t, config);

  const spec = await lint(
    "src/order-intake/provider.test.js",
    'import "node:assert/strict";',
  );
  const production = await lint(
    "src/order-intake/provider.js",
    'import "node:assert/strict";',
  );

  assert.deepEqual(spec, []);
  assertOnlyDiagnostic(
    production,
    "boundaries/dependencies",
    1,
    /module source "node:assert"/u,
  );
});

test("a colocated test can use a module-approved provider and rejects an unlisted provider", async (t) => {
  const config = structuredClone(singlePackageConfig);
  config.testAllowedExternalDependencies = [];
  config.workspaces.application.modules["order-intake"].allowedExternalDependencies = ["zod"];
  const lint = createLintFixture(t, config);

  const messages = await lint(
    "src/order-intake/provider.test.js",
    [
      'import "zod";',
      'import "left-pad";',
    ].join("\n"),
  );

  assertOnlyDiagnostic(messages, "boundaries/dependencies", 2, /module source "left-pad"/u);
});
