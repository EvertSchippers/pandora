import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { FakeApi, type FakeApiOptions } from '../adapters/fake-api';
import { createApp, type App as CoreApp } from '../core/app';
import { App } from './App';

let api: FakeApi;
let core: CoreApp;

async function renderApp(options: FakeApiOptions = {}) {
  api = new FakeApi({ tickMs: 10, solveDurationMs: 60, processingSpeed: 40, uploadFrameCount: 30, ...options });
  core = createApp(api, { thumbnailBatchMs: 0, solvePollMs: 30 });
  render(<App app={core} demo />);
  await act(async () => {
    await core.actions.init();
  });
  return userEvent.setup();
}

/** A click on the frame canvas at the given position (jsdom has no layout: 1 screen px = 1 image px). */
function clickFrame(x: number, y: number) {
  const canvas = screen.getByLabelText('Frame', { selector: 'canvas' });
  fireEvent.mouseDown(canvas, { button: 0, clientX: x, clientY: y });
  fireEvent.mouseUp(window, { button: 0, clientX: x, clientY: y });
}

const slider = () => screen.getByRole('slider', { name: 'Frame' });
const state = () => core.store.getState();

beforeEach(() => {
  // three.js reports the missing WebGL context of jsdom; the component shows a fallback instead.
  vi.spyOn(console, 'error').mockImplementation(() => {});
  vi.spyOn(console, 'warn').mockImplementation(() => {});
});
afterEach(() => {
  core?.actions.dispose();
  api?.dispose();
  vi.restoreAllMocks();
});

describe('ribbon', () => {
  it('builds the annotate and observation menus from GET /capabilities', async () => {
    await renderApp({ extraAnnotationTypes: [{ type: 'plane_patch', pixel_count: 3, geometry_fields: ['normal', 'distance'] }] });
    const annotate = screen.getByRole('group', { name: 'Annotate' });
    expect(within(annotate).getAllByRole('button').map((b) => b.textContent)).toEqual(['Select', 'Point', 'Edge line', 'Cylinder', 'Plane patch']);
    const observations = screen.getByRole('group', { name: 'Observations' });
    expect(within(observations).getAllByRole('button').map((b) => b.textContent)).toEqual(['Camera…', 'Scale…']);
    expect(screen.getByText('demo')).toBeInTheDocument();
  });

  it('a server-only annotation type is usable without any UI change', async () => {
    const user = await renderApp({ extraAnnotationTypes: [{ type: 'plane_patch', pixel_count: 3, geometry_fields: ['normal', 'distance'] }] });
    await user.click(screen.getByRole('button', { name: 'Plane patch' }));
    clickFrame(10, 10);
    clickFrame(50, 10);
    expect(screen.queryByRole('form', { name: 'Annotation details' })).not.toBeInTheDocument();
    clickFrame(30, 40);
    const form = await screen.findByRole('form', { name: 'Annotation details' });
    await user.click(within(form).getByLabelText('Estimate the geometry (free)'));
    expect(within(form).getByRole('group', { name: 'Normal' })).toBeInTheDocument();
    expect(within(form).getByLabelText('Distance')).toBeInTheDocument();
  });

  it('toggles tools and shows the active one', async () => {
    const user = await renderApp();
    const point = screen.getByRole('button', { name: 'Point' });
    expect(screen.getByRole('button', { name: 'Select' })).toHaveAttribute('aria-pressed', 'true');
    await user.click(point);
    expect(point).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('frame-canvas')).toHaveAttribute('data-tool', 'point_feature');
    await user.click(point);
    expect(screen.getByRole('button', { name: 'Select' })).toHaveAttribute('aria-pressed', 'true');
  });

  it('view toggles change the core state', async () => {
    const user = await renderApp();
    await user.click(screen.getByLabelText('Loupe'));
    expect(state().view.showLoupe).toBe(false);
    await user.click(screen.getByRole('button', { name: 'Fit frame' }));
    expect(state().fitFrameRequest).toBe(1);
  });
});

