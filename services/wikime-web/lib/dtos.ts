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

export interface CitationItemDTO {
  item_id: string;
  title: string;
  url: string | null;
  similarity: number;
  snippet: string;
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
  'OVERWRITE_OLD' | 'STORE_DUPLICATE' | 'SYNTHESIZE_MERGE' | 'DISCARD_NEW';

export type ConflictType = 'EXACT_OVERLAP' | 'HIGH_PARTIAL_OVERLAP' | 'FACTUAL_CONTRADICTION';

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
}

export interface DeadReportDTO {
  id: string;
  user_id: string;
  source_url: string;
  error_code: string;
  error_message: string;
  retry_count: number;
  failed_at: string;
  status: 'SCRAPE_FAILED';
}

export interface ResolveDeadReportPayloadDTO {
  raw_text: string;
  title?: string;
}

export interface ChatMessageDTO {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  timestamp: string;
  citations?: CitationItemDTO[];
}

export interface ConversationItemDTO {
  id: string;
  title: string;
  timestamp: string;
  preview?: string;
  message_count?: number;
}

export interface AuthUserDTO {
  id: string;
  email: string;
  display_name: string;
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
