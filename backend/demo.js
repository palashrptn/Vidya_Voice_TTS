// Demo + measurement for the sentence pipeline against the live TTS container.
// Run:  node demo.js [hindi|marathi|english]
// Shows per-sentence timing, time-to-first-sound, and whether playback would
// have gaps. Runs the same answer TWICE to demonstrate the cache (2nd run ~0ms).

"use strict";

const { synthesizeAnswer, splitSentences } = require("./tts-pipeline");
const fs = require("fs");

const ANSWERS = {
  hindi: "आज हम पानी के चक्र के बारे में सीखेंगे। सूरज की गर्मी से नदियों और समुद्र का पानी भाप बनकर ऊपर उठता है। इसे वाष्पीकरण कहते हैं। ऊपर जाकर भाप ठंडी होकर बादल बनाती है। जब बादल भारी हो जाते हैं, तो बारिश होती है। अब बताओ, भाप बनने को क्या कहते हैं?",
  marathi: "आज आपण झाडे अन्न कसे तयार करतात ते शिकूया। झाडांच्या पानांमध्ये हरितद्रव्य असते। पाने सूर्यप्रकाश शोषून घेतात आणि मुळे पाणी घेतात। या प्रक्रियेला प्रकाशसंश्लेषण म्हणतात। आता मला सांग, झाडांना अन्न बनवायला काय काय लागते?",
  english: "Today we will learn about the solar system. The Sun is a giant ball of hot gas at the center. Eight planets move around it in fixed paths called orbits. Our Earth is the third planet from the Sun. Now tell me, which planet do we live on?",
};

async function runOnce(label, text, language) {
  console.log(`\n===== ${label} =====`);
  const sentences = splitSentences(text);
  console.log(`${sentences.length} sentences:`);
  sentences.forEach((s, i) => console.log(`  ${i + 1}. ${s}`));

  const t0 = Date.now();
  let playbackEndsAt = null; // when the student finishes hearing sentence n
  let totalGap = 0;
  const parts = [];

  for await (const part of synthesizeAnswer(text, { language })) {
    const readyAt = (Date.now() - t0) / 1000;
    parts.push(part);
    if (part.audio === null) {
      console.log(`  s${part.index + 1}: FAILED (${part.error}) — app would show text only`);
      continue;
    }
    const src = part.cached ? "CACHE" : `GPU ${part.generationSeconds}s`;
    if (part.index === 0) {
      console.log(`  s1 ready at ${readyAt.toFixed(2)}s  [${src}]  <= TIME TO FIRST SOUND`);
      playbackEndsAt = readyAt + (part.audioSeconds || estimate(part.audio));
    } else {
      const gap = Math.max(0, readyAt - playbackEndsAt);
      totalGap += gap;
      const g = gap > 0.05 ? `GAP ${gap.toFixed(2)}s` : "no gap";
      console.log(`  s${part.index + 1} ready at ${readyAt.toFixed(2)}s  [${src}]  (${g})`);
      playbackEndsAt = Math.max(playbackEndsAt, readyAt) + (part.audioSeconds || estimate(part.audio));
    }
  }
  const audioTotal = parts.reduce((a, p) => a + (p.audioSeconds || 0), 0);
  console.log(`  -> total audio ${audioTotal.toFixed(1)}s, wall ${(Date.now() - t0) / 1000}s, mid-answer gaps ${totalGap.toFixed(2)}s`);
  return parts;
}

// rough duration estimate for cached parts (64kbps mono mp3)
function estimate(buf) { return buf.length / 8000; }

(async () => {
  const language = process.argv[2] || "hindi";
  const text = ANSWERS[language];
  if (!text) { console.error("language must be hindi|marathi|english"); process.exit(1); }

  const parts = await runOnce("Run 1 — cold (all sentences hit the GPU in parallel)", text, language);
  await runOnce("Run 2 — warm (everything from cache)", text, language);

  // stitch run-1 audio so you can listen to the full answer
  const buf = Buffer.concat(parts.filter(p => p.audio).map(p => p.audio));
  fs.writeFileSync(`demo_${language}.mp3`, buf);
  console.log(`\nSaved stitched answer: demo_${language}.mp3 (${(buf.length / 1024).toFixed(0)} KB)`);
})();
