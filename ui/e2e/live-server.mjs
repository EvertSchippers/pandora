// The built UI against a real Pandora server (not part of `npm run e2e`; the repository's
// end-to-end test e2e/test_stack.py runs it against the stack under test).
//   node e2e/live-server.mjs <base-url> <video-file> [api-token] [camera-model]
// Drives: token prompt → upload → processing → scrub → annotate → observations → solve → click a
// pose dot → export → stale → delete, and fails on console errors and failed API calls.
// Screenshots go to ui/screenshots/live-*.png. The last line of stdout is a JSON report.
import { chromium } from '@playwright/test';
import { mkdirSync } from 'node:fs';

const [base, videoFile, token = '', cameraModel = 'equirect_360'] = process.argv.slice(2);
if (!base || !videoFile) {
  console.error('usage: node e2e/live-server.mjs <base-url> <video-file> [api-token] [camera-model]');
  process.exit(2);
}
const out = new URL('../screenshots/', import.meta.url).pathname;
mkdirSync(out, { recursive: true });
const fileId = `live-${Date.now().toString(36)}`;
const problems = [];
const report = { token_prompt: false, frames: 0, scrubbed_to: null, solve_status_ok: false, dot_clicked_frame: null, dot_selected_frame: null, version: null };

const browser = await chromium.launch({
  executablePath: process.env.PW_CHROMIUM_PATH || undefined,
  args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'],
});
const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1, acceptDownloads: true });
const page = await context.newPage();
page.on('console', (m) => {
  if (m.type() === 'error' && !(m.text().includes('401') && !tokenEntered)) problems.push(`console: ${m.text()}`);
});
page.on('pageerror', (e) => problems.push(`pageerror: ${e.message}`));
page.on('response', (r) => {
  const expected401 = r.status() === 401 && !tokenEntered;
  if (r.url().includes('/api/') && r.status() >= 400 && !expected401) problems.push(`${r.status()} ${r.request().method()} ${r.url()}`);
});
let tokenEntered = !token;
const step = (name) => console.log(`- ${name}`);
const shot = (name) => page.screenshot({ path: `${out}live-${name}.png` });

