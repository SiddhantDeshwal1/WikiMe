import { CitationItemDTO, ConflictItemDTO, ConversationItemDTO, DeadReportDTO } from './dtos';

export const API_ENDPOINTS = {
  CHAT: '/api/v1/chat',
  INGEST: '/api/v1/ingest',
  CONFLICTS: '/api/v1/conflicts',
  DEAD_REPORTS: '/api/v1/dead-reports',
  AUTH_LOGIN: '/api/v1/auth/login',
  AUTH_REFRESH: '/api/v1/auth/refresh',
  AUTH_LOGOUT: '/api/v1/auth/logout',
  AUTH_ME: '/api/v1/auth/me',
  AUTH_SIGNUP_START: '/api/v1/auth/signup/start',
  AUTH_SIGNUP_RESEND: '/api/v1/auth/signup/resend',
  AUTH_SIGNUP_VERIFY: '/api/v1/auth/signup/verify',
  AUTH_OAUTH_GOOGLE_START: '/api/v1/auth/oauth/google/start',
  AUTH_OAUTH_GITHUB_START: '/api/v1/auth/oauth/github/start',
  AUTH_OAUTH_EXCHANGE: '/api/v1/auth/oauth/exchange',
  AUTH_IDENTITIES: '/api/v1/auth/identities',
  AUTH_CAPABILITIES: '/api/v1/auth/capabilities',
} as const;

export function getOAuthStartUrl(provider: 'google' | 'github'): string {
  return `/api/v1/auth/oauth/${provider}/start`;
}

export function getOAuthLinkStartUrl(provider: 'google' | 'github'): string {
  return `/api/v1/auth/oauth/${provider}/link/start`;
}

export function getIdentityUnlinkUrl(provider: 'google' | 'github'): string {
  return `/api/v1/auth/identities/${provider}`;
}

export const PALETTE = {
  BG_MAIN: '#141415',
  BG_RAIL: '#0F0F10',
  BG_CARD: '#19191B',
  BG_RAISED: '#232325',
  BG_HOVER: '#2B2B2E',
  BG_COMPOSER: '#19191B',
  BORDER_COMPOSER: 'rgba(237, 237, 237, 0.08)',
  TEXT_PRIMARY: '#EDEDED',
  TEXT_SECONDARY: '#A1A1A6',
  TEXT_MUTED: '#85858B',
  BTN_PRIMARY_BG: '#EDEDED',
  BTN_PRIMARY_INK: '#141415',
  ACCENT: '#4B83F2',
  ACCENT_HOVER: '#3B73E2',
  ACCENT_RING: '#7CA6F8',
  ACCENT_BLUE: '#4B83F2',
  SEMANTIC_POSITIVE: '#4CC38A',
  SEMANTIC_NEGATIVE: '#E5484D',
  VOICE_GREEN: '#4CC38A',
  AVATAR_BG: '#232325',
} as const;

export const BG_MAIN = PALETTE.BG_MAIN;
export const BG_COMPOSER = PALETTE.BG_COMPOSER;
export const BORDER_COMPOSER = PALETTE.BORDER_COMPOSER;
export const TEXT_PRIMARY = PALETTE.TEXT_PRIMARY;
export const TEXT_SECONDARY = PALETTE.TEXT_SECONDARY;
export const ACCENT_BLUE = PALETTE.ACCENT_BLUE;
export const VOICE_GREEN = PALETTE.VOICE_GREEN;
export const AVATAR_BG = PALETTE.AVATAR_BG;

export const MOCK_CONVERSATIONS: ConversationItemDTO[] = [
  {
    id: 'conv_1',
    title: 'Modern Microservices Architecture Patterns',
    timestamp: '2026-11-22T14:20:00Z',
    preview:
      'Comparing CQRS and Event Sourcing with Saga orchestration in distributed Go services.',
    message_count: 6,
  },
  {
    id: 'conv_2',
    title: 'Vector Search Optimization & HNSW Indexes',
    timestamp: '2026-11-21T18:45:00Z',
    preview: 'Tuning M and efConstruction parameters for high recall in pgvector databases.',
    message_count: 8,
  },
  {
    id: 'conv_3',
    title: 'Next.js 15 Server Components & Streaming',
    timestamp: '2026-11-20T09:15:00Z',
    preview: 'Exploring Suspense boundaries, streaming SSR, and cache invalidation strategies.',
    message_count: 4,
  },
  {
    id: 'conv_4',
    title: 'Distributed Tracing with OpenTelemetry',
    timestamp: '2026-11-19T16:30:00Z',
    preview: 'Configuring OTLP exporters with trace context propagation over high-throughput gRPC.',
    message_count: 5,
  },
  {
    id: 'conv_5',
    title: 'Agentic AI Orchestration & Tool Calling',
    timestamp: '2026-11-18T11:00:00Z',
    preview:
      'Evaluation of deterministic state machines and rollback mechanisms in multi-agent swarms.',
    message_count: 12,
  },
];

