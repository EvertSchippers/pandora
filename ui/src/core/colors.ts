// Colours shared by the frame browser and the 3D view (hex strings; the UI layers convert as needed).

const TRAIL_PALETTE = ['#4cc9f0', '#f8961e', '#90be6d', '#f72585', '#b5a1ff', '#f9c74f', '#43aa8b', '#ff7b7b'];
export const NO_TRAIL_COLOR = '#8a93a3';

/** Stable colour for the n-th trail of a video. */
export function trailColor(trailOrdinal: number): string {
  if (trailOrdinal < 0) return NO_TRAIL_COLOR;
  return TRAIL_PALETTE[trailOrdinal % TRAIL_PALETTE.length] ?? NO_TRAIL_COLOR;
}

export function hexToRgb(hex: string): [number, number, number] {
  const n = Number.parseInt(hex.replace('#', ''), 16);
  return [((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255];
}

export type ResidualSeverity = 'ok' | 'warn' | 'bad';
/** chi2 thresholds: within ~2σ is fine, beyond ~4σ the annotation is probably wrong. */
export const RESIDUAL_WARN_CHI2 = 4;
export const RESIDUAL_BAD_CHI2 = 16;

export function residualSeverity(chi2: number): ResidualSeverity {
  if (!(chi2 > RESIDUAL_WARN_CHI2)) return 'ok';
  return chi2 > RESIDUAL_BAD_CHI2 ? 'bad' : 'warn';
}

export const RESIDUAL_COLORS: Record<ResidualSeverity, string> = { ok: '#5dd879', warn: '#ffb020', bad: '#ff4d5e' };
export const ANNOTATION_COLOR = '#35d0ff';
export const REPROJECTION_COLOR = '#ff5cf4';
export const DRAFT_COLOR = '#ffe14a';
