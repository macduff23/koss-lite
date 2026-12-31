/* Collapsible KOSS sidebar with a sliders icon toggle */
(() => {
  const shell = document.querySelector('.shell');
  const side = document.querySelector('.side');
  if (!shell || !side) return;

  // Wrap nav labels so they can be hidden in collapsed mode.
  document.querySelectorAll('.nav button').forEach(btn => {
    const icon = btn.querySelector('b');
    const iconText = icon ? icon.textContent : '';
    const full = (btn.textContent || '').trim();
    const name = (iconText && full.startsWith(iconText) ? full.slice(iconText.length) : full).trim() || btn.dataset.page || '';
    btn.title = name;
    btn.setAttribute('aria-label', name);
    if (!btn.querySelector('.navlabel')) {
      [...btn.childNodes].forEach(n => { if (n.nodeType === 3) btn.removeChild(n); });
      const span = document.createElement('span');
      span.className = 'navlabel';
      span.textContent = name;
      btn.appendChild(span);
    }
  });

  const toggle = document.createElement('button');
  toggle.type = 'button';
  toggle.id = 'sidebartoggle';
  toggle.className = 'side-toggle';
  toggle.title = 'Collapse sidebar';
  toggle.setAttribute('aria-label', 'Toggle sidebar');
  toggle.innerHTML = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 7h10"/><path d="M18 7h2"/><circle cx="16" cy="7" r="2"/><path d="M4 12h4"/><path d="M12 12h8"/><circle cx="10" cy="12" r="2"/><path d="M4 17h10"/><path d="M18 17h2"/><circle cx="16" cy="17" r="2"/></svg>';
  side.appendChild(toggle);

  const saved = localStorage.getItem('koss.sidebar.collapsed') === '1';
  if (saved) shell.classList.add('collapsed');
  const syncTitle = () => {
    const collapsed = shell.classList.contains('collapsed');
    toggle.title = collapsed ? 'Expand sidebar' : 'Collapse sidebar';
  };
  syncTitle();

  toggle.onclick = () => {
    shell.classList.toggle('collapsed');
    localStorage.setItem('koss.sidebar.collapsed', shell.classList.contains('collapsed') ? '1' : '0');
    syncTitle();
  };
})();
