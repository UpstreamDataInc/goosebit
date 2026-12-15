let dataTable;
let permissionEditorBusy = false;

const renderFunctions = {
    enabled: (data, type) => {
        if (type === "display") {
            const color = data ? "success" : "muted";
            return `
            <div class="text-${color}">
                ●
            </div>
            `;
        }
        return data;
    },
    permissions: (data, type) => {
        const text = data.join(",");
        return type === "display" ? escapeHtml(text) : text;
    },
};

document.addEventListener("DOMContentLoaded", async () => {
    const panel = document.getElementById("settings-users-panel");
    if (!panel) return;

    const form = document.getElementById("create-user-form");
    const buttons = [];
    if (form) {
        buttons.push(setupCreateUser(form));
    }
    if (document.getElementById("edit-user-form")) {
        buttons.push(
            setupUserEditor(),
            {
                extend: "selected",
                text: '<i class="bi bi-play-fill"></i>',
                titleAttr: "Enable Users",
                action: (_event, table) => enableUsers(selectedUsernames(table), true),
            },
            {
                extend: "selected",
                text: '<i class="bi bi-pause-fill"></i>',
                titleAttr: "Disable Users",
                action: (_event, table) => enableUsers(selectedUsernames(table), false),
            },
        );
    }
    if (panel.dataset.canDelete === "true") {
        buttons.push({
            extend: "selected",
            text: '<i class="bi bi-trash"></i>',
            titleAttr: "Delete Users",
            action: (_event, table) => deleteUsers(selectedUsernames(table)),
        });
    }
    const columnConfig = await get_request("/ui/bff/settings/users/columns");
    for (const col in columnConfig.columns) {
        const colDesc = columnConfig.columns[col];
        const colName = colDesc.data;
        if (renderFunctions[colName]) {
            columnConfig.columns[col].render = renderFunctions[colName];
        }
    }

    dataTable = new DataTable("#users-table", {
        responsive: true,
        paging: true,
        processing: false,
        serverSide: true,
        order: { name: "username", dir: "asc" },
        scrollCollapse: true,
        scroller: true,
        scrollY: "65vh",
        stateSave: true,
        select: true,
        rowId: "username",
        // Don't restore selection: Select matches row IDs as CSS selectors, and
        // usernames may contain invalid chars (".", "@", ...) that abort table init.
        stateLoadParams: (_settings, data) => {
            // biome-ignore lint/performance/noDelete: selection must not be restored
            delete data.select;
        },
        ajax: {
            url: "/ui/bff/settings/users",
            method: "QUERY",
            submitAs: "json",
            data: (data) => {
                // biome-ignore lint/performance/noDelete: really has to be deleted
                delete data.columns;
            },
            contentType: "application/json",
        },
        layout: { bottom1Start: { buttons } },
        columnDefs: [
            {
                targets: "_all",
                searchable: false,
                orderable: false,
                render: renderText,
            },
        ],
        columns: columnConfig.columns,
    });

    // Don't persist selection (see stateLoadParams above).
    dataTable.on("stateSaveParams", (_event, _settings, data) => {
        // biome-ignore lint/performance/noDelete: selection must not be persisted
        delete data.select;
    });

    setInterval(() => {
        updateUsersList();
    }, TABLE_UPDATE_TIME);
});

function setupCreateUser(form) {
    const editor = document.getElementById("create-user-modal");
    const save = document.getElementById("create-user-submit");
    const picker = document.getElementById("create-user-permissions");
    const dialog = setupPermissionEditor(editor, save, "/ui/bff/settings/permissions", (_user, permissions) => {
        picker.innerHTML = createPermissions(permissions, "user");
    });

    form.addEventListener("submit", (event) => {
        event.preventDefault();
        if (save.disabled) return;
        const permissions = selectedPermissions(picker);
        document.getElementById("create-user-permissions-validator").checked = permissions.length > 0;

        if (!form.checkValidity()) {
            picker.classList.toggle("is-invalid", permissions.length === 0);
            event.stopPropagation();
            form.classList.add("was-validated");
            return;
        }
        save.disabled = true;
        createUser(permissions);
        form.classList.remove("was-validated");
        picker.classList.remove("is-invalid");
        form.reset();
        dialog.close();
    });

    return {
        text: '<i class="bi bi-plus"></i>',
        titleAttr: "Add User",
        action: () =>
            dialog.open().catch((error) => {
                Swal.fire({ title: "Create user", text: error.message, icon: "error", theme: "bootstrap-5" });
            }),
    };
}

