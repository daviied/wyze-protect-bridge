'use strict';
const $ = s => document.querySelector(s), main = $('#main');
let S = null, view = 'cams', camId = null, edit = null, timers = [];

/* el('div.card', {onclick}, ...children): text is always set as text, so names cannot inject HTML */
function el(tag, props = {}, ...kids) {
  const [t, ...cls] = tag.split('.'), e = document.createElement(t);
  if (cls.length) e.className = cls.join(' ');
  for (const [k, v] of Object.entries(props)) k.startsWith('on') || k in e ? e[k] = v : e.setAttribute(k, v);
  e.append(...kids.flat().filter(k => k != null && k !== false));
  return e;
}
async function api(path, method = 'GET', body) {
  const r = await fetch('/api/' + path, {method, headers: {'X-Requested-With': 'bridge', 'Content-Type': 'application/json'},
    body: body && JSON.stringify(body)});
  const d = await r.json().catch(() => ({error: 'The server did not answer'}));
  if (r.status === 401) { S = null; await load(); }
  if (!r.ok) throw Error(d.error || 'Error ' + r.status);
  return d;
}
function toast(m) { const t = $('#toast'); t.textContent = m; t.className = 'on'; clearTimeout(toast.t); toast.t = setTimeout(() => t.className = '', 4000); }
async function act(btn, fn, ok) {
  if (btn) btn.disabled = true;
  try { await fn(); if (ok) toast(ok); return true; } catch (e) { toast(e.message); return false; } finally { if (btn) btn.disabled = false; }
}
const btn = (text, fn, cls = '', ok) => el('button' + (cls && '.' + cls), {type: 'button', onclick: e => act(e.currentTarget, fn, ok)}, text);
const field = (label, props, hint) => el('label', {}, el('span', {}, label), el('input', props), hint && el('p.muted', {}, hint));
const pick = (label, value, opts, onchange) => el('label', {}, el('span', {}, label),
  el('select', {onchange}, opts.map(([v, t]) => el('option', {value: v, selected: String(v) === String(value)}, t))));
const check = (label, checked, onchange) => el('label.chk', {}, el('input', {type: 'checkbox', checked, onchange}), el('span', {}, label));
const every = (ms, fn) => timers.push(setInterval(() => document.hidden || fn(), ms));

async function load() {
  try { S = await fetch('/api/state').then(r => r.json()); } catch { toast('The server did not answer'); }
}
async function go(v, id) { view = v; camId = id; edit = null; await load(); render(); scrollTo(0, 0); }
function render() {
  timers.forEach(clearInterval); timers = [];
  $('#nav').replaceChildren(); main.replaceChildren();
  if (!S) return main.append(el('p.err', {}, 'The server did not answer.'), btn('Try again', () => go('cams')));
  if (S.setup || S.login) return gate();
  for (const [v, t] of [['cams', 'Cameras'], ['faces', 'Faces'], ['set', 'Settings']]) {
    const b = btn(t, () => go(v)); if (view === v || (v === 'cams' && view === 'cam')) b.setAttribute('aria-current', 'page');
    $('#nav').append(b);
  }
  ({cams, cam, faces, set: settings})[view]();
}
function gate() {
  const first = S.setup;
  main.append(el('form.card.narrow', {onsubmit: async e => {
    e.preventDefault(); const p = e.target.pw.value;
    if (await act(null, () => api(first ? 'setup' : 'login', 'POST', {password: p}))) go(first ? 'set' : 'cams');
  }}, el('h2', {}, first ? 'Make a password for this app' : 'Log in'),
    field('Password', {type: 'password', name: 'pw', required: true, minLength: first ? 8 : 1, autocomplete: first ? 'new-password' : 'current-password'},
      first && 'Use 8 or more characters.'),
    el('button.pri', {}, first ? 'Save' : 'Log in')));
}

const WORD = {live: 'Live', sleep: 'Sleep', waking: 'Waking'}, WHY = {mode: 'mode', motion: 'motion', view: 'live view'};
const FOUND = {person: 'Person', vehicle: 'Vehicle', animal: 'Animal'};
const PLACES = [['topLeft', 'Top left'], ['topMiddle', 'Top middle'], ['topRight', 'Top right'], ['bottomLeft', 'Bottom left'], ['bottomMiddle', 'Bottom middle'], ['bottomRight', 'Bottom right']];
const LOOK = {brightness: 'Brightness', contrast: 'Contrast', saturation: 'Color', hue: 'Hue', sharpness: 'Sharpness', denoise: 'Less noise'};
const UNIFI = {adopt: 'Ready. Open Protect and adopt this camera (UniFi camera, not third-party).', rejected: 'Protect rejected the login. Remove the camera from Protect, then push “Adopt again”.',
  connecting: 'Connecting to Protect…', connected: 'Connected to Protect.', stopped: 'The connection to Protect stopped. The app tries again.'};
const LAMP = {adopt: 'Light: ready. Open Protect and adopt “UP FloodLight”, then link it to this camera.', rejected: 'Light: Protect rejected it. Remove the light from Protect, then push “Adopt light again”.',
  changed: 'Light: Protect has a new certificate. Remove the light from Protect, then push “Adopt light again”.', noip: 'Light: it has no address. Your router gave none (DHCP), or the typed address is not possible. The app tries again.', busy: 'Light: port 8080 on the address of the camera is in use, so Protect cannot adopt the light.', connecting: 'Light: connecting to Protect…', wait: 'Light: waits until the camera is connected to Protect.', connected: 'Light: connected to Protect.'};
