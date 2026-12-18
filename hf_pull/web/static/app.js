/* First-party JS for hf-pull. Do not add third-party libraries except Bootstrap. */
"use strict";

/**
 * StatusPoller — polls backend status and refreshes model sizes, activity
 * labels, and file progress without making transfer decisions.
 *
 * Python status JSON (labels are pre-formatted text from the server):
 * {
 *   "models": [{ "repo_id": "org/m", "size_label": "115.342 GB downloading",
 *                "activity": "verify", "verify_label": "verifying 37 %" }],
 *   "files":  [{ "path": "a.bin", "progress_label": "12.5 %",
 *                "verify_label": "verified" }]
 * }
 *
 * Stable DOM targets (text only — never HTML injection):
 *   [data-hf-size][data-repo-id]          — model list Size column
 *   [data-hf-verify][data-repo-id]        — model Verify label
 *   [data-hf-show-when][data-repo-id]     — shown only while the model's
 *                                           activity is in the space-separated
 *                                           list (idle, download, verify, delete)
 *   [data-hf-progress][data-file-path]    — detail Progress column
 *   [data-hf-verify-file][data-file-path] — detail Verify column
 *
 * Root (optional auto-start):
 *   [data-hf-status-root][data-hf-status-url]
 */
function statusPoller(options) {
  var opts = options || {};
  var url = opts.url || "/api/status";
  var intervalMs =
    typeof opts.intervalMs === "number" && opts.intervalMs > 0
      ? opts.intervalMs
      : 2000;
  var root = opts.root || (typeof document !== "undefined" ? document : null);
  var fetchImpl = opts.fetch || (typeof fetch !== "undefined" ? fetch : null);
  var setTimeoutImpl =
    opts.setTimeout ||
    (typeof setTimeout !== "undefined" ? setTimeout : null);
  var clearTimeoutImpl =
    opts.clearTimeout ||
    (typeof clearTimeout !== "undefined" ? clearTimeout : null);

  var inFlight = false;
  var timerId = null;
  var stopped = true;
  var lastPayload = null;

  function setText(el, text) {
    if (!el) {
      return;
    }
    // Always textContent so status strings cannot inject HTML.
    el.textContent = text == null ? "" : String(text);
  }

  function applyStatus(payload) {
    if (!payload || typeof payload !== "object" || !root) {
      return;
    }
    lastPayload = payload;

    var models = payload.models || [];
    var sizeNodes = root.querySelectorAll("[data-hf-size]");
    var si;
    for (si = 0; si < sizeNodes.length; si++) {
      var sizeEl = sizeNodes[si];
      var repoId = sizeEl.getAttribute("data-repo-id");
      var mi;
      for (mi = 0; mi < models.length; mi++) {
        var model = models[mi];
        if (
          model &&
          model.repo_id === repoId &&
          Object.prototype.hasOwnProperty.call(model, "size_label")
        ) {
          setText(sizeEl, model.size_label);
          break;
        }
      }
    }

    var byRepo = {};
    var bi;
    for (bi = 0; bi < models.length; bi++) {
      if (models[bi] && models[bi].repo_id != null) {
        byRepo[models[bi].repo_id] = models[bi];
      }
    }

    var verifyNodes = root.querySelectorAll("[data-hf-verify]");
    var vi;
    for (vi = 0; vi < verifyNodes.length; vi++) {
      var verifyModel = byRepo[verifyNodes[vi].getAttribute("data-repo-id")];
      if (
        verifyModel &&
        Object.prototype.hasOwnProperty.call(verifyModel, "verify_label")
      ) {
        setText(verifyNodes[vi], verifyModel.verify_label);
      }
    }

    var toggleNodes = root.querySelectorAll("[data-hf-show-when]");
    var ti;
    for (ti = 0; ti < toggleNodes.length; ti++) {
      var toggleEl = toggleNodes[ti];
      var toggleModel = byRepo[toggleEl.getAttribute("data-repo-id")];
      if (!toggleModel || typeof toggleModel.activity !== "string") {
        continue;
      }
      var allowed = String(toggleEl.getAttribute("data-hf-show-when") || "")
        .split(" ")
        .filter(function (word) {
          return word !== "";
        });
      toggleEl.hidden = allowed.indexOf(toggleModel.activity) < 0;
    }

    var files = payload.files || [];
    var fileVerifyNodes = root.querySelectorAll("[data-hf-verify-file]");
    var fv;
    for (fv = 0; fv < fileVerifyNodes.length; fv++) {
      var fvPath = fileVerifyNodes[fv].getAttribute("data-file-path");
      var fj;
      for (fj = 0; fj < files.length; fj++) {
        if (
          files[fj] &&
          files[fj].path === fvPath &&
          Object.prototype.hasOwnProperty.call(files[fj], "verify_label")
        ) {
          setText(fileVerifyNodes[fv], files[fj].verify_label);
          break;
        }
      }
    }

    var progressNodes = root.querySelectorAll("[data-hf-progress]");
    var pi;
    for (pi = 0; pi < progressNodes.length; pi++) {
      var progressEl = progressNodes[pi];
      var filePath = progressEl.getAttribute("data-file-path");
      var fi;
      for (fi = 0; fi < files.length; fi++) {
        var file = files[fi];
        if (
          file &&
          file.path === filePath &&
          Object.prototype.hasOwnProperty.call(file, "progress_label")
        ) {
          setText(progressEl, file.progress_label);
          break;
        }
      }
    }
  }

  function clearTimer() {
    if (timerId != null && clearTimeoutImpl) {
      clearTimeoutImpl(timerId);
    }
    timerId = null;
  }

  function scheduleNext() {
    if (stopped || !setTimeoutImpl) {
      return;
    }
    clearTimer();
    timerId = setTimeoutImpl(tick, intervalMs);
  }

  function tick() {
    if (stopped) {
      return;
    }
    if (inFlight) {
      scheduleNext();
      return;
    }
    if (!fetchImpl) {
      scheduleNext();
      return;
    }

    inFlight = true;
    var fetchResult;
    try {
      fetchResult = fetchImpl(url, {
        method: "GET",
        headers: { Accept: "application/json" },
        credentials: "same-origin",
      });
    } catch (_err) {
      inFlight = false;
      scheduleNext();
      return;
    }

    Promise.resolve(fetchResult)
      .then(function (response) {
        if (!response || !response.ok) {
          throw new Error("status poll failed");
        }
        return response.json();
      })
      .then(function (payload) {
        applyStatus(payload);
      })
      .catch(function () {
        // Transient errors: keep the last successfully rendered labels.
      })
      .then(function () {
        inFlight = false;
        scheduleNext();
      });
  }

  var api = {
    start: function start() {
      stopped = false;
      tick();
      return api;
    },
    stop: function stop() {
      stopped = true;
      clearTimer();
      return api;
    },
    applyStatus: applyStatus,
    getLastPayload: function getLastPayload() {
      return lastPayload;
    },
    isInFlight: function isInFlight() {
      return inFlight;
    },
    getUrl: function getUrl() {
      return url;
    },
  };
  return api;
}

