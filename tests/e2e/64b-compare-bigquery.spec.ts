import { test, expect } from './fixtures';
import path from 'node:path';
import { authedContext, createConfig, deleteConfig, deleteJob } from './api-helpers';

const FIXTURE_DIR = path.join(__dirname, 'fixtures', 'data');

async function openMatrixCompare(page: import('@playwright/test').Page) {
  await page.goto('/');
  await page.locator('[data-testid="nav-tab-compare"]').click();
  await page.locator('[data-testid="compare-subtab-matrix"]').click();
}

test.describe('64b compare / Matrix BigQuery', () => {
  let configId: number | null = null;
  const savedJobName = `e2e_saved_matrix_bigquery_${Date.now()}`;

  test.beforeAll(async ({ adminToken }) => {
    const ctx = await authedContext(adminToken);
    try {
      const cfg = await createConfig(ctx, `e2e-bq-matrix-cfg-${Date.now()}`, 'qa', {
        db_host: 'localhost',
        db_password: 'unused',
        gcp_auth: 'anonymous',
        gcp_project: 'atom-test',
        gcp_bigquery_endpoint_url: 'http://127.0.0.1:19050',
      });
      configId = cfg.id;
    } finally {
      await ctx.dispose();
    }
  });

  test.afterAll(async ({ adminToken }) => {
    const ctx = await authedContext(adminToken);
    try {
      await deleteJob(ctx, savedJobName);
      if (configId) await deleteConfig(ctx, configId);
    } finally {
      await ctx.dispose();
    }
  });

  test('BigQuery mode is selectable on both Matrix sides and saved job reopens with its values', async ({ authedPage }) => {
    await openMatrixCompare(authedPage);

    // Select BigQuery on Source A and verify fields
    await authedPage.locator('[data-testid="compare-matrix-source-a-mode-bigquery"]').click();
    await expect(authedPage.locator('[data-testid="compare-matrix-source-a-bigquery-config"]')).toBeVisible();
    await expect(authedPage.locator('[data-testid="compare-matrix-source-a-bigquery-query-textarea"]')).toBeVisible();
    await expect(authedPage.locator('[data-testid="compare-matrix-source-a-bigquery-max-bytes-input"]')).toBeVisible();

    await authedPage.locator('[data-testid="compare-matrix-source-a-bigquery-config"]').selectOption(String(configId));
    await authedPage.locator('[data-testid="compare-matrix-source-a-bigquery-query-textarea"]').fill('atom-test.e2e_raw.orders');
    await authedPage.locator('[data-testid="compare-matrix-source-a-bigquery-max-bytes-input"]').fill('50000000');

    // Also verify BigQuery mode works on Source B before switching Source B to File
    await authedPage.locator('[data-testid="compare-matrix-source-b-mode-bigquery"]').click();
    await expect(authedPage.locator('[data-testid="compare-matrix-source-b-bigquery-config"]')).toBeVisible();
    await authedPage.locator('[data-testid="compare-matrix-source-b-bigquery-query-textarea"]').fill('SELECT * FROM `atom-test.e2e_raw.orders`');

    await authedPage.locator('[data-testid="compare-matrix-source-b-mode-file"]').click();
    await authedPage.locator('[data-testid="compare-matrix-source-b-path-input"]').fill(path.join(FIXTURE_DIR, 'target.csv'));
    await authedPage.locator('[data-testid="matrix-key-columns-input"]').fill('id');

    // Save as Job
    await authedPage.locator('[data-testid="compare-matrix-save-job-btn"]').click();
    await expect(authedPage.locator('[data-testid="compare-save-job-modal"]')).toBeVisible();
    await authedPage.locator('[data-testid="compare-save-job-name"]').fill(savedJobName);
    await authedPage.locator('[data-testid="compare-save-job-confirm"]').click();
    await expect(authedPage.locator('[data-testid="compare-save-job-modal"]')).toBeHidden();

    // Navigate to Jobs and reopen for edit
    await authedPage.locator('[data-testid="nav-tab-jobs"]').click();
    await expect(authedPage.locator(`[data-testid="job-row-${savedJobName}"]`)).toBeVisible();
    await authedPage.locator(`[data-testid="job-row-${savedJobName}-edit-btn"]`).click();

    await expect(authedPage.locator('[data-testid="compare-subtab-matrix"]')).toHaveClass(/active/);
    await expect(authedPage.locator('[data-testid="compare-matrix-source-a-mode-bigquery"]')).toHaveClass(/active/);
    await expect(authedPage.locator('[data-testid="compare-matrix-source-a-bigquery-config"]')).toHaveValue(String(configId));
    await expect(authedPage.locator('[data-testid="compare-matrix-source-a-bigquery-query-textarea"]')).toHaveValue('atom-test.e2e_raw.orders');
    await expect(authedPage.locator('[data-testid="compare-matrix-source-a-bigquery-max-bytes-input"]')).toHaveValue('50000000');
  });
});
