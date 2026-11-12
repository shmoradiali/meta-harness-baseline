// What the selected workflow file says, read from its outline (GET /api/workflow): its flows, nodes, steps, models and
// folders, and the same in words for the page (the diagram's boxes, the dialogs' "what runs next", the Guide). Nothing
// here adds workflow knowledge of its own: every sentence is made of the file's own titles, kinds, models and numbers.
// (One sentence says what Codex does with a setting of the file: SUB_AGENTS_WORDS.)

export const BACKENDS = { claude: 'Claude Code', codex: 'Codex' };

// The value of one key of an outline entry (a model, a flow, a node or a step), or undefined.
export function field(entry, key) {
  const found = ((entry && entry.fields) || []).find((item) => item.key === key || item.path === `${entry.path}.${key}`);
  return found ? found.value : undefined;
}

// The flow a search runs (`run.py search`): the one named search, else the first one that keeps rounds.
export function searchFlowName(outline) {
  const flows = (outline && outline.flows) || {};
  if (flows.search) return 'search';
  const byRounds = Object.keys(flows).find((name) => (flows[name].nodes || []).some((node) => node.new_round));
  return byRounds || Object.keys(flows)[0] || null;
}

export function flowOf(outline, name) {
  return (outline && outline.flows && name && outline.flows[name]) || null;
}

// A step defined under steps:, by its name.
export function stepOf(outline, name) {
  return ((outline && outline.steps) || []).find((step) => step.id === name) || null;
}

// The search flow's review of each proposal (the code search's guarantee check): { review, proposal }, the first ask step
// that sets `feedback` (its verdict: '' accepts, else the reasons the next proposal is given) and the ask step of the nodes
// whose arrows lead to the review's node (Propose and Revise both run `proposal`); nulls when the flow has no review.
export function reviewSteps(outline) {
  const steps = (outline && outline.steps) || [];
  const review = steps.find((step) => step.kind === 'ask' && (step.fields || []).some((item) => String(item.path || '').endsWith('.set.feedback')));
  const flow = flowOf(outline, searchFlowName(outline));
  if (!review || !flow) return { review: null, proposal: null };
  const nodes = flow.nodes || [];
  const reviewing = nodes.filter((node) => (node.steps || []).includes(review.id)).map((node) => node.id);
  const proposal = nodes.filter((node) => (node.next || []).some((arrow) => reviewing.includes(arrow.go)))
    .flatMap((node) => node.steps || []).find((name) => (stepOf(outline, name) || {}).kind === 'ask') || null;
  return { review: review.id, proposal };
}

// The folder name of a step's k-th visit in a round: its name, then <name>-2, <name>-3, ...
export const visitName = (step, k) => (k === 1 ? step : `${step}-${k}`);

// How many times a round ran a step, from the run index's steps of that round ({name: folder}).
export function visitsOf(steps, name) {
  return Object.keys(steps || {}).filter((key) => key === name || new RegExp(`^${name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}-\\d+$`).test(key)).length;
}

export function modelOf(outline, name) {
  return (outline && outline.models && outline.models[name]) || null;
}

// The efforts the pages offer, for every model: low to max. A workflow file may still say ultra (Codex takes it, and run.py
// warns about it), but no page offers it: a model's sub_agents switch is the plain way to Codex's sub-agents.
export const EFFORTS = ['low', 'medium', 'high', 'xhigh', 'max'];

// A list of efforts as the pages offer it: those of low to max that it holds, whatever else a server or a CLI lists.
export const offeredEfforts = (list) => (list || []).filter((name) => EFFORTS.includes(name));

// What a page says of an effort the file has that the pages do not offer (ultra), '' for one they offer.
export function unofferedEffort(path, value) {
  if (!value || EFFORTS.includes(String(value))) return '';
  return `${path} is ${value} in the file. The pages offer low to max only; run.py still takes ${value}, with a warning. For Codex's sub-agents, use the Sub-agents switch.`;
}

// What a Codex model's sub_agents switch does, in the words of the dialogs.
export const SUB_AGENTS_WORDS = 'Codex\'s sub-agents: the model can hand parts of the task to other agents at the same effort (with max, every agent runs at max). Uses more; their tokens are counted.';

// The arrows of a node: `next` is a list of {if, go, label}; the first whose `if` holds is taken.
export function arrowsOf(node) {
  return (node.next || []).filter((arrow) => arrow && arrow.go);
}

