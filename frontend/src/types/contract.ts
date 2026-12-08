// Mirrors ai-service/app/contract.py and docs/api-contract.md. Keep them in step.

export type Status = 'resolved' | 'failed' | 'awaiting';
export type Resolution = 'exchange' | 'refund' | 'none';

export interface ChatRequest {
  session_id?: string; // omit to start a new conversation
  message: string; // 1..2000 characters, not blank
}

export interface ToolUsed {
  name: string;
  status: 'success' | 'error';
}

export interface ResolutionData {
  order_id: string | null;
  resolution: Resolution;
  refund_reference: string | null;
  escalation_ticket: string | null;
  sources?: string[]; // receipt passages behind an answer, e.g. "ORD-1003.pdf#page=1"
}

export interface SuggestedAction {
  label: string;
  value: string;
}

export interface ChatResponse {
  session_id: string;
  status: Status;
  reply: string;
  toolsUsed: ToolUsed[];
  data: ResolutionData;
  suggestedActions: SuggestedAction[];
}

export type ErrorCode =
  | 'VALIDATION_ERROR'
  | 'SESSION_NOT_FOUND'
  | 'SESSION_BUSY'
  | 'RATE_LIMITED'
  | 'MODEL_UNAVAILABLE'
  | 'UPSTREAM_UNAVAILABLE'
  | 'UPSTREAM_TIMEOUT'
  | 'NOT_FOUND'
  | 'INTERNAL_ERROR';

export interface ErrorBody {
  code: ErrorCode;
  message: string;
  retryable: boolean;
  request_id: string | null;
}

export interface ErrorEnvelope {
  error: ErrorBody;
}

// Server-Sent Events from POST /api/chat/stream
export type StreamEvent =
  | { event: 'session'; data: { session_id: string } }
  | { event: 'status'; data: { tool: string; message: string } }
  | { event: 'tool_result'; data: { tool: string; status: 'success' | 'error' } }
  | { event: 'final'; data: ChatResponse }
  | { event: 'error'; data: ErrorBody };

export interface Turn {
  role: 'customer' | 'agent';
  text: string;
}

export interface SessionView {
  session_id: string;
  turns: Turn[];
  data: ResolutionData;
}
