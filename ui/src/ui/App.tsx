import { useEffect, useMemo } from 'react';
import type { App as CoreApp } from '../core/app';
import { AppContext, useActions, useAppState } from './context';
import { TokenDialog } from './dialogs';
import { FrameBrowser } from './FrameBrowser';
import { Ribbon } from './Ribbon';
import { SplitPane } from './SplitPane';
import { ThreeView } from './ThreeView';

function isTextTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  return target.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName);
}

/** Global keyboard: arrows step frames, Esc cancels, Delete removes the selected annotation / last draft point. */
function Keyboard() {
  const actions = useActions();
  const selectedAnnotationId = useAppState((s) => s.selectedAnnotationId);
  const hasDraft = useAppState((s) => s.draft != null);
  const available = useAppState((s) => s.framesAvailable);
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
      if (event.key === 'Escape') {
        actions.escape();
        return;
      }
      if (isTextTarget(event.target)) return;
      switch (event.key) {
        case 'ArrowLeft':
          actions.stepFrame(event.shiftKey ? -10 : -1);
          break;
        case 'ArrowRight':
          actions.stepFrame(event.shiftKey ? 10 : 1);
          break;
        case 'Home':
          actions.selectFrame(0);
          break;
        case 'End':
          actions.selectFrame(available - 1);
          break;
        case 'Delete':
        case 'Backspace':
          if (hasDraft) actions.removeLastDraftPoint();
          else if (selectedAnnotationId) void actions.deleteAnnotation(selectedAnnotationId);
          else return;
          break;
        default:
          return;
      }
      event.preventDefault();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [actions, selectedAnnotationId, hasDraft, available]);
  return null;
}

function Notices() {
  const actions = useActions();
  const notices = useAppState((s) => s.notices);
  return (
    <div className="notices" aria-live="polite">
      {notices.map((notice) => (
        <div key={notice.id} className={`notice notice-${notice.level}`} role={notice.level === 'error' ? 'alert' : 'status'}>
          <span>{notice.message}</span>
          <button type="button" className="btn btn-icon" aria-label="Dismiss" onClick={() => actions.dismissNotice(notice.id)}>
            ×
          </button>
        </div>
      ))}
    </div>
  );
}

function Shell() {
  const actions = useActions();
  const phase = useAppState((s) => s.phase);
  const authRequired = useAppState((s) => s.authRequired);
  return (
    <div className="app">
      <Ribbon />
      <main className="workspace">
        {phase === 'error' ? (
          <div className="fatal">
            <p>The server cannot be reached.</p>
            <button type="button" className="btn btn-primary" onClick={() => void actions.init()}>
              Retry
            </button>
          </div>
        ) : (
          <SplitPane left={<FrameBrowser />} right={<ThreeView />} />
        )}
      </main>
      <Keyboard />
      <Notices />
      {authRequired ? <TokenDialog /> : null}
    </div>
  );
}

export interface AppProps {
  app: CoreApp;
  demo?: boolean;
}

export function App({ app, demo = false }: AppProps) {
  const value = useMemo(() => ({ app, demo }), [app, demo]);
  return (
    <AppContext.Provider value={value}>
      <Shell />
    </AppContext.Provider>
  );
}
