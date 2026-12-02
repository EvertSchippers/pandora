// The three.js layer: draws a SceneDescription (built by core/scene.ts) and nothing else.
// Poses are one THREE.Points object (a single draw call), so videos with many thousands of frames
// stay cheap. Rendering is on demand: a frame is only drawn when something changed.
import * as THREE from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
import { pickPose, projectToScreen, type SceneDescription, type SelectedPose } from '../core/scene';

export interface SceneViewOptions {
  showGrid: boolean;
  showObjects: boolean;
  showTrailPaths: boolean;
}

function discTexture(ring: boolean): THREE.Texture {
  const size = 64;
  const canvas = document.createElement('canvas');
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext('2d');
  if (ctx) {
    ctx.beginPath();
    ctx.arc(size / 2, size / 2, ring ? size / 2 - 7 : size / 2 - 2, 0, Math.PI * 2);
    if (ring) {
      ctx.lineWidth = 9;
      ctx.strokeStyle = '#ffffff';
      ctx.stroke();
    } else {
      ctx.fillStyle = '#ffffff';
      ctx.fill();
    }
  }
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  return texture;
}

function labelSprite(text: string): THREE.Sprite {
  const canvas = document.createElement('canvas');
  const ctx = canvas.getContext('2d');
  const font = '600 28px ui-sans-serif, system-ui, sans-serif';
  let width = 64;
  if (ctx) {
    ctx.font = font;
    width = Math.ceil(ctx.measureText(text).width) + 20;
  }
  canvas.width = width;
  canvas.height = 44;
  if (ctx) {
    ctx.font = font;
    ctx.fillStyle = 'rgba(12,14,18,0.8)';
    ctx.fillRect(0, 0, width, 44);
    ctx.fillStyle = '#f2d16b';
    ctx.textBaseline = 'middle';
    ctx.fillText(text, 10, 23);
  }
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: texture, depthTest: false, sizeAttenuation: false }));
  // Constant size on screen: about 15 px high.
  sprite.scale.set((0.028 * width) / 44, 0.028, 1);
  sprite.center.set(0, -0.6);
  sprite.renderOrder = 10;
  return sprite;
}

function disposeTree(root: THREE.Object3D): void {
  root.traverse((node) => {
    const mesh = node as Partial<THREE.Mesh>;
    mesh.geometry?.dispose();
    const materials = Array.isArray(mesh.material) ? mesh.material : mesh.material ? [mesh.material] : [];
    for (const material of materials) {
      (material as THREE.Material & { map?: THREE.Texture | null }).map?.dispose();
      material.dispose();
    }
  });
}

const FEATURE_COLOR = 0xf2d16b;

export class SceneRenderer {
  private readonly renderer: THREE.WebGLRenderer;
  private readonly scene = new THREE.Scene();
  private readonly camera = new THREE.PerspectiveCamera(50, 1, 0.01, 5000);
  private readonly controls: OrbitControls;
  private readonly content = new THREE.Group();
  private readonly helpers = new THREE.Group();
  private readonly selection = new THREE.Group();
  private readonly dotTexture = discTexture(false);
  private readonly ringTexture = discTexture(true);
  private readonly resizeObserver: ResizeObserver | null = null;
  private description: SceneDescription | null = null;
  private options: SceneViewOptions = { showGrid: true, showObjects: true, showTrailPaths: true };
  private selected: SelectedPose | null = null;
  private width = 1;
  private height = 1;
  private frameRequest = 0;
  private fittedKey = '';
  private down: { x: number; y: number } | null = null;
  private disposed = false;

  /** Called with the frame index of a clicked pose dot. */
  onPick: (frameIndex: number) => void = () => {};
  /** Called with the frame index under the pointer (null when none). */
  onHover: (frameIndex: number | null) => void = () => {};

