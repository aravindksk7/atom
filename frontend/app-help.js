(function (global) {
  const HELP_TOPICS = {
    'job-search': {
      title: 'Job Search',
      content: 'Search jobs by name, description, or tags. The search is case-insensitive and matches partial text.',
    },
    chunkSize: {
      title: 'Chunk Size',
      content: 'Number of rows to process at once. Set to 0 to disable chunking and process all rows in memory. Larger values use more memory but may be faster for simple comparisons.',
    },
    comparisonBackend: {
      title: 'Comparison Backend: pandas or Polars',
      content: 'Used only when Large-table Strategy is In-memory and the job has no pass rules. Pass rules always compare in DuckDB.\n\nIn short: keep pandas. Try Polars when comparing large files or results that fit in memory, and the server has memory to spare.\n\nHow much faster: Polars compares about 2-4 times faster. For 1,000,000 rows x 10 columns that was 0.4-0.6 s with pandas and 0.15 s with Polars; for 300,000 rows x 100 columns 0.6-0.8 s and 0.2-0.3 s; for 10,000 rows there is nothing to gain. These are times on a 24-core machine; expect a smaller gain on a server with few cores.\n\nReading the data is the same for both and usually takes far longer than comparing, so a slow job rarely gets much faster with Polars. Look at the query and the Large-table Strategy first.\n\nMemory: both hold every row of both sides. Polars usually needs more on top of that when there are text columns, 1.2 to 3.5 times as much as pandas in our tests.\n\nWhere Polars behaves differently:\n- A column that mixes text and numbers, or has whole numbers beyond 64 bits, stops the comparison with an error.\n- A date is never equal to the same date written as text.\n- It always stays in memory. With pandas and key columns, a query result above Compare on Disk Above (rows) is compared on disk.\n\nCase-insensitive and whitespace options, tolerances and exclusions work with both.\n\nToo large for memory: choose another Large-table Strategy instead of another backend. Rule of thumb: rows x columns x about 50 bytes x 3 (source, target, merge) must fit comfortably in free memory.',
    },
    reconStrategy: {
      title: 'Large-table Strategy',
      content: 'How rows get compared.\n\nIn-memory (default): both sides are loaded into pandas or Polars (see Comparison Backend). Fastest for small and medium tables. With pandas and key columns (or with pass rules, even when Polars is selected, because pass rules always run in DuckDB), a query result above Compare on Disk Above (rows), or one that is large for the memory of this server, is compared on disk with the same result; the run details say so. Set 0 to keep every job in memory. Files and API responses are already loaded and stay in memory.\n\nStreaming (DuckDB): both queries are read in batches of Stream Batch Rows, each batch is written to disk, and DuckDB joins the two sides, spilling to disk past DuckDB Memory Limit. Leave that limit blank: the server finds its own memory, also inside a container, and running jobs divide it. Python memory stays near one batch. Works for any source, including files and APIs. Every row still crosses the network once.\n\nPushdown: Oracle, PostgreSQL and SQL Server each compute per-bucket row counts and MD5 sums of a canonical form of every row, without sending rows. Buckets that agree count as matched; only buckets that differ are streamed into DuckDB and compared exactly. Identical tables move no rows at all. BLOB and CLOB columns are hashed inside the database (Oracle needs GRANT EXECUTE ON SYS.DBMS_CRYPTO) and come back as their MD5. If either side is another database or a type cannot be hashed, it streams instead and says so in the run log.\n\nAuto: pushdown where available, otherwise streaming. Recommended for any table over a few million rows, wide tables, or tables with BLOB/CLOB columns.\n\nOn a 16 GB server: keep In-memory under roughly 5 million narrow rows; use Auto above that; with BLOB/CLOB columns, use Auto and lower Stream Batch Rows to 10,000-20,000. Max Compare Rows and the Comparison Backend are ignored by Streaming, Pushdown and Auto.\n\nRows with a blank key pair with each other, whichever strategy you choose. If that would make more than 10 million pairs, a comparison on disk reports those rows as missing on both sides and the log says so; choose key columns that identify a row.',
    },
    runProfile: {
      title: 'Run Profile',
      content: 'Full compares every row. Shadow samples a small fraction of rows (Shadow Sample Fraction) via the sampling backend — useful for cheap, fast per-PR checks; rows missing on either side are always kept.',
    },
    hashPrecheck: {
      title: 'Hash Precheck',
      content: 'When enabled, computes hash values for rows first and only performs full row comparison when hashes differ. Significantly speeds up comparisons for large datasets with few actual differences.',
    },
    nullEqualsNull: {
      title: 'NULL Semantics',
      content: 'When enabled, treats two NULL values as equal during comparison. When disabled, NULL != NULL (SQL standard behavior).',
    },
    maxWorkers: {
      title: 'Max Workers',
      content: 'Maximum number of threads used for concurrent work inside a run, such as file pairs in a multi-file job. Jobs in the list still run one at a time. To run jobs in parallel, use a saved sequence, which has its own Max parallel jobs setting.',
    },
    compareTemplate: {
      title: 'Compare Templates',
      content: 'Save and reuse comparison configurations. Templates store your source settings, key columns, and other options so you can quickly repeat common comparisons.',
    },
    sqlQuery: {
      title: 'SQL Query',
      content: 'The SELECT statement used to extract data for comparison. Must include all key columns and comparison columns. Parameterized queries use {env} as a placeholder for the environment name.',
    },
    dsJobParams: {
      title: 'SAP DS Job Params',
      content: 'A JSON object mapping SAP Data Services global variable names to the values to substitute when the job runs, e.g. {"$G_RUN_DATE": "2026-07-24"}. The name can be typed with or without the leading $ (Designer always shows it with one) — the app strips it before sending, since the SOAP call needs the bare name (confirmed live: keeping the $ still runs the job, but the substitution is silently ignored and the variable falls back to its compiled default). For a text/varchar global variable, use a plain value — do not add quotes yourself, the app quotes it for you automatically, e.g. entering 10-Jun-2026 sends \'10-Jun-2026\'.\n\nFor a date-typed global variable, a plain value will NOT work: SAP DS evaluates the substitution as a BODS expression, and a quoted string is not a valid date expression, so it silently falls back to the variable\'s compiled default (commonly today\'s date) with no error. Give the exact BODS expression yourself instead, e.g. {"$G_BUSINESS_DATE": "to_date(\'10-Jun-2026\',\'dd-mon-yyyy\')"} — the app detects a function-call value like this (or an already-quoted \'...\' literal) and sends it through unchanged rather than re-quoting it.\n\nTo drive a value from an atom Custom Variable (Config > Custom Variables) instead of a fixed literal, use a {{VARIABLE_NAME}} placeholder as the value, e.g. {"$G_BUSINESS_DATE": "to_date(\'{{BUSINESS_DATE}}\',\'dd-mon-yyyy\')"}. It is resolved once per run before the job is triggered, using (in priority order) any launch-time override, then the selected Config\'s override, then the variable\'s own default. A placeholder that resolves to blank falls through to the next-lower-priority value; a name with no matching Custom Variable is left as literal text, so check for a typo if the SAP DS side still sees the raw {{...}} string.',
    },
  };

  const COPY_STATES = new WeakMap();

  global.ETL_HELP_METHODS = {
    /** One line under a Backend select. ``strategy`` only where large results can go to disk. */
    backendHint(backend, strategy) {
      if (strategy && strategy !== 'in_memory') return 'Not used: this strategy compares with DuckDB.';
      if (backend === 'polars') {
        return 'Compares about 2-4 times faster, which shows on large data; reading the data takes as long as before. '
          + 'Usually needs more memory, and each column must hold one type of value. '
          + (strategy ? 'Always compares in memory, whatever the size. Choose pandas to let large results move to disk.' : '');
      }
      return 'Safest choice, and fast enough for most comparisons. '
        + (strategy ? 'With key columns and no sampling, large results are compared on disk with DuckDB.' : '');
    },

    showHelp(topic) {
      const entry = HELP_TOPICS[topic];
      if (!entry) return;
      this.helpTitle = entry.title;
      this.helpContent = entry.content;
      this.showingHelp = true;
    },

    helpNormalize(value) {
      return (value || '').toString().toLowerCase();
    },

    helpSectionMatches(section, query) {
      const q = this.helpNormalize(query);
      if (!q) return true;
      if ([section.title, section.intro, section.category]
        .some((value) => this.helpNormalize(value).includes(q))) return true;
      return (section.steps || []).some((step) => this.helpStepMatches(step, q));
    },

    helpFilteredSections() {
      const q = this.helpNormalize((this.helpSearch || '').trim());
      if (!q) return this.helpSections;
      return this.helpSections.filter((section) => this.helpSectionMatches(section, q));
    },

    helpStepMatches(step, query, section) {
      const q = this.helpNormalize(query);
      if (!q) return true;
      if (section && [section.title, section.intro, section.category]
        .some((value) => this.helpNormalize(value).includes(q))) return true;
      const fields = [step.title, step.text, step.where, step.when, step.tip, step.warn];
      if (step.cli) {
        fields.push(step.cli.command, step.cli.description, step.cli.sampleOutput);
        if (Array.isArray(step.cli.params)) {
          step.cli.params.forEach((param) => fields.push(param.flag, param.desc));
        }
      }
      if (step.uiMockup) {
        fields.push(step.uiMockup.title, step.uiMockup.badge);
        if (Array.isArray(step.uiMockup.elements)) {
          step.uiMockup.elements.forEach((element) => fields.push(element.label, element.value));
        }
      }
      return fields.some((value) => this.helpNormalize(value).includes(q));
    },

    scrollToHelp(id) {
      this.helpActiveId = id;
      const element = document.getElementById('help-' + id);
      if (element) element.scrollIntoView({ behavior: 'smooth', block: 'start' });
    },

    async copyCliCommand(command, event) {
      if (!command || !navigator.clipboard || !navigator.clipboard.writeText) return;
      try {
        await navigator.clipboard.writeText(command);
        const button = event && event.currentTarget;
        if (!button) return;
        const label = button.querySelector('span');
        if (!label) return;
        const previous = COPY_STATES.get(button);
        if (previous) clearTimeout(previous.timeoutId);
        const originalText = previous ? previous.originalText : label.textContent;
        const originalAriaLabel = previous ? previous.originalAriaLabel : button.getAttribute('aria-label');
        label.textContent = 'Copied!';
        button.setAttribute('aria-label', (button.dataset.copyLabel ? button.dataset.copyLabel + ' command copied' : 'Command copied'));
        button.dataset.copyState = 'copied';
        const timeoutId = setTimeout(() => {
          label.textContent = originalText;
          if (originalAriaLabel === null) button.removeAttribute('aria-label');
          else button.setAttribute('aria-label', originalAriaLabel);
          delete button.dataset.copyState;
          COPY_STATES.delete(button);
        }, 1800);
        COPY_STATES.set(button, { originalText, originalAriaLabel, timeoutId });
      } catch (error) {
        console.warn('Failed to copy CLI command:', error);
      }
    },

    initKeyboardShortcuts() {
      document.addEventListener('keydown', (e) => {
        const tag = (document.activeElement && document.activeElement.tagName) || '';
        if (['INPUT', 'TEXTAREA', 'SELECT'].includes(tag)) return;

        const isMac = navigator.platform && navigator.platform.toUpperCase().includes('MAC');
        const ctrl = isMac ? e.metaKey : e.ctrlKey;

        if (ctrl && e.key === 's') {
          e.preventDefault();
          if (this.showJobModal) {
            this.saveJob();
          } else if (this.currentView === 'compare') {
            this.saveCompareTemplate();
          }
          return;
        }

        if (e.key === 'Enter') {
          if (this.currentView === 'jobs') {
            this.launchJobs();
          } else if (this.currentView === 'compare') {
            const sub = this.compareSubTab;
            if (sub === 'bo') this.runBOComparison && this.runBOComparison();
            else if (sub === 'reconciliation') this.runReconciliation && this.runReconciliation();
          }
          return;
        }

        if (e.key === 'Escape') {
          if (document.activeElement && document.activeElement.closest('[role="dialog"]')) return;
          if (this.showingHelp) { this.showingHelp = false; return; }
          if (this.showJobModal) { this.showJobModal = false; return; }
          if (this.showCompareTemplatePanel) { this.showCompareTemplatePanel = false; return; }
          if (this.showConfigModal) { this.showConfigModal = false; return; }
          if (this.showBOJobModal) { this.showBOJobModal = false; return; }
          if (this.showDSJobModal) { this.showDSJobModal = false; return; }
          if (this.showScheduleModal) { this.showScheduleModal = false; return; }
          if (this.showHookModal) { this.showHookModal = false; return; }
          if (this.showContractModal) { this.showContractModal = false; return; }
          if (this.drawer && this.drawer.show) { this.drawer.show = false; return; }
        }
      });
    },
  };
})(window);
