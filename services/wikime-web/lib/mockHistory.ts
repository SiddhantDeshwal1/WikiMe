import type { ChatMessageDTO } from '@/lib/dtos';

export interface HistoryItem {
  id: string;
  title: string;
  timestamp: string;
  preview: string;
}

export const MOCK_HISTORY_CONVERSATIONS: HistoryItem[] = [
  {
    id: 'conv-arch-patterns',
    title: 'Architecture Patterns Deep Dive',
    timestamp: '2 hours ago',
    preview: 'CQRS and Event Sourcing with Saga pattern in distributed services.',
  },
  {
    id: 'conv-pg-qdrant',
    title: 'PostgreSQL vs Qdrant Vector Setup',
    timestamp: 'Yesterday',
    preview: 'Benchmarking pgvector HNSW indexing against native Qdrant collections.',
  },
  {
    id: 'conv-fastapi-sse',
    title: 'FastAPI Ingress Routing & SSE',
    timestamp: '3 days ago',
    preview: 'Reverse proxy streaming configuration with proxy_buffering disabled.',
  },
  {
    id: 'conv-nextjs-docker',
    title: 'Next.js 15 Standalone Docker Deployment',
    timestamp: '5 days ago',
    preview: 'Multi-stage Dockerfile bundling standalone server.js and assets.',
  },
  {
    id: 'conv-latex-engine',
    title: 'LaTeX Formula Rendering Engine',
    timestamp: 'Last week',
    preview: 'KaTeX and remark-math pipeline for CommonMark typography and matrices.',
  },
];

export function buildHistorySessionMessages(item: HistoryItem): ChatMessageDTO[] {
  return [
    {
      id: `msg-${item.id}-usr`,
      role: 'user',
      content: `Open historical session: ${item.title}`,
      timestamp: new Date().toISOString(),
    },
    {
      id: `msg-${item.id}-ast`,
      role: 'assistant',
      content: `Loaded session **${item.title}** (${item.timestamp}).\n\n${item.preview}`,
      timestamp: new Date().toISOString(),
    },
  ];
}
