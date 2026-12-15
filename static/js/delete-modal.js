/*
 * Shared delete confirmation dialog.
 * Markup and options: wwdb/templates/wwdb/includes/delete_modal.html
 *
 * Clicking a ".delete-button" that has a data-url opens the dialog (or, for
 * users who are not admins, shows an alert). Confirming sends the delete in
 * the way the page's include asked for: a normal form POST, a background POST
 * ("ajax"), or an HTMX DELETE that removes the button's table row ("htmx").
 * A button's own data-mode overrides the page's mode.
 * The server checks permissions itself; the admin check here only explains
 * why the button does nothing. A failed HTMX delete anywhere on the page
 * shows the server's reason in the "Deletion Not Possible" dialog.
 */
$(function () {
    const modalEl = document.getElementById('deleteConfirmModal');
    if (!modalEl) {
        return;  // This page has no delete dialog.
    }

    const deleteModal = new bootstrap.Modal(modalEl);
    const feedbackEl = document.getElementById('feedbackModal');
    const feedbackModal = feedbackEl ? new bootstrap.Modal(feedbackEl) : null;
    const defaultFeedback = $('#feedbackMessage').text().trim();

    const pageMode = modalEl.dataset.mode || 'form';
    const defaultMessage = $('#deleteMessage').text();
    let redirectTo = null;
    let mode = pageMode;
    const isSuperUser = modalEl.dataset.isSuperuser === 'true';
    const $form = $('#deleteForm');
    let pendingRow = null;
    let lastConfirmClosed = Promise.resolve();

    function showFeedback(message) {
        lastConfirmClosed.then(function () {
            if (feedbackModal) {
                $('#feedbackMessage').text(message || defaultFeedback);
                feedbackModal.show();
            } else {
                alert(message || 'The record could not be deleted.');
            }
        });
    }

    function serverMessage(xhr) {
        try {
            return JSON.parse(xhr.responseText).message || null;
        } catch (e) {
            return null;
        }
    }

    // Only buttons with a data-url use this dialog. Buttons that do their own
    // HTMX delete (hx-delete with hx-confirm) are left alone.
    $(document).on('click', '.delete-button[data-url]', function (e) {
        e.preventDefault();

        if (!isSuperUser) {
            alert(modalEl.dataset.adminMessage);
            return;
        }

        // A button may choose its own mode (data-mode), e.g. HTMX table rows
        // on a page whose other deletes are normal form posts.
        mode = this.dataset.mode || pageMode;
        $form.attr('action', $(this).data('url'));
        $('#deleteDescription').text($(this).data('description') || '');
        $('#deleteMessage').text(this.dataset.message || defaultMessage);
        redirectTo = this.dataset.redirect || null;
        pendingRow = $(this).closest('tr')[0] || null;
        deleteModal.show();
    });

    $form.on('submit', function (e) {
        if (mode === 'form') {
            return;  // Normal POST; the page follows the server's redirect.
        }

        e.preventDefault();
        // Bootstrap 4 cannot open a second dialog while the first is still
        // closing (it leaves the dark backdrop behind), so failures wait for
        // the confirmation dialog to finish closing.
        const confirmClosed = new Promise(function (resolve) {
            $(modalEl).one('hidden.bs.modal', resolve);
        });
        deleteModal.hide();
        const url = $form.attr('action');
        lastConfirmClosed = confirmClosed;

        if (mode === 'htmx') {
            // Sent through HTMX so the CSRF header from base.html is added.
            const row = pendingRow;
            const $table = $(row).closest('table');
            if ($.fn.DataTable && $.fn.DataTable.isDataTable($table)) {
                // DataTables keeps its own copy of the rows for paging and
                // filtering, so remove the row through it: a row HTMX only
                // took out of the page would come back on the next draw.
                row.addEventListener('htmx:afterRequest', function (event) {
                    if (event.detail.successful) {
                        $table.DataTable().row(row).remove().draw(false);
                    }
                }, { once: true });
                htmx.ajax('DELETE', url, { source: row, target: row, swap: 'none' });
            } else {
                htmx.ajax('DELETE', url, {
                    source: row,
                    target: row,
                    swap: 'outerHTML swap:1s'
                });
            }
            return;
        }

        $.ajax({ url: url, method: 'POST', data: $form.serialize() })
            .done(function (response) {
                if (response && response.success === false) {
                    showFeedback(response.message);
                } else if (redirectTo) {
                    location.href = redirectTo;
                } else {
                    location.reload();
                }
            })
            .fail(function (xhr) {
                const refused = xhr.status === 400 || xhr.status === 403;
                showFeedback(serverMessage(xhr) ||
                             (refused ? null : 'An unexpected error occurred.'));
            });
    });

    // HTMX does not swap error responses, so explain why a delete failed.
    // This covers the dialog's own "htmx" mode and any hx-delete button on
    // the page, such as the configuration table rows.
    document.body.addEventListener('htmx:responseError', function (event) {
        if (event.detail.requestConfig.verb !== 'delete') {
            return;
        }
        showFeedback(serverMessage(event.detail.xhr) ||
                     'The record could not be deleted.');
    });
});
