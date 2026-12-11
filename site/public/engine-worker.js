// The MOC 5.0 engine in a Web Worker: Pyodide runs the same Python modules the
// lab server runs, so the sizes match the engine.  The first run downloads
// Pyodide (about 10 MB) and the Brotli package; later runs reuse them.
//
// Two phases (Part 67): "cheap" answers at once and leaves the input in the
// worker's memory; "search" then runs on that same input and returns its own
// container, which the page keeps only when it is smaller.  Stop ends the
// worker, so the search dies with it and the cheap result stays on the page.
const PYODIDE = "https://cdn.jsdelivr.net/pyodide/v0.26.4/full/";
let booting = null;

async function boot() {
  importScripts(PYODIDE + "pyodide.js");
  const py = await loadPyodide({ indexURL: PYODIDE });
  // brotli is the container candidate; lzma is unvendored from the stdlib and
  // moc5_rc imports it.
  await py.loadPackage(["brotli", "lzma"]);
  py.FS.mkdirTree("/moc5");
  for (const name of ["moc5_rc.py", "moc5_volume.py", "moc5_tab.py", "engine.py"]) {
    const response = await fetch("py/" + name);
    if (!response.ok) throw new Error("cannot load py/" + name);
    py.FS.writeFile("/moc5/" + name, await response.text());
  }
  py.runPython("import sys\nsys.path.insert(0, '/moc5')\nimport engine");
  return py;
}

onmessage = async (event) => {
  const { id, bytes, fast, phase } = event.data;
  try {
    if (!booting) booting = boot();
    const py = await booting;
    let meta, blob;
    if (phase === "search") {
      // The cheap phase left the input in /moc5/in.bin, so it is not sent again.
      meta = JSON.parse(py.runPython(
        "engine.search_file('/moc5/in.bin', '/moc5/out.moc5', " +
        (fast ? "True" : "False") + ")"));
      blob = py.FS.readFile("/moc5/out.moc5");
    } else {
      py.FS.writeFile("/moc5/in.bin", new Uint8Array(bytes));
      meta = JSON.parse(py.runPython(
        "engine.cheap_file('/moc5/in.bin', '/moc5/cheap.moc5')"));
      blob = py.FS.readFile("/moc5/cheap.moc5");
    }
    postMessage({ id, meta, blob }, [blob.buffer]);
  } catch (error) {
    const text = String((error && error.message) || error);
    const lines = text.split("\n").filter(Boolean);
    postMessage({ id, error: lines[lines.length - 1] || text });
  }
};
