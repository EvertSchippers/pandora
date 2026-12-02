import { useMemo, useState, type ReactNode } from 'react';
import { resolveAnnotationTools } from '../core/annotation-tools';
import { POSE_EXPORT_FORMATS } from '../core/api-types';
import { resolveObservationMenu, type ObservationKind } from '../core/observations';
import { currentVideo, hasSolution, isSolutionStale, isSolveRunning } from '../core/selectors';
import type { ViewOptions } from '../core/state';
import { useActions, useAppState, useIsDemo } from './context';
import { CameraObservationDialog, ScaleObservationDialog, UploadDialog } from './dialogs';
import { VideoSelect } from './FrameBrowser';
import { shortSha, UI_GIT_SHA } from './version';

function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="ribbon-group" role="group" aria-label={title}>
      <div className="ribbon-items">{children}</div>
      <div className="ribbon-title">{title}</div>
    </div>
  );
}

/** Small glyphs for the annotation tools; unknown types fall back to a generic one. */
function ToolGlyph({ type }: { type: string | null }) {
  const common = { width: 18, height: 18, viewBox: '0 0 18 18', fill: 'none', stroke: 'currentColor', strokeWidth: 1.6, 'aria-hidden': true } as const;
  switch (type) {
    case null:
      return (
        <svg {...common}>
          <path d="M4 2l9 7-4 .8L11.5 15l-2 1-2.4-5.2L4 13z" fill="currentColor" stroke="none" />
        </svg>
      );
    case 'point_feature':
      return (
        <svg {...common}>
          <circle cx="9" cy="9" r="4" />
          <path d="M9 1v4M9 13v4M1 9h4M13 9h4" />
        </svg>
      );
    case 'edge_line':
      return (
        <svg {...common}>
          <path d="M3 15L15 3" />
          <rect x="1.5" y="13.5" width="3" height="3" fill="currentColor" />
          <rect x="13.5" y="1.5" width="3" height="3" fill="currentColor" />
        </svg>
      );
    case 'cylinder_silhouette':
      return (
        <svg {...common}>
          <ellipse cx="9" cy="3.5" rx="4" ry="1.8" />
          <path d="M5 3.5v11M13 3.5v11" />
          <path d="M5 14.5c0 1 1.8 1.8 4 1.8s4-.8 4-1.8" />
        </svg>
      );
    default:
      return (
        <svg {...common}>
          <path d="M3 13l4-8 4 6 4-7" />
        </svg>
      );
  }
}

const VIEW_TOGGLES: { key: keyof ViewOptions; label: string; title: string }[] = [
  { key: 'showAnnotations', label: 'Annotations', title: 'Show annotations on the frame' },
  { key: 'showReprojections', label: 'Reprojections', title: 'Show solved features reprojected into the frame, with residuals' },
  { key: 'showLoupe', label: 'Loupe', title: 'Show the magnifier for sub-pixel placement' },
  { key: 'showGrid', label: 'Grid', title: 'Show the ground grid in the 3D view' },
  { key: 'showObjects3d', label: 'Objects', title: 'Show objects and features in the 3D view' },
  { key: 'showTrailPaths', label: 'Paths', title: 'Connect the poses of each trail in the 3D view' },
];

