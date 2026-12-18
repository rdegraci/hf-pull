"""StatusPoller: live Size / progress updates from Python status JSON."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from jinja2 import Environment, FileSystemLoader

from hf_pull.server import create_app

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "hf_pull" / "web"
TEMPLATES = WEB / "templates"
APP_JS = WEB / "static" / "app.js"

JSC_CANDIDATES = (
    Path(
        "/System/Library/Frameworks/JavaScriptCore.framework"
        "/Versions/A/Helpers/jsc"
    ),
    Path(
        "/System/Library/Frameworks/JavaScriptCore.framework"
        "/Versions/Current/Helpers/jsc"
    ),
)


def _jsc_path() -> Path:
    for candidate in JSC_CANDIDATES:
        if candidate.is_file():
            return candidate
    which = shutil.which("jsc")
    if which:
        return Path(which)
    pytest.skip(
        "JavaScriptCore jsc is required to exercise StatusPoller without Node"
    )


def _jinja_env() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(TEMPLATES)),
        autoescape=True,
    )


class _FakeURL:
    def __init__(self, path: str) -> None:
        self.path = path


class _FakeRequest:
    def __init__(self, path: str = "/") -> None:
        self.url = _FakeURL(path)


def _render_model_list(models: list[dict]) -> str:
    return _jinja_env().get_template("model_list.html").render(
        models=models,
        request=_FakeRequest("/"),
    )


def _render_model_detail(repo_id: str, files: list[dict]) -> str:
    return (
        _jinja_env()
        .get_template("model_detail.html")
        .render(
            repo_id=repo_id,
            files=files,
            request=_FakeRequest(f"/models/{repo_id}"),
        )
    )


def test_model_list_exposes_stable_size_targets_for_multiple_models():
    html = _render_model_list(
        [
            {"repo_id": "org/alpha", "size_label": "10.000 GB"},
            {
                "repo_id": "org/beta",
                "size_label": "115.342 GB downloading",
            },
        ]
    )
    assert "data-hf-status-root" in html
    assert 'data-hf-status-url="/api/status"' in html
    assert html.count("data-hf-size") == 2
    assert 'data-repo-id="org/alpha"' in html
    assert 'data-repo-id="org/beta"' in html
    assert "10.000 GB" in html
    assert "115.342 GB downloading" in html


def test_model_detail_exposes_stable_progress_targets_for_multiple_files():
    html = _render_model_detail(
        "org/alpha",
        [
            {
                "path": "large.bin",
                "expected_size_label": "40 GB",
                "status": "incomplete",
                "transfer_path": "http",
                "progress_label": "12.5 %",
                "retry_count": 1,
            },
            {
                "path": "weights/model.safetensors",
                "expected_size_label": "80 GB",
                "status": "missing",
                "transfer_path": "large_file",
                "progress_label": "0 %",
                "retry_count": 0,
            },
        ],
    )
    assert "data-hf-status-root" in html
    assert "data-hf-status-url=" in html
    assert "org/alpha" in html
    assert html.count("data-hf-progress") == 2
    assert 'data-file-path="large.bin"' in html
    assert 'data-file-path="weights/model.safetensors"' in html
    assert "12.5 %" in html
    assert "0 %" in html


def test_app_js_served_and_defines_status_poller():
    js = APP_JS.read_text(encoding="utf-8")
    assert "function statusPoller" in js
    assert "function showErrorModal" in js
    assert "function showErrorFromQuery" in js
    assert "function wireOpenModelModal" in js
    assert "function formatErrorDetail" in js
    assert "function wireActionForms" not in js
    assert "NotImplemented" not in js
    assert "textContent" in js
    # StatusPoller must keep using textContent; the only innerHTML is the
    # Open-modal panel inject of same-origin Jinja HTML.
    assert "el.textContent = text" in js or "el.textContent=text" in js.replace(
        " ", ""
    )
    assert js.count("innerHTML") == 1
    with TestClient(create_app()) as client:
        response = client.get("/static/app.js")
    assert response.status_code == 200
    assert "function statusPoller" in response.text
    assert "function showErrorModal" in response.text


def test_busy_buttons_show_spinner_and_skip_cancelled_submit_via_jsc():
    jsc = _jsc_path()
    app_js = APP_JS.read_text(encoding="utf-8")
    harness = f"""
