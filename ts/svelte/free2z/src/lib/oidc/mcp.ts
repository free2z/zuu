import { apiFetch } from "$lib/api/config";

export interface AgentApplication {
  name: string;
  client_id: string;
}

export interface AgentAccount {
  id: string;
  username: string;
  scopes: string[];
  revoked: boolean;
  available: boolean;
}

export interface AgentConnection {
  id: string;
  application: AgentApplication;
  primary_username: string;
  scopes: string[];
  accounts: AgentAccount[];
  revoked: boolean;
  available?: boolean;
}

export interface AgentAccountGrant extends AgentAccount {
  connection_id: string;
  application: AgentApplication;
  primary_username: string;
}

export interface AgentConnections {
  connections: AgentConnection[];
  account_grants: AgentAccountGrant[];
  recent_actions?: {
    id: string;
    operation: string;
    status: number | string;
    created_at: string;
    primary_username: string | null;
    target_username: string | null;
    application: string | null;
  }[];
}

export interface AgentLinkPrompt {
  expected_username: string;
  signed_in_username: string;
  account_matches: boolean;
  /** `self_registered` is absent from an older backend's answer. */
  application: AgentApplication & { self_registered?: boolean };
  connection: { id: string; primary_username: string };
  scopes: string[];
  scope_descriptions: Record<string, string>;
  expires_at: string;
}

export class AgentRequestError extends Error {
  constructor(
    public status: number,
    /** Signed in, but the backend wants a fresh sign-in for this request. */
    public needsSignIn = false,
  ) {
    super("The agent account request did not complete.");
  }
}

async function isStepUp(response: Response): Promise<boolean> {
  if (response.status !== 401) return false;
  const body = await response.json().catch(() => null);
  return body?.code === "insufficient_user_authentication";
}

/** Keep authorization URLs and server error payloads out of UI diagnostics. */
export async function agentRequest<T>(
  path: string,
  init?: RequestInit,
): Promise<T> {
  const response = await apiFetch(path, {
    ...init,
    cache: "no-store",
    referrerPolicy: "no-referrer",
  });
  if (!response.ok)
    throw new AgentRequestError(response.status, await isStepUp(response));
  return response.status === 204 ? (undefined as T) : response.json();
}
