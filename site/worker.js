// Omni's Core: static pages only.  The codec runs in the visitor's browser, so
// the Worker just hands the assets back.
export default {
  async fetch(request, env) {
    return env.ASSETS.fetch(request);
  }
};
