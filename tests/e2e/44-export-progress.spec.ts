import type { Page } from '@playwright/test';
import { test, expect } from './fixtures';
import { createFileJob, triggerRun, waitForTerminal, deleteJob, authedContext } from './api-helpers';

const NOW = '2026-11-04T10:00:00+00:00';

function job(name: string, state: string, extra: Record<string, unknown> = {}) {
  return { name, state, rows: 0, started_at: null, finished_at: null, error: null, ...extra };
}

const RUNNING_JOBS = [
  job('curves', 'done', { rows: 8, started_at: NOW, finished_at: '2026-11-04T10:00:12+00:00' }),
  job('rates', 'failed', { rows: 2, started_at: NOW, finished_at: NOW, error: 'ORA-12541: no listener' }),
  job('prices', 'running', { started_at: NOW }),
  job('volumes', 'waiting'),
];

test.describe('Difference export progress', () => {
  let jobName = '';
  let runId = '';

  function exportBody(status: string, metadata: Record<string, unknown>) {
    return {
      export_id: 'exp-1', run_id: runId, format: 'csv_grouped', status, row_count: 0,
      error_message: null, artifact_path: null, created_at: NOW, started_at: NOW,
      completed_at: null, recomputed_at: null, metadata,
    };
  }

  test.beforeEach(async ({ adminToken }) => {
    const ctx = await authedContext(adminToken);
    jobName = `e2e-export-progress-${Date.now()}`;
    await createFileJob(ctx, jobName);
    ({ run_id: runId } = await triggerRun(ctx, [jobName]));
    await waitForTerminal(ctx, runId);
    await ctx.dispose();
  });

  test.afterEach(async ({ adminToken }) => {
    const ctx = await authedContext(adminToken);
    await deleteJob(ctx, jobName);
    await ctx.dispose();
  });

  async function mockExport(page: Page, finishWhen: () => boolean) {
    let polls = 0;
    await page.route(`**/api/runs/${runId}/differences/download*`, (route) =>
      route.fulfill({ status: 202, json: { requires_export_job: true } }));
    await page.route(`**/api/runs/${runId}/exports`, (route) =>
      route.fulfill({ status: 202, json: exportBody('RUNNING', { progress: { jobs: RUNNING_JOBS } }) }));
    await page.route(`**/api/runs/${runId}/exports/exp-1`, (route) => {
      polls += 1;
      if (!finishWhen()) {
        return route.fulfill({ json: exportBody('RUNNING', { progress: { jobs: RUNNING_JOBS } }) });
      }
      return route.fulfill({
        json: exportBody('COMPLETED', {
          recomputed_at: NOW,
          failed_jobs: ['rates'],
          progress: { jobs: RUNNING_JOBS.map((entry) => (entry.state === 'failed' ? entry : { ...entry, state: 'done' })) },
        }),
      });
    });
    await page.route(`**/api/runs/${runId}/exports/exp-1/download`, (route) =>
      route.fulfill({ contentType: 'text/csv', body: 'test_name\n' }));
    return () => polls;
  }

  async function openRun(page: Page) {
    await page.goto('/');
    await page.locator('[data-testid="nav-tab-history"]').click();
    await page.locator('[data-testid="history-subtab-runs"]').click();
    await page.locator(`[data-testid="history-run-row-${runId}"]`).click();
  }

  test('a run of one job still offers both CSV layouts', async ({ authedPage }) => {
    await openRun(authedPage);
    const parquet = authedPage.getByRole('button', { name: /All differences PARQUET/ });
    const before = await parquet.boundingBox();
    await authedPage.getByRole('button', { name: /All differences CSV/ }).click();
    // The menu floats over the page: opening it must not push the other links.
    await expect(authedPage.locator('[data-testid="history-diff-csv-menu"]')).toHaveCSS('position', 'absolute');
    await expect(authedPage.locator('[data-testid="history-diff-csv-menu"]')).toHaveCSS('z-index', '50');
    expect(await parquet.boundingBox()).toEqual(before);
    const menu = authedPage.locator('[data-testid="history-diff-csv-menu"]');
    await expect(menu).toBeVisible();
    await expect(menu).toContainText('1 job ·');
    await expect(authedPage.locator('[data-testid="history-diff-layout-grouped"]')).toBeVisible();
    await expect(authedPage.locator('[data-testid="history-diff-layout-split"]')).toBeVisible();
  });

  test('shows each job while running, then collapses to a summary with its gaps', async ({ authedPage }) => {
    let finished = false;
    await mockExport(authedPage, () => finished);
    await openRun(authedPage);

    await authedPage.getByRole('button', { name: /All differences CSV/ }).click();
    await authedPage.locator('[data-testid="history-diff-download-btn"]').click();

    const panel = authedPage.locator('[data-testid="export-panel-csv_grouped"]');
    await expect(panel).toBeVisible();
    await expect(panel.locator('[data-testid="export-progress-bar"]')).toHaveAttribute('aria-valuenow', '50');
    const rows = panel.locator('[data-testid="export-job-row"]');
    await expect(rows).toHaveCount(4);
    await expect(rows.nth(0)).toContainText('8 rows');
    await expect(rows.nth(1)).toContainText('ORA-12541');
    await expect(rows.nth(2)).toContainText('running for');
    await expect(rows.nth(3)).toContainText('waiting');

    const downloadPromise = authedPage.waitForEvent('download');
    finished = true;
    await downloadPromise;

    await expect(rows.first()).toBeHidden();
    await expect(panel.locator('[data-testid="export-rebuilt-notice"]')).toContainText('may differ from the original run');
    await expect(panel.locator('[data-testid="export-gap-warning"]')).toContainText('1 job');
  });

  test('keeps waiting past the old 8 minute limit', async ({ authedPage }) => {
    test.setTimeout(180_000);
    await authedPage.clock.install();
    let finished = false;
    const polls = await mockExport(authedPage, () => finished);
    await openRun(authedPage);

    await authedPage.getByRole('button', { name: /All differences CSV/ }).click();
    await authedPage.locator('[data-testid="history-diff-download-btn"]').click();

    for (let done = 1; done <= 245; done += 1) {
      await expect.poll(polls).toBeGreaterThanOrEqual(done);
      await authedPage.clock.fastForward(2000);
    }
    await expect(authedPage.locator('[data-testid="export-panel-csv_grouped"]')).toBeVisible();
    await expect(authedPage.getByText('Export job timed out')).toHaveCount(0);

    const downloadPromise = authedPage.waitForEvent('download');
    finished = true;
    await authedPage.clock.fastForward(2000);
    await downloadPromise;
  });

  test('a brief API outage while polling is not reported as a failure', async ({ authedPage }) => {
    let outage = 3;
    await mockExport(authedPage, () => true);
    await authedPage.route(`**/api/runs/${runId}/exports/exp-1`, (route) => {
      if (outage > 0) {
        outage -= 1;
        return route.abort();
      }
      return route.fallback();
    });
    await openRun(authedPage);

    const downloadPromise = authedPage.waitForEvent('download');
    await authedPage.getByRole('button', { name: /All differences CSV/ }).click();
    await authedPage.locator('[data-testid="history-diff-download-btn"]').click();
    await downloadPromise;

    await expect(authedPage.getByText('Full export failed')).toHaveCount(0);
  });
});

