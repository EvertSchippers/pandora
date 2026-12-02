import { useEffect, useMemo, useRef, useState } from 'react';
import { resolveAnnotationTools } from '../core/annotation-tools';
import { buildScene, selectedPose } from '../core/scene';
import { currentVideo, isSolutionStale, toolMap, trailOrder, trailSegments } from '../core/selectors';
import { useActions, useAppState } from './context';
import { SceneRenderer } from './three-scene';

declare global {
  interface Window {
    /** Test hook: where the pose dot of a frame is on the page (client coordinates). */
    __pandora3d?: { screenOf(frameIndex: number): { x: number; y: number } | null; poseCount(): number };
  }
}

/** Right pane: camera poses (one dot per frame, coloured by trail), the selected frame's axes, objects and features. */
export function ThreeView() {
  const actions = useActions();
  const solution = useAppState((s) => s.solution);
  const trails = useAppState((s) => s.trails);
  const capabilities = useAppState((s) => s.capabilities);
  const selectedFrameIndex = useAppState((s) => s.selectedFrameIndex);
  const view = useAppState((s) => s.view);
  const fitRequest = useAppState((s) => s.fit3dRequest);
  const video = useAppState(currentVideo);

  const hostRef = useRef<HTMLDivElement>(null);
  const rendererRef = useRef<SceneRenderer | null>(null);
  const [unavailable, setUnavailable] = useState<string | null>(null);
  const [hovered, setHovered] = useState<number | null>(null);

  const tools = useMemo(() => toolMap(resolveAnnotationTools(capabilities)), [capabilities]);
  const scene = useMemo(() => buildScene({ solution, trailOrder: trailOrder(trails), tools }), [solution, trails, tools]);
  const selected = useMemo(() => selectedPose(solution, selectedFrameIndex), [solution, selectedFrameIndex]);
  const legend = useMemo(() => trailSegments(trails), [trails]);
  const sceneRef = useRef(scene);
  sceneRef.current = scene;

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    let renderer: SceneRenderer;
    try {
      renderer = new SceneRenderer(host);
    } catch (error) {
      setUnavailable(error instanceof Error ? error.message : 'WebGL is not available');
      return;
    }
    rendererRef.current = renderer;
    renderer.onPick = (frameIndex) => actions.selectFrame(frameIndex);
    renderer.onHover = setHovered;
    window.__pandora3d = {
      screenOf(frameIndex) {
        const p = renderer.screenOf(frameIndex);
        const rect = host.getBoundingClientRect();
        return p ? { x: p.x + rect.left, y: p.y + rect.top } : null;
      },
      poseCount: () => sceneRef.current.poses.count,
    };
    return () => {
      rendererRef.current = null;
      delete window.__pandora3d;
      renderer.dispose();
    };
  }, [actions]);

  useEffect(() => {
    rendererRef.current?.setScene(scene, { showGrid: view.showGrid, showObjects: view.showObjects3d, showTrailPaths: view.showTrailPaths });
  }, [scene, view.showGrid, view.showObjects3d, view.showTrailPaths]);

  useEffect(() => {
    rendererRef.current?.setSelected(selected);
  }, [selected]);

  useEffect(() => {
    if (fitRequest > 0) rendererRef.current?.fit();
  }, [fitRequest]);

  const stale = isSolutionStale(video);
  return (
    <section className="three-view" aria-label="3D view">
      <header className="pane-header">
        <span className="pane-title">3D view</span>
        <span className="muted" data-testid="pose-count">
          {scene.poses.count} pose{scene.poses.count === 1 ? '' : 's'}
        </span>
        <span className="legend">
          {legend.length > 6 ? <span className="muted">{legend.length} trails</span> : null}
          {(legend.length > 6 ? [] : legend).map((t) => (
            <span key={t.trailId} className="trail-chip" title={`Trail ${t.trailId}: frames ${t.startIndex}–${t.endIndex}`}>
              <i style={{ background: t.color }} />
              {t.trailId}
            </span>
          ))}
        </span>
        <button type="button" className="btn btn-small" onClick={() => actions.requestFit('3d')}>
          Reset view
        </button>
      </header>
      <div className="three-host" data-testid="three-host">
        <div className="three-canvas" ref={hostRef} />
        {unavailable ? <div className="canvas-empty">3D view unavailable: {unavailable}</div> : null}
        <div className="three-notes">
          {solution && !scene.solved && scene.poses.count > 0 ? (
            <div className="note">Initial poses only: every trail is in its own frame and scale. Run Solve to place them in the world.</div>
          ) : null}
          {stale ? <div className="note note-warn">Poses are stale: annotations or observations changed since the last solve.</div> : null}
          {scene.solved && solution && solution.gauge_notes.length > 0 ? (
            solution.gauge_notes.length <= 3 ? (
              solution.gauge_notes.map((note) => (
                <div key={note} className="note">
                  {note}
                </div>
              ))
            ) : (
              <details className="note notes-box">
                <summary>{solution.gauge_notes.length} solver notes (what the observations do not determine)</summary>
                <ul>
                  {solution.gauge_notes.map((note) => (
                    <li key={note}>{note}</li>
                  ))}
                </ul>
              </details>
            )
          ) : null}
        </div>
        <div className="three-readout mono">
          {hovered != null ? `frame ${hovered} (click to select)` : selected ? `frame ${selected.frameIndex} · (${selected.position.map((v) => v.toFixed(2)).join(', ')}) m` : scene.poses.count > 0 ? 'selected frame has no pose' : ''}
        </div>
        <div className="three-legend muted">Z up · drag to orbit · right-drag to pan · wheel to zoom · click a dot to select its frame</div>
      </div>
    </section>
  );
}
