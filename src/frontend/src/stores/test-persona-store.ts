import { create } from 'zustand';
import { markPersonaSwitched } from '@/lib/persona-display';

/**
 * Test-persona override store.
 *
 * When the backend exposes `GET /api/test/personas` (i.e. `TEST_USER_TOKEN`
 * is configured server-side), this store hydrates the persona list and lets
 * the user pick one. A global `fetch` interceptor (installed in `app.tsx`)
 * consults `getActiveOverride()` on every request to inject the
 * `X-Test-Token`, `X-Test-User-Email`, and `X-Test-User-Groups` headers.
 *
 * A link can pick the persona: `?persona=<id>` selects one, `?persona=` (empty)
 * returns to the real identity. The parameter is read and removed from the
 * address bar when this module loads, before the router mounts (see
 * `LINK_PERSONA`), and the probe applies the value.
 *
 * The token itself never travels server -> client. It's read from
 * `import.meta.env.VITE_TEST_USER_TOKEN` (or, when not running through Vite,
 * from `localStorage['ucapp.testToken']` so a tester can paste it in).
 */

export interface TestPersona {
  id: string;
  label: string;
  email: string;
  groups: string[] | null;
  description?: string;
  /** Optional presentation for the header chip; see lib/persona-display.ts for fallbacks. */
  display_name?: string | null;
  title?: string | null;
  color?: string | null;
  /** Ready-to-use `<img src>` (data URI, https URL or /api/test/personas/{id}/avatar). */
  avatar_url?: string | null;
}

export interface TestPersonaHeaders {
  token: string;
  email: string;
  groups: string;
  username: string;
  name: string;
  ip: string;
}

interface TestPersonasResponse {
  personas: TestPersona[];
  headers: TestPersonaHeaders;
}

interface TestPersonaState {
  /** True when the backend reports the feature is enabled. */
  enabled: boolean;
  /** True while the initial probe / persona fetch is in flight. */
  isLoading: boolean;
  /** Loaded once at startup; null until probe completes. */
  personas: TestPersona[];
  /** Selected persona id (persisted in localStorage). */
  selectedPersonaId: string | null;
  /** Token to send in `X-Test-Token`. Null when not configured. */
  token: string | null;
  /** Server-provided header names so client and server stay in sync. */
  headerNames: TestPersonaHeaders | null;
  /** Probe + load personas. Safe to call multiple times: one shared probe. */
  initialize: () => Promise<void>;
  /** The probe itself; call `initialize` instead. */
  _probe: () => Promise<void>;
  /** Select a persona and persist. Pass null to clear. */
  setPersona: (id: string | null) => void;
  /** Convenience accessor. */
  getActivePersona: () => TestPersona | null;
}

const STORAGE_KEY_PERSONA = 'ucapp.testPersonaId';
const STORAGE_KEY_TOKEN = 'ucapp.testToken';

const readToken = (): string | null => {
  // Prefer the Vite-injected env var so the token is provisioned out of band.
  // Fall back to localStorage for ad-hoc testers (no Vite build).
  const fromEnv =
    typeof import.meta !== 'undefined' &&
    (import.meta as any).env &&
    ((import.meta as any).env.VITE_TEST_USER_TOKEN as string | undefined);
  if (fromEnv) return fromEnv;
  try {
    return localStorage.getItem(STORAGE_KEY_TOKEN);
  } catch {
    return null;
  }
};

const PERSONAS_PATH = '/api/test/personas';
const PERSONA_PARAM = 'persona';

/**
 * The `?persona=` value of the current URL (null when absent, '' to clear),
 * removed from the address bar so a reload or a copied link doesn't repeat it.
 */
function takePersonaParam(): string | null {
  if (typeof window === 'undefined') return null;
  try {
    const { pathname, search, hash } = window.location;
    const params = new URLSearchParams(search);
    if (!params.has(PERSONA_PARAM)) return null;
    const value = (params.get(PERSONA_PARAM) || '').trim();
    // Drop only the persona segments of the raw query, so the other parameters
    // keep their text as written (URLSearchParams would re-encode them)
    const rest = search
      .replace(/^\?/, '')
      .split('&')
      .filter((part) => part && decodeURIComponent(part.split('=')[0].replace(/\+/g, ' ')) !== PERSONA_PARAM)
      .join('&');
    window.history.replaceState(window.history.state, '', pathname + (rest ? `?${rest}` : '') + hash);
    return value;
  } catch {
    return null;
  }
}

