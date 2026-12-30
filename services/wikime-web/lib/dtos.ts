export interface SharePayloadDTO {
  user_id: string;
  source_url: string;
  raw_text: null;
  content_type: 'url';
  client_timestamp: string;
}

export interface ManualNoteDTO {
  user_id: string;
  source_url: null;
  raw_text: string;
  content_type: 'manual_note';
  client_timestamp: string;
}

export interface ChatQueryDTO {
  user_id: string;
  session_id: string;
  query: string;
  client_timestamp: string;
}

export interface ChatRequestHistoryTurnDTO {
  role: 'user' | 'assistant';
  content: string;
  retrieval_metadata?: Record<string, unknown>;
  citations?: Array<Record<string, unknown>>;
  interaction_kind?: string;
}

export type ChatIntent =
  | 'greeting'
  | 'conversation'
  | 'general_question'
  | 'memory_question'
  | 'save_memory'
  | 'clarification';

export type ChatResponseMode =
  'conversational' | 'general' | 'grounded' | 'ingest' | 'clarification';

export type ModelProfileId = 'everyday' | 'reasoning';

export type EffortLevel = 'low' | 'medium' | 'high';

export interface ChatModelCapabilityDTO {
  id: ModelProfileId;
  label: string;
  enabled: boolean;
  default_effort: EffortLevel;
  supported_efforts: EffortLevel[];
  unavailable_reason?: string | null;
}

export interface ChatCapabilitiesDTO {
  models: ChatModelCapabilityDTO[];
  default_model_profile: ModelProfileId;
  default_effort: EffortLevel;
  upload: {
    max_files: number;
    max_file_bytes: number;
    max_total_bytes: number;
    accepted_extensions: string[];
    accepted_filenames: string[];
  };
}

export interface SaveProposalDTO {
  request_id: string;
  text: string;
}

export type KnowledgeStatus =
  'supported' | 'partial' | 'none' | 'search_degraded' | 'general_fallback' | 'not_applicable';

export interface ChatRequestDTO {
  conversation_id?: string;
  query: string;
  client_request_id?: string;
  temporary?: boolean;
  think_mode?: boolean;
  model_profile?: ModelProfileId;
  effort?: EffortLevel;
  allow_general_knowledge?: boolean;
  history?: ChatRequestHistoryTurnDTO[];
}

export type IngestStatus =
  | 'QUEUED'
  | 'EXTRACTING'
  | 'ANALYZING'
  | 'AWAITING_REVIEW'
  | 'INDEXING'
  | 'INDEXED'
  | 'DISCARDED'
  | 'FAILED';

export type IngestConflictAction = 'KEEP_BOTH' | 'REPLACE_EXISTING' | 'MERGE' | 'DISCARD_NEW';

export type SourceLifecycleState =
  'received' | 'source_searchable' | 'organizing' | 'needs_review' | 'failed';

export interface RejectedFileDTO {
  filename: string;
  code: string;
  message: string;
}

export interface IngestSubmitResponseDTO {
  ingest_id: string;
  job_id: string;
  status: IngestStatus;
  review_revision: number;
  message: string;
  display_stage?: string;
  display_message?: string | null;
  can_review?: boolean;
  can_retry?: boolean;
  conversation_id?: string | null;
  chat_id?: string | null;
  batch_id?: string | null;
  source_state?: SourceLifecycleState | null;
  enrichment_status?: string | null;
  rejected_files?: RejectedFileDTO[];
  source_kind?: string | null;
  source_filename?: string | null;
  source_byte_size?: number | null;
}

export interface IngestBatchSubmitResponseDTO {
  batch_id?: string | null;
  items: IngestSubmitResponseDTO[];
  rejected_files: RejectedFileDTO[];
}

export type UnitDecisionAction = 'confirm' | 'reject' | 'mark_not_personal' | 'edit_correction';

export interface KnowledgeUnitSourceSpanDTO {
  span_id?: string;
  quotation?: string;
  page_number?: number;
  start?: number;
  end?: number;
  [key: string]: unknown;
}

