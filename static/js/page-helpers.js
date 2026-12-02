(function () {
  "use strict";

  var TZ_COOKIE = "whendoweroll_viewer_tz";

  function readCookie(name) {
    var m = document.cookie.match(new RegExp("(?:^|; )" + name + "=([^;]*)"));
    return m ? decodeURIComponent(m[1]).replace(/^"|"$/g, "") : null;
  }

  // Viewer timezone: remember the browser's guess (no reload) unless the viewer picked one.
  var browserTz = null;
  try {
    browserTz = Intl.DateTimeFormat().resolvedOptions().timeZone || null;
  } catch (e) {}
  var TZ_MODE_COOKIE = "whendoweroll_viewer_tz_mode";
  var COOKIE_TAIL = ";path=/;max-age=34560000;SameSite=Lax";
  var manualTz = readCookie(TZ_MODE_COOKIE) === "manual";
  var viewerTz = readCookie(TZ_COOKIE);
  // Auto mode: keep the cookie on the browser's zone (no reload; the server sees it next request).
  if (!manualTz && browserTz && viewerTz !== browserTz) {
    document.cookie = TZ_COOKIE + "=" + encodeURIComponent(browserTz) + COOKIE_TAIL;
    viewerTz = browserTz;
  }

  // Timezone pickers: the server sends only the current choice; fill in the rest from the
  // browser's own list (Intl.supportedValuesOf) so ~40 KB of <option>s never cross the wire.
  // "grouped" = region optgroups with city labels (header); "flat" = full names (forms).
  function fillTimezones(select) {
    var zones = [];
    try {
      zones = Intl.supportedValuesOf("timeZone");
    } catch (e) {
      return; // very old browser: keep the server's single option
    }
    zones = zones.filter(function (z) {
      return z === "UTC" || (z.indexOf("/") > 0 && !/^(Etc|SystemV|US|Canada)\//.test(z));
    });
    var current = select.value;
    if (current && current !== "auto" && zones.indexOf(current) === -1) zones.push(current);
    zones.sort();
    var pretty = function (z) {
      return z.replace(/_/g, " ");
    };
    var grouped = select.getAttribute("data-tz-fill") === "grouped";
    Array.prototype.slice.call(select.options).forEach(function (o) {
      if (!o.hasAttribute("data-keep")) o.remove();
    });
    var groups = {};
    var frag = document.createDocumentFragment();
    zones.forEach(function (z) {
      var opt = new Option(grouped ? pretty(z.split("/").slice(1).join(" / ") || z) : pretty(z), z);
      if (!grouped) {
        frag.appendChild(opt);
        return;
      }
      var region = z.indexOf("/") > 0 ? z.split("/")[0] : "Other";
      if (!groups[region]) {
        groups[region] = document.createElement("optgroup");
        groups[region].label = region;
        frag.appendChild(groups[region]);
      }
      groups[region].appendChild(opt);
    });
    select.appendChild(frag);
    select.value = current;
  }
  document.querySelectorAll("select[data-tz-fill]").forEach(fillTimezones);

  document.querySelectorAll("[data-tz-notice]").forEach(function (el) {
    var campaignTz = el.getAttribute("data-campaign-tz");
    if (!viewerTz || !campaignTz || viewerTz === campaignTz) return;
    var slot = el.querySelector("[data-tz-viewer]");
    if (slot) slot.textContent = viewerTz.replace(/_/g, " ");
    el.classList.remove("hidden");
  });

  // Header timezone picker: "Auto" follows the browser; anything else is pinned by the server.
  var viewerSelect = document.querySelector("[data-viewer-tz-select]");
  if (viewerSelect) {
    var autoOption = viewerSelect.querySelector("[data-auto-option]");
    if (autoOption && browserTz) {
      autoOption.textContent = "Auto \u00b7 " + browserTz.split("/").pop().replace(/_/g, " ");
    }
    viewerSelect.addEventListener("change", function () {
      if (viewerSelect.value === "auto" && browserTz) {
        document.cookie = TZ_MODE_COOKIE + "=;path=/;max-age=0;SameSite=Lax";
        document.cookie = TZ_COOKIE + "=" + encodeURIComponent(browserTz) + COOKIE_TAIL;
        location.reload();
      } else if (viewerSelect.form) {
        viewerSelect.form.requestSubmit();
      }
    });
  }

  // Home page: preselect the browser's timezone in the create form.
  var tzSelect = document.querySelector("[data-detect-tz]");
  if (tzSelect && browserTz) {
    for (var i = 0; i < tzSelect.options.length; i++) {
      if (tzSelect.options[i].value === browserTz) {
        tzSelect.value = browserTz;
        break;
      }
    }
  }

  // Copy buttons: data-copy="<input id>".
  document.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-copy]");
    if (!btn) return;
    var input = document.getElementById(btn.getAttribute("data-copy"));
    if (!input) return;
    var done = function () {
      var label = btn.textContent;
      btn.textContent = "Copied";
      setTimeout(function () {
        btn.textContent = label;
      }, 1500);
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(input.value).then(done, function () {
        input.select();
      });
    } else {
      input.select();
      document.execCommand("copy");
      done();
    }
  });

  // DM guide: remember open/closed per campaign. If it arrives open (first visit), it stays
  // open on later visits until the DM closes it; after that it follows the last toggle.
  document.querySelectorAll("details[data-remember-cookie]").forEach(function (el) {
    var name = el.getAttribute("data-remember-cookie");
    var save = function () {
      document.cookie = name + "=" + (el.open ? "open" : "closed") + COOKIE_TAIL;
    };
    if (el.open && readCookie(name) === null) save();
    el.addEventListener("toggle", save);
  });

  // htmx errors (e.g. a rejected rule): show the server's message instead of failing silently.
  var toast = document.getElementById("toast");
  var toastTimer = null;
  document.body.addEventListener("htmx:responseError", function (e) {
    if (!toast) return;
    var message = "Something went wrong. Try again.";
    try {
      var body = JSON.parse(e.detail.xhr.responseText);
      if (body && body.detail) message = body.detail;
    } catch (err) {}
    toast.textContent = message;
    toast.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () {
      toast.hidden = true;
    }, 5000);
  });

  // DM grid: open the slot dialog once htmx has loaded its body.
  var cellDialog = document.getElementById("cell-dialog");
  if (cellDialog) {
    document.body.addEventListener("htmx:afterSwap", function (e) {
      if (e.detail.target && e.detail.target.id === "cell-dialog-body" && !cellDialog.open) {
        cellDialog.showModal();
      }
    });
    cellDialog.addEventListener("click", function (e) {
      if (e.target === cellDialog || e.target.closest("[data-dialog-close]")) cellDialog.close();
    });
  }
})();
