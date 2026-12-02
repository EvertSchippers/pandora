import { describe, expect, it, vi } from 'vitest';
import { ApiError, UnauthorizedError } from '../core/api-port';
import { HttpApi, TOKEN_STORAGE_KEY, type EventSourceLike, type TokenStorage } from './http-api';

function memoryStorage(initial: Record<string, string> = {}): TokenStorage & { data: Record<string, string> } {
  const data = { ...initial };
  return {
    data,
    getItem: (k) => data[k] ?? null,
    setItem: (k, v) => void (data[k] = v),
    removeItem: (k) => void delete data[k],
  };
}

interface Call {
  url: string;
  init: RequestInit;
}

function setup(respond: (call: Call) => Response = () => new Response('[]', { status: 200 }), storage = memoryStorage()) {
  const calls: Call[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const call = { url: String(input), init: init ?? {} };
    calls.push(call);
    return respond(call);
  });
  const sources: FakeEventSource[] = [];
  const api = new HttpApi({
    fetch: fetchMock as unknown as typeof fetch,
    storage,
    createEventSource: (url) => {
      const source = new FakeEventSource(url);
      sources.push(source);
      return source;
    },
  });
  return { api, calls, sources, storage };
}

class FakeEventSource implements EventSourceLike {
  readyState = 1;
  onerror: ((event: unknown) => void) | null = null;
  closed = false;
  private readonly listeners = new Map<string, ((event: { data?: string }) => void)[]>();
  constructor(readonly url: string) {}
  addEventListener(type: string, listener: (event: { data?: string }) => void): void {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }
  close(): void {
    this.closed = true;
    this.readyState = 2;
  }
  emit(type: string, data: unknown): void {
    for (const listener of this.listeners.get(type) ?? []) listener({ data: JSON.stringify(data) });
  }
}

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const headersOf = (call: Call) => call.init.headers as Record<string, string>;

describe('HttpApi requests (contracts/README.md §2)', () => {
  it('uses the documented methods and paths', async () => {
    const { api, calls } = setup(() => json({}));
    await api.getCapabilities();
    await api.listVideos();
    await api.getVideo('vid');
    await api.createVideo({ file_id: 'vid', camera_model_type: 'pinhole', camera_model_params: { cx: 1, cy: 2, f: 3 }, motion_type: 'handheld', velocity: 'slow' });
    await api.listFrames('vid');
    await api.listTrails('vid');
    await api.getSolution('vid');
    await api.listObjects();
    await api.addAnnotation('obj', { annotation_type: 'point_feature', annotation_params: { frame_id: 'vid:3', pixels: [[1.5, 2.5]], free: true } });
    await api.listAnnotations({ file_id: 'vid', frame_id: 'vid:3' });
    await api.addCameraObservation('vid:3', { yaw: { value: 1, accuracy: 0.1 } });
    await api.listCameraObservations('vid');
    await api.addScaleObservation({ object_a_id: 'a', object_a_offset: [0, 0, 0], object_b_id: 'b', object_b_offset: [0, 0, 0], distance_a_b: 2 });
    await api.listScaleObservations();
    await api.startSolve(['vid']);
    await api.startSolve();
    await api.getSolve('s1');
    expect(calls.map((c) => `${c.init.method} ${c.url}`)).toEqual([
      'GET /api/v1/capabilities',
      'GET /api/v1/videos',
      'GET /api/v1/videos/vid',
      'POST /api/v1/videos',
      'GET /api/v1/videos/vid/frames',
      'GET /api/v1/videos/vid/trails',
      'GET /api/v1/videos/vid/solution',
      'GET /api/v1/objects',
      'POST /api/v1/objects/obj/annotations',
      'GET /api/v1/annotations?file_id=vid&frame_id=vid%3A3',
      'POST /api/v1/frames/vid%3A3/camera-observations',
      'GET /api/v1/camera-observations?file_id=vid',
      'POST /api/v1/scale-observations',
      'GET /api/v1/scale-observations',
      'POST /api/v1/solves',
      'POST /api/v1/solves',
      'GET /api/v1/solves/s1',
    ]);
    expect(JSON.parse(calls[3]!.init.body as string)).toEqual({ file_id: 'vid', camera_model_type: 'pinhole', camera_model_params: { cx: 1, cy: 2, f: 3 }, motion_type: 'handheld', velocity: 'slow' });
    expect(JSON.parse(calls[8]!.init.body as string)).toEqual({ annotation_type: 'point_feature', annotation_params: { frame_id: 'vid:3', pixels: [[1.5, 2.5]], free: true } });
    expect(JSON.parse(calls[14]!.init.body as string)).toEqual({ file_ids: ['vid'] });
    expect(JSON.parse(calls[15]!.init.body as string)).toEqual({});
    expect(headersOf(calls[3]!)['Content-Type']).toBe('application/json');
  });

  it('handles 204 on deletes', async () => {
    const { api, calls } = setup(() => new Response(null, { status: 204 }));
    await expect(api.deleteVideo('vid')).resolves.toBeUndefined();
    await api.deleteObject('obj');
    await api.deleteAnnotation('a1');
    await api.deleteCameraObservation('c1');
    await api.deleteScaleObservation('s1');
    expect(calls.map((c) => `${c.init.method} ${c.url}`)).toEqual([
      'DELETE /api/v1/videos/vid', 'DELETE /api/v1/objects/obj', 'DELETE /api/v1/annotations/a1',
      'DELETE /api/v1/camera-observations/c1', 'DELETE /api/v1/scale-observations/s1',
    ]);
  });

  it('turns {"detail": ...} errors into ApiError and 401 into UnauthorizedError', async () => {
    const conflict = setup(() => json({ detail: 'video exists' }, 409));
    await expect(conflict.api.getVideo('x')).rejects.toMatchObject({ name: 'ApiError', status: 409, message: 'video exists' });
    const unauthorized = setup(() => json({ detail: 'Invalid token' }, 401));
    await expect(unauthorized.api.listVideos()).rejects.toBeInstanceOf(UnauthorizedError);
    const plain = setup(() => new Response('upstream down', { status: 502 }));
    await expect(plain.api.listVideos()).rejects.toMatchObject({ status: 502, message: 'upstream down' });
    const offline = setup(() => {
      throw new TypeError('Failed to fetch');
    });
    await expect(offline.api.listVideos()).rejects.toBeInstanceOf(ApiError);
  });

  it('honours a custom base URL', async () => {
    const calls: string[] = [];
    const api = new HttpApi({ baseUrl: 'https://host/api/v1/', storage: null, fetch: (async (input: RequestInfo | URL) => (calls.push(String(input)), json([]))) as typeof fetch });
    await api.listVideos();
    expect(calls).toEqual(['https://host/api/v1/videos']);
    expect(api.frameUrl('v:1')).toBe('https://host/api/v1/frames/v%3A1');
  });
});