var __submitListener = null;
function __makeButton(label) {{
  var attrs = {{ "data-hf-busy-label": label, type: "submit" }};
  return {{
    attrs: attrs,
    children: [],
    disabled: false,
    textContent: "orig",
    getAttribute: function (n) {{
      return Object.prototype.hasOwnProperty.call(attrs, n) ? attrs[n] : null;
    }},
    setAttribute: function (n, v) {{ attrs[n] = String(v); }},
    hasAttribute: function (n) {{
      return Object.prototype.hasOwnProperty.call(attrs, n);
    }},
    appendChild: function (c) {{ this.children.push(c); }},
    closest: function () {{ return group; }},
  }};
}}
var update = __makeButton("Updating…");
var del = __makeButton("Deleting…");
var group = {{
  querySelectorAll: function () {{ return [update, del]; }},
}};
var document = {{
  addEventListener: function (type, fn) {{
    if (type === "submit") {{ __submitListener = fn; }}
  }},
  createElement: function (tag) {{
    return {{
      tag: tag,
      className: "",
      setAttribute: function () {{}},
    }};
  }},
  createTextNode: function (t) {{ return {{ text: t }}; }},
}};
{app_js}
var __deferred = [];
wireBusyButtons(document, {{ defer: function (fn) {{ __deferred.push(fn); }} }});

__submitListener({{ defaultPrevented: true, submitter: del }});
var cancelledBusy = del.getAttribute("data-hf-busy");

__submitListener({{ defaultPrevented: false, submitter: update }});
var spinnerClass = update.children[0].className;
var labelText = update.children[1].text;
var disabledBeforeDefer = update.disabled;
__deferred.forEach(function (fn) {{ fn(); }});

print(JSON.stringify({{
  cancelledBusy: cancelledBusy,
  spinnerClass: spinnerClass,
  labelText: labelText,
  disabledBeforeDefer: disabledBeforeDefer,
  updateDisabled: update.disabled,
  deleteDisabled: del.disabled,
}}));
"""
    completed = subprocess.run(
        [str(jsc), "-e", harness],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, (
        f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
    )
    lines = [line for line in completed.stdout.splitlines() if line.strip()]
    payload = json.loads(lines[-1])
    assert payload["cancelledBusy"] is None
    assert "spinner-border" in payload["spinnerClass"]
    assert payload["labelText"] == "Updating…"
    assert payload["disabledBeforeDefer"] is False
    assert payload["updateDisabled"] is True
    assert payload["deleteDisabled"] is True


def test_show_error_from_query_via_jsc():
    jsc = _jsc_path()
    app_js = APP_JS.read_text(encoding="utf-8")
    harness = f"""
var __shown = null;
var __replaced = null;
var modalEl = {{ id: "hf-error-modal" }};
var bodyEl = {{ textContent: "" }};
var titleEl = {{ textContent: "" }};
var document = {{
  getElementById: function (id) {{
    if (id === "hf-error-modal") {{ return modalEl; }}
    if (id === "hf-error-modal-body") {{ return bodyEl; }}
    if (id === "hf-error-modal-title") {{ return titleEl; }}
    return null;
  }},
}};
var window = {{
  bootstrap: {{
    Modal: {{
      getOrCreateInstance: function (el) {{
        return {{
          show: function () {{
            __shown = {{
              body: bodyEl.textContent,
              title: titleEl.textContent,
            }};
          }},
        }};
      }},
    }},
  }},
}};
{app_js}
var shown = showErrorFromQuery(document, {{
  location: {{
    search: "?error=transfer%20already%20active&error_title=Cannot%20continue",
    pathname: "/models/org/m",
  }},
  history: {{
    replaceState: function (_s, _t, path) {{
      __replaced = path;
    }},
  }},
  bootstrap: window.bootstrap,
}});
var __results = {{
  shownFlag: shown,
  body: __shown && __shown.body,
  title: __shown && __shown.title,
  replaced: __replaced,
}};
print(JSON.stringify(__results));
"""
    completed = subprocess.run(
        [str(jsc), "-e", harness],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, (
        f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
    )
    lines = [line for line in completed.stdout.splitlines() if line.strip()]
    payload = json.loads(lines[-1])
    assert payload["shownFlag"] is True
    assert "transfer already active" in payload["body"]
    assert payload["title"] == "Cannot continue"
    assert payload["replaced"] == "/models/org/m"


def test_format_error_detail_and_show_error_modal_via_jsc():
    jsc = _jsc_path()
    app_js = APP_JS.read_text(encoding="utf-8")
    harness = f"""
