/* First-party JS for hf-pull. Do not add third-party libraries except Bootstrap. */
"use strict";

/**
 * StatusPoller — polls backend status and refreshes model sizes, activity
 * labels, and file progress without making transfer decisions.
 *
 * Python status JSON (labels are pre-formatted text from the server):
 * {
 *   "models": [{ "repo_id": "org/m", "size_label": "115.342 GB downloading" }],
 *   "files":  [{ "path": "a.bin", "progress_label": "12.5 %" }]
 * }
 *
 * Stable DOM targets (text only — never HTML injection):
 *   [data-hf-size][data-repo-id]       — model list Size column
 *   [data-hf-progress][data-file-path] — detail Progress column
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

    var files = payload.files || [];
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

if (typeof document !== "undefined" && document.addEventListener) {
  document.addEventListener("DOMContentLoaded", function () {
    startStatusPollerFromDom(document);
    wireCreateModelModal(document);
  });
}

if (typeof window !== "undefined") {
  window.statusPoller = statusPoller;
  window.startStatusPollerFromDom = startStatusPollerFromDom;
  window.wireCreateModelModal = wireCreateModelModal;
}
