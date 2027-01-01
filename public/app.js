'use strict';
const $ = s => document.querySelector(s), main = $('#main');
let S = null, view = 'cams', camId = null, edit = null, dirty = null, tab = {}, timers = [];

/* el('div.card', {onclick}, ...children): text is always set as text, so names cannot inject HTML */
function el(tag, props = {}, ...kids) {
  const [t, ...cls] = tag.split('.'), e = document.createElement(t);
  if (cls.length) e.className = cls.join(' ');
  for (const [k, v] of Object.entries(props)) k.startsWith('on') || k in e ? e[k] = v : e.setAttribute(k, v);
  e.append(...kids.flat(Infinity).filter(k => k != null && k !== false));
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
function toast(m, bad) { const t = $('#toast'); t.textContent = m; t.className = bad ? 'on bad' : 'on'; clearTimeout(toast.t); toast.t = setTimeout(() => t.className = '', 4000); }
async function act(btn, fn, ok) {
  if (btn) btn.disabled = true;
  try { await fn(); if (ok) toast(ok); return true; } catch (e) { toast(e.message, true); return false; } finally { if (btn) btn.disabled = false; }
}
/* The icons are constant text in this file, never data. */
const ICON = {
  camera: '<path d="M3 8a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><path d="m16 11 5-3v8l-5-3"/>', people: '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0"/><path d="M16 4.8a3.5 3.5 0 0 1 0 6.4M18.5 14.6A6.5 6.5 0 0 1 21.500 20"/>',
  settings: '<path d="M4 7h9M19 7h1M4 17h1M11 17h9"/><circle cx="16" cy="7" r="3"/><circle cx="8" cy="17" r="3"/>', plus: '<path d="M12 5v14M5 12h14"/>', minus: '<path d="M5 12h14"/>', play: '<path d="M7 4.500v15l12-7.500z"/>',
  moon: '<path d="M20 14.500A8.500 8.500 0 0 1 9.500 4a8.500 8.500 0 1 0 10.500 10.500z"/>', bulb: '<path d="M9 18h6M10 21h4"/><path d="M8.500 15a6 6 0 1 1 7 0c-.600.500-1 1.200-1 2v1h-5v-1c0-.800-.400-1.500-1-2z"/>', motion: '<path d="M3 12h4l3-8 4 16 3-8h4"/>',
  up: '<path d="m6 15 6-6 6 6"/>', down: '<path d="m6 9 6 6 6-6"/>', left: '<path d="m15 6-6 6 6 6"/>', right: '<path d="m9 6 6 6-6 6"/>', close: '<path d="M6 6l12 12M18 6 6 18"/>', check: '<path d="m5 12.500 4.500 4.500L19 7.500"/>',
  alert: '<path d="M12 4 2.500 20h19z"/><path d="M12 10v4M12 17v.010"/>', info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8v.010"/>', trash: '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/>', refresh: '<path d="M20 11a8 8 0 0 0-14.500-3.500L4 9M4 4v5h5M4 13a8 8 0 0 0 14.500 3.500L20 15M20 20v-5h-5"/>',
  out: '<path d="M10 4H5v16h5M14 8l4 4-4 4M18 12H9"/>', home: '<path d="M4 11l8-7 8 7v9h-5v-6H9v6H4z"/>', bookmark: '<path d="M6 4h12v16l-6-4-6 4z"/>'};
const icon = n => { const e = el('span.ic', {'aria-hidden': 'true'}); e.innerHTML = `<svg viewBox="0 0 24 24">${ICON[n]}</svg>`; return e; };
/* btn('Text' or ['icon', 'Text'], ...) */
const face = t => Array.isArray(t) ? [icon(t[0]), t[1]] : [t];
const btn = (text, fn, cls = '', ok) => el('button' + (cls && '.' + cls), {type: 'button', onclick: e => act(e.currentTarget, fn, ok)}, face(text));
const hint = t => t && el('span.hint', {}, t);
const field = (label, props, more) => el('label.f', {}, el('span', {}, label), el('input', props), hint(more));
const number = (label, value, oninput, {unit, more, ...props}) => el('label.f', {}, el('span', {}, label), el('span.unit', {}, el('input', {type: 'number', value, oninput, ...props}), unit && el('i', {}, unit)), hint(more));
const range = (label, value, fn, show = v => v, min = 0, max = 100) => { const o = el('output', {}, show(value));
  return el('label.f', {}, el('span', {}, label, o), el('input', {type: 'range', min, max, value, oninput: ev => { o.textContent = show(Number(ev.target.value)); fn(ev); }})); };
const pick = (label, value, opts, onchange, more) => el('label.f', {}, el('span', {}, label),
  el('select', {onchange}, opts.map(([v, t]) => el('option', {value: v, selected: String(v) === String(value)}, t))), hint(more));
const check = (label, checked, onchange, more) => el('label.sw', {}, el('span', {}, label, hint(more)), el('input', {type: 'checkbox', role: 'switch', checked, onchange}));
const note = (text, kind = '') => text && el('div.note' + (kind && '.' + kind), {}, icon({warn: 'alert', err: 'alert', ok: 'check'}[kind] || 'info'), el('div', {}, text));
const sec = (title, more, ...rows) => el('section.sec', {}, title && el('header', {}, el('div', {}, el('h2', {}, title), hint(more))), rows);
const head = (title, sub, ...actions) => el('div.head', {}, el('div', {}, el('h1', {}, title), sub), el('div.row', {}, actions));
function tabs(key, list, draw) {
  const box = el('div'), on = () => list.find(([k]) => k === tab[key]) || list[0], bar = el('div.tabs', {role: 'tablist'});
  const show = () => { [...bar.children].forEach((b, n) => { const me = list[n] === on(); b.setAttribute('aria-selected', me); b.tabIndex = me ? 0 : -1; if (me) bar.scrollLeft = b.offsetLeft - bar.offsetLeft - 60; }); box.replaceChildren(draw(on()[0])); };
  bar.append(...list.map(([k, t]) => el('button', {type: 'button', role: 'tab', onclick: () => { tab[key] = k; show(); }}, t)));
  requestAnimationFrame(() => { const b = bar.querySelector('[aria-selected=true]'); if (b) bar.scrollLeft = b.offsetLeft - bar.offsetLeft - 60; });
  bar.onkeydown = ev => { const d = {ArrowRight: 1, ArrowLeft: -1}[ev.key]; if (!d) return; const n = (list.indexOf(on()) + d + list.length) % list.length; bar.children[n].click(); bar.children[n].focus(); };
  box.setAttribute('role', 'tabpanel'); show(); return {all: [bar, box], show};
}
/* A dialog. ask() gives the typed text (or true), or null if the user cancels. */
function pop(...kids) { const d = el('dialog', {onclose: () => d.remove()}, kids); d.onclick = ev => { if (ev.target === d) d.close(); }; document.body.append(d); d.showModal(); return d; }
const ask = (title, text, ok, {input, danger} = {}) => new Promise(done => {
  const i = input && el('input', {maxLength: 40, 'aria-label': input, placeholder: input}); let answer = null;
  const d = pop(el('form.sec', {onsubmit: ev => { ev.preventDefault(); answer = i ? i.value : true; d.close(); }}, el('h2', {}, title), text && el('p.muted', {}, text), i,
    el('div.row.end', {}, btn('Cancel', () => d.close()), el('button.' + (danger ? 'del' : 'pri'), {}, ok))));
  d.onclose = () => { d.remove(); done(answer); };
});
const every = (ms, fn) => timers.push(setInterval(() => document.hidden || fn(), ms));

async function load() {
  try { S = await fetch('/api/state').then(r => r.json()); } catch { toast('The server did not answer', true); }
}
async function go(v, id, keep) {
  if (dirty?.() && !await ask('Leave without saving?', 'Your changes to this camera are not saved.', 'Discard changes', {danger: true})) return;
  view = v; camId = id; edit = dirty = null; await load(); render(); if (!keep) scrollTo(0, 0);
}
function render() {
  timers.forEach(clearInterval); timers = []; dirty = null;
  $('#nav').replaceChildren(); main.replaceChildren(); document.querySelectorAll('dialog').forEach(d => d.close());
  document.body.className = S && !S.setup && !S.login ? '' : 'gate';
  if (!S) return main.append(el('div.empty', {}, icon('alert'), el('h1', {}, 'The server did not answer'), btn(['refresh', 'Try again'], () => go('cams'), 'pri')));
  if (S.setup || S.login) return gate();
  for (const [v, t, i] of [['cams', 'Cameras', 'camera'], ['faces', 'Faces', 'people'], ['set', 'Settings', 'settings']]) {
    const b = btn([i, t], () => go(v)); if (view === v || (v === 'cams' && view === 'cam')) b.setAttribute('aria-current', 'page');
    $('#nav').append(b);
  }
  ({cams, cam, faces, set: settings})[view]();
}
function gate() {
  const first = S.setup;
  main.append(el('form.card.narrow', {onsubmit: async e => {
    e.preventDefault(); const p = e.target.pw.value;
    if (await act(e.target.querySelector('.pri'), () => api(first ? 'setup' : 'login', 'POST', {password: p}))) go(first ? 'set' : 'cams');
  }}, el('div.sec', {}, el('div.brand', {}, el('img', {src: '/icons/icon-192.png', alt: '', width: 32, height: 32}), 'Wyze Protect Bridge'),
    el('h1', {}, first ? 'Make a password' : 'Log in'),
    field('Password', {type: 'password', name: 'pw', required: true, minLength: first ? 8 : 1, autofocus: true, autocomplete: first ? 'new-password' : 'current-password'},
      first && 'Protects this app. Use 8 or more characters.'),
    el('button.pri', {}, first ? 'Save' : 'Log in'))));
}

const WORD = {live: 'Live', sleep: 'Sleep', waking: 'Waking'}, WHY = {motion: 'motion', view: 'live view'};
const FOUND = {person: 'Person', vehicle: 'Vehicle', animal: 'Animal'};
const PLACES = [['topLeft', 'Top left'], ['topMiddle', 'Top middle'], ['topRight', 'Top right'], ['bottomLeft', 'Bottom left'], ['bottomMiddle', 'Bottom middle'], ['bottomRight', 'Bottom right']];
const LOOK = {brightness: 'Brightness', contrast: 'Contrast', saturation: 'Color', hue: 'Hue', sharpness: 'Sharpness', denoise: 'Less noise'};
const UNIFI = {adopt: 'Ready. Open Protect and adopt this camera (UniFi camera, not third-party).', rejected: 'Protect rejected the login. Remove the camera from Protect, then push “Adopt again”.',
  connecting: 'Connecting to Protect…', connected: 'Connected to Protect.', stopped: 'The connection to Protect stopped. The app tries again.'};
const LAMP = {adopt: 'ready. Open Protect and adopt “UP FloodLight”, then link it to this camera.', rejected: 'Protect rejected it. Remove the light from Protect, then push “Adopt light again”.',
  changed: 'Protect has a new certificate. Remove the light from Protect, then push “Adopt light again”.', noip: 'it has no address. Your router gave none (DHCP), or the typed address is not possible. The app tries again.', busy: 'port 8080 on the address of the camera is in use, so Protect cannot adopt the light.', connecting: 'connecting to Protect…', wait: 'waits until the camera is connected to Protect.', connected: 'connected to Protect.'};
const SHORT = {adopt: ['Ready to adopt', 'warn'], rejected: ['Rejected by Protect', 'err'], connecting: ['Connecting to Protect', 'warn'], connected: ['Connected', 'ok'], stopped: ['Not connected', 'err']};
const PATH = {auto: 'Automatic', local: 'Local (LAN)', webrtc: 'Internet (WebRTC)', lake: 'Internet (Agora)', blink: 'Internet (Blink)', virtual: 'Virtual'};
function badges(c) {
  const s = c.status;
  if (!s) return [el('span.tag', {}, 'Off')];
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
/* Problems and next steps, then facts */
function notes(c) {
  const s = c.status, lamp = c.lamp_state;
  return [c.net_error && note('Network: ' + c.net_error, 'err'), s?.error && note(s.error, 'err'), s?.track_error && note(s.track_error, 'err'),
    c.unifi && c.unifi !== 'connected' && note(UNIFI[c.unifi], 'warn'),
    lamp && lamp !== 'connected' && note('Light: ' + LAMP[lamp][0].toLowerCase() + LAMP[lamp].slice(1), lamp === 'connecting' || lamp === 'wait' ? '' : 'warn'),
    s?.late >= 1 && note(`The video from the camera comes ${s.late} s late. Move the camera nearer to the Wi-Fi router, or set Camera quality to SD.`, 'warn'),
    c.queue >= 1 && note(`The UniFi console or the network takes the video too slowly: ${c.queue} s of video waits. Examine the network between this server and the console.`, 'warn'),
    s?.lost > 5 && note(`The server is too busy: ${s.lost}% of the pictures are lost. Turn off AI types, or use 720p or fewer pictures per second.`, 'warn'),
    s?.damaged > 2 && note(`${s.damaged}% of the pictures from Blink have lost data. The app hides them. Move the camera nearer to the Wi-Fi router.`, 'warn'),
    s && !s.stream_ok && note('The Protect stream is starting.')].filter(Boolean);
}
const DELAY = 'If the Wi-Fi is not steady, pictures wait for regular movement: not at all, 0.4 s at most, or 1 s at most.';
/* Equal numbers give the smoothest movement: 20 pictures/s shown at 15 make each third step a double one */
function best(c, e) {
  const r = c.status?.rate, f = [10, 15, 20, 25, 30].find(x => Math.abs(x - r) <= 1);
  return f && f !== e.fps && note(`The camera sends about ${f} pictures per second. For the smoothest movement, set Frames per second to ${f}.`);
}
function facts(c) {
  const s = c.status;
  return [['Model', c.model_name], ['Protect', c.unifi ? (c.unifi === 'connected' ? 'Connected' + (c.unifi_now ? ` as ${c.unifi_now}` : '') : SHORT[c.unifi][0]) : 'Third-party camera (ONVIF)'],
    ['Address', c.address], c.lamp_state && ['Light', LAMP[c.lamp_state][0].toUpperCase() + LAMP[c.lamp_state].split('.')[0].slice(1) + (c.lamp_own && c.lamp_address ? ` (${c.lamp_address})` : '')],
    s && ['Video path', PATH[s.path]], s?.rate > 0 && ['From camera', `${s.rate} pictures/s` + (s.kbit ? `, ${s.kbit} kbit/s` : '') + (s.real >= 0 ? `, ${s.real} s delay` : s.late >= .5 ? `, ${s.late} s late` : '')], s?.state === 'live' && s.waits > 0 && ['Waits here', `${s.waits} s, for regular movement`], s && c.unifi === 'connected' && ['To Protect', [c.queue >= .3 ? `${c.queue} s of video waits` : 'No video waits', s.lost > 2 && `${s.lost}% of the pictures lost`].filter(Boolean).join(', ')], s && ['Live today', s.live_minutes + ' min'], s?.battery != null && ['Battery', s.battery + '%']]
    .filter(x => x && x[1]).flatMap(([k, v]) => [el('dt', {}, k), el('dd', {}, v)]);
}
const accounts = () => S.account.ready || S.blink.ready;
const shot = c => el('img.shot', {alt: 'Picture from ' + c.name, src: c.status ? `/api/cameras/${c.id}/frame.jpg?${Date.now()}` : '/black.svg'});
const counts = () => { const n = S.cameras.length, live = S.cameras.filter(c => c.status?.state === 'live').length; return `${n} camera${n === 1 ? '' : 's'} · ${live} live`; };
function meta(c) {
  const s = c.status, u = SHORT[c.unifi] || ['ONVIF', ''];
  return [el('span.tag' + (u[1] && '.' + u[1]), {}, u[0]), s && el('span', {}, `Live today ${s.live_minutes} min`), s?.battery != null && el('span', {}, `Battery ${s.battery}%`)].filter(Boolean);
}
function cams() {
  const sub = el('p.muted', {}, counts()), g = el('div.grid'), parts = {}, add = () => btn(['plus', 'Add camera'], adding, 'pri');
  main.append(head('Cameras', S.cameras.length > 0 && sub, S.cameras.length > 0 && add()));
  const bad = [S.account.error && note('Wyze: ' + S.account.error, 'err'), S.blink.error && note('Blink: ' + S.blink.error, 'err')].filter(Boolean);
  if (bad.length) main.append(el('div.notes', {style: 'margin-bottom:16px'}, bad));
  if (!S.cameras.length) return main.append(el('div.card.empty', {}, icon('camera'), el('h2', {}, 'No cameras yet'),
    el('p', {}, accounts() ? 'Your account is connected. Add a camera to show it in UniFi Protect.' : 'Connect your Wyze or Blink account first. To try the app without a camera, add a virtual one.'),
    el('div.row', {}, accounts() ? add() : [btn('Connect an account', () => { tab.set = 'accounts'; return go('set'); }, 'pri'), btn('Add virtual camera', adding)])));
  for (const c of S.cameras) {
    const img = shot(c), p = parts[c.id] = {b: el('div.over', {}, badges(c)), n: el('div.notes', {}, notes(c)), m: el('div.meta', {}, meta(c)), img}, open = () => go('cam', c.id);
    g.append(el('article.card.tile', {}, el('button.open', {type: 'button', 'aria-label': 'Open ' + c.name, onclick: open}, el('div.stage', {style: 'width:100%'}, img, p.b)),
      el('div.body', {}, el('div.row', {}, el('h2', {title: c.name}, c.name), c.status && btn(['play', 'Go live'], () => api(`cameras/${c.id}/wake`, 'POST'), '', 'Waking the camera')), p.m, p.n)));
  }
  main.append(g);
  every(3000, async () => {
    await load(); if (view !== 'cams' || !S?.cameras) return;
    sub.textContent = counts();
    for (const c of S.cameras) { const p = parts[c.id]; if (!p) continue;
      p.b.replaceChildren(...badges(c).filter(Boolean)); p.n.replaceChildren(...notes(c)); p.m.replaceChildren(...meta(c)); if (c.status) p.img.src = shot(c).src; }
  });
}
function adding() {
  const list = el('div'), address = name => el('input', {placeholder: 'IP address: automatic', inputMode: 'decimal', 'aria-label': 'IP address for ' + name});
  const vip = address('the virtual camera');
  const d = pop(el('div.sec', {}, el('header', {}, el('div', {}, el('h2', {}, 'Add a camera'), !S.shared && hint('Leave the address empty to get one from your router. If you type one, use a free address.')), Object.assign(btn(['close', ''], () => d.close(), 'quiet'), {ariaLabel: 'Close'})), list),
    sec('Virtual camera', 'For tests. You can replace it with a real camera later.', el('div.win', {}, el('div.row', {}, !S.shared && vip, btn('Add', async () => {
      const r = await api('cameras', 'POST', {virtual: true, ip: vip.value}); await go('cam', r.id); })))));
  if (!accounts()) return list.append(el('div.row', {}, btn('Connect a Wyze or Blink account', () => { tab.set = 'accounts'; return go('set'); }, 'pri')));
  list.append(el('p.muted', {}, 'Looking for cameras in your accounts…'));
  api('discover').then(found => list.replaceChildren(...(found.length ? found.map(f => { const ip = address(f.name);
    return el('div.item', {style: 'align-items:flex-start'}, el('div', {}, el('h3', {}, f.name), hint(`${f.model_name} · ${PATH[f.paths[0]]}`), f.note && el('div', {style: 'margin-top:8px'}, note(f.note, 'warn')),
      !f.added && !S.shared && el('div', {style: 'margin-top:8px'}, ip)),
      f.added ? el('span.tag.ok', {}, 'Added') : btn('Add', async () => { const r = await api('cameras', 'POST', {mac: f.mac, ip: ip.value}); await go('cam', r.id); }, 'pri')); })
    : [el('p.muted', {}, 'No cameras in your accounts.')]))).catch(er => list.replaceChildren(note(er.message, 'err')));
}

const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const MODES = [['motion', 'Motion only (best for solar)'], ['schedule', 'Motion + schedule'],
  ['daynight', '24/7 in the day, motion at night'], ['always', 'Always live (plugged in)']];
function cam() {
  const c = S.cameras.find(x => x.id === camId);
  if (!c) return go('cams');
  edit = edit || structuredClone(c);
  const e = edit, set = (k, num) => ev => { const t = ev.target; e[k] = t.type === 'checkbox' ? t.checked : num ? Number(t.value) : t.value; };
  e.osd = {...e.osd}; e.mic = {...e.mic};
  let first = JSON.stringify(e); const moves = c.status && (c.status.ptz || c.status.zoom);
  dirty = () => JSON.stringify(e) !== first;
  const post = (path, body) => api(`cameras/${c.id}/${path}`, 'POST', body);
  const speed = () => { const r = range('Speed of the motor', e.ptz_speed, () => {}, v => v, 1, 9);      // works at once, without Save
    r.onchange = ev => { const v = e.ptz_speed = Number(ev.target.value); first = JSON.stringify({...JSON.parse(first), ptz_speed: v});
      api('cameras/' + c.id, 'PUT', {ptz_speed: v}).catch(er => toast(er.message, true)); }; return r; };
  const img = shot(c); if (moves) { img.title = 'Click a point to center it'; img.style.cursor = 'crosshair';
    img.onclick = ev => { const r = img.getBoundingClientRect(); post('ptz', {center: [(ev.clientX - r.left) / r.width, (ev.clientY - r.top) / r.height]}).catch(er => toast(er.message, true)); }; }
  const b = el('div.over', {}, badges(c)), n = el('div.notes', {}, notes(c)), dl = el('dl', {}, facts(c));
  const P = (d, sym, name) => {
    const x = el('button', {type: 'button', 'aria-label': name, title: name}, icon(sym)); let down = false;
    const send = dir => post('ptz', {direction: dir}).catch(er => toast(er.message, true));
    const stop = () => { if (down) { down = false; send('stop'); } };
    x.onpointerdown = ev => { x.setPointerCapture(ev.pointerId); down = true; send(d); };
    x.onpointerup = x.onpointercancel = stop;
    x.onkeydown = ev => { if ((ev.key === 'Enter' || ev.key === ' ') && !ev.repeat) { ev.preventDefault(); down = true; send(d); } };
    x.onkeyup = x.onblur = stop; return x;
  };
  const level = s => `${(s?.zoom || 1).toFixed(1)}×`, full = btn(level(c.status), () => post('ptz', {direction: 'full'}), '', 'Full picture');
  full.title = 'Back to the full picture';
  const spots = el('div.row'), show = s => spots.replaceChildren(...(s?.spots || []).map((t, k) => btn(t, () => post('position', {n: k}), '', 'The camera moves')));
  show(c.status);
  const views = el('div.row'), ai = el('p.muted', {}, aiText(c)), send = body => post('preset', body), fresh = () => S?.cameras?.find(x => x.id === c.id)?.status;
  const list = s => { views.dataset.n = JSON.stringify(s?.presets || []); views.replaceChildren(...(s?.presets || []).map((t, k) => el('div.chip', {}, btn(['bookmark', t], () => send({go: k}), '', 'The camera moves'),
    Object.assign(btn(['close', ''], async () => { if (await ask(`Delete the preset “${t}”?`, '', 'Delete', {danger: true})) { await send({delete: k}); await load(); list(fresh()); } }), {ariaLabel: 'Delete preset ' + t})))); };
  list(c.status);
  const bar = el('div.save', {hidden: true, role: 'region', 'aria-label': 'Unsaved changes'}, el('span', {}, 'You have unsaved changes'), el('div.row', {},
    btn('Discard', () => { dirty = null; return go('cam', c.id, true); }, 'quiet'), btn('Save', async () => { await api('cameras/' + c.id, 'PUT', e); dirty = null; await go('cam', c.id, true); }, 'pri', 'Saved')));
  const T = tabs('cam', [['general', 'General'], ['live', 'Live'], ['find', 'Motion & AI'], ['look', 'Picture'], ['text', 'Overlay'], ['quality', 'Quality'], ...(c.light ? [['light', 'Light']] : [])], page);
  const right = el('div', {}, ...T.all, bar), mark = () => queueMicrotask(() => { bar.hidden = !dirty?.(); });
  right.addEventListener('input', mark); right.addEventListener('change', mark); right.addEventListener('click', mark); right.addEventListener('pointerup', mark);
  main.append(btn(['left', 'Cameras'], () => go('cams'), 'quiet.back'), head(c.name, false), el('div.duo', {},
    el('div.left', {}, el('div.card', {}, el('div.stage', {}, img, b), c.status && el('div.acts', {},
        btn(['play', 'Go live'], () => post('wake'), 'pri', 'Waking the camera'), btn(['moon', 'Sleep'], () => post('sleep'), '', 'Back to the set mode'),
        c.light && btn(['bulb', 'Light on (1 min)'], () => post('light', {seconds: 60}), '', 'Light on'), c.light && btn('Light off', () => post('light', {seconds: 0}), '', 'Light off'),
        btn(['motion', 'Test motion'], () => post('test-motion'), '', 'Motion sent to Protect'))), n,
      moves && el('div.card', {}, sec('Move and zoom', 'Hold a button to move. You can also click a point in the picture.', el('div.steer', {},
        el('div.ptz', {}, el('i'), P('up', 'up', 'Tilt up'), el('i'), P('left', 'left', 'Pan left'), el('i'), P('right', 'right', 'Pan right'), el('i'), P('down', 'down', 'Tilt down'), el('i')),
        el('div.side', {}, c.status.zoom && el('div.lens', {}, P('out', 'minus', 'Zoom out'), full, P('in', 'plus', 'Zoom in')), c.status.ptz && c.status.path === 'local' && speed(), spots, c.status.path === 'lake' && el('p.muted', {}, 'For an exact preset: save a position in the Wyze app, push its button here, then save the preset.'), views,
          c.status.ptz && el('div.row', {}, btn(['home', 'Home'], () => send({home: 'go'}), '', 'The camera moves'), btn('Set this view as home', () => send({home: 'set'}), '', 'Home position saved')),
          btn(['bookmark', 'Save this view as a preset'], async () => { const name = await ask('Save this view as a preset', '', 'Save', {input: 'Name of the preset'}); if (name === null) return;
            await send({name}); await load(); list(fresh()); }))))),
      el('div.card.last', {}, sec('Status', '', dl, c.status && ai))),
    right));
  let busy = false;
  every(700, () => { if (busy || !c.status) return; busy = true; const x = new Image();
    x.onload = () => { img.src = x.src; busy = false; }; x.onerror = () => busy = false; x.src = shot(c).src; });
  every(2500, async () => { await load(); const x = S?.cameras?.find(y => y.id === camId); if (!x || view !== 'cam') return;
    b.replaceChildren(...badges(x).filter(Boolean)); n.replaceChildren(...notes(x)); dl.replaceChildren(...facts(x));
    full.textContent = level(x.status); ai.textContent = aiText(x);
    if (JSON.stringify(x.status?.presets || []) !== views.dataset.n) list(x.status);
    if ((x.status?.spots || []).length !== spots.children.length) show(x.status); });

  function real() {
    const r = sec('Replace with a real camera', 'The address and the settings stay the same, so Protect keeps this camera.'), box = el('div');
    r.append(el('div.row', {}, accounts() ? btn('Find cameras', async () => {
      const list = (await api('discover')).filter(f => !f.added);
      box.replaceChildren(...list.map(f => el('div.item', {}, el('div', {}, el('h3', {}, f.name), hint(f.model_name), f.note && note(f.note, 'warn')),
        btn('Use this camera', async () => { await post('connect', {mac: f.mac}); dirty = null; await go('cam', c.id); }, 'pri', 'Connected'))));
      if (!list.length) toast('No more cameras in your accounts');
    }) : btn('Connect an account', () => { tab.set = 'accounts'; return go('set'); })), box);
    return r;
  }
  /* Zones are saved for the picture before the flips, so they stay on the same place if the user flips the picture. */
  function privacy() {
    const turn = ([x, y, w, h]) => [e.image.mirror ? 1000 - x - w : x, e.image.flip ? 1000 - y - h : y, w, h], pc = v => v / 10 + '%';
    const pad = el('div.pad', {}, el('img.shot', {src: `/api/cameras/${c.id}/frame.jpg?full&${Date.now()}`, alt: 'Camera picture', draggable: false})), list = el('div.row');
    const box = z => { const [x, y, w, h] = turn(z), d = el('div.zone'); Object.assign(d.style, {left: pc(x), top: pc(y), width: pc(w), height: pc(h)}); return d; };
    const draw = () => { pad.querySelectorAll('.zone').forEach(x => x.remove()); pad.append(...e.privacy.map(box));
      list.replaceChildren(...e.privacy.map((z, i) => el('button.del', {type: 'button', onclick: () => { e.privacy.splice(i, 1); draw(); }}, icon('trash'), `Zone ${i + 1}`))); };
    const at = ev => { const r = pad.getBoundingClientRect(); return [(ev.clientX - r.left) / r.width, (ev.clientY - r.top) / r.height].map(v => Math.round(1000 * Math.min(1, Math.max(0, v)))); };
    let from, ghost;
    const area = ev => { const [a, b] = at(ev); return turn([Math.min(a, from[0]), Math.min(b, from[1]), Math.abs(a - from[0]), Math.abs(b - from[1])]); };
    pad.onpointerdown = ev => { if (e.privacy.length >= 12) return toast('12 zones at most'); from = at(ev); pad.setPointerCapture(ev.pointerId); };
    pad.onpointermove = ev => { if (from) { ghost?.remove(); pad.append(ghost = box(area(ev))); } };
    pad.onpointerup = ev => { if (!from) return; const z = area(ev); from = null; ghost?.remove(); if (z[2] > 15 && z[3] > 15) e.privacy.push(z); draw(); };
    pad.onpointercancel = () => { from = null; draw(); };
    draw();
    return sec('Privacy zones', 'Draw a box on the picture. That part is black in live view, in recordings and for the AI.' + (c.status?.ptz ? ' The box does not move with the camera.' : ''), pad, list);
  }
  function page(k) {
    const again = () => T.show(), stay = key => ev => { set(key)(ev); again(); }, uni = e.protocol === 'unifi', card = (...x) => el('div.card', {}, x);
    const look = key => ev => { const t = ev.target; e.image[key] = t.type === 'checkbox' ? t.checked : Number(t.value); };
    const both = uni ? 'You can also change this in Protect. The last change is used.' : '';
    if (k === 'general') return card(
      sec('Camera', '', check('Camera on', e.enabled, set('enabled')), field('Name', {value: e.name, maxLength: 40, oninput: set('name')}),
        !S.shared && field('IP address in Protect', {value: e.ip, inputMode: 'decimal', placeholder: 'Automatic (DHCP)', oninput: set('ip')},
          'Leave it empty to get an address from your router.' + (c.address ? ` Now: ${c.address.split(':')[0]}.` : ''))),
      sec('Connection to Protect', '', !S.settings.nvr && uni && note('First set the address of the Protect console in Settings.', 'err'),
        pick('Show as', e.protocol, [['onvif', 'Third-party camera: motion only'], ['unifi', 'UniFi camera: motion and AI']], stay('protocol'), 'If you change this, remove the camera from Protect and adopt it again.'),
        uni && pick('UniFi model', e.unifi_model, [['auto', 'Auto' + (c.unifi_auto ? `: ${c.unifi_auto}` : '')], ...S.unifi_models], set('unifi_model'),
          'Changes the name and the picture in Protect, not the functions of the camera. After a change, remove the camera from Protect, push “Adopt again”, then adopt it.'),
        uni && e.unifi_model === 'auto' && c.unifi_now && c.unifi_now !== c.unifi_auto && note(`Protect knows this camera as ${c.unifi_now}. To use ${c.unifi_auto}, remove the camera from Protect, push “Adopt again”, then adopt it.`, 'warn'),
        c.unifi && el('div.row', {}, btn(['refresh', 'Adopt again'], () => post('readopt'), '', 'The camera waits for Protect'))),
      c.kind === 'virtual' && real(),
      sec('Delete', 'Removes the camera from this app. Remove it from Protect also.', el('div.row', {}, btn(['trash', 'Delete camera'], async () => {
        if (await ask(`Delete ${c.name}?`, 'The settings of this camera go away.', 'Delete', {danger: true})) { await api('cameras/' + c.id, 'DELETE'); dirty = null; await go('cams'); } }, 'del'))));
    if (k === 'live') return card(sec('When to send live video', '', pick('Mode', e.mode, MODES, stay('mode')),
        e.mode === 'daynight' && pick('Day', e.day_source, [['fixed', 'Set times'], ['sun', 'Sunrise to sunset']], stay('day_source')),
        e.mode === 'daynight' && e.day_source === 'fixed' && el('div.two', {}, field('Day starts', {type: 'time', value: e.day_start, onchange: set('day_start')}), field('Day ends', {type: 'time', value: e.day_end, onchange: set('day_end')})),
        e.mode === 'schedule' && [...e.windows.map((w, x) => el('div.win', {},
          el('div.days', {}, DAYS.map((d, y) => el('button', {type: 'button', 'aria-pressed': w.days.includes(y), onclick: () => { w.days = w.days.includes(y) ? w.days.filter(z => z !== y) : [...w.days, y]; again(); }}, d))),
          el('div.row', {}, el('input', {type: 'time', value: w.start, 'aria-label': 'Start', onchange: v => w.start = v.target.value}), 'to',
            el('input', {type: 'time', value: w.end, 'aria-label': 'End', onchange: v => w.end = v.target.value}), Object.assign(btn(['trash', ''], () => { e.windows.splice(x, 1); again(); }, 'del'), {ariaLabel: 'Remove this time'})))),
          el('div.row', {}, btn(['plus', 'Add a time'], () => { e.windows.push({days: [0, 1, 2, 3, 4, 5, 6], start: '08:00', end: '09:00'}); again(); }))],
        c.model === 'ME_WCO3' && (e.mode === 'always' || e.mode === 'daynight') && note('Nonstop video uses more power than the small solar panel makes. Plug the camera in.', 'warn'),
        c.kind === 'blink' && note('Blink ends each live view after some minutes. The app then opens a new one. Much live video empties the batteries quickly.')),
      sec('Live view in Protect', '', check('Wake when I open live view in Protect', e.wake_on_view, set('wake_on_view')),
        number('Live view time', e.view_time, set('view_time', 1), {min: 30, max: 3600, unit: 's'}),
        uni && e.mode !== 'always' && note('The camera wakes when Protect tells it about a viewer. Not each Protect version does this. If the live view stays black, push “Go live” in this app.')));
    if (k === 'find') return card(sec('Motion', '', range('Sensitivity while live', e.sensitivity, set('sensitivity', 1), v => v || 'Off'),
        el('div.two', {}, number('Stay live after motion', e.hold, set('hold', 1), {min: 10, max: 600, unit: 's'}), number('Longest clip', e.max_clip, set('max_clip', 1), {min: 30, max: 3600, unit: 's'})),
        c.kind === 'virtual' && number('Automatic motion', e.auto_motion, set('auto_motion', 1), {min: 0, max: 1440, unit: 'min', more: 'Makes motion each … minutes. 0 = off.'})),
      !uni && sec('AI detection', '', note('AI detection and tracking need the UniFi connection. You can change it in the General tab.')),
      uni && sec('AI detection', 'Turn all three off to stop AI and save the most CPU. One or three types use the same CPU.',
        ...Object.entries(FOUND).map(([t, name]) => check(name, e.ai_types.includes(t), ev => { e.ai_types = Object.keys(FOUND).filter(x => x === t ? ev.target.checked : e.ai_types.includes(x)); })),
        pick('Who finds them', e.ai_source, [['always', 'This server, all the time'], ['motion', 'This server, only during motion (less CPU)'], ...(c.kind === 'wyze' ? [['wyze', 'Wyze AI (no CPU here)']] : [])], stay('ai_source'),
          e.ai_source === 'wyze' && 'Turn on AI detection for this camera in the Wyze app. Some cameras need a Wyze plan. The result comes some seconds late through the Wyze cloud, with no box and no exact zone.'),
        el('div.two', {}, pick('Checks per second', e.ai_rate, [[1, '1 (least CPU)'], [2, '2'], [3, '3 (normal)'], [5, '5 (most CPU)']], set('ai_rate', 1)),
          pick('AI model', e.ai_model, [['tiny', 'Normal: finds more'], ['nano', 'Small: less CPU, misses more']], set('ai_model'))),
        number('Lowest AI score', e.ai_confidence, set('ai_confidence', 1), {min: 20, max: 95, unit: '%', more: 'A higher score gives fewer false alerts.'}),
        check('Also find small, far persons', e.ai_far, set('ai_far'), 'Uses 2 times the CPU.')),
      uni && sec('Follow a person', 'You can also use the tracking button in Protect. The last change is used.', check('Follow a person', e.track.on, ev => e.track.on = ev.target.checked),
        c.kind === 'wyze' && c.status?.ptz && pick('Who follows', e.follow_by, [['wyze', 'The camera (no CPU here)'], ['app', 'This server']], stay('follow_by'), 'The camera: the switch changes the tracking setting of the camera, as in the Wyze app.'),
        (c.kind !== 'wyze' || !c.status?.ptz || e.follow_by === 'app') && el('div', {}, el('p.muted', {}, 'This server then looks for people all the time (more CPU). A camera with no pan/tilt also needs the digital zoom. If you move the camera, tracking stops for 10 s.' + (c.status?.ptz ? ' First set a home position.' : '')),
          check('Also zoom in', e.track.zoom, ev => e.track.zoom = ev.target.checked))),
      S.faces && sec('Faces', '', check('Tell me who is there', e.faces, set('faces'), 'Shows the names on the Faces page.')));
    if (k === 'look') return card(sec('Picture', both, el('div.two', {}, check('Mirror (left and right)', e.image.mirror, look('mirror')), check('Flip (upside down)', e.image.flip, look('flip'))),
        el('div.two', {}, Object.entries(LOOK).map(([key, t]) => range(t, e.image[key], look(key)))),
        el('div.row', {}, btn('Reset picture', () => { e.image = {mirror: false, flip: false, ...Object.fromEntries(Object.keys(LOOK).map(x => [x, 50]))}; again(); }))),
      sec('Digital zoom', 'Zoom changes the live view and the recordings. Protect does not record the parts that you do not see. Motion and AI still use the full picture.',
        pick('Digital zoom', e.zoom, [['auto', 'Auto: on if the camera has pan/tilt'], ['on', 'On'], ['off', 'Off']], set('zoom'),
          uni ? 'Protect shows the zoom control only for a PTZ model. If you turn zoom on for a camera with no pan/tilt, save, remove the camera from Protect, push “Adopt again”, then adopt it.' : 'In this connection mode, zoom works only with the buttons in this app.'),
        number('Back to the full picture after', e.zoom_back, set('zoom_back', 1), {min: 0, max: 3600, unit: 's', more: '0 = never.'}),
        c.status?.ptz && number('Go home after', e.home_after, set('home_after', 1), {min: 0, max: 1440, unit: 'min', more: 'With no move by you. 0 = never.'}),
        c.status?.ptz && number('Time to turn by one picture width', e.pan_time, set('pan_time', 1), {min: 1, max: 30, unit: 's', more: 'If a click moves the camera too far, use a lower number.'})));
    if (k === 'text') return card(sec('Text on the video', both, el('div.two', {}, [['name', 'Name'], ['date', 'Date and time'], ['logo', 'Logo'], ['stats', 'Stats']].map(([x, t]) => check(t, e.osd[x], ev => e.osd[x] = ev.target.checked))),
        el('div.two', {}, pick('Position', e.osd.place, PLACES, ev => e.osd.place = ev.target.value), range('Size', e.osd.size, ev => e.osd.size = Number(ev.target.value))),
        c.kind === 'blink' && check('Hide the Blink logo', e.hide_logo, set('hide_logo'), 'Blurs that corner.')), privacy());
    if (k === 'light') return card(sec('Floodlight in Protect', '', check('Show the light in Protect as a floodlight', e.lamp, stay('lamp'), 'You can link it to this camera in Protect. On a battery, the light turns off after 15 minutes at most.'),
        !uni && note('This needs the UniFi connection. You can change it in the General tab.'),
        e.lamp && !S.shared && check('Give the light its own IP address', e.lamp_own, stay('lamp_own')),
        e.lamp && !S.shared && e.lamp_own && field('IP address of the light', {value: e.lamp_ip, inputMode: 'decimal', placeholder: 'Automatic (DHCP)', oninput: set('lamp_ip')}, 'Leave it empty to get an address from your router.'),
        c.lamp_state && el('div.row', {}, btn(['refresh', 'Adopt light again'], () => post('readopt-light'), '', 'The light waits for Protect'))),
      sec('Color night vision', 'Protect can also change this.', check('Turn on the light with motion in the dark', e.color.on, ev => e.color.on = ev.target.checked, 'Uses more battery. If the picture stays black and white, change Night Vision in the Wyze app.'),
        number('Light after motion', e.color.seconds, ev => e.color.seconds = Number(ev.target.value), {min: 5, max: 900, unit: 's'})));
    return card(sec('Quality', 'To use less CPU, lower the resolution and the frame rate.',
        c.kind === 'wyze' && el('div.two', {}, pick('Video path', e.path, ['auto', 'local', 'webrtc', 'lake'].map(x => [x, PATH[x]]), set('path')),
          pick('Camera quality', e.source, [['360p', '360p (least power)'], ['SD', 'SD'], ['HD', 'HD'], ['2k', '2K']], set('source'))),
        el('div.two', {}, pick('Protect resolution', e.height, [[360, '360p'], [720, '720p'], [1080, '1080p'], [1296, '2K']], set('height', 1)), pick('Frames per second', e.fps, [5, 10, 15, 20, 25, 30].map(x => [x, x]), set('fps', 1)),
          number('Bitrate', e.bitrate, set('bitrate', 1), {min: 200, max: 12000, step: 100, unit: 'kbit/s'}), pick('Video compression', e.encoder, [['fast', 'Low CPU (normal)'], ['good', 'Better at low bitrates, more CPU']], set('encoder')),
          e.height >= 1080 && pick('Second stream', e.small, [[720, '720p (good picture)'], [360, '360p (less CPU)']], set('small', 1), 'Protect shows it at medium and low quality.'),
          pick('Delay', e.delay, [['low', 'Lowest delay'], ['auto', 'Balanced (normal)'], ['smooth', 'Smoothest movement']], set('delay'), DELAY)),
        best(c, e),
        note('If you change the resolution or the frame rate, remove the camera from Protect and adopt it again.')),
      sec('Sound', '', check('Sound', e.sound, set('sound'), 'Also records sound. In some places, the law requires that people agree to this.'),
        range('Microphone volume', e.mic.on ? e.mic.level : 0, ev => e.mic = {on: Number(ev.target.value) > 0, level: Number(ev.target.value) || e.mic.level}, v => v ? v + '%' : 'Off'),
        c.talk && uni && check('Two-way talk (test)', e.talk, set('talk'), 'Adds the talk button in Protect. It is not known if this camera plays the sound. Turn it off if you have problems.')));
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
  let d; try { d = await api('faces'); } catch (e) { return main.append(note(e.message, 'err')); }
  if (view !== 'faces') return;
  const again = () => go('faces', null, true), pic = (i, name) => el('img.face', {src: '/api/faces/img/' + i, alt: name, loading: 'lazy'});
  const when = t => new Date(t * 1000).toLocaleString([], {weekday: 'short', hour: '2-digit', minute: '2-digit'});
  main.append(head('Faces', el('p.muted', {}, 'See who came near a camera.'), d.on && btn(['refresh', 'Refresh'], again)),
    el('div.card', {style: 'margin-bottom:20px'}, el('div.sec', {}, check('Face identification', d.on, ev => act(null, async () => { await api('faces', 'PUT', {on: ev.target.checked}); await again(); }),
      'All work is done on this server. Protect does not get the names. The app saves only the people that you name. Other faces go away when you turn this off or when the app starts again.'),
      note('In some places, the law requires that people agree to face identification.'), d.error && note(d.error, 'err'))));
  if (!d.on && !d.people.length) return;
  const name = el('input', {maxLength: 40}), file = el('input', {type: 'file', accept: 'image/*'}), names = el('datalist', {id: 'names'}, d.people.map(p => el('option', {value: p.name})));
  const seen = d.on && el('div.card', {}, sec('Who came by', '', el('div', {}, d.seen.length ? '' : el('p.muted', {}, 'No faces yet.'),
    d.seen.map(s => { const n = el('input', {placeholder: 'Who is this?', maxLength: 40, 'aria-label': 'Name for this face'}); n.setAttribute('list', 'names');
      return el('div.item', {}, pic(s.id, s.name || 'Unknown'), el('div', {}, el('h3', {}, s.name || 'Unknown'), hint(`${s.camera} · ${when(s.time)}`),
        !s.name && el('div.row', {style: 'margin-top:8px;flex-wrap:nowrap'}, n, btn('Save', async () => { await api('faces/seen/' + s.id, 'POST', {name: n.value}); await again(); })))); }))));
  main.append(el('div.grid', {style: 'align-items:start;grid-template-columns:repeat(auto-fit,minmax(min(100%,380px),1fr))'}, seen, el('div.card', {}, sec('People', '', names, el('div', {}, d.people.length ? '' : el('p.muted', {}, 'No people yet. Add one below, or name a face.'),
      d.people.map(p => el('div.item', {}, pic(p.id, p.name), el('div', {}, el('h3', {}, p.name), hint(p.photos === 1 ? '1 picture' : p.photos + ' pictures')),
        Object.assign(btn(['trash', ''], async () => { if (await ask(`Delete ${p.name}?`, 'The pictures of this person go away.', 'Delete', {danger: true})) { await api('faces/people/' + p.id, 'DELETE'); await again(); } }, 'del'), {ariaLabel: 'Delete ' + p.name}))))),
    sec('Add a person', 'Or add one more picture of a person.', el('label.f', {}, el('span', {}, 'Name'), name), el('label.f', {}, el('span', {}, 'Picture'), file), el('div.row', {}, btn(['plus', 'Add'], async () => {
      if (!file.files[0]) throw Error('Select a picture');
      const r = await fetch('/api/faces/photo?name=' + encodeURIComponent(name.value), {method: 'POST', headers: {'X-Requested-With': 'bridge'}, body: await shrink(file.files[0])});
      if (!r.ok) throw Error((await r.json()).error); await again(); }, 'pri'))),
    d.people.length > 0 && el('section.sec', {}, el('div.row', {}, btn(['trash', 'Delete all face data'], async () => { if (await ask('Delete all people and faces?', 'You cannot undo this.', 'Delete all', {danger: true})) { await api('faces', 'DELETE'); await again(); } }, 'del'))))));
}
function settings() {
  const a = S.account, s = S.settings, reload = () => go('set', null, true);
  const save = body => api('settings', 'PUT', {...S.settings, ...body}), flip = k => async ev => { await act(null, () => save({[k]: ev.target.checked}), 'Saved'); await load(); };
  const send = (path, make, ok) => async ev => { ev.preventDefault(); const F = ev.target; if (await act(F.querySelector('.pri'), () => api(path, 'PUT', make(F)), ok)) reload(); };
  const all = F => Object.fromEntries(new FormData(F)), state = (ok, error) => el('span.tag.' + (error ? 'err' : ok ? 'ok' : 'off'), {}, error ? 'Problem' : ok ? 'Connected' : 'Not connected');
  const form = (onsubmit, title, more, tag, ...rows) => el('form.card', {onsubmit}, el('div.sec', {}, el('header', {}, el('div', {}, el('h2', {}, title), hint(more)), tag), rows));
  const wide = (...x) => el('div.grid', {style: 'align-items:start;grid-template-columns:repeat(auto-fit,minmax(min(100%,380px),1fr))'}, x);
  main.append(head('Settings', false, btn(['out', 'Log out'], async () => { await api('logout', 'POST'); await go('cams'); }, 'quiet')),
    ...tabs('set', [['accounts', 'Accounts'], ['protect', 'UniFi Protect'], ['server', 'Server']], k => ({accounts: people, protect, server})[k]()).all);

  function people() {
    const b = S.blink;
    return wide(form(send('account', all, 'Wyze account connected'), 'Wyze', 'For Wyze cameras.', state(a.ready, a.error), a.error && note(a.error, 'err'),
      field('Email', {name: 'email', type: 'email', value: a.email, required: true, autocomplete: 'off'}),
      field('Password', {name: 'password', type: 'password', autocomplete: 'new-password', placeholder: a.ready ? 'Saved' : ''}),
      field('API key ID', {name: 'api_id', value: a.api_id, required: true, autocomplete: 'off'}),
      field('API key', {name: 'api_key', type: 'password', autocomplete: 'new-password', placeholder: a.ready ? 'Saved' : ''}),
      el('p.hint', {}, 'Get the API key at ', el('a', {href: 'https://developer-api-console.wyze.com/#/apikey/view', target: '_blank', rel: 'noopener'}, 'the Wyze developer console'), '.'),
      field('Authenticator secret', {name: 'totp', type: 'password', autocomplete: 'new-password', placeholder: a.totp ? 'Saved' : ''}, 'Only for 2-step login.'),
      el('div.row', {}, el('button.pri', {}, 'Test and save'))),
    form(async ev => { ev.preventDefault(); const F = ev.target, d = all(F); let r;
      if (await act(F.querySelector('.pri'), async () => { r = await api(b.code ? 'blink/code' : 'blink', 'PUT', d); })) { toast(r.code ? 'Blink sent you a code' : 'Blink account connected'); reload(); } },
      'Blink', b.ready ? b.email : 'For Blink cameras.', state(b.ready, b.error), b.error && note(b.error, 'err'),
      b.code ? field('Code from Blink', {name: 'code', inputMode: 'numeric', required: true, autocomplete: 'one-time-code'}, 'Blink sent it by text message or email.')
        : [field('Email', {name: 'email', type: 'email', value: b.email, required: true, autocomplete: 'off'}),
          field('Password', {name: 'password', type: 'password', required: true, autocomplete: 'new-password'}, 'The app keeps a login token, not the password.')],
      el('div.row', {}, el('button.pri', {}, b.code ? 'Send code' : b.ready ? 'Log in again' : 'Log in'), b.code && btn('Start again', async () => { await api('blink/cancel', 'PUT', {}); await reload(); }))));
  }
  function protect() {
    return wide(form(async ev => { ev.preventDefault(); const F = ev.target; if (await act(F.querySelector('.pri'), () => save(all(F)), 'Saved')) reload(); }, 'Protect console', 'Necessary for cameras with the UniFi connection.', false,
      field('IP address', {name: 'nvr', value: s.nvr, inputMode: 'decimal', placeholder: '192.168.1.1'}), el('div.row', {}, el('button.pri', {}, 'Save'))),
    el('div.card', {}, sec('Third-party cameras', 'For cameras with the third-party (ONVIF) connection. Turn on third-party camera discovery in the Protect settings, then adopt the camera with this login.',
      el('dl', {}, el('dt', {}, 'User'), el('dd', {}, el('code', {}, S.onvif.user)), el('dt', {}, 'Password'), el('dd', {}, el('code', {}, S.onvif.password)),
        S.cameras.filter(c => c.protocol !== 'unifi').flatMap(c => [el('dt', {}, c.name), el('dd', {}, el('code', {}, c.address || 'not ready'))])))),
    !S.shared && el('div.card', {}, sec('UniFi topology', '', check('Show the cameras below the server (LLDP)', s.topology, flip('topology'), 'Also install LLDP (lldpd) on the server, one time. The README gives the commands. The view can take some minutes to change.'),
      note('UniFi selects the icons. To change one, open the device in UniFi Network and select its icon.'))));
  }
  function network() {
    const out = el('div', {'aria-live': 'polite'});
    return form(async ev => { ev.preventDefault(); const F = ev.target; out.replaceChildren(el('p.muted', {}, 'Searching. This can take 20 seconds…'));
      let r; if (!await act(F.querySelector('.pri'), async () => { r = await api('scan', 'POST', all(F)); })) return out.replaceChildren();
      const n = r.filter(c => c.address).length;
      out.replaceChildren(note(!r.length ? 'Your Wyze account has no camera with local video.' : `Found ${n} of ${r.length} cameras.` + (n < r.length ? ' For the others, make sure that they are online and that your router lets this server connect to that network.' : ''), n && n === r.length ? 'ok' : 'warn'),
        ...r.map(c => el('div.item', {}, el('div', {}, el('h3', {}, c.name), hint(`${c.model_name} · ${c.address || 'not found'}`)),
          c.added ? el('span.tag.ok', {}, 'Added') : c.address && btn('Add', async () => { const x = await api('cameras', 'POST', {mac: c.mac}); await go('cam', x.id); }))));
    }, 'Camera network', 'For Wyze cameras in another network, for example a security VLAN.', false,
      field('Network', {name: 'camera_net', value: s.camera_net || '', placeholder: '192.168.20.0/24', autocapitalize: 'off', spellcheck: false}, 'For more than one, put a comma between them.'),
      el('div.row', {}, el('button.pri', {}, 'Save and scan')), out);
  }
  function server() {
    const lat = {name: 'latitude', value: s.latitude ?? '', inputMode: 'decimal'}, lon = {name: 'longitude', value: s.longitude ?? '', inputMode: 'decimal'}, u = S.update, tz = field('Time zone', {name: 'timezone', value: s.timezone, required: true});
    return wide(el('div.card', {}, el('section.sec', {}, el('header', {}, el('h2', {}, 'Updates'), u.checked > 0 && !u.error && el('span.tag.' + (u.new ? 'warn' : 'ok'), {}, u.new ? 'New version' : 'Up to date')),
      el('dl', {}, el('dt', {}, 'Version'), el('dd', {}, el('code', {}, u.version || 'test version')), u.new && [el('dt', {}, 'New version'), el('dd', {}, el('code', {}, u.latest), u.date ? ' ' + new Date(u.date).toLocaleDateString() : '')],
        u.checked > 0 && [el('dt', {}, 'Last check'), el('dd', {}, new Date(u.checked * 1000).toLocaleString())]),
      u.error && note(u.error, 'err'),
      u.new && [el('p.muted', {}, 'To install it, run this on the server. Then install the same compose file again in CasaOS and keep the data.'), el('code.block', {}, 'sudo docker pull ghcr.io/daviied/wyze-protect-bridge:latest')],
      el('div.row', {}, btn(['refresh', 'Check for updates'], async () => { const r = await api('update/check', 'POST'); await reload(); toast(r.new ? 'There is a new version' : 'The app is up to date'); })))),
    network(),
    form(async ev => { ev.preventDefault(); const F = ev.target; if (await act(F.querySelector('.pri'), () => save(all(F)), 'Saved')) reload(); }, 'Time and place', 'The place is necessary only for sunrise and sunset.', false,
      tz, el('div.two', {}, field('Latitude', lat), field('Longitude', lon)),
      el('div.row', {}, el('button.pri', {}, 'Save'), btn('Use this device’s time zone', async () => { tz.querySelector('input').value = Intl.DateTimeFormat().resolvedOptions().timeZone; }))),
    el('div.card', {}, sec('Graphics chip', '', check('Use the graphics chip for the video', s.gpu, flip('gpu')), note(S.gpu.text, S.gpu.works ? 'ok' : s.gpu ? 'warn' : ''), note(S.ai.text, S.ai.works ? 'ok' : ''),
      hint('Intel needs the lines “devices: /dev/dri” in the compose file, NVIDIA the line “runtime: nvidia”. Blink video and the local Wyze path always use the CPU to decode.'))));
  }
}

if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(() => {});
go('cams');
