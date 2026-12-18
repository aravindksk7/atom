(function (global) {
  'use strict';
  // Keys managed directly by the Config modal (always written by
  // _configDataFromModal, or one of the 5 conditionally omitted keys that
  // must stay deleted when removed in the UI). Everything else on
  // cfg.config_data (e.g. aws_*, bo_server_utc_offset_hours) is carried
  // through untouched so saving an unrelated change never drops it.
  const CONFIG_EDITOR_OWNED_KEYS = new Set([
    'db_type', 'db_host', 'db_port', 'db_name', 'db_user', 'db_password', 'db_driver',
    'db_pool_size', 'db_pool_overflow', 'db_pool_timeout', 'db_pool_recycle', 'db_connect_timeout',
    'bo_url', 'bo_user', 'bo_password', 'bo_auth_type', 'bo_timeout', 'bo_proxy_url', 'bo_verify_ssl',
    'ds_url', 'ds_user', 'ds_password', 'ds_repository', 'ds_auth_type', 'ds_cms_system',
    'ds_timeout', 'ds_proxy_url', 'ds_verify_ssl',
    'automic_url', 'automic_user', 'automic_password', 'automic_timeout', 'automic_max_retries',
    'airflow_auth', 'airflow_url', 'airflow_username', 'airflow_password', 'airflow_token',
    'airflow_api_version', 'mwaa_environment', 'composer_environment',
    'gcp_auth', 'gcp_project', 'gcp_location', 'gcp_credentials_json',
    'gcp_impersonate_service_account', 'gcp_storage_endpoint_url',
    'gcp_bigquery_endpoint_url', 'gcp_max_bytes_billed',
    'connections', 'api_endpoints', 'variables', 'api_base_host', 'db_sslmode',
  ]);
  // Config feature slice (Config tab, incl. Security/API tokens and
  // Notifications/webhooks). Merged into the Alpine component via
  // the FEATURE_SLICES reduce in app.js.
  global.ETL_FEATURE_CONFIG = function () {
    return {
      // ===== STATE (extracted from app.js) =====
    // -----------------------------------------------------------
    // Config
    // -----------------------------------------------------------
    configs: [],
    // NOTE: app-help.js's global Escape-key handler reads this flag directly to
    // close the modal — don't rename without updating app-help.js too.
    showConfigModal: false,
    configModal: {},
    configValidation: null,

    // Custom Variables (global defaults, referenced as {{name}} in jobs)
    customVariables: [],
    variableModal: null,   // null = closed; {} = editor open
    variableModalEditing: false,

    // Schema Explorer
    schemaExplorerId: null,
    schemaExplorerConnection: '',
    schemaExplorerData: [],
    schemaExplorerLoading: false,
    schemaExpandedSchemas: {},
    schemaExpandedTables: {},
    schemaTablePreviews: {},

    // -----------------------------------------------------------
    // Config – YAML import
    // -----------------------------------------------------------
    yamlImportOpen: false,
    yamlImportText: '',
    yamlImporting: false,

    // -----------------------------------------------------------
    // Security – API tokens
    // -----------------------------------------------------------
    tokens: [],
    securityOpen: false,
    showCreateToken: false,
    newTokenName: '',
    newTokenRole: 'user',
    newTokenExpiresAt: '',
    createdToken: null,
    createdTokenHint: null,
    createdTokenRole: 'user',

    // -----------------------------------------------------------
    // Notifications – webhook hooks
    // -----------------------------------------------------------
    hooks: [],
    notifOpen: false,
    // NOTE: app-help.js's global Escape-key handler reads this flag directly to
    // close the modal — don't rename without updating app-help.js too.
    showHookModal: false,
    hookModal: { name: '', channel: 'generic', url: '', events: [], secret: '', subjectTemplate: '', bodyTemplate: '' },
    hookEventOptions: ['run.passed', 'run.failed', 'run.slow', 'run.error', 'run.completed', 'run.held', 'run.cancelled'],
      // ===== METHODS (extracted from app.js) =====
    // ===========================================================
    // CONFIG
    // ===========================================================
    async loadConfigs() {
      try { this.configs = await api('GET', '/api/configs'); } catch {}
    },

    async loadCustomVariables() {
      try { this.customVariables = await api('GET', '/api/variables'); } catch {}
    },

    openNewVariableModal() {
      this.variableModal = { name: '', var_type: 'text', default_value: '', description: '' };
      this.variableModalEditing = false;
    },

    editVariable(v) {
      this.variableModal = { id: v.id, name: v.name, var_type: v.var_type, default_value: v.default_value || '', description: v.description || '' };
      this.variableModalEditing = true;
    },

    async saveVariable() {
      const m = this.variableModal;
      const body = {
        var_type: m.var_type,
        default_value: m.default_value.trim() || null,
        description: m.description || '',
      };
      try {
        if (this.variableModalEditing) {
          await api('PUT', `/api/variables/${m.id}`, body);
        } else {
          await api('POST', '/api/variables', { name: m.name.trim(), ...body });
        }
        this.variableModal = null;
        await this.loadCustomVariables();
        this.toast('success', 'Variable saved', m.name);
      } catch (e) {
        this.toast('error', 'Save failed', e.message);
      }
    },

    variableUsagePattern(name) {
      // matches {{name}} and {{name:format}}
      const escaped = String(name).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      return new RegExp('\\{\\{\\s*' + escaped + '\\s*(?::[^{}]*)?\\}\\}');
    },

    async deleteVariable(id, name) {
      const referencedIn = this.jobs.filter(j => {
        const pattern = this.variableUsagePattern(name);
        return pattern.test(j.query || '') || pattern.test(JSON.stringify(j.params || {}));
      });
      const warning = referencedIn.length
        ? ` It's referenced by ${referencedIn.length} job(s): ${referencedIn.map(j => j.name).join(', ')}.`
        : '';
      if (!confirm(`Delete variable "${name}"?${warning}`)) return;
      try {
        await api('DELETE', `/api/variables/${id}`);
        await this.loadCustomVariables();
        this.toast('success', 'Variable deleted', name);
      } catch (e) {
        this.toast('error', 'Delete failed', e.message);
      }
    },

    dbTypeDefaults(type) {
      switch (type) {
        case 'oracle': return { port: 1521, driver: 'oracledb', sslmode: '' };
        case 'netezza': return { port: 5480, driver: 'nzpy', sslmode: '' };
        case 'postgresql': return { port: 5432, driver: 'psycopg', sslmode: 'prefer' };
        case 'aurora_postgresql': return { port: 5432, driver: 'psycopg', sslmode: 'require' };
        default: return { port: 1433, driver: 'ODBC Driver 17 for SQL Server', sslmode: '' };
      }
    },

    isPostgresType(type) {
      return type === 'postgresql' || type === 'aurora_postgresql';
    },

    // A driver the user typed for a different DB type is a stale default, not a choice.
    _isDefaultDriver(driver) {
      return !driver || ['SQL Server', 'nzpy', 'oracledb', 'psycopg'].some(d => driver.includes(d));
    },

    onConfigDbTypeChange() {
      const m = this.configModal;
      const d = this.dbTypeDefaults(m.db_type);
      m.db_port = d.port;
      if (this._isDefaultDriver(m.db_driver)) m.db_driver = d.driver;
      m.db_sslmode = d.sslmode;
    },

    onConnectionDbTypeChange(conn) {
      if (!conn.db_type) return;
      const d = this.dbTypeDefaults(conn.db_type);
      if (!conn.db_port) conn.db_port = d.port;
      if (this._isDefaultDriver(conn.db_driver)) conn.db_driver = d.driver;
      if (!this.isPostgresType(conn.db_type)) conn.db_sslmode = '';
      else if (!conn.db_sslmode) conn.db_sslmode = d.sslmode;
    },

    _cloudModalFields(d = {}) {
      return {
        gcpOpen: false,
        gcp_auth: d.gcp_auth || 'adc',
        gcp_project: d.gcp_project || '',
        gcp_location: d.gcp_location || '',
        gcp_credentials_json: d.gcp_credentials_json || '',
        gcp_impersonate_service_account: d.gcp_impersonate_service_account || '',
        gcp_storage_endpoint_url: d.gcp_storage_endpoint_url || '',
        gcp_bigquery_endpoint_url: d.gcp_bigquery_endpoint_url || '',
        gcp_max_bytes_billed: d.gcp_max_bytes_billed ?? 10737418240,
        airflowOpen: false,
        airflow_auth: d.airflow_auth || '',
        airflow_url: d.airflow_url || '',
        airflow_username: d.airflow_username || '',
        airflow_password: d.airflow_password || '',
        airflow_token: d.airflow_token || '',
        airflow_api_version: d.airflow_api_version || '',
        composer_environment: d.composer_environment || '',
        mwaa_environment: d.mwaa_environment || '',
      };
    },

    openNewConfigModal() {
      this.configModal = {
        id: null, name: '', env_name: 'dev',
        db_type: 'mssql',
        db_driver: 'ODBC Driver 17 for SQL Server',
        db_host: 'localhost', db_port: 1433, db_name: '', db_user: '', db_password: '',
        db_connect_timeout: 15,
        db_sslmode: '',
        bo_url: '', bo_user: '', bo_password: '', bo_auth_type: 'secEnterprise', bo_timeout: 60,
        bo_proxy_url: '', bo_verify_ssl: true,
        ds_url: '', ds_user: '', ds_password: '', ds_repository: '', ds_auth_type: 'secEnterprise', ds_cms_system: '', ds_timeout: 60,
        ds_proxy_url: '', ds_verify_ssl: true,
        automic_url: '', automic_user: '', automic_password: '',
        ...this._cloudModalFields(),
        carried: {},
        connections: [],
        apiEndpoints: [],
        apiBaseHost: '',
        variables: {},
      };
      this.configValidation = null;
      this.showConfigModal = true;
    },

    editConfig(cfg) {
      const d = cfg.config_data || {};
      this.configModal = {
        id: cfg.id, name: cfg.name, env_name: cfg.env_name,
        db_type: d.db_type || 'mssql',
        db_driver: d.db_driver || this.dbTypeDefaults(d.db_type).driver,
        db_host: d.db_host || '', db_port: d.db_port || this.dbTypeDefaults(d.db_type).port,
        db_sslmode: d.db_sslmode || this.dbTypeDefaults(d.db_type).sslmode,
        db_name: d.db_name || '', db_user: d.db_user || '', db_password: d.db_password || '',
        db_connect_timeout: d.db_connect_timeout || 15,
        bo_url: d.bo_url || '', bo_user: d.bo_user || '', bo_password: d.bo_password || '',
        bo_auth_type: d.bo_auth_type || 'secEnterprise',
        bo_timeout: d.bo_timeout || 60,
        bo_proxy_url: d.bo_proxy_url || '',
        bo_verify_ssl: d.bo_verify_ssl !== false,
        ds_url: d.ds_url || '', ds_user: d.ds_user || '', ds_password: d.ds_password || '',
        ds_repository: d.ds_repository || '',
        ds_auth_type: d.ds_auth_type || 'secEnterprise',
        ds_cms_system: d.ds_cms_system || '',
        ds_timeout: d.ds_timeout || 60,
        ds_proxy_url: d.ds_proxy_url || '',
        ds_verify_ssl: d.ds_verify_ssl !== false,
        automic_url: d.automic_url || '', automic_user: d.automic_user || '',
        automic_password: d.automic_password || '',
        ...this._cloudModalFields(d),
        carried: Object.fromEntries(
          Object.entries(d).filter(([k]) => !CONFIG_EDITOR_OWNED_KEYS.has(k))
        ),
        connections: Object.entries(d.connections || {}).map(([name, entry]) => ({
          name,
          db_type: entry.db_type || '',
          db_driver: entry.db_driver || '',
          db_host: entry.db_host || '',
          db_port: entry.db_port || '',
          db_name: entry.db_name || '',
          db_user: entry.db_user || '',
          db_password: entry.db_password || '',
          db_sslmode: entry.db_sslmode || '',
          expanded: false,
        })),
        apiBaseHost: d.api_base_host || '',
        apiEndpoints: Object.entries(d.api_endpoints || {}).map(([name, entry]) => ({
          name,
          base_url: entry.base_url || '',
          path: entry.path || '',
          method: entry.method || 'GET',
          auth_type: entry.auth_type || 'none',
          api_key_header: entry.api_key_header || 'X-API-Key',
          api_key: entry.api_key || '',
          bearer_token: entry.bearer_token || '',
          basic_username: entry.basic_username || '',
          basic_password: entry.basic_password || '',
          sap_bo_logon_token: entry.sap_bo_logon_token || '',
          sap_bo_auth_type: entry.sap_bo_auth_type || 'secEnterprise',
          sap_bo_logon_url: entry.sap_bo_logon_url || '',
          headers_raw: Object.entries(entry.headers || {}).map(([k, v]) => `${k}: ${v}`).join('\n'),
          query_params_raw: Object.entries(entry.query_params || {}).map(([k, v]) => `${k}=${v}`).join('\n'),
          body_raw: entry.body ? JSON.stringify(entry.body, null, 2) : '',
          timeout: entry.timeout ?? 30,
          verify_ssl: entry.verify_ssl !== false,
          response_format: entry.response_format || 'json',
          json_root_path: entry.json_root_path || '',
          pagination_type: entry.pagination_type || 'none',
          pagination_cursor_path: entry.pagination_cursor_path || '',
          pagination_cursor_param: entry.pagination_cursor_param || 'cursor',
          pagination_page_param: entry.pagination_page_param || 'page',
          pagination_size_param: entry.pagination_size_param || 'limit',
          pagination_page_size: entry.pagination_page_size ?? 100,
          pagination_max_pages: entry.pagination_max_pages ?? 50,
          expanded: false,
          previewResult: null,
          previewError: '',
          testResult: null,
          // Declared here (not just on the blank-endpoint factory) so Alpine
          // tracks them on endpoints loaded from a saved config too.
          exchange: null,
          exchangePretty: true,
          exchangeOpen: false,
        })),
        variables: { ...(d.variables || {}) },
      };
      this.configValidation = null;
      this.showConfigModal = true;
    },

    _configDataFromModal() {
      const m = this.configModal;
      const data = {
        db_type: m.db_type || 'mssql',
        db_host: m.db_host || 'localhost',
        db_port: Number(m.db_port) || this.dbTypeDefaults(m.db_type).port,
        db_name: m.db_name || '',
        db_user: m.db_user || '',
        db_password: m.db_password || '',
        db_driver: m.db_driver || this.dbTypeDefaults(m.db_type).driver,
        ...(this.isPostgresType(m.db_type)
          ? { db_sslmode: m.db_sslmode || this.dbTypeDefaults(m.db_type).sslmode }
          : {}),
        db_pool_size: 5, db_pool_overflow: 10, db_pool_timeout: 30,
        db_pool_recycle: 3600,
        db_connect_timeout: Number(m.db_connect_timeout) || 15,
        bo_url: m.bo_url || '', bo_user: m.bo_user || '',
        bo_password: m.bo_password || '',
        bo_auth_type: m.bo_auth_type || 'secEnterprise',
        bo_timeout: Number(m.bo_timeout) || 60,
        bo_proxy_url: m.bo_proxy_url || '',
        bo_verify_ssl: m.bo_verify_ssl !== false,
        ds_url: m.ds_url || '', ds_user: m.ds_user || '',
        ds_password: m.ds_password || '',
        ds_repository: m.ds_repository || '',
        ds_auth_type: m.ds_auth_type || 'secEnterprise',
        ds_cms_system: m.ds_cms_system || '',
        ds_timeout: Number(m.ds_timeout) || 60,
        ds_proxy_url: m.ds_proxy_url || '',
        ds_verify_ssl: m.ds_verify_ssl !== false,
        automic_url: m.automic_url || '', automic_user: m.automic_user || '',
        automic_password: m.automic_password || '',
        automic_timeout: 30, automic_max_retries: 3,
        airflow_auth: m.airflow_auth || '',
        airflow_url: m.airflow_url || '',
        airflow_username: m.airflow_username || '',
        airflow_password: m.airflow_password || '',
        airflow_token: m.airflow_token || '',
        airflow_api_version: m.airflow_api_version || '',
        mwaa_environment: m.mwaa_environment || '',
        composer_environment: m.composer_environment || '',
        gcp_auth: m.gcp_auth || 'adc',
        gcp_project: m.gcp_project || '',
        gcp_location: m.gcp_location || '',
        gcp_credentials_json: m.gcp_credentials_json || '',
        // Hidden in the form when there is no sign-in to impersonate from.
        gcp_impersonate_service_account: m.gcp_auth === 'anonymous' ? '' : (m.gcp_impersonate_service_account || ''),
        gcp_storage_endpoint_url: m.gcp_storage_endpoint_url || '',
        gcp_bigquery_endpoint_url: m.gcp_bigquery_endpoint_url || '',
        gcp_max_bytes_billed: (m.gcp_max_bytes_billed !== '' && m.gcp_max_bytes_billed !== null && m.gcp_max_bytes_billed !== undefined)
          ? Number(m.gcp_max_bytes_billed)
          : 10737418240,
      };
      if (m.connections && m.connections.length > 0) {
        data.connections = Object.fromEntries(
          m.connections
            .filter(c => c.name.trim())
            .map(c => [c.name.trim(), {
              ...(c.db_type ? { db_type: c.db_type } : {}),
              ...(c.db_driver ? { db_driver: c.db_driver } : {}),
              ...(c.db_host ? { db_host: c.db_host } : {}),
              ...(c.db_port ? { db_port: Number(c.db_port) } : {}),
              ...(c.db_name ? { db_name: c.db_name } : {}),
              ...(c.db_user ? { db_user: c.db_user } : {}),
              ...(c.db_password ? { db_password: c.db_password } : {}),
              ...(c.db_sslmode ? { db_sslmode: c.db_sslmode } : {}),
            }])
        );
      }
      const nonBlankVariables = Object.fromEntries(
        Object.entries(m.variables || {}).filter(([, v]) => (v || '').toString().trim())
      );
      if (Object.keys(nonBlankVariables).length > 0) {
        data.variables = nonBlankVariables;
      }
      if (m.apiBaseHost && m.apiBaseHost.trim()) {
        data.api_base_host = m.apiBaseHost.trim();
      }
      if (m.apiEndpoints && m.apiEndpoints.length > 0) {
        data.api_endpoints = Object.fromEntries(
          m.apiEndpoints
            .filter(e => e.name.trim() && (e.base_url.trim() || (e.path || '').trim()))
            .map(e => {
              const headers = {};
              (e.headers_raw || '').split('\n').forEach(line => {
                const idx = line.indexOf(':');
                if (idx > 0) headers[line.slice(0, idx).trim()] = line.slice(idx + 1).trim();
              });
              const query_params = {};
              (e.query_params_raw || '').split('\n').forEach(line => {
                const idx = line.indexOf('=');
                if (idx > 0) query_params[line.slice(0, idx).trim()] = line.slice(idx + 1).trim();
              });
              let body = null;
              if (e.body_raw && e.body_raw.trim()) {
                try { body = JSON.parse(e.body_raw); } catch { body = null; }
              }
              return [e.name.trim(), {
                base_url: e.base_url.trim(),
                path: (e.path || '').trim(),
                method: e.method || 'GET',
                auth_type: e.auth_type || 'none',
                api_key_header: e.api_key_header || 'X-API-Key',
                api_key: e.api_key || '',
                bearer_token: e.bearer_token || '',
                basic_username: e.basic_username || '',
                basic_password: e.basic_password || '',
                sap_bo_logon_token: e.sap_bo_logon_token || '',
                sap_bo_auth_type: e.sap_bo_auth_type || 'secEnterprise',
                sap_bo_logon_url: e.sap_bo_logon_url || '',
                headers, query_params, body,
                timeout: Number(e.timeout) || 30,
                verify_ssl: e.verify_ssl !== false,
                response_format: e.response_format || 'json',
                json_root_path: e.json_root_path || '',
                pagination_type: e.pagination_type || 'none',
                pagination_cursor_path: e.pagination_cursor_path || '',
                pagination_cursor_param: e.pagination_cursor_param || 'cursor',
                pagination_page_param: e.pagination_page_param || 'page',
                pagination_size_param: e.pagination_size_param || 'limit',
                pagination_page_size: Number(e.pagination_page_size) || 100,
                pagination_max_pages: Number(e.pagination_max_pages) || 50,
              }];
            })
        );
      }
      return { ...(m.carried || {}), ...data };
    },

    addNamedConnection() {
      const idx = this.configModal.connections.length + 1;
      this.configModal.connections.push({
        name: `connection_${idx}`,
        db_type: '', db_driver: '', db_host: '', db_port: '', db_name: '', db_user: '', db_password: '', db_sslmode: '',
        expanded: true,
      });
    },

    removeNamedConnection(idx) {
      this.configModal.connections.splice(idx, 1);
    },

    toggleNamedConnection(idx) {
      this.configModal.connections[idx].expanded = !this.configModal.connections[idx].expanded;
    },

    namedConnectionSummary(conn) {
      const parts = [conn.db_host, conn.db_name].filter(Boolean);
      return parts.length ? parts.join(' / ') : 'not configured';
    },

    addApiEndpoint() {
      const idx = this.configModal.apiEndpoints.length + 1;
      this.configModal.apiEndpoints.push({
        name: `endpoint_${idx}`, base_url: '', path: '', method: 'GET',
        auth_type: 'none', api_key_header: 'X-API-Key', api_key: '',
        bearer_token: '', basic_username: '', basic_password: '',
        sap_bo_logon_token: '', sap_bo_auth_type: 'secEnterprise', sap_bo_logon_url: '',
        headers_raw: '', query_params_raw: '', body_raw: '',
        timeout: 30, verify_ssl: true,
        response_format: 'json', json_root_path: '',
        pagination_type: 'none', pagination_cursor_path: '',
        pagination_cursor_param: 'cursor', pagination_page_param: 'page',
        pagination_size_param: 'limit', pagination_page_size: 100, pagination_max_pages: 50,
        expanded: true, previewResult: null, previewError: '', testResult: null,
        exchange: null, exchangePretty: true, exchangeOpen: false,
      });
    },

    removeApiEndpoint(idx) {
      this.configModal.apiEndpoints.splice(idx, 1);
    },

    toggleApiEndpoint(idx) {
      this.configModal.apiEndpoints[idx].expanded = !this.configModal.apiEndpoints[idx].expanded;
    },

    async testApiEndpoint(idx) {
      const m = this.configModal;
      const ep = m.apiEndpoints[idx];
      if (!m.id) { ep.testResult = { ok: false, message: 'Save the config first, then test.' }; return; }
      try {
        ep.testResult = await api('POST', '/api/adapters/rest-api/test', {
          config_id: m.id, endpoint_name: ep.name,
        });
        ep.exchange = ep.testResult.exchange || null;
      } catch (e) {
        ep.testResult = { ok: false, message: e.message };
        // The failing pull is the one worth inspecting, so keep whatever the
        // server managed to capture before it gave up.
        ep.exchange = e.detail?.exchange || null;
      }
    },

    async previewApiEndpoint(idx) {
      const m = this.configModal;
      const ep = m.apiEndpoints[idx];
      if (!m.id) { ep.previewError = 'Save the config first, then preview.'; return; }
      ep.previewError = '';
      try {
        ep.previewResult = await api('POST', '/api/adapters/rest-api/preview', {
          config_id: m.id, endpoint_name: ep.name, limit: 20,
        });
        ep.exchange = ep.previewResult.exchange || null;
      } catch (e) {
        ep.previewError = e.message;
        ep.exchange = e.detail?.exchange || null;
      }
    },

    exchangeBody(raw, pretty) {
      if (raw === null || raw === undefined) return '<NONE SENT>';
      if (!pretty) return raw;
      try {
        return JSON.stringify(JSON.parse(raw), null, 2);
      } catch (_) {
        // A body that will not parse as JSON is exactly the signal being
        // hunted here, so show it verbatim rather than erroring.
        return raw;
      }
    },

    async validateConfig() {
      try {
        this.configValidation = await api('POST', '/api/configs/validate', {
          env_name: this.configModal.env_name,
          config_data: this._configDataFromModal(),
        });
      } catch (e) {
        this.configValidation = { ok: false, errors: [{ field_name: 'request', message: e.message }] };
      }
    },

    async saveConfig() {
      const m = this.configModal;
      const config_data = this._configDataFromModal();
      try {
        if (m.id) {
          await api('PUT', `/api/configs/${m.id}`, { config_data, name: m.name, env_name: m.env_name });
        } else {
          await api('POST', '/api/configs', { name: m.name, env_name: m.env_name, config_data });
        }
        await this.loadConfigs();
        this.showConfigModal = false;
        this.toast('success', 'Config saved', m.name);
      } catch (e) {
        this.toast('error', 'Save failed', e.message);
      }
    },

    async deleteConfig(id) {
      if (!confirm('Delete this configuration?')) return;
      try {
        await api('DELETE', `/api/configs/${id}`);
        await this.loadConfigs();
        this.toast('success', 'Config deleted');
      } catch (e) {
        this.toast('error', 'Delete failed', e.message);
      }
    },

    async importYaml() {
      this.yamlImporting = true;
      try {
        const r = await api('POST', '/api/configs/import-yaml', { yaml_content: this.yamlImportText });
        this.yamlImportText = '';
        this.yamlImportOpen = false;
        await this.loadConfigs();
        this.toast('success', 'YAML imported', `${r.environments?.length || 0} environment(s)`);
      } catch (e) {
        this.toast('error', 'Import failed', e.message);
      } finally {
        this.yamlImporting = false;
      }
    },

    // ===========================================================
    // SECURITY – API TOKENS
    // ===========================================================
    async loadTokens() {
      try {
        this.tokens = await api('GET', '/api/tokens');
        return this.tokens;
      } catch {
        return [];
      }
    },

    async createToken(source = 'security') {
      const fromAuthWizard = source === 'auth';
      const name = (fromAuthWizard ? this.authTokenName : this.newTokenName).trim();
      if (!name) {
        if (fromAuthWizard) this.authError = 'Enter a token name';
        return;
      }
      try {
        const body = {
          name,
          is_admin: fromAuthWizard || this.newTokenRole === 'admin',
          role: !fromAuthWizard && this.newTokenRole === 'ci_trigger' ? 'ci_trigger' : 'full',
          expires_at: !fromAuthWizard && this.newTokenExpiresAt
            ? new Date(this.newTokenExpiresAt).toISOString()
            : null,
        };
        const resp = await api('POST', '/api/tokens', body);
        if (fromAuthWizard) {
          sessionStorage.setItem('etl_token', resp.raw_token);
          this.closeAllRunStreams();
          this.storedTokenValue = resp.raw_token;
          this.activeTokenName = resp.name || name;
          this.activeTokenIsAdmin = true;
          this.authInitialized = true;
          this.authTokenName = '';
          this.authError = '';
          this.authCreatedToken = resp.raw_token;
          await this.loadAll();
        } else {
          this.createdToken = resp.raw_token;
          this.createdTokenHint = resp.token_hint || null;
          this.createdTokenRole = resp.is_admin ? 'admin' : (resp.role === 'ci_trigger' ? 'ci_trigger' : 'user');
          this.newTokenName = '';
          this.newTokenRole = 'user';
          this.newTokenExpiresAt = '';
          this.showCreateToken = false;
          this.toast('success', 'Access created', 'Copy and give this token to the intended user');
        }
        await this.loadTokens();
      } catch (e) {
        let msg = e.message;
        if (/already exists|duplicate|unique/i.test(msg)) {
          msg = 'A token with that name already exists';
        } else if (fromAuthWizard && e.status === 403) {
          msg = 'Token creation is restricted — paste an existing token or ask an admin to create one for you.';
        }
        if (fromAuthWizard) this.authError = msg;
        else this.toast('error', 'Create failed', msg);
      }
    },

    async revokeToken(id) {
      if (!confirm('Revoke this token? Any sessions using it will stop working.')) return;
      try {
        await api('DELETE', `/api/tokens/${id}`);
        await this.loadTokens();
        this.toast('success', 'Token revoked');
      } catch (e) {
        this.toast('error', 'Revoke failed', e.message);
      }
    },

    // ===========================================================
    // NOTIFICATIONS – WEBHOOK HOOKS
    // ===========================================================
    async loadHooks() {
      try { this.hooks = await api('GET', '/api/notifications'); } catch {}
    },

    openNewHookModal() {
      this.hookModal = { name: '', channel: 'generic', url: '', events: ['run.failed', 'run.error'], secret: '', subjectTemplate: '', bodyTemplate: '' };
      this.showHookModal = true;
    },

    toggleHookEvent(event) {
      const idx = this.hookModal.events.indexOf(event);
      if (idx >= 0) this.hookModal.events.splice(idx, 1);
      else this.hookModal.events.push(event);
    },

    async saveHook() {
      const m = this.hookModal;
      if (!m.name || !m.url || !m.events.length) return;
      try {
        await api('POST', '/api/notifications', {
          name: m.name, channel: m.channel, url: m.url,
          events: m.events,
          secret: m.channel === 'generic' ? (m.secret || null) : null,
          subject_template: m.channel === 'email' ? (m.subjectTemplate || null) : null,
          body_template: m.channel === 'email' ? (m.bodyTemplate || null) : null,
        });
        await this.loadHooks();
        this.showHookModal = false;
        this.toast('success', (m.channel === 'email' ? 'Email alert' : 'Webhook') + ' saved', m.name);
      } catch (e) {
        this.toast('error', 'Save failed', e.message);
      }
    },

    async deleteHook(id) {
      if (!confirm('Delete this notification hook?')) return;
      try {
        await api('DELETE', `/api/notifications/${id}`);
        await this.loadHooks();
        this.toast('success', 'Notification hook deleted');
      } catch (e) {
        this.toast('error', 'Delete failed', e.message);
      }
    },

    async toggleHookEnabled(hook) {
      try {
        await api('PATCH', `/api/notifications/${hook.id}`, { enabled: !hook.enabled });
        await this.loadHooks();
      } catch (e) {
        this.toast('error', 'Update failed', e.message);
      }
    },

    async testHook(id) {
      try {
        await api('POST', `/api/notifications/${id}/test`);
        this.toast('success', (this.hooks.find(h => h.id === id)?.channel === 'email') ? 'Test email sent' : 'Test ping sent');
      } catch (e) {
        this.toast('error', 'Ping failed', e.message);
      }
    },

    getSchemaConnections(configId) {
      const cfg = this.configs.find(c => c.id === configId);
      if (!cfg) return [];
      const d = cfg.config_data || {};
      const conns = [];
      const mainType = d.db_type || 'mssql';
      const mainHost = d.db_host || 'default';
      const mainDb = d.db_name || '';
      conns.push({ name: '', label: `Main DB: ${mainDb || mainHost} (${mainType})` });
      if (d.connections && typeof d.connections === 'object') {
        for (const [name, conn] of Object.entries(d.connections)) {
          const type = conn.db_type || mainType;
          const host = conn.db_host || mainHost;
          const db = conn.db_name || host;
          conns.push({ name, label: `Connection: ${name} (${db} / ${type})` });
        }
      }
      return conns;
    },

    async openSchemaExplorer(cfg, connectionName = null) {
      // Only the "Browse Schema" button calls this with connectionName omitted
      // (null), to toggle the panel closed on a re-click of the same row. The
      // connection dropdown's @change always passes a real string ("" for Main
      // DB, or a named connection) -- and by the time this handler runs,
      // x-model has *already* written that same string into
      // schemaExplorerConnection. Comparing connectionName against
      // schemaExplorerConnection here was therefore always true for a
      // dropdown-driven call (native "change" events only fire when the value
      // actually differs from before), so every connection switch matched this
      // guard and closed the panel instead of loading the newly picked
      // connection. Only treat this as a toggle-close when it's the
      // button's null-connectionName call.
      if (this.schemaExplorerId === cfg.id && connectionName === null) {
        this.closeSchemaExplorer();
        return;
      }
      this.schemaExplorerId = cfg.id;
      this.schemaExplorerConnection = connectionName || '';
      this.schemaExplorerData = [];
      this.schemaExpandedSchemas = {};
      this.schemaExpandedTables = {};
      this.schemaTablePreviews = {};
      this.schemaExplorerLoading = true;
      try {
        const qs = connectionName ? `?connection_name=${encodeURIComponent(connectionName)}` : '';
        this.schemaExplorerData = await api('GET', `/api/configs/${cfg.id}/schema${qs}`);
        const schemas = [...new Set(this.schemaExplorerData.map(t => t.schema))];
        this.schemaExpandedSchemas = Object.fromEntries(schemas.map(s => [s, true]));
      } catch (e) {
        // Keep the panel open on failure. It already renders a "No tables found or
        // connection failed." message for an empty result, and closing it here threw
        // the user back to the config list -- losing the connection they picked and
        // hiding that message, so a bad connection looked like the button did nothing.
        this.toast('error', 'Schema load failed', e.message);
        this.schemaExplorerData = [];
      } finally {
        this.schemaExplorerLoading = false;
      }
    },

    closeSchemaExplorer() {
      this.schemaExplorerId = null;
      this.schemaExplorerConnection = '';
      this.schemaExplorerData = [];
      this.schemaTablePreviews = {};
    },

    toggleSchemaGroup(schema) {
      this.schemaExpandedSchemas[schema] = !this.schemaExpandedSchemas[schema];
    },

    toggleSchemaTable(key) {
      this.schemaExpandedTables[key] = !this.schemaExpandedTables[key];
    },

    async previewSchemaTable(configId, schema, table) {
      const key = `${schema}.${table}`;
      this.schemaTablePreviews = { ...this.schemaTablePreviews, [key]: 'loading' };
      try {
        const cfg = this.configs.find(c => c.id === configId);
        let dbType = 'mssql';
        if (cfg) {
          const d = cfg.config_data || {};
          const connName = this.schemaExplorerConnection;
          if (connName && d.connections && d.connections[connName]) {
            dbType = d.connections[connName].db_type || d.db_type || 'mssql';
          } else {
            dbType = d.db_type || 'mssql';
          }
        }
        let query = '';
        if (dbType === 'mssql') {
          query = `SELECT * FROM [${schema}].[${table}]`;
        } else {
          query = `SELECT * FROM "${schema}"."${table}"`;
        }
        const result = await api('POST', `/api/configs/${configId}/preview-query`, {
          query: query,
          limit: 50,
          connection_name: this.schemaExplorerConnection || undefined,
        });
        this.schemaTablePreviews = { ...this.schemaTablePreviews, [key]: result };
      } catch (e) {
        this.schemaTablePreviews = { ...this.schemaTablePreviews, [key]: `error:${e.message}` };
      }
    },

    useTableInJob(schema, table) {
      const cfg = this.configs.find(c => c.id === this.schemaExplorerId);
      let dbType = 'mssql';
      if (cfg) {
        const d = cfg.config_data || {};
        const connName = this.schemaExplorerConnection;
        if (connName && d.connections && d.connections[connName]) {
          dbType = d.connections[connName].db_type || d.db_type || 'mssql';
        } else {
          dbType = d.db_type || 'mssql';
        }
      }
      const query = dbType === 'mssql' ? `SELECT * FROM [${schema}].[${table}]` : `SELECT * FROM "${schema}"."${table}"`;
      sessionStorage.setItem('etl_pending_query', query);
      this.activeTab = 'launch';
      this.$nextTick(() => this.openNewJobModal());
      this.toast('info', 'Query pre-filled', 'Finish the job setup');
    },

    };
  };
})(window);
