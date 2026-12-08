import type { SuggestedAction } from '../types/contract';

export function SuggestedActions({ actions, onPick, disabled }: {
  actions: SuggestedAction[]; onPick: (value: string) => void; disabled: boolean;
}) {
  if (actions.length === 0) return null;
  return (
    <div className="actions" role="group" aria-label="Suggested replies">
      {actions.map((a) => (
        <button key={a.value} type="button" className="btn btn--chip" disabled={disabled} onClick={() => onPick(a.value)}>
          {a.label}
        </button>
      ))}
    </div>
  );
}