const PATH = {auto: 'Automatic', local: 'Local (LAN)', webrtc: 'Internet (WebRTC)', lake: 'Internet (Agora)', blink: 'Internet (Blink)', virtual: 'Virtual'};
function badges(c) {
  const s = c.status;
  if (!s) return [el('span.tag.sleep', {}, 'Off')];
  return [el('span.tag.' + s.state, {}, WORD[s.state] + (WHY[s.reason] ? ' · ' + WHY[s.reason] : '')),
    s.motion && el('span.tag.motion', {}, 'Motion'), s.found && el('span.tag.motion', {}, FOUND[s.found])];
}
function aiText(c) {
  const s = c.status, a = s && s.ai;
  if (!a) return '';
  if (c.protocol !== 'unifi') return 'Person detection and tracking need the UniFi AI connection.';
  if (s.state !== 'live') return 'Detection waits: the camera is not live.';
  return (a.runs ? 'Detection works.' : 'Detection waits for motion.') + (a.follows ? ' Follows a person now.' : '')
    + (a.last ? ` Last: ${FOUND[a.last[0]]}${a.last[1] ? ` (${a.last[1]}%)` : ''}, ${a.last[2]} s ago.` : ' Nothing found yet.')
    + (a.blocked ? ' Protect ignores people: turn on Person in the AI detections of this camera in Protect.' : '');
}
function info(c) {
  const s = c.status;
  return [c.net_error && el('p.err', {}, 'Network: ' + c.net_error), s && s.error && el('p.err', {}, s.error),
    c.unifi && el(c.unifi === 'connected' ? 'p.muted' : 'p.warn', {}, UNIFI[c.unifi]),
    c.lamp_state && el(c.lamp_state === 'connected' ? 'p.muted' : 'p.warn', {}, LAMP[c.lamp_state] + (c.lamp_own && c.lamp_address ? ` (${c.lamp_address})` : '')),
    s && s.damaged > 2 && el('p.warn', {}, `${s.damaged}% of the pictures from Blink have lost data. The app hides them. Move the camera nearer to the Wi-Fi router.`),
    s && !s.stream_ok && el('p.warn', {}, 'The Protect stream is starting.'),
    s && el('p.muted', {}, `Live today: ${s.live_minutes} min` + (c.address ? ` · ${c.address}` : '') + ` · ${PATH[s.path]}` + (s.battery != null ? ` · Battery ${s.battery}%` : ''))];
}
const accounts = () => S.account.ready || S.blink.ready;
const shot = c => el('img.shot', {alt: 'Picture from ' + c.name, src: c.status ? `/api/cameras/${c.id}/frame.jpg?${Date.now()}` : '/black.svg'});
function cams() {
  if (S.account.error) main.append(el('p.err', {}, 'Wyze: ' + S.account.error));
  if (S.blink.error) main.append(el('p.err', {}, 'Blink: ' + S.blink.error));
  const g = el('div.grid'), parts = {};
  for (const c of S.cameras) {
    const p = parts[c.id] = {b: el('div.row', {}, badges(c)), i: el('div', {}, info(c)), img: shot(c)};
    g.append(el('div.card.cam', {}, p.img, el('h2', {}, c.name), p.b, p.i, el('div.row', {}, btn('Open', () => go('cam', c.id), 'pri'),
      c.status && btn('Go live', () => api(`cameras/${c.id}/wake`, 'POST'), '', 'Waking the camera'))));
  }
  main.append(g);
  const box = el('div.card', {style: S.cameras.length ? 'margin-top:16px' : ''}, el('h2', {}, 'Add a camera'));
  const vip = el('input', {placeholder: 'IP address: automatic', inputMode: 'decimal', 'aria-label': 'IP address for the virtual camera'});
  box.append(el('div.win', {}, el('div', {}, 'Virtual camera ', el('span.muted', {}, 'for tests. You can replace it with a real camera later')),
    el('div.row', {}, !S.shared && vip, btn('Add virtual camera', async () => {
      const r = await api('cameras', 'POST', {virtual: true, ip: vip.value}); await go('cam', r.id); }, accounts() ? '' : 'pri'))));
  if (!accounts()) box.append(el('div.win', {}, el('div', {}, 'Wyze and Blink cameras'), el('div.row', {}, btn('Connect an account', () => go('set')))));
  else box.append(btn('Find cameras', async () => {
    const list = await api('discover');
    box.querySelectorAll('.found').forEach(x => x.remove());
    if (!list.length) toast('No cameras in your accounts');
    for (const f of list) {
      const ip = el('input', {placeholder: 'IP address: automatic', inputMode: 'decimal', 'aria-label': 'IP address for ' + f.name});
      box.append(el('div.win.found', {}, el('div', {}, f.name, ' ', el('span.muted', {}, `${f.model_name} · ${PATH[f.paths[0]]}`)), f.note && el('p.warn', {}, f.note),
        f.added ? el('p.muted', {}, 'Added') : el('div.row', {}, !S.shared && ip,
          btn('Add', async () => { const r = await api('cameras', 'POST', {mac: f.mac, ip: ip.value}); await go('cam', r.id); }, 'pri'))));
    }
    if (!S.shared) box.append(el('p.muted.win.found', {}, 'Leave the address empty to get one from your router (DHCP). If you type one, use a free address that your router does not give to other devices.'));
  }));
  main.append(box);
  every(3000, async () => {
    await load(); if (view !== 'cams' || !S.cameras) return;
    for (const c of S.cameras) { const p = parts[c.id]; if (!p) continue;
      p.b.replaceChildren(...badges(c).filter(Boolean)); p.i.replaceChildren(...info(c).filter(Boolean)); if (c.status) p.img.src = shot(c).src; }
  });
}

