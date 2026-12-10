/**
 * Extract every fixed tutorial line Vidya speaks in the four science labs, from the
 * VidyaNX repo's OWN data and text functions (bundled read-only by build.mjs), and turn
 * each into the exact sentences the backend caches:
 *
 *   lab line --(lab's own step-speech fn)--> text given to speakVidya(text, lang)
 *     --speakableText(text, lang)--> speechSentences (frontend split, <18 chars merged)
 *     --fetchVidyaSpeech: collapse spaces, cut 800--> POST /labs/vidya/speech
 *     --backend cleanSpeechText + splitSentences--> one sentence
 *     --cacheKey(sentence, english|hindi|marathi, mp3, Charvi, maya2-native-1.0)--> tts/<2>/<hash>.mp3
 *
 * Output: JSON on stdout: [{lab, experiment, step, lang, text, sentences:[{text, key}]}]
 */
import { TUTORIALS as CHEM } from "@repo/frontend/src/modules/chemistry-virtual-lab/tutorial/scripts";
import { tx as chemTx } from "@repo/frontend/src/modules/chemistry-virtual-lab/tutorial/text";
import { TUTORIALS as PHYS } from "@repo/frontend/src/modules/physics_virtual_lab/data/tutorials";
import { localizeCaption } from "@repo/frontend/src/modules/physics_virtual_lab/tutorial/text";
import { TUTORIALS as MATHS } from "@repo/frontend/src/modules/maths_virtual_lab/tutorials/tutorials";
import { stepSpeech as mathsStepSpeech } from "@repo/frontend/src/modules/maths_virtual_lab/tutorials/voice";
import { DEMO_SCRIPTS } from "@repo/frontend/src/modules/bioVl/demo/scripts";
import { stepSpeech as bioStepSpeech } from "@repo/frontend/src/modules/bioVl/demo/tutorialVoice";
import { __setLinesForTest } from "@repo/frontend/src/modules/bioVl/vidya/lineSource";
import { ALL_LINES } from "@repo/frontend/src/modules/bioVl/vidya/lines/index";
import { speakableText } from "@repo/frontend/src/modules/chemistry-virtual-lab/utils/vidyaVoice";
import { splitSentences as feSplit } from "@repo/frontend/src/modules/chemistry-virtual-lab/utils/wakeWord";
import { toVidyaLang } from "@repo/frontend/src/modules/chemistry-virtual-lab/utils/vidyaServerVoice";
import { cleanSpeechText } from "@repo/backend/src/modules/labs/vidya-speech/vidya-speech.service";
import { splitSentences as beSplit, cacheKey, normalizeText } from "@repo/backend/src/modules/labs/vidya-voice/tts-pipeline";
import { presetIdsForClass } from "@repo/frontend/src/modules/chemistry-virtual-lab/components/home/ReadyMadeSection";
import { lockForClass, experimentsFor, boardPracticalsFor } from "@repo/frontend/src/modules/physics_virtual_lab/data/classLock";
import { demoIdsForClass } from "@repo/frontend/src/modules/bioVl/pages/practicalsData";
import manifest from "@repo/frontend/public/biovl/vidya/audio/manifest.json";

type Lang = "en" | "hi" | "mr";
const LANGS: Lang[] = ["en", "hi", "mr"];
const TTS_LANG = { en: "english", hi: "hindi", mr: "marathi" } as const;
const VOICE = "Charvi";
const MODEL = "maya2-native-1.0";

/** chemistry-virtual-lab/utils/vidyaSpeaker.ts speechSentences (not exported there). */
function speechSentences(clean: string): string[] {
	const out: string[] = [];
	for (const s of feSplit(clean)) {
		if (out.length && out[out.length - 1].length < 18) out[out.length - 1] += ` ${s}`;
		else out.push(s);
	}
	return out;
}

/** The exact cached sentences for one speakVidya(text, lang) call. */
function sentencesFor(text: string, lang: Lang) {
	const vl = toVidyaLang(lang) as Lang;
	const out: { text: string; key: string }[] = [];
	for (const piece of speechSentences(speakableText(text, vl))) {
		const req = piece.replace(/\s+/g, " ").trim().slice(0, 800); // fetchVidyaSpeech
		const body = cleanSpeechText(req); // backend
		if (!body) continue;
		for (const s of beSplit(body)) {
			const n = normalizeText(s);
			if (!n) continue;
			out.push({ text: n, key: cacheKey(n, TTS_LANG[vl], "mp3", VOICE, MODEL) });
		}
	}
	return out;
}

const rows: any[] = [];

/** What a Class 9, 10, 11 or 12 student sees in each lab, by the app's own class rules. */
const SENIOR = [9, 10, 11, 12];
const seniorIds: Record<string, Set<string>> = { chemistry: new Set(), physics: new Set(), biology: new Set() };
for (const c of SENIOR) {
	presetIdsForClass(c)?.forEach((id: string) => seniorIds.chemistry.add(id));
	const lock = lockForClass(c);
	if (lock) [...experimentsFor(lock), ...boardPracticalsFor(lock)].forEach((e: any) => seniorIds.physics.add(e.id));
	demoIdsForClass(c)?.forEach((id: string) => seniorIds.biology.add(id));
}
const add = (lab: string, experiment: string, step: number, lang: Lang, text: string | null | undefined, classes?: string) => {
	if (!text || !text.trim()) return;
	rows.push({ lab, experiment, step: step + 1, lang, text, ...(classes ? { classes } : {}), sentences: sentencesFor(text, lang) });
};

async function main() {
	// Chemistry: TutorialPlayer onStep -> speakVidya(tx(caption, l), l)
	for (const [id, script] of Object.entries(CHEM))
		script.steps.forEach((s: any, i: number) => LANGS.forEach((l) => add("chemistry", id, i, l, chemTx(s.caption, l))));

	// Physics: presenter.caption(english) -> sayTutorialLine(localizeCaption(english, lang), lang)
	for (const [id, tut] of Object.entries(PHYS))
		(tut as any).steps.forEach((s: any, i: number) => {
			if (typeof s.caption === "string" && s.caption.trim())
				LANGS.forEach((l) => add("physics", id, i, l, localizeCaption(s.caption, l)));
		});

	// Maths: TutorialPlayer -> speakVidya(stepSpeech(step, lang), lang)
	for (const def of MATHS as any[])
		def.steps.forEach((s: any, i: number) => LANGS.forEach((l) => add("maths", def.id, i, l, mathsStepSpeech(s, l), def.classes)));

	// Biology: DemoPlayerPage onStep -> stepSpeech(demoId, step, i, lang) -> speakVidya(line.text, line.voice)
	__setLinesForTest(ALL_LINES as any, manifest);
	for (const [id, script] of Object.entries(DEMO_SCRIPTS))
		for (let i = 0; i < (script as any).steps.length; i++)
			for (const l of LANGS) {
				const line = await bioStepSpeech(id, (script as any).steps[i], i, l as any);
				if (line) add("biology", id, i, toVidyaLang(line.voice as string) as Lang, line.text);
			}

	for (const r of rows) if (seniorIds[r.lab]) r.senior = seniorIds[r.lab].has(r.experiment);
	process.stdout.write(JSON.stringify(rows));
}

main().catch((e) => {
	console.error(e);
	process.exit(1);
});
