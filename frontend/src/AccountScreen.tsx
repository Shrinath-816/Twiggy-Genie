/**
 * Account management screen for editing profile/diet guardrails, managing revocable MCP Bearer tokens,
 * copying Inspector/Cursor/Claude Desktop client configs, and viewing/cancelling order history.
 */
import React, { useEffect, useState } from "react";
import {
  AlertTriangle,
  ArrowLeft,
  Check,
  ChevronDown,
  ChevronUp,
  Copy,
  KeyRound,
  Package,
  ShieldCheck,
  Terminal,
  Trash2,
  User as UserIcon,
  Utensils,
} from "lucide-react";
import {
  API_URL,
  ApiError,
  api,
  type DietType,
  type MetaResponse,
  type OrderOut,
  type TokenInfo,
  type UserProfile,
} from "./api";
import { Badge, Button, Card, ConfirmDialog, Input, Spinner, VegMark } from "./ui";
import { ThemeToggle, type ThemeMode } from "./theme";

const DIETS: { value: DietType; label: string }[] = [
  { value: "veg", label: "Vegetarian" },
  { value: "jain", label: "Jain" },
  { value: "eggetarian", label: "Eggetarian" },
  { value: "nonveg", label: "Non-veg" },
];

/** Format an ISO UTC timestamp using Indian locale conventions (`en-IN`). */
function formatDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  try {
    return new Date(iso).toLocaleString("en-IN", {
      dateStyle: "medium",
      timeStyle: "short",
    });
  } catch {
    return iso;
  }
}

function CopyButton({ text, label = "Copy" }: { text: string; label?: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text);
          setCopied(true);
          window.setTimeout(() => setCopied(false), 1800);
        } catch {
          // Clipboard API unavailable
        }
      }}
      className="inline-flex items-center gap-1 rounded-lg border border-stone-200 bg-white px-2.5 py-1 text-[11px] font-medium text-stone-700 hover:bg-stone-50 cursor-pointer"
    >
      {copied ? (
        <>
          <Check className="h-3 w-3 text-emerald-600" />
          Copied
        </>
      ) : (
        <>
          <Copy className="h-3 w-3" />
          {label}
        </>
      )}
    </button>
  );
}

/**
 * Account management screen with three lazy-loaded tabs:
 * 1. Profile & Diet — edits server-enforced guardrails via `PUT /api/me`.
 * 2. MCP Tokens — creates (shown once), lists status, and soft-revokes Bearer tokens.
 * 3. Order History — shows user-scoped past/active orders with cancel confirmation.
 */
