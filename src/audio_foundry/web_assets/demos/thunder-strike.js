import * as THREE from "three";

export default function createVFX() {
  const group = new THREE.Group();
  group.name = "thunder-strike";

  const segs = 14;
  const boltPos = new Float32Array((segs + 1) * 3);
  const boltGeo = new THREE.BufferGeometry();
  boltGeo.setAttribute("position", new THREE.BufferAttribute(boltPos, 3));
  const boltMat = new THREE.LineBasicMaterial({ color: 0xc9e8ff, transparent: true, opacity: 0 });
  const bolt = new THREE.Line(boltGeo, boltMat);

  const flashGeo = new THREE.CylinderGeometry(0.14, 0.32, 7.5, 12, 1, true);
  const flashMat = new THREE.MeshBasicMaterial({
    color: 0x73b9ff, transparent: true, opacity: 0, side: THREE.DoubleSide,
    blending: THREE.AdditiveBlending, depthWrite: false
  });
  const flash = new THREE.Mesh(flashGeo, flashMat);
  flash.position.y = 3.75;

  const ringGeo = new THREE.RingGeometry(0.35, 0.72, 36);
  const ringMat = new THREE.MeshBasicMaterial({
    color: 0x9cd2ff, transparent: true, opacity: 0, side: THREE.DoubleSide,
    blending: THREE.AdditiveBlending, depthWrite: false
  });
  const ring = new THREE.Mesh(ringGeo, ringMat);
  ring.rotation.x = -Math.PI / 2;
  ring.position.y = 0.05;

  group.add(bolt, flash, ring);
  let age = 0, hitAge = -1;

  function jitterBolt(seed) {
    for (let i = 0; i <= segs; i++) {
      const t = i / segs;
      const amp = Math.sin(t * Math.PI) * 0.55;
      boltPos[i * 3] = Math.sin(seed * 23 + i * 4.7) * amp;
      boltPos[i * 3 + 1] = (1 - t) * 7.5;
      boltPos[i * 3 + 2] = Math.cos(seed * 19 + i * 3.1) * amp;
    }
    boltGeo.attributes.position.needsUpdate = true;
  }

  function reset() {
    age = 0; hitAge = -1;
    boltMat.opacity = 0; flashMat.opacity = 0; ringMat.opacity = 0;
    ring.scale.setScalar(0.6);
    jitterBolt(1);
  }

  function hit() {
    hitAge = 0;
    jitterBolt(age + 1.3);
  }

  function update(dt) {
    age += dt;
    if (hitAge < 0) {
      ring.scale.setScalar(0.5 + 0.6 * Math.min(1, age / 0.28));
      ringMat.opacity = 0.28 * Math.min(1, age / 0.2);
      return;
    }
    hitAge += dt;
    const u = Math.min(1, hitAge / 0.58);
    if (hitAge < 0.24) jitterBolt(Math.floor(hitAge * 45));
    const flicker = hitAge < 0.24 ? (0.65 + 0.35 * Math.sin(hitAge * 90)) : 1;
    boltMat.opacity = Math.max(0, (1 - u * 1.3) * flicker);
    flashMat.opacity = Math.max(0, 0.72 * (1 - u * 1.4) * flicker);
    flash.scale.set(1 + u * 2.2, 1, 1 + u * 2.2);
    ring.scale.setScalar(1 + u * 7.2);
    ringMat.opacity = Math.max(0, 0.9 * (1 - u));
  }

  function dispose() {
    boltGeo.dispose(); boltMat.dispose();
    flashGeo.dispose(); flashMat.dispose();
    ringGeo.dispose(); ringMat.dispose();
  }

  reset();
  return { group, duration: 1.12, hit, reset, update, dispose };
}
