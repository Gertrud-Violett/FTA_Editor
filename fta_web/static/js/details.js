/**
 * details.js -- the node details panel.
 *
 * The desktop editor shows a read-only text summary
 * (src/FTA_Editor_UI.py:1525-1553) and edits through a modal
 * (:1231-1399). v1.6 replaces both with one live form: each field commits on
 * blur via `PATCH /api/nodes/<id>`, and the response -- which carries the whole
 * post-mutation view -- goes straight into `store.applyMutation`.
 *
 * Validation runs before the request so a bad value is reported instantly
 * rather than after a round trip. The rules mirror `routes/tree.py`:
 *
 *   * `probability` is a real number in [0.0, 1.0],
 *   * `logicGate` is AND or OR. NOT is never offered and is refused if a
 *     hand-edited file supplies it: the engine branches on `gate == "AND"` and
 *     scores everything else as OR, so a NOT gate is a silently wrong number.
 *     See divergence D5 in fta_web/core/DIVERGENCE.md.
 *   * `type` is a non-empty string.
 *
 * The gate select offers every gate type when the Advanced
 * switch is on (AND/OR only when it is off) and PATCHes `gateType` for them;
 * KOFN reveals `k`, TRANSFER a target picker, a leaf an event-kind select and
 * a house event its ON/OFF state. In basic mode an advanced value is shown
 * read-only with an "advanced" chip and a hint -- never silently changed. A
 * probability derived from a non-fixed quantification model is read-only.
 *
 * The only client-side rule the server does not have is a non-empty `name`;
 * the server would accept "" (sanitize_name of anything blank), but an unnamed
 * row is unusable in the tree, so the form refuses to send one.
 */
import { api } from './api.js';
import { store } from './store.js';
import {
  clear,
  createGateSelect,
  createLinksEditor,
  el,
  ensureBaseStyles,
  errorMessage,
  fillGateOptions,
  formatProbability,
  injectStyles,
  isAdvancedMode,
  isImeKey,
  normalizeGate,
  parseProbability,
  sanitizeName,
  showError,
  showNotice,
  t,
  uid,
  nodeTypeListId,
  validateGate,
} from './dialogs.js';
import { BASIC_GATES, EVENT_KINDS, GATE_TYPES, isAdvancedNode } from './schema.js';
import { groupsOf, memberMap } from './ccf_util.js';

const DETAILS_CSS = `
.fta-details {
  display: flex;
  flex-direction: column;
  gap: 0.65rem;
  padding: 0.6rem;
  color: var(--fta-fg);
  font-size: 0.9rem;
}
.fta-details-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 0.35rem 0.9rem;
  font-size: 0.78rem;
  color: var(--fta-muted-fg);
}
.fta-details-meta b { font-weight: 600; color: var(--fta-fg); }
.fta-details-calc-note { font-size: inherit; cursor: help; }
.fta-details-meta code {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  color: var(--fta-fg);
}
.fta-details-flag { color: var(--fta-tree-zero-fg); font-weight: 600; }
.fta-details-banner {
  margin: 0;
  padding: 0.45rem 0.55rem;
  border: 1px solid var(--fta-danger-border);
  border-radius: var(--fta-radius);
  background: var(--fta-danger-bg);
  color: var(--fta-danger-fg);
  font-size: 0.82rem;
  overflow-wrap: anywhere;
}
.fta-details-banner[hidden] { display: none; }
.fta-details-empty { margin: 0; padding: 0.6rem; color: var(--fta-muted-fg); }
.fta-details-form { display: flex; flex-direction: column; gap: 0.5rem; }
.fta-details-links-title {
  margin: 0.2rem 0 0;
  font-size: 0.8rem;
  color: var(--fta-muted-fg);
  text-transform: uppercase;
  letter-spacing: 0.04em;
}
.fta-details [hidden] { display: none; }
.fta-details-adv {
  margin: -0.2rem 0 0;
  font-size: 0.78rem;
  color: var(--fta-muted-fg);
  display: flex;
  gap: 0.4rem;
  align-items: baseline;
  flex-wrap: wrap;
}
.fta-details-chip {
  display: inline-block;
  padding: 0 0.4rem;
  border-radius: 999px;
  border: 1px solid var(--fta-accent, #14507d);
  color: var(--fta-accent, #14507d);
  font-size: 0.7rem;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.04em;
}
.fta-details-extras { display: flex; flex-direction: column; gap: 0.5rem; }
.fta-details-note { margin: 0; font-size: 0.78rem; color: var(--fta-muted-fg); }
/* A member of a CCF group: its total probability and how it splits. */
.fta-details-ccf { display: flex; flex-direction: column; gap: 2px; padding: 4px 8px; margin: 0 0 6px;
  border-left: 3px solid var(--accent, #2b6cb0); background: var(--accent-soft, #e6effa); font-size: 0.85rem; }
.fta-details-ccf[hidden] { display: none; }
.fta-details-ccf__group { font-weight: 600; }
.fta-details-ccf__line { display: flex; gap: 6px; }
.fta-details-ccf__line b { font-variant-numeric: tabular-nums; }
.fta-details-ccf__status { color: var(--fta-muted-fg); }
.fta-details input[readonly] { background: var(--fta-surface-2, #f4f6f8); color: var(--fta-muted-fg); }
/* The base probability of a node with children: kept in the file, not used
   in the calculation. Greyed, with a note, but still editable. */
.fta-details .fta-field.is-unused label,
.fta-details .fta-field.is-unused input { color: var(--fta-muted-fg); }
.fta-details .fta-field.is-unused input { background: var(--fta-surface-2, #f4f6f8); }
`;

/** The editable fields, in the order the desktop dialog lists them. */
const FIELDS = [
  { key: 'name', label: 'details.name', kind: 'text' },
  { key: 'type', label: 'details.type', kind: 'text' },
  { key: 'probability', label: 'details.probabilityBase', kind: 'text' },
  { key: 'logicGate', label: 'details.logicGate', kind: 'gate' },
  { key: 'notes', label: 'details.notes', kind: 'textarea' },
];

