/** Real installed DSH Cordis/ToolsService/MCP bridge acceptance; no LLM/provider. */
import assert from 'node:assert/strict';
import {readFile, writeFile, access} from 'node:fs/promises';
import {resolve, join, dirname, basename} from 'node:path';
import {pathToFileURL} from 'node:url';
import {randomUUID} from 'node:crypto';

const options = Object.fromEntries(process.argv.slice(2).reduce((pairs, item, i, all) =>
  item.startsWith('--') ? [...pairs, [item.slice(2), all[i + 1]]] : pairs, []));
if (!options.plan || !options['dsh-root']) throw new Error('--plan and --dsh-root are required');
if (process.env.DFTW_HOST_ACCEPTANCE_CONTAINED !== '1') throw new Error('Launch through host_acceptance_support.py for hard process containment');
const plan = JSON.parse(await readFile(options.plan, 'utf8'));
const root = resolve(options['dsh-root']);
const modulePath = name => pathToFileURL(join(root, 'node_modules', '@deepseek-ai', name, 'lib', 'index.js')).href;
const {Context} = await import(modulePath('cordis'));
const {default: ToolsService} = await import(modulePath('dsh-tools'));
const {createScope} = await import(modulePath('dsh-scope'));
const mcp = await import(modulePath('dsh-mcp-client'));
const {SdkError,SdkErrorCode}=await import(pathToFileURL(join(root,'node_modules/@modelcontextprotocol/client/dist/index.mjs')).href);
const report = {host: 'DSH installed Cordis + ToolsService + MCP bridge', started_at: new Date().toISOString(),
  node: process.version, dsh_version: JSON.parse(await readFile(join(root, 'package.json'), 'utf8')).version,
  bridge_version: JSON.parse(await readFile(join(root, 'node_modules/@deepseek-ai/dsh-mcp-client/package.json'), 'utf8')).version,
  no_model_calls: true, no_provider_restart: true, checks: [], cleanup: [], limitations: [],
  protocol: 'MCP stdio via installed DSH bridge (negotiated protocol not exposed by bridge ToolRuntime)',
  containment: 'External Windows Job supervisor; host and descendants assigned before host execution',
  knowledge_clone: 'Existing query SQLite + immutable manifests + state; no original documents or normalized body files'};
