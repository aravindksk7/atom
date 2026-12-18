import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { APIRequestContext, Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { test, expect } from './fixtures';
import {
  authedContext, deleteJob, makeScratchGitRepo, readZipEntry, runAtomTargetScript, triggerRun, waitForTerminal,
} from './api-helpers';

// Pass rules: expected differences that count as pass while the rule is on and
// attached to the job. Rules are made in the real editor, attached in the real
// job dialogs, run by the live backend and read back in History. The last
// block drives the script GitLab runs, with a ci_trigger token.

const STAMP = Date.now();
// Must sit below SERVER_FILE_ALLOWED_DIRS (see playwright.config.ts).
const DATA = path.join(__dirname, 'fixtures', 'data', `pass-rules-${STAMP}`);
const name = (text: string) => `e2e ${text} ${STAMP}`;

const SOURCE = [
  'id,kind,run_date,created_at,customer,remark,amount,gender,middle,batch_id,net,gross,note',
  'c-001,live,2026-01-01,2026-01-01 10:00:00,John, Hello  World ,10.256,M,unknown,abc-1,10,0,old',
  'c-002,live,2026-01-01,2026-01-01 11:00:00,Anna,same,7.5,F,unknown,abc-2,20,0,old',
  'c-003,TEST,2026-01-01,2026-01-01 12:00:00,Bob,same,1,M,x,abc-3,1,1,old',
];
const TARGET = [
  'id,kind,run_date,created_at,customer,remark,amount,gender,middle,batch_id,net,gross,note',
  'C-001,live,2026-12-18,2026-01-01 15:30:00,XXXX,hello world,10.26,Male,-,zzz-9,10,12,new',
  'C-002,live,2026-12-18,2026-01-01 16:30:00,XXXX,same,7.5,Female,,zzz-8,20,24,new',
  'C-900,NEW,2026-12-18,2026-01-01 17:30:00,XXXX,same,1,Male,x,zzz-7,1,1,new',
];

type Fields = Record<string, string | number | boolean>;
type Rule = { name: string; scope?: string; check?: string; columns?: string; condition?: string; fields?: Fields };

const testId = (page: Page, id: string) => page.locator(`[data-testid="${id}"]`);

async function openRules(page: Page) {
  await page.goto('/');
  await testId(page, 'nav-tab-pass-rules').click();
  await expect(testId(page, 'pass-rules-tab')).toBeVisible();
}

async function fillRule(page: Page, rule: Rule) {
  await testId(page, 'pass-rule-name-input').fill(rule.name);
  if (rule.scope) await testId(page, 'pass-rule-scope-select').selectOption(rule.scope);
  if (rule.check) await testId(page, 'pass-rule-check-select').selectOption(rule.check);
  if (rule.columns) await testId(page, 'pass-rule-columns-input').fill(rule.columns);
  for (const [field, value] of Object.entries(rule.fields || {})) {
    const control = testId(page, `pass-rule-${field}`);
    if (typeof value === 'boolean') await control.setChecked(value);
    else if (field.endsWith('-select')) await control.selectOption(String(value));
    else await control.fill(String(value));
  }
  if (rule.condition) await testId(page, 'pass-rule-condition-input').fill(rule.condition);
}

async function addRule(page: Page, rule: Rule) {
  await testId(page, 'pass-rule-add-btn').click();
  await fillRule(page, rule);
  await testId(page, 'pass-rule-save-btn').click();
  await expect(testId(page, 'pass-rule-modal')).toBeHidden();
  await expect(testId(page, `pass-rule-${rule.name}`)).toBeVisible();
}

async function runInHistory(page: Page, ctx: APIRequestContext, jobName: string) {
  const { run_id } = await triggerRun(ctx, [jobName]);
  await waitForTerminal(ctx, run_id, 60_000);
  await page.goto('/');
  await testId(page, 'nav-tab-history').click();
  await testId(page, 'history-subtab-runs').click();
  await testId(page, `history-run-row-${run_id}`).click();
  await expect(testId(page, `run-result-status-${jobName}`)).toBeVisible();
  return run_id as string;
}

const status = (page: Page, jobName: string) => testId(page, `run-result-status-${jobName}`);

function writeFiles(folder: string, source: string[], target: string[]) {
  const dir = path.join(DATA, folder);
  fs.mkdirSync(dir, { recursive: true });
  fs.writeFileSync(path.join(dir, 'source.csv'), source.join('\n') + '\n');
  fs.writeFileSync(path.join(dir, 'target.csv'), target.join('\n') + '\n');
  return { source_file_path: path.join(dir, 'source.csv'), target_file_path: path.join(dir, 'target.csv') };
}

async function post(ctx: APIRequestContext, url: string, data: unknown) {
  const resp = await ctx.post(url, { data });
  if (!resp.ok()) throw new Error(`POST ${url} failed: ${resp.status()} ${await resp.text()}`);
  return resp.json();
}

const apiRule = (ctx: APIRequestContext, ruleName: string, definition: unknown) =>
  post(ctx, '/api/pass-rules', { name: ruleName, definition });

const fileJob = (jobName: string, files: Fields, passRules: string[]) => ({
  name: jobName, job_type: 'reconciliation', query: '', key_columns: ['id'], pass_rules: passRules,
  params: { source_mode: 'files', ...files },
});

let ctx: APIRequestContext;

test.beforeAll(async ({ adminToken }) => {
  ctx = await authedContext(adminToken);
});

test.afterAll(async () => {
  // Jobs first: a rule that is still attached cannot be deleted.
  const jobs = (await (await ctx.get('/api/jobs')).json()) as Array<{ name: string }>;
  for (const job of jobs.filter((j) => j.name.endsWith(String(STAMP)))) await deleteJob(ctx, job.name);
  const rules = (await (await ctx.get('/api/pass-rules')).json()) as Array<{ id: number; name: string }>;
  for (const rule of rules.filter((r) => r.name.endsWith(String(STAMP)))) await ctx.delete(`/api/pass-rules/${rule.id}`);
  await ctx.dispose();
  fs.rmSync(DATA, { recursive: true, force: true });
});

test.describe('62 pass rules', () => {
  test('every kind of expected difference passes, and turning one rule off fails the job', async ({ authedPage: page }) => {
    test.setTimeout(120_000);
    // rule, differences it should pass
    const all: Array<[Rule, number]> = [
      [{ name: name('keys'), scope: 'key', fields: { 'case-check': true, 'trim-check': true } }, 0],
      [{ name: name('run date'), check: 'date', columns: 'run_date' }, 2],
      [{ name: name('time zone'), check: 'date', columns: 'created_at',
        fields: { 'date-mode-select': 'offset', 'date-hours-input': 5.5 } }, 2],
      [{ name: name('masked'), check: 'mask', columns: 'customer',
        fields: { 'mask-pattern-input': 'X+', 'mask-length-check': true } }, 2],
      [{ name: name('tidy text'), check: 'same_text', columns: 'remark',
        fields: { 'trim-check': true, 'spaces-check': true, 'case-check': true } }, 1],
      [{ name: name('rounding'), check: 'number', columns: 'amount', fields: { 'round-input': 2 } }, 1],
      [{ name: name('codes'), check: 'value_map', columns: 'gender', fields: { 'pairs-input': 'M = Male\nF = Female' } }, 2],
      [{ name: name('no value'), check: 'equivalent_values', columns: 'middle',
        fields: { 'equivalents-input': '(blank)\nunknown\n-' } }, 2],
      [{ name: name('generated id'), check: 'both_present', columns: 'batch_id' }, 2],
      [{ name: name('calculated'), check: 'formula', columns: 'gross',
        fields: { 'expression-input': 'target == round(source.net * 1.2, 2)' } }, 2],
      [{ name: name('note'), check: 'always', columns: 'note', condition: "source.kind == 'live'" }, 2],
      [{ name: name('test rows'), scope: 'missing_in_target', condition: "source.kind == 'TEST'" }, 1],
      [{ name: name('new rows'), scope: 'missing_in_source', condition: "target.kind in ['NEW']" }, 1],
    ];
    const jobName = name('all kinds');
    const files = writeFiles('all', SOURCE, TARGET);

    await openRules(page);
    for (const [rule] of all) await addRule(page, rule);
    await expect(testId(page, `pass-rule-${all[0][0].name}`)).toContainText('Not attached to a job');

    // Attach them in the job editor.
    await testId(page, 'nav-tab-jobs').click();
    await testId(page, 'job-new-btn').click();
    await testId(page, 'job-modal-name-input').fill(jobName);
    await testId(page, 'job-modal-source-mode-select').selectOption('files');
    await testId(page, 'job-modal-tab-settings').click();
    await testId(page, 'job-modal-source-file-path-input').fill(files.source_file_path);
    await testId(page, 'job-modal-target-file-path-input').fill(files.target_file_path);
    await testId(page, 'job-modal-key-columns-input').fill('id');
    await testId(page, 'job-modal-tab-pass-rules').click();
    for (const [rule] of all) await testId(page, `job-modal-pass-rule-${rule.name}`).check();
    await testId(page, 'job-modal-save-btn').click();
    await expect(testId(page, 'job-modal')).toBeHidden();

    await runInHistory(page, ctx, jobName);
    await expect(status(page, jobName)).toContainText(/passed/i);
    const block = testId(page, `run-result-pass-rules-${jobName}`);
    await expect(block.locator('summary')).toHaveText('Pass rules: 20 expected difference(s) passed');
    await block.locator('summary').click();
    for (const [rule, count] of all) {
      await expect(testId(page, `run-result-pass-rule-${rule.name}`)).toContainText(`${count} passed`);
    }
    await expect(testId(page, `run-result-pass-rule-${name('masked')}`)).toContainText('customer: John → XXXX');

    // Off: the same data fails, and the run says why.
    await openRules(page);
    const masked = testId(page, `pass-rule-${name('masked')}`);
    await expect(masked.locator('[data-testid="pass-rule-jobs"]')).toContainText(jobName);
    await masked.locator('[data-testid="pass-rule-toggle-btn"]').click();
    await expect(masked.locator('[data-testid="pass-rule-state"]')).toHaveText('Off');
    await runInHistory(page, ctx, jobName);
    await expect(status(page, jobName)).toContainText(/failed/i);
    await expect(block.locator('summary')).toContainText('1 rule(s) off');
    await block.locator('summary').click();
    await expect(block).toContainText(`${name('masked')}: off, not applied`);

    // On again: passes again.
    await openRules(page);
    await masked.locator('[data-testid="pass-rule-toggle-btn"]').click();
    await expect(masked.locator('[data-testid="pass-rule-state"]')).toHaveText('On');
    await runInHistory(page, ctx, jobName);
    await expect(status(page, jobName)).toContainText(/passed/i);
  });

  test('percentage threshold: set, run and changed only in the UI', async ({ authedPage: page }) => {
    test.setTimeout(120_000);
    const ruleName = name('threshold');
    const jobName = name('threshold job');
    const files = writeFiles('threshold',
      ['id,amount,qty,city', '1,200,100,Rome', '2,1000.50,40,Oslo', '3,0,7,Bonn'],
      ['id,amount,qty,city', '1,210,96,Rome', '2,1000.50,40,Oslo', '3,0,7,Bonn']);

    await openRules(page);
    await addRule(page, { name: ruleName, check: 'percent', columns: 'amount, qty', fields: { 'threshold-input': 5 } });
    const card = testId(page, `pass-rule-${ruleName}`);
    await expect(card).toContainText('Number within 5% of source: amount, qty');

    await testId(page, 'nav-tab-jobs').click();
    await testId(page, 'job-new-btn').click();
    await testId(page, 'job-modal-name-input').fill(jobName);
    await testId(page, 'job-modal-source-mode-select').selectOption('files');
    await testId(page, 'job-modal-tab-settings').click();
    await testId(page, 'job-modal-source-file-path-input').fill(files.source_file_path);
    await testId(page, 'job-modal-target-file-path-input').fill(files.target_file_path);
    await testId(page, 'job-modal-key-columns-input').fill('id');
    await testId(page, 'job-modal-tab-pass-rules').click();
    await testId(page, `job-modal-pass-rule-${ruleName}`).check();
    await testId(page, 'job-modal-save-btn').click();
    await expect(testId(page, 'job-modal')).toBeHidden();

    const runFromLaunch = async () => {
      await page.goto('/');
      await testId(page, 'nav-tab-jobs').click();
      await testId(page, 'job-search-input').fill(jobName);
      await testId(page, `job-row-${jobName}-checkbox`).click();
      const [response] = await Promise.all([
        page.waitForResponse((r) => r.url().endsWith('/api/runs') && r.request().method() === 'POST'),
        testId(page, 'run-tests-btn').click(),
      ]);
      const { run_id: runId } = await response.json();
      await waitForTerminal(ctx, runId, 60_000);
      await page.goto('/');
      await testId(page, 'nav-tab-history').click();
      await testId(page, 'history-subtab-runs').click();
      await testId(page, `history-run-row-${runId}`).click();
      await expect(status(page, jobName)).toBeVisible();
    };
    const setThreshold = async (percent: string) => {
      await openRules(page);
      await card.locator('[data-testid="pass-rule-edit-btn"]').click();
      await testId(page, 'pass-rule-threshold-input').fill(percent);
      await testId(page, 'pass-rule-save-btn').click();
      await expect(card).toContainText(`Number within ${percent}% of source`);
    };
    const line = testId(page, `run-result-pass-rule-${ruleName}`);
    const block = testId(page, `run-result-pass-rules-${jobName}`);

    await runFromLaunch();                    // 5% and 4% off: both inside
    await expect(status(page, jobName)).toContainText(/passed/i);
    await block.locator('summary').click();
    await expect(line).toContainText('2 passed');
    await expect(line).toContainText('amount: 200');

    await setThreshold('4.5');                // amount is now outside
    await runFromLaunch();
    await expect(status(page, jobName)).toContainText(/failed/i);
    await expect(block.locator('summary')).toHaveText('Pass rules: 1 expected difference(s) passed');

    await setThreshold('5.5');
    await runFromLaunch();
    await expect(status(page, jobName)).toContainText(/passed/i);
  });

  test('every ready example can be tried and saved as it is', async ({ authedPage: page }) => {
    test.setTimeout(120_000);
    type Cells = Record<string, string>;
    const at = (column: string, source: string, target: string): Cells =>
      ({ [`source-${column}`]: source, [`target-${column}`]: target });
    const net = { 'source-net': '10', 'target-net': '10' };
    // example, values that pass, values that fail
    const examples: Record<string, [Cells, Cells]> = {
      'Run date or load time differs': [at('run_date', '2026-01-01', '2026-05-05'), at('run_date', '2026-01-01', 'soon')],
      'Same day, different time': [
        at('created_at', '2026-01-01 08:00:00', '2026-01-01 20:00:00'), at('created_at', '2026-01-01 08:00:00', '2026-01-02 08:00:00')],
      'Time zone shift': [
        at('created_at', '2026-01-01 10:00:00', '2026-01-01 15:30:00'), at('created_at', '2026-01-01 10:00:00', '2026-01-01 16:00:00')],
      'Masked value': [at('customer_name', 'John', 'XXXX'), at('customer_name', 'John', 'John')],
      'Spaces and upper/lower case': [at('value', ' Hello  World ', 'hello world'), at('value', ' Hello  World ', 'hello moon')],
      'Target column is shorter': [
        at('description', 'A long description of an item', 'A long description o'), at('description', 'A long description of an item', 'A long')],
      Rounding: [at('amount', '10.256', '10.26'), at('amount', '10.256', '10.3')],
      'Number within 5 percent': [at('amount', '200', '190'), at('amount', '200', '211')],
      'Unit conversion': [at('amount', '12.5', '1250'), at('amount', '12.5', '125')],
      'Code translation': [at('gender', 'M', 'Male'), at('gender', 'M', 'Female')],
      'Blank, N/A and NULL are the same': [at('value', 'N/A', ''), at('value', 'N/A', 'x')],
      'Generated ID': [at('batch_id', 'a1', 'b2'), at('batch_id', 'a1', '')],
      'Calculated column': [{ ...at('gross', '0', '12'), ...net }, { ...at('gross', '0', '13'), ...net }],
      'Keys with leading zeros': [at('value', '007', '7'), at('value', '007', '8')],
      'Test rows not in target': [{ 'source-record_type': 'TEST' }, { 'source-record_type': 'LIVE' }],
    };
    await openRules(page);
    await testId(page, 'pass-rule-add-btn').click();
    const offered = await testId(page, 'pass-rule-example-select').locator('option').allTextContents();
    expect(offered.slice(1).sort()).toEqual(Object.keys(examples).sort());
    await testId(page, 'pass-rule-cancel-btn').click();

    for (const [label, [passes, fails]] of Object.entries(examples)) {
      await test.step(label, async () => {
        const ruleName = name(label);
        await testId(page, 'pass-rule-add-btn').click();
        await testId(page, 'pass-rule-example-select').selectOption({ label });
        await expect(testId(page, 'pass-rule-name-input')).toHaveValue(label);
        await testId(page, 'pass-rule-name-input').fill(ruleName);
        await testId(page, 'pass-rule-description-input').fill(`why ${label}`);
        await testId(page, 'pass-rule-enabled-check').uncheck();
        await testId(page, 'pass-rule-try-btn').click();
        for (const [cells, outcome] of [[passes, 'Pass'], [fails, 'Fail']] as const) {
          for (const [cell, value] of Object.entries(cells)) await testId(page, `pass-rule-try-${cell}`).fill(value);
          await testId(page, 'pass-rule-try-btn').click();
          await expect(testId(page, 'pass-rule-try-result').locator('.badge')).toHaveText(outcome);
        }
        await testId(page, 'pass-rule-save-btn').click();
        await expect(testId(page, 'pass-rule-modal')).toBeHidden();
        const card = testId(page, `pass-rule-${ruleName}`);
        await expect(card.locator('[data-testid="pass-rule-state"]')).toHaveText('Off');
        await expect(card).toContainText(`why ${label}`);
      });
    }
  });

  test('real data copied without masking fails, also where both sides are equal', async ({ authedPage: page }) => {
    const ruleName = name('must be masked');
    const jobName = name('leak');
    await openRules(page);
    await testId(page, 'pass-rule-add-btn').click();
    await testId(page, 'pass-rule-check-select').selectOption('mask');
    // The safe choice is made for masks, and only for masks.
    await expect(testId(page, 'pass-rule-equal-check')).toBeChecked();
    await fillRule(page, { name: ruleName, columns: 'customer', fields: { 'mask-pattern-input': 'X+' } });
    await testId(page, 'pass-rule-save-btn').click();
    await expect(testId(page, `pass-rule-${ruleName}`)).toBeVisible();

    const files = writeFiles('leak', ['id,customer,qty', '1,John,1', '2,Anna,1'], ['id,customer,qty', '1,XXXX,1', '2,Anna,5']);
    await post(ctx, '/api/jobs', fileJob(jobName, files, [ruleName]));
    const runId = await runInHistory(page, ctx, jobName);
    await expect(status(page, jobName)).toContainText(/failed/i);
    const block = testId(page, `run-result-pass-rules-${jobName}`);
    await expect(block).toContainText('1 rule violation(s)');
    await expect(block).toContainText('equal on both sides but break a rule');

    // The type filter finds it, and the export lists what is left, not what passed.
    await testId(page, 'nav-tab-differences').click();
    await testId(page, 'diff-run-select').selectOption(runId);
    const option = testId(page, 'diff-test-select').locator('option', { hasText: jobName });
    await expect(option).toHaveCount(1);
    await testId(page, 'diff-test-select').selectOption((await option.getAttribute('value'))!);
    const table = testId(page, 'diff-results-table');
    await expect(table).toContainText('qty');
    await testId(page, 'diff-type-select').selectOption('rule_violation');
    await expect(table).not.toContainText('qty');
    await expect(table).toContainText('Anna');
    const csv = await (await ctx.get(`/api/runs/${runId}/differences/download?format=csv`)).text();
    expect(csv).toContain('rule_violation');
    expect(csv).toContain('qty');
    expect(csv).not.toContain('XXXX');
  });

  test('History and every download say the same about the rules', async ({ authedPage: page }) => {
    test.setTimeout(120_000);
    const [masked, noted, off] = [name('out masked'), name('out noted'), name('out off')];
    const [withRules, plain] = [name('out job'), name('out plain')];
    await apiRule(ctx, masked, {
      scope: 'value', columns: ['customer'], check: { type: 'mask', pattern: 'X+' }, check_equal_values: true });
    const always = { scope: 'value', columns: ['note'], check: { type: 'always' } };
    await apiRule(ctx, noted, always);
    const spare = await apiRule(ctx, off, always);
    expect((await ctx.put(`/api/pass-rules/${spare.id}`, { data: { enabled: false } })).ok()).toBeTruthy();
    const files = writeFiles('outputs',
      ['id,customer,note,qty', '1,John,,1', '2,Anna,a,2', '3,Bob,a,3'],
      ['id,customer,note,qty', '1,XXX,b,1', '2,Anna,a,2', '3,XXX,a,9']);
    await post(ctx, '/api/jobs', fileJob(withRules, files, [masked, noted, off]));
    await post(ctx, '/api/jobs', fileJob(plain, files, []));
    const { run_id: runId } = await triggerRun(ctx, [withRules, plain]);
    await waitForTerminal(ctx, runId, 60_000);

    await page.goto('/');
    await testId(page, 'nav-tab-history').click();
    await testId(page, 'history-subtab-runs').click();
    await testId(page, `history-run-row-${runId}`).click();
    const block = testId(page, `run-result-pass-rules-${withRules}`);
    await expect(block.locator('summary')).toHaveText(
      'Pass rules: 3 expected difference(s) passed · 1 rule violation(s) · 1 rule(s) off');
    await expect(testId(page, `run-result-pass-rule-${noted}`)).toContainText('id=1 · note: (blank) → b');
    await expect(page.getByText('1 value / 1 rule violation', { exact: true }).first()).toBeVisible();
    await expect(testId(page, `run-result-pass-rules-${plain}`)).toHaveCount(0);

    const save = async (click: () => Promise<void>) => {
      const downloading = page.waitForEvent('download');
      await click();
      const file = path.join(DATA, (await downloading).suggestedFilename());
      await (await downloading).saveAs(file);
      return file;
    };
    const ruleText = `2 by ${masked}; 1 by ${noted}; off: ${off}`;

    const results = fs.readFileSync(await save(() => page.getByRole('button', { name: 'Export CSV', exact: true }).click()), 'utf-8');
    expect(results.split(/\r?\n/)[0]).toMatch(/,job_seq,passed_by_rules,rule_violations,pass_rules$/);
    expect(results).toContain(`,3,1,${ruleText}`);

    const layout = async (kind: string) => save(async () => {
      await testId(page, 'history-all-differences-csv-btn').click();
      await testId(page, `history-diff-layout-${kind}`).check();
      await testId(page, 'history-diff-download-btn').click();
    });
    const grouped = fs.readFileSync(await layout('grouped'), 'utf-8').split(/\r?\n/);
    expect(grouped.find((l) => l.includes('SUMMARY') && l.includes(withRules))).toMatch(new RegExp(`SUMMARY,3,3,2,2,0,0,.*,3,1,`));
    expect(grouped.filter((l) => l.includes('DIFF') && l.includes(withRules))).toHaveLength(2);
    const zip = fs.readFileSync(await layout('split'));
    expect(readZipEntry(zip, '00_summary.csv')).toContain(`,3,1,${ruleText}`);

    const parquet = fs.readFileSync(await save(() => page.getByRole('button', { name: /^All differences Parquet/i }).click()));
    expect(parquet.subarray(0, 4).toString()).toBe('PAR1');

    // The downloaded report must work on its own, so open the file itself.
    page.once('dialog', (dialog) => dialog.accept());
    const html = await save(() => testId(page, 'history-download-full-report-btn').click());
    const report = await page.context().newPage();
    await report.goto(pathToFileURL(html).href);
    const rules = testId(report, 'pass-rules-details');
    await expect(rules).toHaveCount(1);
    await expect(rules.locator('summary')).toHaveText(
      'Pass rules: 3 expected difference(s) passed · 1 rule violation(s) · 1 rule(s) off');
    await expect(rules).toContainText('id=1 · note: (blank) → b');
    await expect(report.locator('#type-donut')).toContainText('Rule violation: 1');
    await report.locator('#filter-type').selectOption('rule_violation');
    const shown = report.locator('tr[data-mismatch]:not([style*="none"])');   // its section is folded
    await expect(shown).toHaveCount(1);
    await expect(shown).toContainText('Anna');
    if (process.env.SHOT_DIR) await rules.screenshot({ path: path.join(process.env.SHOT_DIR, 'rules-report.png') });
    await report.close();

    const markdown = await (await ctx.get(`/api/runs/${runId}/markdown-summary`)).text();
    expect(markdown.indexOf(`| ${plain} |`)).toBeLessThan(markdown.indexOf(`### Pass rules for ${withRules}`));
    expect(await (await ctx.get(`/api/runs/${runId}/junit`)).text()).toContain('1 equal value(s) broke a rule');
    const excel = await ctx.get(`/api/runs/${runId}/mismatches/download?format=xlsx`);
    expect(readZipEntry(await excel.body(), 'xl/workbook.xml')).toContain('Pass Rules');

    // The chart in Differences counts the same types as its filter.
    await testId(page, 'nav-tab-differences').click();
    await testId(page, 'diff-run-select').selectOption(runId);
    await expect.poll(() => page.evaluate(() => {
      const chart = (window as any).Alpine.$data(document.body)._diffTypeChartInstance;
      return chart ? Object.fromEntries(chart.data.labels.map((l: string, i: number) => [l, chart.data.datasets[0].data[i]])) : {};
    })).toMatchObject({ 'Rule violation': 1, 'Value diff': 5 });
  });

  test('every mistake is explained in the dialog and nothing is saved', async ({ authedPage: page }) => {
    const ruleName = name('invalid');
    const wrong: Array<[Omit<Rule, 'name'>, string]> = [
      [{ check: 'date' }, 'name at least one column'],
      [{ check: 'always', columns: '*' }, 'needs named columns'],
      [{ check: 'date', columns: 'a', fields: { 'date-mode-select': 'within', 'date-hours-input': 0 } }, 'hours above 0'],
      [{ check: 'date', columns: 'a', fields: { 'date-format-input': 'dd/mm' } }, 'uses % codes'],
      [{ check: 'mask', columns: 'a' }, 'enter the mask pattern'],
      [{ check: 'mask', columns: 'a', fields: { 'mask-pattern-input': '[X' } }, 'could not be evaluated'],
      [{ check: 'same_text', columns: 'a' }, 'choose at least one text clean-up option'],
      [{ check: 'number', columns: 'a' }, 'set a factor, a tolerance or a number of decimals'],
      [{ check: 'number', columns: 'a', fields: { 'factor-input': 0 } }, 'the factor cannot be 0'],
      [{ check: 'number', columns: 'a', fields: { 'percent-input': 200 } }, 'must be 100 or less'],
      [{ check: 'percent', columns: 'a' }, 'enter a threshold above 0 percent'],
      [{ check: 'percent', columns: 'a', fields: { 'threshold-input': -5 } }, 'enter a threshold above 0 percent'],
      [{ check: 'percent', columns: 'a', fields: { 'threshold-input': 101 } }, 'threshold in percent must be 100 or less'],
      [{ check: 'value_map', columns: 'a' }, 'enter at least one pair'],
      [{ check: 'equivalent_values', columns: 'a', fields: { 'equivalents-input': 'x' } }, 'enter at least 2 values'],
      [{ check: 'formula', columns: 'a' }, 'enter the formula'],
      [{ check: 'formula', columns: 'a', fields: { 'expression-input': '1 == 1' } }, 'must use source or target'],
      [{ check: 'date', columns: 'a', condition: "source.a = 'x'" }, 'Use == to compare'],
      [{ scope: 'key' }, 'choose at least one text clean-up option'],
      [{ scope: 'missing_in_source', condition: 'source.a == 1' }, 'must use a target column'],
    ];
    await openRules(page);
    const error = testId(page, 'pass-rule-error');
    const save = testId(page, 'pass-rule-save-btn');
    await testId(page, 'pass-rule-add-btn').click();
    await expect(save).toBeDisabled();   // no name yet
    await testId(page, 'pass-rule-cancel-btn').click();
    for (const [rule, message] of wrong) {
      await testId(page, 'pass-rule-add-btn').click();
      await fillRule(page, { name: ruleName, ...rule });
      await save.click();
      await expect(error, JSON.stringify(rule)).toContainText(message);
      await expect(testId(page, 'pass-rule-modal')).toBeVisible();
      await testId(page, 'pass-rule-cancel-btn').click();
    }
    await expect(testId(page, `pass-rule-${ruleName}`)).toHaveCount(0);

    // A name in use is refused in the dialog too.
    await addRule(page, { name: ruleName, check: 'both_present', columns: 'a' });
    await testId(page, 'pass-rule-add-btn').click();
    await fillRule(page, { name: ruleName, check: 'both_present', columns: 'b' });
    await save.click();
    await expect(error).toContainText('already exists');
  });

  test('editor: example, try-it, plain errors and an edit that keeps every setting', async ({ authedPage: page }) => {
    const ruleName = name('editor');
    await openRules(page);
    await testId(page, 'pass-rule-add-btn').click();

    await testId(page, 'pass-rule-example-select').selectOption({ label: 'Time zone shift' });
    await expect(testId(page, 'pass-rule-date-mode-select')).toHaveValue('offset');
    await expect(testId(page, 'pass-rule-date-hours-input')).toHaveValue('5.5');
    await testId(page, 'pass-rule-name-input').fill(ruleName);
    await testId(page, 'pass-rule-date-tolerance-input').fill('10');

    const tryIt = testId(page, 'pass-rule-try-btn');
    const result = testId(page, 'pass-rule-try-result');
    const cell = (side: string) => testId(page, `pass-rule-try-${side}-created_at`);
    await tryIt.click();
    await expect(testId(page, 'pass-rule-try-summary')).toContainText('Target is 5.5 hours after source');
    await cell('source').fill('2026-01-01 10:00:00');
    for (const [target, outcome] of [
      ['2026-01-01 15:35:00', 'Pass'], ['2026-01-01 18:00:00', 'Fail'], ['2026-01-01 10:00:00', 'Equal'],
    ]) {
      await cell('target').fill(target);
      await tryIt.click();
      await expect(result.locator('.badge')).toHaveText(outcome);
    }
    await testId(page, 'pass-rule-save-btn').click();

    await testId(page, `pass-rule-${ruleName}`).locator('[data-testid="pass-rule-edit-btn"]').click();
    await expect(testId(page, 'pass-rule-name-input')).toBeDisabled();
    await expect(testId(page, 'pass-rule-date-mode-select')).toHaveValue('offset');
    await expect(testId(page, 'pass-rule-date-tolerance-input')).toHaveValue('10');

    // Mistakes are explained in the dialog and nothing is saved.
    const error = testId(page, 'pass-rule-error');
    const save = testId(page, 'pass-rule-save-btn');
    await testId(page, 'pass-rule-check-select').selectOption('formula');
    await testId(page, 'pass-rule-expression-input').fill('target = source');
    await save.click();
    await expect(error).toContainText('Use == to compare two values');
    await testId(page, 'pass-rule-expression-input').fill('shorten(source) == target');
    await save.click();
    await expect(error).toContainText("unknown function 'shorten'");
    await testId(page, 'pass-rule-check-select').selectOption('value_map');
    await testId(page, 'pass-rule-pairs-input').fill('M Male');
    await save.click();
    await expect(error).toContainText('source = target');
    await testId(page, 'pass-rule-scope-select').selectOption('missing_in_target');
    await save.click();
    await expect(error).toContainText('needs a condition');
    await testId(page, 'pass-rule-cancel-btn').click();
    await expect(testId(page, `pass-rule-${ruleName}`)).toContainText('Target is 5.5 hours after source');

    const duplicate = await ctx.post('/api/pass-rules', {
      data: { name: ruleName, definition: { scope: 'value', columns: ['a'], check: { type: 'always' } } },
    });
    expect(duplicate.status()).toBe(409);
  });

  test('every check reopens in the editor as it was saved', async ({ authedPage: page }) => {
    const saved: Rule[] = [
      { name: name('r mask'), check: 'mask', columns: 'a', fields: { 'mask-pattern-input': '[X*]+', 'mask-length-check': true, 'equal-check': true } },
      { name: name('r text'), check: 'same_text', columns: '*', fields: { 'zeros-check': true, 'max-length-input': 20 } },
      { name: name('r number'), check: 'number', columns: 'a, b', fields: { 'factor-input': 100, 'tolerance-input': 0.5, 'percent-input': 2 } },
      { name: name('r percent'), check: 'percent', columns: 'a, b', fields: { 'threshold-input': 2.5 } },
      { name: name('r map'), check: 'value_map', columns: 'a', fields: { 'pairs-input': 'M = Male\nF = Female' } },
      { name: name('r same'), check: 'equivalent_values', columns: 'a', fields: { 'equivalents-input': '(blank)\nnone' } },
      { name: name('r within'), check: 'date', columns: 'a', fields: { 'date-mode-select': 'within', 'date-hours-input': 24, 'date-format-input': '%m/%d/%Y' } },
      { name: name('r formula'), check: 'formula', columns: 'a', condition: "source['Sales Region'] == 'EU'", fields: { 'expression-input': 'target == left(source, 3)' } },
    ];
    await openRules(page);
    for (const rule of saved) await addRule(page, rule);
    for (const rule of saved) {
      await testId(page, `pass-rule-${rule.name}`).locator('[data-testid="pass-rule-edit-btn"]').click();
      await expect(testId(page, 'pass-rule-check-select')).toHaveValue(rule.check!);
      await expect(testId(page, 'pass-rule-columns-input')).toHaveValue(rule.columns!);
      for (const [field, value] of Object.entries(rule.fields!)) {
        const control = testId(page, `pass-rule-${field}`);
        if (typeof value === 'boolean') await expect(control).toBeChecked();
        else await expect(control).toHaveValue(String(value));
      }
      if (rule.condition) await expect(testId(page, 'pass-rule-condition-input')).toHaveValue(rule.condition);
      await testId(page, 'pass-rule-cancel-btn').click();
    }
  });

  test('editing only the description keeps values that contain separators', async ({ authedPage: page }) => {
    const ruleName = name('separators');
    const definition = {
      scope: 'value', columns: ['Amount, net', 'code'],
      check: { type: 'value_map', pairs: [{ source: 'a=b', target: 'c' }, { source: '', target: 'Unknown' }] },
    };
    await apiRule(ctx, ruleName, definition);
    const stored = async () => (await (await ctx.get('/api/pass-rules')).json()).find((r: any) => r.name === ruleName);
    const before = await stored();

    await openRules(page);
    await testId(page, `pass-rule-${ruleName}`).locator('[data-testid="pass-rule-edit-btn"]').click();
    await expect(testId(page, 'pass-rule-columns-input')).toHaveValue('"Amount, net", code');
    await expect(testId(page, 'pass-rule-pairs-input')).toHaveValue('"a=b" = c\n = Unknown');
    await testId(page, 'pass-rule-description-input').fill('changed');
    await testId(page, 'pass-rule-save-btn').click();
    await expect(testId(page, 'pass-rule-modal')).toBeHidden();
    const after = await stored();
    expect(after.description).toBe('changed');
    expect(after.definition).toEqual(before.definition);
  });

  test('a blank mapped in the editor passes a blank in the run', async ({ authedPage: page }) => {
    const ruleName = name('blank map');
    const jobName = name('blank map job');
    await openRules(page);
    await addRule(page, { name: ruleName, check: 'value_map', columns: 'note', fields: { 'pairs-input': ' = Unknown\n"a=b" = c' } });
    await post(ctx, '/api/jobs', fileJob(jobName,
      writeFiles('blankmap', ['id,note', '1,', '2,a=b', '3,x'], ['id,note', '1,Unknown', '2,c', '3,x']), [ruleName]));
    await runInHistory(page, ctx, jobName);
    await expect(status(page, jobName)).toHaveText(/PASSED/);
    await expect(testId(page, `run-result-pass-rules-${jobName}`)).toContainText('2 expected difference(s) passed');
  });

  test('an attached rule cannot be deleted; detaching it in the job editor frees it', async ({ authedPage: page }) => {
    const ruleName = name('attached');
    const jobName = name('holder');
    await apiRule(ctx, ruleName, { scope: 'value', columns: ['note'], check: { type: 'always' } });
    await post(ctx, '/api/jobs', fileJob(jobName, writeFiles('holder', ['id,note', '1,a'], ['id,note', '1,b']), [ruleName]));
    page.on('dialog', (dialog) => dialog.accept());

    await openRules(page);
    const card = testId(page, `pass-rule-${ruleName}`);
    await card.locator('[data-testid="pass-rule-delete-btn"]').click();
    await expect(page.getByText(`'${ruleName}' is attached to 1 job(s): ${jobName}`)).toBeVisible();
    await expect(card).toBeVisible();

    await testId(page, 'nav-tab-jobs').click();
    await testId(page, 'job-search-input').fill(jobName);
    await testId(page, `job-row-${jobName}-edit-btn`).click();
    // An edit that has nothing to do with rules keeps them.
    await testId(page, 'job-modal').locator('#a11y-launch-description').fill('edited');
    await testId(page, 'job-modal-save-btn').click();
    await expect(testId(page, 'job-modal')).toBeHidden();
    const stored = (await (await ctx.get('/api/jobs')).json()).find((j: { name: string }) => j.name === jobName);
    expect([stored.description, stored.pass_rules]).toEqual(['edited', [ruleName]]);

    await testId(page, `job-row-${jobName}-edit-btn`).click();
    await testId(page, 'job-modal-tab-pass-rules').click();
    const tick = testId(page, `job-modal-pass-rule-${ruleName}`);
    await expect(tick).toBeChecked();
    await tick.uncheck();
    await testId(page, 'job-modal-save-btn').click();
    await expect(testId(page, 'job-modal')).toBeHidden();
    await runInHistory(page, ctx, jobName);
    await expect(status(page, jobName)).toContainText(/failed/i);

    await openRules(page);
    await card.locator('[data-testid="pass-rule-delete-btn"]').click();
    await expect(card).toBeHidden();
  });

  test('job types without a row comparison do not offer rules', async ({ authedPage: page }) => {
    await page.goto('/');
    await testId(page, 'nav-tab-jobs').click();
    await testId(page, 'job-new-btn').click();
    await testId(page, 'job-modal-type-select').selectOption('freshness');
    await testId(page, 'job-modal-tab-pass-rules').click();
    await expect(testId(page, 'job-modal-pass-rules-na')).toBeVisible();
    await expect(testId(page, 'job-modal-pass-rules')).toBeHidden();
  });

  test('a compare saved as a job keeps its rules when it is edited', async ({ authedPage: page }) => {
    const ruleName = name('compare rule');
    const jobName = name('compare job');
    await apiRule(ctx, ruleName, { scope: 'value', columns: ['note'], check: { type: 'always' } });
    const files = writeFiles('compare', ['id,note', '1,a', '2,same'], ['id,note', '1,b', '2,same']);

    await page.goto('/');
    await testId(page, 'nav-tab-compare').click();
    await testId(page, 'compare-subtab-recon').click();
    await testId(page, 'compare-recon-mode-file').click();
    await testId(page, 'compare-file-source-a-mode-path').click();
    await testId(page, 'compare-file-source-a-path-input').fill(files.source_file_path);
    await testId(page, 'compare-file-source-b-mode-path').click();
    await testId(page, 'compare-file-source-b-path-input').fill(files.target_file_path);
    await testId(page, 'compare-file-key-columns-input').fill('id');
    await testId(page, 'compare-file-save-job-btn').click();
    await testId(page, 'compare-save-job-name').fill(jobName);
    await testId(page, `compare-save-job-pass-rule-${ruleName}`).check();
    await testId(page, 'compare-save-job-confirm').click();
    await expect(testId(page, 'compare-save-job-modal')).toBeHidden();

    await testId(page, 'nav-tab-jobs').click();
    await testId(page, 'job-search-input').fill(jobName);
    await testId(page, `job-row-${jobName}-edit-btn`).click();
    await testId(page, 'compare-file-save-job-btn').click();
    await expect(testId(page, `compare-save-job-pass-rule-${ruleName}`)).toBeChecked();
    await testId(page, 'compare-save-job-confirm').click();
    await expect(testId(page, 'compare-save-job-modal')).toBeHidden();

    await runInHistory(page, ctx, jobName);
    await expect(status(page, jobName)).toContainText(/passed/i);
    await expect(testId(page, `run-result-pass-rules-${jobName}`)).toContainText('1 expected difference(s) passed');
  });

  test('multi-file jobs add up the rule results of their file pairs', async ({ authedPage: page }) => {
    const ruleName = name('multi rule');
    const jobName = name('multi job');
    await apiRule(ctx, ruleName, { scope: 'value', columns: ['note'], check: { type: 'always' } });
    for (const region of ['east', 'west']) {
      for (const [side, value] of [['s', 'a'], ['t', 'b']]) {
        fs.mkdirSync(path.join(DATA, side), { recursive: true });
        fs.writeFileSync(path.join(DATA, side, `f_${region}.csv`), `id,note\n1,${value}\n`);
      }
    }
    const side = (folder: string) => ({ kind: 'local', root: path.join(DATA, folder), pattern: 'f_{region}.csv' });
    await post(ctx, '/api/jobs', {
      name: jobName, job_type: 'reconciliation', query: '', key_columns: ['id'], pass_rules: [ruleName],
      params: { source_mode: 'multi_file', file_mapping: {
        strategy: 'explicit', match_on: ['region'], unmatched_policy: 'fail', source: side('s'), target: side('t') } },
    });
    await runInHistory(page, ctx, jobName);
    await expect(status(page, jobName)).toContainText(/passed/i);
    await expect(testId(page, `run-result-pass-rules-${jobName}`)).toContainText('2 expected difference(s) passed');
  });

  test('warnings and unfilled variables are shown, never hidden', async ({ authedPage: page }) => {
    const files = writeFiles('warn', ['id,note', '1,a'], ['id,note', '1,b']);
    const typo = name('typo');
    const unset = name('unset');
    await apiRule(ctx, typo, { scope: 'value', columns: ['notes'], check: { type: 'always' } });
    await apiRule(ctx, unset, {
      scope: 'value', columns: ['note'], check: { type: 'always' }, condition: "source.note == '{{no_such_variable}}'" });
    await post(ctx, '/api/jobs', fileJob(name('typo job'), files, [typo]));
    await post(ctx, '/api/jobs', fileJob(name('unset job'), files, [unset]));

    await runInHistory(page, ctx, name('typo job'));
    await expect(status(page, name('typo job'))).toContainText(/failed/i);
    await expect(testId(page, `run-result-pass-rules-${name('typo job')}`)).toContainText("'notes': the column is not compared");

    await runInHistory(page, ctx, name('unset job'));
    await expect(status(page, name('unset job'))).toContainText(/error/i);
    await expect(testId(page, `run-result-error-${name('unset job')}`)).toContainText('without a value: no_such_variable');
  });

  test('import/export moves a job together with its rules', async ({ authedPage: page }) => {
    const ruleName = name('portable');
    const jobName = name('portable job');
    const rule = await apiRule(ctx, ruleName, { scope: 'value', columns: ['note'], check: { type: 'always' } });
    await post(ctx, '/api/jobs', fileJob(jobName, writeFiles('portable', ['id,note', '1,a'], ['id,note', '1,b']), [ruleName]));

    await page.goto('/#import-export');
    await expect(testId(page, `import-export-check-pass_rules-${ruleName}`)).toBeVisible();
    await testId(page, `import-export-check-jobs-${jobName}`).check();
    const downloading = page.waitForEvent('download');
    await testId(page, 'import-export-export-btn').click();
    const bundle = fs.readFileSync(await (await downloading).path());

    await deleteJob(ctx, jobName);
    expect((await ctx.delete(`/api/pass-rules/${rule.id}`)).status()).toBe(204);
    await page.setInputFiles('[data-testid="import-export-file-input"]', {
      name: 'bundle.json', mimeType: 'application/json', buffer: bundle,
    });
    await expect(testId(page, `import-export-result-pass_rules-${ruleName}`)).toContainText('created');
    await expect(testId(page, `import-export-result-jobs-${jobName}`)).toContainText('created');
  });

  test('the tab and the dialog have no accessibility violations', async ({ authedPage: page }) => {
    const scan = async () => (await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']).analyze()).violations;
    await apiRule(ctx, name('axe'), { scope: 'value', columns: ['a'], check: { type: 'always' } });
    await openRules(page);
    await expect(testId(page, `pass-rule-${name('axe')}`)).toBeVisible();
    expect(await scan()).toEqual([]);
    await testId(page, 'pass-rule-add-btn').click();
    for (const check of ['date', 'mask', 'same_text', 'number', 'value_map', 'equivalent_values', 'formula']) {
      await testId(page, 'pass-rule-check-select').selectOption(check);
      expect(await scan(), check).toEqual([]);
    }
  });

  test('GitLab: the pipeline script passes with the rule on and fails with it off', async ({ authedPage: page }) => {
    test.setTimeout(120_000);
    const ruleName = name('pipeline');
    const jobName = name('pipeline job');
    const rule = await apiRule(ctx, ruleName, { scope: 'value', columns: ['run_date'], check: { type: 'date' } });
    await post(ctx, '/api/jobs', fileJob(
      jobName, writeFiles('pipeline', ['id,run_date', '1,2026-01-01'], ['id,run_date', '1,2026-12-18']), [ruleName]));
    const selection = await post(ctx, '/api/selections', {
      name: name('pipeline selection'), description: '', tags: [], job_sequence: [jobName] });
    const token = await post(ctx, '/api/tokens', { name: name('pipeline token'), role: 'ci_trigger' });
    const repo = makeScratchGitRepo();
    try {
      const launch = () => runAtomTargetScript('selection', selection.id, repo, token.raw_token, 'dev');
      const on = launch();
      expect(on.status, on.stdout + on.stderr).toBe(0);

      // Turned off in the UI; the pipeline definition stays the same.
      await openRules(page);
      const card = testId(page, `pass-rule-${ruleName}`);
      await card.locator('[data-testid="pass-rule-toggle-btn"]').click();
      await expect(card.locator('[data-testid="pass-rule-state"]')).toHaveText('Off');
      const off = launch();
      expect(off.status, off.stdout + off.stderr).toBe(1);

      // A pipeline token runs rules but cannot loosen them.
      const pipeline = await authedContext(token.raw_token);
      try {
        expect((await pipeline.get('/api/pass-rules')).status()).toBe(403);
        expect((await pipeline.put(`/api/pass-rules/${rule.id}`, { data: { enabled: true } })).status()).toBe(403);
      } finally {
        await pipeline.dispose();
      }
    } finally {
      await ctx.delete(`/api/selections/${selection.id}`);
      await ctx.delete(`/api/tokens/${token.id}`);
      fs.rmSync(repo, { recursive: true, force: true });
      fs.rmSync(`${repo}-origin.git`, { recursive: true, force: true });
    }
  });
});
