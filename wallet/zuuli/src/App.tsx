import { diagnostics } from "@/lib/diagnostics";
import { translate } from "@/i18n/translate";
import { localizedError } from "@/i18n/errors";
import { MESSAGE_KEYS } from "@/i18n/messages";
import { lazy, Suspense, useEffect, useRef } from "react";
import {
  createBrowserRouter,
  Navigate,
  Routes,
  Route,
  useLocation,
  useNavigate,
} from "react-router";
// The DOM entry injects react-dom flushSync. The main entry's RouterProvider does not.
import { RouterProvider } from "react-router/dom";
import { toast } from "sonner";
import { TooltipProvider } from "@/components/ui/tooltip";
import { Toaster } from "@/components/ui/sonner";
import { AppShell } from "@/components/layout/AppShell";
import { NotFound } from "@/components/common/NotFound";
import { RouteFallback } from "@/components/common/RouteFallback";
import { useSession } from "@/store/session";
import { useWallet } from "@/store/wallet";
import { auth, tuzi } from "@/lib/api/free2z";
import { setToken } from "@/lib/api/http";
import { APP_ROUTES } from "@/lib/routes";
import { useAttemptLease } from "@/hooks/useAttemptLease";
import {
  assertOAuthResultCurrent,
  recoverMobileOAuth,
} from "@/lib/oauth/transport";
import {
  clearPendingSocialLoginDestination,
  consumePendingSocialLoginDestination,
} from "@/lib/auth/login-destination";
import {
  listenForCheckoutReturns,
  recoverCheckoutReturn,
} from "@/lib/checkout/native-return";

import { listenForWalletHistoryLinks } from "@/lib/wallet/history-link";
import { installNetworkLifecycle } from "@/lib/network";

import AuthFeature from "@/features/auth";

// ZUULI is the wallet authority (#904): the only routes it mounts are the ones
// whose content it authors itself. Wallet, Home and About stay code-split so
// the login/critical-path entry chunk carries nothing but the login screen;
// AuthFeature, the AppShell layout and the router stay eager so /login renders
// instantly inside the same viewport-bound chrome as every other route.
const HomeFeature = lazy(() => import("@/features/home"));
const WalletFeature = lazy(() => import("@/features/wallet"));
const AboutFeature = lazy(() => import("@/features/about"));

/** Keep old links/bookmarks working while funding now lives inside Wallet. */
function LegacyBuyRedirect() {
  const { search, hash } = useLocation();
  return <Navigate replace to={`/wallet/fund${search}${hash}`} />;
}

/** Finish a mobile OAuth callback that cold-started or resumed the app. */
function MobileOAuthRecovery() {
  const navigate = useNavigate();
  const setUser = useSession((state) => state.setUser);
  const sessionLoading = useSession((state) => state.loading);
  const started = useRef(false);
  const attempt = useAttemptLease();

  useEffect(() => {
    // The pending record is bound to the Knox session that initiated it.
    // Wait until bootstrap has validated/cleared that token before recovery.
    if (sessionLoading) return;
    // React StrictMode deliberately reruns effects in development. The native
    // state is one-shot too, but this guard avoids two backend exchanges.
    if (started.current) return;
    started.current = true;
    const isCurrent = attempt.begin();
    void recoverMobileOAuth()
      .then(async (capture) => {
        if (!isCurrent() || !capture) return;
        const result = await auth.completeSocialOAuth(capture);
        if (!isCurrent()) return;
        assertOAuthResultCurrent(result.sessionGeneration);
        if (result.status === "authenticated") {
          setToken(result.session.token);
          setUser(result.session.user);
        } else {
          setUser(result.user);
        }
        toast.success(
          capture.associate
            ? translate(MESSAGE_KEYS.appAccountLinked)
            : translate(MESSAGE_KEYS.appWelcomeToZUULI),
          {
            description: translate(
              MESSAGE_KEYS.appFinishedSignInAfterReturningToThe,
              { value1: capture.provider },
            ),
          },
        );
        if (!capture.associate) {
          navigate(consumePendingSocialLoginDestination(), { replace: true });
        } else {
          clearPendingSocialLoginDestination();
        }
      })
      .catch((error) => {
        if (!isCurrent()) return;
        clearPendingSocialLoginDestination();
        toast.error(translate(MESSAGE_KEYS.appCouldnTFinishSignIn), {
          description: localizedError(
            error,
            translate(MESSAGE_KEYS.appPleaseTryAgain),
          ),
        });
      });
  }, [attempt, navigate, sessionLoading, setUser]);

  return null;
}

