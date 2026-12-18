(function (global) {
  'use strict';
  // Launch feature slice (Launch tab: job catalog/CRUD, run launch,
  // Schedules sub-tab). Merged into the Alpine component via
  // the FEATURE_SLICES reduce in app.js.

  // Created from the AWS and Google Cloud tabs. The job editor has no form for
  // them, so it edits their parameters as JSON.
  const CLOUD_JOB_TYPES = [
    'gcs_row_count', 'gcs_format_validation', 'gcs_partition_check', 'bigquery_query',
    's3_row_count', 's3_format_validation', 's3_partition_check',
    'aws_glue_catalog_compare', 'aws_glue_job_run', 'aws_athena_query', 'airflow_dag_run',
  ];

  global.ETL_FEATURE_LAUNCH = function () {
    return {
      // ===== STATE (extracted from app.js) =====
    // -----------------------------------------------------------
    // Jobs / Launch
    // -----------------------------------------------------------
    jobs: [],
    selectedJobs: [],
    // Saved execution sequences available to attach to a selection or schedule.
    availableSequences: [],
    selectionSourceMode: 'inline',     // 'inline' | 'sequence'
    selectionSequenceRef: { sequence_id: null, sequence_version: null },
    scheduleTargetMode: 'selection',   // 'selection' | 'sequence'
    scheduleSequenceRef: { sequence_id: null, sequence_version: null },
    stepSettings: {},      // { jobName: { hold_after, wait_seconds, require_status, max_mismatch_count } }
    stepSettingsOpen: {},  // { jobName: bool } — expanded settings panel
    // NOTE: app-help.js's global Escape-key handler reads this flag directly to
    // close the modal — don't rename without updating app-help.js too.
    showJobModal: false,
    showJobModalCompare: false,
    jobModal: {},
    jobModalEditing: false,
    jobGateVerdicts: {},
    launchSettings: {
      source_env: 'dev',
      target_env: 'prod',
      config_id: '',
      max_workers: 4,
      max_duration_seconds: 0,
      float_tolerance: '1e-9',
      schema_mismatch_policy: 'warn',
      null_equals_null: true,
      chunk_size: 0,
      use_hash_precheck: true,
      comparison_backend: 'pandas',
      reconciliation_strategy: 'in_memory',
      stream_batch_size: 100000,
      duckdb_memory_limit: '',
      auto_stream_rows: 1000000,
      pushdown_buckets: 16384,
      run_profile: 'full',
      shadow_sample_frac: 0.02,
      mismatch_row_limit: 1000,
      health_check: false,
      metrics_enabled: true,
      use_live_connections: false,
      notes: '',
      max_retries: 0,
      retry_delay_seconds: 30,
      source_connection: null,
      target_connection: null,
    },
    isLaunching: false,
    validateJobLoading: false,
    validateJobResult: null,
    validateDefinitionLoading: false,
    validateDefinitionResult: null,

    // -----------------------------------------------------------
    // Schedules
    // -----------------------------------------------------------
    schedules: [],
    schedulesError: '',
    jobSelectionsError: '',
    schedulerStats: null,
    schedulerStatsLoading: false,
    schedulerStatsError: '',
    launchSubTab: 'jobs',
    // NOTE: app-help.js's global Escape-key handler reads this flag directly to
    // close the modal — don't rename without updating app-help.js too.
    showScheduleModal: false,
    scheduleModal: {},
    jobSelections: [],
    jobSelectionSearchQuery: '',
    showSelectionModal: false,
    selectionModal: {},
    selectionModalEditing: false,
    showCiIntegrationModal: false,
    ciIntegrationModal: {},
    selectedSelectionJobNames: [],
    showLaunchSelectionModal: false,
    launchSelectionModal: {},
    batchProgress: null,
    batchPollingTimer: null,
    batchPollingGeneration: 0,
    selectedBatchId: '',
    recentBatchIds: [],
    batchProgressError: '',
    expandedBatchRuns: {},
    batchStepsUnavailable: {},
    showSelectionRunsModal: false,
    selectionRunsPanel: null,
    selectionRuns: [],
    compareRunIds: [],
    selectionCompareJobName: '',
    selectionCompareType: 'mismatch_diff', // 'mismatch_diff' | 'bo' | 'recon' | 'multi_file'
    scheduleModalEditing: false,

    jobSearchQuery: '',

    multiSelectMode: false,
    shiftLastIndex: -1,

    // (savedConfigDisplay is a method; session settings persisted via methods)

    jobModalTab: 'basic',
    jobModalTabs: APP_CONFIG.jobModalTabs || [],

    jobModalValidation: { sql: '', keyColumns: '', dependencies: '' },

    dqRuleTemplates: APP_CONFIG.dqRuleTemplates || [],
    jobTemplates: [],
    jobTemplateName: '',
    showSaveTemplatePrompt: false,

    dragSrcIndex: null,
      // ===== METHODS (extracted from app.js) =====
    // ===========================================================
    // JOBS / LAUNCH
    // ===========================================================
    async loadJobs() {
      try {
        const jobs = await api('GET', '/api/jobs');
        this.jobs = Array.isArray(jobs) ? jobs : [];
        return true;
      } catch (_) {
        return false;
      }
    },

    _upsertJobInList(job) {
      if (!job?.name) return;
      if (!Array.isArray(this.jobs)) this.jobs = [];
      const idx = this.jobs.findIndex(j => j.name === job.name);
      if (idx >= 0) this.jobs.splice(idx, 1, job);
      else this.jobs.push(job);
      this.jobs.sort((a, b) => String(a.name || '').localeCompare(String(b.name || '')));
    },

    isJobSelected(name) {
      return this.selectedJobs.includes(name);
    },

    toggleJobSelection(job) {
      const idx = this.selectedJobs.indexOf(job.name);
      if (idx >= 0) this.selectedJobs.splice(idx, 1);
      else this.selectedJobs.push(job.name);
    },

    isCloudJobType(jobType) {
      return CLOUD_JOB_TYPES.includes(jobType);
    },

    openNewJobModal() {
      const _pendingQuery = sessionStorage.getItem('etl_pending_query') || '';
      sessionStorage.removeItem('etl_pending_query');
      this.jobModal = {
        name: '', description: '', job_type: 'reconciliation', query: _pendingQuery,
        source_mode: 'sql',
        source_file_path: '', target_file_path: '',
        source_file_label: '', target_file_label: '',
        target_source_mode: 'path', target_file_b64: '', target_file_name: '',
        key_columns_raw: 'id', exclude_columns_raw: '', tags_raw: '', enabled: true,
        depends_on_raw: '', rules: [], pass_rules: [],
        bo_report_id: '', bo_page_id: '', bo_format: 'xlsx', bo_parameters: [],
        automic_job_name: '', automic_run_id: '',
        bo_job_object_id: '', bo_job_schedule_params_raw: '',
        bo_job_poll_interval_s: '', bo_job_timeout_s: '',
        ds_job_name: '', ds_job_repository: '', ds_job_params_raw: '',
        ds_job_poll_interval_s: '', ds_job_timeout_s: '',
        api_source_endpoint: '', api_target_endpoint: '',
        dbt_manifest_path: '', dbt_run_results_path: '',
        pass_min_row_count: '',
        pass_max_row_count: '',
        pass_max_value_mismatches: '',
        pass_max_missing_in_target: '',
        pass_max_missing_in_source: '',
        pass_require_status: '',
        pass_sql: '',
        pass_sql_mode: 'rows_mean_pass',
        freshness_ts_col: '', freshness_max_hours: 24,
        profile_columns: '', profile_drift_pct: 20,
        snapshot_environment: 'source',
        cja_source_job: '', cja_source_metric: 'count', cja_source_col: '',
        cja_target_job: '', cja_target_metric: 'count', cja_target_col: '',
        cja_tolerance: 0, cja_tolerance_type: 'absolute',
        previewConfigId: String(this.launchSettings.config_id || ''),
        previewLoading: false,
        previewResult: null,
        previewError: '',
        mf_strategy: 'explicit',
        mf_match_on_raw: '',
        mf_unmatched_policy: 'fail',
        mf_similarity_threshold: 0.7,
        mf_signal_filename: true,
        mf_signal_columns: true,
        mf_signal_rowcount: true,
        mf_source_kind: 'local', mf_source_root: '', mf_source_pattern: '', mf_source_credentials_ref: '',
        mf_target_kind: 'local', mf_target_root: '', mf_target_pattern: '', mf_target_credentials_ref: '',
        mf_source_recursive: false, mf_target_recursive: false, mf_filters_raw: '',
        ...this._profileToFormState(null),
        legacy_import: null,
        cpPreviewLoading: false, cpPreviewResult: null, cpPreviewError: '', cpPreviewPair: 1,
        mfPreviewLoading: false,
        mfPreviewResult: null,
        mfPreviewError: '',
        fw_location_kind: 'local', fw_location_root: '', fw_location_pattern: '', fw_credentials_ref: '',
        fw_content_match_text: '', fw_content_is_regex: false,
        fw_poll_interval_seconds: 30, fw_max_tries: '', fw_window_start: '', fw_window_end: '',
        ft_source_kind: 'local', ft_source_root: '', ft_source_pattern: '', ft_source_credentials_ref: '',
        ft_dest_kind: 'local', ft_dest_root: '', ft_dest_credentials_ref: '',
        ft_on_exists: 'fail', ft_recursive: false, ft_preserve_structure: false,
        cloud_params_raw: '{}',
      };
      this.showJobModalCompare = false;
      // Prior Test Compare results belong to whichever job produced them --
      // don't let a stale badge/link linger under a different job's identity.
      this.boCompareResult = null;
      this.mfCompareResult = null;
      this.fileCompareResult = null;
      this.jobModalEditing = false;
      this.validateJobResult = null;
      this.jobModalValidation = { sql: '', keyColumns: '', dependencies: '' };
      this.jobModalTab = 'basic';
      this.showJobModal = true;
    },

    newDQRule(type = 'not_null') {
      return {
        type,
        column: '',
        severity: 'error',
        min_value: null,
        max_value: null,
        pattern: null,
        percentile: null,
        operator: null,
        column_b: null,
        lookup_query: null,
        expected_type: null,
        threshold: null,
        iqr_multiplier: null,
        fence_type: 'inner',
        distribution: 'normal',
        distribution_params: null,
        alpha: null,
        bins: null,
        expected_frequencies: [],
        expected_frequencies_raw: '',
        expected_proportion: null,
        condition: null,
        window: null,
      };
    },

    _hydrateDQRule(rule) {
      const next = { ...this.newDQRule(rule?.type || 'not_null'), ...(rule || {}) };
      next.expected_frequencies_raw = Array.isArray(next.expected_frequencies)
        ? next.expected_frequencies.join(', ')
        : '';
      return next;
    },

    _numberOrNull(value) {
      if (value === '' || value === null || value === undefined) return null;
      const num = Number(value);
      return Number.isFinite(num) ? num : null;
    },

    _serializeDQRule(rule) {
      const out = {
        ...rule,
        min_value: this._numberOrNull(rule.min_value),
        max_value: this._numberOrNull(rule.max_value),
        percentile: this._numberOrNull(rule.percentile),
        threshold: this._numberOrNull(rule.threshold),
        iqr_multiplier: this._numberOrNull(rule.iqr_multiplier),
        alpha: this._numberOrNull(rule.alpha),
        bins: this._numberOrNull(rule.bins),
        expected_proportion: this._numberOrNull(rule.expected_proportion),
        window: this._numberOrNull(rule.window),
      };
      if (typeof rule.expected_frequencies_raw === 'string') {
        out.expected_frequencies = rule.expected_frequencies_raw
          .split(',')
          .map(s => Number(s.trim()))
          .filter(n => Number.isFinite(n));
      }
      delete out.expected_frequencies_raw;
      Object.keys(out).forEach(key => {
        if (out[key] === '' || out[key] === undefined) out[key] = null;
      });
      if (!Array.isArray(out.expected_frequencies)) out.expected_frequencies = [];
      return out;
    },

    openEditJobModal(job) {
      this.jobModal = {
        name: job.name, description: job.description || '',
        job_type: job.job_type || 'reconciliation',
        query: job.query || '', key_columns_raw: (job.key_columns || ['id']).join(', '),
        exclude_columns_raw: (job.exclude_columns || []).join(', '),
        source_mode: job.params?.source_mode || (job.params?.source_file_path || job.params?.file_a_path ? 'files' : 'sql'),
        source_file_path: job.params?.source_file_path || job.params?.file_a_path || '',
        target_file_path: job.params?.target_file_path || job.params?.file_b_path || '',
        source_file_label: job.params?.source_file_label || job.params?.label_a || '',
        target_file_label: job.params?.target_file_label || job.params?.label_b || '',
        target_file_b64: job.params?.target_file_content_b64 || '',
        target_file_name: job.params?.target_file_name || '',
        target_source_mode: job.params?.target_file_content_b64 ? 'upload' : 'path',
        tags_raw: (job.tags || []).join(', '), enabled: job.enabled !== false,
        depends_on_raw: (job.depends_on || []).join(', '),
        rules: (job.rules || []).map(r => this._hydrateDQRule(r)),
        pass_rules: [...(job.pass_rules || [])],
        bo_report_id: job.params?.report_id || '',
        bo_page_id: job.params?.bo_report_id || '',
        bo_format: job.params?.format || 'xlsx',
        bo_parameters: (job.params?.bo_parameters || []).map(p => ({ ...p })),
        // Fields with colliding param keys (e.g. 'job_name' shared by automic_job/ds_job,
        // 'poll_interval_s'/'timeout_s' shared by bo_job/ds_job) must guard on job.job_type
        // to prevent one type's saved value silently leaking into another type's hidden field
        // if the user switches Job Type dropdown mid-edit without saving.
        automic_job_name: job.job_type === 'automic_job' ? (job.params?.job_name || '') : '',
        automic_run_id: job.params?.run_id || '',
        bo_job_object_id: job.params?.object_id || '',
        bo_job_schedule_params_raw: job.params?.schedule_params ? JSON.stringify(job.params.schedule_params) : '',
        bo_job_poll_interval_s: job.job_type === 'bo_job' ? (job.params?.poll_interval_s ?? '') : '',
        bo_job_timeout_s: job.job_type === 'bo_job' ? (job.params?.timeout_s ?? '') : '',
        ds_job_name: job.job_type === 'ds_job' ? (job.params?.job_name || '') : '',
        ds_job_repository: job.params?.repository || '',
        ds_job_params_raw: job.params?.job_params ? JSON.stringify(job.params.job_params) : '',
        ds_job_poll_interval_s: job.job_type === 'ds_job' ? (job.params?.poll_interval_s ?? '') : '',
        ds_job_timeout_s: job.job_type === 'ds_job' ? (job.params?.timeout_s ?? '') : '',
        api_source_endpoint: job.params?.source_api_endpoint || '',
        api_target_endpoint: job.params?.target_api_endpoint || '',
        dbt_manifest_path: job.params?.manifest_path || '',
        dbt_run_results_path: job.params?.run_results_path || '',
        pass_min_row_count: job.pass_condition?.min_row_count ?? '',
        pass_max_row_count: job.pass_condition?.max_row_count ?? '',
        pass_max_value_mismatches: job.pass_condition?.max_value_mismatches ?? '',
        pass_max_missing_in_target: job.pass_condition?.max_missing_in_target ?? '',
        pass_max_missing_in_source: job.pass_condition?.max_missing_in_source ?? '',
        pass_require_status: (job.pass_condition?.require_status || []).join(', '),
        pass_sql: job.pass_condition?.pass_sql || '',
        pass_sql_mode: job.pass_condition?.pass_sql_mode || 'rows_mean_pass',
        freshness_ts_col: job.params?.timestamp_column || '',
        freshness_max_hours: job.params?.max_age_hours ?? 24,
        profile_columns: (job.params?.columns || []).join(', '),
        profile_drift_pct: job.params?.drift_threshold_pct ?? 20,
        snapshot_environment: job.params?.environment || 'source',
        cja_source_job: job.params?.source_job || '',
        cja_source_metric: job.params?.source_metric || 'count',
        cja_source_col: job.params?.source_column || '',
        cja_target_job: job.params?.target_job || '',
        cja_target_metric: job.params?.target_metric || 'count',
        cja_target_col: job.params?.target_column || '',
        cja_tolerance: job.params?.tolerance ?? 0,
        cja_tolerance_type: job.params?.tolerance_type || 'absolute',
        previewConfigId: String(job.config_id || this.launchSettings.config_id || ''),
        previewLoading: false,
        previewResult: null,
        previewError: '',
        mf_strategy: job.params?.file_mapping?.strategy || 'explicit',
        mf_match_on_raw: (job.params?.file_mapping?.match_on || []).join(', '),
        mf_unmatched_policy: job.params?.file_mapping?.unmatched_policy || 'fail',
        mf_similarity_threshold: job.params?.file_mapping?.automated_mapping?.similarity_threshold ?? 0.7,
        mf_signal_filename: (job.params?.file_mapping?.automated_mapping?.signals || ['filename_tokens', 'column_signature', 'row_count_ratio']).includes('filename_tokens'),
        mf_signal_columns: (job.params?.file_mapping?.automated_mapping?.signals || ['filename_tokens', 'column_signature', 'row_count_ratio']).includes('column_signature'),
        mf_signal_rowcount: (job.params?.file_mapping?.automated_mapping?.signals || ['filename_tokens', 'column_signature', 'row_count_ratio']).includes('row_count_ratio'),
        mf_source_kind: job.params?.file_mapping?.source?.kind || 'local',
        mf_source_root: job.params?.file_mapping?.source?.root || '',
        mf_source_pattern: job.params?.file_mapping?.source?.pattern || '',
        mf_source_credentials_ref: job.params?.file_mapping?.source?.credentials_ref || '',
        mf_target_kind: job.params?.file_mapping?.target?.kind || 'local',
        mf_target_root: job.params?.file_mapping?.target?.root || '',
        mf_target_pattern: job.params?.file_mapping?.target?.pattern || '',
        mf_target_credentials_ref: job.params?.file_mapping?.target?.credentials_ref || '',
        mf_source_recursive: !!job.params?.file_mapping?.source?.recursive,
        mf_target_recursive: !!job.params?.file_mapping?.target?.recursive,
        mf_filters_raw: this._filtersToText(job.params?.file_mapping?.filters),
        ...this._profileToFormState(job.params?.comparison_profile),
        legacy_import: job.params?.legacy_import || null,
        cpPreviewLoading: false, cpPreviewResult: null, cpPreviewError: '', cpPreviewPair: 1,
        fw_location_kind: job.params?.location?.kind || 'local',
        fw_location_root: job.params?.location?.root || '',
        fw_location_pattern: job.params?.location?.pattern || '',
        fw_credentials_ref: job.params?.location?.credentials_ref || '',
        fw_content_match_text: job.params?.content_match?.text || '',
        fw_content_is_regex: job.params?.content_match?.is_regex || false,
        fw_poll_interval_seconds: job.params?.poll_interval_seconds ?? 30,
        fw_max_tries: job.params?.max_tries ?? '',
        fw_window_start: job.params?.window_start || '',
        fw_window_end: job.params?.window_end || '',
        ft_source_kind: job.params?.source?.kind || 'local',
        ft_source_root: job.params?.source?.root || '',
        ft_source_pattern: job.params?.source?.pattern || '',
        ft_source_credentials_ref: job.params?.source?.credentials_ref || '',
        ft_dest_kind: job.params?.destination?.kind || 'local',
        ft_dest_root: job.params?.destination?.root || '',
        ft_dest_credentials_ref: job.params?.destination?.credentials_ref || '',
        ft_on_exists: job.params?.on_exists || 'fail',
        ft_recursive: job.params?.recursive || false,
        ft_preserve_structure: job.params?.preserve_structure || false,
        cloud_params_raw: this.isCloudJobType(job.job_type) ? JSON.stringify(job.params || {}, null, 2) : '{}',
        mfPreviewLoading: false,
        mfPreviewResult: null,
        mfPreviewError: '',
      };
      this.showJobModalCompare = false;
      // Prior Test Compare results belong to whichever job produced them --
      // don't let a stale badge/link linger under a different job's identity.
      this.boCompareResult = null;
      this.mfCompareResult = null;
      this.fileCompareResult = null;
      this.jobModalEditing = true;
      this.validateJobResult = null;
      this.jobModalValidation = { sql: '', keyColumns: '', dependencies: '' };
      this.jobModalTab = 'basic';
      this.showJobModal = true;
    },

    async previewJobQuery() {
      const query = this.jobModal.query?.trim();
      const configId = this.jobModal.previewConfigId;
      if (!query || !configId) {
        this.jobModal.previewError = !configId ? 'Select a config to preview against.' : 'Enter a query first.';
        return;
      }
      this.jobModal.previewLoading = true;
      this.jobModal.previewResult = null;
      this.jobModal.previewError = '';
      try {
        const resp = await fetch(`/api/configs/${configId}/preview-query`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${this.storedToken}` },
          body: JSON.stringify({ query, limit: 50 }),
        });
        if (!resp.ok) {
          const err = await resp.json().catch(() => ({}));
          this.jobModal.previewError = err.detail || `Error ${resp.status}`;
        } else {
          this.jobModal.previewResult = await resp.json();
        }
      } catch (e) {
        this.jobModal.previewError = e.message || 'Network error';
      } finally {
        this.jobModal.previewLoading = false;
      }
    },

    _buildFileMappingConfig(m) {
      const match_on = m.mf_match_on_raw.split(',').map(s => s.trim()).filter(Boolean);
      const config = {
        strategy: m.mf_strategy,
        unmatched_policy: m.mf_unmatched_policy,
        source: { kind: m.mf_source_kind, root: m.mf_source_root, pattern: m.mf_source_pattern },
        target: { kind: m.mf_target_kind, root: m.mf_target_root, pattern: m.mf_target_pattern },
      };
      if (m.mf_strategy === 'explicit') config.match_on = match_on;
      if (m.mf_strategy === 'automated') {
        const signals = [];
        if (m.mf_signal_filename) signals.push('filename_tokens');
        if (m.mf_signal_columns) signals.push('column_signature');
        if (m.mf_signal_rowcount) signals.push('row_count_ratio');
        const parsedThreshold = Number(m.mf_similarity_threshold);
        config.automated_mapping = {
          // Number(...) || 0.7 would silently turn an explicit 0 into 0.7
          // (JS falsy coercion) even though the backend allows 0.0 as a
          // valid (if degenerate, "match everything") threshold.
          similarity_threshold: Number.isFinite(parsedThreshold) && m.mf_similarity_threshold !== '' ? parsedThreshold : 0.7,
          signals,
        };
      }
      if (m.mf_source_kind !== 'local' && m.mf_source_credentials_ref) config.source.credentials_ref = m.mf_source_credentials_ref;
      if (m.mf_target_kind !== 'local' && m.mf_target_credentials_ref) config.target.credentials_ref = m.mf_target_credentials_ref;
      if (m.mf_source_recursive) config.source.recursive = true;
      if (m.mf_target_recursive) config.target.recursive = true;
      const filters = this._parseFilters(m.mf_filters_raw);
      if (Object.keys(filters).length) config.filters = filters;
      return config;
    },

    async previewFileMapping() {
      const m = this.jobModal;
      m.mfPreviewLoading = true;
      m.mfPreviewResult = null;
      m.mfPreviewError = '';
      try {
        const fileMapping = this._buildFileMappingConfig(m);
        m.mfPreviewResult = await api('POST', '/api/jobs/preview-file-mapping', { file_mapping: fileMapping });
      } catch (e) {
        m.mfPreviewError = e.message || 'Preview failed';
      } finally {
        m.mfPreviewLoading = false;
      }
    },

    _intOr(value, fallback) {
      const n = parseInt(value, 10);
      return Number.isFinite(n) ? n : fallback;
    },

    _parseFilters(raw) {
      const filters = {};
      for (const line of String(raw || '').split('\n')) {
        const idx = line.indexOf('=');
        if (idx < 1) continue;
        const token = line.slice(0, idx).trim();
        const value = line.slice(idx + 1).trim();
        if (token && value) filters[token] = value;
      }
      return filters;
    },

    _filtersToText(filters) {
      return Object.entries(filters || {}).map(([token, value]) => `${token}=${value}`).join('\n');
    },

    _profileToFormState(profile) {
      const p = profile || null;
      const header = p ? (p.header_row === undefined ? 'auto' : p.header_row) : 'auto';
      const dm = p?.default_matcher || null;
      return {
        cp_enabled: !!p,
        cp_header_row: header === 'auto' ? 'auto' : (header === null ? 'none' : 'skip'),
        cp_header_skip: typeof header === 'number' ? header : 1,
        cp_read_as_text: !!p?.read_as_text,
        cp_default_type: dm ? dm.type : 'none',
        cp_default_digits: dm?.digits ?? 3,
        cp_info_raw: (p?.info_columns || []).join(', '),
        cp_matchers: Object.entries(p?.matchers || {}).map(([column, mt]) => ({
          column, type: mt.type, digits: mt.digits ?? 3, start: mt.start ?? 0, end: mt.end ?? 10,
        })),
      };
    },

    _buildComparisonProfile(m) {
      if (!m.cp_enabled) return null;
      const list = (raw) => String(raw || '').split(/[\n,]/).map(s => s.trim()).filter(Boolean);
      let header_row = 'auto';
      if (m.cp_header_row === 'none') header_row = null;
      else if (m.cp_header_row === 'skip') header_row = Math.max(0, this._intOr(m.cp_header_skip, 1));
      const profile = {
        header_row,
        read_as_text: !!m.cp_read_as_text,
        matchers: {},
        info_columns: list(m.cp_info_raw),
      };
      if (m.cp_default_type === 'same') profile.default_matcher = { type: 'same', digits: this._intOr(m.cp_default_digits, 3) };
      else if (m.cp_default_type === 'equals') profile.default_matcher = { type: 'equals' };
      for (const row of m.cp_matchers || []) {
        const column = String(row.column || '').trim();
        if (!column) continue;
        if (row.type === 'same') profile.matchers[column] = { type: 'same', digits: this._intOr(row.digits, 3) };
        else if (row.type === 'substring') {
          profile.matchers[column] = { type: 'substring', start: this._intOr(row.start, 0), end: this._intOr(row.end, 10) };
        } else profile.matchers[column] = { type: 'equals' };
      }
      return profile;
    },

    addProfileMatcher() {
      this.jobModal.cp_matchers.push({ column: '', type: 'equals', digits: 3, start: 0, end: 10 });
    },

    removeProfileMatcher(index) {
      this.jobModal.cp_matchers.splice(index, 1);
    },

    async previewComparison() {
      const m = this.jobModal;
      const split = (raw) => String(raw || '').split(',').map(s => s.trim()).filter(Boolean);
      m.cpPreviewLoading = true;
      m.cpPreviewResult = null;
      m.cpPreviewError = '';
      try {
        m.cpPreviewResult = await api('POST', '/api/jobs/preview-comparison', {
          file_mapping: this._buildFileMappingConfig(m),
          key_columns: split(m.key_columns_raw),
          exclude_columns: split(m.exclude_columns_raw),
          comparison_profile: this._buildComparisonProfile(m),
          pair_index: Math.max(0, this._intOr(m.cpPreviewPair, 1) - 1),
          max_samples: 20,
        });
      } catch (e) {
        m.cpPreviewError = e.message || 'Dry run failed';
      } finally {
        m.cpPreviewLoading = false;
      }
    },

    handleJobTargetFileUpload(event) {
      const file = event.target.files[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = (e) => {
        const bytes = new Uint8Array(e.target.result);
        let binary = '';
        for (let i = 0; i < bytes.length; i += 8192) {
          binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
        }
        this.jobModal.target_file_b64 = btoa(binary);
        this.jobModal.target_file_name = file.name;
      };
      reader.readAsArrayBuffer(file);
    },

    addDQRule() {
      this.jobModal.rules.push(this.newDQRule());
    },

    removeDQRule(idx) {
      this.jobModal.rules.splice(idx, 1);
    },

    _buildBoParameters(m) {
      return (m.bo_parameters || []).map(p => ({
        id: Number(p.id) || 0,
        type: p.type,
        value: String(p.value ?? ''),
      }));
    },

    // Prompts apply to any job that pulls a report live from BO — the bo_report
    // job type and a bo_live-sourced reconciliation.
    boPromptsApplicable(m) {
      const job = m || this.jobModal || {};
      return job.job_type === 'bo_report'
        || (job.job_type === 'reconciliation' && job.source_mode === 'bo_live');
    },

    // Pull the document's real prompt ids/types/defaults from BO, the same
    // endpoint the Adaptors tab uses, instead of hand-typing numeric ids.
    async loadBoParametersFromDocument() {
      const m = this.jobModal;
      const configId = m.previewConfigId || this.launchSettings.config_id;
      if (!configId || !m.bo_report_id) {
        this.toast('warn', 'Cannot load prompts', 'Select a config and enter the BO Document ID first');
        return;
      }
      try {
        const params = await api('GET',
          `/api/adapters/sap-bo/documents/${encodeURIComponent(m.bo_report_id)}/parameters?config_id=${configId}`);
        const existing = new Map((m.bo_parameters || []).map(p => [Number(p.id), p]));
        m.bo_parameters = (params || []).map(p => ({
          id: p.id,
          name: p.name || '',
          type: p.type || 'String',
          // Keep an answer the user already typed for this prompt id.
          value: existing.get(Number(p.id))?.value
            || p.default
            || (p.type === 'DateTime' ? this._todayIsoDate() : ''),
        }));
        this.toast('success', 'Prompts loaded', `${m.bo_parameters.length} parameter(s) from BO`);
      } catch (e) {
        this.toast('error', 'Load prompts failed', e.message);
      }
    },

    _todayIsoDate() {
      const d = new Date();
      return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
    },

    addBoParameter() {
      // Match the interactive download default: a DateTime prompt pre-fills
      // today's local date (ISO YYYY-MM-DD for the date picker), editable.
      this.jobModal.bo_parameters.push({ id: 0, type: 'DateTime', value: this._todayIsoDate() });
    },

    removeBoParameter(idx) {
      this.jobModal.bo_parameters.splice(idx, 1);
    },

    async validateJob() {
      const m = this.jobModal;
      if (!m.name || !this.jobModalEditing) return;
      this.validateJobLoading = true;
      this.validateJobResult = null;
      try {
        const s = this.launchSettings;
        this.validateJobResult = await api('POST', `/api/jobs/${encodeURIComponent(m.name)}/validate`, {
          source_env: s.source_env,
          target_env: s.target_env,
          config_data: {},
        });
      } catch (e) {
        this.validateJobResult = { source_ok: false, target_ok: false, errors: [e.message] };
      } finally {
        this.validateJobLoading = false;
      }
    },

    _buildJobRequestBody(m) {
      const params = {};
      if (this.isCloudJobType(m.job_type)) {
        let parsed = null;
        try { parsed = JSON.parse(m.cloud_params_raw); } catch (e) { /* reported below */ }
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          throw new Error('Parameters must be a valid JSON object');
        }
        Object.assign(params, parsed);
      }
      const fileCapableJob = ['reconciliation', 'freshness', 'profile', 'schema_snapshot'].includes(m.job_type);
      const usesFileSource = fileCapableJob && m.source_mode === 'files';
      if (usesFileSource) {
        params.source_mode = 'files';
        if (m.source_file_path) params.source_file_path = m.source_file_path;
        if (m.source_file_label) params.source_file_label = m.source_file_label;
        if (m.job_type === 'reconciliation') {
          if (m.target_file_path) params.target_file_path = m.target_file_path;
          if (m.target_file_label) params.target_file_label = m.target_file_label;
        }
      }
      const usesMultiFile = m.job_type === 'reconciliation' && m.source_mode === 'multi_file';
      if (usesMultiFile) {
        params.source_mode = 'multi_file';
        params.file_mapping = this._buildFileMappingConfig(m);
        const profile = this._buildComparisonProfile(m);
        if (profile) params.comparison_profile = profile;
        if (m.legacy_import) params.legacy_import = m.legacy_import;
      }
      const usesBoLive = m.job_type === 'reconciliation' && m.source_mode === 'bo_live';
      if (usesBoLive) {
        params.source_mode = 'bo_live';
        if (m.bo_report_id) params.report_id = m.bo_report_id;
        if (m.bo_page_id) params.bo_report_id = m.bo_page_id;
        params.format = m.bo_format || 'xlsx';
        // _build_case_bo_live_recon answers these before pulling the report, exactly
        // as the bo_report path does. Omitting them meant a bo_live recon always
        // exported whatever prompt answers the document last held.
        params.bo_parameters = this._buildBoParameters(m);
        if (m.target_source_mode === 'upload' && m.target_file_b64) {
          params.target_file_content_b64 = m.target_file_b64;
          if (m.target_file_name) params.target_file_name = m.target_file_name;
        } else if (m.target_file_path) {
          params.target_file_path = m.target_file_path;
        }
        if (m.target_file_label) params.target_file_label = m.target_file_label;
      }
      if (m.job_type === 'automic_job') {
        if (m.automic_job_name) params.job_name = m.automic_job_name;
        if (m.automic_run_id) params.run_id = m.automic_run_id;
      }
      if (m.job_type === 'bo_job') {
        params.object_id = m.bo_job_object_id;
        if (m.bo_job_schedule_params_raw) {
          try {
            params.schedule_params = JSON.parse(m.bo_job_schedule_params_raw);
          } catch (e) {
            throw new Error('Schedule Params must be valid JSON');
          }
        }
        if (m.bo_job_poll_interval_s !== '') params.poll_interval_s = Number(m.bo_job_poll_interval_s) || 5;
        if (m.bo_job_timeout_s !== '') params.timeout_s = Number(m.bo_job_timeout_s) || 600;
      }
      if (m.job_type === 'ds_job') {
        params.job_name = m.ds_job_name;
        if (m.ds_job_repository) params.repository = m.ds_job_repository;
        if (m.ds_job_params_raw) {
          try {
            params.job_params = JSON.parse(m.ds_job_params_raw);
          } catch (e) {
            throw new Error('Job Params must be valid JSON');
          }
        }
        if (m.ds_job_poll_interval_s !== '') params.poll_interval_s = Number(m.ds_job_poll_interval_s) || 5;
        if (m.ds_job_timeout_s !== '') params.timeout_s = Number(m.ds_job_timeout_s) || 600;
      }
      if (m.job_type === 'api_reconciliation') {
        params.source_api_endpoint = m.api_source_endpoint;
        if (m.api_target_endpoint) params.target_api_endpoint = m.api_target_endpoint;
      }
      if (m.job_type === 'bo_report') {
        if (m.bo_report_id) params.report_id = m.bo_report_id;
        if (m.bo_page_id) params.bo_report_id = m.bo_page_id;
        params.format = m.bo_format || 'xlsx';
        params.bo_parameters = this._buildBoParameters(m);
      }
      if (m.job_type === 'dbt_artifact') {
        if (m.dbt_manifest_path) params.manifest_path = m.dbt_manifest_path;
        if (m.dbt_run_results_path) params.run_results_path = m.dbt_run_results_path;
      }
      if (m.job_type === 'freshness') {
        if (m.freshness_ts_col) params.timestamp_column = m.freshness_ts_col;
        params.max_age_hours = Number(m.freshness_max_hours) || 24;
      }
      if (m.job_type === 'profile') {
        const cols = m.profile_columns.split(',').map(s => s.trim()).filter(Boolean);
        if (cols.length) params.columns = cols;
        params.drift_threshold_pct = Number(m.profile_drift_pct) || 20;
      }
      if (m.job_type === 'schema_snapshot') {
        params.environment = m.snapshot_environment || 'source';
      }
      if (m.job_type === 'cross_job_assertion') {
        params.source_job = m.cja_source_job;
        params.source_metric = m.cja_source_metric || 'count';
        if (m.cja_source_col) params.source_column = m.cja_source_col;
        params.target_job = m.cja_target_job;
        params.target_metric = m.cja_target_metric || 'count';
        if (m.cja_target_col) params.target_column = m.cja_target_col;
        params.tolerance = Number(m.cja_tolerance) || 0;
        params.tolerance_type = m.cja_tolerance_type || 'absolute';
      }
      if (m.job_type === 'file_watcher') {
        params.location = {
          kind: m.fw_location_kind || 'local',
          root: m.fw_location_root,
          pattern: m.fw_location_pattern,
        };
        if (m.fw_location_kind !== 'local' && m.fw_credentials_ref) {
          params.location.credentials_ref = m.fw_credentials_ref;
        }
        if (m.fw_content_match_text) {
          params.content_match = { text: m.fw_content_match_text, is_regex: Boolean(m.fw_content_is_regex) };
        }
        if (m.fw_poll_interval_seconds !== '') params.poll_interval_seconds = Number(m.fw_poll_interval_seconds);
        if (m.fw_max_tries !== '') params.max_tries = Number(m.fw_max_tries);
        if (m.fw_window_start) params.window_start = m.fw_window_start;
        if (m.fw_window_end) params.window_end = m.fw_window_end;
      }
      if (m.job_type === 'file_transfer') {
        params.source = {
          kind: m.ft_source_kind || 'local',
          root: m.ft_source_root,
          pattern: m.ft_source_pattern,
        };
        if (m.ft_source_kind !== 'local' && m.ft_source_credentials_ref) {
          params.source.credentials_ref = m.ft_source_credentials_ref;
        }
        params.destination = { kind: m.ft_dest_kind || 'local', root: m.ft_dest_root };
        if (m.ft_dest_kind !== 'local' && m.ft_dest_credentials_ref) {
          params.destination.credentials_ref = m.ft_dest_credentials_ref;
        }
        params.on_exists = m.ft_on_exists || 'fail';
        params.recursive = Boolean(m.ft_recursive);
        params.preserve_structure = Boolean(m.ft_recursive && m.ft_preserve_structure);
      }
      const keyColumns = ['reconciliation', 'bo_report', 'api_reconciliation'].includes(m.job_type)
        ? m.key_columns_raw.split(',').map(s => s.trim()).filter(Boolean)
        : [];
      const excludeColumns = ['reconciliation', 'bo_report', 'api_reconciliation'].includes(m.job_type)
        ? (m.exclude_columns_raw || '').split(',').map(s => s.trim()).filter(Boolean)
        : [];
      const pc = {};
      if (m.pass_min_row_count !== '') pc.min_row_count = Number(m.pass_min_row_count);
      if (m.pass_max_row_count !== '') pc.max_row_count = Number(m.pass_max_row_count);
      if (m.pass_max_value_mismatches !== '') pc.max_value_mismatches = Number(m.pass_max_value_mismatches);
      if (m.pass_max_missing_in_target !== '') pc.max_missing_in_target = Number(m.pass_max_missing_in_target);
      if (m.pass_max_missing_in_source !== '') pc.max_missing_in_source = Number(m.pass_max_missing_in_source);
      if (m.pass_require_status) pc.require_status = m.pass_require_status.split(',').map(s => s.trim()).filter(Boolean);
      if (m.pass_sql?.trim()) { pc.pass_sql = m.pass_sql.trim(); pc.pass_sql_mode = m.pass_sql_mode; }
      return {
        name: m.name, description: m.description,
        job_type: m.job_type,
        query: ['reconciliation', 'freshness', 'profile', 'schema_snapshot'].includes(m.job_type) && !usesFileSource && !usesBoLive && !usesMultiFile ? m.query : '',
        key_columns: keyColumns,
        exclude_columns: excludeColumns,
        tags: m.tags_raw.split(',').map(s => s.trim()).filter(Boolean),
        enabled: m.enabled,
        depends_on: m.depends_on_raw.split(',').map(s => s.trim()).filter(Boolean),
        rules: (m.rules || []).filter(r => r.type).map(r => this._serializeDQRule(r)),
        params,
        pass_condition: Object.keys(pc).length ? pc : null,
        pass_rules: this.jobTakesPassRules(m.job_type) ? (m.pass_rules || []) : [],
      };
    },

    async validateJobDefinition() {
      this.validateDefinitionLoading = true;
      this.validateDefinitionResult = null;
      try {
        const body = this._buildJobRequestBody(this.jobModal);
        this.validateDefinitionResult = await api('POST', '/api/jobs/validate', body);
        if (this.validateDefinitionResult.ok) {
          this.toast('success', 'Job definition valid', this.jobModal.name || 'Untitled job');
        } else {
          const first = this.validateDefinitionResult.issues?.[0];
          this.toast('error', 'Job validation failed', first ? `${first.field}: ${first.message}` : 'Fix validation issues');
        }
        return this.validateDefinitionResult;
      } catch (e) {
        this.validateDefinitionResult = { ok: false, issues: [{ field: 'request', message: e.message, severity: 'error' }] };
        this.toast('error', 'Validation failed', e.message);
        return this.validateDefinitionResult;
      } finally {
        this.validateDefinitionLoading = false;
      }
    },

    async saveJob() {
      const m = this.jobModal;
      const validation = await this.validateJobDefinition();
      if (!validation?.ok) return;
      const body = this._buildJobRequestBody(m);
      try {
        let savedJob;
        if (this.jobModalEditing) {
          savedJob = await api('PUT', `/api/jobs/${encodeURIComponent(m.name)}`, body);
        } else {
          savedJob = await api('POST', '/api/jobs', body);
          this.jobSearchQuery = '';
        }
        this._upsertJobInList(savedJob);
        const refreshed = await this.loadJobs();
        if (!refreshed) this._upsertJobInList(savedJob);
        this.showJobModal = false;
        this.toast('success', this.jobModalEditing ? 'Job updated' : 'Job created', m.name);
      } catch (e) {
        this.toast('error', 'Save failed', e.message);
      }
    },

    canSaveJob() {
      const m = this.jobModal;
      if (!m?.name) return false;
      const hasKeys = Boolean(m.key_columns_raw?.split(',').map(s => s.trim()).filter(Boolean).length);
      if (m.job_type === 'reconciliation') {
        if (m.source_mode === 'files') {
          // key_columns is optional for file-backed jobs: the backend infers a
          // shared ID column, or falls back to positional row matching.
          return Boolean(m.source_file_path && m.target_file_path);
        }
        if (m.source_mode === 'bo_live') {
          const hasTarget = m.target_source_mode === 'upload'
            ? Boolean(m.target_file_b64)
            : Boolean(m.target_file_path);
          return Boolean(m.bo_report_id && m.bo_page_id && hasTarget);
        }
        if (m.source_mode === 'multi_file') {
          // Mirrors the backend's FileMappingSpec.from_params() (api/schemas.py's
          // validate_reconciliation_contract): source/target each need a root + pattern.
          // key_columns stays optional here too, same as 'files' mode above.
          return Boolean(m.mf_source_root && m.mf_source_pattern && m.mf_target_root && m.mf_target_pattern);
        }
        return Boolean(m.query?.trim() && hasKeys);
      }
      if (m.job_type === 'bo_report') return Boolean(m.bo_report_id && m.bo_page_id);
      if (m.job_type === 'bo_job') return Boolean(m.bo_job_object_id);
      if (m.job_type === 'ds_job') return Boolean(m.ds_job_name);
      if (m.job_type === 'automic_job') return Boolean(m.automic_job_name || m.automic_run_id);
      if (m.job_type === 'api_reconciliation') {
        return Boolean(
          m.api_source_endpoint &&
          m.key_columns_raw?.split(',').map(s => s.trim()).filter(Boolean).length
        );
      }
      if (m.job_type === 'dbt_artifact') return Boolean(m.dbt_run_results_path);
      if (m.job_type === 'freshness') {
        return Boolean((m.source_mode === 'files' ? m.source_file_path : m.query?.trim()) && m.freshness_ts_col);
      }
      if (m.job_type === 'profile') return Boolean(m.source_mode === 'files' ? m.source_file_path : m.query?.trim());
      if (m.job_type === 'schema_snapshot') return Boolean(m.source_mode === 'files' ? m.source_file_path : m.query?.trim());
      if (m.job_type === 'cross_job_assertion') return Boolean(m.cja_source_job && m.cja_target_job);
      if (m.job_type === 'file_watcher') {
        const hasBound = Boolean(m.fw_max_tries !== '' || m.fw_window_end);
        const hasCreds = m.fw_location_kind === 'local' || Boolean(m.fw_credentials_ref);
        return Boolean(m.fw_location_root && m.fw_location_pattern && hasCreds && hasBound);
      }
      if (m.job_type === 'file_transfer') {
        const sourceOk = Boolean(m.ft_source_root?.trim() && m.ft_source_pattern?.trim())
          && (m.ft_source_kind === 'local' || Boolean(m.ft_source_credentials_ref));
        const destOk = Boolean(m.ft_dest_root?.trim())
          && (m.ft_dest_kind === 'local' || Boolean(m.ft_dest_credentials_ref));
        return sourceOk && destOk;
      }
      return true;
    },

    async deleteJob(name) {
      if (!confirm(`Delete job "${name}"?`)) return;
      try {
        await api('DELETE', `/api/jobs/${encodeURIComponent(name)}`);
        this.jobs = this.jobs.filter(j => j.name !== name);
        this.selectedJobs = this.selectedJobs.filter(n => n !== name);
        this.toast('success', 'Job deleted', name);
      } catch (e) {
        this.toast('error', 'Delete failed', e.message);
      }
    },

    async checkJobGate(name) {
      try {
        const verdict = await api('POST', `/api/gates/${encodeURIComponent(name)}/evaluate`);
        this.jobGateVerdicts = { ...this.jobGateVerdicts, [name]: verdict };
        if (verdict.verdict === 'PROMOTE') {
          this.toast('success', 'PROMOTE', name);
        } else {
          this.toast('error', 'HOLD', verdict.reasons.join('; ') || name);
        }
      } catch (e) {
        this.toast('error', 'Gate check failed', e.message);
      }
    },

    _runSettingsPayload() {
      const s = this.launchSettings;
      return {
        max_workers: Number(s.max_workers),
        max_duration_seconds: Number(s.max_duration_seconds),
        float_tolerance: s.float_tolerance,
        schema_mismatch_policy: s.schema_mismatch_policy,
        null_equals_null: Boolean(s.null_equals_null),
        chunk_size: Number(s.chunk_size),
        use_hash_precheck: Boolean(s.use_hash_precheck),
        comparison_backend: s.comparison_backend,
        reconciliation_strategy: s.reconciliation_strategy || 'in_memory',
        stream_batch_size: Number(s.stream_batch_size) || 100000,
        duckdb_memory_limit: (s.duckdb_memory_limit || '').trim(),
        auto_stream_rows: [null, undefined, ''].includes(s.auto_stream_rows) ? 1000000 : Number(s.auto_stream_rows),
        pushdown_buckets: Number(s.pushdown_buckets) || 16384,
        run_profile: s.run_profile || 'full',
        shadow_sample_frac: Number(s.shadow_sample_frac) || 0.02,
        mismatch_row_limit: Number(s.mismatch_row_limit) || 1000,
        health_check: Boolean(s.health_check),
        metrics_enabled: Boolean(s.metrics_enabled),
        use_live_connections: Boolean(s.use_live_connections),
        notes: s.notes,
        max_retries: Number(s.max_retries) || 0,
        retry_delay_seconds: Number(s.retry_delay_seconds) || 30,
      };
    },

    getStepCfg(name) {
      if (!this.stepSettings[name]) {
        this.stepSettings[name] = {
          hold_after: false, wait_seconds: 0,
          require_status: '', max_mismatch_count: '',
          min_row_count: '', max_row_count: '',
          max_value_mismatches: '', max_missing_in_target: '', max_missing_in_source: '',
        };
      }
      return this.stepSettings[name];
    },

    _buildJobSequence() {
      return this.selectedJobs.map(name => {
        const s = this.stepSettings[name] || {};
        const step = { job_name: name };
        if (s.hold_after) step.hold_after = true;
        if (Number(s.wait_seconds) > 0) step.wait_seconds = Number(s.wait_seconds);
        const hasCondition = s.require_status
          || (s.max_mismatch_count !== '' && s.max_mismatch_count != null)
          || (s.min_row_count !== '' && s.min_row_count != null)
          || (s.max_row_count !== '' && s.max_row_count != null)
          || (s.max_value_mismatches !== '' && s.max_value_mismatches != null)
          || (s.max_missing_in_target !== '' && s.max_missing_in_target != null)
          || (s.max_missing_in_source !== '' && s.max_missing_in_source != null);
        if (hasCondition) {
          step.condition = {};
          if (s.require_status) step.condition.require_status = s.require_status.split(',').map(x => x.trim()).filter(Boolean);
          if (s.max_mismatch_count !== '' && s.max_mismatch_count != null) step.condition.max_mismatch_count = Number(s.max_mismatch_count);
          if (s.min_row_count !== '' && s.min_row_count != null) step.condition.min_row_count = Number(s.min_row_count);
          if (s.max_row_count !== '' && s.max_row_count != null) step.condition.max_row_count = Number(s.max_row_count);
          if (s.max_value_mismatches !== '' && s.max_value_mismatches != null) step.condition.max_value_mismatches = Number(s.max_value_mismatches);
          if (s.max_missing_in_target !== '' && s.max_missing_in_target != null) step.condition.max_missing_in_target = Number(s.max_missing_in_target);
          if (s.max_missing_in_source !== '' && s.max_missing_in_source != null) step.condition.max_missing_in_source = Number(s.max_missing_in_source);
        }
        return step;
      });
    },

    launchConfigConnections() {
      const cfg = this.configs.find(c => String(c.id) === String(this.launchSettings.config_id));
      if (!cfg || !cfg.config_data || !cfg.config_data.connections) return [];
      return Object.keys(cfg.config_data.connections);
    },

    configApiEndpointNames(configId) {
      const cfg = this.configs.find(c => String(c.id) === String(configId));
      if (!cfg || !cfg.config_data || !cfg.config_data.api_endpoints) return [];
      return Object.keys(cfg.config_data.api_endpoints);
    },

    async runTests() {
      if (!this.selectedJobs.length) return;
      this.isLaunching = true;
      try {
        const cfg = this.launchSettings.config_id
          ? this.configs.find(c => String(c.id) === String(this.launchSettings.config_id))
          : null;
        const run = await api('POST', '/api/runs', {
          source_env: this.launchSettings.source_env,
          target_env: this.launchSettings.target_env,
          job_sequence: this._buildJobSequence(),
          config_id: cfg ? cfg.id : null,
          run_settings: this._runSettingsPayload(),
          config_data: cfg ? cfg.config_data : {},
          source_connection: this.launchSettings.source_connection || null,
          target_connection: this.launchSettings.target_connection || null,
        });
        this.activeRuns.unshift(run);
        this.startRunStream(run);
        this.selectedJobs = [];
        this.stepSettings = {};
        this.stepSettingsOpen = {};
        this.currentView = 'monitor';
        this.toast('success', 'Run started', `ID: ${run.run_id.substring(0,8)}…`);
      } catch (e) {
        this.toast('error', 'Launch failed', e.message);
      } finally {
        this.isLaunching = false;
      }
    },

    // ===========================================================
    // SCHEDULES
    // ===========================================================
    async loadSchedules() {
      // Don't swallow the error: an empty `schedules` renders identically
      // whether none exist or the request 401'd/500'd, which sends the user
      // off creating things that already exist. Keep the message.
      this.schedulesError = '';
      try {
        this.schedules = await api('GET', '/api/schedules');
      } catch (e) {
        this.schedulesError = e.message || 'Unable to load schedules';
      }
      await this.loadSchedulerStats();
    },

    async loadSchedulerStats() {
      this.schedulerStatsLoading = true;
      this.schedulerStatsError = '';
      try {
        this.schedulerStats = await api('GET', '/api/schedules/stats?days=30');
      } catch (e) {
        this.schedulerStatsError = e.message || 'Unable to load scheduler statistics';
      } finally {
        this.schedulerStatsLoading = false;
      }
    },

    formatSchedulerPercent(value) {
      return value === null || value === undefined ? 'n/a' : `${Number(value).toFixed(2)}%`;
    },

    formatSchedulerDuration(value) {
      if (value === null || value === undefined) return 'n/a';
      if (value < 60) return `${Number(value).toFixed(1)}s`;
      return `${(Number(value) / 60).toFixed(1)}m`;
    },

    formatDateTime(value) {
      return this.fmtDate(value);
    },

    schedulerStateLabel() {
      const scheduler = this.schedulerStats?.scheduler;
      if (!scheduler) return 'Loading';
      if (!scheduler.available) return 'Unavailable';
      return scheduler.running ? 'Running' : 'Stopped';
    },

    openNewScheduleModal() {
      this.scheduleModal = {
        name: '', cron_expr: '0 6 * * *',
        source_env: 'dev', target_env: 'prod',
        selection_id: this.jobSelections[0]?.id || '',
        enabled: true,
        repeat_enabled: false,
        batch_variable_name: '',
        batch_start_value: new Date().toISOString().slice(0, 10),
        batch_step_days: 1,
        batch_max_firings: 5,
        batch_weekend_policy: 'skip',
      };
      this.scheduleTargetMode = 'selection';
      this.scheduleSequenceRef = { sequence_id: null, sequence_version: null };
      this.scheduleModalEditing = false;
      this.showScheduleModal = true;
    },

    openEditScheduleModal(sched) {
      this.scheduleModal = {
        id: sched.id,
        name: sched.name,
        cron_expr: sched.cron_expr,
        source_env: sched.source_env,
        target_env: sched.target_env,
        selection_id: sched.selection_id,
        selection_version: sched.selection_version,
        enabled: sched.enabled,
        repeat_enabled: Boolean(sched.batch_variable_name),
        batch_variable_name: sched.batch_variable_name || '',
        batch_start_value: sched.batch_start_value || new Date().toISOString().slice(0, 10),
        batch_step_days: sched.batch_step_days || 1,
        batch_max_firings: sched.batch_max_firings || 5,
        batch_weekend_policy: sched.batch_weekend_policy || 'skip',
      };
      if (sched.sequence_id) {
        this.scheduleTargetMode = 'sequence';
        this.scheduleSequenceRef = {
          sequence_id: sched.sequence_id,
          sequence_version: sched.sequence_version,
        };
      } else {
        this.scheduleTargetMode = 'selection';
        this.scheduleSequenceRef = { sequence_id: null, sequence_version: null };
      }
      this.scheduleModalEditing = true;
      this.showScheduleModal = true;
    },

    async saveSchedule() {
      const m = this.scheduleModal;
      const body = {
        name: m.name,
        cron_expr: m.cron_expr,
        source_env: m.source_env,
        target_env: m.target_env || '',
        enabled: m.enabled,
      };
      if (this.scheduleTargetMode === 'sequence') {
        body.sequence_id = Number(this.scheduleSequenceRef.sequence_id);
        body.sequence_version = this.scheduleSequenceRef.sequence_version
          ? Number(this.scheduleSequenceRef.sequence_version)
          : null;
      } else {
        body.selection_id = Number(m.selection_id);
        body.selection_version = m.selection_version || null;
      }
      if (m.repeat_enabled) {
        body.batch_variable_name = m.batch_variable_name;
        body.batch_start_value = m.batch_start_value;
        body.batch_step_days = Number(m.batch_step_days || 1);
        body.batch_max_firings = Number(m.batch_max_firings || 1);
        body.batch_weekend_policy = m.batch_weekend_policy || 'skip';
      }
      try {
        if (this.scheduleModalEditing) {
          await api('PUT', `/api/schedules/${m.id}`, body);
        } else {
          await api('POST', '/api/schedules', body);
        }
        await this.loadSchedules();
        this.showScheduleModal = false;
        this.toast('success', this.scheduleModalEditing ? 'Schedule updated' : 'Schedule created', m.name);
      } catch (e) {
        this.toast('error', 'Save failed', e.message);
      }
    },

    async deleteSchedule(id) {
      if (!confirm('Delete this schedule?')) return;
      try {
        await api('DELETE', `/api/schedules/${id}`);
        await this.loadSchedules();
        this.toast('success', 'Schedule deleted');
      } catch (e) {
        this.toast('error', 'Delete failed', e.message);
      }
    },

    async runScheduleNow(id) {
      try {
        await api('POST', `/api/schedules/${id}/run-now`);
        this.toast('success', 'Run triggered');
        setTimeout(() => { this.loadRuns(); this.loadSchedulerStats(); }, 1000);
      } catch (e) {
        this.toast('error', 'Trigger failed', e.message);
      }
    },

    // ===========================================================
    // JOB SELECTIONS
    // ===========================================================
    async loadAvailableSequences() {
      try {
        this.availableSequences = await api('GET', '/api/sequences');
      } catch { this.availableSequences = []; }
    },

    sequenceVersionOptions(sequenceId) {
      const seq = this.availableSequences.find((s) => s.id === Number(sequenceId));
      if (!seq) return [];
      return Array.from({ length: seq.latest_version }, (_, i) => i + 1).reverse();
    },

    filteredJobSelections() {
      const query = this.jobSelectionSearchQuery.trim().toLowerCase();
      if (!query) return this.jobSelections;
      return this.jobSelections.filter((selection) => selection.name.toLowerCase().includes(query));
    },

    async loadJobSelections() {
      // Same reasoning as loadSchedules(): a failed fetch must not be
      // indistinguishable from "you have no job selections yet" — that empty
      // state is what the New Schedule modal keys its guidance off.
      this.jobSelectionsError = '';
      try {
        this.jobSelections = await api('GET', '/api/selections');
      } catch (e) {
        this.jobSelectionsError = e.message || 'Unable to load job selections';
      }
      await this.loadAvailableSequences();
    },

    openNewSelectionModal() {
      this.selectionModal = { name: '', description: '', tags: '', use_live_connections: false, config_id: '' };
      this.selectedSelectionJobNames = [];
      this.selectionSourceMode = 'inline';
      this.selectionSequenceRef = { sequence_id: null, sequence_version: null };
      this.selectionModalEditing = false;
      this.showSelectionModal = true;
    },

    async openEditSelectionModal(sel) {
      const detail = await api('GET', `/api/selections/${sel.id}`);
      const latest = detail.versions[detail.versions.length - 1];
      this.selectionModal = {
        id: detail.id,
        name: detail.name,
        description: detail.description,
        tags: (detail.tags || []).join(', '),
        use_live_connections: Boolean(latest.run_settings?.use_live_connections),
        config_id: latest.config_id || '',
      };
      if (latest.sequence_ref) {
        this.selectionSourceMode = 'sequence';
        this.selectionSequenceRef = {
          sequence_id: latest.sequence_ref.sequence_id,
          sequence_version: latest.sequence_ref.sequence_version,
        };
        this.selectedSelectionJobNames = [];
      } else {
        this.selectionSourceMode = 'inline';
        this.selectionSequenceRef = { sequence_id: null, sequence_version: null };
        this.selectedSelectionJobNames = (latest.job_sequence || []).map(
          s => (typeof s === 'string' ? s : s.job_name)
        );
      }
      this.selectionModalEditing = true;
      this.showSelectionModal = true;
    },

    isSelectionJobChecked(name) {
      return this.selectedSelectionJobNames.includes(name);
    },

    toggleSelectionJob(name) {
      const idx = this.selectedSelectionJobNames.indexOf(name);
      if (idx >= 0) this.selectedSelectionJobNames.splice(idx, 1);
      else this.selectedSelectionJobNames.push(name);
    },

    async saveSelection() {
      const m = this.selectionModal;
      const body = {
        name: m.name,
        description: m.description || '',
        tags: (m.tags || '').split(',').map(s => s.trim()).filter(Boolean),
        // Live Connections + Saved Config apply no matter where the job
        // list comes from -- the modal shows both fields regardless of
        // selectionSourceMode, so both must always be sent. Scoping these
        // to the inline branch used to mean editing a sequence-sourced
        // selection, flipping Live Connections on, and saving silently
        // reverted to whatever the previous version had.
        run_settings: { use_live_connections: Boolean(m.use_live_connections) },
        config_id: m.config_id || null,
      };
      if (this.selectionSourceMode === 'sequence') {
        body.sequence_ref = {
          sequence_id: Number(this.selectionSequenceRef.sequence_id),
          sequence_version: this.selectionSequenceRef.sequence_version
            ? Number(this.selectionSequenceRef.sequence_version)
            : null,
        };
      } else {
        body.job_sequence = this.selectedSelectionJobNames;
      }
      try {
        if (this.selectionModalEditing) {
          await api('PUT', `/api/selections/${m.id}`, body);
        } else {
          await api('POST', '/api/selections', body);
        }
        await this.loadJobSelections();
        this.showSelectionModal = false;
        this.toast('success', this.selectionModalEditing ? 'Selection updated' : 'Selection created', m.name);
      } catch (e) {
        this.toast('error', 'Save failed', e.message);
      }
    },

    async deleteSelection(id) {
      if (!confirm('Archive this job selection?')) return;
      try {
        await api('DELETE', `/api/selections/${id}`);
        await this.loadJobSelections();
        this.toast('success', 'Selection archived');
      } catch (e) {
        this.toast('error', 'Archive failed', e.message);
      }
    },

    openLaunchSelectionModal(sel) {
      this.launchSelectionModal = {
        selection_id: sel.id,
        source_env: 'dev',
        target_env: 'prod',
        variableOverridesRaw: '',
        repeat_enabled: false,
        batch_variable_name: '',
        batch_start_value: new Date().toISOString().slice(0, 10),
        batch_iterations: 5,
        batch_step_days: 1,
        batch_weekend_policy: 'skip',
        batch_stop_on_failure: false,
      };
      if (!this.customVariables?.length && this.loadCustomVariables) this.loadCustomVariables();
      this.showLaunchSelectionModal = true;
    },

    dateCustomVariables() {
      return (this.customVariables || []).filter(v => v.var_type === 'date');
    },

    _batchOptionsFromModal(m) {
      return {
        variable_name: m.batch_variable_name,
        start_value: m.batch_start_value,
        iterations: Number(m.batch_iterations || 1),
        step_days: Number(m.batch_step_days || 1),
        weekend_policy: m.batch_weekend_policy || 'skip',
        stop_on_failure: Boolean(m.batch_stop_on_failure),
      };
    },

    loadRecentBatchIds() {
      try {
        const stored = JSON.parse(localStorage.getItem('etl_recent_batches') || '[]');
        this.recentBatchIds = Array.isArray(stored)
          ? stored.filter(id => typeof id === 'string' && id).slice(0, 10)
          : [];
      } catch (_) {
        this.recentBatchIds = [];
      }
      return this.recentBatchIds;
    },

    saveRecentBatchIds() {
      try { localStorage.setItem('etl_recent_batches', JSON.stringify(this.recentBatchIds)); } catch (_) {}
    },

    rememberRecentBatch(batchId) {
      if (!batchId) return;
      const current = this.loadRecentBatchIds();
      this.recentBatchIds = [batchId, ...current.filter(id => id !== batchId)].slice(0, 10);
      this.saveRecentBatchIds();
    },

    removeRecentBatch(batchId) {
      this.recentBatchIds = this.loadRecentBatchIds().filter(id => id !== batchId);
      this.saveRecentBatchIds();
    },

    batchIsTerminal(status) {
      return ['COMPLETED', 'STOPPED', 'FAILED'].includes(String(status || '').toUpperCase());
    },

    async fetchBatchProgress(batchId, showPollingError = true) {
      if (!batchId) return null;
      this.selectedBatchId = batchId;
      this.batchProgressError = '';
      try {
        const batch = await api('GET', `/api/run-batches/${batchId}`);
        if (this.selectedBatchId !== batchId) return null;
        this.batchProgress = batch;
        return batch;
      } catch (e) {
        if (this.selectedBatchId !== batchId) return null;
        this.batchProgress = null;
        if (e.status === 404) {
          this.batchProgressError = 'Batch not found — it may have been deleted';
          this.removeRecentBatch(batchId);
        } else if (showPollingError) {
          this.toast('error', 'Batch polling failed', e.message);
        }
        return null;
      }
    },

    async pollBatch(batchId) {
      if (!batchId) return;
      const generation = ++this.batchPollingGeneration;
      clearTimeout(this.batchPollingTimer);
      this.batchPollingTimer = null;
      const batch = await this.fetchBatchProgress(batchId);
      if (generation !== this.batchPollingGeneration || this.selectedBatchId !== batchId) return;
      if (batch) {
        await Promise.all((batch.runs || [])
          .filter(run => run.run_id && this.expandedBatchRuns[run.run_id])
          .map(async run => this.setBatchStepsAvailability(run.run_id, await this.loadRunSteps(run.run_id))));
      }
      if (generation === this.batchPollingGeneration && this.selectedBatchId === batchId && (!batch || !this.batchIsTerminal(batch.status)) && !this.batchProgressError) {
        this.batchPollingTimer = setTimeout(() => this.pollBatch(batchId), 2500);
      }
    },

    async selectRecentBatch(batchId) {
      clearTimeout(this.batchPollingTimer);
      this.batchPollingTimer = null;
      this.batchProgress = null;
      this.batchProgressError = '';
      const params = new URLSearchParams(window.location.search);
      if (batchId) params.set('batch_id', batchId);
      else params.delete('batch_id');
      const query = params.toString();
      window.history.replaceState({}, '', `${window.location.pathname}${query ? `?${query}` : ''}${window.location.hash}`);
      if (batchId) await this.pollBatch(batchId);
    },

    async rehydrateBatchProgress() {
      clearTimeout(this.batchPollingTimer);
      this.batchPollingTimer = null;
      const urlBatchId = new URLSearchParams(window.location.search).get('batch_id');
      const recent = this.loadRecentBatchIds();
      if (urlBatchId) {
        await this.pollBatch(urlBatchId);
        return;
      }
      let newestBatch = null;
      for (const batchId of recent) {
        const batch = await this.fetchBatchProgress(batchId, false);
        if (!batch && !this.batchProgressError) {
          this.batchPollingTimer = setTimeout(() => this.pollBatch(batchId), 2500);
          return;
        }
        if (batch && !newestBatch) newestBatch = batch;
        if (batch && !this.batchIsTerminal(batch.status)) {
          this.batchPollingTimer = setTimeout(() => this.pollBatch(batchId), 2500);
          return;
        }
      }
      if (newestBatch) {
        this.batchProgress = newestBatch;
        this.selectedBatchId = newestBatch.batch_id;
      }
    },

    setBatchStepsAvailability(runId, loaded) {
      if (!loaded) {
        this.batchStepsUnavailable = { ...this.batchStepsUnavailable, [runId]: true };
        return;
      }
      const unavailable = { ...this.batchStepsUnavailable };
      delete unavailable[runId];
      this.batchStepsUnavailable = unavailable;
    },

    async toggleBatchRunSteps(runId) {
      if (!runId) return;
      const expanded = Boolean(this.expandedBatchRuns[runId]);
      this.expandedBatchRuns = { ...this.expandedBatchRuns, [runId]: !expanded };
      if (expanded) return;
      let loaded = true;
      if (!Object.prototype.hasOwnProperty.call(this.runStepsCache, runId)) loaded = await this.loadRunSteps(runId);
      this.setBatchStepsAvailability(runId, loaded);
      if (loaded && !(this.runStepsCache[runId] || []).length && !this.batchIsTerminal(this.batchProgress?.status)) {
        delete this.runStepsCache[runId];
      }
    },

    async cancelBatch(batchId) {
      try {
        this.batchProgress = await api('POST', `/api/run-batches/${batchId}/cancel`);
        this.toast('success', 'Batch cancelled');
      } catch (e) {
        this.toast('error', 'Cancel failed', e.message);
      }
    },

    async launchSelection() {
      const m = this.launchSelectionModal;
      const body = { source_env: m.source_env, target_env: m.target_env || '' };
      const variable_overrides = {};
      (m.variableOverridesRaw || '').split('\n').forEach(line => {
        const idx = line.indexOf('=');
        if (idx > 0) variable_overrides[line.slice(0, idx).trim()] = line.slice(idx + 1).trim();
      });
      if (Object.keys(variable_overrides).length > 0) body.variable_overrides = variable_overrides;
      try {
        if (m.repeat_enabled) {
          body.batch = this._batchOptionsFromModal(m);
          const batch = await api('POST', `/api/selections/${m.selection_id}/launch-batch`, body);
          this.batchProgress = batch;
          this.selectedBatchId = batch.batch_id;
          this.batchProgressError = '';
          this.rememberRecentBatch(batch.batch_id);
          this.pollBatch(batch.batch_id);
          this.showLaunchSelectionModal = false;
          this.toast('success', 'Batch started', `${batch.completed} / ${batch.iterations} complete`);
          return;
        }
        const run = await api('POST', `/api/selections/${m.selection_id}/launch`, body);
        this.showLaunchSelectionModal = false;
        this.toast('success', 'Launched', `Run ${run.run_id} started`);
        setTimeout(() => this.loadRuns(), 1000);
      } catch (e) {
        this.toast('error', 'Launch failed', e.message);
      }
    },

    async openSelectionRuns(sel) {
      this.selectionRunsPanel = sel;
      this.compareRunIds = [];
      this.selectionCompareJobName = '';
      this.selectionCompareType = 'mismatch_diff';
      try {
        this.selectionRuns = await api('GET', `/api/selections/${sel.id}/runs`);
      } catch (e) {
        this.selectionRuns = [];
        this.toast('error', 'Could not load run history', e.message);
      }
      this.showSelectionRunsModal = true;
    },

    openCiIntegrationModal(target, targetType) {
      targetType = targetType || 'selection';
      const fallback = targetType === 'sequence'
        ? { id: 1, name: 'default-sequence' }
        : { id: 1, name: 'default-selection' };
      const resolved = target || (targetType === 'selection'
        ? (this.jobSelections && this.jobSelections[0])
        : (this.sequences && this.sequences[0])) || fallback;
      const label = targetType === 'sequence' ? 'Execution Sequence' : 'Job Selection';
      this.ciIntegrationModal = {
        targetId: resolved.id,
        targetName: resolved.name,
        targetType,
        targetTypeLabel: label,
        sourceEnv: 'dev',
        targetEnv: '',
        gitlabSignalsNote: 'Always: the pipeline passes or fails with the Atom run, and '
          + 'its Tests tab shows the JUnit report. With ATOM_GITLAB_TOKEN set: a '
          + `commit status (context atom/${targetType}/${resolved.id}) on every pipeline, `
          + 'one summary comment kept up to date on merge-request pipelines, and '
          + 'a per-target status block in README.md on default-branch pipelines. '
          + 'GitLab\'s built-in CI_JOB_TOKEN cannot post statuses or comments, so '
          + 'without ATOM_GITLAB_TOKEN the job logs a warning and skips them.',
      };
      this.showCiIntegrationModal = true;
    },

    // Recomputed on every read (not stored) so the STEP 2 source/target env
    // inputs regenerate the snippet live. target_env is a job-selection/
    // sequence concern: any dual-env job type (e.g. reconciliation) 422s
    // without one -- see scripts/ci/run-atom-target.sh's own [target_env]
    // argument, added after that exact gap was found via live e2e testing.
    ciYamlSnippet() {
      const m = this.ciIntegrationModal;
      if (!m) return '';
      const sourceEnv = m.sourceEnv || 'dev';
      const envArgs = m.targetEnv ? `${sourceEnv} ${m.targetEnv}` : sourceEnv;
      // The job downloads the CLI + scripts/ci from this Atom server
      // (GET /api/ci/kit.tar.gz, api/routes/ci_kit.py) with its own token, so
      // nothing has to be published to PyPI or copied into the repository.
      // Keep the one-backtick-string-per-line shape: tests/gitlab_live and
      // tests/unit/test_ci_snippet.py extract the snippet from this source.
      return [
        `atom-${m.targetType}-${m.targetId}:`,
        `  stage: test`,
        `  image: python:3.12-slim`,
        `  before_script:`,
        `    - |`,
        `      python3 - <<'PY'`,
        `      import io, os, tarfile, urllib.request`,
        `      req = urllib.request.Request(os.environ["ATOM_API_URL"].rstrip("/") + "/api/ci/kit.tar.gz",`,
        `                                   headers={"Authorization": "Bearer " + os.environ["ATOM_API_TOKEN"]})`,
        `      kit = tarfile.open(fileobj=io.BytesIO(urllib.request.urlopen(req).read()))`,
        `      try:`,
        `          kit.extractall(filter="data")`,
        `      except TypeError:`,
        `          kit.extractall()`,
        `      PY`,
        `    - sh .atom-ci/install.sh`,
        `  script:`,
        `    - bash .atom-ci/scripts/ci/run-atom-target.sh ${m.targetType} ${m.targetId} ${envArgs}`,
        `  artifacts:`,
        `    when: always`,
        `    reports:`,
        `      junit: atom-junit.xml`,
        `  rules:`,
        `    - if: $CI_PIPELINE_SOURCE == "merge_request_event"`,
        `    - if: $CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH`,
      ].join('\n');
    },

    async copyCiYamlSnippet() {
      try {
        await navigator.clipboard.writeText(this.ciYamlSnippet());
        this.toast('success', 'Copied', 'Pipeline snippet copied to clipboard');
      } catch {
        this.toast('warn', 'Copy failed', 'Select the text manually');
      }
    },

    isCompareRunSelected(runId) {
      return this.compareRunIds.includes(runId);
    },

    toggleCompareRunSelection(runId) {
      const idx = this.compareRunIds.indexOf(runId);
      if (idx >= 0) {
        this.compareRunIds.splice(idx, 1);
      } else {
        if (this.compareRunIds.length >= 2) this.compareRunIds.shift();
        this.compareRunIds.push(runId);
      }
    },

    get selectionCompareJobOptions() {
      const sel = this.selectionRunsPanel;
      if (!sel || this.compareRunIds.length !== 2) return [];
      return (sel.job_sequence || [])
        .map(item => item.job_name || item)
        .filter(name => {
          const job = (this.jobs || []).find(j => j.name === name);
          return job && (job.job_type === 'bo_report' || job.job_type === 'reconciliation');
        });
    },

    compareSelectedRuns() {
      if (this.compareRunIds.length !== 2) {
        this.toast('warn', 'Select exactly two runs', 'Pick two runs to compare');
        return;
      }
      this.showSelectionRunsModal = false;
      if (this.selectionCompareType === 'mismatch_diff' || !this.selectionCompareJobName) {
        this.mismatchDiffRunIdA = this.compareRunIds[0];
        this.mismatchDiffRunIdB = this.compareRunIds[1];
        this.mismatchDiffRunLabelA = 'Run A';
        this.mismatchDiffRunLabelB = 'Run B';
        this.mismatchDiffQueryName = this.selectionCompareJobName || '';
        this.currentView = 'compare';
        this.compareSubTab = 'mmdiff';
        this.runMismatchDiff();
        return;
      }
      const job = (this.jobs || []).find(j => j.name === this.selectionCompareJobName);
      if (!job) return;
      this.openCompareForJob(job, { runIdA: this.compareRunIds[0], runIdB: this.compareRunIds[1] });
    },

    async loadJobRuns(jobName) {
      try {
        return await api('GET', `/api/jobs/${encodeURIComponent(jobName)}/runs`);
      } catch (e) {
        this.toast('error', 'Could not load run history', e.message);
        return [];
      }
    },

    // Determine which Compare sub-tab a job's own compare type maps to.
    // bo_report, reconciliation (incl. multi_file source_mode), and compare
    // (saved via the Compare tab's "Save as Job" button) jobs have a compare
    // type -- callers must gate visibility on this too.
    _compareSubTabForJob(job) {
      if (job.job_type === 'bo_report') return 'bo';
      if (job.job_type === 'reconciliation' && job.params?.source_mode === 'multi_file') return 'multi_file';
      if (job.job_type === 'reconciliation') return 'recon';
      if (job.job_type === 'compare') {
        if (job.params?.compare_type === 'bo') return 'bo';
        if (job.params?.compare_type === 'recon_file') return 'recon';
        if (job.params?.compare_type === 'matrix') return 'matrix';
        if (job.params?.compare_type === 'sql') return 'sql';
        return null;
      }
      return null;
    },

    // Shared prefill + navigate used by the Job Catalog Compare button, the
    // Job modal's inline Test Compare section, and the Job Selections
    // History bridge. `opts.runIdA`/`opts.runIdB` (run-vs-run) and
    // `opts.navigate` (false keeps the caller on the current view, for the
    // Job modal's inline run) are optional.
    openCompareForJob(job, opts = {}) {
      const subTab = this._compareSubTabForJob(job);
      if (!subTab) {
        this.toast('warn', 'No compare type for this job', `job_type '${job.job_type}' has no compare equivalent`);
        return null;
      }
      // A job_type 'compare' job (saved via the Compare tab's "Save as Job"
      // button) carries its whole config in params.request -- prefill from
      // that instead of the bo_report/reconciliation param shapes below, and
      // remember it so a later "Save as Job" updates this job instead of
      // creating a duplicate. Any other prefill (a fresh compare, or a
      // bo_report/reconciliation job) is not an edit of a compare job.
      this.editingCompareJob = job.job_type === 'compare' ? job : null;
      this.boPdfPreview = { a: null, b: null };
      this.boPdfTableOptions = { a: [], b: [] };
      this.boPdfPreviewLoading = { a: false, b: false };
      this.boPdfError = null;
      if (job.job_type === 'compare' && subTab === 'bo') {
        const req = job.params?.request || {};
        const a = this._hydrateBOSourceFromConfig(req.source_a);
        const b = this._hydrateBOSourceFromConfig(req.source_b);
        this.boSourceAType = a.type;
        this.boSourceA = { ...a.src, label: req.label_a || 'Source A' };
        this.boSourceBType = b.type;
        this.boSourceB = { ...b.src, label: req.label_b || 'Source B' };
        this.boKeyColumns = (req.key_columns || []).join(', ');
        this.boExcludeColumns = (req.exclude_columns || []).join(', ');
        this.boPdfRewrap = req.pdf_rewrap !== undefined ? Boolean(req.pdf_rewrap) : true;
        this._applyAdvancedToPrefix('bo', req.advanced);
      } else if (job.job_type === 'compare' && subTab === 'recon') {
        const req = job.params?.request || {};
        this.reconMode = 'file';
        this.fileSourceAType = 'path';
        this.filePathA = req.file_a_path || ''; this.fileB64A = ''; this.fileNameA = '';
        this.fileSourceBType = 'path';
        this.filePathB = req.file_b_path || ''; this.fileB64B = ''; this.fileNameB = '';
        this.fileLabelA = req.label_a || 'Source A';
        this.fileLabelB = req.label_b || 'Production Report';
        this.fileCompareKeyColumns = (req.key_columns || []).join(', ');
        this.fileCompareExcludeColumns = (req.exclude_columns || []).join(', ');
        this._applyAdvancedToPrefix('file', req.advanced);
      } else if (job.job_type === 'compare' && subTab === 'matrix') {
        const req = job.params?.request || {};
        const a = this._hydrateMatrixSourceFromConfig(req.source_a);
        const b = this._hydrateMatrixSourceFromConfig(req.source_b);
        this.matrixSourceAType = a.type;
        this.matrixSourceA = { ...a.src, label: req.label_a || 'Source A' };
        this.matrixSourceBType = b.type;
        this.matrixSourceB = { ...b.src, label: req.label_b || 'Source B' };
        this.matrixKeyColumns = (req.key_columns || []).join(', ');
        this.matrixExcludeColumns = (req.exclude_columns || []).join(', ');
        this.matrixNumericTolerance = req.numeric_tolerance != null ? String(req.numeric_tolerance) : '0.0';
        this.matrixIgnoreCase = Boolean(req.ignore_case);
        this.matrixTrimWhitespace = req.trim_whitespace !== false;
        this.matrixBackend = req.comparison_backend || 'pandas';
      } else if (job.job_type === 'compare' && subTab === 'sql') {
        const req = job.params?.request || {};
        this.sqlConfigA = req.config_id_a != null ? String(req.config_id_a) : '';
        this.sqlConfigB = req.config_id_b != null ? String(req.config_id_b) : '';
        this.sqlConnectionA = req.connection_a || null;
        this.sqlConnectionB = req.connection_b || null;
        this.sqlQueryA = req.query_a || '';
        this.sqlQueryB = req.query_b || '';
        this.sqlLabelA = req.label_a || 'Source A';
        this.sqlLabelB = req.label_b || 'Source B';
        this.sqlKeyColumns = (req.key_columns || []).join(', ');
        this.sqlExcludeColumns = (req.exclude_columns || []).join(', ');
        this.sqlChunkSize = req.chunk_size ?? 10000;
        this._applyAdvancedToPrefix('sql', req.advanced);
      } else if (subTab === 'bo') {
        this.boSourceAType = opts.runIdA ? 'run' : 'live';
        this.boSourceA = {
          ...this.boSourceA,
          runId: opts.runIdA || '', jobName: job.name,
          docId: job.params?.report_id || '', reportId: job.params?.bo_report_id || '',
          configId: this.boSourceA.configId,
          pdf: this._defaultBOPdfOptions(),
        };
        this.boSourceBType = opts.runIdB ? 'run' : 'upload';
        if (opts.runIdB) {
          this.boSourceB = { ...this.boSourceB, runId: opts.runIdB, jobName: job.name, pdf: this._defaultBOPdfOptions() };
        } else {
          // No run reference for Source B -- don't leave a prior session's
          // Source B (or its exclude-columns filter) attached to this job.
          this.boSourceB = { configId: '', docId: '', reportId: '', filePath: '', fileB64: '', fileName: '', label: 'Source B', endpointName: '', parameters: [], runId: '', jobName: '', pdf: this._defaultBOPdfOptions() };
          this.boExcludeColumns = '';
        }
        this.boKeyColumns = (job.key_columns || []).join(', ');
        this.boPdfRewrap = true;
      } else if (subTab === 'multi_file') {
        this.mfCompareKeyColumns = (job.key_columns || []).join(', ');
        this.mfCompareSourceMode = opts.runIdA ? 'run' : 'files';
        this.mfCompareRunId = opts.runIdA || '';
        this.mfCompareJobName = opts.runIdA ? job.name : '';
      } else if (subTab === 'recon') {
        this.reconMode = 'file';
        this.fileSourceAType = opts.runIdA ? 'run' : 'path';
        if (opts.runIdA) {
          this.fileRunIdA = opts.runIdA;
        } else {
          // No run reference for Source A -- clear any prior session's file
          // paths/uploads so this job isn't compared against stale data.
          this.filePathA = ''; this.fileB64A = ''; this.fileNameA = '';
        }
        this.fileSourceBType = opts.runIdB ? 'run' : 'path';
        if (opts.runIdB) {
          this.fileRunIdB = opts.runIdB;
        } else {
          this.filePathB = ''; this.fileB64B = ''; this.fileNameB = '';
        }
        if (!opts.runIdA && !opts.runIdB) this.fileCompareExcludeColumns = '';
        this.fileCompareKeyColumns = (job.key_columns || []).join(', ');
      }
      if (opts.navigate !== false) {
        this.currentView = 'compare';
        this.compareSubTab = subTab;
      }
      return subTab;
    },

    // Test Compare inside the Job modal: builds a job-shaped object from the
    // in-progress (possibly unsaved) form state and drives the same Compare
    // state/methods openCompareForJob uses, without navigating away.
    async runInlineJobCompare() {
      const m = this.jobModal;
      const job = {
        name: m.name, job_type: m.job_type,
        key_columns: (m.key_columns_raw || '').split(',').map(s => s.trim()).filter(Boolean),
        // report_id/bo_report_id are swapped relative to what they hold here:
        // job.params.report_id is the BO *document* id and job.params.bo_report_id
        // is the *page* id -- matches the existing job param convention read
        // elsewhere in openCompareForJob, just easy to misread in isolation.
        params: m.job_type === 'bo_report'
          ? { report_id: m.bo_report_id, bo_report_id: m.bo_page_id }
          : { source_mode: m.source_mode },
      };
      const subTab = this.openCompareForJob(job, { navigate: false });
      if (subTab === 'bo') await this.runBOComparison();
      else if (subTab === 'multi_file') await this.runMultiFileCompare();
      else if (subTab === 'recon') await this.runFileCompare();
    },

    // ===========================================================
    // ===========================================================
    get filteredJobList() {
      const q = (this.jobSearchQuery || '').toLowerCase().trim();
      if (!q) return this.jobs || [];
      return (this.jobs || []).filter(job => {
        const nameMatch = (job.name || '').toLowerCase().includes(q);
        const descMatch = (job.description || '').toLowerCase().includes(q);
        const tagsMatch = (job.tags || []).some(t => t.toLowerCase().includes(q));
        return nameMatch || descMatch || tagsMatch;
      });
    },

    get jobCatalogCountLabel() {
      const total = (this.jobs || []).length;
      const shown = this.filteredJobList.length;
      if (shown === total) return total + ' jobs';
      return shown + ' of ' + total + ' jobs';
    },

    // ===========================================================
    // ===========================================================
    getJobLastStatus(job) {
      const status = job?.last_run_status || job?.last_status || null;
      return status ? String(status).toLowerCase() : null;
    },

    // ===========================================================
    // ===========================================================
    toggleJobWithShift(idx, event) {
      const jobs = this.filteredJobList;
      const job = jobs[idx];
      if (!job) return;
      if (event && event.shiftKey && this.shiftLastIndex >= 0) {
        const lo = Math.min(this.shiftLastIndex, idx);
        const hi = Math.max(this.shiftLastIndex, idx);
        for (let i = lo; i <= hi; i++) {
          const j = jobs[i];
          if (!j) continue;
          if (!this.selectedJobs.includes(j.name)) {
            this.selectedJobs.push(j.name);
          }
        }
      } else {
        const pos = this.selectedJobs.indexOf(job.name);
        if (pos >= 0) this.selectedJobs.splice(pos, 1);
        else this.selectedJobs.push(job.name);
      }
      this.shiftLastIndex = idx;
    },

    selectAllJobs() {
      const names = this.filteredJobList.map(j => j.name);
      names.forEach(name => {
        if (!this.selectedJobs.includes(name)) this.selectedJobs.push(name);
      });
    },

    selectNoneJobs() {
      this.selectedJobs = [];
      this.shiftLastIndex = -1;
    },

    // ===========================================================
    // ===========================================================
    savedConfigDisplay(config) {
      if (!config) return '';
      return `${config.name} (${config.env_name})`;
    },

    // ===========================================================
    // ===========================================================
    // Note: jobModalTab is reset in openNewJobModal/openEditJobModal by calling _resetJobModalTab()
    _resetJobModalTab() {
      this.jobModalTab = 'basic';
    },

    // ===========================================================
    // ===========================================================
    validateJobModal() {
      const m = this.jobModal || {};
      const v = { sql: '', keyColumns: '', dependencies: '' };

      // SQL validation: only for SQL-backed reconciliation jobs
      if (m.job_type === 'reconciliation' && m.source_mode !== 'files') {
        const query = (m.query || '').trim();
        if (query && !/select/i.test(query)) {
          v.sql = 'Query should contain a SELECT statement';
        } else if (query && /select/i.test(query)) {
          v.sql = '✓ Query looks valid';
        }
      }

      // Key columns: check alphanumeric/underscore
      if (m.key_columns_raw) {
        const cols = m.key_columns_raw.split(',').map(s => s.trim()).filter(Boolean);
        const invalid = cols.filter(c => !/^[a-zA-Z_][a-zA-Z0-9_]*$/.test(c));
        if (invalid.length) {
          v.keyColumns = `Invalid column name(s): ${invalid.join(', ')}`;
        }
      }

      // Dependencies: check if referenced job names exist
      if (m.depends_on_raw) {
        const deps = m.depends_on_raw.split(',').map(s => s.trim()).filter(Boolean);
        const jobNames = (this.jobs || []).map(j => j.name);
        const missing = deps.filter(d => d && !jobNames.includes(d));
        if (missing.length) {
          v.dependencies = `Unknown job(s): ${missing.join(', ')}`;
        }
      }

      this.jobModalValidation = v;
    },

    // ===========================================================
    // ===========================================================
    applyDqTemplate(templateName) {
      const tpl = (this.dqRuleTemplates || []).find(t => t.name === templateName);
      if (!tpl) return;
      if (!this.jobModal.rules) this.jobModal.rules = [];
      this.jobModal.rules.push({
        type: tpl.type,
        column: '',
        severity: 'error',
        min_value: tpl.defaults.min !== undefined ? tpl.defaults.min : null,
        max_value: tpl.defaults.max !== undefined ? tpl.defaults.max : null,
        pattern: null,
      });
    },

    _loadJobTemplatesFromStorage() {
      try {
        const raw = localStorage.getItem('etl_job_templates');
        this.jobTemplates = raw ? JSON.parse(raw) : [];
      } catch {
        this.jobTemplates = [];
      }
    },

    saveJobAsTemplate() {
      const name = (this.jobTemplateName || '').trim();
      if (!name) {
        this.toast('warn', 'Template name required', 'Enter a name for the template');
        return;
      }
      const m = this.jobModal || {};
      // Save all modal fields except id
      const tpl = {
        name,
        job_type: m.job_type,
        description: m.description,
        query: m.query,
        source_mode: m.source_mode,
        source_file_path: m.source_file_path,
        target_file_path: m.target_file_path,
        source_file_label: m.source_file_label,
        target_file_label: m.target_file_label,
        key_columns_raw: m.key_columns_raw,
        exclude_columns_raw: m.exclude_columns_raw,
        tags_raw: m.tags_raw,
        enabled: m.enabled,
        depends_on_raw: m.depends_on_raw,
        rules: (m.rules || []).map(r => ({ ...r })),
        pass_rules: [...(m.pass_rules || [])],
        bo_report_id: m.bo_report_id,
        bo_page_id: m.bo_page_id,
        bo_format: m.bo_format,
        bo_parameters: (m.bo_parameters || []).map(p => ({ ...p })),
        automic_job_name: m.automic_job_name,
        automic_run_id: m.automic_run_id,
        dbt_manifest_path: m.dbt_manifest_path,
        dbt_run_results_path: m.dbt_run_results_path,
      };
      // Replace if same name exists
      const idx = this.jobTemplates.findIndex(t => t.name === name);
      if (idx >= 0) this.jobTemplates.splice(idx, 1, tpl);
      else this.jobTemplates.push(tpl);
      try {
        localStorage.setItem('etl_job_templates', JSON.stringify(this.jobTemplates));
      } catch {}
      this.jobTemplateName = '';
      this.showSaveTemplatePrompt = false;
      this.toast('success', 'Template saved', name);
    },

    loadJobTemplate(name) {
      const tpl = (this.jobTemplates || []).find(t => t.name === name);
      if (!tpl) return;
      const fields = { ...tpl };
      delete fields.name;
      Object.assign(this.jobModal, fields);
      this.toast('success', 'Template loaded', name);
    },

    deleteJobTemplate(name) {
      this.jobTemplates = (this.jobTemplates || []).filter(t => t.name !== name);
      try {
        localStorage.setItem('etl_job_templates', JSON.stringify(this.jobTemplates));
      } catch {}
      this.toast('success', 'Template deleted', name);
    },

    // ===========================================================
    // ===========================================================
    onDragStart(idx) {
      this.dragSrcIndex = idx;
    },

    onDragOver(e, idx) {
      e.preventDefault();
    },

    onDrop(idx) {
      if (this.dragSrcIndex === null || this.dragSrcIndex === idx) {
        this.dragSrcIndex = null;
        return;
      }
      const seq = this.selectedJobs;
      const item = seq.splice(this.dragSrcIndex, 1)[0];
      seq.splice(idx, 0, item);
      this.dragSrcIndex = null;
    },

    onDragEnd() {
      this.dragSrcIndex = null;
    },

    // ===========================================================
    // ===========================================================
    clearExecutionSequence() {
      this.selectedJobs = [];
    },

    invertJobSelection() {
      const visibleNames = this.filteredJobList.map(j => j.name);
      const newSelected = [];
      visibleNames.forEach(name => {
        if (!this.selectedJobs.includes(name)) newSelected.push(name);
      });
      // Keep selections outside the visible list unchanged
      const outsideVisible = this.selectedJobs.filter(n => !visibleNames.includes(n));
      this.selectedJobs = [...outsideVisible, ...newSelected];
    },

    hasCircularDependency() {
      const seq = this.selectedJobs || [];
      const jobMap = {};
      (this.jobs || []).forEach(j => { jobMap[j.name] = j; });
      for (const nameA of seq) {
        const jobA = jobMap[nameA];
        if (!jobA) continue;
        const depsA = (jobA.depends_on || []);
        for (const nameB of depsA) {
          const jobB = jobMap[nameB];
          if (!jobB) continue;
          const depsB = (jobB.depends_on || []);
          if (depsB.includes(nameA)) return true;
        }
      }
      return false;
    },

    get estimatedSequenceDuration() {
      const byName = new Map((this.jobs || []).map(job => [job.name, job]));
      let total = 0;
      (this.selectedJobs || []).forEach(name => {
        const job = byName.get(name);
        total += Number(job?.estimated_duration_seconds || job?.avg_duration_seconds || 0) || 0;
      });
      if (total === 0) return '';
      const m = Math.floor(total / 60);
      const s = Math.round(total % 60);
      return m > 0 ? `~${m}m ${s}s` : `~${s}s`;
    },
    };
  };
})(window);
