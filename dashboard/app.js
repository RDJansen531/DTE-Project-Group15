// Live 3D view of the Aruba digital twin.
// The page holds no logic about the home: it draws whatever the twin publishes
// on aruba/twin/state and lists what arrives on aruba/twin/events.

import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';

const SCALE = 0.1;                 // floor-plan pixels to scene units
const WALL_HEIGHT = 2.6;
const ROOM_COLORS = {
  kitchen: 0xe6780a, dining: 0xa05ac8, living: 0x1f9d55, bedroom: 0x2f7ad9,
  ensuite: 0xc8328c, hallway: 0x8a949c, office: 0xd23c3c, bathroom: 0x12a5aa,
};
const COLORS = { idle: 0x7b8a94, motion: 0xffb347, temperature: 0xc86bff, doorClosed: 0x5fd38d,
                 doorOpen: 0xffb347, alert: 0xff5d5d, resident: 0x2ec4b6 };
const $ = (id) => document.getElementById(id);

function showProblem(html) {
  $('problem').innerHTML = html;
  $('problem').classList.remove('hidden');
}

// ---------------------------------------------------------------- scene setup

const container = $('scene');
const renderer = new THREE.WebGLRenderer({ antialias: true });
renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
renderer.setSize(window.innerWidth, window.innerHeight);
container.appendChild(renderer.domElement);

const scene = new THREE.Scene();
scene.background = new THREE.Color(0x0f1418);
const camera = new THREE.PerspectiveCamera(42, window.innerWidth / window.innerHeight, 0.1, 500);
camera.position.set(0, 46, 34);
const controls = new OrbitControls(camera, renderer.domElement);
controls.target.set(0, 0, 0);
controls.maxPolarAngle = Math.PI / 2.1;
controls.minDistance = 12;
controls.maxDistance = 120;
controls.enableDamping = true;
controls.update();

scene.add(new THREE.AmbientLight(0xffffff, 1.6));
const sun = new THREE.DirectionalLight(0xffffff, 1.2);
sun.position.set(20, 40, 10);
scene.add(sun);

window.addEventListener('resize', () => {
  camera.aspect = window.innerWidth / window.innerHeight;
  camera.updateProjectionMatrix();
  renderer.setSize(window.innerWidth, window.innerHeight);
});

// ------------------------------------------------------------- home geometry

let home = null;
let plan = { width: 433, height: 358 };
const sensorObjects = {};      // sensor id -> { mesh, kind, halo, flashUntil }
const roomObjects = {};        // room id -> { slabs: [...], label, center }
const doorObjects = {};        // door sensor id -> mesh
let resident = null;
let residentTarget = null;

function toScene(x, y, height = 0) {
  return new THREE.Vector3((x - plan.width / 2) * SCALE, height, (y - plan.height / 2) * SCALE);
}

function makeLabel(lines, color = '#e8eef2') {
  const canvas = document.createElement('canvas');
  canvas.width = 512;
  canvas.height = 160;
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: texture, transparent: true, depthTest: false }));
  sprite.scale.set(8, 2.5, 1);
  sprite.userData.draw = (text, sub, tint) => {
    const context = canvas.getContext('2d');
    context.clearRect(0, 0, canvas.width, canvas.height);
    context.textAlign = 'center';
    context.lineWidth = 8;
    context.strokeStyle = 'rgba(10,14,18,0.9)';
    context.font = '600 54px -apple-system, Segoe UI, Helvetica, Arial, sans-serif';
    context.fillStyle = tint || color;
    context.strokeText(text, 256, 64);
    context.fillText(text, 256, 64);
    if (sub) {
      context.font = '400 44px -apple-system, Segoe UI, Helvetica, Arial, sans-serif';
      context.fillStyle = '#c9d3da';
      context.strokeText(sub, 256, 124);
      context.fillText(sub, 256, 124);
    }
    texture.needsUpdate = true;
  };
  sprite.userData.draw(lines[0], lines[1]);
  return sprite;
}

