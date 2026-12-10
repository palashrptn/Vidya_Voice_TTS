// Vidya TTS benchmark (spec procedure): fire realistic sentences, collect
// X-Audio-Seconds / X-Generation-Seconds, report p50/p95 and RTF.
// Run: node benchmark.js [baseURL]    (default: deployed service)

"use strict";

const BASE = (process.argv[2] ||
  "https://vidya-tts.icyrock-9c3d5f26.southeastasia.azurecontainerapps.io").replace(/\/$/, "");

const S = {
  hindi: [
    "नमस्ते!",
    "शाबाश! बहुत अच्छा काम किया।",
    "अब अगला सवाल सुनो।",
    "आज हम पानी के चक्र के बारे में सीखेंगे।",
    "सूरज की गर्मी से नदियों और समुद्र का पानी भाप बनकर ऊपर उठता है।",
    "जब बादल भारी हो जाते हैं, तो पानी बारिश बनकर धरती पर गिरता है।",
    "क्या तुम बता सकते हो कि वाष्पीकरण किसे कहते हैं?",
    "कोई बात नहीं, गलती से ही तो हम सीखते हैं। फिर से कोशिश करो।",
    "बहुत बढ़िया! तुमने इस पाठ के सारे सवाल सही किए हैं।",
    "पौधों को बढ़ने के लिए धूप, पानी और मिट्टी से पोषण चाहिए होता है।",
    "ध्यान से देखो, इस चित्र में कितने त्रिभुज छिपे हुए हैं?",
    "चलो अब एक छोटा सा प्रयोग करके देखते हैं कि हवा में भी वजन होता है या नहीं।",
  ],
  marathi: [
    "खूप छान!",
    "तुझे उत्तर अगदी बरोबर आहे.",
    "आता पुढचा प्रश्न ऐक.",
    "आज आपण झाडे अन्न कसे तयार करतात ते शिकूया।",
    "झाडांच्या पानांमध्ये हरितद्रव्य नावाचा हिरवा पदार्थ असतो।",
    "या प्रक्रियेला प्रकाशसंश्लेषण म्हणतात।",
    "मला सांग, झाडांना अन्न बनवायला काय काय लागते?",
    "हरकत नाही, चुकांमधूनच आपण शिकतो. पुन्हा प्रयत्न कर.",
    "व्वा! तू आजचा संपूर्ण धडा व्यवस्थित पूर्ण केलास.",
    "पाणी उकळल्यावर त्याची वाफ होते आणि ती हवेत वर जाते।",
    "आकृतीकडे नीट बघ आणि सांग, यात किती चौकोन लपले आहेत?",
    "चला आता एक छोटासा प्रयोग करून बघूया की चुंबक कोणत्या वस्तू ओढून घेतो।",
  ],
  english: [
    "Well done!",
    "Your answer is correct.",
    "Now listen to the next question.",
    "Today we will learn about the solar system.",
    "Eight planets move around the Sun in fixed paths called orbits.",
    "Our Earth is the third planet from the Sun.",
    "Can you tell me which planet is the largest?",
    "That is okay, mistakes are how we learn. Try once more.",
    "Excellent work! You have completed all the questions in this lesson.",
    "Water changes into vapour when it is heated by the Sun.",
    "Look at the picture carefully and count the hidden triangles.",
    "Let us do a small experiment to see which objects a magnet can pull.",
  ],
};

async function one(text, language) {
  const t0 = Date.now();
  const res = await fetch(BASE + "/v1/tts", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text, language }),
  });
  const total = (Date.now() - t0) / 1000;
  if (!res.ok) return { language, chars: text.length, error: res.status, total };
  await res.arrayBuffer();
  return {
    language, chars: text.length, total,
    audio: parseFloat(res.headers.get("x-audio-seconds")),
    gen: parseFloat(res.headers.get("x-generation-seconds")),
  };
}

const pct = (arr, p) => {
  const a = [...arr].sort((x, y) => x - y);
  return a[Math.min(a.length - 1, Math.floor(p / 100 * a.length))];
};
const r2 = x => Math.round(x * 100) / 100;

(async () => {
  console.log(`Benchmarking ${BASE}\n`);

  // ---- sequential pass: clean per-request latency ----
  const results = [];
  for (const [language, list] of Object.entries(S)) {
    for (const text of list) {
      const r = await one(text, language);
      results.push(r);
      if (r.error) console.log(`  ${language} ${r.chars}ch -> HTTP ${r.error}`);
      else console.log(`  ${language.padEnd(7)} ${String(r.chars).padStart(3)}ch  audio ${r.audio.toFixed(2)}s  gen ${r.gen.toFixed(2)}s  total ${r.total.toFixed(2)}s  rtf ${(r.audio / r.gen).toFixed(2)}`);
    }
  }
  const ok = results.filter(r => !r.error);
  const gens = ok.map(r => r.gen);
  const totals = ok.map(r => r.total);
  const rtfs = ok.map(r => r.audio / r.gen);
  const sumA = ok.reduce((a, r) => a + r.audio, 0);
  const sumG = ok.reduce((a, r) => a + r.gen, 0);
  const shorts = ok.filter(r => r.audio <= 5); // "first sentence"-sized

  console.log("\n===== SEQUENTIAL (1 request at a time) =====");
  console.log(`requests: ${ok.length}/${results.length} ok`);
  console.log(`generation: p50 ${r2(pct(gens, 50))}s  p95 ${r2(pct(gens, 95))}s  max ${r2(Math.max(...gens))}s`);
  console.log(`end-to-end: p50 ${r2(pct(totals, 50))}s  p95 ${r2(pct(totals, 95))}s`);
  console.log(`short sentences (≤5s audio, first-sound class): p50 ${r2(pct(shorts.map(r => r.gen), 50))}s  p95 ${r2(pct(shorts.map(r => r.gen), 95))}s`);
  console.log(`RTF: aggregate ${r2(sumA / sumG)}  p50 ${r2(pct(rtfs, 50))}  worst ${r2(Math.min(...rtfs))}`);

  // ---- concurrent pass: 3 at once (the scale-rule assumption) ----
  const trio = [S.hindi[3], S.marathi[3], S.english[3]].map(t => t + " ");
  const t0 = Date.now();
  const conc = await Promise.all([one(trio[0], "hindi"), one(trio[1], "marathi"), one(trio[2], "english")]);
  const wall = (Date.now() - t0) / 1000;
  console.log("\n===== CONCURRENT (3 at once, one replica) =====");
  conc.forEach(r => console.log(`  ${r.language.padEnd(7)} gen ${r.gen?.toFixed(2)}s (solo would be ~p50 above)`));
  console.log(`wall for all 3: ${r2(wall)}s  combined audio: ${r2(conc.reduce((a, r) => a + (r.audio || 0), 0))}s`);

  // ---- verdict vs spec acceptance ----
  const p95short = pct(shorts.map(r => r.gen), 95);
  const aggRtf = sumA / sumG;
  console.log("\n===== ACCEPTANCE (spec) =====");
  console.log(`p95 first-sentence generation ≤ 2.5s : ${r2(p95short)}s  ${p95short <= 2.5 ? "PASS" : "FAIL"}`);
  console.log(`fleet RTF ≥ 5x                       : ${r2(aggRtf)}   ${aggRtf >= 5 ? "PASS" : "FAIL"}`);

  const m = await fetch(BASE + "/metrics").then(r => r.json()).catch(() => null);
  if (m) console.log(`\nservice /metrics: requests ${m.requests_total}, errors ${m.errors_total}, 429s ${m.overload_total}, lifetime RTF ${m.rtf}`);
})();
