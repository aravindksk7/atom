'use strict';
const assert = require('node:assert');
const path = require('node:path');

const ROOT = path.join(__dirname, '..', '..');
global.window = global;
global.APP_CONFIG = {};
const storage = new Map();
global.localStorage = {
  getItem(key) { return storage.has(key) ? storage.get(key) : null; },
  setItem(key, value) { storage.set(key, String(value)); },
};
global.location = { search: '', pathname: '/', hash: '#launch' };
global.history = { replaceState() {} };
require(path.join(ROOT, 'frontend', 'features', 'launch.js'));

const calls = [];
global.api = async (method, url, body) => { calls.push({ method, url, body }); return { status: 'PASSED', counts: {} }; };

function component(overrides = {}) {
  return Object.assign(window.ETL_FEATURE_LAUNCH(), { toast() {} }, overrides);
}

// --- filters -------------------------------------------------------------------------
const c = component();
assert.deepStrictEqual(c._parseFilters('date={{business_date:%Y%m%d}}\n region = east \nbad line\n=x\nk='),
  { date: '{{business_date:%Y%m%d}}', region: 'east' });
assert.strictEqual(c._filtersToText({ date: '20261130', region: 'east' }), 'date=20261130\nregion=east');
assert.strictEqual(c._filtersToText(undefined), '');
assert.deepStrictEqual(c._parseFilters(c._filtersToText({ a: '1', b: '2' })), { a: '1', b: '2' });

// --- profile <-> form state -------------------------------------------------------------
const defaults = c._profileToFormState(null);
assert.strictEqual(defaults.cp_enabled, false);
assert.strictEqual(defaults.cp_header_row, 'auto');
assert.strictEqual(defaults.cp_default_type, 'none');
assert.deepStrictEqual(defaults.cp_matchers, []);

const profile = {
  header_row: 1, read_as_text: true,
  default_matcher: { type: 'same', digits: 3 },
  matchers: {
    'Clearing Date': { type: 'substring', start: 0, end: 10 },
    PV01: { type: 'equals' },
    Notional: { type: 'same', digits: 2 },
  },
  info_columns: ['Trade ID', 'USI/UTI Value'],
};
const state = c._profileToFormState(profile);
assert.strictEqual(state.cp_enabled, true);
assert.strictEqual(state.cp_header_row, 'skip');
assert.strictEqual(state.cp_header_skip, 1);
assert.strictEqual(state.cp_default_type, 'same');
assert.strictEqual(state.cp_info_raw, 'Trade ID, USI/UTI Value');
assert.strictEqual(state.cp_matchers.length, 3);
assert.deepStrictEqual(c._buildComparisonProfile(state), profile);          // lossless round trip

assert.strictEqual(c._profileToFormState({ header_row: null }).cp_header_row, 'none');
assert.strictEqual(c._profileToFormState({}).cp_header_row, 'auto');
assert.strictEqual(c._buildComparisonProfile({ cp_enabled: false }), null);

const built = c._buildComparisonProfile({
  cp_enabled: true, cp_header_row: 'none', cp_header_skip: 3, cp_read_as_text: false,
  cp_default_type: 'equals', cp_default_digits: 3, cp_info_raw: 'A\nB, C', cp_matchers: [
    { column: '  ', type: 'equals' },                                      // blank column: dropped
    { column: 'X', type: 'substring', start: '2', end: '' },               // end falls back to 10
  ],
});
assert.deepStrictEqual(built, {
  header_row: null, read_as_text: false, default_matcher: { type: 'equals' },
  matchers: { X: { type: 'substring', start: 2, end: 10 } }, info_columns: ['A', 'B', 'C'],
});

// --- matcher rows ------------------------------------------------------------------------------
const m = component({ jobModal: { cp_matchers: [] } });
m.addProfileMatcher();
assert.deepStrictEqual(m.jobModal.cp_matchers, [{ column: '', type: 'equals', digits: 3, start: 0, end: 10 }]);
m.removeProfileMatcher(0);
assert.deepStrictEqual(m.jobModal.cp_matchers, []);

