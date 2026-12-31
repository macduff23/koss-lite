/* Show Git worktree branch pills on Kanban cards when a task has one. */
(() => {
  const board = document.querySelector('#board');
  if (!board) return;
  const decorate = () => {
    if (typeof state === 'undefined' || !state.tasks) return;
    board.querySelectorAll('.task select[data-id]').forEach(sel => {
      const tid = sel.dataset.id;
      const t = state.tasks.find(x => String(x.id) === tid);
      const card = sel.closest('.task');
      if (!t || !card) return;
      const foot = card.querySelector('.taskfoot');
      if (!foot) return;
      const existing = foot.querySelector('.wt-pill');
      if (t.branch) {
        if (existing) { existing.textContent = t.branch; existing.title = t.worktree || ''; }
        else {
          const el = document.createElement('span');
          el.className = 'pill wt-pill';
          el.textContent = t.branch;
          el.title = t.worktree || '';
          el.style.cssText = 'max-width:100%;overflow:hidden;text-overflow:ellipsis;display:inline-block';
          foot.insertBefore(el, sel);
        }
      } else if (existing) {
        existing.remove();
      }
    });
  };
  new MutationObserver(decorate).observe(board, { childList: true });
  decorate();
})();
