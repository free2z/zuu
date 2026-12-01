import { isTauri } from "@/lib/platform";

/** A link selects local wallet history; it never supplies transaction state,
 * attribution, a payment, or a destination. Unknown txids remain unknown.
 */
export function parseWalletHistoryLink(raw: string): string | null {
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    return null;
  }
  if (
    url.origin !== "https://free2z.com" ||
    url.username ||
    url.password ||
    url.pathname !== "/bridge/zuuli/" ||
    url.search
  )
    return null;
  const match = /^#history=(all|[0-9a-f]{64})$/.exec(url.hash);
  if (!match) return null;
  return match[1] === "all"
    ? "/wallet/history"
    : `/wallet/history?txid=${match[1]}`;
}
export async function listenForWalletHistoryLinks(
  navigate: (path: string) => void,
): Promise<() => void> {
  if (!isTauri()) return () => undefined;
  const { getCurrent, onOpenUrl } = await import(
    "@tauri-apps/plugin-deep-link"
  );
  // onOpenUrl forwards event.payload. The notify bootstrap shares that
  // callback table and delivers null. A string is iterable, so only a real
  // URL array may be walked. Anything else is ignored, not a transaction.
  const process = (urls: unknown) => {
    if (!Array.isArray(urls)) return;
    for (const raw of urls) {
      if (typeof raw !== "string") continue;
      const path = parseWalletHistoryLink(raw);
      if (path) navigate(path);
    }
  };
  const stop = await onOpenUrl(process);
  try {
    process(await getCurrent());
    return stop;
  } catch (error) {
    stop();
    throw error;
  }
}
