// fleet console. Everything an agent wrote (goals, paths, test ids, messages) reaches
// the page only as text: every node is built with createElement and text nodes, never
// from an HTML string, and the server's Content-Security-Policy refuses any script
// that is not this file.
'use strict';
(() => {
  const POLL_MS = 2000; // the server caches a snapshot for 1 s; a page never asks faster
  const PAGE = 500;
  const VIEWS = ['agents', 'files', 'lane', 'timeline', 'needs'];
  const STAGES = ['submitted', 'checked', 'rebased', 'verifying', 'landing', 'landed'];

  const $ = (id) => document.getElementById(id);

  // h builds an element; children are nodes or strings (as text, always).
  function h(tag, cls, ...kids) {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    for (const k of kids.flat(Infinity)) {
      if (k === null || k === undefined || k === false || k === '') continue;
      el.append(k instanceof Node ? k : document.createTextNode(String(k)));
    }
    return el;
  }
  function attr(el, attrs) {
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, String(v));
    return el;
  }
  const chip = (cls, text) => h('span', 'chip ' + (cls || ''), text);
  const short = (sha) => (sha ? String(sha).slice(0, 10) : '-');

  const S = {
    snap: null,
    replay: false,
    at: 0,
    events: new Map(), // id -> event
    minId: 0,
    maxId: 0,
    view: 'agents',
    sig: {},
    open: new Set(),
    playing: null,
    lastOK: 0,
  };

  // D is the fleet the views show: the latest snapshot, or, while fleetd does not
  // answer, the last one that did (the header and the banner say it is stale).
  const D = () => (S.snap.up || !S.good ? S.snap : S.good);

  // ---- time
  function nowMs() {
    const st = S.snap && D().status;
    if (st && st.now) return Date.parse(st.now);
    if (S.snap && S.snap.replay) return Date.parse(S.snap.replay.at_time);
    return Date.now();
  }
  function ago(t) {
    if (!t) return '-';
    const ms = nowMs() - Date.parse(t);
    return dur(ms);
  }
  function dur(ms) {
    if (!isFinite(ms)) return '-';
    const s = Math.max(0, Math.round(ms / 1000));
    if (s < 60) return s + ' s';
    const m = Math.floor(s / 60);
    if (m < 60) return m + ' min ' + (s % 60) + ' s';
    const hr = Math.floor(m / 60);
    return hr + ' h ' + (m % 60) + ' min';
  }
  function clock(t) {
    const d = new Date(t);
    if (isNaN(d)) return '-';
    const p = (n, w = 2) => String(n).padStart(w, '0');
    return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
  }
  const realTime = (t) => t && !String(t).startsWith('0001-');

  // ---- data
  async function getJSON(url) {
    const r = await fetch(url, { cache: 'no-store', credentials: 'same-origin' });
    if (!r.ok) throw new Error((await r.text()).trim() || r.statusText);
    return r.json();
  }
  async function loadSnapshot() {
    const q = S.replay && S.at ? '?at=' + S.at : '';
    S.snap = await getJSON('/api/snapshot' + q);
    if (S.snap.up) { S.good = S.snap; S.goodAt = Date.now(); }
    if (S.snap.mode === 'replay' && !S.replay) setupReplay(S.snap.replay);
  }
  function addEvents(list) {
    for (const e of list) {
      S.events.set(e.id, e);
      S.maxId = Math.max(S.maxId, e.id);
      S.minId = S.minId ? Math.min(S.minId, e.id) : e.id;
    }
  }
  async function loadEvents() {
    if (S.replay) {
      const at = S.at || (S.snap.replay && S.snap.replay.last) || 0;
      const since = Math.max(0, at - PAGE);
      S.events.clear(); S.minId = 0; S.maxId = 0;
      addEvents(await getJSON('/api/events?since=' + since + '&limit=' + PAGE + '&at=' + at));
      return;
    }
    if (!S.snap.up) return;
    if (!S.maxId) {
      const last = S.snap.status.last_event_id;
      addEvents(await getJSON('/api/events?since=' + Math.max(0, last - PAGE) + '&limit=' + PAGE));
      return;
    }
    for (let i = 0; i < 5; i++) { // catch up in pages, at most 5 per poll
      const got = await getJSON('/api/events?since=' + S.maxId + '&limit=' + PAGE);
      addEvents(got);
      if (got.length < PAGE) break;
    }
    if (S.events.size > 4000) { // keep the page light: drop the oldest beyond 4,000
      const ids = [...S.events.keys()].sort((a, b) => a - b);
      for (const id of ids.slice(0, ids.length - 4000)) S.events.delete(id);
      S.minId = ids[ids.length - 4000];
    }
  }
  async function loadEarlier() {
    if (S.minId <= 1) return;
    const since = Math.max(0, S.minId - 1 - PAGE);
    const at = S.replay ? '&at=' + S.at : '';
    addEvents(await getJSON('/api/events?since=' + since + '&limit=' + (S.minId - 1 - since) + at));
    S.sig.timeline = null;
    renderTimeline();
  }

  // ---- derived model
  function model() {
    const s = D();
    const board = s.board || { leases: [], waits: [] };
    const queue = s.queue || { lane: [] };
    const jobs = (s.land && s.land.jobs) || [];
    const status = s.status || { agents: [] };
    const names = new Set(status.agents || []);
    board.leases.forEach((l) => names.add(l.agent));
    board.waits.forEach((w) => names.add(w.agent));
    (queue.lane || []).forEach((j) => names.add(j.agent));
    const last = lastActivity();
    const told = lastOverlap();
    const leaseById = new Map(board.leases.map((l) => [l.id, l]));
    const agents = [...names].sort().map((name) => {
      const leases = board.leases.filter((l) => l.agent === name);
      const wait = board.waits.find((w) => w.agent === name);
      const inLane = (queue.lane || []).filter((j) => j.agent === name);
      const done = jobs.filter((j) => j.agent === name && (j.state === 'landed' || j.state === 'rejected'));
      let state = 'idle';
      if (leases.length) state = 'working';
      if (inLane.length) state = 'lane';
      if (wait) state = 'waiting';
      return { name, leases, wait, inLane, done, state, last: last.get(name), told: told.get(name) };
    });
    return { board, queue, jobs, status, agents, leaseById, needs: needs(s, queue, jobs) };
  }
  function eventAgent(e) {
    const p = e.payload || {};
    return p.agent || (p.lease && p.lease.agent) || (p.workspace && p.workspace.agent) ||
      (e.actor !== 'fleetd' && e.actor !== 'human' ? e.actor : '');
  }
  // An agent's last activity is the last event it caused itself (its own call): what
  // fleetd does to its job or lease says nothing about whether the agent is alive.
  function lastActivity() {
    const m = new Map();
    for (const e of S.events.values()) {
      const a = e.actor !== 'fleetd' && e.actor !== 'human' ? e.actor : '';
      if (!a) continue;
      const cur = m.get(a);
      if (!cur || cur.id < e.id) m.set(a, e);
    }
    return m;
  }
  // The newest overlap warning each agent was told (overlap_warned), from the loaded log.
  function lastOverlap() {
    const m = new Map();
    for (const e of S.events.values()) {
      if (e.type !== 'overlap_warned' || !e.payload || !e.payload.overlap) continue;
      const cur = m.get(e.actor);
      if (!cur || cur.id < e.id) m.set(e.actor, e);
    }
    return m;
  }
  function needs(s, queue, jobs) {
    const out = [];
    for (const j of jobs) {
      if (j.state === 'needs_human') {
        out.push({ kind: 'park', job: j, title: j.id + ' from ' + j.agent + ' waits for your decision',
          why: 'The verifier asks a person to look at it' + (j.verdict && j.verdict.codes ? ' (' + j.verdict.codes.join(', ') + ')' : '') + '. It holds the lane until you decide.',
          cmds: [['Land it', 'fleet land approve ' + j.id], ['Reject it', 'fleet land reject ' + j.id + ' --message "why"']] });
      }
    }
    if (queue.trunk_moved) {
      out.push({ kind: 'trunk', title: 'Trunk moved outside fleet',
        why: 'fleet expected ' + short(queue.trunk_moved.expected) + ' and found ' + short(queue.trunk_moved.observed) + '. The lane is held until you accept the new tip.',
        cmds: [['Accept the new tip and resume', 'fleet queue resume --accept-trunk']] });
    }
    if (queue.paused) {
      out.push({ kind: 'paused', title: 'The landing lane is paused', why: 'A person paused it. Jobs queue up and nothing lands until it resumes.',
        cmds: [['Resume', 'fleet queue resume']] });
    }
    if (queue.draining) {
      out.push({ kind: 'info', title: 'fleet is draining', why: 'The lane finishes what it has and refuses new landings until fleetd restarts.',
        cmds: [['End the drain', 'fleet drain --off']] });
    }
    for (const j of queue.lane || []) {
      if (j.failing) {
        out.push({ kind: 'info', job: j, title: j.id + ': fleetd keeps retrying the ' + j.failing.step + ' step',
          why: 'Failing since ' + clock(j.failing.since) + ': ' + j.failing.error, cmds: [['If it does not recover, reject it', 'fleet land reject ' + j.id + ' --message "why"']] });
      }
    }
    return out;
  }

  // ---- rendering helpers: re-render a view only when its data changed, and keep
  // what the person opened and where their focus was.
  function paint(name, sig, build) {
    if (S.sig[name] === sig) return;
    S.sig[name] = sig;
    const root = $(name);
    const active = document.activeElement;
    const keyed = active && root.contains(active) ? active.closest('[data-key]') : null;
    const focusKey = keyed ? keyed.dataset.key : null;
    const next = build();
    root.replaceChildren(...(Array.isArray(next) ? next : [next]));
    for (const d of root.querySelectorAll('details[data-key]')) d.open = S.open.has(d.dataset.key);
    if (focusKey) {
      const el = [...root.querySelectorAll('[data-key]')].find((x) => x.dataset.key === focusKey);
      if (el) (el.tagName === 'DETAILS' ? el.querySelector('summary') : el).focus({ preventScroll: true });
    }
  }
  document.addEventListener('toggle', (ev) => {
    const d = ev.target;
    if (d.dataset && d.dataset.key) d.open ? S.open.add(d.dataset.key) : S.open.delete(d.dataset.key);
  }, true);
  const empty = (text) => h('p', 'empty', D().up ? text : 'fleetd has not answered this console yet, so there is nothing to show. The page keeps trying.');
  function modeChip(l) { return l.shared ? chip('shared', 'shared') : chip('excl', 'exclusive'); }
  function stateChip(state) {
    const cls = { landed: 'ok', rejected: 'bad', needs_human: 'warn', verifying: 'run', landing: 'run', rebased: 'run', checked: '', submitted: '' }[state] || '';
    const label = { needs_human: 'needs a person' }[state] || state;
    return chip(cls, label);
  }

  // ---- overview
  function setStat(id, value, sub, cls) {
    const v = $(id);
    v.textContent = value;
    if (!v.classList.contains('mono')) v.classList.toggle('word', typeof value === 'string' && !/^[0-9-]+$/.test(value));
    $(id + '-s').textContent = sub || ' ';
    const box = v.closest('.stat');
    box.classList.remove('good', 'bad', 'hot');
    if (cls) box.classList.add(cls);
  }
  function renderOverview(m) {
    const s = S.snap;
    const has = D().up; // fleet data to count: live now, or the last fleetd that answered
    if (s.mode === 'replay') setStat('ov-up', 'Recorded', 'event ' + s.replay.at + ' of ' + s.replay.last);
    else setStat('ov-up', s.up ? 'Up' : 'Down', s.up ? 'event ' + m.status.last_event_id : S.good ? 'as of ' + clock(S.goodAt) : 'not answering', s.up ? 'good' : 'bad');
    setStat('ov-trunk', short(m.queue.trunk), m.queue.paused ? 'lane paused' : m.queue.draining ? 'draining' : '');
    setStat('ov-mode', m.status.lease_mode || '-', m.status.lease_mode === 'shared' ? 'overlap allowed' : m.status.lease_mode ? 'one agent per file' : '');
    setStat('ov-agents', has ? (m.status.agents || []).length : '-', m.agents.filter((a) => a.state !== 'idle').length + ' active');
    setStat('ov-leases', has ? m.status.live_leases : '-', m.board.waits.length ? m.board.waits.length + ' waiting' : 'none waiting');
    const head = (m.queue.lane || [])[0];
    setStat('ov-lane', has ? (m.queue.lane || []).length : '-', head ? head.id + ' ' + head.state.replace('_', ' ') : 'empty');
    const landed = m.jobs.filter((j) => j.state === 'landed').length;
    const rejected = m.jobs.filter((j) => j.state === 'rejected').length;
    setStat('ov-landed', has ? landed : '-', m.jobs.length ? m.jobs.length + ' submitted' : '');
    setStat('ov-rejected', has ? rejected : '-', '', rejected ? 'bad' : '');
    setStat('ov-needs', has ? m.needs.length : '-', m.needs.length ? 'see Needs you' : 'nothing', m.needs.length ? 'hot' : '');
    $('n-agents').textContent = m.agents.length || '';
    $('n-files').textContent = (D().files || []).length || '';
    $('n-lane').textContent = (m.queue.lane || []).length || '';
    $('n-needs').textContent = m.needs.length || '';
    $('n-needs').classList.toggle('hot', m.needs.length > 0);
  }

  // ---- agents
  function renderAgents(m) {
    paint('agents', JSON.stringify([m.agents, D().overlaps, m.status.now && Math.floor(nowMs() / 5000)]), () => {
      if (!m.agents.length) return empty('No agents yet. Register one with `fleet agent setup NAME`.');
      return m.agents.map((a) => agentCard(a, m));
    });
  }
  function agentCard(a, m) {
    const label = { waiting: ['warn', 'waiting for files'], lane: ['run', 'in the lane'], working: ['ok', 'working'], idle: ['', 'idle'] }[a.state];
    const card = h('article', 'card ' + a.state);
    attr(card, { 'aria-label': 'Agent ' + a.name });
    const last = a.last ? 'last call ' + ago(a.last.created_at) + ' ago, ' + a.last.type.replace(/_/g, ' ') : 'no call of its own in the loaded log';
    card.append(h('div', 'card-head', h('h3', 'card-name', a.name), chip(label[0], label[1]), h('span', 'spacer'), h('span', 'card-meta', last)));
    const goals = [...new Set(a.leases.map((l) => l.goal).filter(Boolean))];
    for (const g of goals) card.append(h('p', 'goal', h('span', 'k', 'Goal'), g));
    for (const l of a.leases) card.append(leaseBlock(l, m));
    if (a.wait) card.append(waitBlock(a.wait));
    if (a.told) {
      const o = a.told.payload.overlap;
      card.append(h('div', 'kv', h('span', 'k', 'Told'), chip('warn', 'overlap'), h('span', '', 'its work and ' + o.other + (o.landed ? "'s landed change" : "'s") + ' do not merge in '), h('span', 'mono', (o.files || []).join(' ')), h('span', 'muted', ago(a.told.created_at) + ' ago, via ' + o.via)));
    }
    for (const j of a.inLane) {
      card.append(h('div', 'kv', h('span', 'k', 'Lane'), h('span', 'mono', j.id), stateChip(j.state), h('span', 'muted', 'for ' + ago(j.times.submitted))));
    }
    if (!a.leases.length && !a.wait && !a.inLane.length) {
      const lastJob = a.done[a.done.length - 1];
      card.append(h('p', 'goal muted', lastJob ? 'Holds nothing. Last job ' + lastJob.id + ' ' + lastJob.state + '.' : 'Holds nothing.'));
    }
    return card;
  }
  function leaseBlock(l, m) {
    const box = h('div', 'lease');
    const until = l.status === 'frozen' ? 'frozen while it lands' : 'until ' + clock(l.expires_at);
    box.append(h('div', 'lease-line', h('span', 'id', l.id), modeChip(l), l.status === 'frozen' ? chip('run', 'frozen') : null, h('span', 'muted', until)));
    box.append(h('ul', 'paths', l.paths ? l.paths.map((p) => h('li', '', p)) : [], (l.new_paths || []).map((p) => h('li', '', p + '  (new)'))));
    const others = (D().overlaps[l.id] || []).map((id) => m.leaseById.get(id)).filter(Boolean);
    if (others.length) {
      const allShared = l.shared && others.every((o) => o.shared);
      const ov = h('div', 'overlap' + (allShared ? '' : ' block'));
      ov.append(h('span', 'why', allShared ? 'Also in these files. Both leases are shared: they work at once and a real conflict is caught at landing.' : 'Also in these files, and one lease is exclusive.'));
      for (const o of others) {
        ov.append(h('div', 'overlap-line', chip('agent', o.agent), h('span', 'mono muted', o.id), modeChip(o), o.goal ? h('span', '', o.goal) : null));
      }
      box.append(ov);
    }
    const waiting = m.board.waits.filter((w) => (w.blockers || []).some((b) => b.lease_id === l.id));
    if (waiting.length) {
      const wv = h('div', 'overlap block');
      wv.append(h('span', 'why', 'Waiting on this lease:'));
      for (const w of waiting) wv.append(h('div', 'overlap-line', chip('agent', w.agent), chip('warn', 'ticket ' + w.ticket), realTime(w.since) ? h('span', 'muted', 'for ' + ago(w.since)) : null));
      box.append(wv);
    }
    return box;
  }
  function waitBlock(w) {
    const box = h('div', 'wait');
    box.append(h('div', 'kv', h('span', 'k', 'Waiting'), 'ticket ' + w.ticket, realTime(w.since) ? h('span', 'muted', 'for ' + ago(w.since)) : null, w.victim ? chip('bad', 'chosen to break a deadlock') : null));
    box.append(h('ul', 'paths', w.patterns.map((p) => h('li', '', p))));
    for (const b of w.blockers || []) {
      box.append(h('div', 'kv', h('span', 'k', 'Held by'), chip('agent', b.agent), h('span', 'mono muted', b.lease_id), b.status === 'frozen' ? 'until its landing resolves' : realTime(b.free_at) ? 'until ' + clock(b.free_at) : ''));
    }
    for (const t of w.ahead || []) box.append(h('div', 'kv', h('span', 'k', 'Ahead'), chip('agent', t.agent), 'ticket ' + t.ticket));
    return box;
  }

  // ---- files
  function renderFiles() {
    const files = D().files || [];
    paint('files', JSON.stringify(files), () => {
      if (!files.length) return empty('No live leases. When an agent takes files, they show here.');
      const tbody = h('tbody', '');
      for (const f of files) {
        const tr = h('tr', f.contended ? 'contended' : '');
        const holders = h('div', 'chips', f.holders.map((x) => h('span', 'chips', chip('agent', x.agent), modeChip(x), x.status === 'frozen' ? chip('run', 'frozen') : null)));
        const waiting = h('div', 'chips', (f.waiting || []).map((x) => h('span', 'chips', chip('agent', x.agent), chip('warn', 'waiting, ticket ' + x.ticket))));
        tr.append(h('td', 'path', f.pattern), h('td', 'num', f.contended ? chip('shared', f.agents + ' agents') : '1 agent'), h('td', '', f.holders.length ? holders : h('span', 'muted', '-')), h('td', '', (f.waiting || []).length ? waiting : h('span', 'muted', '-')));
        tbody.append(tr);
      }
      const head = h('thead', '', h('tr', '', h('th', '', 'Path or pattern'), h('th', '', 'Agents'), h('th', '', 'Held by'), h('th', '', 'Waiting')));
      return h('div', 'table-wrap', h('table', '', head, tbody));
    });
  }

  // ---- lane
  function track(state) {
    const idx = state === 'needs_human' ? 3 : state === 'rejected' ? -1 : STAGES.indexOf(state);
    const t = h('span', 'track' + (state === 'rejected' ? ' bad' : state === 'needs_human' ? ' warn' : ''));
    attr(t, { 'aria-hidden': 'true' });
    STAGES.forEach((_, i) => t.append(h('i', i < idx ? 'done' : i === idx ? (state === 'landed' ? 'done' : 'now') : '')));
    return t;
  }
  function goalOf(j, m) {
    const l = m.leaseById.get(j.lease_id);
    if (l && l.goal) return l.goal;
    for (const e of S.events.values()) {
      const p = e.payload || {};
      if ((e.type === 'lease_granted' || e.type === 'lease_extended') && p.lease && p.lease.id === j.lease_id) return p.lease.goal;
      if (e.type === 'job_landed' && p.job === j.id && p.digest && p.digest.goal) return p.digest.goal.text;
    }
    return '';
  }
  function jobRow(j, pos, m) {
    const li = h('li', 'job');
    const d = h('details', '');
    d.dataset.key = 'job-' + j.id;
    const end = realTime(j.times.done) ? Date.parse(j.times.done) : nowMs();
    const took = dur(end - Date.parse(j.times.submitted));
    const goal = goalOf(j, m);
    const sum = h('summary', '', h('span', 'pos', pos), h('span', 'jid', j.id), h('span', 'who', h('span', 'mono', j.agent), goal ? h('span', 'goal-s', goal) : null),
      h('span', 'chips', stateChip(j.state), track(j.state)), h('span', 'age', (j.state === 'landed' || j.state === 'rejected' ? 'took ' : 'for ') + took));
    attr(sum, { 'aria-label': j.id + ' ' + j.agent + ' ' + j.state });
    d.append(sum, jobBody(j));
    li.append(d);
    return li;
  }
  function jobBody(j) {
    const b = h('div', 'job-body');
    b.append(h('div', 'kv', h('span', 'k', 'Lease'), h('span', 'mono', j.lease_id), h('span', 'k', 'Candidate'), h('span', 'mono', short(j.candidate)),
      j.rebased ? [h('span', 'k', 'Verified'), h('span', 'mono', short(j.rebased))] : null,
      j.new && j.state === 'landed' ? [h('span', 'k', 'Landed as'), h('span', 'mono', short(j.new))] : null,
      j.attempt ? [h('span', 'k', 'Attempt'), String(j.attempt)] : null,
      j.verify_seconds ? [h('span', 'k', 'Verify'), Math.round(j.verify_seconds) + ' s'] : null));
    if (j.speculative_on && j.speculative_on.length) b.append(h('div', 'kv', h('span', 'k', 'Built on'), j.speculative_on.join(', '), h('span', 'muted', '(lands after them)')));
    if (j.paths && j.paths.length) b.append(h('div', '', h('p', 'sub', 'Files'), h('ul', 'paths', j.paths.map((p) => h('li', '', p)))));
    if (j.verdict) {
      const v = j.verdict;
      const parked = v.verdict === 'needs_human' || j.state === 'needs_human';
      const box = h('div', v.verdict === 'pass' && !parked ? '' : 'reason' + (parked ? ' park' : ''));
      box.append(h('div', 'kv', h('span', 'k', 'Verdict'), chip(v.verdict === 'pass' ? 'ok' : v.verdict === 'needs_human' ? 'warn' : 'bad', v.verdict.replace('_', ' ')), (v.codes || []).join(', ')));
      if (v.summary && v.verdict !== 'pass') box.append(h('pre', 'msg', v.summary));
      b.append(box);
    }
    if (j.flaky && j.flaky.length) b.append(h('div', 'kv', h('span', 'k', 'Flaky'), j.flaky.join(', ')));
    if (j.failing) b.append(h('div', 'reason park', h('h4', '', 'Retrying ' + j.failing.step), h('pre', 'msg', j.failing.error)));
    if (j.rejection) b.append(rejection(j.rejection));
    return b;
  }
  function rejection(r) {
    const box = h('div', 'reason');
    box.append(h('h4', '', 'Rejected: ' + r.reason.replace(/_/g, ' ')));
    if (r.message) box.append(h('pre', 'msg', r.message));
    if (r.tests && r.tests.length) {
      box.append(h('p', 'sub', 'Failing tests'), h('ul', '', r.tests.map((t) => h('li', '', h('code', '', t.id), t.message ? h('pre', 'msg', t.message) : null))));
    }
    if (r.conflicts && r.conflicts.length) {
      box.append(h('p', 'sub', 'Conflicts: what landed on each file since this change began'));
      box.append(h('ul', '', r.conflicts.map((c) => h('li', '', h('code', '', c.path), c.job ? [' by ', h('span', 'mono', c.job), ' from ', h('span', 'mono', c.agent), c.goal ? ' (' + c.goal + ')' : ''] : c.sha ? [' by commit ', h('span', 'mono', short(c.sha))] : ''))));
    } else if (r.paths && r.paths.length) {
      box.append(h('p', 'sub', 'Files'), h('ul', '', r.paths.map((p) => h('li', '', h('code', '', p)))));
    }
    if (r.retry) box.append(h('p', 'muted', r.retry === 'retried' ? 'A test failed, ran again and failed again.' : 'Every reason was static, so it was not run again.'));
    return box;
  }
  function renderLane(m) {
    const lane = m.queue.lane || [];
    const finished = m.jobs.filter((j) => j.state === 'landed' || j.state === 'rejected').slice().reverse();
    const sig = JSON.stringify([lane, finished.map((j) => [j.id, j.state]), m.queue.paused, m.queue.trunk_moved, m.queue.draining, Math.floor(nowMs() / 5000)]);
    paint('lane', sig, () => {
      const out = [];
      if (m.queue.paused) out.push(h('p', 'flag', 'The lane is paused: nothing lands until `fleet queue resume`.'));
      if (m.queue.trunk_moved) out.push(h('p', 'flag', 'Trunk moved outside fleet: the lane waits for `fleet queue resume --accept-trunk`.'));
      const a = h('section', 'lane-block', h('h3', 'lane-title', 'In the lane', h('span', 'count', String(lane.length))));
      a.append(lane.length ? h('ol', 'jobs', lane.map((j, i) => jobRow(j, i === 0 ? 'head' : '#' + (i + 1), m))) : empty('The lane is empty. A job appears here when an agent submits a change.'));
      out.push(a);
      const b = h('section', 'lane-block', h('h3', 'lane-title', 'Finished, newest first', h('span', 'count', String(finished.length))));
      b.append(finished.length ? h('ol', 'jobs', finished.slice(0, 200).map((j) => jobRow(j, '', m))) : empty('Nothing has landed or been rejected yet.'));
      out.push(b);
      return out;
    });
  }

  // ---- timeline
  function evClass(type) {
    if (type === 'job_landed' || type === 'lease_granted') return 'good';
    if (type === 'job_rejected' || type === 'lease_denied' || type === 'lease_evicted' || type === 'agent_revoked') return 'bad';
    if (type === 'overlap_warned' || type === 'edit_warned') return 'warn';
    if (type.startsWith('job_')) return 'job';
    if (type.startsWith('lease_') || type.startsWith('wait_')) return 'lease';
    return '';
  }
  function describe(e) {
    const p = e.payload || {};
    const L = p.lease;
    switch (e.type) {
      case 'lease_granted': case 'lease_extended':
        if (!L) return [''];
        return [L.id, ' ', L.shared ? 'shared' : 'exclusive', ' on ', (L.paths || []).concat(L.new_paths || []).join(' '), L.goal ? ' for "' + L.goal + '"' : ''];
      case 'lease_renewed': return ['renewed ', (p.lease_ids || []).join(' ')];
      case 'lease_released': case 'lease_frozen': case 'lease_unfrozen': case 'lease_expired': return [p.lease_id || ''];
      case 'lease_denied': return [p.denial ? p.denial.reason + ': ' + (p.denial.paths || []).join(' ') : ''];
      case 'wait_started': return ['ticket ', p.ticket, ' on ', (p.patterns || []).join(' ')];
      case 'wait_ended': return [p.reason || ''];
      case 'workspace_created': case 'workspace_destroyed': return [p.workspace ? p.workspace.name : ''];
      case 'job_submitted': return [p.job, ' under ', p.lease_id, ', candidate ', short(p.candidate)];
      case 'job_rebased': return [p.job, ' onto ', short(p.base), p.trunk_moved ? ' (trunk moved)' : ''];
      case 'job_verify_started': return [p.job, ' attempt ', p.attempt];
      case 'job_verify_result': return [p.job, ' ', p.verdict ? p.verdict.verdict : ''];
      case 'job_landed': return [p.job, ' landed', p.digest ? ' as ' + short(p.digest.sha) : ''];
      case 'job_rejected': return [p.job, ' ', p.rejection ? p.rejection.reason : ''];
      case 'edit_warned': return [p.warned ? 'outside its lease: ' + ((p.warned.paths || []).join(' ')) : 'outside its lease'];
      case 'overlap_warned': {
        const o = p.overlap || {};
        return ['told its work and ', o.other || '?', o.landed ? "'s landed change (" + (o.job || '') + ')' : (o.job ? "'s (" + o.job + ' in the lane)' : "'s"), ' do not merge in ', (o.files || []).join(' '), ' (via ', o.via || '?', ')'];
      }
      default: return [p.job || p.lease_id || ''];
    }
  }
  function eventJob(e) { return (e.payload && e.payload.job) || ''; }
  function syncSelect(sel, values, allLabel) {
    const cur = sel.value;
    const want = [''].concat(values);
    const have = [...sel.options].map((o) => o.value);
    if (JSON.stringify(want) !== JSON.stringify(have)) {
      sel.replaceChildren(...want.map((v) => { const o = h('option', '', v || allLabel); o.value = v; return o; }));
      sel.value = want.includes(cur) ? cur : '';
    }
  }
  function renderTimeline() {
    const evs = [...S.events.values()].sort((a, b) => b.id - a.id);
    const agents = [...new Set(evs.map(eventAgent).filter(Boolean))].sort();
    const jobs = [...new Set(evs.map(eventJob).filter(Boolean))].sort((a, b) => Number(a.slice(1)) - Number(b.slice(1)));
    const types = [...new Set(evs.map((e) => e.type))].sort();
    syncSelect($('f-agent'), agents, 'All agents');
    syncSelect($('f-job'), jobs, 'All jobs');
    syncSelect($('f-type'), types, 'All types');
    const fa = $('f-agent').value, fj = $('f-job').value, ft = $('f-type').value, renew = $('f-renew').checked;
    const shown = evs.filter((e) => (!fa || eventAgent(e) === fa) && (!fj || eventJob(e) === fj) && (!ft || e.type === ft) && (renew || ft === 'lease_renewed' || e.type !== 'lease_renewed'));
    $('n-timeline').textContent = S.events.size || '';
    paint('timeline', JSON.stringify([S.minId, S.maxId, fa, fj, ft, renew]), () => {
      const out = [];
      if (!shown.length) out.push(empty(S.events.size ? 'No event matches these filters.' : 'The log is empty.'));
      else {
        out.push(h('ol', 'events', shown.slice(0, 1000).map((e) => {
          const d = h('details', 'ev');
          d.dataset.key = 'ev-' + e.id;
          const who = e.actor;
          d.append(h('summary', '', h('span', 't', clock(e.created_at)), h('span', 'n', '#' + e.id), h('span', 'ty ' + evClass(e.type), e.type), h('span', 'd', h('span', 'actor', who), describe(e))));
          const pre = h('pre', '');
          pre.textContent = JSON.stringify(e, null, 2);
          d.append(pre);
          return h('li', '', d);
        })));
      }
      const more = h('div', 'more');
      if (S.minId > 1) {
        const btn = h('button', 'btn', 'Load earlier events (before #' + S.minId + ')');
        btn.type = 'button';
        btn.dataset.key = 'more';
        btn.addEventListener('click', () => loadEarlier().catch(showError));
        more.append(btn);
      } else if (S.events.size) more.append(h('span', 'note', 'Start of the log.'));
      out.push(more);
      out.push(h('p', 'note', 'Showing ' + Math.min(shown.length, 1000) + ' of ' + S.events.size + ' loaded events. Open one to see it exactly as the log keeps it.'));
      return out;
    });
  }

  // ---- needs you
  function cmdLine(label, text) {
    const code = h('code', '', text);
    const btn = h('button', '', 'Copy');
    btn.type = 'button';
    btn.dataset.key = 'copy-' + text;
    attr(btn, { 'aria-label': 'Copy: ' + text });
    btn.addEventListener('click', () => {
      const done = () => { btn.textContent = 'Copied'; setTimeout(() => { btn.textContent = 'Copy'; }, 1500); };
      const fallback = () => { const r = document.createRange(); r.selectNodeContents(code); const s = getSelection(); s.removeAllRanges(); s.addRange(r); };
      if (navigator.clipboard) navigator.clipboard.writeText(text).then(done, fallback); else fallback();
    });
    return [h('span', 'cmd-label', label), h('div', 'cmd', code, btn)];
  }
  function renderNeeds(m) {
    paint('needs', JSON.stringify(m.needs.map((n) => [n.title, n.why, n.cmds])), () => {
      if (!m.needs.length) return empty('Nothing waits for you. Agents land on their own while the verifier passes them.');
      return h('div', 'needs', m.needs.map((n) => {
        const box = h('article', 'need' + (n.kind === 'info' ? ' info' : ''));
        box.append(h('h3', '', n.title), h('p', '', n.why));
        if (n.job && n.job.verdict && n.job.verdict.summary) box.append(h('pre', 'msg', n.job.verdict.summary));
        for (const [label, c] of n.cmds) box.append(...cmdLine(label, c));
        return box;
      }));
    });
  }

  // ---- header and frame
  function renderHeader() {
    const s = S.snap;
    $('repo').textContent = s.repo || '-';
    $('repo-label').textContent = s.mode === 'replay' ? 'Recorded run' : 'Repository';
    $('socket-row').hidden = s.mode === 'replay';
    $('socket').textContent = s.socket || '-';
    const conn = $('conn');
    conn.classList.remove('up', 'down', 'replay');
    if (s.mode === 'replay') { conn.classList.add('replay'); $('conn-text').textContent = 'Replay: ' + (s.replay ? s.replay.count : 0) + ' events'; }
    else if (s.up) { conn.classList.add('up'); $('conn-text').textContent = 'Live, updated ' + clock(Date.now()); }
    else { conn.classList.add('down'); $('conn-text').textContent = 'fleetd is not answering'; }
    const banner = $('banner');
    banner.hidden = !s.error;
    banner.textContent = (s.error || '') + (s.error && S.good ? ' Below is the fleet as fleetd last reported it, at ' + clock(S.goodAt) + '.' : '');
    document.title = (s.mode === 'replay' ? 'Replay' : 'fleet') + ' · ' + baseName(s.repo);
  }
  const baseName = (p) => String(p || '').replace(/\/+$/, '').split('/').slice(-2).join('/');
  function showError(err) {
    const conn = $('conn');
    conn.classList.remove('up', 'replay');
    conn.classList.add('down');
    $('conn-text').textContent = 'Console unreachable';
    const banner = $('banner');
    banner.hidden = false;
    banner.textContent = 'The console could not read its data: ' + (err && err.message ? err.message : err) + '. It keeps trying.';
  }
  function render() {
    if (!S.snap) return;
    renderHeader();
    const m = model();
    renderOverview(m);
    renderAgents(m);
    renderFiles();
    renderLane(m);
    renderTimeline();
    renderNeeds(m);
    if (S.replay) renderReplayPos();
  }

  // ---- tabs (hash routed, arrow keys move between them)
  function show(view, focus) {
    if (!VIEWS.includes(view)) view = 'agents';
    S.view = view;
    for (const v of VIEWS) {
      const tab = $('tab-' + v);
      const on = v === view;
      tab.setAttribute('aria-selected', on ? 'true' : 'false');
      tab.tabIndex = on ? 0 : -1;
      $('view-' + v).hidden = !on;
    }
    if (focus) $('tab-' + view).focus();
  }
  function setupTabs() {
    for (const v of VIEWS) $('tab-' + v).addEventListener('click', () => { history.replaceState(null, '', '#' + v); show(v); });
    $('views').addEventListener('keydown', (ev) => {
      const i = VIEWS.indexOf(S.view);
      let j = -1;
      if (ev.key === 'ArrowRight') j = (i + 1) % VIEWS.length;
      if (ev.key === 'ArrowLeft') j = (i + VIEWS.length - 1) % VIEWS.length;
      if (ev.key === 'Home') j = 0;
      if (ev.key === 'End') j = VIEWS.length - 1;
      if (j >= 0) { ev.preventDefault(); history.replaceState(null, '', '#' + VIEWS[j]); show(VIEWS[j], true); }
    });
    window.addEventListener('hashchange', () => show(location.hash.slice(1)));
    show(location.hash.slice(1));
    for (const id of ['f-agent', 'f-job', 'f-type', 'f-renew']) $(id).addEventListener('change', renderTimeline);
  }

  // ---- replay controls
  function setupReplay(pos) {
    S.replay = true;
    S.at = pos.at;
    $('replay').hidden = false;
    const scrub = $('rp-scrub');
    scrub.min = pos.first; scrub.max = pos.last; scrub.value = pos.at;
    let t = null;
    const go = (at) => {
      S.at = Math.min(pos.last, Math.max(pos.first, at));
      scrub.value = S.at;
      renderReplayPos();
      clearTimeout(t);
      t = setTimeout(() => refresh().catch(showError), 120);
    };
    scrub.addEventListener('input', () => go(Number(scrub.value)));
    $('rp-prev').addEventListener('click', () => go(S.at - 1));
    $('rp-next').addEventListener('click', () => go(S.at + 1));
    $('rp-start').addEventListener('click', () => go(pos.first));
    $('rp-end').addEventListener('click', () => go(pos.last));
    const play = $('rp-play');
    play.addEventListener('click', () => {
      if (S.playing) { clearInterval(S.playing); S.playing = null; play.textContent = 'Play'; play.setAttribute('aria-pressed', 'false'); return; }
      if (S.at >= pos.last) go(pos.first);
      play.textContent = 'Pause'; play.setAttribute('aria-pressed', 'true');
      S.playing = setInterval(() => {
        if (S.at >= pos.last) { play.click(); return; }
        go(S.at + 1);
      }, 400);
    });
    const hdr = document.querySelector('.top');
    const fit = () => document.documentElement.style.setProperty('--hdr', hdr.offsetHeight + 'px');
    fit();
    window.addEventListener('resize', fit);
  }
  function renderReplayPos() {
    const p = S.snap.replay;
    $('rp-pos').textContent = 'event ' + S.at + ' of ' + p.last;
    const ev = S.events.get(S.at);
    const t = ev ? ev.created_at : p.at_time;
    $('rp-time').textContent = clock(t) + ' · ' + dur(Date.parse(t) - Date.parse(p.first_time)) + ' into the run';
  }

  // ---- loop
  async function refresh() {
    await loadSnapshot();
    await loadEvents();
    S.lastOK = Date.now();
    render();
  }
  async function loop() {
    try { await refresh(); } catch (err) { showError(err); }
    if (!S.replay) setTimeout(loop, document.hidden ? POLL_MS * 5 : POLL_MS);
  }
  document.addEventListener('DOMContentLoaded', () => { setupTabs(); loop(); });
})();
