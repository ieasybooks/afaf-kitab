#!/usr/bin/env node
/** Assemble static Cloudflare Workers assets directory (`build/`) from `web/`, `dist/`, and `base/`. */
import { cpSync, existsSync, mkdirSync, readFileSync, rmSync, statSync } from "node:fs";
import { join, resolve } from "node:path";

const root = resolve(import.meta.dirname, "..");
const outDir = join(root, "build");

rmSync(outDir, { recursive: true, force: true });
mkdirSync(join(outDir, "fonts"), { recursive: true });

for (const file of ["index.html", "style.css", "app.js", "patcher.js", "patcher-worker.js", "favicon.svg", "demo-poster.png", "_headers"]) {
  cpSync(join(root, "web", file), join(outDir, file));
}
cpSync(join(root, "OFL-1.1.txt"), join(outDir, "OFL-1.1.txt"));
for (const fontFile of [
  "IBMPlexSansArabic-Regular.woff2",
  "IBMPlexSansArabic-Medium.woff2",
  "IBMPlexSansArabic-SemiBold.woff2",
  "IBMPlexMono-Regular.woff2",
  "IBMPlexMono-Medium.woff2",
]) {
  cpSync(join(root, "web", "fonts", fontFile), join(outDir, "fonts", fontFile));
}
cpSync(join(root, "base", "Kitab-Regular.woff2"), join(outDir, "fonts", "Kitab-Regular.woff2"));

cpSync(join(root, "dist", "AfafKitab.ttf"), join(outDir, "AfafKitab.ttf"));
cpSync(join(root, "dist", "AfafKitab.woff2"), join(outDir, "AfafKitab.woff2"));
cpSync(join(root, "dist", "benchmark_results.json"), join(outDir, "benchmark.json"));
cpSync(join(root, "dist", "font_matrix_report.json"), join(outDir, "font_matrix_report.json"));
const cargoWasm = join(root, "engine", "target", "wasm32-unknown-unknown", "release", "afaf_engine.wasm");
const distWasm = join(root, "dist", "afaf_engine.wasm");
if (existsSync(cargoWasm)) {
  cpSync(cargoWasm, distWasm);
}
if (!existsSync(distWasm)) {
  throw new Error("Missing afaf_engine.wasm in engine/target/... or dist/afaf_engine.wasm");
}
cpSync(distWasm, join(outDir, "afaf_engine.wasm"));

const required = [
  "index.html",
  "style.css",
  "app.js",
  "patcher.js",
  "patcher-worker.js",
  "favicon.svg",
  "demo-poster.png",
  "OFL-1.1.txt",
  "_headers",
  "afaf_engine.wasm",
  "AfafKitab.ttf",
  "AfafKitab.woff2",
  "benchmark.json",
  "font_matrix_report.json",
  "fonts/Kitab-Regular.woff2",
  "fonts/IBMPlexSansArabic-Regular.woff2",
  "fonts/IBMPlexSansArabic-Medium.woff2",
  "fonts/IBMPlexSansArabic-SemiBold.woff2",
  "fonts/IBMPlexMono-Regular.woff2",
  "fonts/IBMPlexMono-Medium.woff2",
];

let totalBytes = 0;
for (const rel of required) {
  const full = join(outDir, rel);
  if (!existsSync(full)) {
    throw new Error(`Missing built asset: ${rel}`);
  }
  const sz = statSync(full).size;
  if (sz === 0) {
    throw new Error(`Empty built asset: ${rel}`);
  }
  totalBytes += sz;
}

const html = readFileSync(join(outDir, "index.html"), "utf8");
if (/<style[\s>]/i.test(html) || /\sstyle=/i.test(html)) {
  throw new Error("Inline <style> or style= attribute violates strict CSP");
}
if (/<script(?![^>]*\bsrc=)/i.test(html)) {
  throw new Error("Inline <script> violates strict CSP");
}

console.log(`Built ${required.length} assets into build/ (${(totalBytes / 1024 / 1024).toFixed(2)} MB total)`);
