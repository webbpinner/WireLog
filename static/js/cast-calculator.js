// The calculator button on the cast forms (wwdb/casts/cast_fields.html): fills in max
// tension and payout from the logged data for the winch and times the form has now
// (views.cast_figures), before saving. Delegated, so it works in the edit dialog too.
document.addEventListener('click', function (event) {
    const button = event.target.closest('[data-cast-calculator]');
    if (!button) { return; }
    const form = button.closest('form');
    const field = function (name) { return form.querySelector('[name="' + name + '"]'); };
    const message = form.querySelector('[data-calculator-message]');
    const say = function (text, kind) {
        message.textContent = text;
        message.className = 'small mt-n2 mb-3 text-' + kind;
    };
    const params = new URLSearchParams();
    ['winch', 'startdate', 'enddate'].forEach(function (name) {
        const input = field(name);
        params.set(name, input ? input.value : '');
    });
    button.disabled = true;
    say('Reading the logged data…', 'muted');
    fetch(button.dataset.url + '?' + params.toString(), { headers: { 'Accept': 'application/json' } })
        .then(function (response) { if (!response.ok) { throw new Error('HTTP ' + response.status); } return response.json(); })
        .then(function (data) {
            if (data.error) { say(data.error, 'danger'); return; }
            field('maxtension').value = data.maxtension;
            field('maxpayout').value = data.maxpayout;
            say('Filled in from the logged data.', 'success');
        })
        .catch(function () { say("Couldn't read the logged data.", 'danger'); })
        .finally(function () { button.disabled = false; });
});