export interface KnowledgeUnitDTO {
  id: string;
  build_id?: string | null;
  item_id?: string | null;
  item_version_id?: string | null;
  source_revision_id?: string | null;
  section_id?: string | null;
  extraction_origin?: string;
  unit_type: string;
  subject?: string;
  subject_scope: string;
  attributed_speaker?: string | null;
  epistemic_status: string;
  stated_source_date?: string | null;
  event_at?: string | null;
  due_at?: string | null;
  valid_from?: string | null;
  valid_to?: string | null;
  date_precision?: string;
  raw_time_expression?: string | null;
  exact_text: string;
  related_entities?: unknown[];
  source_spans?: KnowledgeUnitSourceSpanDTO[];
  confidence?: number | null;
  publication_state: string;
  review_reason?: string | null;
  superseded_by_unit_id?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface UnitListResponseDTO {
  ingest_id: string;
  items: KnowledgeUnitDTO[];
  total: number;
}

export interface UnitDecisionPayloadDTO {
  action: UnitDecisionAction;
  corrected_text?: string;
  review_revision?: number;
}

export interface UnitDecisionResponseDTO {
  unit_id: string;
  ingest_id: string;
  action: UnitDecisionAction;
  publication_state: string;
  subject_scope?: string | null;
  superseded_by_unit_id?: string | null;
  unit?: KnowledgeUnitDTO | null;
}

export interface IngestSourceDTO {
  source_id: string;
  id?: string;
  source_kind: 'pasted_text' | 'file' | string;
  original_filename: string | null;
  declared_mime?: string | null;
  detected_mime?: string | null;
  byte_size: number | null;
  page_count: number | null;
  char_count: number | null;
  extraction_status: string;
  extraction_error_code?: string | null;
  extraction_error_message?: string | null;
  unreadable_pages?: number[];
  download_url?: string | null;
}

export interface IngestWarningDTO {
  warning_id?: string;
  existing_item_id: string;
  existing_title: string;
  existing_summary?: string | null;
  similarity_score: number;
  match_kind: string;
  reason?: string | null;
}

export interface IngestConflictClaimPairDTO {
  existing_claim?: string | null;
  incoming_claim?: string | null;
  relationship?: string | null;
  explanation?: string | null;
  existing_excerpt?: string | null;
  incoming_excerpt?: string | null;
  existing_date?: string | null;
  incoming_date?: string | null;
  existing_filename?: string | null;
  incoming_filename?: string | null;
}

export interface IngestConflictDTO {
  conflict_id: string;
  ingest_id?: string;
  existing_item_id: string;
  existing_version_id?: string | null;
  existing_title?: string | null;
  existing_summary?: string | null;
  existing_excerpt?: string | null;
  incoming_excerpt?: string | null;
  existing_date?: string | null;
  incoming_date?: string | null;
  existing_filename?: string | null;
  incoming_filename?: string | null;
  existing_claims?: string[];
  incoming_claims?: string[];
  claim_pairs?: IngestConflictClaimPairDTO[];
  claim_comparison?: Record<string, unknown> | null;
  conflict_scope?: 'upload_review' | 'publish_recheck' | string;
  target_scope?: 'memory' | 'assertion' | string;
  target_assertion_id?: string | null;
  incoming_assertion_id?: string | null;
  match_kind: 'EXACT_HASH_DUPLICATE' | 'HIGH_SIMILARITY' | 'CONTRADICTION' | string;
  similarity_score: number;
  requires_resolution: boolean;
  resolution_status: 'PENDING' | 'RESOLVED' | 'SUPERSEDED_BY_EDIT' | 'DISCARDED' | string;
  resolution_action?: IngestConflictAction | null;
  reason?: string | null;
  created_at?: string;
  resolved_at?: string | null;
}

export interface IngestFailureDTO {
  stage?: string | null;
  code?: string | null;
  message?: string | null;
  retryable: boolean;
}

export interface EvidenceExcerptDTO {
  span_id: string;
  block_id: string;
  block_type?: string | null;
  start: number;
  end: number;
  quotation: string;
  heading_path: string[];
}

export interface AssertionPreviewDTO {
  assertion_id: string;
  source_revision_id: string;
  text: string;
  kind: string;
  polarity: string;
  verification_status: string;
  is_retrieval_aid?: boolean;
  conditions?: string[];
  quantities_and_units?: string[];
  attribution?: string | null;
  explicit_time?: string | null;
  verification_issues?: unknown[];
  evidence_excerpts: EvidenceExcerptDTO[];
}

export interface IngestAssertionListResponseDTO {
  ingest_id: string;
  source_revision_id?: string | null;
  items: AssertionPreviewDTO[];
  total: number;
  limit: number;
  offset: number;
}

export interface IngestCorrectionPayloadDTO {
  review_revision: number;
  text: string;
  supersedes_assertion_ids?: string[];
}

export interface IngestCorrectionResponseDTO {
  ingest_id: string;
  job_id: string;
  source_revision_id: string;
  status: IngestStatus | string;
  review_revision: number;
  analysis_status: string;
  message?: string;
}

export interface MemoryCorrectionPayloadDTO {
  expected_version_id: string;
  text: string;
  title?: string;
  supersedes_assertion_ids?: string[];
}

export interface MemoryCorrectionResponseDTO {
  ingest_id: string;
  job_id: string;
  item_id: string;
  expected_version_id: string;
  source_revision_id: string;
  status: IngestStatus | string;
  review_revision: number;
  analysis_status: string;
  message?: string;
}

export interface ExtractionWarningDTO {
  type: string;
  assertion_id?: string;
  verification_status?: string;
  text?: string;
  issues?: unknown[];
  message?: string;
}

export interface IngestDraftDTO {
  ingest_id: string;
  item_id?: string | null;
  item_version_id?: string | null;
  status: IngestStatus;
  review_revision: number;
  title: string | null;
  summary: string | null;
  topics: string[];
  entities: string[];
  claims: string[];
  sources: IngestSourceDTO[];
  extracted_text_preview: string | null;
  warnings: IngestWarningDTO[];
  conflicts: IngestConflictDTO[];
  failure: IngestFailureDTO | null;
  created_at: string;
  updated_at: string;
  source_revision_id?: string | null;
  analyzed_source_revision_id?: string | null;
  analysis_revision?: number | null;
  analysis_status?: 'NOT_ANALYZED' | 'PENDING' | 'CURRENT' | 'STALE' | 'FAILED' | string;
  assertion_previews?: AssertionPreviewDTO[];
  total_assertions_count?: number;
  extraction_warnings?: ExtractionWarningDTO[];
  expires_at?: string | null;
  display_stage?: string;
  display_message?: string | null;
  can_review?: boolean;
  can_retry?: boolean;
  conversation_id?: string | null;
  chat_id?: string | null;
  batch_id?: string | null;
  source_state?: SourceLifecycleState | null;
  enrichment_status?: string | null;
  rejected_files?: RejectedFileDTO[];
  suggested_tags?: string[];
  tags?: string[];
  units?: KnowledgeUnitDTO[];
}

export interface IngestListResponseDTO {
  items: IngestDraftDTO[];
}

export interface PatchIngestPayloadDTO {
  review_revision: number;
  title?: string;
  summary?: string;
  tags?: string[];
}

export interface ConfirmIngestResolutionDTO {
  conflict_id: string;
  action: IngestConflictAction;
}

export interface ConfirmIngestPayloadDTO {
  review_revision: number;
  title?: string;
  summary?: string;
  resolutions?: ConfirmIngestResolutionDTO[];
}

export interface DiscardIngestPayloadDTO {
  review_revision?: number;
}

export interface DiscardIngestResponseDTO {
  ingest_id: string;
  status: 'DISCARDED' | string;
}

export interface MemorySummaryDTO {
  item_id: string;
  title: string;
  summary: string | null;
  source_kind: string;
  lifecycle_status: string;
  topics: string[];
  entities: string[];
  version_number: number;
  chunks_count?: number;
  source_count?: number;
  canonical_url?: string | null;
  created_at: string;
  updated_at: string;
  indexed_at?: string | null;
  source_state?: SourceLifecycleState | null;
  enrichment_status?: string | null;
  extraction_status?: string | null;
  partial?: boolean;
  tags?: string[];
}

export interface MemoryListResponseDTO {
  items: MemorySummaryDTO[];
  total: number;
}

export interface MemoryDetailDTO extends MemorySummaryDTO {
  current_version_id?: string | null;
  claims: string[];
  extracted_text: string | null;
  sources: IngestSourceDTO[];
  chunks_count: number;
}

export interface DeleteMemoryResponseDTO {
  item_id: string;
  status: 'DELETED' | string;
}

export interface SearchResultDTO {
  id: string;
  category: 'memories' | 'chats' | string;
  title: string;
  snippet: string;
  score?: number | null;
  item_id?: string | null;
  conversation_id?: string | null;
  updated_at?: string | null;
}

export interface SearchResponseDTO {
  results: SearchResultDTO[];
  total: number;
}

export interface EvidenceSourceSpanDTO {
  span_id?: string;
  block_id?: string;
  char_start?: number;
  char_end?: number;
  start?: number;
  end?: number;
  quotation?: string;
}

export interface EvidenceAssertionSummaryDTO {
  assertion_id: string;
  text: string;
  kind?: string | null;
  polarity?: string | null;
  verification_status?: string | null;
  source_revision_id?: string | null;
}

export interface EvidenceInspectionDTO {
  item_id?: string;
  evidence_id?: string;
  chunk_id?: string | null;
  version_id?: string | null;
  source_revision_id?: string | null;
  title?: string | null;
  filename?: string | null;
  excerpt: string | null;
  contextual_prefix?: string | null;
  revision_number?: number | null;
  version_number?: number | null;
  source_created_at?: string | null;
  section_heading_path?: string[] | null;
  source_spans?: EvidenceSourceSpanDTO[] | null;
  assertions?: EvidenceAssertionSummaryDTO[] | null;
  is_historical?: boolean;
  available: boolean;
  reason?: string | null;
}

export interface CitationItemDTO {
  item_id: string;
  version_id?: string | null;
  item_version_id?: string | null;
  section_id?: string | null;
  chunk_id?: string | null;
  evidence_id?: string | null;
  label?: string | null;
  source_revision_id?: string | null;
  build_id?: string | null;
  chunk_index?: number | null;
  title: string;
  section_heading?: string | null;
  section_heading_path?: string[] | null;
  filename?: string | null;
  page_number?: number | null;
  snippet: string;
  rerank_score?: number | null;
  similarity?: number;
  url?: string | null;
  source_url?: string | null;
  source_download_url?: string | null;
  source_spans?: EvidenceSourceSpanDTO[] | null;
  claim_ids?: string[] | null;
  snapshot_checked_at?: string | null;
  source_unavailable?: boolean;
  reason?: string | null;
  available?: boolean;
}

export interface ActionConfirmEventDTO {
  action_id: string;
  tool_name: string;
  message: string;
  target_item_id?: string;
}

export interface ActionConfirmationPayloadDTO {
  action_id: string;
  confirmed: boolean;
  notes?: string;
}

export type ConflictResolutionAction =
  IngestConflictAction | 'OVERWRITE_OLD' | 'STORE_DUPLICATE' | 'SYNTHESIZE_MERGE';

export type ConflictType = 'EXACT_OVERLAP' | 'HIGH_PARTIAL_OVERLAP' | 'FACTUAL_CONTRADICTION';

export interface ConflictRecordDTO extends IngestConflictDTO {
  existing_record?: {
    item_id: string;
    title: string;
    summary: string;
    content: string;
    source_url?: string;
    indexed_at: string;
  };
  incoming_record?: {
    item_id: string;
    title: string;
    summary: string;
    content: string;
    source_url?: string;
    submitted_at: string;
  };
}

export interface ConflictListResponseDTO {
  conflicts: ConflictRecordDTO[];
}

export interface ConflictResolveRequestDTO {
  action: IngestConflictAction;
  review_revision?: number;
  target_scope?: 'memory' | 'assertion';
  target_assertion_id?: string;
  incoming_assertion_id?: string;
  relationship_id?: string;
  expected_version_id?: string;
}

export interface ConflictResolveResponseDTO {
  conflict_id: string;
  status: string;
  ingest_id: string;
  draft?: IngestDraftDTO | null;
}

export interface ConflictItemDTO {
  conflict_id: string;
  conflict_type: ConflictType;
  similarity_score: number;
  reason: string;
  detected_at: string;
  existing_record: {
    item_id: string;
    title: string;
    summary: string;
    content: string;
    source_url?: string;
    indexed_at: string;
  };
  incoming_record: {
    item_id: string;
    title: string;
    summary: string;
    content: string;
    source_url?: string;
    submitted_at: string;
  };
}

export interface ConflictResolutionPayloadDTO {
  action: ConflictResolutionAction;
  review_revision?: number;
}

export interface DeadReportDTO {
  id: string;
  user_id: string;
  source_url: string;
  error_code: string;
  error_message: string;
  retry_count: number;
  failed_at: string;
  status: 'SCRAPE_FAILED' | string;
}

export interface ResolveDeadReportPayloadDTO {
  raw_text: string;
  title?: string;
}

export interface ClarificationPromptDTO {
  request_id: string;
  question: string;
  options?: string[];
}

export type ChatDeliveryState =
  'submitting' | 'accepted' | 'streaming' | 'completed' | 'failed' | 'cancelled';

export interface ChatMessageDTO {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  status?: string;
  timestamp: string;
  created_at?: string;
  citations?: CitationItemDTO[];
  clarification?: ClarificationPromptDTO;
  retrieval_metadata?: Record<string, unknown> | null;
  client_request_id?: string;
  delivery_state?: ChatDeliveryState;
  error_message?: string | null;
  retryable?: boolean;
  outside_notes?: boolean;
  knowledge_status?: KnowledgeStatus | string;
}

export interface ConversationDTO {
  id: string;
  chat_id?: string;
  title: string;
  last_message_at?: string | null;
  created_at?: string;
  updated_at?: string;
  timestamp: string;
  preview?: string;
  message_count?: number;
}

export type ConversationItemDTO = ConversationDTO;

export interface ConversationDetailDTO extends ConversationDTO {
  messages: ChatMessageDTO[];
  ingests?: IngestDraftDTO[];
}

export interface AuthUserDTO {
  id: string;
  email: string;
  display_name: string;
  share_testing_data?: boolean;
  privacy_notice_acknowledged?: boolean;
  privacy_notice_acknowledged_at?: string | null;
  preferred_model_profile?: ModelProfileId;
  preferred_effort_everyday?: EffortLevel;
  preferred_effort_reasoning?: EffortLevel;
}

export interface UpdateUserPreferencesRequestDTO {
  display_name?: string;
  share_testing_data?: boolean;
  acknowledge_privacy_notice?: boolean;
  preferred_model_profile?: ModelProfileId;
  preferred_effort_everyday?: EffortLevel;
  preferred_effort_reasoning?: EffortLevel;
}

export interface DailyTokenUsageItemDTO {
  date: string;
  count: number;
  prompt_tokens: number;
  completion_tokens: number;
  request_count: number;
}

export interface TokenLimitWindowDTO {
  limit: number;
  used: number;
  remaining: number;
  window_seconds: number;
  reset_at: string;
  percent_remaining: number;
}

export interface TokenUsageResponseDTO {
  period_days: number;
  start_date: string;
  end_date: string;
  total_tokens: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_requests: number;
  active_days: number;
  today_tokens: number;
  last_30_days_tokens: number;
  days: DailyTokenUsageItemDTO[];
  five_hour_limit?: TokenLimitWindowDTO;
  weekly_limit?: TokenLimitWindowDTO;
}

export interface AuthWorkspaceDTO {
  id: string;
  org_id: string;
  name: string;
  role: string;
}

export interface AuthSessionResponseDTO {
  access_token: string;
  token_type: string;
  expires_in: number;
  user: AuthUserDTO;
  workspace: AuthWorkspaceDTO;
}

export interface AuthMeResponseDTO {
  user: AuthUserDTO;
  workspace: AuthWorkspaceDTO;
}

export interface LoginRequestDTO {
  email: string;
  password: string;
}

export type OAuthProviderType = 'google' | 'github';

export interface SignupStartRequestDTO {
  display_name: string;
  email: string;
  password: string;
}

export interface SignupChallengeResponseDTO {
  status: 'verification_required';
  email: string;
  expires_in: number;
  resend_cooldown_seconds: number;
}

export interface SignupResendRequestDTO {
  email: string;
}

export interface SignupVerifyRequestDTO {
  email: string;
  code: string;
}

export interface OAuthExchangeRequestDTO {
  code: string;
}

export interface OAuthLinkStartResponseDTO {
  authorization_url: string;
}

export interface ConnectedIdentityDTO {
  provider: OAuthProviderType;
  provider_email: string | null;
  connected_at: string;
  can_unlink: boolean;
}

export interface AuthIdentitiesResponseDTO {
  email: string;
  has_password: boolean;
  enabled_providers: OAuthProviderType[];
  identities: ConnectedIdentityDTO[];
}

export interface AuthCapabilityStatusDTO {
  enabled: boolean;
}

export interface AuthCapabilitiesDTO {
  email_signup: AuthCapabilityStatusDTO;
  oauth: {
    google: AuthCapabilityStatusDTO;
    github: AuthCapabilityStatusDTO;
  };
}

export interface AudioTranscriptionResponseDTO {
  text: string;
  language?: string | null;
  model?: string;
  duration_seconds?: number | null;
}