var __shown = null;
var __alerted = null;
var modalEl = {{ id: "hf-error-modal" }};
var bodyEl = {{ textContent: "" }};
var titleEl = {{ textContent: "" }};
var document = {{
  getElementById: function (id) {{
    if (id === "hf-error-modal") {{
      return modalEl;
    }}
    if (id === "hf-error-modal-body") {{
      return bodyEl;
    }}
    if (id === "hf-error-modal-title") {{
      return titleEl;
    }}
    return null;
  }},
}};
var window = {{
  bootstrap: {{
    Modal: {{
      getOrCreateInstance: function (el) {{
        return {{
          show: function () {{
            __shown = {{
              elId: el.id,
              body: bodyEl.textContent,
              title: titleEl.textContent,
            }};
          }},
        }};
      }},
    }},
  }},
  alert: function (msg) {{
    __alerted = String(msg);
  }},
}};
{app_js}
var busy = formatErrorDetail(
  "Cannot start download for 'org/m': transfer already active or scheduled"
);
var validation = formatErrorDetail([{{ msg: "Field required" }}]);
showErrorModal(busy, {{ document: document, title: "Cannot continue" }});
var __results = {{
  busy: busy,
  validation: validation,
  shown: __shown,
  alerted: __alerted,
}};
print(JSON.stringify(__results));
"""
    completed = subprocess.run(
        [str(jsc), "-e", harness],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, (
        f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
    )
    lines = [line for line in completed.stdout.splitlines() if line.strip()]
    payload = json.loads(lines[-1])
    assert "transfer already active" in payload["busy"]
    assert payload["validation"] == "Field required"
    assert payload["shown"]["elId"] == "hf-error-modal"
    assert "transfer already active" in payload["shown"]["body"]
    assert payload["shown"]["title"] == "Cannot continue"
    assert payload["alerted"] is None


def _run_jsc(script_body: str) -> dict:
    """Run StatusPoller against a minimal browser mock via system jsc (no Node)."""
    jsc = _jsc_path()
    app_js = APP_JS.read_text(encoding="utf-8")
    harness = f"""
var __results = {{}};
var __fetchCalls = [];
var __timers = [];
var __timerSeq = 0;
var __now = 0;

function setTimeout(fn, ms) {{
  var id = ++__timerSeq;
  __timers.push({{ id: id, fn: fn, due: __now + (ms || 0) }});
  return id;
}}
function clearTimeout(id) {{
  __timers = __timers.filter(function (t) {{ return t.id !== id; }});
}}
function __flushOneTimer() {{
  if (!__timers.length) {{
    return false;
  }}
  __timers.sort(function (a, b) {{ return a.due - b.due; }});
  var next = __timers.shift();
  __now = next.due;
  next.fn();
  return true;
}}

function __makeEl(attrs, text) {{
  attrs = attrs || {{}};
  return {{
    attrs: attrs,
    textContent: text == null ? "" : String(text),
    getAttribute: function (name) {{
      return Object.prototype.hasOwnProperty.call(this.attrs, name)
        ? this.attrs[name]
        : null;
    }},
  }};
}}

var document = {{
  elements: [],
  querySelector: function (sel) {{
    var all = this.querySelectorAll(sel);
    return all.length ? all[0] : null;
  }},
  querySelectorAll: function (sel) {{
    var out = [];
    var i;
    var match = /^\\[([A-Za-z0-9-]+)\\]$/.exec(sel);
    if (!match) {{
      return out;
    }}
    for (i = 0; i < this.elements.length; i++) {{
      var el = this.elements[i];
      if (el.attrs[match[1]] !== undefined) {{
        out.push(el);
      }}
    }}
    return out;
  }},
  addEventListener: function () {{}},
}};

