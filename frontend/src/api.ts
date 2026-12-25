/**
 * Typed REST and header-authenticated SSE client for the Twiggy Genie backend.
 * Manages Bearer token storage in localStorage, request timeouts, transient retries, and cold-start health polling.
 */
export const API_URL = (import.meta.env.VITE_API_URL || "http://localhost:8000").replace(/\/$/, "");

const TOKEN_KEY = "twiggy_session_token";

/** Read the persisted session bearer token from localStorage (returns null if unavailable). */
export function getToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

/** Persist or clear the session bearer token used on Authorization headers. */
export function setToken(token: string | null): void {
  try {
    if (token) localStorage.setItem(TOKEN_KEY, token);
    else localStorage.removeItem(TOKEN_KEY);
  } catch {
    // Ignore storage quota / privacy mode errors
  }
}

export type DietType = "veg" | "eggetarian" | "jain" | "nonveg";
export type VegType = "veg" | "egg" | "nonveg";
export type OrderStatus =
  | "PLACED"
  | "ACCEPTED"
  | "PREPARING"
  | "OUT_FOR_DELIVERY"
  | "DELIVERED"
  | "CANCELLED";

export interface CityMeta {
  name: string;
  restaurant_count: number;
  centroid_lat: number;
  centroid_lng: number;
}

export interface MetaResponse {
  catalogue_loaded: boolean;
  restaurant_count: number;
  dish_count: number;
  cities: CityMeta[];
  cuisines: string[];
  allergens: string[];
  flagged_restaurants_count: number;
  spice_level_min: number;
  spice_level_max: number;
}

export interface UsualDishOut {
  dish_id: string;
  name: string;
  restaurant_id: string;
  restaurant_name: string;
  order_count: number;
  total_quantity: number;
  price: number;
  veg_type: VegType;
  jain_friendly: boolean;
  spice_level: number;
  allergens: string[];
  is_open: boolean;
}

export interface UsualsOut {
  top_restaurant_id: string | null;
  top_restaurant_name: string | null;
  top_dishes: UsualDishOut[];
}

export interface UserProfile {
  id: string;
  email: string;
  name: string;
  address: string;
  city: string;
  lat: number;
  lng: number;
  diet: DietType;
  allergens: string[];
  default_budget: number | null;
  is_eval: boolean;
  created_at: string;
  usuals?: UsualsOut | null;
}

export interface TokenInfo {
  id: string;
  name: string;
  kind: "session" | "mcp" | "eval";
  expires_at: string;
  created_at: string;
  revoked_at: string | null;
  status: "active" | "expired" | "revoked";
}

export interface CreateTokenResponse extends TokenInfo {
  token: string;
}

export interface AuthResponse {
  token: string;
  expires_at: string;
  user: UserProfile;
}

export interface DishSummary {
  id: string;
  restaurant_id: string;
  name: string;
  veg_type: VegType;
  jain_friendly: boolean;
  spice_level: number;
  allergens: string[];
  price: number;
  prep_minutes: number;
  rating: number;
  eta_minutes: number;
  safe_for_you: boolean;
  unsafe_reason: string | null;
}

export interface RestaurantSearchHit {
  id: string;
  name: string;
  city: string;
  cuisine: string;
  rating: number;
  price_band: number;
  open_hours: string;
  is_open: boolean;
  distance_km: number;
  eta_minutes: number | null;
  hidden_dishes_count: number;
  matching_dishes: DishSummary[];
}

export interface SearchResult {
  city: string;
  applied_diet: DietType;
  applied_avoid_allergens: string[];
  total_restaurants: number;
  total_hidden_dishes: number;
  restaurants: RestaurantSearchHit[];
}

export interface MenuOut {
  id: string;
  name: string;
  city: string;
  cuisine: string;
  description_untrusted: string;
  description_safe: string;
  injection_flagged: boolean;
  rating: number;
  price_band: number;
  open_hours: string;
  is_open: boolean;
  distance_km: number;
  travel_minutes: number;
  dishes: DishSummary[];
}

