/* Page behaviour: start an audit, show progress, copy buttons, AI-check and contact forms.
   No inline scripts (strict CSP); UI strings come from the JSON block #strings.
   Text from the server is always set with textContent, except the AI-result fragment,
   which the server renders and escapes itself. */
(function () {
  "use strict";
  var S = {};
  try { S = JSON.parse(document.getElementById("strings").textContent); } catch (e) { S = {}; }
  var lang = document.documentElement.lang === "en" ? "en" : "he";
  var HP = "website";

  function $(sel, root) { return (root || document).querySelector(sel); }
  function msg(el, text, isError) {
    if (!el) return;
    el.textContent = text || "";
    el.classList.toggle("is-error", !!isError);
    el.classList.toggle("is-ok", !!text && !isError);
  }
  function postJSON(url, data) {
    return fetch(url, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "Accept": "application/json" },
      body: JSON.stringify(data)
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (body) { return { ok: r.ok, status: r.status, body: body }; });
    });
  }
  function getJSON(url) {
    return fetch(url, { credentials: "same-origin", headers: { "Accept": "application/json" } })
      .then(function (r) { return r.json().then(function (b) { return { ok: r.ok, status: r.status, body: b }; }); });
  }
  function honeypot(form) { var f = form.querySelector('[name="' + HP + '"]'); return f ? f.value : ""; }

  /* ---------------------------------------------------------------- progress */
  function showSteps(box, steps) {
    (steps || []).forEach(function (s) {
      var li = box.querySelector('[data-step="' + s.id + '"]');
      if (!li) return;
      li.setAttribute("data-state", s.state);
      var st = li.querySelector(".step-state");
      if (st) st.textContent = S["state_" + s.state] || "";
    });
  }
  function poll(box, jobId) {
    var errEl = $("#progress-error", box), started = Date.now(), failures = 0;
    function fail(text) {
      msg(errEl, text, true);
      var retry = $(".retry", box);
      if (retry) retry.hidden = false;
    }
    function tick() {
      getJSON("/api/audit/" + encodeURIComponent(jobId) + "?lang=" + lang).then(function (res) {
        failures = 0;
        if (!res.ok) { fail((res.body && res.body.message) || S.job_failed); return; }
        showSteps(box, res.body.steps);
        if (res.body.status === "done") { window.location.assign(res.body.report_url); return; }
        if (res.body.status === "error") { fail(res.body.message || S.job_failed); return; }
        if (Date.now() - started > 4 * 60 * 1000) { fail(S.job_timeout); return; }
        setTimeout(tick, 1200);
      }).catch(function () {
        if (++failures > 5) { fail(S.network_error); return; }
        setTimeout(tick, 2500);
      });
    }
    tick();
  }

  var progress = $("#progress");
  if (progress && progress.getAttribute("data-job") && !$("#progress-error").textContent) {
    poll(progress, progress.getAttribute("data-job"));
  }

  /* ------------------------------------------------------------ landing form */
  var auditForm = $("#audit-form");
  if (auditForm) {
    auditForm.addEventListener("submit", function (ev) {
      ev.preventDefault();
      var input = $("#url"), errEl = $("#url-error"), btn = auditForm.querySelector("button[type=submit]");
      msg(errEl, "");
      input.removeAttribute("aria-invalid");
      btn.disabled = true;
      postJSON("/api/audit", { url: input.value, lang: lang, website: honeypot(auditForm) }).then(function (res) {
        btn.disabled = false;
        if (!res.ok) {
          msg(errEl, (res.body && res.body.message) || S.err_bad_request, true);
          input.setAttribute("aria-invalid", "true");
          input.focus();
          return;
        }
        if (window.history && history.replaceState) history.replaceState(null, "", res.body.report_url);
        progress.hidden = false;
        progress.setAttribute("data-job", res.body.job_id);
        var title = $("#progress-title");
        title.setAttribute("tabindex", "-1");
        title.focus({ preventScroll: true });
        progress.scrollIntoView({ behavior: "smooth", block: "start" });
        poll(progress, res.body.job_id);
      }).catch(function () { btn.disabled = false; msg(errEl, S.network_error, true); });
    });
  }

  /* ------------------------------------------------------------- copy buttons */
  function copyText(text, btn) {
    function done() {
      var old = btn.getAttribute("data-label") || btn.textContent;
      btn.setAttribute("data-label", old);
      btn.textContent = S.copied || "Copied";
      setTimeout(function () { btn.textContent = old; }, 1800);
    }
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(done, function () { fallbackCopy(text); done(); });
    } else { fallbackCopy(text); done(); }
  }
  function fallbackCopy(text) {
    var ta = document.createElement("textarea");
    ta.value = text; ta.setAttribute("readonly", ""); ta.className = "hp";
    document.body.appendChild(ta); ta.select();
    try { document.execCommand("copy"); } catch (e) { /* nothing else to try */ }
    document.body.removeChild(ta);
  }
  document.addEventListener("click", function (ev) {
    var btn = ev.target.closest("[data-copy]");
    if (btn) { var pre = btn.closest(".code").querySelector("pre"); copyText(pre.textContent, btn); return; }
    var b2 = ev.target.closest("[data-copy-input]");
    if (b2) { var inp = document.getElementById(b2.getAttribute("data-copy-input")); copyText(inp.value, b2); }
  });

  /* ---------------------------------------------------------------- AI check */
  var ai = $("#ai");
  function loadAiFragment(jobId) {
    return fetch("/r/" + encodeURIComponent(jobId) + "/ai?lang=" + lang, { credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.text() : ""; })
      .then(function (html) { if (html) $("#ai-body").innerHTML = html; });   // server-rendered, escaped
  }
  function pollAi(jobId) {
    var started = Date.now();
    function tick() {
      getJSON("/api/ai-check/" + encodeURIComponent(jobId) + "?lang=" + lang).then(function (res) {
        if (res.ok && res.body.status === "running" && Date.now() - started < 5 * 60 * 1000) {
          setTimeout(tick, 2000); return;
        }
        loadAiFragment(jobId);
      }).catch(function () { setTimeout(tick, 4000); });
    }
    tick();
  }
  if (ai) {
    var jobId = ai.getAttribute("data-job");
    if (ai.getAttribute("data-state") === "running") pollAi(jobId);
    var aiForm = $("#ai-form");
    if (aiForm) {
      aiForm.addEventListener("submit", function (ev) {
        ev.preventDefault();
        var out = aiForm.querySelector(".form-msg"), email = $("#ai-email"), consent = $("#ai-consent");
        var btn = aiForm.querySelector("button[type=submit]");
        if (!email.value || email.validity.typeMismatch) { msg(out, S.err_email, true); email.focus(); return; }
        if (!consent.checked) { msg(out, S.err_consent, true); consent.focus(); return; }
        btn.disabled = true;
        msg(out, S.sending);
        postJSON("/api/ai-check", { job_id: jobId, email: email.value, consent: true, lang: lang,
                                    website: honeypot(aiForm) }).then(function (res) {
          btn.disabled = false;
          if (!res.ok) { msg(out, (res.body && res.body.message) || S.ai_error, true); return; }
          if (res.body.status === "running") {
            msg(out, res.body.message || S.ai_running);
            pollAi(jobId);
          } else { loadAiFragment(jobId); }
        }).catch(function () { btn.disabled = false; msg(out, S.network_error, true); });
      });
    }
  }

  /* ----------------------------------------------------------------- contact */
  var contact = $("#contact-form");
  if (contact) {
    contact.addEventListener("submit", function (ev) {
      ev.preventDefault();
      var out = contact.querySelector(".form-msg"), email = $("#c-email");
      var btn = contact.querySelector("button[type=submit]");
      if (!email.value || email.validity.typeMismatch) { msg(out, S.err_email, true); email.focus(); return; }
      var consent = $("#c-consent");
      if (!consent.checked) { msg(out, S.err_consent, true); consent.focus(); return; }
      btn.disabled = true;
      msg(out, S.sending);
      postJSON("/api/contact", {
        job_id: contact.getAttribute("data-job"), lang: lang, email: email.value, consent: true,
        name: $("#c-name").value, phone: $("#c-phone").value, message: $("#c-message").value,
        website: honeypot(contact)
      }).then(function (res) {
        btn.disabled = false;
        if (!res.ok) { msg(out, (res.body && res.body.message) || S.err_bad_request, true); return; }
        msg(out, res.body.message || S.contact_thanks);
        contact.reset();
      }).catch(function () { btn.disabled = false; msg(out, S.network_error, true); });
    });
  }
})();
