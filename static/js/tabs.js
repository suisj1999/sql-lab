/**
 * The tab mechanism.
 *
 * The markup is the only description of the tabs: a tablist declares the
 * panels it owns through `data-panels`, and each tab names the panel it shows
 * through `data-target`. Adding a tab is therefore a change to the HTML
 * alone.
 */

import { $$ } from './dom.js';

/** Return the panels a tablist owns. */
function panelsOf(list) {
  return (list.dataset.panels || '')
    .split(',')
    .map((id) => id.trim())
    .filter(Boolean);
}

/** Return the hint element a tablist writes its explanation into. */
function hintOf(list) {
  const id = list.dataset.hint;
  return id ? document.getElementById(id) : null;
}

/**
 * Activate a tab: move the ARIA state, the roving tabindex and the panels.
 *
 * @param {HTMLElement} list The tablist.
 * @param {HTMLElement} tab The tab to activate.
 */
function activate(list, tab) {
  $$('[role="tab"]', list).forEach((other) => {
    const active = other === tab;
    other.classList.toggle('is-active', active);
    other.setAttribute('aria-selected', active ? 'true' : 'false');
    other.tabIndex = active ? 0 : -1;
  });

  const target = tab.dataset.target;
  panelsOf(list).forEach((id) => {
    const panel = document.getElementById(id);
    if (panel) panel.classList.toggle('is-active', id === target);
  });

  const hint = hintOf(list);
  if (hint && tab.dataset.hint !== undefined) hint.textContent = tab.dataset.hint;
}

/** Move the selection with the arrow keys, as the ARIA tab pattern expects. */
function onKeydown(list, event) {
  const tabs = $$('[role="tab"]', list);
  const index = tabs.indexOf(document.activeElement);
  if (index === -1) return;
  let next = null;
  if (event.key === 'ArrowRight' || event.key === 'ArrowDown') next = (index + 1) % tabs.length;
  else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') next = (index - 1 + tabs.length) % tabs.length;
  else if (event.key === 'Home') next = 0;
  else if (event.key === 'End') next = tabs.length - 1;
  if (next === null) return;
  event.preventDefault();
  activate(list, tabs[next]);
  tabs[next].focus();
}

/**
 * Wire every tablist on the page.
 *
 * The tab that already carries `is-active` is activated too, so that the
 * panels and the hint start out in sync with the markup.
 */
export function wireTablists() {
  $$('[role="tablist"]').forEach((list) => {
    list.addEventListener('click', (event) => {
      const tab = event.target.closest('[role="tab"]');
      if (tab && list.contains(tab)) activate(list, tab);
    });
    list.addEventListener('keydown', (event) => onKeydown(list, event));
    const current = $$('[role="tab"]', list).find((tab) => tab.classList.contains('is-active'));
    if (current) activate(list, current);
  });
}

/**
 * Activate the tab with the given key, whichever tablist owns it.
 *
 * @param {string} key The `data-key` of the tab.
 * @returns {boolean} Whether a tab was found.
 */
export function selectTab(key) {
  const list = $$('[role="tablist"]').find((candidate) =>
    $$('[role="tab"]', candidate).some((tab) => tab.dataset.key === key));
  if (!list) return false;
  const tab = $$('[role="tab"]', list).find((candidate) => candidate.dataset.key === key);
  activate(list, tab);
  return true;
}