const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const MODES = [['motion', 'Motion only (best for solar)'], ['schedule', 'Motion + schedule'],
  ['daynight', '24/7 in the day, motion at night'], ['always', 'Always live (plugged in)']];
function cam() {
  const c = S.cameras.find(x => x.id === camId);
  if (!c) return go('cams');
  edit = edit || structuredClone(c);
  const e = edit, set = (k, num) => ev => { const t = ev.target; e[k] = t.type === 'checkbox' ? t.checked : num ? Number(t.value) : t.value; };
  const img = shot(c); if (c.status?.ptz || c.status?.zoom) { img.title = 'Click a point to center it'; img.style.cursor = 'crosshair';
    img.onclick = ev => { const r = img.getBoundingClientRect(); api(`cameras/${c.id}/ptz`, 'POST', {center: [(ev.clientX - r.left) / r.width, (ev.clientY - r.top) / r.height]}).catch(er => toast(er.message)); }; }
  const b = el('div.row', {}, badges(c)), i = el('div', {}, info(c));
  const P = (d, sym, name) => {
    const x = el('button', {type: 'button', 'aria-label': name}, sym); let down = false;
    const send = dir => api(`cameras/${c.id}/ptz`, 'POST', {direction: dir}).catch(er => toast(er.message));
    const stop = () => { if (down) { down = false; send('stop'); } };
    x.onpointerdown = ev => { x.setPointerCapture(ev.pointerId); down = true; send(d); };
    x.onpointerup = x.onpointercancel = stop;
    x.onkeydown = ev => { if ((ev.key === 'Enter' || ev.key === ' ') && !ev.repeat) { ev.preventDefault(); down = true; send(d); } };
    x.onkeyup = x.onblur = stop; return x;
  };
  const level = s => `${(s?.zoom || 1).toFixed(1)}×`, full = btn(level(c.status), () => api(`cameras/${c.id}/ptz`, 'POST', {direction: 'full'}), '', 'Full picture');
  full.title = 'Back to the full picture';
  const spots = el('div.row'), show = s => spots.replaceChildren(...(s?.spots || []).map((t, n) => btn(t, () => api(`cameras/${c.id}/position`, 'POST', {n}), '', 'The camera moves')));
  show(c.status);
  const views = el('div'), ai = el('p.muted', {}, aiText(c)), send = body => api(`cameras/${c.id}/preset`, 'POST', body);
  const list = s => { views.dataset.n = JSON.stringify(s?.presets || []); views.replaceChildren(...(s?.presets || []).map((t, n) => el('div.row', {}, btn(t, () => send({go: n}), '', 'The camera moves'),
    btn('✕', async () => { if (confirm(`Delete the preset “${t}”?`)) { await send({delete: n}); await load(); list(S.cameras.find(x => x.id === c.id)?.status); } })))); };
  list(c.status);
  main.append(btn('← Cameras', () => go('cams')), el('div.grid', {style: 'margin-top:12px;grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr));align-items:start'},
    el('div.card.cam', {}, img, el('h2', {}, c.name), b, i,
      c.status && (c.status.ptz || c.status.zoom) && el('div.ptz', {}, el('i'), P('up', '▲', 'Tilt up'), el('i'), P('left', '◀', 'Pan left'), el('i'), P('right', '▶', 'Pan right'),
        el('i'), P('down', '▼', 'Tilt down'), el('i')),
      c.status && c.status.zoom ? el('div.ptz', {}, P('out', '−', 'Zoom out'), full, P('in', '+', 'Zoom in')) : '',
      spots, views,
      c.status && (c.status.ptz || c.status.zoom) ? btn('Save this view as a preset', async () => { const name = prompt('Name of the preset'); if (name === null) return;
        await send({name}); await load(); list(S.cameras.find(x => x.id === c.id)?.status); }) : '',
      ai,
      c.status && el('div.row', {}, btn('Go live', () => api(`cameras/${c.id}/wake`, 'POST'), 'pri', 'Waking the camera'),
        btn('Sleep', () => api(`cameras/${c.id}/sleep`, 'POST'), '', 'Back to the set mode'),
        c.light && btn('Light on (1 min)', () => api(`cameras/${c.id}/light`, 'POST', {seconds: 60}), '', 'Light on'),
        c.light && btn('Light off', () => api(`cameras/${c.id}/light`, 'POST', {seconds: 0}), '', 'Light off'),
        btn('Test motion', () => api(`cameras/${c.id}/test-motion`, 'POST'), '', 'Motion sent to Protect'))),
    form(), c.kind === 'virtual' && real()));
  let busy = false;
  every(700, () => { if (busy || !c.status) return; busy = true; const n = new Image();
    n.onload = () => { img.src = n.src; busy = false; }; n.onerror = () => busy = false; n.src = shot(c).src; });
  every(2500, async () => { await load(); const n = S && S.cameras && S.cameras.find(x => x.id === camId); if (!n || view !== 'cam') return;
    b.replaceChildren(...badges(n).filter(Boolean)); i.replaceChildren(...info(n).filter(Boolean));
    full.textContent = level(n.status); ai.textContent = aiText(n);
    if (JSON.stringify(n.status?.presets || []) !== views.dataset.n) list(n.status);
    if ((n.status?.spots || []).length !== spots.children.length) show(n.status); });

  function real() {
    const r = el('div.card', {}, el('h2', {}, 'Replace with a real camera'),
      el('p.muted', {}, 'The address and the settings stay the same. Thus, Protect keeps this camera.'));
    r.append(accounts() ? btn('Find cameras', async () => {
      const list = (await api('discover')).filter(f => !f.added);
      r.querySelectorAll('.win').forEach(x => x.remove());
      if (!list.length) toast('No more cameras in your accounts');
      for (const f of list) r.append(el('div.win', {}, el('div', {}, f.name, ' ', el('span.muted', {}, f.model_name)), f.note && el('p.warn', {}, f.note),
        btn('Use this camera', async () => { await api(`cameras/${c.id}/connect`, 'POST', {mac: f.mac}); await go('cam', c.id); }, 'pri', 'Connected')));
    }) : btn('Connect an account', () => go('set')));
    return r;
  }
  /* Zones are saved for the picture before the flips, so they stay on the same place if the user flips the picture. */
  function privacy() {
    const turn = ([x, y, w, h]) => [e.image.mirror ? 1000 - x - w : x, e.image.flip ? 1000 - y - h : y, w, h], pc = v => v / 10 + '%';
    const pad = el('div.pad', {}, el('img.shot', {src: `/api/cameras/${c.id}/frame.jpg?full&${Date.now()}`, alt: 'Camera picture', draggable: false})), list = el('div.row');
    const box = z => { const [x, y, w, h] = turn(z), d = el('div.zone'); Object.assign(d.style, {left: pc(x), top: pc(y), width: pc(w), height: pc(h)}); return d; };
    const draw = () => { pad.querySelectorAll('.zone').forEach(x => x.remove()); pad.append(...e.privacy.map(box));
      list.replaceChildren(...e.privacy.map((z, i) => el('button.del', {type: 'button', onclick: () => { e.privacy.splice(i, 1); draw(); }}, `Remove zone ${i + 1}`))); };
    const at = ev => { const r = pad.getBoundingClientRect(); return [(ev.clientX - r.left) / r.width, (ev.clientY - r.top) / r.height].map(v => Math.round(1000 * Math.min(1, Math.max(0, v)))); };
    let from, ghost;
    const area = ev => { const [a, b] = at(ev); return turn([Math.min(a, from[0]), Math.min(b, from[1]), Math.abs(a - from[0]), Math.abs(b - from[1])]); };
    pad.onpointerdown = ev => { if (e.privacy.length >= 12) return toast('12 zones at most'); from = at(ev); pad.setPointerCapture(ev.pointerId); };
    pad.onpointermove = ev => { if (from) { ghost?.remove(); pad.append(ghost = box(area(ev))); } };
    pad.onpointerup = ev => { if (!from) return; const z = area(ev); from = null; ghost?.remove(); if (z[2] > 15 && z[3] > 15) e.privacy.push(z); draw(); };
    pad.onpointercancel = () => { from = null; draw(); };
    draw();
    return el('div', {}, el('h3', {}, 'Privacy zones'), el('p.muted', {}, 'Draw a box on the picture. That part is black in live view, in recordings and for the AI. Then push Save.' + (c.status?.ptz ? ' The box does not move with the camera.' : '')), pad, list);
  }
  function form() {
    e.osd = {...e.osd}; e.mic = {...e.mic};
    const f = el('div.card'), again = () => f.replaceWith(form()), stay = k => ev => { set(k)(ev); again(); },
      look = k => ev => { const t = ev.target; e.image[k] = t.type === 'checkbox' ? t.checked : Number(t.value); };
    f.append(el('h2', {}, 'Camera settings'), check('Camera on', e.enabled, set('enabled')),
      field('Name', {value: e.name, maxLength: 40, oninput: set('name')}));
    if (!S.shared) f.append(field('IP address in Protect', {value: e.ip, inputMode: 'decimal', placeholder: 'Automatic (DHCP)', oninput: set('ip')},
      'Leave it empty to get an address from your router.' + (c.address ? ` Now: ${c.address.split(':')[0]}.` : '')));
    f.append(pick('Connection to Protect', e.protocol, [['onvif', 'Third-party camera: motion only'], ['unifi', 'UniFi camera: motion and AI']], stay('protocol')));
    if (e.protocol === 'unifi') f.append(el('p.muted', {}, 'Finds people, vehicles and animals. If you change the connection, remove the camera from Protect and adopt it again.'),
      pick('UniFi model', e.unifi_model, [['auto', 'Auto' + (c.unifi_auto ? `: ${c.unifi_auto}` : '')], ...S.unifi_models], set('unifi_model')),
      el('p.muted', {}, 'Auto selects the UniFi camera with AI that is most like this camera. The model changes the name and the picture in Protect, not the functions of the camera. If you change it, remove the camera from Protect, push “Adopt again” here, then adopt it.'),
      e.unifi_model === 'auto' && c.unifi_now && c.unifi_now !== c.unifi_auto ? el('p.warn', {}, `Protect knows this camera as ${c.unifi_now}. To use ${c.unifi_auto}, remove the camera from Protect, push “Adopt again”, then adopt it.`) : '',
      !S.settings.nvr && el('p.err', {}, 'First set the address of the Protect console in Settings.') || '',
      el('p', {}, 'Find:'), ...Object.entries(FOUND).map(([k, t]) => check(t, e.ai_types.includes(k), ev => {
        e.ai_types = Object.keys(FOUND).filter(x => x === k ? ev.target.checked : e.ai_types.includes(x)); })),
      el('p.muted', {}, 'Select none to turn AI off and save the most CPU. One or three types use the same CPU.'),
      pick('Who finds them', e.ai_source, [['always', 'This server, all the time'], ['motion', 'This server, only during motion (less CPU)'],
        ...(c.kind === 'wyze' ? [['wyze', 'Wyze AI (no CPU here)']] : [])], stay('ai_source')),
      e.ai_source === 'wyze' ? el('p.muted', {}, 'Turn on AI detection for this camera in the Wyze app. Some cameras need a Wyze plan. The result comes some seconds late through the Wyze cloud, with no box and no exact zone.') : '',
      pick('Checks per second', e.ai_rate, [[1, '1 (least CPU)'], [2, '2'], [3, '3 (normal)'], [5, '5 (most CPU)']], set('ai_rate', 1)),
      pick('AI model', e.ai_model, [['tiny', 'Normal: finds more'], ['nano', 'Small: less CPU, misses more']], set('ai_model')),
      check('Also find small, far persons (2 times the CPU)', e.ai_far, ev => e.ai_far = ev.target.checked),
      field('Lowest AI score (%)', {type: 'number', min: 20, max: 95, value: e.ai_confidence, oninput: set('ai_confidence', 1)}, 'A higher score gives fewer false alerts.'),
      c.light ? check('Show the light in Protect as a floodlight', e.lamp, ev => e.lamp = ev.target.checked) : '',
      c.light ? el('p.muted', {}, 'You can link it to this camera in Protect. On a battery, the light turns off after 15 minutes at most.') : '',
      c.light && !S.shared ? check('Give the light its own IP address', e.lamp_own, ev => { e.lamp_own = ev.target.checked; again(); }) : '',
      c.light && !S.shared && e.lamp_own ? field('IP address of the light', {value: e.lamp_ip, inputMode: 'decimal', placeholder: 'Automatic (DHCP)', oninput: set('lamp_ip')}, 'Leave it empty to get an address from your router.') : '',
      c.lamp_state ? btn('Adopt light again', () => api(`cameras/${c.id}/readopt-light`, 'POST'), '', 'The light waits for Protect') : '',
      c.unifi ? btn('Adopt again', () => api(`cameras/${c.id}/readopt`, 'POST'), '', 'The camera waits for Protect') : '');
    f.append(el('h3', {}, 'When to send live video'), pick('Mode', e.mode, MODES, stay('mode')));
    if (e.mode === 'daynight') {
      f.append(pick('Day', e.day_source, [['fixed', 'Set times'], ['sun', 'Sunrise to sunset']], stay('day_source')));
      if (e.day_source === 'fixed') f.append(el('div.two', {}, field('Day starts', {type: 'time', value: e.day_start, onchange: set('day_start')}),
        field('Day ends', {type: 'time', value: e.day_end, onchange: set('day_end')})));
    }
    if (e.mode === 'schedule') {
      e.windows.forEach((w, n) => f.append(el('div.win', {},
        el('div.days', {}, DAYS.map((d, k) => el('button', {type: 'button', 'aria-pressed': w.days.includes(k), onclick: () => {
          w.days = w.days.includes(k) ? w.days.filter(x => x !== k) : [...w.days, k]; again(); }}, d))),
        el('div.row', {}, el('input', {type: 'time', value: w.start, 'aria-label': 'Start', onchange: v => w.start = v.target.value}), 'to',
          el('input', {type: 'time', value: w.end, 'aria-label': 'End', onchange: v => w.end = v.target.value}),
          btn('Remove', () => { e.windows.splice(n, 1); again(); }, 'del')))));
      f.append(btn('Add a time', () => { e.windows.push({days: [0, 1, 2, 3, 4, 5, 6], start: '08:00', end: '09:00'}); again(); }));
    }
    if (c.model === 'ME_WCO3' && (e.mode === 'always' || e.mode === 'daynight')) f.append(el('p.warn', {}, 'Nonstop video uses more power than the small solar panel makes. Plug the camera in.'));
    if (c.kind === 'blink') f.append(el('p.warn', {}, 'Blink ends each live view after some minutes. The app then opens a new one. Much live video empties the batteries quickly.'));
    if (e.protocol === 'unifi' && e.mode !== 'always') f.append(el('p.warn', {}, 'With “UniFi camera: motion and AI”, the camera wakes for the live view time below when Protect tells it about a viewer. Not each Protect version does this. If the live view stays black, push “Go live” in this app.'));
    f.append(check('Wake when I open live view in Protect', e.wake_on_view, set('wake_on_view')),
      field('Live view time (s)', {type: 'number', min: 30, max: 3600, value: e.view_time, oninput: set('view_time', 1)}),
      el('h3', {}, 'Motion'), el('div.two', {}, field('Stay live after motion (s)', {type: 'number', min: 10, max: 600, value: e.hold, oninput: set('hold', 1)}),
        field('Longest clip (s)', {type: 'number', min: 30, max: 3600, value: e.max_clip, oninput: set('max_clip', 1)})),
      field('Sensitivity while live (0 = off)', {type: 'range', min: 0, max: 100, value: e.sensitivity, oninput: set('sensitivity', 1)}),
      c.kind !== 'virtual' ? '' : field('Automatic motion: each … minutes (0 = off)', {type: 'number', min: 0, max: 1440, value: e.auto_motion, oninput: set('auto_motion', 1)}),
      el('h3', {}, 'Picture'), el('div.two', {}, check('Mirror (left and right)', e.image.mirror, look('mirror')), check('Flip (upside down)', e.image.flip, look('flip'))),
      el('div.two', {}, Object.entries(LOOK).map(([k, t]) => field(t, {type: 'range', min: 0, max: 100, value: e.image[k], oninput: look(k)}))),
      el('p.muted', {}, 'The middle is no change.' + (e.protocol === 'unifi' ? ' You can also use the image settings in Protect. The last change is used.' : '')),
      el('div.row', {}, btn('Reset picture', () => { e.image = {mirror: false, flip: false, ...Object.fromEntries(Object.keys(LOOK).map(k => [k, 50]))}; again(); })),
      el('h3', {}, 'Digital zoom'), pick('Digital zoom', e.zoom, [['auto', 'Auto: on if the camera has pan/tilt'], ['on', 'On'], ['off', 'Off']], set('zoom')),
      field('Back to the full picture after (s, 0 = never)', {type: 'number', min: 0, max: 3600, value: e.zoom_back, oninput: set('zoom_back', 1)}),
      el('p.muted', {}, 'Zoom changes the live view and the recordings. Protect does not record the parts that you do not see. Motion and AI still use the full picture.' +
        (e.protocol === 'unifi' ? ' Protect shows the zoom control only for a PTZ model. If you turn zoom on for a camera with no pan/tilt, save, remove the camera from Protect, push “Adopt again”, then adopt it.' : ' In this connection mode, zoom works only with the buttons in this app.')),
      c.light ? el('h3', {}, 'Color night vision') : '',
      c.light ? check('Turn on the light with motion in the dark', e.color.on, ev => e.color.on = ev.target.checked) : '',
      c.light ? field('Light after motion (s)', {type: 'number', min: 5, max: 900, value: e.color.seconds, oninput: ev => e.color.seconds = Number(ev.target.value)},
        'This uses more battery. Protect can also change it. If the picture stays black and white, change Night Vision in the Wyze app.') : '',
      e.protocol !== 'unifi' ? '' : el('h3', {}, 'Follow a person'),
      e.protocol !== 'unifi' ? '' : check('Follow a person', e.track.on, ev => e.track.on = ev.target.checked),
      e.protocol !== 'unifi' ? '' : check('Also zoom in', e.track.zoom, ev => e.track.zoom = ev.target.checked),
      e.protocol !== 'unifi' ? '' : el('p.muted', {}, 'While this is on, this server looks for people all the time (more CPU). A camera with no pan/tilt also needs the digital zoom. You can also use the tracking button in Protect. The last change is used. If you move the camera, tracking stops for 10 s.' + (c.status?.ptz ? ' With a motor, first save a home position in the Wyze app.' : '')),
      c.status?.ptz ? field('Motor: seconds to turn by one picture width', {type: 'number', min: 1, max: 30, value: e.pan_time, oninput: set('pan_time', 1)}, 'If a click moves the camera too far, use a lower number.') : '',
      el('h3', {}, 'Text on the video'), el('div.two', {}, [['name', 'Name'], ['date', 'Date and time'], ['logo', 'Logo'], ['stats', 'Stats']].map(([k, t]) => check(t, e.osd[k], ev => e.osd[k] = ev.target.checked))),
      pick('Position', e.osd.place, PLACES, ev => e.osd.place = ev.target.value),
      field('Size', {type: 'range', min: 0, max: 100, value: e.osd.size, oninput: ev => e.osd.size = Number(ev.target.value)}),
      e.protocol === 'unifi' ? el('p.muted', {}, 'You can also use the overlay settings in Protect. The last change is used.') : '',
      privacy(),
      el('h3', {}, 'Quality'), c.kind !== 'wyze' ? '' : pick('Video path', e.path, ['auto', 'local', 'webrtc', 'lake'].map(x => [x, PATH[x]]), set('path')),
      c.kind !== 'wyze' ? '' : pick('Camera quality', e.source, [['360p', '360p (least power)'], ['SD', 'SD'], ['HD', 'HD'], ['2k', '2K']], set('source')),
      el('div.two', {}, pick('Protect resolution', e.height, [[360, '360p'], [720, '720p'], [1080, '1080p'], [1296, '2K']], set('height', 1)),
        pick('Frames per second', e.fps, [5, 10, 15, 20, 25, 30].map(x => [x, x]), set('fps', 1)),
        field('Bitrate (kbit/s)', {type: 'number', min: 200, max: 12000, step: 100, value: e.bitrate, oninput: set('bitrate', 1)})),
      pick('Video compression', e.encoder, [['fast', 'Low CPU (normal)'], ['good', 'Better at low bitrates, more CPU']], set('encoder')),
      el('p.muted', {}, 'To use less CPU: lower the Protect resolution and the frame rate. Both change the load the most.'),
      S.faces ? check('Tell me who is there (faces)', e.faces, set('faces')) : '',
      check('Sound', e.sound, set('sound')), el('p.muted', {}, 'Also records sound. In some places, the law requires that people agree to this.'),
      c.talk && e.protocol === 'unifi' ? check('Two-way talk (test)', e.talk, set('talk')) : '',
      c.talk && e.protocol === 'unifi' ? el('p.muted', {}, 'Adds the talk button in Protect. It is not known if this camera plays the sound. Turn it off if you have problems.') : '',
      field('Microphone volume', {type: 'range', min: 0, max: 100, value: e.mic.on ? e.mic.level : 0, oninput: ev => e.mic = {on: Number(ev.target.value) > 0, level: Number(ev.target.value) || e.mic.level}}),
      c.kind !== 'blink' ? '' : check('Hide the Blink logo (blurs that corner)', e.hide_logo, set('hide_logo')),
      el('p.muted', {}, 'If you change the Protect resolution or frame rate, remove the camera from Protect and adopt it again.'),
      el('div.row.between', {}, btn('Save', async () => { await api('cameras/' + c.id, 'PUT', e); await go('cam', c.id); }, 'pri', 'Saved'),
        btn('Delete camera', async () => { if (confirm(`Delete ${c.name} from this app?`)) { await api('cameras/' + c.id, 'DELETE'); await go('cams'); } }, 'del')));
    return f;
  }
}