function buildHome() {
  plan = { width: home.floorplan.width, height: home.floorplan.height };
  const width = plan.width * SCALE;
  const depth = plan.height * SCALE;

  // The CASAS floor plan as the floor.
  const texture = new THREE.TextureLoader().load('../' + home.floorplan.image);
  texture.colorSpace = THREE.SRGBColorSpace;
  const floor = new THREE.Mesh(new THREE.PlaneGeometry(width, depth),
                               new THREE.MeshBasicMaterial({ map: texture, color: 0xc4ccd2 }));
  floor.rotation.x = -Math.PI / 2;
  scene.add(floor);

  // Rooms: a coloured slab that lights up when occupied, and wall outlines.
  for (const [roomId, room] of Object.entries(home.rooms)) {
    const color = ROOM_COLORS[roomId] || 0x888888;
    const slabs = [];
    let largest = null;
    for (const [x1, y1, x2, y2] of room.areas || []) {
      const w = (x2 - x1) * SCALE;
      const d = (y2 - y1) * SCALE;
      const centre = toScene((x1 + x2) / 2, (y1 + y2) / 2);
      const slab = new THREE.Mesh(new THREE.BoxGeometry(w, 0.06, d),
        new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.0, depthWrite: false }));
      slab.position.set(centre.x, 0.05, centre.z);
      scene.add(slab);
      slabs.push(slab);
      const walls = new THREE.LineSegments(
        new THREE.EdgesGeometry(new THREE.BoxGeometry(w, WALL_HEIGHT, d)),
        new THREE.LineBasicMaterial({ color, transparent: true, opacity: 0.55 }));
      walls.position.set(centre.x, WALL_HEIGHT / 2, centre.z);
      scene.add(walls);
      if (!largest || w * d > largest.size) largest = { size: w * d, centre };
    }
    const label = makeLabel([room.name, '']);
    const centre = largest ? largest.centre : new THREE.Vector3();
    label.position.set(centre.x, WALL_HEIGHT + 1.4, centre.z);
    scene.add(label);
    roomObjects[roomId] = { slabs, label, name: room.name, shown: '' };
  }

  // Sensors.
  for (const [sensorId, sensor] of Object.entries(home.sensors)) {
    const position = toScene(sensor.x, sensor.y);
    if (sensor.sensor_type === 'motion') {
      const mesh = new THREE.Mesh(new THREE.SphereGeometry(0.32, 20, 14),
        new THREE.MeshStandardMaterial({ color: COLORS.idle, emissive: 0x000000, roughness: 0.5 }));
      mesh.position.set(position.x, 0.45, position.z);
      const radius = sensor.coverage === 'area' ? 3.2 : 0.9;
      const halo = new THREE.Mesh(new THREE.CircleGeometry(radius, 40),
        new THREE.MeshBasicMaterial({ color: COLORS.motion, transparent: true, opacity: 0.0, depthWrite: false }));
      halo.rotation.x = -Math.PI / 2;
      halo.position.set(position.x, 0.12, position.z);
      scene.add(halo);
      scene.add(mesh);
      sensorObjects[sensorId] = { mesh, halo, kind: 'motion', info: sensor, glow: 0 };
    } else if (sensor.sensor_type === 'temperature') {
      const mesh = new THREE.Mesh(new THREE.BoxGeometry(0.5, 0.5, 0.5),
        new THREE.MeshStandardMaterial({ color: COLORS.temperature, roughness: 0.4 }));
      mesh.position.set(position.x, 0.3, position.z);
      scene.add(mesh);
      sensorObjects[sensorId] = { mesh, kind: 'temperature', info: sensor };
    } else {
      const mesh = new THREE.Mesh(new THREE.BoxGeometry(2.6, 1.9, 0.22),
        new THREE.MeshStandardMaterial({ color: COLORS.doorClosed, roughness: 0.5 }));
      mesh.position.set(position.x, 0.95, position.z);
      scene.add(mesh);
      sensorObjects[sensorId] = { mesh, kind: 'door', info: sensor };
      doorObjects[sensorId] = mesh;
    }
    sensorObjects[sensorId].mesh.userData.sensorId = sensorId;
  }

  // The resident: a simple figure with a ring on the floor.
  resident = new THREE.Group();
  const material = new THREE.MeshStandardMaterial({ color: COLORS.resident, emissive: 0x0b4f49, roughness: 0.35 });
  const body = new THREE.Mesh(new THREE.CylinderGeometry(0.42, 0.55, 1.5, 20), material);
  body.position.y = 0.95;
  const head = new THREE.Mesh(new THREE.SphereGeometry(0.42, 20, 16), material);
  head.position.y = 2.05;
  const ring = new THREE.Mesh(new THREE.RingGeometry(0.9, 1.15, 40),
    new THREE.MeshBasicMaterial({ color: COLORS.resident, transparent: true, opacity: 0.8, side: THREE.DoubleSide }));
  ring.rotation.x = -Math.PI / 2;
  ring.position.y = 0.14;
  resident.add(body, head, ring);
  resident.userData.ring = ring;
  resident.visible = false;
  scene.add(resident);
}

