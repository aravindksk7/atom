'use strict';
// Opening a pass rule and saving it must not change the rule, whatever its
// values contain. The editor shows lists as text, so separators need quoting.
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const file = path.join(__dirname, '..', '..', 'frontend', 'features', 'pass-rules.js');
const sandbox = { window: {} };
vm.runInNewContext(fs.readFileSync(file, 'utf8'), sandbox);
const editor = () => sandbox.window.ETL_FEATURE_PASS_RULES();
const plain = (value) => JSON.parse(JSON.stringify(value));

function reopenAndSave(definition) {
  const page = editor();
  page.passRuleModal = { form: page._passRuleForm(definition) };
  return plain(page.passRuleDefinition());
}
function typed(form) {
  const page = editor();
  page.passRuleModal = { form: { ...page.passRuleModal.form, ...form } };
  return plain(page.passRuleDefinition());
}

const awkward = [
  'a', '', 'a=b', '=', 'a = b = c', 'x, y', ',', '"', '""', '"quoted"', 'say "hi"', '5" = 5 inch', 'C:\\dir', '"C:\\x"',
  ' padded ', 'two\nlines', '(blank)', '(BLANK)', "O'Brien", 'é✓',
];
const base = { scope: 'value', condition: '', check_equal_values: false };
for (const one of awkward) {
  for (const other of awkward) {
    const pairs = [{ source: one, target: other }, { source: 'M', target: 'Male' }];
    const map = { ...base, columns: ['a'], check: { type: 'value_map', pairs } };
    if (one || other) assert.deepStrictEqual(reopenAndSave(map), map);
    const same = { ...base, columns: ['a'], check: { type: 'equivalent_values', values: [one, other] } };
    assert.deepStrictEqual(reopenAndSave(same), same);
    if (one && other) {
      const named = { ...base, columns: [one, other, 'id'], check: { type: 'always' } };
      assert.deepStrictEqual(reopenAndSave(named), named);
    }
  }
}

// Ordinary values look as before, without quotes.
const form = editor()._passRuleForm({
  scope: 'value', columns: ['run_date', 'Sales Region'], check: { type: 'value_map', pairs: [{ source: 'M', target: 'Male' }] },
});
assert.strictEqual(form.columns_raw, 'run_date, Sales Region');
assert.strictEqual(form.pairs_raw, 'M = Male');

// What a person types.
assert.deepStrictEqual(typed({ check_type: 'always', columns_raw: ' a ,, "Amount, net" , b"c, "open, d' }).columns,
  ['a', 'Amount, net', 'b"c', '"open', 'd']);
assert.deepStrictEqual(
  typed({ check_type: 'value_map', columns_raw: 'a', pairs_raw: 'M=Male\n"a=b" = c\n = Unknown\nN/A =\nx = y = z' }).check.pairs,
  [{ source: 'M', target: 'Male' }, { source: 'a=b', target: 'c' }, { source: '', target: 'Unknown' },
    { source: 'N/A', target: '' }, { source: 'x', target: 'y = z' }]);
for (const line of ['M Male', '"a=b"']) {
  assert.throws(() => typed({ check_type: 'value_map', columns_raw: 'a', pairs_raw: line }), /source = target/);
}
console.log('ok - pass rules survive the editor unchanged');
