const CHUNK_SIZE = 10 * 1024 * 1024; // 10 MB chunk size
const uploadForm = document.getElementById("upload-form");
const uploadFileInput = document.getElementById("file-upload");
const uploadFileSubmit = document.getElementById("file-upload-submit");
const uploadProgressBar = document.getElementById("upload-progress");

let dataTable;

const renderFunctions = {
    created_at: (data, type) => {
        if (type === "display" || type === "filter") {
            return data ? new Date(data).toLocaleString() : "-";
        }
        return data;
    },
    compatibility: (data, type) => {
        const result = data.reduce((acc, { model, revision }) => {
            if (!acc[model]) {
                acc[model] = [];
            }
            acc[model].push(revision);
            return acc;
        }, {});

        const text = Object.entries(result)
            .map(([model, revision]) => `${model} - ${revision.join(", ")}`)
            .join("\n");
        return type === "display" ? escapeHtml(text) : text;
    },
    size: (data, type) => {
        if (type === "display" || type === "filter") {
            return `${(data / 1024 / 1024).toFixed(2)}MB`;
        }
        return data;
    },
};

document.addEventListener("DOMContentLoaded", async () => {
    const columnConfig = await get_request("/ui/bff/software/columns");
    for (const col in columnConfig.columns) {
        const colDesc = columnConfig.columns[col];
        const colName = colDesc.data;
        if (renderFunctions[colName]) {
            columnConfig.columns[col].render = renderFunctions[colName];
        }
        columnConfig.columns[col].footer = createColumnFooter().outerHTML;
    }

    const buttons = [
        {
            text: '<i class="bi bi-cloud-download" ></i>',
            action: (e, dt) => {
                const selectedSoftware = dt
                    .rows({ selected: true })
                    .data()
                    .toArray()
                    .map((d) => d.id);
                downloadSoftware(selectedSoftware[0]);
            },
            className: "buttons-download",
            titleAttr: "Download Software",
        },
        {
            text: '<i class="bi bi-trash" ></i>',
            action: async (e, dt) => {
                const selectedSoftware = dt
                    .rows({ selected: true })
                    .data()
                    .toArray()
                    .map((d) => d.id);
                await deleteSoftware(selectedSoftware);
            },
            className: "buttons-delete",
            titleAttr: "Delete Software",
        },
    ];

    // add create button at the beginning if upload modal exists
    if ($("#upload-modal").length > 0) {
        buttons.unshift({
            text: '<i class="bi bi-plus" ></i>',
            action: () => {
                new bootstrap.Modal("#upload-modal").show();
            },
            className: "buttons-create",
            titleAttr: "Add Software",
        });
    }

    dataTable = new DataTable("#software-table", {
        paging: true,
        processing: false,
        serverSide: true,
        scrollCollapse: true,
        scroller: true,
        scrollY: "60vh",
        stateSave: true,
        ajax: {
            url: "/ui/bff/software",
            method: "QUERY",
            submitAs: "json",
            contentType: "application/json",
        },
        initComplete: function () {
            updateBtnState();
            const api = this.api();

            columnConfig.columns.forEach((col, idx) => {
                if (col.visible === false) {
                    return;
                }

                if (col.searchable) {
                    const inputGroup = document.createElement("div");
                    inputGroup.className = "input-group input-group-sm";
                    inputGroup.style.width = "100%";

                    const column = api.column(idx);

                    const input = document.createElement("input");
                    input.type = "text";
                    input.placeholder = col.title;
                    input.value = column.search();
                    input.className = "form-control form-control-sm";

                    const iconSpan = document.createElement("span");
                    iconSpan.className = "input-group-text";
                    iconSpan.innerHTML = '<i class="bi bi-search"></i>'; // Bootstrap icon

                    inputGroup.appendChild(iconSpan);
                    inputGroup.appendChild(input);

                    input.addEventListener("input", function () {
                        const column = api.column(idx);
                        if (column.search() !== this.value) {
                            column.search(this.value).draw();
                        }
                    });

                    api.column(idx).footer().replaceChildren(inputGroup);
                }
            });
        },
        columnDefs: [
            {
                targets: "_all",
                searchable: false,
                orderable: false,
                render: renderText,
            },
        ],
        columns: columnConfig.columns,
        select: true,
        rowId: "id",
        layout: {
            bottom1Start: {
                buttons,
            },
        },
    });

    dataTable
        .on("select", () => {
            updateBtnState();
        })
        .on("deselect", () => {
            updateBtnState();
        });

    updateSoftwareList();
});

uploadForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    await sendFileChunks(uploadFileInput.files[0]);
});