function selectedUsernames(table) {
    return table
        .rows({ selected: true })
        .data()
        .toArray()
        .map((user) => user.username);
}

function setupPermissionEditor(editor, save, permissionsUrl, populate) {
    const modal = bootstrap.Modal.getOrCreateInstance(editor);
    let closing = false;
    let opening = null;

    // A late response must not open a modal inside a hidden tab.
    document.querySelector(".settings-tabs").addEventListener("hide.bs.tab", () => opening?.abort());

    editor.addEventListener("shown.bs.modal", () => {
        save.disabled = false;
    });
    editor.addEventListener("hide.bs.modal", (event) => {
        if (save.disabled && !closing) event.preventDefault();
    });
    editor.addEventListener("hidden.bs.modal", () => {
        permissionEditorBusy = false;
        closing = false;
        save.disabled = false;
    });

    return {
        async open(item) {
            // Only one settings editor can be loading, visible or closing at a time.
            if (permissionEditorBusy) return;
            permissionEditorBusy = true;
            opening = new AbortController();
            try {
                const permissions = await settingsRequest(permissionsUrl, { signal: opening.signal });
                opening.signal.throwIfAborted();
                populate(item, permissions);
                save.disabled = true;
                modal.show();
            } catch (error) {
                permissionEditorBusy = false;
                if (!opening.signal.aborted) throw error;
            } finally {
                opening = null;
            }
        },
        close() {
            closing = true;
            modal.hide();
        },
    };
}

function setupUserEditor() {
    const form = document.getElementById("edit-user-form");
    if (!form) return null;
    const editor = document.getElementById("edit-user-modal");
    const username = document.getElementById("edit-user-username");
    const picker = document.getElementById("edit-user-permissions");
    const save = document.getElementById("edit-user-save");
    const formError = document.getElementById("edit-user-error");
    let editingUser;
    let originalSelection;
    let retainedRules;

    const dialog = setupPermissionEditor(editor, save, "/ui/bff/settings/permissions", (user, permissions) => {
        editingUser = user;
        username.value = user.username;
        retainedRules = populatePermissionPicker(picker, permissions, "edit-user", user.permissions);
        originalSelection = JSON.stringify(selectedPermissions(picker));
        formError.hidden = true;
    });

    form.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (save.disabled) return;
        const selected = selectedPermissions(picker);
        if (JSON.stringify(selected) === originalSelection) {
            dialog.close();
            return;
        }

        formError.hidden = true;
        save.disabled = true;
        try {
            await settingsRequest("/ui/bff/settings/users/permissions", {
                method: "PATCH",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    username: editingUser.username,
                    permissions: [...selected, ...retainedRules],
                    expected_permissions: editingUser.permissions,
                }),
            });
        } catch (error) {
            if (error.status === 409) updateUsersList();
            formError.textContent = error.message;
            formError.hidden = false;
            save.disabled = false;
            return;
        }
        dialog.close();
        updateUsersList();
    });

    return {
        extend: "selectedSingle",
        text: '<i class="bi bi-pencil" aria-hidden="true"></i>',
        titleAttr: "Edit User",
        action: async (_event, table) => {
            const user = table.row({ selected: true }).data();
            try {
                await dialog.open(user);
            } catch (error) {
                Swal.fire({ title: "Edit user", text: error.message, icon: "error", theme: "bootstrap-5" });
            }
        },
    };
}

function updateUsersList() {
    const scrollPosition = $("#users-table").parent().scrollTop(); // Get current scroll position

    // Select tracks the current usernames by rowId, including changes made during this request.
    dataTable.ajax.reload(() => {
        $("#users-table").parent().scrollTop(scrollPosition); // Restore scroll position after reload
    }, false);
}

