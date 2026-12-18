import { spawnSync } from 'node:child_process';
import type { Page } from '@playwright/test';
import { test, expect } from './fixtures';
import {
  authedContext,
  deleteConfig,
  deleteFileServerByName,
  deleteJob,
  waitForTerminal,
} from './api-helpers';

const liveBackends = process.env.E2E_LIVE_BACKENDS === '1';

const FLOCI_ENDPOINT = 'http://127.0.0.1:4566';
const FAKE_GCS_ENDPOINT = 'http://127.0.0.1:14443';
const BIGQUERY_ENDPOINT = 'http://127.0.0.1:19050';
const AIRFLOW3_URL = 'http://127.0.0.1:18086';

const S3_BUCKET = 'atom-e2e';
const GCS_BUCKET = 'atom-e2e-gcs';
const ATHENA_OUTPUT = 's3://atom-e2e-glue/athena-output/';

function runGcsPython(script: string) {
  const result = spawnSync('python', ['-c', script], { encoding: 'utf-8' });
  if (result.status !== 0) {
    throw new Error(`GCS helper failed:\n${result.stdout}\n${result.stderr}`);
  }
  return result.stdout.trim();
}

function readGcsObject(bucket: string, key: string): string {
  return runGcsPython(`
from google.auth.credentials import AnonymousCredentials
from google.cloud import storage

client = storage.Client(
    project="atom-test",
    credentials=AnonymousCredentials(),
    client_options={"api_endpoint": ${JSON.stringify(FAKE_GCS_ENDPOINT)}},
)
print(client.bucket(${JSON.stringify(bucket)}).blob(${JSON.stringify(key)}).download_as_text(), end="")
`);
}

function writeGcsObject(bucket: string, key: string, content: string) {
  runGcsPython(`
from google.auth.credentials import AnonymousCredentials
from google.cloud import storage

client = storage.Client(
    project="atom-test",
    credentials=AnonymousCredentials(),
    client_options={"api_endpoint": ${JSON.stringify(FAKE_GCS_ENDPOINT)}},
)
client.bucket(${JSON.stringify(bucket)}).blob(${JSON.stringify(key)}).upload_from_string(
    ${JSON.stringify(content)},
    content_type="text/csv",
)
print("ok")
`);
}

function deleteGcsPrefix(bucket: string, prefix: string) {
  runGcsPython(`
from google.auth.credentials import AnonymousCredentials
from google.cloud import storage

client = storage.Client(
    project="atom-test",
    credentials=AnonymousCredentials(),
    client_options={"api_endpoint": ${JSON.stringify(FAKE_GCS_ENDPOINT)}},
)
bkt = client.bucket(${JSON.stringify(bucket)})
for blob in list(bkt.list_blobs(prefix=${JSON.stringify(prefix)})):
    blob.delete()
print("deleted")
`);
}

