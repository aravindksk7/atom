import { test, expect } from './fixtures';
import { authedContext, deleteJob, deleteFileServerByName } from './api-helpers';

const FAKE_SA_JSON = JSON.stringify({
  type: 'service_account',
  project_id: 'proj-e2e',
  private_key_id: 'k1',
  private_key: '-----BEGIN PRIVATE KEY-----\nMIIEvgIBADANBgkqhkiG9w0BAQEFAASCBKgwggSkAgEAAoIBAQCtest\n-----END PRIVATE KEY-----\n',
  client_email: 'sa@proj-e2e.iam.gserviceaccount.com',
  client_id: '12345',
  auth_uri: 'https://accounts.google.com/o/oauth2/auth',
  token_uri: 'https://oauth2.googleapis.com/token',
});

test.describe('64c gcs file server and job editor', () => {
  const createdJobNames: string[] = [];
  const createdFileServerNames: string[] = [];

  test.afterEach(async ({ adminToken }) => {
    if (createdJobNames.length === 0 && createdFileServerNames.length === 0) return;
    const ctx = await authedContext(adminToken);
    try {
      while (createdJobNames.length) await deleteJob(ctx, createdJobNames.pop()!);
      while (createdFileServerNames.length) await deleteFileServerByName(ctx, createdFileServerNames.pop()!);
    } finally {
      await ctx.dispose();
    }
  });

  async function openAddGcsModal(page: import('@playwright/test').Page, name: string) {
    await page.goto('/');
    await page.locator('[data-testid="nav-tab-file-servers"]').click();
    await page.locator('[data-testid="file-server-add-btn"]').click();
    await page.locator('[data-testid="file-server-name-input"]').fill(name);
    await page.locator('[data-testid="file-server-kind-select"]').selectOption('gcs');
  }

  test('GCS gcp_json profile: saved, project shown, credential masked on edit, test message shown', async ({ authedPage }) => {
    const name = `e2e-gcs-json-${Date.now()}`;
    createdFileServerNames.push(name);

    await openAddGcsModal(authedPage, name);
    await expect(authedPage.locator('[data-testid="file-server-gcs-auth-select"]')).toHaveValue('gcp_adc');
    await authedPage.locator('[data-testid="file-server-gcs-auth-select"]').selectOption('gcp_json');
    await authedPage.locator('[data-testid="file-server-gcs-project-input"]').fill('proj-e2e');
    await authedPage.locator('[data-testid="file-server-gcs-credentials-input"]').fill(FAKE_SA_JSON);
    await authedPage.locator('[data-testid="file-server-save-btn"]').click();

    const row = authedPage.locator('[data-testid^="file-server-"]', { hasText: name });
    await expect(row).toBeVisible();
    await expect(row).toContainText('proj-e2e');

    await authedPage.route('**/api/file-servers/*/test', (route) =>
      route.fulfill({
        json: {
          status: 'ok',
          presented_fingerprint: null,
          pinned_fingerprint: null,
          message: 'Signed in. This account cannot list buckets, which is normal for object-only access.',
        },
      }),
    );
    await row.getByRole('button', { name: 'Test Connection' }).click();
    await expect(row).toContainText('Signed in. This account cannot list buckets, which is normal for object-only access.');

    await row.getByRole('button', { name: 'Edit' }).click();
    await expect(authedPage.locator('[data-testid="file-server-gcs-credentials-input"]')).toHaveValue('********');
    await authedPage.locator('[data-testid="file-server-save-btn"]').click();
    await expect(authedPage.locator('[data-testid="file-server-save-btn"]')).toBeHidden();
  });

  test('switching kind away from GCS drops the Google sign-in method', async ({ authedPage }) => {
    const name = `e2e-gcs-switch-${Date.now()}`;
    createdFileServerNames.push(name);
    await openAddGcsModal(authedPage, name);
    await authedPage.locator('[data-testid="file-server-kind-select"]').selectOption('s3');
    const [request] = await Promise.all([
      authedPage.waitForRequest((r) => r.method() === 'POST' && r.url().endsWith('/api/file-servers')),
      authedPage.locator('[data-testid="file-server-save-btn"]').click(),
    ]);
    expect(request.postDataJSON()).toMatchObject({ kind: 's3', auth_method: 'password' });
  });

  test('an account to impersonate is not saved once sign-in is off', async ({ authedPage }) => {
    const name = `e2e-gcs-anon-${Date.now()}`;
    createdFileServerNames.push(name);
    await openAddGcsModal(authedPage, name);
    await authedPage.locator('[data-testid="file-server-gcs-impersonate-input"]').fill('sa@p.iam.gserviceaccount.com');
    await authedPage.locator('[data-testid="file-server-gcs-auth-select"]').selectOption('anonymous');
    await expect(authedPage.locator('[data-testid="file-server-gcs-impersonate-input"]')).toBeHidden();
    const [request] = await Promise.all([
      authedPage.waitForRequest((r) => r.method() === 'POST' && r.url().endsWith('/api/file-servers')),
      authedPage.locator('[data-testid="file-server-save-btn"]').click(),
    ]);
    expect(request.postDataJSON()).toMatchObject({ auth_method: 'anonymous', gcp_impersonate_service_account: '' });
  });

  test('cloud jobs open in the job editor with their parameters and save changes', async ({ authedPage, adminToken }) => {
    const stamp = Date.now();
    const cases = [
      { job_type: 'gcs_row_count', params: { config_id: 1, bucket: 'b', key: 'k.csv', fmt: 'csv', min_rows: 2 } },
      { job_type: 'bigquery_query', params: { config_id: 1, query: 'SELECT 1 AS n', max_rows: 100 } },
      { job_type: 's3_partition_check', params: { config_id: 1, bucket: 'b', prefix: 'p/' } },
      { job_type: 'airflow_dag_run', params: { config_id: 1, dag_id: 'd', conf: {} } },
    ];
    const ctx = await authedContext(adminToken);
    try {
      for (const c of cases) {
        const name = `e2e-edit-${c.job_type}-${stamp}`;
        createdJobNames.push(name);
        const made = await ctx.post('/api/jobs', { data: { name, job_type: c.job_type, params: c.params, key_columns: [] } });
        expect(made.ok()).toBeTruthy();
      }
      await authedPage.goto('/');
      await authedPage.locator('[data-testid="nav-tab-jobs"]').click();
      const params = authedPage.locator('[data-testid="job-modal-cloud-params-input"]');
      for (const c of cases) {
        const name = `e2e-edit-${c.job_type}-${stamp}`;
        await authedPage.locator(`[data-testid="job-row-${name}-edit-btn"]`).click();
        await expect(authedPage.locator('[data-testid="job-modal-type-select"]')).toHaveValue(c.job_type);
        await authedPage.locator('[data-testid="job-modal-tab-settings"]').click();
        expect(JSON.parse(await params.inputValue())).toEqual(c.params);

        // Invalid JSON is refused and the dialog stays open.
        await params.fill('{');
        await authedPage.locator('[data-testid="job-modal-save-btn"]').click();
        await expect(authedPage.getByText('Parameters must be a valid JSON object').first()).toBeVisible();

        const changed = { ...c.params, config_id: 2 };
        await params.fill(JSON.stringify(changed));
        await authedPage.locator('[data-testid="job-modal-save-btn"]').click();
        await expect(authedPage.locator('[data-testid="job-modal"]')).toBeHidden();
        const all = (await (await ctx.get('/api/jobs')).json()) as Array<{ name: string; job_type: string; params: unknown }>;
        const saved = all.find((j) => j.name === name)!;
        expect(saved.job_type).toBe(c.job_type);
        expect(saved.params).toEqual(changed);
      }
    } finally {
      await ctx.dispose();
    }
  });

  test('GCS anonymous profile without endpoint_url is rejected and stays unsaved', async ({ authedPage }) => {
    const name = `e2e-gcs-bad-${Date.now()}`;

    await openAddGcsModal(authedPage, name);
    await authedPage.locator('[data-testid="file-server-gcs-auth-select"]').selectOption('anonymous');
    await authedPage.locator('[data-testid="file-server-save-btn"]').click();

    await expect(authedPage.getByText('endpoint_url', { exact: false }).first()).toBeVisible();
    await expect(authedPage.locator('[data-testid="file-server-save-btn"]')).toBeVisible();
  });

  test('location pickers filter GCS profiles via fileServersForKind and round-trip file_transfer', async ({ authedPage, adminToken }) => {
    const stamp = Date.now();
    const jobName = `e2e-file-transfer-gcs-${stamp}`;
    createdJobNames.push(jobName);
    const gcsProfile = `e2e-gcs-prof-${stamp}`;
    const sftpProfile = `e2e-gcs-other-sftp-${stamp}`;
    const s3Profile = `e2e-gcs-other-s3-${stamp}`;
    createdFileServerNames.push(gcsProfile, sftpProfile, s3Profile);

    const ctx = await authedContext(adminToken);
    try {
      const r1 = await ctx.post('/api/file-servers', {
        data: {
          name: gcsProfile,
          kind: 'gcs',
          auth_method: 'anonymous',
          gcp_project: 'atom-test',
          endpoint_url: 'http://127.0.0.1:14443',
        },
      });
      expect(r1.status()).toBe(201);
      await ctx.post('/api/file-servers', { data: { name: sftpProfile, kind: 'sftp', host: 'h', username: 'u', password: 'x' } });
      await ctx.post('/api/file-servers', { data: { name: s3Profile, kind: 's3' } });
    } finally {
      await ctx.dispose();
    }

    await authedPage.goto('/');
    await authedPage.locator('[data-testid="nav-tab-jobs"]').click();
    await authedPage.locator('[data-testid="job-new-btn"]').click();
    await authedPage.locator('[data-testid="job-modal-name-input"]').fill(jobName);

    // Check multi_file source & target GCS filtering
    await authedPage.locator('[data-testid="job-modal-type-select"]').selectOption('reconciliation');
    await authedPage.locator('[data-testid="job-modal-source-mode-select"]').selectOption('multi_file');
    await authedPage.locator('[data-testid="job-modal-tab-settings"]').click();
    await authedPage.locator('[data-testid="job-modal-mf-source-kind-select"]').selectOption('gcs');
    const mfSrcCreds = authedPage.locator('[data-testid="job-modal-mf-source-credentials-ref-select"]');
    await expect(mfSrcCreds.locator('option', { hasText: gcsProfile })).toHaveCount(1);
    await expect(mfSrcCreds.locator('option', { hasText: sftpProfile })).toHaveCount(0);
    await expect(mfSrcCreds.locator('option', { hasText: s3Profile })).toHaveCount(0);

    await authedPage.locator('[data-testid="job-modal-mf-target-kind-select"]').selectOption('gcs');
    const mfDstCreds = authedPage.locator('[data-testid="job-modal-mf-target-credentials-ref-select"]');
    await expect(mfDstCreds.locator('option', { hasText: gcsProfile })).toHaveCount(1);
    await expect(mfDstCreds.locator('option', { hasText: sftpProfile })).toHaveCount(0);

    // Check file_watcher GCS filtering
    await authedPage.locator('[data-testid="job-modal-tab-basic"]').click();
    await authedPage.locator('[data-testid="job-modal-type-select"]').selectOption('file_watcher');
    await authedPage.locator('[data-testid="job-modal-tab-settings"]').click();
    await authedPage.locator('[data-testid="job-modal-fw-location-kind-select"]').selectOption('gcs');
    const fwCreds = authedPage.locator('[data-testid="job-modal-fw-credentials-ref-select"]');
    await expect(fwCreds.locator('option', { hasText: gcsProfile })).toHaveCount(1);
    await expect(fwCreds.locator('option', { hasText: sftpProfile })).toHaveCount(0);

    // Check file_transfer source & dest GCS filtering and round-trip save
    await authedPage.locator('[data-testid="job-modal-tab-basic"]').click();
    await authedPage.locator('[data-testid="job-modal-type-select"]').selectOption('file_transfer');
    await authedPage.locator('[data-testid="job-modal-tab-settings"]').click();
    await authedPage.locator('[data-testid="job-modal-ft-source-kind-select"]').selectOption('gcs');
    const ftSrcCreds = authedPage.locator('[data-testid="job-modal-ft-source-credentials-ref-select"]');
    await expect(ftSrcCreds.locator('option', { hasText: gcsProfile })).toHaveCount(1);
    await expect(ftSrcCreds.locator('option', { hasText: sftpProfile })).toHaveCount(0);

    await authedPage.locator('[data-testid="job-modal-ft-dest-kind-select"]').selectOption('gcs');
    const ftDstCreds = authedPage.locator('[data-testid="job-modal-ft-dest-credentials-ref-select"]');
    await expect(ftDstCreds.locator('option', { hasText: gcsProfile })).toHaveCount(1);
    await expect(ftDstCreds.locator('option', { hasText: sftpProfile })).toHaveCount(0);

    await authedPage.locator('[data-testid="job-modal-ft-source-root-input"]').fill('gs://src-bkt/in');
    await authedPage.locator('[data-testid="job-modal-ft-source-pattern-input"]').fill('SALES_*.csv');
    await ftSrcCreds.selectOption(gcsProfile);
    await authedPage.locator('[data-testid="job-modal-ft-dest-root-input"]').fill('gs://dst-bkt/out');
    await ftDstCreds.selectOption(gcsProfile);

    await expect(authedPage.locator('[data-testid="job-modal-save-btn"]')).toBeEnabled();
    await authedPage.locator('[data-testid="job-modal-save-btn"]').click();
    await expect(authedPage.locator('[data-testid="job-modal"]')).toBeHidden();

    await authedPage.locator(`[data-testid="job-row-${jobName}-edit-btn"]`).click();
    await authedPage.locator('[data-testid="job-modal-tab-settings"]').click();
    await expect(authedPage.locator('[data-testid="job-modal-ft-source-kind-select"]')).toHaveValue('gcs');
    await expect(authedPage.locator('[data-testid="job-modal-ft-source-root-input"]')).toHaveValue('gs://src-bkt/in');
    await expect(ftSrcCreds).toHaveValue(gcsProfile);
    await expect(authedPage.locator('[data-testid="job-modal-ft-dest-kind-select"]')).toHaveValue('gcs');
    await expect(ftDstCreds).toHaveValue(gcsProfile);
    await authedPage.locator('[data-testid="job-modal-cancel-btn"]').click();
  });
});
