export const boundaryConfig = {
  topology: "single-package",
  repositoryRole: "tooling",
  productionFiles: ["src/**/*.{js,cjs,mjs,jsx,ts,cts,mts,tsx}"],
  testFilePatterns: [
    "**/*.{test,spec}.{js,cjs,mjs,jsx,ts,cts,mts,tsx}",
  ],
  testAllowedExternalDependencies: [],
  testAllowedCoreDependencies: [],
  workspaces: {
    template: {
      architectureRole: "repository-root",
      isDeploymentUnit: false,
      path: ".",
      packageName: "architecture-philosophy-and-enforcements-template",
      sourceRoot: "src",
      allowedWorkspaceDependencies: [],
      modules: {},
      compositionFiles: {},
    },
  },
};
