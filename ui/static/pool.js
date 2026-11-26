// The pool: the programs a search starts from, when its workflow names other runs' records among its folders (a folder
// that is a run's rounds/, not the search's own: matching-search.yaml's pool_records_*). Each is round 1 of its run, read
// through the workflow file its run.json names, with /api/rounds. The Programs page lists them (and compares them); the
// Rounds page draws them as the references of the trajectory.

import { get } from './api.js';
import { outline, localPath } from './store.js';

async function readJson(path) {
  try {
    const text = (await get('/api/file', { path })).text;
    return text ? JSON.parse(text) : null;
  } catch (error) {
    return null;
  }
}

// What the workflow's steps read (their reads formulas), in one text: a compared run whose folder a step reads is in the
// pool (the search's proposer reads its records); one that no step reads is only compared (matching-search.yaml's
// pool_records_leda, the LEDA library's matching: beside the pool in the pages, but not the search's reference).
function readsText() {
  const steps = (outline() || {}).steps || [];
  return steps.flatMap((step) => (step.fields || []).filter((field) => field.key === 'reads')
    .flatMap((field) => (Array.isArray(field.value) ? field.value : [field.value]))).join('\n');
}

// [{key, run, name, label, config, index, entry, read}]: key 'pool:<run folder>', name the run folder's name, label that
// name without the prefix the pool's names share (matching-pool-fable -> fable), config the run's workflow file, index its
// /api/rounds answer, entry its round 1 (else its first round), read whether a step reads it (the pool proper) or not (a
// run only compared). `index` is the search's own /api/rounds answer.
export async function loadPool(index) {
  const fields = (((outline() || {}).sections || {}).folders || {}).fields || [];
  const reads = readsText();
  const own = String((index && index.rounds_folder) || '').replace(/\/+$/, '');
  const found = [];
  for (const field of fields) {
    const folder = String(field.resolved || '').replace(/\/+$/, '');
    if (!folder.endsWith('/rounds') || folder === own || found.some((item) => item.index.rounds_folder === folder)) continue;
    const run = folder.slice(0, -'/rounds'.length);
    const record = await readJson(`${run}/run.json`);
    if (!record || !record.workflow) continue;
    // (a run pulled from git recorded the workflow file's path in the checkout it was made in)
    const config = localPath(record.workflow);
    try {
      const answer = await get('/api/rounds', { config });
      const entry = (answer.rounds || []).find((item) => item.round === 1) || (answer.rounds || [])[0];
      const read = new RegExp(`\\bfolders\\.${field.key}\\b`).test(reads);
      if (entry) found.push({ key: `pool:${run}`, run, name: run.split('/').pop(), config, index: answer, entry, read });
    } catch (error) { /* a run the page cannot read is left out */ }
  }
  const names = found.map((item) => item.name);
  let prefix = names.length > 1 ? names.reduce((a, b) => { let i = 0; while (i < a.length && a[i] === b[i]) i += 1; return a.slice(0, i); }) : '';
  prefix = prefix.slice(0, prefix.lastIndexOf('-') + 1);
  found.forEach((item) => { item.label = item.name.slice(prefix.length) || item.name; });
  return found;
}
