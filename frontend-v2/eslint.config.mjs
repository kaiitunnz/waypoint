import nextCoreWebVitals from "eslint-config-next/core-web-vitals";
import nextTypeScript from "eslint-config-next/typescript";

const config = [
  ...nextCoreWebVitals,
  ...nextTypeScript,
  {
    files: ["src/**/*.{ts,tsx}"],
    ignores: ["src/lib/server-router.ts", "src/components/shell/ServerScope.tsx"],
    rules: {
      "no-restricted-imports": [
        "error",
        {
          paths: [
            {
              name: "next/navigation",
              importNames: ["useRouter"],
              message: "Use useServerRouter from @/lib/server-router, which drops a late navigation from a server left behind.",
            },
          ],
        },
      ],
    },
  },
];

export default config;
