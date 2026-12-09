import fs from 'node:fs';
import path from 'node:path';
import type { Page, TestInfo } from '@playwright/test';
import { test, expect } from './fixtures';
import { authedContext, deleteJob, triggerRun, waitForTerminal } from './api-helpers';

// Every combination below uses made-up files (fixtures/data/profiles and the synthetic legacy
// result files); no real report data is involved.
const DATA = path.join(__dirname, 'fixtures', 'data', 'profiles');
const LEGACY_DATA = path.join(__dirname, 'fixtures', 'data', 'legacy');
const SAMPLES = path.join(__dirname, '..', 'parity', 'fixtures', 'synthetic_legacy');
const HTML_FILES = [
  'PASSED_HEDGETRADEFUT_E_20261130.html',
  'FAILED_TRADE_I2_20261130.html',
  'FAILED_TRADE_IA_20261130.html',
].map((name) => path.join(SAMPLES, name));
const LEGACY_JOBS = ['HEDGETRADEFUT_E', 'TRADE_I2', 'TRADE_IA'];
const DATASETS = ['same', 'substring', 'text', 'info', 'banner'];
const VARIABLE = 'e2e_profiles_date';
const SELECTION = 'e2e-legacy-selection';

// Modals are fixed to the viewport, so they are captured without full-page stitching.
async function snap(page: Page, testInfo: TestInfo, name: string, fullPage = false) {
  const file = testInfo.outputPath(`${name}.png`);
  await page.screenshot({ path: file, fullPage });
  await testInfo.attach(name, { path: file, contentType: 'image/png' });
}

async function snapLocator(page: Page, testInfo: TestInfo, name: string, selector: string) {
  const file = testInfo.outputPath(`${name}.png`);
  await page.locator(selector).screenshot({ path: file });
  await testInfo.attach(name, { path: file, contentType: 'image/png' });
}

async function getJob(ctx: any, name: string) {
  const jobs = await (await ctx.get('/api/jobs')).json();
  const job = jobs.find((j: any) => j.name === name);
  expect(job, `job ${name} exists`).toBeTruthy();
  return job;
}

function jobName(dataset: string) {
  return `e2e-cp-${dataset}`;
}

function multiFileJob(name: string, root: string, pattern: string, matchOn: string[], keys: string[], profile?: object) {
  return {
    name, job_type: 'reconciliation', key_columns: keys,
    params: {
      source_mode: 'multi_file',
      file_mapping: {
        strategy: 'explicit', match_on: matchOn,
        source: { kind: 'local', root: path.join(root, 'exp'), pattern },
        target: { kind: 'local', root: path.join(root, 'cand'), pattern },
      },
      ...(profile ? { comparison_profile: profile } : {}),
    },
  };
}

type MatcherRow = { column: string; type: 'equals' | 'same' | 'substring'; digits?: number; start?: number; end?: number };
type ProfileUi = {
  enabled: boolean;
  header?: 'auto' | 'none' | 'skip';
  skip?: number;
  text?: boolean;
  defaultType?: 'none' | 'same' | 'equals';
  defaultDigits?: number;
  matchers?: MatcherRow[];
  info?: string;
};

async function openEditor(page: Page, name: string) {
  await page.goto('/');
  await page.locator('[data-testid="nav-tab-jobs"]').click();
  await page.locator(`[data-testid="job-row-${name}-edit-btn"]`).click();
  await page.locator('[data-testid="job-modal-tab-settings"]').click();
}

