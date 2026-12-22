# Voice architecture

Evidence labels are defined in [COMPONENT_AUDIT.md](COMPONENT_AUDIT.md). No speech vendor was called during this audit, so every latency and quality figure here is a target or a vendor claim.

## Recommendation

Start with push-to-talk in the web app: record, transcribe, send through **the same orchestrator as text**, speak the answer. Add streaming when this works, and wake word last.

```mermaid
sequenceDiagram
  participant U as User
  participant W as Web app
  participant A as API
  participant O as Orchestrator
  U->>W: hold the button and speak
  W->>A: audio clip
  A->>A: speech to text
  A-->>W: transcript, shown at once
  W->>A: normal message, input_mode voice
  A->>O: same path as text
  O-->>W: text stream
  O->>A: finished sentences
  A-->>W: audio, sentence by sentence
  U->>W: press again, playback and task stop
```

## What slice 4 built

| Part | Choice | Why |
|---|---|---|
| Speech to text | Parakeet TDT 0.6B v3 (int8) with sherpa-onnx, in a container without internet access | No key, no cost, no audio leaves the Mac. 2.6 to 5.7 s of speech took 0.2 to 0.4 s on 4 CPU cores in a Linux sandbox [T]. |
| Text to speech | The browser's `speechSynthesis` with a voice of the system | No server and no cost, starts at once, stops at once. Voices that use the internet are skipped. |
| Sound format | The browser converts to 16 kHz WAV | No ffmpeg on the server, and the format is trivial to check |

So the diagram above differs in one point: the server sends no audio, the browser speaks the finished sentences itself.

**Not decided by the planned test yet.** The model was tried on four Polish sentences from a synthetic voice, not on the user's recordings. Two were right. In the others "Solany" became "sołany", "Nasdaqu" became "Nazdaku", "Docker" became "doc" and "najtańsze" lost a letter. The user's own clips decide if it stays. A vendor would replace one container.

## Requirements by stage

| Requirement | MVP | Phase 6 | Later |
|---|---|---|---|
| Speech to text | Whole clip | Streaming with partial text | Local option |
| Text to speech | Sentence by sentence | Streaming | Local option |
| Push-to-talk | Yes | Yes | Global desktop hotkey |
| Voice activity detection | Not needed, the button marks the end | Yes | |
| Interrupting | Button stops playback and the task | Speak over it | |
| Sessions and context | Same conversation as text | Same | Same |
| Choice of voice | Setting | Setting | |
| Wake word | No | No | Through OpenClaw or Hermes first |
| Background on Android | No | No | Limited, see below |

## Interrupting correctly

1. Playback stops in the browser at once, without waiting for the server.
2. The API gets a cancel with the task ID, and unsent speech is dropped.
3. The answer is stored with `complete = false`, so the model later knows it was cut off.
4. An approved action that already started is not undone. The UI says so.

## Pipeline or realtime model

| | STT, model, TTS | Realtime speech model |
|---|---|---|
| Same approvals, router and memory as text | Yes | Needs a second integration |
| Choice of model | Any | The vendor's |
| Delay | Higher | Lower |
| Cost | Mostly the text model | gpt-live-1.2 is $0.05 per active minute [D]: about $45 a month at 30 min a day |

The pipeline wins for the MVP because the spec requires the same orchestration and security for voice and text. Realtime can become an option later.

## Choosing a provider for Polish

No independent Polish accuracy figures were found, so do not choose from marketing pages. Vendor facts:

| STT option | Known [D] |
|---|---|
| [Soniox](https://soniox.com/compare/soniox-vs-openai/polish) | $0.12 per hour realtime, by its own account |
| OpenAI gpt-4o-mini-transcribe | $0.18 per hour, as quoted by Soniox |
| OpenAI gpt-live-transcribe | $0.017 per minute |
| [Deepgram](https://deepgram.com/product/speech-to-text/polish) | Polish streaming, claims under 300 ms |
| [ElevenLabs Scribe](https://elevenlabs.io/speech-to-text/polish) | Polish supported |
| faster-whisper | Local, MIT, no per-minute cost, speed on this Mac unknown |

**Test before choosing:** 30 short clips of the user's own Polish, including English tech words, tickers, names and background noise. Compare word errors, errors on key terms, delay and price. Listen to 3 TTS voices blind on the same 10 sentences.

## Targets

| Measure | MVP | Phase 6 |
|---|---|---|
| Release of the button to transcript | under 1.5 s | under 0.5 s |
| Release of the button to first sound | under 4 s | under 1.5 s |
| Interrupt to silence | under 0.2 s | under 0.2 s |
| Key terms understood | 95% | 97% |

## Android limits

**Unrestricted background listening on Android is not possible, and JARVIS should not promise it.** For apps that target current Android versions ([Android documentation](https://developer.android.com/develop/background-work/services/fgs/restrictions-bg-start)) [D]:

- An app generally cannot start a foreground service from the background.
- A microphone service cannot be created from the background on Android 14 and later. The exceptions include a tap on a notification or widget, and the role of the system's voice interaction service.

What is realistic: talk inside the open app, start from a notification or widget, and then a visible foreground service. OpenClaw's Android app already documents voice wake, so try that before writing our own.

## Privacy

- The microphone is open only while the button is held, with a clear indicator.
- Audio is sent to STT and then dropped. The transcript is kept like any typed message.
- Clips are limited to 60 seconds and 10 MB.
- Voice cannot approve actions in the MVP. See [SECURITY_MODEL.md](SECURITY_MODEL.md).
- Browsers give microphone access only to HTTPS or localhost pages, so phone use needs a certificate, for example through Tailscale.
