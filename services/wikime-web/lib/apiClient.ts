// Backward-compatible barrel facade for domain API modules under @/lib/api/*.
// Keep callers importing from '@/lib/apiClient' so existing test mocks stay aligned.
export {
  AUTH_EXPIRED_MESSAGE,
  ApiError,
  type ApiFetchInit,
  type MutationRequestOptions,
  apiFetch,
  clearWorkspaceAndSessionCaches,
  generateIdempotencyKey,
  getRegisteredQueryClient,
  refreshAccessToken,
  refreshSession,
  registerQueryClient,
} from '@/lib/api/http';
export {
  DEFAULT_AUTH_CAPABILITIES,
  exchangeOAuthCode,
  fetchAuthCapabilities,
  fetchAuthMe,
  fetchConnectedIdentities,
  loginWithPassword,
  logoutSession,
  resendSignupOtp,
  startEmailSignup,
  startOAuthProviderLink,
  unlinkOAuthProvider,
  updateUserPreferences,
  verifySignupOtp,
} from '@/lib/api/auth';
export {
  DEFAULT_CHAT_CAPABILITIES,
  deleteConversation,
  getChatCapabilities,
  getConversation,
  listConversations,
} from '@/lib/api/chat';
export { fetchTokenUsage } from '@/lib/api/usage';
export {
  confirmIngest,
  decideIngestUnit,
  discardIngest,
  getIngest,
  listIngestAssertions,
  listIngestUnits,
  listIngests,
  patchIngest,
  retryIngest,
  submitIngest,
  submitIngestCorrection,
} from '@/lib/api/ingest';
export {
  deleteMemory,
  getMemory,
  getMemoryEvidence,
  listMemories,
  searchKnowledge,
  submitMemoryCorrection,
} from '@/lib/api/memories';
export {
  listConflicts,
  listDeadReports,
  resolveConflict,
  resolveDeadReport,
} from '@/lib/api/conflicts';
export { transcribeAudio } from '@/lib/api/audio';
