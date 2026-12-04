import js from "@eslint/js";
import globals from "globals";
import reactHooks from "eslint-plugin-react-hooks";
import reactRefresh from "eslint-plugin-react-refresh";
import tseslint from "typescript-eslint";

export default tseslint.config(
  { ignores: ["dist"] },
  {
    extends: [js.configs.recommended, ...tseslint.configs.recommended],
    files: ["**/*.{ts,tsx}"],
    languageOptions: {
      ecmaVersion: 2020,
      globals: globals.browser,
    },
    plugins: {
      "react-hooks": reactHooks,
      "react-refresh": reactRefresh,
    },
    rules: {
      ...reactHooks.configs.recommended.rules,
      "react-refresh/only-export-components": "off",
      "@typescript-eslint/no-unused-vars": "off",
      "no-restricted-imports": [
        "error",
        {
          patterns: [
            "@/components/*",
            "@/lib/*",
            "@/hooks/*",
            "@/pages/*",
            "@/styles/*",
          ],
        },
      ],
    },
  },
  {
    files: ["src/shared/**/*.{ts,tsx}"],
    rules: {
      "no-restricted-imports": [
        "error",
        {
          patterns: [
            "@/features/*",
            "@/app/*",
            "*/features/*",
            "*/app/*",
            "../features/*",
            "../../features/*",
            "../app/*",
            "../../app/*",
            "@/components/*",
            "@/lib/*",
            "@/hooks/*",
            "@/pages/*",
            "@/styles/*",
          ],
        },
      ],
    },
  },
  {
    files: ["src/features/**/*.{ts,tsx}"],
    rules: {
      "no-restricted-imports": [
        "error",
        {
          patterns: [
            "@/app/*",
            "../app/*",
            "../../app/*",
            "../../../app/*",
            "@/components/*",
            "@/lib/*",
            "@/hooks/*",
            "@/pages/*",
            "@/styles/*",
          ],
        },
      ],
    },
  },
);
