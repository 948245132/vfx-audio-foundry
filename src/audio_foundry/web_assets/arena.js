/* The same classic script boots in two separate globals. No user module ever runs in the host. */
(() => {
"use strict";
const boot = document.currentScript.dataset;
const scriptOrigin = new URL(document.currentScript.src, location.href).origin;
const clamp = (x, lo, hi) => Math.max(lo, Math.min(x, hi));
const editing = el => el?.isContentEditable || /^(INPUT|SELECT|TEXTAREA)$/.test(el?.tagName);
const controlKey = e => !editing(e.target) && !e.ctrlKey && !e.altKey && !e.metaKey &&
    !e.isComposing && /^[1-5 ]$/.test(e.key);
const INTERVAL = 240;

if ("player" in boot) {
    installBridge(boot);
    return;
}

function installBridge({player, category, effect}) {
    const post = (type, props={}) => parent.postMessage({type, ...props}, "*");
    const report = () => post("ERROR");
    addEventListener("error", report);
    addEventListener("unhandledrejection", report);
    addEventListener("keydown", e => {
        if (e.isTrusted && controlKey(e)) {
            e.preventDefault();
            if (!e.repeat) post("KEY", {key:e.key});
        }
    });
    let bridge;
    if (!player) {
        // Drive ordinary single-page RAF loops from the host as well as pages offering
        // an explicit window.vfx/arena:* API. Never give the frame any ballot data.
        let serial = 0;
        const pending = new Map();
        window.requestAnimationFrame = fn => { pending.set(++serial, fn); return serial; };
        window.cancelAnimationFrame = id => pending.delete(id);
        const draw = ms => {
            const queue = [...pending.values()];
            pending.clear();
            queue.forEach(cb => cb(ms));
        };
        bridge = data => {
            const api = window.vfx || window.effect || window;
            const method = {RESET:"reset", PAUSE:"pause", PLAY:"play", STOP:"stop", HIT:"hit",
                            SEEK_MS:"seek", DURATION:"setDuration"}[data.type];
            if (method && typeof api[method] === "function" && !(api === window && method === "stop"))
                api[method](...(data.type === "SEEK_MS" || data.type === "DURATION" ? [data.ms/1000] : []));
            if (data.type === "TICK" || data.type === "SEEK_MS") draw(data.ms);
            dispatchEvent(new CustomEvent("arena:" + data.type, {detail:data}));
        };
    }
    addEventListener("message", e => {
        if (e.source !== parent || !e.data || !bridge) return;
        try { bridge(e.data); } catch { bridge = null; report(); }
    });
    addEventListener("DOMContentLoaded", async () => {
        if (player) bridge = await scenePlayer(player, category, effect, post);
        post("READY");
    }, {once:true});
}

function fallbackCanvas2D(effect, category) {
    const canvas = document.createElement("canvas");
    document.body.append(canvas);
    const ctx = canvas.getContext("2d");
    const palettes = {
        fireball: ["#ffe39a", "#ff7426", "#ff3b14"],
        "ice-shard": ["#ecfcff", "#7be2ff", "#2e8bff"],
        "thunder-strike": ["#ffffff", "#8fd0ff", "#5b7fff"],
        "arcane-vortex": ["#b6ffeb", "#61e1c3", "#a47dff"],
        "plasma-beam": ["#eaffff", "#48d0ff", "#1e6eff"],
        "heavy-explosion": ["#fff0b8", "#ff9436", "#d63c1a"],
    };
    const pal = palettes[effect] || ["#fff2c4", "#61e1c3", "#ffb36a"];
    let position = 0, peak = 500, hitAt = null, playing = false;
    function resize() {
        canvas.width = Math.max(1, Math.round(innerWidth * Math.min(devicePixelRatio, 2)));
        canvas.height = Math.max(1, Math.round(innerHeight * Math.min(devicePixelRatio, 2)));
        canvas.style.width = innerWidth + "px";
        canvas.style.height = innerHeight + "px";
        render();
    }
    function render() {
        const w = canvas.width, h = canvas.height;
        const g = ctx.createRadialGradient(w * .5, h * .55, 10, w * .5, h * .55, Math.max(w, h) * .6);
        g.addColorStop(0, "#1a2434"); g.addColorStop(1, "#090d13");
        ctx.fillStyle = g; ctx.fillRect(0, 0, w, h);
        // Perspective ground grid
        ctx.strokeStyle = "rgba(110,140,175,0.16)";
        ctx.lineWidth = 1;
        for (let i = -6; i <= 6; i++) {
            ctx.beginPath();
            ctx.moveTo(w * .5 + i * w * .07, h * .65);
            ctx.lineTo(w * .5 + i * w * .22, h);
            ctx.stroke();
        }
        const t = position / 1000;
        const p = clamp(position / Math.max(1, peak), 0, 1);
        const cx = category === "projectile" ? w * (0.18 + 0.56 * p) : w * 0.5;
        const cy = h * 0.52;
        const r = Math.min(w, h) * 0.08;
        ctx.save();
        ctx.globalCompositeOperation = "lighter";
        if (hitAt === null) {
            if (category === "beam") {
                const bx = w * 0.14, ex = bx + (w * 0.72) * Math.min(1, p * 1.2);
                ctx.strokeStyle = pal[1]; ctx.lineWidth = r * 0.65;
                ctx.beginPath(); ctx.moveTo(bx, cy); ctx.lineTo(ex, cy); ctx.stroke();
                ctx.strokeStyle = pal[0]; ctx.lineWidth = r * 0.24;
                ctx.beginPath(); ctx.moveTo(bx, cy); ctx.lineTo(ex, cy); ctx.stroke();
            } else {
                const rad = r * (0.9 + 0.16 * Math.sin(t * 28));
                const orb = ctx.createRadialGradient(cx, cy, rad * 0.1, cx, cy, rad * 2.2);
                orb.addColorStop(0, pal[0]); orb.addColorStop(0.45, pal[1]); orb.addColorStop(1, "transparent");
                ctx.fillStyle = orb; ctx.beginPath(); ctx.arc(cx, cy, rad * 2.2, 0, Math.PI * 2); ctx.fill();
                for (let i = 0; i < 18; i++) {
                    const a = t * 5 + i * 0.9;
                    const px = category === "projectile" ? cx - ((i / 18) * w * 0.18) : cx + Math.cos(a) * rad * (1 + i * 0.08);
                    const py = category === "projectile" ? cy + Math.sin(a * 2) * rad * 0.45 : cy + Math.sin(a) * rad * 0.8 - (i * 2);
                    ctx.fillStyle = pal[i % 2];
                    ctx.beginPath(); ctx.arc(px, py, Math.max(2, rad * 0.14), 0, Math.PI * 2); ctx.fill();
                }
            }
        } else {
            const dt = Math.max(0, (position - hitAt) / 1000);
            const u = clamp(dt / 0.6, 0, 1);
            const alpha = Math.max(0, 1 - u);
            const hx = category === "projectile" ? w * 0.74 : w * 0.5;
            if (effect === "thunder-strike" && dt < 0.28) {
                ctx.strokeStyle = pal[0]; ctx.lineWidth = 4;
                ctx.beginPath(); ctx.moveTo(hx, 0);
                for (let s = 1; s <= 10; s++) ctx.lineTo(hx + Math.sin(s * 7 + dt * 60) * 28, (s / 10) * cy);
                ctx.stroke();
            }
            ctx.globalAlpha = alpha;
            ctx.strokeStyle = pal[1]; ctx.lineWidth = 5 * (1 - u * 0.6);
            ctx.beginPath(); ctx.ellipse(hx, cy + r * 0.5, r * (1 + u * 4.5), r * (0.4 + u * 1.6), 0, 0, Math.PI * 2); ctx.stroke();
            const burst = ctx.createRadialGradient(hx, cy, 4, hx, cy, r * (1.5 + u * 4.2));
            burst.addColorStop(0, pal[0]); burst.addColorStop(0.5, pal[2]); burst.addColorStop(1, "transparent");
            ctx.fillStyle = burst; ctx.beginPath(); ctx.arc(hx, cy, r * (1.5 + u * 4.2), 0, Math.PI * 2); ctx.fill();
            for (let i = 0; i < 28; i++) {
                const a = (i / 28) * Math.PI * 2;
                const sp = r * (1.2 + (i % 5) * 0.65) * u * 3.5;
                ctx.fillStyle = pal[i % 3];
                ctx.beginPath(); ctx.arc(hx + Math.cos(a) * sp, cy + Math.sin(a) * sp + dt * dt * 180, 3.5, 0, Math.PI * 2); ctx.fill();
            }
        }
        ctx.restore();
    }
    addEventListener("resize", resize);
    resize();
    return ({type, ms, impact}) => {
        if (Number.isFinite(impact)) peak = impact;
        switch (type) {
            case "PLAY": playing = true; break;
            case "PAUSE": case "STOP": playing = false; break;
            case "RESET": position = 0; hitAt = null; break;
            case "HIT": if (Number.isFinite(ms)) position = ms; hitAt = position; break;
            case "SEEK_MS": position = ms; hitAt = ms >= peak ? peak : null; break;
            case "TICK": if (playing) position = ms; break;
        }
        render();
    };
}

async function scenePlayer(url, category, effect, post) {
    const resolved = new URL(url, scriptOrigin).href;
    let THREE, OrbitControls, mod;
    try {
        [THREE, {OrbitControls}, mod] = await Promise.all([
            import("three"), import("three/addons/controls/OrbitControls.js"), import(resolved)
        ]);
    } catch {
        // Offline without local vendor/three: use crisp Canvas 2D procedural fallback for built-in demos.
        if (effect) return fallbackCanvas2D(effect, category);
        throw new Error("Three.js module failed to load");
    }
    const library = !!effect || !!mod.defaultOptions && mod.default?.name === "createVFX";
    const scene = new THREE.Scene();
    scene.background = new THREE.Color(0x0c1119);
    const camera = new THREE.PerspectiveCamera(38, 1, .05, 300);
    const renderer = new THREE.WebGLRenderer({antialias:true, powerPreference:"high-performance"});
    renderer.setPixelRatio(Math.min(devicePixelRatio, 1.6));
    renderer.outputColorSpace = THREE.SRGBColorSpace;
    document.body.append(renderer.domElement);
    const controls = new OrbitControls(camera, renderer.domElement);
    const radius = ({projectile:8, area:14, beam:12, vortex:12, burst:11, environment:18})[category] || 9;
    const center = ({area:.6, vortex:2.1, smoke:1.7})[category] ?? 1;
    controls.target.set(0, center, 0);
    controls.minDistance = 1;
    controls.maxDistance = 65;
    controls.maxPolarAngle = Math.PI * .495;
    camera.position.set(radius*.29, radius*(category === "area" ? .65 : .36), radius);
    if (effect === "ice-shard") camera.position.set(1.6, 3.6, 10);
    controls.update();
    const grid = new THREE.GridHelper(44, 44, 0x485669, 0x293849);
    grid.material.transparent = true;
    grid.material.opacity = .52;
    grid.material.depthWrite = false;
    grid.position.y = -.01;
    const light = new THREE.DirectionalLight(0xffe2b5, 2.25);
    light.position.set(4, 8, 3);
    scene.add(grid, new THREE.HemisphereLight(0xfff6e6, 0x426fa3, 1.7), light);
    const factory = [mod.default, mod.createVFX, mod.createEffect, mod.init].find(f => typeof f === "function");
    function instantiate() {
        if (library) return factory();
        if (!factory) return mod.default || mod;
        const context = {...THREE, THREE, scene, camera, renderer};
        if (/^[^(]*\(\s*scene\b/.test(String(factory))) return factory(scene, camera, renderer, THREE);
        return factory(context, scene, camera, renderer);
    }
    let fx = await instantiate();
    if (!fx) fx = mod;
    let node = fx.group || fx.mesh || (fx.isObject3D ? fx : null);
    const id = effect || node?.name;
    const projectile = category === "projectile" || id === "fireball";
    const moving = projectile && typeof fx.setDirection === "function";
    let composer, weapon, subject;
    const vec = (x,y,z) => new THREE.Vector3(x,y,z);
    function attach() {
        if (node && !node.parent) scene.add(node);
        if (typeof fx.attachWeapon === "function") {
            weapon = new THREE.Group();
            const blade = new THREE.Mesh(new THREE.CylinderGeometry(.025, .05, 1.4),
                                         new THREE.MeshStandardMaterial({color:0xb7deee}));
            blade.position.y = .7;
            weapon.position.y = 1.2;
            weapon.add(blade);
            scene.add(weapon);
            fx.attachWeapon(weapon, {base:[0,0,0],tip:[0,1.4,0]});
        }
    }
    attach();
    if (fx.isPass || category === "screen") {
        subject = new THREE.Mesh(new THREE.IcosahedronGeometry(1, 1),
            new THREE.MeshStandardMaterial({color:0xff983e, flatShading:true, metalness:.48, roughness:.24}));
        subject.position.y = 1.2;
        scene.add(subject);
        fx.setTarget?.(subject);
        if (fx.isPass) {
            const [{EffectComposer}, {RenderPass}, {OutputPass}] = await Promise.all([
                import("three/addons/postprocessing/EffectComposer.js"),
                import("three/addons/postprocessing/RenderPass.js"),
                import("three/addons/postprocessing/OutputPass.js")
            ]);
            composer = new EffectComposer(renderer);
            composer.addPass(new RenderPass(scene, camera));
            composer.addPass(fx);
            composer.addPass(new OutputPass());
        }
    }
    let position = 0, peak = 500, didHit = false, playing = false, dirty = true;
    function reset() {
        if (fx.reset) {
            if (Number.isInteger(fx.variationSeed)) fx.reset({variationSeed:42});
            else fx.reset();
        } else if (fx.seek) fx.seek(0);
        else if (position && node && factory && factory.constructor.name !== "AsyncFunction") {
            node.removeFromParent();
            fx.dispose?.();
            fx = instantiate() || mod;
            node = fx.group || fx.mesh || (fx.isObject3D ? fx : null);
            attach();
        }
        if (moving) {
            node?.position.set(-2.6,1.25,0);
            fx.setDirection(vec(1,0,0), 3800/Math.max(peak,1));
        }
        if (category === "beam") fx.setEndpoints?.(vec(-3.6,1,0),vec(3.6,1,0));
        didHit = false;
        position = 0;
        dirty = true;
    }
    function advance(ms) {
        if (ms < position) reset();
        if (ms === position) return;
        if (fx.seek && ms - position > 100) {
            fx.seek(ms/1000);
        } else {
            const steps = Math.ceil((ms-position)/32);
            const dt = (ms-position)/steps/1000;
            for (let i=0; i<steps; i++) {
                if (weapon) {
                    weapon.rotation.z = 1.6 * Math.sin((position + (i+1)*dt*1000)*.005);
                    weapon.updateMatrixWorld();
                }
                fx.update?.(dt, camera);
            }
        }
        position = ms;
        dirty = true;
    }
    function hit() {
        if (fx.isPass) fx.trigger({x:.5, y:.5});
        else fx.hit?.();
        didHit = dirty = true;
    }
    function render() {
        if (!dirty) return;
        dirty = false;
        if (subject) subject.rotation.y = position*.001;
        fx.setCameraPosition?.(camera.position);
        if (composer) composer.render(0);
        else if (fx.render) fx.render(renderer, scene, camera);
        else renderer.render(scene, camera);
    }
    function resize() {
        const w = Math.max(innerWidth,1), h = Math.max(innerHeight,1);
        camera.aspect = w/h;
        camera.updateProjectionMatrix();
        renderer.setSize(w,h);
        composer?.setSize(w,h);
        dirty = true;
        render();
    }
    controls.addEventListener("change", () => { dirty = true; render(); });
    addEventListener("resize", resize);
    addEventListener("pagehide", () => {
        controls.dispose(); fx.dispose?.(); composer?.dispose(); renderer.dispose();
    }, {once:true});
    reset();
    resize();
    if (Number.isFinite(fx.duration) && fx.duration > 0) post("DURATION", {ms:fx.duration*1000});
    return ({type,ms,impact}) => {
        if (Number.isFinite(impact)) peak = impact;
        switch (type) {
            case "PLAY": playing = true; fx.play?.(); break;
            case "PAUSE": playing = false; fx.pause?.(); break;
            case "RESET": reset(); break;
            case "STOP": playing = false; fx.stop?.(); dirty = true; break;
            case "HIT":
                if (ms > position) advance(ms);
                hit(); break;
            case "SEEK_MS":
                if (ms < position) reset();
                if (ms >= peak && !didHit) { advance(peak); hit(); }
                advance(ms); break;
            case "TICK": if (playing) advance(ms); break;
            case "DURATION": fx.setDuration?.(ms/1000); break;
        }
        render();
    };
}

// Host controls. All file URLs and tournament metadata here come from the loopback service.
const $ = id => document.getElementById(id);
const make = (tag, text, cls) => {
    const el = document.createElement(tag);
    if (text != null) el.textContent = text;
    if (cls) el.className = cls;
    return el;
};
let notice;
function warn(error) {
    clearTimeout(notice);
    $("message").textContent = error?.message || error;
    $("message").hidden = false;
    notice = setTimeout(() => $("message").hidden = true, 5200);
}
async function api(path, body, raw=false, method="GET") {
    const result = await fetch(path, body == null ? {method} : {
        method:"POST", headers:{"Content-Type":raw ? "application/octet-stream" : "application/json"},
        body:raw ? body : JSON.stringify(body)
    });
    const data = await result.json();
    if (!result.ok) throw new Error(data.errors?.[0] || "请求失败，请重试");
    return data;
}
const base = "/api/arena/";
const blind = "/api/blind/";
const keys = ["anticipation", "impact_peak", "sustain_tail", "fade_out"];
const fields = ["total_duration_ms", ...keys];
const captions = ["总时长", "起手", "爆发峰", "拖尾", "收尾"];
const categories = {projectile:"投射物",burst:"爆炸",beam:"光束",area:"范围",vortex:"旋风",
    smoke:"烟雾",shield:"防御",portal:"传送",environment:"环境",screen:"画面效果",upload:"上传",video:"视频"};
const presets = {
    fireball:[1350,40,650,860,1120],
    "ice-shard":[1500,60,720,980,1320],
    "thunder-strike":[1120,30,260,540,880],
    "arcane-vortex":[2200,80,1100,1550,1980],
    "plasma-beam":[1400,40,420,860,1220],
    "heavy-explosion":[1280,0,280,560,990]
};
const frame = $("preview"), video = $("video");
let library = [], visual, ready = false, customTime = false;
let tid = "", stage = null, ballot = null, busy = false, projects = [], anchors = [];
let slot = null, picked = new Set(), mastered = false, burst = false;
let duration = 1500, impact = 500, position = 0, play = null;
let context, output, limiter, voices = [], requestSerial = 0, monitorDb = 6;
const buffers = new Map();
let detection, detecting = false, editor = null, preferredCreativeModel = "";
const usageText = {commercial_cleared:"可商用", license_review:"授权待核", research_only:"仅研究原型"};
const rendererText = {python_dsp:"Python DSP", apple_au:"Apple AU", python_fallback_from_au:"Apple AU 不可用 · 已回退 Python DSP"};
const switches = [...$("pipeline").querySelectorAll("input")];
const gemini = switches.find(input => input.value === "gemini_director");
function syncPipelineLocks() {
    const ready = detection?.agents.gemini_director?.available;
    if (!tid && detection && !ready) gemini.checked = false;
    for (const input of switches)
        input.disabled = busy || !!tid || input.value === "python_dsp" || (input === gemini && !ready);
}
function syncCreativeModels(models) {
    const select = $("creativeModel");
    const current = preferredCreativeModel || select.value;
    const opts = [new Option("自动选择本地模型", "")];
    for (const name of models || []) opts.push(new Option(name, name));
    if (current && !(models || []).includes(current)) opts.push(new Option(current, current));
    select.replaceChildren(...opts);
    select.value = current || "";
}
function pipeline() {
    const config = {sources:[], processors:[], agents:[]};
    if ($("creativeModel").value) config.creative_model = $("creativeModel").value;
    for (const input of switches) {
        if (input === gemini && !tid && !detection?.agents.gemini_director?.available) continue;
        if (input.checked) config[input.name].push(input.value);
    }
    return config;
}
function applyPipeline(cfg) {
    const legacy = cfg.engine;
    const selected = cfg.pipeline || {
        sources:legacy === "local_hybrid" ? ["freesound_cc0","local_tangoflux"] :
            ["local_tangoflux","local_acestep"].includes(legacy) ? [legacy] : ["freesound_cc0"],
        processors:legacy === "garageband_au" || (legacy === "local_hybrid" && cfg.hybrid_au) ? ["apple_au"] : [],
        agents:[]
    };
    for (const input of switches) {
        const choices = selected[input.name];
        input.checked = input.value === "python_dsp" || (Array.isArray(choices) && choices.includes(input.value));
    }
    preferredCreativeModel = selected.creative_model || "";
    syncCreativeModels(detection?.agents?.ollama_creative?.models || []);
    renderEngines();
}
function loadPipeline() {
    let saved;
    try { saved = JSON.parse(local.load("pipeline")); } catch {}
    applyPipeline({pipeline:saved?.sources?.length ? saved : null});
}
function renderEngines() {
    syncPipelineLocks();
    const {sources,processors,agents,creative_model} = pipeline();
    const real = sources.includes("freesound_cc0"), tango = sources.includes("local_tangoflux");
    const ace = sources.includes("local_acestep"), au = processors.includes("apple_au");
    $("onlineOption").hidden = !real;
    $("directorNote").hidden = !agents.some(role => role === "codex_director" || role === "gemini_director");
    $("creativeModel").hidden = !agents.includes("ollama_creative");
    const cc0 = detection?.freesound_cc0;
    const safe = cc0?.cleared || ($("online").checked && cc0?.configured);
    $("license").classList.toggle("review", !!(tango || ace || !safe || !sources.length));
    $("license").textContent = !sources.length ? "至少选一种音源" : tango ? "含 TangoFlux 的音效仅限研究" :
        ace ? "ACE-Step · 授权待核" : safe ? "CC0 优先" : "本地底材 · 授权待核";
    if (!detection) return;
    const {apps,apple_au:units,local_ai:service,engines,agents:roles} = detection;
    syncCreativeModels(roles.ollama_creative?.models || []);
    function lamp(value, state, text) {
        const el = switches.find(x => x.value === value).closest("label").querySelector("small");
        el.dataset.state = state;
        el.textContent = text;
    }
    const list = obj => Object.entries(obj).map(([name,ok]) => (ok ? "● " : "○ ")+name).join("　");
    const library = "素材 " + cc0.indexed + " 条 · 已核授权 " + cc0.cleared + " 条";
    lamp("freesound_cc0",safe ? "on" : "warn", cc0.configured && $("online").checked ? "已配置" : cc0.indexed ? "本地库" : "内置演示");
    for (const [value,key] of [["local_tangoflux","tangoflux-sfx"],["local_acestep","ace-step-1.5-mlx"]]) {
        const ready = service.models[key];
        lamp(value,!service.online ? "off" : service.busy || !ready ? "warn" : "on",
            !service.online ? "离线" : service.busy ? "忙碌" : ready ? "在线" : "服务在线 · 待验证");
    }
    lamp("apple_au",engines.garageband_au ? "on" : "warn",engines.garageband_au ? "就绪" : "可回退");
    for (const [role,info] of Object.entries(roles)) {
        if (role === "gemini_director") {
            const state = info.available ? "就绪" : info.installed ? "待终端运行 gemini 登录" : "未检出";
            lamp(role, info.available ? "on" : "off", "· " + state);
            continue;
        }
        const model = role === "ollama_creative" && creative_model && info.models.includes(creative_model) ? creative_model : info.model;
        lamp(role,info.available ? "on" : "off", !info.available ? "未检出" : role === "codex_director" ? "就绪" : model);
    }
    const hints = [];
    if ((tango || ace) && !service.online) hints.push("本地 AI 音频服务未启动");
    if (au) hints.push(engines.garageband_au ? "全部候选叠加 Apple AU" : "AU 不可用时回退 Python DSP");
    if (agents.some(key => !roles[key]?.available)) hints.push("未就绪的 Agent 将跳过");
    $("engineState").textContent = hints.join(" · ") || (real ? library : "按所选音源分层混音");
    const installed = [...new Set([...roles.ollama_creative.models,...roles.ollama_critic.models])];
    $("engineInfo").textContent = ["● 已检出　○ 未检出", library, "DAW " + list(apps), "Apple AU " + list(units),
        "Swift " + (detection.swift && detection.swift_renderer ? "就绪" : "未就绪"),
        "Local AI " + list(service.models), "Ollama " + (installed.join("、") || "未检出"),
        "实际许可以揭晓后的底材为准"].join("　·　");
}
async function detectEngines() {
    if (detecting) return;
    detecting = $("detect").disabled = true;
    try {
        detection = await api(base+"engines");
        renderEngines();
    } catch {
        detection = null;
        renderEngines();
        for (const input of switches) {
            if (input.value === "python_dsp") continue;
            const el = input.closest("label").querySelector("small");
            el.dataset.state = "warn";
            el.textContent = "待检测";
        }
        $("engineInfo").replaceChildren();
        $("engineState").textContent = "检测失败，可点右上方重新检测";
    } finally { detecting = $("detect").disabled = false; }
}
$("detect").onclick = detectEngines;
$("pipeline").onchange = () => {
    preferredCreativeModel = $("creativeModel").value;
    const selected = pipeline();
    if (selected.sources.length) local.save("pipeline",JSON.stringify(selected));
    renderEngines();
};
$("online").onchange = renderEngines;
setInterval(() => { if (!document.hidden && !busy) detectEngines(); },30000);
$("cue_mode").onchange = () => {
    const mode = $("cue_mode").value, current = $("category").value;
    if (mode !== "pair" && /_(cast|impact)$/.test(current))
        $("category").value = current.split("_")[0] + "_" + mode;
};
window.addEventListener("focus", detectEngines);
function tick(ms) {
    const raw = ms*240/1000;
    return raw % 1 === .5 ? Math.round(raw/2)*2 : Math.round(raw);
}
function send(type, ms=position) {
    if (visual?.category !== "video") frame.contentWindow?.postMessage({type,ms,impact}, "*");
}
function timeDisplay(ms) {
    position = clamp(ms, 0, duration);
    $("seek").value = position;
    $("timeline").style.setProperty("--pos", position/duration*100 + "%");
    $("clock").textContent = Math.round(position) + " / " + duration + " ms";
}
function updateTimeline() {
    duration = clamp(Number($("total_duration_ms").value) || 100, 100, 30000);
    $("seek").max = duration;
    $("markers").replaceChildren();
    fields.forEach((id,i) => {
        const ms = Number($(id).value);
        $("tick_" + id).textContent = (id === "fade_out" ? Math.ceil(ms*.24) : tick(ms)) + " tick";
        if (i === 2) impact = tick(ms)*1000/240;
        if (!i) return;
        const m = make("i", null, i === 2 ? "peak" : i === 4 ? "end" : "");
        m.style.left = clamp(ms/duration*100,0,100) + "%";
        $("markers").append(m);
    });
    timeDisplay(position);
    send("DURATION", duration);
}
function setTimes(times) {
    fields.forEach((id,i) => $(id).value = Math.round(times[i]));
    updateTimeline();
}
function automaticTimes(ms) {
    ms = clamp(Math.round(ms),100,30000);
    setTimes([ms,0,ms*.32,ms*.61,ms*.95]);
}
fields.forEach((id,i) => {
    const label = make("label", captions[i] + " · ms", i === 2 ? "peak" : i === 4 ? "end" : "");
    const input = make("input"), ticks = make("output");
    Object.assign(input, {id, type:"number", min:i ? 0 : 100, max:30000, step:1});
    ticks.id = "tick_" + id;
    label.append(input,ticks);
    $("frames").append(label);
    input.onchange = () => {
        stop();
        customTime = true;
        if (!i) {
            const next = clamp(Math.round(+input.value),100,30000);
            setTimes([next,...keys.map(k => $(k).value*next/duration)]);
        } else {
            input.value = clamp(Math.round(+input.value),0,duration);
            updateTimeline();
        }
        seek(position, true);
    };
});
$("seek").oninput = () => seek(+$("seek").value);
$("mark").onclick = () => {
    stop();
    customTime = true;
    const ms = clamp(Math.round(position),0,duration-10);
    $("impact_peak").value = ms;
    $("anticipation").value = Math.min(+ $("anticipation").value, ms);
    $("sustain_tail").value = Math.max(+ $("sustain_tail").value, ms);
    $("fade_out").value = Math.max(+ $("fade_out").value, ms + 10);
    updateTimeline();
    seek(ms, true);
};
$("markEnd").onclick = () => {
    stop();
    const ms = Math.round(position);
    if (ms < +$("impact_peak").value + 10) return warn("请将播放头移到爆发峰后至少 10 ms。");
    customTime = true;
    $("fade_out").value = ms;
    $("sustain_tail").value = clamp(+$("sustain_tail").value, +$("impact_peak").value, ms);
    updateTimeline();
    seek(ms, true);
};
function audio() {
    if (!context) {
        const Ctx = window.AudioContext || window.webkitAudioContext;
        context = new Ctx();
        output = context.createGain();
        limiter = context.createDynamicsCompressor();
        limiter.threshold.value = -1.5;
        limiter.ratio.value = 16;
        limiter.knee.value = 3;
        limiter.attack.value = 0.002;
        limiter.release.value = 0.1;
        output.gain.value = 10 ** (monitorDb / 20);
        output.connect(limiter).connect(context.destination);
    }
    return context;
}
function unlockAudio() {
    const ctx = audio();
    if (ctx.state === "suspended") ctx.resume().catch(warn);
    return ctx;
}
document.addEventListener("pointerdown", unlockAudio);
document.addEventListener("keydown", unlockAudio);
$("monitorGain").oninput = () => {
    monitorDb = Number($("monitorGain").value) || 0;
    $("monitorDb").textContent = (monitorDb >= 0 ? "+" : "") + monitorDb + " dB";
    if (output) output.gain.value = 10 ** (monitorDb / 20);
};
$("testBeep").onclick = async () => {
    const ctx = unlockAudio();
    try {
        await ctx.resume();
        const osc = ctx.createOscillator(), g = ctx.createGain();
        osc.type = "sine"; osc.frequency.value = 523.25;
        g.gain.setValueAtTime(0.0001, ctx.currentTime);
        g.gain.exponentialRampToValueAtTime(0.18, ctx.currentTime + 0.015);
        g.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + 0.22);
        osc.connect(g).connect(ctx.destination);
        osc.start(); osc.stop(ctx.currentTime + 0.24);
    } catch (err) { warn("浏览器音频解锁失败：" + (err?.message || err)); }
};
function decodeURL(url) {
    if (!buffers.has(url)) {
        const ctx = audio();
        const promise = fetch(url,{cache:"no-store"}).then(res => {
            if (!res.ok) throw new Error("媒体已过期，请从历史任务恢复选票");
            return res.arrayBuffer();
        }).then(bytes => ctx.decodeAudioData(bytes));
        promise.catch(() => buffers.delete(url));
        buffers.set(url,promise);
    }
    return buffers.get(url);
}
const decode = token => decodeURL(blind+"media/"+token);
const championAudio = () => decodeURL(base+"tournaments/"+tid+"/champion?v="+stage.state_version);
const down = Float32Array.from({length:128}, (_,i) => (1 + Math.cos(i*Math.PI/127))/2);
const up = down.slice().reverse();
function scheduleVoice(buffer, when, from, length, fade, attack=0) {
    length = Math.min(length, buffer.duration - from);
    if (length <= 0) return null;
    const node = context.createBufferSource(), envelope = context.createGain();
    node.buffer = buffer;
    node.connect(envelope).connect(output);
    attack = Math.min(attack, length / 2);
    fade = Math.min(fade, length - attack - .00001);
    if (attack > 0) envelope.gain.setValueCurveAtTime(up, when, attack);
    if (fade > 0) envelope.gain.setValueCurveAtTime(down, when + length - fade, fade);
    node.start(when, from, length);
    node.stop(when + length);
    voices.push(node);
    return node;
}
function tokenOf(s) { return mastered ? s.mastered_token : s.matched_token; }
function stop(reset=false) {
    requestSerial++;
    for (const voice of voices) { voice.onended = null; voice.stop(); voice.disconnect(); }
    voices = [];
    if (editor?.playing) {
        cancelAnimationFrame(editor.raf);
        editor.playing = null;
        drawCuts(editor);
    }
    if (play) cancelAnimationFrame(play.raf);
    play = null;
    video.pause();
    send("PAUSE");
    $("play").textContent = "▶ 播放";
    if (reset) {
        send("STOP"); send("RESET"); timeDisplay(0);
        if (video.readyState) video.currentTime = 0;
    }
    paint();
}
function seek(ms, reset=false) {
    stop();
    timeDisplay(ms);
    if (video.readyState) video.currentTime = position/1000;
    if (reset) send("RESET",0);
    send("SEEK_MS");
}
function elapsed(p) {
    if (!p.audio) return performance.now() - p.start + p.offset;
    const stamp = context.getOutputTimestamp?.();
    const now = stamp?.performanceTime > 0 && Math.abs(performance.now() - stamp.performanceTime) < 150 ?
        stamp.contextTime + (performance.now() - stamp.performanceTime)/1000 : context.currentTime;
    return (now - p.start)*1000;
}
function advance() {
    const p = play;
    if (!p) return;
    const ms = Math.min(elapsed(p), p.end);
    if (ms >= 0) {
        if (!p.started) {
            p.started = true;
            send("PLAY",p.offset);
            if (visual.category === "video" && video.readyState) video.play().catch(() => {});
        }
        timeDisplay(ms);
        if (visual.category === "video" && video.readyState && !video.seeking &&
            position < video.duration*1000 && Math.abs(video.currentTime*1000-position) > 65)
            video.currentTime = position/1000;
        while (p.hits < p.count && ms >= impact + p.hits*INTERVAL) {
            send("HIT", impact + p.hits*INTERVAL);
            p.hits++;
        }
        send("TICK",ms);
        if (p.audio) paint(ms);
    }
    if (ms >= p.end) {
        if (!p.audio && $("loop").checked) start();
        else stop();
    } else p.raf = requestAnimationFrame(advance);
}
function start(buffer=null, offset=0) {
    stop(offset === 0);
    const count = buffer && ballot && burst ? 4 : 1;
    const p = play = {audio:!!buffer, offset, end:duration+(count-1)*INTERVAL, count,
        hits:offset && offset >= impact ? 1 : 0, start:buffer ? context.currentTime+.04 : performance.now()};
    if (buffer) {
        const mode = $("cue_mode").value;
        const at = mode === "cast" ? tick(+$("anticipation").value)*1000/240 : mode === "impact" ? impact : 0;
        const available = Math.min(duration, +$("fade_out").value) - at;
        for (let i=0; i<count; i++) {
            scheduleVoice(buffer, p.start + (at+i*INTERVAL)/1000, 0, available/1000, .008);
        }
    }
    $("play").textContent = "Ⅱ 暂停";
    advance();
}
async function listen(s) {
    if (!s || busy || !ballot) return;
    stop(true);
    slot = s;
    const serial = requestSerial;
    paint();
    try {
        const ctx = unlockAudio();
        const [buffer] = await Promise.all([decode(tokenOf(s)), ctx.resume()]);
        if (ctx.state !== "running") await ctx.resume();
        if (serial === requestSerial) start(buffer);
    } catch (error) { if (serial === requestSerial) warn(error); }
}
function handleKey(key) {
    if (busy || !ballot || $("library").open) return;
    listen(key === " " ? (slot || ballot.slots[0]) : ballot.slots[Number(key)-1]);
}
document.addEventListener("keydown", e => {
    if (!ballot || !controlKey(e) || $("library").open) return;
    e.preventDefault();
    if (!e.repeat) handleKey(e.key);
});
document.addEventListener("visibilitychange", () => { if (document.hidden) stop(); });
$("play").onclick = async () => {
    if (play) return stop();
    if (ballot?.slots?.length) return listen(slot || ballot.slots[0]);
    if (stage?.trim) {
        stop(true);
        const serial = requestSerial;
        try {
            const [buffer] = await Promise.all([championAudio(), unlockAudio().resume()]);
            if (serial === requestSerial) start(buffer);
        } catch (error) { if (serial === requestSerial) warn(error); }
        return;
    }
    start(null, position >= duration-1 ? 0 : position);
};
$("reset").onclick = () => stop(true);
$("hit").onclick = () => send("HIT");

function onReady() {
    ready = true;
    $("previewStatus").textContent = visual.category === "video" ? "VIDEO · 静音" : "3D · 实时预览";
    send("DURATION",duration);
    if (!play) start();
    else { send("RESET"); send("SEEK_MS"); send("PLAY"); }
}
window.addEventListener("message", e => {
    if (e.source !== frame.contentWindow || e.origin !== "null" || !e.data || visual?.category === "video") return;
    const {type,ms,key} = e.data;
    if (type === "READY" && !ready) onReady();
    if (type === "DURATION" && !customTime && !tid && !busy && !ready && Number.isFinite(ms) && ms >= 100)
        automaticTimes(ms);
    if (type === "ERROR") $("previewStatus").textContent = "渲染错误 · 检查模块与 WebGL 2";
    if (type === "KEY" && document.activeElement === frame && typeof key === "string" && /^[1-5 ]$/.test(key))
        handleKey(key);
});
function show(vfx, cfg=null) {
    stop(true);
    visual = vfx;
    ready = false;
    customTime = !!cfg || Object.hasOwn(presets,vfx.id);
    $("fxname").textContent = vfx.name;
    $("fxcode").textContent = ["upload","video"].includes(vfx.category) ? categories[vfx.category] : vfx.id;
    $("previewStatus").textContent = "加载中…";
    const film = vfx.category === "video";
    frame.hidden = film;
    video.hidden = !film;
    $("hit").disabled = film;
    if (cfg) setTimes([cfg.total_duration_ms,...keys.map(k => cfg.keyframes[k])]);
    else setTimes(presets[vfx.id] || [1250,45,480,720,1030]);
    video.onloadedmetadata = video.onerror = null;
    video.removeAttribute("src");
    video.load();
    if (film) {
        frame.removeAttribute("src");
        video.onloadedmetadata = () => {
            if (!customTime && Number.isFinite(video.duration)) automaticTimes(video.duration*1000);
            onReady();
        };
        video.onerror = () => $("previewStatus").textContent = "视频无法解码，请检查编码格式";
        video.src = vfx.url;
    } else {
        frame.src = vfx.url;
    }
}
function listEffects() {
    const q = $("search").value.trim().toLowerCase(), cat = $("filter").value;
    const rows = library.filter(x => (!cat || x.category === cat) &&
        [x.name,x.tags,x.id,categories[x.category]].join(" ").toLowerCase().includes(q));
    $("list").replaceChildren(...rows.map(x => {
        const button = make("button", x.name);
        button.append(make("small",x.id,"mono"));
        button.setAttribute("aria-pressed", x.id === visual?.id);
        button.onclick = () => { $("library").close(); newSession(x); };
        return button;
    }));
    if (!rows.length) $("list").append(make("small","没有匹配的特效"));
}
$("browse").onclick = () => { listEffects(); $("library").showModal(); $("search").focus(); };
$("close").onclick = () => $("library").close();
$("search").oninput = $("filter").onchange = listEffects;
$("upload").onclick = () => $("file").click();
$("file").onchange = () => { upload($("file").files[0]); $("file").value = ""; };
async function upload(file) {
    if (busy || !file) return;
    setBusy(true);
    try { newSession(await api(base+"upload?name="+encodeURIComponent(file.name),file,true)); }
    catch (err) { warn(err); }
    finally { setBusy(false); }
}
for (const name of ["dragenter","dragover","dragleave","drop"]) {
    window.addEventListener(name, e => {
        e.preventDefault();
        if (name === "dragleave" && e.relatedTarget) return;
        $("drop").classList.toggle("over", name === "dragover" || name === "dragenter");
        if (name === "drop") upload(e.dataTransfer.files[0]);
    });
}

// A ballot lives for one round only. UI identity is the opaque slot token.
const stages = {
    BLIND_SET_A:["海选 A 组",0], BLIND_SET_B:["海选 B 组",1], FINALS_4_TO_1:["四强决赛",2],
    ROUND_1_CHAMPION:["首轮揭晓",2], FEEDBACK:["守擂揭晓",3], DEFENSE_BALLOT:["匿名守擂",3],
    LOCKED_FINAL:["定稿与风格锚点",4], SOURCE_RESET_REQUIRED:["三轮止损 · 换底材",3]
};
const locked = "LOCKED_FINAL", resetStage = "SOURCE_RESET_REQUIRED";
let lanes = [];
function peaks(buffer, count=135) {
    const bins = new Float32Array(count);
    for (let c=0;c<buffer.numberOfChannels;c++) {
        const data = buffer.getChannelData(c);
        for (let i=0;i<data.length;i++) {
            const index = Math.floor(i*bins.length/data.length);
            bins[index] = Math.max(bins[index],Math.abs(data[i]));
        }
    }
    const max = Math.max(.0001, ...bins);
    return bins.map(v => Math.sqrt(v/max));
}
function paint(ms) {
    for (const lane of lanes) {
        const {row,canvas,item,caption,pick} = lane;
        const selected = item && picked.has(item.blind_slot_token);
        const current = item && slot === item;
        const playing = current && play?.audio;
        const key = selected ? "true" : "false";
        row.classList.toggle("current",!!current);
        row.classList.toggle("picked",!!selected);
        pick.setAttribute("aria-pressed",key);
        const choice = selected ? "✓ 已选" : ballot?.selection_count === 1 ? "选为擂主" : "勾选入围";
        if (pick.textContent !== choice) pick.textContent = choice;
        const status = !item ? "等待生成" : playing ? "▶ 播放中" : lane.error ? "点击重试" :
            !lane.bins ? "载入波形…" : current ? "当前试听" : "点击试听";
        if (caption.textContent !== status) caption.textContent = status;
        const ctx = canvas.getContext("2d");
        const {width:w,height:h} = canvas;
        ctx.clearRect(0,0,w,h);
        if (!lane.bins) {
            ctx.fillStyle = "#353e4c";
            ctx.fillRect(0,h/2,w,2);
            continue;
        }
        const mode = $("cue_mode").value;
        const at = mode === "cast" ? +$("anticipation").value : mode === "impact" ? impact : 0;
        const progress = playing ? ((ms || 0) - at)/lane.ms : 0;
        const step = w/lane.bins.length;
        lane.bins.forEach((v,i) => {
            ctx.fillStyle = i/lane.bins.length < progress ? "#ffb36a" : current ? "#61e1c3" : "#8197ae";
            const size = Math.max(2,v*(h-2));
            ctx.fillRect(i*step,(h-size)/2,step*.66,size);
        });
    }
}
function drawLanes() {
    lanes = (ballot?.slots || Array(5).fill(null)).map((item,i) => {
        const row = make("div",null,"slot");
        const listenButton = make("button",null,"listen"), wave = make("span",null,"wave");
        const canvas = make("canvas"), caption = make("small"), pick = make("button",null,"pick");
        canvas.width = 675; canvas.height = 86;
        wave.append(canvas,caption);
        listenButton.append(make("kbd",item?.key || i+1),wave);
        listenButton.disabled = pick.disabled = !item;
        listenButton.onclick = () => listen(item);
        pick.onclick = () => {
            if (busy) return;
            const token = item.blind_slot_token;
            if (picked.has(token)) picked.delete(token);
            else {
                if (ballot.selection_count === 1) picked.clear();
                if (picked.size === ballot.selection_count) return warn("请先取消一条已选音效");
                picked.add(token);
            }
            paint(); updateButtons();
        };
        row.append(listenButton,pick);
        const lane = {row,item,canvas,caption,pick};
        if (item) decode(tokenOf(item)).then(buffer => {
            lane.bins = peaks(buffer);
            lane.ms = buffer.duration*1000;
            paint();
        }).catch(() => { lane.error = true; paint(); });
        return lane;
    });
    $("slots").replaceChildren(...lanes.map(x => x.row));
    paint();
}
function segmented(id, fn) {
    const buttons = [...$(id).children];
    buttons.forEach((button,index) => button.onclick = () => {
        if (button.getAttribute("aria-pressed") === "true") return;
        buttons.forEach(x => x.setAttribute("aria-pressed",x === button));
        const again = !!play?.audio;
        stop();
        fn(!!index);
        if (again) listen(slot);
    });
}
segmented("mode", value => { mastered = value; drawLanes(); updateButtons(); });
segmented("burst", value => { burst = value; });
function updateButtons() {
    $("confirm").disabled = busy || !ballot || picked.size !== ballot.selection_count;
    $("pickFinal").disabled = $("confirm").disabled;
    $("confirm").textContent = ballot ? "锁票提交  " + picked.size + " / " + ballot.selection_count : "等待候选音效";
    $("level").textContent = ballot ? mastered ? "原始母带" : ballot.matched_lufs.toFixed(1) + " LUFS" : "";
}
function setBusy(value) {
    busy = value;
    const bound = busy || !!tid;
    for (const id of ["fresh","history","browse","upload","evolve","finalize","cycle","veto"])
        $(id).disabled = busy;
    for (const id of [...fields,"mark","markEnd","category","description","anchor","online","generate","creativeModel","cue_mode"])
        $(id).disabled = bound;
    $("deleteTask").disabled = busy || !tid;
    syncPipelineLocks();
    for (const b of $("tags").children) b.disabled = bound;
    $("help").textContent = tid ? "本任务的时间轴与生成参数已锁定。新建任务可重新标定。" :
        "可拖入 JS、MJS、HTML 或 ZIP（30 MB 内），以及 MP4、WebM（256 MB 内）。";
    updateButtons();
}
function clearBallot() {
    stop(true);
    editor = null;
    $("editor").open = false;
    $("editor").hidden = true;
    $("trimRows").replaceChildren();
    $("trimReport").replaceChildren();
    $("downloads").replaceChildren();
    $("trimStatus").textContent = "";
    $("winner").textContent = $("verdict").textContent = "";
    buffers.clear(); picked.clear(); slot = ballot = null;
    lanes = [];
    $("slots").replaceChildren();
    $("reveal").replaceChildren();
    $("agentRows").replaceChildren();
    $("agentTrace").hidden = true;
    $("agentTrace").open = false;
    $("feedback").value = "";
    $("export").removeAttribute("href");
}
function display(state) {
    clearBallot();
    stage = state;
    const code = state?.stage;
    const [title,index] = stages[code] || ["等待生成", -1];
    ballot = state?.slots ? state : null;
    $("phase").textContent = state ? "周期 " + state.cycle_id + "  /  第 " + state.round_id + " 轮" : "";
    [...$("stepper").children].forEach((el,i) => el.className = i < index ? "past" : i === index ? "active" : "");
    $("stage").textContent = title + (ballot ? "   " + ballot.slots.length + " 选 " + ballot.selection_count : "");
    const revealed = !!state && !ballot;
    for (const id of ["keys","slots","switches","voting"]) $(id).hidden = revealed;
    $("result").hidden = !revealed;
    $("cycle").hidden = !state || code === locked;
    $("pickFinal").hidden = $("veto").hidden = code !== "DEFENSE_BALLOT";
    $("guide").textContent = !state ? "先选特效、标主峰并生成。两组各选 2 条，决赛选 1 条。" :
        code === locked ? "风格锚点已保存，可在新任务中引用。" : code === resetStage ? "本周期使用过的底材已进入冷却。" :
        code === "DEFENSE_BALLOT" ? "原版与 4 条变异混排。原版连续守擂两次即定稿。" :
        "最多三轮。可随时换底材，重新抽取 30 条。";
    if (revealed) result(state);
    else drawLanes();
    setBusy(busy);
}
const format = v => v == null ? "–" : v.toFixed(1);
function showAgentTrace(rows) {
    $("agentTrace").hidden = !rows?.length;
    const stages = {plan:"生成策划", review:"体检复核", mutation:"变异规划"};
    const states = {ok:"完成", unavailable:"未检出 · 已跳过", auth_required:"未登录 · 已回退",
        timeout:"超时 · 已回退", fallback:"方案无效 · 已回退"};
    const params = values => Object.entries(values || {}).map(([k,v]) => k+" "+v).join(" · ");
    for (const row of rows || []) {
        const article = make("article");
        article.append(make("b",stages[row.stage]+" · "+row.role),
            make("span",[row.model,states[row.status],format(row.elapsed_ms/1000)+" 秒"].filter(Boolean).join(" · ")));
        if (row.notes) article.append(make("p",row.notes));
        if (row.freesound_queries?.length) article.append(make("p","CC0 · "+row.freesound_queries.join(" / ")));
        for (const [key,prompt] of Object.entries(row.tango_prompts || {}))
            article.append(make("p",key+" · "+prompt));
        if (params(row.au_params)) article.append(make("code","AU 建议 · "+params(row.au_params)));
        if (row.stage === "review" && row.status === "ok")
            article.append(make("p","建议调分 "+row.adjustments+" 条 · 建议修补 "+row.patches+" 条"));
        for (const [i,item] of (row.directions || []).entries())
            article.append(make("code",(i+1)+" · "+params(item.axes)+(params(item.au_params) ? " / AU "+params(item.au_params) : "")));
        $("agentRows").append(article);
    }
}
function result(state) {
    showAgentTrace(state.agent_trace);
    const done = state.stage === locked, reset = state.stage === resetStage;
    const winner = state.reveal?.find(x => x.champion);
    $("winner").textContent = (done ? "已定稿" : reset ? "本轮结束" : "本轮擂主") + (winner ? " · " + winner.key : "");
    $("verdict").textContent = done ? "成品与风格锚点已保存" : reset ? "点击换底材开始下一周期" :
        "可以直接定稿，或写下批注，生成四条挑战音效。";
    $("evolution").hidden = done || reset;
    $("export").hidden = !done;
    if (done) $("export").href = base+"tournaments/"+tid+"/export";
    if (winner && state.trim) {
        editor = {defaults:state.trim, duration:Math.floor(winner.metrics.duration_ms), revision:0, rows:[]};
        $("editor").hidden = $("dawExport").disabled = $("trimExport").disabled = false;
        $("trimHelp").textContent = ($("cue_mode").value === "pair" ? "拖动两端裁切，拖动框内平移" :
            "单段音效，两轨默认共用整段，可分别裁切") + " · " + editor.duration + " ms";
        $("verdict").textContent += "　"+rendererText[winner.renderer]+" · "+usageText[winner.usage_status];
        resetCuts();
    }
    const sorted = [...(state.reveal || [])].sort((a,b) => Number(b.champion)-Number(a.champion));
    for (const r of sorted) {
        const details = make("details");
        const pool = {safe:"稳妥",variant:"变体",wildcard:"探索"}[r.pool];
        const summary = make("summary", r.key + (r.finals_key ? " · 决赛 "+r.finals_key : "") +
            "　"+pool+"　"+format(r.total_score)+" 分");
        if (r.champion) summary.append(make("b","　擂主"));
        if (r.is_prev_champion) summary.append(make("b","　原版"));
        const body = make("div",null,"details"), scores = make("div",null,"scores");
        for (const [key,name] of Object.entries({Sync:"同步",Semantic:"语义",Punch:"冲击",Fatigue:"耐听",Diversity:"多样"})) {
            const value = make("span",name);
            value.append(make("strong",format(r.scores[key])));
            scores.append(value);
        }
        const m = r.metrics;
        body.append(scores, make("div",rendererText[r.renderer]+" · "+usageText[r.usage_status]),
            make("div",format(m.lufs)+" LUFS　"+format(m.true_peak_dbtp)+" dBTP　起音 "+
            format(m.onset_ms)+" ms　削波 "+m.clipped_samples),
            make("div","爆发偏差 "+format(m.sync.find(x => x.kind==="impact_peak")?.peak_delta_vs_vfx_ms)+
                " ms　连发真峰 "+format(m.spam_true_peak_dbtp)+" dBTP　尾音 "+format(m.effective_tail_ms)+" ms"));
        for (const src of r.sources) {
            const line = make("div", ({transient:"瞬态",body:"主体",sub:"低频"}[src.role] || src.role)+" · ");
            if (src.url) {
                const a = make("a",src.name+" ↗");
                Object.assign(a,{href:src.url,target:"_blank",rel:"noopener noreferrer"});
                line.append(a);
            } else line.append(src.name);
            line.append(" · " + (usageText[src.usage] || src.usage));
            body.append(line);
        }
        details.append(summary,body);
        details.open = r.champion;
        $("reveal").append(details);
    }
}

const trackNames = {cast:"发射", impact:"命中"};
const cutKeys = ["start_ms","end_ms","fade_ms"];
const cutMs = (row, event) => {
    const rect = row.canvas.getBoundingClientRect();
    return clamp(Math.round((event.clientX - rect.left) / rect.width * row.duration), 0, row.duration);
};
function drawCuts(ed, playhead=null) {
    for (const row of ed.rows) {
        const {canvas,fields,range,color,duration,role} = row;
        const {start_ms:a,end_ms:b,fade_ms:fade} = range;
        const {width:w,height:h} = canvas, c = canvas.getContext("2d");
        const x = ms => ms / duration * w;
        c.clearRect(0,0,w,h);
        c.fillStyle = color+"1a";
        c.fillRect(x(a),0,x(b-a),h);
        if (ed.bins) {
            const step = w/ed.bins.length;
            ed.bins.forEach((v,i) => {
                const at = i/ed.bins.length*duration, size = Math.max(2,v*(h-26));
                c.fillStyle = at >= a && at <= b ? color : "#435063";
                c.fillRect(i*step,(h-size)/2,step*.8,size);
            });
        }
        c.strokeStyle = "#f3f7ff";
        c.lineWidth = 3;
        c.beginPath();
        for (let i=0; i<down.length; i++) {
            c.lineTo(x(b - fade + i*fade/(down.length-1)), 8+(1-down[i])*(h/2-8));
        }
        c.stroke();
        c.fillStyle = color;
        for (const edge of [x(a),x(b)]) {
            c.fillRect(clamp(edge-2,0,w-4),0,4,h);
            c.fillRect(clamp(edge-7,0,w-14),h/2-18,14,36);
        }
        if (playhead != null && ed.playing === role) {
            c.fillStyle = "white";
            c.fillRect(x(playhead),0,4,h);
        }
        row.length.textContent = Math.round(b-a) + " ms";
        row.listen.textContent = ed.playing === role ? "■ 停止" : "▶ 试听" + trackNames[role];
        row.listen.disabled = !ed.buffer;
        fields.start_ms.max = b-5;
        fields.end_ms.min = a+5;
        fields.fade_ms.max = b-a;
        for (const k of cutKeys) if (fields[k] !== document.activeElement) fields[k].value = range[k];
    }
}
function invalidateCuts(ed) {
    stop();
    ed.revision++;
    $("downloads").replaceChildren();
    $("trimReport").replaceChildren();
    $("trimStatus").textContent = "选区试听含淡入淡出，导出时将按档位归一化并复测。";
    drawCuts(ed);
}
function makeCutRow(ed, role) {
    const range = {...ed.defaults[role+"_range"]};
    const row = {role, range, fields:{}, duration:ed.duration, color:role==="cast" ? "#61e1c3" : "#ffb36a"};
    const section = make("section",null,"clipRow "+role), header = make("div",null,"row");
    row.length = make("output");
    row.listen = make("button");
    row.listen.onclick = () => auditionCut(ed,row);
    header.append(make("strong",trackNames[role]+" · "+role+".wav"),row.length,make("span",null,"spacer"),row.listen);
    const canvas = row.canvas = make("canvas");
    canvas.width = 1200; canvas.height = 180;
    canvas.setAttribute("aria-label",trackNames[role]+"波形选区，可拖动两侧调整入出点");
    const controls = make("div",null,"edits");
    cutKeys.forEach((key,i) => {
        const label = make("label",["入点 ms","出点 ms","淡出 ms"][i]);
        const input = row.fields[key] = make("input");
        Object.assign(input,{type:"number",step:1,min:0,max:ed.duration,value:range[key]});
        input.oninput = () => {
            if (input.value === "" || !Number.isFinite(input.valueAsNumber)) return;
            range[key] = clamp(Math.round(input.valueAsNumber), +input.min, +input.max);
            range.fade_ms = Math.min(range.fade_ms,range.end_ms-range.start_ms);
            invalidateCuts(ed);
        };
        input.onchange = () => input.value = range[key];
        label.append(input);
        controls.append(label);
    });
    const label = make("label","战斗档位 · LUFS"), select = make("select");
    const levels = role === "cast" ? [26,21] : [23,19];
    select.add(new Option("轻 · −"+levels[0],"light_"+role));
    select.add(new Option("重 · −"+levels[1],"heavy_"+role));
    select.value = range.category;
    select.onchange = () => { range.category = select.value; invalidateCuts(ed); };
    label.append(select); controls.append(label);
    section.append(header,canvas,controls);
    $("trimRows").append(section);
    let drag;
    canvas.onpointerdown = e => {
        if (e.button !== 0 || drag) return;
        e.preventDefault();
        document.activeElement?.blur();
        canvas.setPointerCapture(e.pointerId);
        const ms = cutMs(row,e), a = range.start_ms, b = range.end_ms;
        const edge = Math.min((b-a)/3,14*ed.duration/canvas.getBoundingClientRect().width);
        const key = ms > a+edge && ms < b-edge ? "move" : Math.abs(a-ms) < Math.abs(b-ms) ? "start_ms" : "end_ms";
        drag = {ms,a,b,key,id:e.pointerId};
        canvas.onpointermove(e);
    };
    canvas.onpointermove = e => {
        const ms = cutMs(row,e);
        if (!drag) {
            canvas.style.cursor = ms > range.start_ms && ms < range.end_ms ? "grab" : "ew-resize";
            return;
        }
        if (e.pointerId !== drag.id) return;
        const {a,b,key} = drag;
        if (key === "move") {
            const delta = clamp(ms-drag.ms,-a,ed.duration-b);
            range.start_ms = a+delta; range.end_ms = b+delta;
        } else if (key === "start_ms") range.start_ms = Math.min(ms,b-5);
        else range.end_ms = Math.max(ms,a+5);
        range.fade_ms = Math.min(range.fade_ms,range.end_ms-range.start_ms);
        invalidateCuts(ed);
    };
    canvas.onlostpointercapture = () => { drag = null; };
    return row;
}
function resetCuts() {
    const ed = editor;
    if (!ed) return;
    stop();
    $("trimRows").replaceChildren();
    ed.rows = Object.keys(trackNames).map(role => makeCutRow(ed,role));
    invalidateCuts(ed);
}
$("autoTrim").onclick = resetCuts;
$("editor").ontoggle = async () => {
    const ed = editor;
    if (!ed || !$("editor").open) {
        if (ed?.playing) stop();
        return;
    }
    if (ed.buffer) return;
    try {
        const buffer = await championAudio();
        if (ed !== editor) return;
        ed.buffer = buffer;
        ed.bins = peaks(buffer,600);
        drawCuts(ed);
    } catch (error) { if (ed === editor) warn(error); }
};
async function auditionCut(ed,row) {
    const again = ed.playing === row.role;
    stop();
    if (again || !ed.buffer) return;
    const serial = requestSerial;
    try {
        await unlockAudio().resume();
        if (ed !== editor || serial !== requestSerial) return;
        const {start_ms:a,end_ms:b,fade_ms:fade} = row.range;
        const rate = ed.buffer.sampleRate;
        const channels = Array.from({length:ed.buffer.numberOfChannels},(_,i) =>
            ed.buffer.getChannelData(i).subarray(Math.round(a*rate/1000),Math.round(b*rate/1000)));
        let peak = 0, onset = channels[0].length;
        for (const samples of channels) for (const v of samples) peak = Math.max(peak,Math.abs(v));
        if (!peak) return warn("选区内没有声音，请移动入出点。");
        for (const samples of channels) {
            const i = samples.findIndex(v => Math.abs(v) >= peak*.1);
            if (i >= 0) onset = Math.min(onset,i);
        }
        const delay = onset*1000/rate;
        const from = a + (delay > 4 ? delay-1.5 : 0), when = context.currentTime+.012;
        const voice = scheduleVoice(ed.buffer,when,from/1000,(b-from)/1000,fade/1000,.0015);
        if (!voice) return;
        ed.playing = row.role;
        voice.onended = () => { if (serial === requestSerial) stop(); };
        const animate = () => {
            if (serial !== requestSerial) return;
            drawCuts(ed,clamp(from+(context.currentTime-when)*1000,from,b));
            ed.raf = requestAnimationFrame(animate);
        };
        animate();
    } catch (error) { warn(error); }
}
async function deliver(dawOnly) {
    const ed = editor;
    if (!ed || ed.exporting || busy) return;
    const revision = ed.revision;
    const body = {state_version:stage.state_version,daw_only:dawOnly};
    if (!dawOnly) for (const {role,range} of ed.rows) body[role+"_range"] = range;
    ed.exporting = $("dawExport").disabled = $("trimExport").disabled = true;
    $("trimStatus").textContent = dawOnly ? "正在还原干分轨…" : "正在裁切、归一化并复测 4× True Peak…";
    try {
        const result = await api(base+"tournaments/"+tid+"/trim-export",body);
        if (ed !== editor || revision !== ed.revision) return;
        if (!dawOnly) {
            $("trimReport").replaceChildren();
            $("downloads").replaceChildren();
            for (const [key,name] of Object.entries(trackNames)) {
                const m = result[key];
                const line = make("div",name+"　"+format(m.duration_ms)+" ms　起音 "+format(m.onset_ms)+
                    " ms　"+format(m.integrated_lufs)+" LUFS　"+format(m.true_peak_dbtp)+
                    " dBTP　削波 "+m.clipped_samples+"　"+(m.passed ? "✓" : m.failed.join(" / ")));
                $("trimReport").append(line);
            }
        }
        const names = {cast:"cast.wav",impact:"impact.wav",zip:"game_pair.zip",daw:"daw_stems.zip"};
        for (const [key,url] of Object.entries(result.downloads)) {
            const link = make("a","↓ "+names[key],key==="zip" ? "button go" : "button");
            Object.assign(link,{href:url,download:names[key],id:"download_"+key});
            if (dawOnly) $("download_daw")?.remove();
            $("downloads").append(link);
            if (dawOnly) link.click();
        }
        $("trimStatus").textContent = [result.passed ? (dawOnly ? "DAW 干分轨" : "体检通过 · 48 kHz 立体声 PCM16") :
            "体检未通过，请调整选区或档位。",usageText[result.usage_status],result.daw_error].filter(Boolean).join(" · ");
    } catch (error) {
        if (ed === editor && revision === ed.revision) $("trimStatus").textContent = error.message;
    } finally {
        if (ed === editor) ed.exporting = $("dawExport").disabled = $("trimExport").disabled = false;
    }
}
$("trimExport").onclick = () => deliver(false);
$("dawExport").onclick = () => deliver(true);

const local = {
    save(key,value) { try { localStorage.setItem("foundry."+key,value); } catch {} },
    load(key) { try { return localStorage.getItem("foundry."+key); } catch { return null; } }
};
async function history() {
    const [all,styles] = await Promise.all([api(base+"tournaments"), api(base+"anchors")]);
    projects = all.tournaments;
    anchors = styles.anchors;
    $("history").replaceChildren(new Option("历史任务 · "+projects.length,""),
        ...projects.map(p => new Option(p.config.vfx.name+" · "+stages[p.stage][0]+" · "+p.tournament_id.slice(0,6),p.tournament_id)));
    $("history").value = tid;
    $("anchor").replaceChildren(new Option("引用风格锚点",""),
        ...anchors.map(a => new Option(a.name+" · "+a.description.slice(0,18)+" · "+a.id.slice(0,6),a.id)));
}
function newSession(vfx) {
    tid = "";
    local.save("tid","");
    $("history").value = "";
    $("anchor").value = "";
    loadPipeline();
    display(null);
    show(vfx);
}
async function restore(id) {
    const project = projects.find(x => x.tournament_id === id);
    if (!project) throw new Error("找不到历史任务");
    const cfg = project.config;
    const state = await api(base+"tournaments/"+id+"/state");
    const next = ["BLIND_SET_A","BLIND_SET_B","FINALS_4_TO_1","DEFENSE_BALLOT"].includes(state.stage)
        ? await api(blind+"tournaments/"+id+"/ballot") : state;
    tid = id;
    $("history").value = id;
    local.save("tid",tid);
    $("description").value = cfg.description;
    $("category").value = cfg.category;
    $("online").checked = cfg.online;
    $("cue_mode").value = cfg.cue_mode || "pair";
    applyPipeline(cfg);
    $("anchor").value = cfg.anchor_id || "";
    display(next);
    show(cfg.vfx,cfg);
}
async function withTask(fn) {
    if (busy) return;
    setBusy(true);
    try { await fn(); }
    catch (error) {
        warn(error);
        try {
            await history();
            if (tid && projects.some(x => x.tournament_id === tid)) await restore(tid);
            else if (tid) newSession(visual || library[0]);
        } catch {}
    } finally { setBusy(false); }
}
async function follow(job) {
    local.save("job",job.job_id);
    $("job").hidden = false;
    if (tid) display(null);
    try {
        while (job.status === "running" || job.status === "queued") {
            $("progress").value = job.progress;
            $("jobPhase").textContent = job.phase + "　" + job.progress + "%";
            await new Promise(resolve => setTimeout(resolve,1000));
            job = await api(base+"jobs/"+job.job_id);
        }
        if (job.status !== "done") throw new Error(job.phase);
        if (job.notice) warn(job.notice);
        await history();
        await restore(job.tournament_id);
    } finally {
        local.save("job","");
        $("job").hidden = true;
    }
}
function submit(action) {
    return withTask(async () => {
        stop();
        const body = {ballot_id:ballot?.ballot_id || null, selections:action === "veto_all" ? [] : [...picked],
            action, state_version:stage.state_version, idempotency_key:crypto.randomUUID(),
            feedback:$("feedback").value.trim()};
        const next = await api(blind+"tournaments/"+tid+"/vote",body);
        display(next);
        await history();
        if (ready) start();
    });
}
$("fresh").onclick = () => newSession(visual || library[0]);
$("deleteTask").onclick = () => {
    const id = tid;
    const project = projects.find(x => x.tournament_id === id);
    if (!project || busy) return;
    const title = project.config.vfx.name+" · "+id.slice(0,6);
    if (!confirm("确定删除任务「"+title+"」？\n将永久删除各轮候选、盲听票据及导出文件。已保存的风格锚点和已导出的音频文件会保留。")) return;
    withTask(async () => {
        stop();
        const result = await api(base+"tournaments/"+id, null, false, "DELETE");
        tid = "";
        local.save("tid","");
        local.save("job","");
        display(null);
        await history();
        const next = projects.find(p => p.stage !== locked) || projects[0];
        if (next) await restore(next.tournament_id);
        else newSession(visual || library[0]);
        warn(result.cleanup_pending ? "任务已移除，部分隔离文件尚待清理。" : "任务已删除");
    });
};
$("history").onchange = () => {
    const id = $("history").value;
    if (!id) return newSession(visual || library[0]);
    withTask(() => restore(id));
};
$("anchor").onchange = () => {
    const anchor = anchors.find(x => x.id === $("anchor").value);
    if (anchor) {
        $("category").value = anchor.category;
        const m = anchor.anchors.at(-1).metrics;
        $("help").textContent = "参考定稿的分层增益与音高 · "+format(m.lufs)+" LUFS · "+
            format(m.true_peak_dbtp)+" dBTP · "+anchor.description;
    } else setBusy(busy);
};
for (const button of $("tags").children) button.onclick = () => $("description").value = button.textContent;
$("generate").onclick = () => withTask(async () => {
    if (!visual) throw new Error("请先选用或上传一个特效");
    if (!pipeline().sources.length) throw new Error("请至少选择一种音源");
    const config = {
        vfx_id:visual.id, total_duration_ms:duration, category:$("category").value,
        pipeline:pipeline(), cue_mode:$("cue_mode").value,
        keyframes:Object.fromEntries(keys.map(k => [k, +$(k).value])),
        description:$("description").value.trim(), online:$("online").checked, anchor_id:$("anchor").value
    };
    await follow(await api(base+"generate",config));
});
$("confirm").onclick = () => submit(stage.stage === "DEFENSE_BALLOT" ? "continue" : "select");
$("veto").onclick = () => submit("veto_all");
$("finalize").onclick = () => submit("finalize");
$("pickFinal").onclick = () => submit("finalize");
$("evolve").onclick = () => withTask(async () => {
    const feedback = $("feedback").value.trim();
    if (!feedback) { $("feedback").focus(); throw new Error("请写下希望调整的地方"); }
    await follow(await api(base+"tournaments/"+tid+"/evolve",{feedback,state_version:stage.state_version}));
});
$("cycle").onclick = () => {
    if (stage.stage !== resetStage && !confirm("结束本周期并让所有用过的底材进入冷却？当前选票将失效。")) return;
    withTask(async () => follow(await api(base+"tournaments/"+tid+"/reset-cycle",{state_version:stage.state_version})));
};
async function init() {
    setBusy(true);
    display(null);
    loadPipeline();
    detectEngines();
    try {
        const catalog = await api(base+"catalog");
        const order = Object.keys(presets);
        const rank = item => order.includes(item.id) ? order.indexOf(item.id) : order.length;
        library = catalog.effects.sort((a,b) => rank(a)-rank(b));
        $("libraryCount").textContent = library.length;
        for (const key of new Set(library.map(x => x.category))) $("filter").add(new Option(categories[key] || key, key));
        show(library[0]);
        await history();
        const job = local.load("job");
        if (job) {
            try { await follow(await api(base+"jobs/"+job)); return; }
            catch (error) { local.save("job",""); warn(error); }
        }
        const saved = local.load("tid");
        if (projects.some(x => x.tournament_id === saved)) await restore(saved);
        else if (projects.length) {
            const active = projects.find(x => x.stage !== locked) || projects[0];
            await restore(active.tournament_id);
        }
    } catch (error) { warn(error); }
    finally { setBusy(false); }
}
init();
})();
