import { currentVideo, isProcessing } from '../core/selectors';
import { formatEta } from '../core/units';
import { useActions, useAppState } from './context';
import { FrameCanvas } from './FrameCanvas';
import { FrameSlider } from './FrameSlider';
import { Inspector } from './Inspector';

export function VideoSelect({ id }: { id?: string }) {
  const actions = useActions();
  const videos = useAppState((s) => s.videos);
  const currentFileId = useAppState((s) => s.currentFileId);
  return (
    <select
      id={id}
      className="input video-select"
      aria-label="Video"
      value={currentFileId ?? ''}
      disabled={videos.length === 0}
      onChange={(e) => void actions.selectVideo(e.target.value || null)}
    >
      {videos.length === 0 ? <option value="">No videos yet</option> : null}
      {videos.map((v) => (
        <option key={v.file_id} value={v.file_id}>
          {v.file_id}
          {v.status === 'ready' ? '' : ` (${v.status})`}
        </option>
      ))}
    </select>
  );
}

function ProcessingStatus() {
  const video = useAppState(currentVideo);
  const progress = useAppState((s) => s.progress);
  const available = useAppState((s) => s.framesAvailable);
  if (!video) return null;
  if (video.status === 'failed') {
    return (
      <div className="processing failed" role="status">
        Processing failed{video.error ? `: ${video.error}` : ''}
      </div>
    );
  }
  if (!isProcessing(video)) return null;
  const fraction = progress?.fraction ?? 0;
  const eta = formatEta(progress?.eta_seconds);
  return (
    <div className="processing" role="status" data-testid="processing-status">
      <span className="processing-stage">{progress ? progress.stage : video.status}</span>
      <div className="progress" role="progressbar" aria-label="Processing progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(fraction * 100)}>
        <div className="progress-bar" style={{ width: `${fraction * 100}%` }} />
      </div>
      <span className="mono">{Math.round(fraction * 100)}%</span>
      <span className="muted">
        {eta ? `about ${eta} remaining` : 'estimating time…'}
        {video.frame_count ? ` · ${available}/${video.frame_count} frames` : ''}
      </span>
    </div>
  );
}

/** Left pane: video picker, processing status, the frame with its overlays, the slider and the inspector. */
export function FrameBrowser() {
  const video = useAppState(currentVideo);
  return (
    <section className="frame-browser" aria-label="Frame browser">
      <header className="pane-header">
        <label htmlFor="video-select" className="pane-title">
          Video
        </label>
        <VideoSelect id="video-select" />
        {video ? (
          <span className="muted video-meta">
            {video.camera_model_type.replace(/_/g, ' ')}
            {video.width && video.height ? ` · ${video.width}×${video.height}` : ''}
            {video.fps ? ` · ${Number(video.fps.toFixed(2))} fps` : ''}
            {` · ${video.motion_type.replace(/_/g, ' ')} · ${video.velocity}`}
          </span>
        ) : null}
        <ProcessingStatus />
      </header>
      <div className="frame-body">
        <div className="frame-main">
          <FrameCanvas />
          <FrameSlider />
        </div>
        <Inspector />
      </div>
    </section>
  );
}