  constructor(private readonly container: HTMLElement) {
    this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.setClearColor(0x12151b);
    const canvas = this.renderer.domElement;
    canvas.setAttribute('aria-label', '3D view');
    container.appendChild(canvas);

    this.camera.up.set(0, 0, 1); // world is Z up
    this.camera.position.set(-8, -8, 6);
    this.controls = new OrbitControls(this.camera, canvas);
    this.controls.enableDamping = false;
    this.controls.screenSpacePanning = true;
    this.controls.addEventListener('change', this.requestRender);

    this.scene.add(this.helpers, this.content, this.selection);

    canvas.addEventListener('pointerdown', this.onPointerDown);
    canvas.addEventListener('pointerup', this.onPointerUp);
    canvas.addEventListener('pointermove', this.onPointerMove);
    canvas.addEventListener('pointerleave', this.onPointerLeave);

    if (typeof ResizeObserver !== 'undefined') {
      this.resizeObserver = new ResizeObserver(() => this.resize());
      this.resizeObserver.observe(container);
    }
    this.resize();
  }

  dispose(): void {
    this.disposed = true;
    cancelAnimationFrame(this.frameRequest);
    this.resizeObserver?.disconnect();
    const canvas = this.renderer.domElement;
    canvas.removeEventListener('pointerdown', this.onPointerDown);
    canvas.removeEventListener('pointerup', this.onPointerUp);
    canvas.removeEventListener('pointermove', this.onPointerMove);
    canvas.removeEventListener('pointerleave', this.onPointerLeave);
    this.controls.dispose();
    for (const group of [this.content, this.helpers, this.selection]) disposeTree(group);
    this.dotTexture.dispose();
    this.ringTexture.dispose();
    this.renderer.dispose();
    canvas.remove();
  }

  // ------------------------------------------------------------ inputs

  setScene(description: SceneDescription, options: SceneViewOptions): void {
    this.description = description;
    this.options = options;
    this.rebuild();
    if (description.key !== this.fittedKey && description.poses.count > 0) {
      this.fittedKey = description.key;
      this.fit();
    }
    this.updateSelection();
    this.requestRender();
  }

  setSelected(selected: SelectedPose | null): void {
    this.selected = selected;
    this.updateSelection();
    this.requestRender();
  }

  /** Frame the whole scene. */
  fit(): void {
    const bounds = this.description?.bounds ?? { center: [0, 0, 0], radius: 5 };
    const [cx, cy, cz] = bounds.center;
    const distance = (bounds.radius / Math.sin((this.camera.fov * Math.PI) / 360)) * 1.15;
    const direction = new THREE.Vector3(-0.55, -0.75, 0.6).normalize();
    this.controls.target.set(cx, cy, cz);
    this.camera.position.set(cx + direction.x * distance, cy + direction.y * distance, cz + direction.z * distance);
    this.camera.near = Math.max(0.001, distance / 2000);
    this.camera.far = distance * 200;
    this.camera.updateProjectionMatrix();
    this.controls.update();
    this.requestRender();
  }

  // ------------------------------------------------------------ queries

  private viewProjection(): THREE.Matrix4 {
    this.camera.updateMatrixWorld();
    return new THREE.Matrix4().multiplyMatrices(this.camera.projectionMatrix, this.camera.matrixWorldInverse);
  }

  /** Frame index of the pose dot at a position relative to the canvas. */
  pick(x: number, y: number): number | null {
    if (!this.description) return null;
    return pickPose(this.description.poses, this.viewProjection().elements, this.width, this.height, x, y, 9);
  }

  /** Position (relative to the canvas) of the dot of a frame; null when it has no pose or is off screen. */
  screenOf(frameIndex: number): { x: number; y: number } | null {
    const poses = this.description?.poses;
    if (!poses) return null;
    const i = poses.frameIndices.indexOf(frameIndex);
    if (i < 0) return null;
    const s = projectToScreen(poses.positions, i * 3, this.viewProjection().elements, this.width, this.height);
    if (!s || s.x < 0 || s.y < 0 || s.x > this.width || s.y > this.height) return null;
    return { x: s.x, y: s.y };
  }

  // ------------------------------------------------------------ drawing

  private readonly requestRender = (): void => {
    if (this.frameRequest || this.disposed) return;
    this.frameRequest = requestAnimationFrame(() => {
      this.frameRequest = 0;
      this.renderer.render(this.scene, this.camera);
    });
  };