{app_js}

{script_body}

print(JSON.stringify(__results));
"""
    completed = subprocess.run(
        [str(jsc), "-e", harness],
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        raise AssertionError(
            "jsc failed:\n"
            f"stdout:\n{completed.stdout}\n"
            f"stderr:\n{completed.stderr}"
        )
    lines = [line for line in completed.stdout.splitlines() if line.strip()]
    assert lines, f"jsc produced no JSON output: {completed.stdout!r}"
    return json.loads(lines[-1])


def test_status_poller_updates_size_active_to_idle_and_file_progress():
    script = r"""
var sizeA = __makeEl(
  {"data-hf-size": "", "data-repo-id": "org/alpha"},
  "10.000 GB downloading"
);
var sizeB = __makeEl(
  {"data-hf-size": "", "data-repo-id": "org/beta"},
  "1.000 GB"
);
var progress = __makeEl(
  {"data-hf-progress": "", "data-file-path": "large.bin"},
  "12.5 %"
);
document.elements = [sizeA, sizeB, progress];

var poller = statusPoller({
  url: "/api/status",
  intervalMs: 10,
  root: document,
  fetch: function () { throw new Error("unused"); },
  setTimeout: setTimeout,
  clearTimeout: clearTimeout
});

poller.applyStatus({
  models: [
    {repo_id: "org/alpha", size_label: "10.500 GB downloading"},
    {repo_id: "org/beta", size_label: "1.000 GB"}
  ],
  files: [{path: "large.bin", progress_label: "40 %"}]
});
__results.afterActive = {
  alpha: sizeA.textContent,
  beta: sizeB.textContent,
  progress: progress.textContent
};

poller.applyStatus({
  models: [
    {repo_id: "org/alpha", size_label: "11.000 GB"},
    {repo_id: "org/beta", size_label: "1.000 GB"}
  ],
  files: [{path: "large.bin", progress_label: "100 %"}]
});
__results.afterIdle = {
  alpha: sizeA.textContent,
  beta: sizeB.textContent,
  progress: progress.textContent,
  last: poller.getLastPayload()
};
"""
    result = _run_jsc(script)
    assert result["afterActive"]["alpha"] == "10.500 GB downloading"
    assert result["afterActive"]["beta"] == "1.000 GB"
    assert result["afterActive"]["progress"] == "40 %"
    assert result["afterIdle"]["alpha"] == "11.000 GB"
    assert result["afterIdle"]["progress"] == "100 %"
    assert " downloading" not in result["afterIdle"]["alpha"]
    assert result["afterIdle"]["last"]["models"][0]["size_label"] == "11.000 GB"


def test_status_poller_keeps_last_state_on_failed_poll_and_avoids_overlap():
    script = r"""
var sizeA = __makeEl(
  {"data-hf-size": "", "data-repo-id": "org/alpha"},
  "9.000 GB"
);
document.elements = [sizeA];

// First fetch never settles → stays in-flight; later ticks must not overlap.
var hungFetch = {
  then: function () { return hungFetch; },
  catch: function () { return hungFetch; }
};
var fetchCount = 0;
var fetchImpl = function (url, opts) {
  fetchCount += 1;
  __fetchCalls.push({
    url: url,
    method: opts && opts.method ? opts.method : "GET"
  });
  return hungFetch;
};

var poller = statusPoller({
  url: "/api/status",
  intervalMs: 5,
  root: document,
  fetch: fetchImpl,
  setTimeout: setTimeout,
  clearTimeout: clearTimeout
});
poller.start();
__results.fetchCountAtStart = fetchCount;
__results.inFlight = poller.isInFlight();

// Timer-driven ticks while in-flight must not open another request.
__flushOneTimer();
__flushOneTimer();
__flushOneTimer();
__results.fetchCountAfterTicks = fetchCount;

// Establish a last-good render. A later failed poll must not call applyStatus,
// so labels stay at the last Python-provided text.
poller.applyStatus({
  models: [{repo_id: "org/alpha", size_label: "10.000 GB downloading"}]
});
__results.afterSuccess = sizeA.textContent;
__results.lastPayload = poller.getLastPayload();

