// ApiPort over HTTP (fetch + Server-Sent Events) for contracts/README.md §2.
// Auth: bearer token kept in localStorage, sent as a header on fetch calls and as the
// `access_token` query parameter on URLs that the browser loads itself (<img>, EventSource, downloads).
import { ApiError, UnauthorizedError, type ApiPort, type StreamHandlers, type Unsubscribe, type UploadOptions } from '../core/api-port';
import type {
  Annotation, AnnotationCreate, AnnotationFilter, CameraObservation, CameraObservationIn, Capabilities, FrameInfo,
  Health, ObjectInfo, PoseExportFormat, Progress, ScaleObservation, ScaleObservationIn, Solve, ThumbnailEvent, Trail,
  UploadStatus, Video, VideoCreate, VideoSolution,
} from '../core/api-types';

export const TOKEN_STORAGE_KEY = 'pandora.apiToken';

export interface TokenStorage {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

/** The subset of EventSource that is used (injectable for tests). */
export interface EventSourceLike {
  readyState: number;
  addEventListener(type: string, listener: (event: { data?: string }) => void): void;
  close(): void;
  onerror: ((event: unknown) => void) | null;
}

export interface HttpApiOptions {
  /** e.g. "/api/v1" (default) or "https://host/api/v1". */
  baseUrl?: string;
  fetch?: typeof fetch;
  storage?: TokenStorage | null;
  createEventSource?: (url: string) => EventSourceLike;
  /** Upload implementation; the default uses XMLHttpRequest to report progress. */
  upload?: (url: string, content: Blob, headers: Record<string, string>, onProgress?: (fraction: number) => void) => Promise<{ status: number; body: string }>;
  /** Files larger than this are uploaded in resumable chunks of this size (default 16 MiB). */
  uploadChunkBytes?: number;
  /** How often a failed chunk is retried before the upload fails (default 6). */
  uploadRetries?: number;
  /** Wait between retries (injectable for tests). */
  sleep?: (ms: number) => Promise<void>;
}

export const DEFAULT_UPLOAD_CHUNK_BYTES = 16 * 1024 * 1024;
/** Statuses after which a chunk is worth retrying: timeouts, gateway errors, and a lost position (409). */
const RETRYABLE_UPLOAD_STATUS = new Set([0, 408, 409, 425, 429, 500, 502, 503, 504]);

const EVENT_SOURCE_CLOSED = 2;

function safeStorage(): TokenStorage | null {
  try {
    return typeof localStorage === 'undefined' ? null : localStorage;
  } catch {
    return null;
  }
}

function xhrUpload(url: string, content: Blob, headers: Record<string, string>, onProgress?: (fraction: number) => void): Promise<{ status: number; body: string }> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('PUT', url);
    for (const [name, value] of Object.entries(headers)) xhr.setRequestHeader(name, value);
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && event.total > 0) onProgress?.(event.loaded / event.total);
    };
    xhr.onload = () => resolve({ status: xhr.status, body: xhr.responseText });
    xhr.onerror = () => reject(new ApiError('Network error during upload', 0));
    xhr.onabort = () => reject(new ApiError('Upload aborted', 0));
    xhr.send(content);
  });
}

function detailOf(body: string, fallback: string): string {
  try {
    const parsed: unknown = JSON.parse(body);
    if (parsed && typeof parsed === 'object' && 'detail' in parsed) {
      const detail = (parsed as { detail: unknown }).detail;
      return typeof detail === 'string' ? detail : JSON.stringify(detail);
    }
  } catch {
    // not JSON
  }
  return body.trim() ? body.trim().slice(0, 300) : fallback;
}

export class HttpApi implements ApiPort {
  private readonly baseUrl: string;
  private readonly fetchImpl: typeof fetch;
  private readonly storage: TokenStorage | null;
  private readonly createEventSource: (url: string) => EventSourceLike;
  private readonly uploadImpl: NonNullable<HttpApiOptions['upload']>;
  private readonly uploadChunkBytes: number;
  private readonly uploadRetries: number;
  private readonly sleep: (ms: number) => Promise<void>;
  private token: string | null;