/** Handle exact native Checkout links on both cold and warm app returns. */
function MobileCheckoutRecovery() {
  const navigate = useNavigate();
  const refreshSession = useSession((state) => state.refresh);
  const sessionLoading = useSession((state) => state.loading);
  const started = useRef(false);

  useEffect(() => {
    if (sessionLoading || started.current) return;
    started.current = true;
    let disposed = false;
    let stop: (() => void) | undefined;
    void listenForCheckoutReturns(async (code) => {
      try {
        const result = await recoverCheckoutReturn(code, {
          claim: tuzi.claimCheckoutReturn,
          status: tuzi.checkoutReturnStatus,
          refreshSession,
          navigateToBuy: () => navigate("/wallet/fund", { replace: true }),
        });
        if (result.status === "cancelled") {
          toast.info(translate(MESSAGE_KEYS.appCheckoutCancelled), {
            description: translate(MESSAGE_KEYS.appNoPaymentSuccessWasRecorded),
          });
        } else if (result.status === "credited") {
          toast.success(translate(MESSAGE_KEYS.appMessage), {
            description: translate(MESSAGE_KEYS.appMessage2, {
              value1: result.tuzisCredited.toLocaleString(),
            }),
          });
        } else {
          toast.info(translate(MESSAGE_KEYS.appPaymentProcessing), {
            // Never promise the balance updates on its own: recovery polls a
            // bounded window and stops, so a slow webhook lands after the app
            // has given up watching for it.
            description: translate(
              MESSAGE_KEYS.appFree2ZCreditsYour2ZWhenStripeS,
            ),
          });
        }
      } catch (error) {
        navigate("/wallet/fund", { replace: true });
        await refreshSession().catch(() => undefined);
        toast.error(translate(MESSAGE_KEYS.appCouldnTVerifyCheckoutReturn), {
          description: localizedError(
            error,
            translate(MESSAGE_KEYS.appRefreshAndTryAgain),
          ),
        });
        // The bounded authenticated claim is safe to retry. Signal failed
        // delivery so a repeated cold/warm OS link is not deduplicated.
        throw error;
      }
    })
      .then((unlisten) => {
        if (disposed) unlisten();
        else stop = unlisten;
      })
      .catch((error) => {
        // A transient deep-link IPC failure at startup must not permanently
        // disarm the listener: without this the app would still ask for the
        // native return mode and then have nothing listening when the OS
        // delivers it, recoverable only by killing the app.
        started.current = false;
        toast.error(translate(MESSAGE_KEYS.appCheckoutReturnUnavailable), {
          description: localizedError(
            error,
            translate(MESSAGE_KEYS.appRestartZUULIAndTryAgain),
          ),
        });
      });
    return () => {
      disposed = true;
      stop?.();
    };
  }, [navigate, refreshSession, sessionLoading]);

  return null;
}

/** Read-only receipt navigation, with cold and warm App Link delivery. */
function WalletHistoryLinks() {
  const navigate = useNavigate();
  useEffect(() => {
    let disposed = false;
    let stop: (() => void) | undefined;
    void listenForWalletHistoryLinks((path) => { if (!disposed) navigate(path); })
      .then((unlisten) => { if (disposed) unlisten(); else stop = unlisten; })
      .catch(() => undefined);
    return () => { disposed = true; stop?.(); };
  }, [navigate]);
  return null;
}

function AppRoutes() {
  const custody = useWallet((s) => s.status?.custodyState);
  const location = useLocation();
  useEffect(() => {
    diagnostics.breadcrumb("navigation", "route-enter");
    return () => diagnostics.breadcrumb("navigation", "route-leave");
  }, [location.pathname]);
  if (
    custody &&
    !["none", "present", "unchecked"].includes(custody) &&
    location.pathname !== "/wallet/move"
  ) {
    return <Navigate to="/wallet/move" replace />;
  }
  return (
    <>
      <WalletHistoryLinks />
      <MobileOAuthRecovery />
      <MobileCheckoutRecovery />
      <Routes>
        {/* Every route lives inside the viewport-bound shell. A single Suspense boundary
            per route keeps the AppShell mounted while the lazy chunk loads. */}
        <Route element={<AppShell />}>
          <Route path={APP_ROUTES.login} element={<AuthFeature />} />
          <Route
            index
            element={
              <Suspense fallback={<RouteFallback />}>
                <HomeFeature />
              </Suspense>
            }
          />
          <Route
            path={APP_ROUTES.about}
            element={
              <Suspense fallback={<RouteFallback />}>
                <AboutFeature />
              </Suspense>
            }
          />
          <Route
            path={APP_ROUTES.wallet}
            element={
              <Suspense fallback={<RouteFallback />}>
                <WalletFeature />
              </Suspense>
            }
          />
          <Route path={APP_ROUTES.buy} element={<LegacyBuyRedirect />} />

          {/* Catch-all: unknown paths render a NotFound inside the shell */}
          <Route path="*" element={<NotFound />} />
        </Route>
      </Routes>
    </>
  );
}

// A data router gives long-form editors a first-class blocker for every SPA
// transition, including browser POP gestures and imperative `navigate` calls.
// The existing route tree remains nested below a single catch-all root.
const appRouter = createBrowserRouter([{ path: "*", element: <AppRoutes /> }]);

export default function App() {
  const bootstrapSession = useSession((s) => s.bootstrap);
  const bootstrapWallet = useWallet((s) => s.bootstrap);

  useEffect(() => {
    const stopNetworkLifecycle = installNetworkLifecycle();
    void bootstrapSession();
    void bootstrapWallet();
    return stopNetworkLifecycle;
  }, [bootstrapSession, bootstrapWallet]);

  return (
    <TooltipProvider delayDuration={200}>
      {/* Draft editors and scroll restoration must commit with browser history.
          Deferring the route can accept edits into the outgoing draft. */}
      <RouterProvider router={appRouter} useTransitions={false} />
      <Toaster />
    </TooltipProvider>
  );
}