describe('frame browser', () => {
  it('picks the video from the drop-down', async () => {
    const user = await renderApp();
    const select = screen.getAllByLabelText('Video')[0] as HTMLSelectElement;
    expect(select.value).toBe('demo-walk');
    expect(within(select).getAllByRole('option').map((o) => o.textContent)).toEqual(['demo-walk', 'demo-orbit']);
    expect(await screen.findByText('360 poses')).toBeInTheDocument();
    await user.selectOptions(select, 'demo-orbit');
    expect(await screen.findByText('2400 poses')).toBeInTheDocument();
    expect(screen.getByText(/pinhole · 1920×1080/)).toBeInTheDocument();
    expect(slider()).toHaveAttribute('aria-valuemax', '2399');
  });

  it('steps frames with the buttons and the arrow keys; both panes follow the one selection', async () => {
    const user = await renderApp();
    expect(slider()).toHaveAttribute('aria-valuenow', '0');
    expect(screen.getByRole('button', { name: 'Previous frame' })).toBeDisabled();
    await user.click(screen.getByRole('button', { name: 'Next frame' }));
    expect(slider()).toHaveAttribute('aria-valuenow', '1');
    await user.keyboard('{ArrowRight}{ArrowRight}');
    expect(slider()).toHaveAttribute('aria-valuenow', '3');
    await user.keyboard('{Shift>}{ArrowRight}{/Shift}');
    expect(slider()).toHaveAttribute('aria-valuenow', '13');
    await user.keyboard('{ArrowLeft}');
    expect(screen.getByTestId('frame-readout')).toHaveTextContent('12 / 359');
    expect(screen.getByText(/^frame 12 ·/)).toBeInTheDocument(); // the 3D view reads the same selection
    await user.keyboard('{End}');
    expect(slider()).toHaveAttribute('aria-valuenow', '359');
    expect(screen.getByTestId('frame-readout')).toHaveTextContent('demo-walk-t1');
  });

  it('scrubs by dragging on the slider track and marks trail boundaries', async () => {
    await renderApp();
    const track = slider();
    track.getBoundingClientRect = () => ({ left: 100, top: 0, width: 359, height: 28, right: 459, bottom: 28, x: 100, y: 0, toJSON: () => ({}) });
    fireEvent.mouseDown(track, { button: 0, clientX: 150 });
    expect(state().selectedFrameIndex).toBe(50);
    fireEvent.mouseMove(window, { clientX: 300 });
    expect(state().selectedFrameIndex).toBe(200);
    fireEvent.mouseUp(window, { clientX: 300 });
    fireEvent.mouseMove(window, { clientX: 400 });
    expect(state().selectedFrameIndex).toBe(200);
    const boundaries = screen.getAllByTestId('trail-boundary');
    expect(boundaries).toHaveLength(1);
    expect(Number.parseFloat(boundaries[0]!.style.left)).toBeCloseTo((216 / 359) * 100, 3); // trail 2 starts at frame 216
  });

  it('shows the thumbnail first and asks for the full frame once the selection settles', async () => {
    const thumb = vi.spyOn(FakeApi.prototype, 'thumbnailUrl');
    const full = vi.spyOn(FakeApi.prototype, 'frameUrl');
    const user = await renderApp();
    await user.keyboard('{ArrowRight}{ArrowRight}{ArrowRight}');
    expect(thumb).toHaveBeenCalledWith('demo-walk:3');
    expect(full).not.toHaveBeenCalledWith('demo-walk:1');
    expect(full).not.toHaveBeenCalledWith('demo-walk:3');
    await waitFor(() => expect(full).toHaveBeenCalledWith('demo-walk:3'));
    expect(full).not.toHaveBeenCalledWith('demo-walk:2');
  });
});

