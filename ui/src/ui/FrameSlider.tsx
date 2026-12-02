import { useMemo, useRef, useState } from 'react';
import { annotatedFrameIndices, currentVideo, trailAt, trailSegments } from '../core/selectors';
import { formatTimestamp } from '../core/units';
import { useActions, useAppState } from './context';

/**
 * Frame slider. The track spans the whole video (once its length is known); only the part for which
 * thumbnails have arrived can be selected, so the range grows live while the video is processed.
 * Trails are drawn as coloured bands with a tick at every boundary.
 */
export function FrameSlider() {
  const actions = useActions();
  const video = useAppState(currentVideo);
  const selected = useAppState((s) => s.selectedFrameIndex);
  const available = useAppState((s) => s.framesAvailable);
  const trails = useAppState((s) => s.trails);
  const annotations = useAppState((s) => s.annotations);
  const cameraObservations = useAppState((s) => s.cameraObservations);
  const frameIds = useAppState((s) => s.frameIds);
  const frames = useAppState((s) => s.frames);

  const trackRef = useRef<HTMLDivElement>(null);
  const [hover, setHover] = useState<{ index: number; x: number } | null>(null);

  const total = Math.max(video?.frame_count ?? 0, available, 1);
  const last = Math.max(1, total - 1);
  const percent = (index: number) => `${(Math.min(index, last) / last) * 100}%`;
  const segments = useMemo(() => trailSegments(trails), [trails]);
  const marked = useMemo(() => annotatedFrameIndices({ annotations, cameraObservations, frameIds }), [annotations, cameraObservations, frameIds]);
  const trail = useMemo(() => trailAt(trails, selected), [trails, selected]);
  const disabled = available === 0;

  const indexAt = (clientX: number): number => {
    const rect = trackRef.current?.getBoundingClientRect();
    if (!rect || rect.width <= 0) return 0;
    const fraction = Math.min(1, Math.max(0, (clientX - rect.left) / rect.width));
    return Math.min(Math.max(0, available - 1), Math.round(fraction * last));
  };

  const onMouseDown = (event: React.MouseEvent) => {
    if (event.button !== 0 || disabled) return;
    event.preventDefault();
    trackRef.current?.focus();
    actions.selectFrame(indexAt(event.clientX));
    const move = (e: MouseEvent) => actions.selectFrame(indexAt(e.clientX));
    const up = () => {
      window.removeEventListener('mousemove', move);
      window.removeEventListener('mouseup', up);
    };
    window.addEventListener('mousemove', move);
    window.addEventListener('mouseup', up);
  };

  const hoverUrl = hover ? actions.thumbnailUrl(hover.index) : null;
  const timestamp = frames[selected]?.timestamp ?? (video?.fps ? selected / video.fps : null);

  return (
    <div className="slider">
      <button type="button" className="btn btn-icon" aria-label="Previous frame" title="Previous frame (←)" disabled={disabled || selected <= 0} onClick={() => actions.stepFrame(-1)}>
        ‹
      </button>
      <div
        className={`slider-track${disabled ? ' disabled' : ''}`}
        ref={trackRef}
        role="slider"
        tabIndex={0}
        aria-label="Frame"
        aria-valuemin={0}
        aria-valuemax={Math.max(0, available - 1)}
        aria-valuenow={selected}
        aria-valuetext={`Frame ${selected}`}
        aria-disabled={disabled}
        data-testid="frame-slider"
        onMouseDown={onMouseDown}
        onMouseMove={(e) => {
          if (disabled) return;
          const rect = e.currentTarget.getBoundingClientRect();
          setHover({ index: indexAt(e.clientX), x: Math.min(Math.max(e.clientX - rect.left, 96), Math.max(96, rect.width - 96)) });
        }}
        onMouseLeave={() => setHover(null)}
      >
        <div className="slider-rail" />
        <div className="slider-available" style={{ width: available > 0 ? percent(available - 1) : 0 }} />
        {segments.map((segment) => (
          <div
            key={segment.trailId}
            className="slider-trail"
            title={`Trail ${segment.trailId}: frames ${segment.startIndex}–${segment.endIndex}`}
            style={{ left: percent(segment.startIndex), width: `calc(${percent(segment.endIndex)} - ${percent(segment.startIndex)})`, background: segment.color }}
          />
        ))}
        {segments.slice(1).map((segment) => (
          <div key={`b-${segment.trailId}`} className="slider-boundary" data-testid="trail-boundary" title={`Trail boundary at frame ${segment.startIndex}`} style={{ left: percent(segment.startIndex) }} />
        ))}
        {marked.map((index) => (
          <div key={`m-${index}`} className="slider-mark" title={`Annotated frame ${index}`} style={{ left: percent(index) }} />
        ))}
        {!disabled ? <div className="slider-handle" style={{ left: percent(selected) }} /> : null}
        {hover && hoverUrl ? (
          <div className="slider-preview" style={{ left: hover.x }}>
            <img src={hoverUrl} alt="" draggable={false} />
            <span>{hover.index}</span>
          </div>
        ) : null}
      </div>
      <button type="button" className="btn btn-icon" aria-label="Next frame" title="Next frame (→)" disabled={disabled || selected >= available - 1} onClick={() => actions.stepFrame(1)}>
        ›
      </button>
      <div className="slider-readout" data-testid="frame-readout">
        <span className="mono">
          {disabled ? '–' : selected} / {Math.max(0, total - 1)}
        </span>
        {timestamp != null ? <span className="muted mono">{formatTimestamp(timestamp)}</span> : null}
        {trail ? (
          <span className="trail-chip" title={`Trail ${trail.trailId}`}>
            <i style={{ background: trail.color }} />
            {trail.trailId}
          </span>
        ) : null}
      </div>
    </div>
  );
}
