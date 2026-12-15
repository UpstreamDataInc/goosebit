document.addEventListener("DOMContentLoaded", async () => {
    const panel = document.getElementById("settings-api-keys-panel");
    const status = document.getElementById("api-keys-status");
    const canWrite = panel.dataset.canWrite === "true";
    const canDelete = panel.dataset.canDelete === "true";
    const endpoint = "/ui/bff/settings/api-keys";
    let pendingDraw = null;
    let mutating = false;

    async function queryKeys(data, callback) {
        const { draw, start, length, order, search } = data;
        pendingDraw = draw;
        try {
            const result = await settingsRequest(endpoint, {
                method: "QUERY",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ draw, start, length, order, search }),
            });
            for (const key of result.data) {
                key.DT_RowId = `api-key-${key.id}`;
            }
            callback(result);
            if (draw !== pendingDraw) return;
            // A rename or status change can remove the last match from a filtered page.
            const { page, pages } = table.page.info();
            const lastPage = Math.max(0, pages - 1);
            if (page > lastPage) table.page(lastPage).draw("page");
        } catch {
            callback({ draw, recordsTotal: 0, recordsFiltered: 0, data: [] });
        } finally {
            // A search, sort, or page correction may already have started a newer draw.
            if (pendingDraw === draw) {
                status.hidden = true;
                pendingDraw = null;
            }
        }
    }

    function renderLastUsed(value, type) {
        if (type !== "display") return value ? Date.parse(value) : 0;
        if (!value) return "Never";
        return `<time datetime="${escapeHtml(value)}">${escapeHtml(new Date(value).toLocaleString())}</time>`;
    }

    function showError(error) {
        Swal.fire({ title: "API keys", text: error.message, icon: "error", theme: "bootstrap-5" });
    }

    function selectedKeys() {
        return table.rows({ selected: true }).data().toArray();
    }

    function keyLabel(key) {
        return `${key.name} #${key.id}`;
    }

    function updateKeyActions() {
        table.buttons(".key-action").enable(!mutating && table.rows({ selected: true }).any());
    }

    async function changeSelectedKeys(method, changes = {}) {
        if (mutating) return;
        const selected = selectedKeys();
        if (!selected.length) return;
        mutating = true;
        updateKeyActions();
        try {
            if (method === "DELETE") {
                const count = selected.length;
                const confirmation = await Swal.fire({
                    title: count === 1 ? `Delete API key #${selected[0].id}?` : `Delete ${count} API keys?`,
                    text: "Requests using the selected keys will no longer authenticate.",
                    icon: "warning",
                    showCancelButton: true,
                    confirmButtonText: count === 1 ? "Delete key" : "Delete keys",
                    theme: "bootstrap-5",
                });
                if (!confirmation.isConfirmed) return;
            }
            await settingsRequest(endpoint, {
                method,
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ ids: selected.map((key) => key.id), ...changes }),
            });
            table.ajax.reload(null, false);
        } finally {
            mutating = false;
            updateKeyActions();
        }
    }

    function setEnabled(enabled) {
        return changeSelectedKeys("PATCH", { enabled });
    }

    const buttons = [];
    const keyAction = { className: "key-action", enabled: false };
    if (canWrite) {
        buttons.push(
            {
                text: '<i class="bi bi-plus" aria-hidden="true"></i>',
                titleAttr: "Add API Key",
                action: () => dialog.open().catch(showError),
            },
            {
                extend: "selectedSingle",
                text: '<i class="bi bi-pencil" aria-hidden="true"></i>',
                titleAttr: "Edit API Key",
                action: () => dialog.open(selectedKeys()[0]).catch(showError),
            },
            {
                ...keyAction,
                text: '<i class="bi bi-play-fill" aria-hidden="true"></i>',
                titleAttr: "Enable API Keys",
                action: () => setEnabled(true).catch(showError),
            },
            {
                ...keyAction,
                text: '<i class="bi bi-pause-fill" aria-hidden="true"></i>',
                titleAttr: "Disable API Keys",
                action: () => setEnabled(false).catch(showError),
            },
        );
    }
    if (canDelete) {
        buttons.push({
            ...keyAction,
            text: '<i class="bi bi-trash" aria-hidden="true"></i>',
            titleAttr: "Delete API Keys",
            action: () => changeSelectedKeys("DELETE").catch(showError),
        });
    }

    let columnConfig;
    try {
        columnConfig = await settingsRequest(`${endpoint}/columns`);
    } catch {
        status.hidden = true;
        return;
    }
    const renderers = {
        name: (value, type, key) => {
            if (type !== "display") return value;
            return `<span>${renderText(value, type)}</span> <span class="text-body-secondary">#${key.id}</span>`;
        },
        enabled: (value, type) => {
            if (type !== "display") return value;
            const color = value ? "success" : "danger";
            const label = value ? "Enabled" : "Disabled";
            return `<span class="text-${color}" aria-hidden="true">●</span><span class="visually-hidden">${label}</span>`;
        },
        permissions: renderFunctions.permissions,
        last_used_at: renderLastUsed,
    };
    for (const column of columnConfig.columns) {
        column.render = renderers[column.data];
    }
    const table = new DataTable("#api-keys-table", {
        responsive: true,
        paging: true,
        serverSide: true,
        order: { name: "name", dir: "asc" },
        scrollCollapse: true,
        scroller: true,
        scrollY: "65vh",
        stateSave: true,
        select: true,
        ajax: queryKeys,
        layout: { bottom1Start: { buttons } },
        language: { emptyTable: "No API keys yet." },
        columns: columnConfig.columns,
    });
    table.on("select deselect draw", updateKeyActions);

    function refreshKeys() {
        if (pendingDraw === null && panel.classList.contains("active")) table.ajax.reload(null, false);
    }

    document.getElementById("settings-api-keys-tab").addEventListener("shown.bs.tab", () => {
        table.columns.adjust().responsive.recalc();
        refreshKeys();
    });
    setInterval(refreshKeys, TABLE_UPDATE_TIME);

    if (!canWrite) return;
    const form = document.getElementById("api-key-form");
    const editorElement = document.getElementById("api-key-editor");
    const picker = document.getElementById("api-key-permissions");
    const name = document.getElementById("api-key-name");
    const save = document.getElementById("api-key-save");
    const formError = document.getElementById("api-key-form-error");
    let editingKey;
    let originalName;
    let originalSelection;
    let retainedRules;

    const dialog = setupPermissionEditor(editorElement, save, `${endpoint}/permissions`, (key, permissions) => {
        editingKey = key;
        name.value = key?.name ?? "";
        // Single-line inputs strip line breaks from names supplied through the API.
        originalName = name.value.trim();
        retainedRules = populatePermissionPicker(picker, permissions, "api-key", key?.permissions);
        originalSelection = JSON.stringify(selectedPermissions(picker));
        formError.hidden = true;
        save.textContent = key ? "Save changes" : "Create API key";
        document.getElementById("api-key-editor-title").textContent = key
            ? `Edit API Key #${key.id}`
            : "Create API Key";
    });
    editorElement.addEventListener("shown.bs.modal", () => name.focus());

    const secretModal = document.getElementById("api-key-secret-modal");
    const secretInput = document.getElementById("api-key-secret");
    const copyStatus = document.getElementById("api-key-copy-status");
    document.getElementById("copy-api-key").addEventListener("click", async () => {
        try {
            await navigator.clipboard.writeText(secretInput.value);
            copyStatus.textContent = "Copied.";
        } catch {
            secretInput.select();
            copyStatus.textContent = "The key is selected. Use your keyboard to copy it.";
        }
    });
    secretModal.addEventListener("hidden.bs.modal", () => {
        secretInput.value = "";
        copyStatus.textContent = "";
    });

    form.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (save.disabled) return;
        formError.hidden = true;
        save.disabled = true;
        const creating = !editingKey;
        const selected = selectedPermissions(picker);
        const payload = {};
        const updatedName = name.value.trim();
        if (creating || updatedName !== originalName) payload.name = updatedName;
        if (creating || JSON.stringify(selected) !== originalSelection) {
            payload.permissions = [...selected, ...retainedRules];
            if (!creating) payload.expected_permissions = editingKey.permissions;
        }
        if (!Object.keys(payload).length) {
            dialog.close();
            return;
        }
        try {
            const result = await settingsRequest(creating ? endpoint : `${endpoint}/${editingKey.id}`, {
                method: creating ? "PUT" : "PATCH",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(payload),
            });
            if (creating) {
                document.getElementById("api-key-created-label").textContent = keyLabel(result);
                secretInput.value = result.key;
                editorElement.addEventListener(
                    "hidden.bs.modal",
                    () => {
                        bootstrap.Modal.getOrCreateInstance(secretModal).show();
                    },
                    { once: true },
                );
            }
        } catch (error) {
            if (error.status === 409) table.ajax.reload(null, false);
            formError.textContent = error.message;
            formError.hidden = false;
            save.disabled = false;
            return;
        }
        dialog.close();
        table.ajax.reload(null, false);
    });
});