describe('HttpApi authentication', () => {
  it('sends no credentials without a token', async () => {
    const { api, calls } = setup();
    await api.listVideos();
    expect(headersOf(calls[0]!).Authorization).toBeUndefined();
    expect(api.thumbnailUrl('vid:1')).toBe('/api/v1/thumbnails/vid%3A1');
  });

  it('keeps the token in storage, sends it as a bearer header and as access_token on browser-loaded URLs', async () => {
    const { api, calls, storage, sources } = setup();
    api.setAuthToken('s3cret/+');
    expect(storage.data[TOKEN_STORAGE_KEY]).toBe('s3cret/+');
    await api.listVideos();
    expect(headersOf(calls[0]!).Authorization).toBe('Bearer s3cret/+');
    expect(calls[0]!.url).toBe('/api/v1/videos'); // never in the URL of fetch calls
    expect(api.thumbnailUrl('vid:1')).toBe('/api/v1/thumbnails/vid%3A1?access_token=s3cret%2F%2B');
    expect(api.frameUrl('vid:1')).toBe('/api/v1/frames/vid%3A1?access_token=s3cret%2F%2B');
    expect(api.posesUrl('vid', 'blender')).toBe('/api/v1/videos/vid/poses?format=blender&access_token=s3cret%2F%2B');
    api.subscribeProgress('vid', { onEvent: () => {} });
    expect(sources[0]!.url).toBe('/api/v1/videos/vid/progress?access_token=s3cret%2F%2B');
    api.setAuthToken(null);
    expect(storage.data[TOKEN_STORAGE_KEY]).toBeUndefined();
  });

  it('picks up a stored token on start', async () => {
    const { api, calls } = setup(undefined, memoryStorage({ [TOKEN_STORAGE_KEY]: 'remembered' }));
    await api.listVideos();
    expect(headersOf(calls[0]!).Authorization).toBe('Bearer remembered');
  });
});

