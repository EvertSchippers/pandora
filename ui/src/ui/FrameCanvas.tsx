import { useCallback, useEffect, useMemo, useRef } from 'react';
import { hitTestAnnotations } from '../core/annotation-request';
import { resolveAnnotationTools } from '../core/annotation-tools';
import type { Pixel } from '../core/api-types';
import { ANNOTATION_COLOR, DRAFT_COLOR, REPROJECTION_COLOR, RESIDUAL_COLORS, residualSeverity } from '../core/colors';
import { reprojectFeatures } from '../core/reprojection';
import { annotationsForFrame, cameraModelOf, currentVideo, residualsByRef, toolMap } from '../core/selectors';
import { fitView, imageToScreen, panBy, screenToImage, zoomAt, type Size, type ViewTransform } from '../core/viewport';
import { useActions, useAppState, useSettled } from './context';
import { drawAnnotationOverlay, drawReprojection, drawResidualLink } from './overlays';
import { useFrameImage } from './useFrameImage';

/** The full frame is requested once the selection has not changed for this long. */
export const SETTLE_MS = 180;
const LOUPE_SIZE = 168;
const CLICK_SLOP_PX = 4;

export function FrameCanvas() {
  const actions = useActions();
  const video = useAppState(currentVideo);
  const fileId = useAppState((s) => s.currentFileId);
  const frameIndex = useAppState((s) => s.selectedFrameIndex);
  const frameIds = useAppState((s) => s.frameIds);
  const allAnnotations = useAppState((s) => s.annotations);
  const draft = useAppState((s) => s.draft);
  const toolType = useAppState((s) => s.toolType);
  const solution = useAppState((s) => s.solution);
  const view = useAppState((s) => s.view);
  const selectedAnnotationId = useAppState((s) => s.selectedAnnotationId);
  const capabilities = useAppState((s) => s.capabilities);
  const fitRequest = useAppState((s) => s.fitFrameRequest);

  const frameId = frameIds[frameIndex] ?? null;
  const settledIndex = useSettled(frameIndex, SETTLE_MS);
  const thumbUrl = useMemo(() => (frameId == null ? null : actions.thumbnailUrl(frameIndex)), [actions, frameId, frameIndex]);
  const wantFull = frameId != null && settledIndex === frameIndex;
  const fullUrl = useMemo(() => (wantFull ? actions.frameUrl(frameIndex) : null), [actions, wantFull, frameIndex]);
  const image = useFrameImage(frameId, thumbUrl, fullUrl);

  const tools = useMemo(() => toolMap(resolveAnnotationTools(capabilities)), [capabilities]);
  const tool = toolType ? tools.get(toolType) : undefined;
  const model = useMemo(() => cameraModelOf(video), [video]);
  const annotations = useMemo(() => annotationsForFrame(allAnnotations, frameId), [allAnnotations, frameId]);
  const residuals = useMemo(() => residualsByRef(solution?.solve_id != null ? solution.residuals : []), [solution]);
  const reprojected = useMemo(
    () => (view.showReprojections ? reprojectFeatures(solution, frameIndex, model, tools) : []),
    [view.showReprojections, solution, frameIndex, model, tools],
  );

  // The frame's coordinate system is the full-resolution video, whatever picture is on screen.
  const imageWidth = video?.width ?? (image.kind !== 'none' ? image.width : 0);
  const imageHeight = video?.height ?? (image.kind !== 'none' ? image.height : 0);
  const canPlace = !!video && video.width != null && video.height != null;

  const containerRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const loupeRef = useRef<HTMLCanvasElement>(null);
  const statusRef = useRef<HTMLSpanElement>(null);
  const viewRef = useRef<ViewTransform>({ scale: 1, tx: 0, ty: 0 });
  const sizeRef = useRef<Size>({ width: 0, height: 0 });
  const autoFit = useRef(true);
  const cursor = useRef<{ x: number; y: number } | null>(null);
  const rafId = useRef(0);

  const latest = useRef({ image, imageWidth, imageHeight, annotations, draft, tool, view, selectedAnnotationId, residuals, reprojected, solved: solution?.solve_id != null });
  latest.current = { image, imageWidth, imageHeight, annotations, draft, tool, view, selectedAnnotationId, residuals, reprojected, solved: solution?.solve_id != null };

  const drawLoupe = useCallback(() => {
    const loupe = loupeRef.current;
    const { image: img, imageWidth: W, imageHeight: H, view: options } = latest.current;
    if (!loupe) return;
    const at = cursor.current;
    const show = options.showLoupe && !!at && !!img.source && W > 0;
    loupe.style.display = show ? 'block' : 'none';
    if (!show || !at || !img.source) return;
    // Keep the loupe out from under the cursor.
    const nearRight = at.x > sizeRef.current.width - LOUPE_SIZE - 24 && at.y < LOUPE_SIZE + 24;
    loupe.classList.toggle('loupe-left', nearRight);
    const ctx = loupe.getContext('2d');
    if (!ctx) return;
    const v = viewRef.current;
    const magnification = Math.min(32, Math.max(4, v.scale * 4));
    const span = LOUPE_SIZE / magnification; // image pixels shown
    const [u, vv] = screenToImage(v, at.x, at.y);
    const kx = img.width / W;
    const ky = img.height / H;
    ctx.fillStyle = '#0b0d11';
    ctx.fillRect(0, 0, LOUPE_SIZE, LOUPE_SIZE);
    ctx.imageSmoothingEnabled = false;
    ctx.drawImage(img.source, (u - span / 2) * kx, (vv - span / 2) * ky, span * kx, span * ky, 0, 0, LOUPE_SIZE, LOUPE_SIZE);
    const c = LOUPE_SIZE / 2;
    for (const [color, width] of [['rgba(0,0,0,0.8)', 3], ['#ffe14a', 1]] as const) {
      ctx.strokeStyle = color;
      ctx.lineWidth = width;
      ctx.beginPath();
      ctx.moveTo(0, c); ctx.lineTo(c - 6, c);
      ctx.moveTo(c + 6, c); ctx.lineTo(LOUPE_SIZE, c);
      ctx.moveTo(c, 0); ctx.lineTo(c, c - 6);
      ctx.moveTo(c, c + 6); ctx.lineTo(c, LOUPE_SIZE);
      ctx.stroke();
    }
  }, []);

  const updateStatus = useCallback(() => {
    const el = statusRef.current;
    if (!el) return;
    const { imageWidth: W, imageHeight: H } = latest.current;
    const at = cursor.current;
    const zoom = `${Math.round(viewRef.current.scale * 100)}%`;
    if (!at || W <= 0) {
      el.textContent = zoom;
      return;
    }
    const [u, v] = screenToImage(viewRef.current, at.x, at.y);
    const inside = u >= 0 && v >= 0 && u <= W && v <= H;
    el.textContent = inside ? `u ${u.toFixed(2)}  v ${v.toFixed(2)} px · ${zoom}` : zoom;
  }, []);

  const draw = useCallback(() => {
    rafId.current = 0;
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext('2d');
    if (!canvas || !ctx) return;
    const { width: cw, height: ch } = sizeRef.current;
    const dpr = window.devicePixelRatio || 1;
    const pw = Math.max(1, Math.round(cw * dpr));
    const ph = Math.max(1, Math.round(ch * dpr));
    if (canvas.width !== pw || canvas.height !== ph) {
      canvas.width = pw;
      canvas.height = ph;
    }
    const state = latest.current;
    const v = viewRef.current;
    const W = state.imageWidth;
    const H = state.imageHeight;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = '#0b0d11';
    ctx.fillRect(0, 0, cw, ch);

    if (state.image.source && W > 0 && H > 0) {
      // Only the visible part of the frame is drawn.
      const x0 = Math.min(W, Math.max(0, -v.tx / v.scale));
      const y0 = Math.min(H, Math.max(0, -v.ty / v.scale));
      const x1 = Math.min(W, Math.max(0, (cw - v.tx) / v.scale));
      const y1 = Math.min(H, Math.max(0, (ch - v.ty) / v.scale));
      if (x1 > x0 && y1 > y0) {
        const kx = state.image.width / W;
        const ky = state.image.height / H;
        ctx.imageSmoothingEnabled = v.scale / kx < 3; // show real pixels when zoomed far in
        ctx.imageSmoothingQuality = 'low';
        ctx.drawImage(state.image.source, x0 * kx, y0 * ky, (x1 - x0) * kx, (y1 - y0) * ky, x0 * v.scale + v.tx, y0 * v.scale + v.ty, (x1 - x0) * v.scale, (y1 - y0) * v.scale);
      }
      ctx.strokeStyle = 'rgba(255,255,255,0.18)';
      ctx.lineWidth = 1;
      ctx.strokeRect(v.tx - 0.5, v.ty - 0.5, W * v.scale + 1, H * v.scale + 1);
    }

    const toScreen = (p: Pixel) => imageToScreen(v, p);
    const reprojectionOf = new Map(state.reprojected.map((r) => [`${r.objectId}/${r.featureId}`, r]));
    if (state.view.showReprojections) {
      for (const r of state.reprojected) drawReprojection(ctx, r.polylines.map((line) => line.map(toScreen)), REPROJECTION_COLOR);
    }
    if (state.view.showAnnotations) {
      for (const annotation of state.annotations) {
        const chi2 = state.residuals.get(annotation.annotation_id);
        const color = state.solved && chi2 !== undefined ? RESIDUAL_COLORS[residualSeverity(chi2)] : ANNOTATION_COLOR;
        const points = annotation.pixels.map(toScreen);
        const target = reprojectionOf.get(`${annotation.object_id}/${annotation.feature_id}`)?.polylines[0];
        if (state.view.showReprojections && annotation.pixels.length === 1 && target?.length === 1 && points[0] && target[0]) {
          drawResidualLink(ctx, points[0], toScreen(target[0]), color);
        }
        drawAnnotationOverlay(ctx, annotation.annotation_type, points, {
          color,
          selected: annotation.annotation_id === state.selectedAnnotationId,
          label: `${annotation.object_id} / ${annotation.feature_id}`,
        });
      }
    }
    if (state.draft) {
      const points = state.draft.pixels.map(toScreen);
      const at = cursor.current;
      if (state.draft.stage === 'placing' && at) points.push([at.x, at.y]);
      drawAnnotationOverlay(ctx, state.draft.type, points, { color: DRAFT_COLOR, selected: false, draft: true });
    }
    drawLoupe();
    updateStatus();
  }, [drawLoupe, updateStatus]);

  const requestDraw = useCallback(() => {
    if (!rafId.current) rafId.current = requestAnimationFrame(draw);
  }, [draw]);

  const fit = useCallback(() => {
    const { imageWidth: W, imageHeight: H } = latest.current;
    viewRef.current = fitView({ width: W, height: H }, sizeRef.current);
    autoFit.current = true;
    requestDraw();
  }, [requestDraw]);

  // Follow the size of the pane.
  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;
    const measure = () => {
      const rect = container.getBoundingClientRect();
      sizeRef.current = { width: rect.width, height: rect.height };
      if (autoFit.current) fit();
      else requestDraw();
    };
    measure();
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(measure);
    observer.observe(container);
    return () => observer.disconnect();
  }, [fit, requestDraw]);

  // A new video (or a frame size that became known) starts fitted; View → Fit frame refits.
  useEffect(() => {
    fit();
  }, [fit, fileId, imageWidth, imageHeight, fitRequest]);

  // Any state change repaints (one canvas draw per animation frame at most).
  useEffect(() => {
    requestDraw();
  });
  useEffect(() => () => cancelAnimationFrame(rafId.current), []);

  // Wheel zoom about the cursor (needs a non-passive listener to stop the page from scrolling).
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      const { imageWidth: W, imageHeight: H } = latest.current;
      if (W <= 0) return;
      const rect = canvas.getBoundingClientRect();
      const factor = Math.exp(-event.deltaY * (event.ctrlKey ? 0.01 : 0.0015));
      viewRef.current = zoomAt(viewRef.current, event.clientX - rect.left, event.clientY - rect.top, factor, { width: W, height: H }, sizeRef.current);
      autoFit.current = false;
      requestDraw();
    };
    canvas.addEventListener('wheel', onWheel, { passive: false });
    return () => canvas.removeEventListener('wheel', onWheel);
  }, [requestDraw]);

  const localPoint = (clientX: number, clientY: number) => {
    const rect = canvasRef.current?.getBoundingClientRect();
    return { x: clientX - (rect?.left ?? 0), y: clientY - (rect?.top ?? 0) };
  };

  const handleClick = (clientX: number, clientY: number) => {
    const at = localPoint(clientX, clientY);
    const pixel = screenToImage(viewRef.current, at.x, at.y);
    const { imageWidth: W, imageHeight: H } = latest.current;
    if (toolType) {
      if (!canPlace) {
        actions.notify('info', 'The frame size is not known yet; wait for the video to be probed.');
        return;
      }
      if (pixel[0] < 0 || pixel[1] < 0 || pixel[0] > W || pixel[1] > H) return;
      actions.addDraftPoint(pixel);
    } else {
      const hit = hitTestAnnotations(latest.current.annotations, pixel, 10 / viewRef.current.scale);
      actions.selectAnnotation(hit?.annotation_id ?? null);
    }
  };

  const onMouseDown = (event: React.MouseEvent) => {
    if (event.button > 2) return;
    event.preventDefault();
    if (document.activeElement instanceof HTMLElement && document.activeElement !== document.body) document.activeElement.blur();
    const button = event.button;
    const start = { x: event.clientX, y: event.clientY };
    let last = start;
    let moved = false;
    const move = (e: MouseEvent) => {
      if (!moved && Math.hypot(e.clientX - start.x, e.clientY - start.y) > CLICK_SLOP_PX) moved = true;
      if (moved) {
        const { imageWidth: W, imageHeight: H } = latest.current;
        viewRef.current = panBy(viewRef.current, e.clientX - last.x, e.clientY - last.y, { width: W, height: H }, sizeRef.current);
        autoFit.current = false;
        containerRef.current?.classList.add('panning');
        requestDraw();
      }
      last = { x: e.clientX, y: e.clientY };
    };
    const up = (e: MouseEvent) => {
      window.removeEventListener('mousemove', move);
      window.removeEventListener('mouseup', up);
      containerRef.current?.classList.remove('panning');
      if (!moved && button === 0) handleClick(e.clientX, e.clientY);
    };
    window.addEventListener('mousemove', move);
    window.addEventListener('mouseup', up);
  };

  const onMouseMove = (event: React.MouseEvent) => {
    cursor.current = localPoint(event.clientX, event.clientY);
    if (latest.current.draft?.stage === 'placing') requestDraw();
    else {
      drawLoupe();
      updateStatus();
    }
  };

  const onMouseLeave = () => {
    cursor.current = null;
    requestDraw();
  };

  const hint = draft?.stage === 'details'
    ? 'Fill in the annotation details in the side panel (Enter saves, Esc cancels)'
    : tool
      ? `${tool.label}: ${tool.clickHints[draft?.pixels.length ?? 0] ?? ''} · Esc cancels`
      : 'Drag to pan · wheel to zoom · double-click to fit · click an annotation to select it';

  return (
    <div
      className={`frame-canvas${toolType ? ' tool-active' : ''}`}
      ref={containerRef}
      data-testid="frame-canvas"
      data-image-kind={image.kind}
      data-image-frame={image.frameKey ?? ''}
      data-tool={toolType ?? 'navigate'}
    >
      <canvas
        ref={canvasRef}
        aria-label="Frame"
        onMouseDown={onMouseDown}
        onMouseMove={onMouseMove}
        onMouseLeave={onMouseLeave}
        onDoubleClick={() => {
          if (!toolType) fit();
        }}
        onContextMenu={(e) => e.preventDefault()}
      />
      <canvas ref={loupeRef} className="loupe" width={LOUPE_SIZE} height={LOUPE_SIZE} aria-hidden="true" />
      {frameId == null ? (
        <div className="canvas-empty">{video ? (video.status === 'failed' ? `Processing failed: ${video.error ?? 'unknown error'}` : 'Waiting for the first frames…') : 'No video selected'}</div>
      ) : null}
      <div className="canvas-status">
        <span className="canvas-hint">{hint}</span>
        <span className="canvas-chips">
          {image.failed ? <span className="chip chip-bad">frame failed to load</span> : null}
          {frameId != null ? (
            <span className={`chip${image.kind === 'full' && image.frameKey === frameId ? ' chip-ok' : ''}`} data-testid="image-kind">
              {image.kind === 'full' && image.frameKey === frameId ? 'full frame' : image.loadingFull ? 'loading frame…' : 'thumbnail'}
            </span>
          ) : null}
          <span className="chip mono" ref={statusRef} />
        </span>
      </div>
    </div>
  );
}
