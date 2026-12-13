// The MOC 5.0 engine in a Web Worker: Pyodide runs the same Python modules the
// lab server runs, so the sizes match the engine.  The first run downloads
// Pyodide (about 10 MB); later runs reuse it.
//
// One method (Part 68): the engine tries MOC's own containers only, so a run
// has one answer.  Stop ends the worker, so a search in progress dies with it
// and nothing half-written reaches the page.
const PYODIDE = "https://cdn.jsdelivr.net/pyodide/v0.26.4/full/";
let booting = null;

async function boot() {
  importScripts(PYODIDE + "pyodide.js");
  const py = await loadPyodide({ indexURL: PYODIDE });
  // lzma is unvendored from the stdlib and moc5_rc imports it.  The brotli
  // package is not loaded: the engine never builds a mode-5 container, and
  // its own containers decode without it.
  await py.loadPackage(["lzma"]);
  py.FS.mkdirTree("/moc5");
  for (const name of ["moc5_rc.py", "moc5_volume.py", "moc5_tab.py", "engine.py"]) {
    const response = await fetch("py/" + name);
    if (!response.ok) throw new Error("cannot load py/" + name);
    py.FS.writeFile("/moc5/" + name, await response.text());
  }
  py.runPython("import sys\nsys.path.insert(0, '/moc5')\nimport engine");
  return py;
}

// A probe asks for the plan, not the answer: one candidate over every byte,
// no container to save (Part 70).
onmessage = async (event) => {
  const { id, bytes, fast, probe } = event.data;
  try {
    if (!booting) booting = boot();
    const py = await booting;
    py.FS.writeFile("/moc5/in.bin", new Uint8Array(bytes));
    if (probe) {
      const meta = JSON.parse(py.runPython("engine.probe_file('/moc5/in.bin')"));
      postMessage({ id, meta });
      return;
    }
    const meta = JSON.parse(py.runPython(
      "engine.search_file('/moc5/in.bin', '/moc5/out.moc5', " +
      (fast ? "True" : "False") + ")"));
    const blob = py.FS.readFile("/moc5/out.moc5");
    postMessage({ id, meta, blob }, [blob.buffer]);
  } catch (error) {
    const text = String((error && error.message) || error);
    const lines = text.split("\n").filter(Boolean);
    postMessage({ id, error: lines[lines.length - 1] || text });
  }
};
