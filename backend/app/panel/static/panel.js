// Panel bootstrap. A file rather than an inline <script> because the CSP forbids inline script —
// see `app.panel.middleware.content_security_policy`.
//
// `allowEval = false` disables HTMX's `hx-on:` attributes and `js:`/`javascript:` expression
// prefixes. They require CSP `'unsafe-eval'`, which the console does not grant, so without this
// they would fail at runtime in ways that look like HTMX bugs; turning them off makes the
// constraint explicit at the point someone would reach for them.
// Both scripts are `defer`red, so this runs after htmx.min.js and before DOMContentLoaded —
// i.e. before HTMX processes the document.
if (window.htmx) {
  window.htmx.config.allowEval = false;
  // Panel pages are full documents; HTMX should not try to restore a cached fragment over one.
  window.htmx.config.refreshOnHistoryMiss = true;
}

// --- Point image uploader ------------------------------------------------------------
//
// The console uploads an image the same way an API client does: ask this service for a
// presigned POST policy, then send the bytes **straight to object storage**. Nothing binary
// crosses the API, which is why `MAX_REQUEST_BYTES` can stay at 64 KiB.
//
// The uploaded key is parked in a hidden `new_image` input; the point itself is only written when
// the operator saves the form, and a key nobody submits is collected by the staging lifecycle
// rule. Configuration comes from `data-` attributes because the CSP forbids inline script.
(function () {
  function setup(input) {
    var status = document.querySelector("[data-upload-status]");
    var bucket = document.querySelector("[data-new-images]");
    var maxImages = parseInt(input.getAttribute("data-max-images"), 10);
    var uploadUrl = input.getAttribute("data-upload-url");
    var csrf = input.getAttribute("data-csrf");

    function say(message) {
      if (status) status.textContent = message;
    }

    function countImages() {
      var kept = document.querySelectorAll("input[name='keep_image']:checked").length;
      return kept + bucket.querySelectorAll("input[name='new_image']").length;
    }

    async function policyFor(file) {
      // Same-origin, so the CSRF token goes in the header the panel already uses for HTMX.
      var response = await fetch(uploadUrl, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
        body: JSON.stringify({ file_name: file.name }),
      });
      if (!response.ok) throw new Error("the console refused this file");
      return response.json();
    }

    async function upload(file) {
      var policy = await policyFor(file);
      var form = new FormData();
      Object.keys(policy.upload_fields).forEach(function (key) {
        form.append(key, policy.upload_fields[key]);
      });
      // The file part goes last: S3 ignores anything after it in the multipart body.
      form.append("file", file);
      var stored = await fetch(policy.upload_url, { method: "POST", body: form });
      // The policy pins the content type and caps the size, so a rejection here is S3 enforcing
      // them — report it rather than translating it.
      if (!stored.ok) throw new Error("object storage rejected this file");
      return policy.s3_key;
    }

    input.addEventListener("change", async function () {
      var files = Array.prototype.slice.call(input.files || []);
      input.value = "";
      for (var i = 0; i < files.length; i++) {
        if (countImages() >= maxImages) {
          say("A point carries at most " + maxImages + " images.");
          return;
        }
        say("Uploading " + files[i].name + "…");
        try {
          var key = await upload(files[i]);
          var hidden = document.createElement("input");
          hidden.type = "hidden";
          hidden.name = "new_image";
          hidden.value = key;
          bucket.appendChild(hidden);
          say(files[i].name + " uploaded — save the form to attach it.");
        } catch (error) {
          say("Upload failed: " + error.message);
          return;
        }
      }
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    var input = document.querySelector("[data-image-uploader]");
    if (input) setup(input);
  });
})();
