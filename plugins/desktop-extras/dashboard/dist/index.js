// The web dashboard gets no page from this plugin; the UI lives in Hermes Desktop.
// The manifest still needs an entry, and the routes it declares mount under the
// manifest's "name" (/api/plugins/desktop-extras/), so this stub registers that name.
(function () {
  if (window.__HERMES_PLUGINS__) {
    window.__HERMES_PLUGINS__.register("desktop-extras", function () { return null; });
  }
})();
