/* Ask KOSS: side-panel RAG chat over indexed files, with citations and read-only file viewer. */
(() => {
  const $ = s => document.querySelector(s);
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const fmtSize = n => n >= 1048576 ? (n / 1048576).toFixed(1) + ' MB' : n >= 1024 ? (n / 1024).toFixed(1) + ' KB' : (n || 0) + ' B';

  let history = [];
  let busy = false;
  let lastSources = new Map();
  let currentFile = null;

  function panel() { return $('#askPanel'); }
  function isOpen() { return panel() && panel().classList.contains('open'); }

  function openPanel() {
    const p = panel(), ov = $('#askOverlay');
    if (!p) return;
    p.classList.add('open');
    p.setAttribute('aria-hidden', 'false');
    if (ov) ov.hidden = false;
    const input = $('#askInput');
    if (input && $('#askFileView').hasAttribute('hidden')) setTimeout(() => input.focus(), 80);
  }

  function closePanel() {
    const p = panel(), ov = $('#askOverlay');
    if (!p) return;
    p.classList.remove('open');
    p.setAttribute('aria-hidden', 'true');
    if (ov) ov.hidden = true;
  }

  function showChat() {
    const chat = $('#askChat'), file = $('#askFileView');
    if (chat) chat.hidden = false;
    if (file) file.hidden = true;
    const foot = document.querySelector('.ask-foot');
    if (foot) foot.hidden = false;
  }

  function showFileView() {
    const chat = $('#askChat'), file = $('#askFileView');
    if (chat) chat.hidden = true;
    if (file) file.hidden = false;
    const foot = document.querySelector('.ask-foot');
    if (foot) foot.hidden = true;
    const head = $('#askChat');
    if (head) head.scrollTop = 0;
  }

  function scrollChat() {
    const chat = $('#askChat');
    if (chat) chat.scrollTop = chat.scrollHeight;
  }

  function addMessage(role, html, extraClass) {
    const box = $('#askMessages');
    if (!box) return null;
    const div = document.createElement('div');
    div.className = `ask-msg ${role}${extraClass ? ' ' + extraClass : ''}`;
    div.innerHTML = html;
    box.appendChild(div);
    scrollChat();
    return div;
  }

  function renderAnswerText(text) {
    const safe = esc(text || '');
    return safe.replace(/\[(\d{1,2}(?:\s*,\s*\d{1,2})*)\]/g, (m, nums) =>
      nums.split(',').map(n => n.trim()).filter(Boolean)
        .map(n => `<button class="ask-cite" data-cite="${n}" title="Open source ${n}">[${n}]</button>`)
        .join(', '));
  }

  function sourceHtml(s) {
    return `<button type="button" class="ask-source" data-cite="${s.n}" title="${esc(s.path)}">
      <b>${s.n}</b>
      <span class="ask-src-main"><span class="ask-src-title">${esc(s.title || s.path)}</span>
      <span class="ask-src-sub">${esc(s.project ? s.project + ' · ' : '')}${esc(s.path)}</span></span>
    </button>`;
  }

  function bindCiteClicks(root) {
    root.querySelectorAll('[data-cite]').forEach(btn => {
      btn.addEventListener('click', ev => {
        ev.preventDefault();
        const n = btn.dataset.cite;
        const s = lastSources.get(String(n));
        if (s) openKossFile(s.root, s.path);
      });
    });
  }

  async function ask(question) {
    const q = (question || '').trim();
    if (!q || busy) return;
    const input = $('#askInput');
    if (input) input.value = '';
    busy = true;
    const send = $('#askSend');
    if (send) { send.disabled = true; send.textContent = '…'; }
    const box = $('#askMessages');
    if (box && !box.querySelector('.ask-msg')) {
      addMessage('system', '<div class="ask-welcome"><b>Ask about your indexed files.</b><br>Answers come from full-text search and cite the files they use. Click a citation to open the file read-only.</div>');
    }
    addMessage('user', `<div class="ask-bubble">${esc(q)}</div>`);
    const pending = addMessage('assistant', '<div class="ask-bubble ask-loading">Searching indexed files<span class="ask-dots"><i>.</i><i>.</i><i>.</i></span></div>');
    try {
      const res = await fetch('/api/ask', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        cache: 'no-store',
        body: JSON.stringify({ question: q, history: history.slice(-6) }),
      });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      const d = await res.json();
      if (pending) pending.remove();
      const sources = d.sources || [];
      sources.forEach(s => lastSources.set(String(s.n), s));
      const metaLine = d.used_llm
        ? `<span class="ask-byline">${esc(d.model || 'LLM')} · retrieved ${sources.length} file${sources.length === 1 ? '' : 's'}</span>`
        : `<span class="ask-byline">local fallback (LLM unavailable) · ${sources.length} file${sources.length === 1 ? '' : 's'}</span>`;
      const srcHtml = sources.length
        ? `<div class="ask-sources"><div class="ask-sources-head">Sources</div>${sources.map(sourceHtml).join('')}</div>`
        : '';
      const msg = addMessage('assistant', `<div class="ask-bubble">${renderAnswerText(d.answer || '')}</div>${srcHtml}<div class="ask-meta">${metaLine}</div>`);
      if (msg) bindCiteClicks(msg);
      history.push({ role: 'user', content: q });
      history.push({ role: 'assistant', content: d.answer || '' });
      if (history.length > 10) history = history.slice(-10);
      // Auto-open the first source only if the answer has exactly one citation? No: keep chat clean.
    } catch (err) {
      if (pending) pending.remove();
      addMessage('assistant', `<div class="ask-bubble ask-error">Could not ask KOSS. ${esc(String(err.message || err))}</div>`);
    } finally {
      busy = false;
      if (send) { send.disabled = false; send.textContent = 'Ask'; }
      const inp = $('#askInput');
      if (inp) inp.focus();
    }
  }

  async function openKossFile(root, path) {
    if (!root || !path) return;
    if (!isOpen()) openPanel();
    currentFile = { root, path };
    showFileView();
    const title = $('#askFileTitle'), meta = $('#askFileMeta'), notice = $('#askFileNotice'),
      pre = $('#askFileContent'), proj = $('#askFileProj'), done = $('#askCopyDone');
    if (done) done.textContent = '';
    if (title) title.textContent = path;
    if (proj) proj.textContent = '';
    if (meta) meta.innerHTML = '<span class="muted">Loading file…</span>';
    if (notice) { notice.hidden = true; notice.textContent = ''; }
    if (pre) pre.textContent = '';
    try {
      const qs = new URLSearchParams({ root, path });
      const res = await fetch('/api/knowledge/file?' + qs.toString(), { cache: 'no-store' });
      if (!res.ok) {
        let detail = 'HTTP ' + res.status;
        try { const e = await res.json(); detail = e.detail || detail; } catch (e) { /* ignore */ }
        throw new Error(detail);
      }
      const d = await res.json();
      if (title) title.textContent = d.path;
      if (proj) proj.textContent = d.project || 'unscoped';
      const bits = [];
      if (d.node_type) bits.push(`<span class="ask-tag">${esc(d.node_type)}</span>`);
      if (d.language) bits.push(`<span class="ask-tag">${esc(d.language)}</span>`);
      if (d.size) bits.push(`<span class="ask-tag">${fmtSize(d.size)}</span>`);
      if (d.total_chars) bits.push(`<span class="ask-tag">${d.total_chars.toLocaleString()} chars</span>`);
      bits.push(`<span class="ask-tag ask-tag-muted">read-only index copy</span>`);
      if (meta) meta.innerHTML = bits.join(' ');
      if (d.available) {
        const limit = 60000;
        const text = d.content || '';
        if (pre) pre.textContent = text.length > limit ? text.slice(0, limit) + '\n\n… (display stopped at 60,000 characters)' : text;
        if (d.truncated && notice) { notice.hidden = false; notice.textContent = `Index copy is truncated at 200,000 characters (file has ${d.total_chars.toLocaleString()}).`; }
      } else {
        if (notice) {
          notice.hidden = false;
          notice.textContent = d.message || 'No text content is stored for this file.';
        }
      }
      const chat = $('#askChat');
      const file = $('#askFileView');
      if (file) file.scrollTop = 0;
    } catch (err) {
      if (meta) meta.innerHTML = '';
      if (notice) { notice.hidden = false; notice.textContent = 'Could not open this file: ' + String(err.message || err); }
    }
  }

  function wire() {
    const openBtn = $('#askOpen');
    if (openBtn) openBtn.addEventListener('click', () => { if (isOpen()) closePanel(); else openPanel(); });
    const closeBtn = $('#askClose');
    if (closeBtn) closeBtn.addEventListener('click', closePanel);
    const ov = $('#askOverlay');
    if (ov) ov.addEventListener('click', closePanel);
    const back = $('#askFileBack');
    if (back) back.addEventListener('click', showChat);
    const copy = $('#askCopyPath');
    if (copy) copy.addEventListener('click', async () => {
      if (!currentFile) return;
      const full = (currentFile.root.replace(/\/$/, '') + '/' + currentFile.path);
      try {
        await navigator.clipboard.writeText(full);
        const done = $('#askCopyDone');
        if (done) done.textContent = 'Copied path';
        setTimeout(() => { if (done) done.textContent = ''; }, 1800);
      } catch (e) {
        const done = $('#askCopyDone');
        if (done) done.textContent = full;
      }
    });
    const form = $('#askSend');
    if (form) form.addEventListener('click', () => ask($('#askInput')?.value || ''));
    const input = $('#askInput');
    if (input) input.addEventListener('keydown', ev => {
      if (ev.key === 'Enter' && !ev.shiftKey) { ev.preventDefault(); ask(input.value); }
    });
    document.querySelectorAll('#askSuggest [data-q]').forEach(btn => {
      btn.addEventListener('click', () => { const q = btn.dataset.q; if (isOpen()) ask(q); else { openPanel(); ask(q); } });
    });
    document.addEventListener('keydown', ev => {
      if (ev.key === 'Escape' && isOpen()) closePanel();
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 'k') {
        ev.preventDefault();
        if (isOpen()) { closePanel(); } else { openPanel(); $('#askInput')?.focus(); }
      }
    });
    // Welcome message once
    const box = $('#askMessages');
    if (box && !box.querySelector('.ask-msg')) {
      addMessage('system', '<div class="ask-welcome"><b>Ask about your indexed files.</b><br>Answers come from full-text search and cite the files they use. Click a citation to open the file read-only.</div>');
    }
  }

  window.openKossFile = openKossFile;
  window.kossAskOpen = openPanel;

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', wire);
  else wire();
})();