// ------------------------------------------------------------------ helpers

function duration(seconds) {
  if (seconds === null || seconds === undefined) return '-';
  seconds = Math.floor(seconds);
  if (seconds < 60) return `${seconds} s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min`;
  return `${Math.floor(seconds / 3600)} h ${String(Math.floor((seconds % 3600) / 60)).padStart(2, '0')} min`;
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function replace(parent, children) {
  parent.replaceChildren(...children);
}

function temperatureColor(celsius) {
  const t = Math.max(0, Math.min(1, (celsius - 16) / 16));       // 16 C blue ... 32 C red
  return new THREE.Color().setHSL(0.62 - 0.62 * t, 0.85, 0.55);
}

const DAY_COLORS = {
  Sleep: '#6aa9ff', Toilet: '#c8328c', Kitchen: '#e6780a', Eating: '#a05ac8',
  Leisure: '#1f9d55', Work: '#d23c3c', Away: '#8a949c', Unknown: '#4a5660',
};

const ALERT_NAMES = {
  unusual_inactivity: 'Unusual inactivity', away_unusually_long: 'Away unusually long',
  night_wandering: 'Night-time wandering', door_open_too_long: 'Door open too long',
  room_too_hot: 'Room too hot', room_too_cold: 'Room too cold', sensor_silent: 'Sensor silent',
  sensor_fault: 'Sensor fault', sensor_invalid_reading: 'Unreadable sensor value', sensor_stuck_on: 'Sensor stuck on',
};
const SENSOR_ALERTS = new Set(['sensor_fault', 'sensor_invalid_reading', 'sensor_stuck_on', 'sensor_silent']);

// ------------------------------------------------------------ state updates

let latest = null;

function applyState(state) {
  latest = state;
  if (!home) return;
  const resident_ = state.resident;
  const alerts = state.alerts || [];
  const alertRooms = new Set(alerts.map((a) => a.room).filter(Boolean));
  const alertSensors = new Set(alerts.map((a) => a.sensor).filter(Boolean));

  // Clock.
  if (state.dataset_time) {
    const [date, time] = state.dataset_time.split('T');
    const day = new Date(date + 'T12:00:00').toLocaleDateString('en-GB',
      { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' });
    $('clock-date').textContent = day;
    $('clock-time').textContent = time.slice(0, 8);
  }

  // Resident card.
  const where = resident_.presence === 'away' ? 'Out of the house'
    : resident_.room_name || 'Unknown';
  $('resident-where').textContent = where;
  $('resident-since').textContent = resident_.since ? `since ${resident_.since.slice(11, 16)}` : '';
  $('resident-inactive').textContent = resident_.inactive_seconds === null ? '-'
    : `${duration(resident_.inactive_seconds)} ago`;
  const fault = state.sensor_fault || {};
  $('second-person').classList.toggle('hidden', !state.possible_second_person || fault.active);
  $('fault-note').classList.toggle('hidden', !fault.active);

  // Activity card.
  const activity = state.activity;
  $('activity-label').textContent = activity ? activity.label
    : (resident_.presence === 'away' ? 'Away' : '-');
  $('activity-guess').classList.toggle('hidden', !(activity && activity.is_guess));
  $('activity-since').textContent = activity ? `since ${activity.since.slice(11, 16)}` : '';
  const bars = [];
  if (activity) {
    const sorted = Object.entries(activity.probabilities).sort((a, b) => b[1] - a[1]);
    sorted.forEach(([name, p], index) => {
      const row = element('div', 'bar' + (index === 0 ? ' top' : ''));
      const track = element('div', 'track');
      const fill = element('div', 'fill');
      fill.style.width = `${Math.round(p * 100)}%`;
      track.appendChild(fill);
      row.append(element('span', '', name), track, element('span', '', `${Math.round(p * 100)}%`));
      bars.push(row);
    });
  }
  replace($('activity-bars'), bars);

  // Doors card and door meshes.
  const doorRows = [];
  for (const [sensorId, door] of Object.entries(state.doors)) {
    const alerting = alertSensors.has(sensorId);
    const open = door.state === 'OPEN';
    const row = element('div', 'row');
    const text = door.state === 'unknown' ? 'unknown'
      : open ? `open for ${duration(door.open_seconds)}` : 'closed';
    row.append(element('span', '', door.name),
      element('b', alerting ? 'state-alert' : open ? 'state-open' : 'state-close', text));
    doorRows.push(row);
    const mesh = doorObjects[sensorId];
    if (mesh) {
      mesh.material.color.setHex(alerting ? COLORS.alert : open ? COLORS.doorOpen : COLORS.doorClosed);
      mesh.rotation.y = open ? 1.05 : 0;
    }
  }
  replace($('doors'), doorRows);

  // Rooms card, room slabs and labels.
  const roomRows = [];
  for (const [roomId, room] of Object.entries(state.rooms)) {
    const objects = roomObjects[roomId];
    const temperature = room.temperature ? `${room.temperature.celsius.toFixed(1)} °C` : '';
    const row = element('div', 'row');
    row.append(element('span', room.occupied ? 'here' : '', room.name), element('b', '', temperature || '-'));
    roomRows.push(row);
    if (!objects) continue;
    const alerting = alertRooms.has(roomId);
    for (const slab of objects.slabs) {
      slab.material.opacity = alerting ? 0.5 : room.occupied ? 0.38 : 0.0;
      slab.material.color.setHex(alerting ? COLORS.alert : (ROOM_COLORS[roomId] || 0x888888));
    }
    const shown = `${room.name}|${temperature}|${room.occupied}`;
    if (shown !== objects.shown) {
      objects.label.userData.draw(room.name, temperature, room.occupied ? '#2ec4b6' : undefined);
      objects.shown = shown;
    }
  }
  replace($('rooms'), roomRows);

  // Sensors.
  for (const [sensorId, reading] of Object.entries(state.sensors)) {
    const object = sensorObjects[sensorId];
    if (!object) continue;
    object.reading = reading;
    if (object.kind === 'motion') {
      if (reading.value === 'ON') object.glow = 1;
      object.on = reading.value === 'ON';
    } else if (object.kind === 'temperature' && typeof reading.value === 'number') {
      object.mesh.material.color.copy(temperatureColor(reading.value));
    }
    object.alerting = alertSensors.has(sensorId);
    if (object.alerting && object.kind === 'temperature') object.mesh.material.color.setHex(COLORS.alert);
  }

  // Resident figure: stands at the sensor that last saw movement.
  const at = home.sensors[resident_.last_motion_sensor];
  if (resident_.presence === 'home' && at) {
    residentTarget = toScene(at.x, at.y);
    if (!resident.visible) resident.position.copy(residentTarget);
    resident.visible = true;
  } else {
    resident.visible = false;
  }

  // Alerts card.
  $('alert-count').textContent = String(alerts.length);
  $('alert-count').classList.toggle('active', alerts.length > 0);
  replace($('alerts'), alerts.length ? alerts.map((alert) => {
    const node = element('div', 'alert');
    node.append(element('span', 'kind', ALERT_NAMES[alert.type] || alert.type),
      element('span', '', alert.message + ' '),
      element('span', 'when', `since ${alert.since.slice(5, 16).replace('T', ' ')}`));
    return node;
  }) : [element('div', 'muted', 'No active alerts')]);

  // Sensor health card: invalid conditions reported by the twin.
  const sensorAlerts = alerts.filter((a) => SENSOR_ALERTS.has(a.type));
  const total = Object.keys(state.sensors).length;
  const invalidTotal = Object.values(state.sensors).reduce((sum, s) => sum + (s.invalid_readings || 0), 0);
  const healthRows = [];
  const summary = element('div', 'row');
  summary.append(element('span', '', `${total} sensors`),
    element('b', sensorAlerts.length ? 'state-alert' : 'state-close',
      sensorAlerts.length ? `${sensorAlerts.length} problem${sensorAlerts.length > 1 ? 's' : ''}` : 'all working'));
  healthRows.push(summary);
  if (fault.active) {
    const row = element('div', 'row');
    row.append(element('span', '', 'Motion sensors on at once'),
      element("b", "state-alert", `${fault.motion_sensors_on} (normal: at most ${fault.threshold - 1})`));
    healthRows.push(row);
  }
  for (const alert of sensorAlerts.filter((a) => a.type !== 'sensor_fault')) {
    const row = element('div', 'row');
    row.append(element('span', '', alert.sensor || ''), element('b', 'state-alert', ALERT_NAMES[alert.type]));
    healthRows.push(row);
  }
  const invalidRow = element('div', 'row');
  invalidRow.append(element('span', '', 'Unreadable values this replay'), element('b', '', String(invalidTotal)));
  healthRows.push(invalidRow);
  replace($('health'), healthRows);
  const limits = state.alert_limits;
  $('limits-info').textContent = !limits ? ''
    : limits.mode === 'adaptive'
      ? `Alert limits re-learned daily from the last ${limits.days} days (updated ${limits.updated}). Night hours: ${(limits.night_hours || []).map((h) => String(h).padStart(2, '0') + ':00').join(', ')}.`
      : 'Alert limits learned once from the training months.';

  // Last 24 hours card: how the resident's time was split, as reported by the twin.
  const day = state.activity_24h;
  if (day && Object.keys(day.hours).length) {
    const covered = day.covered_hours >= day.window_hours - 0.01
      ? 'Time per activity over the last 24 hours'
      : `Since the replay started (${duration(day.covered_hours * 3600)} so far)`;
    $('day-covered').textContent = covered;
    replace($('day-bars'), Object.entries(day.hours).map(([name, hours]) => {
      const row = element('div', 'bar day');
      const track = element('div', 'track');
      const fill = element('div', 'fill');
      fill.style.width = `${Math.round((hours / day.covered_hours) * 100)}%`;
      fill.style.background = DAY_COLORS[name] || '#8fa1ad';
      track.appendChild(fill);
      row.append(element('span', '', name), track, element('span', '', duration(hours * 3600)));
      return row;
    }));
  } else {
    $('day-covered').textContent = 'Waiting for the replay';
    replace($('day-bars'), []);
  }
}

// ------------------------------------------------------------------- events

const eventLog = [];

function describe(event) {
  switch (event.type) {
    case 'room_entered': return `Entered ${home?.rooms[event.room]?.name || event.room}`;
    case 'door_opened': return `${event.door} opened`;
    case 'door_closed': return `${event.door} closed`;
    case 'resident_left': return `Resident left by the ${event.door.toLowerCase()}`;
    case 'resident_returned': return 'Resident came home';
    case 'activity_changed': return `Activity: ${event.activity}${event.is_guess ? ' (guess)' : ''}`;
    case 'alert_raised': return `ALERT ${ALERT_NAMES[event.alert] || event.alert}`;
    case 'alert_cleared': return `Cleared: ${ALERT_NAMES[event.alert] || event.alert}`;
    case 'sensor_fault_started': return `SENSOR FAULT: ${event.motion_sensors_on} sensors on at once`;
    case 'sensor_fault_ended': return 'Sensor fault over';
    default: return event.type;
  }
}

function addEvent(event) {
  if (event.type === 'sensor_invalid_reading' || event.type === 'activity_changed') return;
  eventLog.unshift(event);
  eventLog.length = Math.min(eventLog.length, 14);
  replace($('events'), eventLog.map((entry) => {
    const row = element('div', `event ${entry.type}`);
    row.append(element('time', '', entry.timestamp.slice(11, 19)), element('span', '', describe(entry)));
    return row;
  }));
}

// ----------------------------------------------------------- replay buttons

let replayState = null;

function showReplayState(status) {
  replayState = status.state === 'resumed' ? 'running' : status.state;
  const labels = { running: 'playing', paused: 'paused', finished: 'finished', interrupted: 'stopped' };
  $('replay-status').textContent = `replay ${labels[replayState] || replayState} at ${status.speed}x`;
  const button = $('play-pause');
  button.textContent = replayState === 'paused' ? 'Play' : 'Pause';
  button.classList.toggle('paused', replayState === 'paused');
  button.disabled = !(replayState === 'running' || replayState === 'paused');
  // A finished replay waits for Restart; an interrupted one (Ctrl+C) has exited.
  $('restart').disabled = !(replayState === 'running' || replayState === 'paused' || replayState === 'finished');
}

// --------------------------------------------------------------------- MQTT

function connect() {
  if (typeof mqtt === 'undefined') {
    showProblem('The MQTT library is missing. Run <code>sh dashboard/get_vendor.sh</code> once, then reload.');
    return;
  }
  const url = `ws://${window.location.hostname || 'localhost'}:9001`;
  const client = mqtt.connect(url, { clientId: 'aruba-dashboard-' + Math.random().toString(16).slice(2, 8) });
  const pill = $('connection');
  const send = (command) => client.publish('aruba/replay/control', JSON.stringify({ command }), { qos: 1 });
  $('play-pause').onclick = () => send(replayState === 'paused' ? 'resume' : 'pause');
  $('restart').onclick = () => send('restart');
  client.on('connect', () => {
    pill.textContent = 'broker: connected';
    pill.className = 'pill on';
    client.subscribe(['aruba/twin/state', 'aruba/twin/events', 'aruba/replay/status']);
  });
  const offline = () => { pill.textContent = 'broker: not connected'; pill.className = 'pill off'; };
  client.on('close', offline);
  client.on('error', offline);
  client.on('message', (topic, payload) => {
    let message;
    try { message = JSON.parse(payload.toString()); } catch (error) { return; }
    if (topic === 'aruba/twin/state') applyState(message);
    else if (topic === 'aruba/twin/events') addEvent(message);
    else if (topic === 'aruba/replay/status') {
      if (message.state === 'running') { eventLog.length = 0; replace($('events'), [element('div', 'muted', 'Nothing yet')]); }
      showReplayState(message);
    }
  });
}

// ------------------------------------------------------------------ tooltip

const raycaster = new THREE.Raycaster();
const pointer = new THREE.Vector2();
renderer.domElement.addEventListener('pointermove', (event) => {
  pointer.x = (event.clientX / window.innerWidth) * 2 - 1;
  pointer.y = -(event.clientY / window.innerHeight) * 2 + 1;
  raycaster.setFromCamera(pointer, camera);
  const hits = raycaster.intersectObjects(Object.values(sensorObjects).map((o) => o.mesh), false);
  const tooltip = $('tooltip');
  if (!hits.length) { tooltip.classList.add('hidden'); return; }
  const sensorId = hits[0].object.userData.sensorId;
  const object = sensorObjects[sensorId];
  const reading = object.reading || {};
  const value = reading.value === null || reading.value === undefined ? 'no reading yet'
    : object.kind === 'temperature' ? `${reading.value} °C` : reading.value;
  const title = element('b', '', sensorId);
  const lines = [title, document.createTextNode(` ${object.info.sensor_type}`), element('br'),
    document.createTextNode(object.info.place), element('br'),
    document.createTextNode(`${value}${reading.timestamp ? ' at ' + reading.timestamp.slice(11, 19) : ''}`)];
  if (reading.invalid_readings) lines.push(element('br'), document.createTextNode(`${reading.invalid_readings} invalid readings`));
  tooltip.replaceChildren(...lines);
  tooltip.style.left = `${event.clientX + 14}px`;
  tooltip.style.top = `${event.clientY + 14}px`;
  tooltip.classList.remove('hidden');
});

// ---------------------------------------------------------------- animation

const timer = new THREE.Clock();
function animate() {
  requestAnimationFrame(animate);
  const delta = timer.getDelta();
  const elapsed = timer.elapsedTime;
  for (const object of Object.values(sensorObjects)) {
    if (object.kind !== 'motion') continue;
    // A sensor stays bright while it reports ON, then fades over about two seconds.
    if (!object.on) object.glow = Math.max(0, object.glow - delta / 2);
    const glow = object.glow;
    object.mesh.material.color.setHex(object.alerting ? COLORS.alert : glow > 0.05 ? COLORS.motion : COLORS.idle);
    object.mesh.material.emissive.setHex(glow > 0.05 ? 0xa85a00 : 0x000000);
    object.mesh.scale.setScalar(1 + 0.7 * glow);
    object.halo.material.opacity = 0.32 * glow;
  }
  if (resident && resident.visible && residentTarget) {
    resident.position.lerp(residentTarget, Math.min(1, delta * 6));
    resident.userData.ring.scale.setScalar(1 + 0.12 * Math.sin(elapsed * 3));
  }
  controls.update();
  renderer.render(scene, camera);
}

// -------------------------------------------------------------------- start

async function start() {
  try {
    const response = await fetch('../config/home.json');
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    home = await response.json();
  } catch (error) {
    showProblem('Could not load <code>config/home.json</code>. Serve the repository root, for example ' +
      '<code>python -m http.server 8080</code>, and open <code>http://localhost:8080/dashboard/</code>.');
    return;
  }
  buildHome();
  if (latest) applyState(latest);
  animate();
  connect();
}

start();
