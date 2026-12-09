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
  const trimmedQuery = query.trim() || 'saved memory synthesis';

  const mockResponseTemplate = `### Retrieval & Synthesis

Results compiled from your indexed notes, transcripts, and captured links for **${trimmedQuery}**:

WikiMe scores candidate memory chunks with a hybrid ranker combining dense cosine similarity and sparse lexical matching:

$$\\text{sim}(q, d) = \\frac{q \\cdot d}{\\|q\\|\\,\\|d\\|}$$

Here $q$ is the query embedding vector and $d$ is each archived chunk vector, blended with lexical BM25 scores via $s(q, d) = \\alpha \\cdot \\text{sim}(q, d) + (1 - \\alpha) \\cdot \\text{BM25}(q, d)$.

#### Streaming Recall Pipeline

Candidate chunks are reranked and streamed incrementally from the retrieval gateway:

\`\`\`python
import asyncio
from typing import AsyncGenerator, Sequence


async def stream_recall(query: str, chunks: Sequence[str]) -> AsyncGenerator[str, None]:
    """Yield grounded synthesis tokens from top-ranked memory chunks."""
    for chunk in chunks:
        await asyncio.sleep(0.03)
        yield chunk
\`\`\`

#### Grounded Summary
- **Hybrid Indexing**: Dense embeddings capture semantic intent while BM25 preserves exact technical terms and identifiers.
- **Threshold Filtering**: Candidates below the minimum cosine cut-off are excluded before synthesis to reduce unsupported claims.
- **Source Provenance**: Every response attaches the matched memory excerpts, URLs, and similarity scores below.`;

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
      item_id: 'mem_0421',
      title: 'Hybrid Retrieval & Dual-Tier Memory Indexing',
      url: 'https://docs.wikime.internal/architecture/hybrid-retrieval',
      similarity: 0.94,
      snippet:
        'Memory chunks are indexed across both dense vector embeddings and a BM25 inverted index, enabling hybrid rank fusion with verifiable chunk offsets.',
    },
    {
      item_id: 'mem_0389',
      title: 'SSE Recall Gateway & Citation Provenance',
      url: 'https://github.com/wikime/wikime-core/blob/main/gateway/recall.py',
      similarity: 0.88,
      snippet:
        'The recall gateway emits incremental text/event-stream tokens followed by structured source citations containing document IDs, excerpts, and cosine match scores.',
    },
  ];

  for (const citation of sampleCitations) {
    onCitation(citation);
    await new Promise((resolve) => setTimeout(resolve, 50));
  }

  // Finalize stream
  onDone();
}
