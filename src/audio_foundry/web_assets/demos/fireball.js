import * as THREE from "three";

export default function createVFX() {
  const group = new THREE.Group();
  group.name = "fireball";

  const coreGeo = new THREE.SphereGeometry(0.38, 24, 16);
  const coreMat = new THREE.MeshBasicMaterial({ color: 0xffe29a, transparent: true, opacity: 1 });
  const core = new THREE.Mesh(coreGeo, coreMat);

  const haloGeo = new THREE.SphereGeometry(0.62, 20, 14);
  const haloMat = new THREE.MeshBasicMaterial({
    color: 0xff621a, transparent: true, opacity: 0.55, blending: THREE.AdditiveBlending, depthWrite: false
  });
  const halo = new THREE.Mesh(haloGeo, haloMat);

  const ringGeo = new THREE.RingGeometry(0.3, 0.52, 32);
  const ringMat = new THREE.MeshBasicMaterial({
    color: 0xffa63d, transparent: true, opacity: 0, side: THREE.DoubleSide,
    blending: THREE.AdditiveBlending, depthWrite: false
  });
  const ring = new THREE.Mesh(ringGeo, ringMat);
  ring.rotation.x = -Math.PI / 2;

  const count = 90;
  const positions = new Float32Array(count * 3);
  const velocities = Array.from({ length: count }, (_, i) => {
    const a = (i / count) * Math.PI * 2 * 3;
    const r = 1.6 + (i % 7) * 0.45;
    return new THREE.Vector3(Math.cos(a) * r, ((i % 9) - 3) * 0.42, Math.sin(a) * r);
  });
  const sparkGeo = new THREE.BufferGeometry();
  sparkGeo.setAttribute("position", new THREE.BufferAttribute(positions, 3));
  const sparkMat = new THREE.PointsMaterial({
    color: 0xffb357, size: 0.14, transparent: true, opacity: 0.9,
    blending: THREE.AdditiveBlending, depthWrite: false
  });
  const sparks = new THREE.Points(sparkGeo, sparkMat);

  group.add(core, halo, ring, sparks);

  const dir = new THREE.Vector3(1, 0, 0);
  let speed = 5.5, age = 0, hitAge = -1, impactPos = new THREE.Vector3();

  function reset() {
    age = 0; hitAge = -1;
    core.visible = halo.visible = true;
    core.scale.setScalar(1); halo.scale.setScalar(1);
    coreMat.opacity = 1; haloMat.opacity = 0.55;
    ringMat.opacity = 0; ring.scale.setScalar(1);
    sparkMat.opacity = 0.85;
    for (let i = 0; i < count; i++) {
      positions[i * 3] = -(i / count) * 1.4;
      positions[i * 3 + 1] = Math.sin(i * 1.7) * 0.22;
      positions[i * 3 + 2] = Math.cos(i * 1.3) * 0.22;
    }
    sparkGeo.attributes.position.needsUpdate = true;
  }

  function setDirection(v, s = 5.5) {
    dir.copy(v).normalize();
    speed = s;
  }

  function hit() {
    if (hitAge >= 0) return;
    hitAge = 0;
    impactPos.copy(group.position);
  }

  function update(dt) {
    age += dt;
    if (hitAge < 0) {
      group.position.addScaledVector(dir, speed * dt);
      const pulse = 1 + 0.14 * Math.sin(age * 28);
      core.scale.setScalar(pulse);
      halo.scale.setScalar(pulse * 1.15);
      for (let i = 0; i < count; i++) {
        const t = ((age * 3.2 + i / count) % 1);
        positions[i * 3] = -dir.x * t * 2.2 + Math.sin(age * 18 + i) * 0.18 * t;
        positions[i * 3 + 1] = Math.cos(age * 14 + i * 2.1) * 0.26 * (1 - t * 0.4);
        positions[i * 3 + 2] = Math.sin(age * 16 + i * 1.5) * 0.26 * (1 - t * 0.4);
      }
    } else {
      hitAge += dt;
      group.position.copy(impactPos);
      const u = Math.min(1, hitAge / 0.55);
      core.scale.setScalar(1 + u * 3.8);
      halo.scale.setScalar(1.2 + u * 5.2);
      coreMat.opacity = Math.max(0, 1 - u * 1.4);
      haloMat.opacity = Math.max(0, 0.7 * (1 - u));
      ring.scale.setScalar(1 + u * 7.5);
      ringMat.opacity = Math.max(0, 0.85 * (1 - u));
      sparkMat.opacity = Math.max(0, 1 - u * 1.1);
      for (let i = 0; i < count; i++) {
        const v = velocities[i];
        positions[i * 3] = v.x * hitAge * 2.1;
        positions[i * 3 + 1] = v.y * hitAge * 2.1 - 3.2 * hitAge * hitAge;
        positions[i * 3 + 2] = v.z * hitAge * 2.1;
      }
    }
    sparkGeo.attributes.position.needsUpdate = true;
  }

  function dispose() {
    coreGeo.dispose(); coreMat.dispose();
    haloGeo.dispose(); haloMat.dispose();
    ringGeo.dispose(); ringMat.dispose();
    sparkGeo.dispose(); sparkMat.dispose();
  }

  reset();
  return { group, duration: 1.35, setDirection, hit, reset, update, dispose };
}
