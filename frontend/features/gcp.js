(function (global) {
  'use strict';
  // Google Cloud feature slice (Google Cloud tab: Cloud Storage object checks,
  // BigQuery dry-run cost estimation / read-only query execution, and Cloud
  // Composer DAG orchestration via the shared Airflow routes).
  // Merged into the Alpine component via the FEATURE_SLICES reduce in app.js.
  global.ETL_FEATURE_GCP = function () {
    return {
      // ===== STATE =====
      gcpService: 'storage',
      gcpConfigId: '',

      // Cloud Storage
      gcpBucket: '',
      gcpKey: '',
      gcpPrefix: '',
      gcpFmt: 'csv',
      gcpExpectedSchemaRaw: '',
      gcpJobName: '',
      gcpMinRows: '',
      gcpMaxRows: '',
      gcpExpectedColumnsRaw: '',
      gcpMinPartitions: '',
      gcpJobError: null,
      gcpLoading: false,
      gcpResult: null,
      gcpError: null,

      // BigQuery
      gcpBigqueryQuery: '',
      gcpBigqueryMaxBytesBilled: '',
      gcpBigqueryTimeoutSeconds: '300',
      gcpBigqueryMaxRows: '100',
      gcpBigqueryMinRows: '',
      gcpBigqueryMaxRowsAssert: '',
      gcpBigqueryExpectedStatus: 'SUCCEEDED',
      gcpBigqueryMetricAssertions: [],
      gcpBigqueryJobName: '',
      gcpBigqueryResult: null,
      gcpBigqueryError: null,
      gcpBigqueryLoading: false,

      // Cloud Composer (Airflow)
      gcpComposerDags: [],
      gcpComposerDagId: '',
      gcpComposerConf: '{}',
      gcpComposerExpectedStatus: 'success',
      gcpComposerTaskAssertions: [],
      gcpComposerPollInterval: '10',
      gcpComposerMaxAttempts: '360',
      gcpComposerJobName: '',
      gcpComposerResult: null,
      gcpComposerError: null,
      gcpComposerLoading: false,

      gcpBigqueryAddAssertion() {
        this.gcpBigqueryMetricAssertions.push({
          path: '',
          operator: '==',
          value: '',
          min: '',
          max: '',
          tolerance: '',
        });
      },

      gcpBigqueryRemoveAssertion(index) {
        this.gcpBigqueryMetricAssertions.splice(index, 1);
      },

      gcpComposerAddTaskAssertion() {
        this.gcpComposerTaskAssertions.push({ task_id: '', state: 'success' });
      },

      gcpComposerRemoveTaskAssertion(index) {
        this.gcpComposerTaskAssertions.splice(index, 1);
      },

      gcpFormatBytes(bytes) {
        if (bytes === null || bytes === undefined || bytes === '') return '—';
        const n = Number(bytes);
        if (!Number.isFinite(n)) return String(bytes);
        if (n === 0) return '0 bytes';
        const units = ['bytes', 'KiB', 'MiB', 'GiB', 'TiB'];
        let val = n;
        let idx = 0;
        while (val >= 1024 && idx < units.length - 1) {
          val /= 1024;
          idx += 1;
        }
        if (idx === 0) return `${n} bytes`;
        return `${val.toFixed(2)} ${units[idx]} (${n} bytes)`;
      },

      _gcpReset() {
        this.gcpResult = null;
        this.gcpError = null;
      },

      async _gcpPost(path, payload) {
        this.gcpLoading = true;
        this._gcpReset();
        try {
          return await api('POST', '/api/gcp/storage/' + path, payload);
        } catch (e) {
          const detail = e.detail || {};
          this.gcpError = {
            message: e.message,
            missing: detail.missing_in_target || null,
            extra: detail.extra_in_target || null,
            typeMismatches: detail.type_mismatches || null,
          };
          this.toast('error', 'Google Cloud Storage check failed', e.message);
          return null;
        } finally {
          this.gcpLoading = false;
        }
      },

      async gcpRunMetadata() {
        if (!this.gcpConfigId || !this.gcpBucket || !this.gcpKey) return;
        const d = await this._gcpPost('metadata', {
          config_id: Number(this.gcpConfigId),
          bucket: this.gcpBucket,
          key: this.gcpKey,
        });
        if (d) this.gcpResult = { kind: 'metadata', data: d };
      },

      async gcpRunRowCount() {
        if (!this.gcpConfigId || !this.gcpBucket || !this.gcpKey) return;
        const d = await this._gcpPost('row-count', {
          config_id: Number(this.gcpConfigId),
          bucket: this.gcpBucket,
          key: this.gcpKey,
          fmt: this.gcpFmt,
        });
        if (d) this.gcpResult = { kind: 'row_count', data: d };
      },

      async gcpRunPartitions() {
        if (!this.gcpConfigId || !this.gcpBucket || !this.gcpPrefix) return;
        const d = await this._gcpPost('partitions', {
          config_id: Number(this.gcpConfigId),
          bucket: this.gcpBucket,
          prefix: this.gcpPrefix,
        });
        if (d) this.gcpResult = { kind: 'partitions', data: d };
      },

      async gcpRunValidateFormat() {
        if (!this.gcpConfigId || !this.gcpBucket || !this.gcpKey) return;
        let expected = null;
        if (this.gcpExpectedSchemaRaw.trim()) {
          try {
            expected = JSON.parse(this.gcpExpectedSchemaRaw);
          } catch (e) {
            this._gcpReset();
            this.gcpError = { message: 'expected_schema must be valid JSON' };
            return;
          }
        }
        const d = await this._gcpPost('validate-format', {
          config_id: Number(this.gcpConfigId),
          bucket: this.gcpBucket,
          key: this.gcpKey,
          fmt: this.gcpFmt,
          expected_schema: expected,
        });
        if (d) this.gcpResult = { kind: 'validate_format', data: d };
      },

      _gcpDefaultJobName(kind) {
        const base = [kind, this.gcpBucket, this.gcpKey || this.gcpPrefix]
          .filter(Boolean).join('_').replace(/[^a-z0-9_]+/gi, '_').toLowerCase();
        return base || kind;
      },

      _gcpJobParams(common) {
        return Object.assign({ config_id: Number(this.gcpConfigId), bucket: this.gcpBucket }, common);
      },

      async _gcpCreateJob(kind, params) {
        this.gcpJobError = null;
        const name = (this.gcpJobName || this._gcpDefaultJobName(kind)).trim();
        try {
          await api('POST', '/api/jobs', {
            name,
            job_type: kind,
            params,
            key_columns: [],
          });
          if (this.loadJobs) await this.loadJobs();
          this.toast('success', 'GCS job created', name);
          if ((this.gcpJobName || '').trim() === name) this.gcpJobName = '';
        } catch (e) {
          this.gcpJobError = e.message;
          this.toast('error', 'GCS job creation failed', e.message);
        }
      },

      async gcpCreateRowCountJob() {
        const params = this._gcpJobParams({ key: this.gcpKey, fmt: this.gcpFmt });
        if (this.gcpMinRows !== '') params.min_rows = Number(this.gcpMinRows);
        if (this.gcpMaxRows !== '') params.max_rows = Number(this.gcpMaxRows);
        await this._gcpCreateJob('gcs_row_count', params);
      },

      async gcpCreateFormatValidationJob() {
        let expected = null;
        if (this.gcpExpectedSchemaRaw.trim()) {
          try {
            expected = JSON.parse(this.gcpExpectedSchemaRaw);
          } catch (e) {
            this.gcpJobError = 'expected_schema must be valid JSON';
            return;
          }
        }
        const params = this._gcpJobParams({ key: this.gcpKey, fmt: this.gcpFmt });
        if (expected) params.expected_schema = expected;
        await this._gcpCreateJob('gcs_format_validation', params);
      },

      async gcpCreatePartitionCheckJob() {
        const params = this._gcpJobParams({ prefix: this.gcpPrefix });
        const expectedColumns = this.gcpExpectedColumnsRaw.split(',').map(s => s.trim()).filter(Boolean);
        if (expectedColumns.length) params.expected_columns = expectedColumns;
        if (this.gcpMinPartitions !== '') params.min_partitions = Number(this.gcpMinPartitions);
        await this._gcpCreateJob('gcs_partition_check', params);
      },

      _gcpBigqueryRequiredFieldError() {
        if (!this.gcpConfigId) return 'Config is required';
        if (!(this.gcpBigqueryQuery || '').trim()) return 'Query is required';
        const rawBytes = String(this.gcpBigqueryMaxBytesBilled || '').trim();
        if (rawBytes !== '') {
          const n = Number(rawBytes);
          if (!/^\d+$/.test(rawBytes) || !Number.isSafeInteger(n) || n <= 0) {
            return 'Maximum bytes billed must be a positive integer';
          }
        }
        const rawTimeout = String(this.gcpBigqueryTimeoutSeconds || '').trim();
        if (rawTimeout !== '') {
          const t = Number(rawTimeout);
          if (!Number.isFinite(t) || t <= 0) {
            return 'Timeout seconds must be a positive number';
          }
        }
        return null;
      },

      _gcpBigqueryRequestParams(includeMaxRows) {
        const params = {
          config_id: Number(this.gcpConfigId),
          query: (this.gcpBigqueryQuery || '').trim(),
        };
        if (includeMaxRows) {
          const maxRows = String(this.gcpBigqueryMaxRows || '').trim();
          params.max_rows = maxRows !== '' ? Number(maxRows) : 100;
        }
        const rawBytes = String(this.gcpBigqueryMaxBytesBilled || '').trim();
        if (rawBytes !== '') params.maximum_bytes_billed = Number(rawBytes);
        const rawTimeout = String(this.gcpBigqueryTimeoutSeconds || '').trim();
        if (rawTimeout !== '') params.timeout_seconds = Number(rawTimeout);
        return params;
      },

      _gcpBigqueryJobParams() {
        const params = this._gcpBigqueryRequestParams(true);
        const minRows = String(this.gcpBigqueryMinRows || '').trim();
        const maxRowsAssert = String(this.gcpBigqueryMaxRowsAssert || '').trim();
        if (minRows !== '') params.min_rows = Number(minRows);
        if (maxRowsAssert !== '') params.max_rows_assert = Number(maxRowsAssert);
        params.expected_status = this.gcpBigqueryExpectedStatus || 'SUCCEEDED';

        const metric_assertions = {};
        for (const ast of (this.gcpBigqueryMetricAssertions || [])) {
          const p = (ast.path || '').trim();
          if (!p) continue;
          const op = ast.operator || '==';
          const rawVal = (ast.value !== undefined && ast.value !== null) ? String(ast.value) : '';
          const parsedVal = (isNaN(Number(rawVal)) || rawVal.trim() === '') ? (ast.value ?? '') : Number(rawVal);

          if (op === 'between') {
            metric_assertions[p] = {
              operator: 'between',
              min: Number(ast.min),
              max: Number(ast.max),
            };
          } else if (op === '==' || op === '!=') {
            const tol = (ast.tolerance || '').trim();
            if (!tol) {
              metric_assertions[p] = op === '==' ? parsedVal : { operator: '!=', value: parsedVal };
            } else {
              const tolVal = (tol.endsWith('%') || isNaN(Number(tol))) ? tol : Number(tol);
              metric_assertions[p] = { operator: op, value: parsedVal, tolerance: tolVal };
            }
          } else {
            metric_assertions[p] = { operator: op, value: Number(ast.value) };
          }
        }
        if (Object.keys(metric_assertions).length > 0) {
          params.metric_assertions = metric_assertions;
        }
        return params;
      },

      async gcpBigqueryDryRun() {
        if (this.gcpBigqueryLoading) return;
        this.gcpBigqueryError = null;
        this.gcpBigqueryResult = null;
        const missing = this._gcpBigqueryRequiredFieldError();
        if (missing) { this.gcpBigqueryError = missing; return; }
        this.gcpBigqueryLoading = true;
        try {
          const data = await api('POST', '/api/gcp/bigquery/dry-run', this._gcpBigqueryRequestParams(false));
          this.gcpBigqueryResult = Object.assign({ kind: 'dry_run' }, data);
        } catch (e) {
          this.gcpBigqueryError = e.message;
          this.toast('error', 'BigQuery cost estimate failed', e.message);
        } finally {
          this.gcpBigqueryLoading = false;
        }
      },

      async gcpBigqueryRunQuery() {
        if (this.gcpBigqueryLoading) return;
        this.gcpBigqueryError = null;
        this.gcpBigqueryResult = null;
        const missing = this._gcpBigqueryRequiredFieldError();
        if (missing) { this.gcpBigqueryError = missing; return; }
        this.gcpBigqueryLoading = true;
        try {
          const data = await api('POST', '/api/gcp/bigquery/query', this._gcpBigqueryRequestParams(true));
          this.gcpBigqueryResult = Object.assign({ kind: 'query' }, data);
        } catch (e) {
          this.gcpBigqueryError = e.message;
          this.toast('error', 'BigQuery query failed', e.message);
        } finally {
          this.gcpBigqueryLoading = false;
        }
      },

      async gcpCreateBigqueryQueryJob() {
        if (this.gcpBigqueryLoading) return;
        this.gcpBigqueryError = null;
        const missing = this._gcpBigqueryRequiredFieldError();
        if (missing) { this.gcpBigqueryError = missing; return; }
        const name = ((this.gcpBigqueryJobName || '').trim() || 'bigquery_query').replace(/[^a-z0-9_]+/gi, '_').toLowerCase();
        this.gcpBigqueryLoading = true;
        try {
          await api('POST', '/api/jobs', {
            name,
            job_type: 'bigquery_query',
            params: this._gcpBigqueryJobParams(),
            key_columns: [],
          });
          if (this.loadJobs) await this.loadJobs();
          this.toast('success', 'BigQuery job created', name);
          if ((this.gcpBigqueryJobName || '').trim() === name) this.gcpBigqueryJobName = '';
        } catch (e) {
          this.gcpBigqueryError = e.message;
          this.toast('error', 'BigQuery job creation failed', e.message);
        } finally {
          this.gcpBigqueryLoading = false;
        }
      },

      _gcpComposerRequiredFieldError() {
        if (!this.gcpConfigId) return 'Config is required';
        if (!(this.gcpComposerDagId || '').trim()) return 'DAG ID is required';
        const raw = (this.gcpComposerConf || '').trim();
        if (raw) {
          try {
            JSON.parse(raw);
          } catch (e) {
            return 'Config JSON must be valid JSON';
          }
        }
        return null;
      },

      _gcpComposerRunParams() {
        let conf = {};
        const raw = (this.gcpComposerConf || '').trim();
        if (raw) conf = JSON.parse(raw);
        const pollInterval = String(this.gcpComposerPollInterval || '').trim();
        const maxAttempts = String(this.gcpComposerMaxAttempts || '').trim();
        return {
          config_id: Number(this.gcpConfigId),
          conf,
          poll_interval_seconds: Number(pollInterval || 10),
          max_attempts: Number(maxAttempts || 360),
        };
      },

      _gcpComposerJobParams() {
        const params = this._gcpComposerRunParams();
        params.dag_id = (this.gcpComposerDagId || '').trim();
        if (this.gcpComposerExpectedStatus) {
          params.expected_status = this.gcpComposerExpectedStatus;
        }
        const task_assertions = {};
        for (const ta of (this.gcpComposerTaskAssertions || [])) {
          const tid = (ta.task_id || '').trim();
          if (tid) {
            task_assertions[tid] = ta.state || 'success';
          }
        }
        if (Object.keys(task_assertions).length > 0) {
          params.task_assertions = task_assertions;
        }
        return params;
      },

      async gcpComposerLoadDags() {
        if (this.gcpComposerLoading) return;
        this.gcpComposerError = null;
        if (!this.gcpConfigId) { this.gcpComposerError = 'Config is required'; return; }
        this.gcpComposerLoading = true;
        try {
          const data = await api('GET', '/api/aws/airflow/dags?config_id=' + encodeURIComponent(this.gcpConfigId));
          this.gcpComposerDags = (data && data.dags) || [];
        } catch (e) {
          this.gcpComposerError = e.message;
          this.toast('error', 'Loading Composer DAGs failed', e.message);
        } finally {
          this.gcpComposerLoading = false;
        }
      },

      async gcpComposerTriggerDag() {
        if (this.gcpComposerLoading) return;
        this.gcpComposerError = null;
        this.gcpComposerResult = null;
        const missing = this._gcpComposerRequiredFieldError();
        if (missing) { this.gcpComposerError = missing; return; }
        this.gcpComposerLoading = true;
        try {
          const dagId = encodeURIComponent((this.gcpComposerDagId || '').trim());
          const params = this._gcpComposerRunParams();
          this.gcpComposerResult = await api('POST', '/api/aws/airflow/dags/' + dagId + '/trigger', {
            config_id: params.config_id,
            conf: params.conf,
          });
          this.toast('success', 'Composer DAG triggered', this.gcpComposerResult && this.gcpComposerResult.dag_run_id);
        } catch (e) {
          this.gcpComposerError = e.message;
          this.toast('error', 'Triggering Composer DAG failed', e.message);
        } finally {
          this.gcpComposerLoading = false;
        }
      },

      async gcpComposerRefreshRunStatus() {
        if (this.gcpComposerLoading) return;
        this.gcpComposerError = null;
        if (!this.gcpConfigId || !this.gcpComposerResult || !this.gcpComposerResult.dag_run_id) return;
        const dagId = encodeURIComponent((this.gcpComposerResult.dag_id || this.gcpComposerDagId || '').trim());
        const runId = encodeURIComponent(this.gcpComposerResult.dag_run_id);
        this.gcpComposerLoading = true;
        try {
          this.gcpComposerResult = await api(
            'GET',
            `/api/aws/airflow/dags/${dagId}/runs/${runId}?config_id=${encodeURIComponent(this.gcpConfigId)}`
          );
        } catch (e) {
          this.gcpComposerError = e.message;
          this.toast('error', 'Refreshing Composer DAG run failed', e.message);
        } finally {
          this.gcpComposerLoading = false;
        }
      },

      async gcpComposerRunDag() {
        if (this.gcpComposerLoading) return;
        this.gcpComposerError = null;
        this.gcpComposerResult = null;
        const missing = this._gcpComposerRequiredFieldError();
        if (missing) { this.gcpComposerError = missing; return; }
        this.gcpComposerLoading = true;
        try {
          const dagId = encodeURIComponent((this.gcpComposerDagId || '').trim());
          this.gcpComposerResult = await api('POST', '/api/aws/airflow/dags/' + dagId + '/run', this._gcpComposerRunParams());
        } catch (e) {
          this.gcpComposerError = e.message;
          this.toast('error', 'Composer DAG run failed', e.message);
        } finally {
          this.gcpComposerLoading = false;
        }
      },

      async gcpCreateComposerRunJob() {
        if (this.gcpComposerLoading) return;
        this.gcpComposerError = null;
        const missing = this._gcpComposerRequiredFieldError();
        if (missing) { this.gcpComposerError = missing; return; }
        const name = ((this.gcpComposerJobName || '').trim() || ['composer', (this.gcpComposerDagId || '').trim() || 'dag'].filter(Boolean).join('_')).replace(/[^a-z0-9_-]+/gi, '_').toLowerCase();
        this.gcpComposerLoading = true;
        try {
          await api('POST', '/api/jobs', {
            name,
            job_type: 'airflow_dag_run',
            params: this._gcpComposerJobParams(),
            key_columns: [],
          });
          if (this.loadJobs) await this.loadJobs();
          this.toast('success', 'Composer job created', name);
          if ((this.gcpComposerJobName || '').trim() === name) this.gcpComposerJobName = '';
        } catch (e) {
          this.gcpComposerError = e.message;
          this.toast('error', 'Composer job creation failed', e.message);
        } finally {
          this.gcpComposerLoading = false;
        }
      },
    };
  };
})(window);
