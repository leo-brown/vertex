import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { BufferGeometry, Float32BufferAttribute, Group, Color } from '../vertex/static/vendor/three.module.js';
import { appearanceForPart, applyFaceColors, parseAppearance } from '../vertex/static/material-colors.js';
import { PartViewer } from '../vertex/static/scene.js';

test('parts sharing an STL keep independent saved colours without a surface palette', () => {
  const geometry = new BufferGeometry();
  assert.equal(appearanceForPart(geometry, { color: '#387da1' }).color, '#387da1');
  assert.equal(appearanceForPart(geometry, { color: '#f0963b' }).color, '#f0963b');
  assert.deepEqual(geometry.userData, {});
});

test('missing or invalid saved colours receive a usable neutral colour', () => {
  for (const color of [undefined, null, '', 'invalid']) {
    assert.equal(appearanceForPart(undefined, { color }).color, '#c9c1b3');
  }
  assert.equal(appearanceForPart(undefined, { color: '#BAC0C4' }).color, '#BAC0C4');
});

test('detailed uniform and vertex surface colours take priority over part colours', () => {
  const geometry = new BufferGeometry();
  for (const paint of [{ color: '#f1ebdd' }, { vertexColors: true }]) {
    geometry.userData.surfaceAppearance = paint;
    assert.equal(appearanceForPart(geometry, { color: '#387da1' }), paint);
  }
});

test('matching detailed colour data still paints individual faces', async () => {
  const geometry = new BufferGeometry();
  geometry.setAttribute('position', new Float32BufferAttribute(new Float32Array(18), 3));
  const buffer = new Uint8Array([1, 2, 3]).buffer;
  const palette = [{ color: '#ffffff' }, { color: '#000000' }];
  const entry = { triangles: 2, sha256: createHash('sha256').update(new Uint8Array(buffer)).digest('hex'), runs: [[0, 1], [1, 1]] };
  const data = parseAppearance({ schema_version: 1, palette, meshes: { 'body.stl': entry } });
  await applyFaceColors(geometry, buffer, data.meshes['body.stl'], data.palette);
  assert.equal(appearanceForPart(geometry, { color: '#387da1' }).vertexColors, true);
  assert.deepEqual(Array.from(geometry.getAttribute('color').array.slice(0, 9)), new Array(9).fill(1));
  assert.deepEqual(Array.from(geometry.getAttribute('color').array.slice(9)), new Array(9).fill(0));
});

test('a stale surface palette falls back to the part colour', async () => {
  const geometry = new BufferGeometry();
  geometry.setAttribute('position', new Float32BufferAttribute(new Float32Array(9), 3));
  const buffer = new Uint8Array([1, 2, 3]).buffer;
  await assert.rejects(applyFaceColors(geometry, buffer,
    { triangles: 1, sha256: '0'.repeat(64), runs: [[0, 1]] }, [{ color: '#ffffff' }]), /STL has changed/);
  assert.equal(appearanceForPart(geometry, { color: '#387da1' }).color, '#387da1');
});

// Exercise the actual STL-loading and material-switching code without a GPU.
function viewerFixture() {
  return Object.assign(Object.create(PartViewer.prototype), {
    generation: 0, geometryCache: new Map(), meshes: new Map(),
    modelGroup: new Group(), fixtureGroup: new Group(), visibility: new Map(),
    renderer: {}, ambient: {}, key: { color: new Color() }, fill: {}, rim: {},
    _updateGround() {}, setView() {}
  });
}

function triangleStl() {
  const buffer = new ArrayBuffer(134);
  const view = new DataView(buffer);
  view.setUint32(80, 1, true);
  view.setFloat32(92, 1, true);
  view.setFloat32(108, 1, true);
  view.setFloat32(124, 1, true);
  return buffer;
}

const sharedParts = [
  { id: 'blue', color: '#387da1', assembly: 'body.stl', assembly_url: '/body.stl', print: 'body.stl', print_url: '/body.stl' },
  { id: 'orange', color: '#f0963b', assembly: 'body.stl', assembly_url: '/body.stl', print: 'body.stl', print_url: '/body.stl' }
];

test('a project without appearance data supports Colour in assembly and print modes', async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response(triangleStl());
  try {
    const viewer = viewerFixture();
    await viewer.setProject({ parts: sharedParts });
    assert.equal(viewer.hasAppearance, true);
    assert.equal(viewer.appearance, 'colour');
    assert.equal(viewer.appearanceNotice, '');
    assert.equal(viewer.meshes.get('blue').material.color.getHexString(), '387da1');
    assert.equal(viewer.meshes.get('orange').material.color.getHexString(), 'f0963b');
    viewer.setAppearance('wireframe');
    assert.equal(viewer.meshes.get('blue').material.wireframe, true);
    viewer.setAppearance('colour');
    assert.equal(viewer.meshes.get('blue').material.wireframe, false);
    assert.equal(viewer.renderer.toneMappingExposure, .85);
    await viewer.setMode('print');
    viewer.setSelected('orange');
    assert.equal(viewer.meshes.get('orange').visible, true);
    assert.equal(viewer.meshes.get('blue').visible, false);
    assert.equal(viewer.meshes.get('orange').material.color.getHexString(), 'f0963b');
  } finally { globalThis.fetch = originalFetch; }
});

test('project loading preserves valid surface colours and recovers from stale colours', async () => {
  const originalFetch = globalThis.fetch;
  const buffer = triangleStl();
  const entry = { triangles: 1, runs: [[0, 1]], sha256: createHash('sha256').update(new Uint8Array(buffer)).digest('hex') };
  const appearance = { schema_version: 1, palette: [{ color: '#e5d1a7' }], meshes: { 'body.stl': entry } };
  globalThis.fetch = async url => url === '/appearance.json'
    ? Response.json(appearance) : new Response(buffer);
  try {
    const viewer = viewerFixture();
    const project = { parts: sharedParts, appearance_url: '/appearance.json' };
    await viewer.setProject(project);
    assert.equal(viewer.meshes.get('blue').material.color.getHexString(), 'e5d1a7');
    assert.equal(viewer.appearanceNotice, '');
    entry.sha256 = '0'.repeat(64);
    await viewer.setProject(project);
    assert.equal(viewer.hasAppearance, true);
    assert.equal(viewer.appearance, 'colour');
    assert.match(viewer.appearanceNotice, /saved part colours/);
    assert.equal(viewer.meshes.get('blue').material.color.getHexString(), '387da1');
    assert.equal(viewer.meshes.get('orange').material.color.getHexString(), 'f0963b');
  } finally { globalThis.fetch = originalFetch; }
});
