import { useEffect, useState } from 'react';

export interface FrameImage {
  source: CanvasImageSource | null;
  /** Natural size of the loaded picture (a thumbnail is smaller than the frame). */
  width: number;
  height: number;
  kind: 'none' | 'thumb' | 'full';
  frameKey: string | null;
}

const EMPTY: FrameImage = { source: null, width: 0, height: 0, kind: 'none', frameKey: null };

const isBitmap = (source: unknown): source is ImageBitmap => typeof ImageBitmap !== 'undefined' && source instanceof ImageBitmap;

/**
 * The picture to show for a frame: its thumbnail as soon as it is there, replaced by the full
 * frame once `fullUrl` is given (the slider settled) and decoded. Full frames are turned into an
 * ImageBitmap so that panning and zooming a 4K 360° frame only costs a GPU blit per redraw.
 * The previous picture stays on screen until the next one is ready (no flicker while scrubbing).
 */
export function useFrameImage(frameKey: string | null, thumbUrl: string | null, fullUrl: string | null): FrameImage & { loadingFull: boolean; failed: boolean } {
  const [image, setImage] = useState<FrameImage>(EMPTY);
  const [loadingFull, setLoadingFull] = useState(false);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (frameKey == null) setImage(EMPTY);
    setFailed(false);
  }, [frameKey]);

  useEffect(() => {
    if (!thumbUrl || frameKey == null) return;
    let cancelled = false;
    const img = new Image();
    img.decoding = 'async';
    img.onload = () => {
      if (cancelled) return;
      setImage((prev) =>
        prev.kind === 'full' && prev.frameKey === frameKey
          ? prev
          : { source: img, width: img.naturalWidth, height: img.naturalHeight, kind: 'thumb', frameKey },
      );
    };
    img.src = thumbUrl;
    return () => {
      cancelled = true;
      img.onload = null;
    };
  }, [frameKey, thumbUrl]);

  useEffect(() => {
    if (!fullUrl || frameKey == null) return;
    let cancelled = false;
    setLoadingFull(true);
    const img = new Image();
    img.decoding = 'async';
    img.onload = async () => {
      let source: CanvasImageSource = img;
      try {
        if (typeof createImageBitmap === 'function') source = await createImageBitmap(img);
      } catch {
        source = img; // e.g. an SVG without intrinsic size; drawing the element still works
      }
      if (cancelled) {
        if (isBitmap(source)) source.close();
        return;
      }
      setImage({ source, width: img.naturalWidth, height: img.naturalHeight, kind: 'full', frameKey });
      setLoadingFull(false);
    };
    img.onerror = () => {
      if (cancelled) return;
      setLoadingFull(false);
      setFailed(true);
    };
    img.src = fullUrl;
    return () => {
      cancelled = true;
      img.onload = null;
      img.onerror = null;
      img.src = ''; // abort the download of a frame that is no longer wanted
      setLoadingFull(false);
    };
  }, [frameKey, fullUrl]);

  // Free the GPU memory of a replaced full frame.
  useEffect(() => {
    const source = image.source;
    return () => {
      if (isBitmap(source)) source.close();
    };
  }, [image.source]);

  return { ...image, loadingFull, failed };
}
