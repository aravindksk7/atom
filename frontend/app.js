/* ETL Framework – full 6-tab SPA */

const API = window.ETL_API_BASE || '';
const APP_CONFIG = window.ETL_APP_CONFIG || {};
const isTerminalStatusValue = APP_CONFIG.isTerminalStatusValue || ((status) =>
  ['PASSED', 'FAILED', 'SLOW', 'ERROR', 'COMPLETED', 'CANCELLED', 'BLOCKED'].includes(String(status || '').toUpperCase()));
const highlightMatch = APP_CONFIG.highlightMatch || ((text, query) => {
  const safe = (text || '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  if (!query.trim()) return safe;
  const escapedQ = query.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return safe.replace(new RegExp(`(${escapedQ})`, 'gi'), '<mark class="log-highlight">$1</mark>');
});
const logLevelClass = APP_CONFIG.logLevelClass || ((level) => {
  const value = (level || '').toUpperCase();
  if (value === 'ERROR') return 'log-level-error';
  if (value === 'WARNING' || value === 'WARN') return 'log-level-warn';
  if (value === 'INFO') return 'log-level-info';
  if (value === 'DEBUG') return 'log-level-debug';
  return 'log-level-trace';
});
const HELP_METHODS = window.ETL_HELP_METHODS || {
  showHelp() {},
  backendHint() { return ''; },
  initKeyboardShortcuts() {},
};

function normalizeToken(raw) {
  let token = String(raw || '').trim();
  token = token.replace(/^Authorization\s*:\s*/i, '').trim();
  token = token.replace(/^["']+|["']+$/g, '').trim();
  while (/^Bearer\s+/i.test(token)) {
    token = token.replace(/^Bearer\s+/i, '').trim();
  }
  return token;
}

function readStoredBool(key) {
  try {
    return localStorage.getItem(key) === 'true';
  } catch (_) {
    return false;
  }
}

async function api(method, path, body) {
  const token = normalizeToken(sessionStorage.getItem('etl_token'));
  const headers = { 'Content-Type': 'application/json' };
  if (token) headers['Authorization'] = 'Bearer ' + token;
  const opts = { method, headers };
  if (body !== undefined) opts.body = JSON.stringify(body);
  const resp = await fetch(API + path, opts);
  if (resp.status === 204) return null;
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: resp.statusText }));
    const error = new Error(apiErrorMessage(err.detail ?? err, resp.statusText));
    error.status = resp.status;
    error.detail = err.detail ?? err;
    throw error;
  }
  return resp.json();
}

function apiErrorMessage(detail, fallback = 'Request failed') {
  if (!detail) return fallback;
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) {
    return detail.map(item => apiErrorMessage(item, '')).filter(Boolean).join('; ') || fallback;
  }
  if (typeof detail === 'object') {
    if (detail.message) return String(detail.message);
    if (detail.error) return String(detail.error);
    if (detail.error_type && detail.field_name) return `${detail.field_name}: ${detail.error_type}`;
    if (detail.errors) return apiErrorMessage(detail.errors, fallback);
    try { return JSON.stringify(detail); } catch (_) { return fallback; }
  }
  return String(detail);
}

async function apiBlob(path) {
  const token = normalizeToken(sessionStorage.getItem('etl_token'));
  const headers = token ? { 'Authorization': 'Bearer ' + token } : {};
  const resp = await fetch(API + path, { headers });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: resp.statusText }));
    const error = new Error(apiErrorMessage(err.detail ?? err, resp.statusText));
    error.status = resp.status;
    throw error;
  }
  return {
    blob: await resp.blob(),
    disposition: resp.headers.get('content-disposition') || '',
    savedPath: decodeURIComponent(resp.headers.get('x-saved-path') || ''),
    saveError: decodeURIComponent(resp.headers.get('x-save-error') || ''),
  };
}

async function apiPaged(path) {
  const token = normalizeToken(sessionStorage.getItem('etl_token'));
  const headers = token ? { 'Authorization': 'Bearer ' + token } : {};
  const resp = await fetch(API + path, { headers });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: resp.statusText }));
    const error = new Error(apiErrorMessage(err.detail ?? err, resp.statusText));
    error.status = resp.status;
    throw error;
  }
  const items = await resp.json();
  return {
    items,
    total: parseInt(resp.headers.get('x-total-count') || String(items.length), 10),
    storedComplete: resp.headers.get('x-stored-complete') === 'true',
  };

}

