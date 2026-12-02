import { useEffect, useRef, type FormEvent, type ReactNode } from 'react';

interface DialogProps {
  title: string;
  children: ReactNode;
  onClose?: () => void;
  onSubmit?: () => void;
  submitLabel?: string;
  busy?: boolean;
  error?: string | null;
  width?: number;
}

/** Modal dialog with a form: Enter submits, Esc closes. */
export function Dialog({ title, children, onClose, onSubmit, submitLabel = 'Save', busy = false, error, width = 460 }: DialogProps) {
  const ref = useRef<HTMLFormElement>(null);
  useEffect(() => {
    const first = ref.current?.querySelector<HTMLElement>('[data-autofocus], input:not([type=checkbox]), select');
    first?.focus();
  }, []);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!busy) onSubmit?.();
  };
  return (
    <div
      className="dialog-backdrop"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose?.();
      }}
    >
      <form
        ref={ref}
        className="dialog"
        role="dialog"
        aria-modal="true"
        aria-label={title}
        style={{ width }}
        onSubmit={submit}
        onKeyDown={(e) => {
          e.stopPropagation();
          if (e.key === 'Escape') onClose?.();
        }}
      >
        <header className="dialog-title">{title}</header>
        <div className="dialog-body">{children}</div>
        {error ? (
          <div className="form-error" role="alert">
            {error}
          </div>
        ) : null}
        <footer className="dialog-footer">
          {onClose ? (
            <button type="button" className="btn" onClick={onClose}>
              Cancel
            </button>
          ) : null}
          <button type="submit" className="btn btn-primary" disabled={busy}>
            {busy ? 'Working…' : submitLabel}
          </button>
        </footer>
      </form>
    </div>
  );
}

interface FieldProps {
  label: string;
  error?: string;
  hint?: string;
  children: ReactNode;
}
export function Field({ label, error, hint, children }: FieldProps) {
  return (
    <label className={`field${error ? ' field-invalid' : ''}`}>
      <span className="field-label">{label}</span>
      <span className="field-control">{children}</span>
      {error ? <span className="field-error">{error}</span> : hint ? <span className="field-hint">{hint}</span> : null}
    </label>
  );
}

interface VectorInputProps {
  label: string;
  values: readonly string[];
  onChange: (values: string[]) => void;
  unit?: string;
  error?: string;
  axes?: readonly string[];
}
/** Three (or one) numeric text inputs on a row. */
export function VectorInput({ label, values, onChange, unit, error, axes = ['x', 'y', 'z'] }: VectorInputProps) {
  return (
    <div className={`field${error ? ' field-invalid' : ''}`} {...(values.length > 1 ? { role: 'group', 'aria-label': label } : {})}>
      <span className="field-label">
        {label}
        {unit ? <span className="unit"> [{unit}]</span> : null}
      </span>
      <span className="field-control vector">
        {values.map((value, i) => (
          <input
            key={i}
            className="input num"
            inputMode="decimal"
            aria-label={values.length > 1 ? `${label} ${axes[i] ?? i}` : label}
            placeholder={values.length > 1 ? axes[i] : undefined}
            value={value}
            onChange={(e) => onChange(values.map((v, j) => (j === i ? e.target.value : v)))}
          />
        ))}
      </span>
      {error ? <span className="field-error">{error}</span> : null}
    </div>
  );
}
