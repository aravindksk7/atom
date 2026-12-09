'use strict';
const assert = require('node:assert');
const path = require('node:path');

const ROOT = path.join(__dirname, '..', '..');
global.window = global;
global.APP_CONFIG = {};
require(path.join(ROOT, 'frontend', 'features', 'legacy-import.js'));

const calls = [];
let nextResponse = null;
global.api = async (method, url, body) => {
  calls.push({ method, url, body });
  if (nextResponse instanceof Error) throw nextResponse;
  return nextResponse;
};

function component(overrides = {}) {
  const toasts = [];
  const c = Object.assign(window.ETL_FEATURE_LEGACY_IMPORT(), {
    toast(...args) { toasts.push(args); },
    customVariables: [{ name: 'business_date', var_type: 'date' }, { name: 'note', var_type: 'text' }],
    dateCustomVariables() { return this.customVariables.filter(v => v.var_type === 'date'); },
    loadJobs: async () => { c.jobsLoaded = true; },
    loadJobSelections: async () => { c.selectionsLoaded = true; },
  }, overrides);
  c.toasts = toasts;
  return c;
}

const row = (n, status = 'valid', extra = {}) => ({
  row_number: n, filename: `f${n}.html`, job_name: `J${n}`, status, will_update: false, errors: [],
  job: status === 'valid' ? { name: `J${n}` } : null, ...extra,
});

(async () => {
  // open / close
  const c = component();
  c.openLegacyImportModal();
  assert.strictEqual(c.legacyImport.open, true);
  c.legacyImport.expectedRoot = '/e';
  c.closeLegacyImportModal();
  assert.strictEqual(c.legacyImport.open, false);
  assert.strictEqual(c.legacyImport.expectedRoot, '');

  // request body
  c.openLegacyImportModal();
  const s = c.legacyImport;
  s.files = [{ filename: 'a.html', content_b64: 'AAA' }];
  s.expectedRoot = ' /exp ';
  s.candidateRoot = '/cand';
  s.expectedPrefix = '/legacy/E';
  s.dateVariable = 'business_date';
  s.defaultDigits = '2';
  assert.deepStrictEqual(c.legacyRequestBody(), {
    files: [{ filename: 'a.html', content_b64: 'AAA' }], inventory: null,
    expected_root: '/exp', candidate_root: '/cand', expected_prefix: '/legacy/E', candidate_prefix: null,
    date_variable: 'business_date', default_matcher: { type: 'same', digits: 2 }, read_as_text: true,
  });
  s.defaultMatcher = 'equals';
  assert.deepStrictEqual(c.legacyRequestBody().default_matcher, { type: 'equals' });
  s.defaultMatcher = 'none';
  assert.strictEqual(c.legacyRequestBody().default_matcher, null);

  // preview button state
  assert.strictEqual(c.legacyCanPreview(), true);
  s.candidateRoot = '';
  assert.strictEqual(c.legacyCanPreview(), false);
  s.candidateRoot = '/cand';
  s.files = [];
  assert.strictEqual(c.legacyCanPreview(), false);
  s.files = [{ filename: 'a.html', content_b64: 'AAA' }];

  // preview call
  nextResponse = {
    rows: [row(1), row(2, 'valid', { will_update: true })], valid_count: 2, invalid_count: 0, skipped_count: 0,
    suggested: { expected_prefix: '/legacy/E/R', candidate_prefix: '/legacy/C/R' },
  };
  await c.runLegacyPreview();
  assert.strictEqual(calls.at(-1).url, '/api/jobs/legacy-import/preview');
  assert.strictEqual(s.preview.valid_count, 2);
  assert.strictEqual(s.loading, false);

  // suggested prefixes only fill empty fields
  s.expectedPrefix = '';
  s.candidatePrefix = '';
  c.applyLegacySuggestions();
  assert.strictEqual(s.expectedPrefix, '/legacy/E/R');
  assert.strictEqual(s.candidatePrefix, '/legacy/C/R');
  s.expectedPrefix = '/mine';
  c.applyLegacySuggestions();
  assert.strictEqual(s.expectedPrefix, '/legacy/E/R', 'explicit button press replaces the field');

  // changed settings make the preview stale: Import waits for a new Preview
  assert.strictEqual(c.legacyPreviewStale(), true);
  s.confirmOverwrite = true;
  assert.strictEqual(c.legacyCanImport(), false, 'a stale preview must not be imported');
  await c.runLegacyPreview();
  assert.strictEqual(c.legacyPreviewStale(), false);

  // import gating
  assert.strictEqual(c.legacyOverwriteCount(), 1);
  assert.strictEqual(c.legacyCanImport(), false, 'an overwrite must be confirmed');
  s.confirmOverwrite = true;
  assert.strictEqual(c.legacyCanImport(), true);
  s.createSelection = true;
  s.selectionName = '  ';
  assert.strictEqual(c.legacyCanImport(), false, 'a selection needs a name');
  s.selectionName = 'legacy_reports';
  assert.strictEqual(c.legacyCanImport(), true);
  s.preview = { ...s.preview, invalid_count: 1 };
  assert.strictEqual(c.legacyCanImport(), false, 'invalid rows block the import');
  s.preview = { ...s.preview, invalid_count: 0, rows: [] };
  assert.strictEqual(c.legacyCanImport(), false, 'nothing to import');

  // commit
  s.preview = {
    rows: [row(1), row(2, 'skipped', { job: null }), row(3)], valid_count: 2, invalid_count: 0, skipped_count: 1,
  };
  nextResponse = { jobs: [{ name: 'J1' }, { name: 'J3' }], selection: { id: 1, name: 'legacy_reports' } };
  s.confirmOverwrite = false;
  await c.commitLegacyImport();
  const commit = calls.at(-1);
  assert.strictEqual(commit.url, '/api/jobs/legacy-import/commit');
  assert.deepStrictEqual(commit.body, {
    jobs: [{ name: 'J1' }, { name: 'J3' }], selection_name: 'legacy_reports', confirm_overwrite: false,
  });
  assert.strictEqual(c.legacyImport.open, false);
  assert.ok(c.jobsLoaded && c.selectionsLoaded);
  assert.strictEqual(c.toasts.at(-1)[0], 'success');

  // errors stay in the modal
  const d = component();
  d.openLegacyImportModal();
  d.legacyImport.preview = { rows: [row(1)], valid_count: 1, invalid_count: 0, skipped_count: 0 };
  nextResponse = new Error('2 job(s) already exist (A, B); confirm to overwrite them');
  await d.commitLegacyImport();
  assert.strictEqual(d.legacyImport.open, true);
  assert.match(d.legacyImport.error, /already exist/);
  assert.strictEqual(d.legacyImport.committing, false);

  // row details toggle
  d.toggleLegacyRow(1);
  assert.strictEqual(d.legacyImport.expanded[1], true);
  d.toggleLegacyRow(1);
  assert.strictEqual(d.legacyImport.expanded[1], false);

  console.log('ok - legacy import modal logic');
})().catch((err) => { console.error(err); process.exit(1); });