/**
 * The link's persona, taken when this module loads. That is before the router
 * mounts (app.tsx imports this store), so the router's location never has the
 * parameter: stripping it later, with `replaceState` behind the router's back,
 * left it in the router's location, and the next `setSearchParams` wrote it
 * back. The value is kept here until the probe applies it, and the parameter
 * is gone from the address bar even where personas turn out to be disabled.
 */
let LINK_PERSONA: string | null = takePersonaParam();

/**
 * The probe failed (an unexpected status or a network error), so the link's
 * persona can't be applied, and the parameter is already gone: say so.
 */
function warnLinkPersonaNotApplied(): void {
  if (LINK_PERSONA === null) return;
  console.warn(
    '[test-persona-store] The persona of the link was not applied: test personas could not be loaded.',
    LINK_PERSONA || '(real identity)',
  );
  LINK_PERSONA = null;
}

/**
 * The persona probe, in flight or done. Shared by every `initialize` call and
 * by the fetch interceptor, which holds other /api requests back until it
 * settles (#1609): a request sent earlier would go out without the persona
 * headers and run as the real user.
 */
let initPromise: Promise<void> | null = null;
/** True once the probe settled (persona list, 404 or failure). */
let initSettled = false;

const useTestPersonaStore = create<TestPersonaState>((set, get) => ({
  enabled: false,
  isLoading: false,
  personas: [],
  selectedPersonaId: null,
  token: null,
  headerNames: null,

  initialize: () => {
    if (initPromise) return initPromise;
    if (get().enabled) return Promise.resolve();
    initPromise = get()._probe().finally(() => {
      initSettled = true;
    });
    return initPromise;
  },

  _probe: async () => {
    set({ isLoading: true });
    try {
      const response = await fetch(PERSONAS_PATH, { cache: 'no-store' });
      if (response.status === 404) {
        // Feature disabled server-side. Clear any stale selection.
        set({
          enabled: false,
          personas: [],
          selectedPersonaId: null,
          token: null,
          headerNames: null,
        });
        try {
          localStorage.removeItem(STORAGE_KEY_PERSONA);
        } catch {
          /* ignore */
        }
        return;
      }
      if (!response.ok) {
        console.warn('[test-persona-store] Unexpected status from /api/test/personas:', response.status);
        warnLinkPersonaNotApplied();
        return;
      }
      const data: TestPersonasResponse = await response.json();
      const token = readToken();
      let stored: string | null = null;
      try {
        stored = localStorage.getItem(STORAGE_KEY_PERSONA);
      } catch {
        /* ignore */
      }
      // A ?persona= link wins over the stored choice and replaces it (once).
      const requested = LINK_PERSONA;
      LINK_PERSONA = null;
      if (requested !== null) {
        const known = requested === '' || data.personas.some((p) => p.id === requested);
        if (!known) {
          console.warn('[test-persona-store] Unknown persona id in the URL; ignoring:', requested);
        } else {
          const next = requested || null;
          try {
            if (next) localStorage.setItem(STORAGE_KEY_PERSONA, next);
            else localStorage.removeItem(STORAGE_KEY_PERSONA);
          } catch {
            /* ignore */
          }
          if (next !== stored) markPersonaSwitched(next); // the "Now viewing Ontos as" toast
          stored = next;
        }
      }
      // Validate stored selection still exists.
      const validSelection =
        stored && data.personas.some((p) => p.id === stored) ? stored : null;
      set({
        enabled: true,
        personas: data.personas,
        headerNames: data.headers,
        token,
        selectedPersonaId: validSelection,
      });
      if (token && validSelection) {
        const p = data.personas.find((x) => x.id === validSelection);
        console.warn(
          '[test-persona-store] Restored test persona', p?.label, p?.email,
          '- all API requests will impersonate this user.',
        );
      } else if (!token) {
        console.info(
          '[test-persona-store] Test personas available, but no token configured (VITE_TEST_USER_TOKEN or localStorage["ucapp.testToken"]). Set a token to enable impersonation.',
        );
      }
    } catch (e) {
      // Network error / endpoint missing: leave disabled.
      console.debug('[test-persona-store] Probe failed (feature likely disabled):', e);
      warnLinkPersonaNotApplied();
    } finally {
      set({ isLoading: false });
    }
  },

  setPersona: (id) => {
    const state = get();
    if (!state.enabled) return;
    if (id === null) {
      try {
        localStorage.removeItem(STORAGE_KEY_PERSONA);
      } catch {
        /* ignore */
      }
      set({ selectedPersonaId: null });
      return;
    }
    if (!state.personas.some((p) => p.id === id)) {
      console.warn('[test-persona-store] Unknown persona id; ignoring:', id);
      return;
    }
    try {
      localStorage.setItem(STORAGE_KEY_PERSONA, id);
    } catch {
      /* ignore */
    }
    set({ selectedPersonaId: id });
  },

  getActivePersona: () => {
    const { personas, selectedPersonaId } = get();
    if (!selectedPersonaId) return null;
    return personas.find((p) => p.id === selectedPersonaId) || null;
  },
}));