export function Ribbon() {
  const actions = useActions();
  const demo = useIsDemo();
  const capabilities = useAppState((s) => s.capabilities);
  const health = useAppState((s) => s.health);
  const video = useAppState(currentVideo);
  const toolType = useAppState((s) => s.toolType);
  const solve = useAppState((s) => s.solve);
  const solving = useAppState(isSolveRunning);
  const view = useAppState((s) => s.view);
  const hasFrames = useAppState((s) => s.framesAvailable > 0);
  const objectCount = useAppState((s) => s.objects.length);
  const upload = useAppState((s) => s.upload);
  const [dialog, setDialog] = useState<'upload' | ObservationKind | null>(null);

  const tools = useMemo(() => resolveAnnotationTools(capabilities), [capabilities]);
  const observationMenu = useMemo(() => resolveObservationMenu(capabilities), [capabilities]);
  const stale = isSolutionStale(video);
  const solved = hasSolution(video);
  const ready = video?.status === 'ready';

  const download = (format: (typeof POSE_EXPORT_FORMATS)[number]) => {
    const url = actions.exportUrl(format.format);
    if (!url || !video) return;
    const link = document.createElement('a');
    link.href = url;
    link.download = `${video.file_id}-poses.${format.extension}`;
    link.rel = 'noopener';
    document.body.appendChild(link);
    link.click();
    link.remove();
  };

  return (
    <>
    <header className="ribbon" role="toolbar" aria-label="Ribbon">
      <div className="brand">
        <strong>Pandora</strong>
        <span>ToolBox</span>
        {demo ? <em title="Running on in-memory demo data; nothing is sent to a server">demo</em> : null}
        <small
          className="version"
          data-testid="version"
          title={`UI ${UI_GIT_SHA} · server ${health?.version ?? '?'} (${health?.git_sha ?? 'unknown'}) · engine ${health?.engine_version ?? '?'} (${health?.engine_git_sha ?? 'unknown'})`}
        >
          {shortSha(UI_GIT_SHA)}
          {health?.git_sha && health.git_sha !== UI_GIT_SHA ? ` / ${shortSha(health.git_sha)}` : ''}
        </small>
      </div>

      <Group title="File">
        <button type="button" className="btn ribbon-btn" onClick={() => setDialog('upload')} disabled={!capabilities}>
          {upload ? `Uploading ${Math.round(upload.fraction * 100)}%` : 'Upload video…'}
        </button>
        <div className="ribbon-stack">
          <VideoSelect />
          <button
            type="button"
            className="btn btn-small"
            disabled={!video}
            title="Delete this video with its annotations"
            onClick={() => {
              if (video && window.confirm(`Delete video "${video.file_id}" with its annotations and observations?`)) void actions.deleteVideo(video.file_id);
            }}
          >
            Delete video
          </button>
        </div>
      </Group>

      <Group title="Annotate">
        <button type="button" className={`btn ribbon-btn tool${toolType == null ? ' active' : ''}`} aria-pressed={toolType == null} title="Select and navigate (Esc)" onClick={() => actions.startAnnotation(null)}>
          <ToolGlyph type={null} />
          Select
        </button>
        {tools.map((tool) => (
          <button
            key={tool.type}
            type="button"
            className={`btn ribbon-btn tool${toolType === tool.type ? ' active' : ''}`}
            aria-pressed={toolType === tool.type}
            title={tool.description}
            disabled={!hasFrames}
            data-tool={tool.type}
            onClick={() => actions.startAnnotation(toolType === tool.type ? null : tool.type)}
          >
            <ToolGlyph type={tool.type} />
            {tool.label}
          </button>
        ))}
      </Group>

      <Group title="Observations">
        {observationMenu.length === 0 ? <span className="muted ribbon-note">none offered</span> : null}
        <div className="ribbon-stack">
        {observationMenu.map((entry) => (
          <button
            key={entry.types.join('+')}
            type="button"
            className="btn btn-small"
            disabled={entry.kind == null || (entry.kind === 'camera' && !hasFrames) || (entry.kind === 'scale' && objectCount === 0)}
            title={
              entry.kind == null
                ? `"${entry.types[0]}" is offered by the server but this UI has no form for it yet`
                : entry.kind === 'camera'
                  ? 'Known position / tilt / yaw of the camera at the selected frame'
                  : objectCount === 0
                    ? 'Needs at least one object'
                    : 'Known distance between two object points'
            }
            onClick={() => setDialog(entry.kind)}
          >
            {entry.label}…
          </button>
        ))}
        </div>
      </Group>

      <Group title="Solve">
        <button type="button" className="btn btn-primary ribbon-btn" disabled={!ready || solving} onClick={() => void actions.requestSolve()}>
          {solving ? 'Solving…' : 'Solve'}
        </button>
        <div className="solve-status" data-testid="solve-status" role="status">
          {solving && solve ? (
            <>
              <div className="progress" role="progressbar" aria-label="Solve progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(solve.fraction * 100)}>
                <div className="progress-bar" style={{ width: `${solve.fraction * 100}%` }} />
              </div>
              <span className="muted">
                {solve.stage} · {Math.round(solve.fraction * 100)}%
              </span>
            </>
          ) : solve?.status === 'failed' ? (
            <span className="badge badge-bad" title={solve.error ?? ''}>
              Solve failed
            </span>
          ) : stale ? (
            <span className="badge badge-warn" title={`Solution is from revision ${video?.solution_revision}; current revision is ${video?.revision}`}>
              Poses are stale
            </span>
          ) : solved ? (
            <span className="badge badge-ok" title={`Solution matches revision ${video?.revision}`}>
              Poses up to date
            </span>
          ) : (
            <span className="badge" title="Only trail-local initial poses exist">
              Not solved yet
            </span>
          )}
        </div>
      </Group>

      <Group title="Export poses">
        <div className="ribbon-stack">
        {POSE_EXPORT_FORMATS.map((format) => (
          <button key={format.format} type="button" className="btn btn-small" disabled={!ready} title={stale ? 'Poses are stale: solve again before exporting' : `Download the camera poses (${format.label})`} onClick={() => download(format)}>
            {format.label}
          </button>
        ))}
        </div>
      </Group>

      <Group title="View">
        <div className="view-toggles">
          {VIEW_TOGGLES.map((toggle) => (
            <label key={toggle.key} className="check" title={toggle.title}>
              <input type="checkbox" checked={view[toggle.key]} onChange={(e) => actions.setView({ [toggle.key]: e.target.checked })} />
              {toggle.label}
            </label>
          ))}
        </div>
        <div className="ribbon-stack">
          <button type="button" className="btn btn-small" onClick={() => actions.requestFit('frame')}>
            Fit frame
          </button>
          <button type="button" className="btn btn-small" onClick={() => actions.requestFit('3d')}>
            Reset 3D
          </button>
        </div>
      </Group>
    </header>
    {dialog === 'upload' ? <UploadDialog onClose={() => setDialog(null)} /> : null}
    {dialog === 'camera' ? <CameraObservationDialog onClose={() => setDialog(null)} /> : null}
    {dialog === 'scale' ? <ScaleObservationDialog onClose={() => setDialog(null)} /> : null}
    </>
  );
}
