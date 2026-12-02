import { useCallback, useRef, useState, type ReactNode } from 'react';

interface SplitPaneProps {
  left: ReactNode;
  right: ReactNode;
  /** Initial width of the left pane as a fraction of the total. */
  initial?: number;
}

/** Two panes with a draggable divider (arrow keys work when the divider has focus). */
export function SplitPane({ left, right, initial = 0.6 }: SplitPaneProps) {
  const [fraction, setFraction] = useState(initial);
  const container = useRef<HTMLDivElement>(null);
  const clamp = (f: number) => Math.min(0.85, Math.max(0.25, f));

  const onMouseDown = useCallback((event: React.MouseEvent) => {
    event.preventDefault();
    const move = (e: MouseEvent) => {
      const rect = container.current?.getBoundingClientRect();
      if (rect && rect.width > 0) setFraction(clamp((e.clientX - rect.left) / rect.width));
    };
    const up = () => {
      window.removeEventListener('mousemove', move);
      window.removeEventListener('mouseup', up);
      document.body.classList.remove('resizing');
    };
    document.body.classList.add('resizing');
    window.addEventListener('mousemove', move);
    window.addEventListener('mouseup', up);
  }, []);

  return (
    <div className="split" ref={container}>
      <div className="split-pane" style={{ width: `${fraction * 100}%` }}>
        {left}
      </div>
      <div
        className="split-divider"
        role="separator"
        aria-orientation="vertical"
        aria-label="Resize panes"
        aria-valuenow={Math.round(fraction * 100)}
        tabIndex={0}
        onMouseDown={onMouseDown}
        onDoubleClick={() => setFraction(initial)}
        onKeyDown={(e) => {
          if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
            e.preventDefault();
            e.stopPropagation();
            setFraction((f) => clamp(f + (e.key === 'ArrowLeft' ? -0.02 : 0.02)));
          }
        }}
      />
      <div className="split-pane split-pane-right">{right}</div>
    </div>
  );
}