function startStatusPollerFromDom(doc) {
  var documentRef = doc || (typeof document !== "undefined" ? document : null);
  if (!documentRef || typeof documentRef.querySelector !== "function") {
    return null;
  }
  var root = documentRef.querySelector("[data-hf-status-root]");
  if (!root) {
    return null;
  }
  var statusUrl = root.getAttribute("data-hf-status-url") || "/api/status";
  return statusPoller({ url: statusUrl, root: documentRef }).start();
}

function wireCreateModelModal(doc) {
  var documentRef = doc || (typeof document !== "undefined" ? document : null);
  if (!documentRef || typeof documentRef.getElementById !== "function") {
    return;
  }
  var modal = documentRef.getElementById("create-model-modal");
  if (!modal || typeof modal.addEventListener !== "function") {
    return;
  }
  modal.addEventListener("shown.bs.modal", function () {
    var input = modal.querySelector("[data-hf-create-focus]");
    if (input && typeof input.focus === "function") {
      input.focus();
      if (typeof input.select === "function") {
        input.select();
      }
    }
  });
}

/**
 * Show a Bootstrap error modal with plain text (never HTML).
 * Falls back to window.alert when Bootstrap Modal is unavailable.
 */
function showErrorModal(message, options) {
  var opts = options || {};
  var documentRef =
    opts.document ||
    (typeof document !== "undefined" ? document : null);
  var text =
    message == null || message === ""
      ? "Something went wrong."
      : String(message);
  var title =
    opts.title == null || opts.title === ""
      ? "Error"
      : String(opts.title);

  if (!documentRef || typeof documentRef.getElementById !== "function") {
    if (typeof window !== "undefined" && typeof window.alert === "function") {
      window.alert(text);
    }
    return false;
  }

  var modalEl = documentRef.getElementById("hf-error-modal");
  var bodyEl = documentRef.getElementById("hf-error-modal-body");
  var titleEl = documentRef.getElementById("hf-error-modal-title");
  if (!modalEl || !bodyEl) {
    if (typeof window !== "undefined" && typeof window.alert === "function") {
      window.alert(text);
    }
    return false;
  }

  bodyEl.textContent = text;
  if (titleEl) {
    titleEl.textContent = title;
  }

  var bootstrapApi =
    opts.bootstrap ||
    (typeof window !== "undefined" ? window.bootstrap : null);
  var ModalCtor = bootstrapApi && bootstrapApi.Modal;
  if (ModalCtor && typeof ModalCtor.getOrCreateInstance === "function") {
    ModalCtor.getOrCreateInstance(modalEl).show();
    return true;
  }
  if (ModalCtor) {
    new ModalCtor(modalEl).show();
    return true;
  }
  if (typeof window !== "undefined" && typeof window.alert === "function") {
    window.alert(text);
  }
  return false;
}