export function AccountScreen({
  user,
  meta,
  theme,
  onToggleTheme,
  onUserUpdated,
  onBack,
  onLogout,
}: {
  user: UserProfile;
  meta: MetaResponse | null;
  theme: ThemeMode;
  onToggleTheme: () => void;
  onUserUpdated: (updated: UserProfile) => void;
  onBack: () => void;
  onLogout: () => void;
}) {
  const [tab, setTab] = useState<"profile" | "tokens" | "orders">("profile");
  const [toast, setToast] = useState<{ text: string; tone: "ok" | "err" } | null>(null);

  // Profile form state
  const [name, setName] = useState(user.name);
  const [address, setAddress] = useState(user.address);
  const [city, setCity] = useState(user.city);
  const [diet, setDiet] = useState<DietType>(user.diet);
  const [allergens, setAllergens] = useState<string[]>(user.allergens || []);
  const [budget, setBudget] = useState(user.default_budget ? String(user.default_budget) : "");
  const [profileBusy, setProfileBusy] = useState(false);
  const [profileError, setProfileError] = useState<string | null>(null);

  // MCP tokens state
  const [tokens, setTokens] = useState<TokenInfo[]>([]);
  const [tokensBusy, setTokensBusy] = useState(false);
  const [tokensError, setTokensError] = useState<string | null>(null);
  const [newTokenName, setNewTokenName] = useState("Cursor / Inspector");
  const [creatingToken, setCreatingToken] = useState(false);
  const [justCreatedToken, setJustCreatedToken] = useState<{ name: string; token: string } | null>(
    null
  );
  const [revokeTarget, setRevokeTarget] = useState<TokenInfo | null>(null);
  const [clientTab, setClientTab] = useState<"inspector" | "cursor" | "claude">("inspector");

  // Orders history state
  const [orders, setOrders] = useState<OrderOut[]>([]);
  const [ordersBusy, setOrdersBusy] = useState(false);
  const [ordersError, setOrdersError] = useState<string | null>(null);
  const [expandedOrderId, setExpandedOrderId] = useState<string | null>(null);
  const [cancelTarget, setCancelTarget] = useState<OrderOut | null>(null);

  const showToast = (text: string, tone: "ok" | "err" = "ok") => {
    setToast({ text, tone });
    window.setTimeout(() => setToast(null), 3500);
  };

  // Re-sync local form fields whenever parent `user` state updates after a save.
  useEffect(() => {
    setName(user.name);
    setAddress(user.address);
    setCity(user.city);
    setDiet(user.diet);
    setAllergens(user.allergens || []);
    setBudget(user.default_budget ? String(user.default_budget) : "");
  }, [user]);

  const loadTokens = async () => {
    setTokensBusy(true);
    setTokensError(null);
    try {
      setTokens(await api.listTokens());
    } catch (err) {
      setTokensError(err instanceof ApiError ? err.message : "Failed to load MCP tokens");
    } finally {
      setTokensBusy(false);
    }
  };

  const loadOrders = async () => {
    setOrdersBusy(true);
    setOrdersError(null);
    try {
      setOrders(await api.listOrders());
    } catch (err) {
      setOrdersError(err instanceof ApiError ? err.message : "Failed to load orders");
    } finally {
      setOrdersBusy(false);
    }
  };

  // Re-sync local form fields whenever parent `user` state updates after a save.
  useEffect(() => {
    if (tab === "tokens") loadTokens();
    if (tab === "orders") loadOrders();
  }, [tab]);

  const toggleAllergen = (item: string) => {
    setAllergens((prev) =>
      prev.includes(item) ? prev.filter((a) => a !== item) : [...prev, item]
    );
  };

  // Validate inputs client-side before sending; backend still enforces all rules authoritatively.
  const handleSaveProfile = async (e: React.FormEvent) => {
    e.preventDefault();
    setProfileError(null);
    if (!name.trim()) {
      setProfileError("Name is required.");
      return;
    }
    const budgetNum = budget.trim() ? Number(budget.trim()) : null;
    if (budgetNum !== null && (!Number.isInteger(budgetNum) || budgetNum <= 0)) {
      setProfileError("Default budget must be a positive whole number.");
      return;
    }
    setProfileBusy(true);
    try {
      const updated = await api.updateMe({
        name: name.trim(),
        address: address.trim(),
        city,
        diet,
        allergens,
        default_budget: budgetNum ?? undefined,
        clear_default_budget: budgetNum === null,
      });
      onUserUpdated(updated);
      showToast("Profile updated");
    } catch (err) {
      setProfileError(err instanceof ApiError ? err.message : "Failed to save profile");
    } finally {
      setProfileBusy(false);
    }
  };

  // Backend returns the plaintext token ONLY in this creation response; store it only in memory.
  const handleCreateToken = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newTokenName.trim()) return;
    setCreatingToken(true);
    setTokensError(null);
    try {
      const created = await api.createToken(newTokenName.trim());
      setJustCreatedToken({ name: created.name, token: created.token });
      setNewTokenName("");
      await loadTokens();
      showToast("MCP token created — copy it now (shown only once)");
    } catch (err) {
      setTokensError(err instanceof ApiError ? err.message : "Could not create token");
    } finally {
      setCreatingToken(false);
    }
  };

  // Soft-revoke via DELETE /api/me/tokens/{id} so the row remains visible with status="revoked".
  const handleRevoke = async () => {
    if (!revokeTarget) return;
    try {
      await api.revokeToken(revokeTarget.id);
      if (justCreatedToken && revokeTarget.name === justCreatedToken.name) {
        setJustCreatedToken(null);
      }
      setRevokeTarget(null);
      await loadTokens();
      showToast("Token revoked");
    } catch (err) {
      setRevokeTarget(null);
      showToast(err instanceof ApiError ? err.message : "Could not revoke token", "err");
    }
  };

  // Cancel only succeeds server-side while order status is PLACED or ACCEPTED.
  const handleCancelOrder = async () => {
    if (!cancelTarget) return;
    try {
      const updated = await api.cancelOrder(cancelTarget.id);
      setOrders((prev) => prev.map((o) => (o.id === updated.id ? updated : o)));
      setCancelTarget(null);
      showToast("Order cancelled");
    } catch (err) {
      setCancelTarget(null);
      showToast(err instanceof ApiError ? err.message : "Could not cancel order", "err");
    }
  };

  const mcpUrl = `${API_URL}/mcp`;
  const tokenPlaceholder = justCreatedToken ? justCreatedToken.token : "<YOUR_MCP_TOKEN>";

  const cursorConfig = JSON.stringify(
    {
      mcpServers: {
        twiggy: {
          url: mcpUrl,
          headers: {
            Authorization: `Bearer ${tokenPlaceholder}`,
          },
        },
      },
    },
    null,
    2
  );

  const claudeConfig = JSON.stringify(
    {
      mcpServers: {
        twiggy: {
          command: "npx",
          args: ["mcp-remote", mcpUrl, "--header", "Authorization:${TWIGGY_AUTH}"],
          env: {
            TWIGGY_AUTH: `Bearer ${tokenPlaceholder}`,
          },
        },
      },
    },
    null,
    2
  );

  const inspectorConfig = `Transport: Streamable HTTP\nURL: ${mcpUrl}\nHeader: Authorization: Bearer ${tokenPlaceholder}`;

  return (
    <div className="min-h-screen flex flex-col bg-[#faf8f5] dark:bg-stone-950">
      {/* Header */}
      <header className="flex items-center justify-between border-b border-stone-200 dark:border-stone-800 bg-white dark:bg-stone-900 px-4 py-2.5 shrink-0">
        <div className="flex items-center gap-2.5">
          <Button variant="ghost" size="sm" onClick={onBack}>
            <ArrowLeft className="h-4 w-4" />
            Back to Genie
          </Button>
          <div className="hidden sm:flex items-center gap-2 pl-2 border-l border-stone-200 dark:border-stone-700">
            <div className="flex h-7 w-7 items-center justify-center rounded-lg bg-saffron-600 text-white">
              <Utensils className="h-3.5 w-3.5" />
            </div>
            <span className="text-sm font-bold text-stone-900 dark:text-stone-100">Account</span>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <Badge tone="saffron" className="hidden sm:inline-flex">{user.email}</Badge>
          <ThemeToggle theme={theme} onToggle={onToggleTheme} />
          <Button variant="ghost" size="sm" onClick={onLogout}>
            Sign out
          </Button>
        </div>
      </header>

      {toast && (
        <div
          className={`fixed bottom-5 left-1/2 -translate-x-1/2 z-50 rounded-xl px-4 py-2 text-xs font-medium shadow-lg ${
            toast.tone === "err" ? "bg-red-600 text-white" : "bg-stone-900 text-white"
          }`}
        >
          {toast.text}
        </div>
      )}

      <main className="flex-1 w-full max-w-4xl mx-auto p-4 sm:p-6 space-y-5">
        {/* Sub-nav */}
        <div className="grid grid-cols-3 gap-1 rounded-2xl bg-stone-200/60 dark:bg-stone-800 p-1">
          {(
            [
              { id: "profile", label: "Profile & Diet", icon: UserIcon },
              { id: "tokens", label: "MCP Tokens", icon: KeyRound },
              { id: "orders", label: "Order History", icon: Package },
            ] as const
          ).map((item) => {
            const Icon = item.icon;
            const active = tab === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => setTab(item.id)}
                className={`flex items-center justify-center gap-1.5 rounded-xl py-2 text-xs sm:text-sm font-medium transition cursor-pointer ${
                  active
                    ? "bg-white dark:bg-stone-900 text-stone-900 dark:text-stone-100 shadow-sm"
                    : "text-stone-600 dark:text-stone-400 hover:text-stone-900 dark:hover:text-stone-100"
                }`}
              >
                <Icon className="h-4 w-4" />
                <span>{item.label}</span>
              </button>
            );
          })}
        </div>

        {/* Profile Tab */}
        {tab === "profile" && (
          <Card className="p-5 sm:p-6 space-y-5">
            <div className="flex items-start justify-between gap-3">
              <div>
                <h2 className="text-base font-semibold text-stone-900 dark:text-stone-100">Profile & Dietary Guardrails</h2>
                <p className="text-xs text-stone-500 mt-0.5">
                  These preferences are enforced by the backend across REST, MCP, and Genie chat.
                </p>
              </div>
              <Badge tone="green">
                <ShieldCheck className="h-3 w-3" /> Server-enforced
              </Badge>
            </div>

            <form onSubmit={handleSaveProfile} className="space-y-4">
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <div>
                  <label className="block text-xs font-medium text-stone-600 mb-1">Full name</label>
                  <Input value={name} onChange={(e) => setName(e.target.value)} required />
                </div>
                <div>
                  <label className="block text-xs font-medium text-stone-600 mb-1">Email (read-only)</label>
                  <Input value={user.email} disabled className="bg-stone-50 text-stone-500" />
                </div>
                <div>
                  <label className="block text-xs font-medium text-stone-600 dark:text-stone-300 mb-1">City</label>
                  <select
                    value={city}
                    onChange={(e) => setCity(e.target.value)}
                    className="w-full rounded-xl border border-stone-200 dark:border-stone-700 bg-white dark:bg-stone-800 px-3 py-2 text-sm text-stone-900 dark:text-stone-100 focus:border-saffron-500 focus:outline-none"
                  >
                    {(meta?.cities.length
                      ? meta.cities.map((c) => c.name)
                      : ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"]
                    ).map((c) => (
                      <option key={c} value={c}>
                        {c}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className="block text-xs font-medium text-stone-600 dark:text-stone-300 mb-1">Diet</label>
                  <select
                    value={diet}
                    onChange={(e) => setDiet(e.target.value as DietType)}
                    className="w-full rounded-xl border border-stone-200 dark:border-stone-700 bg-white dark:bg-stone-800 px-3 py-2 text-sm text-stone-900 dark:text-stone-100 focus:border-saffron-500 focus:outline-none"
                  >
                    {DIETS.map((d) => (
                      <option key={d.value} value={d.value}>
                        {d.label}
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              <div>
                <label className="block text-xs font-medium text-stone-600 mb-1">
                  Delivery address
                </label>
                <Input
                  value={address}
                  onChange={(e) => setAddress(e.target.value)}
                  placeholder="12 MG Road, Indiranagar"
                />
              </div>

              <div className="max-w-xs">
                <label className="block text-xs font-medium text-stone-600 mb-1">
                  Default budget (₹, optional)
                </label>
                <div className="flex gap-2">
                  <Input
                    type="number"
                    min={1}
                    step={1}
                    value={budget}
                    onChange={(e) => setBudget(e.target.value)}
                    placeholder="No personal cap"
                  />
                  {budget && (
                    <Button type="button" variant="secondary" size="sm" onClick={() => setBudget("")}>
                      Clear
                    </Button>
                  )}
                </div>
                <p className="text-[11px] text-stone-400 mt-1">
                  Orders above ₹2,000 or your default budget always require a second confirmation.
                </p>
              </div>

              <div>
                <label className="block text-xs font-medium text-stone-600 mb-1.5">
                  Allergens to avoid
                </label>
                <div className="flex flex-wrap gap-2">
                  {(meta?.allergens.length
                    ? meta.allergens
                    : ["dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"]
                  ).map((a) => {
                    const active = allergens.includes(a);
                    return (
                      <button
                        type="button"
                        key={a}
                        onClick={() => toggleAllergen(a)}
                        className={`rounded-full px-3 py-1 text-xs font-medium border transition cursor-pointer ${
                          active
                            ? "bg-saffron-600 text-white border-saffron-600"
                            : "bg-stone-50 text-stone-700 border-stone-200 hover:bg-stone-100"
                        }`}
                      >
                        {a.replace("_", " ")}
                      </button>
                    );
                  })}
                </div>
              </div>

              {profileError && (
                <div className="rounded-xl bg-red-50 border border-red-200 p-2.5 text-xs text-red-700">
                  {profileError}
                </div>
              )}

              <div className="flex justify-end">
                <Button type="submit" disabled={profileBusy}>
                  {profileBusy ? "Saving..." : "Save changes"}
                </Button>
              </div>
            </form>
          </Card>
        )}

        {/* MCP Tokens & Client Config Tab */}
        {tab === "tokens" && (
          <div className="space-y-4">
            <Card className="p-5 space-y-4">
              <div>
                <h2 className="text-base font-semibold text-stone-900 dark:text-stone-100">MCP Bearer Tokens</h2>
                <p className="text-xs text-stone-500 mt-0.5">
                  Connect external clients (MCP Inspector, Cursor, Claude Desktop) to your personal Twiggy Genie account. Tokens expire after 90 days and only SHA-256 hashes are stored on the server.
                </p>
              </div>

              <form onSubmit={handleCreateToken} className="flex flex-col sm:flex-row gap-2">
                <Input
                  value={newTokenName}
                  onChange={(e) => setNewTokenName(e.target.value)}
                  placeholder="Token label (e.g. Cursor laptop)"
                  maxLength={120}
                  required
                />
                <Button type="submit" disabled={creatingToken || !newTokenName.trim()} className="shrink-0">
                  {creatingToken ? "Creating..." : "Create token"}
                </Button>
              </form>

              {justCreatedToken && (
                <div className="rounded-xl border border-amber-300 bg-amber-50 p-3.5 space-y-2">
                  <div className="flex items-start gap-2 text-xs text-amber-900">
                    <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5 text-amber-600" />
                    <span>
                      <strong>Copy this token now</strong> ({justCreatedToken.name}). For security, plaintext tokens are shown only once and cannot be viewed again.
                    </span>
                  </div>
                  <div className="flex items-center gap-2">
                    <code className="flex-1 overflow-x-auto rounded-lg bg-white border border-amber-200 px-3 py-1.5 text-xs font-mono text-stone-800">
                      {justCreatedToken.token}
                    </code>
                    <CopyButton text={justCreatedToken.token} label="Copy token" />
                  </div>
                  <div className="flex justify-end">
                    <button
                      type="button"
                      onClick={() => setJustCreatedToken(null)}
                      className="text-[11px] font-medium text-amber-800 hover:underline cursor-pointer"
                    >
                      I saved it, hide token
                    </button>
                  </div>
                </div>
              )}

              {tokensError && (
                <div className="rounded-xl bg-red-50 border border-red-200 p-2.5 text-xs text-red-700">
                  {tokensError}
                </div>
              )}

              {tokensBusy ? (
                <div className="py-6 flex justify-center">
                  <Spinner label="Loading tokens..." />
                </div>
              ) : tokens.length === 0 ? (
                <p className="text-xs text-stone-500 py-4 text-center">
                  No MCP tokens yet. Create one above to connect an external client.
                </p>
              ) : (
                <div className="divide-y divide-stone-100 dark:divide-stone-800 border border-stone-200 dark:border-stone-700 rounded-xl overflow-hidden">
                  {tokens.map((t) => (
                    <div
                      key={t.id}
                      className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 p-3 bg-white dark:bg-stone-900 text-xs"
                    >
                      <div className="space-y-0.5">
                        <div className="flex items-center gap-2">
                          <span className="font-semibold text-stone-900 dark:text-stone-100">{t.name}</span>
                          <Badge
                            tone={
                              t.status === "active"
                                ? "green"
                                : t.status === "expired"
                                  ? "amber"
                                  : "red"
                            }
                          >
                            {t.status}
                          </Badge>
                        </div>
                        <p className="text-[11px] text-stone-500">
                          Created {formatDate(t.created_at)} · Expires {formatDate(t.expires_at)}
                          {t.revoked_at ? ` · Revoked ${formatDate(t.revoked_at)}` : ""}
                        </p>
                      </div>
                      {t.status === "active" && (
                        <Button
                          variant="danger"
                          size="sm"
                          onClick={() => setRevokeTarget(t)}
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                          Revoke
                        </Button>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </Card>

            {/* Client Configuration Card */}
            <Card className="p-5 space-y-4">
              <div className="flex items-center gap-2">
                <Terminal className="h-4 w-4 text-saffron-600" />
                <h3 className="text-sm font-semibold text-stone-900 dark:text-stone-100">Client Configuration</h3>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
                <div className="rounded-xl bg-stone-50 border border-stone-200 p-3 space-y-1">
                  <span className="text-[11px] font-medium text-stone-500">MCP Server URL</span>
                  <div className="flex items-center justify-between gap-2">
                    <code className="font-mono text-stone-800 truncate">{mcpUrl}</code>
                    <CopyButton text={mcpUrl} />
                  </div>
                </div>
                <div className="rounded-xl bg-stone-50 border border-stone-200 p-3 space-y-1">
                  <span className="text-[11px] font-medium text-stone-500">Auth Header</span>
                  <code className="block font-mono text-stone-800 truncate">
                    Authorization: Bearer {justCreatedToken ? "••••••••" : "<YOUR_MCP_TOKEN>"}
                  </code>
                </div>
              </div>

              <div className="flex gap-1 rounded-xl bg-stone-100 p-1 w-fit">
                {(
                  [
                    { id: "inspector", label: "MCP Inspector" },
                    { id: "cursor", label: "Cursor" },
                    { id: "claude", label: "Claude Desktop" },
                  ] as const
                ).map((c) => (
                  <button
                    key={c.id}
                    type="button"
                    onClick={() => setClientTab(c.id)}
                    className={`rounded-lg px-3 py-1 text-xs font-medium transition cursor-pointer ${
                      clientTab === c.id ? "bg-white text-stone-900 shadow-sm" : "text-stone-600"
                    }`}
                  >
                    {c.label}
                  </button>
                ))}
              </div>

              {clientTab === "inspector" && (
                <div className="space-y-2">
                  <div className="flex items-center justify-between">
                    <p className="text-xs text-stone-600">
                      Run <code>npx @modelcontextprotocol/inspector</code> and configure:
                    </p>
                    <CopyButton text={inspectorConfig} label="Copy snippet" />
                  </div>
                  <pre className="rounded-xl bg-stone-900 text-stone-100 p-3 text-xs overflow-x-auto">
                    {inspectorConfig}
                  </pre>
                </div>
              )}

              {clientTab === "cursor" && (
                <div className="space-y-2">
                  <div className="flex items-center justify-between">
                    <p className="text-xs text-stone-600">
                      Add to <code>~/.cursor/mcp.json</code>:
                    </p>
                    <CopyButton text={cursorConfig} label="Copy JSON" />
                  </div>
                  <pre className="rounded-xl bg-stone-900 text-stone-100 p-3 text-xs overflow-x-auto">
                    {cursorConfig}
                  </pre>
                </div>
              )}

              {clientTab === "claude" && (
                <div className="space-y-2">
                  <div className="flex items-center justify-between">
                    <p className="text-xs text-stone-600">
                      Add to Claude Desktop config (uses <code>mcp-remote</code> bridge):
                    </p>
                    <CopyButton text={claudeConfig} label="Copy JSON" />
                  </div>
                  <pre className="rounded-xl bg-stone-900 text-stone-100 p-3 text-xs overflow-x-auto">
                    {claudeConfig}
                  </pre>
                </div>
              )}
            </Card>
          </div>
        )}

        {/* Order History Tab */}
        {tab === "orders" && (
          <Card className="p-5 space-y-4">
            <div className="flex items-center justify-between">
              <div>
                <h2 className="text-base font-semibold text-stone-900 dark:text-stone-100">Order History</h2>
                <p className="text-xs text-stone-500 mt-0.5">
                  All past and active orders scoped to your account.
                </p>
              </div>
              <Button variant="secondary" size="sm" onClick={loadOrders} disabled={ordersBusy}>
                Refresh
              </Button>
            </div>

            {ordersError && (
              <div className="rounded-xl bg-red-50 border border-red-200 p-2.5 text-xs text-red-700">
                {ordersError}
              </div>
            )}

            {ordersBusy ? (
              <div className="py-10 flex justify-center">
                <Spinner label="Loading orders..." />
              </div>
            ) : orders.length === 0 ? (
              <div className="py-10 text-center space-y-1">
                <Package className="h-8 w-8 text-stone-300 mx-auto" />
                <p className="text-sm font-medium text-stone-600">No orders yet</p>
                <p className="text-xs text-stone-400">
                  Orders placed via Browse, Genie chat, or MCP will appear here.
                </p>
              </div>
            ) : (
              <div className="space-y-3">
                {orders.map((order) => {
                  const open = expandedOrderId === order.id;
                  const itemCount = order.items.reduce((acc, i) => acc + i.quantity, 0);
                  return (
                    <div
                      key={order.id}
                      className="rounded-xl border border-stone-200 dark:border-stone-700 bg-white dark:bg-stone-900 overflow-hidden"
                    >
                      <button
                        type="button"
                        onClick={() => setExpandedOrderId(open ? null : order.id)}
                        className="w-full flex items-center justify-between gap-3 p-3.5 text-left hover:bg-stone-50 dark:hover:bg-stone-800/60 cursor-pointer"
                      >
                        <div className="min-w-0 space-y-0.5">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="text-sm font-semibold text-stone-900 dark:text-stone-100">
                              {order.restaurant_name}
                            </span>
                            <Badge
                              tone={
                                order.status === "CANCELLED"
                                  ? "red"
                                  : order.status === "DELIVERED"
                                    ? "green"
                                    : "saffron"
                              }
                            >
                              {order.status.replaceAll("_", " ")}
                            </Badge>
                          </div>
                          <p className="text-xs text-stone-500">
                            {itemCount} {itemCount === 1 ? "item" : "items"} · ₹
                            {order.total.toLocaleString("en-IN")} · {formatDate(order.placed_at)}
                          </p>
                        </div>
                        {open ? (
                          <ChevronUp className="h-4 w-4 text-stone-400 shrink-0" />
                        ) : (
                          <ChevronDown className="h-4 w-4 text-stone-400 shrink-0" />
                        )}
                      </button>

                      {open && (
                        <div className="border-t border-stone-100 dark:border-stone-800 bg-stone-50/60 dark:bg-stone-800/40 p-3.5 space-y-3 text-xs">
                          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-[11px] text-stone-600 dark:text-stone-300">
                            <div>
                              <strong>Order ID:</strong>{" "}
                              <span className="font-mono">{order.id}</span>
                            </div>
                            <div>
                              <strong>Deliver to:</strong> {order.address}
                            </div>
                            <div>
                              <strong>ETA:</strong> {order.eta_minutes} min
                              {order.status !== "DELIVERED" && order.status !== "CANCELLED"
                                ? ` (${order.remaining_eta_minutes} min remaining)`
                                : ""}
                            </div>
                            {order.cancelled_at && (
                              <div>
                                <strong>Cancelled at:</strong> {formatDate(order.cancelled_at)}
                              </div>
                            )}
                          </div>

                          <div className="space-y-1.5 border-t border-stone-200 pt-2.5">
                            {order.items.map((item, idx) => (
                              <div
                                key={`${item.dish_id}-${idx}`}
                                className="flex items-center justify-between gap-2"
                              >
                                <div className="flex items-center gap-1.5 min-w-0">
                                  <VegMark vegType={item.veg_type} />
                                  <span className="text-stone-800 truncate">
                                    {item.quantity}× {item.name}
                                  </span>
                                  <span className="text-[10px] font-mono text-stone-400">
                                    {item.dish_id}
                                  </span>
                                </div>
                                <span className="font-medium text-stone-800 shrink-0">
                                  ₹{item.line_total.toLocaleString("en-IN")}
                                </span>
                              </div>
                            ))}
                            <div className="flex justify-between font-semibold text-stone-900 border-t border-stone-200 pt-1.5">
                              <span>Total</span>
                              <span>₹{order.total.toLocaleString("en-IN")}</span>
                            </div>
                          </div>

                          {order.can_cancel && (
                            <div className="flex justify-end">
                              <Button
                                variant="danger"
                                size="sm"
                                onClick={() => setCancelTarget(order)}
                              >
                                Cancel order
                              </Button>
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </Card>
        )}
      </main>

      <ConfirmDialog
        open={!!revokeTarget}
        title="Revoke MCP token?"
        description={`Any client using "${revokeTarget?.name}" will immediately lose access to /mcp.`}
        confirmLabel="Revoke token"
        danger
        onConfirm={handleRevoke}
        onCancel={() => setRevokeTarget(null)}
      />

      <ConfirmDialog
        open={!!cancelTarget}
        title="Cancel order?"
        description={`Cancel your order from ${cancelTarget?.restaurant_name} (₹${cancelTarget?.total.toLocaleString("en-IN")})?`}
        confirmLabel="Cancel order"
        danger
        onConfirm={handleCancelOrder}
        onCancel={() => setCancelTarget(null)}
      />
    </div>
  );
}