test.describe('All differences CSV layout choice', () => {
  const jobNames: string[] = [];
  let runId = '';

  test.beforeEach(async ({ adminToken }) => {
    const ctx = await authedContext(adminToken);
    jobNames.length = 0;
    for (const suffix of ['a', 'b']) {
      const name = `e2e-export-layout-${suffix}-${Date.now()}`;
      await createFileJob(ctx, name);
      jobNames.push(name);
    }
    ({ run_id: runId } = await triggerRun(ctx, jobNames));
    await waitForTerminal(ctx, runId);
    await ctx.dispose();
  });

  test.afterEach(async ({ adminToken }) => {
    const ctx = await authedContext(adminToken);
    for (const name of jobNames) await deleteJob(ctx, name);
    await ctx.dispose();
  });

  async function mockLayoutExport(page: Page, requested: string[]) {
    await page.route(`**/api/runs/${runId}/differences/download*`, (route) =>
      route.fulfill({ status: 202, json: { requires_export_job: true } }));
    await page.route(`**/api/runs/${runId}/exports`, (route) => {
      const format = route.request().postDataJSON().format;
      requested.push(format);
      return route.fulfill({ status: 202, json: {
        export_id: 'exp-1', run_id: runId, format, status: 'COMPLETED', row_count: 0,
        error_message: null, artifact_path: null, created_at: NOW, started_at: NOW,
        completed_at: NOW, recomputed_at: null, metadata: {},
      } });
    });
    await page.route(`**/api/runs/${runId}/exports/exp-1`, (route) => route.fulfill({ json: {
      export_id: 'exp-1', run_id: runId, format: requested.at(-1), status: 'COMPLETED', row_count: 0,
      error_message: null, artifact_path: null, created_at: NOW, started_at: NOW,
      completed_at: NOW, recomputed_at: null, metadata: {},
    } }));
    await page.route(`**/api/runs/${runId}/exports/exp-1/download`, (route) => {
      const split = requested.at(-1) === 'csv_split';
      return route.fulfill({
        contentType: split ? 'application/zip' : 'text/csv',
        headers: { 'Content-Disposition': `attachment; filename="run_${runId.slice(0, 8)}.${split ? 'zip' : 'csv'}"` },
        body: split ? 'PK' : 'job_seq,job_name\n',
      });
    });
  }

  async function openRun(page: Page) {
    await page.goto('/');
    await page.locator('[data-testid="nav-tab-history"]').click();
    await page.locator('[data-testid="history-subtab-runs"]').click();
    await page.locator(`[data-testid="history-run-row-${runId}"]`).click();
  }

  test('asks for a layout and downloads a zip split by job', async ({ authedPage }) => {
    const requested: string[] = [];
    await mockLayoutExport(authedPage, requested);
    await openRun(authedPage);

    await authedPage.locator('[data-testid="history-all-differences-csv-btn"]').click();
    const menu = authedPage.locator('[data-testid="history-diff-csv-menu"]');
    await expect(menu).toBeVisible();
    await expect(menu).toContainText('2 jobs');
    await expect(authedPage.locator('[data-testid="history-diff-layout-grouped"]')).toBeChecked();

    await authedPage.locator('[data-testid="history-diff-layout-split"]').check();
    const downloadPromise = authedPage.waitForEvent('download');
    await authedPage.locator('[data-testid="history-diff-download-btn"]').click();
    const download = await downloadPromise;

    expect(requested).toEqual(['csv_split']);
    expect(download.suggestedFilename()).toMatch(/\.zip$/);
    await expect(menu).toBeHidden();
  });

  test('downloads one grouped file by default', async ({ authedPage }) => {
    const requested: string[] = [];
    await mockLayoutExport(authedPage, requested);
    await openRun(authedPage);

    await authedPage.locator('[data-testid="history-all-differences-csv-btn"]').click();
    const downloadPromise = authedPage.waitForEvent('download');
    await authedPage.locator('[data-testid="history-diff-download-btn"]').click();
    const download = await downloadPromise;

    expect(requested).toEqual(['csv_grouped']);
    expect(download.suggestedFilename()).toMatch(/\.csv$/);
  });
});