async function configureProfile(page: Page, ui: ProfileUi) {
  await page.locator('[data-testid="job-modal-cp-enabled"]').setChecked(ui.enabled);
  if (!ui.enabled) return;
  await page.locator('[data-testid="job-modal-cp-header-row"]').selectOption(ui.header ?? 'auto');
  if (ui.header === 'skip') await page.locator('[data-testid="job-modal-cp-header-skip"]').fill(String(ui.skip ?? 1));
  await page.locator('[data-testid="job-modal-cp-read-as-text"]').setChecked(ui.text ?? false);
  await page.locator('[data-testid="job-modal-cp-default-type"]').selectOption(ui.defaultType ?? 'none');
  if (ui.defaultType === 'same') {
    await page.locator('[data-testid="job-modal-cp-default-digits"]').fill(String(ui.defaultDigits ?? 3));
  }
  for (const [i, row] of (ui.matchers ?? []).entries()) {
    await page.locator('[data-testid="job-modal-cp-add-matcher"]').click();
    const line = page.locator('[data-testid="job-modal-cp-matcher-row"]').nth(i);
    await line.locator('[data-testid="job-modal-cp-matcher-column"]').fill(row.column);
    await line.locator('[data-testid="job-modal-cp-matcher-type"]').selectOption(row.type);
    if (row.type === 'same') await page.getByLabel(`matcher decimals ${i + 1}`).fill(String(row.digits ?? 3));
    if (row.type === 'substring') {
      await page.getByLabel(`substring start ${i + 1}`).fill(String(row.start ?? 0));
      await page.getByLabel(`substring end ${i + 1}`).fill(String(row.end ?? 10));
    }
  }
  await page.locator('[data-testid="job-modal-cp-info-input"]').fill(ui.info ?? '');
}

type Expectation = { status?: 'PASSED' | 'FAILED'; error?: string; counts?: string; text?: string };
type Case = { title: string; dataset: string; ui: ProfileUi; expect: Expectation };

// Each matcher, header-row mode, read-as-text setting and INFO option, on and off, against
// files built so that exactly that setting decides the outcome.
const CASES: Case[] = [
  { title: 'no profile: numbers differing in the third decimal fail', dataset: 'same', ui: { enabled: false }, expect: { status: 'FAILED' } },
  { title: 'same(2) on the column passes', dataset: 'same', ui: { enabled: true, text: true, matchers: [{ column: 'Amount', type: 'same', digits: 2 }] }, expect: { status: 'PASSED', text: 'Amount: same(2)' } },
  { title: 'same(3) on the column fails', dataset: 'same', ui: { enabled: true, text: true, matchers: [{ column: 'Amount', type: 'same', digits: 3 }] }, expect: { status: 'FAILED' } },
  { title: 'default matcher same(2) passes', dataset: 'same', ui: { enabled: true, text: true, defaultType: 'same', defaultDigits: 2 }, expect: { status: 'PASSED' } },
  { title: 'default matcher equals fails', dataset: 'same', ui: { enabled: true, text: true, defaultType: 'equals' }, expect: { status: 'FAILED' } },
  { title: 'column matcher wins over the default matcher', dataset: 'same', ui: { enabled: true, text: true, defaultType: 'equals', matchers: [{ column: 'Amount', type: 'same', digits: 2 }] }, expect: { status: 'PASSED' } },
  { title: 'matcher column name ignores case and spaces', dataset: 'same', ui: { enabled: true, text: true, matchers: [{ column: ' amount ', type: 'same', digits: 2 }] }, expect: { status: 'PASSED' } },
  { title: 'no profile: timestamps differing in the time fail', dataset: 'substring', ui: { enabled: false }, expect: { status: 'FAILED' } },
  { title: 'substring 0..10 compares the date only and passes', dataset: 'substring', ui: { enabled: true, text: true, matchers: [{ column: 'Stamp', type: 'substring', start: 0, end: 10 }] }, expect: { status: 'PASSED' } },
  { title: 'substring 0..13 includes the hour and fails', dataset: 'substring', ui: { enabled: true, text: true, matchers: [{ column: 'Stamp', type: 'substring', start: 0, end: 13 }] }, expect: { status: 'FAILED' } },
  { title: 'equals on the timestamp fails', dataset: 'substring', ui: { enabled: true, text: true, matchers: [{ column: 'Stamp', type: 'equals' }] }, expect: { status: 'FAILED' } },
  { title: 'no profile: 007 and 7 are read as numbers and pass', dataset: 'text', ui: { enabled: false }, expect: { status: 'PASSED' } },
  { title: 'profile without read-as-text passes', dataset: 'text', ui: { enabled: true, text: false }, expect: { status: 'PASSED' } },
  { title: 'read as text keeps the leading zeros and fails', dataset: 'text', ui: { enabled: true, text: true }, expect: { status: 'FAILED' } },
  { title: 'read as text with same(0) compares the numbers and passes', dataset: 'text', ui: { enabled: true, text: true, matchers: [{ column: 'Code', type: 'same', digits: 0 }] }, expect: { status: 'PASSED' } },
  { title: 'no profile: a differing reference fails', dataset: 'info', ui: { enabled: false }, expect: { status: 'FAILED' } },
  { title: 'INFO column differences are listed and do not fail', dataset: 'info', ui: { enabled: true, text: true, info: 'Ref' }, expect: { status: 'PASSED', text: 'INFO columns differ in 2 cell(s)' } },
  { title: 'INFO column name ignores case', dataset: 'info', ui: { enabled: true, text: true, info: 'ref' }, expect: { status: 'PASSED', text: 'INFO columns differ in 2 cell(s)' } },
  { title: 'no profile: the banner line is read as the header', dataset: 'banner', ui: { enabled: false }, expect: { error: 'key_columns' } },
  { title: 'header row detect skips the banner and passes', dataset: 'banner', ui: { enabled: true, header: 'auto', text: true }, expect: { status: 'PASSED', counts: 'rows 1 / 1' } },
  { title: 'header row skip 1 line passes', dataset: 'banner', ui: { enabled: true, header: 'skip', skip: 1, text: true }, expect: { status: 'PASSED', counts: 'rows 1 / 1' } },
  { title: 'header row first line reads the banner as header', dataset: 'banner', ui: { enabled: true, header: 'none', text: true }, expect: { error: 'key_columns' } },
];

