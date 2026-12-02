import { expect, test, type Page } from '@playwright/test';

// The whole app against the in-memory FakeApi (demo mode): no server involved.

const canvas = (page: Page) => page.getByTestId('frame-canvas');
const slider = (page: Page) => page.getByTestId('frame-slider');
const fullFrameOf = (page: Page, frameId: string) => page.locator(`[data-testid="frame-canvas"][data-image-kind="full"][data-image-frame="${frameId}"]`);

async function clickSliderAt(page: Page, index: number, last: number) {
  const box = (await slider(page).boundingBox())!;
  await page.mouse.click(box.x + (box.width * index) / last, box.y + box.height / 2);
}

async function clickPoseDot(page: Page, frameIndex: number) {
  const dot = await page.evaluate((i) => window.__pandora3d?.screenOf(i) ?? null, frameIndex);
  expect(dot, `pose dot of frame ${frameIndex} is on screen`).not.toBeNull();
  await page.mouse.click(dot!.x, dot!.y);
}

test.beforeEach(async ({ page }) => {
  page.on('pageerror', (error) => {
    throw error;
  });
});

test('pick video → scrub → annotate → solve → click a pose dot selects that frame', async ({ page }) => {
  await page.goto('/?demo=1');
  await expect(page.getByText('demo', { exact: true })).toBeVisible();

  // Pick the video.
  const video = page.locator('#video-select');
  await expect(video).toHaveValue('demo-walk');
  await video.selectOption('demo-orbit');
  await expect(page.getByTestId('pose-count')).toHaveText('2400 poses');
  await video.selectOption('demo-walk');
  await expect(page.getByTestId('pose-count')).toHaveText('360 poses');
  await expect(fullFrameOf(page, 'demo-walk:0')).toBeVisible();

  // Scrub: dragging shows thumbnails, the full frame arrives when the slider settles.
  const box = (await slider(page).boundingBox())!;
  const y = box.y + box.height / 2;
  await page.mouse.move(box.x + 2, y);
  await page.mouse.down();
  for (let i = 1; i <= 12; i++) await page.mouse.move(box.x + (box.width * 0.25 * i) / 12, y);
  await expect(canvas(page)).not.toHaveAttribute('data-image-frame', 'demo-walk:0');
  await expect(page.getByTestId('image-kind')).toHaveText(/thumbnail|loading frame…/);
  await page.mouse.up();
  await clickSliderAt(page, 120, 359);
  // The track has less than one screen pixel per frame here; the arrow keys do the fine positioning.
  const landed = Number(await slider(page).getAttribute('aria-valuenow'));
  expect(Math.abs(landed - 120)).toBeLessThanOrEqual(3);
  for (let i = landed; i !== 120; i += Math.sign(120 - i)) await page.keyboard.press(landed < 120 ? 'ArrowRight' : 'ArrowLeft');
  await expect(slider(page)).toHaveAttribute('aria-valuenow', '120');
  await expect(fullFrameOf(page, 'demo-walk:120')).toBeVisible();
  await expect(page.getByTestId('image-kind')).toHaveText('full frame');
  await expect(page.getByTestId('trail-boundary')).toHaveCount(1);

  // Keyboard steps frames.
  await page.keyboard.press('ArrowRight');
  await page.keyboard.press('ArrowRight');
  await page.keyboard.press('ArrowLeft');
  await expect(slider(page)).toHaveAttribute('aria-valuenow', '121');

  // Place a point annotation on a new object, geometry to be estimated.
  await page.getByRole('button', { name: 'Point', exact: true }).click();
  const frame = (await canvas(page).boundingBox())!;
  await page.mouse.click(frame.x + frame.width * 0.4, frame.y + frame.height * 0.56);
  const form = page.getByRole('form', { name: 'Annotation details' });
  await expect(form).toBeVisible();
  await form.getByLabel('Object', { exact: true }).fill('e2e-rock');
  await form.getByRole('button', { name: 'Save annotation' }).click();
  await expect(form).toBeHidden();
  const onFrame = page.getByRole('list', { name: 'Annotations on this frame' });
  await expect(onFrame.getByText('e2e-rock')).toBeVisible();

  // A two-click tool: Esc cancels the draft, a second Esc leaves the tool.
  await page.getByRole('button', { name: 'Edge line', exact: true }).click();
  await page.mouse.click(frame.x + frame.width * 0.6, frame.y + frame.height * 0.5);
  await expect(canvas(page)).toHaveAttribute('data-tool', 'edge_line');
  await page.keyboard.press('Escape');
  await page.keyboard.press('Escape');
  await expect(canvas(page)).toHaveAttribute('data-tool', 'navigate');

  // Solve.
  const status = page.getByTestId('solve-status');
  await expect(status).toHaveText('Not solved yet');
  await page.getByRole('button', { name: 'Solve', exact: true }).click();
  await expect(page.getByRole('progressbar', { name: 'Solve progress' })).toBeVisible();
  await expect(status).toHaveText('Poses up to date');
  await expect(onFrame.getByTitle(/^chi² =/)).toHaveAttribute('data-severity', 'ok');

  // Click a pose dot in the 3D view: the frame browser follows.
  await clickPoseDot(page, 300);
  await expect(slider(page)).toHaveAttribute('aria-valuenow', '300');
  await expect(page.getByTestId('frame-readout')).toContainText('300 / 359');
  await expect(fullFrameOf(page, 'demo-walk:300')).toBeVisible();
  await clickPoseDot(page, 180);
  await expect(slider(page)).toHaveAttribute('aria-valuenow', '180');
  // Frame 180 holds the deliberately sloppy demo annotation: it stands out after the solve.
  await expect(onFrame.locator('[data-severity="bad"]')).toHaveCount(1);

  // Deleting an annotation makes the poses stale.
  await onFrame.getByRole('button', { name: /Delete annotation/ }).first().click();
  await expect(status).toHaveText('Poses are stale');

  // Export downloads the poses.
  const download = page.waitForEvent('download');
  await page.getByRole('button', { name: 'JSON', exact: true }).click();
  expect((await download).suggestedFilename()).toBe('demo-walk-poses.json');
});

