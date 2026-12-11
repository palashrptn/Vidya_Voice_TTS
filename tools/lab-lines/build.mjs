// Bundle extract.ts with the VidyaNX repo's own source (read-only) into dist/extract.cjs.
// Usage: node build.mjs [/path/to/VidyaNX] [entry name, default "extract" -> extract.ts; "extract-english"]
import { build } from "esbuild";
import path from "node:path";

const REPO = path.resolve(process.argv[2] || "/Users/macbook/Documents/demo/VidyaNX");
const ENTRY = process.argv[3] || "extract";
const stub = /\.(css|scss|svg|png|jpe?g|gif|webp|mp3|m4a|wav|glb|gltf|woff2?)(\?.*)?$/;

await build({
  entryPoints: [path.join(import.meta.dirname, `${ENTRY}.ts`)],
  outfile: path.join(import.meta.dirname, `dist/${ENTRY}.cjs`),
  bundle: true,
  platform: "node",
  format: "cjs",
  target: "node20",
  logLevel: "warning",
  nodePaths: [path.join(REPO, "frontend/node_modules"), path.join(REPO, "backend/node_modules")],
  alias: { "@repo": REPO },
  define: { "import.meta.env": JSON.stringify({ MODE: "production", PROD: true, DEV: false, VITE_API_BASE_URL: "" }) },
  plugins: [
    {
      name: "vite-shims",
      setup(b) {
        // asset imports -> empty string
        b.onResolve({ filter: stub }, (a) => ({ path: a.path, namespace: "stub" }));
        b.onLoad({ filter: /.*/, namespace: "stub" }, () => ({ contents: "export default ''", loader: "js" }));
        // "src/..." path alias of the frontend tsconfig
        b.onResolve({ filter: /^src\// }, async (a) =>
          b.resolve("./" + a.path, { resolveDir: path.join(REPO, "frontend"), kind: a.kind }));
        // import.meta.glob(...) (Vite only) -> {} ; callers that need it are fed directly
        b.onLoad({ filter: /\.(ts|tsx)$/ }, async (a) => {
          const fs = await import("node:fs/promises");
          let src = await fs.readFile(a.path, "utf8");
          if (!src.includes("import.meta.glob")) return undefined;
          src = src.replace(/import\.meta\.glob(?:<[\s\S]*?>)?\(/g, "((..._a) => ({}))(");
          return { contents: src, loader: a.path.endsWith("x") ? "tsx" : "ts" };
        });
      },
    },
  ],
});
console.error(`built dist/${ENTRY}.cjs`);
