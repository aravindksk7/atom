(function (global) {
  'use strict';
  // Legacy result import (Launch tab -> Job Catalog -> "Import legacy results").
  // Uploads result HTML files written by a legacy comparison tool, previews the jobs Atom
  // would create, and saves them. Backend: POST /api/jobs/legacy-import/{preview,commit}.
  const blankState = () => ({
    open: false, files: [], inventory: null, inventoryName: '',
    expectedRoot: '', candidateRoot: '', expectedPrefix: '', candidatePrefix: '',
    dateVariable: '', defaultMatcher: 'same', defaultDigits: 3, readAsText: true,
    preview: null, previewKey: null, loading: false, committing: false, error: '',
    createSelection: false, selectionName: '', confirmOverwrite: false, expanded: {},
  });

  const readBase64 = (file) => new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(',')[1] || '');
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });

  global.ETL_FEATURE_LEGACY_IMPORT = function () {
    return {
      legacyImport: blankState(),

      openLegacyImportModal() {
        this.legacyImport = { ...blankState(), open: true };
        if (!this.customVariables?.length && this.loadCustomVariables) this.loadCustomVariables();
      },

      closeLegacyImportModal() {
        this.legacyImport = blankState();
      },

      async chooseLegacyFiles(event) {
        const picked = Array.from(event.target.files || []);
        event.target.value = '';
        const s = this.legacyImport;
        s.preview = null;
        s.error = '';
        try {
          s.files = await Promise.all(picked.map(async (f) => ({ filename: f.name, content_b64: await readBase64(f) })));
        } catch (e) {
          s.files = [];
          s.error = e.message || 'Could not read the chosen files';
        }
      },

      async chooseLegacyInventory(event) {
        const file = event.target.files && event.target.files[0];
        event.target.value = '';
        const s = this.legacyImport;
        s.preview = null;
        if (!file) { s.inventory = null; s.inventoryName = ''; return; }
        try {
          s.inventory = { filename: file.name, content_b64: await readBase64(file) };
          s.inventoryName = file.name;
        } catch (e) {
          s.inventory = null;
          s.inventoryName = '';
          s.error = e.message || 'Could not read the inventory sheet';
        }
      },

      legacyDefaultMatcherPayload() {
        const s = this.legacyImport;
        if (s.defaultMatcher === 'same') {
          const digits = parseInt(s.defaultDigits, 10);
          return { type: 'same', digits: Number.isFinite(digits) ? digits : 3 };
        }
        if (s.defaultMatcher === 'equals') return { type: 'equals' };
        return null;
      },

      legacyRequestBody() {
        const s = this.legacyImport;
        return {
          files: s.files,
          inventory: s.inventory,
          expected_root: s.expectedRoot.trim(),
          candidate_root: s.candidateRoot.trim(),
          expected_prefix: s.expectedPrefix.trim() || null,
          candidate_prefix: s.candidatePrefix.trim() || null,
          date_variable: s.dateVariable || null,
          default_matcher: this.legacyDefaultMatcherPayload(),
          read_as_text: !!s.readAsText,
        };
      },

      legacyCanPreview() {
        const s = this.legacyImport;
        return Boolean(s.files.length && s.expectedRoot.trim() && s.candidateRoot.trim() && !s.loading);
      },

      async runLegacyPreview() {
        if (!this.legacyCanPreview()) return;
        const s = this.legacyImport;
        s.loading = true;
        s.error = '';
        s.preview = null;
        s.expanded = {};
        s.confirmOverwrite = false;
        try {
          const body = this.legacyRequestBody();
          s.preview = await api('POST', '/api/jobs/legacy-import/preview', body);
          s.previewKey = JSON.stringify(body);
        } catch (e) {
          s.error = e.message;
        } finally {
          s.loading = false;
        }
      },

      applyLegacySuggestions() {
        const s = this.legacyImport;
        const suggested = s.preview?.suggested || {};
        if (suggested.expected_prefix) s.expectedPrefix = suggested.expected_prefix;
        if (suggested.candidate_prefix) s.candidatePrefix = suggested.candidate_prefix;
      },

      toggleLegacyRow(rowNumber) {
        const s = this.legacyImport;
        s.expanded = { ...s.expanded, [rowNumber]: !s.expanded[rowNumber] };
      },

      // True when files or settings changed after the last Preview: the previewed jobs were
      // built from the old settings, so Import waits for a new Preview.
      legacyPreviewStale() {
        const s = this.legacyImport;
        return Boolean(s.preview && s.previewKey !== null && s.previewKey !== JSON.stringify(this.legacyRequestBody()));
      },

      legacyOverwriteCount() {
        return (this.legacyImport.preview?.rows || []).filter(r => r.status === 'valid' && r.will_update).length;
      },

      legacyCanImport() {
        const s = this.legacyImport;
        const p = s.preview;
        return Boolean(
          p && p.rows.length && p.valid_count > 0 && p.invalid_count === 0 && !s.committing
          && !this.legacyPreviewStale()
          && (this.legacyOverwriteCount() === 0 || s.confirmOverwrite)
          && (!s.createSelection || s.selectionName.trim())
        );
      },

      async commitLegacyImport() {
        if (!this.legacyCanImport()) return;
        const s = this.legacyImport;
        s.committing = true;
        s.error = '';
        try {
          const out = await api('POST', '/api/jobs/legacy-import/commit', {
            jobs: s.preview.rows.filter(r => r.status === 'valid').map(r => r.job),
            selection_name: s.createSelection ? s.selectionName.trim() : null,
            confirm_overwrite: !!s.confirmOverwrite,
          });
          const note = out.selection ? ` and selection "${out.selection.name}"` : '';
          this.toast('success', 'Legacy results imported', `${out.jobs.length} job(s)${note} saved.`);
          this.closeLegacyImportModal();
          if (this.loadJobs) await this.loadJobs();
          if (out.selection && this.loadJobSelections) await this.loadJobSelections();
        } catch (e) {
          s.error = e.message;
        } finally {
          s.committing = false;
        }
      },
    };
  };
})(window);
