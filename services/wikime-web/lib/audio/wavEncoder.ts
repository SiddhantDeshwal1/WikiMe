export const MAX_VOICE_RECORDING_SECONDS = 120;

const TARGET_SAMPLE_RATE = 16000;

interface AudioWindow extends Window {
  AudioContext?: typeof AudioContext;
  webkitAudioContext?: typeof AudioContext;
  OfflineAudioContext?: typeof OfflineAudioContext;
  webkitOfflineAudioContext?: typeof OfflineAudioContext;
}

function writeAscii(view: DataView, offset: number, text: string): void {
  for (let i = 0; i < text.length; i += 1) {
    view.setUint8(offset + i, text.charCodeAt(i));
  }
}

/**
 * Encodes mono floating-point audio samples (-1..1) as a 16-bit PCM RIFF/WAVE Blob.
 */
export function encodePcm16Wav(samples: Float32Array, sampleRate: number): Blob {
  const safeSampleRate =
    Number.isFinite(sampleRate) && sampleRate > 0 ? Math.round(sampleRate) : TARGET_SAMPLE_RATE;
  const numChannels = 1;
  const bitsPerSample = 16;
  const blockAlign = (numChannels * bitsPerSample) / 8;
  const byteRate = safeSampleRate * blockAlign;
  const dataByteLength = samples.length * blockAlign;
  const buffer = new ArrayBuffer(44 + dataByteLength);
  const view = new DataView(buffer);

  writeAscii(view, 0, 'RIFF');
  view.setUint32(4, 36 + dataByteLength, true);
  writeAscii(view, 8, 'WAVE');
  writeAscii(view, 12, 'fmt ');
  view.setUint32(16, 16, true); // PCM fmt chunk size
  view.setUint16(20, 1, true); // AudioFormat = 1 (PCM)
  view.setUint16(22, numChannels, true);
  view.setUint32(24, safeSampleRate, true);
  view.setUint32(28, byteRate, true);
  view.setUint16(32, blockAlign, true);
  view.setUint16(34, bitsPerSample, true);
  writeAscii(view, 36, 'data');
  view.setUint32(40, dataByteLength, true);

  let offset = 44;
  for (let i = 0; i < samples.length; i += 1) {
    const raw = samples[i];
    const clamped = Number.isFinite(raw) ? Math.max(-1, Math.min(1, raw)) : 0;
    const pcm = clamped < 0 ? Math.round(clamped * 0x8000) : Math.round(clamped * 0x7fff);
    view.setInt16(offset, pcm, true);
    offset += 2;
  }

  return new Blob([buffer], { type: 'audio/wav' });
}

function downmixToMono(audioBuffer: AudioBuffer): Float32Array<ArrayBuffer> {
  const { numberOfChannels, length } = audioBuffer;
  const mono = new Float32Array(length);
  if (numberOfChannels <= 0 || length <= 0) {
    return mono;
  }
  if (numberOfChannels === 1) {
    mono.set(audioBuffer.getChannelData(0));
    return mono;
  }

  for (let ch = 0; ch < numberOfChannels; ch += 1) {
    const channelData = audioBuffer.getChannelData(ch);
    for (let i = 0; i < length; i += 1) {
      mono[i] += channelData[i];
    }
  }

  const invChannels = 1 / numberOfChannels;
  for (let i = 0; i < length; i += 1) {
    mono[i] *= invChannels;
  }
  return mono;
}

function resampleLinear(
  samples: Float32Array,
  fromRate: number,
  toRate: number,
): Float32Array<ArrayBuffer> {
  if (samples.length === 0 || fromRate === toRate || fromRate <= 0 || toRate <= 0) {
    const copy = new Float32Array(samples.length);
    copy.set(samples);
    return copy;
  }

  const ratio = fromRate / toRate;
  const targetLength = Math.max(1, Math.round(samples.length / ratio));
  const out = new Float32Array(targetLength);

  for (let i = 0; i < targetLength; i += 1) {
    const srcPos = i * ratio;
    const idx = Math.floor(srcPos);
    const frac = srcPos - idx;
    const s0 = samples[Math.min(idx, samples.length - 1)];
    const s1 = samples[Math.min(idx + 1, samples.length - 1)];
    out[i] = s0 + (s1 - s0) * frac;
  }

  return out;
}

