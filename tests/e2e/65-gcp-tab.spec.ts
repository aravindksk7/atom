import AxeBuilder from '@axe-core/playwright';
import { test, expect } from './fixtures';

const wcag21Tags = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'];

test.describe('65 Google Cloud tab', () => {
  test('Cloud Storage: runs metadata, row count, partitions, format validation, error display, and creates GCS jobs', async ({ authedPage }) => {
    await authedPage.route('**/api/configs', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([{ id: 12, name: 'gcp-prod', env_name: 'prod' }]),
      });
    });

    await authedPage.route('**/api/gcp/storage/metadata', async (route) => {
      expect(route.request().method()).toBe('POST');
      expect(route.request().postDataJSON()).toEqual({
        config_id: 12,
        bucket: 'analytics-lake',
        key: 'orders/dt=2026-12-18/part-0.parquet',
      });
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          bucket: 'analytics-lake',
          key: 'orders/dt=2026-12-18/part-0.parquet',
          size_bytes: 4096,
          last_modified: '2026-12-18T10:00:00Z',
          etag: 'etag-gcs-1',
          storage_class: 'STANDARD',
          content_type: 'application/octet-stream',
        }),
      });
    });

    await authedPage.route('**/api/gcp/storage/row-count', async (route) => {
      expect(route.request().method()).toBe('POST');
      expect(route.request().postDataJSON()).toEqual({
        config_id: 12,
        bucket: 'analytics-lake',
        key: 'orders/dt=2026-12-18/part-0.parquet',
        fmt: 'parquet',
      });
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          bucket: 'analytics-lake',
          key: 'orders/dt=2026-12-18/part-0.parquet',
          fmt: 'parquet',
          row_count: 250,
          engine: 'pyarrow_footer',
        }),
      });
    });

    await authedPage.route('**/api/gcp/storage/partitions', async (route) => {
      expect(route.request().method()).toBe('POST');
      expect(route.request().postDataJSON()).toEqual({
        config_id: 12,
        bucket: 'analytics-lake',
        prefix: 'orders/',
      });
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          columns: ['dt'],
          entries: [{ values: { dt: '2026-12-18' }, object_count: 3, row_count: null }],
        }),
      });
    });

    let validateAttempt = 0;
    await authedPage.route('**/api/gcp/storage/validate-format', async (route) => {
      validateAttempt += 1;
      expect(route.request().method()).toBe('POST');
      if (validateAttempt === 1) {
        expect(route.request().postDataJSON()).toEqual({
          config_id: 12,
          bucket: 'analytics-lake',
          key: 'orders/dt=2026-12-18/part-0.parquet',
          fmt: 'parquet',
          expected_schema: { id: 'int64' },
        });
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            bucket: 'analytics-lake',
            key: 'orders/dt=2026-12-18/part-0.parquet',
            fmt: 'parquet',
            parsed: true,
            schema_ok: true,
            missing_columns: [],
            extra_columns: [],
          }),
        });
      } else {
        await route.fulfill({
          status: 400,
          contentType: 'application/json',
          body: JSON.stringify({
            detail: {
              error_type: 'schema_validation',
              message: 'Schema mismatch in gs://analytics-lake/orders/dt=2026-12-18/part-0.parquet',
              missing_in_target: ['currency'],
              extra_in_target: ['legacy_col'],
              type_mismatches: [{ column: 'amount', expected_type: 'decimal(12,2)', actual_type: 'string' }],
            },
          }),
        });
      }
    });

    const createdJobs: any[] = [];
    await authedPage.route('**/api/jobs**', async (route) => {
      if (route.request().method() === 'POST') {
        const body = route.request().postDataJSON();
        createdJobs.push(body);
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ id: createdJobs.length, name: body.name }),
        });
      } else {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify([]),
        });
      }
    });

    await authedPage.goto('/');
    await authedPage.locator('[data-testid="nav-tab-gcp"]').click();
    await expect(authedPage.locator('[data-testid="nav-tab-gcp"]')).toContainText('Google Cloud');
    await expect(authedPage.locator('[data-testid="gcp-service-storage"]')).toBeVisible();

    await authedPage.locator('[data-testid="gcp-config-select"]').selectOption('12');
    await authedPage.locator('[data-testid="gcp-fmt-select"]').selectOption('parquet');
    await authedPage.locator('[data-testid="gcp-bucket-input"]').fill('analytics-lake');
    await authedPage.locator('[data-testid="gcp-key-input"]').fill('orders/dt=2026-12-18/part-0.parquet');
    await authedPage.locator('[data-testid="gcp-prefix-input"]').fill('orders/');
    await authedPage.locator('[data-testid="gcp-expected-schema-input"]').fill('{"id":"int64"}');

    await authedPage.locator('[data-testid="gcp-run-metadata-btn"]').click();
    await expect(authedPage.locator('[data-testid="gcp-result"]')).toContainText('4096');
    await expect(authedPage.locator('[data-testid="gcp-result"]')).toContainText('etag-gcs-1');

    await authedPage.locator('[data-testid="gcp-run-row-count-btn"]').click();
    await expect(authedPage.locator('[data-testid="gcp-result"]')).toContainText('Rows: 250');
    await expect(authedPage.locator('[data-testid="gcp-result"]')).toContainText('pyarrow_footer');

    await authedPage.locator('[data-testid="gcp-run-partitions-btn"]').click();
    await expect(authedPage.locator('[data-testid="gcp-result"]')).toContainText('2026-12-18');
    await expect(authedPage.locator('[data-testid="gcp-result"]')).toContainText('3');

    await authedPage.locator('[data-testid="gcp-run-validate-format-btn"]').click();
    await expect(authedPage.locator('[data-testid="gcp-result"]')).toContainText('Parsed: true');
    await expect(authedPage.locator('[data-testid="gcp-result"]')).toContainText('Schema OK: true');

    // Second validate-format triggers 400 schema mismatch error
    await authedPage.locator('[data-testid="gcp-run-validate-format-btn"]').click();
    await expect(authedPage.locator('[data-testid="gcp-error"]')).toContainText('Schema mismatch');
    await expect(authedPage.locator('[data-testid="gcp-error"]')).toContainText('Missing: currency');
    await expect(authedPage.locator('[data-testid="gcp-error"]')).toContainText('Extra: legacy_col');
    await expect(authedPage.locator('[data-testid="gcp-error"]')).toContainText('amount: expected decimal(12,2), actual string');

    // Create tracked GCS jobs
    await authedPage.locator('[data-testid="gcp-job-name-input"]').fill('gcs-orders-rows');
    await authedPage.locator('[data-testid="gcp-min-rows-input"]').fill('10');
    await authedPage.locator('[data-testid="gcp-max-rows-input"]').fill('500');
    await authedPage.locator('[data-testid="gcp-create-row-count-job-btn"]').click();
    await expect.poll(() => createdJobs.length).toBe(1);

    await authedPage.locator('[data-testid="gcp-job-name-input"]').fill('gcs-orders-format');
    await authedPage.locator('[data-testid="gcp-create-format-validation-job-btn"]').click();
    await expect.poll(() => createdJobs.length).toBe(2);

    await authedPage.locator('[data-testid="gcp-job-name-input"]').fill('gcs-orders-parts');
    await authedPage.locator('[data-testid="gcp-expected-columns-input"]').fill('dt, region');
    await authedPage.locator('[data-testid="gcp-min-partitions-input"]').fill('1');
    await authedPage.locator('[data-testid="gcp-create-partition-check-job-btn"]').click();

    await expect.poll(() => createdJobs.length).toBe(3);
    expect(createdJobs[0]).toMatchObject({
      name: 'gcs-orders-rows',
      job_type: 'gcs_row_count',
      params: { config_id: 12, bucket: 'analytics-lake', key: 'orders/dt=2026-12-18/part-0.parquet', fmt: 'parquet', min_rows: 10, max_rows: 500 },
    });
    expect(createdJobs[1]).toMatchObject({
      name: 'gcs-orders-format',
      job_type: 'gcs_format_validation',
      params: { config_id: 12, bucket: 'analytics-lake', key: 'orders/dt=2026-12-18/part-0.parquet', fmt: 'parquet', expected_schema: { id: 'int64' } },
    });
    expect(createdJobs[2]).toMatchObject({
      name: 'gcs-orders-parts',
      job_type: 'gcs_partition_check',
      params: { config_id: 12, bucket: 'analytics-lake', prefix: 'orders/', expected_columns: ['dt', 'region'], min_partitions: 1 },
    });
  });

  test('BigQuery: estimates cost with dry-run without running query, runs query, creates bigquery_query job, and shows server errors', async ({ authedPage }) => {
    await authedPage.route('**/api/configs', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([{ id: 12, name: 'gcp-prod', env_name: 'prod' }]),
      });
    });

    let dryRunCount = 0;
    let queryCount = 0;
    await authedPage.route('**/api/gcp/bigquery/dry-run', async (route) => {
      dryRunCount += 1;
      expect(route.request().method()).toBe('POST');
      expect(route.request().postDataJSON()).toMatchObject({
        config_id: 12,
        query: 'SELECT id, amount FROM `proj.ds.orders`',
        maximum_bytes_billed: 50000000,
      });
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          job_id: 'bq-dry-1',
          state: 'SUCCEEDED',
          error: null,
          total_bytes_processed: 10485760,
          total_bytes_billed: 0,
          cache_hit: false,
          columns: [],
          rows: [],
          total_rows: 0,
        }),
      });
    });

    await authedPage.route('**/api/gcp/bigquery/query', async (route) => {
      queryCount += 1;
      if (queryCount === 1) {
        expect(route.request().postDataJSON()).toMatchObject({
          config_id: 12,
          query: 'SELECT id, amount FROM `proj.ds.orders`',
          max_rows: 100,
          maximum_bytes_billed: 50000000,
        });
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            job_id: 'bq-run-1',
            state: 'SUCCEEDED',
            error: null,
            total_bytes_processed: 10485760,
            total_bytes_billed: 10485760,
            cache_hit: false,
            columns: ['id', 'amount'],
            rows: [{ id: 1, amount: 42.5 }],
            total_rows: 150,
            rows_sampled: true,
            dq_metrics: {
              row_count: 1,
              null_counts: { id: 0, amount: 0 },
              numeric: { amount: { min: 42.5, max: 42.5, avg: 42.5 } },
            },
          }),
        });
      } else {
        await route.fulfill({
          status: 400,
          contentType: 'application/json',
          body: JSON.stringify({
            detail: {
              error_type: 'GCPError',
              message: 'Query exceeded limit for bytes billed',
            },
          }),
        });
      }
    });

    let jobBody: any = null;
    await authedPage.route('**/api/jobs**', async (route) => {
      if (route.request().method() === 'POST') {
        jobBody = route.request().postDataJSON();
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ id: 9, name: jobBody.name }),
        });
      } else {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify([]),
        });
      }
    });

    await authedPage.goto('/');
    await authedPage.locator('[data-testid="nav-tab-gcp"]').click();
    await authedPage.locator('[data-testid="gcp-service-bigquery"]').click();
    await authedPage.locator('[data-testid="gcp-config-select"]').selectOption('12');
    await authedPage.locator('[data-testid="gcp-bigquery-query-input"]').fill('  SELECT id, amount FROM `proj.ds.orders`  ');
    await authedPage.locator('[data-testid="gcp-bigquery-max-bytes-input"]').fill('50000000');

    // Estimate cost (dry run) must NOT hit /query
    await authedPage.locator('[data-testid="gcp-bigquery-dry-run-btn"]').click();
    await expect(authedPage.locator('[data-testid="gcp-bigquery-dry-run-result"]')).toBeVisible();
    await expect(authedPage.locator('[data-testid="gcp-bigquery-result"]')).toContainText('10485760');
    expect(dryRunCount).toBe(1);
    expect(queryCount).toBe(0);

    // Run query
    await authedPage.locator('[data-testid="gcp-bigquery-run-query-btn"]').click();
    await expect(authedPage.locator('[data-testid="gcp-bigquery-result"]')).toContainText('SUCCEEDED');
    await expect(authedPage.locator('[data-testid="gcp-bigquery-result"]')).toContainText('150');
    await expect(authedPage.locator('[data-testid="gcp-bigquery-result"]')).toContainText('42.5');
    expect(queryCount).toBe(1);

    // Create BigQuery job with row & metric assertions
    await authedPage.locator('[data-testid="gcp-bigquery-job-name-input"]').fill('bq-orders-check');
    await authedPage.locator('[data-testid="gcp-bigquery-min-rows-input"]').fill('100');
    await authedPage.locator('[data-testid="gcp-bigquery-max-rows-assert-input"]').fill('1000');
    await authedPage.locator('[data-testid="gcp-bigquery-add-assertion-btn"]').click();
    await authedPage.locator('[data-testid="gcp-bigquery-assertion-path"]').nth(0).fill('null_counts.amount');
    await authedPage.locator('[data-testid="gcp-bigquery-assertion-operator"]').nth(0).selectOption('==');
    await authedPage.locator('[data-testid="gcp-bigquery-assertion-value"]').nth(0).fill('0');

    await authedPage.locator('[data-testid="gcp-bigquery-expected-status-select"]').selectOption('FAILED');

    await authedPage.locator('[data-testid="gcp-bigquery-create-job-btn"]').click();
    await expect.poll(() => jobBody).not.toBeNull();
    expect(jobBody.job_type).toBe('bigquery_query');
    expect(jobBody.params).toMatchObject({
      config_id: 12,
      query: 'SELECT id, amount FROM `proj.ds.orders`',
      max_rows: 100,
      maximum_bytes_billed: 50000000,
      min_rows: 100,
      max_rows_assert: 1000,
      expected_status: 'FAILED',
      metric_assertions: {
        'null_counts.amount': 0,
      },
    });

    // Server error on query
    await authedPage.locator('[data-testid="gcp-bigquery-run-query-btn"]').click();
    await expect(authedPage.locator('[data-testid="gcp-bigquery-error"]')).toContainText('Query exceeded limit for bytes billed');
  });

  test('Cloud Composer: defaults to 10s poll / 360 attempts, loads DAGs, triggers, refreshes status, runs DAG, creates airflow_dag_run job, and shows errors', async ({ authedPage }) => {
    await authedPage.route('**/api/configs', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([{ id: 12, name: 'gcp-composer-prod', env_name: 'prod' }]),
      });
    });

    await authedPage.route('**/api/aws/airflow/dags?*', async (route) => {
      expect(route.request().method()).toBe('GET');
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          dags: [{ dag_id: 'composer_daily_orders', description: 'Daily Composer ETL', is_paused: false, schedule_interval: '@daily' }],
        }),
      });
    });

    let triggerBody: any = null;
    await authedPage.route('**/api/aws/airflow/dags/composer_daily_orders/trigger', async (route) => {
      triggerBody = route.request().postDataJSON();
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          dag_run_id: 'manual__2026-12-18',
          dag_id: 'composer_daily_orders',
          state: 'queued',
        }),
      });
    });

    await authedPage.route('**/api/aws/airflow/dags/composer_daily_orders/runs/manual__2026-12-18?*', async (route) => {
      expect(route.request().method()).toBe('GET');
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          dag_run_id: 'manual__2026-12-18',
          dag_id: 'composer_daily_orders',
          state: 'running',
          task_instances: [{ task_id: 'stage_bq', state: 'running', duration: 12.4 }],
        }),
      });
    });

    let runCall = 0;
    await authedPage.route('**/api/aws/airflow/dags/composer_daily_orders/run', async (route) => {
      runCall += 1;
      if (runCall === 1) {
        expect(route.request().postDataJSON()).toMatchObject({
          config_id: 12,
          conf: { business_date: '2026-12-18' },
          poll_interval_seconds: 10,
          max_attempts: 360,
        });
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            dag_run_id: 'manual__2026-12-18_full',
            dag_id: 'composer_daily_orders',
            state: 'success',
            task_instances: [
              { task_id: 'stage_bq', state: 'success', duration: 45.2 },
              { task_id: 'publish_mart', state: 'success', duration: 18.0 },
            ],
          }),
        });
      } else {
        await route.fulfill({
          status: 403,
          contentType: 'application/json',
          body: JSON.stringify({
            detail: 'Permission denied accessing Composer environment',
          }),
        });
      }
    });

    let jobBody: any = null;
    await authedPage.route('**/api/jobs**', async (route) => {
      if (route.request().method() === 'POST') {
        jobBody = route.request().postDataJSON();
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ id: 22, name: jobBody.name }),
        });
      } else {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify([]),
        });
      }
    });

    await authedPage.goto('/');
    await authedPage.locator('[data-testid="nav-tab-gcp"]').click();
    await authedPage.locator('[data-testid="gcp-service-composer"]').click();
    await authedPage.locator('[data-testid="gcp-config-select"]').selectOption('12');

    await expect(authedPage.locator('[data-testid="gcp-composer-poll-interval-input"]')).toHaveValue('10');
    await expect(authedPage.locator('[data-testid="gcp-composer-max-attempts-input"]')).toHaveValue('360');

    await authedPage.locator('[data-testid="gcp-composer-load-dags-btn"]').click();
    await authedPage.locator('[data-testid="gcp-composer-dag-select"]').selectOption('composer_daily_orders');
    await expect(authedPage.locator('[data-testid="gcp-composer-dag-input"]')).toHaveValue('composer_daily_orders');

    await authedPage.locator('[data-testid="gcp-composer-conf-input"]').fill('{"business_date": "2026-12-18"}');

    await authedPage.locator('[data-testid="gcp-composer-trigger-btn"]').click();
    await expect.poll(() => triggerBody).not.toBeNull();
    await expect(authedPage.locator('[data-testid="gcp-composer-result"]')).toContainText('queued');

    await authedPage.locator('[data-testid="gcp-composer-refresh-status-btn"]').click();
    await expect(authedPage.locator('[data-testid="gcp-composer-result"]')).toContainText('running');
    await expect(authedPage.locator('[data-testid="gcp-composer-result"]')).toContainText('stage_bq');

    await authedPage.locator('[data-testid="gcp-composer-run-btn"]').click();
    await expect(authedPage.locator('[data-testid="gcp-composer-result"]')).toContainText('success');
    await expect(authedPage.locator('[data-testid="gcp-composer-result"]')).toContainText('publish_mart');

    await authedPage.locator('[data-testid="gcp-composer-add-task-assertion-btn"]').click();
    await authedPage.locator('[data-testid="gcp-composer-task-assertion-id"]').nth(0).fill('publish_mart');
    await authedPage.locator('[data-testid="gcp-composer-task-assertion-state"]').nth(0).selectOption('success');
    await authedPage.locator('[data-testid="gcp-composer-job-name-input"]').fill('composer-daily-orders-gate');
    await authedPage.locator('[data-testid="gcp-composer-create-job-btn"]').click();

    await expect.poll(() => jobBody).not.toBeNull();
    expect(jobBody.job_type).toBe('airflow_dag_run');
    expect(jobBody.params).toMatchObject({
      config_id: 12,
      dag_id: 'composer_daily_orders',
      conf: { business_date: '2026-12-18' },
      expected_status: 'success',
      poll_interval_seconds: 10,
      max_attempts: 360,
      task_assertions: { publish_mart: 'success' },
    });

    // Server error on run
    await authedPage.locator('[data-testid="gcp-composer-run-btn"]').click();
    await expect(authedPage.locator('[data-testid="gcp-composer-error"]')).toContainText('Permission denied accessing Composer environment');
  });

  test('every control has an accessible label and all Google Cloud sub-panels pass WCAG 2.1 AA', async ({ authedPage }) => {
    await authedPage.goto('/');
    await authedPage.locator('[data-testid="nav-tab-gcp"]').click();

    for (const subTabTestId of ['gcp-service-storage', 'gcp-service-bigquery', 'gcp-service-composer']) {
      await authedPage.locator(`[data-testid="${subTabTestId}"]`).click();

      if (subTabTestId === 'gcp-service-bigquery') {
        await authedPage.locator('[data-testid="gcp-bigquery-add-assertion-btn"]').click();
      }
      if (subTabTestId === 'gcp-service-composer') {
        await authedPage.locator('[data-testid="gcp-composer-add-task-assertion-btn"]').click();
      }

      const unlabeledCount = await authedPage.evaluate(() => {
        const main = document.querySelector('main');
        if (!main) return -1;
        const controls = Array.from(main.querySelectorAll('input, select, textarea'))
          .filter((el) => (el as HTMLElement).offsetParent !== null);
        return controls.filter((el) => {
          const id = el.getAttribute('id');
          const hasForLabel = id ? Boolean(document.querySelector(`label[for="${CSS.escape(id)}"]`)) : false;
          const hasWrappingLabel = Boolean(el.closest('label'));
          const hasAria = Boolean((el.getAttribute('aria-label') || el.getAttribute('aria-labelledby') || '').trim());
          return !(hasForLabel || hasWrappingLabel || hasAria);
        }).length;
      });
      expect(unlabeledCount, `Unlabeled controls in ${subTabTestId}`).toBe(0);

      const results = await new AxeBuilder({ page: authedPage }).withTags(wcag21Tags).analyze();
      expect(results.violations, `Axe violations in ${subTabTestId}`).toEqual([]);
    }
  });
});
