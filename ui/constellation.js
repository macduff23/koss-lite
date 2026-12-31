/* KOSS Constellation: interactive second-brain graph view.
 * Overrides the placeholder loadGraph/loadExplorer from index.html.
 * Reads /api/constellation and /api/knowledge/files.
 */
(() => {
  const $ = s => document.querySelector(s);
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const COLORS = {
    project: '#9fe8c8', folder: '#c6ef8f', document: '#ff79c6', code: '#8be9fd', script: '#f1fa8c',
    configuration: '#e4e7a8', source: '#ffb86c', file: '#cfc9e6',
    memory: '#ff79c6', service: '#8be9fd', task: '#a8e6cf', concept: '#f1fa8c',
  };
  const LABELS = {
    project: 'Projects', folder: 'Folders', source: 'Sources', document: 'Documents', code: 'Code',
    script: 'Scripts', configuration: 'Configs', file: 'Files', memory: 'Memories',
    service: 'Services', task: 'Tasks', concept: 'Concepts',
  };
  const color = t => COLORS[t] || '#bd93f9';
  const fmtSize = n => n >= 1048576 ? (n / 1048576).toFixed(1) + ' MB' : n >= 1024 ? (n / 1024).toFixed(1) + ' KB' : (n || 0) + ' B';

  const W = 1500, H = 950, CX = W / 2, CY = H / 2;
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));

  let graph = { nodes: [], edges: [], stats: {}, types: [] };
  let nodeById = new Map();
  let pos = new Map();
  let graphScale = 1;
  let spin3d = 0.45, tilt3d = 0.30;
  const FOCAL = 1150;
  let spinOn = true;
  let spinTimer = 0;
  let view = { x: 0, y: 0, k: 1 };
  let mode = 'global';
  let activeTypes = new Set();
  let selectedId = null;
  let hoverId = null;
  let searchTerm = '';
  let wired = false;
  let dragging = null;

  function nodeRadius(n) {
    const d = n.degree || 1;
    if (n.type === 'project') return 9 + Math.min(13, Math.sqrt(d) * 3.2);
    if (n.type === 'folder') return 5 + Math.min(11, Math.sqrt(d) * 2.8);
    if (n.type === 'source') return 8 + Math.min(10, Math.sqrt(d) * 2.4);
    if (n.type === 'memory') return 5 + Math.min(6, Math.sqrt(d) * 1.5);
    return 3 + Math.min(6, Math.sqrt(d) * 1.9);
  }

  const seed = i => {
    const v = Math.sin((i + 1) * 12.9898) * 43758.5453;
    return v - Math.floor(v) - 0.5;
  };

  function layout() {
    pos = new Map();
    graphScale = 0.72;
    const nodes = graph.nodes;
    if (!nodes.length) return;
    const parent = new Map();
    for (const e of graph.edges) if (e.relation === 'CONTAINS') parent.set(e.target, e.source);
    const isHub = n => n.type === 'folder' || n.type === 'project' || n.type === 'source';
    const EX = 540, EY = 450, EZ = 400, SC = 0.8;
    const hash01 = (str, salt) => {
      let h = (2166136261 ^ (salt || 0)) >>> 0;
      for (let i = 0; i < str.length; i++) { h ^= str.charCodeAt(i); h = Math.imul(h, 16777619); }
      h ^= h >>> 13; h = Math.imul(h, 0x5bd1e995); h ^= h >>> 15;
      return (h >>> 0) / 4294967296;
    };
    const unit = (x, y, z) => { const l = Math.sqrt(x * x + y * y + z * z) || 1; return [x / l, y / l, z / l]; };
    const fibDir = (i, total) => {
      const y = 1 - ((i + 0.5) * 2) / Math.max(1, total);
      const r = Math.sqrt(Math.max(0, 1 - y * y));
      const a = i * 2.399963229728653;
      return [Math.cos(a) * r, y, Math.sin(a) * r];
    };
    const frame = d => {
      const up = Math.abs(d[1]) < 0.9 ? [0, 1, 0] : [1, 0, 0];
      const bx = unit(d[1] * up[2] - d[2] * up[1], d[2] * up[0] - d[0] * up[2], d[0] * up[1] - d[1] * up[0]);
      const by = unit(d[1] * bx[2] - d[2] * bx[1], d[2] * bx[0] - d[0] * bx[2], d[0] * bx[1] - d[1] * bx[0]);
      return [bx, by];
    };
    const put = (n, x, y, z) => pos.set(n.id, { x: x * SC, y: y * SC, z: z * SC });
    const putDir = (n, d, rad, jitter) => {
      const j = jitter || 0;
      put(n, d[0] * EX * rad + (hash01(n.id, 31) - 0.5) * j,
             d[1] * EY * rad + (hash01(n.id, 37) - 0.5) * j,
             d[2] * EZ * rad + (hash01(n.id, 41) - 0.5) * j);
    };

    // Hubs (sources, projects, folders) sit on a 3D ellipsoid shell.
    const hubs = nodes.filter(isHub);
    const sources = hubs.filter(n => n.type === 'source').sort((a, b) => (b.degree || 0) - (a.degree || 0));
    const mainRoot = sources[0] || null;
    const loose = nodes.filter(n => !isHub(n) && n.group !== 'knowledge');
    let fixture = 0;
    const fibTotal = hubs.length + loose.length + 1;
    hubs.forEach(n => {
      if (n === mainRoot) { put(n, 0, 0, 0); return; }
      putDir(n, fibDir(fixture++, fibTotal), 0.72 + 0.30 * hash01(n.id, 5), 0);
    });

    const hubOf = n => {
      let cur = n.id, guard = 0;
      while (parent.has(cur) && guard++ < 40) {
        cur = parent.get(cur);
        const p = nodeById.get(cur);
        if (p && isHub(p)) return p.id;
      }
      return mainRoot ? mainRoot.id : null;
    };
    const byHub = new Map();
    for (const n of nodes) {
      if (isHub(n) || n.group !== 'knowledge') continue;
      const hid = hubOf(n);
      if (!hid || !pos.has(hid)) { loose.push(n); continue; }
      if (!byHub.has(hid)) byHub.set(hid, []);
      byHub.get(hid).push(n);
    }

    const TYPE_DIR = {
      document: unit(-0.34, 0.50, 0.80),
      code: unit(0.84, 0.16, 0.30),
      script: unit(0.28, -0.70, 0.55),
      configuration: unit(-0.72, -0.10, 0.62),
      file: unit(0.05, -0.22, -0.98),
    };
    byHub.forEach((arr, hid) => {
      if (arr.length > 40) {
        // Flat folder (SORT root): split each type into constellation lobes on the sphere.
        const types = {};
        for (const n of arr) { (types[n.type] = types[n.type] || []).push(n); }
        for (const t of Object.keys(types)) {
          const list = types[t];
          const base = TYPE_DIR[t] || unit(hash01(t, 3) - 0.5, hash01(t, 7) - 0.5, hash01(t, 11) - 0.5);
          const [bx, by] = frame(base);
          const lobes = Math.max(1, Math.ceil(list.length / 85));
          list.forEach((n, idx) => {
            const li = idx % lobes;
            const j = Math.floor(idx / lobes);
            const k = Math.ceil((list.length - li) / lobes);
            const lc = li * 2.399963229728653 + 0.7;
            const sub = lobes > 1
              ? unit(base[0] + (bx[0] * Math.cos(lc) + by[0] * Math.sin(lc)) * 0.62,
                     base[1] + (bx[1] * Math.cos(lc) + by[1] * Math.sin(lc)) * 0.62,
                     base[2] + (bx[2] * Math.cos(lc) + by[2] * Math.sin(lc)) * 0.62)
              : base;
            const [sx, sy] = frame(sub);
            const spread = lobes > 1 ? 0.56 : 0.82;
            const cone = Math.sqrt((j + 0.5) / Math.max(1, k)) * spread;
            const ang = j * 2.399963229728653 + hash01(n.id, 23) * 1.4;
            const dir = unit(
              sub[0] * Math.cos(cone) + (sx[0] * Math.cos(ang) + sy[0] * Math.sin(ang)) * Math.sin(cone),
              sub[1] * Math.cos(cone) + (sx[1] * Math.cos(ang) + sy[1] * Math.sin(ang)) * Math.sin(cone),
              sub[2] * Math.cos(cone) + (sx[2] * Math.cos(ang) + sy[2] * Math.sin(ang)) * Math.sin(cone)
            );
            putDir(n, dir, 0.62 + 0.52 * hash01(n.id, 29), 7);
          });
        }
        return;
      }
      // Normal folder/project: small 3D cluster around its hub.
      const hp = pos.get(hid);
      arr.forEach(n => {
        const dir = unit(hash01(n.id, 13) * 2 - 1, hash01(n.id, 17) * 2 - 1, hash01(n.id, 19) * 2 - 1);
        const off = (34 + 78 * Math.cbrt(hash01(n.id, 43))) * SC;
        pos.set(n.id, { x: hp.x + dir[0] * off, y: hp.y + dir[1] * off, z: hp.z + dir[2] * off });
      });
    });

    loose.forEach(n => {
      if (n.type === 'memory') { putDir(n, unit(0.03, 0.32, 0.95), 1.02, 0); return; }
      putDir(n, fibDir(fixture++, fibTotal), 0.86 + 0.20 * hash01(n.id, 47), 0);
    });
    nodes.forEach((n, i) => { if (!pos.has(n.id)) putDir(n, fibDir(i, nodes.length), 0.9, 4); });
  }

  function visibleSet() {
    let vis = new Set(graph.nodes.map(n => n.id));
    if (activeTypes.size) vis = new Set([...vis].filter(id => activeTypes.has(nodeById.get(id).type)));
    if (searchTerm) {
      const t = searchTerm.toLowerCase();
      vis = new Set([...vis].filter(id => {
        const n = nodeById.get(id);
        const hay = [n.label, n.description, n.type, LABELS[n.type] || '', (n.meta && n.meta.project) || ''].join(' ').toLowerCase();
        return hay.includes(t);
      }));
    }
    if (mode === 'local' && selectedId) {
      const local = new Set([selectedId]);
      graph.edges.forEach(e => {
        if (e.source === selectedId) local.add(e.target);
        if (e.target === selectedId) local.add(e.source);
      });
      vis = new Set([...vis].filter(id => local.has(id)));
    }
    return vis;
  }

  function renderStats() {
    const s = graph.stats || {};
    const cards = [
      ['Entities', s.entities, 'purple'], ['Connections', s.connections, 'cyan'],
      ['Indexed files', s.files, 'mint'], ['Projects', s.projects, 'yellow'],
      ['Memories', s.memories, 'pink'], ['Agents', s.agents, ''],
    ];
    const el = $('#conststats');
    if (el) el.innerHTML = cards.map(([label, val, cls]) =>
      `<div class="const-stat ${cls}"><small>${label}</small><strong>${val ?? 0}</strong></div>`).join('');
    const sum = $('#gsummary');
    if (sum) sum.textContent = `${s.entities ?? 0} entities · ${s.connections ?? 0} connections`;
    const tl = $('#gtypelist');
    if (tl) {
      tl.innerHTML = (graph.types || []).map(t => {
        const c = color(t.type);
        const on = activeTypes.size === 0 || activeTypes.has(t.type);
        return `<button class="type-chip ${on ? '' : 'off'} ${activeTypes.has(t.type) ? 'active' : ''}" data-type="${esc(t.type)}" title="${esc(LABELS[t.type] || t.type)}"><i style="background:${c}"></i>${esc(LABELS[t.type] || t.type)} ${t.count}</button>`;
      }).join('');
      tl.querySelectorAll('[data-type]').forEach(btn => btn.onclick = () => {
        const t = btn.dataset.type;
        if (activeTypes.has(t)) activeTypes.delete(t); else activeTypes.add(t);
        draw();
      });
    }
  }

  function renderDetail() {
    const el = $('#ginfo');
    if (!el) return;
    if (!selectedId || !nodeById.has(selectedId)) { el.classList.remove('show'); el.innerHTML = ''; return; }
    const n = nodeById.get(selectedId);
    const links = graph.edges.filter(e => e.source === n.id || e.target === n.id);
    const metaBits = [];
    if (n.meta && n.meta.project) metaBits.push(`<span class="pill">${esc(n.meta.project)}</span>`);
    if (n.meta && n.meta.category) metaBits.push(`<span class="pill">${esc(n.meta.category)}</span>`);
    if (n.meta && n.meta.author) metaBits.push(`<span class="pill">${esc(n.meta.author)}</span>`);
    metaBits.push(`<span class="pill">${esc(LABELS[n.type] || n.type)}</span>`);
    const conn = links.map(e => {
      const otherId = e.source === n.id ? e.target : e.source;
      const o = nodeById.get(otherId);
      if (!o) return '';
      return `<button data-goto="${esc(o.id)}"><i style="background:${color(o.type)}"></i><em>${esc(e.relation)}</em><span>${esc(o.label)}</span></button>`;
    }).join('');
    el.innerHTML = `<button class="x" id="ginfoclose" title="Close">×</button>
      <h3><i style="width:9px;height:9px;border-radius:50%;background:${color(n.type)};display:inline-block"></i>${esc(n.label)}</h3>
      <div class="meta">${metaBits.join('')}</div>
      ${n.description ? `<p class="desc">${esc(n.description)}</p>` : ''}
      ${(n.id.startsWith('file:') && n.meta && n.meta.root && n.meta.path) ? `<button class="ask-chip" id="ginfoopenfile" data-open-root="${esc(n.meta.root)}" data-open-path="${esc(n.meta.path)}">Open file (read-only)</button>` : ''}
      <div class="muted" style="font-size:11px">${links.length} connection${links.length === 1 ? '' : 's'}</div>
      <div class="conn">${conn || '<span class="muted">No connections yet.</span>'}</div>`;
    el.classList.add('show');
    const close = $('#ginfoclose');
    if (close) close.onclick = () => { selectedId = null; renderDetail(); draw(); };
    const openFile = $('#ginfoopenfile');
    if (openFile) openFile.onclick = ev => {
      ev.stopPropagation();
      if (window.openKossFile) window.openKossFile(openFile.dataset.openRoot, openFile.dataset.openPath);
    };
    el.querySelectorAll('[data-goto]').forEach(b => b.onclick = () => selectNode(b.dataset.goto));
  }

  function selectNode(id) {
    selectedId = id;
    if (mode === 'local') draw();
    renderDetail();
    applyHighlight();
    if (id && nodeById.has(id)) {
      // recentre a local view or a zoomed view on the node
      if (mode === 'local' || view.k > 1.15 || searchTerm) {
        const p = pos.get(id);
        if (p) {
          const pr = projectPos(p);
          view.x = CX - pr.x * view.k;
          view.y = CY - pr.y * view.k;
          applyTransform();
        }
      }
    }
  }

  function applyTransform() {
    const root = $('#gviewport');
    if (root) root.setAttribute('transform', `translate(${view.x.toFixed(2)} ${view.y.toFixed(2)}) scale(${view.k.toFixed(3)})`);
  }

  function applyHighlight() {
    const svg = $('#graph');
    if (!svg) return;
    const focus = hoverId || selectedId;
    const neighbors = new Set();
    if (focus) graph.edges.forEach(e => {
      if (e.source === focus) neighbors.add(e.target);
      if (e.target === focus) neighbors.add(e.source);
    });
    svg.querySelectorAll('[data-node]').forEach(el => {
      const id = el.dataset.node;
      el.classList.toggle('dim', !!focus && id !== focus && !neighbors.has(id));
    });
    svg.querySelectorAll('[data-edge]').forEach(el => {
      const on = !focus || el.dataset.src === focus || el.dataset.dst === focus;
      el.classList.toggle('dim', !on);
      el.setAttribute('stroke-opacity', on && focus ? '0.78' : (el.dataset.op || '0.1'));
    });
  }

  function projectPos(p) {
    const dx = p.x, dy = p.y, z = p.z || 0;
    const cs = Math.cos(spin3d), ss = Math.sin(spin3d);
    const x1 = dx * cs + z * ss;
    const z1 = -dx * ss + z * cs;
    const ct = Math.cos(tilt3d), st = Math.sin(tilt3d);
    const y1 = dy * ct - z1 * st;
    const z2 = dy * st + z1 * ct;
    const persp = FOCAL / (FOCAL - z2);
    return { x: CX + x1 * persp, y: CY + y1 * persp, persp, depth: z2 };
  }

  function edgeOpacity(pa, pb, rel) {
    const dx = pb.x - pa.x, dy = pb.y - pa.y;
    const len = Math.sqrt(dx * dx + dy * dy);
    const depthFade = clamp((pa.persp + pb.persp) / 2, 0.78, 1.28);
    if (rel === 'ABOUT') return 0.34 * depthFade;
    return clamp(0.22 - len / 3600, 0.035, 0.22) * depthFade;
  }

  function nodeOpacity(pr) {
    return clamp(0.34 + (pr.persp - 0.76) * 1.15, 0.3, 1);
  }

  function reproject() {
    const svg = $('#graph');
    if (!svg) return;
    svg.querySelectorAll('[data-edge]').forEach(el => {
      const a = pos.get(el.dataset.src), b = pos.get(el.dataset.dst);
      if (!a || !b) return;
      const pa = projectPos(a), pb = projectPos(b);
      el.setAttribute('x1', pa.x.toFixed(1));
      el.setAttribute('y1', pa.y.toFixed(1));
      el.setAttribute('x2', pb.x.toFixed(1));
      el.setAttribute('y2', pb.y.toFixed(1));
      const op = edgeOpacity(pa, pb, el.dataset.rel || '').toFixed(3);
      el.dataset.op = op;
      if (!el.classList.contains('dim')) el.setAttribute('stroke-opacity', op);
    });
    svg.querySelectorAll('[data-node]').forEach(el => {
      const n = nodeById.get(el.dataset.node), p = pos.get(el.dataset.node);
      if (!n || !p) return;
      const pr = projectPos(p);
      el.setAttribute('transform', `translate(${pr.x.toFixed(1)} ${pr.y.toFixed(1)})`);
      const r = nodeRadius(n) * graphScale * pr.persp;
      const circles = el.querySelectorAll('circle');
      if (circles[0]) circles[0].setAttribute('r', (r + 6).toFixed(1));
      if (circles[1]) {
        circles[1].setAttribute('r', r.toFixed(1));
        circles[1].setAttribute('stroke-width', (r > 5 ? 1.3 : 0.7).toFixed(1));
      }
      const label = el.querySelector('text');
      if (label) label.setAttribute('y', (r + 15).toFixed(1));
      el.style.opacity = nodeOpacity(pr).toFixed(2);
    });
  }

  function draw() {
    const svg = $('#graph');
    if (!svg) return;
    if (!wired) wireEvents();
    const vis = visibleSet();
    const edgesSvg = [];
    for (const e of graph.edges) {
      if (!vis.has(e.source) || !vis.has(e.target)) continue;
      const a = pos.get(e.source), b = pos.get(e.target);
      if (!a || !b) continue;
      const pa = projectPos(a), pb = projectPos(b);
      const isMem = e.relation === 'ABOUT';
      const op = edgeOpacity(pa, pb, e.relation).toFixed(3);
      edgesSvg.push(`<line data-edge="1" data-src="${esc(e.source)}" data-dst="${esc(e.target)}" data-rel="${esc(e.relation)}" data-op="${op}" x1="${pa.x.toFixed(1)}" y1="${pa.y.toFixed(1)}" x2="${pb.x.toFixed(1)}" y2="${pb.y.toFixed(1)}" stroke="${isMem ? '#ff79c6' : '#a49dc0'}" stroke-opacity="${op}" stroke-width="${isMem ? 1.1 : 0.8}" stroke-dasharray="${isMem ? '4 4' : ''}"/>`);
    }
    const ordered = graph.nodes
      .filter(n => vis.has(n.id) && pos.has(n.id))
      .map(n => ({ n, pr: projectPos(pos.get(n.id)) }))
      .sort((a, b) => a.pr.depth - b.pr.depth);
    const nodesSvg = [];
    for (const { n, pr } of ordered) {
      const c = color(n.type);
      const r = nodeRadius(n) * graphScale * pr.persp;
      const isHub = n.type === 'project' || n.type === 'source' || n.type === 'folder';
      const showLabel = n.type === 'project' || n.type === 'source' || n.type === 'memory' || (n.type === 'folder' && r >= 6.2) || graph.nodes.length <= 90 || n.id === selectedId || n.id === hoverId;
      const label = n.label.length > 24 ? n.label.slice(0, 23) + '…' : n.label;
      const op = nodeOpacity(pr).toFixed(2);
      const glow = isHub ? 0.2 : 0.14;
      nodesSvg.push(`<g data-node="${esc(n.id)}" transform="translate(${pr.x.toFixed(1)} ${pr.y.toFixed(1)})" style="opacity:${op}">
        <title>${esc(n.label)} — ${esc(LABELS[n.type] || n.type)}${n.description ? ' · ' + esc(String(n.description).slice(0, 180)) : ''}</title>
        <circle r="${(r + (isHub ? 7 : 5)).toFixed(1)}" fill="${c}" opacity="${glow}"/>
        <circle r="${r.toFixed(1)}" fill="${c}" stroke="#171520" stroke-width="${r > 5 ? 1.3 : 0.7}" stroke-opacity="0.85"/>
        ${showLabel ? `<text y="${(r + 15).toFixed(1)}" text-anchor="middle" font-size="11" fill="#f8f8f2" stroke="#171520" stroke-width="3" paint-order="stroke" style="pointer-events:none">${esc(label)}</text>` : ''}
      </g>`);
    }
    svg.innerHTML = `<defs>
        <filter id="glow" x="-60%" y="-60%" width="220%" height="220%"><feGaussianBlur stdDeviation="4" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter>
      </defs>
      <g id="gviewport" transform="translate(${view.x.toFixed(2)} ${view.y.toFixed(2)}) scale(${view.k.toFixed(3)})">
        <g id="gedges">${edgesSvg.join('')}</g>
        <g id="gnodes">${nodesSvg.join('')}</g>
      </g>`;
    svg.querySelectorAll('[data-node]').forEach(el => {
      el.addEventListener('pointerenter', () => { hoverId = el.dataset.node; applyHighlight(); });
      el.addEventListener('pointerleave', () => { if (hoverId === el.dataset.node) { hoverId = null; applyHighlight(); } });
      el.addEventListener('click', ev => { ev.stopPropagation(); selectNode(el.dataset.node); });
    });
    applyHighlight();
  }

  function tickSpin() {
    if (!spinOn || dragging) return;
    spin3d += 0.00017 * 45;
    reproject();
  }

  function startSpin() {
    if (!spinOn || spinTimer) return;
    spinTimer = setInterval(tickSpin, 45);
  }

  function stopSpin() {
    if (spinTimer) { clearInterval(spinTimer); spinTimer = 0; }
  }

  function svgPoint(evt) {
    const svg = $('#graph');
    const pt = svg.createSVGPoint();
    pt.x = evt.clientX; pt.y = evt.clientY;
    return pt.matrixTransform(svg.getScreenCTM().inverse());
  }

  function wireEvents() {
    const svg = $('#graph');
    if (!svg || wired) return;
    wired = true;
    svg.addEventListener('wheel', evt => {
      evt.preventDefault();
      const p = svgPoint(evt);
      const factor = evt.deltaY < 0 ? 1.12 : 1 / 1.12;
      const k2 = clamp(view.k * factor, 0.4, 3.2);
      const wx = (p.x - view.x) / view.k, wy = (p.y - view.y) / view.k;
      view.k = k2;
      view.x = p.x - wx * k2;
      view.y = p.y - wy * k2;
      applyTransform();
    }, { passive: false });
    svg.addEventListener('contextmenu', evt => evt.preventDefault());
    svg.addEventListener('pointerdown', evt => {
      if (evt.target.closest('[data-node]')) return;
      if (evt.button === 2 || evt.shiftKey) {
        dragging = { mode: 'orbit', x: evt.clientX, y: evt.clientY, spin: spin3d, tilt: tilt3d };
      } else {
        dragging = { mode: 'pan', x: evt.clientX, y: evt.clientY, vx: view.x, vy: view.y };
      }
      svg.classList.add('dragging');
      svg.setPointerCapture(evt.pointerId);
    });
    svg.addEventListener('pointermove', evt => {
      if (!dragging) return;
      if (dragging.mode === 'orbit') {
        spin3d = dragging.spin + (evt.clientX - dragging.x) * 0.006;
        tilt3d = clamp(dragging.tilt + (evt.clientY - dragging.y) * 0.004, -1.1, 1.1);
        reproject();
        return;
      }
      const rect = svg.getBoundingClientRect();
      const scale = W / rect.width;
      view.x = dragging.vx + (evt.clientX - dragging.x) * scale;
      view.y = dragging.vy + (evt.clientY - dragging.y) * scale;
      applyTransform();
    });
    const endDrag = evt => {
      if (!dragging) return;
      const wasOrbit = dragging.mode === 'orbit';
      dragging = null;
      svg.classList.remove('dragging');
      try { svg.releasePointerCapture(evt.pointerId); } catch (e) { /* ignore */ }
      if (wasOrbit) draw();
    };
    svg.addEventListener('pointerup', endDrag);
    svg.addEventListener('pointercancel', endDrag);
    svg.addEventListener('click', () => { if (selectedId) { selectedId = null; renderDetail(); applyHighlight(); } });

    const zin = $('#gzin'), zout = $('#gzout'), zreset = $('#gzreset');
    if (zin) zin.onclick = () => { view.k = clamp(view.k * 1.25, 0.4, 3.2); applyTransform(); };
    if (zout) zout.onclick = () => { view.k = clamp(view.k / 1.25, 0.4, 3.2); applyTransform(); };
    if (zreset) zreset.onclick = () => { view = { x: 0, y: 0, k: 1 }; selectedId = null; renderDetail(); applyTransform(); applyHighlight(); };

    const search = $('#gsearch');
    if (search) search.oninput = () => { searchTerm = search.value.trim(); draw(); };
    if (search) search.onkeydown = e => {
      if (e.key === 'Enter') {
        const vis = [...visibleSet()];
        if (vis.length) selectNode(vis[0]);
      }
      if (e.key === 'Escape') { search.value = ''; searchTerm = ''; draw(); }
    };

    const seg = $('#gmode');
    if (seg) seg.querySelectorAll('button').forEach(b => b.onclick = () => {
      mode = b.dataset.mode;
      seg.querySelectorAll('button').forEach(x => x.classList.toggle('on', x === b));
      if (mode === 'local' && !selectedId) {
        // pick the highest-degree visible node so Local view is useful immediately
        const vis = visibleSet();
        const first = graph.nodes.find(n => vis.has(n.id) && n.degree > 0) || graph.nodes.find(n => vis.has(n.id));
        if (first) selectNode(first.id);
      }
      draw();
    });

    const clear = $('#gclear');
    if (clear) clear.onclick = () => { activeTypes.clear(); draw(); };

    const spinBtn = $('#gspin');
    if (spinBtn) spinBtn.onclick = () => {
      spinOn = !spinOn;
      spinBtn.classList.toggle('on', spinOn);
      spinBtn.textContent = spinOn ? '3D spin' : 'Spin off';
      if (spinOn) startSpin();
      else stopSpin();
    };
  }

  async function loadGraph(attempt) {
    const svg = $('#graph');
    const tryNo = attempt || 0;
    try {
      const res = await fetch('/api/constellation', { cache: 'no-store' });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      const d = await res.json();
      graph = { nodes: d.nodes || [], edges: d.edges || [], stats: d.stats || {}, types: d.types || [] };
      nodeById = new Map(graph.nodes.map(n => [n.id, n]));
      selectedId = null;
      searchTerm = '';
      const search = $('#gsearch');
      if (search) search.value = '';
      layout();
      renderStats();
      renderDetail();
      draw();
      spinOn = true;
      const sb = $('#gspin');
      if (sb) { sb.classList.add('on'); sb.textContent = '3D spin'; }
      stopSpin();
      startSpin();
    } catch (err) {
      if (tryNo < 3) { setTimeout(() => loadGraph(tryNo + 1), 1500); return; }
      if (svg) svg.innerHTML = `<text x="${CX}" y="${CY}" text-anchor="middle" fill="#c8c2dd" font-size="16">Graph failed to load. Reload the page.</text>`;
      const sum = $('#gsummary');
      if (sum) sum.textContent = 'graph unavailable; reload the page';
      console.error('constellation load failed', err);
    }
  }

  async function loadExplorer() {
    const el = $('#explorerlist');
    if (!el) return;
    el.innerHTML = '<p class="empty">Loading indexed files…</p>';
    try {
      const res = await fetch('/api/knowledge/files?limit=200');
      if (!res.ok) throw new Error('HTTP ' + res.status);
      const d = await res.json();
      const files = d.files || [];
      if (!files.length) {
        el.innerHTML = '<p class="empty">No indexed files yet. The desktop connector fills this list.</p>';
        return;
      }
      el.innerHTML = `<div class="toolbar" style="margin-bottom:4px"><span class="muted">${files.length} indexed file${files.length === 1 ? '' : 's'} from the desktop connector</span></div>
        <div class="explorer-files">${files.map(f => {
          const t = f.node_type || 'file';
          return `<button type="button" class="explorer-row" data-open-root="${esc(f.root || '')}" data-open-path="${esc(f.path || '')}"><span class="dot" style="background:${color(t)};flex:none"></span>
            <span class="path" title="${esc((f.root || '') + '/' + (f.path || ''))}">${esc(f.path)}</span>
            <span class="pill">${esc(f.project || 'unscoped')}</span>
            <span class="pill">${esc(LABELS[t] || t)}</span>
            <small class="muted">${fmtSize(f.size)}</small></button>`;
        }).join('')}</div>`;
      el.querySelectorAll('[data-open-root]').forEach(b => b.onclick = () => {
        if (window.openKossFile) window.openKossFile(b.dataset.openRoot, b.dataset.openPath);
      });
    } catch (err) {
      el.innerHTML = '<p class="empty">Could not load indexed files.</p>';
      console.error('explorer load failed', err);
    }
  }

  window.loadGraph = loadGraph;
  window.loadExplorer = loadExplorer;
})();