function formatErrorDetail(detail) {
  if (detail == null) {
    return "Something went wrong.";
  }
  if (typeof detail === "string") {
    return detail;
  }
  if (Array.isArray(detail)) {
    var parts = [];
    var i;
    for (i = 0; i < detail.length; i++) {
      var item = detail[i];
      if (item == null) {
        continue;
      }
      if (typeof item === "string") {
        parts.push(item);
      } else if (typeof item === "object" && item.msg != null) {
        parts.push(String(item.msg));
      } else {
        parts.push(String(item));
      }
    }
    return parts.length ? parts.join(" ") : "Something went wrong.";
  }
  if (typeof detail === "object" && detail.msg != null) {
    return String(detail.msg);
  }
  return String(detail);
}

function _queryParam(search, name) {
  if (search == null) {
    return null;
  }
  var text = String(search);
  if (text.charAt(0) === "?") {
    text = text.slice(1);
  }
  if (!text) {
    return null;
  }
  var parts = text.split("&");
  var i;
  for (i = 0; i < parts.length; i++) {
    var pair = parts[i];
    var eq = pair.indexOf("=");
    var key = eq >= 0 ? pair.slice(0, eq) : pair;
    var value = eq >= 0 ? pair.slice(eq + 1) : "";
    try {
      key = decodeURIComponent(key.replace(/\+/g, " "));
      value = decodeURIComponent(value.replace(/\+/g, " "));
    } catch (_err) {
      continue;
    }
    if (key === name) {
      return value;
    }
  }
  return null;
}

/**
 * After a normal form POST redirect, the server may attach ``?error=...``.
 * Show that message in the shared error modal and strip it from the URL.
 */
function showErrorFromQuery(doc, options) {
  var opts = options || {};
  var documentRef = doc || (typeof document !== "undefined" ? document : null);
  var locationRef =
    opts.location ||
    (typeof window !== "undefined" ? window.location : null);
  var historyRef =
    opts.history ||
    (typeof window !== "undefined" ? window.history : null);
  if (!locationRef || typeof locationRef.search !== "string") {
    return false;
  }
  var raw = _queryParam(locationRef.search, "error");
  if (raw == null || raw === "") {
    return false;
  }
  var title = _queryParam(locationRef.search, "error_title") || "Cannot continue";
  showErrorModal(raw, {
    document: documentRef,
    title: title,
    bootstrap: opts.bootstrap,
  });
  if (
    historyRef &&
    typeof historyRef.replaceState === "function" &&
    typeof locationRef.pathname === "string"
  ) {
    historyRef.replaceState(null, "", locationRef.pathname);
  }
  return true;
}

/**
 * Open a model detail panel in #model-detail-modal (list page Open button).
 * Loads server-rendered HTML from ``/models/{repo}?panel=1``.
 */