async function sendFileChunks(file) {
    const alerts = document.getElementById("upload-alerts");
    alerts.innerHTML = "";

    const totalChunks = Math.ceil(file.size / CHUNK_SIZE);
    let start = 0;
    let uploadedChunks = 0;

    uploadFileSubmit.disabled = true;
    uploadFileSubmit.classList.add("d-none");
    uploadFileInput.disabled = true;
    uploadProgressBar.parentElement.classList.remove("d-none");

    // id of this upload, assigned by the server on the first chunk
    let uploadId = null;

    for (let i = 0; i < totalChunks; i++) {
        const end = Math.min(start + CHUNK_SIZE, file.size);
        const chunk = file.slice(start, end);
        const formData = new FormData();
        formData.append("chunk", chunk);
        formData.append("filename", file.name);
        formData.append("update_timeout", document.getElementById("file-timeout").value);
        if (i === 0) {
            formData.append("init", "true");
        } else {
            formData.append("init", "false");
            formData.append("upload_id", uploadId);
        }

        if (i === totalChunks - 1) {
            formData.append("done", "true");
        } else {
            formData.append("done", "false");
        }

        const response = await fetch("/ui/bff/software", {
            method: "PUT",
            body: formData,
        });

        if (response.ok) {
            if (i === 0) {
                uploadId = (await response.json()).upload_id;
            }
            uploadedChunks++;
            const progress = (uploadedChunks / totalChunks) * 100;
            uploadProgressBar.style.width = `${progress}%`;
            uploadProgressBar.innerHTML = `${Math.round(progress)}%`;
        } else {
            if (response.status >= 400 && response.status < 500) {
                const result = await response.json();
                alerts.innerHTML = `<div class="alert alert-warning alert-dismissible fade show" role="alert">
                    ${escapeHtml(typeof result.detail === "string" ? result.detail : JSON.stringify(result.detail))}
                    <button type="button" class="btn-close" data-bs-dismiss="alert" aria-label="Close"></button>
                </div>`;
            }
            // the server discards the upload on errors, do not send the remaining chunks
            break;
        }

        start = end;
    }

    window.setTimeout(() => {
        resetProgress();
    }, 1000);
}

const urlForm = document.getElementById("url-form");
const urlFileInput = document.getElementById("file-url");
const urlFileSubmit = document.getElementById("url-submit");

urlForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    await sendFileUrl(urlFileInput.value);
});

async function sendFileUrl(url) {
    const alerts = document.getElementById("url-alerts");
    alerts.innerHTML = "";

    const formData = new FormData();
    formData.append("url", url);
    formData.append("update_timeout", document.getElementById("url-timeout").value);

    const response = await fetch("/ui/bff/software", {
        method: "PUT",
        body: formData,
    });

    if (response.ok) {
        alerts.innerHTML = `<div class="alert alert-success alert-dismissible fade show" role="alert">
            Software creation (or replacement) successful
            <button type="button" class="btn-close" data-bs-dismiss="alert" aria-label="Close"></button>
        </div>`;
        updateSoftwareList();
    } else {
        if (response.status >= 400 && response.status < 500) {
            const result = await response.json();
            alerts.innerHTML = `<div class="alert alert-warning alert-dismissible fade show" role="alert">
                ${escapeHtml(typeof result.detail === "string" ? result.detail : JSON.stringify(result.detail))}
                <button type="button" class="btn-close" data-bs-dismiss="alert" aria-label="Close"></button>
            </div>`;
        }
    }
}

function updateSoftwareList() {
    const scrollPosition = $("#software-table").parent().scrollTop(); // Get current scroll position

    dataTable.ajax.reload(() => {
        $("#software-table").parent().scrollTop(scrollPosition); // Restore scroll position after reload
    }, false);
}

function resetProgress() {
    uploadFileInput.disabled = false;
    uploadFileSubmit.disabled = false;
    uploadFileSubmit.classList.remove("d-none");
    urlFileInput.disabled = false;
    urlFileSubmit.disabled = false;
    uploadProgressBar.style.width = "0%";
    uploadProgressBar.innerHTML = "0%";
    uploadProgressBar.parentElement.classList.add("d-none");

    updateSoftwareList();
}

function updateBtnState() {
    if (dataTable.rows({ selected: true }).any()) {
        document.querySelector("button.buttons-delete").classList.remove("disabled");
    } else {
        document.querySelector("button.buttons-delete").classList.add("disabled");
    }
    if (dataTable.rows({ selected: true }).count() === 1) {
        document.querySelector("button.buttons-download").classList.remove("disabled");
    } else {
        document.querySelector("button.buttons-download").classList.add("disabled");
    }
}

async function deleteSoftware(software_ids) {
    try {
        await delete_request("/ui/bff/software", { software_ids });
        updateSoftwareList();
    } catch (error) {
        console.error("Deleting software list failed:", error);
    }
}

function downloadSoftware(file) {
    window.location.href = `/ui/bff/download/${file}`;
}
