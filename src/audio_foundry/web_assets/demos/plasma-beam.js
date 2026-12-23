import * as THREE from "three";

export default function createVFX() {
  const group = new THREE.Group();
  group.name = "plasma-beam";

  const coreGeo = new THREE.CylinderGeometry(0.11, 0.11, 1, 16, 1, true);
  coreGeo.rotateZ(Math.PI / 2);
  const coreMat = new THREE.MeshBasicMaterial({
    color: 0xe6fbff, transparent: true, opacity: 0.95, blending: THREE.AdditiveBlending, depthWrite: false
  });
  const core = new THREE.Mesh(coreGeo, coreMat);

  const glowGeo = new THREE.CylinderGeometry(0.32, 0.32, 1, 16, 1, true);
  glowGeo.rotateZ(Math.PI / 2);
  const glowMat = new THREE.MeshBasicMaterial({
    color: 0x3ec5ff, transparent: true, opacity: 0.45, side: THREE.DoubleSide,
    blending: THREE.AdditiveBlending, depthWrite: false
  });
  const glow = new THREE.Mesh(glowGeo, glowMat);

  const flareGeo = new THREE.SphereGeometry(0.48, 18, 12);
  const flareMat = new THREE.MeshBasicMaterial({
    color: 0x99f0ff, transparent: true, opacity: 0, blending: THREE.AdditiveBlending, depthWrite: false
  });
  const flare = new THREE.Mesh(flareGeo, flareMat);

  group.add(core, glow, flare);
  let age = 0, hitAge = -1, length = 7.2;

  function setEndpoints(a, b) {
    const mid = new THREE.Vector3().addVectors(a, b).multiplyScalar(0.5);
    length = Math.max(0.5, a.distanceTo(b));
    group.position.copy(mid);
    core.scale.set(length, 1, 1);
    glow.scale.set(length, 1, 1);
    flare.position.set(length * 0.5, 0, 0);
  }

  function reset() {
    age = 0; hitAge = -1;
    setEndpoints(new THREE.Vector3(-3.6, 1, 0), new THREE.Vector3(3.6, 1, 0));
    coreMat.opacity = 0.25; glowMat.opacity = 0.15; flareMat.opacity = 0;
  }

  function hit() { hitAge = 0; }

  function update(dt) {
    age += dt;
    const pulse = 1 + 0.18 * Math.sin(age * 42);
    if (hitAge < 0) {
      const charge = Math.min(1, age / 0.35);
      core.scale.set(length * charge, 0.35 + charge * 0.4, 0.35 + charge * 0.4);
      glow.scale.set(length * charge, 0.45 + charge * 0.6, 0.45 + charge * 0.6);
      coreMat.opacity = 0.35 + charge * 0.55;
      glowMat.opacity = 0.2 + charge * 0.3;
    } else {
      hitAge += dt;
      const u = Math.min(1, hitAge / 0.7);
      const decay = Math.max(0, 1 - u);
      core.scale.set(length, pulse * (0.4 + decay * 1.1), pulse * (0.4 + decay * 1.1));
      glow.scale.set(length, pulse * (0.5 + decay * 1.5), pulse * (0.5 + decay * 1.5));
      coreMat.opacity = decay;
      glowMat.opacity = 0.55 * decay;
      flare.scale.setScalar(1 + u * 2.8);
      flareMat.opacity = 0.9 * decay;
    }
  }

  function dispose() {
    coreGeo.dispose(); coreMat.dispose();
    glowGeo.dispose(); glowMat.dispose();
    flareGeo.dispose(); flareMat.dispose();
  }

  reset();
  return { group, duration: 1.4, setEndpoints, hit, reset, update, dispose };
}