test.describe('66 cross-cloud acceptance - live AWS + GCP + Airflow 3', () => {
  test.skip(
    !liveBackends,
    'requires E2E_LIVE_BACKENDS=1 (docker-compose.integration.yml floci, fake-gcs, bigquery, airflow3 services)',
  );
  test.describe.configure({ mode: 'serial' });

  const stamp = Date.now();
  const gcpConfigName = `e2e_xcloud_gcp_${stamp}`;
  const awsConfigName = `e2e_xcloud_aws_${stamp}`;
  const s3ProfileName = `e2e-xcloud-s3-${stamp}`;
  const gcsProfileName = `e2e-xcloud-gcs-${stamp}`;

  const airflowJobName = `e2e_xcloud_airflow3_${stamp}`;
  const transferJobName = `e2e_xcloud_s3_to_gcs_${stamp}`;
  const gcsCountJobName = `e2e_xcloud_gcs_count_${stamp}`;
  const multiFileJobName = `e2e_xcloud_s3_vs_gcs_${stamp}`;
  const bqJobName = `e2e_xcloud_bq_orders_${stamp}`;
  const sequenceName = `e2e-xcloud-seq-${stamp}`;
  const transferredPrefix = `transferred_${stamp}`;

  let gcpConfigId: number | undefined;
  let awsConfigId: number | undefined;
  let sequenceId: number | undefined;

  async function lookupConfigId(adminToken: string, name: string): Promise<number> {
    const ctx = await authedContext(adminToken);
    try {
      const resp = await ctx.get('/api/configs');
      if (!resp.ok()) throw new Error(`GET /api/configs failed: ${resp.status()}`);
      const list = (await resp.json()) as Array<{ id: number; name: string }>;
      const match = list.find((c) => c.name === name);
      if (!match) throw new Error(`Config ${name} not found after UI creation`);
      return match.id;
    } finally {
      await ctx.dispose();
    }
  }

  async function createConfigsAndFileServersInUi(page: Page, adminToken: string) {
    // 1. GCP + Airflow 3 config via Config modal
    await page.goto('/');
    await page.locator('[data-testid="nav-tab-config"]').click();
    await page.locator('[data-testid="config-new-btn"]').click();
    await expect(page.locator('[data-testid="config-modal"]')).toBeVisible();

    await page.locator('[data-testid="config-modal-name-input"]').fill(gcpConfigName);
    await page.locator('[data-testid="config-gcp-toggle"]').click();
    await page.locator('[data-testid="config-gcp-auth"]').selectOption('anonymous');
    await page.locator('[data-testid="config-gcp-project"]').fill('atom-test');
    await page.locator('[data-testid="config-gcp-storage-endpoint-url"]').fill(FAKE_GCS_ENDPOINT);
    await page.locator('[data-testid="config-gcp-bigquery-endpoint-url"]').fill(BIGQUERY_ENDPOINT);

    await page.locator('[data-testid="config-airflow-toggle"]').click();
    await page.locator('[data-testid="config-airflow-auth"]').selectOption('jwt');
    await page.locator('[data-testid="config-airflow-api-version"]').selectOption('v2');
    await page.locator('[data-testid="config-airflow-url"]').fill(AIRFLOW3_URL);
    await page.locator('[data-testid="config-airflow-username"]').fill('admin');
    await page.locator('[data-testid="config-airflow-password"]').fill('admin');

    await page.locator('[data-testid="config-modal-save-btn"]').click();
    await expect(page.locator('[data-testid="config-modal"]')).toBeHidden();
    await expect(page.locator('[data-testid^="config-row-"]', { hasText: gcpConfigName })).toBeVisible();
    gcpConfigId = await lookupConfigId(adminToken, gcpConfigName);

    // 2. AWS config via Import YAML card in Config UI
    await page.getByRole('button', { name: /Import YAML/i }).click();
    await page.locator('[data-testid="config-yaml-textarea"]').fill([
      'environments:',
      `  ${awsConfigName}:`,
      '    db_host: localhost',
      '    db_password: unused',
      '    aws_region: us-east-1',
      '    aws_access_key_id: test',
      '    aws_secret_access_key: test',
      `    aws_endpoint_url: ${FLOCI_ENDPOINT}`,
      '    aws_verify_ssl: false',
    ].join('\n'));
    await page.locator('[data-testid="config-yaml-import-btn"]').click();
    await expect(page.locator('[data-testid^="config-row-"]', { hasText: awsConfigName })).toBeVisible();
    awsConfigId = await lookupConfigId(adminToken, awsConfigName);

    // 3. S3 and Cloud Storage file server profiles in File Servers UI
    await page.locator('[data-testid="nav-tab-file-servers"]').click();

    await page.locator('[data-testid="file-server-add-btn"]').click();
    await page.locator('[data-testid="file-server-name-input"]').fill(s3ProfileName);
    await page.locator('[data-testid="file-server-kind-select"]').selectOption('s3');
    await page.locator('input[x-model="fileServerModal.data.aws_access_key_id"]').fill('test');
    await page.locator('input[x-model="fileServerModal.data.aws_secret_access_key"]').fill('test');
    await page.locator('input[x-model="fileServerModal.data.region_name"]').fill('us-east-1');
    await page.locator('input[x-model="fileServerModal.data.endpoint_url"]').fill(FLOCI_ENDPOINT);
    await page.locator('[data-testid="file-server-save-btn"]').click();
    await expect(page.locator('[data-testid="file-server-save-btn"]')).toBeHidden();
    await expect(page.locator('[data-testid^="file-server-"]', { hasText: s3ProfileName })).toBeVisible();

    await page.locator('[data-testid="file-server-add-btn"]').click();
    await page.locator('[data-testid="file-server-name-input"]').fill(gcsProfileName);
    await page.locator('[data-testid="file-server-kind-select"]').selectOption('gcs');
    await page.locator('[data-testid="file-server-gcs-auth-select"]').selectOption('anonymous');
    await page.locator('[data-testid="file-server-gcs-project-input"]').fill('atom-test');
    await page.locator('[data-testid="file-server-gcs-endpoint-input"]').fill(FAKE_GCS_ENDPOINT);
    await page.locator('[data-testid="file-server-save-btn"]').click();
    await expect(page.locator('[data-testid="file-server-save-btn"]')).toBeHidden();
    await expect(page.locator('[data-testid^="file-server-"]', { hasText: gcsProfileName })).toBeVisible();
  }

  test.afterAll(async ({ adminToken }) => {
    deleteGcsPrefix(GCS_BUCKET, `${transferredPrefix}/`);
    const ctx = await authedContext(adminToken);
    try {
      if (sequenceId !== undefined) {
        await ctx.delete(`/api/sequences/${sequenceId}`).catch(() => {});
      }
      for (const jobName of [
        bqJobName,
        multiFileJobName,
        gcsCountJobName,
        transferJobName,
        airflowJobName,
      ]) {
        await deleteJob(ctx, jobName);
      }
      if (gcpConfigId !== undefined) await deleteConfig(ctx, gcpConfigId);
      if (awsConfigId !== undefined) await deleteConfig(ctx, awsConfigId);
      await deleteFileServerByName(ctx, s3ProfileName);
      await deleteFileServerByName(ctx, gcsProfileName);
    } finally {
      await ctx.dispose();
    }
  });

  test('runs 5-step cross-cloud sequence via UI and detects single Cloud Storage mutation on re-run', async ({ authedPage: page, adminToken }) => {
    test.setTimeout(180_000);
    await createConfigsAndFileServersInUi(page, adminToken);

    // Step 1 job: airflow_dag_run on Airflow 3 (JWT)
    await page.locator('[data-testid="nav-tab-aws"]').click();
    await page.locator('[data-testid="aws-service-airflow"]').click();
    await page.locator('[data-testid="aws-config-select"]').selectOption(String(gcpConfigId));
    await page.locator('[data-testid="aws-airflow-load-dags-btn"]').click();
    await page.locator('[data-testid="aws-airflow-dag-select"]').selectOption('etl_orders_daily');
    await page.locator('[data-testid="aws-airflow-expected-status-select"]').selectOption('success');
    await page.locator('[data-testid="aws-airflow-job-name-input"]').fill(airflowJobName);
    await page.locator('[data-testid="aws-airflow-create-job-btn"]').click();
    await expect(page.getByText('Airflow job created').last()).toBeVisible({ timeout: 20_000 });

    // Step 2 job: file_transfer from S3 to Cloud Storage (overwrite on re-run)
    await page.locator('[data-testid="nav-tab-jobs"]').click();
    await page.locator('[data-testid="job-new-btn"]').click();
    await expect(page.locator('[data-testid="job-modal"]')).toBeVisible();
    await page.locator('[data-testid="job-modal-name-input"]').fill(transferJobName);
    await page.locator('[data-testid="job-modal-type-select"]').selectOption('file_transfer');
    await page.locator('[data-testid="job-modal-tab-settings"]').click();
    await page.locator('[data-testid="job-modal-ft-source-kind-select"]').selectOption('s3');
    await page.locator('[data-testid="job-modal-ft-source-root-input"]').fill(`s3://${S3_BUCKET}/source`);
    await page.locator('[data-testid="job-modal-ft-source-pattern-input"]').fill('sales_{region}.csv');
    await page.locator('[data-testid="job-modal-ft-source-credentials-ref-select"]').selectOption(s3ProfileName);
    await page.locator('[data-testid="job-modal-ft-dest-kind-select"]').selectOption('gcs');
    await page.locator('[data-testid="job-modal-ft-dest-root-input"]').fill(`gs://${GCS_BUCKET}/${transferredPrefix}`);
    await page.locator('[data-testid="job-modal-ft-dest-credentials-ref-select"]').selectOption(gcsProfileName);
    await page.locator('[data-testid="job-modal-ft-on-exists-select"]').selectOption('overwrite');
    await page.locator('[data-testid="job-modal-save-btn"]').click();
    await expect(page.locator('[data-testid="job-modal"]')).toBeHidden();

    // Step 3 job: gcs_row_count on transferred file in Cloud Storage
    await page.locator('[data-testid="nav-tab-gcp"]').click();
    await page.locator('[data-testid="gcp-service-storage"]').click();
    await page.locator('[data-testid="gcp-config-select"]').selectOption(String(gcpConfigId));
    await page.locator('[data-testid="gcp-fmt-select"]').selectOption('csv');
    await page.locator('[data-testid="gcp-bucket-input"]').fill(GCS_BUCKET);
    await page.locator('[data-testid="gcp-key-input"]').fill(`${transferredPrefix}/sales_east.csv`);
    await page.locator('[data-testid="gcp-min-rows-input"]').fill('1');
    await page.locator('[data-testid="gcp-max-rows-input"]').fill('1');
    await page.locator('[data-testid="gcp-job-name-input"]').fill(gcsCountJobName);
    await page.locator('[data-testid="gcp-create-row-count-job-btn"]').click();
    await expect(page.getByText('GCS job created').last()).toBeVisible({ timeout: 20_000 });

    // Step 4 job: multi_file reconciliation of S3 against Cloud Storage
    await page.locator('[data-testid="nav-tab-jobs"]').click();
    await page.locator('[data-testid="job-new-btn"]').click();
    await expect(page.locator('[data-testid="job-modal"]')).toBeVisible();
    await page.locator('[data-testid="job-modal-name-input"]').fill(multiFileJobName);
    await page.locator('[data-testid="job-modal-type-select"]').selectOption('reconciliation');
    await page.locator('[data-testid="job-modal-source-mode-select"]').selectOption('multi_file');
    await page.locator('[data-testid="job-modal-tab-settings"]').click();
    await page.locator('[data-testid="job-modal-key-columns-input"]').fill('id');
    await page.locator('[data-testid="job-modal-mf-match-on-input"]').fill('region');
    await page.locator('[data-testid="job-modal-mf-source-kind-select"]').selectOption('s3');
    await page.locator('[data-testid="job-modal-mf-source-root-input"]').fill(`s3://${S3_BUCKET}/source`);
    await page.locator('[data-testid="job-modal-mf-source-pattern-input"]').fill('sales_{region}.csv');
    await page.locator('[data-testid="job-modal-mf-source-credentials-ref-select"]').selectOption(s3ProfileName);
    await page.locator('[data-testid="job-modal-mf-target-kind-select"]').selectOption('gcs');
    await page.locator('[data-testid="job-modal-mf-target-root-input"]').fill(`gs://${GCS_BUCKET}/source`);
    await page.locator('[data-testid="job-modal-mf-target-pattern-input"]').fill('sales_{region}.csv');
    await page.locator('[data-testid="job-modal-mf-target-credentials-ref-select"]').selectOption(gcsProfileName);
    await page.locator('[data-testid="job-modal-save-btn"]').click();
    await expect(page.locator('[data-testid="job-modal"]')).toBeHidden();

    // Step 5 job: bigquery_query with row assertion
    await page.locator('[data-testid="nav-tab-gcp"]').click();
    await page.locator('[data-testid="gcp-service-bigquery"]').click();
    await page.locator('[data-testid="gcp-config-select"]').selectOption(String(gcpConfigId));
    await page.locator('[data-testid="gcp-bigquery-query-input"]').fill('SELECT id, sku, amount, order_date FROM e2e_raw.orders');
    await page.locator('[data-testid="gcp-bigquery-min-rows-input"]').fill('3');
    await page.locator('[data-testid="gcp-bigquery-max-rows-assert-input"]').fill('3');
    await page.locator('[data-testid="gcp-bigquery-job-name-input"]').fill(bqJobName);
    await page.locator('[data-testid="gcp-bigquery-create-job-btn"]').click();
    await expect(page.getByText('BigQuery job created').last()).toBeVisible({ timeout: 20_000 });

    // Create 5-step saved sequence in the Sequences UI
    await page.getByRole('button', { name: 'Sequences' }).click();
    await expect(page.getByTestId('sequences-panel')).toBeVisible();
    await page.getByTestId('sequence-new-btn').click();
    await page.getByTestId('sequence-name-input').fill(sequenceName);
    await page.getByTestId('sequence-advanced-graph').check();

    const orderedJobs = [
      airflowJobName,
      transferJobName,
      gcsCountJobName,
      multiFileJobName,
      bqJobName,
    ];
    for (let i = 0; i < orderedJobs.length; i += 1) {
      if (i > 0) await page.getByTestId('sequence-add-step').click();
      await page.getByTestId(`sequence-step-job-${i}`).selectOption(orderedJobs[i]);
      await expect(page.getByTestId(`sequence-step-id-${i}`)).not.toHaveValue('');
      if (i > 0) {
        const prevStepId = await page.getByTestId(`sequence-step-id-${i - 1}`).inputValue();
        await page.getByTestId(`sequence-step-deps-${i}`).getByLabel(`depends on ${prevStepId}`).check();
      }
    }
    // Step 5 (bigquery_query) still runs even when Step 4 (multi_file) fails on the mutated re-run.
    await page.getByTestId('sequence-step-trigger-4').selectOption('all_done');

    const createSeqRespPromise = page.waitForResponse(
      (r) => /\/api\/sequences$/.test(r.url()) && r.request().method() === 'POST',
    );
    await page.getByTestId('sequence-save-btn').click();
    const createSeqResp = await createSeqRespPromise;
    expect(createSeqResp.ok()).toBeTruthy();
    sequenceId = (await createSeqResp.json()).id;
    await expect(page.getByTestId(`sequence-row-${sequenceName}`)).toBeVisible();

    async function launchSequenceAndFetchRun() {
      await page.getByTestId('sequence-launch-btn').click();
      await page.getByTestId('launch-sequence-target-env').selectOption('dev');
      const launchPromise = page.waitForResponse(
        (r) => /\/api\/sequences\/\d+\/launch$/.test(r.url()) && r.request().method() === 'POST',
      );
      await page.getByTestId('launch-sequence-submit-btn').click();
      const launchResp = await launchPromise;
      expect(launchResp.ok()).toBeTruthy();
      const { run_id } = (await launchResp.json()) as { run_id: string };

      const ctx = await authedContext(adminToken);
      try {
        await waitForTerminal(ctx, run_id, 120_000);
        const runResp = await ctx.get(`/api/runs/${run_id}`);
        expect(runResp.ok()).toBeTruthy();
        return (await runResp.json()) as {
          status: string;
          results: Array<{ query_name: string; status: string; value_mismatch_count: number }>;
        };
      } finally {
        await ctx.dispose();
      }
    }

    // Run 1: every step passes
    const run1 = await launchSequenceAndFetchRun();
    expect(run1.status).toBe('PASSED');
    const byJob1 = Object.fromEntries(run1.results.map((r) => [r.query_name, r]));
    for (const name of orderedJobs) {
      expect(byJob1[name]?.status, `Run 1 step ${name}`).toBe('PASSED');
    }

    // Mutate one value in Cloud Storage atom-e2e-gcs/source/sales_east.csv, then restore in finally.
    const originalCsv = readGcsObject(GCS_BUCKET, 'source/sales_east.csv');
    try {
      const mutatedCsv = originalCsv.replace('25.50', '99.99');
      expect(mutatedCsv).not.toBe(originalCsv);
      writeGcsObject(GCS_BUCKET, 'source/sales_east.csv', mutatedCsv);

      // Run 2: same saved sequence -> only step 4 (multi_file) fails with 1 mismatch; all other 4 pass
      const run2 = await launchSequenceAndFetchRun();
      expect(run2.status).toBe('FAILED');
      const byJob2 = Object.fromEntries(run2.results.map((r) => [r.query_name, r]));
      expect(byJob2[airflowJobName]?.status).toBe('PASSED');
      expect(byJob2[transferJobName]?.status).toBe('PASSED');
      expect(byJob2[gcsCountJobName]?.status).toBe('PASSED');
      expect(byJob2[multiFileJobName]?.status).toBe('FAILED');
      expect(byJob2[multiFileJobName]?.value_mismatch_count).toBe(1);
      expect(byJob2[bqJobName]?.status).toBe('PASSED');
    } finally {
      writeGcsObject(GCS_BUCKET, 'source/sales_east.csv', originalCsv);
    }
  });

  test('runs Matrix BigQuery against Athena compare from the UI and expects PASSED', async ({ authedPage: page }) => {
    test.setTimeout(90_000);
    expect(gcpConfigId).toBeTruthy();
    expect(awsConfigId).toBeTruthy();

    await page.goto('/#compare');
    await page.locator('[data-testid="compare-subtab-matrix"]').click();

    await page.locator('[data-testid="compare-matrix-source-a-mode-bigquery"]').click();
    await page.locator('[data-testid="compare-matrix-source-a-bigquery-config"]').selectOption(String(gcpConfigId));
    await page
      .locator('[data-testid="compare-matrix-source-a-bigquery-query-textarea"]')
      .fill('SELECT id, sku, amount FROM `atom-test.e2e_raw.orders`');

    await page.locator('[data-testid="compare-matrix-source-b-mode-athena"]').click();
    await page.locator('[data-testid="compare-matrix-source-b-athena-config"]').selectOption(String(awsConfigId));
    await page.locator('[data-testid="compare-matrix-source-b-athena-database-input"]').fill('e2e_raw');
    await page
      .locator('[data-testid="compare-matrix-source-b-athena-query-textarea"]')
      .fill('SELECT id, sku, amount FROM e2e_raw.orders');
    await page
      .locator('[data-testid="compare-matrix-source-b-athena-output-location-input"]')
      .fill(ATHENA_OUTPUT);

    await page.locator('[data-testid="matrix-key-columns-input"]').fill('id');
    await page.locator('[data-testid="btn-run-matrix-compare"]').click();

    await expect(page.locator('[data-testid="matrix-compare-status-badge"]')).toHaveText('PASSED', { timeout: 45_000 });
    await expect(page.locator('[data-testid="matrix-missing-rows-count"]')).toHaveText('0');
    await expect(page.locator('[data-testid="matrix-mismatched-count"]')).toHaveText('0');
  });
});
