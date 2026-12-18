import { APIRequestContext, Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { test, expect } from './fixtures';
import { authedContext } from './api-helpers';

const STAMP = Date.now();
const testId = (page: Page, id: string) => page.locator(`[data-testid="${id}"]`);

let ctx: APIRequestContext;
const createdIds: number[] = [];

async function apiCreateConfig(
  name: string,
  configData: Record<string, unknown>,
  envName = 'dev',
) {
  const resp = await ctx.post('/api/configs', {
    data: { name, env_name: envName, config_data: configData },
  });
  if (!resp.ok()) {
    throw new Error(`POST /api/configs failed: ${resp.status()} ${await resp.text()}`);
  }
  const body = await resp.json();
  createdIds.push(body.id);
  return body as { id: number; name: string; env_name: string; config_data: Record<string, unknown> };
}

async function apiGetConfig(id: number) {
  const resp = await ctx.get(`/api/configs/${id}`);
  if (!resp.ok()) {
    throw new Error(`GET /api/configs/${id} failed: ${resp.status()} ${await resp.text()}`);
  }
  return resp.json() as Promise<{ id: number; name: string; env_name: string; config_data: Record<string, unknown> }>;
}

async function openConfigTab(page: Page) {
  await page.goto('/');
  await testId(page, 'nav-tab-config').click();
  await expect(testId(page, 'config-new-btn')).toBeVisible();
}

test.describe('64 config cloud settings', () => {
  test.beforeAll(async ({ adminToken }) => {
    ctx = await authedContext(adminToken);
  });

  test.afterAll(async () => {
    for (const id of createdIds) {
      await ctx.delete(`/api/configs/${id}`).catch(() => {});
    }
    const all = (await (await ctx.get('/api/configs')).json()) as Array<{ id: number; name: string }>;
    for (const cfg of all) {
      if (cfg.name.includes(String(STAMP))) {
        await ctx.delete(`/api/configs/${cfg.id}`).catch(() => {});
      }
    }
    await ctx.dispose();
  });

  test('saving an unrelated change keeps AWS and Airflow settings', async ({ authedPage: page }) => {
    const created = await apiCreateConfig(`e2e-keep-${STAMP}`, {
      db_host: 'localhost',
      db_password: '',
      aws_region: 'eu-west-1',
      aws_secret_access_key: 'aws-super-secret',
      mwaa_environment: 'm1',
      bo_server_utc_offset_hours: 1,
    });

    await openConfigTab(page);
    await testId(page, `config-row-${created.id}-edit-btn`).click();
    await expect(testId(page, 'config-modal')).toBeVisible();

    const renamed = `e2e-keep-renamed-${STAMP}`;
    await testId(page, 'config-modal-name-input').fill(renamed);
    await testId(page, 'config-modal-save-btn').click();
    await expect(testId(page, 'config-modal')).toBeHidden();

    const got = await apiGetConfig(created.id);
    expect(got.name).toBe(renamed);
    expect(got.config_data.aws_region).toBe('eu-west-1');
    expect(got.config_data.mwaa_environment).toBe('m1');
    expect(got.config_data.bo_server_utc_offset_hours).toBe(1);
    expect(got.config_data.aws_secret_access_key).toBe('********');
  });

  test('removing the last named connection still removes it', async ({ authedPage: page }) => {
    const varResp = await ctx.post('/api/variables', {
      data: { name: `e2e_var_${STAMP}`, var_type: 'text', default_value: 'default_v' },
    });
    expect(varResp.ok()).toBeTruthy();
    const createdVar = await varResp.json();

    try {
      const created = await apiCreateConfig(`e2e-remove-${STAMP}`, {
        db_type: 'postgresql',
        db_host: 'pg.internal',
        db_password: '',
        db_sslmode: 'require',
        connections: {
          extra_db: { db_host: 'extra.internal', db_name: 'extra' },
        },
        api_base_host: 'https://api.example.com',
        api_endpoints: {
          orders: { base_url: 'https://api.example.com', path: 'orders', method: 'GET' },
        },
        variables: {
          [`e2e_var_${STAMP}`]: 'override_v',
        },
      });

      await openConfigTab(page);
      await testId(page, `config-row-${created.id}-edit-btn`).click();
      await expect(testId(page, 'config-modal')).toBeVisible();

      const modal = testId(page, 'config-modal');
      // Remove the named connection and API endpoint via their remove buttons.
      await modal.locator('button:has-text("✕")').first().click();
      await modal.locator('button:has-text("✕")').first().click();
      await modal.locator('#a11y-config-base-host-shared-optional').fill('');
      await testId(page, `config-modal-variable-e2e_var_${STAMP}-input`).fill('');
      await testId(page, 'config-modal-db-type-select').selectOption('mssql');

      await testId(page, 'config-modal-save-btn').click();
      await expect(testId(page, 'config-modal')).toBeHidden();

      const got = await apiGetConfig(created.id);
      expect(got.config_data.connections).toBeUndefined();
      expect(got.config_data.api_endpoints).toBeUndefined();
      expect(got.config_data.variables).toBeUndefined();
      expect(got.config_data.api_base_host).toBeUndefined();
      expect(got.config_data.db_sslmode).toBe('');
    } finally {
      await ctx.delete(`/api/variables/${createdVar.id}`).catch(() => {});
    }
  });

  test('edits Google Cloud and Airflow settings', async ({ authedPage: page }) => {
    const cfgName = `e2e-cloud-edit-${STAMP}`;
    await openConfigTab(page);
    await testId(page, 'config-new-btn').click();
    await expect(testId(page, 'config-modal')).toBeVisible();

    await testId(page, 'config-modal-name-input').fill(cfgName);

    // Expand Google Cloud section and fill all fields.
    await testId(page, 'config-gcp-section').locator('button').first().click();
    await testId(page, 'config-gcp-auth').selectOption('credentials_json');
    await testId(page, 'config-gcp-project').fill('my-gcp-project');
    await testId(page, 'config-gcp-location').fill('europe-west1');
    await testId(page, 'config-gcp-credentials-json').fill('{"type":"service_account","project_id":"my-gcp-project"}');
    await testId(page, 'config-gcp-impersonate-service-account').fill('etl@my-gcp-project.iam.gserviceaccount.com');
    await testId(page, 'config-gcp-storage-endpoint-url').fill('http://localhost:14443');
    await testId(page, 'config-gcp-bigquery-endpoint-url').fill('http://localhost:19050');
    await testId(page, 'config-gcp-max-bytes-billed').fill('5368709120');

    // Expand Airflow section, fill hidden basic credentials first, then switch to google.
    await testId(page, 'config-airflow-section').locator('button').first().click();
    await testId(page, 'config-airflow-auth').selectOption('basic');
    await testId(page, 'config-airflow-username').fill('airflow_user');
    await testId(page, 'config-airflow-password').fill('airflow_secret');

    await testId(page, 'config-airflow-auth').selectOption('google');
    await expect(testId(page, 'config-airflow-username')).toBeHidden();
    await expect(testId(page, 'config-airflow-password')).toBeHidden();
    await expect(testId(page, 'config-airflow-token')).toBeHidden();
    await expect(testId(page, 'config-mwaa-environment')).toBeHidden();
    await expect(testId(page, 'config-composer-environment')).toBeVisible();

    await testId(page, 'config-airflow-url').fill('https://composer.example.com');
    await testId(page, 'config-composer-environment').fill('projects/my-gcp-project/locations/europe-west1/environments/env1');
    await testId(page, 'config-airflow-api-version').selectOption('v2');

    await testId(page, 'config-modal-save-btn').click();
    await expect(testId(page, 'config-modal')).toBeHidden();

    const row = page.locator('div[data-testid^="config-row-"]').filter({ hasText: cfgName });
    await expect(row).toBeVisible();
    await row.locator('button:has-text("Edit")').click();
    await expect(testId(page, 'config-modal')).toBeVisible();

    await testId(page, 'config-gcp-section').locator('button').first().click();
    await expect(testId(page, 'config-gcp-auth')).toHaveValue('credentials_json');
    await expect(testId(page, 'config-gcp-project')).toHaveValue('my-gcp-project');
    await expect(testId(page, 'config-gcp-location')).toHaveValue('europe-west1');
    await expect(testId(page, 'config-gcp-credentials-json')).toHaveValue('********');
    await expect(testId(page, 'config-gcp-impersonate-service-account')).toHaveValue('etl@my-gcp-project.iam.gserviceaccount.com');
    await expect(testId(page, 'config-gcp-storage-endpoint-url')).toHaveValue('http://localhost:14443');
    await expect(testId(page, 'config-gcp-bigquery-endpoint-url')).toHaveValue('http://localhost:19050');
    await expect(testId(page, 'config-gcp-max-bytes-billed')).toHaveValue('5368709120');

    await testId(page, 'config-airflow-section').locator('button').first().click();
    await expect(testId(page, 'config-airflow-auth')).toHaveValue('google');
    await expect(testId(page, 'config-airflow-url')).toHaveValue('https://composer.example.com');
    await expect(testId(page, 'config-composer-environment')).toHaveValue('projects/my-gcp-project/locations/europe-west1/environments/env1');
    await expect(testId(page, 'config-airflow-api-version')).toHaveValue('v2');

    // Verify hidden fields were still saved.
    await testId(page, 'config-airflow-auth').selectOption('basic');
    await expect(testId(page, 'config-airflow-username')).toHaveValue('airflow_user');
    await expect(testId(page, 'config-airflow-password')).toHaveValue('********');

    await testId(page, 'config-modal-cancel-btn').click();
  });

  test('refuses a byte limit BigQuery cannot use, and drops a hidden impersonation account', async ({ authedPage: page }) => {
    const cfgName = `e2e-cloud-anon-${STAMP}`;
    await openConfigTab(page);
    await testId(page, 'config-new-btn').click();
    await testId(page, 'config-modal-name-input').fill(cfgName);
    await testId(page, 'config-gcp-section').locator('button').first().click();
    await testId(page, 'config-gcp-impersonate-service-account').fill('etl@p.iam.gserviceaccount.com');
    await testId(page, 'config-gcp-auth').selectOption('anonymous');
    await testId(page, 'config-gcp-max-bytes-billed').fill('-5');
    await testId(page, 'config-modal-save-btn').click();
    await expect(page.getByText('must be > 0, got -5').first()).toBeVisible();
    await expect(testId(page, 'config-modal')).toBeVisible();

    await testId(page, 'config-gcp-max-bytes-billed').fill('5');
    await testId(page, 'config-modal-save-btn').click();
    await expect(testId(page, 'config-modal')).toBeHidden();
    const all = (await (await ctx.get('/api/configs')).json()) as Array<{ name: string; config_data: Record<string, unknown> }>;
    const saved = all.find((cfg) => cfg.name === cfgName)!;
    expect(saved.config_data.gcp_max_bytes_billed).toBe(5);
    expect(saved.config_data.gcp_impersonate_service_account).toBe('');
  });

  test('credentials field only shows for a pasted credential', async ({ authedPage: page }) => {
    await openConfigTab(page);
    await testId(page, 'config-new-btn').click();
    await expect(testId(page, 'config-modal')).toBeVisible();

    await testId(page, 'config-gcp-section').locator('button').first().click();
    await expect(testId(page, 'config-gcp-auth')).toHaveValue('adc');
    await expect(testId(page, 'config-gcp-credentials-json')).toBeHidden();

    await testId(page, 'config-gcp-auth').selectOption('anonymous');
    await expect(testId(page, 'config-gcp-credentials-json')).toBeHidden();

    await testId(page, 'config-gcp-auth').selectOption('credentials_json');
    await expect(testId(page, 'config-gcp-credentials-json')).toBeVisible();

    await testId(page, 'config-gcp-auth').selectOption('adc');
    await expect(testId(page, 'config-gcp-credentials-json')).toBeHidden();

    // Verify expanded Google Cloud & Airflow sections have zero WCAG 2.1 AA violations.
    await testId(page, 'config-gcp-auth').selectOption('credentials_json');
    await testId(page, 'config-airflow-section').locator('button').first().click();
    const axe = await new AxeBuilder({ page })
      .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
      .analyze();
    expect(axe.violations).toEqual([]);

    await testId(page, 'config-modal-cancel-btn').click();
  });
});