/**
 * Snapshot-style accessor used by the global fetch interceptor.
 * Reads from the store outside React (no hook required).
 */
export interface ActiveOverride {
  token: string;
  email: string;
  groups: string[];
  headerNames: TestPersonaHeaders;
}

export function getActiveOverride(): ActiveOverride | null {
  const { enabled, token, selectedPersonaId, personas, headerNames } =
    useTestPersonaStore.getState();
  if (!enabled || !token || !selectedPersonaId || !headerNames) return null;
  const persona = personas.find((p) => p.id === selectedPersonaId);
  if (!persona) return null;
  return {
    token,
    email: persona.email,
    groups: persona.groups || [],
    headerNames,
  };
}

/**
 * Monkeypatch `window.fetch` once at app startup so every request
 * automatically carries the test override headers when a persona is active.
 *
 * The interceptor adds no headers when the feature isn't enabled or no persona
 * is selected, so it's safe to install unconditionally in production builds
 * (the backend would ignore the headers without `TEST_USER_TOKEN` anyway).
 * When a test token is stored, it holds /api requests back until the persona
 * probe settles (one round trip at startup, at most PROBE_HOLD_MS), so none of
 * them runs as the real user (#1609). Without a token nothing is held.
 */
export function installTestPersonaFetchInterceptor(): void {
  if (typeof window === 'undefined') return;
  const w = window as any;
  if (w.__testPersonaFetchInstalled) return;
  w.__testPersonaFetchInstalled = true;
  const original = window.fetch.bind(window);
  const withOverride = (input: RequestInfo | URL, init?: RequestInit) => {
    const override = getActiveOverride();
    if (!override) {
      return original(input, init);
    }
    const merged = new Headers(init?.headers || (input instanceof Request ? input.headers : undefined));
    merged.set(override.headerNames.token, override.token);
    merged.set(override.headerNames.email, override.email);
    // Always send the groups header (even when empty) so the backend doesn't
    // fall through to a SCIM lookup the tester didn't ask for.
    merged.set(override.headerNames.groups, JSON.stringify(override.groups));
    return original(input, { ...init, headers: merged });
  };
  window.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
    // Only inject for same-origin /api requests so we don't leak headers
    // to third-party endpoints (LLM streaming, telemetry, etc.).
    const path = apiPathOf(input);
    if (path === null) {
      return original(input, init);
    }
    // The probe itself, everything once it settled, and everything when no
    // test token is stored (production: no persona can apply) go out right away.
    if (initSettled || path.startsWith(PERSONAS_PATH) || !readToken()) {
      return withOverride(input, init);
    }
    // Hold the request until the probe settles, so it carries the restored
    // persona's headers (#1609). The first /api request starts the probe:
    // child components fetch before the App effect that calls initialize.
    // The hold ends after PROBE_HOLD_MS even if the probe hangs.
    return probeHold().then(() => withOverride(input, init));
  };
}

/** Longest time an /api request waits for the persona probe. */
export const PROBE_HOLD_MS = 4000;
let holdPromise: Promise<void> | null = null;

/** The probe, or PROBE_HOLD_MS, whichever ends first (one shared wait). */
function probeHold(): Promise<void> {
  if (!holdPromise) {
    const timeout = new Promise<void>((resolve) => {
      setTimeout(resolve, PROBE_HOLD_MS);
    });
    holdPromise = Promise.race([useTestPersonaStore.getState().initialize(), timeout]);
  }
  return holdPromise;
}

/** The `/api...` path of a same-origin API request, else null. */
function apiPathOf(input: RequestInfo | URL): string | null {
  const url =
    typeof input === 'string'
      ? input
      : input instanceof URL
        ? input.toString()
        : (input as Request).url;
  if (url.startsWith('/api')) return url;
  const origin = window.location.origin;
  if (url.startsWith(origin + '/api')) return url.slice(origin.length);
  return null;
}

export default useTestPersonaStore;