export const MOCK_DEAD_REPORTS: DeadReportDTO[] = [
  {
    id: 'dead_001',
    user_id: 'usr_man37',
    source_url: 'https://engineering.stripe.com/blog/distributed-rate-limiting',
    error_code: 'HTTP_403_CLOUDFLARE',
    error_message: 'Cloudflare Turnstile challenge blocked headless scraper',
    retry_count: 3,
    failed_at: '2026-11-22T16:10:00Z',
    status: 'SCRAPE_FAILED',
  },
  {
    id: 'dead_002',
    user_id: 'usr_man37',
    source_url: 'https://arxiv.org/pdf/2403.05530.pdf',
    error_code: 'TIMEOUT_DOWNLOAD',
    error_message: 'PDF download timed out after 30000ms exceeding socket threshold',
    retry_count: 2,
    failed_at: '2026-11-22T15:45:00Z',
    status: 'SCRAPE_FAILED',
  },
  {
    id: 'dead_003',
    user_id: 'usr_man37',
    source_url: 'https://internal-docs.notion.site/backend-spec-draft-98234',
    error_code: 'AUTH_REQUIRED',
    error_message: 'Page requires Notion workspace membership or bearer token',
    retry_count: 1,
    failed_at: '2026-11-22T12:05:00Z',
    status: 'SCRAPE_FAILED',
  },
];

export const MOCK_CONFLICTS: ConflictItemDTO[] = [
  {
    conflict_id: 'conf_001',
    conflict_type: 'EXACT_OVERLAP',
    similarity_score: 0.98,
    reason:
      'Incoming bookmark duplicates existing reference architecture document with identical canonical URL and 98% text similarity.',
    detected_at: '2026-11-22T16:30:00Z',
    existing_record: {
      item_id: 'item_exist_101',
      title: 'PostgreSQL Connection Pooling with PgBouncer',
      summary: 'Guide on tuning pool_mode (transaction vs session) and max_client_conn limits.',
      content:
        'PgBouncer operates primarily in transaction pooling mode for microservices to minimize idle socket overhead...',
      source_url: 'https://pgbouncer.github.io/features.html',
      indexed_at: '2026-10-15T08:00:00Z',
    },
    incoming_record: {
      item_id: 'item_inc_201',
      title: 'PgBouncer Configuration for High-Concurrency Postgres',
      summary: 'Overview of connection pooling strategies with PgBouncer transaction pooling.',
      content:
        'Using transaction mode in PgBouncer allows thousands of virtual client connections while capping backend connections to pool size...',
      source_url: 'https://pgbouncer.github.io/features.html',
      submitted_at: '2026-11-22T16:29:45Z',
    },
  },
  {
    conflict_id: 'conf_002',
    conflict_type: 'FACTUAL_CONTRADICTION',
    similarity_score: 0.84,
    reason:
      'Incoming note contradicts existing knowledge record regarding Kafka consumer group rebalance protocol default in modern Kafka.',
    detected_at: '2026-11-22T14:15:00Z',
    existing_record: {
      item_id: 'item_exist_102',
      title: 'Apache Kafka Consumer Rebalance Protocol',
      summary:
        'Eager rebalancing stops the world across all group members during partition reassignment.',
      content:
        'Kafka consumer groups default to the eager rebalance protocol where all consumers revoke partitions before rejoin.',
      source_url: 'https://kafka.apache.org/documentation/#consumerconfigs',
      indexed_at: '2026-08-10T12:00:00Z',
    },
    incoming_record: {
      item_id: 'item_inc_202',
      title: 'KIP-848: Next Generation Consumer Rebalance Protocol',
      summary: 'Cooperative rebalance and server-side partition assignment in modern Kafka.',
      content:
        'In modern Apache Kafka deployments, cooperative sticky assignor and server-side group coordinator assignment eliminate stop-the-world rebalances.',
      source_url: 'https://cwiki.apache.org/confluence/display/KAFKA/KIP-848',
      submitted_at: '2026-11-22T14:14:30Z',
    },
  },
];
