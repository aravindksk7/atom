import { test, expect } from './fixtures';
import {
  authedContext, createConfig, createFileJob, createPassingFileJob, deleteConfig, deleteJob, waitForTerminal,
} from './api-helpers';

test.describe('63 Max Duration and Health gate', () => {
  const jobs: string[] = [];
  const configs: number[] = [];

  test.afterEach(async ({ adminToken }) => {
    const ctx = await authedContext(adminToken);
    try {
      while (jobs.length) await deleteJob(ctx, jobs.pop()!);
      while (configs.length) await deleteConfig(ctx, configs.pop()!);
    } finally {
      await ctx.dispose();
    }
  });

  /** Presses Run Tests and returns the finished run's id and status. */
  async function launch(page: any, ctx: any, job: string) {
    await page.locator(`[data-testid="job-row-${job}-checkbox"]`).click();
    const [response] = await Promise.all([
      page.waitForResponse((r: any) => r.url().endsWith('/api/runs') && r.request().method() === 'POST'),
      page.locator('[data-testid="run-tests-btn"]').click(),
    ]);
    const { run_id } = await response.json();
    const body = await waitForTerminal(ctx, run_id);
    return { runId: run_id, body, settings: response.request().postDataJSON().run_settings };
  }

  async function historyRow(page: any, runId: string) {
    await page.goto('/');
    await page.locator('[data-testid="nav-tab-history"]').click();
    await page.locator('[data-testid="history-subtab-runs"]').click();
    return page.locator(`[data-testid="history-run-row-${runId}"]`);
  }

  for (const { title, create, status } of [
    { title: 'a slow job with differences stays FAILED', create: createFileJob, status: 'FAILED' },
    { title: 'a slow job that matches is SLOW', create: createPassingFileJob, status: 'SLOW' },
  ]) {
    test(title, async ({ authedPage, adminToken }) => {
      const name = `e2e-slow-${status.toLowerCase()}-${Date.now()}`;
      jobs.push(name);
      const ctx = await authedContext(adminToken);
      try {
        await create(ctx, name);
        await authedPage.goto('/');
        await authedPage.locator('[data-testid="nav-tab-jobs"]').click();
        await authedPage.getByLabel('Max Duration (s)').fill('0.000001');
        const { runId, body, settings } = await launch(authedPage, ctx, name);
        expect(settings.max_duration_seconds).toBe(0.000001);
        expect(body.status).toBe(status);
        await expect(await historyRow(authedPage, runId)).toContainText(status);
      } finally {
        await ctx.dispose();
      }
    });
  }

  test('Health gate stops a run whose database cannot be reached', async ({ authedPage, adminToken }) => {
    const stamp = Date.now();
    const name = `e2e-health-gate-${stamp}`;
    const marker = `marker-${stamp}`; // must not appear in the error
    jobs.push(name);
    const ctx = await authedContext(adminToken);
    try {
      const created = await ctx.post('/api/jobs', {
        data: { name, job_type: 'reconciliation', query: 'SELECT 1 AS id', key_columns: ['id'] },
      });
      expect(created.ok()).toBeTruthy();
      // Port 1 refuses connections at once.
      const config = await createConfig(ctx, `e2e-down-${stamp}`, 'dev', {
        db_type: 'postgresql', db_host: '127.0.0.1', db_port: 1, db_name: 'x',
        db_user: 'x', db_password: marker, db_connect_timeout: 2,
      });
      configs.push(config.id);

      await authedPage.goto('/');
      await authedPage.locator('[data-testid="nav-tab-jobs"]').click();
      await authedPage.locator('#a11y-launch-saved-config').selectOption(String(config.id));
      await authedPage.getByRole('button', { name: 'Live Connections' }).first().click();
      await authedPage.getByLabel('launchsettings health check').check();
      const { runId, body, settings } = await launch(authedPage, ctx, name);
      expect(settings).toMatchObject({ health_check: true, use_live_connections: true });
      expect(body.status).toBe('ERROR');

      await (await historyRow(authedPage, runId)).click();
      const error = authedPage.locator('[data-testid="run-result-error-<run>"]');
      await expect(error).toContainText('Health check failed: source (dev): ');
      await expect(error).toContainText('target (');
      await expect(error).not.toContainText(marker);
    } finally {
      await ctx.dispose();
    }
  });
});
