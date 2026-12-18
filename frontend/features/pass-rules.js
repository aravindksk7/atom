(function (global) {
  'use strict';

  const JOB_TYPES = ['reconciliation', 'api_reconciliation', 'compare'];

  const SCOPES = [
    { id: 'value', label: 'A value differs' },
    { id: 'key', label: 'Keys are written differently' },
    { id: 'missing_in_target', label: 'A row is missing in target' },
    { id: 'missing_in_source', label: 'A row is missing in source' },
  ];

  const CHECKS = [
    { id: 'date', label: 'Date or time', hint: 'Both sides must hold a date; choose how far apart they may be.' },
    { id: 'mask', label: 'Masked value', hint: 'Target must match a pattern, for example X+ or .*@example[.]com.' },
    { id: 'same_text', label: 'Same text after clean-up', hint: 'Trim, case, spaces, leading zeros or a shorter target column.' },
    { id: 'number', label: 'Same number', hint: 'Allow rounding, a tolerance or a unit conversion.' },
    { id: 'percent', label: 'Number within a percentage', hint: 'Target may be higher or lower than source by up to this percentage of source. Text and blanks fail.' },
    { id: 'value_map', label: 'Mapped values', hint: 'Codes that are translated, for example M to Male.' },
    { id: 'equivalent_values', label: 'Equivalent values', hint: 'Values that mean the same, for example blank, N/A and NULL.' },
    { id: 'both_present', label: 'Both sides have a value', hint: 'For generated IDs: any two values pass, a blank fails.' },
    { id: 'formula', label: 'Formula', hint: 'Compare the two sides with your own calculation.' },
    { id: 'always', label: 'Always pass', hint: 'Any difference passes, even a blank. Use it only when nothing can be checked.' },
  ];

  const BLANK = {
    scope: 'value', columns_raw: '', check_type: 'date', condition: '', check_equal_values: false,
    date_mode: 'any_date', date_hours: 0, date_tolerance: 0, date_format: '',
    mask_pattern: '', mask_same_length: false,
    trim: false, collapse_spaces: false, ignore_case: false, strip_leading_zeros: false, max_length: '',
    factor: 1, tolerance: 0, tolerance_percent: 0, round_digits: '', percent: '',
    pairs_raw: '', equivalents_raw: '', expression: '',
  };

  const EXAMPLES = [
    { label: 'Run date or load time differs', form: { check_type: 'date', date_mode: 'any_date', columns_raw: 'run_date' } },
    { label: 'Same day, different time', form: { check_type: 'date', date_mode: 'same_day', columns_raw: 'created_at' } },
    { label: 'Time zone shift', form: { check_type: 'date', date_mode: 'offset', date_hours: 5.5, columns_raw: 'created_at' } },
    { label: 'Masked value', form: { check_type: 'mask', mask_pattern: '[X*]+', check_equal_values: true, columns_raw: 'customer_name' } },
    { label: 'Spaces and upper/lower case', form: { check_type: 'same_text', trim: true, collapse_spaces: true, ignore_case: true, columns_raw: '*' } },
    { label: 'Target column is shorter', form: { check_type: 'same_text', trim: true, max_length: 20, columns_raw: 'description' } },
    { label: 'Rounding', form: { check_type: 'number', round_digits: 2, columns_raw: 'amount' } },
    { label: 'Number within 5 percent', form: { check_type: 'percent', percent: 5, columns_raw: 'amount' } },
    { label: 'Unit conversion', form: { check_type: 'number', factor: 100, columns_raw: 'amount' } },
    { label: 'Code translation', form: { check_type: 'value_map', pairs_raw: 'M = Male\nF = Female', columns_raw: 'gender' } },
    { label: 'Blank, N/A and NULL are the same', form: { check_type: 'equivalent_values', equivalents_raw: '(blank)\nN/A\nNULL', columns_raw: '*' } },
    { label: 'Generated ID', form: { check_type: 'both_present', columns_raw: 'batch_id' } },
    { label: 'Calculated column', form: { check_type: 'formula', expression: 'target == round(source.net * 1.2, 2)', columns_raw: 'gross' } },
    { label: 'Keys with leading zeros', form: { scope: 'key', trim: true, strip_leading_zeros: true } },
    { label: 'Test rows not in target', form: { scope: 'missing_in_target', condition: "source.record_type == 'TEST'" } },
  ];

  const number = (value, fallback) => (value === '' || value === null || value === undefined ? fallback : Number(value));
  const lines = (text) => String(text || '').split('\n').map((l) => l.trim()).filter(Boolean);

  // Text that the editor's own separators would split or trim is shown in
  // double quotes, with \" and \\ inside them, and read back unchanged.
  const QUOTED = '"(?:[^"\\\\]|\\\\.)*"';
  const isQuoted = (text) => new RegExp(`^${QUOTED}$`).test(text);
  const quote = (text, separator) => {
    const value = String(text ?? '');
    const plain = value === value.trim() && !/[\r\n]/.test(value) && !value.startsWith('"') && !value.includes(separator);
    return plain ? value : JSON.stringify(value);
  };
  const unquote = (text) => {
    const value = text.trim();
    if (!isQuoted(value)) return value;
    try { return JSON.parse(value); } catch (e) { return value; }
  };
  // The text before each separator that is outside quotes.
  const splitOutsideQuotes = (text, separator) => {
    const part = new RegExp(`^\\s*(?:${QUOTED}\\s*(?=${separator}|$)|[^${separator}]*)`);
    const parts = [];
    for (let rest = text; ;) {
      const found = rest.match(part)[0];
      parts.push(found);
      if (found.length >= rest.length) return parts;
      rest = rest.slice(found.length + 1);
    }
  };

  global.ETL_FEATURE_PASS_RULES = function () {
    return {
      passRules: [],
      passRulesLoaded: false,
      passRuleScopes: SCOPES,
      passRuleChecks: CHECKS,
      passRuleExamples: EXAMPLES,
      passRuleModal: { show: false, editingId: null, name: '', description: '', enabled: true, form: { ...BLANK } },
      passRuleTry: { inputs: [], summary: '', result: null },
      passRuleError: '',
      passRuleSaving: false,

      async loadPassRules() {
        try {
          this.passRules = await api('GET', '/api/pass-rules');
          this.passRulesLoaded = true;
        } catch (e) {
          this.toast('error', 'Failed to load pass rules', e.message);
        }
      },

      openPassRuleModal(rule) {
        this.passRuleModal = {
          show: true,
          editingId: rule ? rule.id : null,
          name: rule ? rule.name : '',
          description: rule ? rule.description : '',
          enabled: rule ? rule.enabled : true,
          form: rule ? this._passRuleForm(rule.definition) : { ...BLANK },
        };
        this._resetPassRuleTry();
      },

      _resetPassRuleTry() {
        this.passRuleTry = { inputs: [], summary: '', result: null };
        this.passRuleError = '';
      },

      applyPassRuleExample(index) {
        const example = EXAMPLES[Number(index)];
        if (!example) return;
        this.passRuleModal.form = { ...BLANK, ...example.form };
        if (!this.passRuleModal.editingId && !this.passRuleModal.name) this.passRuleModal.name = example.label;
        this._resetPassRuleTry();
      },

      // A key rule only cleans text, so the other checks do not apply to it.
      onPassRuleScopeChange() {
        const form = this.passRuleModal.form;
        if (form.scope === 'key') form.check_type = 'same_text';
        this._resetPassRuleTry();
      },

      onPassRuleCheckChange() {
        const form = this.passRuleModal.form;
        // Real data that was never masked is equal on both sides; only this
        // option reports it.
        form.check_equal_values = form.check_type === 'mask';
        this._resetPassRuleTry();
      },

      passRuleCheckHint() {
        return CHECKS.find((c) => c.id === this.passRuleModal.form.check_type)?.hint || '';
      },

      _passRuleForm(definition) {
        const c = definition.check || {};
        const form = {
          ...BLANK,
          scope: definition.scope || 'value',
          columns_raw: (definition.columns || []).map((c) => quote(c, ',')).join(', '),
          condition: definition.condition || '',
          check_equal_values: Boolean(definition.check_equal_values),
          check_type: c.type || BLANK.check_type,
        };
        if (c.type === 'date') {
          Object.assign(form, {
            date_mode: c.mode || 'any_date', date_hours: c.hours ?? 0,
            date_tolerance: c.tolerance_minutes ?? 0, date_format: c.date_format || '',
          });
        } else if (c.type === 'mask') {
          Object.assign(form, { mask_pattern: c.pattern, mask_same_length: Boolean(c.same_length) });
        } else if (c.type === 'same_text') {
          Object.assign(form, {
            trim: Boolean(c.trim), collapse_spaces: Boolean(c.collapse_spaces), ignore_case: Boolean(c.ignore_case),
            strip_leading_zeros: Boolean(c.strip_leading_zeros), max_length: c.max_length ?? '',
          });
        } else if (c.type === 'number') {
          Object.assign(form, {
            factor: c.factor ?? 1, tolerance: c.tolerance ?? 0,
            tolerance_percent: c.tolerance_percent ?? 0, round_digits: c.round_digits ?? '',
          });
        } else if (c.type === 'percent') {
          form.percent = c.percent;
        } else if (c.type === 'value_map') {
          form.pairs_raw = (c.pairs || []).map((p) => `${quote(p.source, '=')} = ${quote(p.target, '=')}`).join('\n');
        } else if (c.type === 'equivalent_values') {
          form.equivalents_raw = (c.values || []).map((v) => (v === '' ? '(blank)' : v.toLowerCase() === '(blank)' ? JSON.stringify(v) : quote(v, '\n'))).join('\n');
        } else if (c.type === 'formula') {
          form.expression = c.expression;
        }
        return form;
      },

      _passRuleCheck(f) {
        switch (f.check_type) {
          case 'date': {
            const check = { type: 'date', mode: f.date_mode };
            if (['within', 'offset'].includes(f.date_mode)) check.hours = number(f.date_hours, 0);
            if (f.date_mode === 'offset') check.tolerance_minutes = number(f.date_tolerance, 0);
            if (f.date_format.trim()) check.date_format = f.date_format.trim();
            return check;
          }
          case 'mask':
            return { type: 'mask', pattern: f.mask_pattern, same_length: f.mask_same_length };
          case 'same_text':
            return {
              type: 'same_text', trim: f.trim, collapse_spaces: f.collapse_spaces, ignore_case: f.ignore_case,
              strip_leading_zeros: f.strip_leading_zeros, max_length: number(f.max_length, null),
            };
          case 'number':
            return {
              type: 'number', factor: number(f.factor, 1), tolerance: number(f.tolerance, 0),
              tolerance_percent: number(f.tolerance_percent, 0), round_digits: number(f.round_digits, null),
            };
          case 'percent':
            return { type: 'percent', percent: number(f.percent, 0) };
          case 'value_map':
            return {
              type: 'value_map',
              pairs: lines(f.pairs_raw).map((line) => {
                const source = splitOutsideQuotes(line, '=')[0];
                if (source.length >= line.length) throw new Error(`Write each pair as source = target. Check this line: ${line}`);
                return { source: unquote(source), target: unquote(line.slice(source.length + 1)) };
              }),
            };
          case 'equivalent_values':
            return {
              type: 'equivalent_values',
              values: lines(f.equivalents_raw).map((v) => (v.toLowerCase() === '(blank)' ? '' : unquote(v))),
            };
          case 'formula':
            return { type: 'formula', expression: f.expression };
          default:
            return { type: f.check_type };
        }
      },

      passRuleDefinition() {
        const f = this.passRuleModal.form;
        const columns = splitOutsideQuotes(f.columns_raw, ',').map(unquote).filter(Boolean);
        if (f.scope === 'value') {
          return {
            scope: 'value', columns, check: this._passRuleCheck(f), condition: f.condition,
            check_equal_values: f.check_type !== 'always' && f.check_equal_values,
          };
        }
        if (f.scope === 'key') return { scope: 'key', columns, check: this._passRuleCheck({ ...f, check_type: 'same_text' }) };
        return { scope: f.scope, condition: f.condition };
      },

      // Returns true when the definition is valid; keeps values already typed
      // into the try-it cells.
      async checkPassRule() {
        this.passRuleError = '';
        this.passRuleTry.result = null;
        try {
          const checked = await api('POST', '/api/pass-rules/validate', { definition: this.passRuleDefinition() });
          if (!checked.ok) {
            this.passRuleTry = { inputs: [], summary: '', result: null };
            this.passRuleError = checked.error;
            return false;
          }
          const typed = Object.fromEntries(this.passRuleTry.inputs.map((i) => [`${i.side}.${i.column}`, i.value]));
          this.passRuleTry.summary = checked.summary;
          this.passRuleTry.inputs = checked.inputs.map((i) => ({ ...i, value: typed[`${i.side}.${i.column}`] ?? '' }));
          return true;
        } catch (e) {
          this.passRuleError = e.message;
          return false;
        }
      },

      async runPassRuleTry() {
        const cells = this.passRuleTry.inputs;
        if (!(await this.checkPassRule())) return;
        const row = (side) => Object.fromEntries(
          this.passRuleTry.inputs.filter((i) => i.side === side).map((i) => [i.column, i.value === '' ? null : i.value]),
        );
        // New cells appeared because the rule changed: let the user fill them in.
        if (!cells.length) return;
        try {
          this.passRuleTry.result = await api('POST', '/api/pass-rules/try', {
            definition: this.passRuleDefinition(), source: row('source'), target: row('target'),
          });
        } catch (e) {
          this.passRuleError = e.message;
        }
      },

      async savePassRule() {
        const m = this.passRuleModal;
        this.passRuleError = '';
        this.passRuleSaving = true;
        try {
          const body = { description: m.description, enabled: m.enabled, definition: this.passRuleDefinition() };
          if (m.editingId) await api('PUT', `/api/pass-rules/${m.editingId}`, body);
          else await api('POST', '/api/pass-rules', { ...body, name: m.name });
          m.show = false;
          await this.loadPassRules();
          this.toast('success', 'Pass rule saved', m.name);
        } catch (e) {
          this.passRuleError = e.message;
        } finally {
          this.passRuleSaving = false;
        }
      },

      async togglePassRule(rule) {
        try {
          const saved = await api('PUT', `/api/pass-rules/${rule.id}`, { enabled: !rule.enabled });
          this.toast('success', saved.enabled ? 'Pass rule is on' : 'Pass rule is off', saved.name);
        } catch (e) {
          this.toast('error', 'Could not change the rule', e.message);
        }
        await this.loadPassRules();
      },

      async deletePassRule(rule) {
        if (!confirm(`Delete the pass rule "${rule.name}"? This cannot be undone.`)) return;
        try {
          await api('DELETE', `/api/pass-rules/${rule.id}`);
          this.toast('success', 'Pass rule deleted', rule.name);
        } catch (e) {
          this.toast('error', 'Could not delete the rule', e.message);
        }
        await this.loadPassRules();
      },

      // ---- attaching rules to a job ----
      jobTakesPassRules(jobType) {
        return JOB_TYPES.includes(jobType);
      },

      // Every rule, plus attached names that no longer exist so they can be unticked.
      passRuleChoices(attached) {
        const known = new Set(this.passRules.map((r) => r.name));
        const gone = this.passRulesLoaded ? (attached || []).filter((name) => !known.has(name)) : [];
        return [
          ...this.passRules,
          ...gone.map((name) => ({ id: `gone-${name}`, name, enabled: false, gone: true, summary: 'This rule no longer exists. The job cannot run until you untick it.' })),
        ];
      },

      withPassRule(attached, name, on) {
        const others = (attached || []).filter((n) => n !== name);
        return on ? [...others, name] : others;
      },

      // ---- run results ----
      passRulePassed(rule) {
        return (rule.passed_values || 0) + (rule.passed_missing_in_target || 0) + (rule.passed_missing_in_source || 0);
      },

      passRuleHeadline(info) {
        const parts = [`Pass rules: ${info.total_passed || 0} expected difference(s) passed`];
        if (info.violations) parts.push(`${info.violations} rule violation(s)`);
        if (info.disabled?.length) parts.push(`${info.disabled.length} rule(s) off`);
        if (info.warnings?.length) parts.push(`${info.warnings.length} warning(s)`);
        return parts.join(' · ');
      },

      passRuleSampleText(sample) {
        const show = (v) => (v === null || v === undefined || v === '' ? '(blank)' : v);
        const key = Object.entries(sample.key_values || {}).map(([k, v]) => `${k}=${show(v)}`).join(', ');
        return `${key} · ${sample.column}: ${show(sample.source_value)} → ${show(sample.target_value)}`;
      },
    };
  };
})(window);