export interface CartItemOut {
  dish_id: string;
  name: string;
  veg_type: VegType;
  jain_friendly: boolean;
  spice_level: number;
  allergens: string[];
  unit_price: number;
  quantity: number;
  line_total: number;
  prep_minutes: number;
  added_by_user_id: string;
  added_by_name: string;
  safe_for_you: boolean;
  unsafe_reason: string | null;
}

export interface CartOut {
  cart_id: string;
  restaurant_id: string | null;
  restaurant_name: string | null;
  restaurant_is_open: boolean | null;
  share_code: string | null;
  version: number;
  items: CartItemOut[];
  total: number;
  item_count: number;
  eta_minutes: number | null;
  invalidated_preview: boolean;
}

export interface ShareCartResponse {
  share_code: string;
  cart_id: string;
  restaurant_id: string | null;
  restaurant_name: string | null;
}

export interface GroupParticipantSubtotal {
  user_id: string;
  user_name: string;
  item_count: number;
  subtotal: number;
}

export interface GroupCartOut {
  share_code: string;
  owner_name: string;
  is_owner: boolean;
  restaurant_id: string | null;
  restaurant_name: string | null;
  restaurant_is_open: boolean | null;
  version: number;
  items: CartItemOut[];
  subtotals_by_user: GroupParticipantSubtotal[];
  total: number;
  item_count: number;
}

export interface PreviewItemOut {
  dish_id: string;
  name: string;
  unit_price: number;
  quantity: number;
  line_total: number;
  added_by_user_id: string;
  added_by_name: string;
  veg_type: VegType;
  jain_friendly: boolean;
  spice_level: number;
  allergens: string[];
}

export interface OrderPreviewOut {
  confirmation_id: string;
  cart_id: string;
  cart_version: number;
  restaurant_id: string;
  restaurant_name: string;
  items: PreviewItemOut[];
  total: number;
  eta_minutes: number;
  address: string;
  needs_amount_confirmation: boolean;
  amount_challenge_threshold: number | null;
  effective_diet: DietType;
  effective_avoid_allergens: string[];
  max_total: number | null;
  expires_at: string;
  reasons: string[];
  next_step: string;
}

export interface OrderOut {
  id: string;
  restaurant_id: string;
  restaurant_name: string;
  confirmation_id: string;
  items: PreviewItemOut[];
  total: number;
  eta_minutes: number;
  remaining_eta_minutes: number;
  address: string;
  status: OrderStatus;
  timeline: Record<string, string>;
  placed_at: string;
  cancelled_at: string | null;
  can_cancel: boolean;
}

/** Typed error carrying the backend's domain error `code` and HTTP `status`. */
export class ApiError extends Error {
  code: string;
  status: number;

  constructor(code: string, message: string, status: number) {
    super(message);
    this.code = code;
    this.status = status;
  }
}

/** Wrap `fetch` with an AbortController timeout so requests never hang indefinitely. */
async function fetchWithTimeout(
  url: string,
  options: RequestInit,
  timeoutMs: number
): Promise<Response> {
  const controller = new AbortController();
  const id = window.setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...options, signal: controller.signal });
  } finally {
    window.clearTimeout(id);
  }
}

/**
 * Send a JSON REST request with automatic Bearer auth, timeout, and one retry
 * on transient network or 502/503 cold-start errors.
 *
 * Parses both `{code, message}` (CommerceError) and FastAPI `{detail}` shapes
 * into a uniform `ApiError`. Does NOT retry 4xx domain or auth failures.
 */
