import { CitationItemDTO } from './dtos';

export type { CitationItemDTO };

/**
 * Simulates realistic Server-Sent Events (SSE) token chunk streaming.
 * Splits a structured markdown response containing headings, bold text,
 * code blocks, and LaTeX math into incremental tokens with 30-50ms random delays.
 * Emits citation items upon completion before invoking onDone().
 */
export async function mockAiStream(
  query: string,
  onToken: (token: string) => void,
  onCitation: (citation: CitationItemDTO) => void,
  onDone: () => void,
): Promise<void> {
  const trimmedQuery = query.trim() || 'second-brain synthesis';

  const mockResponseTemplate = `### Synthesis & Retrieval

Based on your ingested second-brain notes and technical documentation for **${trimmedQuery}**:

WikiMe processes captured entities through dual-tier semantic indexing. The retrieval efficiency model is characterized by:

$$E = mc^2$$

Where $E$ represents retrieved semantic energy, $m$ the ingested entity mass, and $c$ the speed of conversational recall.

#### Ingestion Architecture

Here is how the asynchronous token streaming pipeline is implemented:

\`\`\`python
import asyncio
from typing import AsyncGenerator

async def stream_synthesis(query: str) -> AsyncGenerator[str, None]:
    """Streams token increments with sub-50ms latency."""
    tokens = ["Retrieving", " semantic", " vectors...", " Complete."]
    for token in tokens:
        await asyncio.sleep(0.04)
        yield token
\`\`\`

#### Key Takeaways:
- **Zero-Latency Ingestion**: Fire-and-forget indexing with sub-200ms user feedback.
- **Mathematical Rigor**: Native LaTeX support for equations such as $\\lambda = \\frac{h}{p}$.
- **Provenance Citations**: Every generated statement is anchored to verified source documents.`;

  // Split response into realistic token chunks (words, punctuation, whitespace preserved)
  const tokens = mockResponseTemplate.match(/(\s+|\S+)/g) || [mockResponseTemplate];

  for (const token of tokens) {
    const delay = Math.floor(Math.random() * 21) + 30; // 30ms - 50ms random delay
    await new Promise((resolve) => setTimeout(resolve, delay));
    onToken(token);
  }

  // Small pause before emitting citation provenance metadata
  await new Promise((resolve) => setTimeout(resolve, 80));

  const sampleCitations: CitationItemDTO[] = [
    {
      item_id: 'cit_wiki_001',
      title: 'WikiMe Core Architecture & Memory Pipeline',
      url: 'https://docs.wikime.internal/architecture/memory-pipeline',
      similarity: 0.94,
      snippet:
        'WikiMe operates on dual-tier memory indexing, using dense vector embeddings alongside BM25 sparse indexes to power instantaneous semantic recall.',
    },
    {
      item_id: 'cit_wiki_002',
      title: 'FastAPI Gateway & SSE Streaming Protocol',
      url: 'https://github.com/wikime/wikime-core/blob/main/gateway/chat.py',
      similarity: 0.88,
      snippet:
        'The central API gateway streams token increments chunked via text/event-stream with sub-50ms inter-token intervals.',
    },
  ];

  for (const citation of sampleCitations) {
    onCitation(citation);
    await new Promise((resolve) => setTimeout(resolve, 50));
  }

  // Finalize stream
  onDone();
}