try {
  await page.goto(base);
  if (token) {
    step('token prompt');
    const dialog = page.getByRole('dialog', { name: 'API token required' });
    await dialog.waitFor();
    await dialog.getByLabel('API token').fill(token);
    tokenEntered = true;
    await dialog.getByRole('button', { name: 'Continue' }).click();
    await dialog.waitFor({ state: 'detached' });
    report.token_prompt = true;
  }
  // the version stamps of UI, server and engine are shown once /healthz has answered
  await page.waitForFunction(() => !(document.querySelector('[data-testid="version"]')?.getAttribute('title') ?? 'server ?').includes('server ?'), null, { timeout: 15_000 })
    .catch(() => problems.push('the server version never appeared in the UI'));
  report.version = await page.getByTestId('version').getAttribute('title');
  await page.getByRole('button', { name: 'Upload video…' }).click();
  step('upload');
  const upload = page.getByRole('dialog', { name: 'Upload video' });
  await upload.getByLabel('Video file').setInputFiles(videoFile);
  await upload.getByLabel('Video id').fill(fileId);
  await upload.getByLabel('Camera model').selectOption(cameraModel);
  for (const [name, value] of [['cx', '320'], ['cy', '160'], ['f', '400']]) {
    const field = upload.getByLabel(`Camera parameter ${name}`);
    if (await field.count()) await field.fill(value);
  }
  await upload.getByRole('button', { name: 'Upload', exact: true }).click();
  await upload.waitFor({ state: 'detached', timeout: 120_000 });
  await shot('1-processing');

  step('processing');
  const slider = page.getByTestId('frame-slider');
  await page.waitForFunction(() => Number(document.querySelector('[data-testid="frame-slider"]')?.getAttribute('aria-valuemax')) > 0, null, { timeout: 120_000 });
  await page.getByRole('button', { name: 'Solve', exact: true }).and(page.locator(':enabled')).waitFor({ timeout: 300_000 });
  console.log(`  frames: ${Number(await slider.getAttribute('aria-valuemax')) + 1}, ${await page.getByTestId('pose-count').textContent()}, trail boundaries: ${await page.getByTestId('trail-boundary').count()}`);

  report.frames = Number(await slider.getAttribute('aria-valuemax')) + 1;

  step('scrub');
  // drag along the slider: the selection follows the pointer, then the full frame loads
  const track = await slider.boundingBox();
  await page.mouse.move(track.x + track.width * 0.1, track.y + track.height / 2);
  await page.mouse.down();
  await page.mouse.move(track.x + track.width * 0.5, track.y + track.height / 2, { steps: 12 });
  await page.mouse.move(track.x + track.width * 0.8, track.y + track.height / 2, { steps: 12 });
  await page.mouse.up();
  const scrubbed = Number(await slider.getAttribute('aria-valuenow'));
  report.scrubbed_to = scrubbed;
  if (!(scrubbed > report.frames * 0.6 && scrubbed < report.frames)) problems.push(`scrubbing ended at frame ${scrubbed} of ${report.frames}`);
  await page.keyboard.press('Home');
  await page.keyboard.press('ArrowRight');
  await page.keyboard.press('ArrowRight');
  await page.keyboard.press('ArrowRight');
  if (Number(await slider.getAttribute('aria-valuenow')) !== 3) problems.push('Home + 3 × ArrowRight did not select frame 3');
  await page.locator('[data-testid="frame-canvas"][data-image-kind="full"]').waitFor({ timeout: 60_000 });
  await shot('2-ready');

  step('annotate');
  const canvas = await page.getByTestId('frame-canvas').boundingBox();
  for (const [object, fx, fy] of [['live-a', 0.45, 0.55], ['live-b', 0.6, 0.5]]) {
    await page.getByRole('button', { name: 'Point', exact: true }).click();
    await page.mouse.click(canvas.x + canvas.width * fx, canvas.y + canvas.height * fy);
    const form = page.getByRole('form', { name: 'Annotation details' });
    await form.getByLabel('Object', { exact: true }).fill(object);
    await form.getByRole('button', { name: 'Save annotation' }).click();
    await form.waitFor({ state: 'detached' });
    await page.keyboard.press('Escape');
  }
  step('observations');
  await page.getByRole('button', { name: 'Camera…' }).click();
  const camera = page.getByRole('dialog');
  await camera.getByLabel('Position', { exact: true }).check();
  await camera.getByRole('button', { name: 'Add observation' }).click();
  await camera.waitFor({ state: 'detached' });
  await page.getByRole('button', { name: 'Scale…' }).click();
  const scale = page.getByRole('dialog');
  await scale.getByLabel('Distance A–B').fill('2');
  await scale.getByRole('button', { name: 'Add observation' }).click();
  await scale.waitFor({ state: 'detached' });

  step('solve');
  await page.getByRole('button', { name: 'Solve', exact: true }).click();
  const status = page.getByTestId('solve-status');
  await page.waitForFunction(() => /up to date|failed/.test(document.querySelector('[data-testid="solve-status"]')?.textContent ?? ''), null, { timeout: 300_000 });
  const statusText = (await status.textContent()) ?? '';
  report.solve_status_ok = /up to date/.test(statusText);
  if (!report.solve_status_ok) problems.push(`solve ended with: ${statusText}`);
  console.log(`  solve status: ${statusText}; ${await page.getByTestId('pose-count').textContent()}`);
  await page.waitForTimeout(500);
  await shot('3-solved');

  step('pick a pose dot');
  const target = await page.evaluate(() => {
    for (let i = 20; i < 40; i++) {
      const p = window.__pandora3d?.screenOf(i);
      if (p) return { i, ...p };
    }
    return null;
  });
  if (target) {
    await page.mouse.click(target.x, target.y);
    await page.waitForTimeout(300);
    report.dot_clicked_frame = target.i;
    report.dot_selected_frame = Number(await slider.getAttribute('aria-valuenow'));
    console.log(`  clicked the dot of frame ${target.i}; selected frame is now ${report.dot_selected_frame}`);
    if (report.dot_selected_frame !== target.i) problems.push(`clicking the pose dot of frame ${target.i} selected frame ${report.dot_selected_frame}`);
  } else problems.push('no pose dot on screen to click');

  step('export');
  for (const name of ['JSON', 'Blender script']) {
    const download = page.waitForEvent('download', { timeout: 30_000 });
    await page.getByRole('button', { name, exact: true }).click();
    const file = await download;
    console.log(`  ${name}: ${file.suggestedFilename()} ${(await file.failure()) ?? 'ok'}`);
  }

  step('delete the annotation → stale; delete the video');
  await page.getByRole('list', { name: 'Objects' }).getByRole('button', { name: 'Delete object live-b' }).evaluate((b) => {
    window.confirm = () => true;
    b.click();
  });
  await page.getByText('Poses are stale').first().waitFor({ timeout: 15_000 });
  await shot('4-stale');
  await page.getByRole('button', { name: 'Delete video' }).click();
  await page.waitForFunction((id) => ![...document.querySelectorAll('#video-select option')].some((o) => o.value === id), fileId);
} catch (error) {
  problems.push(`script: ${error.message.split('\n')[0]}`);
  await shot('failure').catch(() => {});
}
await browser.close();
if (problems.length) {
  console.log('PROBLEMS:');
  for (const p of problems) console.log(`  ${p}`);
  process.exit(1);
}
console.log('live server smoke test passed');
console.log(JSON.stringify(report));
