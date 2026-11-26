// One instance (a graph) in a drawer: what its card (<id>.md in the problems folder) says, laid out. Its description (the
// paragraph under the title: what the graph is and where it comes from), its size (nodes, edges or arcs, the average
// degree), the maximum matching when the card gives it (and the share of the nodes it covers), its scale and recipe, every
// other line of the card, and the card itself. Opened from the Programs page's Compare chart (a row: with the chosen
// programs' times on it) and from the Rounds table (an instance's name). The cards are in git with the runs, so a checkout
// pulled from GitHub shows them although the graphs are not there.

import { get } from '../api.js';
import { h, kv, note, spinner, replace, openDialog } from '../ui.js';
import { document_ } from '../text.js';
import { configPath } from '../store.js';
import { secondsText } from '../figures.js';

const number = (text) => Number(String(text).replace(/[,\s]/g, ''));
const grouped = (value) => (Number.isFinite(value) ? value.toLocaleString('en-US') : '');
const plain = (text) => String(text).replace(/`/g, '').trim();

// What a card says: { title, description, lines: [[key, value]], nodes, links, unit ('edges' or 'arcs'), maximum, extra }.
// A card is a title (# id), a paragraph, and lines "- Key: value"; the Graph line gives the size ("<file>, N nodes, M edges
// (or arcs)[, source s]") and the Maximum matching line its size ("K edges").
export function cardFacts(text) {
  const lines = String(text || '').replace(/\r\n/g, '\n').split('\n');
  const title = ((lines.find((line) => line.startsWith('# ')) || '').slice(2)).trim();
  const paragraphs = lines.join('\n').split(/\n\s*\n/).map((part) => part.trim()).filter(Boolean);
  const description = paragraphs.find((part) => !part.startsWith('#') && !part.startsWith('- ')) || '';
  const facts = { title, description, lines: [], nodes: NaN, links: NaN, unit: '', maximum: NaN, extra: '' };
  for (const line of lines) {
    const found = line.match(/^\s*[-*]\s+([^:]+):\s*(.*)$/);
    if (!found) continue;
    const key = found[1].trim();
    const value = found[2].trim();
    facts.lines.push([key, value]);
    if (/^graph$/i.test(key)) {
      const size = value.match(/([\d,]+)\s+nodes?,\s*([\d,]+)\s+(edges?|arcs?)/i);
      if (size) {
        facts.nodes = number(size[1]);
        facts.links = number(size[2]);
        facts.unit = /^arc/i.test(size[3]) ? 'arcs' : 'edges';
        facts.extra = plain(value.slice(value.indexOf(size[0]) + size[0].length).replace(/^[,\s]+/, ''));
      }
    }
    if (/^maximum matching$/i.test(key)) {
      const size = value.match(/([\d,]+)/);
      if (size) facts.maximum = number(size[1]);
    }
  }
  return facts;
}

// The drawer. `statement`: the card's text when the page has it (else it is read from /api/problem); `config`: the workflow
// file whose problems folder holds the card (the selected one by default); `times`: [{label, color, seconds, note}], the
// chosen programs' times on it (the Compare chart), fastest first.
export async function openInstance(id, { statement = null, config = null, times = null } = {}) {
  const body = h('div', { class: 'stack' }, spinner('Reading its card'));
  openDialog({ title: id, subtitle: 'An instance of the problem folder: its card (the graph itself is not shown)', drawer: true, body });
  let text = statement;
  if (text === null || text === undefined) {
    try {
      const answer = await get('/api/problem', { config: config || configPath(), id });
      text = (answer && answer.problem && (answer.problem.statement || answer.problem.text)) || '';
    } catch (error) {
      replace(body, note('info', `No card for ${id} in the problems folder: ${error.message || error}`));
      return;
    }
  }
  replace(body, instanceBody(id, text, times));
}

function instanceBody(id, text, times) {
  if (!String(text || '').trim()) return note('info', `${id} has no card: its file in the problems folder is empty.`);
  const facts = cardFacts(text);
  const sized = Number.isFinite(facts.nodes) && Number.isFinite(facts.links) && facts.nodes > 0;
  // The average degree: 2m/n for an undirected graph (edges), m/n out-arcs per node for a directed one (arcs).
  const degree = sized ? (facts.unit === 'arcs' ? facts.links / facts.nodes : (2 * facts.links) / facts.nodes) : NaN;
  const covered = Number.isFinite(facts.maximum) && sized ? (2 * facts.maximum) / facts.nodes : NaN;
  const shown = new Set(['graph', 'maximum matching']);
  const rows = [
    ['Nodes', sized ? grouped(facts.nodes) : null],
    [facts.unit === 'arcs' ? 'Arcs' : 'Edges', sized ? grouped(facts.links) : null],
    ['Average degree', Number.isFinite(degree) ? `${degree.toFixed(2)}${facts.unit === 'arcs' ? ' arcs out of a node' : ''}` : null],
    ['Maximum matching', Number.isFinite(facts.maximum) ? `${grouped(facts.maximum)} edges${Number.isFinite(covered) ? `, covering ${(100 * covered).toFixed(1)}% of the nodes` : ''}` : null],
    ['Also', facts.extra || null],
    ...facts.lines.filter(([key]) => !shown.has(key.toLowerCase())).map(([key, value]) => [key, h('span', { class: /recipe/i.test(key) ? 'mono small' : null }, plain(value))]),
    ['File', (facts.lines.find(([key]) => /^graph$/i.test(key)) || [null, ''])[1].match(/`([^`]+)`/) ? h('span', { class: 'mono small' }, (facts.lines.find(([key]) => /^graph$/i.test(key))[1].match(/`([^`]+)`/) || [])[1]) : null],
  ];
  return h('div', { class: 'stack' },
    facts.description ? h('p', null, facts.description) : null,
    kv(rows),
    times && times.length ? h('div', { class: 'stack' }, h('h3', null, 'The chosen programs on it'),
      h('div', { class: 'table-wrap' }, h('table', { class: 'dense' },
        h('thead', null, h('tr', null, h('th', null, 'Program'), h('th', { class: 'num' }, 'Mean CPU time of its correct runs'), h('th', null, ''))),
        h('tbody', null, times.map((item) => h('tr', null,
          h('td', null, h('span', { class: 'row', style: { gap: '6px' } }, h('i', { class: 'swatch', style: { background: item.color, borderRadius: '50%' } }), item.label)),
          h('td', { class: 'num' }, Number.isFinite(item.seconds) ? secondsText(item.seconds) : '–'),
          h('td', { class: 'small muted' }, item.note || ''))))))) : null,
    h('details', null, h('summary', { class: 'small' }, 'The card itself'), document_(text, { label: `${id}.md`, name: `${id}.md` })));
}
