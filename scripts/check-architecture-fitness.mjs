import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

const defaultConfig = {
  workspaceRootNames: ["apps", "packages"],
  sourceRootName: "src",
  productionExtensions: [".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"],
  testFilePattern: "\\.(test|spec)\\.[cm]?[jt]sx?$",
  indexFileNames: ["index.js", "index.jsx", "index.ts", "index.tsx"],
  executableEntrypointFileNames: ["main.js", "main.jsx", "main.ts", "main.tsx"],
  compositionFolderNames: ["app"],
  sharedFolderNames: ["shared"],
  blockedRootFolderNames: [
    "controllers",
    "helpers",
    "lib",
    "models",
    "services",
    "store",
    "stores",
    "utils",
    "views",
  ],
};

const importSpecifierPattern =
  /\b(?:import|export)\s+(?:type\s+)?(?:[^"'()]*?\s+from\s+)?["']([^"']+)["']|import\(\s*["']([^"']+)["']\s*\)/gu;

/**
 * Load repository-local architecture fitness configuration when it exists.
 *
 * @param {string} repoRoot The repository root directory.
 * @returns {Promise<typeof defaultConfig>} The merged configuration.
 */
async function loadConfig(repoRoot) {
  const configPath = path.join(repoRoot, "architecture-fitness.config.mjs");

  if (!fs.existsSync(configPath)) {
    return defaultConfig;
  }

  const configModule = await import(pathToFileURL(configPath).href);

  return {
    ...defaultConfig,
    ...configModule.default,
  };
}

/**
 * Return whether a path is a directory.
 *
 * @param {string} targetPath The path to inspect.
 * @returns {boolean} Whether the path exists and is a directory.
 */
function isDirectory(targetPath) {
  return fs.existsSync(targetPath) && fs.statSync(targetPath).isDirectory();
}

/**
 * Return whether a path is a file.
 *
 * @param {string} targetPath The path to inspect.
 * @returns {boolean} Whether the path exists and is a file.
 */
function isFile(targetPath) {
  return fs.existsSync(targetPath) && fs.statSync(targetPath).isFile();
}

/**
 * Walk all files below a directory.
 *
 * @param {string} directory The directory to walk.
 * @returns {string[]} Absolute file paths.
 */
function walkFiles(directory) {
  const files = [];

  for (const entry of fs.readdirSync(directory, { withFileTypes: true })) {
    const entryPath = path.join(directory, entry.name);

    if (entry.isDirectory()) {
      files.push(...walkFiles(entryPath));
      continue;
    }

    if (entry.isFile()) {
      files.push(entryPath);
    }
  }

  return files;
}

/**
 * Return whether a file is production source.
 *
 * @param {string} filePath The file path to inspect.
 * @param {typeof defaultConfig} config The architecture fitness config.
 * @returns {boolean} Whether the file is production source.
 */
function isProductionSourceFile(filePath, config) {
  const testFilePattern = new RegExp(config.testFilePattern, "u");

  return (
    config.productionExtensions.includes(path.extname(filePath)) &&
    !testFilePattern.test(path.basename(filePath))
  );
}

/**
 * Return whether a file is an index interface file.
 *
 * @param {string} filePath The file path to inspect.
 * @param {typeof defaultConfig} config The architecture fitness config.
 * @returns {boolean} Whether the file is an index interface.
 */
function isIndexFile(filePath, config) {
  return config.indexFileNames.includes(path.basename(filePath));
}

/**
 * Return whether a file is an executable entrypoint.
 *
 * @param {string} filePath The file path to inspect.
 * @param {typeof defaultConfig} config The architecture fitness config.
 * @returns {boolean} Whether the file is an executable entrypoint.
 */
function isExecutableEntrypoint(filePath, config) {
  return config.executableEntrypointFileNames.includes(path.basename(filePath));
}

/**
 * Strip comments from JavaScript-like source text.
 *
 * @param {string} source The source text.
 * @returns {string} Source text with comments removed.
 */
function stripComments(source) {
  return source
    .replace(/\/\*[\s\S]*?\*\//gu, "")
    .replace(/(^|[^:])\/\/.*$/gmu, "$1");
}

/**
 * Extract import-like module specifiers from source text.
 *
 * @param {string} source The source text.
 * @returns {string[]} Module specifiers.
 */
function collectImportSpecifiers(source) {
  const specifiers = [];

  for (const match of source.matchAll(importSpecifierPattern)) {
    specifiers.push(match[1] ?? match[2]);
  }

  return specifiers;
}

/**
 * Find workspace source roots under configured workspace root names.
 *
 * @param {string} repoRoot The repository root directory.
 * @param {typeof defaultConfig} config The architecture fitness config.
 * @returns {Array<{workspacePath: string, sourceRoot: string}>} Workspace source roots.
 */
function findWorkspaceSourceRoots(repoRoot, config) {
  const sourceRoots = [];

  for (const workspaceRootName of config.workspaceRootNames) {
    const workspaceRoot = path.join(repoRoot, workspaceRootName);

    if (!isDirectory(workspaceRoot)) {
      continue;
    }

    for (const workspaceEntry of fs.readdirSync(workspaceRoot, {
      withFileTypes: true,
    })) {
      if (!workspaceEntry.isDirectory()) {
        continue;
      }

      const workspacePath = path.join(workspaceRoot, workspaceEntry.name);
      const sourceRoot = path.join(workspacePath, config.sourceRootName);

      if (isDirectory(sourceRoot)) {
        sourceRoots.push({ workspacePath, sourceRoot });
      }
    }
  }

  return sourceRoots;
}

/**
 * Report a violation.
 *
 * @param {string[]} violations The violation collection.
 * @param {string} repoRoot The repository root directory.
 * @param {string} filePath The violating file or directory.
 * @param {string} message The violation message.
 * @returns {void}
 */
function reportViolation(violations, repoRoot, filePath, message) {
  violations.push(`${path.relative(repoRoot, filePath)}: ${message}`);
}

/**
 * Check source root folders for layer-bucket names.
 *
 * @param {string[]} violations The violation collection.
 * @param {string} repoRoot The repository root directory.
 * @param {string} sourceRoot The source root to inspect.
 * @param {typeof defaultConfig} config The architecture fitness config.
 * @returns {void}
 */
function checkRootFolderNames(violations, repoRoot, sourceRoot, config) {
  for (const entry of fs.readdirSync(sourceRoot, { withFileTypes: true })) {
    if (!entry.isDirectory()) {
      continue;
    }

    if (config.blockedRootFolderNames.includes(entry.name)) {
      reportViolation(
        violations,
        repoRoot,
        path.join(sourceRoot, entry.name),
        "top-level source folders should name owned responsibilities, not technical layers",
      );
    }
  }
}

/**
 * Check that source directories expose index interfaces.
 *
 * @param {string[]} violations The violation collection.
 * @param {string} repoRoot The repository root directory.
 * @param {string} sourceRoot The source root to inspect.
 * @param {typeof defaultConfig} config The architecture fitness config.
 * @returns {void}
 */
function checkDirectoryInterfaces(violations, repoRoot, sourceRoot, config) {
  const files = walkFiles(sourceRoot).filter((filePath) =>
    isProductionSourceFile(filePath, config),
  );
  const directories = new Set(files.map((filePath) => path.dirname(filePath)));

  for (const directory of directories) {
    const hasIndex = config.indexFileNames.some((indexName) =>
      isFile(path.join(directory, indexName)),
    );

    if (!hasIndex) {
      reportViolation(
        violations,
        repoRoot,
        directory,
        "directory contains production source but has no index interface",
      );
    }
  }
}

/**
 * Check that index files are pure explicit re-export surfaces.
 *
 * @param {string[]} violations The violation collection.
 * @param {string} repoRoot The repository root directory.
 * @param {string[]} files Production source files.
 * @param {typeof defaultConfig} config The architecture fitness config.
 * @returns {void}
 */
function checkIndexPurity(violations, repoRoot, files, config) {
  const explicitReexportPattern =
    /export\s+(?:type\s+)?\{[\s\S]*?\}\s+from\s+["'][^"']+["'];?/gu;

  for (const filePath of files.filter((file) => isIndexFile(file, config))) {
    const source = stripComments(fs.readFileSync(filePath, "utf8"));
    const remainingSource = source.replace(explicitReexportPattern, "").trim();

    if (remainingSource.length > 0) {
      reportViolation(
        violations,
        repoRoot,
        filePath,
        "index interfaces must contain only explicit named re-exports",
      );
    }
  }
}

/**
 * Check that executable entrypoints do not export importable API.
 *
 * @param {string[]} violations The violation collection.
 * @param {string} repoRoot The repository root directory.
 * @param {string[]} files Production source files.
 * @param {typeof defaultConfig} config The architecture fitness config.
 * @returns {void}
 */
function checkEntrypointExports(violations, repoRoot, files, config) {
  for (const filePath of files.filter((file) =>
    isExecutableEntrypoint(file, config),
  )) {
    const source = stripComments(fs.readFileSync(filePath, "utf8"));

    if (/\bexport\b/u.test(source)) {
      reportViolation(
        violations,
        repoRoot,
        filePath,
        "executable entrypoints must not export values",
      );
    }
  }
}

/**
 * Resolve a relative import to a best-effort absolute path.
 *
 * @param {string} fromFile The importing file.
 * @param {string} specifier The relative module specifier.
 * @returns {string} The resolved absolute path without extension probing.
 */
function resolveRelativeImport(fromFile, specifier) {
  return path.normalize(path.resolve(path.dirname(fromFile), specifier));
}

/**
 * Return the first path segment below a source root.
 *
 * @param {string} sourceRoot The source root.
 * @param {string} targetPath The target path.
 * @returns {string | null} The first source-root segment, when present.
 */
function getSourceRootSegment(sourceRoot, targetPath) {
  const relativePath = path.relative(sourceRoot, targetPath);

  if (relativePath.startsWith("..")) {
    return null;
  }

  return relativePath.split(path.sep).find(Boolean) ?? null;
}

/**
 * Check relative imports for workspace and domain-boundary bypasses.
 *
 * @param {string[]} violations The violation collection.
 * @param {string} repoRoot The repository root directory.
 * @param {Array<{workspacePath: string, sourceRoot: string}>} sourceRoots All source roots.
 * @param {{workspacePath: string, sourceRoot: string}} owner The current source root.
 * @param {string[]} files Production source files.
 * @param {typeof defaultConfig} config The architecture fitness config.
 * @returns {void}
 */
function checkRelativeImportBoundaries(
  violations,
  repoRoot,
  sourceRoots,
  owner,
  files,
  config,
) {
  for (const filePath of files) {
    const source = fs.readFileSync(filePath, "utf8");
    const fromDomain = getSourceRootSegment(owner.sourceRoot, filePath);
    const fromRelative = path.relative(owner.sourceRoot, filePath);
    const fromSegments = fromRelative.split(path.sep);

    for (const specifier of collectImportSpecifiers(source)) {
      if (!specifier.startsWith(".")) {
        continue;
      }

      const resolvedPath = resolveRelativeImport(filePath, specifier);

      for (const otherRoot of sourceRoots) {
        const isDifferentWorkspace = otherRoot.workspacePath !== owner.workspacePath;
        const isInsideOtherWorkspace =
          resolvedPath === otherRoot.workspacePath ||
          resolvedPath.startsWith(`${otherRoot.workspacePath}${path.sep}`);

        if (isDifferentWorkspace && isInsideOtherWorkspace) {
          reportViolation(
            violations,
            repoRoot,
            filePath,
            `relative import crosses workspace boundary: ${specifier}`,
          );
        }
      }

      const toDomain = getSourceRootSegment(owner.sourceRoot, resolvedPath);

      if (
        fromDomain !== null &&
        toDomain !== null &&
        fromDomain !== toDomain &&
        !config.compositionFolderNames.includes(fromDomain)
      ) {
        reportViolation(
          violations,
          repoRoot,
          filePath,
          `relative import crosses responsibility module boundary: ${specifier}`,
        );
      }

      if (
        fromSegments.length >= 3 &&
        toDomain === fromDomain &&
        config.indexFileNames.includes(path.basename(resolvedPath))
      ) {
        reportViolation(
          violations,
          repoRoot,
          filePath,
          `slice implementation imports its parent index interface: ${specifier}`,
        );
      }
    }
  }
}

/**
 * Run architecture fitness checks.
 *
 * @returns {Promise<number>} Process exit code.
 */
async function main() {
  const repoRoot = process.cwd();
  const config = await loadConfig(repoRoot);
  const sourceRoots = findWorkspaceSourceRoots(repoRoot, config);
  const violations = [];

  for (const owner of sourceRoots) {
    const files = walkFiles(owner.sourceRoot).filter((filePath) =>
      isProductionSourceFile(filePath, config),
    );

    checkRootFolderNames(violations, repoRoot, owner.sourceRoot, config);
    checkDirectoryInterfaces(violations, repoRoot, owner.sourceRoot, config);
    checkIndexPurity(violations, repoRoot, files, config);
    checkEntrypointExports(violations, repoRoot, files, config);
    checkRelativeImportBoundaries(
      violations,
      repoRoot,
      sourceRoots,
      owner,
      files,
      config,
    );
  }

  if (violations.length === 0) {
    console.log("Architecture fitness checks passed.");
    return 0;
  }

  console.error("Architecture fitness checks failed:");

  for (const violation of violations) {
    console.error(`- ${violation}`);
  }

  return 1;
}

process.exitCode = await main();