function triggerDownload(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

// ---------------------------------------------------------------------------
// <select> elements whose <option>s come from x-for
// ---------------------------------------------------------------------------
// Alpine applies x-model to a <select> while walking that element -- which is
// before a nested <template x-for> has produced any <option>. Assigning a value
// to an option-less select silently no-ops; the options render a moment later
// and the browser falls back to the first one. Component state stays correct,
// so nothing ever re-triggers x-model and the control is left displaying the
// wrong choice -- a saved timezone reading back as "UTC", a picked config
// reading back as "— None —" every time an x-if tab subtree remounts.
//
// Watching for the options themselves repairs every such select at once,
// including ones added by markup written later, instead of each one needing its
// own $nextTick re-sync that new markup has to remember to repeat.
document.addEventListener('alpine:init', () => {
  const resync = (select) => {
    const expr = select.getAttribute('x-model');
    if (!expr) return;
    let want;
    try {
      want = window.Alpine.evaluate(select, expr);
    } catch (_) {
      return;
    }
    // Nullish/empty is "nothing chosen" -- the browser's own fallback to the
    // first option (— None —, — Select —) already renders that correctly.
    if (want === null || want === undefined || want === '') return;
    const value = String(want);
    if (select.value === value) return;
    // Never blank the control: assigning a value no option carries clears the
    // selection outright, which reads worse than the fallback being corrected.
    if (!Array.from(select.options).some((o) => o.value === value)) return;
    select.value = value;
  };
  new MutationObserver((records) => {
    for (const record of records) {
      if (record.addedNodes.length && record.target instanceof HTMLSelectElement) {
        resync(record.target);
      }
    }
  }).observe(document.documentElement, { childList: true, subtree: true });
});

function app() {
  return _appRaw();
}

function _appRaw() {
  // Compare feature slice is merged in from features/compare.js (window.ETL_FEATURE_COMPARE).
  // Merged with Object.defineProperties (not Object.assign) because Object.assign
  // reads each `get x()` accessor below immediately and copies the *value* it
  // returned at that instant, freezing computed properties (filteredJobList,
  // jobCatalogCountLabel, etc.) as one-time snapshots that never update again.
  // defineProperties copies the accessor itself, so it keeps recomputing on access.
  const core = {
    // -----------------------------------------------------------
    // Navigation
    // -----------------------------------------------------------
    currentView: 'home',
    tabs: [
      { id: 'home', label: 'Home', group: null,
        icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 9l9-7 9 7v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"></path><polyline points="9 22 9 12 15 12 15 22"></polyline></svg>' },
      { id: 'config',   label: 'Config', group: 'setup',
        icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"></circle><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"></path></svg>' },
      { id: 'adapters', label: 'Adapters', group: 'setup',
        icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 2v6M15 2v6M6 8h12l-1 5a5 5 0 0 1-10 0L6 8z"></path><path d="M10 19v3M14 19v3"></path></svg>' },
      { id: 'aws', label: 'AWS', group: 'setup',
        icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 15a4 4 0 0 0 4 4h9a5 5 0 0 0 1-9.9A6 6 0 0 0 5 9a4 4 0 0 0-2 6z"></path></svg>' },
      { id: 'gcp', label: 'Google Cloud', group: 'setup',
        icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 10h-1.26A8 8 0 1 0 9 20h9a5 5 0 0 0 0-10z"></path></svg>' },
      { id: 'contracts', label: 'Contracts', group: 'setup',
        icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path><polyline points="14 2 14 8 20 8"></polyline><path d="M9 15l2 2 4-4"></path></svg>' },
      { id: 'file-servers', label: 'File Servers', group: 'setup',
        icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="20" height="8" rx="2"></rect><rect x="2" y="13" width="20" height="8" rx="2"></rect><line x1="6" y1="7" x2="6.01" y2="7"></line><line x1="6" y1="17" x2="6.01" y2="17"></line></svg>' },
      { id: 'pass-rules', label: 'Pass Rules', group: 'setup',
        icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z"></path><path d="M8.5 12l2.5 2.5 4.5-5"></path></svg>' },
      { id: 'jobs',     label: 'Launch', group: 'execution',
        icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="5 3 19 12 5 21 5 3"></polygon></svg>' },
      { id: 'sequences', label: 'Sequences', group: 'execution',
        icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="6" cy="6" r="3"></circle><circle cx="18" cy="18" r="3"></circle><path d="M9 6h6a3 3 0 0 1 3 3v6"></path></svg>' },
      { id: 'monitor',  label: 'Monitor', group: 'execution',
        icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="22 12 18 12 15 21 9 3 6 12 2 12"></polyline></svg>' },
      { id: 'history',  label: 'History', group: 'analysis',
        icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"></circle><polyline points="12 6 12 12 16 14"></polyline></svg>' },
      { id: 'ci-runs', label: 'CI Runs', group: 'analysis',
        icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 17l6-6-6-6"></path><path d="M12 19h8"></path></svg>' },
      { id: 'reports',  label: 'Reports', group: 'analysis',
        icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="20" x2="18" y2="10"></line><line x1="12" y1="20" x2="12" y2="4"></line><line x1="6" y1="20" x2="6" y2="14"></line></svg>' },
      { id: 'scheduler-reports', label: 'Scheduler Reports', group: 'analysis',
        icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 3v18h18"></path><path d="M7 14l3-3 3 2 5-7"></path></svg>' },
      { id: 'differences', label: 'Differences', group: 'analysis',
        icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="8"></circle><line x1="21" y1="21" x2="16.65" y2="16.65"></line></svg>' },
      { id: 'compare',  label: 'Compare', group: 'analysis',
        icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="17 1 21 5 17 9"></polyline><path d="M3 5h18"></path><polyline points="7 23 3 19 7 15"></polyline><path d="M21 19H3"></path></svg>' },
      { id: 'logs', label: 'Logs', group: 'system',
        icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 17 10 11 4 5"></polyline><line x1="12" y1="19" x2="20" y2="19"></line></svg>' },
      { id: 'import-export', label: 'Import/Export', group: 'system',
        icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path><polyline points="7 10 12 15 17 10"></polyline><line x1="12" y1="15" x2="12" y2="3"></line></svg>' },
      { id: 'help', label: 'Help', group: 'system',
        icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"></circle><path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"></path><line x1="12" y1="17" x2="12.01" y2="17"></line></svg>' },
    ],
    tabGroups: [
      { id: 'setup', label: 'Setup' },
      { id: 'execution', label: 'Execution' },
      { id: 'analysis', label: 'Analysis' },
      { id: 'system', label: 'System' },
    ],
    apiOk: false,
    sidebarCollapsed: readStoredBool('etl_sidebar_collapsed'),

    // -----------------------------------------------------------
    // Auth setup wizard
    // -----------------------------------------------------------
    showAuthModal: false,
    authTokenName: '',
    authPasteValue: '',
    authError: '',
    authCreatedToken: null,
    authInitialized: true,
    activeTokenName: '',
    activeTokenIsAdmin: false,
    storedTokenValue: normalizeToken(sessionStorage.getItem('etl_token')),

    // -----------------------------------------------------------
    // Help center
    // -----------------------------------------------------------
    helpSearch: '',
    helpSections: (window.ETL_HELP && window.ETL_HELP.sections) || [],
    helpActiveId: (window.ETL_HELP && window.ETL_HELP.sections && window.ETL_HELP.sections[0] && window.ETL_HELP.sections[0].id) || '',

    // -----------------------------------------------------------
    // Diagnostics
    // -----------------------------------------------------------
    diagnosticsOpen: false,
    diagnosticsLoading: false,
    diagnosticsData: null,
    diagnosticsError: '',
    diagnosticsIncludeLogs: false,

    // Monitor state/methods moved to features/monitor.js (merged in app())

    // History / Profile & Schema / Trends / Lineage / Mismatch distribution
    // state moved to features/history.js (merged in app())

    // Adapters – SAP BO / Automic / SAP DS state moved to features/adapters.js
    // (merged in app())

    // Reports tab state moved to features/reports.js (merged in app())

    // Differences Explorer tab state moved to features/differences.js
    // (merged in app())

    // Reports tab logs-subtab state (allLogEvents*, logFilter*) moved to
    // features/reports.js (merged in app())

    // Global Logs tab state (globalLogEvents*, globalLogFilter*,
    // globalLogRunId, globalLogsPollTimer) moved to features/logs.js
    // (merged in app())

    // -----------------------------------------------------------
    // Mismatch drawer
    // -----------------------------------------------------------
    drawer: {
      show: false,
      loading: false,
      runId: '',
      result: null,
      rows: [],
      offset: 0,
    },

    // Inline mismatch expand (History detail) state moved to
    // features/history.js (merged in app())

      // Compare state/methods moved to features/compare.js (merged in app())

    // Schema Explorer (Config tab)
    schemaExplorerId: null,
    schemaExplorerData: [],
    schemaExplorerLoading: false,
    schemaExpandedSchemas: {},
    schemaExpandedTables: {},
    schemaTablePreviews: {},

    pastPairs: [],
    pastPairsLoading: false,

    acceptForms: {},
    mismatchDecisionForm: { open: false, scope: null, decision: null, note: '', saving: false },

    // -----------------------------------------------------------
    // Regional — app-wide timezone
    // -----------------------------------------------------------
    appTimezone: 'UTC',
    timezoneOpen: false,
    timezoneDraft: 'UTC',
    timezoneSaving: false,
    boDownloadDir: '',
    boDownloadDirOpen: false,
    boDownloadDirDraft: '',
    boDownloadDirSaving: false,

    // -----------------------------------------------------------
    // SMTP – outbound mail relay for email notification hooks
    // -----------------------------------------------------------
    smtpOpen: false,
    smtpSaving: false,
    smtpTesting: false,
    smtpTestTo: '',
    smtpSaved: { host: '', port: 587, from: '', user: '', password_set: false, use_tls: true },
    smtpDraft: { host: '', port: 587, from: '', user: '', password: '', use_tls: true },
    timezoneOptions: [
      'UTC',
      'America/New_York', 'America/Chicago', 'America/Denver', 'America/Los_Angeles',
      'America/Anchorage', 'America/Sao_Paulo', 'America/Mexico_City', 'America/Toronto',
      'Europe/London', 'Europe/Dublin', 'Europe/Paris', 'Europe/Berlin', 'Europe/Madrid',
      'Europe/Rome', 'Europe/Amsterdam', 'Europe/Moscow', 'Europe/Istanbul',
      'Asia/Kolkata', 'Asia/Dubai', 'Asia/Karachi', 'Asia/Dhaka', 'Asia/Bangkok',
      'Asia/Shanghai', 'Asia/Hong_Kong', 'Asia/Singapore', 'Asia/Tokyo', 'Asia/Seoul',
      'Australia/Sydney', 'Australia/Perth', 'Pacific/Auckland',
    ],

    // -----------------------------------------------------------
    // Toast
    // -----------------------------------------------------------
    toasts: [],
    _toastSeq: 0,
    // Set when the server rejects a file path outside SERVER_FILE_ALLOWED_DIRS;
    // shown as a persistent panel because a toast fades before it can be read.
    serverPathHelp: null,

    compareTemplates: [],
    activeCompareTemplate: '',
    showCompareTemplatePanel: false,
    newCompareTemplateName: '',
    predefinedCompareTemplates: APP_CONFIG.predefinedCompareTemplates || [],

    boSaveAsBaseline: false,
    boLastUsedSourceTypes: { a: '', b: '' },

    quickCompareMode: false,

    showMismatchChart: false,
    mismatchChartType: 'column',
    mismatchChartData: null,

    mismatchStatusFilter: 'ALL',

    showingHelp: false,
    helpTitle: '',
    helpContent: '',

    // ===========================================================
    // INIT
    // ===========================================================
    onTabEnter(id) {
      this.currentView = id;
      if (id === 'contracts') this.loadContracts();
      if (id === 'ci-runs') this.loadCiRuns();
      if (id === 'sequences') this.loadSequences();
      if (id === 'scheduler-reports') this.startSchedulerReportPolling();
      else this.stopSchedulerReportPolling();
      if (id === 'logs') this.startGlobalLogsPolling();
      else this.stopGlobalLogsPolling();
      if (id === 'import-export') this.loadBundleList();
      if (id === 'help') this.loadHelpContent();
    },

    // help-content.js is 64KB of static copy for a tab most users never
    // open, so it is injected on first visit instead of at boot. It sets
    // window.ETL_HELP (see that file's header comment). app.js reads that
    // global into helpSections/helpActiveId at construction time, which now
    // happens before the script exists -- so those two properties are
    // re-assigned here once it lands. On failure _helpContentPromise is
    // cleared so the next open retries.
    loadHelpContent() {
      if (this.helpSections.length) return Promise.resolve();
      if (this._helpContentPromise) return this._helpContentPromise;
      this._helpContentPromise = new Promise((resolve, reject) => {
        const el = document.createElement('script');
        el.src = 'help-content.js';
        el.onload = resolve;
        el.onerror = () => reject(new Error('help-content.js failed to load'));
        document.head.appendChild(el);
      }).then(() => {
        const sections = (window.ETL_HELP && window.ETL_HELP.sections) || [];
        this.helpSections = sections;
        if (!this.helpActiveId && sections[0]) this.helpActiveId = sections[0].id;
      }).catch((e) => {
        this._helpContentPromise = null;
        this.toast('error', 'Help unavailable', e.message);
      });
      return this._helpContentPromise;
    },

    async init() {
      // The user's collapse preference is theirs above 1024px. Below it there
      // isn't room for the 232px rail, so the sidebar is forced collapsed and
      // the preference is restored on the way back up. Labels are bound with
      // x-show, so this cannot be done in CSS alone.
      let widthPreference = this.sidebarCollapsed;
      const narrow = window.matchMedia('(max-width: 1024px)');
      const applyWidth = (matches) => {
        this.sidebarCollapsed = matches ? true : widthPreference;
      };
      this.$watch('sidebarCollapsed', (v) => {
        if (!narrow.matches) {
          widthPreference = v;
          try { localStorage.setItem('etl_sidebar_collapsed', String(v)); } catch (_) {}
        }
      });
      narrow.addEventListener('change', (e) => applyWidth(e.matches));
      applyWidth(narrow.matches);
      this.initDialogFocusWatchers();
      this.storedTokenValue = normalizeToken(sessionStorage.getItem('etl_token'));
      await Promise.all([
        this.loadAuthSetupStatus(),
        this.loadTimezoneSetting(),
      ]);
      if (this.storedTokenValue) sessionStorage.setItem('etl_token', this.storedTokenValue);
      if (this.storedToken) {
        const tokenValid = await this.resolveActiveTokenName({ verify: true, clearInvalid: true });
        if (tokenValid) {
          await this.loadAll();
          this.loadTokens();
          this.loadHooks();
          this.loadSchedules();
        }
      }
      if (!this.storedToken && !this.authInitialized) this.showAuthModal = true;
      this.startPolling();
      try {
        await api('GET', '/api/health');
        this.apiOk = true;
      } catch {
        this.apiOk = false;
      }
      this.loadSessionSettings();
      this._loadJobTemplatesFromStorage();
      this.loadCompareTemplates();
      this.initKeyboardShortcuts();
      this.$watch('launchSettings.config_id', () => {
        this.launchSettings.source_connection = null;
        this.launchSettings.target_connection = null;
      });
      this.$watch('sqlConfigA', () => { this.sqlConnectionA = null; });
      this.$watch('sqlConfigB', () => { this.sqlConnectionB = null; });
      this.initSessionSettingsPersistence();
      if (window.location.hash) {
        const rawHash = window.location.hash.replace('#', '');
        const hashView = rawHash === 'launch' ? 'jobs' : rawHash;
        if (hashView && this.tabs && this.tabs.some(t => t.id === hashView)) {
          this.onTabEnter(hashView);
        }
      }
      window.addEventListener('hashchange', () => {
        const rawHash = window.location.hash.replace('#', '');
        const hashView = rawHash === 'launch' ? 'jobs' : rawHash;
        if (hashView && this.tabs && this.tabs.some(t => t.id === hashView)) {
          this.onTabEnter(hashView);
        }
      });
      this._applyDeepLink();
    },

    initDialogFocusWatchers() {
      const dialogs = [
        ['showAuthModal', 'authDialog', () => this.closeAuthModal()],
        ['drawer.show', 'drawerDialog', () => { this.drawer.show = false; }],
        ['showContractModal', 'contractDialog', () => { this.showContractModal = false; }],
        ['showResolveModal', 'contractResolveDialog', () => { this.showResolveModal = false; }],
        ['showContractImport', 'contractImportDialog', () => { this.showContractImport = false; }],
        ['showingHelp', 'helpDialog', () => { this.showingHelp = false; }],
        ['passRuleModal.show', 'passRuleDialog', () => { this.passRuleModal.show = false; }],
        ['bulkDecisionForm.open', 'bulkDecisionDialog', () => this.closeBulkDecisionForm()],
        ['mismatchDecisionForm.open', 'mismatchDecisionDialog', () => this.closeMismatchDecisionForm()],
        ['showConfigModal', 'configDialog', () => { this.showConfigModal = false; }],
        ['showHookModal', 'hookDialog', () => { this.showHookModal = false; }],
        ['stepReleaseModal.show', 'stepReleaseDialog', () => { this.stepReleaseModal.show = false; }],
        ['showJobModal', 'jobDialog', () => { this.showJobModal = false; }],
        ['showScheduleModal', 'scheduleDialog', () => { this.showScheduleModal = false; }],
        ['showBOJobModal', 'boJobDialog', () => { this.showBOJobModal = false; }],
        ['showDSJobModal', 'dsJobDialog', () => { this.showDSJobModal = false; }],
        ['showSelectionModal', 'selectionDialog', () => { this.showSelectionModal = false; }],
        ['showLaunchSelectionModal', 'launchSelectionDialog', () => { this.showLaunchSelectionModal = false; }],
        ['showCiIntegrationModal', 'ciIntegrationDialog', () => { this.showCiIntegrationModal = false; }],
        ['showSelectionRunsModal', 'selectionRunsDialog', () => { this.showSelectionRunsModal = false; }],
        ['schedulerReportEditing', 'schedulerReportDialog', () => { this.schedulerReportEditing = null; }],
      ];
      dialogs.forEach(([state, ref, closeFn]) => {
        this._dialogFocus = this._dialogFocus || {};
        const dialogState = this._dialogFocus[ref] || (this._dialogFocus[ref] = {});
        dialogState.state = state;
        this.$watch(state, (open) => this.syncDialogFocus(ref, open, closeFn));
      });
    },

    syncDialogFocus(refName, isOpen, closeFn) {
      this._dialogFocus = this._dialogFocus || {};
      const state = this._dialogFocus[refName] || (this._dialogFocus[refName] = {});
      if (isOpen) {
        state.trigger = document.activeElement instanceof HTMLElement ? document.activeElement : null;
        this.$nextTick(() => {
          const dialog = this.$refs && this.$refs[refName];
          if (!dialog) return;
          state.cleanup?.();
          state.cleanup = this.setupDialogFocusTrap(dialog, closeFn);
        });
        return;
      }
      state.cleanup?.();
      state.cleanup = null;
      this.$nextTick(() => this.restoreDialogFocus(state.trigger));
    },

    setupDialogFocusTrap(dialog, closeFn) {
      const focusableSelector = [
        'a[href]', 'button:not([disabled])', 'textarea:not([disabled])',
        'input:not([disabled]):not([type="hidden"])', 'select:not([disabled])',
        '[tabindex]:not([tabindex="-1"])'
      ].join(',');
      const getFocusable = () => Array.from(dialog.querySelectorAll(focusableSelector))
        .filter((el) => el instanceof HTMLElement && !el.hasAttribute('disabled') && el.offsetParent !== null);
      if (!dialog.hasAttribute('tabindex')) dialog.setAttribute('tabindex', '-1');
      const focusables = getFocusable();
      (focusables[0] || dialog).focus({ preventScroll: true });
      const onKeyDown = (e) => {
        if (e.key === 'Escape') {
          e.preventDefault();
          e.stopPropagation();
          closeFn();
          return;
        }
        if (e.key !== 'Tab') return;
        const items = getFocusable();
        if (!items.length) {
          e.preventDefault();
          dialog.focus({ preventScroll: true });
          return;
        }
        const first = items[0];
        const last = items[items.length - 1];
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      };
      dialog.addEventListener('keydown', onKeyDown);
      return () => dialog.removeEventListener('keydown', onKeyDown);
    },

    restoreDialogFocus(trigger) {
      if (trigger && trigger.isConnected && typeof trigger.focus === 'function') {
        trigger.focus({ preventScroll: true });
        return;
      }
      if (!document.body.hasAttribute('tabindex')) document.body.setAttribute('tabindex', '-1');
      document.body.focus({ preventScroll: true });
    },

    // ===========================================================
    // TOAST helpers
    // ===========================================================
    toast(type, title, msg = '') {
      if (type === 'error' && this._noteServerPathError(msg, title)) return;
      const id = ++this._toastSeq;
      this.toasts.push({ id, type, title, msg, fading: false });
      setTimeout(() => {
        const t = this.toasts.find(x => x.id === id);
        if (t) t.fading = true;
        setTimeout(() => { this.toasts = this.toasts.filter(x => x.id !== id); }, 350);
      }, 3500);
    },

    // Recognise the backend's "Invalid file path ... SERVER_FILE_ALLOWED_DIRS"
    // guidance and open the setup panel with it. Returns true when handled.
    _noteServerPathError(msg, title = '') {
      const text = String(msg || '');
      if (!/^Invalid file path/.test(text) || !/SERVER_FILE_ALLOWED_DIRS/.test(text)) return false;
      const cmd = text.match(/^(\$env:SERVER_FILE_ALLOWED_DIRS = .*|export SERVER_FILE_ALLOWED_DIRS=.*)$/m);
      const folder = text.match(/To allow the report folder (.+?), set SERVER_FILE_ALLOWED_DIRS/);
      this.serverPathHelp = {
        title: title || 'File path not allowed',
        message: text,
        summary: text.split(/\r?\n/)[0],
        command: cmd ? cmd[1] : '',
        folder: folder ? folder[1] : '',
        copied: false,
      };
      return true;
    },

    // Same, for a finished run whose result rows carry the path error (server
    // paths are read inside the background run for most compare types).
    _noteServerPathErrorInRun(run, title = '') {
      for (const r of (run?.results || [])) {
        if (this._noteServerPathError(r?.error_message, title)) return true;
      }
      return false;
    },

    async copyServerPathCommand() {
      if (!this.serverPathHelp?.command) return;
      try {
        await navigator.clipboard.writeText(this.serverPathHelp.command);
        this.serverPathHelp = { ...this.serverPathHelp, copied: true };
      } catch (_) {
        // Clipboard can be blocked (http, permissions); the command stays selectable.
      }
    },

    isAuthError(e) {
      return e?.status === 401 || /invalid or expired token|authorization header/i.test(e?.message || '');
    },

    handleAuthError(e) {
      if (!this.isAuthError(e)) return false;
      sessionStorage.removeItem('etl_token');
      this.closeAllRunStreams();
      this.storedTokenValue = '';
      this.activeTokenName = '';
      this.activeTokenIsAdmin = false;
      this.authError = 'Your API token was rejected. Create or paste a valid token.';
      this.showAuthModal = true;
      this.toast('error', 'API token rejected', 'Set up access again');
      return true;
    },

    async loadAll() {
      await Promise.allSettled([
        this.loadConfigs(),
        this.loadCustomVariables(),
        this.loadJobs(),
        this.loadRuns(),
      ]);
    },

    async loadAuthSetupStatus() {
      try {
        const status = await api('GET', '/api/auth/setup-status');
        this.authInitialized = Boolean(status.initialized);
      } catch {
        this.authInitialized = true;
      }
    },

    openAuthModal() {
      this.authError = '';
      this.showAuthModal = true;
    },

    closeAuthModal() {
      this.showAuthModal = false;
      this.authCreatedToken = null;
    },

    async activateToken() {
      const raw = normalizeToken(this.authPasteValue);
      if (!raw) {
        this.authError = 'Paste your token';
        return;
      }
      sessionStorage.setItem('etl_token', raw);
      this.closeAllRunStreams();
      this.storedTokenValue = raw;
      this.authPasteValue = '';
      this.authError = '';
      const valid = await this.resolveActiveTokenName({ verify: true });
      if (!valid) {
        sessionStorage.removeItem('etl_token');
        this.closeAllRunStreams();
        this.storedTokenValue = '';
        this.authError = 'Your API token was rejected. Paste a valid raw token.';
        this.showAuthModal = true;
        return;
      }
      this.closeAuthModal();
      await this.loadAll();
    },

    async verifyStoredToken({ clearInvalid = false } = {}) {
      if (!this.storedToken) return false;
      try {
        const verified = await api('GET', '/api/auth/verify');
        this.activeTokenName = verified.actor || '';
        this.activeTokenIsAdmin = Boolean(verified.is_admin);
        return true;
      } catch (e) {
        if (e?.status === 404) {
          try {
            this.configs = await api('GET', '/api/configs');
            this.activeTokenName = '';
            return true;
          } catch (fallbackError) {
            e = fallbackError;
          }
        }
        if (clearInvalid) {
          sessionStorage.removeItem('etl_token');
          this.closeAllRunStreams();
          this.storedTokenValue = '';
          this.activeTokenName = '';
          this.activeTokenIsAdmin = false;
        }
        return false;
      }
    },

    async resolveActiveTokenName({ verify = false, clearInvalid = false } = {}) {
      this.activeTokenName = '';
      this.activeTokenIsAdmin = false;
      if (!this.storedToken) return;
      if (verify) {
        const valid = await this.verifyStoredToken({ clearInvalid });
        if (!valid) return false;
        return true;
      }
      try {
        const tokens = await this.loadTokens();
        const active = (tokens || []).find(t => t.enabled);
        this.activeTokenName = active?.name || '';
        this.activeTokenIsAdmin = Boolean(active?.is_admin);
        return true;
      } catch {
        this.activeTokenName = '';
        this.activeTokenIsAdmin = false;
        return true;
      }
    },

    goToTokenManagement() {
      this.currentView = 'config';
      this.securityOpen = true;
      this.loadTokens();
    },

    async loadDiagnostics() {
      this.diagnosticsLoading = true;
      this.diagnosticsError = '';
      try {
        const qs = new URLSearchParams({ include_logs: String(Boolean(this.diagnosticsIncludeLogs)) });
        this.diagnosticsData = await api('GET', `/api/health/diagnostics?${qs}`);
      } catch (e) {
        this.diagnosticsError = e.message || 'Diagnostics failed';
      } finally {
        this.diagnosticsLoading = false;
      }
    },

    // Monitor methods moved to features/monitor.js (merged in app())

    // loadRuns, loadAudit, loadProfile, suggestDQRules, loadSchemaHistory,
    // viewRunDetail, downloadRunCsv, deleteRun moved to features/history.js
    // (merged in app())

    totalMismatches(r) {
      return (r.value_mismatch_count || 0) + (r.missing_in_target_count || 0) + (r.missing_in_source_count || 0);
    },

    mismatchStats(r) {
      return {
        value: r?.value_mismatch_count || 0,
        missingTarget: r?.missing_in_target_count || 0,
        missingSource: r?.missing_in_source_count || 0,
        total: this.totalMismatches(r || {}),
      };
    },

    mismatchBreakdownText(r) {
      const s = this.mismatchStats(r);
      const parts = [];
      const violations = r?.mismatch_summary?.pass_rules?.violations || 0;
      if (s.value > violations) parts.push(`${s.value - violations} value`);
      if (violations) parts.push(`${violations} rule violation`);
      if (s.missingTarget) parts.push(`${s.missingTarget} missing in target`);
      if (s.missingSource) parts.push(`${s.missingSource} missing in source`);
      return parts.length ? parts.join(' / ') : '0';
    },

    columnStatKey(scope, r) {
      return `${scope}:${r?.id ?? r?.query_name ?? 'result'}`;
    },

    columnStatsFor(r, scope = 'default') {
      const key = this.columnStatKey(scope, r);
      const filter = (this.columnStatFilters[key] || '').toLowerCase();
      const sort = this.columnStatSort[key] || { field: 'mismatch_count', dir: -1 };
      const rows = [...(r?.column_stats || [])].filter(row => {
        if (!filter) return true;
        return String(row.column || '').toLowerCase().includes(filter);
      });
      rows.sort((a, b) => {
        const av = a[sort.field];
        const bv = b[sort.field];
        if (typeof av === 'number' || typeof bv === 'number') {
          return ((Number(av) || 0) - (Number(bv) || 0)) * sort.dir;
        }
        return String(av || '').localeCompare(String(bv || '')) * sort.dir;
      });
      return rows;
    },

    setColumnStatSort(scope, r, field) {
      const key = this.columnStatKey(scope, r);
      const current = this.columnStatSort[key] || { field: 'mismatch_count', dir: -1 };
      const dir = current.field === field ? -current.dir : (field === 'column' ? 1 : -1);
      this.columnStatSort = { ...this.columnStatSort, [key]: { field, dir } };
    },

    matchPctText(value) {
      return value == null ? 'N/A' : `${Number(value).toFixed(2)}%`;
    },

    detailRowsLabel(rows, r) {
      const loaded = Array.isArray(rows) ? rows.length : 0;
      const total = this.totalMismatches(r || {});
      if (total > loaded) return `${loaded} detail rows shown of ${total} total mismatches`;
      return `${loaded} detail rows shown`;
    },

    filteredDetailLabel(rows, filterKey, filterState, r) {
      const shown = this.filteredDiff(rows || [], filterKey, filterState).length;
      const loaded = Array.isArray(rows) ? rows.length : 0;
      const total = this.totalMismatches(r || {});
      if (total > loaded) return `${shown} shown of ${loaded} loaded (${total} total)`;
      if (shown !== loaded) return `${shown} shown of ${loaded} loaded`;
      return `${shown} shown`;
    },

    // toggleOutcomeOverrideForm, passWithAgreedActions, removeOutcomeOverride,
    // selectedResultCount, toggleResultSelection, clearResultSelection,
    // selectAllResults, deselectAllResults, isResultSelected,
    // openBulkDecisionForm, closeBulkDecisionForm, submitBulkDecision,
    // renderChart moved to features/history.js (merged in app())

    // ===========================================================
    // MISMATCH DRAWER
    // ===========================================================
    async openMismatchDrawer(runId, result) {
      this.drawer = { show: true, loading: true, runId, result, rows: [], offset: 0 };
      await this._fetchMismatches();
    },

    async _fetchMismatches() {
      try {
        const rows = await api('GET',
          `/api/runs/${this.drawer.runId}/results/${this.drawer.result.id}/mismatches?limit=100&offset=${this.drawer.offset}`);
        this.drawer.rows = this.drawer.offset === 0 ? rows : [...this.drawer.rows, ...rows];
      } catch (e) {
        this.toast('error', 'Mismatches load failed', e.message);
      } finally {
        this.drawer.loading = false;
      }
    },

    async loadMoreMismatches() {
      this.drawer.offset += 100;
      this.drawer.loading = true;
      await this._fetchMismatches();
    },

    // toggleSampleRowsExpand, sampleRowColumns, toggleMismatchExpand,
    // loadMoreInlineMismatches moved to features/history.js (merged in app())

    // Compare methods moved to features/compare.js
    toggleAcceptForm(mismatchId) {
      if (this.acceptForms[mismatchId]?.open) {
        const copy = { ...this.acceptForms };
        delete copy[mismatchId];
        this.acceptForms = copy;
        return;
      }
      this.acceptForms = { ...this.acceptForms, [mismatchId]: { open: true, note: '' } };
    },

    async submitAccept(runId, resultId, mismatchId) {
      const form = this.acceptForms[mismatchId];
      if (!form || !form.note) return;
      try {
        const result = await api('PATCH',
          `/api/runs/${runId}/results/${resultId}/mismatches/${mismatchId}/accept`,
          { note: form.note });

        const patchRow = (m) => m.id === mismatchId
          ? { ...m, accepted: result.accepted, accepted_note: result.accepted_note, accepted_at: result.accepted_at, accepted_by: result.accepted_by }
          : m;
        if (this.expandedMismatches[resultId]) {
          this.expandedMismatches = {
            ...this.expandedMismatches,
            [resultId]: this.expandedMismatches[resultId].map(patchRow),
          };
        }
        if (this.drawer.result && this.drawer.result.id === resultId) {
          this.drawer.rows = this.drawer.rows.map(patchRow);
        }

        const copy = { ...this.acceptForms };
        delete copy[mismatchId];
        this.acceptForms = copy;
        if (result.result_status_updated) {
          this.toast('success', 'Test passed', 'All mismatches accepted');
          if (this.selectedRun && this.selectedRun.run_id === runId) {
            await this.viewRunDetail(runId);
          }
          await this.loadRuns();
        } else {
          this.toast('success', 'Accepted', 'Mismatch accepted');
        }
      } catch (e) {
        this.toast('error', 'Accept failed', e.message);
      }
    },

    async loadPastPairs() {
      this.pastPairsLoading = true;
      try {
        this.pastPairs = await api('GET', '/api/compare/pairs');
      } catch (e) {
        this.toast('error', 'Load pairs failed', e.message);
      } finally {
        this.pastPairsLoading = false;
      }
    },

    // Adapters (SAP BO / Automic / SAP DS) methods moved to features/adapters.js
    // (merged in app())

    // Reports tab methods (resetReportArtifacts, switchReportView,
    // loadReport, loadAllLogEvents, filteredLogEvents, loadRunMetrics,
    // metricsPassRate) moved to features/reports.js (merged in app()).
    // openReportTab/openRunTab/navigateToRunArtifact stay here — they're
    // called only from the History tab's run-detail markup, not from
    // Reports itself. highlightMatch/logLevelClass moved to app-config.js
    // as shared top-level utilities — see the const declarations above.

    // Differences Explorer tab methods (_applyDeepLink, selectDifferenceRun,
    // loadDifferenceInsights, selectDifferenceResult, differenceQueryString,
    // fetchDifferenceRows, applyDifferenceFilters, clearDifferenceFilters,
    // differenceTotalPages, nextDifferencePage, prevDifferencePage,
    // _renderDifferenceCharts) moved to features/differences.js (merged in
    // app()). openMismatchDecisionForm/closeMismatchDecisionForm/
    // submitMismatchDecision stay here — they're shared with the mismatch
    // drawer (scope: 'drawer', see decideAllPendingDrawerMismatches below),
    // not exclusive to the Differences tab.
    openMismatchDecisionForm(scope, decision) {
      this.mismatchDecisionForm = { open: true, scope, decision, note: '', saving: false };
    },

    closeMismatchDecisionForm() {
      this.mismatchDecisionForm = { open: false, scope: null, decision: null, note: '', saving: false };
    },

    async submitMismatchDecision() {
      const { scope, decision, note } = this.mismatchDecisionForm;
      const trimmed = (note || '').trim();
      if (!trimmed) {
        this.toast('warn', 'Reason required', 'Enter a reason before deciding these mismatches');
        return;
      }
      this.mismatchDecisionForm.saving = true;
      try {
        if (scope === 'diff') {
          const body = { decision, note: trimmed };
          if (this.diffSearch) body.search = this.diffSearch;
          if (this.diffColumn) body.column = this.diffColumn;
          if (this.diffType) body.mismatch_type = this.diffType;
          if (this.diffStatus) body.status = this.diffStatus;
          const result = await api('POST',
            `/api/runs/${this.diffRunId}/results/${this.diffResultId}/mismatches/bulk-decide`, body);
          this.closeMismatchDecisionForm();
          this.toast('success', `${result.decided_count} mismatch(es) ${decision}ed`,
            result.result_status_updated ? 'Test flipped to PASSED' : '');
          this.diffPage = 0;
          await this.fetchDifferenceRows();
          await this.loadDifferenceInsights();
        } else if (scope === 'drawer') {
          const body = { decision, note: trimmed, status: 'pending' };
          const result = await api('POST',
            `/api/runs/${this.drawer.runId}/results/${this.drawer.result.id}/mismatches/bulk-decide`, body);
          this.closeMismatchDecisionForm();
          this.toast('success', `${result.decided_count} mismatch(es) ${decision}ed`,
            result.result_status_updated ? 'Test flipped to PASSED' : '');
          this.drawer.offset = 0;
          this.drawer.loading = true;
          await this._fetchMismatches();
          if (result.decided_count > 0) await this.loadRuns();
        }
      } catch (e) {
        this.mismatchDecisionForm.saving = false;
        this.toast('error', 'Bulk decision failed', e.message);
      }
    },

    async openReportTab(runId) {
      await this.openRunTab(runId, 'report');
    },

    async openRunTab(runId, suffix) {
      try {
        const { blob } = await apiBlob(`/api/runs/${runId}/${suffix}`);
        const url = URL.createObjectURL(blob);
        window.open(url, '_blank');
        setTimeout(() => URL.revokeObjectURL(url), 60000);
      } catch (e) {
        this.toast('error', 'Failed to open', e.message);
      }
    },

    // highlightMatch()/logLevelClass() moved to app-config.js as shared
    // top-level utilities (APP_CONFIG.highlightMatch / .logLevelClass),
    // same pattern as isTerminalStatusValue above. Still called bare
    // (no `this.`) from index.html and from features/reports.js and
    // features/logs.js, resolving to the top-level const declared above.

    // loadGlobalLogs / filteredGlobalLogEvents / startGlobalLogsPolling /
    // stopGlobalLogsPolling moved to features/logs.js (merged in app())

    navigateToRunArtifact(runId, view) {
      this.resetReportArtifacts();
      this.reportRunId = runId;
      this.reportView = view;
      this.currentView = 'reports';
      this.reportLoaded = true;
      if (view === 'metrics') this.loadRunMetrics();
      if (view === 'logs') this.loadAllLogEvents();
    },

    setStoredToken(raw) {
      const token = normalizeToken(raw);
      if (token) {
        sessionStorage.setItem('etl_token', token);
        this.closeAllRunStreams();
        this.storedTokenValue = token;
        this.resolveActiveTokenName({ verify: true });
        this.loadAll();
        this.toast('success', 'Token saved', 'Will be used for all API calls');
      } else {
        sessionStorage.removeItem('etl_token');
        this.closeAllRunStreams();
        this.storedTokenValue = '';
        this.activeTokenName = '';
        this.activeTokenIsAdmin = false;
        this.toast('warn', 'Token cleared');
      }
    },

    get storedToken() {
      return this.storedTokenValue;
    },

    // ===========================================================
    // HOME – OVERVIEW STATS
    // ===========================================================
    get homeStats() {
      return {
        activeRuns: this.runs.filter(r => r.status === 'RUNNING').length,
        pendingRuns: this.runs.filter(r => r.status === 'PENDING').length,
        connectedEnvironments: this.configs.length,
        lastRunStatus: this.runs.length ? this.runs[0].status : null,
      };
    },

    get homeRecentRuns() {
      return this.runs.slice(0, 8);
    },

    get currentTabLabel() {
      return (this.tabs.find(t => t.id === this.currentView) || {}).label || '';
    },

    // ===========================================================
    // REGIONAL – APP-WIDE TIMEZONE
    // ===========================================================
    async loadTimezoneSetting() {
      try {
        const resp = await api('GET', '/api/settings');
        this.appTimezone = resp.timezone || 'UTC';
        this.boDownloadDir = resp.bo_download_dir || '';
        this.timezoneDraft = this.appTimezone;
        this.boDownloadDirDraft = this.boDownloadDir;
        this._applySmtpSettings(resp);
      } catch {}
    },

    _applySmtpSettings(resp) {
      this.smtpSaved = {
        host: resp.smtp_host || '', port: resp.smtp_port || 587, from: resp.smtp_from || '',
        user: resp.smtp_user || '', password_set: !!resp.smtp_password_set, use_tls: !!resp.smtp_use_tls,
      };
      this.smtpDraft = { ...this.smtpSaved, password: '' };
    },

    get smtpDirty() {
      const d = this.smtpDraft, s = this.smtpSaved;
      return d.host !== s.host || Number(d.port) !== Number(s.port) || d.from !== s.from ||
        d.user !== s.user || !!d.use_tls !== !!s.use_tls || !!d.password;
    },

    async saveSmtpSetting() {
      this.smtpSaving = true;
      try {
        const payload = {
          smtp_host: this.smtpDraft.host,
          smtp_port: Number(this.smtpDraft.port) || 587,
          smtp_from: this.smtpDraft.from,
          smtp_user: this.smtpDraft.user,
          smtp_use_tls: !!this.smtpDraft.use_tls,
        };
        // Blank password means "keep the one already saved" -- only send it when the user typed one.
        if (this.smtpDraft.password) payload.smtp_password = this.smtpDraft.password;
        const resp = await api('PUT', '/api/settings', payload);
        this._applySmtpSettings(resp);
        this.toast('success', 'SMTP settings saved');
      } catch (e) {
        this.toast('error', 'Failed to save SMTP settings', e.message || '');
      } finally {
        this.smtpSaving = false;
      }
    },

    async sendSmtpTest() {
      if (!this.smtpTestTo) return;
      this.smtpTesting = true;
      try {
        await api('POST', '/api/settings/smtp/test', { to: this.smtpTestTo });
        this.toast('success', 'Test email sent', `Check ${this.smtpTestTo}`);
      } catch (e) {
        this.toast('error', 'Test email failed', e.message || '');
      } finally {
        this.smtpTesting = false;
      }
    },

    async saveTimezoneSetting() {
      this.timezoneSaving = true;
      try {
        const resp = await api('PUT', '/api/settings', { timezone: this.timezoneDraft });
        this.appTimezone = resp.timezone;
        this.timezoneDraft = resp.timezone;
        this.toast('success', 'Timezone updated', `All timestamps now shown in ${resp.timezone}`);
      } catch (e) {
        this.toast('error', 'Failed to update timezone', e.message || '');
      } finally {
        this.timezoneSaving = false;
      }
    },

    async saveBoDownloadDirSetting() {
      this.boDownloadDirSaving = true;
      try {
        const resp = await api('PUT', '/api/settings', { bo_download_dir: this.boDownloadDirDraft });
        this.boDownloadDir = resp.bo_download_dir || '';
        // The server normalizes the path (e.g. forward slashes -> backslashes
        // on Windows), so re-sync the draft or the Save button stays enabled
        // after a successful save, looking like the save silently failed.
        this.boDownloadDirDraft = this.boDownloadDir;
        this.toast('success', 'Download directory updated',
          this.boDownloadDir
            ? `SAP BO downloads will also be saved to ${this.boDownloadDir}`
            : 'SAP BO downloads will go to the browser only');
      } catch (e) {
        this.toast('error', 'Failed to update download directory', e.message || '');
      } finally {
        this.boDownloadDirSaving = false;
      }
    },

    // setBaseline, badgeUrl, copyBadgeUrl, loadTrends, renderTrendsChart,
    // loadMismatchDist, loadSegmentDrill, segmentMax, isSegDrillBusy,
    // loadLineage, lineageSvg, loadCoverage, coverageColumns,
    // coverageLevelClass moved to features/history.js (merged in app())

    // ===========================================================
    // UTILITIES
    // ===========================================================
    // Human-readable handle for a run ("file compare · dev → prod · 00a638ef").
    // Derived server-side and delivered on the run DTO, so this stays a pure
    // read -- the report and the UI can never label the same run differently.
    // Falls back to the short id for payloads that carry no label (the progress
    // SSE stream, for one).
    runLabel(run) {
      if (!run) return '—';
      if (run.label) return run.label;
      return run.run_id ? run.run_id.substring(0, 8) + '…' : '—';
    },

    // Multi-file rows carry their file pair under __pair__ inside key_values.
    // Split it out so the key cell shows the row's identity and the pair reads
    // as its own chip -- see features/diff-search.js for the shared derivation.
    rowPairLabel(m) {
      return diffPairLabel(m && m.key_values);
    },

    rowKeyText(m) {
      return diffKeyWithoutPair(m && m.key_values);
    },

    fmtDate(iso) {
      if (!iso) return '—';
      // Treat bare ISO strings (no timezone suffix) as UTC so conversion below is correct
      const ts = /[Zz]|[+-]\d{2}:?\d{2}$/.test(iso) ? iso : iso + 'Z';
      const d = new Date(ts);
      if (isNaN(d.getTime())) return '—';
      try {
        return new Intl.DateTimeFormat([], {
          timeZone: this.appTimezone || 'UTC',
          year: 'numeric', month: 'numeric', day: 'numeric',
          hour: '2-digit', minute: '2-digit',
        }).format(d);
      } catch {
        // Unknown/unsupported timeZone value — fall back to browser-local rather than throwing
        return d.toLocaleDateString() + ' ' + d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
      }
    },

    statusBadgeClass(status) {
      const map = {
        PASSED:    'badge-green',
        FAILED:    'badge-red',
        SLOW:      'badge-amber',
        RUNNING:   'badge-blue',
        PENDING:   'badge-gray',
        ERROR:     'badge-rose',
        COMPLETED: 'badge-green',
        BLOCKED:   'badge-amber',
      };
      return 'badge ' + (map[status] || 'badge-gray');
    },

    // Every key loadSessionSettings() restores. Registered from init() *after*
    // that restore, so replaying saved values back into the component doesn't
    // immediately rewrite the same payload, and after the config_id watcher
    // above so a restored config keeps its connections instead of the watcher
    // nulling them and persisting the loss.
    //
    // Alpine's $watch JSON.stringify's the watched value, so naming the
    // launchSettings object is enough to see changes to its fields.
    initSessionSettingsPersistence() {
      [
        'launchSettings',
        'compareSubTab',
        'reconMode',
        'boSourceAType',
        'boSourceBType',
        'boKeyColumns',
        'boExcludeColumns',
        'historyFilterStatus',
        'historyFilterRunType',
      ].forEach((key) => this.$watch(key, () => this.saveSessionSettings()));
    },

    saveSessionSettings() {
      try {
        const settings = {
          launchSettings: { ...this.launchSettings },
          compareSubTab: this.compareSubTab,
          reconMode: this.reconMode,
          boSourceAType: this.boSourceAType,
          boSourceBType: this.boSourceBType,
          boKeyColumns: this.boKeyColumns,
          boExcludeColumns: this.boExcludeColumns,
          historyFilterStatus: this.historyFilterStatus,
          historyFilterRunType: this.historyFilterRunType,
        };
        localStorage.setItem('etl_session_settings', JSON.stringify(settings));
      } catch {}
    },

    loadSessionSettings() {
      try {
        const raw = localStorage.getItem('etl_session_settings');
        if (!raw) return;
        const settings = JSON.parse(raw);
        if (settings.launchSettings) {
          // Saved before the Execution Mode control was removed.
          delete settings.launchSettings.execution_mode;
          Object.assign(this.launchSettings, settings.launchSettings);
        }
        if (settings.compareSubTab !== undefined) this.compareSubTab = settings.compareSubTab;
        if (settings.reconMode !== undefined) this.reconMode = settings.reconMode;
        if (settings.boSourceAType !== undefined) this.boSourceAType = settings.boSourceAType;
        if (settings.boSourceBType !== undefined) this.boSourceBType = settings.boSourceBType;
        if (settings.boKeyColumns !== undefined) this.boKeyColumns = settings.boKeyColumns;
        if (settings.boExcludeColumns !== undefined) this.boExcludeColumns = settings.boExcludeColumns;
        if (settings.historyFilterStatus !== undefined) this.historyFilterStatus = settings.historyFilterStatus;
        if (settings.historyFilterRunType !== undefined) this.historyFilterRunType = settings.historyFilterRunType;
      } catch {}
    },

    // ===========================================================
    // ===========================================================
    loadCompareTemplates() {
      try {
        const raw = localStorage.getItem('etl_compare_templates');
        const saved = raw ? JSON.parse(raw) : [];
        // Merge predefined with user-saved (user saved names take priority)
        const savedNames = saved.map(t => t.name);
        const predefined = (this.predefinedCompareTemplates || []).filter(t => !savedNames.includes(t.name));
        this.compareTemplates = [...predefined, ...saved];
      } catch {
        this.compareTemplates = [...(this.predefinedCompareTemplates || [])];
      }
    },

    saveCompareTemplate() {
      const name = (this.newCompareTemplateName || '').trim();
      if (!name) {
        this.toast('warn', 'Template name required', 'Enter a name for the compare template');
        return;
      }
      const tpl = {
        name,
        type: this.compareSubTab,
        config: {
          compareSubTab: this.compareSubTab,
          reconMode: this.reconMode,
          boSourceAType: this.boSourceAType,
          boSourceBType: this.boSourceBType,
          boKeyColumns: this.boKeyColumns,
          boExcludeColumns: this.boExcludeColumns,
          boSourceA: { ...this.boSourceA },
          boSourceB: { ...this.boSourceB },
        },
      };
      const idx = this.compareTemplates.findIndex(t => t.name === name);
      if (idx >= 0) this.compareTemplates.splice(idx, 1, tpl);
      else this.compareTemplates.push(tpl);
      // Persist only user-saved (non-predefined) templates
      const predefinedNames = (this.predefinedCompareTemplates || []).map(t => t.name);
      const toSave = this.compareTemplates.filter(t => !predefinedNames.includes(t.name));
      try {
        localStorage.setItem('etl_compare_templates', JSON.stringify(toSave));
      } catch {}
      this.newCompareTemplateName = '';
      this.activeCompareTemplate = name;
      this.toast('success', 'Compare template saved', name);
    },

    loadCompareTemplate(name) {
      const tpl = (this.compareTemplates || []).find(t => t.name === name);
      if (!tpl || !tpl.config) return;
      const c = tpl.config;
      if (c.compareSubTab) this.compareSubTab = c.compareSubTab;
      if (c.reconMode) this.reconMode = c.reconMode;
      if (c.boSourceAType) this.boSourceAType = c.boSourceAType;
      if (c.boSourceBType) this.boSourceBType = c.boSourceBType;
      if (c.boKeyColumns !== undefined) this.boKeyColumns = c.boKeyColumns;
      if (c.boExcludeColumns !== undefined) this.boExcludeColumns = c.boExcludeColumns;
      if (c.boSourceA) Object.assign(this.boSourceA, c.boSourceA);
      if (c.boSourceB) Object.assign(this.boSourceB, c.boSourceB);
      this.activeCompareTemplate = name;
      this.toast('success', 'Compare template loaded', name);
    },

    deleteCompareTemplate(name) {
      this.compareTemplates = (this.compareTemplates || []).filter(t => t.name !== name);
      const predefinedNames = (this.predefinedCompareTemplates || []).map(t => t.name);
      const toSave = this.compareTemplates.filter(t => !predefinedNames.includes(t.name));
      try {
        localStorage.setItem('etl_compare_templates', JSON.stringify(toSave));
      } catch {}
      if (this.activeCompareTemplate === name) this.activeCompareTemplate = '';
      this.toast('success', 'Compare template deleted', name);
    },

    // ===========================================================
    // ===========================================================
    swapCompareSides() {
      // Swap source types
      const tmpType = this.boSourceAType;
      this.boSourceAType = this.boSourceBType;
      this.boSourceBType = tmpType;
      // Swap source configs
      const tmpSrc = { ...this.boSourceA };
      this.boSourceA = { ...this.boSourceB, label: 'Source A' };
      this.boSourceB = { ...tmpSrc, label: 'Source B' };
      // Swap loaded docs/reports
      const tmpDocs = this.boDocsA;
      this.boDocsA = this.boDocsB;
      this.boDocsB = tmpDocs;
      const tmpReports = this.boReportsA;
      this.boReportsA = this.boReportsB;
      this.boReportsB = tmpReports;
      // Swap PDF preview state
      const prev = this.boPdfPreview || { a: null, b: null };
      this.boPdfPreview = { a: prev.b ?? null, b: prev.a ?? null };
      const tbls = this.boPdfTableOptions || { a: [], b: [] };
      this.boPdfTableOptions = { a: tbls.b || [], b: tbls.a || [] };
      const loading = this.boPdfPreviewLoading || { a: false, b: false };
      this.boPdfPreviewLoading = { a: Boolean(loading.b), b: Boolean(loading.a) };
      this.boPdfError = null;
      this.toast('success', 'Sides swapped', 'Source A and Source B have been swapped');
    },

    saveBoLastUsedSourceTypes() {
      try {
        this.boLastUsedSourceTypes = { a: this.boSourceAType, b: this.boSourceBType };
        localStorage.setItem('etl_bo_last_source_types', JSON.stringify(this.boLastUsedSourceTypes));
      } catch {}
    },

    loadBoLastUsedSourceTypes() {
      try {
        const raw = localStorage.getItem('etl_bo_last_source_types');
        if (raw) this.boLastUsedSourceTypes = JSON.parse(raw);
      } catch {}
    },

    // ===========================================================
    // ===========================================================
    enableQuickCompare() {
      this.quickCompareMode = true;
      // Auto-select last successful run as source A
      const passed = (this.runs || []).filter(r => r.status === 'PASSED' || r.status === 'COMPLETED');
      if (passed.length > 0) {
        // Sort by created_at descending
        const sorted = this.sortRunsForDisplay(passed);
        this.fileRunIdA = sorted[0].run_id;
        this.fileSourceAType = 'run';
        this.toast('success', 'Quick compare enabled', `Using run ${sorted[0].run_id.substring(0, 8)}... as Source A`);
      } else {
        this.toast('warn', 'No successful runs found', 'Quick compare needs at least one passed run');
      }
    },

    disableQuickCompare() {
      this.quickCompareMode = false;
      this.fileRunIdA = '';
      this.fileSourceAType = 'run';
    },

    // ===========================================================
    // ===========================================================
    sortRunsForDisplay(runs) {
      if (!runs || !runs.length) return [];
      return [...runs].sort((a, b) => {
        const da = new Date(a.created_at || 0).getTime();
        const db = new Date(b.created_at || 0).getTime();
        return db - da;
      });
    },

    // ===========================================================
    // ===========================================================
    exportCompareSettings() {
      try {
        const settings = {
          compareSubTab: this.compareSubTab,
          reconMode: this.reconMode,
          boSourceAType: this.boSourceAType,
          boSourceBType: this.boSourceBType,
          boKeyColumns: this.boKeyColumns,
          boExcludeColumns: this.boExcludeColumns,
          boSourceA: { ...this.boSourceA },
          boSourceB: { ...this.boSourceB },
          dualEnvConfigA: this.dualEnvConfigA,
          dualEnvConfigB: this.dualEnvConfigB,
          dualEnvSourceEnvA: this.dualEnvSourceEnvA,
          dualEnvTargetEnvA: this.dualEnvTargetEnvA,
          dualEnvSourceEnvB: this.dualEnvSourceEnvB,
          dualEnvTargetEnvB: this.dualEnvTargetEnvB,
          exportedAt: new Date().toISOString(),
        };
        const blob = new Blob([JSON.stringify(settings, null, 2)], { type: 'application/json' });
        triggerDownload(blob, `compare-settings-${Date.now()}.json`);
        this.toast('success', 'Settings exported');
      } catch (e) {
        this.toast('error', 'Export failed', e.message);
      }
    },

    async loadMismatchChart(runId, resultId) {
      try {
        const data = await api('GET', `/api/runs/${runId}/results/${resultId}/mismatch-distribution`);
        this.mismatchChartData = data;
        this.$nextTick(() => this._renderMismatchChart());
      } catch {
        this.mismatchChartData = null;
      }
    },

    _renderMismatchChart() {
      const canvas = document.getElementById('mismatchChart');
      if (!canvas || !this.mismatchChartData) return;
      const dist = this.mismatchChartData.distribution || [];
      if (typeof Chart === 'undefined') return;
      // Destroy previous instance if any
      if (this._mismatchChartInstance) {
        this._mismatchChartInstance.destroy();
        this._mismatchChartInstance = null;
      }
      this._mismatchChartInstance = new Chart(canvas, {
        type: this.mismatchChartType === 'column' ? 'bar' : this.mismatchChartType,
        data: {
          labels: dist.map(d => d.column || d.label || ''),
          datasets: [{
            label: 'Stored detail rows',
            data: dist.map(d => d.count || 0),
            backgroundColor: '#fb7185',
            borderColor: '#0d0f12',
            borderWidth: 1,
          }],
        },
        options: {
          responsive: true,
          plugins: {
            legend: { display: false },
          },
          scales: {
            x: { ticks: { color: '#94a3b8' }, grid: { color: '#1e2533' } },
            y: { ticks: { color: '#94a3b8' }, grid: { color: '#1e2533' } },
          },
        },
      });
    },

    // ===========================================================
    // ===========================================================
    get filteredMismatches() {
      const rows = this.drawer.rows || [];
      if (this.mismatchStatusFilter === 'ALL') return rows;
      if (this.mismatchStatusFilter === 'ACCEPTED') return rows.filter(m => m.accepted);
      if (this.mismatchStatusFilter === 'REJECTED') return rows.filter(m => m.rejected);
      if (this.mismatchStatusFilter === 'PENDING') return rows.filter(m => !m.accepted && !m.rejected);
      return rows;
    },

    async decideAllPendingDrawerMismatches(decision) {
      this.openMismatchDecisionForm('drawer', decision);
    },

    ...HELP_METHODS,

  };
  // Several feature slices (e.g. ETL_FEATURE_LAUNCH(), and `core` itself)
  // define real `get` accessors (filteredJobList, jobCatalogCountLabel,
  // estimatedSequenceDuration, ...). A plain Object.assign would read each
  // one immediately and freeze it as a one-time snapshot value instead of a
  // live computed property, silently breaking reactivity. Object.defineProperties
  // + Object.getOwnPropertyDescriptors correctly copies getters AND plain data
  // properties either way, so every slice — not just the ones that currently
  // happen to declare getters — is merged uniformly through it. This removes
  // the need to judge, slice by slice, whether "this one needs" special
  // handling: future slices with getters are handled automatically, and
  // forgetting to special-case a getter-bearing slice can no longer happen.
  const FEATURE_SLICES = [ETL_FEATURE_COMPARE(), ETL_FEATURE_CONFIG(), ETL_FEATURE_LAUNCH(), ETL_FEATURE_MONITOR(), ETL_FEATURE_RUN_TIMING(), ETL_FEATURE_HISTORY(), ETL_FEATURE_CI_RUNS(), ETL_FEATURE_ADAPTERS(), ETL_FEATURE_AWS(), ETL_FEATURE_GCP(), ETL_FEATURE_REPORTS(), ETL_FEATURE_DIFFERENCES(), ETL_FEATURE_CONTRACTS(), ETL_FEATURE_SCHEDULER_REPORTS(), ETL_FEATURE_LOGS(), ETL_FEATURE_SEQUENCES(), ETL_FEATURE_FILE_SERVERS(), ETL_FEATURE_PASS_RULES(), ETL_FEATURE_IMPORT_EXPORT(), ETL_FEATURE_BULK_COMPARE(), ETL_FEATURE_LEGACY_IMPORT()];
  const merged = FEATURE_SLICES.reduce(
    (acc, slice) => Object.defineProperties(acc, Object.getOwnPropertyDescriptors(slice)),
    {}
  );
  return Object.defineProperties(merged, Object.getOwnPropertyDescriptors(core));

}
