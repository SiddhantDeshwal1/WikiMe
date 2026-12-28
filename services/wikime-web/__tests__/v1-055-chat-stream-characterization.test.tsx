import { describe, expect, it } from 'vitest';
import {
  EMPTY_STREAM_ERROR_MESSAGE,
  NO_ANSWER_FALLBACK_MESSAGE,
  SseFrameParser,
  useChatStream,
} from '@/hooks/useChatStream';

describe('V1_055 useChatStream exports & SSE parser characterization', () => {
  it('preserves all public exports from @/hooks/useChatStream', () => {
    expect(typeof useChatStream).toBe('function');
    expect(typeof SseFrameParser).toBe('function');
    expect(NO_ANSWER_FALLBACK_MESSAGE).toBe('Nothing found in your saved knowledge.');
    expect(EMPTY_STREAM_ERROR_MESSAGE).toContain('unexpectedly');
  });

  it('parses split chunks, CRLF line endings, comments, and multi-line data frames', () => {
    const parser = new SseFrameParser();
    const part1 = parser.feed(': keep-alive\r\nevent: sta');
    expect(part1).toEqual([]);
    const part2 = parser.feed('tus\r\ndata: {"stage":"retrieving"}\r\n\r\nevent: token\r\n');
    expect(part2).toEqual([{ event: 'status', data: '{"stage":"retrieving"}' }]);
    const part3 = parser.feed('data: line1\ndata: line2\n\n');
    expect(part3).toEqual([{ event: 'token', data: 'line1\nline2' }]);
    const tail = parser.feed('event: done\ndata: {"finish_reason":"stop"}');
    expect(tail).toEqual([]);
    expect(parser.flush()).toEqual([{ event: 'done', data: '{"finish_reason":"stop"}' }]);
  });
});
