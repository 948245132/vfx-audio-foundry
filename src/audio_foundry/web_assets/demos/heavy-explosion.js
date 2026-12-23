import * as THREE from "three";

export default function createVFX() {
  const group = new THREE.Group();
  group.name = "heavy-explosion";

  const blastGeo = new THREE.SphereGeometry(0.55, 24, 16);
  const blastMat = new THREE.MeshBasicMaterial({
    color: 0xff8c3b, transparent: true, opacity: 0, blending: THREE.AdditiveBlending, depthWrite: false
  });
  const blast = new THREE.Mesh(blastGeo, blastMat);
  blast.position.y = 0.9;

  const waveGeo = new THREE.TorusGeometry(0.65, 0.1, 12, 42);
  const waveMat = new THREE.MeshBasicMaterial({
    color: 0xffd18c, transparent: true, opacity: 0, blending: THREE.AdditiveBlending, depthWrite: false
  });
  const wave = new THREE.Mesh(waveGeo, waveMat);
  wave.rotation.x = Math.PI / 2;
  wave.position.y = 0.15;

  const count = 120;
  const pos = new Float32Array(count * 3);
  const vels = Array.from({ length: count }, (_, i) => {
    const a = (i / count) * Math.PI * 2 * 5;
    const sp = 2.0 + (i % 9) * 0.55;
    return new THREE.Vector3(Math.cos(a) * sp, 1.8 + (i % 7) * 0.7, Math.sin(a) * sp);
  });
  const sparkGeo = new THREE.BufferGeometry();
  sparkGeo.setAttribute("position", new THREE.BufferAttribute(pos, 3));
  const sparkMat = new THREE.PointsMaterial({
    color: 0xffb35c, size: 0.16, transparent: true, opacity: 0,
    blending: THREE.AdditiveBlending, depthWrite: false
  });
  const sparks = new THREE.Points(sparkGeo, sparkMat);

  group.add(blast, wave, sparks);
  let age = 0, hitAge = -1;

  function reset() {
    age = 0; hitAge = -1;
    blast.scale.setScalar(0.35); blastMat.opacity = 0.25;
    wave.scale.setScalar(0.5); waveMat.opacity = 0;
    sparkMat.opacity = 0;
    pos.fill(0);
    sparkGeo.attributes.position.needsUpdate = true;
  }

  function hit() { hitAge = 0; }

  function update(dt) {
    age += dt;
    if (hitAge < 0) {
      const charge = Math.min(1, age / 0.28);
      blast.scale.setScalar(0.35 + 0.4 * Math.sin(charge * Math.PI));
      blastMat.opacity = 0.25 + 0.4 * charge;
      return;
    }
    hitAge += dt;
    const u = Math.min(1, hitAge / 0.72);
    blast.scale.setScalar(0.9 + u * 5.2);
    blastMat.opacity = Math.max(0, 0.92 * (1 - u));
    wave.scale.setScalar(1 + u * 8.2);
    waveMat.opacity = Math.max(0, 0.85 * (1 - u));
    sparkMat.opacity = Math.max(0, 1 - u);
    for (let i = 0; i < count; i++) {
      const v = vels[i];
      pos[i * 3] = v.x * hitAge;
      pos[i * 3 + 1] = Math.max(0.04, 0.9 + v.y * hitAge - 4.6 * hitAge * hitAge);
      pos[i * 3 + 2] = v.z * hitAge;
    }
    sparkGeo.attributes.position.needsUpdate = true;
  }

  function dispose() {
    blastGeo.dispose(); blastMat.dispose();
    waveGeo.dispose(); waveMat.dispose();
    sparkGeo.dispose(); sparkMat.dispose();
  }

  reset();
  return { group, duration: 1.28, hit, reset, update, dispose };
}
