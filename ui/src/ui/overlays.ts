// Canvas overlay renderers, one per annotation type. A new annotation type gets one entry here;
// without one the generic renderer (markers joined by a line) is used.
import type { Pixel } from '../core/api-types';

export interface OverlayStyle {
  color: string;
  selected: boolean;
  label?: string;
  /** Draft being drawn (dashed). */
  draft?: boolean;
}

/** `points` are in canvas (screen) coordinates. */
export type OverlayRenderer = (ctx: CanvasRenderingContext2D, points: Pixel[], style: OverlayStyle) => void;

function halo(ctx: CanvasRenderingContext2D, draw: () => void, style: OverlayStyle, width: number): void {
  ctx.save();
  ctx.lineCap = 'round';
  ctx.setLineDash(style.draft ? [6, 4] : []);
  ctx.strokeStyle = style.selected ? '#ffffff' : 'rgba(0,0,0,0.75)';
  ctx.lineWidth = width + (style.selected ? 4 : 2.5);
  draw();
  ctx.strokeStyle = style.color;
  ctx.lineWidth = width;
  draw();
  ctx.restore();
}

function crosshair(ctx: CanvasRenderingContext2D, p: Pixel, style: OverlayStyle, radius = 7): void {
  halo(
    ctx,
    () => {
      ctx.beginPath();
      ctx.arc(p[0], p[1], radius, 0, Math.PI * 2);
      for (const [dx, dy] of [[1, 0], [-1, 0], [0, 1], [0, -1]] as const) {
        ctx.moveTo(p[0] + dx * 2.5, p[1] + dy * 2.5);
        ctx.lineTo(p[0] + dx * (radius + 5), p[1] + dy * (radius + 5));
      }
      ctx.stroke();
    },
    style,
    1.5,
  );
}

function handle(ctx: CanvasRenderingContext2D, p: Pixel, style: OverlayStyle): void {
  halo(
    ctx,
    () => {
      ctx.beginPath();
      ctx.rect(p[0] - 3.5, p[1] - 3.5, 7, 7);
      ctx.stroke();
    },
    { ...style, draft: false },
    1.5,
  );
}

function label(ctx: CanvasRenderingContext2D, anchor: Pixel, style: OverlayStyle): void {
  if (!style.label) return;
  ctx.save();
  ctx.font = '11px ui-sans-serif, system-ui, sans-serif';
  ctx.textBaseline = 'middle';
  const width = ctx.measureText(style.label).width;
  const x = anchor[0] + 12;
  const y = anchor[1] - 12;
  ctx.fillStyle = 'rgba(10,12,16,0.78)';
  ctx.fillRect(x - 3, y - 8, width + 6, 16);
  ctx.fillStyle = style.color;
  ctx.fillText(style.label, x, y);
  ctx.restore();
}

function line(ctx: CanvasRenderingContext2D, points: Pixel[], style: OverlayStyle, width: number): void {
  if (points.length < 2) return;
  halo(
    ctx,
    () => {
      ctx.beginPath();
      points.forEach((p, i) => (i === 0 ? ctx.moveTo(p[0], p[1]) : ctx.lineTo(p[0], p[1])));
      ctx.stroke();
    },
    style,
    width,
  );
}

const generic: OverlayRenderer = (ctx, points, style) => {
  line(ctx, points, style, 1.5);
  points.forEach((p) => handle(ctx, p, style));
  if (points[0]) label(ctx, points[0], style);
};

const renderers: Record<string, OverlayRenderer> = {
  point_feature(ctx, points, style) {
    const p = points[0];
    if (!p) return;
    crosshair(ctx, p, style);
    label(ctx, p, style);
  },
  edge_line(ctx, points, style) {
    line(ctx, points, style, 2);
    points.forEach((p) => handle(ctx, p, style));
    if (points[0]) label(ctx, points[0], style);
  },
  cylinder_silhouette(ctx, points, style) {
    line(ctx, points, style, 2);
    // Round end markers distinguish a silhouette from an edge.
    for (const p of points) {
      halo(
        ctx,
        () => {
          ctx.beginPath();
          ctx.arc(p[0], p[1], 4.5, 0, Math.PI * 2);
          ctx.stroke();
        },
        { ...style, draft: false },
        1.5,
      );
    }
    if (points[0]) label(ctx, points[0], style);
  },
};

export function registerOverlayRenderer(type: string, renderer: OverlayRenderer): void {
  renderers[type] = renderer;
}

export function drawAnnotationOverlay(ctx: CanvasRenderingContext2D, type: string, points: Pixel[], style: OverlayStyle): void {
  (renderers[type] ?? generic)(ctx, points, style);
}

/** Reprojected (solved) feature: dashed polylines, or a diamond for a single point. */
export function drawReprojection(ctx: CanvasRenderingContext2D, polylines: Pixel[][], color: string): void {
  ctx.save();
  ctx.lineCap = 'round';
  for (const pass of [0, 1]) {
    ctx.strokeStyle = pass === 0 ? 'rgba(0,0,0,0.6)' : color;
    ctx.lineWidth = pass === 0 ? 3 : 1.25;
    for (const points of polylines) {
      const first = points[0];
      if (!first) continue;
      ctx.beginPath();
      if (points.length === 1) {
        ctx.setLineDash([]);
        ctx.moveTo(first[0], first[1] - 6);
        ctx.lineTo(first[0] + 6, first[1]);
        ctx.lineTo(first[0], first[1] + 6);
        ctx.lineTo(first[0] - 6, first[1]);
        ctx.closePath();
      } else {
        ctx.setLineDash([7, 5]);
        points.forEach((p, i) => (i === 0 ? ctx.moveTo(p[0], p[1]) : ctx.lineTo(p[0], p[1])));
      }
      ctx.stroke();
    }
  }
  ctx.restore();
}

/** The residual of a point annotation: a line from the click to where the solution puts the feature. */
export function drawResidualLink(ctx: CanvasRenderingContext2D, from: Pixel, to: Pixel, color: string): void {
  ctx.save();
  ctx.strokeStyle = color;
  ctx.lineWidth = 2;
  ctx.setLineDash([]);
  ctx.beginPath();
  ctx.moveTo(from[0], from[1]);
  ctx.lineTo(to[0], to[1]);
  ctx.stroke();
  ctx.restore();
}
