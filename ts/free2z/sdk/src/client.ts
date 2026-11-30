import { SdkError, delay, failure } from "./error.js";
import type {
  CallRecord,
  ChatOptions,
  ChatRequest,
  OperationOptions,
  PollOptions,
  Preflight,
  Purchase,
  PurchaseRequest,
  ReportReason,
  SignInOptions,
  Transport,
} from "./types.js";

/** Transport-neutral application facade. No implicit operation or payment keys. */
export class Client {
  constructor(readonly transport: Transport) {}
  /** Fetch for OpenAI-compatible SDKs, scoped to the configured AI gateway. */
  compatFetch(): typeof fetch {
    if (!this.transport.compatFetch) failure("unsupported_operation");
    return this.transport.compatFetch();
  }
  session() {
    return this.transport.session();
  }
  signIn(options?: SignInOptions) {
    return this.transport.signIn(options);
  }
  signOut() {
    return this.transport.signOut();
  }
  grant(signal?: AbortSignal) {
    return this.transport.grant(signal);
  }
  balance(signal?: AbortSignal) {
    return this.transport.balance(signal);
  }
  models(signal?: AbortSignal) {
    return this.transport.models(signal);
  }
  estimate(request: ChatRequest, signal?: AbortSignal) {
    return this.transport.estimate(request, signal);
  }
  /**
   * Estimate-then-strict-chat, the safe way: asks whether `request` would run
   * **now** with its full `max_output_tokens`, without a hold or a charge, and
   * turns the gateway's refusal into the recovery UX to show
   * (`needs_top_up`, `needs_budget`, `too_large`). Any other failure throws.
   *
   * `request.max_output_tokens_strict` must be `true` (and
   * `max_output_tokens` set): a non-strict estimate is priced differently and
   * can disagree with a strict call, so this refuses one with
   * `invalid_request` (`details.field: "max_output_tokens_strict"`). Send the
   * call with the same request: the estimate is for the UI, the flag is the
   * guarantee.
   */
  async preflight(
    request: ChatRequest,
    signal?: AbortSignal,
  ): Promise<Preflight> {
    if (
      request.max_output_tokens_strict !== true ||
      request.max_output_tokens === undefined
    )
      throw new SdkError("invalid_request", {
        details: {
          field:
            request.max_output_tokens === undefined
              ? "max_output_tokens"
              : "max_output_tokens_strict",
          reason: "required",
        },
      });
    try {
      return { kind: "ready", estimate: await this.estimate(request, signal) };
    } catch (error) {
      if (!(error instanceof SdkError)) throw error;
      const details = (
        error.details && typeof error.details === "object" ? error.details : {}
      ) as { [key: string]: unknown };
      // Present members only: an older server or native plugin may omit them.
      const big = (key: string, name: string) =>
        typeof details[key] === "bigint" ? { [name]: details[key] } : {};
      switch (error.code) {
        case "insufficient_balance":
          return {
            kind: "needs_top_up",
            error,
            ...big("required_2z", "required2z"),
            ...big("available_milli_2z", "availableMilli2z"),
          };
        case "cap_exceeded": {
          const resets = details.resets_at;
          return {
            kind: "needs_budget",
            error,
            ...big("required_2z", "required2z"),
            ...big("cap_remaining_milli_2z", "capRemainingMilli2z"),
            ...(typeof resets === "string" || resets === null
              ? { resetsAt: resets }
              : {}),
          };
        }
        case "context_length_exceeded":
          return { kind: "too_large", error };
        case "invalid_request":
          // Only the strict ceiling refusal: `field: max_output_tokens` is
          // also `out_of_range` (0), a malformed request, not a large one.
          if (
            details.field === "max_output_tokens" &&
            details.reason === "max_output_tokens_strict"
          )
            return { kind: "too_large", error };
          throw error;
        default:
          throw error;
      }
    }
  }
  /**
   * @deprecated Since 0.4.0: apps don't sell 2Z. Link users to Free2Z billing
   * with {@link billingUrl} / {@link openBilling}, or "Manage Free2Z account"
   * in store builds. Kept working for apps built on 0.3.0; it needs the
   * `purchase:create` scope, which `DEFAULT_SCOPES` no longer requests. Card
   * only: Zcash is paid on Free2Z's billing page, never through this API.
   */
  createPurchase(request: PurchaseRequest, options: OperationOptions) {
    return this.transport.createPurchase(request, options);
  }
  /** @deprecated Since 0.4.0: apps don't sell 2Z; see {@link billingUrl}. */
  purchase(id: string, signal?: AbortSignal) {
    return this.transport.purchase(id, signal);
  }
  /** @deprecated Since 0.4.0: apps don't sell 2Z; see {@link openBilling}. */
  openCheckout(id: string) {
    return this.transport.openCheckout(id);
  }
  /**
   * `{web origin}/account/apps?client_id=<this app>`: where the user manages
   * this app's access and budget, and their Free2Z account and balance.
   * Account management, not a checkout: label it "Manage Free2Z account",
   * with no purchase wording. `unsupported_operation` from a transport or
   * native bridge without the method; a Rust plugin without the command
   * rejects with its native error instead.
   */
  async manageAccountUrl(): Promise<string> {
    if (!this.transport.manageAccountUrl) failure("unsupported_operation");
    return this.transport.manageAccountUrl();
  }
  /** Opens {@link manageAccountUrl} in the system browser, never a webview. */
  async openManageAccount(): Promise<void> {
    if (!this.transport.openManageAccount) failure("unsupported_operation");
    return this.transport.openManageAccount();
  }
  /**
   * `{web origin}/buy-2z?client_id=<this app>`: the user's Free2Z billing
   * page, where they get 2Z — Zcash first, card second. Apps don't sell 2Z;
   * this is the "get 2Z" link for `insufficient_balance`, `account_in_debt`
   * and `needs_top_up`. There is no return redirect: re-read `balance()`
   * when the app returns to the foreground.
   *
   * Opt-in, and not for every build: web apps, directly downloaded desktop
   * apps and Apple-US-storefront builds may show it. A Google Play build, or
   * an iOS build outside the US storefront, must not link to payment: show
   * {@link openManageAccount} ("Manage Free2Z account") instead. Under a
   * native plugin it also needs the explicit `f2z:allow-billing-url`
   * permission. `unsupported_operation` from a transport or native bridge
   * without the method.
   */
  async billingUrl(): Promise<string> {
    if (!this.transport.billingUrl) failure("unsupported_operation");
    return this.transport.billingUrl();
  }
  /**
   * Opens {@link billingUrl} in the system browser, never a webview. Under a
   * native plugin it needs the explicit `f2z:allow-open-billing` permission,
   * which a store build that must not link to payment never grants.
   */
  async openBilling(): Promise<void> {
    if (!this.transport.openBilling) failure("unsupported_operation");
    return this.transport.openBilling();
  }
  /** `{web origin}/account/delete`: where the user deletes their Free2Z account. */
  async deleteAccountUrl(): Promise<string> {
    if (!this.transport.deleteAccountUrl) failure("unsupported_operation");
    return this.transport.deleteAccountUrl();
  }
  /**
   * Opens {@link deleteAccountUrl} in the system browser: the in-app account
   * deletion path the App Store and Google Play require.
   */
  async openDeleteAccount(): Promise<void> {
    if (!this.transport.openDeleteAccount) failure("unsupported_operation");
    return this.transport.openDeleteAccount();
  }
  chat(request: ChatRequest, options: ChatOptions) {
    return this.transport.chat(request, options);
  }
  call(id: string, signal?: AbortSignal) {
    return this.transport.call(id, signal);
  }
  /**
   * Report a call's AI output (`POST /api/sdk/v1/calls/{id}/report`): one
   * tap on the output, preset reasons, never leaving the app. Free2Z keeps
   * the call id, reason and `detail` — never the AI content; the app's
   * developer (`GET /api/oauth/apps/{app_id}/reports/`) and Free2Z moderation see it, and
   * `unsafe` alerts Free2Z staff. Reporting the same call again replaces the
   * reason and returns the same `report_id`.
   *
   * `detail` is optional: 1–200 characters, one line. Prefer an app-defined
   * preset (`"wrong_grade"`); apps that children may use should not offer a
   * free-text box, and a child-directed app (`FetchConfig.childDirected`, or
   * the Rust `Config::child_directed` under a native plugin) sends none. A
   * bad argument throws `invalid_request`
   * (`details.field`) before anything is sent; a call this user and app did
   * not make is the server's 404.
   */
  reportCall(
    callId: string,
    reason: ReportReason,
    detail?: string,
    signal?: AbortSignal,
  ) {
    if (!this.transport.reportCall) failure("unsupported_operation");
    return this.transport.reportCall(callId, reason, detail, signal);
  }
  /**
   * Returns the last observed intent at the deadline, including pending/paid.
   * @deprecated Since 0.4.0: apps don't sell 2Z; see {@link billingUrl}.
   */
  waitForPurchase(id: string, options?: PollOptions): Promise<Purchase> {
    return this.#poll(
      (signal) => this.purchase(id, signal),
      // Unknown and reversible states are not evidence of finality. The
      // deadline still bounds polling if a newer status never resolves.
      (intent) =>
        ["credited", "failed", "expired", "refunded", "clawed_back"].includes(
          intent.status,
        ),
      options,
    );
  }
  /** Only charge.state identifies a final amount. A deadline may return pending. */
  waitForCall(id: string, options?: PollOptions): Promise<CallRecord> {
    return this.#poll(
      (signal) => this.call(id, signal),
      (record) => record.charge.state !== "pending",
      options,
    );
  }
  async #poll<T>(
    read: (signal?: AbortSignal) => Promise<T>,
    terminal: (value: T) => boolean,
    options: PollOptions = {},
  ): Promise<T> {
    const timeout = options.timeoutMs ?? 120_000;
    if (!Number.isSafeInteger(timeout) || timeout < 0 || timeout > 86_400_000)
      failure("invalid_request");
    const end = performance.now() + timeout;
    let last: T | undefined,
      attempt = 0;
    for (;;) {
      let hint = 0;
      try {
        last = await read(options.signal);
        if (terminal(last)) return last;
      } catch (error) {
        if (
          !(error instanceof SdkError) ||
          last === undefined ||
          !["transport", "rate_limited", "unavailable"].includes(error.code)
        )
          throw error;
        hint = (error.retryAfterSeconds ?? 0) * 1000;
      }
      const pause = Math.max(
        hint,
        Math.min(2000 * 2 ** Math.min(attempt++, 3), 15000),
      );
      if (performance.now() + pause > end) {
        if (last === undefined) failure("timeout");
        return last;
      }
      await delay(pause, options.signal);
    }
  }
}
