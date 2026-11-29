# Voice: voice notes, spoken replies and calls (one-time setup)

Three pieces, each optional and each working without the others:

| Piece | What you get | Runs on | Needs |
|---|---|---|---|
| **Voice notes** | Send a voice note by text, or tap **🎤 Speak** in Talk; the words are handled like a typed message | This server (faster-whisper) | The `voice` extra |
| **Spoken replies** | **▶ Play** on the agent's replies in Talk | This server (Piper) | The `voice` extra and a Piper voice model |
| **Calls** | Ring the agent's number and talk the day through | The phone company's speech (Telnyx TeXML), then this server | Texting set up ([sms.md](sms.md)) and a TeXML application |

Audio is never kept. A voice note is transcribed in memory and dropped; a spoken reply goes straight back to the phone. On calls, speech passes through Telnyx until it moves in-house, and Settings → Voice says so.

## 1. Voice notes and spoken replies (this server)

```bash
cd app
pip install -e '.[voice]'                # faster-whisper and piper-tts
# a Piper voice (about 60 MB): pick any from https://huggingface.co/rhasspy/piper-voices
python -m piper.download_voices en_US-lessac-medium --data-dir "$COS_DATA_DIR/piper"
```

- Whisper's model (`base.en` by default, `COS_WHISPER_MODEL` to change it) downloads itself on first use.
- Piper uses the first `.onnx` in `$COS_DATA_DIR/piper/`, or `COS_PIPER_VOICE=/path/to/voice.onnx`. Keep the `.onnx.json` beside it.
- In the Docker image, both are optional: without them, Settings → Voice shows "off" and nothing else changes.

Check: Settings → Voice reads "Voice notes on · spoken replies on". In Talk, **🎤 Speak** appears in a browser (the iPhone app has its own mic), and each reply gets **▶ Play**.

**Voice notes by text** (Telnyx MMS) need nothing more: send an audio message to the agent's number. Only your number's notes are downloaded. The agent texts back what it heard ("Heard: …"), so a mishearing shows at once. "Approve one and three" works spoken, too.

## 2. Calls (Telnyx TeXML)

The agent answers on the same number it texts from.

1. Telnyx portal → **Voice → TeXML Applications → Add**.
   - **Voice method / URL:** `POST https://<your app>/hooks/call/telnyx/<COS_HOOK_SECRET>/start`
   - **Status callback:** `POST https://<your app>/hooks/call/telnyx/<COS_HOOK_SECRET>/status` (the after-call text depends on it)
2. **Numbers →** your number → **Voice → Connection or app:** the TeXML application.
3. Turn calls on in memory (`memory.json`) and re-import, or `PUT /api/settings/calls`:

   ```json
   "calls": { "enabled": true, "voice": "Polly.Joanna-Neural", "language": "en-US" }
   ```

   `voice` is any TeXML voice Telnyx offers.
4. `TELNYX_PUBLIC_KEY` (set for texting) makes the app refuse unsigned or replayed call webhooks too.

### What a call sounds like

- "Hi, it's Juno. You have 2 things waiting for your OK. What do you need?"
- **"What's waiting?"** reads the numbered list.
- **"Approve one and three"** is read back first ("To check: approve number 1, Add: Dentist, Tue 3:00 PM; and number 3…. Should I go ahead?"). An email draft is read in full. Nothing happens until you say **yes**.
- **Anything else** goes to the agent as a message and the answer is read aloud. An answer that takes more than about 40 seconds, or runs long, comes by text instead.
- **"That's all"** ends the call. A text follows with what was approved and how it went, and what is still waiting.

Only your number gets past the greeting. Other callers hear that the line only takes its owner's calls.

### First live call

Telnyx's TeXML speech recognition fills `SpeechResult`, as in the tests. On the first live call, check the audit log (`call.start`, `call.answer`, `call.end`) and the Talk thread (messages on channel `call`). If a turn comes back empty, check the TeXML application's speech settings.

## Costs

Calls cost about $0.01 a minute on Telnyx, plus its speech recognition and text to speech per use (check telnyx.com/pricing). Voice notes by text are MMS, about $0.015 each. Whisper and Piper on this server cost nothing per use.
