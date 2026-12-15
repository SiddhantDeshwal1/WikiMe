import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  blobTo16kMonoWav,
  encodePcm16Wav,
  MAX_VOICE_RECORDING_SECONDS,
} from '@/lib/audio/wavEncoder';

function readAscii(view: DataView, start: number, length: number): string {
  let out = '';
  for (let i = 0; i < length; i += 1) {
    out += String.fromCharCode(view.getUint8(start + i));
  }
  return out;
}

async function readBlobBuffer(blob: Blob): Promise<ArrayBuffer> {
  if (typeof blob.arrayBuffer === 'function') {
    return blob.arrayBuffer();
  }
  return new Promise<ArrayBuffer>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      if (reader.result instanceof ArrayBuffer) {
        resolve(reader.result);
      } else {
        reject(new Error('Expected ArrayBuffer from FileReader'));
      }
    };
    reader.onerror = () => reject(reader.error ?? new Error('FileReader error'));
    reader.readAsArrayBuffer(blob);
  });
}

describe('wavEncoder', () => {
  afterEach(() => {
    delete (window as { AudioContext?: unknown }).AudioContext;
    delete (window as { OfflineAudioContext?: unknown }).OfflineAudioContext;
    vi.restoreAllMocks();
  });

  it('exports MAX_VOICE_RECORDING_SECONDS as 120 seconds', () => {
    expect(MAX_VOICE_RECORDING_SECONDS).toBe(120);
  });

  it('encodes valid RIFF/WAVE 16-bit mono PCM WAV headers and clamped samples', async () => {
    const samples = new Float32Array([-2.5, -1, 0, 0.5, 1, 2.5, Number.NaN]);
    const wavBlob = encodePcm16Wav(samples, 16000);

    expect(wavBlob.type).toBe('audio/wav');

    const buffer = await readBlobBuffer(wavBlob);
    const view = new DataView(buffer);

    expect(buffer.byteLength).toBe(44 + samples.length * 2);
    expect(readAscii(view, 0, 4)).toBe('RIFF');
    expect(view.getUint32(4, true)).toBe(36 + samples.length * 2);
    expect(readAscii(view, 8, 4)).toBe('WAVE');
    expect(readAscii(view, 12, 4)).toBe('fmt ');
    expect(view.getUint32(16, true)).toBe(16); // PCM subchunk size
    expect(view.getUint16(20, true)).toBe(1); // PCM format
    expect(view.getUint16(22, true)).toBe(1); // mono
    expect(view.getUint32(24, true)).toBe(16000); // sample rate
    expect(view.getUint32(28, true)).toBe(32000); // byte rate = 16000 * 1 * 2
    expect(view.getUint16(32, true)).toBe(2); // block align
    expect(view.getUint16(34, true)).toBe(16); // bits per sample
    expect(readAscii(view, 36, 4)).toBe('data');
    expect(view.getUint32(40, true)).toBe(samples.length * 2);

    // Clamped PCM int16 values
    expect(view.getInt16(44, true)).toBe(-32768);
    expect(view.getInt16(46, true)).toBe(-32768);
    expect(view.getInt16(48, true)).toBe(0);
    expect(view.getInt16(50, true)).toBe(Math.round(0.5 * 0x7fff));
    expect(view.getInt16(52, true)).toBe(32767);
    expect(view.getInt16(54, true)).toBe(32767);
    expect(view.getInt16(56, true)).toBe(0);
  });

  it('returns original Blob when already audio/wav or when AudioContext decoding is unavailable', async () => {
    const wavInput = new Blob([new Uint8Array([1, 2, 3, 4])], { type: 'audio/wav' });
    expect(await blobTo16kMonoWav(wavInput)).toBe(wavInput);

    const webmInput = new Blob([new Uint8Array([5, 6, 7, 8])], { type: 'audio/webm' });
    expect(await blobTo16kMonoWav(webmInput)).toBe(webmInput);
  });

  it('downmixes stereo decoded audio and resamples to 16000 Hz mono WAV', async () => {
    const ch0 = new Float32Array(4800).fill(0.5);
    const ch1 = new Float32Array(4800).fill(-0.1);
    const closeMock = vi.fn().mockResolvedValue(undefined);

    class MockAudioContext {
      state = 'running';
      close = closeMock;
      decodeAudioData = vi.fn().mockResolvedValue({
        numberOfChannels: 2,
        length: 4800,
        sampleRate: 48000,
        getChannelData: (ch: number) => (ch === 0 ? ch0 : ch1),
      });
    }

    Object.defineProperty(window, 'AudioContext', {
      writable: true,
      configurable: true,
      value: MockAudioContext,
    });

    const webmInput = new Blob([new Uint8Array([10, 20, 30, 40])], { type: 'audio/webm' });
    const converted = await blobTo16kMonoWav(webmInput);

    expect(converted.type).toBe('audio/wav');
    expect(closeMock).toHaveBeenCalledTimes(1);

    const buffer = await readBlobBuffer(converted);
    const view = new DataView(buffer);
    expect(readAscii(view, 0, 4)).toBe('RIFF');
    expect(readAscii(view, 8, 4)).toBe('WAVE');
    expect(view.getUint16(22, true)).toBe(1);
    expect(view.getUint32(24, true)).toBe(16000);
    expect(view.getUint16(34, true)).toBe(16);
    // 4800 samples at 48kHz -> 1600 samples at 16kHz -> 3200 bytes
    expect(view.getUint32(40, true)).toBe(1600 * 2);
    // Average of 0.5 and -0.1 is 0.2
    expect(view.getInt16(44, true)).toBe(Math.round(0.2 * 0x7fff));
  });
});
