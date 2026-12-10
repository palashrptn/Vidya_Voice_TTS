// Pick the lines to record from lines.all.json and write the review files.
//   Maths: only tutorials whose whole class range is within 9–12 (e.g. "Std 9–10", "Class 11–12", "Std 12").
//   Chemistry, Physics, Biology: what a Class 9–12 student sees, by the app's own class rules
//   (extract.ts sets row.senior from presetIdsForClass / lockForClass / demoIdsForClass).
// Usage: node select.mjs [outDir]
import fs from "node:fs";
import path from "node:path";

const OUT = process.argv[2] || "/Users/macbook/Documents/vidya's-audio/backend/lab's_voice";
const MIN_CLASS = 9;

const all = JSON.parse(fs.readFileSync(new URL("./lines.all.json", import.meta.url)));
const range = (c) => {
  const n = String(c || "").match(/\d+/g)?.map(Number) || [];
  return n.length ? [Math.min(...n), Math.max(...n)] : null;
};
const keep = (x) => {
  if (x.lab !== "maths") return x.senior === true;
  const r = range(x.classes);
  return !!r && r[0] >= MIN_CLASS && r[1] <= 12;
};
const rows = all.filter(keep);

const q = (s) => `"${String(s).replace(/"/g, '""')}"`;
const file = (k) => `tts/${k.slice(0, 2)}/${k}.mp3`;
let a = "lab,experiment,classes,step,language,text,sentence_files\n";
for (const x of rows)
  a += [x.lab, x.experiment, q(x.classes || ""), x.step, x.lang, q(x.text), q(x.sentences.map((s) => file(s.key)).join(" "))].join(",") + "\n";
const uniq = new Map();
for (const x of rows) for (const s of x.sentences) if (!uniq.has(s.key)) uniq.set(s.key, { text: s.text, lang: x.lang, lab: x.lab });
let b = "file,lab,language,text\n";
for (const [k, v] of uniq) b += [file(k), v.lab, v.lang, q(v.text)].join(",") + "\n";

fs.mkdirSync(OUT, { recursive: true });
fs.writeFileSync(path.join(OUT, "lines-to-record.csv"), "﻿" + a);
fs.writeFileSync(path.join(OUT, "sentences-to-record.csv"), "﻿" + b);
fs.writeFileSync(path.join(OUT, "lines.json"), JSON.stringify(rows));
fs.writeFileSync(new URL("./unique_sentences.json", import.meta.url),
  JSON.stringify([...uniq].map(([key, v]) => ({ key, t: v.text, l: v.lang, lab: v.lab }))));

console.log(`kept ${rows.length} lines, ${uniq.size} unique sentences`);
for (const lab of ["chemistry", "physics", "maths", "biology"])
  console.log(`  ${lab}: ${new Set(rows.filter((x) => x.lab === lab).map((x) => x.experiment)).size} experiments`);