describe('annotating', () => {
  it('point: one click, pick the object, save; the annotation is listed and can be deleted', async () => {
    const user = await renderApp();
    const addAnnotation = vi.spyOn(api, 'addAnnotation');
    await user.click(screen.getByRole('button', { name: 'Point' }));
    clickFrame(120.5, 80.25);
    const form = await screen.findByRole('form', { name: 'Annotation details' });
    expect(form).toHaveTextContent('(120.50, 80.25)');
    const object = within(form).getByLabelText('Object');
    await user.clear(object);
    await user.type(object, 'gate');
    expect(form).toHaveTextContent('new object');
    await user.click(within(form).getByRole('button', { name: 'Save annotation' }));
    await waitFor(() => expect(screen.queryByRole('form', { name: 'Annotation details' })).not.toBeInTheDocument());
    expect(addAnnotation).toHaveBeenCalledWith('gate', {
      annotation_type: 'point_feature',
      annotation_params: { frame_id: 'demo-walk:0', pixels: [[120.5, 80.25]], sigma_px: 2, free: true },
    });
    const list = screen.getByRole('list', { name: 'Annotations on this frame' });
    expect(within(list).getByText('gate')).toBeInTheDocument();
    expect(within(screen.getByRole('list', { name: 'Objects' })).getByText('gate')).toBeInTheDocument();

    await user.click(within(list).getByRole('button', { name: /Delete annotation gate/ }));
    await waitFor(() => expect(within(list).queryByText('gate')).not.toBeInTheDocument());
  });

  it('edge line: two clicks, known geometry in metres, reuse of the feature afterwards', async () => {
    const user = await renderApp();
    const addAnnotation = vi.spyOn(api, 'addAnnotation');
    await user.click(screen.getByRole('button', { name: 'Edge line' }));
    clickFrame(200, 100);
    expect(screen.queryByRole('form', { name: 'Annotation details' })).not.toBeInTheDocument();
    expect(state().draft?.stage).toBe('placing');
    clickFrame(210, 300);
    let form = await screen.findByRole('form', { name: 'Annotation details' });
    await user.clear(within(form).getByLabelText('Object'));
    await user.type(within(form).getByLabelText('Object'), 'shed');
    await user.type(within(form).getByLabelText('Feature id'), 'back-corner');
    await user.click(within(form).getByLabelText('Estimate the geometry (free)'));
    const px = within(form).getByLabelText('Point on line x');
    await user.clear(px);
    await user.type(px, '3');
    await user.click(within(form).getByRole('button', { name: 'Save annotation' }));
    await waitFor(() => expect(addAnnotation).toHaveBeenCalledTimes(1));
    expect(addAnnotation.mock.calls[0]![1].annotation_params).toEqual({
      frame_id: 'demo-walk:0', pixels: [[200, 100], [210, 300]], sigma_px: 2, feature_id: 'back-corner',
      geometry: { point: [3, 0, 0], direction: [0, 0, 1] },
    });

    // The tool stays active: sight the same feature again in another frame.
    await waitFor(() => expect(state().draft).toBeNull());
    await user.keyboard('{ArrowRight}');
    clickFrame(220, 100);
    clickFrame(230, 300);
    form = await screen.findByRole('form', { name: 'Annotation details' });
    expect(within(form).getByLabelText('Object')).toHaveValue('shed'); // remembered
    await user.selectOptions(within(form).getByLabelText('Feature'), 'back-corner');
    expect(within(form).queryByLabelText('Estimate the geometry (free)')).not.toBeInTheDocument();
    await user.click(within(form).getByRole('button', { name: 'Save annotation' }));
    await waitFor(() => expect(addAnnotation).toHaveBeenCalledTimes(2));
    expect(addAnnotation.mock.calls[1]![1].annotation_params).toEqual({ frame_id: 'demo-walk:1', pixels: [[220, 100], [230, 300]], sigma_px: 2, feature_id: 'back-corner' });
  });

  it('shows validation errors and keeps the form open', async () => {
    const user = await renderApp();
    await user.click(screen.getByRole('button', { name: 'Point' }));
    clickFrame(10, 10);
    const form = await screen.findByRole('form', { name: 'Annotation details' });
    await user.clear(within(form).getByLabelText('Object'));
    await user.type(within(form).getByLabelText('Object'), 'not valid!');
    await user.click(within(form).getByRole('button', { name: 'Save annotation' }));
    expect(await within(form).findByText('Use 1-64 letters, digits, _ or -')).toBeInTheDocument();
    expect(state().annotations.some((a) => a.object_id.includes('not valid'))).toBe(false);
  });

  it('Esc cancels the draft, then the tool', async () => {
    const user = await renderApp();
    await user.click(screen.getByRole('button', { name: 'Cylinder' }));
    clickFrame(10, 10);
    expect(state().draft?.pixels).toHaveLength(1);
    await user.keyboard('{Escape}');
    expect(state().draft).toBeNull();
    expect(state().toolType).toBe('cylinder_silhouette');
    await user.keyboard('{Escape}');
    expect(state().toolType).toBeNull();
    // Esc inside the details form cancels the draft as well.
    await user.click(screen.getByRole('button', { name: 'Point' }));
    clickFrame(10, 10);
    await user.type(await screen.findByLabelText('Object'), '{Escape}');
    expect(state().draft).toBeNull();
  });

  it('dragging on the frame pans instead of placing a point', async () => {
    const user = await renderApp();
    await user.click(screen.getByRole('button', { name: 'Point' }));
    const canvas = screen.getByLabelText('Frame', { selector: 'canvas' });
    fireEvent.mouseDown(canvas, { button: 0, clientX: 100, clientY: 100 });
    fireEvent.mouseMove(window, { clientX: 140, clientY: 130 });
    fireEvent.mouseUp(window, { clientX: 140, clientY: 130 });
    expect(state().draft).toBeNull();
  });

  it('selects an existing annotation by clicking it and deletes it with the Delete key', async () => {
    const user = await renderApp();
    act(() => core.actions.selectFrame(40));
    const target = state().annotations.find((a) => a.frame_id === 'demo-walk:40' && a.feature_id === 'sm-base')!;
    clickFrame(target.pixels[0]![0] + 2, target.pixels[0]![1] - 1);
    expect(state().selectedAnnotationId).toBe(target.annotation_id);
    const list = screen.getByRole('list', { name: 'Annotations on this frame' });
    expect(within(list).getAllByRole('listitem').filter((li) => li.classList.contains('selected'))).toHaveLength(1);
    await user.keyboard('{Delete}');
    await waitFor(() => expect(state().annotations.some((a) => a.annotation_id === target.annotation_id)).toBe(false));
  });

  it('deletes an object after confirmation', async () => {
    const user = await renderApp();
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
    await user.click(screen.getByRole('button', { name: 'Delete object lamp-post' }));
    expect(confirm).toHaveBeenCalled();
    await waitFor(() => expect(within(screen.getByRole('list', { name: 'Objects' })).queryByText('lamp-post')).not.toBeInTheDocument());
  });
});

