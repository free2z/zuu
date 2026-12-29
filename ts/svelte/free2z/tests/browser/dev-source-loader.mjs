// This module runs in the browser. Keep the wait and the import in the same
// document even if Vite reloads the page during dependency optimization.
import { waitForDevDefines } from "./dev-source-module.ts";

const specifier = new URL(import.meta.url).searchParams.get("specifier");
if (!specifier) throw new Error("Missing browser fixture module");
await waitForDevDefines();
export const source = await import(/* @vite-ignore */ specifier);
