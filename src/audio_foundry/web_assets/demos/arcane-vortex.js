import * as THREE from "three";

export default function createVFX() {
  const group = new THREE.Group();
  group.name = "arcane-vortex";

  const count = 180;
  const pos = new Float32Array(count * 3);
  const geo = new THREE.BufferGeometry();
  geo.setAttribute("position", new THREE.BufferAttribute(pos, 3));
  const mat = new THREE.PointsMaterial({
    color: 0x67f0d2, size: 0.13, transparent: true, opacity: 0.9,
    blending: THREE.AdditiveBlending, depthWrite: false
  });
  const pts = new THREE.Points(geo, mat);

  const torusGeo = new THREE.TorusGeometry(1.4, 0.06, 12, 48);
  const torusMat = new THREE.MeshBasicMaterial({
    color: 0xb08aff, transparent: true, opacity: 0.7, blending: THREE.AdditiveBlending, depthWrite: false
  });
  const torus = new THREE.Mesh(torusGeo, torusMat);
  torus.rotation.x = Math.PI / 2;
  torus.position.y = 0.2;

  group.add(pts, torus);
  let age = 0, burst = 0;

  function reset() {
    age = 0; burst = 0;
    mat.opacity = 0.9; torusMat.opacity = 0.7; torus.scale.setScalar(1);
  }

  function hit() { burst = 1; }

  function update(dt) {
    age += dt;
    burst = Math.max(0, burst - dt * 1.9);
    const expand = 1 + burst * 1.3;
    torus.rotation.z = age * 2.4;
    torus.scale.setScalar(expand);
    torusMat.opacity = 0.55 + burst * 0.45;
    for (let i = 0; i < count; i++) {
      const f = i / count;
      const h = (f * 4.2 + age * 1.4) % 4.2;
      const r = (0.4 + h * 0.45) * expand;
      const a = f * Math.PI * 10 + age * (3.6 + burst * 4);
      pos[i * 3] = Math.cos(a) * r;
      pos[i * 3 + 1] = h;
      pos[i * 3 + 2] = Math.sin(a) * r;
    }
    geo.attributes.position.needsUpdate = true;
  }

  function dispose() { geo.dispose(); mat.dispose(); torusGeo.dispose(); torusMat.dispose(); }
  reset();
  return { group, duration: 2.2, hit, reset, update, dispose };
}