describe('observations', () => {
  it('camera observation: degrees in the dialog, radians on the wire', async () => {
    const user = await renderApp();
    const addCameraObservation = vi.spyOn(api, 'addCameraObservation');
    await user.keyboard('{ArrowRight}');
    await user.click(screen.getByRole('button', { name: 'Camera…' }));
    const dialog = screen.getByRole('dialog', { name: 'Camera observation · frame 1' });
    await user.click(within(dialog).getByRole('button', { name: 'Add observation' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Enable at least one');

    await user.click(within(dialog).getByLabelText(/^Yaw \(heading/));
    const yaw = within(dialog).getByLabelText('Yaw');
    await user.clear(yaw);
    await user.type(yaw, '45');
    const accuracy = within(dialog).getByLabelText('Yaw accuracy');
    await user.clear(accuracy);
    await user.type(accuracy, '0.5');
    await user.click(within(dialog).getByLabelText('Tilt (pitch and roll)'));
    await user.click(within(dialog).getByRole('button', { name: 'Add observation' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());

    const [frameId, body] = addCameraObservation.mock.calls[0]!;
    expect(frameId).toBe('demo-walk:1');
    expect(body.yaw!.value).toBeCloseTo(Math.PI / 4);
    expect(body.yaw!.accuracy).toBeCloseTo((0.5 * Math.PI) / 180);
    expect(body.tilt).toEqual({ pitch: 0, roll: 0, accuracy: Math.PI / 180 });
    expect(body.position).toBeUndefined();
    expect(await screen.findByText(/yaw 45\.0° ±0\.5°/)).toBeInTheDocument(); // shown back in degrees
  });

  it('scale observation between two object points', async () => {
    const user = await renderApp();
    const addScaleObservation = vi.spyOn(api, 'addScaleObservation');
    await user.click(screen.getByRole('button', { name: 'Scale…' }));
    const dialog = screen.getByRole('dialog', { name: 'Scale observation' });
    await user.selectOptions(within(dialog).getByLabelText('Object B'), 'shed');
    const distance = within(dialog).getByLabelText('Distance A–B');
    await user.clear(distance);
    await user.type(distance, '6.5');
    await user.click(within(dialog).getByRole('button', { name: 'Add observation' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(addScaleObservation).toHaveBeenCalledWith({ object_a_id: 'survey-marker', object_a_offset: [0, 0, 0], object_b_id: 'shed', object_b_offset: [0, 0, 0], distance_a_b: 6.5, accuracy: 0.01 });
    const list = screen.getByRole('list', { name: 'Scale observations' });
    expect(within(list).getByText('survey-marker ↔ shed')).toBeInTheDocument();
    await user.click(within(list).getByRole('button', { name: 'Delete scale observation' }));
    await waitFor(() => expect(within(list).queryByText('survey-marker ↔ shed')).not.toBeInTheDocument());
  });
});

describe('solve', () => {
  it('shows progress, then up-to-date poses with residuals; a later change makes them stale', async () => {
    const user = await renderApp({ solveDurationMs: 150 });
    const status = screen.getByTestId('solve-status');
    expect(status).toHaveTextContent('Not solved yet');
    await user.click(screen.getByRole('button', { name: 'Solve' }));
    expect(await screen.findByRole('progressbar', { name: 'Solve progress' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Solving…' })).toBeDisabled();
    await waitFor(() => expect(status).toHaveTextContent('Poses up to date'));
    expect(screen.queryByText(/Initial poses only/)).not.toBeInTheDocument();
    expect(screen.getByText('scale is arbitrary: no scale or position observation')).toBeInTheDocument();

    // Frame 180 carries the sloppy annotation: its residual is flagged.
    act(() => core.actions.selectFrame(180));
    const list = screen.getByRole('list', { name: 'Annotations on this frame' });
    const severities = within(list).getAllByTitle(/^chi² =/).map((el) => el.getAttribute('data-severity'));
    expect(severities.sort()).toEqual(['bad', 'ok']);

    await user.click(within(list).getAllByRole('button', { name: /Delete annotation/ })[0]!);
    await waitFor(() => expect(status).toHaveTextContent('Poses are stale'));
    expect(screen.getByText(/Poses are stale: annotations or observations changed/)).toBeInTheDocument();
  });
});

describe('upload', () => {
  it('uploads with camera model, parameters, motion type and velocity; then shows processing with the time remaining', async () => {
    const user = await renderApp({ processingSpeed: 8 });
    const createVideo = vi.spyOn(api, 'createVideo');
    const upload = vi.spyOn(api, 'uploadVideoContent');
    await user.click(screen.getByRole('button', { name: 'Upload video…' }));
    const dialog = screen.getByRole('dialog', { name: 'Upload video' });
    await user.click(within(dialog).getByRole('button', { name: 'Upload' }));
    expect(within(dialog).getByText('Choose a video file')).toBeInTheDocument();

    const file = new File(['bytes'], 'Site visit 3.mp4', { type: 'video/mp4' });
    await user.upload(within(dialog).getByLabelText('Video file'), file);
    expect(within(dialog).getByLabelText('Video id')).toHaveValue('Site-visit-3');
    await user.selectOptions(within(dialog).getByLabelText('Camera model'), 'pinhole');
    await user.type(within(dialog).getByLabelText('Camera parameter cx'), '960');
    await user.type(within(dialog).getByLabelText('Camera parameter cy'), '540');
    await user.click(within(dialog).getByRole('button', { name: 'Upload' }));
    expect(within(dialog).getByText('Enter a number (pixels)')).toBeInTheDocument(); // f is missing
    await user.type(within(dialog).getByLabelText('Camera parameter f'), '1100.5');
    await user.selectOptions(within(dialog).getByLabelText('Motion type'), 'handheld');
    await user.selectOptions(within(dialog).getByLabelText('Velocity'), 'timelapse');
    await user.click(within(dialog).getByRole('button', { name: 'Upload' }));

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(createVideo).toHaveBeenCalledWith({ file_id: 'Site-visit-3', camera_model_type: 'pinhole', camera_model_params: { cx: 960, cy: 540, f: 1100.5 }, motion_type: 'handheld', velocity: 'timelapse' });
    expect(upload.mock.calls[0]![0]).toBe('Site-visit-3');
    expect(upload.mock.calls[0]![1]).toBe(file);
    expect(upload.mock.calls[0]![2]).toMatchObject({ filename: 'Site visit 3.mp4' });

    const processing = await screen.findByTestId('processing-status');
    await waitFor(() => expect(processing).toHaveTextContent(/about \d+ s remaining/));
    expect(within(processing).getByRole('progressbar', { name: 'Processing progress' })).toBeInTheDocument();
    // The slider range grows while frames arrive...
    await waitFor(() => {
      const max = Number(slider().getAttribute('aria-valuemax'));
      expect(max).toBeGreaterThan(0);
      expect(max).toBeLessThan(29);
    });
    // ...and processing ends with all frames, trails and poses.
    await waitFor(() => expect(screen.queryByTestId('processing-status')).not.toBeInTheDocument(), { timeout: 5000 });
    expect(slider()).toHaveAttribute('aria-valuemax', '29');
    expect(await screen.findByText('30 poses')).toBeInTheDocument();
    expect(screen.getAllByTestId('trail-boundary')).toHaveLength(1);
  });
});

describe('authentication', () => {
  it('prompts for the token on 401 and loads once it is right', async () => {
    const user = await renderApp({ requireToken: 'open-sesame' });
    const dialog = await screen.findByRole('dialog', { name: 'API token required' });
    await user.type(within(dialog).getByLabelText('API token'), 'wrong');
    await user.click(within(dialog).getByRole('button', { name: 'Continue' }));
    await waitFor(() => expect(within(screen.getByRole('dialog', { name: 'API token required' })).getByRole('button', { name: 'Continue' })).toBeEnabled());
    const input = within(screen.getByRole('dialog', { name: 'API token required' })).getByLabelText('API token');
    await user.clear(input);
    await user.type(input, 'open-sesame');
    await user.click(screen.getByRole('button', { name: 'Continue' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(await screen.findByText('360 poses')).toBeInTheDocument();
  });
});

describe('3D view', () => {
  it('degrades gracefully without WebGL and still reports the scene', async () => {
    await renderApp();
    expect(await screen.findByText(/3D view unavailable/)).toBeInTheDocument();
    expect(screen.getByTestId('pose-count')).toHaveTextContent('360 poses');
    expect(screen.getByText(/Initial poses only/)).toBeInTheDocument();
  });
});
