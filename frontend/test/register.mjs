import { register } from "node:module";

// import.meta.url is already a file:// URL — do not re-wrap it with
// pathToFileURL (that expects a filesystem path, not a URL, and silently
// produces a garbled combined path on Windows).
register("./jsx-loader.mjs", import.meta.url);