const reportFile = join(plan.run_dir,'dsh-report.json');
try {await access(reportFile); throw new Error('Acceptance reports are never overwritten');} catch(error) {if(error.code !== 'ENOENT') throw error;}
const ctx = new Context();
ctx.provide('systemPrompt', {tools() {}, section() {return () => {};}, getSectionOrder() {return 40;}});
ctx.provide('workingDirectory', {get(session) {return session.cwd;}});
const tools = new ToolsService(ctx);
const scopes = [];
const pidFiles = [];
const pause = ms => new Promise(r => setTimeout(r, ms));
async function checkpoint() {await writeFile(reportFile,JSON.stringify(report,null,2));}
async function check(name, fn) {
  const start = performance.now();
  try {const detail = await fn(); report.checks.push({name, passed: true, elapsed_ms: Math.round(performance.now() - start), detail}); return detail;}
  catch (error) {report.checks.push({name, passed: false, elapsed_ms: Math.round(performance.now() - start), error: String(error.message).slice(0, 350)}); process.exitCode=1;}
  finally {await checkpoint();}
}
async function mount(label, home = plan.home) {
  const agent = {id: `acceptance-${label}`, session: {cwd: plan.project}};
  const scope = createScope(ctx, agent); agent.ctx = scope.ctx; scopes.push(scope);
  const record = join(plan.run_dir, `${label}-pids.jsonl`); pidFiles.push(record);
  await agent.ctx.plugin(mcp, {transport: 'stdio', serverName: 'dft_workbench', command: plan.python,
    args: [plan.server_script, 'serve', '--home', home, '--record', record], cwd: plan.project,
    env: {PYTHONUTF8: '1'}, toolCallTimeoutMs: 150000, failOnStartupError: true, maxInstructionBytes: 32768});
  return {agent, scope, record};
}
function decode(result) {
  if (result.structuredContent) return result.structuredContent;
  return JSON.parse(result.content.filter(c => c.type === 'text').map(c => c.text).join('\n'));
}
async function call(owner, name, args, signal = new AbortController().signal) {
  const deadline = AbortSignal.timeout(145000);
  return decode(await tools.get(`mcp__dft_workbench__${name}`, owner.agent).execute(args, {agent: owner.agent, signal:AbortSignal.any([signal,deadline])}));
}
function healthy(result) {assert(['ok', 'partial'].includes(result.status), JSON.stringify({status:result.status, errors:result.errors})); return result;}
async function records(path) {try {return (await readFile(path, 'utf8')).trim().split('\n').filter(Boolean).map(line => JSON.parse(line));} catch {return [];}}
function errorCode(error) {try {return JSON.parse(error.message).errors?.[0]?.code;} catch {return undefined;}}
async function recoveredEcho(owner) {
  const deadline = Date.now()+15000; let busy=0;
  while(true) {
    try {healthy(await call(owner,'core_echo',{message:'host recovery'})); return {recovered:true,busy_responses:busy};}
    catch(error) {if(errorCode(error)!=='MCP_BUSY' || Date.now()>=deadline) throw error; busy++; await pause(100);}
  }
}
try {
  const first = await mount('first');
  await check('tool_discovery_and_global_scope_isolation', async () => {
    const names = [...tools.view(first.agent).knownNames];
    for (const name of ['core_echo','knowledge_search','knowledge_read','vasp_inspect_calculation','sumo_plot','sumo_validate']) assert(names.includes(`mcp__dft_workbench__${name}`));
    assert.equal(tools.view(undefined).knownNames.size, 0);
    return {tool_count: names.length, names, global_tool_count: 0};
  });
  await check('knowledge_search_read_real_index', async () => {
    const search = healthy(await call(first, 'knowledge_search', {query:'ENCUT',source_type:'official_manual',target_version:'6.5.0',limit:2}));
    const hit = search.data.hits[0]; assert(hit); assert.equal(hit.access, 'public');
    const read = healthy(await call(first, 'knowledge_read', {collection_id:hit.collection_id,chunk_id:hit.chunk_id,max_chars:500}));
    assert.equal(read.data.chunk_id,hit.chunk_id); assert.equal(read.data.revision_id,hit.revision_id); assert(read.data.text.length);
    assert.equal(read.data.citation.revision_id,hit.revision_id); assert.equal(read.data.citation.content_sha256.length,64);
    assert.equal(read.data.access,'public'); assert(hit.catalog_metadata && read.data.catalog_metadata);
    return {index_revision:search.data.index_revision,chunk_id:hit.chunk_id,revision_id:hit.revision_id,returned_chars:read.data.returned_chars,citation_present:!!read.data.citation};
  });
  await check('gaas_inspect_plot_validate', async () => {
    const inspect = healthy(await call(first,'vasp_inspect_calculation',{workspace_id:'gaas',calculation_path:'5-scf'}));
    const plot = healthy(await call(first,'sumo_plot',{workspace_id:'gaas',band_path:'7-band',dos_path:'6-dos',scf_path:'5-scf',plot_types:['band_dos'],formats:['png'],run_id:'dsh-real'}));
    assert.equal(plot.data.verified,true);
    const validate = healthy(await call(first,'sumo_validate',{manifest_path:plot.data.manifest_path})); assert.equal(validate.data.verified,true);
    assert.equal(plot.data.visual_reviewed,false);
    return {inspect_status:inspect.status,manifest_path:plot.data.manifest_path,files:plot.data.files,
      verified:validate.data.verified,visual_reviewed:false,warnings:[...inspect.warnings,...plot.warnings]};
  });
  await check('invalid_input_then_continue', async () => {
    let code;
    try {await call(first,'vasp_inspect_calculation',{workspace_id:'gaas',calculation_path:'../outside'});} catch(error) {code=errorCode(error);}
    assert(['PATH_INVALID','PATH_OUTSIDE_WORKSPACE'].includes(code));
    return {error_code:code,...await recoveredEcho(first)};
  });
  await check('abort_signal_then_continue', async () => {
    const controller = new AbortController();
    const nonce=randomUUID(); const reason=new Error(`host acceptance cancellation ${nonce}`);
    const before=await records(first.record);
    const timer = setTimeout(() => controller.abort(reason), 100);
    let rejection; const started=performance.now();
    try {await call(first,'sumo_plot',{workspace_id:'gaas',band_path:'7-band',scf_path:'5-scf',plot_types:['band'],formats:['png'],run_id:'dsh-cancel'},controller.signal);} catch(error) {rejection=error;}
    finally {clearTimeout(timer);}
    assert(rejection); assert(controller.signal.aborted); assert(performance.now()-started<15000);
    const sameReason=rejection===controller.signal.reason;
    const sdkWrapped=SdkError.isInstance(rejection) && rejection.code===SdkErrorCode.RequestTimeout
      && rejection.message===String(reason) && rejection.message.includes(nonce);
    assert(sameReason || sdkWrapped,
      `Expected bridge cancellation rejection; observed ${rejection.name}: ${String(rejection.message).slice(0,250)}`);
    assert.equal(errorCode(rejection),undefined,'A Workbench error is not evidence of client cancellation');
    const recovery=await recoveredEcho(first); const after=await records(first.record);
    return {aborted:true,rejected:true,error_name:rejection.name,error_code:rejection.code,
      error_message:String(rejection.message).slice(0,250),cause_name:rejection.cause?.name??null,
      cancellation_nonce:nonce,same_abort_reason_object:sameReason,sdk_wrapped_abort_reason:sdkWrapped,
      before_record_count:before.length,after_record_count:after.length,before_pid:before.at(-1)?.pid,
      after_pid:after.at(-1)?.pid,same_connection:before.length===after.length,
      ...recovery};
  });
  await check('disconnect_automatic_reconnect', async () => {
    const baseline=await records(first.record); const old=baseline.at(-1); assert(old && old.disconnect_flag);
    assert.equal(dirname(resolve(old.disconnect_flag)),resolve(plan.run_dir));
    assert(basename(old.disconnect_flag).startsWith('first-pids-disconnect-'));
    await writeFile(old.disconnect_flag,'disconnect',{flag:'wx'});
    const deadline = Date.now() + 30000;
    while (Date.now() < deadline && (await records(first.record)).length <= baseline.length) await pause(200);
    let current=await records(first.record); assert(current.length>baseline.length,'No fresh wrapper generation after disconnect flag');
    let succeeded = false;
    while (Date.now() < deadline) {try {healthy(await call(first,'core_echo',{message:'after reconnect'})); succeeded=true; break;} catch {await pause(200);}}
    assert(succeeded); current=await records(first.record); const next=current.at(-1);
    assert(next && next.pid !== old.pid && next.disconnect_flag!==old.disconnect_flag);
    return {old_pid:old.pid,new_pid:next.pid,baseline_record_count:baseline.length,
      fresh_record_count:current.length,trigger_flag:old.disconnect_flag,automatic:true,
      disconnect_method:'unique wrapper self-exit flag',tool_count:tools.view(first.agent).knownNames.size};
  });
  await check('new_scope_refresh_and_independent_disposal', async () => {
    const second = await mount('second'); const expected = tools.view(first.agent).knownNames.size;
    assert.equal(tools.view(second.agent).knownNames.size,expected);
    assert.deepEqual([...tools.view(second.agent).knownNames].sort(),[...tools.view(first.agent).knownNames].sort());
    await first.scope.dispose(); assert.equal(tools.view(first.agent).knownNames.size,0);
    healthy(await call(second,'core_echo',{message:'independent'}));
    await second.scope.dispose(); assert.equal(tools.view(second.agent).knownNames.size,0);
    return {tool_count:expected,first_disposed_empty:true,second_survived:true,second_disposed_empty:true};
  });
  await check('server_deadline_then_continue', async () => {
    const limited = await mount('deadline',plan.deadline_home); let code; let status;
    try {status=(await call(limited,'vasp_inspect_calculation',{workspace_id:'gaas',calculation_path:'5-scf'})).status;} catch (error) {code=errorCode(error);}
    assert.equal(code,'MCP_TIMEOUT',`One-second real inspect observed ${code??status??'unparsed error'}`);
    const recovery=await recoveredEcho(limited); await limited.scope.dispose();
    return {timeout_seconds:1,error_code:code,...recovery};
  });
} catch(error) {report.fatal_error=String(error.message).slice(0,350); process.exitCode = 1;}
finally {
  for (const scope of scopes.reverse()) {try {await scope.dispose();} catch {report.cleanup.push({scope_disposal_failed:true});process.exitCode=1;}}
  try {await ctx.fiber.dispose();} catch {process.exitCode=1;}
  for (const path of pidFiles) report.cleanup.push({record:path,recorded_pids:(await records(path)).map(row=>row.pid),
    historical_pids_not_signalled:true,termination_evidence:'Scope disposal completed; authoritative owned process count is in supervisor-report.json'});
  report.finished_at=new Date().toISOString(); report.passed=!process.exitCode;
  await checkpoint();
  console.log(JSON.stringify({passed:report.passed,report:reportFile}));
}