function getAudioContextCtor(): typeof AudioContext | null {
  if (typeof window === 'undefined') return null;
  const win = window as AudioWindow;
  return win.AudioContext ?? win.webkitAudioContext ?? null;
}

function getOfflineAudioContextCtor(): typeof OfflineAudioContext | null {
  if (typeof window === 'undefined') return null;
  const win = window as AudioWindow;
  return win.OfflineAudioContext ?? win.webkitOfflineAudioContext ?? null;
}

async function readBlobArrayBuffer(blob: Blob): Promise<ArrayBuffer> {
  if (typeof blob.arrayBuffer === 'function') {
    return blob.arrayBuffer();
  }
  return new Promise<ArrayBuffer>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      if (reader.result instanceof ArrayBuffer) {
        resolve(reader.result);
      } else {
        reject(new Error('Unable to read audio blob as ArrayBuffer.'));
      }
    };
    reader.onerror = () => {
      reject(reader.error ?? new Error('Unable to read audio blob.'));
    };
    reader.readAsArrayBuffer(blob);
  });
}

async function resampleTo16k(
  monoSamples: Float32Array<ArrayBuffer>,
  sourceRate: number,
): Promise<Float32Array> {
  if (sourceRate === TARGET_SAMPLE_RATE || monoSamples.length === 0) {
    return monoSamples;
  }

  const OfflineCtxCtor = getOfflineAudioContextCtor();
  if (OfflineCtxCtor) {
    try {
      const targetLength = Math.max(
        1,
        Math.round((monoSamples.length * TARGET_SAMPLE_RATE) / sourceRate),
      );
      const offlineCtx = new OfflineCtxCtor(1, targetLength, TARGET_SAMPLE_RATE);
      const sourceBuffer = offlineCtx.createBuffer(1, monoSamples.length, sourceRate);
      if (typeof sourceBuffer.copyToChannel === 'function') {
        sourceBuffer.copyToChannel(monoSamples, 0);
      } else {
        sourceBuffer.getChannelData(0).set(monoSamples);
      }
      const source = offlineCtx.createBufferSource();
      source.buffer = sourceBuffer;
      source.connect(offlineCtx.destination);
      source.start(0);
      const rendered = await offlineCtx.startRendering();
      return rendered.getChannelData(0);
    } catch {
      // Fall back to deterministic linear interpolation when OfflineAudioContext fails.
    }
  }

  return resampleLinear(monoSamples, sourceRate, TARGET_SAMPLE_RATE);
}

/**
 * Decodes recorded browser audio (WebM/Opus, MP4/AAC, etc.) into a 16 kHz mono 16-bit PCM WAV
 * Blob. Falls back cleanly to the original Blob when already WAV or when Web Audio decoding is
 * unavailable/unsupported.
 */
export async function blobTo16kMonoWav(blob: Blob): Promise<Blob> {
  const mime = blob.type.toLowerCase();
  if (blob.size === 0 || mime.startsWith('audio/wav') || mime.startsWith('audio/x-wav')) {
    return blob;
  }

  const AudioCtxCtor = getAudioContextCtor();
  if (!AudioCtxCtor) {
    return blob;
  }

  let audioCtx: AudioContext | null = null;
  try {
    audioCtx = new AudioCtxCtor();
    if (typeof audioCtx.decodeAudioData !== 'function') {
      return blob;
    }

    const arrayBuffer = await readBlobArrayBuffer(blob);
    const decoded = await audioCtx.decodeAudioData(arrayBuffer);
    if (!decoded || decoded.length === 0 || decoded.numberOfChannels <= 0) {
      return blob;
    }

    const mono = downmixToMono(decoded);
    const resampled = await resampleTo16k(mono, decoded.sampleRate);
    return encodePcm16Wav(resampled, TARGET_SAMPLE_RATE);
  } catch {
    return blob;
  } finally {
    if (audioCtx && audioCtx.state !== 'closed' && typeof audioCtx.close === 'function') {
      void audioCtx.close().catch(() => {});
    }
  }
}
