'use client';

import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Mic, X } from 'lucide-react';
import {
  formatMicrophoneError,
  pickSupportedAudioMimeType,
  stopMediaRecorderToBlob,
} from '@/lib/audio/recorder';
import { blobTo16kMonoWav, MAX_VOICE_RECORDING_SECONDS } from '@/lib/audio/wavEncoder';
import { cn } from '@/lib/utils';

export type GlyphMoundVariant = 'glyph' | 'dots';

export type VoicePhase = 'idle' | 'listening' | 'thinking' | 'done';

export const T = {
  preRoll: 0.25,
  wordStep: 0.28,
  wordResolve: 0.42,
  postWords: 0.45,
  thinkDuration: 0.85,
  clearStagger: 0.025,
  clearDuration: 0.28,
  particleFlight: 0.55,
  lingeringSpeck: 0.45,
  doneHold: 0.9,
} as const;

export interface Timeline {
  phrase: string;
  words: string[];
  wordTimes: number[];
  listenEnd: number;
  thinkEnd: number;
  total: number;
}

export interface TimelinePhaseState {
  phase: VoicePhase;
  visibleCount: number;
  elapsedListening: number;
  thinkProgress: number;
  doneProgress: number;
}

export interface GlyphMoundVoiceInputProps {
  variant?: GlyphMoundVariant;
  phrase?: string;
  onTranscript?: (transcript: string) => void;
  onLiveTranscript?: (text: string) => void;
  onAudioCapture?: (audioBlob: Blob) => Promise<string>;
  onError?: (message: string) => void;
  onCancel?: () => void;
  liveMode?: boolean;
  embedded?: boolean;
  autoStart?: boolean;
  className?: string;
}

interface SpeechRecognitionAlternativeLike {
  readonly transcript: string;
  readonly confidence: number;
}

interface SpeechRecognitionResultLike {
  readonly isFinal: boolean;
  readonly length: number;
  item(index: number): SpeechRecognitionAlternativeLike;
  [index: number]: SpeechRecognitionAlternativeLike;
}

interface SpeechRecognitionResultListLike {
  readonly length: number;
  item(index: number): SpeechRecognitionResultLike;
  [index: number]: SpeechRecognitionResultLike;
}

interface SpeechRecognitionEventLike extends Event {
  readonly resultIndex: number;
  readonly results: SpeechRecognitionResultListLike;
}

interface SpeechRecognitionErrorEventLike extends Event {
  readonly error: string;
  readonly message?: string;
}

interface SpeechRecognitionInstance extends EventTarget {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  onresult: ((event: SpeechRecognitionEventLike) => void) | null;
  onerror: ((event: SpeechRecognitionErrorEventLike) => void) | null;
  onend: (() => void) | null;
  start(): void;
  stop(): void;
  abort(): void;
}

type SpeechRecognitionConstructor = new () => SpeechRecognitionInstance;
type AudioContextConstructor = new () => AudioContext;

interface SpeechAndAudioWindow extends Window {
  SpeechRecognition?: SpeechRecognitionConstructor;
  webkitSpeechRecognition?: SpeechRecognitionConstructor;
  AudioContext?: AudioContextConstructor;
  webkitAudioContext?: AudioContextConstructor;
}

interface ParticleSpeck {
  dx: number;
  dy: number;
  r: number;
}

interface Particle {
  sx: number;
  sy: number;
  cx: number;
  cy: number;
  tx: number;
  ty: number;
  bornAt: number;
  flightDur: number;
  size: number;
  char: string;
  alpha: number;
  specks: ParticleSpeck[];
}

const DEFAULT_PHRASE = 'Explain how knowledge graphs organize personal research notes';
const LIVE_THINK_DURATION_MS = 350;

export const TIER_FAINT = ['.', ':', '·', "'", '`', ','] as const;
export const TIER_LOW = ['-', '~', '_', ';', '^', '"'] as const;
export const TIER_MID = ['+', '*', '=', '/', '\\', '|', '<', '>'] as const;
export const TIER_HIGH = ['#', '%', '@', '&', '$', '0', '1', 'X'] as const;

export function clearSpan(wordCount: number): number {
  if (wordCount <= 0) return 0;
  return (wordCount - 1) * T.clearStagger + T.clearDuration;
}

export function makeTimeline(phrase: string, startOffset = T.preRoll): Timeline {
  const words = phrase.trim().split(/\s+/).filter(Boolean);
  const wordTimes: number[] = [];
  let cursor = startOffset;

  for (let i = 0; i < words.length; i += 1) {
    wordTimes.push(cursor);
    const step = Math.max(0.18, Math.min(0.42, T.wordStep * 0.72 + words[i].length * 0.022));
    cursor += step;
  }

  const lastWordTime = wordTimes.length > 0 ? wordTimes[wordTimes.length - 1] : startOffset;
  const listenEnd = lastWordTime + T.postWords;
  const thinkEnd = listenEnd + T.thinkDuration;
  const total = thinkEnd + T.doneHold;

  return {
    phrase,
    words,
    wordTimes,
    listenEnd,
    thinkEnd,
    total,
  };
}

export function phaseAt(tl: Timeline, t: number): TimelinePhaseState {
  if (t < 0) {
    return {
      phase: 'idle',
      visibleCount: 0,
      elapsedListening: 0,
      thinkProgress: 0,
      doneProgress: 0,
    };
  }

  if (t < tl.listenEnd) {
    let visibleCount = 0;
    for (let i = 0; i < tl.wordTimes.length; i += 1) {
      if (tl.wordTimes[i] <= t) {
        visibleCount += 1;
      } else {
        break;
      }
    }
    return {
      phase: 'listening',
      visibleCount,
      elapsedListening: t,
      thinkProgress: 0,
      doneProgress: 0,
    };
  }

  if (t < tl.thinkEnd) {
    const thinkSpan = Math.max(0.001, tl.thinkEnd - tl.listenEnd);
    return {
      phase: 'thinking',
      visibleCount: tl.words.length,
      elapsedListening: tl.listenEnd,
      thinkProgress: Math.min(1, (t - tl.listenEnd) / thinkSpan),
      doneProgress: 0,
    };
  }

  const doneSpan = Math.max(0.001, tl.total - tl.thinkEnd);
  return {
    phase: 'done',
    visibleCount: tl.words.length,
    elapsedListening: tl.listenEnd,
    thinkProgress: 1,
    doneProgress: Math.min(1, (t - tl.thinkEnd) / doneSpan),
  };
}