  constructor(options: HttpApiOptions = {}) {
    this.baseUrl = (options.baseUrl ?? '/api/v1').replace(/\/+$/, '');
    this.fetchImpl = options.fetch ?? ((input, init) => fetch(input, init));
    this.storage = options.storage === undefined ? safeStorage() : options.storage;
    this.createEventSource = options.createEventSource ?? ((url) => new EventSource(url) as unknown as EventSourceLike);
    this.uploadImpl = options.upload ?? xhrUpload;
    this.uploadChunkBytes = Math.max(1, options.uploadChunkBytes ?? DEFAULT_UPLOAD_CHUNK_BYTES);
    this.uploadRetries = options.uploadRetries ?? 6;
    this.sleep = options.sleep ?? ((ms) => new Promise((resolve) => setTimeout(resolve, ms)));
    let stored: string | null;
    try {
      stored = this.storage?.getItem(TOKEN_STORAGE_KEY) ?? null;
    } catch {
      stored = null;
    }
    this.token = stored;
  }

  setAuthToken(token: string | null): void {
    this.token = token;
    try {
      if (token) this.storage?.setItem(TOKEN_STORAGE_KEY, token);
      else this.storage?.removeItem(TOKEN_STORAGE_KEY);
    } catch {
      // storage unavailable: the token lives for this page only
    }
  }

  // ---------------------------------------------------------------- helpers