function wireOpenModelModal(doc, options) {
  var opts = options || {};
  var documentRef = doc || (typeof document !== "undefined" ? document : null);
  if (!documentRef || typeof documentRef.addEventListener !== "function") {
    return null;
  }
  var modalEl = documentRef.getElementById("model-detail-modal");
  var bodyEl = documentRef.getElementById("model-detail-modal-body");
  var titleEl = documentRef.getElementById("model-detail-modal-title");
  if (!modalEl || !bodyEl) {
    return null;
  }

  var fetchImpl =
    opts.fetch || (typeof fetch !== "undefined" ? fetch : null);
  var bootstrapApi =
    opts.bootstrap ||
    (typeof window !== "undefined" ? window.bootstrap : null);
  var panelPoller = null;

  function stopPanelPoller() {
    if (panelPoller && typeof panelPoller.stop === "function") {
      panelPoller.stop();
    }
    panelPoller = null;
  }

  function showModal() {
    var ModalCtor = bootstrapApi && bootstrapApi.Modal;
    if (ModalCtor && typeof ModalCtor.getOrCreateInstance === "function") {
      ModalCtor.getOrCreateInstance(modalEl).show();
      return;
    }
    if (ModalCtor) {
      new ModalCtor(modalEl).show();
    }
  }

  function openModel(repoId) {
    var normalized = String(repoId || "").trim();
    if (!normalized || !fetchImpl) {
      return;
    }
    if (titleEl) {
      titleEl.textContent = normalized;
    }
    bodyEl.textContent = "";
    var loading = documentRef.createElement("p");
    loading.className = "text-secondary mb-0";
    loading.textContent = "Loading…";
    bodyEl.appendChild(loading);
    showModal();

    // Preserve ``/`` between org and model; encode each path segment.
    var url = modelPathUrl(normalized) + "?panel=1";

    Promise.resolve(
      fetchImpl(url, {
        method: "GET",
        credentials: "same-origin",
        headers: { Accept: "text/html" },
      })
    )
      .then(function (response) {
        if (!response || !response.ok) {
          throw new Error("failed to load model detail");
        }
        return response.text();
      })
      .then(function (html) {
        stopPanelPoller();
        bodyEl.innerHTML = html;
        var root = bodyEl.querySelector("[data-hf-status-root]");
        var statusUrl =
          (root && root.getAttribute("data-hf-status-url")) ||
          "/api/status?repo_id=" + encodeURIComponent(normalized);
        panelPoller = statusPoller({
          url: statusUrl,
          root: bodyEl,
          fetch: fetchImpl,
        }).start();
      })
      .catch(function () {
        stopPanelPoller();
        bodyEl.textContent = "";
        var err = documentRef.createElement("p");
        err.className = "text-danger mb-0";
        err.textContent = "Could not load model detail.";
        bodyEl.appendChild(err);
        showErrorModal("Could not load model detail for " + normalized + ".", {
          document: documentRef,
          title: "Error",
          bootstrap: bootstrapApi,
        });
      });
  }

  documentRef.addEventListener("click", function (event) {
    var target = event.target;
    if (!target || typeof target.closest !== "function") {
      return;
    }
    var button = target.closest("[data-hf-open-model]");
    if (!button) {
      return;
    }
    event.preventDefault();
    openModel(button.getAttribute("data-hf-open-model"));
  });

  modalEl.addEventListener("hidden.bs.modal", function () {
    stopPanelPoller();
  });

  return { openModel: openModel, stopPanelPoller: stopPanelPoller };
}

function modelPathUrl(repoId) {
  return (
    "/models/" +
    String(repoId)
      .split("/")
      .map(function (part) {
        return encodeURIComponent(part);
      })
      .join("/")
  );
}

/**
 * Verify confirm dialog: a row's Verify button fills #verify-model-modal
 * (text only) from its data attributes and points the form at that model.
 */