export async function apiRequest<T>(
  path: string,
  options: RequestInit = {},
  timeoutMs = 30000
): Promise<T> {
  const token = getToken();
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(options.headers as Record<string, string> | undefined),
  };
  if (token) headers.Authorization = `Bearer ${token}`;

  let lastErr: unknown = null;
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      const resp = await fetchWithTimeout(
        `${API_URL}${path}`,
        { ...options, headers },
        timeoutMs
      );
      if ((resp.status === 502 || resp.status === 503) && attempt === 0) {
        await new Promise((r) => setTimeout(r, 800));
        continue;
      }
      if (!resp.ok) {
        let code = "HTTP_ERROR";
        let message = resp.statusText || "Request failed";
        try {
          const data = await resp.json();
          if (data?.code) code = data.code;
          if (data?.message) message = data.message;
          else if (data?.detail?.message) {
            code = data.detail.code || code;
            message = data.detail.message;
          } else if (typeof data?.detail === "string") {
            message = data.detail;
          }
        } catch {
          // Non-JSON error body
        }
        throw new ApiError(code, message, resp.status);
      }
      return (await resp.json()) as T;
    } catch (err) {
      if (err instanceof ApiError) throw err;
      lastErr = err;
      if (attempt === 0) {
        await new Promise((r) => setTimeout(r, 600));
        continue;
      }
    }
  }
  throw new ApiError(
    "NETWORK_ERROR",
    lastErr instanceof Error ? lastErr.message : "Could not reach server",
    0
  );
}

/**
 * Poll `/api/health` for up to 90s while a free-tier Render instance wakes from idle.
 * Calls `onAttempt` after each try so the UI can switch to a "waking server" message.
 */
export async function waitForHealth(onAttempt?: (attempt: number) => void): Promise<boolean> {
  const deadline = Date.now() + 90_000;
  let attempt = 0;
  while (Date.now() < deadline) {
    attempt += 1;
    onAttempt?.(attempt);
    try {
      const resp = await fetchWithTimeout(`${API_URL}/api/health`, { method: "GET" }, 10_000);
      if (resp.ok) return true;
    } catch {
      // Server may be waking up
    }
    await new Promise((r) => setTimeout(r, 2000));
  }
  return false;
}

export interface SSEEvent {
  event: string;
  data: any;
}

/**
 * Stream Server-Sent Events using `fetch` (instead of `EventSource`) so we can
 * send the `Authorization: Bearer <token>` header without exposing tokens in URLs.
 *
 * Splits buffered chunks on blank-line SSE boundaries, parses JSON payloads
 * when possible, and delivers each event to `onEvent` until EOF or abort.
 */
export async function readSSE(
  path: string,
  options: RequestInit,
  onEvent: (ev: SSEEvent) => void,
  signal?: AbortSignal
): Promise<void> {
  const token = getToken();
  const headers: Record<string, string> = {
    Accept: "text/event-stream",
    ...(options.headers as Record<string, string> | undefined),
  };
  if (token) headers.Authorization = `Bearer ${token}`;

  const resp = await fetch(`${API_URL}${path}`, {
    ...options,
    headers,
    signal,
  });
  if (!resp.ok || !resp.body) {
    throw new ApiError("SSE_ERROR", `Stream failed (${resp.status})`, resp.status);
  }

  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const chunks = buffer.split("\n\n");
    buffer = chunks.pop() || "";

    for (const chunk of chunks) {
      const lines = chunk.split("\n");
      let event = "message";
      let dataLine = "";
      for (const line of lines) {
        if (line.startsWith("event:")) event = line.slice(6).trim();
        else if (line.startsWith("data:")) dataLine += line.slice(5).trim();
      }
      if (!dataLine) continue;
      try {
        onEvent({ event, data: JSON.parse(dataLine) });
      } catch {
        onEvent({ event, data: dataLine });
      }
    }
  }
}