describe('HttpApi upload', () => {
  it('PUTs the raw bytes with X-Filename and reports progress', async () => {
    const upload = vi.fn(async (_url: string, _content: Blob, _headers: Record<string, string>, onProgress?: (f: number) => void) => {
      onProgress?.(0.5);
      return { status: 202, body: JSON.stringify({ file_id: 'vid', status: 'processing' }) };
    });
    const api = new HttpApi({ storage: memoryStorage({ [TOKEN_STORAGE_KEY]: 'tok' }), upload, fetch: vi.fn() as unknown as typeof fetch });
    const onProgress = vi.fn();
    const blob = new Blob(['video-bytes']);
    const video = await api.uploadVideoContent('vid', blob, { filename: 'tür 1.mp4', onProgress });
    expect(video).toMatchObject({ file_id: 'vid', status: 'processing' });
    expect(onProgress).toHaveBeenCalledWith(0.5);
    const [url, content, headers] = upload.mock.calls[0]!;
    expect(url).toBe('/api/v1/videos/vid/content');
    expect(content).toBe(blob);
    expect(headers).toEqual({ 'Content-Type': 'application/octet-stream', Authorization: 'Bearer tok', 'X-Filename': 't%C3%BCr%201.mp4' });
  });

  it('maps upload failures', async () => {
    const api = new HttpApi({ storage: null, upload: async () => ({ status: 401, body: '{"detail":"nope"}' }), fetch: vi.fn() as unknown as typeof fetch });
    await expect(api.uploadVideoContent('vid', new Blob([]))).rejects.toBeInstanceOf(UnauthorizedError);
  });
});

describe('HttpApi event streams', () => {
  it('progress: forwards events and closes after done (so EventSource does not reconnect)', () => {
    const { api, sources } = setup();
    const onEvent = vi.fn();
    const onEnd = vi.fn();
    api.subscribeProgress('vid', { onEvent, onEnd });
    const source = sources[0]!;
    expect(source.url).toBe('/api/v1/videos/vid/progress');
    source.emit('progress', { stage: 'decode', fraction: 0.3, eta_seconds: 12, message: '' });
    expect(onEvent).toHaveBeenLastCalledWith({ stage: 'decode', fraction: 0.3, eta_seconds: 12, message: '' });
    expect(source.closed).toBe(false);
    source.emit('progress', { stage: 'done', fraction: 1, eta_seconds: 0, message: '' });
    expect(source.closed).toBe(true);
    expect(onEnd).toHaveBeenCalledOnce();
    source.emit('progress', { stage: 'done', fraction: 1, eta_seconds: 0, message: '' });
    expect(onEvent).toHaveBeenCalledTimes(2);
  });

  it('thumbnails: live events until the "end" event', () => {
    const { api, sources } = setup();
    const onEvent = vi.fn();
    const onEnd = vi.fn();
    api.subscribeThumbnails('vid', { onEvent, onEnd });
    const source = sources[0]!;
    expect(source.url).toBe('/api/v1/videos/vid/thumbnails');
    source.emit('thumbnail', { frame_id: 'vid:0', index: 0, url: '/api/v1/thumbnails/vid:0' });
    source.emit('thumbnail', { frame_id: 'vid:1', index: 1, url: '/api/v1/thumbnails/vid:1' });
    expect(onEvent).toHaveBeenCalledTimes(2);
    source.emit('end', {});
    expect(source.closed).toBe(true);
    expect(onEnd).toHaveBeenCalledOnce();
  });

  it('solve: ends after done or failed', () => {
    const { api, sources } = setup();
    const onEnd = vi.fn();
    api.subscribeSolve('s1', { onEvent: () => {}, onEnd });
    expect(sources[0]!.url).toBe('/api/v1/solves/s1/events');
    sources[0]!.emit('solve', { solve_id: 's1', status: 'running' });
    expect(onEnd).not.toHaveBeenCalled();
    sources[0]!.emit('solve', { solve_id: 's1', status: 'failed' });
    expect(onEnd).toHaveBeenCalledOnce();
  });

  it('reports a stream the browser gave up on, but not transient reconnects', () => {
    const { api, sources } = setup();
    const onError = vi.fn();
    api.subscribeThumbnails('vid', { onEvent: () => {}, onError });
    const source = sources[0]!;
    source.readyState = 0; // CONNECTING: the browser is retrying
    source.onerror?.({});
    expect(onError).not.toHaveBeenCalled();
    source.readyState = 2; // CLOSED: e.g. HTTP 401
    source.onerror?.({});
    expect(onError).toHaveBeenCalledOnce();
  });

  it('unsubscribe closes the stream and silences it', () => {
    const { api, sources } = setup();
    const onEvent = vi.fn();
    const unsubscribe = api.subscribeThumbnails('vid', { onEvent });
    unsubscribe();
    expect(sources[0]!.closed).toBe(true);
    sources[0]!.emit('thumbnail', { frame_id: 'vid:0', index: 0, url: '' });
    expect(onEvent).not.toHaveBeenCalled();
  });
});
