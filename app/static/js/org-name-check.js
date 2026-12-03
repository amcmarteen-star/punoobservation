/*
 * While an organization's name is typed, ask which recorded organizations
 * look the same, and show them as choices named "claim". Used by the
 * sign-up form and the registration form. The server checks again.
 *
 *   <input id="organization_name" data-check-url="/org/register/check">
 *   <div id="or-matches" data-claim="the choice to restore"></div>
 */
(function () {
    "use strict";

    var name = document.getElementById("organization_name");
    var box = document.getElementById("or-matches");
    if (!name || !box) return;
    var last = box.children.length ? name.value.trim() : "";
    var timer = null;

    function el(tag, text) {
        var e = document.createElement(tag);
        if (text) e.textContent = text;
        return e;
    }
    function choice(value, text, small, disabled) {
        var label = el("label"), input = el("input"), span = el("span", text);
        input.type = "radio"; input.name = "claim"; input.value = value;
        input.required = true; input.disabled = disabled;
        input.checked = !disabled && box.dataset.claim === String(value);
        if (small) span.appendChild(el("small", small));
        label.appendChild(input); label.appendChild(span);
        return label;
    }
    function show(data) {
        box.textContent = "";
        name.setCustomValidity(data.taken ? data.message : "");
        if (!data.taken && !data.matches.length) return;
        var set = el("fieldset");
        set.className = "or-match";
        set.appendChild(el("p", data.taken ? data.message : "Is one of these your organization?"));
        data.matches.forEach(function (m) {
            var small = m.reason + ". " + m.sites + " recorded site" + (m.sites === 1 ? "" : "s") + ".";
            if (m.has_leader) small += " It has a leader: ask them for an invite link.";
            set.appendChild(choice(m.id, (m.has_leader ? "" : "Yes, this is mine: ") + m.name, small, m.has_leader));
        });
        if (!data.taken) set.appendChild(choice("different", "No, this is a different organization", "", false));
        box.appendChild(set);
    }
    function check() {
        var value = name.value.trim();
        if (value === last) return;
        last = value;
        box.textContent = "";
        name.setCustomValidity("");
        if (value.length < 3) return;
        fetch(name.dataset.checkUrl + "?name=" + encodeURIComponent(value))
            .then(function (r) { return r.ok ? r.json() : null; })
            .then(function (data) { if (data && value === last) show(data); })
            .catch(function () { /* the server checks again on sending */ });
    }
    name.addEventListener("input", function () { clearTimeout(timer); timer = setTimeout(check, 350); });
    name.addEventListener("change", check);
    check();    // a name sent back after an error
}());
