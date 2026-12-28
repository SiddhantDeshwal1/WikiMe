export interface SseFrame {
  event: string;
  data: string;
}

/**
 * Stateful incremental parser for Server-Sent Events (SSE) over ReadableStream chunks.
 * Handles split lines across chunk boundaries, multi-line `data:` fields, and comment keep-alives.
 */
export class SseFrameParser {
  private buffer = '';
  private currentEvent = 'message';
  private currentDataLines: string[] = [];

  feed(chunk: string): SseFrame[] {
    if (!chunk) return [];
    this.buffer += chunk.replace(/\r\n/g, '\n').replace(/\r/g, '\n');

    const frames: SseFrame[] = [];
    let newlineIdx = this.buffer.indexOf('\n');

    while (newlineIdx !== -1) {
      const line = this.buffer.slice(0, newlineIdx);
      this.buffer = this.buffer.slice(newlineIdx + 1);
      const emitted = this.processLine(line);
      if (emitted) {
        frames.push(emitted);
      }
      newlineIdx = this.buffer.indexOf('\n');
    }

    return frames;
  }

  flush(): SseFrame[] {
    const frames: SseFrame[] = [];
    if (this.buffer.length > 0) {
      const emitted = this.processLine(this.buffer);
      this.buffer = '';
      if (emitted) {
        frames.push(emitted);
      }
    }
    const finalFrame = this.dispatchFrame();
    if (finalFrame) {
      frames.push(finalFrame);
    }
    return frames;
  }

  private processLine(line: string): SseFrame | null {
    if (line === '') {
      return this.dispatchFrame();
    }

    if (line.startsWith(':')) {
      return null;
    }

    const colonIdx = line.indexOf(':');
    const field = colonIdx === -1 ? line : line.slice(0, colonIdx);
    let value = colonIdx === -1 ? '' : line.slice(colonIdx + 1);
    if (value.startsWith(' ')) {
      value = value.slice(1);
    }

    if (field === 'event') {
      this.currentEvent = value || 'message';
    } else if (field === 'data') {
      this.currentDataLines.push(value);
    }

    return null;
  }

  private dispatchFrame(): SseFrame | null {
    if (this.currentDataLines.length === 0 && this.currentEvent === 'message') {
      return null;
    }
    const frame: SseFrame = {
      event: this.currentEvent || 'message',
      data: this.currentDataLines.join('\n'),
    };
    this.currentEvent = 'message';
    this.currentDataLines = [];
    return frame;
  }
}

export function parseJsonSafe(raw: string): Record<string, unknown> | null {
  if (!raw) return null;
  try {
    const parsed: unknown = JSON.parse(raw);
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      return parsed as Record<string, unknown>;
    }
    return null;
  } catch {
    return null;
  }
}

export async function extractHttpErrorMessage(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as Record<string, unknown> | null;
    if (body && typeof body === 'object') {
      const detail = body.detail;
      if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
        const msg = (detail as Record<string, unknown>).message;
        if (typeof msg === 'string' && msg.trim()) return msg;
      }
      if (typeof detail === 'string' && detail.trim()) return detail;
      if (typeof body.message === 'string' && body.message.trim()) return body.message;
    }
  } catch {
    // Fallback to status message below
  }
  return `Chat request failed with status ${response.status}.`;
}

export function drainRemainingStream(
  reader: ReadableStreamDefaultReader<Uint8Array>,
  parser: SseFrameParser,
  decoder: TextDecoder,
  isStale: () => boolean,
  onTrailingDone: (frame: SseFrame) => void,
): void {
  void (async () => {
    try {
      while (true) {
        if (isStale()) {
          await reader.cancel().catch(() => {});
          return;
        }
        const { value, done } = await reader.read();
        if (isStale()) {
          await reader.cancel().catch(() => {});
          return;
        }
        if (done) {
          const tail = decoder.decode();
          for (const frame of parser.feed(tail)) {
            if (frame.event === 'done') onTrailingDone(frame);
          }
          for (const frame of parser.flush()) {
            if (frame.event === 'done') onTrailingDone(frame);
          }
          return;
        }
        const chunkText = decoder.decode(value, { stream: true });
        for (const frame of parser.feed(chunkText)) {
          if (frame.event === 'done') onTrailingDone(frame);
        }
      }
    } catch {
      // Trailing bytes after a terminal SSE event must never disrupt completed UI state.
    }
  })();
}