function createPermissions(permissions, prefix) {
    const innerAccordion = document.createElement("div");
    innerAccordion.className = "accordion-body p-0";

    for (const permission of permissions) {
        const dropdown = createPermissionDropdown(permission, prefix);
        innerAccordion.insertAdjacentHTML("beforeend", dropdown);
    }

    return `<div class="input-group d-flex permission-picker">
        <div class="input-group-text p-2 px-3">
            <input class="form-check-input mt-0 ignore-validation" type="checkbox" value="*"
                aria-label="Full access to Goosebit and all plugins" onchange="permissionCheckOnUpdate(this)">
        </div>
        <div class="d-flex flex-fill accordion rounded-start-0">
            <div class="accordion-item w-100 rounded-start-0">
                <div class="accordion-header w-100">
                    <button class="accordion-button collapsed py-2 rounded-start-0"
                        type="button"
                        data-bs-toggle="collapse"
                        data-bs-target="#${prefix}-all">
                        Full access to Goosebit and all plugins
                    </button>
                </div>
                <div id="${prefix}-all" class="accordion-collapse collapse">
                    ${innerAccordion.outerHTML}
                </div>
            </div>
        </div>
    </div>`;
}

async function settingsRequest(url, options) {
    const response = await fetch(url, options);
    if (response.status === 401) window.location.reload();
    const result = await response.json();
    if (response.ok) return result;
    const detail = result.detail;
    const message = Array.isArray(detail) ? detail.map((error) => error.msg).join(" ") : detail;
    const error = new Error(message || "The request failed.");
    error.status = response.status;
    throw error;
}

function selectedPermissions(picker) {
    return Array.from(picker.querySelectorAll("input:checked:not(:disabled)"), (input) => input.value);
}

function matchesPermission(pattern, scope) {
    return pattern.every((part, index) => part === "*" || part === scope[index]);
}

function showUnavailableRules(picker, rules, prefix) {
    const group = document.createElement("fieldset");
    group.className = "border rounded overflow-hidden mb-3";
    const helpId = `${prefix}-unavailable-permissions-help`;
    group.setAttribute("aria-describedby", helpId);
    group.innerHTML = `
        <legend class="visually-hidden">Unavailable permissions</legend>
        <div class="bg-body-tertiary px-3 py-2">
            <div class="fw-semibold" aria-hidden="true">Unavailable permissions</div>
            <p class="small text-body-secondary mb-0" id="${helpId}">
                Uncheck all unavailable rules before saving permission changes. Saving removes them.
            </p>
        </div>`;
    for (const rule of rules) {
        const label = document.createElement("label");
        label.className = "d-flex border-top";
        const control = document.createElement("span");
        control.className = "input-group-text rounded-0 border-0 border-end px-3 py-2";
        const input = document.createElement("input");
        input.type = "checkbox";
        input.className = "form-check-input mt-0";
        input.value = rule;
        input.checked = true;
        control.append(input);

        const caption = document.createElement("span");
        caption.className = "px-3 py-2 text-break";
        const ruleName = document.createElement("span");
        ruleName.className = "font-monospace";
        ruleName.textContent = rule;
        caption.append("Keep ", ruleName);
        label.append(control, caption);
        group.append(label);
    }
    picker.prepend(group);
}

function populatePermissionPicker(picker, permissions, prefix, rules) {
    picker.innerHTML = createPermissions(permissions, prefix);
    const remaining = new Set(rules);
    const checkboxes = picker.querySelectorAll('input[type="checkbox"]');
    const scopes = Array.from(checkboxes, (checkbox) => checkbox.value.split("."));
    const unavailable = [];
    for (const rule of remaining) {
        // Match the registered scopes in the same way as is_known_permission, including wildcards.
        const pattern = rule.replace(/^!/, "").replace(/\.\*$/, "").split(".");
        if (!scopes.some((scope) => scope.length === pattern.length && matchesPermission(pattern, scope))) {
            unavailable.push(rule);
            remaining.delete(rule);
        }
    }
    const denials = [...remaining].filter((rule) => rule.startsWith("!"));
    if (denials.length) {
        const patterns = denials.map((rule) => rule.replace(/^!+/, "").split("."));
        for (const checkbox of checkboxes) {
            const scope = checkbox.value.split(".");
            if (!patterns.some((pattern) => matchesPermission(pattern, scope))) continue;
            checkbox.dataset.denied = "true";
            checkbox.disabled = true;
            checkbox.setAttribute("aria-description", "Explicitly denied");
            const badge = document.createElement("span");
            badge.className = "badge text-bg-danger ms-2";
            badge.textContent = "Denied";
            checkbox.after(badge);
        }
    }
    for (const checkbox of checkboxes) {
        if (checkbox.dataset.denied) continue;
        const exact = remaining.delete(checkbox.value);
        const wildcard = remaining.delete(`${checkbox.value}.*`);
        if (!checkbox.disabled && (exact || wildcard)) {
            checkbox.checked = true;
            permissionCheckOnUpdate(checkbox);
        }
    }
    const grants = [...remaining].filter((rule) => !rule.startsWith("!"));
    for (const [label, retained] of [
        ["Retained denials", denials],
        ["Retained grants", grants],
    ]) {
        if (!retained.length) continue;
        const summary = document.createElement("p");
        summary.className = "small text-body-secondary mb-2 text-break";
        summary.textContent = `${label}: ${retained.join(", ")}`;
        picker.prepend(summary);
    }
    if (unavailable.length) showUnavailableRules(picker, unavailable, prefix);
    return [...remaining];
}

