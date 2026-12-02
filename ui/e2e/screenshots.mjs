// Takes screenshots of the demo mode for visual inspection: `npm run build && npm run preview` must be running
// (or pass a base URL as the first argument). Output: ui/screenshots/*.png
import { chromium } from '@playwright/test';
import { mkdirSync } from 'node:fs';

const base = process.argv[2] ?? 'http://127.0.0.1:4173';
const out = new URL('../screenshots/', import.meta.url).pathname;
mkdirSync(out, { recursive: true });

const browser = await chromium.launch({
  executablePath: process.env.PW_CHROMIUM_PATH || undefined,
  args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'],
});
const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 });
page.on('console', (m) => (m.type() === 'error' ? console.log('console error:', m.text()) : null));
page.on('pageerror', (e) => console.log('page error:', e.message));
const shot = (name) => page.screenshot({ path: `${out}${name}.png` });
const canvas = page.getByTestId('frame-canvas');
const fullFrame = () => page.locator('[data-testid="frame-canvas"][data-image-kind="full"]').waitFor();

await page.goto(`${base}/?demo=1&speed=4`);
await fullFrame();
await page.waitForTimeout(500);
await shot('01-start');

// Scrub to an annotated frame, hover the slider for the preview.
const slider = page.getByTestId('frame-slider');
const box = await slider.boundingBox();
await page.mouse.click(box.x + (box.width * 180) / 359, box.y + box.height / 2);
await fullFrame();
await page.mouse.move(box.x + box.width * 0.3, box.y + box.height / 2);
await page.waitForTimeout(300);
await shot('02-frame-180-slider-preview');

// Point tool: draft + details form, loupe visible.
await page.getByRole('button', { name: 'Point', exact: true }).click();
const cbox = await canvas.boundingBox();
await page.mouse.move(cbox.x + cbox.width * 0.42, cbox.y + cbox.height * 0.6);
await page.mouse.click(cbox.x + cbox.width * 0.42, cbox.y + cbox.height * 0.6);
await page.getByRole('form', { name: 'Annotation details' }).waitFor();
await page.getByLabel('Object', { exact: true }).fill('my-rock');
await page.mouse.move(cbox.x + cbox.width * 0.45, cbox.y + cbox.height * 0.55);
await shot('03-annotation-form');
await page.getByRole('button', { name: 'Save annotation' }).click();
await page.getByRole('form', { name: 'Annotation details' }).waitFor({ state: 'detached' });

// Edge tool with known geometry.
await page.getByRole('button', { name: 'Edge line', exact: true }).click();
await page.mouse.click(cbox.x + cbox.width * 0.6, cbox.y + cbox.height * 0.45);
await page.mouse.move(cbox.x + cbox.width * 0.62, cbox.y + cbox.height * 0.6);
await shot('04-edge-draft');
await page.mouse.click(cbox.x + cbox.width * 0.62, cbox.y + cbox.height * 0.6);
await page.getByLabel('Estimate the geometry (free)').uncheck();
await shot('05-edge-geometry-form');
await page.keyboard.press('Escape');
await page.keyboard.press('Escape');

// Solve.
await page.getByRole('button', { name: 'Solve', exact: true }).click();
await page.waitForTimeout(700);
await shot('06-solving');
await page.getByText('Poses up to date').waitFor();
await page.waitForTimeout(500);
await shot('07-solved');

// Zoom into the sloppy annotation of frame 180.
await page.mouse.move(cbox.x + cbox.width * 0.5, cbox.y + cbox.height * 0.5);
for (let i = 0; i < 6; i++) await page.mouse.wheel(0, -300);
await page.waitForTimeout(300);
await shot('08-zoomed');
await page.getByRole('button', { name: 'Fit frame' }).click();

// Dialogs.
await page.getByRole('button', { name: 'Camera…' }).click();
await page.getByLabel('Position', { exact: true }).check();
await page.getByLabel('Yaw (heading, counter-clockwise from world +X)').check();
await shot('09-camera-observation');
await page.keyboard.press('Escape');
await page.getByRole('button', { name: 'Scale…' }).click();
await shot('10-scale-observation');
await page.getByRole('button', { name: 'Add observation' }).click();
await page.getByText('Poses are stale').first().waitFor();
await shot('11-stale');

// Click a pose dot in the 3D view.
const dot = await page.evaluate(() => window.__pandora3d?.screenOf(300));
if (dot) await page.mouse.click(dot.x, dot.y);
await fullFrame();
await page.waitForTimeout(300);
await shot('12-picked-frame-300');

// The pinhole video with many frames.
await page.getByLabel('Video').first().selectOption('demo-orbit');
await fullFrame();
await page.getByRole('button', { name: 'Solve', exact: true }).click();
await page.getByText('Poses up to date').waitFor();
await page.waitForTimeout(500);
await shot('13-orbit-pinhole');

// Upload: processing with a growing slider.
await page.getByRole('button', { name: 'Upload video…' }).click();
await page.getByLabel('Video file').setInputFiles({ name: 'Garden Walk 01.mp4', mimeType: 'video/mp4', buffer: Buffer.from('demo') });
await page.getByLabel('Camera model').selectOption('pinhole');
await shot('14-upload-dialog');
await page.getByLabel('Camera parameter cx').fill('960');
await page.getByLabel('Camera parameter cy').fill('540');
await page.getByLabel('Camera parameter f').fill('900');
await page.getByRole('button', { name: 'Upload', exact: true }).click();
await page.getByTestId('processing-status').waitFor();
await page.waitForTimeout(1200);
await shot('15-processing');
await page.getByTestId('processing-status').waitFor({ state: 'detached', timeout: 30000 });
await page.waitForTimeout(600);
await shot('16-processed');

await page.setViewportSize({ width: 1100, height: 700 });
await page.waitForTimeout(400);
await shot('17-small-window');
await browser.close();
console.log('screenshots written to', out);
