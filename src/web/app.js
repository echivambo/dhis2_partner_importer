/**
 * DHIS2 Partner Importer - Frontend App Logic
 * Integrates with FastAPI REST endpoints, handles state management,
 * UI Tab switching, workflow wizard, global file upload, and dynamic settings.
 */

document.addEventListener('DOMContentLoaded', () => {
    // --- STATE MANAGEMENT ---
    let currentUser = null;
    let loadedPartners = {};
    let loadedReports = {};
    let loadedSources = {};
    let activePartnerId = "";
    let activeReportId = "";
    let activeSourceId = "";
    let selectedYear = "2026";
    let selectedMonth = "01";
    let systemLogs = [];
    let lastValidationSummary = null;

    // --- DOM ELEMENT REFERENCES ---
    const tabButtons = document.querySelectorAll('.nav-tab');
    const tabPanels = document.querySelectorAll('.tab-panel');

    // Importer Tab Controls
    const selectPartner = document.getElementById('select-partner');
    const selectReport = document.getElementById('select-report');
    const selectSource = document.getElementById('select-source');
    const selectYear = document.getElementById('select-year');
    const selectMonth = document.getElementById('select-month');
    const lblPartnerAoc = document.getElementById('lbl-partner-aoc');
    const btnExtract = document.getElementById('btn-extract');
    const btnValidate = document.getElementById('btn-validate');
    const btnDryRun = document.getElementById('btn-dryrun');
    const btnImport = document.getElementById('btn-import');
    const validationAlertBox = document.getElementById('validation-alert-box');
    const pipelineStatusText = document.getElementById('pipeline-status-text');
    const previewCard = document.getElementById('preview-card');
    const tablePreviewBody = document.getElementById('table-preview') ? document.getElementById('table-preview').querySelector('tbody') : null;
    const consoleLogs = document.getElementById('console-logs');
    const btnClearLogs = document.getElementById('btn-clear-logs');

    // Sync initial Year/Month with DOM defaults
    if (selectYear) selectedYear = selectYear.value;
    if (selectMonth) selectedMonth = selectMonth.value;

    // Mappings Tab Controls
    const btnDownloadMapping = document.getElementById('btn-download-mapping');
    const btnRefreshMappingInfo = document.getElementById('btn-refresh-mapping-info');
    const lblMappingDeCount = document.getElementById('lbl-mapping-de-count');
    const lblMappingOuCount = document.getElementById('lbl-mapping-ou-count');
    const lblMappingLastUpdated = document.getElementById('lbl-mapping-last-updated');
    const mappingDragArea = document.getElementById('mapping-drag-area');
    const fileMappingUpload = document.getElementById('file-mapping-upload');
    const uploadFileInfo = document.getElementById('upload-file-info');

    // Settings Tab Controls
    const formSettings = document.getElementById('form-settings');
    const btnResetSettings = document.getElementById('btn-reset-settings');
    const txtDestUrl = document.getElementById('txt-dest-url');
    const txtDestUsername = document.getElementById('txt-dest-username');
    const txtDestPassword = document.getElementById('txt-dest-password');
    const txtDestPat = document.getElementById('txt-dest-pat');
    const chkVerifySsl = document.getElementById('chk-verify-ssl');
    
    const btnAddPartnerRow = document.getElementById('btn-add-partner-row');
    const btnAddSourceRow = document.getElementById('btn-add-source-row');
    const btnAddReportRow = document.getElementById('btn-add-report-row');
    
    const tablePartnersBody = document.querySelector('#table-settings-partners tbody');
    const tableSourcesBody = document.querySelector('#table-settings-sources tbody');
    const tableReportsBody = document.querySelector('#table-settings-reports tbody');

    // Modal Confirmation Controls
    const modalConfirmImport = document.getElementById('modal-confirm-import');
    const btnModalCancel = document.getElementById('btn-modal-cancel');
    const btnModalConfirm = document.getElementById('btn-modal-confirm');
    const chkModalComplete = null;
    const chkModalIgnore = null;

    // --- TAB NAVIGATION SWITCHING ---
    tabButtons.forEach(btn => {
        btn.addEventListener('click', () => {
            const targetTab = btn.getAttribute('data-tab');
            
            tabButtons.forEach(b => b.classList.remove('active'));
            btn.classList.add('active');

            tabPanels.forEach(panel => {
                if (panel.id === targetTab) {
                    panel.classList.add('active');
                } else {
                    panel.classList.remove('active');
                }
            });

            if (targetTab === 'dashboard-tab') {
                runConnectionHealthChecks();
            } else if (targetTab === 'mappings-tab') {
                fetchMappingInfo();
            } else if (targetTab === 'settings-tab') {
                fetchSettings();
                fetchUsers();
            } else if (targetTab === 'logs-tab') {
                fetchAuditLogs();
            }
        });
    });

    // --- UTILITY: LOGGING SYSTEM ---
    function logToConsole(message, type = 'info') {
        const timestamp = new Date().toLocaleTimeString();
        let formattedMsg = `[${timestamp}] [${type.toUpperCase()}] ${message}\n`;
        
        systemLogs.push(formattedMsg);
        consoleLogs.textContent = systemLogs.join('');
        consoleLogs.scrollTop = consoleLogs.scrollHeight;
    }

    btnClearLogs.addEventListener('click', () => {
        systemLogs = [];
        consoleLogs.textContent = '';
    });

    // --- INITIALIZATION ---
    async function initApp() {
        logToConsole("Initializing DHIS2 Data Importer application...", "info");
        await fetchPartnersAndReports();
        await fetchMappingInfo();
        await runConnectionHealthChecks();
    }

    function escapeHtml(str) {
        return String(str ?? '')
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function formatSourceOptionLabel(sourceId, srcObj) {
        const label = srcObj?.name ? `${srcObj.name} [${sourceId}]` : sourceId;
        const user = srcObj?.username ? srcObj.username : 'no-user';
        const url = srcObj?.base_url || sourceId;
        return `${label} (${user} @ ${url})`;
    }

    // --- API: HEALTH CHECK STATUSES ---
    async function runConnectionHealthChecks() {
        logToConsole("Running connection health checks...", "info");
        updateHealthCard('health-dest-card', 'Checking...', 'yellow');

        // Dynamically build health check cards for each configured source credential
        const grid = document.getElementById('dashboard-health-grid');
        const destCard = document.getElementById('health-dest-card');
        grid.innerHTML = '';
        grid.appendChild(destCard);

        Object.keys(loadedSources).forEach(sourceId => {
            const srcObj = loadedSources[sourceId] || {};
            const safeId = sourceId.replace(/[^a-zA-Z0-9]/g, '-');
            const titleText = srcObj.name ? `${srcObj.name} (${sourceId})` : `Source: ${sourceId}`;
            const userText = srcObj.username ? `User: ${srcObj.username}` : '';
            const card = document.createElement('div');
            card.className = 'card status-card';
            card.id = `health-source-${safeId}`;
            card.innerHTML = `
                <div class="status-indicator yellow"></div>
                <div class="card-body">
                    <h3>${escapeHtml(titleText)}</h3>
                    <p class="server-url" style="word-break: break-all;">${escapeHtml(srcObj.base_url || sourceId)}</p>
                    ${userText ? `<p style="font-size: 0.8em; color: #555; margin: 0 0 8px 0;">${escapeHtml(userText)}</p>` : ''}
                    <span class="badge badge-warning">Checking...</span>
                </div>
            `;
            grid.appendChild(card);
        });

        try {
            const res = await fetch('/api/health');
            const data = await res.json();

            if (data.status === 'success') {
                const dest = data.destination;
                if (dest.status === 'Connected') {
                    updateHealthCard('health-dest-card', `Online (v${dest.version})`, 'green', dest.error);
                } else {
                    updateHealthCard('health-dest-card', 'Offline', 'red', dest.error);
                }

                const sources = data.sources || {};
                Object.keys(sources).forEach(sourceId => {
                    const s_status = sources[sourceId];
                    const safeId = sourceId.replace(/[^a-zA-Z0-9]/g, '-');
                    const cardId = `health-source-${safeId}`;
                    if (s_status.status === 'Connected') {
                        updateHealthCard(cardId, `Online (v${s_status.version})`, 'green', s_status.error);
                    } else {
                        updateHealthCard(cardId, 'Offline', 'red', s_status.error);
                    }
                });
                
                logToConsole("Health checks completed.", "info");
            }
        } catch (error) {
            logToConsole(`Failed to retrieve health status: ${error}`, "error");
            updateHealthCard('health-dest-card', 'Error', 'red', error.message);
            Object.keys(loadedSources).forEach(sourceId => {
                const safeId = sourceId.replace(/[^a-zA-Z0-9]/g, '-');
                updateHealthCard(`health-source-${safeId}`, 'Error', 'red', error.message);
            });
        }
    }

    function updateHealthCard(cardId, statusText, color, errorMsg = null) {
        const card = document.getElementById(cardId);
        if (!card) return;

        const indicator = card.querySelector('.status-indicator');
        const badge = card.querySelector('.badge');

        indicator.className = 'status-indicator ' + color;
        badge.textContent = statusText;
        badge.className = 'badge';
        if (color === 'green') badge.classList.add('badge-success');
        else if (color === 'red') badge.classList.add('badge-danger');
        else badge.classList.add('badge-warning');

        if (errorMsg) {
            card.title = `Error Details: ${errorMsg}`;
        } else {
            card.title = '';
        }
    }

    // --- API: PARTNER, SOURCE & REPORT DROPDOWNS ---
    async function fetchPartnersAndReports() {
        try {
            const res = await fetch('/api/partners');
            const data = await res.json();

            if (data.status === 'success') {
                loadedPartners = data.partners || {};
                loadedReports = data.reports || {};
                loadedSources = data.sources || {};

                // Populate Partners dropdown
                selectPartner.innerHTML = '<option value="">Select a partner...</option>';
                Object.keys(loadedPartners).forEach(key => {
                    const opt = document.createElement('option');
                    opt.value = key;
                    opt.textContent = loadedPartners[key].name;
                    selectPartner.appendChild(opt);
                });

                // Populate Reports dropdown
                selectReport.innerHTML = '<option value="">Select a report...</option>';
                Object.keys(loadedReports).forEach(key => {
                    const opt = document.createElement('option');
                    opt.value = key;
                    opt.textContent = loadedReports[key].name;
                    selectReport.appendChild(opt);
                });

                // Populate Source Credentials dropdown on Import Data tab
                if (selectSource) {
                    selectSource.innerHTML = '<option value="">Auto (Report default / Match URL)</option>';
                    Object.keys(loadedSources).forEach(sourceId => {
                        const opt = document.createElement('option');
                        opt.value = sourceId;
                        opt.textContent = formatSourceOptionLabel(sourceId, loadedSources[sourceId]);
                        selectSource.appendChild(opt);
                    });
                }

                document.getElementById('lbl-dest-url').textContent = "Target Central Instance";
            }
        } catch (error) {
            logToConsole(`Failed loading partners and reports list: ${error}`, "error");
        }
    }

    selectPartner.addEventListener('change', () => {
        activePartnerId = selectPartner.value;
        resetPipelineWizard();
        
        if (activePartnerId) {
            const partnerObj = loadedPartners[activePartnerId];
            lblPartnerAoc.textContent = partnerObj.attribute_option_combo || 'None';
            logToConsole(`Active partner switched to: ${activePartnerId}`, "info");
        } else {
            lblPartnerAoc.textContent = 'None';
        }
    });

    selectReport.addEventListener('change', () => {
        activeReportId = selectReport.value;
        if (selectSource) {
            const rep = loadedReports[activeReportId];
            const configuredSourceId = rep && rep.source_id ? rep.source_id : "";
            if (configuredSourceId && loadedSources[configuredSourceId]) {
                selectSource.value = configuredSourceId;
                activeSourceId = configuredSourceId;
            } else {
                selectSource.value = "";
                activeSourceId = "";
            }
        }
        resetPipelineWizard();
    });

    if (selectSource) {
        selectSource.addEventListener('change', () => {
            activeSourceId = selectSource.value;
            resetPipelineWizard();
        });
    }

    selectYear.addEventListener('change', () => {
        selectedYear = selectYear.value;
        resetPipelineWizard();
    });

    selectMonth.addEventListener('change', () => {
        selectedMonth = selectMonth.value;
        resetPipelineWizard();
    });

    // --- PIPELINE RUN WORKFLOWS ---

    function resetPipelineWizard() {
        lastValidationSummary = null;
        btnValidate.setAttribute('disabled', 'true');
        btnDryRun.setAttribute('disabled', 'true');
        btnImport.setAttribute('disabled', 'true');
        
        document.querySelectorAll('.wizard-step').forEach(step => {
            step.className = 'wizard-step';
            if (step.id === 'step-extract') step.classList.add('active');
        });

        if (previewCard) previewCard.classList.add('hide');
        validationAlertBox.classList.add('hide');
        pipelineStatusText.textContent = "Parameters changed. Ready to extract data.";
    }

    // 1. EXTRACTION STEP
    btnExtract.addEventListener('click', async () => {
        if (!activePartnerId || !activeReportId || !selectedYear || !selectedMonth) {
            alert("Please select a partner, a report, and a valid period (Year and Month).");
            return;
        }

        const periodVal = `${selectedYear}${selectedMonth}`;
        const chosenSourceId = selectSource ? selectSource.value : "";
        logToConsole(`Starting extraction for partner ${activePartnerId} using report ${activeReportId} for period ${periodVal}${chosenSourceId ? ` (credential: ${chosenSourceId})` : ''}...`, "info");
        pipelineStatusText.textContent = "Extracting records from source pivot table...";
        btnExtract.setAttribute('disabled', 'true');
        
        try {
            const res = await fetch('/api/extract', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    partner_id: activePartnerId,
                    report_id: activeReportId,
                    year: selectedYear,
                    month: selectedMonth,
                    source_id: chosenSourceId || null
                })
            });
            const data = await res.json();

            if (res.ok && data.status === 'success') {
                const credInfo = data.source_id ? ` via credential '${data.source_id}' (${data.source_username || 'N/A'})` : '';
                logToConsole(`Extraction completed${credInfo}. Raw records found: ${data.records_extracted} (OUs: ${data.unique_org_units}, DEs: ${data.unique_data_elements})`, "success");
                pipelineStatusText.textContent = `Records extracted: ${data.records_extracted} (${data.unique_org_units} Org Units, ${data.unique_data_elements} Data Elements). Ready for validation.`;
                
                document.getElementById('step-extract').className = 'wizard-step completed';
                document.getElementById('step-validate').className = 'wizard-step active';
                btnValidate.removeAttribute('disabled');
                btnDryRun.setAttribute('disabled', 'true');
                btnImport.setAttribute('disabled', 'true');
                validationAlertBox.classList.add('hide');
                lastValidationSummary = null;
            } else {
                throw new Error(data.detail || "Server extraction failed.");
            }
        } catch (error) {
            logToConsole(error.message, "error");
            pipelineStatusText.textContent = `Extraction failed: ${error.message}`;
        } finally {
            btnExtract.removeAttribute('disabled');
        }
    });

    // 2. VALIDATION STEP
    btnValidate.addEventListener('click', async () => {
        logToConsole("Running UID mappings translation and validation rules...", "info");
        pipelineStatusText.textContent = "Translating codes and validating mappings...";
        btnValidate.setAttribute('disabled', 'true');
        validationAlertBox.classList.add('hide');
        
        try {
            const res = await fetch('/api/validate', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ partner_id: activePartnerId })
            });
            const data = await res.json();

            if (res.ok && data.status === 'success') {
                lastValidationSummary = data;
                logToConsole(
                    `Validation completed: Org Units mapped=${data.mapped_ou_count}/${data.total_ou_count}, ` +
                    `Data Elements mapped=${data.mapped_de_count}/${data.total_de_count}, ` +
                    `Transferable records=${data.mapped_records_count}/${data.total_records}.`,
                    data.is_valid ? "success" : (data.can_partial_import ? "warning" : "error")
                );

                if (previewCard) {
                    renderPreviewTable(data.preview);
                    previewCard.classList.remove('hide');
                }

                showValidationAlert(data);

                if (data.is_valid) {
                    pipelineStatusText.textContent =
                        `All mappings validated! ${data.mapped_ou_count}/${data.total_ou_count} Org Units mapped (${data.mapped_records_count} records ready). Ready for Dry Run or Import.`;
                    document.getElementById('step-validate').className = 'wizard-step completed';
                    document.getElementById('step-dryrun').className = 'wizard-step active';
                    btnDryRun.removeAttribute('disabled');
                    btnImport.removeAttribute('disabled');
                } else if (data.can_partial_import) {
                    pipelineStatusText.textContent =
                        `Partial mapping: ${data.mapped_ou_count} of ${data.total_ou_count} Org Units mapped ` +
                        `(${data.mapped_records_count} of ${data.total_records} records ready to transfer; ${data.unmapped_records_count} unmapped will be skipped).`;
                    document.getElementById('step-validate').className = 'wizard-step completed';
                    document.getElementById('step-dryrun').className = 'wizard-step active';
                    btnDryRun.removeAttribute('disabled');
                    btnImport.removeAttribute('disabled');
                } else {
                    pipelineStatusText.textContent =
                        `Validation blocked: ${data.mapped_ou_count}/${data.total_ou_count} Org Units mapped, 0 transferable records (or configuration error).`;
                    document.getElementById('step-validate').className = 'wizard-step active';
                    btnDryRun.setAttribute('disabled', 'true');
                    btnImport.setAttribute('disabled', 'true');
                }
            } else {
                throw new Error(data.detail || "Server validation failed.");
            }
        } catch (error) {
            logToConsole(error.message, "error");
            pipelineStatusText.textContent = `Validation failed: ${error.message}`;
        } finally {
            btnValidate.removeAttribute('disabled');
        }
    });

    function renderPreviewTable(records) {
        if (!tablePreviewBody) return;
        tablePreviewBody.innerHTML = '';
        if (!records || records.length === 0) {
            tablePreviewBody.innerHTML = '<tr><td colspan="5" class="text-center">No transformed data available.</td></tr>';
            return;
        }

        records.forEach(row => {
            const tr = document.createElement('tr');
            const deClass = row.dest_data_element ? '' : 'text-danger font-bold';
            const ouClass = row.dest_org_unit ? '' : 'text-danger font-bold';

            tr.innerHTML = `
                <td>${row.source_data_element || '-'}</td>
                <td class="${deClass}">${row.dest_data_element || 'Unmapped'}</td>
                <td>${row.source_org_unit || '-'}</td>
                <td class="${ouClass}">${row.dest_org_unit || 'Unmapped'}</td>
                <td>${row.value || '0'}</td>
            `;
            tablePreviewBody.appendChild(tr);
        });
    }

    function showValidationAlert(data) {
        validationAlertBox.innerHTML = '';

        const isFullSuccess = data.is_valid;
        const isPartial = !data.is_valid && data.can_partial_import;

        const bgColor = isFullSuccess ? '#f3f9f4' : (isPartial ? '#fff8e6' : '#ffeef0');
        const borderColor = isFullSuccess ? '#107c41' : (isPartial ? '#e67e22' : '#d83b01');
        const titleColor = isFullSuccess ? '#107c41' : (isPartial ? '#b75c00' : '#d83b01');
        const titleText = isFullSuccess
            ? '✅ Validation Passed — 100% Mapped'
            : (isPartial
                ? '⚠️ Partial Mapping — Mapped Records Ready for Transfer'
                : '❌ Validation Blocked — Errors or No Mapped Records');

        let contentHtml = `
            <div style="background-color: ${bgColor}; border-left: 5px solid ${borderColor}; padding: 15px; border-radius: 4px; font-family: inherit; display: flex; flex-direction: column; gap: 12px;">
                <h4 style="color: ${titleColor}; margin: 0; font-size: 1.08em;">${titleText}</h4>

                <!-- Mapping Coverage Summary Cards -->
                <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 10px;">
                    <div style="background: #fff; border: 1px solid #e0e4e8; border-radius: 6px; padding: 10px 12px;">
                        <div style="font-size: 0.78em; color: #666; text-transform: uppercase;">Organisation Units</div>
                        <div style="font-size: 1.25em; font-weight: 700; color: ${data.mapped_ou_count > 0 ? '#107c41' : '#c62828'};">
                            ${data.mapped_ou_count} / ${data.total_ou_count} mapped
                        </div>
                        <div style="font-size: 0.8em; color: #666;">${data.missing_ou_count} unmapped</div>
                    </div>
                    <div style="background: #fff; border: 1px solid #e0e4e8; border-radius: 6px; padding: 10px 12px;">
                        <div style="font-size: 0.78em; color: #666; text-transform: uppercase;">Data Elements</div>
                        <div style="font-size: 1.25em; font-weight: 700; color: ${data.mapped_de_count > 0 ? '#107c41' : '#c62828'};">
                            ${data.mapped_de_count} / ${data.total_de_count} mapped
                        </div>
                        <div style="font-size: 0.8em; color: #666;">${data.missing_de_count} unmapped</div>
                    </div>
                    <div style="background: #fff; border: 1px solid #e0e4e8; border-radius: 6px; padding: 10px 12px;">
                        <div style="font-size: 0.78em; color: #666; text-transform: uppercase;">Records Ready to Transfer</div>
                        <div style="font-size: 1.25em; font-weight: 700; color: ${data.mapped_records_count > 0 ? '#005a9c' : '#c62828'};">
                            ${data.mapped_records_count} / ${data.total_records} records
                        </div>
                        <div style="font-size: 0.8em; color: #666;">${data.unmapped_records_count} will be skipped</div>
                    </div>
                </div>
        `;

        // Partial transfer option toggle
        if (isPartial) {
            contentHtml += `
                <div style="background: #fff; border: 1px solid #f0c36d; border-radius: 6px; padding: 10px 12px; display: flex; align-items: center; gap: 10px;">
                    <input type="checkbox" id="chk-allow-partial-import" checked style="width: 18px; height: 18px; cursor: pointer;">
                    <label for="chk-allow-partial-import" style="cursor: pointer; font-size: 0.92em; color: #333; margin: 0;">
                        <strong>Allow partial transfer:</strong> Transfer the <strong>${data.mapped_records_count}</strong> mapped records
                        (<strong>${data.mapped_ou_count}</strong> of ${data.total_ou_count} Org Units) to the destination server and skip the
                        <strong>${data.unmapped_records_count}</strong> unmapped records.
                    </label>
                </div>
            `;
        }
        
        // 1. Critical Errors
        if (data.errors && data.errors.length > 0) {
            contentHtml += `
                <div>
                    <strong style="color: #d83b01; font-size: 0.9em;">Critical Configuration Errors:</strong>
                    <ul style="margin: 5px 0 0 20px; padding: 0; font-size: 0.85em; color: #333; line-height: 1.4;">
                        ${data.errors.map(err => `<li>${escapeHtml(err)}</li>`).join('')}
                    </ul>
                </div>
            `;
        }
        
        // 2. Missing Data Elements
        if (data.missing_de_count > 0) {
            contentHtml += `
                <div>
                    <strong style="color: ${titleColor}; font-size: 0.9em;">Unmapped Data Elements (${data.missing_de_count}):</strong>
                    <div style="font-size: 0.8em; color: #555; background: #fff; padding: 8px; border: 1px solid #ddd; border-radius: 4px; max-height: 120px; overflow-y: auto; margin-top: 5px; font-family: monospace; white-space: pre-wrap; line-height: 1.4;">${escapeHtml(data.missing_de_list.join('\n'))}</div>
                </div>
            `;
        }
        
        // 3. Missing Organisation Units
        if (data.missing_ou_count > 0) {
            contentHtml += `
                <div>
                    <strong style="color: ${titleColor}; font-size: 0.9em;">Unmapped Organisation Units (${data.missing_ou_count}):</strong>
                    <div style="font-size: 0.8em; color: #555; background: #fff; padding: 8px; border: 1px solid #ddd; border-radius: 4px; max-height: 120px; overflow-y: auto; margin-top: 5px; font-family: monospace; white-space: pre-wrap; line-height: 1.4;">${escapeHtml(data.missing_ou_list.join('\n'))}</div>
                </div>
            `;
        }
        
        // 4. Invalid Periods
        if (data.invalid_periods_count > 0) {
            contentHtml += `
                <div>
                    <strong style="color: #d83b01; font-size: 0.9em;">Invalid Period Formats (${data.invalid_periods_count}):</strong>
                    <div style="font-size: 0.8em; color: #555; background: #fff; padding: 8px; border: 1px solid #ddd; border-radius: 4px; max-height: 80px; overflow-y: auto; margin-top: 5px; font-family: monospace; white-space: pre-wrap; line-height: 1.4;">${escapeHtml(data.invalid_periods_list.join('\n'))}</div>
                </div>
            `;
        }
        
        // 5. Download Button & Tips (if missing mappings exist)
        if (data.missing_de_count > 0 || data.missing_ou_count > 0) {
            contentHtml += `
                <div style="margin-top: 5px; border-top: 1px solid rgba(0,0,0,0.08); padding-top: 12px;">
                    <a href="/api/mapping/download?t=${Date.now()}" download style="background-color: #d83b01; color: white; padding: 8px 16px; text-decoration: none; border-radius: 4px; font-weight: bold; display: inline-block; font-size: 0.9em; box-shadow: 0 2px 4px rgba(0,0,0,0.1);">
                        📥 Download Updated Mapping Sheet
                    </a>
                    <p style="margin: 8px 0 0 0; font-size: 0.8em; color: #555; line-height: 1.4;">
                        To map the remaining items, open the Excel file, fill in <strong>Destination UID</strong>, save it, and upload it in <strong>Manage Mappings</strong>. Or proceed directly with <strong>Simulate Import</strong> / <strong>Import to Destination</strong> to transfer the mapped records now.
                    </p>
                </div>
            `;
        }
        
        contentHtml += `</div>`;
        validationAlertBox.innerHTML = contentHtml;
        validationAlertBox.classList.remove('hide');

        // Bind partial import checkbox to enable/disable Dry Run & Import buttons
        const chkPartial = document.getElementById('chk-allow-partial-import');
        if (chkPartial) {
            chkPartial.addEventListener('change', () => {
                if (chkPartial.checked) {
                    btnDryRun.removeAttribute('disabled');
                    btnImport.removeAttribute('disabled');
                } else {
                    btnDryRun.setAttribute('disabled', 'true');
                    btnImport.setAttribute('disabled', 'true');
                }
            });
        }
    }

    function shouldIgnoreMissingMappings() {
        if (!lastValidationSummary) return false;
        if (lastValidationSummary.is_valid) return false;
        const chkPartial = document.getElementById('chk-allow-partial-import');
        return Boolean(lastValidationSummary.can_partial_import && (!chkPartial || chkPartial.checked));
    }

    // 3. DRY RUN (SIMULATION)
    btnDryRun.addEventListener('click', async () => {
        logToConsole("Starting Dry Run import simulation to target server...", "info");
        pipelineStatusText.textContent = "Simulating data write on DHIS2...";
        btnDryRun.setAttribute('disabled', 'true');
        const ignoreMissing = shouldIgnoreMissingMappings();
        
        try {
            const res = await fetch('/api/dry-run', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ partner_id: activePartnerId, ignore_missing_mappings: ignoreMissing })
            });
            const data = await res.json();

            if (res.ok && data.status === 'success') {
                logToConsole(`Dry Run finished. Server status: ${data.import_status}`, "success");
                logToConsole(`Summary: Extracted=${data.records_extracted}, Ready to Transfer=${data.records_transformed}, Skipped=${data.skipped_records || 0}, MarkComplete=${data.will_mark_complete}`, "info");
                
                pipelineStatusText.textContent = data.message || `Simulation completed! Ready for definitive Import (${data.records_transformed} records).`;
                document.getElementById('step-dryrun').className = 'wizard-step completed';
                document.getElementById('step-import').className = 'wizard-step active';
            } else {
                throw new Error(data.detail || "Server Dry Run failed.");
            }
        } catch (error) {
            logToConsole(error.message, "error");
            pipelineStatusText.textContent = `Simulation failed: ${error.message}`;
        } finally {
            btnDryRun.removeAttribute('disabled');
        }
    });

    // 4. IMPORT STEP
    btnImport.addEventListener('click', () => {
        const msgEl = document.getElementById('modal-confirm-import-msg');
        if (msgEl && lastValidationSummary) {
            const s = lastValidationSummary;
            if (!s.is_valid && s.can_partial_import) {
                msgEl.innerHTML =
                    `<strong>Partial Transfer:</strong> You are about to transfer <strong>${s.mapped_records_count} of ${s.total_records}</strong> mapped records ` +
                    `(<strong>${s.mapped_ou_count} of ${s.total_ou_count}</strong> Organisation Units mapped) to the central DHIS2 server. ` +
                    `The remaining <strong>${s.unmapped_records_count}</strong> unmapped records will be skipped. Do you want to proceed?`;
            } else {
                msgEl.innerHTML =
                    `You are about to transfer all <strong>${s.mapped_records_count}</strong> mapped records ` +
                    `(<strong>${s.mapped_ou_count}</strong> Organisation Units) permanently to the central DHIS2 server. Do you want to proceed?`;
            }
        }
        modalConfirmImport.classList.remove('hide');
    });

    btnModalCancel.addEventListener('click', () => {
        modalConfirmImport.classList.add('hide');
    });

    btnModalConfirm.addEventListener('click', async () => {
        modalConfirmImport.classList.add('hide');
        const complete = false;
        const ignoreMissing = shouldIgnoreMissingMappings();
        
        logToConsole(`Executing LIVE import to target DHIS2 server${ignoreMissing ? ' (Partial Transfer mode)' : ''}...`, "warning");
        pipelineStatusText.textContent = "Executing final data import...";
        btnImport.setAttribute('disabled', 'true');
        btnDryRun.setAttribute('disabled', 'true');
        
        try {
            const res = await fetch('/api/import', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    partner_id: activePartnerId,
                    ignore_missing_mappings: ignoreMissing,
                    mark_as_complete: complete
                })
            });
            const data = await res.json();

            if (res.ok && data.status === 'success') {
                const total = data.total_records || 0;
                const extracted = data.records_extracted || total;
                const skipped = data.skipped_records || 0;
                const imported = data.import_count?.imported ?? 0;
                const updated = data.import_count?.updated ?? 0;
                const ignored = data.import_count?.ignored ?? 0;
                
                let statusVal = data.import_status || 'SUCCESS';
                if (statusVal === 'WARNING' && (imported > 0 || updated > 0)) {
                    statusVal = 'SUCCESS';
                }
                
                logToConsole(`LIVE IMPORT COMPLETED! Outcome Status: ${statusVal}`, "success");
                logToConsole(`Message: ${data.message}`, "info");
                logToConsole(`Submitted: ${total}/${extracted} (Skipped unmapped: ${skipped}) | DHIS2 Result: Imported=${imported}, Updated=${updated}, Ignored=${ignored}`, "info");

                if (data.conflicts && data.conflicts.length > 0) {
                    data.conflicts.forEach(c => {
                        logToConsole(`DHIS2 Conflict: ${c.object ? `[${c.object}] ` : ''}${c.value || JSON.stringify(c)}`, "warning");
                    });
                }
                
                if (data.completion_report) {
                    logToConsole(`DataSet Completion Status: ${data.completion_report.status || 'N/A'}`, "info");
                }
                
                pipelineStatusText.textContent =
                    `Import completed! Status: ${statusVal}. Submitted: ${total}/${extracted} mapped records ` +
                    `(Imported: ${imported}, Updated: ${updated}, Ignored by DHIS2: ${ignored}, Skipped unmapped: ${skipped}).`;
                document.getElementById('step-import').className = 'wizard-step completed';
            } else {
                throw new Error(data.detail || "Server Live Import failed.");
            }
        } catch (error) {
            logToConsole(error.message, "error");
            pipelineStatusText.textContent = `Import failed: ${error.message}`;
        } finally {
            btnImport.removeAttribute('disabled');
            btnDryRun.removeAttribute('disabled');
        }
    });

    // --- MAPPINGS MANAGEMENT ---

    async function fetchMappingInfo() {
        try {
            const res = await fetch(`/api/mapping/info?t=${Date.now()}`, { cache: 'no-store' });
            if (!res.ok) return;
            const data = await res.json();
            if (data.status === 'success') {
                if (lblMappingDeCount) lblMappingDeCount.textContent = data.data_elements_count ?? 0;
                if (lblMappingOuCount) lblMappingOuCount.textContent = data.organisation_units_count ?? 0;
                if (lblMappingLastUpdated) {
                    lblMappingLastUpdated.textContent = data.last_modified
                        ? new Date(data.last_modified).toLocaleString()
                        : 'Not found';
                }
            }
        } catch (err) {
            console.error("Failed to fetch mapping info:", err);
        }
    }

    if (btnRefreshMappingInfo) {
        btnRefreshMappingInfo.addEventListener('click', () => {
            fetchMappingInfo();
            logToConsole("Refreshed active mappings.xlsx summary.", "info");
        });
    }

    btnDownloadMapping.addEventListener('click', () => {
        logToConsole("Downloading global mappings.xlsx file...", "info");
        window.location.href = `/api/mapping/download?t=${Date.now()}`;
    });

    mappingDragArea.addEventListener('click', () => {
        fileMappingUpload.value = "";
        fileMappingUpload.click();
    });

    mappingDragArea.addEventListener('dragover', (e) => {
        e.preventDefault();
        mappingDragArea.classList.add('drag-over');
    });

    mappingDragArea.addEventListener('dragleave', () => {
        mappingDragArea.classList.remove('drag-over');
    });

    mappingDragArea.addEventListener('drop', (e) => {
        e.preventDefault();
        mappingDragArea.classList.remove('drag-over');
        if (e.dataTransfer.files.length > 0) {
            handleMappingFileSelect(e.dataTransfer.files[0]);
        }
    });

    fileMappingUpload.addEventListener('change', () => {
        if (fileMappingUpload.files.length > 0) {
            handleMappingFileSelect(fileMappingUpload.files[0]);
        }
    });

    async function handleMappingFileSelect(file) {
        uploadFileInfo.textContent = `Uploading ${file.name}...`;
        uploadFileInfo.className = "margin-top-10 text-center font-bold";
        logToConsole(`Uploading global mapping file: ${file.name}...`, "info");

        const formData = new FormData();
        formData.append('file', file);

        try {
            const res = await fetch('/api/mapping/upload', {
                method: 'POST',
                body: formData
            });
            const data = await res.json();

            if (res.ok && data.status === 'success') {
                const summaryMsg = `✓ Updated from ${data.filename || file.name}! Loaded ${data.data_elements_count} Data Elements and ${data.organisation_units_count} Organisation Units.`;
                uploadFileInfo.textContent = summaryMsg;
                uploadFileInfo.className = "margin-top-10 text-center font-bold text-success";
                logToConsole(summaryMsg, "success");
                fileMappingUpload.value = "";

                await fetchMappingInfo();
                
                const isExtractDone = document.getElementById('step-extract').classList.contains('completed');
                if (isExtractDone && activePartnerId) {
                    logToConsole("Re-running validation automatically with newly uploaded mappings...", "info");
                    btnValidate.removeAttribute('disabled');
                    btnValidate.click();
                }
            } else {
                throw new Error(data.detail || "Upload failed on server.");
            }
        } catch (error) {
            uploadFileInfo.textContent = `Upload error: ${error.message}`;
            uploadFileInfo.className = "margin-top-10 text-center font-bold text-danger";
            logToConsole(`Upload failed: ${error.message}`, "error");
            fileMappingUpload.value = "";
        }
    }

    // --- CONFIGURATIONS AND SETTINGS ---

    async function fetchSettings() {
        logToConsole("Loading connection configurations...", "info");
        try {
            const res = await fetch('/api/settings');
            const data = await res.json();

            if (data.status === 'success') {
                const settings = data.settings;
                
                txtDestUrl.value = settings.destination_url;
                txtDestUsername.value = settings.destination_username;
                txtDestPassword.value = settings.destination_password;
                txtDestPat.value = settings.destination_pat || "";
                chkVerifySsl.checked = settings.verify_ssl;

                // Populate Partners CRUD table
                renderPartnersTable(settings.partners || {});

                // Populate Sources CRUD table
                renderSourcesTable(settings.sources || {});

                // Populate Reports CRUD table
                renderReportsTable(settings.reports || {});
                
                logToConsole("Configurations loaded successfully.", "info");
            }
        } catch (error) {
            logToConsole(`Failed loading settings: ${error}`, "error");
        }
    }

    function renderPartnersTable(partners) {
        tablePartnersBody.innerHTML = '';
        Object.keys(partners).forEach(pId => {
            const partner = partners[pId];
            appendPartnerRow(pId, partner.name || "", partner.attribute_option_combo || "");
        });
    }

    function appendPartnerRow(id = "", name = "", aoc = "") {
        const tr = document.createElement('tr');
        tr.innerHTML = `
            <td><input type="text" class="form-control val-partner-id" value="${id}" placeholder="e.g. MZ-PSI" style="font-family: monospace;" required></td>
            <td><input type="text" class="form-control val-partner-name" value="${name}" placeholder="e.g. MZ-PSI" required></td>
            <td><input type="text" class="form-control val-partner-aoc" value="${aoc}" placeholder="e.g. PSI_AOC_UID" style="font-family: monospace;" required></td>
            <td><button type="button" class="btn btn-danger btn-sm btn-delete-row">Delete</button></td>
        `;
        tablePartnersBody.appendChild(tr);
    }

    function getCurrentSettingsSourcesList() {
        const list = [];
        tableSourcesBody.querySelectorAll('tr').forEach(row => {
            const id = row.querySelector('.val-source-id')?.value.trim() || "";
            const name = row.querySelector('.val-source-name')?.value.trim() || "";
            const url = row.querySelector('.val-source-url')?.value.trim() || "";
            const user = row.querySelector('.val-source-username')?.value.trim() || "";
            if (id) {
                list.push({ id, name, base_url: url, username: user });
            }
        });
        return list;
    }

    function buildSourceOptionsHtml(selectedSourceId = "") {
        const sourcesList = getCurrentSettingsSourcesList();
        let html = `<option value="">Auto-match by URL</option>`;
        sourcesList.forEach(s => {
            const selected = s.id === selectedSourceId ? 'selected' : '';
            const label = formatSourceOptionLabel(s.id, s);
            html += `<option value="${escapeHtml(s.id)}" ${selected}>${escapeHtml(label)}</option>`;
        });
        // Preserve previously selected ID even if not yet listed
        if (selectedSourceId && !sourcesList.some(s => s.id === selectedSourceId)) {
            html += `<option value="${escapeHtml(selectedSourceId)}" selected>${escapeHtml(selectedSourceId)}</option>`;
        }
        return html;
    }

    function refreshReportSourceDropdowns() {
        tableReportsBody.querySelectorAll('.val-report-source').forEach(sel => {
            const currentVal = sel.value;
            sel.innerHTML = buildSourceOptionsHtml(currentVal);
        });
    }

    function renderSourcesTable(sources) {
        tableSourcesBody.innerHTML = '';
        Object.keys(sources).forEach(sourceId => {
            const s = sources[sourceId];
            appendSourceRow(sourceId, s.name || "", s.base_url || sourceId, s.username || "", s.password || "");
        });
    }

    function appendSourceRow(sourceId = "", name = "", url = "", user = "", pwd = "") {
        const tr = document.createElement('tr');
        tr.innerHTML = `
            <td><input type="text" class="form-control val-source-id" value="${escapeHtml(sourceId)}" placeholder="e.g. psi_malawi" style="font-family: monospace;" required></td>
            <td><input type="text" class="form-control val-source-name" value="${escapeHtml(name)}" placeholder="e.g. PSI Malawi Account"></td>
            <td><input type="text" class="form-control val-source-url" value="${escapeHtml(url)}" placeholder="e.g. https://data.psi-mis.org" style="font-family: monospace;" required></td>
            <td><input type="text" class="form-control val-source-username" value="${escapeHtml(user)}" placeholder="Username" required></td>
            <td><input type="password" class="form-control val-source-password" value="${escapeHtml(pwd)}" placeholder="Password" required></td>
            <td><button type="button" class="btn btn-danger btn-sm btn-delete-row">Delete</button></td>
        `;
        tableSourcesBody.appendChild(tr);
    }

    function renderReportsTable(reports) {
        tableReportsBody.innerHTML = '';
        Object.keys(reports).forEach(rId => {
            const r = reports[rId];
            appendReportRow(rId, r.name || "", r.pivot_table_url || "", r.data_set || "", r.source_id || "");
        });
    }

    function appendReportRow(id = "", name = "", url = "", dataSet = "", sourceId = "") {
        const tr = document.createElement('tr');
        tr.innerHTML = `
            <td><input type="text" class="form-control val-report-id" value="${escapeHtml(id)}" placeholder="e.g. psi_monthly" style="font-family: monospace;" required></td>
            <td><input type="text" class="form-control val-report-name" value="${escapeHtml(name)}" placeholder="e.g. PSI Monthly Report" required></td>
            <td><select class="form-control val-report-source">${buildSourceOptionsHtml(sourceId)}</select></td>
            <td><input type="text" class="form-control val-report-url" value="${escapeHtml(url)}" placeholder="e.g. https://data.psi-mis.org/api/analytics.csv?..." required></td>
            <td><input type="text" class="form-control val-report-dataset" value="${escapeHtml(dataSet)}" placeholder="e.g. Target DataSet UID" style="font-family: monospace;" required></td>
            <td><button type="button" class="btn btn-danger btn-sm btn-delete-row">Delete</button></td>
        `;
        tableReportsBody.appendChild(tr);
    }

    btnAddPartnerRow.addEventListener('click', () => appendPartnerRow());
    btnAddSourceRow.addEventListener('click', () => {
        appendSourceRow();
        refreshReportSourceDropdowns();
    });
    btnAddReportRow.addEventListener('click', () => appendReportRow());

    tablePartnersBody.addEventListener('click', (e) => {
        if (e.target.classList.contains('btn-delete-row')) {
            e.target.closest('tr').remove();
        }
    });

    tableSourcesBody.addEventListener('click', (e) => {
        if (e.target.classList.contains('btn-delete-row')) {
            e.target.closest('tr').remove();
            refreshReportSourceDropdowns();
        }
    });

    tableSourcesBody.addEventListener('input', () => {
        refreshReportSourceDropdowns();
    });

    tableReportsBody.addEventListener('click', (e) => {
        if (e.target.classList.contains('btn-delete-row')) {
            e.target.closest('tr').remove();
        }
    });

    btnResetSettings.addEventListener('click', () => {
        fetchSettings();
    });

    formSettings.addEventListener('submit', async (e) => {
        e.preventDefault();
        logToConsole("Saving connection settings...", "info");

        // 1. Gather Partners map
        const partnersMap = {};
        const pRows = tablePartnersBody.querySelectorAll('tr');
        let hasPartnerErrors = false;
        
        pRows.forEach(row => {
            const pId = row.querySelector('.val-partner-id').value.trim();
            const pName = row.querySelector('.val-partner-name').value.trim();
            const pAoc = row.querySelector('.val-partner-aoc').value.trim();

            if (pId) {
                partnersMap[pId] = {
                    name: pName,
                    attribute_option_combo: pAoc
                };
            } else {
                hasPartnerErrors = true;
            }
        });

        // 2. Gather Sources map (keyed by unique Credential ID so multiple credentials can share the same Base URL)
        const sourcesMap = {};
        const sRows = tableSourcesBody.querySelectorAll('tr');
        let hasSourceErrors = false;
        let duplicateSourceId = null;
        
        sRows.forEach(row => {
            const sId = row.querySelector('.val-source-id').value.trim();
            const sName = row.querySelector('.val-source-name').value.trim();
            const sUrl = row.querySelector('.val-source-url').value.trim();
            const sUser = row.querySelector('.val-source-username').value.trim();
            const sPwd = row.querySelector('.val-source-password').value.trim();

            if (sId && sUrl) {
                if (Object.prototype.hasOwnProperty.call(sourcesMap, sId)) {
                    duplicateSourceId = sId;
                }
                sourcesMap[sId] = {
                    name: sName,
                    base_url: sUrl,
                    username: sUser,
                    password: sPwd
                };
            } else {
                hasSourceErrors = true;
            }
        });

        if (duplicateSourceId) {
            alert(`Duplicate Source Credential ID detected: '${duplicateSourceId}'. Please use a unique Credential ID for each row (you may reuse the same Base URL).`);
            return;
        }

        // 3. Gather Reports map
        const reportsMap = {};
        const rRows = tableReportsBody.querySelectorAll('tr');
        let hasReportErrors = false;

        rRows.forEach(row => {
            const rId = row.querySelector('.val-report-id').value.trim();
            const rName = row.querySelector('.val-report-name').value.trim();
            const rSourceId = row.querySelector('.val-report-source') ? row.querySelector('.val-report-source').value.trim() : "";
            const rUrl = row.querySelector('.val-report-url').value.trim();
            const rDataSet = row.querySelector('.val-report-dataset').value.trim();

            if (rId) {
                reportsMap[rId] = {
                    name: rName,
                    source_id: rSourceId,
                    pivot_table_url: rUrl,
                    data_set: rDataSet
                };
            } else {
                hasReportErrors = true;
            }
        });

        if (hasPartnerErrors || hasSourceErrors || hasReportErrors) {
            alert("Please make sure all ID values are filled out correctly.");
            return;
        }

        const payload = {
            destination_url: txtDestUrl.value.trim(),
            destination_username: txtDestUsername.value.trim(),
            destination_password: txtDestPassword.value.trim(),
            destination_pat: txtDestPat.value.trim(),
            verify_ssl: chkVerifySsl.checked,
            partners: partnersMap,
            sources: sourcesMap,
            reports: reportsMap
        };

        try {
            const res = await fetch('/api/settings', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            const data = await res.json();

            if (res.ok && data.status === 'success') {
                logToConsole("Settings updated successfully.", "success");
                alert("Settings saved successfully!");
                await fetchPartnersAndReports();
                await runConnectionHealthChecks();
            } else {
                throw new Error(data.detail || "Failed to update settings.");
            }
        } catch (error) {
            logToConsole(error.message, "error");
            alert(`Failed to save settings: ${error.message}`);
        }
    });

    // --- RESPONSIVE SIDEBAR MOBILE TOGGLE ---
    const btnSidebarToggle = document.getElementById('btn-sidebar-toggle');
    const appSidebar = document.querySelector('.app-sidebar');
    if (btnSidebarToggle && appSidebar) {
        btnSidebarToggle.addEventListener('click', (e) => {
            e.stopPropagation();
            appSidebar.classList.toggle('mobile-open');
        });
        
        // Close sidebar if user clicks a tab button on mobile
        tabButtons.forEach(btn => {
            btn.addEventListener('click', () => {
                appSidebar.classList.remove('mobile-open');
            });
        });
        
        // Close sidebar when clicking outside
        document.addEventListener('click', (e) => {
            if (appSidebar.classList.contains('mobile-open') && !appSidebar.contains(e.target) && e.target !== btnSidebarToggle) {
                appSidebar.classList.remove('mobile-open');
            }
        });
    }

    // --- SESSION CONTROL: LOGIN & LOGOUT FLOWS ---
    async function checkAuth() {
        try {
            const res = await fetch('/api/me');
            if (res.status === 401) {
                showLoginScreen();
                return;
            }
            const data = await res.json();
            if (data.status === 'success') {
                currentUser = data;
                hideLoginScreen();
                
                // Set initials on avatar
                const avatar = document.querySelector('.user-avatar');
                if (avatar) {
                    avatar.textContent = data.username.slice(0, 2).toUpperCase();
                }
                
                // Show/hide admin panels
                const userCard = document.getElementById('card-manage-users');
                if (data.role === 'admin') {
                    if (userCard) userCard.classList.remove('hide');
                    fetchUsers();
                } else {
                    if (userCard) userCard.classList.add('hide');
                }
                
                initApp();
            } else {
                showLoginScreen();
            }
        } catch (error) {
            console.error("Failed checking authentication status:", error);
            showLoginScreen();
        }
    }

    function showLoginScreen() {
        document.getElementById('login-container').classList.remove('hide');
        document.querySelector('.app-layout').style.display = 'none';
        document.querySelector('.dhis2-header').style.display = 'none';
    }

    function hideLoginScreen() {
        document.getElementById('login-container').classList.add('hide');
        document.querySelector('.app-layout').style.display = 'flex';
        document.querySelector('.dhis2-header').style.display = 'flex';
    }

    const formLogin = document.getElementById('form-login');
    const loginErrorMsg = document.getElementById('login-error-msg');
    if (formLogin) {
        formLogin.addEventListener('submit', async (e) => {
            e.preventDefault();
            const username = document.getElementById('txt-login-username').value.trim();
            const password = document.getElementById('txt-login-password').value;
            
            loginErrorMsg.classList.add('hide');
            try {
                const res = await fetch('/api/login', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ username, password })
                });
                const data = await res.json();
                if (res.ok && data.status === 'success') {
                    currentUser = data;
                    hideLoginScreen();
                    
                    const avatar = document.querySelector('.user-avatar');
                    if (avatar) {
                        avatar.textContent = data.username.slice(0, 2).toUpperCase();
                    }
                    
                    const userCard = document.getElementById('card-manage-users');
                    if (data.role === 'admin') {
                        if (userCard) userCard.classList.remove('hide');
                        fetchUsers();
                    } else {
                        if (userCard) userCard.classList.add('hide');
                    }
                    
                    initApp();
                } else {
                    loginErrorMsg.textContent = data.detail || "Invalid username or password.";
                    loginErrorMsg.classList.remove('hide');
                }
            } catch (err) {
                loginErrorMsg.textContent = "Connection error. Please try again.";
                loginErrorMsg.classList.remove('hide');
            }
        });
    }

    const btnLogout = document.getElementById('btn-logout');
    if (btnLogout) {
        btnLogout.addEventListener('click', async () => {
            try {
                await fetch('/api/logout', { method: 'POST' });
            } catch (e) {}
            window.location.reload();
        });
    }

    // --- USER MANAGEMENT CRUD ---
    const btnAddUserModal = document.getElementById('btn-add-user-modal');
    const modalCreateUser = document.getElementById('modal-create-user');
    const btnModalUserCancel = document.getElementById('btn-modal-user-cancel');
    const formCreateUser = document.getElementById('form-create-user');
    const tableUsersBody = document.querySelector('#table-settings-users tbody');

    if (btnAddUserModal && modalCreateUser) {
        btnAddUserModal.addEventListener('click', () => {
            modalCreateUser.classList.remove('hide');
        });
    }
    if (btnModalUserCancel && modalCreateUser) {
        btnModalUserCancel.addEventListener('click', () => {
            modalCreateUser.classList.add('hide');
        });
    }

    async function fetchUsers() {
        if (!currentUser || currentUser.role !== 'admin') return;
        try {
            const res = await fetch('/api/users');
            const data = await res.json();
            if (res.ok && data.status === 'success') {
                renderUsers(data.users);
            }
        } catch (err) {
            console.error("Failed to fetch users:", err);
        }
    }

    function renderUsers(users) {
        if (!tableUsersBody) return;
        tableUsersBody.innerHTML = '';
        if (users.length === 0) {
            tableUsersBody.innerHTML = '<tr><td colspan="4" style="text-align: center; color: #666;">No users registered.</td></tr>';
            return;
        }
        users.forEach(user => {
            const tr = document.createElement('tr');
            const dateStr = new Date(user.created_at).toLocaleString();
            const isSelf = currentUser && user.username === currentUser.username;
            const deleteBtn = isSelf ? 
                `<span class="badge" style="color: #666; background-color: #ddd;">Active (You)</span>` : 
                `<button type="button" class="btn btn-danger btn-sm btn-delete-user" data-username="${user.username}">Delete</button>`;
            
            tr.innerHTML = `
                <td><strong>${user.username}</strong></td>
                <td><span class="badge ${user.role === 'admin' ? 'badge-success' : 'badge-warning'}">${user.role.toUpperCase()}</span></td>
                <td>${dateStr}</td>
                <td>${deleteBtn}</td>
            `;
            tableUsersBody.appendChild(tr);
        });

        // Bind delete handlers
        tableUsersBody.querySelectorAll('.btn-delete-user').forEach(btn => {
            btn.addEventListener('click', async () => {
                const u = btn.getAttribute('data-username');
                if (confirm(`Are you sure you want to delete user '${u}'?`)) {
                    try {
                        const res = await fetch(`/api/users/${u}`, { method: 'DELETE' });
                        const data = await res.json();
                        if (res.ok && data.status === 'success') {
                            alert(data.message);
                            fetchUsers();
                        } else {
                            alert(data.detail || "Failed to delete user.");
                        }
                    } catch (err) {
                        alert("Error deleting user: " + err.message);
                    }
                }
            });
        });
    }

    if (formCreateUser) {
        formCreateUser.addEventListener('submit', async (e) => {
            e.preventDefault();
            const username = document.getElementById('txt-new-username').value.trim();
            const password = document.getElementById('txt-new-password').value;
            const role = document.getElementById('select-new-role').value;

            try {
                const res = await fetch('/api/users', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ username, password, role })
                });
                const data = await res.json();
                if (res.ok && data.status === 'success') {
                    alert(data.message);
                    formCreateUser.reset();
                    modalCreateUser.classList.add('hide');
                    fetchUsers();
                } else {
                    alert(data.detail || "Failed to create user.");
                }
            } catch (err) {
                alert("Error creating user: " + err.message);
            }
        });
    }

    // --- AUDIT LOGS RETRIEVAL & FILTERS ---
    const btnFilterLogs = document.getElementById('btn-filter-logs');
    const btnClearLogFilters = document.getElementById('btn-clear-log-filters');
    const btnExportLogs = document.getElementById('btn-export-logs');
    const tableLogsBody = document.querySelector('#table-audit-logs tbody');

    async function fetchAuditLogs(start = '', end = '') {
        try {
            let url = '/api/logs';
            if (start || end) {
                url += `?start_date=${start}&end_date=${end}`;
            }
            const res = await fetch(url);
            const data = await res.json();
            if (res.ok && data.status === 'success') {
                renderAuditLogs(data.logs);
            }
        } catch (err) {
            console.error("Failed to fetch audit logs:", err);
        }
    }

    function renderAuditLogs(logs) {
        if (!tableLogsBody) return;
        tableLogsBody.innerHTML = '';
        if (logs.length === 0) {
            tableLogsBody.innerHTML = '<tr><td colspan="5" style="text-align: center; color: #666;">No audit logs found.</td></tr>';
            return;
        }
        logs.forEach(log => {
            const tr = document.createElement('tr');
            const dateStr = new Date(log.timestamp).toLocaleString();
            
            tr.innerHTML = `
                <td>${dateStr}</td>
                <td><strong>${log.username}</strong></td>
                <td><span class="badge badge-success" style="background-color: #2b394a;">${log.action}</span></td>
                <td>${log.details || ''}</td>
                <td style="color: #666; font-size: 0.9em;">${log.ip_address || ''}</td>
            `;
            tableLogsBody.appendChild(tr);
        });
    }

    if (btnFilterLogs) {
        btnFilterLogs.addEventListener('click', () => {
            const start = document.getElementById('txt-log-start-date').value;
            const end = document.getElementById('txt-log-end-date').value;
            fetchAuditLogs(start, end);
        });
    }

    if (btnClearLogFilters) {
        btnClearLogFilters.addEventListener('click', () => {
            document.getElementById('txt-log-start-date').value = '';
            document.getElementById('txt-log-end-date').value = '';
            fetchAuditLogs();
        });
    }

    if (btnExportLogs) {
        btnExportLogs.addEventListener('click', () => {
            const start = document.getElementById('txt-log-start-date').value;
            const end = document.getElementById('txt-log-end-date').value;
            let downloadUrl = '/api/logs/export';
            if (start || end) {
                downloadUrl += `?start_date=${start}&end_date=${end}`;
            }
            window.location.href = downloadUrl;
        });
    }

    // --- PASSWORD UPDATE SUBMISSION ---
    const formChangePassword = document.getElementById('form-change-password');
    if (formChangePassword) {
        formChangePassword.addEventListener('submit', async (e) => {
            e.preventDefault();
            const current_password = document.getElementById('txt-change-old-password').value;
            const new_password = document.getElementById('txt-change-new-password').value;
            const confirm_password = document.getElementById('txt-change-confirm-password').value;
            
            if (new_password !== confirm_password) {
                alert("New passwords do not match!");
                return;
            }
            
            try {
                const res = await fetch('/api/users/change-password', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ current_password, new_password })
                });
                const data = await res.json();
                
                if (res.ok && data.status === 'success') {
                    alert("Password updated successfully!");
                    formChangePassword.reset();
                } else {
                    alert(data.detail || "Failed to update password.");
                }
            } catch (err) {
                alert("Error updating password: " + err.message);
            }
        });
    }

    checkAuth();
});