/* Make the picture smaller here, so the upload is fast. This also turns phone pictures the correct way up. */
async function shrink(file) {
  const b = await createImageBitmap(file).catch(() => { throw Error('This file is not a picture'); }), k = Math.min(1, 1600 / Math.max(b.width, b.height));
  const c = document.createElement('canvas'); c.width = b.width * k; c.height = b.height * k;
  c.getContext('2d').drawImage(b, 0, 0, c.width, c.height);
  return new Promise(ok => c.toBlob(ok, 'image/jpeg', .9));
}
async function faces() {
  let d; try { d = await api('faces'); } catch (e) { return main.append(el('p.err', {}, e.message)); }
  if (view !== 'faces') return;
  const again = () => go('faces'), pic = (i, name) => el('img.face', {src: '/api/faces/img/' + i, alt: name, loading: 'lazy'});
  const when = t => new Date(t * 1000).toLocaleString([], {weekday: 'short', hour: '2-digit', minute: '2-digit'});
  main.append(el('div.card', {}, el('h2', {}, 'Face identification'), check('On', d.on, ev => act(null, async () => { await api('faces', 'PUT', {on: ev.target.checked}); await again(); })),
    el('p.muted', {}, 'Shows here who came near a camera. All work is done on this server. Protect does not get the names. The app saves only the people that you name. Other faces go away when you turn this off or when the app starts again.'),
    el('p.muted', {}, 'In some places, the law requires that people agree to face identification.'), d.error && el('p.err', {}, d.error)));
  if (!d.on && !d.people.length) return;
  const g = el('div.grid', {style: 'margin-top:16px'}), name = el('input', {placeholder: 'Name', maxLength: 40, 'aria-label': 'Name of the person'});
  const file = el('input', {type: 'file', accept: 'image/*', 'aria-label': 'Picture of the person'}), names = el('datalist', {id: 'names'}, d.people.map(p => el('option', {value: p.name})));
  g.append(el('div.card.people', {}, el('h2', {}, 'People'), names,
    d.people.map(p => el('div.win.who', {}, pic(p.id, p.name), el('div', {}, p.name, el('p.muted', {}, p.photos === 1 ? '1 picture' : p.photos + ' pictures')),
      btn('Delete', async () => { if (confirm(`Delete ${p.name}?`)) { await api('faces/people/' + p.id, 'DELETE'); await again(); } }, 'del'))),
    el('div.win', {}, el('p', {}, 'Add a person, or one more picture of a person'), name, file, el('div.row', {}, btn('Add', async () => {
      if (!file.files[0]) throw Error('Select a picture');
      const r = await fetch('/api/faces/photo?name=' + encodeURIComponent(name.value), {method: 'POST', headers: {'X-Requested-With': 'bridge'}, body: await shrink(file.files[0])});
      if (!r.ok) throw Error((await r.json()).error); await again(); }, 'pri'))),
    d.people.length ? el('div.row', {}, btn('Delete all face data', async () => { if (confirm('Delete all people and faces?')) { await api('faces', 'DELETE'); await again(); } }, 'del')) : ''));
  if (d.on) g.append(el('div.card.people', {}, el('h2', {}, 'Who came by'), d.seen.length ? '' : el('p.muted', {}, 'No faces yet.'),
    d.seen.map(s => { const n = el('input', {placeholder: 'Who is this?', maxLength: 40, 'aria-label': 'Name for this face'}); n.setAttribute('list', 'names');
      return el('div.win.who', {}, pic(s.id, s.name || 'Unknown'), el('div', {}, s.name || 'Unknown', el('p.muted', {}, `${s.camera} · ${when(s.time)}`),
        s.name ? '' : el('div.row', {}, n, btn('Save', async () => { await api('faces/seen/' + s.id, 'POST', {name: n.value}); await again(); })))); }),
    el('div.row', {}, btn('Refresh', again))));
  main.append(g);
}
function settings() {
  const a = S.account, s = S.settings, g = el('div.grid');
  const send = (path, make, ok) => async ev => { ev.preventDefault(); const F = ev.target;
    if (await act(F.querySelector('.pri'), () => api(path, 'PUT', make(F)), ok)) go('set'); };
  g.append(el('form.card', {onsubmit: send('account', F => Object.fromEntries(new FormData(F)), 'Wyze account connected')}, el('h2', {}, 'Wyze account'),
    a.error && el('p.err', {}, a.error),
    field('Email', {name: 'email', type: 'email', value: a.email, required: true, autocomplete: 'off'}),
    field('Password', {name: 'password', type: 'password', autocomplete: 'new-password', placeholder: a.ready ? 'Saved' : ''}),
    field('API key ID', {name: 'api_id', value: a.api_id, required: true, autocomplete: 'off'}),
    field('API key', {name: 'api_key', type: 'password', autocomplete: 'new-password', placeholder: a.ready ? 'Saved' : ''}),
    field('Authenticator secret (only for 2-step login)', {name: 'totp', type: 'password', autocomplete: 'new-password', placeholder: a.totp ? 'Saved' : ''}),
    el('p.muted', {}, 'Get the API key at ', el('a', {href: 'https://developer-api-console.wyze.com/#/apikey/view', target: '_blank', rel: 'noopener', style: 'color:inherit'}, 'the Wyze developer console'), '.'),
    el('button.pri', {}, 'Test and save')));
  const b = S.blink;
  g.append(el('form.card', {onsubmit: async ev => { ev.preventDefault(); const F = ev.target, d = Object.fromEntries(new FormData(F)); let r;
    if (await act(F.querySelector('.pri'), async () => { r = await api(b.code ? 'blink/code' : 'blink', 'PUT', d); })) { toast(r.code ? 'Blink sent you a code' : 'Blink account connected'); go('set'); } }},
    el('h2', {}, 'Blink account'), b.error && el('p.err', {}, b.error), b.ready && el('p.muted', {}, 'Connected: ' + b.email),
    b.code ? field('Code from Blink (text message or email)', {name: 'code', inputMode: 'numeric', required: true, autocomplete: 'one-time-code'})
      : [field('Email', {name: 'email', type: 'email', value: b.email, required: true, autocomplete: 'off'}),
        field('Password', {name: 'password', type: 'password', required: true, autocomplete: 'new-password'}, 'The app keeps a login token, not the password.')],
    el('div.row', {}, el('button.pri', {}, b.code ? 'Send code' : b.ready ? 'Log in again' : 'Log in'),
      b.code && btn('Start again', async () => { await api('blink/cancel', 'PUT', {}); await go('set'); }))));
  const lat = el('input', {name: 'latitude', value: s.latitude ?? '', inputMode: 'decimal'}), lon = el('input', {name: 'longitude', value: s.longitude ?? '', inputMode: 'decimal'});
  const tz = el('input', {name: 'timezone', value: s.timezone, required: true});
  g.append(el('div.card', {}, el('h2', {}, 'Add to UniFi Protect'),
    el('p.muted', {}, 'Turn on third-party camera discovery in the Protect settings. Then adopt the camera with this login.'),
    el('p', {}, 'User: ', el('code', {}, S.onvif.user)), el('p', {}, 'Password: ', el('code', {}, S.onvif.password)),
    S.cameras.map(c => el('p.muted', {}, c.name + ': ', el('code', {}, c.address || 'not ready'))),
    btn('Log out', async () => { await api('logout', 'POST'); await go('cams'); })),
  el('form.card', {onsubmit: send('settings', F => Object.fromEntries(new FormData(F)), 'Saved')}, el('h2', {}, 'Protect console, time and place'),
    field('IP address of the Protect console (for AI)', {name: 'nvr', value: s.nvr, inputMode: 'decimal', placeholder: '192.168.1.1'}),
    el('label', {}, el('span', {}, 'Time zone'), tz),
    el('div.two', {}, el('label', {}, el('span', {}, 'Latitude'), lat), el('label', {}, el('span', {}, 'Longitude'), lon)),
    el('p.muted', {}, 'The place is necessary only for sunrise and sunset.'),
    el('div.row', {}, el('button.pri', {}, 'Save'), btn('Use this device’s time zone', async () => { tz.value = Intl.DateTimeFormat().resolvedOptions().timeZone; }))));
  g.append(el('div.card', {}, el('h2', {}, 'Graphics chip'),
    check('Use the Intel graphics chip for the video', s.gpu, async ev => { await api('settings', 'PUT', {...s, gpu: ev.target.checked}); toast('Saved'); await load(); }),
    el('p' + (S.gpu.works || !s.gpu ? '.muted' : '.warn'), {}, S.gpu.text),
    el('p.muted', {}, 'It needs the lines “devices: /dev/dri” in the compose file. Blink video and the local Wyze path always use the CPU to decode.')));
  const u = S.update, up = el('div.card', {}, el('h2', {}, 'Updates'),
    el('p', {}, 'Version: ', el('code', {}, u.version || 'test version'), u.checked ? (u.new ? el('span.warn', {}, ` · New version ${u.latest}` + (u.date ? ` (${new Date(u.date).toLocaleDateString()})` : '')) : u.version ? ' · Up to date' : '') : ''),
    u.checked ? el('p.muted', {}, 'Last check: ' + new Date(u.checked * 1000).toLocaleString()) : '',
    u.busy ? el('p.warn', {}, 'The update runs. The app starts again in some minutes, and cameras stop for a short time.') : '',
    u.error ? el('p.err', {}, u.error) : '',
    el('div.row', {}, btn('Check for updates', async () => { const r = await api('update/check', 'POST'); await go('set'); toast(r.new ? 'There is a new version' : 'The app is up to date'); }),
      u.new && u.can && !u.busy && btn('Update now', async () => { await api('update/install', 'POST'); await go('set'); }, 'pri')),
    u.can ? check('Update automatically at night (3:00 to 4:00)', u.auto, async ev => { await api('settings', 'PUT', {...s, auto_update: ev.target.checked}); toast('Saved'); await load(); })
      : el('p.muted', {}, 'To update from this page, or automatically, add the “updater” lines to the compose file. The README shows them.'));
  g.append(up);
  if (u.busy) every(5000, async () => { const old = u.version; await load(); if (view === 'set' && S.update && S.update.version !== old) location.reload(); });
  if (!S.shared) g.append(el('div.card', {}, el('h2', {}, 'UniFi topology'),
    check('Show the cameras below the server (LLDP)', s.topology, async ev => { await api('settings', 'PUT', {...s, topology: ev.target.checked}); toast('Saved'); await load(); }),
    el('p.muted', {}, 'Also install LLDP (lldpd) on the server, one time. The README gives the commands. The view can take some minutes to change.'),
    el('p.muted', {}, 'Icons: UniFi selects them. To change one, open the device in UniFi Network and select its icon.')));
  main.append(g);
}

if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(() => {});
go('cams');
