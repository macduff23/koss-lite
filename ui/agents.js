/* Agents page tools: Add agent form + desktop connector download */
(() => {
  const panel = document.querySelector('#agents .panel');
  if (!panel) return;
  const oldH2 = panel.querySelector('h2');

  const toolbar = document.createElement('div');
  toolbar.className = 'toolbar';
  toolbar.style.marginBottom = '10px';
  toolbar.innerHTML = `<div><h2 style="margin:0">Agent integration</h2><small class="muted">Shared memory and indexed knowledge over MCP. Add an agent to track it, or download the desktop connector.</small></div><div class="grow"></div><a class="btn ghost" href="/api/desktop/connector.tar.gz" download style="text-decoration:none">⬇ Desktop connector</a><button class="btn" id="addagentbtn" type="button">＋ Add agent</button>`;
  if (oldH2) { panel.insertBefore(toolbar, oldH2); oldH2.remove(); } else { panel.insertBefore(toolbar, panel.firstChild); }

  const modal = document.createElement('div');
  modal.className = 'modal hidden';
  modal.id = 'agentmodal';
  modal.innerHTML = `<form class="dialog" id="agentform"><h2>Add agent</h2><label>Agent name</label><input name="name" required maxlength="80" placeholder="claude-code"><label>Role</label><select name="role"><option value="agent">agent</option><option value="Architect">Architect</option><option value="Engineer">Engineer</option><option value="Reviewer">Reviewer</option><option value="Archivist">Archivist</option><option value="human">human</option></select><label>Notes</label><input name="notes" maxlength="500" placeholder="Where it runs, model lane, tools…"><div class="dialog-actions"><button type="button" class="btn ghost" id="agentcancel">Cancel</button><button class="btn">Add agent</button></div></form>`;
  document.body.appendChild(modal);

  const close = () => modal.classList.add('hidden');
  const open = () => { modal.classList.remove('hidden'); modal.querySelector('input[name=name]').focus(); };
  document.querySelector('#addagentbtn').onclick = open;
  document.querySelector('#agentcancel').onclick = close;
  modal.addEventListener('click', evt => { if (evt.target === modal) close(); });

  modal.querySelector('#agentform').onsubmit = async evt => {
    evt.preventDefault();
    const form = evt.currentTarget;
    const fd = new FormData(form);
    const payload = {
      name: String(fd.get('name') || '').trim(),
      role: String(fd.get('role') || 'agent'),
      notes: String(fd.get('notes') || '').trim(),
    };
    if (!payload.name) return;
    try {
      const res = await fetch('/api/agents', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      if (!res.ok) throw new Error(await res.text());
      form.reset();
      close();
      if (typeof window.loadAgents === 'function') await window.loadAgents();
      if (typeof window.refresh === 'function') await window.refresh();
    } catch (err) {
      alert('Could not add agent: ' + err.message.slice(0, 180));
    }
  };
})();