function wireVerifyModal(doc, options) {
  var opts = options || {};
  var documentRef = doc || (typeof document !== "undefined" ? document : null);
  if (!documentRef || typeof documentRef.addEventListener !== "function") {
    return null;
  }
  var modalEl = documentRef.getElementById("verify-model-modal");
  var formEl = documentRef.getElementById("verify-model-form");
  if (!modalEl || !formEl) {
    return null;
  }
  var bootstrapApi =
    opts.bootstrap ||
    (typeof window !== "undefined" ? window.bootstrap : null);

  function fill(selector, text) {
    var el = modalEl.querySelector(selector);
    if (el) {
      el.textContent = text == null ? "" : String(text);
    }
  }

  function openFor(button) {
    var repoId = String(button.getAttribute("data-hf-verify-model") || "").trim();
    if (!repoId) {
      return false;
    }
    formEl.setAttribute("action", modelPathUrl(repoId));
    fill("[data-hf-verify-repo]", repoId);
    fill("[data-hf-verify-files-label]", button.getAttribute("data-hf-verify-files"));
    fill("[data-hf-verify-size-label]", button.getAttribute("data-hf-verify-size"));
    fill("[data-hf-verify-estimate-label]", button.getAttribute("data-hf-verify-estimate"));
    var ModalCtor = bootstrapApi && bootstrapApi.Modal;
    if (ModalCtor && typeof ModalCtor.getOrCreateInstance === "function") {
      ModalCtor.getOrCreateInstance(modalEl).show();
    } else if (ModalCtor) {
      new ModalCtor(modalEl).show();
    }
    return true;
  }

  documentRef.addEventListener("click", function (event) {
    var target = event.target;
    if (!target || typeof target.closest !== "function") {
      return;
    }
    var button = target.closest("[data-hf-verify-model]");
    if (!button) {
      return;
    }
    event.preventDefault();
    openFor(button);
  });

  return { openFor: openFor };
}

/**
 * Show a spinner on a submit button marked [data-hf-busy-label] while its
 * form posts normally, and disable sibling action buttons so a second click
 * cannot race the first.
 */
function markButtonBusy(button, doc) {
  var documentRef = doc || (typeof document !== "undefined" ? document : null);
  if (!button || !documentRef || button.getAttribute("data-hf-busy") === "1") {
    return false;
  }
  button.setAttribute("data-hf-busy", "1");
  var label = button.getAttribute("data-hf-busy-label") || "Working…";
  button.textContent = "";
  var spinner = documentRef.createElement("span");
  spinner.className = "spinner-border spinner-border-sm me-1";
  spinner.setAttribute("role", "status");
  spinner.setAttribute("aria-hidden", "true");
  button.appendChild(spinner);
  button.appendChild(documentRef.createTextNode(label));
  return true;
}

function wireBusyButtons(doc, options) {
  var opts = options || {};
  var documentRef = doc || (typeof document !== "undefined" ? document : null);
  if (!documentRef || typeof documentRef.addEventListener !== "function") {
    return;
  }
  var defer =
    opts.defer ||
    function (fn) {
      setTimeout(fn, 0);
    };
  documentRef.addEventListener("submit", function (event) {
    // Respect a cancelled confirm() on Delete.
    if (event.defaultPrevented) {
      return;
    }
    var button = event.submitter;
    if (!button || typeof button.getAttribute !== "function") {
      return;
    }
    if (!button.hasAttribute("data-hf-busy-label")) {
      return;
    }
    markButtonBusy(button, documentRef);
    var group =
      typeof button.closest === "function"
        ? button.closest(".model-actions")
        : null;
    var buttons = group ? group.querySelectorAll("button[type=submit]") : [button];
    // Disable after the browser has captured the submitter's name/value.
    defer(function () {
      var i;
      for (i = 0; i < buttons.length; i++) {
        buttons[i].disabled = true;
      }
    });
  });
}

if (typeof document !== "undefined" && document.addEventListener) {
  document.addEventListener("DOMContentLoaded", function () {
    startStatusPollerFromDom(document);
    wireBusyButtons(document);
    wireCreateModelModal(document);
    wireOpenModelModal(document);
    wireVerifyModal(document);
    showErrorFromQuery(document);
  });
}

if (typeof window !== "undefined") {
  window.statusPoller = statusPoller;
  window.startStatusPollerFromDom = startStatusPollerFromDom;
  window.wireCreateModelModal = wireCreateModelModal;
  window.showErrorModal = showErrorModal;
  window.formatErrorDetail = formatErrorDetail;
  window.showErrorFromQuery = showErrorFromQuery;
  window.wireOpenModelModal = wireOpenModelModal;
  window.wireVerifyModal = wireVerifyModal;
  window.modelPathUrl = modelPathUrl;
  window.wireBusyButtons = wireBusyButtons;
  window.markButtonBusy = markButtonBusy;
  // Back/forward cache can restore a page with a spinning, disabled button.
  if (typeof window.addEventListener === "function") {
    window.addEventListener("pageshow", function (event) {
      if (event.persisted && window.location) {
        window.location.reload();
      }
    });
  }
}
