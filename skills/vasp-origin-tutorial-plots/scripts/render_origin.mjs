import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { access, mkdir, readFile, writeFile } from 'node:fs/promises';

const args = Object.fromEntries(process.argv.slice(2).reduce((pairs, value, i, all) => {
  if (value.startsWith('--')) pairs.push([value.slice(2), all[i + 1]?.startsWith('--') ? true : all[i + 1] ?? true]);
  return pairs;
}, []));
if (!args.plan || !args.output || !args['plugin-root'] || !args.python) {
  throw new Error('Usage: node render_origin.mjs --plan plan.json --output NEW_DIRECTORY --plugin-root PLUGIN_DIRECTORY --python PYTHON_EXE [--dry-run]');
}
const planPath = path.resolve(args.plan);
const output = path.resolve(args.output);
const plan = JSON.parse(await readFile(planPath, 'utf8'));
if (!Array.isArray(plan.plots) || !plan.plots.length || plan.plots.length > 32) throw new Error('Plan requires 1-32 plots');
const ids = new Set();
for (const p of plan.plots) {
  if (!/^[A-Za-z][A-Za-z0-9_]{0,31}$/.test(p.id) || ids.has(p.id)) throw new Error('Plot IDs must be unique safe Origin names');
  ids.add(p.id);
  p.source = path.resolve(path.dirname(planPath), p.source);
  await access(p.source);
}
await access(args.python);
const entry = path.resolve(args['plugin-root'], 'lib/plugin.js');
await access(entry);
if (args['dry-run']) {
  console.log(JSON.stringify({valid: true, plots: plan.plots.length, output, originStarted: false}));
  process.exit(0);
}
try { await access(output); throw new Error('Output directory already exists; choose a fresh directory'); }
catch (error) { if (error.code !== 'ENOENT') throw error; }
await mkdir(output, {recursive: true});
const {applyPlugin} = await import(pathToFileURL(entry).href);
const definitions = new Map();
const disposers = [];
const ctx = {
  tools: {register(def) {definitions.set(def.name, def); return () => definitions.delete(def.name);}},
  effect(fn) {const dispose = fn(); disposers.push(dispose); return dispose;},
  get() {return undefined;},
};
applyPlugin(ctx, {
  pythonPath: path.resolve(args.python), dataDir: path.join(output, '.origin-runtime'),
  allowedRoots: [...new Set([output, ...plan.plots.map(p => path.dirname(p.source))])],
  originVisible: false, defaultStyle: 'publication', logLevel: 'info',
});
const exec = {agent: {id: `tutorial-${Date.now()}`}, signal: new AbortController().signal};
const record = {plan: planPath, output, calls: [], figures: [], visualInspectionPerformed: false};
async function call(name, parameters) {
  const result = await definitions.get(name).execute(parameters, exec);
  record.calls.push({name, parameters, result});
  await writeFile(path.join(output, 'origin-results.json'), JSON.stringify(record, null, 2));
  console.log(`${name}: ${result.success ? 'ok' : 'FAILED'}`);
  if (!result.success) throw new Error(`${name}: ${JSON.stringify(result.errors)}`);
  return result;
}
try {
  await call('origin_environment_check', {probe_origin: true});
  await call('origin_project_create', {title: plan.title || 'VASP tutorial figures'});
  for (const plot of plan.plots) {
    const imported = await call('origin_data_import', {
      source: 'csv', path: plot.source, header_row: 1, name: plot.title,
      ...(plot.columns ? {columns: plot.columns} : {}),
    });
    const dataset_id = imported.result.dataset.dataset_id;
    await call('origin_data_inspect', {dataset_id, max_rows: 5});
    const graph = await call('origin_graph_create', {dataset_id, graph_name: plot.id, ...plot.graph});
    const png = path.join(output, `${plot.id}.png`);
    const pdf = path.join(output, `${plot.id}.pdf`);
    const width = plot.export_width_px || 2126;
    await call('origin_graph_export', {graph_name: graph.result.graph_name, path: png, format: 'png', width_px: width, dpi: 600});
    await call('origin_graph_export', {graph_name: graph.result.graph_name, path: pdf, format: 'pdf', width_px: width});
    record.figures.push({id: plot.id, png, pdf, plotCount: graph.result.plot_count, guides: graph.result.guides});
  }
  const project = path.join(output, 'VASP_tutorial.opju');
  await call('origin_project_save_as', {path: project, verify: true});
  await call('origin_result_verify', {project_path: project, image_paths: record.figures.map(p => p.png), reopen_project: true});
  await call('origin_result_verify', {project_path: project, image_paths: record.figures.map(p => p.pdf), reopen_project: false});
  record.success = true;
  record.project = project;
} catch (error) {
  record.success = false;
  record.error = String(error.stack || error);
  process.exitCode = 1;
} finally {
  await writeFile(path.join(output, 'origin-results.json'), JSON.stringify(record, null, 2));
  for (const dispose of disposers.reverse()) await dispose?.();
}