test('upload → processing with live-growing range → annotate → solve → click a dot', async ({ page }) => {
  await page.goto('/?demo=1&speed=3');
  await expect(page.getByTestId('pose-count')).toHaveText('360 poses');

  await page.getByRole('button', { name: 'Upload video…' }).click();
  const dialog = page.getByRole('dialog', { name: 'Upload video' });
  await dialog.getByLabel('Video file').setInputFiles({ name: 'walk around.mp4', mimeType: 'video/mp4', buffer: Buffer.from('not really a video') });
  await expect(dialog.getByLabel('Video id')).toHaveValue('walk-around');
  await dialog.getByLabel('Camera model').selectOption('equirect_360');
  await dialog.getByLabel('Motion type').selectOption('stable_yaw');
  await dialog.getByLabel('Velocity').selectOption('fast');
  await dialog.getByRole('button', { name: 'Upload', exact: true }).click();
  await expect(dialog).toBeHidden();

  // Processing: stage, progress, time remaining; frames arrive while it runs.
  const processing = page.getByTestId('processing-status');
  await expect(processing).toBeVisible();
  await expect(processing).toContainText(/about \d+ s remaining/);
  await expect(page.locator('#video-select')).toHaveValue('walk-around');
  await expect.poll(async () => Number(await slider(page).getAttribute('aria-valuemax'))).toBeGreaterThan(5);
  const early = Number(await slider(page).getAttribute('aria-valuemax'));
  expect(early).toBeLessThan(149);
  // Frames can be browsed (and annotated) before processing is finished.
  await page.keyboard.press('ArrowRight');
  await page.keyboard.press('ArrowRight');
  await expect(slider(page)).toHaveAttribute('aria-valuenow', '2');
  await expect(fullFrameOf(page, 'walk-around:2')).toBeVisible();

  await expect(processing).toBeHidden({ timeout: 30_000 });
  await expect(slider(page)).toHaveAttribute('aria-valuemax', '149');
  await expect(page.getByTestId('pose-count')).toHaveText('150 poses');
  await expect(page.getByTestId('trail-boundary')).toHaveCount(1);

  // Annotate with a known feature of an existing object.
  await page.getByRole('button', { name: 'Point', exact: true }).click();
  const frame = (await canvas(page).boundingBox())!;
  await page.mouse.click(frame.x + frame.width * 0.5, frame.y + frame.height * 0.6);
  const form = page.getByRole('form', { name: 'Annotation details' });
  await form.getByLabel('Object', { exact: true }).fill('survey-marker');
  await form.getByLabel('Feature', { exact: true }).selectOption('sm-base');
  await form.getByRole('button', { name: 'Save annotation' }).click();
  await expect(form).toBeHidden();

  await page.getByRole('button', { name: 'Solve', exact: true }).click();
  await expect(page.getByTestId('solve-status')).toHaveText('Poses up to date');

  const dot = await page.evaluate(() => window.__pandora3d?.screenOf(100) ?? null);
  expect(dot).not.toBeNull();
  await page.mouse.click(dot!.x, dot!.y);
  await expect(slider(page)).toHaveAttribute('aria-valuenow', '100');
});