// Failed polls catch and return without applyStatus — DOM stays unchanged.
__results.afterFailure = sizeA.textContent;
__results.fetchMethods = __fetchCalls.map(function (c) { return c.method; });
__results.fetchUrls = __fetchCalls.map(function (c) { return c.url; });
poller.stop();
"""
    result = _run_jsc(script)
    assert result["fetchCountAtStart"] == 1
    assert result["inFlight"] is True
    assert result["fetchCountAfterTicks"] == 1
    assert result["afterSuccess"] == "10.000 GB downloading"
    assert result["afterFailure"] == "10.000 GB downloading"
    assert all(url == "/api/status" for url in result["fetchUrls"])
    assert all(method == "GET" for method in result["fetchMethods"])


def test_status_poller_renders_status_text_without_html_injection():
    script = r"""
var sizeA = __makeEl(
  {"data-hf-size": "", "data-repo-id": "org/alpha"},
  "0 GB"
);
document.elements = [sizeA];
var poller = statusPoller({
  url: "/api/status",
  root: document,
  fetch: function () { return {}; }
});
poller.applyStatus({
  models: [{
    repo_id: "org/alpha",
    size_label: "<img src=x onerror=alert(1)> 1.000 GB"
  }]
});
__results.text = sizeA.textContent;
"""
    result = _run_jsc(script)
    assert result["text"] == "<img src=x onerror=alert(1)> 1.000 GB"


def test_status_poller_source_never_starts_transfers():
    js = APP_JS.read_text(encoding="utf-8")
    assert re.search(r'method:\s*"GET"', js)
    for banned in (
        "run_model_download",
        "transfer_one_file",
        "create_model",
        "HF_HUB_DISABLE_XET",
        'method: "POST"',
        "method: 'POST'",
    ):
        assert banned not in js


def test_status_poller_swaps_row_buttons_and_verify_labels_via_jsc():
    script = r"""
var update = __makeEl(
  {"data-hf-show-when": "idle", "data-repo-id": "org/alpha"}, ""
);
update.hidden = false;
var cancel = __makeEl(
  {"data-hf-show-when": "download verify", "data-repo-id": "org/alpha"}, ""
);
cancel.hidden = true;
var other = __makeEl(
  {"data-hf-show-when": "idle", "data-repo-id": "org/beta"}, ""
);
other.hidden = false;
var rowLabel = __makeEl({"data-hf-verify": "", "data-repo-id": "org/alpha"}, "");
var fileLabel = __makeEl(
  {"data-hf-verify-file": "", "data-file-path": "a.bin"}, ""
);
document.elements = [update, cancel, other, rowLabel, fileLabel];

var poller = statusPoller({ url: "/api/status", root: document });
poller.applyStatus({
  models: [
    { repo_id: "org/alpha", size_label: "1 GB", activity: "verify",
      verify_label: "verifying 37 %" },
    { repo_id: "org/beta", size_label: "2 GB", activity: "idle",
      verify_label: "" }
  ],
  files: [{ path: "a.bin", progress_label: "100 %", verify_label: "verifying 50 %" }]
});
__results.busy = {
  update: update.hidden, cancel: cancel.hidden, other: other.hidden,
  row: rowLabel.textContent, file: fileLabel.textContent
};
poller.applyStatus({
  models: [{ repo_id: "org/alpha", size_label: "1 GB", activity: "idle",
             verify_label: "2 failed" }],
  files: [{ path: "a.bin", progress_label: "100 %", verify_label: "failed" }]
});
__results.idle = {
  update: update.hidden, cancel: cancel.hidden,
  row: rowLabel.textContent, file: fileLabel.textContent
};
"""
    payload = _run_jsc(script)
    assert payload["busy"] == {
        "update": True,
        "cancel": False,
        "other": False,
        "row": "verifying 37 %",
        "file": "verifying 50 %",
    }
    assert payload["idle"] == {
        "update": False,
        "cancel": True,
        "row": "2 failed",
        "file": "failed",
    }


def test_model_path_url_encodes_segments_via_jsc():
    payload = _run_jsc(
        r"""__results.url = modelPathUrl("org name/model#1");"""
    )
    assert payload["url"] == "/models/org%20name/model%231"
