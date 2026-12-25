/**
 * Login and signup screen fetching city and allergen options from /api/meta.
 * Captures dietary preferences, allergens, and optional budget while preserving pending group invite codes.
 */
import React, { useState } from "react";
import { Utensils } from "lucide-react";
import { ApiError, api, setToken, type DietType, type MetaResponse, type UserProfile } from "./api";
import { Button, Card, Input } from "./ui";
import { ThemeToggle, type ThemeMode } from "./theme";

const DIETS: { value: DietType; label: string }[] = [
  { value: "veg", label: "Vegetarian" },
  { value: "jain", label: "Jain" },
  { value: "eggetarian", label: "Eggetarian" },
  { value: "nonveg", label: "Non-veg" },
];

/**
 * Combined login and registration form. Stores the returned session token via
 * `setToken()` and passes the loaded `UserProfile` up to `App`.
 */
export function AuthScreen({
  meta,
  theme,
  onToggleTheme,
  pendingGroupCode,
  onAuthenticated,
}: {
  meta: MetaResponse | null;
  theme: ThemeMode;
  onToggleTheme: () => void;
  pendingGroupCode?: string | null;
  onAuthenticated: (user: UserProfile) => void;
}) {
  const [mode, setMode] = useState<"login" | "signup">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [address, setAddress] = useState("");
  const [city, setCity] = useState(meta?.cities[0]?.name || "Bengaluru");
  const [diet, setDiet] = useState<DietType>("veg");
  const [allergens, setAllergens] = useState<string[]>([]);
  const [budget, setBudget] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const toggleAllergen = (item: string) => {
    setAllergens((prev) =>
      prev.includes(item) ? prev.filter((a) => a !== item) : [...prev, item]
    );
  };

  // Submit either login or signup; backend handles Argon2 hashing and token issuance.
  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      const res =
        mode === "login"
          ? await api.login(email, password)
          : await api.signup({
              email,
              password,
              name,
              address,
              city,
              diet,
              allergens,
              default_budget: budget.trim() ? Number(budget) : null,
            });
      setToken(res.token);
      onAuthenticated(res.user);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Authentication failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="min-h-screen flex items-center justify-center p-4 bg-[#faf8f5] dark:bg-stone-950">
      <Card className="w-full max-w-md p-6 space-y-5">
        <div className="flex items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-2xl bg-saffron-600 text-white">
              <Utensils className="h-5 w-5" />
            </div>
            <div>
              <h1 className="text-xl font-bold text-stone-900 dark:text-stone-100">Twiggy Genie</h1>
              <p className="text-xs text-stone-500 dark:text-stone-400">
                Safe, AI-assisted food ordering
              </p>
            </div>
          </div>
          <ThemeToggle theme={theme} onToggle={onToggleTheme} />
        </div>

        {pendingGroupCode && (
          <div className="rounded-xl bg-saffron-50 dark:bg-saffron-900/30 border border-saffron-200 dark:border-saffron-800 p-3 text-xs text-saffron-800 dark:text-saffron-200">
            Sign in or create an account to join group cart <strong>{pendingGroupCode}</strong>.
          </div>
        )}

        {meta && !meta.catalogue_loaded && (
          <div className="rounded-xl bg-amber-50 border border-amber-200 p-3 text-xs text-amber-800">
            Catalogue not loaded yet. Please check backend seeding.
          </div>
        )}

        <div className="grid grid-cols-2 gap-1 rounded-xl bg-stone-100 dark:bg-stone-800 p-1">
          <button
            type="button"
            onClick={() => {
              setMode("login");
              setError(null);
            }}
            className={`rounded-lg py-1.5 text-sm font-medium transition cursor-pointer ${
              mode === "login"
                ? "bg-white dark:bg-stone-900 text-stone-900 dark:text-stone-100 shadow-sm"
                : "text-stone-500 dark:text-stone-400"
            }`}
          >
            Sign in
          </button>
          <button
            type="button"
            onClick={() => {
              setMode("signup");
              setError(null);
            }}
            className={`rounded-lg py-1.5 text-sm font-medium transition cursor-pointer ${
              mode === "signup"
                ? "bg-white dark:bg-stone-900 text-stone-900 dark:text-stone-100 shadow-sm"
                : "text-stone-500 dark:text-stone-400"
            }`}
          >
            Create account
          </button>
        </div>

        <form onSubmit={handleSubmit} className="space-y-3">
          {mode === "signup" && (
            <div>
              <label className="block text-xs font-medium text-stone-600 mb-1">Name</label>
              <Input
                required
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="Asha Sharma"
              />
            </div>
          )}

          <div>
            <label className="block text-xs font-medium text-stone-600 mb-1">Email</label>
            <Input
              required
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="asha@example.com"
            />
          </div>

          <div>
            <label className="block text-xs font-medium text-stone-600 mb-1">Password</label>
            <Input
              required
              type="password"
              minLength={mode === "signup" ? 6 : 1}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="••••••••"
            />
          </div>

          {mode === "signup" && (
            <>
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="block text-xs font-medium text-stone-600 mb-1">City</label>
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
                  <label className="block text-xs font-medium text-stone-600 mb-1">Diet</label>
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

              <div>
                <label className="block text-xs font-medium text-stone-600 mb-1">
                  Default budget (₹, optional)
                </label>
                <Input
                  type="number"
                  min={1}
                  value={budget}
                  onChange={(e) => setBudget(e.target.value)}
                  placeholder="e.g. 500"
                />
              </div>

              <div>
                <label className="block text-xs font-medium text-stone-600 mb-1.5">
                  Allergens to avoid
                </label>
                <div className="flex flex-wrap gap-1.5">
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
                        className={`rounded-full px-2.5 py-1 text-xs font-medium border transition cursor-pointer ${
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
            </>
          )}

          {error && (
            <div className="rounded-xl bg-red-50 border border-red-200 p-2.5 text-xs text-red-700">
              {error}
            </div>
          )}

          <Button type="submit" className="w-full" disabled={busy}>
            {busy ? "Please wait..." : mode === "login" ? "Sign in" : "Create account"}
          </Button>
        </form>
      </Card>
    </div>
  );
}
