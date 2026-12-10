# Test Indic Parler-TTS locally on Mac — OFFLINE version.
# Run from services/tts-parler/: ../../tts-test/bin/python scripts/test_indic_parler.py (loads ./models/).

import time
import torch
import soundfile as sf
from parler_tts import ParlerTTSForConditionalGeneration
from transformers import AutoTokenizer

device = "mps" if torch.backends.mps.is_available() else "cpu"
print(f"Running on: {device}")

MODEL_DIR = "./models/indic-parler-tts"     # local folder, not internet
DESC_TOKENIZER_DIR = "./models/flan-t5-large"

model = ParlerTTSForConditionalGeneration.from_pretrained(MODEL_DIR).to(device)
prompt_tokenizer = AutoTokenizer.from_pretrained(MODEL_DIR)
desc_tokenizer = AutoTokenizer.from_pretrained(DESC_TOKENIZER_DIR)

# ---- Vidya's voice definition (keep this text constant = same voice) ----
VOICE_HINDI = (
    "Divya speaks in a warm, clear and friendly voice, "
    "at a moderate pace, with very clear audio and no background noise."
)
VOICE_MARATHI = (
    "Sunita speaks in a warm, clear and friendly voice, "
    "at a moderate pace, with very clear audio and no background noise."
)

TEST_LINES = [
    ("hindi_1.wav",   VOICE_HINDI,   "नमस्ते! मैं विद्या हूँ। आज हम प्रकाश संश्लेषण के बारे में सीखेंगे।"),
    ("hindi_2.wav",   VOICE_HINDI,   "बहुत अच्छा! तुम्हारा उत्तर बिल्कुल सही है।"),
    ("marathi_1.wav", VOICE_MARATHI, "नमस्कार! मी विद्या आहे. आज आपण प्रकाशसंश्लेषणाबद्दल शिकणार आहोत."),
    ("marathi_2.wav", VOICE_MARATHI, "खूप छान! तुझे उत्तर अगदी बरोबर आहे."),
]

for filename, voice, text in TEST_LINES:
    t0 = time.time()
    desc_ids = desc_tokenizer(voice, return_tensors="pt").input_ids.to(device)
    prompt_ids = prompt_tokenizer(text, return_tensors="pt").input_ids.to(device)
    with torch.no_grad():
        audio = model.generate(input_ids=desc_ids, prompt_input_ids=prompt_ids)
    audio = audio.cpu().numpy().squeeze()
    sf.write(filename, audio, model.config.sampling_rate)
    secs_audio = len(audio) / model.config.sampling_rate
    print(f"{filename}: {secs_audio:.1f}s of audio in {time.time()-t0:.1f}s")

print("\nDone. Play the .wav files: open hindi_1.wav")