import type { ToolProgress } from '../hooks/useChat';

const ICON: Record<ToolProgress['status'], string> = { running: '', success: '✓', error: '!' };
const LABEL: Record<ToolProgress['status'], string> = { running: 'in progress', success: 'done', error: 'failed' };

/** Live tool status from the stream: "Looking up your order… ✓", "Checking stock…". */
export function ToolSteps({ steps, busy }: { steps: ToolProgress[]; busy: boolean }) {
  if (!busy) return null; // live progress only; the final reply replaces it
  return (
    <div className="steps" role="status" aria-live="polite" aria-label="Assistant progress">
      {steps.length === 0 && <p className="step step--running"><span className="spinner" aria-hidden="true" />Thinking…</p>}
      <ol>
        {steps.map((s, i) => (
          <li key={`${s.tool}-${i}`} className={`step step--${s.status}`}>
            {s.status === 'running'
              ? <span className="spinner" aria-hidden="true" />
              : <span className="step__icon" aria-hidden="true">{ICON[s.status]}</span>}
            <span>{s.message}</span>
            <span className="visually-hidden"> ({LABEL[s.status]})</span>
          </li>
        ))}
      </ol>
    </div>
  );
}