  private url(path: string, query: Record<string, string | undefined> = {}, withToken = false): string {
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(query)) if (value !== undefined && value !== '') params.set(key, value);
    if (withToken && this.token) params.set('access_token', this.token);
    const text = params.toString();
    return `${this.baseUrl}${path}${text ? `?${text}` : ''}`;
  }

  private authHeaders(): Record<string, string> {
    return this.token ? { Authorization: `Bearer ${this.token}` } : {};
  }

  private fail(status: number, body: string, statusText = ''): never {
    const message = detailOf(body, statusText || `HTTP ${status}`);
    if (status === 401) throw new UnauthorizedError(message);
    throw new ApiError(message, status);
  }

  private async request<T>(method: string, path: string, options: { query?: Record<string, string | undefined>; body?: unknown } = {}): Promise<T> {
    const headers: Record<string, string> = { Accept: 'application/json', ...this.authHeaders() };
    const init: RequestInit = { method, headers };
    if (options.body !== undefined) {
      headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(options.body);
    }
    let response: Response;
    try {
      response = await this.fetchImpl(this.url(path, options.query), init);
    } catch (error) {
      throw new ApiError(error instanceof Error ? error.message : 'Network error', 0);
    }
    if (!response.ok) this.fail(response.status, await response.text().catch(() => ''), response.statusText);
    if (response.status === 204) return undefined as T;
    const text = await response.text();
    return (text ? JSON.parse(text) : undefined) as T;
  }

  /**
   * Server-Sent Events. `terminal` tells whether an event is the last one: the stream is then closed
   * from this side, because an EventSource would otherwise reconnect when the server hangs up.
   */
  private stream<T>(path: string, eventName: string, handlers: StreamHandlers<T>, terminal: (data: T) => boolean, endEvent?: string): Unsubscribe {
    let closed = false;
    const source = this.createEventSource(this.url(path, {}, true));
    const close = () => {
      if (closed) return;
      closed = true;
      source.close();
    };
    source.addEventListener(eventName, (event) => {
      if (closed || typeof event.data !== 'string') return;
      let data: T;
      try {
        data = JSON.parse(event.data) as T;
      } catch {
        return;
      }
      handlers.onEvent(data);
      if (terminal(data)) {
        close();
        handlers.onEnd?.();
      }
    });
    if (endEvent) {
      source.addEventListener(endEvent, () => {
        if (closed) return;
        close();
        handlers.onEnd?.();
      });
    }
    source.onerror = () => {
      // Transient network errors: EventSource reconnects by itself (readyState CONNECTING).
      if (closed || source.readyState !== EVENT_SOURCE_CLOSED) return;
      close();
      handlers.onError?.(new ApiError(`Event stream ${path} closed`, 0));
    };
    return close;
  }

  private static id(value: string): string {
    return encodeURIComponent(value);
  }

  // ---------------------------------------------------------------- ApiPort

  getCapabilities(): Promise<Capabilities> {
    return this.request('GET', '/capabilities');
  }

  getHealth(): Promise<Health> {
    return this.request('GET', '/healthz');
  }

  listVideos(): Promise<Video[]> {
    return this.request('GET', '/videos');
  }

  getVideo(fileId: string): Promise<Video> {
    return this.request('GET', `/videos/${HttpApi.id(fileId)}`);
  }

  createVideo(input: VideoCreate): Promise<Video> {
    return this.request('POST', '/videos', { body: input });
  }

  async uploadVideoContent(fileId: string, content: Blob, options: UploadOptions = {}): Promise<Video> {
    const headers: Record<string, string> = { 'Content-Type': 'application/octet-stream', ...this.authHeaders() };
    // Header values must be ISO-8859-1: the name travels percent-encoded (UTF-8), the server decodes it.
    if (options.filename) headers['X-Filename'] = encodeURIComponent(options.filename);
    if (content.size > this.uploadChunkBytes) return this.uploadInChunks(fileId, content, headers, options.onProgress);
    const result = await this.uploadImpl(this.url(`/videos/${HttpApi.id(fileId)}/content`), content, headers, options.onProgress);
    if (result.status < 200 || result.status >= 300) this.fail(result.status, result.body);
    return JSON.parse(result.body) as Video;
  }

  /**
   * Large files go up in chunks that the server appends in order. A chunk that fails (connection
   * lost, proxy timeout) is retried from wherever the server says it got to, so a multi-gigabyte
   * upload survives a flaky connection instead of starting over.
   */
  private async uploadInChunks(fileId: string, content: Blob, headers: Record<string, string>, onProgress?: (fraction: number) => void): Promise<Video> {
    const path = `/videos/${HttpApi.id(fileId)}/content/chunks`;
    const size = content.size;
    let offset = 0;
    let failures = 0;
    for (;;) {
      const end = Math.min(size, offset + this.uploadChunkBytes);
      const last = end >= size;
      const start = offset;
      let status = 0;
      let body: string;
      try {
        const result = await this.uploadImpl(
          this.url(path, { offset: String(start), last: last ? 'true' : undefined }),
          content.slice(start, end),
          headers,
          (fraction) => onProgress?.((start + fraction * (end - start)) / size),
        );
        status = result.status;
        body = result.body;
      } catch (error) {
        if (!(error instanceof ApiError) || error.status !== 0) throw error;
        body = error.message;
      }
      if (status >= 200 && status < 300) {
        failures = 0;
        const reply = JSON.parse(body) as UploadStatus;
        if (reply.video) {
          onProgress?.(1);
          return reply.video;
        }
        offset = last ? end : reply.received;
        continue;
      }
      if (!RETRYABLE_UPLOAD_STATUS.has(status) || failures >= this.uploadRetries) {
        if (status === 0) throw new ApiError(body || 'Network error during upload', 0);
        this.fail(status, body);
      }
      failures += 1;
      await this.sleep(Math.min(30_000, 500 * 2 ** failures));
      // Ask the server where it is. "Already has content" means the final chunk did arrive and
      // only its answer was lost.
      try {
        offset = Math.min(size, (await this.request<UploadStatus>('GET', path)).received);
      } catch (error) {
        if (error instanceof ApiError && error.status === 409) {
          onProgress?.(1);
          return this.getVideo(fileId);
        }
        if (error instanceof UnauthorizedError || (error instanceof ApiError && error.status === 404)) throw error;
        // still unreachable: the next attempt (and its failure count) decides
      }
    }
  }

  deleteVideo(fileId: string): Promise<void> {
    return this.request('DELETE', `/videos/${HttpApi.id(fileId)}`);
  }

  subscribeProgress(fileId: string, handlers: StreamHandlers<Progress>): Unsubscribe {
    return this.stream(`/videos/${HttpApi.id(fileId)}/progress`, 'progress', handlers, (p) => p.stage === 'done' || p.stage === 'failed');
  }

  subscribeThumbnails(fileId: string, handlers: StreamHandlers<ThumbnailEvent>): Unsubscribe {
    return this.stream(`/videos/${HttpApi.id(fileId)}/thumbnails`, 'thumbnail', handlers, () => false, 'end');
  }

  listFrames(fileId: string): Promise<FrameInfo[]> {
    return this.request('GET', `/videos/${HttpApi.id(fileId)}/frames`);
  }

  listTrails(fileId: string): Promise<Trail[]> {
    return this.request('GET', `/videos/${HttpApi.id(fileId)}/trails`);
  }

  getSolution(fileId: string): Promise<VideoSolution> {
    return this.request('GET', `/videos/${HttpApi.id(fileId)}/solution`);
  }

  thumbnailUrl(frameId: string): string {
    return this.url(`/thumbnails/${HttpApi.id(frameId)}`, {}, true);
  }

  frameUrl(frameId: string): string {
    return this.url(`/frames/${HttpApi.id(frameId)}`, {}, true);
  }

  posesUrl(fileId: string, format: PoseExportFormat): string {
    return this.url(`/videos/${HttpApi.id(fileId)}/poses`, { format }, true);
  }

  listObjects(): Promise<ObjectInfo[]> {
    return this.request('GET', '/objects');
  }

  deleteObject(objectId: string): Promise<void> {
    return this.request('DELETE', `/objects/${HttpApi.id(objectId)}`);
  }

  addAnnotation(objectId: string, body: AnnotationCreate): Promise<Annotation> {
    return this.request('POST', `/objects/${HttpApi.id(objectId)}/annotations`, { body });
  }

  listAnnotations(filter: AnnotationFilter = {}): Promise<Annotation[]> {
    return this.request('GET', '/annotations', { query: { file_id: filter.file_id, frame_id: filter.frame_id, object_id: filter.object_id } });
  }

  deleteAnnotation(annotationId: string): Promise<void> {
    return this.request('DELETE', `/annotations/${HttpApi.id(annotationId)}`);
  }

  addCameraObservation(frameId: string, body: CameraObservationIn): Promise<CameraObservation> {
    return this.request('POST', `/frames/${HttpApi.id(frameId)}/camera-observations`, { body });
  }

  listCameraObservations(fileId?: string): Promise<CameraObservation[]> {
    return this.request('GET', '/camera-observations', { query: { file_id: fileId } });
  }

  deleteCameraObservation(observationId: string): Promise<void> {
    return this.request('DELETE', `/camera-observations/${HttpApi.id(observationId)}`);
  }

  addScaleObservation(body: ScaleObservationIn): Promise<ScaleObservation> {
    return this.request('POST', '/scale-observations', { body });
  }

  listScaleObservations(): Promise<ScaleObservation[]> {
    return this.request('GET', '/scale-observations');
  }

  deleteScaleObservation(observationId: string): Promise<void> {
    return this.request('DELETE', `/scale-observations/${HttpApi.id(observationId)}`);
  }

  startSolve(fileIds?: string[]): Promise<Solve> {
    return this.request('POST', '/solves', { body: fileIds ? { file_ids: fileIds } : {} });
  }

  getSolve(solveId: string): Promise<Solve> {
    return this.request('GET', `/solves/${HttpApi.id(solveId)}`);
  }

  subscribeSolve(solveId: string, handlers: StreamHandlers<Solve>): Unsubscribe {
    return this.stream(`/solves/${HttpApi.id(solveId)}/events`, 'solve', handlers, (s) => s.status === 'done' || s.status === 'failed');
  }
}
