// Node's test runner has no JSX support. This is the smallest bridge: it
// reads a .jsx file's source itself (never asks the default loader to, since
// it does not recognize the extension) and strips JSX via esbuild — the same
// transform engine Vite already uses under @vitejs/plugin-react, just invoked
// directly instead of through a bundler. Registered by test/register.mjs.
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import esbuild from "esbuild";

export async function load(url, context, nextLoad) {
  if (url.endsWith(".jsx")) {
    const path = fileURLToPath(url);
    const source = await readFile(path, "utf8");
    const { code } = esbuild.transformSync(source, {
      loader: "jsx",
      jsx: "automatic",
      format: "esm",
      sourcefile: path,
    });
    return { format: "module", source: code, shortCircuit: true };
  }
  return nextLoad(url, context);
}
