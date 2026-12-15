export const API_ENDPOINTS = {
  CHAT: '/api/v1/chat',
  AUDIO_TRANSCRIBE: '/api/v1/audio/transcribe',
  CONVERSATIONS: '/api/v1/conversations',
  CONVERSATION_DETAIL: (conversationId: string) =>
    `/api/v1/conversations/${encodeURIComponent(conversationId)}`,
  INGEST: '/api/v1/ingest',
  INGEST_DETAIL: (ingestId: string) => `/api/v1/ingest/${encodeURIComponent(ingestId)}`,
  INGEST_ASSERTIONS: (ingestId: string) =>
    `/api/v1/ingest/${encodeURIComponent(ingestId)}/assertions`,
  INGEST_CORRECTIONS: (ingestId: string) =>
    `/api/v1/ingest/${encodeURIComponent(ingestId)}/corrections`,
  INGEST_CONFIRM: (ingestId: string) => `/api/v1/ingest/${encodeURIComponent(ingestId)}/confirm`,
  INGEST_DISCARD: (ingestId: string) => `/api/v1/ingest/${encodeURIComponent(ingestId)}/discard`,
  INGEST_RETRY: (ingestId: string) => `/api/v1/ingest/${encodeURIComponent(ingestId)}/retry`,
  MEMORIES: '/api/v1/memories',
  MEMORY_DETAIL: (itemId: string) => `/api/v1/memories/${encodeURIComponent(itemId)}`,
  MEMORY_CORRECTIONS: (itemId: string) =>
    `/api/v1/memories/${encodeURIComponent(itemId)}/corrections`,
  MEMORY_SOURCE: (itemId: string, sourceId: string) =>
    `/api/v1/memories/${encodeURIComponent(itemId)}/sources/${encodeURIComponent(sourceId)}`,
  MEMORY_EVIDENCE: (
    itemId: string,
    evidenceId: string,
    opts?: { versionId?: string | null; sourceRevisionId?: string | null },
  ) => {
    const base = `/api/v1/memories/${encodeURIComponent(itemId)}/evidence/${encodeURIComponent(evidenceId)}`;
    const qs = new URLSearchParams();
    if (opts?.versionId) qs.set('version_id', opts.versionId);
    if (opts?.sourceRevisionId) qs.set('source_revision_id', opts.sourceRevisionId);
    const query = qs.toString();
    return query ? `${base}?${query}` : base;
  },
  SEARCH: '/api/v1/search',
  CONFLICTS: '/api/v1/conflicts',
  CONFLICT_RESOLVE: (conflictId: string) =>
    `/api/v1/conflicts/${encodeURIComponent(conflictId)}/resolve`,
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
  AUTH_PREFERENCES: '/api/v1/auth/preferences',
  CHAT_CAPABILITIES: '/api/v1/chat/capabilities',
  USAGE_TOKENS: '/api/v1/usage/tokens',
} as const;

const ACCEPTED_INGEST_EXTENSIONS = [
  '.pdf',
  '.docx',
  '.txt',
  '.md',
  '.markdown',
  '.py',
  '.js',
  '.jsx',
  '.ts',
  '.tsx',
  '.mjs',
  '.cjs',
  '.java',
  '.c',
  '.h',
  '.cpp',
  '.hpp',
  '.cs',
  '.go',
  '.rs',
  '.rb',
  '.php',
  '.swift',
  '.kt',
  '.kts',
  '.scala',
  '.sh',
  '.bash',
  '.zsh',
  '.sql',
  '.html',
  '.htm',
  '.css',
  '.scss',
  '.json',
  '.jsonl',
  '.yaml',
  '.yml',
  '.toml',
  '.ini',
  '.cfg',
  '.xml',
  '.csv',
  '.tsv',
  '.log',
  '.rst',
  '.mdx',
] as const;

const ACCEPTED_INGEST_FILENAMES = ['Dockerfile', 'Makefile'] as const;

export const INGEST_LIMITS = {
  MAX_FILES: 5,
  MAX_FILE_BYTES: 10 * 1024 * 1024,
  MAX_TOTAL_BYTES: 25 * 1024 * 1024,
  ACCEPTED_EXTENSIONS: ACCEPTED_INGEST_EXTENSIONS,
  ACCEPTED_FILENAMES: ACCEPTED_INGEST_FILENAMES,
  ACCEPT_ATTR: [...ACCEPTED_INGEST_EXTENSIONS, ...ACCEPTED_INGEST_FILENAMES].join(','),
  POLL_INTERVAL_MS: 2000,
  MAX_BACKOFF_MS: 30000,
} as const;

export const MODEL_PROFILES = {
  everyday: {
    id: 'everyday',
    label: 'Everyday — Nemotron Lightning',
    defaultEffort: 'low',
  },
  reasoning: {
    id: 'reasoning',
    label: 'Deep reasoning — Nemotron Super',
    defaultEffort: 'high',
  },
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