/*
 * Every PATCH from this panel runs through one chain so a blur commit can
 * never overtake an earlier one, and `fta:flush` (Save, exports) can await the
 * tail. `sequence` numbers the requests so only the newest response is
 * applied: the server view is cumulative, so an older one is stale by then --
 * unless the newest is refused, when the last success (`heldBack`) is.
 */
let pending = Promise.resolve();
let sequence = 0;
/**
 * The newest successful response not installed because a newer commit was
 * queued behind it. If that newer commit is refused, this is the server's
 * view after all and goes into the store.
 */
let heldBack = null;

/** The stored value of a field, as the form displays it. */
function displayValue(node, key) {
  switch (key) {
    case 'name':
      return String(node.name === undefined || node.name === null ? '' : node.name);
    case 'type':
      return String(node.type === undefined || node.type === null ? '' : node.type);
    case 'probability': {
      const value = Number(node.probability);
      if (!Number.isFinite(value)) return '';
      return derivedModel(node) ? formatProbability(value) : String(value);
    }
    case 'logicGate':
      return effectiveGate(node);
    case 'notes':
      return String(node.notes === undefined || node.notes === null ? '' : node.notes);
    case 'k':
      return node.k === undefined || node.k === null ? '' : String(node.k);
    default:
      return '';
  }
}

/** gateType when set (upper-cased), else the legacy logicGate. */
function effectiveGate(node) {
  const raw = node && node.gateType;
  if (raw !== undefined && raw !== null && String(raw).trim() !== '') return normalizeGate(raw);
  return normalizeGate(node ? node.logicGate : '');
}

/** The quant model name when it is not `fixed` (probability is derived), else null. */
function derivedModel(node) {
  const quant = node && node.quant;
  const model = quant && typeof quant === 'object' ? quant.model : null;
  if (model === undefined || model === null || model === '') return null;
  const name = String(model).toLowerCase();
  return name === 'fixed' ? null : name;
}

function eventKindOf(node) {
  const kind = node && node.eventKind;
  const name = kind === undefined || kind === null ? '' : String(kind).toLowerCase();
  return EVENT_KINDS.indexOf(name) === -1 ? 'basic' : name;
}

function childCount(node) {
  return Array.isArray(node && node.children) ? node.children.length : 0;
}

/** Ids of `node` and every descendant (a transfer must not point into itself). */
function subtreeIds(node) {
  const out = new Set();
  const stack = node ? [node] : [];
  while (stack.length) {
    const cur = stack.pop();
    if (!cur || typeof cur !== 'object') continue;
    out.add(String(cur.id));
    if (Array.isArray(cur.children)) stack.push(...cur.children);
  }
  return out;
}

/** Stable key for a links array, so equal link sets compare equal. */
function linksKey(links) {
  if (!Array.isArray(links)) return '';
  return links
    .map((link) => {
      if (!link) return '';
      const target = link.target_id !== undefined ? link.target_id : link.targetId;
      return normalizeGate(link.relation) + ':' + String(target === undefined ? '' : target);
    })
    .join('|');
}

/** id+name signature of the whole tree; changes invalidate the link picker. */
function nodeListSignature() {
  let flat = [];
  try {
    flat = store.flat() || [];
  } catch (err) {
    flat = [];
  }
  return flat
    .map((entry) => (entry ? String(entry.id) + '\x00' + String(entry.name) : ''))
    .join('\x01');
}

/**
 * Keep the gate `<select>` honest about what is stored. AND and OR are the only
 * choosable values; an unsupported gate from a hand-edited file is shown as a
 * disabled option instead of being silently rewritten.
 */
function syncGateOptions(select, gate) {
  const advanced = isAdvancedMode();
  fillGateOptions(select, gate, advanced);
  // Basic mode with an advanced gate stored: read-only, never rewritten.
  select.disabled = !advanced && BASIC_GATES.indexOf(gate) === -1 && GATE_TYPES.indexOf(gate) !== -1;
}

/**
 * Mount the details form inside `container`.
 *
 * Non-destructive: the panel is appended, or reused if this is a re-init, so an
 * existing heading in the container survives.
 */