// The nodes in the order a walk from `start` first meets them (left to right in the diagram).
export function walkOrder(flow) {
  const nodes = new Map((flow.nodes || []).map((node) => [node.id, node]));
  const order = [];
  const visit = (id) => {
    if (!nodes.has(id) || order.includes(id)) return;
    order.push(id);
    for (const arrow of arrowsOf(nodes.get(id))) visit(arrow.go);
  };
  visit(flow.start);
  for (const id of nodes.keys()) visit(id);  // A node no arrow reaches still gets its box (run.py check warns about it).
  return order.map((id) => nodes.get(id));
}

// How many rounds the flow is set to (its `rounds` variable, as the file says now), or 0.
export function plannedRounds(flow) {
  const value = flow && flow.variables ? Number(flow.variables.rounds) : 0;
  return Number.isFinite(value) ? value : 0;
}

// The two nodes that frame the rounds: `first` begins each round (it has new_round: "Propose"), `last` closes the
// search (its steps choose the harness to hand over: "Final evaluate"). Either is null when the file has no such node.
export function roundNodes(outline, flow) {
  const nodes = (flow && flow.nodes) || [];
  const chooses = (node) => (node.steps || []).some((name) => (stepOf(outline, name) || {}).kind === 'choose');
  return { first: nodes.find((node) => node.new_round) || null, last: nodes.find(chooses) || null };
}

// The step that chooses the harness to hand over (kind choose), or null; and the rules it ranks the candidates by (its
// `order`: [{how: 'most', what: 'solved'}, ...]).
export function chooseStep(outline, flow) {
  const { last } = roundNodes(outline, flow);
  return (last && (last.steps || []).map((name) => stepOf(outline, name)).find((step) => step && step.kind === 'choose')) || null;
}

export function chooseOrder(step) {
  return [].concat((step && field(step, 'order')) || []).flatMap((rule) => Object.entries(rule || {}).map(([how, what]) => ({ how, what: String(what) })));
}

// The title of a node or a step as the file gives it, else its name.
export const titleOf = (entry) => (entry ? entry.title || entry.id : '');

// A model in a few words: "Claude Code · claude-opus-5-5 · max".
export function modelWords(outline, name) {
  const model = modelOf(outline, name);
  if (!model) return name ? `${name} (not in models)` : 'no model';
  return [BACKENDS[model.backend] || model.backend, model.model || 'no model set', model.effort].filter(Boolean).join(' · ');
}

// The folder a formula names (folders.<key>), as the file writes it: "../jobs" -> "jobs/".
export function folderLabel(outline, key) {
  const section = outline && outline.sections && outline.sections.folders;
  const found = ((section && section.fields) || []).find((item) => item.key === key);
  const value = found ? String(found.value) : key;
  const name = value.split(/[\\/]/).filter((part) => part && part !== '..' && part !== '.').pop() || value;
  return name + '/';
}

const FOLDER = /folders\.([A-Za-z_]\w*)/g;
const foldersIn = (value) => [...JSON.stringify(value === undefined ? '' : value).matchAll(FOLDER)].map((match) => match[1]);
// A folder a formula names, with what it adds: folders.run + "/rounds" -> "tcs2/rounds/".
const PLACE = /folders\.([A-Za-z_]\w*)(?:\s*\+\s*\\?["']\/?([^"'\\]+)\\?["'])?/g;
function placesIn(outline, value) {
  return [...JSON.stringify(value === undefined ? '' : value).matchAll(PLACE)]
    .map((match) => folderLabel(outline, match[1]) + (match[2] ? match[2].replace(/^\/+|\/+$/g, '') + '/' : ''));
}

// What a node reads and writes, from its steps' fields: a for_each's items, an ask's reads and writes (or its working
// folder), a trash's folder, a choose's own folder. Short names: "jobs/", "tcs2/rounds/".
export function nodeFolders(outline, node, round) {
  const reads = new Set();
  const writes = new Set();
  for (const name of node.steps || []) {
    const step = stepOf(outline, name);
    if (!step) continue;
    if (step.kind === 'for_each') placesIn(outline, field(step, 'items')).forEach((place) => reads.add(place));
    if (step.kind === 'ask') {
      placesIn(outline, field(step, 'reads')).forEach((place) => reads.add(place));
      placesIn(outline, field(step, 'writes')).forEach((place) => writes.add(place));
    }
    if (step.kind === 'trash') placesIn(outline, field(step, 'folder')).forEach((place) => writes.add(place));
    if (step.kind === 'choose') writes.add(`rounds/${round ? String(round).padStart(2, '0') : 'NN'}/${step.id}/`);
  }
  return { reads: [...reads], writes: [...writes] };
}

