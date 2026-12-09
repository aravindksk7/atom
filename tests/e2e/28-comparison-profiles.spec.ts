import path from 'node:path';
import { test, expect } from './fixtures';
import { authedContext, deleteJob, triggerRun, waitForTerminal } from './api-helpers';

// Made-up result files with the layout of real legacy results (see make_fixtures.py there).
const SAMPLES = path.join(__dirname, '..', 'parity', 'fixtures', 'synthetic_legacy');
const DATA = path.join(__dirname, 'fixtures', 'data', 'legacy');
const HTML_FILES = [
  'PASSED_HEDGETRADEFUT_E_20261130.html',
  'FAILED_TRADE_I2_20261130.html',
  'FAILED_TRADE_IA_20261130.html',
].map((name) => path.join(SAMPLES, name));
const JOBS = ['HEDGETRADEFUT_E', 'TRADE_I2', 'TRADE_IA'];
const VARIABLE = 'e2e_business_date';

test.describe('28 comparison profiles and legacy import', () => {
  let variableId: number | undefined;

  test.beforeAll(async ({ adminToken }) => {
    const ctx = await authedContext(adminToken);
    try {
      const resp = await ctx.post('/api/variables', {
        data: { name: VARIABLE, var_type: 'date', default_value: '2026-11-30', description: 'e2e legacy import' },
      });
      expect(resp.ok()).toBeTruthy();
      variableId = (await resp.json()).id;
    } finally {
      await ctx.dispose();
    }
  });

  test.afterAll(async ({ adminToken }) => {
    const ctx = await authedContext(adminToken);
    try {
      for (const name of [...JOBS, 'e2e-profile-job']) await deleteJob(ctx, name);
      if (variableId !== undefined) await ctx.delete(`/api/variables/${variableId}`);
    } finally {
      await ctx.dispose();
    }
  });

  test('import legacy results from the UI, run the jobs, read the result in History', async ({ authedPage, adminToken }) => {
    await authedPage.goto('/');
    await authedPage.locator('[data-testid="nav-tab-jobs"]').click();
    await authedPage.locator('[data-testid="legacy-import-open-btn"]').click();
    await expect(authedPage.locator('[data-testid="legacy-import-modal"]')).toBeVisible();

    await authedPage.locator('[data-testid="legacy-import-files-input"]').setInputFiles(HTML_FILES);
    await authedPage.locator('[data-testid="legacy-import-expected-root"]').fill(path.join(DATA, 'expected'));
    await authedPage.locator('[data-testid="legacy-import-candidate-root"]').fill(path.join(DATA, 'candidate'));
    await authedPage.locator('[data-testid="legacy-import-expected-prefix"]').fill('/legacy/ReconFiles/EXPECTED_CSV_RECON/REPORTS');
    await authedPage.locator('[data-testid="legacy-import-candidate-prefix"]').fill('/legacy/ReconFiles/CANDIDATE_CSV_RECON/REPORTS');
    await authedPage.locator('[data-testid="legacy-import-date-variable"]').selectOption(VARIABLE);
    await authedPage.locator('[data-testid="legacy-import-preview-btn"]').click();

    await expect(authedPage.locator('[data-testid="legacy-import-summary"]')).toContainText('3 valid, 0 invalid');
    await expect(authedPage.locator('[data-testid="legacy-import-summary"]')).toContainText('pinned to 20261130');
    await expect(authedPage.locator('[data-testid="legacy-import-row-1"]')).toBeVisible();

    await authedPage.locator('[data-testid="legacy-import-import-btn"]').click();
    await expect(authedPage.locator('[data-testid="legacy-import-modal"]')).toBeHidden();
    for (const name of JOBS) {
      await expect(authedPage.locator(`[data-testid="job-row-${name}"]`)).toBeVisible();
    }

    // Run them and check the outcomes match the legacy results: one pass, two single-side failures.
    const ctx = await authedContext(adminToken);
    let runId: string;
    try {
      ({ run_id: runId } = await triggerRun(ctx, JOBS));
      await waitForTerminal(ctx, runId);
      const detail = await (await ctx.get(`/api/runs/${runId}`)).json();
      const status = Object.fromEntries(detail.results.map((r: any) => [r.query_name, r.status]));
      expect(status).toMatchObject({ HEDGETRADEFUT_E: 'PASSED', TRADE_I2: 'FAILED', TRADE_IA: 'FAILED' });
    } finally {
      await ctx.dispose();
    }

    await authedPage.goto('/');   // reload so History lists the run started through the API
    await authedPage.locator('[data-testid="nav-tab-history"]').click();
    await authedPage.locator('[data-testid="history-subtab-runs"]').click();
    await authedPage.locator(`[data-testid="history-run-row-${runId}"]`).click();
    const pairs = authedPage.locator('[data-testid="run-result-file-pairs-HEDGETRADEFUT_E"]');
    await expect(pairs).toBeVisible();
    await pairs.locator('summary').click();
    await expect(pairs).toContainText('PV01: equals');
    await expect(pairs.locator('[data-testid="run-result-info-differences"]')).toContainText('INFO columns differ');
  });

  test('edit a profiled job and dry-run it', async ({ authedPage, adminToken }) => {
    const ctx = await authedContext(adminToken);
    try {
      const resp = await ctx.post('/api/jobs', {
        data: {
          name: 'e2e-profile-job', job_type: 'reconciliation',
          key_columns: ['Product Description', 'Commodity', 'Book'],
          params: {
            source_mode: 'multi_file',
            file_mapping: {
              strategy: 'explicit', match_on: ['date'],
              source: { kind: 'local', root: path.join(DATA, 'expected', 'INTERNAL', 'EOD'), pattern: 'HEDGETRADEFUT_E_{date:%Y%m%d}.csv' },
              target: { kind: 'local', root: path.join(DATA, 'candidate', 'INTERNAL', 'EOD'), pattern: 'HEDGETRADEFUT_E_{date:%Y%m%d}.csv' },
            },
            comparison_profile: {
              header_row: 'auto', read_as_text: true, default_matcher: { type: 'same', digits: 3 },
              matchers: { PV01: { type: 'equals' } }, info_columns: ['Trade Id'],
            },
          },
        },
      });
      expect(resp.ok()).toBeTruthy();
    } finally {
      await ctx.dispose();
    }

    await authedPage.goto('/');
    await authedPage.locator('[data-testid="nav-tab-jobs"]').click();
    await authedPage.locator('[data-testid="job-row-e2e-profile-job-edit-btn"]').click();
    await authedPage.locator('[data-testid="job-modal-tab-settings"]').click();

    await expect(authedPage.locator('[data-testid="job-modal-cp-enabled"]')).toBeChecked();
    await expect(authedPage.locator('[data-testid="job-modal-cp-read-as-text"]')).toBeChecked();
    await expect(authedPage.locator('[data-testid="job-modal-cp-matcher-row"]')).toHaveCount(1);
    await expect(authedPage.locator('[data-testid="job-modal-cp-info-input"]')).toHaveValue('Trade Id');

    await authedPage.locator('[data-testid="job-modal-cp-preview-btn"]').click();
    const result = authedPage.locator('[data-testid="job-modal-cp-preview-result"]');
    await expect(result).toBeVisible();
    await expect(result).toContainText('PASSED');
    await expect(authedPage.locator('[data-testid="job-modal-cp-preview-counts"]')).toContainText('matched 45');

    // Turning the profile off shows why it is needed: the banner line is read as the header.
    await authedPage.locator('[data-testid="job-modal-cp-enabled"]').uncheck();
    await authedPage.locator('[data-testid="job-modal-cp-preview-btn"]').click();
    await expect(authedPage.locator('[data-testid="job-modal-cp-preview-error"]')).toContainText('key_columns');
  });
});