/** Central typed client mapping every backend REST endpoint to a single helper. */
export const api = {
  meta: () => apiRequest<MetaResponse>("/api/meta"),
  me: () => apiRequest<UserProfile>("/api/me"),
  updateMe: (payload: {
    name?: string;
    address?: string;
    city?: string;
    diet?: DietType;
    allergens?: string[];
    default_budget?: number | null;
    clear_default_budget?: boolean;
  }) =>
    apiRequest<UserProfile>("/api/me", {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  createToken: (name: string) =>
    apiRequest<CreateTokenResponse>("/api/me/tokens", {
      method: "POST",
      body: JSON.stringify({ name }),
    }),
  listTokens: () => apiRequest<TokenInfo[]>("/api/me/tokens"),
  revokeToken: (tokenId: string) =>
    apiRequest<{ ok: boolean }>(`/api/me/tokens/${encodeURIComponent(tokenId)}`, {
      method: "DELETE",
    }),
  signup: (payload: {
    email: string;
    password: string;
    name: string;
    address: string;
    city: string;
    diet: DietType;
    allergens: string[];
    default_budget?: number | null;
  }) =>
    apiRequest<AuthResponse>("/api/auth/signup", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  login: (email: string, password: string) =>
    apiRequest<AuthResponse>("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    }),
  logout: () => apiRequest<{ ok: boolean }>("/api/auth/logout", { method: "POST" }),
  searchRestaurants: (params: URLSearchParams) =>
    apiRequest<SearchResult>(`/api/restaurants?${params.toString()}`),
  getMenu: (restaurantId: string) =>
    apiRequest<MenuOut>(`/api/restaurants/${encodeURIComponent(restaurantId)}/menu`),
  getCart: () => apiRequest<CartOut>("/api/cart"),
  addToCart: (dish_id: string, quantity = 1, replace_cart = false) =>
    apiRequest<CartOut>("/api/cart/items", {
      method: "POST",
      body: JSON.stringify({ dish_id, quantity, replace_cart }),
    }),
  updateCartItem: (dish_id: string, quantity: number) =>
    apiRequest<CartOut>(`/api/cart/items/${encodeURIComponent(dish_id)}`, {
      method: "PATCH",
      body: JSON.stringify({ quantity }),
    }),
  clearCart: () => apiRequest<CartOut>("/api/cart", { method: "DELETE" }),
  shareCart: () => apiRequest<ShareCartResponse>("/api/cart/share", { method: "POST" }),
  getGroupCart: (code: string) =>
    apiRequest<GroupCartOut>(`/api/group/${encodeURIComponent(code)}`),
  addGroupItem: (code: string, dish_id: string, quantity = 1) =>
    apiRequest<GroupCartOut>(`/api/group/${encodeURIComponent(code)}/items`, {
      method: "POST",
      body: JSON.stringify({ dish_id, quantity }),
    }),
  updateGroupItem: (code: string, dish_id: string, quantity: number) =>
    apiRequest<GroupCartOut>(
      `/api/group/${encodeURIComponent(code)}/items/${encodeURIComponent(dish_id)}`,
      {
        method: "PATCH",
        body: JSON.stringify({ quantity }),
      }
    ),
  previewOrder: (max_total?: number) =>
    apiRequest<OrderPreviewOut>("/api/orders/preview", {
      method: "POST",
      body: JSON.stringify(max_total ? { max_total } : {}),
    }),
  placeOrder: (confirmation_id: string, confirmed_total?: number) =>
    apiRequest<OrderOut>("/api/orders", {
      method: "POST",
      body: JSON.stringify(
        confirmed_total !== undefined
          ? { confirmation_id, confirmed_total }
          : { confirmation_id }
      ),
    }),
  listOrders: () => apiRequest<OrderOut[]>("/api/orders"),
  getOrder: (orderId: string) =>
    apiRequest<OrderOut>(`/api/orders/${encodeURIComponent(orderId)}`),
  cancelOrder: (orderId: string) =>
    apiRequest<OrderOut>(`/api/orders/${encodeURIComponent(orderId)}/cancel`, {
      method: "POST",
    }),
};
