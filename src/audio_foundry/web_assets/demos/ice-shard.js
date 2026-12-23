import * as THREE from "three";

export default function createVFX() {
  const group = new THREE.Group();
  group.name = "ice-shard";

  const spearGeo = new THREE.ConeGeometry(0.22, 1.5, 6);
  spearGeo.rotateZ(-Math.PI / 2);
  const spearMat = new THREE.MeshStandardMaterial({
    color: 0x9be8ff, emissive: 0x2a95cc, emissiveIntensity: 0.9, roughness: 0.15, metalness: 0.25,
    transparent: true, opacity: 0.92
  });
  const spear = new THREE.Mesh(spearGeo, spearMat);

  const shards = new THREE.Group();
  const shardGeo = new THREE.OctahedronGeometry(0.16, 0);
  const shardMat = new THREE.MeshBasicMaterial({
    color: 0xcdf6ff, transparent: true, opacity: 0.9, blending: THREE.AdditiveBlending, depthWrite: false
  });
  const pieces = Array.from({ length: 24 }, (_, i) => {
    const mesh = new THREE.Mesh(shardGeo, shardMat);
    const a = (i / 24) * Math.PI * 2;
    const y = ((i % 5) - 2) * 0.55;
    mesh.userData.vel = new THREE.Vector3(Math.cos(a) * (2.2 + (i % 4) * 0.6), y + 1.2, Math.sin(a) * (2.2 + (i % 3) * 0.6));
    shards.add(mesh);
    return mesh;
  });

  const ringGeo = new THREE.RingGeometry(0.2, 0.36, 6);
  const ringMat = new THREE.MeshBasicMaterial({
    color: 0x7fd8ff, transparent: true, opacity: 0, side: THREE.DoubleSide,
    blending: THREE.AdditiveBlending, depthWrite: false
  });
  const ring = new THREE.Mesh(ringGeo, ringMat);
  ring.rotation.x = -Math.PI / 2;

  group.add(spear, shards, ring);

  const dir = new THREE.Vector3(1, 0, 0);
  let speed = 5.0, age = 0, hitAge = -1, impactPos = new THREE.Vector3();

  function reset() {
    age = 0; hitAge = -1;
    spear.visible = true; spearMat.opacity = 0.92;
    shards.visible = false; ringMat.opacity = 0; ring.scale.setScalar(1);
    pieces.forEach(p => { p.position.set(0, 0, 0); p.scale.setScalar(1); });
  }

  function setDirection(v, s = 5.0) { dir.copy(v).normalize(); speed = s; }

  function hit() {
    if (hitAge >= 0) return;
    hitAge = 0;
    impactPos.copy(group.position);
    spear.visible = false;
    shards.visible = true;
  }

  function update(dt) {
    age += dt;
    if (hitAge < 0) {
      group.position.addScaledVector(dir, speed * dt);
      spear.rotation.x = age * 7;
    } else {
      hitAge += dt;
      group.position.copy(impactPos);
      const u = Math.min(1, hitAge / 0.6);
      shardMat.opacity = Math.max(0, 1 - u);
      ring.scale.setScalar(1 + u * 6.5);
      ringMat.opacity = Math.max(0, 0.8 * (1 - u));
      pieces.forEach((p, i) => {
        const v = p.userData.vel;
        p.position.set(v.x * hitAge, v.y * hitAge - 3.6 * hitAge * hitAge, v.z * hitAge);
        p.rotation.set(age * 9 + i, age * 6, i);
        p.scale.setScalar(Math.max(0.05, 1 - u * 0.85));
      });
    }
  }

  function dispose() {
    spearGeo.dispose(); spearMat.dispose();
    shardGeo.dispose(); shardMat.dispose();
    ringGeo.dispose(); ringMat.dispose();
  }

  reset();
  return { group, duration: 1.5, setDirection, hit, reset, update, dispose };
}
