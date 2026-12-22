/* Gensh — ambient 3D field (three.js). Cheap, smooth, pauses when hidden. */
(function () {
  const canvas = document.getElementById('bg3d');
  if (!canvas || !window.THREE) return;

  const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  let renderer;
  try {
    renderer = new THREE.WebGLRenderer({ canvas, alpha: true, antialias: false, powerPreference: 'high-performance' });
  } catch (e) { return; }

  const DPR = Math.min(window.devicePixelRatio || 1, 1.5);
  renderer.setPixelRatio(DPR);
  renderer.setClearColor(0x000000, 0);

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(58, 1, 0.1, 200);
  camera.position.set(0, 0, 16);

  function makeField(count, spread, size, opacity, color) {
    const g = new THREE.BufferGeometry();
    const pos = new Float32Array(count * 3);
    for (let i = 0; i < count; i++) {
      pos[i * 3] = (Math.random() - 0.5) * spread;
      pos[i * 3 + 1] = (Math.random() - 0.5) * spread * 0.7;
      pos[i * 3 + 2] = (Math.random() - 0.5) * spread * 0.6;
    }
    g.setAttribute('position', new THREE.BufferAttribute(pos, 3));
    const m = new THREE.PointsMaterial({
      color, size, transparent: true, opacity,
      depthWrite: false, blending: THREE.AdditiveBlending, sizeAttenuation: true
    });
    const p = new THREE.Points(g, m);
    scene.add(p);
    return p;
  }

  const near = makeField(420, 26, 0.055, 0.55, 0x30d158);
  const far = makeField(700, 60, 0.03, 0.28, 0x7dffa6);

  const pointer = { x: 0, y: 0 };
  const target = { x: 0, y: 0 };
  window.addEventListener('pointermove', (e) => {
    target.x = (e.clientX / window.innerWidth - 0.5) * 2;
    target.y = (e.clientY / window.innerHeight - 0.5) * 2;
  }, { passive: true });

  function resize() {
    const w = window.innerWidth, h = window.innerHeight;
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
  }
  window.addEventListener('resize', resize, { passive: true });
  resize();

  let raf = 0, running = true, t = 0, last = 0;
  function loop(now) {
    raf = requestAnimationFrame(loop);
    if (!running) return;
    if (now - last < 1000 / 40) return;
    const dt = Math.min(50, now - last || 16);
    last = now;
    t += dt * 0.00012;

    pointer.x += (target.x - pointer.x) * 0.045;
    pointer.y += (target.y - pointer.y) * 0.045;

    camera.position.x = pointer.x * 1.6;
    camera.position.y = -pointer.y * 1.0;
    camera.lookAt(0, 0, 0);

    near.rotation.y = t * 0.6;
    near.rotation.x = Math.sin(t * 0.5) * 0.08;
    far.rotation.y = -t * 0.25;
    far.position.y = Math.sin(t * 0.8) * 0.4;

    renderer.render(scene, camera);
  }
  raf = requestAnimationFrame(loop);

  document.addEventListener('visibilitychange', () => {
    running = !document.hidden;
    if (running) { last = 0; }
  });
  if (reduce) running = false;
})();