// True when the node's comment, one of its fields' comments or one of its steps' titles says PROVISIONAL.
export function provisional(outline, node) {
  const texts = [node.comment, node.title, ...(node.fields || []).map((item) => item.comment)];
  for (const name of node.steps || []) {
    const step = stepOf(outline, name);
    if (step) texts.push(step.title, step.comment);
  }
  return texts.some((text) => /provisional/i.test(String(text || '')));
}

// The model names a step calls: an ask's model, a run_harness's models, and those of a for_each's inner steps.
function modelsOfStep(step) {
  const found = [];
  if (!step) return found;
  if (step.kind === 'ask' && field(step, 'model')) found.push(field(step, 'model'));
  if (step.kind === 'run_harness') found.push(...[].concat(field(step, 'models') || []));
  for (const inner of step.do || []) found.push(...modelsOfStep(inner));
  return found;
}

// Every model a flow calls, in the order its walk meets them.
export function modelsOfFlow(outline, name) {
  const flow = flowOf(outline, name);
  if (!flow) return [];
  const found = [];
  for (const node of walkOrder(flow)) {
    for (const step of node.steps || []) {
      for (const model of modelsOfStep(stepOf(outline, step))) if (!found.includes(model)) found.push(model);
    }
  }
  return found;
}

// One step in a few words, for a box of the diagram or a dialog: "proposer · claude-opus-5-5",
// "20 problems · all at once", "copies harness_to_evaluate".
export function stepLine(outline, step, problems) {
  if (!step) return '';
  if (step.kind === 'ask') {
    const name = field(step, 'model');
    const model = modelOf(outline, name);
    return `${name || 'no model'} · ${model ? model.model : 'not in models'}${field(step, 'ultracode') ? ' · ultracode' : ''}`;
  }
  if (step.kind === 'for_each') {
    const parallel = Number(field(step, 'parallel'));
    const count = Number.isFinite(problems) && problems !== null ? `${problems} instance${problems === 1 ? '' : 's'}` : 'every item';
    return `${count} · ${parallel === 0 ? 'all at once' : Number.isFinite(parallel) && parallel > 0 ? `${parallel} at a time` : 'one at a time'}`;
  }
  if (step.kind === 'run_harness') return `runs the harness: ${[].concat(field(step, 'models') || []).join(', ')}`;
  if (step.kind === 'copy') return `copies ${field(step, 'from') || 'a folder'}`;
  if (step.kind === 'choose') {
    const order = chooseOrder(step).map(({ how, what }) => `${how} ${what}`);
    return order.length ? `chooses: ${order.join(', then ')}` : 'chooses one round';
  }
  if (step.kind === 'trash') return `moves ${foldersIn(field(step, 'folder')).map((key) => folderLabel(outline, key)).join(', ') || 'a folder'} to ${field(step, 'to') ? 'the archive' : 'the Trash'}`;
  if (step.kind === 'compute') return 'works out values';
  return step.kind || '';
}

// One step as a sentence of a dialog: its title, and who does it.
export function stepSentence(outline, step, problems) {
  if (!step) return '';
  const title = titleOf(step);
  if (step.kind === 'ask') return `${title} (${field(step, 'model') || 'no model'}: ${modelWords(outline, field(step, 'model'))}${field(step, 'ultracode') ? ' · ultracode' : ''})`;
  if (step.kind === 'for_each') {
    const inner = (step.do || []).map((child) => {
      if (child.kind === 'run_harness') {
        const names = [].concat(field(child, 'models') || []).map((name) => (modelOf(outline, name) || {}).model || name);
        return `${titleOf(child)} (${names.length === 1 ? 'base model' : 'base models'} ${names.join(', ')})`;
      }
      if (child.kind === 'ask') return `${titleOf(child)} (${modelWords(outline, field(child, 'model'))})`;
      return titleOf(child);
    });
    return `${title}: ${stepLine(outline, step, problems)}${inner.length ? ', each: ' + inner.join(', ') : ''}`;
  }
  return title;
}

// A YAML comment as help text: the rule lines (==== or ----) dropped.
export function commentText(comment) {
  return String(comment || '').split('\n').filter((line) => !/^\s*[=-]{4,}\s*$/.test(line)).join('\n').trim();
}

// The first line of a comment, for a card's subtitle.
export function commentTitle(comment) {
  return commentText(comment).split('\n')[0] || '';
}