test.describe('29 comparison profile combinations', () => {
  test.use({ viewport: { width: 1280, height: 1400 } });

  let variableId: number | undefined;

  test.beforeAll(async ({ adminToken }) => {
    const ctx = await authedContext(adminToken);
    try {
      for (const dataset of DATASETS) {
        await deleteJob(ctx, jobName(dataset));
        const resp = await ctx.post('/api/jobs', {
          data: multiFileJob(jobName(dataset), path.join(DATA, dataset), 'D_{date:%Y%m%d}.csv', ['date'], ['Id']),
        });
        expect(resp.ok(), await resp.text()).toBeTruthy();
      }
      await deleteJob(ctx, 'e2e-cp-discovery');
      const disc = await ctx.post('/api/jobs', {
        data: multiFileJob('e2e-cp-discovery', path.join(DATA, 'discovery'), 'DATA_{region}_{date:%Y%m%d}.csv', ['region', 'date'], ['Id']),
      });
      expect(disc.ok(), await disc.text()).toBeTruthy();
      const variable = await ctx.post('/api/variables', {
        data: { name: VARIABLE, var_type: 'date', default_value: '2026-11-30', description: 'e2e profile combinations' },
      });
      expect(variable.ok(), await variable.text()).toBeTruthy();
      variableId = (await variable.json()).id;
    } finally {
      await ctx.dispose();
    }
  });

  test.afterAll(async ({ adminToken }) => {
    const ctx = await authedContext(adminToken);
    try {
      for (const name of [...DATASETS.map(jobName), 'e2e-cp-discovery', ...LEGACY_JOBS]) await deleteJob(ctx, name);
      if (variableId !== undefined) await ctx.delete(`/api/variables/${variableId}`);
      const selections = await (await ctx.get('/api/selections')).json();
      for (const s of selections) if (s.name === SELECTION) await ctx.delete(`/api/selections/${s.id}`);
    } finally {
      await ctx.dispose();
    }
  });

  for (const [index, c] of CASES.entries()) {
    test(`dry run ${String(index + 1).padStart(2, '0')}: ${c.dataset}: ${c.title}`, async ({ authedPage }, testInfo) => {
      await openEditor(authedPage, jobName(c.dataset));
      await configureProfile(authedPage, c.ui);
      await authedPage.locator('[data-testid="job-modal-cp-preview-btn"]').click();
      if (c.expect.error) {
        await expect(authedPage.locator('[data-testid="job-modal-cp-preview-error"]')).toContainText(c.expect.error);
      } else {
        const result = authedPage.locator('[data-testid="job-modal-cp-preview-result"]');
        await expect(result).toBeVisible();
        await expect(result.locator('span').first()).toHaveText(c.expect.status!);
        if (c.expect.counts) await expect(authedPage.locator('[data-testid="job-modal-cp-preview-counts"]')).toContainText(c.expect.counts);
        if (c.expect.text) await expect(result).toContainText(c.expect.text);
      }
      await snapLocator(authedPage, testInfo, `dry-run-${String(index + 1).padStart(2, '0')}-${c.dataset}`, '[data-testid="job-modal"] .modal-box');
    });
  }

  test('dry run without key columns asks for them', async ({ authedPage }, testInfo) => {
    await openEditor(authedPage, jobName('same'));
    await configureProfile(authedPage, { enabled: true, text: true });
    await authedPage.locator('[data-testid="job-modal-key-columns-input"]').fill('');
    await authedPage.locator('[data-testid="job-modal-cp-preview-btn"]').click();
    await expect(authedPage.locator('[data-testid="job-modal-cp-preview-error"]')).toContainText("enter the job's key columns");
    await snap(authedPage, testInfo, 'dry-run-no-keys');
  });

  test('profile edited in the UI is saved and shown again', async ({ authedPage, adminToken }, testInfo) => {
    await openEditor(authedPage, jobName('info'));
    await configureProfile(authedPage, {
      enabled: true, header: 'skip', skip: 0, text: true, defaultType: 'same', defaultDigits: 4,
      matchers: [{ column: 'Value', type: 'same', digits: 2 }, { column: 'Id', type: 'equals' }, { column: 'Ref', type: 'substring', start: 0, end: 1 }],
      info: 'Ref',
    });
    // An INFO column cannot also have a matcher: saving is refused and the editor stays open.
    await authedPage.locator('[data-testid="job-modal-save-btn"]').click();
    await expect(authedPage.getByText("INFO column 'Ref' must not also have a matcher").first()).toBeVisible();
    await expect(authedPage.locator('[data-testid="job-modal"]')).toBeVisible();
    await snap(authedPage, testInfo, 'profile-editor-info-and-matcher-refused');
    await authedPage.locator('[data-testid="job-modal-cp-info-input"]').fill('');
    await snap(authedPage, testInfo, 'profile-editor-filled');
    await authedPage.locator('[data-testid="job-modal-save-btn"]').click();
    await expect(authedPage.locator('[data-testid="job-modal"]')).toBeHidden();

    const ctx = await authedContext(adminToken);
    try {
      const job = await getJob(ctx, jobName('info'));
      expect(job.params.comparison_profile).toMatchObject({
        header_row: 0, read_as_text: true, default_matcher: { type: 'same', digits: 4 },
        matchers: { Value: { type: 'same', digits: 2 }, Id: { type: 'equals' }, Ref: { type: 'substring', start: 0, end: 1 } },
        info_columns: [],
      });
    } finally {
      await ctx.dispose();
    }

    await openEditor(authedPage, jobName('info'));
    await expect(authedPage.locator('[data-testid="job-modal-cp-enabled"]')).toBeChecked();
    await expect(authedPage.locator('[data-testid="job-modal-cp-header-row"]')).toHaveValue('skip');
    await expect(authedPage.locator('[data-testid="job-modal-cp-header-skip"]')).toHaveValue('0');
    await expect(authedPage.locator('[data-testid="job-modal-cp-default-type"]')).toHaveValue('same');
    await expect(authedPage.locator('[data-testid="job-modal-cp-matcher-row"]')).toHaveCount(3);
    await expect(authedPage.locator('[data-testid="job-modal-cp-info-input"]')).toHaveValue('');

    // Turning the profile off and saving removes it.
    await authedPage.locator('[data-testid="job-modal-cp-enabled"]').uncheck();
    await authedPage.locator('[data-testid="job-modal-save-btn"]').click();
    await expect(authedPage.locator('[data-testid="job-modal"]')).toBeHidden();
    const ctx2 = await authedContext(adminToken);
    try {
      const job = await getJob(ctx2, jobName('info'));
      expect(job.params.comparison_profile ?? null).toBeNull();
    } finally {
      await ctx2.dispose();
    }
  });

  const DISCOVERY: { title: string; recursive: boolean; filters: string; pairs: number }[] = [
    { title: 'without sub-folder search the candidate files are not found', recursive: false, filters: '', pairs: 0 },
    { title: 'sub-folder search finds both regions', recursive: true, filters: '', pairs: 2 },
    { title: 'a token filter keeps one region', recursive: true, filters: 'region=EU', pairs: 1 },
    { title: 'a formatted date variable filter keeps the business date', recursive: true, filters: `date={{${VARIABLE}:%Y%m%d}}`, pairs: 2 },
    { title: 'two filters combine', recursive: true, filters: `region=US\ndate={{${VARIABLE}:%Y%m%d}}`, pairs: 1 },
    { title: 'a filter for another date keeps nothing', recursive: true, filters: 'date=20261201', pairs: 0 },
  ];

  for (const [index, d] of DISCOVERY.entries()) {
    test(`discovery ${index + 1}: ${d.title}`, async ({ authedPage }, testInfo) => {
      await openEditor(authedPage, 'e2e-cp-discovery');
      await authedPage.locator('[data-testid="job-modal-mf-target-recursive"]').setChecked(d.recursive);
      await authedPage.locator('[data-testid="job-modal-mf-filters-input"]').fill(d.filters);
      await authedPage.locator('[data-testid="job-modal-mf-preview-btn"]').click();
      const result = authedPage.locator('[data-testid="job-modal-mf-preview-result"]');
      await expect(result).toContainText(`${d.pairs} pair(s) matched`);
      await expect(authedPage.locator('[data-testid="job-modal-mf-preview-pair"]')).toHaveCount(d.pairs);
      await snap(authedPage, testInfo, `discovery-${index + 1}`);
    });
  }

  test('discovery: a formatted date variable in the file pattern, then dry run the second pair', async ({ authedPage, adminToken }, testInfo) => {
    const ctx = await authedContext(adminToken);
    try {
      await deleteJob(ctx, 'e2e-cp-discovery');
      const resp = await ctx.post('/api/jobs', {
        data: multiFileJob('e2e-cp-discovery', path.join(DATA, 'discovery'), `DATA_{region}_{{${VARIABLE}:%Y%m%d}}.csv`, ['region'], ['Id']),
      });
      expect(resp.ok(), await resp.text()).toBeTruthy();
    } finally {
      await ctx.dispose();
    }
    await openEditor(authedPage, 'e2e-cp-discovery');
    await authedPage.locator('[data-testid="job-modal-mf-target-recursive"]').check();
    await authedPage.locator('[data-testid="job-modal-mf-preview-btn"]').click();
    await expect(authedPage.locator('[data-testid="job-modal-mf-preview-result"]')).toContainText('2 pair(s) matched');
    await authedPage.locator('[data-testid="job-modal-cp-enabled"]').check();
    await authedPage.locator('[data-testid="job-modal-cp-pair"]').fill('2');
    await authedPage.locator('[data-testid="job-modal-cp-preview-btn"]').click();
    const result = authedPage.locator('[data-testid="job-modal-cp-preview-result"]');
    await expect(result).toContainText('pair 2 of 2');
    await expect(result.locator('span').first()).toHaveText('PASSED');
    await snap(authedPage, testInfo, 'discovery-date-variable-pattern-dry-run');
  });

  async function openImport(page: Page) {
    await page.goto('/');
    await page.locator('[data-testid="nav-tab-jobs"]').click();
    await page.locator('[data-testid="legacy-import-open-btn"]').click();
    await expect(page.locator('[data-testid="legacy-import-modal"]')).toBeVisible();
  }

  async function fillImport(page: Page, files: string[], opts: { variable?: string; matcher?: 'same' | 'equals' | 'none'; text?: boolean } = {}) {
    await page.locator('[data-testid="legacy-import-files-input"]').setInputFiles(files);
    await page.locator('[data-testid="legacy-import-expected-root"]').fill(path.join(LEGACY_DATA, 'expected'));
    await page.locator('[data-testid="legacy-import-candidate-root"]').fill(path.join(LEGACY_DATA, 'candidate'));
    await page.locator('[data-testid="legacy-import-expected-prefix"]').fill('/legacy/ReconFiles/EXPECTED_CSV_RECON/REPORTS');
    await page.locator('[data-testid="legacy-import-candidate-prefix"]').fill('/legacy/ReconFiles/CANDIDATE_CSV_RECON/REPORTS');
    await page.locator('[data-testid="legacy-import-date-variable"]').selectOption(opts.variable ?? '');
    await page.locator('[data-testid="legacy-import-default-matcher"]').selectOption(opts.matcher ?? 'same');
    await page.locator('[data-testid="legacy-import-read-as-text"]').setChecked(opts.text ?? true);
  }

  test('legacy import 1: unpinned preview with row details', async ({ authedPage }, testInfo) => {
    await openImport(authedPage);
    await fillImport(authedPage, HTML_FILES);
    await authedPage.locator('[data-testid="legacy-import-preview-btn"]').click();
    const summary = authedPage.locator('[data-testid="legacy-import-summary"]');
    await expect(summary).toContainText('3 valid, 0 invalid, 0 skipped');
    await expect(summary).not.toContainText('pinned');
    const row = authedPage.locator('[data-testid="legacy-import-row-1"]');
    await row.getByRole('button', { name: 'Details' }).click();
    await expect(row).toContainText('keys:');
    await expect(row).toContainText('matcher(s)');
    await snap(authedPage, testInfo, 'legacy-import-unpinned-preview');
  });

  test('legacy import 2: changing an option after preview blocks import until preview again', async ({ authedPage }, testInfo) => {
    await openImport(authedPage);
    await fillImport(authedPage, HTML_FILES, { variable: VARIABLE });
    await authedPage.locator('[data-testid="legacy-import-preview-btn"]').click();
    await expect(authedPage.locator('[data-testid="legacy-import-summary"]')).toContainText('pinned to 20261130');
    await expect(authedPage.locator('[data-testid="legacy-import-import-btn"]')).toBeEnabled();
    for (const change of [
      () => authedPage.locator('[data-testid="legacy-import-default-matcher"]').selectOption('equals'),
      () => authedPage.locator('[data-testid="legacy-import-read-as-text"]').uncheck(),
      () => authedPage.locator('[data-testid="legacy-import-date-variable"]').selectOption(''),
      () => authedPage.locator('[data-testid="legacy-import-expected-root"]').fill(path.join(LEGACY_DATA, 'expected', 'x')),
    ]) {
      await change();
      await expect(authedPage.locator('[data-testid="legacy-import-stale"]')).toBeVisible();
      await expect(authedPage.locator('[data-testid="legacy-import-import-btn"]')).toBeDisabled();
    }
    await snap(authedPage, testInfo, 'legacy-import-stale-preview');
    await authedPage.locator('[data-testid="legacy-import-expected-root"]').fill(path.join(LEGACY_DATA, 'expected'));
    await authedPage.locator('[data-testid="legacy-import-preview-btn"]').click();
    await expect(authedPage.locator('[data-testid="legacy-import-stale"]')).toBeHidden();
    await expect(authedPage.locator('[data-testid="legacy-import-import-btn"]')).toBeEnabled();
  });

  test('legacy import 3: a file that is not a result is invalid, a repeated configuration is skipped', async ({ authedPage }, testInfo) => {
    const junk = testInfo.outputPath('FAILED_NOT_A_RESULT_20261130.html');
    fs.writeFileSync(junk, '<html><body><p>not a result file</p></body></html>');
    const copy = testInfo.outputPath('FAILED_TRADE_I2_20261201.html');
    fs.copyFileSync(path.join(SAMPLES, 'FAILED_TRADE_I2_20261130.html'), copy);
    await openImport(authedPage);
    await fillImport(authedPage, [...HTML_FILES, junk, copy]);
    await authedPage.locator('[data-testid="legacy-import-preview-btn"]').click();
    await expect(authedPage.locator('[data-testid="legacy-import-summary"]')).toContainText('3 valid, 1 invalid, 1 skipped');
    await snap(authedPage, testInfo, 'legacy-import-invalid-and-skipped');
  });

  test('legacy import 4: inventory sheet is cross-checked', async ({ authedPage }, testInfo) => {
    const inventory = testInfo.outputPath('inventory.csv');
    fs.writeFileSync(inventory, 'Report Name,Report Type,Primary Keys\nHEDGETRADEFUT,INTERNAL,Wrong Key\nMISSINGREPORT,X,Id\n');
    await openImport(authedPage);
    await authedPage.locator('[data-testid="legacy-import-inventory-input"]').setInputFiles(inventory);
    await fillImport(authedPage, HTML_FILES);
    await authedPage.locator('[data-testid="legacy-import-preview-btn"]').click();
    await expect(authedPage.locator('[data-testid="legacy-import-inventory-summary"]')).toContainText('Inventory: 2 report(s), 1 without a result file');
    await expect(authedPage.locator('[data-testid="legacy-import-modal"]')).toContainText('drift');
    await snap(authedPage, testInfo, 'legacy-import-inventory');
  });

  test('legacy import 5: options and a job selection are saved', async ({ authedPage, adminToken }, testInfo) => {
    await openImport(authedPage);
    await fillImport(authedPage, HTML_FILES, { matcher: 'equals', text: false });
    await authedPage.locator('[data-testid="legacy-import-preview-btn"]').click();
    await expect(authedPage.locator('[data-testid="legacy-import-summary"]')).toContainText('3 valid');
    await authedPage.locator('[data-testid="legacy-import-create-selection"]').check();
    await authedPage.locator('[data-testid="legacy-import-selection-name"]').fill(SELECTION);
    await snap(authedPage, testInfo, 'legacy-import-options-before-import');
    await authedPage.locator('[data-testid="legacy-import-import-btn"]').click();
    await expect(authedPage.locator('[data-testid="legacy-import-modal"]')).toBeHidden();

    const ctx = await authedContext(adminToken);
    try {
      for (const name of LEGACY_JOBS) {
        const job = await getJob(ctx, name);
        expect(job.params.comparison_profile.read_as_text).toBe(false);
        expect(job.params.comparison_profile.default_matcher).toMatchObject({ type: 'equals' });
      }
      const selections = await (await ctx.get('/api/selections')).json();
      expect(selections.map((s: any) => s.name)).toContain(SELECTION);
    } finally {
      await ctx.dispose();
    }
  });

  test('legacy import 6: re-import needs overwrite confirmation; run, History and HTML report', async ({ authedPage, adminToken }, testInfo) => {
    const setup = await authedContext(adminToken);
    try {
      for (const name of LEGACY_JOBS) await deleteJob(setup, name);
    } finally {
      await setup.dispose();
    }
    await openImport(authedPage);
    await fillImport(authedPage, HTML_FILES);
    await authedPage.locator('[data-testid="legacy-import-preview-btn"]').click();
    await expect(authedPage.locator('[data-testid="legacy-import-will-update"]:visible')).toHaveCount(0);
    await authedPage.locator('[data-testid="legacy-import-import-btn"]').click();
    await expect(authedPage.locator('[data-testid="legacy-import-modal"]')).toBeHidden();

    await openImport(authedPage);
    await fillImport(authedPage, HTML_FILES, { variable: VARIABLE });
    await authedPage.locator('[data-testid="legacy-import-preview-btn"]').click();
    await expect(authedPage.locator('[data-testid="legacy-import-will-update"]:visible')).toHaveCount(3);
    await expect(authedPage.locator('[data-testid="legacy-import-import-btn"]')).toBeDisabled();
    await snap(authedPage, testInfo, 'legacy-import-will-update');
    await authedPage.locator('[data-testid="legacy-import-confirm-overwrite"]').check();
    await expect(authedPage.locator('[data-testid="legacy-import-import-btn"]')).toBeEnabled();
    await authedPage.locator('[data-testid="legacy-import-import-btn"]').click();
    await expect(authedPage.locator('[data-testid="legacy-import-modal"]')).toBeHidden();

    const ctx = await authedContext(adminToken);
    let runId: string;
    let report: string;
    try {
      const job = await getJob(ctx, 'TRADE_I2');
      expect(job.params.comparison_profile.read_as_text).toBe(true);
      ({ run_id: runId } = await triggerRun(ctx, LEGACY_JOBS));
      await waitForTerminal(ctx, runId);
      const detail = await (await ctx.get(`/api/runs/${runId}`)).json();
      const status = Object.fromEntries(detail.results.map((r: any) => [r.query_name, r.status]));
      expect(status).toMatchObject({ HEDGETRADEFUT_E: 'PASSED', TRADE_I2: 'FAILED', TRADE_IA: 'FAILED' });
      const resp = await ctx.get(`/api/runs/${runId}/report`);
      expect(resp.ok()).toBeTruthy();
      report = await resp.text();
    } finally {
      await ctx.dispose();
    }
    expect(report).toContain('Matchers applied:');
    expect(report).toContain('INFO columns differ in');

    await authedPage.goto('/');
    await authedPage.locator('[data-testid="nav-tab-history"]').click();
    await authedPage.locator('[data-testid="history-subtab-runs"]').click();
    await authedPage.locator(`[data-testid="history-run-row-${runId}"]`).click();
    const pairs = authedPage.locator('[data-testid="run-result-file-pairs-HEDGETRADEFUT_E"]');
    await expect(pairs).toBeVisible();
    await pairs.locator('summary').click();
    await expect(pairs.locator('[data-testid="run-result-info-differences"]')).toContainText('INFO columns differ');
    await snap(authedPage, testInfo, 'history-run-file-pairs', true);

    const reportFile = testInfo.outputPath('run-report.html');
    fs.writeFileSync(reportFile, report);
    await testInfo.attach('run-report.html', { path: reportFile, contentType: 'text/html' });
    await authedPage.setContent(report);
    await authedPage.evaluate(() => document.querySelectorAll('details').forEach((d) => { (d as HTMLDetailsElement).open = true; }));
    await authedPage.locator('[data-testid="pair-profile-applied"]').first().scrollIntoViewIfNeeded();
    await expect(authedPage.locator('[data-testid="pair-profile-applied"]').first()).toBeVisible();
    await snap(authedPage, testInfo, 'html-report', true);
  });

  test('help: comparison profiles section and every step', async ({ authedPage }, testInfo) => {
    await authedPage.goto('/');
    await authedPage.locator('[data-testid="nav-tab-help"]').click();
    const section = authedPage.locator('#help-comparison-profiles, [data-testid="help-section-comparison-profiles"]').first();
    await section.scrollIntoViewIfNeeded();
    for (const title of [
      'Import legacy result files', 'Choose matchers for columns', 'Handle banner lines and sub-folders',
      'Dry run before saving', 'Re-import and update jobs', 'Read the result',
    ]) {
      await expect(section).toContainText(title);
    }
    await section.screenshot({ path: testInfo.outputPath('help-comparison-profiles.png') });
    await testInfo.attach('help-comparison-profiles', { path: testInfo.outputPath('help-comparison-profiles.png'), contentType: 'image/png' });
  });
});
