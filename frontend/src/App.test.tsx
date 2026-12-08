import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import App from './App';
import { SESSION_KEY } from './hooks/useChat';
import { errorEnvelope, ev, jsonResponse, reply, SID, sseResponse, streamOf } from './test/sse';

type FetchMock = ReturnType<typeof vi.fn> & typeof fetch;

function setup(...responses: (Response | (() => Response | Promise<Response>))[]) {
  const fetchMock = vi.fn() as FetchMock;
  for (const r of responses) fetchMock.mockImplementationOnce(async () => (typeof r === 'function' ? r() : r));
  const user = userEvent.setup();
  render(<App fetchImpl={fetchMock} timeoutMs={2000} />);
  return { fetchMock, user };
}

const box = () => screen.getByRole('textbox', { name: 'Message' });
const log = () => screen.getByRole('list', { name: 'Conversation' });
const bodyOf = (fetchMock: FetchMock, i: number) => JSON.parse(fetchMock.mock.calls[i][1]!.body as string);

beforeEach(() => sessionStorage.clear());
afterEach(() => vi.useRealTimers());

describe('chat', () => {
  it('sends through the gateway stream endpoint and shows the reply', async () => {
    const { fetchMock, user } = setup(streamOf(reply({ reply: 'Your exchange is confirmed.' })));
    await user.type(box(), 'ORD-1001 arrived cracked{Enter}');
    expect(await within(log()).findByText('Your exchange is confirmed.')).toBeInTheDocument();
    expect(fetchMock.mock.calls[0][0]).toBe('/api/chat/stream');
    expect(bodyOf(fetchMock, 0)).toEqual({ message: 'ORD-1001 arrived cracked' });
    expect(within(log()).getByText('ORD-1001 arrived cracked')).toBeInTheDocument();
    expect(screen.getByText('Resolved')).toBeInTheDocument();
    expect(screen.getByText('Exchange confirmed')).toBeInTheDocument();
  });

  it('shows live tool status from the stream while working, then clears it', async () => {
    let release!: () => void;
    const gate = new Promise<void>((r) => { release = r; });
    const enc = new TextEncoder();
    const body = new ReadableStream<Uint8Array>({
      async start(c) {
        c.enqueue(enc.encode(ev('session', { session_id: SID })));
        c.enqueue(enc.encode(ev('status', { tool: 'lookup_order', message: 'Looking up your order…' })));
        c.enqueue(enc.encode(ev('tool_result', { tool: 'lookup_order', status: 'success' })));
        c.enqueue(enc.encode(ev('status', { tool: 'check_inventory', message: 'Checking stock…' })));
        await gate;
        c.enqueue(enc.encode(ev('final', reply())));
        c.close();
      },
    });
    const { user } = setup(new Response(body, { headers: { 'content-type': 'text/event-stream' } }));
    await user.type(box(), 'ORD-1001{Enter}');
    const progress = await screen.findByRole('status', { name: 'Assistant progress' });
    expect(await within(progress).findByText('Checking stock…')).toBeInTheDocument();
    expect(within(progress).getByText('Looking up your order…').parentElement).toHaveClass('step--success');
    expect(within(progress).getByText('Checking stock…').parentElement).toHaveClass('step--running');
    expect(screen.getByRole('button', { name: 'Stop' })).toBeInTheDocument();
    await act(async () => release());
    await within(log()).findByText('Exchange confirmed.');
    expect(screen.queryByRole('status', { name: 'Assistant progress' })).not.toBeInTheDocument();
  });

  it('shows "Thinking…" before the first status event', async () => {
    const { user } = setup(() => sseResponse([ev('session', { session_id: SID })], { hold: true }));
    await user.type(box(), 'hello{Enter}');
    expect(await screen.findByText('Thinking…')).toBeInTheDocument();
  });

  it('keeps the session id and sends it on the next turn (multi-turn)', async () => {
    const { fetchMock, user } = setup(
      streamOf(reply({ status: 'awaiting', reply: 'Could you share your order ID?', data: { order_id: null, resolution: 'none', refund_reference: null, escalation_ticket: null } })),
      streamOf(reply({ reply: 'Refunded.', data: { order_id: 'ORD-1002', resolution: 'refund', refund_reference: 'RFD-AB12CD34', escalation_ticket: null } })),
    );
    await user.type(box(), 'my kettle broke{Enter}');
    expect(await screen.findByText('Waiting for you')).toBeInTheDocument();
    await user.type(box(), 'ORD-1002{Enter}');
    await within(log()).findByText('Refunded.');
    expect(bodyOf(fetchMock, 1)).toEqual({ session_id: SID, message: 'ORD-1002' });
    expect(sessionStorage.getItem(SESSION_KEY)).toBe(SID);
    expect(screen.getByText('Refund RFD-AB12CD34')).toBeInTheDocument();
  });

  it('renders suggested actions as buttons that send their value', async () => {
    const { fetchMock, user } = setup(
      streamOf(reply({ suggestedActions: [{ label: 'Yes', value: 'yes' }, { label: 'No', value: 'no' }] })),
      streamOf(reply({ reply: 'Great.' })),
    );
    await user.type(box(), 'ORD-1001{Enter}');
    const group = await screen.findByRole('group', { name: 'Suggested replies' });
    await user.click(within(group).getByRole('button', { name: 'Yes' }));
    await within(log()).findByText('Great.');
    expect(bodyOf(fetchMock, 1).message).toBe('yes');
  });

  it('offers starter prompts on an empty conversation', async () => {
    const { fetchMock, user } = setup(streamOf(reply()));
    await user.click(screen.getByRole('button', { name: 'Is my watch still under warranty?' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(bodyOf(fetchMock, 0).message).toContain('ORD-1003');
  });

  it('shows receipt sources', async () => {
    const { user } = setup(streamOf(reply({
      reply: 'Covered until 14 August 2027.',
      data: { order_id: 'ORD-1003', resolution: 'none', refund_reference: null, escalation_ticket: null, sources: ['ORD-1003.pdf#page=1'] },
    })));
    await user.type(box(), 'warranty ORD-1003{Enter}');
    expect(await screen.findByText('Source: ORD-1003.pdf, p. 1')).toBeInTheDocument();
  });
});

describe('escalation', () => {
  it('shows the ESC- reference prominently and lets the user copy it', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    const { user } = setup(streamOf(reply({
      status: 'failed', reply: "I've passed your case to a human. Reference: ESC-12345.",
      data: { order_id: null, resolution: 'none', refund_reference: null, escalation_ticket: 'ESC-12345' },
    })));
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    await user.type(box(), 'talk to a human{Enter}');
    expect(await screen.findByTestId('escalation-ticket')).toHaveTextContent('ESC-12345');
    expect(screen.getByRole('heading', { name: 'A support specialist will contact you' })).toBeInTheDocument();
    expect(screen.getByText('Passed to a human')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Copy reference' }));
    expect(writeText).toHaveBeenCalledWith('ESC-12345');
    expect(await screen.findByRole('button', { name: 'Copied' })).toBeInTheDocument();
  });

  it('copes when the clipboard is unavailable', async () => {
    const { user } = setup(streamOf(reply({
      status: 'failed', reply: 'Passed on.', data: { order_id: null, resolution: 'none', refund_reference: null, escalation_ticket: 'ESC-1' },
    })));
    Object.defineProperty(navigator, 'clipboard', { value: { writeText: vi.fn().mockRejectedValue(new Error('no')) }, configurable: true });
    await user.type(box(), 'human{Enter}');
    await user.click(await screen.findByRole('button', { name: 'Copy reference' }));
    expect(screen.getByRole('button', { name: 'Copy reference' })).toBeInTheDocument();
  });
});

describe('errors', () => {
  it('shows a retryable server error and retries the same message', async () => {
    const { fetchMock, user } = setup(
      jsonResponse(503, errorEnvelope('MODEL_UNAVAILABLE', true, 'The language model is unavailable right now.')),
      streamOf(reply({ reply: 'Recovered.' })),
    );
    await user.type(box(), 'ORD-1001{Enter}');
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('The language model is unavailable right now.');
    expect(alert).toHaveTextContent('Reference for support: req-1');
    await user.click(within(alert).getByRole('button', { name: 'Try again' }));
    await within(log()).findByText('Recovered.');
    expect(bodyOf(fetchMock, 1).message).toBe('ORD-1001');
    expect(within(log()).getAllByText('ORD-1001')).toHaveLength(1); // retry doesn't duplicate the bubble
  });

  it('does not offer retry for non-retryable errors', async () => {
    const { user } = setup(jsonResponse(400, errorEnvelope('VALIDATION_ERROR', false, 'message: too long')));
    await user.type(box(), 'x{Enter}');
    const alert = await screen.findByRole('alert');
    expect(within(alert).queryByRole('button', { name: 'Try again' })).not.toBeInTheDocument();
    await user.click(within(alert).getByRole('button', { name: 'Dismiss' }));
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('shows rate-limit wait time', async () => {
    const { user } = setup(jsonResponse(429, errorEnvelope('RATE_LIMITED', true, 'Too many messages.'), { 'retry-after': '60' }));
    await user.type(box(), 'hi{Enter}');
    expect(await screen.findByRole('alert')).toHaveTextContent("You're sending messages too quickly.");
    expect(screen.getByRole('alert')).toHaveTextContent('Try again in 60 seconds.');
  });

  it('handles a stream that ends without a final event (incomplete)', async () => {
    const { user } = setup(sseResponse([ev('session', { session_id: SID }), ev('status', { tool: 'lookup_order', message: 'Looking up your order…' })]));
    await user.type(box(), 'ORD-1001{Enter}');
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('The reply was cut off.');
    expect(within(alert).getByRole('button', { name: 'Try again' })).toBeInTheDocument();
  });

  it('handles a connection that drops mid-stream', async () => {
    const { user } = setup(sseResponse([ev('session', { session_id: SID })], { failAfter: true }));
    await user.type(box(), 'ORD-1001{Enter}');
    expect(await screen.findByRole('alert')).toHaveTextContent('The connection dropped');
  });

  it('handles an error event inside the stream', async () => {
    const { user } = setup(sseResponse([ev('session', { session_id: SID }), ev('error', { code: 'UPSTREAM_TIMEOUT', message: 'The assistant took too long to respond.', retryable: true, request_id: 'r' })]));
    await user.type(box(), 'ORD-1001{Enter}');
    expect(await screen.findByRole('alert')).toHaveTextContent('The reply took too long.');
  });

  it('times out when no reply arrives', async () => {
    const fetchMock = vi.fn((_url: string, init: RequestInit) => new Promise<Response>((_, reject) => {
      init.signal!.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
    })) as unknown as FetchMock;
    const user = userEvent.setup();
    render(<App fetchImpl={fetchMock} timeoutMs={50} />);
    await user.type(box(), 'hello{Enter}');
    expect(await screen.findByRole('alert')).toHaveTextContent('The assistant is taking too long to reply.');
  });

  it('reports a network failure', async () => {
    const fetchMock = vi.fn().mockRejectedValue(new TypeError('Failed to fetch')) as FetchMock;
    const user = userEvent.setup();
    render(<App fetchImpl={fetchMock} />);
    await user.type(box(), 'hello{Enter}');
    expect(await screen.findByRole('alert')).toHaveTextContent("Can't reach the support service.");
  });

  it('starts a new session automatically when the old one expired', async () => {
    sessionStorage.setItem(SESSION_KEY, 'old-session');
    const { fetchMock, user } = setup(
      jsonResponse(404, errorEnvelope('SESSION_NOT_FOUND', false)), // restore on load
      jsonResponse(404, errorEnvelope('SESSION_NOT_FOUND', false)), // first send
      streamOf(reply({ reply: 'Fresh start.' })),
    );
    await waitFor(() => expect(sessionStorage.getItem(SESSION_KEY)).toBeNull());
    sessionStorage.setItem(SESSION_KEY, 'old-session');
    await user.type(box(), 'ORD-1001{Enter}');
    await within(log()).findByText('Fresh start.');
    expect(bodyOf(fetchMock, 1)).toEqual({ session_id: 'old-session', message: 'ORD-1001' });
    expect(bodyOf(fetchMock, 2)).toEqual({ message: 'ORD-1001' });
    expect(sessionStorage.getItem(SESSION_KEY)).toBe(SID);
  });
});

describe('session restore and controls', () => {
  it('restores the conversation from the server after a reload', async () => {
    sessionStorage.setItem(SESSION_KEY, SID);
    const { fetchMock } = setup(jsonResponse(200, {
      session_id: SID, turns: [{ role: 'customer', text: 'kettle broke' }, { role: 'agent', text: 'Order ID?' }],
      data: { order_id: null, resolution: 'none', refund_reference: null, escalation_ticket: null },
    }));
    expect(await within(log()).findByText('Order ID?')).toBeInTheDocument();
    expect(fetchMock.mock.calls[0][0]).toBe(`/api/sessions/${SID}`);
  });

  it('starts a new conversation', async () => {
    const { user } = setup(streamOf(reply({ reply: 'Done.' })));
    await user.type(box(), 'ORD-1001{Enter}');
    await within(log()).findByText('Done.');
    await user.click(screen.getByRole('button', { name: 'New conversation' }));
    expect(within(log()).queryByText('Done.')).not.toBeInTheDocument();
    expect(sessionStorage.getItem(SESSION_KEY)).toBeNull();
  });

  it('can stop a reply in progress without showing an error', async () => {
    const fetchMock = vi.fn((_url: string, init: RequestInit) => new Promise<Response>((_, reject) => {
      init.signal!.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
    })) as unknown as FetchMock;
    const user = userEvent.setup();
    render(<App fetchImpl={fetchMock} />);
    await user.type(box(), 'hello{Enter}');
    await user.click(await screen.findByRole('button', { name: 'Stop' }));
    expect(await screen.findByRole('button', { name: 'Send' })).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});

describe('composer accessibility', () => {
  it('has a labelled textbox, Shift+Enter makes a new line, and Send is disabled when empty', async () => {
    const { fetchMock, user } = setup();
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();
    await user.type(box(), 'line one{Shift>}{Enter}{/Shift}line two');
    expect(box()).toHaveValue('line one\nline two');
    expect(fetchMock).not.toHaveBeenCalled();
    expect(screen.getByRole('link', { name: 'Skip to message box' })).toHaveAttribute('href', '#composer-input');
  });

  it('blocks messages over 2000 characters', async () => {
    const { fetchMock, user } = setup();
    await user.click(box());
    await user.paste('x'.repeat(2001));
    expect(box()).toHaveAttribute('aria-invalid', 'true');
    expect(screen.getByText('2001/2000: too long')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();
    await user.keyboard('{Enter}');
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('is fully usable with the keyboard', async () => {
    const { fetchMock, user } = setup(streamOf(reply({ suggestedActions: [{ label: 'Yes', value: 'yes' }] })), streamOf(reply()));
    await user.type(box(), 'ORD-1001{Enter}');
    const yes = await screen.findByRole('button', { name: 'Yes' });
    yes.focus();
    await user.keyboard('{Enter}');
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
  });
});
