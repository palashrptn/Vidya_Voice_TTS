/**
 * Every fixed line the English lab (frontend/src/modules/english-studio) can play from a recording,
 * read from the VidyaNX repo's OWN content (bundled read-only by build.mjs).
 *
 * The English lab plays a line from english-studio/audio/<line id>.mp3 when that file exists
 * (audio/lineAudio.ts, world/voice/VoiceProvider.tsx). So the key here is the line id, not a hash.
 *
 *   studio: collectRecordingLines()  (situations, arena, level test, pronunciation, home; the
 *           same list as recording/english-studio-lines.csv)
 *   town:   every `world.*` line in the town's content files (town, place words, Café Chai,
 *           My Classroom). Read from the content itself because world-lines.csv is out of date.
 *
 * Classes: the English lab is for classes 5–12, and none of these lines is limited to classes 5–8,
 * so every line is heard by classes 9–12. (The class-9+ Town Bank has no lines yet: it is closed.)
 *
 * Output: JSON on stdout: [{id, source, activity, speaker, text, tone}]
 */
import { collectRecordingLines } from "@repo/frontend/src/modules/english-studio/recording/collect";
import * as town from "@repo/frontend/src/modules/english-studio/world/content/town";
import * as townWords from "@repo/frontend/src/modules/english-studio/world/content/townWords";
import * as cafe from "@repo/frontend/src/modules/english-studio/world/content/restaurant";
import * as school from "@repo/frontend/src/modules/english-studio/world/content/school";

type Row = { id: string; source: string; activity: string; speaker: string; text: string; tone: string };
const rows: Row[] = [];
const byId = new Map<string, Row>();
function add(r: Row) {
  const seen = byId.get(r.id);
  if (seen) {
    if (seen.text !== r.text) throw new Error(`id ${r.id} has two texts: ${seen.text} | ${r.text}`);
    return;
  }
  byId.set(r.id, r);
  rows.push(r);
}

for (const l of collectRecordingLines()) {
  add({ id: l.id, source: "studio", activity: l.activity, speaker: l.speaker, text: l.text, tone: l.toneAndSpeed });
}

const walked = new Set<unknown>();
function walk(o: unknown, activity: string) {
  if (!o || typeof o !== "object" || walked.has(o)) return;
  walked.add(o);
  const x = o as Record<string, unknown>;
  if (typeof x.id === "string" && x.id.startsWith("world.") && typeof x.text === "string") {
    add({ id: x.id, source: "town", activity, speaker: String(x.speaker ?? "vidya"), text: x.text,
          tone: `${x.tone ?? ""}; ${x.speed ?? "normal"} speed` });
  }
  for (const v of Object.values(x)) walk(v, activity);
}
for (const [activity, mod] of [["town", town], ["town", townWords], ["cafe", cafe], ["school", school]] as const) {
  for (const v of Object.values(mod)) walk(v, activity);
}

process.stdout.write(JSON.stringify(rows, null, 1));