export function stopEarly(tl: Timeline, t: number): Timeline {
  const clamped = Math.max(0, t);
  let kept = 0;
  for (let i = 0; i < tl.wordTimes.length; i += 1) {
    if (tl.wordTimes[i] <= clamped) {
      kept += 1;
    } else {
      break;
    }
  }
  const words = tl.words.slice(0, kept);
  const wordTimes = tl.wordTimes.slice(0, kept);
  const listenEnd = clamped;
  const thinkEnd = listenEnd + T.thinkDuration;
  const total = thinkEnd + T.doneHold;

  return {
    phrase: words.join(' '),
    words,
    wordTimes,
    listenEnd,
    thinkEnd,
    total,
  };
}

export function hn(col: number, row: number, step: number): number {
  let h = (col * 374761393 + row * 668265263 + step * 2147483647) | 0;
  h = ((h ^ (h >> 13)) * 1274126177) | 0;
  h = h ^ (h >> 16);
  return (h >>> 0) / 4294967296;
}

export function moundCentre(t: number): number {
  return 0.5 + 0.055 * Math.sin(t * 0.65) + 0.025 * Math.cos(t * 1.15);
}

export function shape(x: number, t: number, still: boolean, energy = 0.42): number {
  const centre = still ? 0.5 : moundCentre(t);
  const dx = x - centre;
  const mainDune = Math.exp(-(dx * dx) / 0.048);
  const leftShoulder = 0.42 * Math.exp(-Math.pow(x - (centre - 0.19), 2) / 0.024);
  const rightShoulder = 0.38 * Math.exp(-Math.pow(x - (centre + 0.2), 2) / 0.026);
  const baseProfile = Math.min(1, mainDune * 0.88 + leftShoulder + rightShoulder);

  if (still) {
    return baseProfile * (0.28 + energy * 0.46);
  }

  const waveA = Math.sin(x * 16 - t * 2.4) * 0.12;
  const waveB = Math.cos(x * 29 + t * 3.2) * 0.07;
  const breath = 0.04 * Math.sin(t * 1.7);
  const dynamicAmp = 0.24 + energy * 0.72;
  const modulated =
    baseProfile * (dynamicAmp + waveA * (0.35 + energy) + waveB * (0.35 + energy) + breath);

  return Math.max(0.03, Math.min(1, modulated));
}

function formatTimer(seconds: number): string {
  const safe = Math.max(0, Math.floor(seconds));
  const mins = Math.floor(safe / 60);
  const secs = safe % 60;
  return `${mins}:${secs.toString().padStart(2, '0')}`;
}

function getSpeechRecognitionCtor(): SpeechRecognitionConstructor | null {
  if (typeof window === 'undefined') return null;
  const win = window as SpeechAndAudioWindow;
  return win.SpeechRecognition ?? win.webkitSpeechRecognition ?? null;
}

function getAudioContextCtor(): AudioContextConstructor | null {
  if (typeof window === 'undefined') return null;
  const win = window as SpeechAndAudioWindow;
  return win.AudioContext ?? win.webkitAudioContext ?? null;
}

function easeOutCubic(u: number): number {
  const inv = 1 - Math.max(0, Math.min(1, u));
  return 1 - inv * inv * inv;
}

function evalQuadBezier(p0: number, p1: number, p2: number, u: number): number {
  const inv = 1 - u;
  return inv * inv * p0 + 2 * inv * u * p1 + u * u * p2;
}

