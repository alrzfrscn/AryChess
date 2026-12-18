/**
 * Zero-dependency CSS build step for AryChess.
 * Copies and minifies src/arychess/web/src/styles.css -> assets/css/app.css
 * while preserving strings, data URIs, and calc()/math operator spacing.
 */
import { watch } from "node:fs";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const srcDir = path.join(root, "src", "arychess", "web", "src");
const inputPaths = ["styles.css", "studio.css"].map((name) => path.join(srcDir, name));
const outputPath = path.join(root, "src", "arychess", "web", "assets", "css", "app.css");

function minifyCss(source) {
  let out = "";
  let i = 0;
  let quote = "";
  let inUrl = false;
  let spacePending = false;
  const len = source.length;

  const isPunct = (ch) =>
    ch === "{" || ch === "}" || ch === ";" || ch === "," || ch === ">";

  while (i < len) {
    const ch = source[i];
    const next = source[i + 1];

    if (quote) {
      out += ch;
      if (ch === "\\" && i + 1 < len) {
        out += next;
        i += 2;
        continue;
      }
      if (ch === quote) quote = "";
      i += 1;
      continue;
    }

    if (inUrl) {
      out += ch;
      if (ch === ")") inUrl = false;
      i += 1;
      continue;
    }

    if (ch === "/" && next === "*") {
      i += 2;
      while (i < len && !(source[i] === "*" && source[i + 1] === "/")) i += 1;
      i += 2;
      continue;
    }

    if (ch === '"' || ch === "'") {
      if (spacePending && out && !isPunct(out[out.length - 1]) && out[out.length - 1] !== "(" && out[out.length - 1] !== ":") {
        out += " ";
      }
      spacePending = false;
      quote = ch;
      out += ch;
      i += 1;
      continue;
    }

    if (/\s/.test(ch)) {
      spacePending = true;
      i += 1;
      continue;
    }

    if (
      (ch === "u" || ch === "U") &&
      source.slice(i, i + 4).toLowerCase() === "url("
    ) {
      if (spacePending && out && !isPunct(out[out.length - 1]) && out[out.length - 1] !== ":") {
        out += " ";
      }
      spacePending = false;
      out += source.slice(i, i + 4);
      i += 4;
      const after = source[i];
      if (after !== '"' && after !== "'") inUrl = true;
      continue;
    }

    if (isPunct(ch) || ch === ")") {
      spacePending = false;
      out += ch;
      i += 1;
      continue;
    }

    if (spacePending && out) {
      const prev = out[out.length - 1];
      if (!isPunct(prev) && prev !== "(" && prev !== ":") {
        out += " ";
      }
    }
    spacePending = false;
    out += ch;
    i += 1;
  }

  return out.trim() + "\n";
}

async function build() {
  const parts = await Promise.all(inputPaths.map((file) => readFile(file, "utf8")));
  const css = minifyCss(parts.join("\n"));
  await mkdir(path.dirname(outputPath), { recursive: true });
  await writeFile(outputPath, css, "utf8");
  const kb = (Buffer.byteLength(css, "utf8") / 1024).toFixed(1);
  console.log(`Built ${path.relative(root, outputPath)} (${kb} KB)`);
}

await build();

if (process.argv.includes("--watch")) {
  let timer = null;
  for (const file of inputPaths) {
    watch(file, () => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        build().catch((err) => console.error(err));
      }, 60);
    });
  }
}