  private resize(): void {
    const rect = this.container.getBoundingClientRect();
    this.width = Math.max(1, Math.floor(rect.width));
    this.height = Math.max(1, Math.floor(rect.height));
    this.renderer.setSize(this.width, this.height, true);
    this.camera.aspect = this.width / this.height;
    this.camera.updateProjectionMatrix();
    // Draw synchronously: setSize clears the canvas, and waiting a frame would flicker while dragging the divider.
    this.renderer.render(this.scene, this.camera);
  }

  private markerSize(): number {
    return Math.max(0.05, (this.description?.bounds.radius ?? 5) * 0.08);
  }

  private rebuild(): void {
    const description = this.description;
    for (const group of [this.content, this.helpers]) {
      disposeTree(group);
      group.clear();
    }
    if (!description) return;
    const { bounds, poses } = description;
    const size = this.markerSize();

    if (this.options.showGrid) {
      // A 1-2-5 grid step that gives roughly 10-20 cells across the scene.
      const raw = bounds.radius / 6;
      const magnitude = 10 ** Math.floor(Math.log10(raw));
      const step = [1, 2, 5, 10].map((m) => m * magnitude).find((s) => s >= raw) ?? raw;
      const half = Math.ceil((bounds.radius * 1.6) / step) * step;
      const grid = new THREE.GridHelper(half * 2, Math.round((half * 2) / step), 0x4a5262, 0x2a303b);
      grid.rotation.x = Math.PI / 2; // GridHelper lies in XZ; the ground is XY here
      // Solved scenes have a world ground plane at z = 0; trail-local ones just get a floor below the poses.
      let ground = 0;
      if (!description.solved) for (let i = 0; i < poses.count; i++) ground = Math.min(ground, poses.positions[i * 3 + 2] ?? 0);
      grid.position.set(Math.round(bounds.center[0] / step) * step, Math.round(bounds.center[1] / step) * step, ground);
      this.helpers.add(grid);
      const axes = new THREE.AxesHelper(size * 1.5);
      axes.position.set(0, 0, ground);
      this.helpers.add(axes);
    }

    if (poses.count > 0) {
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute('position', new THREE.BufferAttribute(poses.positions, 3));
      geometry.setAttribute('color', new THREE.BufferAttribute(poses.colors, 3));
      const material = new THREE.PointsMaterial({ size: 7, sizeAttenuation: false, vertexColors: true, map: this.dotTexture, alphaTest: 0.5, transparent: false });
      const points = new THREE.Points(geometry, material);
      points.frustumCulled = false;
      this.content.add(points);

      if (this.options.showTrailPaths) {
        for (const path of description.trailPaths) {
          if (path.count < 2) continue;
          const line = new THREE.BufferGeometry();
          line.setAttribute('position', new THREE.BufferAttribute(poses.positions.subarray(path.start * 3, (path.start + path.count) * 3), 3));
          const lineObject = new THREE.Line(line, new THREE.LineBasicMaterial({ color: path.color, transparent: true, opacity: 0.45 }));
          lineObject.frustumCulled = false;
          this.content.add(lineObject);
        }
      }
    }

    if (this.options.showObjects) {
      for (const object of description.objects) {
        const group = new THREE.Group();
        group.position.set(...object.position);
        const [w, x, y, z] = object.quaternion;
        group.quaternion.set(x, y, z, w);
        group.add(new THREE.AxesHelper(size * 0.6));
        group.add(labelSprite(object.objectId));
        this.content.add(group);
      }
      const pointPositions: number[] = [];
      for (const feature of description.features) {
        const shape = feature.shape;
        if (shape.kind === 'point') {
          pointPositions.push(...shape.position);
        } else if (shape.kind === 'segment') {
          const geometry = new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(...shape.a), new THREE.Vector3(...shape.b)]);
          this.content.add(new THREE.Line(geometry, new THREE.LineBasicMaterial({ color: FEATURE_COLOR })));
        } else {
          const a = new THREE.Vector3(...shape.a);
          const b = new THREE.Vector3(...shape.b);
          const axis = b.clone().sub(a);
          const mesh = new THREE.Mesh(
            new THREE.CylinderGeometry(shape.radius, shape.radius, axis.length(), 16, 1, true),
            new THREE.MeshBasicMaterial({ color: FEATURE_COLOR, wireframe: true, transparent: true, opacity: 0.7 }),
          );
          mesh.position.copy(a).addScaledVector(axis, 0.5);
          mesh.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), axis.normalize());
          this.content.add(mesh);
        }
      }
      if (pointPositions.length > 0) {
        const geometry = new THREE.BufferGeometry();
        geometry.setAttribute('position', new THREE.Float32BufferAttribute(pointPositions, 3));
        this.content.add(new THREE.Points(geometry, new THREE.PointsMaterial({ size: 9, sizeAttenuation: false, color: FEATURE_COLOR, map: this.dotTexture, alphaTest: 0.5 })));
      }
    }
  }

  /** Axis helper at the selected frame, oriented by its pose (x red = right, y green = down, z blue = forward). */
  private updateSelection(): void {
    disposeTree(this.selection);
    this.selection.clear();
    const selected = this.selected;
    if (!selected) return;
    const size = this.markerSize();
    const group = new THREE.Group();
    group.position.set(...selected.position);
    const [w, x, y, z] = selected.quaternion;
    group.quaternion.set(x, y, z, w);
    const axes = new THREE.AxesHelper(size);
    (axes.material as THREE.LineBasicMaterial).depthTest = false;
    axes.renderOrder = 5;
    group.add(axes);
    // A small viewing pyramid along +z shows where the camera looks.
    const d = size * 0.55;
    const h = d * 0.5;
    const corners = [[-h, -h, d], [h, -h, d], [h, h, d], [-h, h, d]].map(([cx, cy, cz]) => new THREE.Vector3(cx, cy, cz));
    const origin = new THREE.Vector3();
    const segments: THREE.Vector3[] = [];
    corners.forEach((corner, i) => segments.push(origin, corner, corner, corners[(i + 1) % 4] as THREE.Vector3));
    const frustum = new THREE.LineSegments(new THREE.BufferGeometry().setFromPoints(segments), new THREE.LineBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0.6, depthTest: false }));
    frustum.renderOrder = 4;
    group.add(frustum);
    const ringGeometry = new THREE.BufferGeometry();
    ringGeometry.setAttribute('position', new THREE.Float32BufferAttribute([0, 0, 0], 3));
    const ring = new THREE.Points(ringGeometry, new THREE.PointsMaterial({ size: 18, sizeAttenuation: false, color: 0xffffff, map: this.ringTexture, alphaTest: 0.3, depthTest: false }));
    ring.renderOrder = 6;
    group.add(ring);
    this.selection.add(group);
  }

  // ------------------------------------------------------------ pointer

  private local(event: PointerEvent): { x: number; y: number } {
    const rect = this.renderer.domElement.getBoundingClientRect();
    return { x: event.clientX - rect.left, y: event.clientY - rect.top };
  }

  private readonly onPointerDown = (event: PointerEvent): void => {
    this.down = event.button === 0 ? { x: event.clientX, y: event.clientY } : null;
  };

  private readonly onPointerUp = (event: PointerEvent): void => {
    const down = this.down;
    this.down = null;
    if (!down || Math.hypot(event.clientX - down.x, event.clientY - down.y) > 4) return; // it was an orbit drag
    const at = this.local(event);
    const frameIndex = this.pick(at.x, at.y);
    if (frameIndex != null) this.onPick(frameIndex);
  };

  private readonly onPointerMove = (event: PointerEvent): void => {
    if (event.buttons !== 0) return;
    const at = this.local(event);
    const frameIndex = this.pick(at.x, at.y);
    this.renderer.domElement.style.cursor = frameIndex != null ? 'pointer' : '';
    this.onHover(frameIndex);
  };

  private readonly onPointerLeave = (): void => {
    this.onHover(null);
  };
}