export function GlyphMoundVoiceInput({
  variant = 'glyph',
  phrase = DEFAULT_PHRASE,
  onTranscript,
  onLiveTranscript,
  onAudioCapture,
  onError,
  onCancel,
  liveMode,
  embedded = false,
  autoStart = false,
  className,
}: GlyphMoundVoiceInputProps) {
  const isLiveMode = liveMode ?? embedded;

  const [phase, setPhase] = useState<VoicePhase>('idle');
  const [words, setWords] = useState<string[]>([]);
  const [elapsedSeconds, setElapsedSeconds] = useState(0);
  const [reducedMotion, setReducedMotion] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const cardRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const wordRefs = useRef<Array<HTMLSpanElement | null>>([]);

  const phaseRef = useRef<VoicePhase>('idle');
  const wordsRef = useRef<string[]>([]);
  const wordAppearTimesRef = useRef<number[]>([]);
  const particlesRef = useRef<Particle[]>([]);
  const liveLevelRef = useRef(0);
  const speechImpulseRef = useRef(0);
  const lastTimerSecondRef = useRef(-1);

  const activeSessionRef = useRef(0);
  const isSimFallbackRef = useRef(false);
  const timelineRef = useRef<Timeline | null>(null);
  const simStartMsRef = useRef(0);
  const simEmittedDoneRef = useRef(false);
  const simClearUntilMsRef = useRef(0);

  const listenStartMsRef = useRef(0);
  const liveTranscriptRef = useRef('');
  const recognitionRef = useRef<SpeechRecognitionInstance | null>(null);
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const audioChunksRef = useRef<Blob[]>([]);
  const micStreamRef = useRef<MediaStream | null>(null);
  const audioCtxRef = useRef<AudioContext | null>(null);
  const analyserRef = useRef<AnalyserNode | null>(null);
  const audioDataRef = useRef<Uint8Array<ArrayBuffer> | null>(null);
  const thinkTimeoutRef = useRef<number | null>(null);
  const maxDurationTimerRef = useRef<number | null>(null);

  const onTranscriptRef = useRef(onTranscript);
  const onLiveTranscriptRef = useRef(onLiveTranscript);
  const onAudioCaptureRef = useRef(onAudioCapture);
  const onErrorRef = useRef(onError);
  onTranscriptRef.current = onTranscript;
  onLiveTranscriptRef.current = onLiveTranscript;
  onAudioCaptureRef.current = onAudioCapture;
  onErrorRef.current = onError;

  const syncPhase = useCallback((next: VoicePhase) => {
    phaseRef.current = next;
    setPhase(next);
  }, []);

  const cleanupLiveAudioAndSpeech = useCallback(() => {
    if (thinkTimeoutRef.current !== null) {
      window.clearTimeout(thinkTimeoutRef.current);
      thinkTimeoutRef.current = null;
    }

    if (maxDurationTimerRef.current !== null) {
      window.clearTimeout(maxDurationTimerRef.current);
      maxDurationTimerRef.current = null;
    }

    const recorder = mediaRecorderRef.current;
    if (recorder) {
      recorder.ondataavailable = null;
      recorder.onstop = null;
      recorder.onerror = null;
      if (recorder.state !== 'inactive') {
        try {
          recorder.stop();
        } catch {
          // Ignore already-stopped MediaRecorder errors
        }
      }
      mediaRecorderRef.current = null;
    }
    audioChunksRef.current = [];

    const recognition = recognitionRef.current;
    if (recognition) {
      recognition.onresult = null;
      recognition.onerror = null;
      recognition.onend = null;
      try {
        recognition.abort();
      } catch {
        // Ignore already-stopped recognition errors
      }
      recognitionRef.current = null;
    }

    const stream = micStreamRef.current;
    if (stream) {
      stream.getTracks().forEach((track) => track.stop());
      micStreamRef.current = null;
    }

    analyserRef.current = null;
    audioDataRef.current = null;

    const audioCtx = audioCtxRef.current;
    if (audioCtx) {
      audioCtxRef.current = null;
      if (audioCtx.state !== 'closed') {
        void audioCtx.close().catch(() => {});
      }
    }

    liveLevelRef.current = 0;
  }, []);

  const reportLiveError = useCallback(
    (message: string) => {
      cleanupLiveAudioAndSpeech();
      setErrorMessage(message);
      syncPhase('idle');
      onErrorRef.current?.(message);
    },
    [cleanupLiveAudioAndSpeech, syncPhase],
  );

  const spawnParticlesForWord = useCallback(
    (wordIdx: number, nowSec: number) => {
      if (reducedMotion) return;
      const cardEl = cardRef.current;
      if (!cardEl) return;

      const cardRect = cardEl.getBoundingClientRect();
      const width = cardRect.width || 440;
      const height = cardRect.height || 148;

      const wordEl = wordRefs.current[wordIdx];
      let targetX = 28 + ((wordIdx * 54) % Math.max(120, width - 150));
      let targetY = 26 + Math.floor((wordIdx * 54) / Math.max(120, width - 150)) * 22;

      if (wordEl) {
        const wRect = wordEl.getBoundingClientRect();
        if (wRect.width > 0 || wRect.height > 0) {
          targetX = wRect.left - cardRect.left + wRect.width * 0.5;
          targetY = wRect.top - cardRect.top + wRect.height * 0.55;
        }
      }

      const centreX = moundCentre(nowSec) * width;
      const baseMoundY = height - 28;
      const count = 7;

      for (let i = 0; i < count; i += 1) {
        const seedA = hn(wordIdx * 13 + i, 17, Math.floor(nowSec * 10));
        const seedB = hn(wordIdx * 29 + i, 43, Math.floor(nowSec * 10) + 3);
        const sx = centreX + (seedA - 0.5) * Math.min(120, width * 0.28);
        const sy = baseMoundY - seedB * 22;
        const tx = targetX + (seedB - 0.5) * 18;
        const ty = targetY + (seedA - 0.5) * 8;
        const cx = (sx + tx) * 0.5 + (seedA - 0.5) * 44;
        const cy = Math.min(sy, ty) - 18 - seedB * 28;

        const specks: ParticleSpeck[] = [];
        for (let s = 0; s < 3; s += 1) {
          const sa = hn(i * 7 + s, wordIdx, 91);
          const sb = hn(i * 11 + s, wordIdx, 53);
          specks.push({
            dx: (sa - 0.5) * 18,
            dy: (sb - 0.5) * 12,
            r: 0.7 + sa * 1.1,
          });
        }

        particlesRef.current.push({
          sx,
          sy,
          cx,
          cy,
          tx,
          ty,
          bornAt: nowSec,
          flightDur: T.particleFlight * (0.82 + seedA * 0.36),
          size: 1.3 + seedB * 1.2,
          char: TIER_HIGH[Math.floor(seedA * TIER_HIGH.length) % TIER_HIGH.length],
          alpha: 0.72 + seedB * 0.28,
          specks,
        });
      }
    },
    [reducedMotion],
  );

  const startSimulation = useCallback(
    (sourcePhrase: string) => {
      cleanupLiveAudioAndSpeech();
      isSimFallbackRef.current = true;
      const prevCount = wordsRef.current.length;
      const clearMs = prevCount > 0 ? clearSpan(prevCount) * 1000 : 0;

      wordsRef.current = [];
      wordRefs.current = [];
      wordAppearTimesRef.current = [];
      setWords([]);
      setElapsedSeconds(0);
      lastTimerSecondRef.current = 0;
      particlesRef.current = [];

      const tl = makeTimeline(sourcePhrase);
      timelineRef.current = tl;
      simClearUntilMsRef.current = performance.now() + clearMs;
      simStartMsRef.current = simClearUntilMsRef.current;
      simEmittedDoneRef.current = false;
      syncPhase('listening');
    },
    [cleanupLiveAudioAndSpeech, syncPhase],
  );

  const finishLiveSession = useCallback(
    async (sessionId: number) => {
      if (sessionId !== activeSessionRef.current || phaseRef.current !== 'listening') return;

      if (maxDurationTimerRef.current !== null) {
        window.clearTimeout(maxDurationTimerRef.current);
        maxDurationTimerRef.current = null;
      }

      syncPhase('thinking');

      const recognition = recognitionRef.current;
      if (recognition) {
        recognition.onresult = null;
        recognition.onerror = null;
        recognition.onend = null;
        try {
          recognition.stop();
        } catch {
          // Ignore already-stopped recognition errors
        }
        recognitionRef.current = null;
      }

      const recorder = mediaRecorderRef.current;
      const recordedChunks = audioChunksRef.current;
      mediaRecorderRef.current = null;

      let rawBlob: Blob | null = null;
      if (recorder) {
        rawBlob = await stopMediaRecorderToBlob(recorder, recordedChunks);
        if (sessionId !== activeSessionRef.current) return;
      }

      cleanupLiveAudioAndSpeech();

      const liveTranscript = liveTranscriptRef.current.trim();

      if (rawBlob && rawBlob.size > 0) {
        const wavBlob = await blobTo16kMonoWav(rawBlob);
        if (sessionId !== activeSessionRef.current) return;

        if (onAudioCaptureRef.current) {
          try {
            const transcribed = (await onAudioCaptureRef.current(wavBlob)).trim();
            if (sessionId !== activeSessionRef.current) return;

            if (transcribed) {
              syncPhase('done');
              onTranscriptRef.current?.(transcribed);
              return;
            }
            if (liveTranscript) {
              syncPhase('done');
              onTranscriptRef.current?.(liveTranscript);
              return;
            }
            reportLiveError('No speech was detected. Please try again.');
            return;
          } catch (err) {
            if (sessionId !== activeSessionRef.current) return;
            if (liveTranscript) {
              syncPhase('done');
              onTranscriptRef.current?.(liveTranscript);
              return;
            }
            const msg =
              err instanceof Error && err.message.trim()
                ? err.message
                : 'Voice transcription failed. Please try again.';
            reportLiveError(msg);
            return;
          }
        }
      }

      if (liveTranscript) {
        thinkTimeoutRef.current = window.setTimeout(() => {
          if (sessionId !== activeSessionRef.current) return;
          thinkTimeoutRef.current = null;
          syncPhase('done');
          onTranscriptRef.current?.(liveTranscript);
        }, LIVE_THINK_DURATION_MS);
        return;
      }

      reportLiveError('No audio was recorded. Please try again.');
    },
    [cleanupLiveAudioAndSpeech, reportLiveError, syncPhase],
  );

  const finishLiveSessionRef = useRef(finishLiveSession);
  finishLiveSessionRef.current = finishLiveSession;

  const startLiveSession = useCallback(() => {
    const sessionId = activeSessionRef.current + 1;
    activeSessionRef.current = sessionId;
    cleanupLiveAudioAndSpeech();

    isSimFallbackRef.current = false;
    timelineRef.current = null;
    liveTranscriptRef.current = '';
    audioChunksRef.current = [];
    wordsRef.current = [];
    wordAppearTimesRef.current = [];
    particlesRef.current = [];
    setErrorMessage(null);
    setWords([]);
    setElapsedSeconds(0);
    lastTimerSecondRef.current = 0;

    const SpeechCtor = getSpeechRecognitionCtor();
    const hasGetUserMedia =
      typeof navigator !== 'undefined' &&
      typeof navigator.mediaDevices?.getUserMedia === 'function';

    if (!hasGetUserMedia && !SpeechCtor) {
      reportLiveError('Microphone capture is not supported in this browser.');
      return;
    }

    listenStartMsRef.current = performance.now();
    syncPhase('listening');

    maxDurationTimerRef.current = window.setTimeout(() => {
      if (sessionId !== activeSessionRef.current) return;
      if (phaseRef.current === 'listening') {
        void finishLiveSessionRef.current(sessionId);
      }
    }, MAX_VOICE_RECORDING_SECONDS * 1000);

    // Optional live interim preview via Web Speech API; never aborts recording or fakes text on failure.
    if (SpeechCtor) {
      const recognition = new SpeechCtor();
      recognition.continuous = true;
      recognition.interimResults = true;
      recognition.lang = 'en-US';
      recognitionRef.current = recognition;

      recognition.onresult = (event) => {
        if (sessionId !== activeSessionRef.current || isSimFallbackRef.current) return;

        const finals: string[] = [];
        const interims: string[] = [];
        for (let i = 0; i < event.results.length; i += 1) {
          const res = event.results[i];
          const alt = res[0];
          if (!alt) continue;
          const piece = alt.transcript.trim();
          if (!piece) continue;
          if (res.isFinal) {
            finals.push(piece);
          } else {
            interims.push(piece);
          }
        }

        const combined = [...finals, ...interims].join(' ').trim();
        liveTranscriptRef.current = combined;
        onLiveTranscriptRef.current?.(combined);

        const nextWords = combined ? combined.split(/\s+/) : [];
        const prevLen = wordsRef.current.length;
        const nowSec = performance.now() / 1000;

        if (nextWords.length > prevLen) {
          for (let idx = prevLen; idx < nextWords.length; idx += 1) {
            wordAppearTimesRef.current[idx] = nowSec;
          }
          speechImpulseRef.current = Math.min(1, speechImpulseRef.current + 0.55);
        }

        wordsRef.current = nextWords;
        setWords(nextWords);

        if (nextWords.length > prevLen) {
          window.requestAnimationFrame(() => {
            if (sessionId !== activeSessionRef.current) return;
            for (let idx = prevLen; idx < nextWords.length; idx += 1) {
              spawnParticlesForWord(idx, performance.now() / 1000);
            }
          });
        }
      };

      recognition.onerror = () => {
        // Ignore SpeechRecognition errors (e.g. network/unavailable on Firefox or Linux Chromium).
      };

      recognition.onend = () => {
        if (sessionId !== activeSessionRef.current || isSimFallbackRef.current) return;
        if (phaseRef.current === 'listening' && !mediaRecorderRef.current && !hasGetUserMedia) {
          void finishLiveSessionRef.current(sessionId);
        }
      };

      try {
        recognition.start();
      } catch {
        recognitionRef.current = null;
      }
    }

    if (!hasGetUserMedia) {
      return;
    }

    void navigator.mediaDevices
      .getUserMedia({ audio: true })
      .then((stream) => {
        if (
          sessionId !== activeSessionRef.current ||
          isSimFallbackRef.current ||
          phaseRef.current !== 'listening'
        ) {
          stream.getTracks().forEach((track) => track.stop());
          return;
        }
        micStreamRef.current = stream;

        if (typeof MediaRecorder === 'undefined') {
          reportLiveError('Audio recording is not supported in this browser.');
          return;
        }

        try {
          const mimeType = pickSupportedAudioMimeType();
          const recorder = mimeType
            ? new MediaRecorder(stream, { mimeType })
            : new MediaRecorder(stream);
          mediaRecorderRef.current = recorder;

          recorder.ondataavailable = (event: BlobEvent) => {
            if (sessionId !== activeSessionRef.current) return;
            if (event.data && event.data.size > 0) {
              audioChunksRef.current.push(event.data);
            }
          };

          recorder.onerror = () => {
            if (sessionId !== activeSessionRef.current) return;
            if (phaseRef.current === 'listening') {
              reportLiveError('Audio recording failed. Please try again.');
            }
          };

          recorder.start(250);
        } catch (err) {
          if (sessionId !== activeSessionRef.current) return;
          reportLiveError(formatMicrophoneError(err));
          return;
        }

        const AudioCtxCtor = getAudioContextCtor();
        if (!AudioCtxCtor) return;

        try {
          const audioCtx = new AudioCtxCtor();
          audioCtxRef.current = audioCtx;
          if (audioCtx.state === 'suspended') {
            void audioCtx.resume().catch(() => {});
          }

          const source = audioCtx.createMediaStreamSource(stream);
          const analyser = audioCtx.createAnalyser();
          analyser.fftSize = 64;
          analyser.smoothingTimeConstant = 0.72;
          source.connect(analyser);

          analyserRef.current = analyser;
          audioDataRef.current = new Uint8Array(new ArrayBuffer(analyser.frequencyBinCount));
        } catch {
          // AnalyserNode visualization is optional; MediaRecorder continues cleanly.
        }
      })
      .catch((err) => {
        if (sessionId !== activeSessionRef.current || isSimFallbackRef.current) return;
        reportLiveError(formatMicrophoneError(err));
      });
  }, [cleanupLiveAudioAndSpeech, reportLiveError, spawnParticlesForWord, syncPhase]);

  const handleActionClick = useCallback(() => {
    if (phaseRef.current === 'thinking') return;

    if (phaseRef.current === 'listening') {
      if (isLiveMode && !isSimFallbackRef.current) {
        void finishLiveSession(activeSessionRef.current);
      } else if (timelineRef.current) {
        const elapsed = Math.max(0, (performance.now() - simStartMsRef.current) / 1000);
        timelineRef.current = stopEarly(timelineRef.current, elapsed);
      }
      return;
    }

    if (isLiveMode) {
      startLiveSession();
    } else {
      activeSessionRef.current += 1;
      startSimulation(phrase);
    }
  }, [finishLiveSession, isLiveMode, phrase, startLiveSession, startSimulation]);

  const handleCancelClick = useCallback(() => {
    activeSessionRef.current += 1;
    cleanupLiveAudioAndSpeech();
    timelineRef.current = null;
    isSimFallbackRef.current = false;
    particlesRef.current = [];
    wordsRef.current = [];
    wordAppearTimesRef.current = [];
    setErrorMessage(null);
    setWords([]);
    setElapsedSeconds(0);
    syncPhase('idle');
    onCancel?.();
  }, [cleanupLiveAudioAndSpeech, onCancel, syncPhase]);

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return;
    const mq = window.matchMedia('(prefers-reduced-motion: reduce)');
    setReducedMotion(mq.matches);

    const onChange = (event: MediaQueryListEvent) => {
      setReducedMotion(event.matches);
    };
    mq.addEventListener('change', onChange);
    return () => {
      mq.removeEventListener('change', onChange);
    };
  }, []);

  useEffect(() => {
    if (!autoStart) return;
    if (isLiveMode) {
      startLiveSession();
    } else {
      activeSessionRef.current += 1;
      startSimulation(phrase);
    }
  }, [autoStart, isLiveMode, phrase, startLiveSession, startSimulation]);

  useEffect(() => {
    return () => {
      activeSessionRef.current += 1;
      cleanupLiveAudioAndSpeech();
    };
  }, [cleanupLiveAudioAndSpeech]);

  useEffect(() => {
    const canvas = canvasRef.current;
    const card = cardRef.current;
    if (!canvas || !card) return;

    let dpr = typeof window !== 'undefined' ? Math.min(2, window.devicePixelRatio || 1) : 1;
    let cssWidth = card.clientWidth || 440;
    let cssHeight = card.clientHeight || 148;

    const resizeCanvas = () => {
      dpr = typeof window !== 'undefined' ? Math.min(2, window.devicePixelRatio || 1) : 1;
      cssWidth = card.clientWidth || 440;
      cssHeight = card.clientHeight || 148;
      canvas.width = Math.max(1, Math.floor(cssWidth * dpr));
      canvas.height = Math.max(1, Math.floor(cssHeight * dpr));
    };

    resizeCanvas();

    let resizeObserver: ResizeObserver | null = null;
    if (typeof ResizeObserver !== 'undefined') {
      resizeObserver = new ResizeObserver(resizeCanvas);
      resizeObserver.observe(card);
    }

    let rafId = 0;

    // Pre-softened radial glow sprite eliminates expensive per-frame ctx.filter = 'blur(6px)'
    let glowSprite: HTMLCanvasElement | null = null;
    if (typeof document !== 'undefined') {
      const sprite = document.createElement('canvas');
      sprite.width = 24;
      sprite.height = 24;
      const sctx = sprite.getContext('2d');
      if (sctx) {
        const grad = sctx.createRadialGradient(12, 12, 0, 12, 12, 12);
        grad.addColorStop(0, 'rgba(155, 195, 255, 0.85)');
        grad.addColorStop(0.42, 'rgba(155, 195, 255, 0.28)');
        grad.addColorStop(1, 'rgba(155, 195, 255, 0)');
        sctx.fillStyle = grad;
        sctx.fillRect(0, 0, 24, 24);
        glowSprite = sprite;
      }
    }

    const renderFrame = (nowMs: number) => {
      const nowSec = nowMs / 1000;

      // Update live audio energy from AnalyserNode when available
      if (phaseRef.current === 'listening' && analyserRef.current && audioDataRef.current) {
        analyserRef.current.getByteFrequencyData(audioDataRef.current);
        let sum = 0;
        const buf = audioDataRef.current;
        for (let i = 0; i < buf.length; i += 1) {
          sum += buf[i];
        }
        const avg = buf.length > 0 ? sum / (buf.length * 255) : 0;
        const boosted = Math.min(1, avg * 2.2);
        liveLevelRef.current = liveLevelRef.current * 0.72 + boosted * 0.28;
      } else {
        liveLevelRef.current *= 0.88;
      }

      speechImpulseRef.current *= 0.9;

      // Drive simulation timeline if running in demo/fallback mode
      const tl = timelineRef.current;
      if (tl && nowMs >= simClearUntilMsRef.current) {
        const elapsed = (nowMs - simStartMsRef.current) / 1000;
        const state = phaseAt(tl, elapsed);

        if (state.phase !== phaseRef.current) {
          syncPhase(state.phase);
        }

        if (state.phase === 'listening') {
          const sec = Math.floor(state.elapsedListening);
          if (sec !== lastTimerSecondRef.current) {
            lastTimerSecondRef.current = sec;
            setElapsedSeconds(sec);
          }
        }

        if (state.visibleCount > wordsRef.current.length) {
          const prevCount = wordsRef.current.length;
          const nextSlice = tl.words.slice(0, state.visibleCount);
          for (let idx = prevCount; idx < nextSlice.length; idx += 1) {
            wordAppearTimesRef.current[idx] = nowSec;
          }
          wordsRef.current = nextSlice;
          setWords(nextSlice);
          speechImpulseRef.current = Math.min(1, speechImpulseRef.current + 0.5);
          onLiveTranscriptRef.current?.(nextSlice.join(' '));

          window.requestAnimationFrame(() => {
            for (let idx = prevCount; idx < nextSlice.length; idx += 1) {
              spawnParticlesForWord(idx, performance.now() / 1000);
            }
          });
        }

        if (state.phase === 'done' && !simEmittedDoneRef.current) {
          simEmittedDoneRef.current = true;
          onTranscriptRef.current?.(tl.words.join(' '));
        }
      } else if (phaseRef.current === 'listening' && !tl) {
        const sec = Math.floor((nowMs - listenStartMsRef.current) / 1000);
        if (sec !== lastTimerSecondRef.current) {
          lastTimerSecondRef.current = sec;
          setElapsedSeconds(sec);
        }
        if (sec >= MAX_VOICE_RECORDING_SECONDS) {
          void finishLiveSessionRef.current(activeSessionRef.current);
        }
      }

      // Draw canvas
      const ctx = canvas.getContext('2d');
      if (ctx) {
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.clearRect(0, 0, cssWidth, cssHeight);

        const activePhase = phaseRef.current;
        let energy = 0.14;
        if (activePhase === 'listening') {
          const syntheticWave = tl ? 0.32 + 0.18 * Math.sin(nowSec * 5.2) : 0.24;
          energy = Math.min(
            1,
            Math.max(
              0.24,
              liveLevelRef.current * 0.85 + speechImpulseRef.current * 0.5 + syntheticWave * 0.35,
            ),
          );
        } else if (activePhase === 'thinking') {
          energy = 0.36 + 0.08 * Math.sin(nowSec * 6);
        } else if (activePhase === 'done') {
          energy = 0.18;
        }

        const cellW = variant === 'dots' ? 8 : 7;
        const cellH = variant === 'dots' ? 8 : 9;
        const cols = Math.max(12, Math.floor((cssWidth - 20) / cellW));
        const maxMoundPx = Math.min(72, cssHeight * 0.52);
        const maxRows = Math.max(4, Math.floor(maxMoundPx / cellH));
        const originX = (cssWidth - cols * cellW) * 0.5;
        const baselineY = cssHeight - 10;
        const flickerTick = reducedMotion ? 0 : Math.floor(nowSec * 7.5);

        const glowPoints: Array<{ x: number; y: number; char: string; alpha: number }> = [];

        if (variant === 'glyph') {
          ctx.font = '600 9px var(--font-mono, ui-monospace, SFMono-Regular, Menlo, monospace)';
          ctx.textAlign = 'center';
          ctx.textBaseline = 'middle';
        }

        for (let col = 0; col < cols; col += 1) {
          const xNorm = (col + 0.5) / cols;
          const edge = Math.pow(Math.sin(Math.PI * xNorm), 0.55);
          const moundH = shape(xNorm, nowSec, reducedMotion, energy);
          const stackHeight = moundH * edge * maxRows;
          const totalRows = Math.ceil(stackHeight);

          for (let row = 0; row < totalRows; row += 1) {
            const rowNorm = row / Math.max(1, stackHeight);
            const n = hn(col, row, flickerTick + col);
            const density = 1 - Math.pow(rowNorm, 1.75) * 0.82;
            if (n > density) continue;

            const px = originX + (col + 0.5) * cellW;
            const py = baselineY - (row + 0.5) * cellH;
            const alpha = Math.max(
              0.08,
              Math.min(0.95, (0.2 + rowNorm * 0.65) * edge * (0.65 + energy * 0.45)),
            );

            let glyphChar: string;
            if (rowNorm > 0.72 || (energy > 0.55 && n < 0.25)) {
              glyphChar = TIER_HIGH[Math.floor(n * 97) % TIER_HIGH.length];
            } else if (rowNorm > 0.42) {
              glyphChar = TIER_MID[Math.floor(n * 89) % TIER_MID.length];
            } else if (rowNorm > 0.18) {
              glyphChar = TIER_LOW[Math.floor(n * 83) % TIER_LOW.length];
            } else {
              glyphChar = TIER_FAINT[Math.floor(n * 79) % TIER_FAINT.length];
            }

            if (variant === 'dots') {
              const r = 1.05 + rowNorm * 1.1 + energy * 0.35;
              ctx.fillStyle =
                rowNorm > 0.7
                  ? `rgba(218, 232, 255, ${alpha.toFixed(3)})`
                  : `rgba(237, 237, 237, ${(alpha * 0.85).toFixed(3)})`;
              ctx.beginPath();
              ctx.arc(px, py, r, 0, Math.PI * 2);
              ctx.fill();
            } else {
              ctx.fillStyle =
                rowNorm > 0.74
                  ? `rgba(220, 234, 255, ${alpha.toFixed(3)})`
                  : `rgba(237, 237, 237, ${(alpha * 0.82).toFixed(3)})`;
              ctx.fillText(glyphChar, px, py);
            }

            if (rowNorm > 0.68 && n < 0.45) {
              glowPoints.push({ x: px, y: py, char: glyphChar, alpha });
            }
          }
        }

        // Update and draw flying quadratic-bezier particles + lingering speck clouds
        const surviving: Particle[] = [];
        for (let i = 0; i < particlesRef.current.length; i += 1) {
          const p = particlesRef.current[i];
          const age = nowSec - p.bornAt;
          if (age < 0) {
            surviving.push(p);
            continue;
          }
          if (age > p.flightDur + T.lingeringSpeck) {
            continue;
          }
          surviving.push(p);

          if (age <= p.flightDur) {
            const u = easeOutCubic(age / p.flightDur);
            const prevU = Math.max(0, u - 0.08);
            const x = evalQuadBezier(p.sx, p.cx, p.tx, u);
            const y = evalQuadBezier(p.sy, p.cy, p.ty, u);
            const pxPrev = evalQuadBezier(p.sx, p.cx, p.tx, prevU);
            const pyPrev = evalQuadBezier(p.sy, p.cy, p.ty, prevU);
            const fade = p.alpha * (1 - Math.pow(u, 3) * 0.25);

            ctx.strokeStyle = `rgba(186, 212, 255, ${(fade * 0.65).toFixed(3)})`;
            ctx.lineWidth = Math.max(1, p.size * 0.75);
            ctx.beginPath();
            ctx.moveTo(pxPrev, pyPrev);
            ctx.lineTo(x, y);
            ctx.stroke();

            ctx.fillStyle = `rgba(244, 248, 255, ${fade.toFixed(3)})`;
            if (variant === 'glyph') {
              ctx.fillText(p.char, x, y);
            } else {
              ctx.beginPath();
              ctx.arc(x, y, p.size, 0, Math.PI * 2);
              ctx.fill();
            }
            glowPoints.push({ x, y, char: p.char, alpha: fade });
          } else {
            const speckProgress = (age - p.flightDur) / T.lingeringSpeck;
            const speckAlpha = Math.max(0, (1 - speckProgress) * 0.55);
            for (let s = 0; s < p.specks.length; s += 1) {
              const sp = p.specks[s];
              const sx = p.tx + sp.dx * (0.4 + speckProgress * 0.9);
              const sy = p.ty + sp.dy * (0.4 + speckProgress * 0.9);
              ctx.fillStyle = `rgba(218, 232, 255, ${speckAlpha.toFixed(3)})`;
              ctx.beginPath();
              ctx.arc(sx, sy, sp.r, 0, Math.PI * 2);
              ctx.fill();
            }
          }
        }
        particlesRef.current = surviving;

        // Additive lighter pre-softened glow pass (no per-frame ctx.filter blur)
        if (!reducedMotion && glowPoints.length > 0) {
          ctx.save();
          ctx.globalCompositeOperation = 'lighter';
          const baseAlpha = 0.28 + energy * 0.22;
          const glowRadius = variant === 'dots' ? 9 : 8;
          const glowDiameter = glowRadius * 2;
          for (let i = 0; i < glowPoints.length; i += 1) {
            const gp = glowPoints[i];
            ctx.globalAlpha = baseAlpha * gp.alpha;
            if (glowSprite) {
              ctx.drawImage(
                glowSprite,
                gp.x - glowRadius,
                gp.y - glowRadius,
                glowDiameter,
                glowDiameter,
              );
            } else {
              ctx.fillStyle = 'rgba(155, 195, 255, 0.35)';
              ctx.beginPath();
              ctx.arc(gp.x, gp.y, variant === 'dots' ? 4.5 : 4, 0, Math.PI * 2);
              ctx.fill();
            }
          }
          ctx.restore();
        }
      }

      rafId = window.requestAnimationFrame(renderFrame);
    };

    rafId = window.requestAnimationFrame(renderFrame);

    return () => {
      window.cancelAnimationFrame(rafId);
      if (resizeObserver) {
        resizeObserver.disconnect();
      }
    };
  }, [reducedMotion, spawnParticlesForWord, syncPhase, variant]);

  const cardElement = (
    <div
      ref={cardRef}
      style={{
        backgroundColor: '#0b0b0b',
        maxWidth: embedded ? 960 : 480,
        width: '100%',
        minHeight: embedded ? 136 : 164,
        borderRadius: 24,
        border: '1px solid var(--color-border, #262626)',
      }}
      className={cn(
        'relative overflow-hidden px-[18px] py-[14px] text-[#ededed] select-none',
        embedded ? className : undefined,
      )}
      data-phase={phase}
      data-variant={variant}
    >
      <canvas
        ref={canvasRef}
        aria-hidden="true"
        className="pointer-events-none absolute inset-0 h-full w-full"
      />

      {/* Top-right status pill + optional cancel button */}
      <div className="relative z-10 flex items-start justify-between gap-3">
        <div
          className="min-h-[54px] flex-1 pr-2 text-[14px] leading-[1.45] tracking-[-0.01em]"
          style={{ textShadow: '0 1px 10px rgba(11, 11, 11, 0.92)' }}
          aria-live="polite"
        >
          {errorMessage ? (
            <div
              role="alert"
              className="flex flex-col gap-2 text-[13px] leading-[1.4] text-[#fca5a5]"
            >
              <p className="m-0">{errorMessage}</p>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={startLiveSession}
                  className="cursor-pointer rounded-full border border-white/15 bg-white/[0.08] px-3 py-1 text-[11px] font-medium text-[#ededed] transition-colors hover:bg-white/[0.16] focus-visible:ring-2 focus-visible:ring-[#7ca6f8] focus-visible:outline-none"
                >
                  Try again
                </button>
                {onCancel && (
                  <button
                    type="button"
                    onClick={handleCancelClick}
                    className="cursor-pointer rounded-full border border-white/10 bg-transparent px-3 py-1 text-[11px] font-medium text-[#b5b5be] transition-colors hover:bg-white/[0.08] hover:text-[#ededed] focus-visible:ring-2 focus-visible:ring-[#7ca6f8] focus-visible:outline-none"
                  >
                    Dismiss
                  </button>
                )}
              </div>
            </div>
          ) : words.length === 0 ? (
            <span className="text-[#78787f]">
              {phase === 'listening'
                ? 'Listening…'
                : phase === 'thinking'
                  ? 'Processing speech…'
                  : 'Tap microphone to speak'}
            </span>
          ) : (
            <p className="m-0 flex flex-wrap gap-x-[0.32em] gap-y-[0.12em]">
              {words.map((word, idx) => (
                <span
                  key={`${idx}-${word}`}
                  ref={(el) => {
                    wordRefs.current[idx] = el;
                  }}
                  className={cn(
                    'inline-block text-[#f1f1f3]',
                    !reducedMotion &&
                      'animate-[gm-word-resolve_380ms_cubic-bezier(0.22,1,0.36,1)_both]',
                  )}
                >
                  {word}
                </span>
              ))}
            </p>
          )}
        </div>

        <div className="flex shrink-0 items-center gap-1.5">
          {phase === 'listening' && (
            <div
              className="inline-flex items-center gap-1.5 rounded-full border border-white/10 bg-white/[0.06] px-2.5 py-1 text-[11px] font-medium text-[#d8d8de] tabular-nums backdrop-blur-sm"
              role="status"
            >
              <span
                className={cn(
                  'h-1.5 w-1.5 rounded-full bg-[#4cc38a]',
                  !reducedMotion && 'animate-pulse',
                )}
              />
              <span>{formatTimer(elapsedSeconds)}</span>
            </div>
          )}

          {phase === 'thinking' && (
            <div
              className="inline-flex items-center gap-1.5 rounded-full border border-white/10 bg-white/[0.06] px-2.5 py-1 text-[11px] font-medium text-[#d8d8de] backdrop-blur-sm"
              role="status"
            >
              <span
                className={cn(
                  'h-1.5 w-1.5 rounded-full bg-[#7ca6f8]',
                  !reducedMotion && 'animate-pulse',
                )}
              />
              <span>thinking</span>
            </div>
          )}

          {onCancel && (
            <button
              type="button"
              onClick={handleCancelClick}
              aria-label="Cancel voice input"
              className="flex h-7 w-7 cursor-pointer items-center justify-center rounded-full border border-white/10 bg-white/[0.05] text-[#9a9aa2] transition-colors hover:bg-white/[0.12] hover:text-[#ededed] focus-visible:ring-2 focus-visible:ring-[#7ca6f8] focus-visible:outline-none"
            >
              <X className="h-3.5 w-3.5" strokeWidth={2} aria-hidden="true" />
            </button>
          )}
        </div>
      </div>

      {/* Bottom-right morphing action button */}
      <div className="relative z-10 mt-4 flex items-center justify-end">
        <button
          type="button"
          onClick={handleActionClick}
          disabled={phase === 'thinking'}
          aria-label={
            phase === 'listening'
              ? 'Stop voice input'
              : phase === 'thinking'
                ? 'Processing voice input'
                : 'Start voice input'
          }
          className={cn(
            'flex h-9 w-9 cursor-pointer items-center justify-center rounded-full border transition-all duration-200 focus-visible:ring-2 focus-visible:ring-[#7ca6f8] focus-visible:outline-none',
            phase === 'listening'
              ? 'border-white/25 bg-[#ededed] text-[#0b0b0b] hover:bg-white'
              : phase === 'thinking'
                ? 'cursor-default border-white/15 bg-white/[0.08] text-[#ededed]'
                : 'border-white/15 bg-white/[0.08] text-[#ededed] hover:bg-white/[0.16]',
          )}
        >
          {phase === 'listening' ? (
            <span className="h-2.5 w-2.5 rounded-[2px] bg-[#0b0b0b] transition-transform duration-150" />
          ) : phase === 'thinking' ? (
            <span className="flex items-center gap-[3px]" aria-hidden="true">
              <span
                className={cn(
                  'h-1 w-1 rounded-full bg-current',
                  !reducedMotion && 'animate-[gm-dot_900ms_ease-in-out_infinite]',
                )}
              />
              <span
                className={cn(
                  'h-1 w-1 rounded-full bg-current',
                  !reducedMotion && 'animate-[gm-dot_900ms_ease-in-out_160ms_infinite]',
                )}
              />
              <span
                className={cn(
                  'h-1 w-1 rounded-full bg-current',
                  !reducedMotion && 'animate-[gm-dot_900ms_ease-in-out_320ms_infinite]',
                )}
              />
            </span>
          ) : (
            <Mic
              className="h-4 w-4 transition-transform duration-150"
              strokeWidth={2}
              aria-hidden="true"
            />
          )}
        </button>
      </div>

      <style>{`
        @keyframes gm-word-resolve {
          0% {
            opacity: 0;
            filter: blur(5px);
            transform: translateY(3px);
          }
          100% {
            opacity: 1;
            filter: blur(0px);
            transform: translateY(0);
          }
        }
        @keyframes gm-dot {
          0%,
          80%,
          100% {
            opacity: 0.3;
            transform: scale(0.85);
          }
          40% {
            opacity: 1;
            transform: scale(1.1);
          }
        }
      `}</style>
    </div>
  );

  if (embedded) {
    return cardElement;
  }

  return (
    <div
      style={{ minHeight: 200, height: '100svh' }}
      className={cn('flex w-full items-center justify-center px-4 py-6', className)}
    >
      {cardElement}
    </div>
  );
}

export default GlyphMoundVoiceInput;
