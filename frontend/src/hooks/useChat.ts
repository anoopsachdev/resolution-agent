import { useCallback, useEffect, useRef, useState } from 'react';

import { ApiError, getSession, streamChat } from '../api/client';
import type { ChatResponse, ResolutionData, StreamEvent, SuggestedAction } from '../types/contract';

export interface ChatMessage {
  id: string;
  role: 'customer' | 'agent';
  text: string;
  status?: ChatResponse['status'];
  data?: ResolutionData;
}

export interface ToolProgress {
  tool: string;
  message: string;
  status: 'running' | 'success' | 'error';
}

export interface ChatError {
  code: string;
  message: string;
  retryable: boolean;
  requestId: string | null;
  retryAfter: number | null;
}

export const SESSION_KEY = 'resolution-agent.session_id';

let counter = 0;
const nextId = () => `m${Date.now().toString(36)}${(counter += 1)}`;

export function useChat(options: { fetchImpl?: typeof fetch; timeoutMs?: number } = {}) {
  const { fetchImpl, timeoutMs } = options;
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [progress, setProgress] = useState<ToolProgress[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ChatError | null>(null);
  const [actions, setActions] = useState<SuggestedAction[]>([]);
  const [sessionId, setSessionId] = useState<string | null>(() => sessionStorage.getItem(SESSION_KEY));
  const lastMessage = useRef<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const rememberSession = useCallback((id: string | null) => {
    setSessionId(id);
    if (id) sessionStorage.setItem(SESSION_KEY, id);
    else sessionStorage.removeItem(SESSION_KEY);
  }, []);

  // Restore the conversation after a page reload (server keeps the memory).
  useEffect(() => {
    const id = sessionStorage.getItem(SESSION_KEY);
    if (!id) return;
    getSession(id, fetchImpl ?? fetch)
      .then((view) => setMessages(view.turns.map((t) => ({ id: nextId(), role: t.role, text: t.text }))))
      .catch(() => rememberSession(null)); // expired: start fresh
  }, [fetchImpl, rememberSession]);

  useEffect(() => () => abortRef.current?.abort(), []);

  const run = useCallback(async (text: string, isRetry: boolean) => {
    const message = text.trim();
    if (!message || busy) return;
    lastMessage.current = message;
    setError(null);
    setActions([]);
    setProgress([]);
    setBusy(true);
    if (!isRetry) setMessages((m) => [...m, { id: nextId(), role: 'customer', text: message }]);

    const controller = new AbortController();
    abortRef.current = controller;
    const onEvent = (e: StreamEvent) => {
      if (e.event === 'session') rememberSession(e.data.session_id);
      else if (e.event === 'status') {
        setProgress((p) => [...p, { tool: e.data.tool, message: e.data.message, status: 'running' }]);
      } else if (e.event === 'tool_result') {
        setProgress((p) => {
          const i = p.map((x) => x.tool).lastIndexOf(e.data.tool);
          return i < 0 ? p : p.map((x, j) => (j === i ? { ...x, status: e.data.status } : x));
        });
      }
    };

    const send = (sid: string | null) => streamChat(
      sid ? { session_id: sid, message } : { message },
      { onEvent, signal: controller.signal, timeoutMs, fetchImpl },
    );

    try {
      let res: ChatResponse;
      try {
        res = await send(sessionStorage.getItem(SESSION_KEY));
      } catch (err) {
        // Expired session: start a new conversation and resend once.
        if (err instanceof ApiError && err.code === 'SESSION_NOT_FOUND') {
          rememberSession(null);
          setProgress([]);
          res = await send(null);
        } else throw err;
      }
      rememberSession(res.session_id);
      setMessages((m) => [...m, { id: nextId(), role: 'agent', text: res.reply, status: res.status, data: res.data }]);
      setActions(res.suggestedActions);
    } catch (err) {
      const e = err instanceof ApiError ? err : new ApiError({ code: 'INTERNAL_ERROR', message: String(err) });
      if (e.code !== 'ABORTED') {
        setError({ code: e.code, message: e.message, retryable: e.retryable, requestId: e.requestId, retryAfter: e.retryAfter });
      }
    } finally {
      setBusy(false);
      abortRef.current = null;
    }
  }, [busy, fetchImpl, rememberSession, timeoutMs]);

  const send = useCallback((text: string) => run(text, false), [run]);
  const retry = useCallback(() => (lastMessage.current ? run(lastMessage.current, true) : undefined), [run]);
  const cancel = useCallback(() => abortRef.current?.abort(), []);
  const reset = useCallback(() => {
    abortRef.current?.abort();
    rememberSession(null);
    setMessages([]);
    setProgress([]);
    setActions([]);
    setError(null);
  }, [rememberSession]);

  const dismissError = useCallback(() => setError(null), []);

  return { messages, progress, busy, error, actions, sessionId, send, retry, cancel, reset, dismissError };
}
