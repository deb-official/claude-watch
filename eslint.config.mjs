// ESLint for the phone app (web/) and the PDF helper (pdfpage.js): plain browser scripts, no build step.
// Run: npm ci && npx eslint .   (pre-commit and CI run it too)
import js from "@eslint/js";
import globals from "globals";

export default [
  { ignores: ["node_modules/", ".venv/", "data/", "refresher/"] },
  js.configs.recommended,
  {
    files: ["**/*.js"],
    languageOptions: { ecmaVersion: 2024, sourceType: "script", globals: { ...globals.browser } },
    rules: {
      // `_` marks a value that is there only for its position: (_, i) => ..., catch (_) { ... }
      "no-unused-vars": ["error", { argsIgnorePattern: "^_", varsIgnorePattern: "^_", caughtErrors: "none" }],
      // app.js has its own when() and the like; only clashes with the language's globals count
      "no-redeclare": ["error", { builtinGlobals: false }],
      // markdown.js strips a byte order mark and matches non-breaking spaces on purpose
      "no-irregular-whitespace": ["error", { skipStrings: true, skipRegExps: true, skipTemplates: true }],
    },
  },
  {
    files: ["web/app.js"],
    languageOptions: { globals: { MD: "readonly" } }, // the Markdown renderer, from markdown.js
  },
  {
    files: ["web/markdown.js"],
    rules: { "no-control-regex": "off" }, // CommonMark replaces U+0000 with U+FFFD, which needs \u0000 in a pattern
  },
  {
    files: ["web/sw.js"],
    languageOptions: { globals: { ...globals.serviceworker } },
  },
  {
    files: ["pdfpage.js"], // JavaScript for Automation: osascript calls run(); ObjC and $ are its bridge to Cocoa
    languageOptions: { globals: { ObjC: "readonly", $: "readonly" } },
    rules: { "no-unused-vars": ["error", { varsIgnorePattern: "^run$" }] },
  },
  {
    files: ["eslint.config.mjs"],
    languageOptions: { sourceType: "module", globals: { ...globals.node } },
  },
];
