"use client";

import { type PointerEvent, useEffect, useRef, useState } from "react";
import { call, message, type User } from "./api";

const RATE = 16_000; // what the speech model expects
const MAX_SECONDS = 60;
const VOICE = "jarvis-voice";

/** Polish voices of this device. The others would send the answer to a server of the browser's maker. */
export const voices = () => speechSynthesis.getVoices().filter((v) => v.localService && v.lang.startsWith("pl"));

/** What should be heard: no code, tables, addresses or Markdown signs. */
function plain(markdown: string) {
  return markdown
    .replace(/```[\s\S]*?(?:```|$)/g, "\n")
    .replace(/^\s*\|.*$/gm, "")
    .replace(/!?\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/ ?\[(?:\d{1,3}|brak źródła)\]/g, "")
    .replace(/https?:\/\/\S+/g, "")
    .replace(/^\s*(?:#+|[-*+>]|\d+[.)])\s+/gm, "")
    .replace(/`|\*(?=\S)|(?<=\S)\*|(?<!\w)_|_(?!\w)/g, "");
}

function sentences(markdown: string) {
  const parts = new Intl.Segmenter("pl", { granularity: "sentence" }).segment(plain(markdown));
  return Array.from(parts, (p) => p.segment.trim()).filter((s) => /[\p{L}\p{N}]/u.test(s));
}

/** Reads the answer to one spoken message, sentence by sentence while it is written. */
export class Speaker {
  private task = "";
  private said = 0;
  private queue = new Set<SpeechSynthesisUtterance>(); // also keeps Chrome from dropping them before they end

  constructor(private onChange: (speaking: boolean) => void) {}

  /** Safari speaks later only if the page already spoke during a click. */
  unlock() {
    speechSynthesis.speak(new SpeechSynthesisUtterance(""));
  }

  start(task: string) {
    this.stop();
    this.task = task;
  }

  /** Say what is new in the text. The last sentence waits until it is complete. */
  say(task: string, text: string, final: boolean) {
    if (task !== this.task) return;
    const ready = sentences(text).slice(this.said, final ? undefined : -1);
    this.said += ready.length;
    const available = voices();
    const voice = available.find((v) => v.voiceURI === localStorage.getItem(VOICE)) ?? available[0];
    if (!voice) return;
    for (const sentence of ready) {
      const u = new SpeechSynthesisUtterance(sentence);
      u.voice = voice;
      u.lang = voice.lang;
      u.onend = u.onerror = () => {
        this.queue.delete(u);
        this.onChange(this.queue.size > 0);
      };
      this.queue.add(u);
      speechSynthesis.speak(u);
    }
    this.onChange(this.queue.size > 0);
  }

  stop() {
    this.task = "";
    this.said = 0;
    this.queue.clear();
    speechSynthesis.cancel();
    this.onChange(false);
  }
}

export function VoiceChoice() {
  const [items, setItems] = useState<SpeechSynthesisVoice[]>([]);
  const [chosen, setChosen] = useState(() => localStorage.getItem(VOICE) ?? "");

  useEffect(() => {
    const load = () => setItems(voices());
    load(); // Chrome fills the list later
    speechSynthesis.addEventListener("voiceschanged", load);
    return () => speechSynthesis.removeEventListener("voiceschanged", load);
  }, []);

  if (items.length < 2) return null;
  return (
    <label>
      Głos JARVIS-a
      <select
        value={items.some((v) => v.voiceURI === chosen) ? chosen : items[0].voiceURI}
        onChange={(e) => {
          localStorage.setItem(VOICE, e.target.value);
          setChosen(e.target.value);
        }}
      >
        {items.map((v) => (
          <option key={v.voiceURI} value={v.voiceURI}>
            {v.name}
          </option>
        ))}
      </select>
    </label>
  );
}

/** Opens the microphone. The returned function closes it and gives the clip: WAV, mono, 16 kHz. */
async function record() {
  const mic = await navigator.mediaDevices.getUserMedia({ audio: true });
  const recorder = new MediaRecorder(mic);
  const parts: Blob[] = [];
  recorder.ondataavailable = (e) => parts.push(e.data);
  const stopped = new Promise((done) => (recorder.onstop = done));
  recorder.start();
  return async () => {
    if (recorder.state !== "inactive") recorder.stop();
    await stopped;
    for (const track of mic.getTracks()) track.stop();
    // Decoding also changes the sample rate to that of the context.
    const sound = await new OfflineAudioContext(1, 1, RATE).decodeAudioData(await new Blob(parts).arrayBuffer());
    return wav(sound.getChannelData(0).subarray(0, MAX_SECONDS * RATE));
  };
}

function wav(sound: Float32Array) {
  const view = new DataView(new ArrayBuffer(44 + sound.length * 2));
  const ascii = (at: number, s: string) => [...s].forEach((c, i) => view.setUint8(at + i, c.charCodeAt(0)));
  ascii(0, "RIFF");
  view.setUint32(4, 36 + sound.length * 2, true);
  ascii(8, "WAVEfmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // channels
  view.setUint32(24, RATE, true);
  view.setUint32(28, RATE * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  ascii(36, "data");
  view.setUint32(40, sound.length * 2, true);
  sound.forEach((s, i) => view.setInt16(44 + i * 2, Math.max(-1, Math.min(1, s)) * 32767, true));
  return new Blob([view], { type: "audio/wav" });
}

const LABELS = { idle: "Mów", opening: "Czekaj…", recording: "Słucham…", working: "Rozumiem…" };
const HOLD = "Przytrzymaj przycisk i mów, a potem puść.";

/** Push to talk. The microphone is open only while the button is held. */
export function Mic(props: {
  user: User;
  onPress: () => void;
  onText: (text: string) => void;
  onHint: (hint: string) => void;
}) {
  const { user, onPress, onText, onHint } = props;
  const [state, setState] = useState<keyof typeof LABELS>("idle");
  const held = useRef(false);
  const close = useRef<(() => Promise<Blob>) | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);

  useEffect(
    () => () => {
      held.current = false;
      clearTimeout(timer.current);
      void close.current?.().catch(() => {});
    },
    [],
  );

  async function press() {
    if (state !== "idle") return;
    held.current = true;
    onHint("");
    onPress();
    setState("opening");
    try {
      close.current = await record();
    } catch (e) {
      setState("idle");
      return onHint(
        e instanceof DOMException && e.name === "NotFoundError"
          ? "Nie widzę mikrofonu."
          : "Przeglądarka nie dała dostępu do mikrofonu. Zezwól na niego w ustawieniach tej strony.",
      );
    }
    // Released while the browser was still asking for permission.
    if (!held.current) return release();
    setState("recording");
    timer.current = setTimeout(release, (MAX_SECONDS - 1) * 1000);
  }

  async function release() {
    held.current = false;
    const stop = close.current;
    if (!stop) return;
    close.current = null;
    clearTimeout(timer.current);
    setState("working");
    try {
      const clip = await stop().catch(() => null);
      if (!clip || clip.size < RATE * 2 * 0.4) return onHint(HOLD); // under 0.4 s
      const { text } = await call<{ text: string }>("/voice/transcriptions", { method: "POST", user, body: clip });
      if (text) onText(text);
      else onHint("Nic nie usłyszałem. Spróbuj jeszcze raz.");
    } catch (e) {
      onHint(message(e));
    } finally {
      setState("idle");
    }
  }

  // Browsers hide the microphone from pages that are not HTTPS or localhost.
  if (!navigator.mediaDevices) return null;
  return (
    <button
      type="button"
      className="mic quiet"
      data-state={state}
      title={HOLD}
      onPointerDown={(e: PointerEvent<HTMLButtonElement>) => {
        if (e.button) return;
        e.currentTarget.setPointerCapture(e.pointerId);
        void press();
      }}
      onPointerUp={release}
      onPointerCancel={release}
      onKeyDown={(e) => {
        if (e.key !== " " && e.key !== "Enter") return;
        e.preventDefault();
        if (!e.repeat) void press();
      }}
      onKeyUp={(e) => {
        if (e.key === " " || e.key === "Enter") void release();
      }}
      onBlur={release}
      onContextMenu={(e) => e.preventDefault()}
    >
      {LABELS[state]}
    </button>
  );
}