function createPermissionDropdown(permission, prefix) {
    const value = escapeHtml(permission.value);
    const description = escapeHtml(permission.description);
    const parentPermission = escapeHtml(permission.parent || "*");
    if (!permission.sub_permissions) {
        return `<div class="input-group d-flex border-top">
            <div class="input-group-text p-2 px-3 rounded-0 border-0">
                <input class="form-check-input mt-0 ignore-validation" type="checkbox" value="${value}"
                    data-permission-parent="${parentPermission}" aria-label="${value}">
            </div>
            <div class="d-flex flex-fill my-auto py-2 p-3 border-start">
                ${description}
            </div>
        </div>`;
    }

    const subAccordion = document.createElement("div");
    subAccordion.className = "accordion-body p-0";

    for (const innerPermission of permission.sub_permissions) {
        const dropdown = createPermissionDropdown(innerPermission, prefix);
        subAccordion.insertAdjacentHTML("beforeend", dropdown);
    }
    const permissionId = `${prefix}-${value.replaceAll(".", "-")}`;

    return `<div class="input-group d-flex border-top">
        <div class="input-group-text p-2 px-3 rounded-0 border-0 border-start">
            <input class="form-check-input mt-0" type="checkbox" value="${value}" data-permission-parent="${parentPermission}"
                aria-label="${description}" onchange="permissionCheckOnUpdate(this)">
        </div>
        <div class="d-flex flex-fill accordion accordion-flush border-start">
            <div class="accordion-item w-100 rounded-start-0">
                <div class="accordion-header w-100">
                    <button class="accordion-button py-2 collapsed rounded-start-0"
                        type="button"
                        data-bs-toggle="collapse"
                        data-bs-target="#${permissionId}">
                        ${description}
                    </button>
                </div>
                <div id="${permissionId}" class="accordion-collapse collapse">
                    ${subAccordion.outerHTML}
                </div>
            </div>
        </div>
    </div>`;
}

function permissionCheckOnUpdate(checkbox) {
    const picker = checkbox.closest(".permission-picker");
    const childPermissions = picker.querySelectorAll(`input[data-permission-parent="${CSS.escape(checkbox.value)}"]`);
    for (const permissionCheckbox of childPermissions) {
        if (permissionCheckbox.dataset.denied) continue;
        permissionCheckbox.checked = checkbox.checked;
        permissionCheckbox.disabled = checkbox.checked;
        permissionCheckbox.dispatchEvent(new Event("change"));
    }
}

async function createUser(permissions) {
    const username = document.getElementById("create-user-username").value;
    const password = document.getElementById("create-user-password").value;

    try {
        await put_request("/ui/bff/settings/users", {
            username: username,
            password: password,
            permissions: permissions,
        });
    } catch (error) {
        console.error("User creation failed:", error);
    }

    setTimeout(updateUsersList, 50);
}

async function deleteUsers(usernames) {
    try {
        await delete_request("/ui/bff/settings/users", { usernames });
    } catch (error) {
        console.error("Users deletion failed:", error);
    }

    setTimeout(updateUsersList, 50);
}

async function enableUsers(usernames, enabled) {
    try {
        await patch_request("/ui/bff/settings/users", { usernames, enabled });
    } catch (error) {
        console.error(`Users ${enabled ? "enabling" : "disabling"} failed:`, error);
    }

    setTimeout(updateUsersList, 50);
}