// --- file mapping config -------------------------------------------------------------------------
const base = {
  mf_strategy: 'explicit', mf_unmatched_policy: 'fail', mf_match_on_raw: 'date',
  mf_source_kind: 'local', mf_source_root: '/s', mf_source_pattern: 'R_{date:%Y%m%d}.csv', mf_source_credentials_ref: '',
  mf_target_kind: 'local', mf_target_root: '/t', mf_target_pattern: 'R_{date:%Y%m%d}.csv', mf_target_credentials_ref: '',
  mf_source_recursive: false, mf_target_recursive: false, mf_filters_raw: '',
};
const plain = c._buildFileMappingConfig(base);
assert.ok(!('recursive' in plain.source) && !('recursive' in plain.target) && !('filters' in plain),
  'jobs that use none of the new options must serialise exactly as before');
const rich = c._buildFileMappingConfig({ ...base, mf_source_recursive: true, mf_filters_raw: 'date={{d:%Y%m%d}}' });
assert.strictEqual(rich.source.recursive, true);
assert.ok(!('recursive' in rich.target));
assert.deepStrictEqual(rich.filters, { date: '{{d:%Y%m%d}}' });

// --- dry run request -------------------------------------------------------------------------------
(async () => {
  const d = component({
    jobModal: {
      ...base, key_columns_raw: 'Book, Commodity', exclude_columns_raw: 'loaded_at',
      ...c._profileToFormState(profile), cpPreviewPair: 2,
      cpPreviewLoading: false, cpPreviewResult: null, cpPreviewError: '',
    },
  });
  await d.previewComparison();
  assert.strictEqual(calls.length, 1);
  assert.strictEqual(calls[0].method, 'POST');
  assert.strictEqual(calls[0].url, '/api/jobs/preview-comparison');
  assert.deepStrictEqual(calls[0].body.key_columns, ['Book', 'Commodity']);
  assert.deepStrictEqual(calls[0].body.exclude_columns, ['loaded_at']);
  assert.strictEqual(calls[0].body.pair_index, 1);
  assert.deepStrictEqual(calls[0].body.comparison_profile, profile);
  assert.strictEqual(d.jobModal.cpPreviewResult.status, 'PASSED');
  assert.strictEqual(d.jobModal.cpPreviewLoading, false);

  global.api = async () => { throw new Error('no file pairs matched the mapping'); };
  const e = component({ jobModal: { ...base, key_columns_raw: 'id', exclude_columns_raw: '', ...defaults, cpPreviewPair: 1 } });
  await e.previewComparison();
  assert.strictEqual(e.jobModal.cpPreviewError, 'no file pairs matched the mapping');
  assert.strictEqual(e.jobModal.cpPreviewResult, null);
  // History helpers
  require(path.join(ROOT, 'frontend', 'features', 'history.js'));
  const h = window.ETL_FEATURE_HISTORY();
  assert.strictEqual(h.filePairProfileLine({ profile: { applied: { PV01: 'same(3)', Date: 'substring(0,10)' } } }),
    'PV01: same(3) · Date: substring(0,10)');
  assert.strictEqual(h.filePairProfileLine({}), '');
  assert.strictEqual(h.infoDifferenceTotal({ mismatch_summary: { info_difference_total: 4 } }), 4);
  assert.strictEqual(h.infoDifferenceTotal({ mismatch_summary: {} }), 0);
  assert.deepStrictEqual(
    h.pairInfoSamples({ profile: { info_differences: { samples: [{ key: { Book: 'A' }, column: 'Trade ID', source: '1', target: '9' }] } } }),
    ['Book=A · Trade ID: 1 → 9']);
  assert.deepStrictEqual(h.pairInfoSamples({}), []);

  require(path.join(ROOT, 'frontend', 'features', 'config.js'));
  const cfg = window.ETL_FEATURE_CONFIG();
  const rx = cfg.variableUsagePattern('business_date');
  assert.ok(rx.test('x {{business_date}} y'));
  assert.ok(rx.test('{{ business_date : %Y%m%d }}'));
  assert.ok(!rx.test('{{business_date_2}}'));
  assert.ok(!rx.test('{{other}}'));

  console.log('ok - job editor profile helpers');
})().catch((err) => { console.error(err); process.exit(1); });
