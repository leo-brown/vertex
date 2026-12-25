import { Color, Float32BufferAttribute } from './vendor/three.module.js';

/** Detailed surface colours take priority over the part's saved preview colour.
 * Resolve the fallback per part: two parts may share one cached STL geometry.
 */
export function appearanceForPart(geometry, part) {
  return geometry?.userData.surfaceAppearance ?? {
    color: /^#[0-9a-f]{6}$/i.test(part?.color) ? part.color : '#c9c1b3'
  };
}

/** Read a project colour palette and its per-STL facet runs. */
export function parseAppearance(document) {
  if (document?.schema_version !== 1 || !Array.isArray(document.palette) || !document.palette.length
      || document.palette.some(entry => !/^#[0-9a-f]{6}$/i.test(entry?.color))
      || !document.meshes || typeof document.meshes !== 'object' || Array.isArray(document.meshes)) {
    throw new Error('Invalid material-colour data');
  }
  return document;
}

/** Apply a palette to the exact binary STL from which the face runs were built. */
export async function applyFaceColors(geometry, buffer, entry, palette) {
  const positions = geometry.getAttribute('position');
  if (geometry.index || !positions || !Number.isInteger(entry?.triangles)
      || positions.count !== entry.triangles * 3 || !Array.isArray(entry.runs)
      || !/^[0-9a-f]{64}$/i.test(entry.sha256 ?? '')) {
    throw new Error('Material colours do not match this mesh');
  }
  // The checksum protects against a regenerated STL with the same triangle count.
  // HTTPS and the local viewer both support Web Crypto.
  if (globalThis.crypto?.subtle) {
    const digest = await crypto.subtle.digest('SHA-256', buffer);
    const hex = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('');
    if (hex !== entry.sha256.toLowerCase()) throw new Error('The STL has changed since its colours were generated');
  }
  let faceCount = 0;
  for (const run of entry.runs) {
    if (!Array.isArray(run) || run.length !== 2) throw new Error('Invalid material run');
    const [index, count] = run;
    if (!Number.isInteger(index) || index < 0 || index >= palette.length
        || !Number.isInteger(count) || count <= 0) throw new Error('Invalid material run');
    faceCount += count;
    if (faceCount > entry.triangles) throw new Error('Material runs exceed the mesh');
  }
  if (faceCount !== entry.triangles) throw new Error('Incomplete material colours');

  // A uniformly painted piece can use an ordinary material, saving a large
  // vertex-colour buffer on meshes such as the staircase and bathtub.
  if (entry.runs.length === 1) {
    geometry.userData.surfaceAppearance = { color: palette[entry.runs[0][0]].color };
    return;
  }
  const colors = palette.map(entry => new Color(entry.color));
  const values = new Float32Array(positions.count * 3);
  let offset = 0;
  for (const [index, count] of entry.runs) {
    const color = colors[index];
    const end = offset + count * 9;
    while (offset < end) {
      values[offset++] = color.r;
      values[offset++] = color.g;
      values[offset++] = color.b;
    }
  }
  geometry.setAttribute('color', new Float32BufferAttribute(values, 3));
  geometry.userData.surfaceAppearance = { vertexColors: true };
}
