document.addEventListener("DOMContentLoaded", async () => {
    // ?device=<id> shows the history of one device
    const device = new URLSearchParams(window.location.search).get("device");
    if (device) {
        document.getElementById("audit-device").textContent = device;
        document.getElementById("audit-device-filter").classList.remove("d-none");
    }

    const columnConfig = await get_request("/ui/bff/audit/columns");
    for (const col of columnConfig.columns) {
        if (col.data === "created_at") {
            col.render = (data) => new Date(data).toLocaleString();
        }
        col.footer = createColumnFooter().outerHTML;
    }

    new DataTable("#audit-table", {
        paging: true,
        processing: true,
        serverSide: true,
        order: {
            name: "created_at",
            dir: "desc",
        },
        scrollCollapse: true,
        scrollY: "65vh",
        // the saved page and filters belong to the full log, not to one device's history
        stateSave: !device,
        rowId: "id",
        ajax: {
            url: device ? `/ui/bff/audit?device=${encodeURIComponent(device)}` : "/ui/bff/audit",
            method: "QUERY",
            submitAs: "json",
            contentType: "application/json",
        },
        initComplete: function () {
            const api = this.api();

            columnConfig.columns.forEach((col, idx) => {
                if (!col.searchable) {
                    return;
                }
                const column = api.column(idx);

                const inputGroup = document.createElement("div");
                inputGroup.className = "input-group input-group-sm";
                inputGroup.style.width = "100%";

                const input = document.createElement("input");
                input.type = "text";
                input.placeholder = col.title;
                input.value = column.search();
                input.className = "form-control form-control-sm";

                const iconSpan = document.createElement("span");
                iconSpan.className = "input-group-text";
                iconSpan.innerHTML = '<i class="bi bi-search"></i>';

                inputGroup.appendChild(iconSpan);
                inputGroup.appendChild(input);

                // every search scans the whole log: wait for the typing to stop
                input.addEventListener(
                    "input",
                    DataTable.util.debounce(() => {
                        if (column.search() !== input.value) {
                            column.search(input.value).draw();
                        }
                    }, 300),
                );

                column.footer().replaceChildren(inputGroup);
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
    });
});
