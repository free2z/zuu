// This module runs in the browser. Keep the wait and the import in the same
// document even if Vite reloads the page during dependency optimization.
import { waitForDevDefines } from "./dev-source-module.ts";

const loader = new URL(import.meta.url);
const specifier = loader.searchParams.get("specifier");
if (!specifier) throw new Error("Missing browser fixture module");
// Vite appends ?import to relative dynamic imports. That creates a second
// instance of each store, disconnected from the hydrated application.
const target = new URL(specifier, loader);
if (target.origin !== loader.origin)
  throw new Error("Expected a local fixture");
await waitForDevDefines();
export const source = await import(/* @vite-ignore */ target.href);
