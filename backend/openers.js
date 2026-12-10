// Vidya's answer openers — short lines she says INSTANTLY (pre-rendered)
// while the real first sentence generates behind them. Keep every line short
// (~1-2s of audio): the opener's job is to end the silence, not to teach.
// These strings are cache keys — edit = new audio; run prerender.js after.

"use strict";

const OPENERS = {
  hindi: [
    "अच्छा सवाल!",
    "बहुत बढ़िया सवाल है!",
    "चलो देखते हैं।",
    "हम्म, सुनो।",
    "ज़रूर बताती हूँ।",
    "ये तो मज़ेदार सवाल है!",
    "ध्यान से सुनो।",
    "शाबाश, पूछते रहो!",
  ],
  marathi: [
    "छान प्रश्न!",
    "खूप छान विचारलंस!",
    "चला बघूया।",
    "हं, ऐक।",
    "नक्की सांगते।",
    "हा प्रश्न मस्त आहे!",
    "नीट ऐक.",
    "शाब्बास, विचारत रहा!",
  ],
  english: [
    "Good question!",
    "That is a great question!",
    "Let us see.",
    "Hmm, listen.",
    "Sure, let me explain.",
    "Oh, this one is fun!",
    "Listen carefully.",
    "Well asked, keep going!",
  ],
};

// Bridge lines: a second pre-rendered sentence (~2-3s of audio) spoken after
// the opener, stretching the covered window to ~3-4s so the first generated
// sentence is usually ready when the bridge ends. Generic for any topic.
const BRIDGES = {
  hindi: [
    "ज़रा सोचो, ये जानना बहुत काम आएगा।",
    "ध्यान से सुनना, ये बात बहुत ज़रूरी है।",
    "चलो इसे आसान तरीके से समझते हैं।",
    "मैं तुम्हें एकदम आसान भाषा में समझाती हूँ।",
  ],
  marathi: [
    "जरा विचार कर, हे समजून घेणं खूप उपयोगी आहे.",
    "नीट ऐक, ही गोष्ट खूप महत्त्वाची आहे.",
    "चला हे सोप्या पद्धतीने समजून घेऊया.",
    "मी तुला अगदी सोप्या भाषेत समजावते.",
  ],
  english: [
    "Think about it, this is really useful to know.",
    "Listen closely, this part is important.",
    "Let us understand this in a simple way.",
    "I will explain it in a very easy way.",
  ],
};

function pickOpener(language = "hindi", seed) {
  const list = OPENERS[language] || OPENERS.hindi;
  const i = seed != null ? seed % list.length : Math.floor(Math.random() * list.length);
  return list[i];
}

// [opener, bridge] — together ~3-4s of pre-rendered speech
function pickOpenerPair(language = "hindi", seed) {
  const bridges = BRIDGES[language] || BRIDGES.hindi;
  const j = seed != null ? seed % bridges.length : Math.floor(Math.random() * bridges.length);
  return [pickOpener(language, seed), bridges[j]];
}

module.exports = { OPENERS, BRIDGES, pickOpener, pickOpenerPair };