export function initDetails(container) {
  if (!container) throw new Error('initDetails(container): container is required');
  ensureBaseStyles();
  injectStyles('fta-details-css', DETAILS_CSS);

  let panel = container.querySelector(':scope > .fta-details');
  if (panel) clear(panel);
  else {
    panel = el('section', { class: 'fta-details' });
    container.appendChild(panel);
  }

  /* ---- static structure, built once ---- */

  const idOut = el('code', { text: '—' });
  const calcOut = el('b', { text: '—' });
  // The root of a tree whose headline is the MCUB: the headline goes in
  // calcOut and this says so, with the node's own tree-walk value.
  const calcNote = el('small', { class: 'fta-details-calc-note', hidden: true });
  const idLabel = document.createTextNode('');
  const calcLabel = document.createTextNode('');
  const zeroFlag = el('span', { class: 'fta-details-flag', hidden: true });
  const meta = el('div', { class: 'fta-details-meta' }, [
    el('span', {}, [idLabel, idOut]),
    el('span', {}, [calcLabel, calcOut, calcNote]),
    zeroFlag,
  ]);

  const banner = el('p', { class: 'fta-details-banner', role: 'alert', hidden: true });
  const empty = el('p', { class: 'fta-details-empty' });

  const form = el('form', { class: 'fta-details-form', novalidate: true, hidden: true });
  form.addEventListener('submit', (event) => event.preventDefault());

  /*
   * What a box remembers, to tell typing from what the panel itself wrote:
   *   raw      the text the node was expected to hold when the box was last filled
   *            (see expectedNode), as displayValue gives it;
   *   base     `raw` as the control holds it (boxText: LF line ends in a textarea,
   *            no line breaks in a one-line box). The box differs from `base` exactly
   *            when the user has typed into it;
   *   refused  the box holds an entry that was refused, with its message beside it.
   * A control is marked data-dirty (main.js asks before the page is left) while it
   * holds typing or a refused entry.
   */
  const newField = (spec, control, label, error) => ({ spec, control, label, error, raw: '', base: '', refused: false });

  const fields = Object.create(null);
  for (const spec of FIELDS) {
    let control;
    if (spec.kind === 'textarea') control = el('textarea', { rows: '4' });
    else if (spec.kind === 'gate') control = createGateSelect({ value: 'OR', advanced: isAdvancedMode() });
    // The probability is numeric: inputmode brings the numeric keyboard and
    // opts it into select-on-click (dialogs.js installSelectOnFocus).
    else if (spec.key === 'probability') control = el('input', { type: 'text', inputmode: 'decimal' });
    // Type stays free text, with the usual values offered (dialogs.js NODE_TYPES).
    else if (spec.key === 'type') control = el('input', { type: 'text', list: nodeTypeListId() });
    else control = el('input', { type: 'text' });

    const id = uid('fta-details');
    control.id = id;
    const label = el('label', { for: id });
    const error = el('p', { class: 'fta-field-error', id: id + '-error', hidden: true });
    control.setAttribute('aria-describedby', error.id);
    form.appendChild(el('div', { class: 'fta-field' }, [label, control, error]));
    fields[spec.key] = newField(spec, control, label, error);
  }

  const linksEditor = createLinksEditor({
    selfId: null,
    links: [],
    onChange: (links) => save({ links: links }),
  });
  /* ---- Gate / event extras, placed right after the gate select ---- */

  const extras = buildExtras();
  // The vote count is an ordinary box: it sits in the extras, but is read and written like the others.
  fields.k = newField({ key: 'k', label: 'gate.k', kind: 'count' }, extras.kInput, extras.kLabel, extras.kError);
  const gateWrapper = fields.logicGate.control.parentNode;
  gateWrapper.parentNode.insertBefore(extras.root, gateWrapper.nextSibling);
  const probNote = el('p', { class: 'fta-details-note', hidden: true });
  fields.probability.control.parentNode.appendChild(probNote);

  /* ---- CCF groups: created the first time a member is shown, so a
     document without groups gets no element at all ---- */
  let ccfRow = null;
  function updateCcfRow(node) {
    const groups = memberMap(store.state && store.state.analysis).get(String(node.id));
    if (!groups || !groups.length) {
      if (ccfRow) ccfRow.hidden = true;
      return;
    }
    if (!ccfRow) {
      // Right under the "Calculated probability" line, so it is in view without
      // scrolling the form (the panel is short): Q_t and its split belong with it.
      ccfRow = el('div', { class: 'fta-details-ccf', hidden: true });
      panel.insertBefore(ccfRow, banner);
    }
    const shell = window.ftaShell;
    const state = shell && typeof shell.ccfState === 'function' ? shell.ccfState() : null;
    const lang = shell && shell.language === 'ja' ? 'ja' : 'en';
    const stored = groupsOf(store.state && store.state.analysis);
    clear(ccfRow);
    for (const g of groups) {
      ccfRow.appendChild(el('div', { class: 'fta-details-ccf__group', text: t('ccf.details.group', { group: g.name }) }));
      const off = state ? state.notApplied.find((n) => n.id === g.id) : null;
      if (off) {
        const reason = off.reason ? off.reason[lang] || off.reason.en || '' : '';
        ccfRow.appendChild(el('div', {
          class: 'fta-details-ccf__status',
          dataset: { ccf: 'status' },
          text: t('ccf.details.notApplied', { reason }),
        }));
        continue;
      }
      const group = stored.find((x) => x.id === g.id);
      const qt = Number(node.probability);
      const line = (label, key, value) =>
        el('div', { class: 'fta-details-ccf__line' }, [
          el('span', { text: label }),
          el('b', { dataset: { ccf: key }, text: formatProbability(value) }),
        ]);
      if (group && group.model === 'alpha') {
        // An alpha group has no beta (it is null): the numbers are the server's own
        // (event_probabilities, as the diagram shows them), never a formula here.
        const live = state ? state.applied.find((x) => x.id === g.id) : null;
        const parts = live && state.fresh ? live.alphaParts : null;
        const position = parts && Array.isArray(live.members) ? live.members.indexOf(String(node.id)) : -1;
        const q1 = position >= 0 ? Number(parts.independent[position]) : NaN;
        if (!Number.isFinite(qt) || !Number.isFinite(q1)) continue; // the answer for this tree has not come yet
        ccfRow.append(line(t('ccf.details.qt'), 'qt', qt), line(t('ccf.details.independent'), 'independent', q1));
        for (const ev of parts.events) {
          if (!Array.isArray(ev.members) || !ev.members.includes(String(node.id))) continue;
          ccfRow.appendChild(line(t('ccf.details.subset', { members: ev.memberNames.join(' + ') }), 'event', Number(ev.q)));
        }
        continue;
      }
      const beta = group ? Number(group.beta) : NaN;
      if (!state || !Number.isFinite(beta) || !Number.isFinite(qt)) continue;
      ccfRow.append(
        line(t('ccf.details.qt'), 'qt', qt),
        line(t('ccf.details.independent'), 'independent', (1 - beta) * qt),
        line(t('ccf.details.event'), 'event', beta * qt)
      );
    }
    ccfRow.hidden = false;
  }

  function buildExtras() {
    const chipText = el('span', { class: 'fta-details-chip' });
    const hintText = el('span');
    const advBox = el('p', { class: 'fta-details-adv', hidden: true }, [chipText, hintText]);

    const kInput = el('input', { type: 'number', min: '1', step: '1', inputmode: 'numeric' });
    const kId = uid('fta-details-k');
    kInput.id = kId;
    const kLabel = el('label', { for: kId });
    const kError = el('p', { class: 'fta-field-error', id: kId + '-error', hidden: true });
    kInput.setAttribute('aria-describedby', kError.id);
    const kRow = el('div', { class: 'fta-field', hidden: true }, [kLabel, kInput, kError]);

    const transferSelect = el('select');
    const trId = uid('fta-details-transfer');
    transferSelect.id = trId;
    const trLabel = el('label', { for: trId });
    const trNote = el('p', { class: 'fta-details-note' });
    const trRow = el('div', { class: 'fta-field', hidden: true }, [trLabel, transferSelect, trNote]);

    const kindSelect = el('select');
    const kindId = uid('fta-details-kind');
    kindSelect.id = kindId;
    const kindLabel = el('label', { for: kindId });
    const kindRow = el('div', { class: 'fta-field', hidden: true }, [kindLabel, kindSelect]);

    const houseSelect = el('select');
    const houseId = uid('fta-details-house');
    houseSelect.id = houseId;
    const houseLabel = el('label', { for: houseId });
    const houseRow = el('div', { class: 'fta-field', hidden: true }, [houseLabel, houseSelect]);

    const root = el('div', { class: 'fta-details-extras' }, [advBox, kRow, trRow, kindRow, houseRow]);
    return {
      root, advBox, chipText, hintText,
      kRow, kInput, kLabel, kError,
      trRow, transferSelect, trLabel, trNote,
      kindRow, kindSelect, kindLabel,
      houseRow, houseSelect, houseLabel,
    };
  }

  function relabelExtras() {
    extras.chipText.textContent = t('gate.advancedChip');
    extras.hintText.textContent = t('gate.advancedHint');
    extras.kLabel.textContent = t('gate.k');
    extras.trLabel.textContent = t('gate.transferTo');
    extras.trNote.textContent = t('gate.transferNote');
    extras.kindLabel.textContent = t('event.kind');
    extras.houseLabel.textContent = t('event.houseState');
    const kindValue = extras.kindSelect.value;
    clear(extras.kindSelect);
    for (const kind of EVENT_KINDS) {
      extras.kindSelect.appendChild(el('option', { value: kind, text: t('event.' + kind) }));
    }
    if (kindValue) extras.kindSelect.value = kindValue;
    const houseValue = extras.houseSelect.value;
    clear(extras.houseSelect);
    extras.houseSelect.appendChild(el('option', { value: 'on', text: t('event.houseOn') }));
    extras.houseSelect.appendChild(el('option', { value: 'off', text: t('event.houseOff') }));
    if (houseValue) extras.houseSelect.value = houseValue;
  }

  /** Transfer targets: every node except this one and its own subtree. */
  function fillTransferOptions(node) {
    const select = extras.transferSelect;
    const excluded = subtreeIds(node);
    const wanted = node.transferTo === undefined || node.transferTo === null ? '' : String(node.transferTo);
    clear(select);
    select.appendChild(el('option', { value: '', text: t('gate.transferNone') }));
    let flat = [];
    try {
      flat = store.flat() || [];
    } catch (_err) {
      flat = [];
    }
    let found = wanted === '';
    for (const entry of flat) {
      const id = String(entry.id);
      if (excluded.has(id)) continue;
      if (id === wanted) found = true;
      select.appendChild(el('option', { value: id, text: String(entry.name) + ' (' + id + ')' }));
    }
    if (!found) {
      // A dangling or self-referencing target: shown as stored, not dropped.
      select.appendChild(el('option', { value: wanted, disabled: true, text: wanted + ' (?)' }));
    }
    select.value = wanted;
  }

  function updateExtras(node) {
    const advanced = isAdvancedMode();
    const gate = effectiveGate(node);
    const n = childCount(node);
    const kind = eventKindOf(node);
    const readOnly = !advanced;

    extras.advBox.hidden = advanced || !isAdvancedNode(node);

    extras.kRow.hidden = gate !== 'KOFN';
    extras.kInput.max = String(Math.max(1, n));
    extras.kInput.disabled = readOnly;
    extras.trRow.hidden = gate !== 'TRANSFER';
    extras.transferSelect.disabled = readOnly;
    if (gate === 'TRANSFER') fillTransferOptions(node);

    const isLeaf = n === 0 && gate !== 'TRANSFER';
    extras.kindRow.hidden = !isLeaf || (!advanced && kind === 'basic');
    extras.kindSelect.disabled = readOnly;
    extras.kindSelect.value = kind;

    extras.houseRow.hidden = !isLeaf || kind !== 'house';
    extras.houseSelect.disabled = readOnly;
    extras.houseSelect.value = node.houseState === true ? 'on' : 'off';

    const model = derivedModel(node);
    const prob = fields.probability.control;
    prob.readOnly = !!model;
    // FTA: a node with children is calculated from them, and its own
    // probability is not used (Validation: PARENT_PROBABILITY_IGNORED). The
    // box says so instead of looking like the number that counts. An event
    // tree uses every node's probability.
    const unused = !model && n > 0 && store.metadata().mode !== 'ETA';
    prob.parentNode.classList.toggle('is-unused', unused);
    probNote.hidden = !model && !unused;
    if (model) probNote.textContent = t('event.derivedNote', { model: model });
    else probNote.textContent = unused ? t('details.probabilityUnused') : '';
  }

  /** Why `text` cannot be the vote count of a gate with `n` children, or '' when it can. */
  function kProblem(text, n) {
    if (n < 1) return t('gate.kNoChildren');
    const value = Number(text);
    if (!Number.isInteger(value) || value < 1 || value > n) return t('gate.kRange', { n: n });
    return '';
  }

  extras.kInput.addEventListener('input', () => {
    typed('k');
  });
  extras.kInput.addEventListener('blur', () => commitField('k'));
  extras.kInput.addEventListener('keydown', (event) => {
    if (event.key === 'Enter') {
      event.preventDefault();
      extras.kInput.blur();
    } else if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      discard('k');
    }
  });
  // A refused change is reported by send(); when its answer is in, settle() redraws the
  // select from what the node is expected to hold, so it goes back to the stored value
  // and the rejection needs no handling here.
  const refusedAlready = () => {};
  extras.transferSelect.addEventListener('change', () => {
    const value = extras.transferSelect.value;
    save({ transferTo: value === '' ? null : value }).catch(refusedAlready);
  });
  extras.kindSelect.addEventListener('change', () => {
    const value = extras.kindSelect.value;
    save({ eventKind: value === 'basic' ? null : value }).catch(refusedAlready);
  });
  extras.houseSelect.addEventListener('change', () => {
    save({ houseState: extras.houseSelect.value === 'on' }).catch(refusedAlready);
  });

  const linksTitle = el('h3', { class: 'fta-details-links-title' });
  const linksSection = el('div', { hidden: true }, [linksTitle, linksEditor.element]);

  function relabel() {
    panel.setAttribute('aria-label', t('details.aria'));
    idLabel.data = t('details.nodeId') + ' ';
    calcLabel.data = t('details.calculated') + ' ';
    zeroFlag.textContent = t('details.zeroFlag');
    empty.textContent = t('details.empty');
    linksTitle.textContent = t('details.links');
    for (const key of Object.keys(fields)) {
      fields[key].label.textContent = t(fields[key].spec.label);
    }
    relabelExtras();
    const node = expectedNode();
    if (node) {
      syncGateOptions(fields.logicGate.control, displayValue(node, 'logicGate'));
      updateExtras(node);
      relabelErrors();
    }
    linksEditor.relabel();
  }

  /**
   * The message beside a refused entry is said again in the current language. A message
   * the server wrote is left as it is: only a refusal this panel itself words is redone.
   */
  function relabelErrors() {
    for (const key of Object.keys(fields)) {
      if (!fields[key].refused) continue;
      const result = validateField(key, fields[key].control.value);
      if (!result.ok) setFieldError(key, result.message);
    }
  }

  panel.appendChild(meta);
  panel.appendChild(banner);
  panel.appendChild(empty);
  panel.appendChild(form);
  panel.appendChild(linksSection);

  /* ---- state ---- */

  /**
   * The saves sent from this panel whose result the store does not show yet, oldest
   * first. An entry holds the node and document it is for (`id`, `serial`), the
   * `patch` that was sent, the text typed into each box it came from (`texts`, by
   * field key), the node's name for messages, and `waiting` (true until its answer
   * is in). send() installs only the newest answer, so an accepted entry stays listed
   * until no save is waiting: the list and the store then agree again.
   */
  let onWay = [];
  let renderedId = null;
  // The node as the form last drew it: the entries still in a box belong to it.
  let renderedNode = null;
  let renderedSerial;
  let listSignature = null;

  function currentId() {
    const id = store.selectedId;
    return id === null || id === undefined ? null : String(id);
  }

  function currentNode() {
    const id = currentId();
    if (!id) return null;
    try {
      return store.findNode(id) || null;
    } catch (err) {
      return null;
    }
  }

  function setBanner(message) {
    banner.textContent = message || '';
    banner.hidden = !message;
  }

  function setFieldError(key, message) {
    const field = fields[key];
    if (!field) return;
    field.error.textContent = message || '';
    field.error.hidden = !message;
    field.control.setAttribute('aria-invalid', message ? 'true' : 'false');
  }

  const serialNow = () => (store.state ? store.state.documentSerial : undefined);

  /**
   * The node as it will be once the saves on their way are in: the stored node with
   * the patches of `onWay` for this node and document applied. Everything editable
   * reads this; only the calculated values come from the store itself.
   */
  function expectedNode() {
    const node = currentNode();
    if (!node) return null;
    const out = { ...node };
    for (const entry of onWay) {
      if (entry.id === String(node.id) && entry.serial === serialNow()) Object.assign(out, entry.patch);
    }
    return out;
  }

  /** A number box that is never shown: it says what a number box holds after text is put into it. */
  const numberProbe = el('input', { type: 'number' });

  /**
   * `text` as the box holds it: a textarea has LF line ends, a one-line box has no line
   * breaks, a number box is empty when the text is no number.
   */
  function boxText(field, text) {
    if (field.spec.kind === 'textarea') return lineEndsToLf(text);
    if (field.spec.kind === 'count') {
      numberProbe.value = text;
      return numberProbe.value;
    }
    return field.spec.kind === 'text' ? String(text).replace(/[\r\n]/g, '') : text;
  }

  /**
   * True when the user has typed into the box since it was last filled. A number box
   * reports '' for letters that are no number ("2e"), so its own bad-input flag counts too.
   */
  const typing = (field) => field.control.value !== field.base
    || (field.spec.kind === 'count' && !!field.control.validity && field.control.validity.badInput);

  /** Flag a box that holds typing or a refused entry, and the form while a save is on its way. */
  function mark(key) {
    const field = fields[key];
    if (typing(field) || field.refused) field.control.dataset.dirty = 'true';
    else delete field.control.dataset.dirty;
    markForm();
  }

  function markForm() {
    if (onWay.length) form.dataset.dirty = 'true';
    else delete form.dataset.dirty;
  }

  /** The user typed into a box: typing replaces a refused entry. */
  function typed(key) {
    fields[key].refused = false;
    setFieldError(key, '');
    mark(key);
  }

  /** Escape: the box goes back to what the node is expected to hold. */
  function discard(key) {
    const now = expectedNode();
    if (now) populate(key, displayValue(now, key));
  }

  /** Fill a box with `value` (a displayValue) and make it clean. The control is written only when its text changes, so a caret stays where it is. */
  function populate(key, value) {
    const field = fields[key];
    if (field.spec.kind === 'gate') syncGateOptions(field.control, value);
    else if (value !== field.raw || typing(field)) field.control.value = value;
    field.raw = value;
    field.base = boxText(field, value);
    field.refused = false;
    setFieldError(key, '');
    mark(key);
  }

  /** True when the node's own state decides the box (a derived probability, a vote count of a gate that is not a vote). */
  function locked(key, now) {
    return key === 'probability' ? derivedModel(now) !== null : key === 'k' && effectiveGate(now) !== 'KOFN';
  }

  /**
   * One redraw rule for every box. A box that holds typing or a refused entry keeps it
   * (`own` is true when the redraw is the answer to this panel's own save: the entry
   * stays). It is replaced, and the entry reported, when the box is not in focus and
   * the node's state decides it, or when a refused entry meets a value that changed
   * for another reason (another tab, Undo). Any other box is filled with `now`.
   */
  function refresh(key, now, own) {
    const field = fields[key];
    const want = displayValue(now, key);
    const kept = typing(field) || field.refused;
    if (!kept || field.spec.kind === 'gate' || field.control.value === boxText(field, want)) {
      populate(key, want);
      return;
    }
    const elsewhere = document.activeElement !== field.control;
    if (elsewhere && (locked(key, now) || (field.refused && !own && want !== field.raw))) {
      reportDropped(key, field.control.value, now.name, !validateField(key, field.control.value).ok);
      populate(key, want);
      return;
    }
    field.raw = want;
    field.base = boxText(field, want);
    mark(key);
  }

  function clearErrors() {
    setBanner('');
    for (const key of Object.keys(fields)) setFieldError(key, '');
    linksEditor.setStatus('', false);
  }

  /* ---- writing ---- */

  /**
   * PATCH one or more fields. The response is the full post-mutation view, so
   * the store is refreshed from it rather than from a follow-up GET. Queued
   * behind every earlier commit; see `pending` above.
   */
  function send(patch) {
    const id = currentId();
    if (!id) return Promise.resolve();
    setBanner('');
    sequence += 1;
    const seq = sequence;
    const request = pending.then(async () => {
      try {
        const result = await api.patch('/nodes/' + encodeURIComponent(id), patch);
        if (seq === sequence) {
          heldBack = null;
          store.applyMutation(result);
        } else {
          heldBack = result;
        }
        return result;
      } catch (err) {
        // Earlier successes were held back for this, the newest commit. It
        // was refused, so install the last of them: otherwise the store would keep
        // a view the server had replaced (old name shown, badge "Saved").
        if (seq === sequence && heldBack) {
          const view = heldBack;
          heldBack = null;
          store.applyMutation(view);
        }
        showError(err, t('details.saveFailed'));
        throw err;
      }
    });
    // The chain itself must never reject, or every later commit would be skipped.
    pending = request.then(
      () => undefined,
      () => undefined
    );
    return request;
  }

  /**
   * Send `patch` as a save that is on its way until its answer is in. `texts` holds the
   * text typed into the box (by field key) so a refused entry can be put back.
   */
  function save(patch, texts) {
    const entry = { id: currentId(), serial: serialNow(), patch, texts: texts || {}, name: fields.name.raw || '', waiting: true };
    onWay.push(entry);
    const request = send(patch);
    request.then(() => settle(entry, null), (err) => settle(entry, err));
    return request;
  }

  /**
   * A save's answer is in (send() has installed the view it needed). A refused entry
   * leaves the list at once; the form shows the node as it now is expected to be. A box
   * the refused text came from shows the text again, with the message, unless the user
   * typed on or a later save of the same box made the text moot. A refusal for a node
   * or document other than the shown one puts nothing on the form: it is reported by name.
   */
  function settle(entry, err) {
    entry.waiting = false;
    if (err) onWay = onWay.filter((s) => s !== entry);
    if (!onWay.some((s) => s.waiting)) onWay = [];
    const now = expectedNode();
    const here = Boolean(now) && entry.id === String(now.id) && entry.serial === serialNow() && renderedId === entry.id;
    if (err && here) {
      const message = errorMessage(err, t('details.saveFailed'));
      setBanner(message);
      for (const key of Object.keys(entry.texts)) {
        const field = fields[key];
        const want = displayValue(now, key);
        if (typing(field) || want === field.raw) continue;
        field.raw = want;
        field.base = boxText(field, want);
        field.control.value = entry.texts[key];
        field.refused = true;
        setFieldError(key, message);
      }
    } else if (err) {
      // A sent entry passed the rules: it is lost, not invalid.
      for (const key of Object.keys(entry.texts)) reportDropped(key, entry.texts[key], entry.name, false);
    }
    update(true);
    markForm();
  }

  /**
   * Let Save/export wait for the queue. The focused field is committed
   * first so a value typed but not yet blurred is included in the flush.
   */
  function onFlush(event) {
    const detail = event && event.detail;
    if (!detail || !Array.isArray(detail.promises)) return;
    const active = document.activeElement;
    for (const key of Object.keys(fields)) {
      if (fields[key].control === active) commitField(key);
    }
    detail.promises.push(pending);
  }

  /**
   * Validate one field and return `{ok, value}` in the shape the API wants. The vote count
   * is judged for `node` (default: the node the panel expects to show).
   */
  function validateField(key, raw, node) {
    switch (key) {
      case 'probability':
        return parseProbability(raw);
      case 'logicGate':
        return validateGate(raw, { advanced: isAdvancedMode() });
      case 'name': {
        const name = sanitizeName(raw);
        if (!name) return { ok: false, message: t('dialog.nameRequired') };
        return { ok: true, value: name };
      }
      case 'type': {
        const type = String(raw === null || raw === undefined ? '' : raw).trim();
        if (!type) return { ok: false, message: t('dialog.typeRequired') };
        return { ok: true, value: type };
      }
      case 'k': {
        const text = String(raw || '').trim();
        const problem = kProblem(text, childCount(node === undefined ? expectedNode() : node));
        return problem ? { ok: false, message: problem } : { ok: true, value: Number(text) };
      }
      default:
        return { ok: true, value: String(raw === null || raw === undefined ? '' : raw) };
    }
  }

  /** A textarea reports line ends as LF; a stored text may have CRLF. */
  function lineEndsToLf(text) {
    return String(text).replace(/\r\n?/g, '\n');
  }

  /** True when the validated value is already what the node holds. */
  function unchanged(node, key, value) {
    switch (key) {
      case 'probability':
        // A derived value is read-only; its formatted text never "changes" it.
        return derivedModel(node) ? true : Number(node.probability) === value;
      case 'k':
        return node.k === value;
      case 'logicGate':
        return effectiveGate(node) === value;
      case 'notes':
        return lineEndsToLf(displayValue(node, key)) === lineEndsToLf(value);
      case 'name':
        return sanitizeName(node.name) === value;
      case 'type':
        return String(node.type === undefined || node.type === null ? '' : node.type).trim() === value;
      default:
        return displayValue(node, key) === value;
    }
  }

  /**
   * The PATCH for a gate change. A legacy node choosing AND/OR keeps writing
   * only `logicGate`; anything with (or getting) a `gateType` writes that and
   * the server projects `logicGate`. Leaving KOFN/TRANSFER drops the now
   * meaningless `k`/`transferTo`; entering KOFN seeds k = majority of n.
   */
  function gatePatch(node, gate) {
    const before = effectiveGate(node);
    const hasType = node.gateType !== undefined && node.gateType !== null && node.gateType !== '';
    const patch = {};
    if (BASIC_GATES.indexOf(gate) !== -1 && !hasType) patch.logicGate = gate;
    else patch.gateType = gate;
    if (before === 'KOFN' && gate !== 'KOFN' && node.k !== undefined && node.k !== null) patch.k = null;
    if (before === 'TRANSFER' && gate !== 'TRANSFER' && node.transferTo) patch.transferTo = null;
    if (gate === 'KOFN' && (node.k === undefined || node.k === null)) {
      const n = childCount(node);
      if (n > 0) patch.k = Math.floor(n / 2) + 1;
    }
    return patch;
  }

  /**
   * The box was left (or its select changed): send what it holds when it differs from the
   * node's expected state. The box then shows the normalised value at once, not at the
   * answer, and the entry is on the way until the answer is in. A value the client
   * refuses stays in the box with its message.
   */
  function commitField(key) {
    const now = expectedNode();
    const field = fields[key];
    if (!now || !field || field.control.disabled) return;
    if (!typing(field) && !field.refused) return;
    if (!typing(field)) { typed(key); return; }
    if (locked(key, now)) {
      reportDropped(key, field.control.value, now.name, !validateField(key, field.control.value).ok);
      populate(key, displayValue(now, key));
      return;
    }
    const text = field.control.value;
    const result = validateField(key, text);
    if (!result.ok) {
      field.refused = true;
      setFieldError(key, result.message);
      mark(key);
      return;
    }
    if (!unchanged(now, key, result.value)) {
      save(key === 'logicGate' ? gatePatch(now, result.value) : { [key]: result.value },
        field.spec.kind === 'gate' ? {} : { [key]: text });
    }
    populate(key, displayValue(expectedNode(), key));
    if (key === 'logicGate') updateExtras(expectedNode());
  }

  /**
   * The selection is moving on (or the node is gone) while a box still holds typing or a
   * refused entry: say what is being dropped, with the text, before the form is filled
   * with the next node. Without this "0.5.1" typed for a probability would vanish on the click
   * that selected another row, and the old value would stay, with nothing to show the entry
   * had not been taken.
   */
  function warnDropped() {
    const name = fields.name.raw || String(renderedId);
    for (const key of Object.keys(fields)) {
      const field = fields[key];
      if (field.spec.kind === 'gate' || !(typing(field) || field.refused)) continue;
      reportDropped(key, field.control.value, name, !validateField(key, field.control.value, renderedNode).ok);
    }
  }

  /**
   * Say that an entry is not saved and is being replaced by what the node holds. The
   * caller says whether the rules refuse the entry for the node it belongs to (`invalid`):
   * it is then called an invalid value. Any other (a valid entry whose save failed or was
   * overtaken) is only reported as dropped.
   */
  function reportDropped(key, value, name, invalid) {
    const label = t(fields[key].spec.label);
    const message = t(invalid ? 'details.notSaved' : 'details.notSavedText', { field: label, value: value, name: name });
    const shell = window.ftaShell;
    if (shell && typeof shell.toast === 'function') shell.toast(message, 'warn');
    else showNotice(message);
  }

  /** The tree's lead row: where the focus goes once a field is committed by Enter. */
  function treeLeadRow() {
    const tree = document.getElementById('tree-root');
    return tree ? tree.querySelector('[role="treeitem"][tabindex="0"]') : null;
  }

  for (const key of Object.keys(fields)) {
    const field = fields[key];
    const control = field.control;
    if (key === 'k') continue;

    if (field.spec.kind === 'gate') {
      control.addEventListener('change', () => {
        commitField(key);
      });
    } else {
      control.addEventListener('blur', () => commitField(key));
      control.addEventListener('input', () => {
        typed(key);
      });
      control.addEventListener('keydown', (event) => {
        // Enter/Escape that confirm or cancel a Japanese conversion stay the IME's.
        if (isImeKey(event)) return;
        if (event.key === 'Enter' && field.spec.kind !== 'textarea') {
          event.preventDefault();
          // A value that will be refused keeps the caret, to be corrected.
          if (!validateField(key, control.value).ok) {
            commitField(key);
            return;
          }
          // Committed: the focus goes back to the node's row in the tree, so
          // the arrows, F2, Ctrl+A and Ctrl+Z work at once. A bare blur would
          // leave it on <body>, where the next key does nothing. Moving the focus
          // is what commits (the blur listener above).
          const row = treeLeadRow();
          if (row) row.focus();
          else control.blur();
        } else if (event.key === 'Escape') {
          // Escape here means "discard my typing", not "dismiss the toast".
          event.preventDefault();
          event.stopPropagation();
          discard(key);
        }
      });
    }
  }

  /* ---- reading ---- */

  /** The calculated value, the note beside it and the common-cause block for `node`. */
  function renderCalculated(node) {
    const calculated =
      node.calculatedProbability === undefined || node.calculatedProbability === null
        ? node.probability
        : node.calculatedProbability;
    // The top event: when the headline is the MCUB (repeated events, XOR),
    // the root shows it, as the top bar and the diagram's top box do, with
    // its own tree-walk value beside it. Every other node is a tree-walk
    // value: a cut-set value per gate would be one expansion per gate.
    const tree = store.state && store.state.tree;
    const isRoot = Boolean(tree) && String(tree.id) === String(node.id);
    const shell = window.ftaShell;
    const head = isRoot && shell && typeof shell.rootHeadline === 'function' ? shell.rootHeadline() : null;
    // No number (the cut sets failed on a tree where the tree walk is wrong, the answer
    // for this tree has not arrived yet, or it could not be checked): a dash, with the
    // tree walk named as such. A capped MCUB is an estimate and says so. While the
    // answer for the edited tree is on its way the previous state stays, marked updating.
    // The document's limits cut the cut sets short: the note says so in every mode, and its
    // title says which limits (no cut set left: no number).
    const limited = Boolean(head) && !head.updating && (Boolean(head.truncated) || (Boolean(head.incomplete) && Boolean(head.noneLeft)));
    const headKey = !head ? ''
      : head.pending ? 'Pending'
      : head.unchecked ? 'Unchecked'
      : head.incomplete ? (limited ? 'NoneLeft' : 'Incomplete')
      : head.truncated ? 'Truncated'
      : head.capped ? 'Capped'
      : 'Mcub';
    const limitsText = limited && shell && typeof shell.limitsNote === 'function'
      ? shell.limitsNote({ ...head, noneLeft: Boolean(head.incomplete) })
      : '';
    const noValue = head && (head.value === null || head.value === undefined);
    calcOut.textContent = noValue ? '—' : formatProbability(head ? head.value : calculated);
    calcNote.hidden = !head;
    calcNote.textContent = head
      ? ' ' + t('details.calc' + headKey, { walk: formatProbability(calculated) })
        + (head.updating ? ' · ' + t('details.calcUpdating') : '')
      : '';
    if (limitsText) calcNote.title = limitsText;
    else if (head) calcNote.title = t('details.calc' + headKey + 'Title');
    else calcNote.removeAttribute('title');
    // A gate above a CCF member shows the cut-set value including CCF, n/a
    // (CCF), or a dash while that is loading -- never its tree-walk value.
    // A leaf with links is such a gate too.
    const hasBelow = (node.children && node.children.length) || (Array.isArray(node.links) && node.links.length);
    if (shell && typeof shell.ccfGate === 'function' && hasBelow) {
      const gate = shell.ccfGate(node.id);
      if (gate) {
        calcOut.textContent = gate.method === 'mcub' ? formatProbability(gate.value) : t('details.ccfNa');
        calcNote.hidden = gate.method !== 'mcub';
        const gateLimits = gate.method === 'mcub' && gate.truncated && typeof shell.headlineLimitsNote === 'function'
          ? shell.headlineLimitsNote() : '';
        calcNote.textContent = gate.method === 'mcub'
          ? ' ' + t(gate.truncated ? 'details.ccfMcubTruncated' : 'details.ccfMcub') : '';
        if (gateLimits) calcNote.title = gateLimits;
        else calcNote.removeAttribute('title');
      } else if (typeof shell.ccfGatePending === 'function' && shell.ccfGatePending(node.id)) {
        calcOut.textContent = '—';
      }
    }
    updateCcfRow(node);
  }

  /**
   * Redraw the panel from the store. `own` is true when the redraw is the answer to one
   * of this panel's own saves: a refused entry is then kept, not reported as replaced.
   */
  function update(own) {
    const id = currentId();
    const node = currentNode();
    // Another document is a change of node too, whatever the id of its top event.
    const serial = store.state ? store.state.documentSerial : undefined;
    const switched = id !== renderedId || (renderedId !== null && serial !== renderedSerial);
    if (switched && renderedId !== null) warnDropped();
    renderedSerial = serial;

    if (!node) {
      renderedId = null;
      renderedNode = null;
      if (ccfRow) ccfRow.hidden = true;
      empty.hidden = false;
      form.hidden = true;
      linksSection.hidden = true;
      idOut.textContent = '—';
      calcOut.textContent = '—';
      calcNote.hidden = true;
      zeroFlag.hidden = true;
      if (switched) clearErrors();
      markForm();
      return;
    }

    empty.hidden = true;
    form.hidden = false;
    linksSection.hidden = false;
    if (switched) clearErrors();

    idOut.textContent = String(node.id);
    renderCalculated(node);

    const zeroNodes = (store.state && store.state.zeroNodes) || [];
    zeroFlag.hidden = !(Array.isArray(zeroNodes) && zeroNodes.map(String).indexOf(String(node.id)) !== -1);

    const now = expectedNode();
    updateExtras(now);
    for (const key of Object.keys(fields)) {
      if (switched) populate(key, displayValue(now, key));
      else refresh(key, now, own === true);
    }

    if (switched) linksEditor.setSelfId(node.id);
    if (switched || linksKey(now.links) !== linksKey(linksEditor.getLinks())) {
      linksEditor.setLinks(now.links);
    }

    const signature = nodeListSignature();
    if (switched || signature !== listSignature) {
      listSignature = signature;
      linksEditor.reload();
    }

    renderedId = id;
    renderedNode = now;
  }

  relabel();
  const unsubscribe = store.subscribe(update);
  update();
  // The texts built from the node (the note beside the calculated value, the
  // common-cause block) follow the language as well as the labels. Only texts
  // are rebuilt: a box holding an entry that was refused keeps it.
  const onLanguage = () => {
    relabel();
    const node = currentNode();
    if (node) renderCalculated(node);
  };
  window.addEventListener('fta:language', onLanguage);
  window.addEventListener('fta:flush', onFlush);
  // Advanced switch: rebuild the gate list and the read-only state.
  const onAdvanced = () => {
    const node = currentNode();
    if (!node) return;
    populate('logicGate', displayValue(expectedNode(), 'logicGate'));
    updateExtras(expectedNode());
  };
  window.addEventListener('fta:advanced', onAdvanced);
  // The headline arrives ~0.4 s after the tree: the root's value follows it.
  const onHeadline = () => {
    const node = currentNode();
    const tree = store.state && store.state.tree;
    if (node && tree && String(tree.id) === String(node.id)) update();
    else if (node && memberMap(store.state && store.state.analysis).size) update();
  };
  window.addEventListener('fta:headline', onHeadline);
  // CCF groups: which groups are applied arrives after the tree does.
  window.addEventListener('fta:ccf', onHeadline);

  return {
    refresh: () => update(),
    destroy() {
      if (typeof unsubscribe === 'function') unsubscribe();
      window.removeEventListener('fta:language', onLanguage);
      window.removeEventListener('fta:flush', onFlush);
      window.removeEventListener('fta:advanced', onAdvanced);
      window.removeEventListener('fta:headline', onHeadline);
      window.removeEventListener('fta:ccf', onHeadline);
      clear(panel);
      if (panel.parentNode === container) container.removeChild(panel);
    },
  };
}
