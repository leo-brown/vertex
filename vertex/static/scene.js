import * as THREE from './vendor/three.module.js';
import { OrbitControls } from './vendor/OrbitControls.js';
import { STLLoader } from './vendor/STLLoader.js';
import { parseAppearance, applyFaceColors, appearanceForPart } from './material-colors.js';

/** Local-only STL scene. Coordinates and all measurements are millimetres. */
export class PartViewer {
  constructor(container, options = {}) {
    if (!container) throw new Error('The 3D viewer needs a container element.');
    this.container = container;
    this.onSelect = options.onSelect || (() => {});
    this.project = null;
    this.mode = 'assembly';
    this.selected = null;
    this.solo = null;
    this.explode = 0;
    this.appearance = 'shaded';
    this.hasAppearance = false;
    this.appearanceNotice = '';
    this.showGrid = true;
    this.visibility = new Map();
    this.geometryCache = new Map();
    this.meshes = new Map();
    this.generation = 0;
    this.disposed = false;
    this.dirty = true;
    this.events = new AbortController();
    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(38, 1, 0.1, 100000);
    this.camera.up.set(0, 0, 1);
    this.camera.position.set(-230, -310, 230);
    try {
      this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: 'high-performance' });
    } catch (error) {
      throw new Error('3D viewing requires WebGL. Open this viewer in a recent browser with graphics acceleration enabled.', { cause: error });
    }
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.setClearColor(0x000000, 0);
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = 1.35;
    this.renderer.shadowMap.enabled = true;
    this.renderer.shadowMap.type = THREE.PCFShadowMap;
    this.canvas = this.renderer.domElement;
    this.canvas.setAttribute('aria-label', 'Interactive 3D model. Drag to orbit, scroll to zoom, right-drag to pan, or use the view buttons.');
    this.canvas.setAttribute('role', 'img');
    this.canvas.style.display = 'block';
    this.canvas.style.width = '100%';
    this.canvas.style.height = '100%';
    this.canvas.style.touchAction = 'none';
    this.container.append(this.canvas);
    this.controls = new OrbitControls(this.camera, this.canvas);
    this.controls.enableDamping = true;
    this.controls.dampingFactor = 0.1;
    this.controls.minDistance = 0.01;
    this.controls.maxDistance = 100000;
    this.controls.screenSpacePanning = true;
    this.controls.addEventListener('change', () => this.requestRender());
    this.modelGroup = new THREE.Group();
    this.fixtureGroup = new THREE.Group();
    this.scene.add(this.modelGroup, this.fixtureGroup);
    this.ambient = new THREE.HemisphereLight(0xffffff, 0xa6a6a0, 2.2);
    this.ambient.position.set(0, 0, 250);
    this.scene.add(this.ambient);
    this.key = new THREE.DirectionalLight(0xfff5e6, 3.2);
    this.key.position.set(-180, -200, 350);
    this.key.castShadow = true;
    this.key.shadow.mapSize.set(2048, 2048);
    this.key.shadow.bias = -0.00025;
    this.key.shadow.normalBias = 0.15;
    this.key.shadow.radius = 3;
    this.scene.add(this.key, this.key.target);
    this.fill = new THREE.DirectionalLight(0xd9e9ff, 1.5);
    this.fill.position.set(200, 120, 160);
    this.scene.add(this.fill);
    this.rim = new THREE.DirectionalLight(0xffffff, 0.8);
    this.rim.position.set(-50, 250, 60);
    this.scene.add(this.rim);
    this.ground = new THREE.Mesh(new THREE.PlaneGeometry(10000, 10000), new THREE.ShadowMaterial({ opacity: 0.13, depthWrite: false }));
    this.ground.position.z = -0.3;
    this.ground.receiveShadow = true;
    this.scene.add(this.ground);
    this.grid = null;
    this.raycaster = new THREE.Raycaster();
    this.pointer = new THREE.Vector2();
    this.pointerStart = null;
    this.canvas.addEventListener('pointerdown', (event) => {
      if (event.button === 0) this.pointerStart = [event.clientX, event.clientY];
    }, { signal: this.events.signal });
    this.canvas.addEventListener('pointerup', (event) => {
      if (!this.pointerStart || event.button !== 0) return;
      const moved = Math.hypot(event.clientX - this.pointerStart[0], event.clientY - this.pointerStart[1]);
      this.pointerStart = null;
      if (moved > 5) return;
      const rect = this.canvas.getBoundingClientRect();
      this.pointer.set((event.clientX - rect.left) / rect.width * 2 - 1, -(event.clientY - rect.top) / rect.height * 2 + 1);
      this.raycaster.setFromCamera(this.pointer, this.camera);
      const hits = this.raycaster.intersectObjects([...this.meshes.values()].filter(mesh => mesh.visible), false);
      this.onSelect(hits[0]?.object.userData.partId || null);
    }, { signal: this.events.signal });
    this.canvas.addEventListener('pointercancel', () => { this.pointerStart = null; }, { signal: this.events.signal });
    this.canvas.addEventListener('webglcontextlost', (event) => {
      event.preventDefault();
      this.onError?.(new Error('The graphics context was interrupted. Reload the viewer to restore 3D viewing.'));
    }, { signal: this.events.signal });
    this.resizeObserver = new ResizeObserver(() => this.resize());
    this.resizeObserver.observe(this.container);
    this.resize();
    const frame = () => {
      if (this.disposed) return;
      this.animationFrame = requestAnimationFrame(frame);
      if (document.hidden) return;
      const changed = this.controls.update();
      const gridChanged = this._updateGridVisibility();
      if (changed || gridChanged || this.dirty) {
        this.renderer.render(this.scene, this.camera);
        this.dirty = false;
      }
    };
    frame();
  }

  requestRender() { this.dirty = true; }

  resize() {
    if (this.disposed) return;
    const width = Math.max(this.container.clientWidth, 1);
    const height = Math.max(this.container.clientHeight, 1);
    this.camera.aspect = width / height;
    this.camera.updateProjectionMatrix();
    this.renderer.setSize(width, height, false);
    this.requestRender();
  }

  _clearMeshes() {
    for (const mesh of this.meshes.values()) mesh.material.dispose();
    this.meshes.clear();
    this.modelGroup.clear();
    for (const mesh of this.fixtureGroup.children) {
      mesh.geometry.dispose();
      mesh.material.dispose();
    }
    this.fixtureGroup.clear();
  }

  async setProject(project, mode = 'assembly') {
    this.loadAbort?.abort();
    const generation = ++this.generation;
    this._clearMeshes();
    for (const geometry of this.geometryCache.values()) geometry.dispose();
    this.geometryCache.clear();
    this.project = project;
    this.mode = mode === 'print' ? 'print' : 'assembly';
    this.appearance = 'colour';
    this.hasAppearance = false;
    this.appearanceNotice = '';
    this.selected = null;
    this.solo = null;
    this.explode = 0;
    this.visibility.clear();
    const parts = project.parts || [];
    this.loadAbort = new AbortController();
    const signal = this.loadAbort.signal;
    const meshPaths = new Map();
    for (const part of parts) {
      if (part.assembly_url) meshPaths.set(part.assembly_url, part.assembly);
      if (part.print_url) meshPaths.set(part.print_url, part.print);
    }
    const urls = [...meshPaths.keys()];
    const loader = new STLLoader();
    this.requestRender();
    try {
      const colourWarnings = [];
      let appearance = null;
      if (project.appearance_url) {
        try {
          const response = await fetch(project.appearance_url, { signal });
          if (!response.ok) throw new Error(`HTTP ${response.status}`);
          appearance = parseAppearance(await response.json());
        } catch (error) {
          if (signal.aborted) throw error;
          colourWarnings.push('Material data could not be loaded');
        }
      }
      if (generation !== this.generation) return;
      await Promise.all(urls.map(async (url) => {
        const response = await fetch(url, { signal });
        if (!response.ok) throw new Error(`Could not load a part (${response.status}): ${url.split('/').at(-1)}`);
        const buffer = await response.arrayBuffer();
        if (generation !== this.generation) throw new DOMException('Project load cancelled', 'AbortError');
        const geometry = loader.parse(buffer);
        if (!geometry.getAttribute('position')?.count) {
          geometry.dispose();
          throw new Error(`The STL file contains no triangles: ${url.split('/').at(-1)}`);
        }
        geometry.computeBoundingBox();
        geometry.computeBoundingSphere();
        const bounds = geometry.boundingBox;
        if (![...bounds.min.toArray(), ...bounds.max.toArray()].every(Number.isFinite)) {
          geometry.dispose();
          throw new Error(`The STL file has invalid coordinates: ${url.split('/').at(-1)}`);
        }
        const entry = appearance?.meshes[meshPaths.get(url)];
        if (entry) {
          try {
            await applyFaceColors(geometry, buffer, entry, appearance.palette);
          } catch (error) {
            colourWarnings.push(`${url.split('/').at(-1)}: ${error.message}`);
          }
        }
        if (generation !== this.generation) {
          geometry.dispose();
          return;
        }
        this.geometryCache.set(url, geometry);
      }));
      if (generation !== this.generation) return;
      // Every loaded mesh can use its part colour, even without a face palette.
      this.hasAppearance = this.geometryCache.size > 0;
      if (colourWarnings.length) {
        this.appearanceNotice = 'Some surface colours could not be loaded; saved part colours are shown instead.';
      }
      this._appearanceLighting();
      for (const part of parts) {
        this.visibility.set(part.id, part.visible !== false);
        const geometry = this.geometryCache.get(part.assembly_url || part.print_url);
        if (!geometry) continue;
        const material = new THREE.MeshStandardMaterial({
          color: part.color || '#b8c6d9', roughness: 0.7, metalness: 0.015,
          side: THREE.DoubleSide, wireframe: this.appearance === 'wireframe',
          polygonOffset: true, polygonOffsetFactor: 0.3, polygonOffsetUnits: 0.3
        });
        const mesh = new THREE.Mesh(geometry, material);
        mesh.castShadow = true;
        mesh.receiveShadow = true;
        mesh.userData = { partId: part.id, part };
        this.meshes.set(part.id, mesh);
        this.modelGroup.add(mesh);
      }
      for (const fixture of project.fixtures || []) {
        if (fixture.type !== 'box' || !Array.isArray(fixture.size) || fixture.size.length !== 3) continue;
        const mesh = new THREE.Mesh(new THREE.BoxGeometry(...fixture.size),
          new THREE.MeshStandardMaterial({ color: fixture.color || '#dbe6f3', roughness: 0.98, metalness: 0 }));
        mesh.position.fromArray(fixture.position || [0, 0, 0]);
        const rotation = fixture.rotation || [0, 0, 0];
        mesh.rotation.set(...rotation.map(THREE.MathUtils.degToRad));
        mesh.name = fixture.name || 'Illustrative hardware';
        this.fixtureGroup.add(mesh);
      }
      this.selected = parts.find(part => this.mode === 'print' ? part.print_url : part.assembly_url)?.id || parts[0]?.id || null;
      this._updateMeshes();
      this.setView('iso');
    } catch (error) {
      if (generation === this.generation) {
        this.loadAbort.abort();
        this.requestRender();
      }
      throw error;
    }
  }

  _updateMeshes() {
    for (const [id, mesh] of this.meshes) {
      const part = mesh.userData.part;
      const url = this.mode === 'print' ? part.print_url : part.assembly_url;
      const geometry = this.geometryCache.get(url);
      if (geometry) mesh.geometry = geometry;
      mesh.visible = Boolean(geometry) && (this.mode === 'print'
        ? id === this.selected
        : this.visibility.get(id) !== false && (!this.solo || this.solo === id));
      const offset = this.mode === 'assembly' ? part.explode || [0, 0, 0] : [0, 0, 0];
      mesh.position.fromArray(offset).multiplyScalar(this.explode);
      const paint = this.appearance === 'colour' ? appearanceForPart(geometry, part) : null;
      const vertexColors = paint?.vertexColors === true;
      if (mesh.material.vertexColors !== vertexColors) {
        mesh.material.vertexColors = vertexColors;
        mesh.material.needsUpdate = true;
      }
      mesh.material.color.set(vertexColors ? '#ffffff' : paint?.color || part.color || '#b8c6d9');
      mesh.material.wireframe = this.appearance === 'wireframe';
      const selected = this.selected === id && this.mode === 'assembly';
      mesh.material.emissive.set(selected ? 0x2658a5 : 0x000000);
      mesh.material.emissiveIntensity = selected ? (paint ? 0.045 : 0.12) : 0;
    }
    this.fixtureGroup.visible = this.mode === 'assembly' && !this.solo && [...this.meshes.values()].some(mesh => mesh.visible);
    this._updateGround();
    this.requestRender();
  }

  _visibleBounds() {
    const bounds = new THREE.Box3();
    for (const mesh of this.meshes.values()) {
      // STL coordinates are baked into each geometry; meshes only translate.
      // Cached local bounds stay exact here and keep the explode slider light.
      if (mesh.visible) bounds.expandByObject(mesh, false);
    }
    return bounds;
  }

  _updateGround() {
    const bounds = this._visibleBounds();
    this.hasVisibleGeometry = !bounds.isEmpty();
    if (bounds.isEmpty()) {
      this.ground.visible = false;
      if (this.grid) this.grid.visible = false;
      return;
    }
    const size = bounds.getSize(new THREE.Vector3());
    const centre = bounds.getCenter(new THREE.Vector3());
    const span = Math.max(size.x, size.y, size.z, 10);
    const gridSize = Math.max(100, Math.ceil(span * 1.8 / 50) * 50);
    const spacing = gridSize > 600 ? 50 : 10;
    if (!this.grid || this.grid.userData.size !== gridSize) {
      if (this.grid) {
        this.scene.remove(this.grid);
        this.grid.geometry.dispose();
        for (const material of Array.isArray(this.grid.material) ? this.grid.material : [this.grid.material]) material.dispose();
      }
      this.grid = new THREE.GridHelper(gridSize, Math.round(gridSize / spacing), 0x9eb2cd, 0xc8d5e7);
      this.grid.rotation.x = Math.PI / 2;
      this.grid.material.transparent = true;
      this.grid.material.opacity = 0.45;
      this.grid.userData.size = gridSize;
      this.scene.add(this.grid);
    }
    // Place the grid below the model.
    const groundZ = Math.min(0, bounds.min.z) - Math.max(span * 0.001, 0.12);
    this.grid.position.set(centre.x, centre.y, groundZ - 0.03);
    this.ground.visible = this.showGrid;
    this.ground.position.set(centre.x, centre.y, groundZ);
    this._updateGridVisibility();
    this.ground.scale.setScalar(Math.max(1, span / 1000));
    this.key.position.copy(centre).add(new THREE.Vector3(-span, -span * 1.4, span * 2.3));
    this.key.target.position.copy(centre);
    const shadowExtent = span * 1.4;
    Object.assign(this.key.shadow.camera, {
      left: -shadowExtent, right: shadowExtent, top: shadowExtent, bottom: -shadowExtent,
      near: Math.max(0.1, span * 0.01), far: span * 8
    });
    this.key.shadow.camera.updateProjectionMatrix();
  }

  _updateGridVisibility() {
    if (!this.grid) return false;
    // Hide the grid when viewing the model from underneath.
    const visible = Boolean(this.showGrid && this.hasVisibleGeometry
      && this.camera.position.z >= this.ground.position.z);
    if (this.grid.visible === visible) return false;
    this.grid.visible = visible;
    return true;
  }

  async setMode(mode) {
    this.mode = mode === 'print' ? 'print' : 'assembly';
    const part = this.project?.parts?.find(item => item.id === this.selected);
    if (this.mode === 'print' && !part?.print_url) this.selected = this.project?.parts?.find(item => item.print_url)?.id || null;
    this._updateMeshes();
    this.setView('iso');
  }

  setSelected(id) {
    if (id !== null && !this.meshes.has(id)) return;
    const changed = this.selected !== id;
    this.selected = id;
    if (this.mode === 'print' && !id) this.selected = this.project?.parts?.find(part => part.print_url)?.id || null;
    this._updateMeshes();
    if (changed && this.mode === 'print') this.setView('iso');
  }

  setVisible(id, visible) {
    this.visibility.set(id, Boolean(visible));
    this._updateMeshes();
  }

  setExplode(value) {
    const number = Number(value);
    const next = Math.min(2, Math.max(0, Number.isFinite(number) ? number : 0));
    if (next === this.explode) return;
    this.explode = next;
    this._updateMeshes();
    if (this.mode === 'assembly') this.setView('fit');
  }

  _appearanceLighting() {
    // Colour mode uses balanced daylight so the white stucco retains its
    // mouldings and the roof, floors and garden do not wash out.
    const colour = this.appearance === 'colour' && this.hasAppearance;
    this.renderer.toneMappingExposure = colour ? 0.85 : 1.35;
    this.ambient.intensity = colour ? 1.05 : 2.2;
    this.key.intensity = colour ? 2.1 : 3.2;
    this.key.color.set(colour ? 0xfffcf6 : 0xfff5e6);
    this.fill.intensity = colour ? 0.7 : 1.5;
    this.rim.intensity = colour ? 0.45 : 0.8;
  }

  setAppearance(value) {
    this.appearance = value === 'wireframe' ? 'wireframe'
      : value === 'colour' && this.hasAppearance ? 'colour' : 'shaded';
    this._appearanceLighting();
    this._updateMeshes();
  }

  setGrid(value) {
    this.showGrid = Boolean(value);
    this._updateGridVisibility();
    this.ground.visible = this.showGrid && Boolean(this.hasVisibleGeometry);
    this.requestRender();
  }

  setSolo(id) {
    this.solo = id && this.meshes.has(id) ? id : null;
    this._updateMeshes();
    this.setView('fit');
  }

  setView(view = 'iso') {
    const bounds = this._visibleBounds();
    if (bounds.isEmpty()) return;
    const size = bounds.getSize(new THREE.Vector3());
    const centre = bounds.getCenter(new THREE.Vector3());
    const maxSize = Math.max(size.x, size.y, size.z, 1);
    const directions = {
      iso: [-1.2, -1.7, 1.5], front: [0, -1, 0], rear: [0, 1, 0],
      left: [-1, 0, 0], right: [1, 0, 0], top: [0, 0, 1], bottom: [0, 0, -1]
    };
    let direction;
    if (view === 'fit') direction = this.camera.position.clone().sub(this.controls.target).normalize();
    else direction = new THREE.Vector3(...(directions[view] || directions.iso)).normalize();
    if (!direction.lengthSq()) direction = new THREE.Vector3(-1.2, -1.7, 1.5).normalize();
    this.camera.up.set(0, 0, 1);
    if (Math.abs(direction.z) > 0.999) this.camera.up.set(0, 1, 0);
    const fov = THREE.MathUtils.degToRad(this.camera.fov);
    const horizontalFov = 2 * Math.atan(Math.tan(fov / 2) * this.camera.aspect);
    const limitingFov = Math.min(fov, horizontalFov);
    // Bounding sphere fits every orbit orientation, including narrow windows.
    const radius = Math.max(size.length() / 2, 1);
    const distance = radius / Math.sin(limitingFov / 2) * 1.12;
    this.camera.position.copy(centre).addScaledVector(direction, distance);
    this.camera.near = Math.max(0.01, maxSize / 1000);
    this.camera.far = Math.max(distance + maxSize * 100, 1000);
    this.camera.updateProjectionMatrix();
    this.controls.target.copy(centre);
    this.controls.minDistance = Math.max(0.1, maxSize * 0.025);
    this.controls.maxDistance = maxSize * 30;
    this.controls.update();
    this.requestRender();
  }

  getStats(id = this.selected, mode = this.mode) {
    const part = this.project?.parts?.find(item => item.id === id);
    const geometry = this.geometryCache.get(mode === 'print' ? part?.print_url : part?.assembly_url);
    if (!geometry) return null;
    return {
      dimensions: geometry.boundingBox.getSize(new THREE.Vector3()).toArray(),
      triangles: (geometry.index?.count || geometry.getAttribute('position').count) / 3
    };
  }

  dispose() {
    if (this.disposed) return;
    this.disposed = true;
    this.generation += 1;
    this.loadAbort?.abort();
    cancelAnimationFrame(this.animationFrame);
    this.events.abort();
    this.resizeObserver.disconnect();
    this.controls.dispose();
    this._clearMeshes();
    for (const geometry of this.geometryCache.values()) geometry.dispose();
    this.geometryCache.clear();
    this.ground.geometry.dispose();
    this.ground.material.dispose();
    if (this.grid) {
      this.grid.geometry.dispose();
      for (const material of Array.isArray(this.grid.material) ? this.grid.material : [this.grid.material]) material.dispose();
    }
    this.key.shadow.map?.dispose();
    this.renderer.dispose();
    this.renderer.forceContextLoss();
    this.canvas.remove();
  }
}

export default PartViewer;
